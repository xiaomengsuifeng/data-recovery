//! Read only bounded FAT pages. FAT12 packed entries can straddle a page.
use crate::{Error, Format, Partition, Reader, Result, Window, volume::*};
use serde::Serialize;
use std::collections::BTreeSet;

const PAGE: u64 = 64 << 10;
pub(super) const DIRECTORY_BYTES: u64 = 64 << 20;
const MAX_FRAGMENTS: usize = 1 << 20;

#[derive(Default)]
struct Page {
    at: u64,
    data: Vec<u8>,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Run {
    pub first: u32,
    pub count: u32,
}

#[derive(Clone, Debug, Serialize)]
pub struct Chain {
    pub runs: Vec<Run>,
    pub method: &'static str,
}

impl Chain {
    pub(super) fn clusters(&self) -> impl Iterator<Item = u32> + '_ {
        self.runs
            .iter()
            .flat_map(|run| run.first..run.first + run.count)
    }
}

pub(super) struct Volume {
    pub part: Partition,
    pub backup: u16,
    pub active: u8,
    pub mirrored: bool,
    pub heap: Window,
    pub cluster: u64,
    pub count: u32,
    pub root: u32,
    pub fixed: Option<Window>,
    pub bitmap: Vec<u8>,
    pub upcase: Vec<u16>,
    copies: Vec<(Window, Page)>,
}

impl Volume {
    pub fn new(reader: &mut Reader<'_>, part: Partition) -> Result<Self> {
        let s = part.sector_size;
        let origin = reader.root().sectors(part.offset, 0, s)?.start();
        let area = reader.root().sub(origin, part.container_bytes)?;
        let (boot, backup, kind, total) = selected_boot(reader, area, s)?;
        let area = area.sectors(0, total, s)?;
        if kind != part.format || area.length() != part.volume_bytes {
            return Err(Error::InvalidVolume);
        }
        let b = &boot;
        let (reserved, fat, tables, heap, cluster, root, fixed, flags) = match kind {
            Format::Ntfs => return Err(Error::Unsupported),
            Format::Exfat => {
                super::exfat::boot(reader, area, s, b)?;
                (
                    le32(b, 80) as u64,
                    le32(b, 84) as u64,
                    1u64,
                    le32(b, 88) as u64,
                    (s as u64) << b[109],
                    le32(b, 96),
                    None,
                    0,
                )
            }
            _ => {
                let legacy = kind != Format::Fat32;
                let reserved = le16(b, 14) as u64;
                let fat = if legacy {
                    le16(b, 22) as u64
                } else {
                    le32(b, 36) as u64
                };
                let copies = b[16] as u64;
                let start = reserved + fat * copies;
                let size = le16(b, 17) as u64 * 32;
                if (!legacy && !fat32_fields(b))
                    || (legacy
                        && (!size.is_multiple_of(s as u64)
                            || !matches!(b[21], 0xf0 | 0xf8..=0xff)
                            || (le16(b, 19) != 0 && le32(b, 32) != 0)))
                {
                    return Err(Error::InvalidVolume);
                }
                let fixed = if legacy {
                    Some(area.sub(start * s as u64, size)?)
                } else {
                    None
                };
                (
                    reserved,
                    fat,
                    copies,
                    start + size / (s as u64),
                    s as u64 * b[13] as u64,
                    if legacy { 0 } else { le32(b, 44) },
                    fixed,
                    if legacy { 0 } else { le16(b, 40) },
                )
            }
        };
        let count = if kind == Format::Exfat {
            le32(b, 92)
        } else {
            ((total - heap) * s as u64 / cluster) as u32
        };
        let mirrored = flags & 128 == 0 && tables > 1;
        let active = if flags & 128 == 0 {
            0
        } else {
            (flags & 15) as u8
        };
        let mut copies = Vec::new();
        for n in 0..tables {
            if mirrored || n == active as u64 {
                copies.push((area.sectors(reserved + n * fat, fat, s)?, Page::default()));
            }
        }
        let mut volume = Self {
            part,
            backup,
            active,
            mirrored,
            heap: area.sub(heap * s as u64, count as u64 * cluster)?,
            cluster,
            count,
            root,
            fixed,
            bitmap: vec![],
            upcase: vec![],
            copies,
        };
        let first = volume.link(reader, 0)?;
        let media = if kind == Format::Exfat { 0xf8 } else { b[21] };
        if first != ((volume.eoc() & !255) | u32::from(media)) {
            return Err(Error::InvalidTable);
        }
        Ok(volume)
    }

