use super::volume::{boot_signature, le32, le64, looks_like_volume, probe};
use super::{Error, Format, Reader, Result, Window, valid_sector};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Layout {
    Raw,
    Mbr,
    Ebr,
    Gpt,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Partition {
    pub layout: Layout,
    pub offset: u64,
    pub sector_size: u32,
    pub container_bytes: u64,
    pub volume_bytes: u64,
    pub format: Format,
    pub backup_boot: bool,
}

fn unique(ranges: &mut [Window]) -> Result<()> {
    ranges.sort_unstable_by_key(|a| a.start());
    for pair in ranges.windows(2) {
        if pair[0].start() + pair[0].length() > pair[1].start() {
            return Err(Error::Overlap);
        }
    }
    Ok(())
}

#[derive(Clone, Copy)]
struct Entry {
    kind: u8,
    lba: u64,
    count: u64,
}

impl Entry {
    fn at(b: &[u8; 512], index: usize) -> Result<Option<Self>> {
        let pos = 446 + index * 16;
        let e = &b[pos..pos + 16];
        if e.iter().all(|&x| x == 0) {
            return Ok(None);
        }
        let row = Self {
            kind: e[4],
            lba: le32(e, 8).into(),
            count: le32(e, 12).into(),
        };
        if !matches!(e[0], 0 | 128) || row.kind == 0 || row.count == 0 || row.lba == 0 {
            return Err(Error::InvalidTable);
        }
        Ok(Some(row))
    }
    fn extended(self) -> bool {
        matches!(self.kind, 5 | 15 | 133)
    }
    fn known(self) -> bool {
        matches!(
            self.kind,
            1 | 4 | 6 | 7 | 11 | 12 | 14 | 17 | 20 | 22 | 23 | 27 | 28 | 30
        )
    }
}

type Regions = Vec<(Layout, Window)>;

fn logical(r: &mut Reader<'_>, container: Window, sector: u32, out: &mut Regions) -> Result<()> {
    let mut seen = BTreeSet::new();
    let mut used = vec![];
    let mut current = 0u64;
    let mut link_area = container;
    loop {
        r.checkpoint()?;
        if !seen.insert(current) {
            return Err(Error::Cycle);
        }
        if seen.len() > 128 {
            return Err(Error::Limit);
        }
        let table = container.sectors(current, 1, sector)?;
        used.push(table);
        let mut b = [0; 512];
        r.read(table, 0, &mut b)?;
        if !boot_signature(&b) || b[478..510].iter().any(|&x| x != 0) {
            return Err(Error::InvalidTable);
        }
        let file = Entry::at(&b, 0)?.ok_or(Error::InvalidTable)?;
        if file.extended() || file.kind == 238 {
            return Err(Error::InvalidTable);
        }
        // Data is relative to this EBR. Links are relative to the outer base.
        let area = link_area.sectors(file.lba, file.count, sector)?;
        used.push(area);
        if file.known() {
            out.push((Layout::Ebr, area));
        }
        let Some(next) = Entry::at(&b, 1)? else { break };
        if !next.extended() {
            return Err(Error::InvalidTable);
        }
        current = next.lba;
        link_area = container.sectors(current, next.count, sector)?;
    }
    unique(&mut used)
}

fn gpt(r: &mut Reader<'_>, sector: u32) -> Result<Regions> {
    let disk = r.root();
    let mut header = vec![0; sector as usize];
    r.read(disk, u64::from(sector), &mut header)?;
    let len = le32(&header, 12) as usize;
    if &header[..8] != b"EFI PART" || !(92..=header.len()).contains(&len) {
        return Err(Error::InvalidTable);
    }
    let expected = le32(&header, 16);
    header[16..20].fill(0);
    if crc32fast::hash(&header[..len]) != expected {
        return Err(Error::BadCrc);
    }
    let start = le64(&header, 72);
    let count = le32(&header, 80);
    let stride = le32(&header, 84);
    if !(1..=4096).contains(&count) || !(128..=4096).contains(&stride) || !stride.is_power_of_two()
    {
        return Err(Error::Limit);
    }
    let size = u64::from(stride) * u64::from(count);
    let blocks = size.div_ceil(sector.into());
    let table = disk.sectors(start, blocks, sector)?;
    let first = le64(&header, 40);
    let last = le64(&header, 48);
    let backup = le64(&header, 32);
    if le64(&header, 24) != 1
        || start < 2
        || first < start + blocks
        || first > last
        || backup <= last
        || backup - last <= blocks
        || backup >= disk.length() / u64::from(sector)
    {
        return Err(Error::InvalidTable);
    }
    let mut entries = vec![0; size as usize];
    r.read(table, 0, &mut entries)?;
    if crc32fast::hash(&entries) != le32(&header, 88) {
        return Err(Error::BadCrc);
    }
    let mut used = vec![];
    for row in entries.chunks_exact(stride as usize) {
        r.checkpoint()?;
        if row[..16] == [0; 16] {
            continue;
        }
        let a = le64(row, 32);
        let b = le64(row, 40);
        if a > b || a < first || b > last {
            return Err(Error::Bounds);
        }
        used.push(disk.sectors(a, b - a + 1, sector)?);
    }
    unique(&mut used)?;
    Ok(used.into_iter().map(|area| (Layout::Gpt, area)).collect())
}

fn regions(r: &mut Reader<'_>, sector: u32, requested: Option<u64>) -> Result<Regions> {
    let disk = r.root();
    let mut b = [0; 512];
    r.read(disk, 0, &mut b)?;
    let signed = boot_signature(&b);
    let has_table = signed && b[446..510].iter().any(|&x| x != 0);
    // A boot record may contain code at offset 446. A plausible partition
    // descriptor there makes the geometry ambiguous, never silently use raw.
    if has_table && looks_like_volume(&b) && (0..4).any(|i| matches!(Entry::at(&b, i), Ok(Some(_))))
    {
        // Windows NTFS boot messages can resemble an unknown MBR type.
        // Require the exact backup boot sector at the very end of a raw
        // volume. Never override a known type or any in-bounds descriptor.
        let size = u64::from(sector);
        if &b[3..11] != b"NTFS    "
            || disk.length() < 2 * size
            || !disk.length().is_multiple_of(size)
            || le64(&b, 40) != disk.length() / size - 1
            || (0..4).any(|i| {
                matches!(Entry::at(&b,i),
                Ok(Some(e)) if e.known() || e.extended() || e.kind==238 || e.lba<disk.length()/size)
            })
        {
            return Err(Error::InvalidTable);
        }
        let mut backup = [0; 512];
        r.read(disk, disk.length() - size, &mut backup)?;
        if backup != b {
            return Err(Error::InvalidTable);
        }
    }
    if !has_table || looks_like_volume(&b) {
        let at = requested.unwrap_or(0);
        if at != 0
            && (looks_like_volume(&b)
                || b[..446].iter().any(|&x| x != 0)
                || b[446..510].iter().any(|&x| x != 0))
        {
            return Err(Error::InvalidTable);
        }
        let offset = disk.sectors(at, 0, sector)?.start();
        return Ok(vec![(
            Layout::Raw,
            disk.sub(offset, disk.length() - offset)?,
        )]);
    }
    let mut primary = vec![];
    let mut ranges = vec![];
    for i in 0..4 {
        if let Some(e) = Entry::at(&b, i)? {
            let area = disk.sectors(e.lba, e.count, sector)?;
            ranges.push(area);
            primary.push((e, area));
        }
    }
    unique(&mut ranges)?;
    if primary.iter().any(|(e, _)| e.kind == 238) {
        if primary.len() != 1 || primary[0].0.lba != 1 {
            return Err(Error::InvalidTable);
        }
        return gpt(r, sector);
    }
    let mut out = vec![];
    for (e, area) in primary {
        if e.extended() {
            logical(r, area, sector, &mut out)?;
        } else if e.known() {
            out.push((Layout::Mbr, area));
        }
    }
    out.sort_by_key(|(_, area)| area.start());
    Ok(out)
}

/// Sector size is explicit. Never retry a failed table as a different geometry.
pub fn inspect(r: &mut Reader<'_>, sector: u32, requested: Option<u64>) -> Result<Vec<Partition>> {
    valid_sector(sector)?;
    if let Some(at) = requested {
        r.root().sectors(at, 1, sector)?;
    }
    let mut result = vec![];
    for (layout, area) in regions(r, sector, requested)? {
        r.checkpoint()?;
        let offset = area.start() / u64::from(sector);
        if requested.is_some_and(|at| at != offset) {
            continue;
        }
        // Unknown GPT types, such as the Microsoft Reserved partition, need no BPB.
        if layout == Layout::Gpt && requested.is_none() {
            let mut b = [0; 512];
            r.read(area, 0, &mut b)?;
            if !looks_like_volume(&b) {
                continue;
            }
        }
        let (format, count, backup_boot) = probe(r, area, sector)?;
        result.push(Partition {
            layout,
            offset,
            sector_size: sector,
            container_bytes: area.length(),
            volume_bytes: count * u64::from(sector),
            format,
            backup_boot,
        });
    }
    r.checkpoint()?;
    if result.is_empty() {
        return Err(if requested.is_some() {
            Error::Bounds
        } else {
            Error::Unsupported
        });
    }
    Ok(result)
}
