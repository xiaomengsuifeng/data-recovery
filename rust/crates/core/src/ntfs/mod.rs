//! Read-only NTFS 3.1. Disk references never come from a saved session.
mod history;
mod index;
mod png;
mod record;
mod recycle;
#[cfg(test)]
mod tests;
use crate::{
    Error, Format, Partition, Reader, Result, Window,
    allocation::{Allocation, bitmap_capacity},
    hex,
    volume::{le16, le32, le64},
};
use record::*;
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const MASK: u64 = (1 << 48) - 1;
const META: u64 = 64 << 20;
struct Volume {
    area: Window,
    sector: u32,
    cluster: u64,
    count: u64,
    record: usize,
    index: usize,
    mft: u64,
}
impl Volume {
    fn open(r: &mut Reader<'_>, p: &Partition) -> Result<Self> {
        if p.format != Format::Ntfs || p.volume_bytes > p.container_bytes {
            return Err(Error::InvalidVolume);
        }
        let sector = p.sector_size;
        let origin = r.root().sectors(p.offset, 0, sector)?.start();
        let area = r.root().sub(origin, p.volume_bytes)?;
        let mut b = [0; 512];
        r.read(area, 0, &mut b)?;
        if &b[3..11] != b"NTFS    "
            || b[510..] != [85, 170]
            || le16(&b, 11) as u32 != sector
            || !b[13].is_power_of_two()
            || le64(&b, 40) != p.volume_bytes / sector as u64
            || le16(&b, 14) != 0
            || b[16] != 0
        {
            return Err(Error::InvalidVolume);
        }
        let cluster = b[13] as u64 * sector as u64;
        let count = area.length() / cluster;
        bitmap_capacity(count)?;
        let unit = |code: u8| {
            let n = if code > 127 {
                1u64.checked_shl(256 - code as u32)
                    .ok_or(Error::InvalidVolume)?
            } else {
                code as u64 * cluster
            };
            if !(512..=65536).contains(&n) || !n.is_power_of_two() {
                return Err(Error::InvalidVolume);
            }
            Ok(n as usize)
        };
        let mft = le64(&b, 48);
        let mirror = le64(&b, 56);
        if mft == 0 || mft >= count || mirror == 0 || mirror >= count || mft == mirror {
            return Err(Error::InvalidVolume);
        }
        Ok(Self {
            area: area.sub(0, count * cluster)?,
            sector,
            cluster,
            count,
            record: unit(b[64])?,
            index: unit(b[68])?,
            mft,
        })
    }
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct Extent {
    pub file_offset: u64,
    pub image_offset: Option<u64>,
    pub length: u64,
}
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct File {
    pub method: &'static str,
    pub record: Option<u64>,
    pub sequence: u16,
    pub name: Option<String>,
    pub observed: Option<String>,
    pub path: Option<String>,
    pub evidence: &'static str,
    pub mtime: i64,
    pub crtime: i64,
    pub original_size: u64,
    pub file_offset: u64,
    pub size: u64,
    pub extents: Vec<Extent>,
    pub evidence_lsns: Vec<u64>,
    pub recycle: Option<recycle::Metadata>,
    pub sha256: Option<String>,
    #[serde(skip)]
    inline: Option<Vec<u8>>,
    #[serde(skip)]
    path_known: bool,
    #[serde(skip)]
    has_extension: bool,
}
impl File {
    fn new(method: &'static str, size: u64) -> Self {
        Self {
            method,
            record: None,
            sequence: 0,
            name: None,
            observed: None,
            path: None,
            evidence: "unknown",
            mtime: 0,
            crtime: 0,
            original_size: size,
            file_offset: 0,
            size,
            extents: vec![],
            evidence_lsns: vec![],
            recycle: None,
            sha256: None,
            inline: None,
            path_known: false,
            has_extension: false,
        }
    }
    pub fn has_path(&self) -> bool {
        self.path.is_some() || self.path_known
    }
    pub fn compact(&mut self) -> (Option<String>, Option<String>) {
        self.path_known = self.path.is_some();
        let path = self.path.take();
        let name = self.name.take();
        if self.observed == path {
            self.observed = None;
        }
        if self.method == "ntfs_metadata"
            && self.record.is_some()
            && !self.has_extension
            && self.inline.is_some()
        {
            self.inline = None;
        }
        (path, name)
    }
    pub fn fragment(&self) -> bool {
        self.file_offset != 0 || self.size != self.original_size
    }
    fn copy(
        &self,
        r: &mut Reader<'_>,
        area: Window,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<String> {
        r.checkpoint()?;
        let mut hash = Sha256::new();
        let mut length = 0;
        if let Some(ref b) = self.inline {
            write(b)?;
            hash.update(b);
            length = b.len() as u64;
        } else {
            let mut buf = vec![0; self.size.min(1 << 20) as usize];
            for e in &self.extents {
                if e.file_offset != self.file_offset + length
                    || length > self.size
                    || e.length > self.size - length
                {
                    return Err(Error::Bounds);
                }
                let mut cursor = 0;
                while cursor < e.length {
                    r.checkpoint()?;
                    let n = (e.length - cursor).min(buf.len() as u64) as usize;
                    if let Some(at) = e.image_offset {
                        r.read(
                            area,
                            at.checked_sub(area.start()).ok_or(Error::Bounds)? + cursor,
                            &mut buf[..n],
                        )?;
                    } else {
                        buf[..n].fill(0)
                    }
                    write(&buf[..n])?;
                    hash.update(&buf[..n]);
                    cursor += n as u64;
                }
                length += e.length;
            }
        }
        let sha = hex(&hash.finalize());
        if length != self.size || self.sha256.as_ref().is_some_and(|s| s != &sha) {
            return Err(Error::SourceChanged);
        }
        Ok(sha)
    }
}

#[derive(Debug, Default, Serialize, PartialEq, Eq)]
pub struct Stats {
    pub records: u64,
    pub directories: u64,
    pub index_keys: u64,
    pub extensions: u64,
    pub log_pages: u64,
    pub log_records: u64,
    pub closed_records: u64,
    pub generations: u64,
    pub historical_bytes: u64,
    pub rejected: BTreeMap<&'static str, u64>,
    pub issues: Vec<(u64, &'static str, Error)>,
}
impl Stats {
    fn note(&mut self, id: u64, reason: &'static str, e: Error) {
        *self.rejected.entry(reason).or_default() += 1;
        if self.issues.len() < 256 {
            self.issues.push((id, reason, e))
        }
    }
}

#[derive(Default)]
struct Records(Vec<Option<Record>>);
impl Records {
    fn get(&self, id: u64) -> Option<&Record> {
        self.0.get(usize::try_from(id).ok()?)?.as_ref()
    }
    fn iter(&self) -> impl Iterator<Item = (u64, &Record)> {
        self.0
            .iter()
            .enumerate()
            .filter_map(|(id, e)| Some((id as u64, e.as_ref()?)))
    }
}

struct Table {
    records: Records,
    mft: Stream,
    bits: Allocation,
    root: u64,
}
fn system_streams(r: &mut Reader<'_>, v: &Volume) -> Result<(Stream, Stream)> {
    let mut first = vec![0; v.record];
    r.read(v.area, v.mft * v.cluster, &mut first)?;
    let zero = Record::parse(&mut first, 0)?;
    if !zero.live() || zero.base != 0 || zero.attrs.iter().any(|(_, a)| le32(a, 0) == 0x20) {
        return Err(Error::Unsupported);
    }
    let mft = Stream::open(&zero.attrs, 0x80, "", v)?;
    if mft.runs.first().and_then(|s| s.lcn) != Some(v.mft)
        || !mft.size.is_multiple_of(v.record as u64)
        || mft.size < 16 * v.record as u64
        || mft.size != mft.valid
    {
        return Err(Error::InvalidTable);
    }
    let slots = Stream::open(&zero.attrs, 0xb0, "", v)?;
    if slots.size != slots.valid || slots.size < (mft.size / v.record as u64).div_ceil(8) {
        return Err(Error::InvalidTable);
    }
    Ok((mft, slots))
}

fn allocation_map(
    r: &mut Reader<'_>,
    v: &Volume,
    mft: &Stream,
    slots: &Stream,
    bitmap: &Record,
) -> Result<Allocation> {
    if !bitmap.live() || bitmap.dir() || bitmap.base != 0 {
        return Err(Error::InvalidTable);
    }
    let map = Stream::open(&bitmap.attrs, 0x80, "", v)?;
    let raw = map.metadata(r, v, bitmap_capacity(v.count)? as u64)?;
    let bits = Allocation::new(v.area, v.cluster, raw)?;
    for stream in [mft, &map, slots] {
        stream.require_allocated(r, v, &bits)?;
    }
    Ok(bits)
}

impl Table {
    fn open(r: &mut Reader<'_>, v: &Volume, stats: &mut Stats, log: bool) -> Result<Self> {
        let (mft, slots) = system_streams(r, v)?;
        let count = mft.size / v.record as u64;
        if count > 1_000_000 || (log && mft.size > META) {
            return Err(Error::Limit);
        }
        let used = slots.metadata(r, v, META)?;
        let mut records = Records(vec![None; count as usize]);
        // Page the MFT. Do not retain raw empty slots or the complete MFT stream.
        let mut pending = Vec::with_capacity((1 << 20) + v.record);
        let mut number = 0;
        let mut retained = 0;
        for span in &mft.runs {
            let mut at = span.lcn.ok_or(Error::InvalidTable)? * v.cluster;
            let mut remaining =
                (span.count * v.cluster).min(mft.size.saturating_sub(span.vcn * v.cluster));
            while remaining > 0 {
                let len = remaining.min(1 << 20) as usize;
                let old = pending.len();
                pending.resize(old + len, 0);
                r.read(v.area, at, &mut pending[old..])?;
                let mut chunks = pending.chunks_exact_mut(v.record);
                for b in chunks.by_ref() {
                    let id = number;
                    number += 1;
                    if id % 256 == 0 {
                        r.checkpoint()?
                    }
                    if b[..4] == [0; 4] {
                        continue;
                    }
                    let in_use = used[id as usize / 8] & (1 << (id % 8)) != 0;
                    match Record::parse(b, id) {
                        Ok(entry) if entry.live() == in_use => {
                            retained += if entry.attrs.is_empty() {
                                std::mem::size_of::<Record>() as u64
                            } else {
                                le32(b, 24) as u64
                            };
                            if retained > 256 << 20 {
                                return Err(Error::Limit);
                            }
                            records.0[id as usize] = Some(entry);
                        }
                        _ => stats.note(id, "invalid_record", Error::InvalidRecord),
                    }
                }
                let left = chunks.into_remainder().len();
                let consumed = pending.len() - left;
                pending.copy_within(consumed.., 0);
                pending.truncate(left);
                remaining -= len as u64;
                at += len as u64;
            }
        }
        stats.records = number;
        if number != count || records.get(0).is_none() {
            return Err(Error::InvalidTable);
        }
        let root = records
            .get(5)
            .filter(|x| x.live() && x.dir() && x.base == 0)
            .ok_or(Error::InvalidTable)?
            .reference(5);
        let bitmap = records.get(6).ok_or(Error::InvalidTable)?;
        let bits = allocation_map(r, v, &mft, &slots, bitmap)?;
        Ok(Self {
            records,
            mft,
            bits,
            root,
        })
    }
}

pub(crate) fn allocation(r: &mut Reader<'_>, part: &Partition) -> Result<Allocation> {
    let volume = Volume::open(r, part)?;
    let (mft, slots) = system_streams(r, &volume)?;
    let mut first = [0u8; 1];
    slots.read_range(r, &volume, 0, &mut first)?;
    if first[0] & 0x61 != 0x61 {
        return Err(Error::InvalidTable);
    }
    let mut buf = vec![0; volume.record];
    let mut read_record = |id| {
        mft.read_range(r, &volume, id * volume.record as u64, &mut buf)?;
        Record::parse(&mut buf, id)
    };
    let root = read_record(5)?;
    if !root.live() || !root.dir() || root.base != 0 {
        return Err(Error::InvalidTable);
    }
    let bitmap = read_record(6)?;
    allocation_map(r, &volume, &mft, &slots, &bitmap)
}

pub struct Catalog {
    pub initial_s: f64,
    pub additional_s: f64,
    volume: Volume,
    mft: Option<Stream>,
    files: Vec<File>,
    pub stats: Stats,
    limit: usize,
}
impl Catalog {
    pub fn files_mut(&mut self) -> &mut [File] {
        &mut self.files
    }
    pub fn files(&self) -> &[File] {
        &self.files
    }
    pub fn extract(
        &self,
        r: &mut Reader<'_>,
        index: usize,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<String> {
        let file = self.files.get(index).ok_or(Error::InvalidSelection)?;
        if file.inline.is_none() && file.extents.is_empty() && file.size > 0 {
            let mft = self.mft.as_ref().ok_or(Error::InvalidRecord)?;
            let id = file.record.ok_or(Error::InvalidRecord)?;
            let mut buf = vec![0; self.volume.record];
            mft.read_range(r, &self.volume, id * self.volume.record as u64, &mut buf)?;
            let rec = Record::parse(&mut buf, id)?;
            if rec.live() || rec.dir() || rec.base != 0 || rec.generation() != file.sequence {
                return Err(Error::SourceChanged);
            }
            let stream = Stream::open(&rec.attrs, 0x80, "", &self.volume)?;
            let bytes = stream.inline.as_deref().ok_or(Error::SourceChanged)?;
            let sha = hex(&Sha256::digest(bytes));
            if bytes.len() as u64 != file.size || file.sha256.as_deref() != Some(sha.as_str()) {
                return Err(Error::SourceChanged);
            }
            write(bytes)?;
            return Ok(sha);
        }
        file.copy(r, self.volume.area, write)
    }
    fn add(&mut self, file: File) -> Result<()> {
        if self.files.len() >= self.limit {
            return Err(Error::Limit);
        }
        self.files.push(file);
        Ok(())
    }
    pub fn scan(
        r: &mut Reader<'_>,
        part: &Partition,
        limit: u64,
        log: bool,
        png: bool,
    ) -> Result<Self> {
        Self::scan_with_allocation(r, part, limit, log, png).map(|(cat, _)| cat)
    }

    pub fn scan_with_allocation(
        r: &mut Reader<'_>,
        part: &Partition,
        limit: u64,
        log: bool,
        png: bool,
    ) -> Result<(Self, Allocation)> {
        if !(1..=1_000_000).contains(&limit) {
            return Err(Error::Limit);
        }
        let start = std::time::Instant::now();
        let mut cat = Self {
            volume: Volume::open(r, part)?,
            mft: None,
            files: vec![],
            stats: Stats::default(),
            limit: limit as usize,
            initial_s: 0.0,
            additional_s: 0.0,
        };
        let table = Table::open(r, &cat.volume, &mut cat.stats, log)?;
        cat.initial_s = start.elapsed().as_secs_f64();
        let names = std::time::Instant::now();
        cat.ordinary(r, &table)?;
        recycle::associate(r, &mut cat)?;
        cat.additional_s = names.elapsed().as_secs_f64();
        if log {
            history::scan(r, &table, &mut cat)?
        }
        if png {
            png::scan(r, &table, &mut cat)?
        }
        r.checkpoint()?;
        cat.mft = Some(table.mft);
        Ok((cat, table.bits))
    }

    fn ordinary(&mut self, r: &mut Reader<'_>, table: &Table) -> Result<()> {
        let mut choices = index::Choices::new();
        let mut indexed = index::Choices::new();
        for (id, e) in table.records.iter() {
            if e.base != 0 || !e.dir() {
                continue;
            }
            r.checkpoint()?;
            let key = e.reference(id);
            let attrs = match joined(r, &self.volume, &table.records, id) {
                Ok(a) => a,
                Err(err) => {
                    r.checkpoint()?;
                    self.stats.note(id, "directory_attributes", err);
                    continue;
                }
            };
            self.stats.directories += 1;
            if let Ok(n) = names(&attrs) {
                choices.insert(key, n);
            }
            if !e.live() {
                continue;
            }
            match index::directory(r, &self.volume, key, &attrs, &table.bits) {
                Ok(keys) => {
                    self.stats.index_keys += keys.len() as u64;
                    if self.stats.index_keys > 2_000_000 {
                        return Err(Error::Limit);
                    }
                    for (child, name) in keys {
                        if table
                            .records
                            .get(child & MASK)
                            .is_some_and(|rec| rec.reference(child & MASK) == child)
                        {
                            indexed.entry(child).or_default().insert((key, name));
                        }
                    }
                }
                Err(err) => {
                    r.checkpoint()?;
                    self.stats.note(id, "directory_index", err);
                }
            }
        }
        for (id, e) in table.records.iter() {
            if id < 16 || e.live() || e.dir() || e.base != 0 {
                continue;
            }
            r.checkpoint()?;
            let item = (|| {
                let attrs = joined(r, &self.volume, &table.records, id)?;
                if attrs.iter().any(|(_, a)| le32(a, 0) == 0xc0) {
                    return Err(Error::Unsupported);
                }
                let has_extension = e.attrs.iter().any(|(_, a)| le32(a, 0) == 0x20);
                if has_extension {
                    self.stats.extensions += 1
                }
                let data = Stream::open(&attrs, 0x80, "", &self.volume)?;
                let mut n = names(&attrs)?;
                if let Some(keys) = indexed.get(&e.reference(id)) {
                    n.extend(keys.iter().cloned())
                }
                let mut f = File::new("ntfs_metadata", data.size);
                f.has_extension = has_extension;
                f.name = n.first().map(|p| p.1.clone());
                f.observed = index::path(table.root, &n, &choices);
                f.sequence = e.generation();
                f.record = Some(id);
                f.path = f.observed.clone().filter(|s| index::plausible(s));
                if f.path.is_some() {
                    f.evidence = "filesystem_entry"
                }
                if let Some((_, a)) = attrs.iter().find(|(_, a)| le32(a, 0) == 0x10) {
                    let si = value(a)?;
                    if si.len() < 36 {
                        return Err(Error::InvalidRecord);
                    }
                    if le32(si, 32) & (0x400 | 0x800 | 0x4000) != 0 {
                        return Err(Error::Unsupported);
                    }
                    let seconds = |at| (le64(si, at) / 10_000_000) as i64 - 11_644_473_600;
                    f.crtime = seconds(0);
                    f.mtime = seconds(8);
                }
                Ok((f, data))
            })();
            match item {
                Ok((file, data)) => self.surviving(r, &table.bits, file, data)?,
                Err(err) => {
                    r.checkpoint()?;
                    self.stats.note(id, "file_attributes", err)
                }
            }
        }
        Ok(())
    }

    // Never close a logical gap by concatenating two surviving pieces.
    fn surviving(
        &mut self,
        r: &mut Reader<'_>,
        bits: &Allocation,
        mut file: File,
        data: Stream,
    ) -> Result<()> {
        if let Some(bytes) = data.inline {
            file.sha256 = Some(hex(&Sha256::digest(&bytes)));
            file.inline = Some(bytes);
            return self.add(file);
        }
        if data.size == 0 {
            return self.add(file);
        }
        let mut groups: Vec<Vec<Extent>> = vec![];
        let mut previous = None;
        let mut spans = 0;
        let mut append = |logical: u64, image_offset: Option<u64>, length: u64| -> Result<()> {
            spans += 1;
            if spans > 1_000_000 || groups.len() > self.limit {
                return Err(Error::Limit);
            }
            if previous != Some(logical) {
                groups.push(vec![])
            }
            let group = groups.last_mut().ok_or(Error::InvalidRecord)?;
            if let Some(last) = group.last_mut()
                && last.image_offset.map(|at| at + last.length) == image_offset
            {
                last.length += length;
            } else {
                group.push(Extent {
                    file_offset: logical,
                    image_offset,
                    length,
                });
            }
            previous = Some(logical + length);
            Ok(())
        };
        let v = &self.volume;
        for run in data.runs {
            r.checkpoint()?;
            let logical = run.vcn * v.cluster;
            if logical >= data.valid {
                break;
            }
            let len = (data.valid - logical).min(run.count * v.cluster);
            if let Some(lcn) = run.lcn {
                let start = v.area.start() + lcn * v.cluster;
                for span in bits.free_runs(start..start + len, r.cancelled) {
                    let span = span?;
                    append(
                        logical + (span.start - start),
                        Some(span.start),
                        span.end - span.start,
                    )?;
                }
            } else {
                append(logical, None, len)?
            }
        }
        if groups.is_empty() {
            self.stats.note(
                file.record.unwrap_or(0),
                "no_available_data",
                Error::Overlap,
            )
        }
        for group in groups {
            file.file_offset = group[0].file_offset;
            file.size = group.iter().map(|e| e.length).sum();
            file.extents = group;
            if file.method == "ntfs_log" {
                self.stats.historical_bytes += file.size;
                if self.stats.historical_bytes > 1 << 30 {
                    return Err(Error::Limit);
                }
                file.sha256 = None;
                file.sha256 = Some(file.copy(r, self.volume.area, |_| Ok(()))?);
            }
            self.add(file.clone())?;
        }
        Ok(())
    }
}