    pub fn valid(&self, c: u32) -> bool {
        (2..self.count + 2).contains(&c)
            && c < if self.part.format == Format::Exfat {
                0xfffffff7
            } else {
                self.eoc() - 8
            }
    }
    pub fn offset(&self, c: u32) -> Result<u64> {
        if !self.valid(c) {
            return Err(Error::Bounds);
        }
        Ok((c - 2) as u64 * self.cluster)
    }
    pub fn release_pages(&mut self) {
        self.copies = Vec::new();
    }
    pub fn all_allocated(&self, c: u32, n: u32) -> Result<bool> {
        let start = (c - 2) as usize;
        let end = start + n as usize;
        let bytes = self
            .bitmap
            .get(start / 8..end.div_ceil(8))
            .ok_or(Error::InvalidTable)?;
        for (i, &byte) in bytes.iter().enumerate() {
            let at = start / 8 * 8 + i * 8;
            let mask =
                (u8::MAX << start.saturating_sub(at)) & (u8::MAX >> (at + 8).saturating_sub(end));
            if byte & mask != mask {
                return Ok(false);
            }
        }
        Ok(true)
    }
    pub fn allocated(&self, c: u32) -> Result<bool> {
        if !self.valid(c) {
            return Err(Error::Bounds);
        }
        let bit = (c - 2) as usize;
        let byte = self.bitmap.get(bit / 8).ok_or(Error::InvalidTable)?;
        Ok(byte & (1 << (bit % 8)) != 0)
    }
    /// A cluster is free only if every active copy agrees on zero.
    /// Packed FAT12 entries are handled by the existing cross-page reader.
    pub fn mark_allocated(&self, r: &mut Reader<'_>, bits: &mut [u8]) -> Result<()> {
        let width = match self.part.format {
            Format::Fat16 => 2,
            Format::Fat32 => 4,
            _ => return Err(Error::InvalidTable),
        };
        if self.copies.is_empty() {
            return Err(Error::InvalidTable);
        }
        let stop = r.cancelled;
        let end = (u64::from(self.count) + 2) * width;
        for (area, _) in &self.copies {
            for start in (0..end).step_by(1 << 20) {
                let bytes = r.block(*area, start, (end - start).min(1 << 20) as usize)?;
                for (i, entry) in bytes.chunks_exact(width as usize).enumerate() {
                    if i.is_multiple_of(4096) && stop() {
                        return Err(Error::Cancelled);
                    }
                    let cluster = (start / width) as u32 + i as u32;
                    if cluster < 2 {
                        continue;
                    }
                    let free = if width == 2 {
                        le16(entry, 0) == 0
                    } else {
                        le32(entry, 0) & 0x0fff_ffff == 0
                    };
                    if !free || cluster == self.root || !self.valid(cluster) {
                        let bit = (cluster - 2) as usize;
                        bits[bit / 8] |= 1 << (bit % 8);
                    }
                }
            }
        }
        Ok(())
    }

    pub fn link(&mut self, r: &mut Reader<'_>, c: u32) -> Result<u32> {
        if c >= self.count + 2 {
            return Err(Error::Bounds);
        }
        let n = u64::from(c);
        let pos = match self.part.format {
            Format::Fat12 => n + n / 2,
            Format::Fat16 => 2 * n,
            _ => 4 * n,
        };
        let at = pos / PAGE * PAGE;
        let p = (pos - at) as usize;
        let mut result = None;
        for (area, cache) in &mut self.copies {
            if cache.at != at || cache.data.is_empty() {
                let len = (area.length().checked_sub(at).ok_or(Error::Bounds)?).min(PAGE + 3);
                cache.data.resize(len as usize, 0);
                r.read(*area, at, &mut cache.data)?;
                cache.at = at;
            }
            let data = &cache.data;
            let val = match self.part.format {
                Format::Fat12 => u32::from(le16(data, p) >> ((c & 1) * 4)) & 0xfff,
                Format::Fat16 => u32::from(le16(data, p)),
                Format::Fat32 => le32(data, p) & 0xfffffff,
                _ => le32(data, p),
            };
            if result.replace(val).is_some_and(|a| a != val) {
                return Err(Error::InvalidTable);
            }
        }
        result.ok_or(Error::InvalidTable)
    }
    fn eoc(&self) -> u32 {
        match self.part.format {
            Format::Fat12 => 0xff8,
            Format::Fat16 => 0xfff8,
            Format::Fat32 => 0xffffff8,
            _ => 0xffffffff,
        }
    }

    // None means a chain-terminated directory. Never substitute guessed
    // contiguous data after following even one nonzero link.
    pub fn chain(
        &mut self,
        r: &mut Reader<'_>,
        start: u32,
        bytes: Option<u64>,
        contiguous: bool,
        deleted: bool,
    ) -> Result<Chain> {
        if bytes == Some(0) {
            if start != 0 || contiguous {
                return Err(Error::InvalidRecord);
            }
            return Ok(Chain {
                runs: vec![],
                method: "empty",
            });
        }
        let expected = bytes.map(|n| n.div_ceil(self.cluster));
        if !self.valid(start) || expected.is_some_and(|n| n > self.count as u64) {
            return Err(Error::Bounds);
        }
        let ex = self.part.format == Format::Exfat;
        let cleared = !ex && deleted && self.link(r, start)? == 0;
        if cleared || contiguous {
            let n = expected.unwrap_or(1) as u32;
            let end = start.checked_add(n).ok_or(Error::Overflow)?;
            if !self.valid(end - 1) {
                return Err(Error::Bounds);
            }
            for c in start..end {
                if c % 4096 == 0 {
                    r.checkpoint()?
                }
                if (cleared && self.link(r, c)? != 0) || (ex && self.allocated(c)? == deleted) {
                    return Err(Error::Overlap);
                }
            }
            return Ok(Chain {
                runs: vec![Run {
                    first: start,
                    count: n,
                }],
                method: if cleared {
                    "cleared_inferred"
                } else {
                    "no_fat_chain"
                },
            });
        }
        let mut runs: Vec<Run> = Vec::new();
        let mut seen = BTreeSet::new();
        let mut c = start;
        let mut n = 0;
        loop {
            if !self.valid(c) {
                return Err(Error::InvalidTable);
            }
            if n % 4096 == 0 {
                r.checkpoint()?
            }
            if n >= self.count as u64 || (bytes.is_none() && n * self.cluster >= DIRECTORY_BYTES) {
                return Err(Error::Limit);
            }
            if !self.bitmap.is_empty() && self.allocated(c)? == deleted {
                return Err(Error::Overlap);
            }
            if let Some(last) = runs.last_mut().filter(|last| last.first + last.count == c) {
                last.count += 1;
            } else {
                if !seen.insert(c) {
                    return Err(Error::Cycle);
                }
                if runs.len() >= MAX_FRAGMENTS {
                    return Err(Error::Limit);
                }
                runs.push(Run { first: c, count: 1 })
            }
            n += 1;
            let next = self.link(r, c)?;
            if next >= self.eoc() {
                if expected.is_some_and(|len| len != n) {
                    return Err(Error::InvalidTable);
                }
                break;
            }
            if expected == Some(n) || next == 0 {
                return Err(Error::InvalidTable);
            }
            c = next;
        }
        Ok(Chain {
            runs,
            method: if deleted {
                "retained_chain"
            } else {
                "allocated_chain"
            },
        })
    }

    pub fn read_chain(&self, r: &mut Reader<'_>, chain: &Chain, limit: u64) -> Result<Vec<u8>> {
        let n: u64 = chain
            .runs
            .iter()
            .map(|run| run.count as u64 * self.cluster)
            .sum();
        if n > limit {
            return Err(Error::Limit);
        }
        let mut data = vec![0; n as usize];
        let mut at = 0;
        for run in &chain.runs {
            let length = (run.count as u64 * self.cluster) as usize;
            let pos = self.offset(run.first)?;
            for (i, buf) in data[at..at + length].chunks_mut(1 << 20).enumerate() {
                r.read(self.heap, pos + ((i as u64) << 20), buf)?;
            }
            at += length;
        }
        Ok(data)
    }
}
