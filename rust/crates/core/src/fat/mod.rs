//! File-only FAT directory traversal. No external tools or source writes.
//! A quick scan keeps its caches, visited ranges and evidence for expansion.
mod exfat;
mod legacy;
mod table;

use crate::{Error, Format, Partition, Reader, Result};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::time::Instant;
use table::{Chain, DIRECTORY_BYTES, Volume};

pub(crate) fn allocation(
    r: &mut Reader<'_>,
    part: &Partition,
) -> Result<crate::allocation::Allocation> {
    let mut v = Volume::new(r, part.clone())?;
    if part.format == Format::Exfat {
        let chain = v.chain(r, v.root, None, false, false)?;
        let bytes = v.read_chain(r, &chain, DIRECTORY_BYTES)?;
        v.system_files(r, &bytes, &mut chain.clusters().collect())?;
        return crate::allocation::Allocation::new(v.heap, v.cluster, v.bitmap);
    }
    volume_allocation(r, &mut v)
}

fn volume_allocation(r: &mut Reader<'_>, v: &mut Volume) -> Result<crate::allocation::Allocation> {
    let bits = if v.part.format == Format::Exfat {
        std::mem::take(&mut v.bitmap)
    } else {
        crate::allocation::bitmap_capacity(v.count.into())?;
        let mut bits = vec![0u8; (v.count as usize).div_ceil(8)];
        if matches!(v.part.format, Format::Fat16 | Format::Fat32) {
            v.mark_allocated(r, &mut bits)?;
        } else {
            for i in 0..v.count {
                if i.is_multiple_of(4096) {
                    r.checkpoint()?;
                }
                // On mirrored media a disagreement is never evidence of free space.
                match v.link(r, i + 2) {
                    Ok(0) if v.valid(i + 2) && i + 2 != v.root => continue,
                    Ok(_) | Err(Error::InvalidTable) => (),
                    Err(e) => return Err(e),
                }
                bits[i as usize / 8] |= 1 << (i % 8);
            }
        }
        r.checkpoint()?;
        bits
    };
    crate::allocation::Allocation::new(v.heap, v.cluster, bits)
}

fn unicode(units: &[u16]) -> Result<String> {
    if !(1..=255).contains(&units.len()) || units.contains(&0xffff) {
        return Err(Error::InvalidRecord);
    }
    let value = String::from_utf16(units).map_err(|_| Error::InvalidRecord)?;
    if matches!(&value[..], "." | "..")
        || value
            .chars()
            .any(|c| c.is_control() || "\"*/:<>?\\|".contains(c))
    {
        return Err(Error::InvalidRecord);
    }
    Ok(value)
}

struct Item {
    first: u32,
    deleted: bool,
    is_dir: bool,
    name: Option<String>,
    size: u64,
    short: Option<[u8; 11]>,
    contiguous: bool,
}

struct Pending {
    item: Item,
    path: Option<String>,
    parent: u32,
    slot: u64,
    orphan: bool,
    deleted: bool,
}

#[derive(Debug)]
pub struct Found {
    pub parent: u32,
    pub slot: u64,
    pub orphan: bool,
    pub deleted_entry: bool,
    pub name: Option<String>,
    pub path: Option<String>,
    pub short: Option<[u8; 11]>,
    pub size: u64,
    pub chain: Chain,
}

impl Found {
    pub fn name_str(&self) -> Option<&str> {
        self.name
            .as_deref()
            .or_else(|| self.path.as_deref().and_then(|p| p.rsplit('/').next()))
    }
}

impl Serialize for Found {
    fn serialize<S: serde::Serializer>(&self, s: S) -> std::result::Result<S::Ok, S::Error> {
        use serde::ser::SerializeStruct;
        let mut st = s.serialize_struct("Found", 9)?;
        st.serialize_field("parent", &self.parent)?;
        st.serialize_field("slot", &self.slot)?;
        st.serialize_field("orphan", &self.orphan)?;
        st.serialize_field("deleted_entry", &self.deleted_entry)?;
        st.serialize_field("name", &self.name_str())?;
        st.serialize_field("path", &self.path)?;
        st.serialize_field("short", &self.short)?;
        st.serialize_field("size", &self.size)?;
        st.serialize_field("chain", &self.chain)?;
        st.end()
    }
}

#[derive(Default, Debug, Serialize)]
pub struct Traversal {
    pub complete: bool,
    pub orphan_searched: bool,
    pub orphan_clusters: u64,
    pub directories: u64,
    pub failed: u64,
    pub duplicates: u64,
    pub unvisited: u64,
    pub budget_reached: bool,
    pub rejected: u64,
    pub reused: u64,
    pub invalid_records: u64,
    pub initial_s: f64,
    pub additional_s: f64,
    pub orphan_s: f64,
    pub issues: Vec<(u32, u64, Error)>,
}

impl Traversal {
    fn note(&mut self, parent: u32, slot: u64, error: Error) {
        if self.issues.len() < 256 {
            self.issues.push((parent, slot, error))
        }
    }
    fn finish(&mut self, pending: usize) {
        self.unvisited += pending as u64;
        self.complete = self.unvisited == 0
            && self.failed == 0
            && !self.budget_reached
            && self.invalid_records == 0;
    }
}

#[derive(Clone, Copy)]
pub struct Limits {
    pub directories: u64,
    pub candidates: u64,
}

// Non-overlapping half-open ranges, independent of file size.
#[derive(Default)]
struct Owned(BTreeMap<u32, u32>);
impl Owned {
    fn covers(&self, mut first: u32, end: u32) -> bool {
        while first < end {
            let Some((_, &last)) = self.0.range(..=first).next_back() else {
                return false;
            };
            if last <= first {
                return false;
            }
            first = last;
        }
        true
    }
    fn overlaps(&self, first: u32, end: u32) -> bool {
        self.0
            .range(..end)
            .next_back()
            .is_some_and(|(_, last)| *last > first)
    }
    fn claim(&mut self, chain: &Chain) -> Result<()> {
        if chain
            .runs
            .iter()
            .any(|run| self.overlaps(run.first, run.first + run.count))
        {
            return Err(Error::Overlap);
        }
        for run in &chain.runs {
            self.0.insert(run.first, run.first + run.count);
        }
        Ok(())
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct DeletedLength {
    pub bytes: u64,
    pub cleared: bool,
    pub path: Option<String>,
}

pub struct Catalog {
    volume: Volume,
    limits: Limits,
    stats: Traversal,
    visited: BTreeSet<u32>,
    directories: Vec<u32>,
    failed: Vec<u32>,
    owned: Owned,
    live: VecDeque<Pending>,
    deleted: VecDeque<Pending>,
    pending: Vec<Pending>,
    files: Vec<Found>,
    deleted_lengths: Option<BTreeMap<u64, DeletedLength>>,
}

impl Catalog {
    /// Complete the native task's traversal. Subsequent extraction only
    /// needs file extents and the volume geometry.
    pub fn finish_scan(
        &mut self,
        r: &mut Reader<'_>,
        carve: bool,
    ) -> Result<Option<crate::allocation::Allocation>> {
        let allocation = carve
            .then(|| volume_allocation(r, &mut self.volume))
            .transpose()?;
        self.visited.clear();
        self.owned.0.clear();
        self.directories = Vec::new();
        self.failed = Vec::new();
        self.live = VecDeque::new();
        self.deleted = VecDeque::new();
        self.pending = Vec::new();
        self.volume.upcase = Vec::new();
        self.volume.bitmap = Vec::new();
        self.volume.release_pages();
        Ok(allocation)
    }
    /// Evidence for content search only. An absent chain cannot prove a path.
    pub fn take_deleted_lengths(&mut self) -> BTreeMap<u64, DeletedLength> {
        self.deleted_lengths.take().unwrap_or_default()
    }
    /// Once candidates own the original names, extraction only needs the chains.
    pub fn files_mut(&mut self) -> &mut [Found] {
        &mut self.files
    }
    pub fn files(&self) -> &[Found] {
        &self.files
    }
    pub fn directories(&self) -> &[u32] {
        &self.directories
    }
    pub fn failed_directories(&self) -> &[u32] {
        &self.failed
    }
    pub fn pending_directories(&self) -> Vec<u32> {
        self.live
            .iter()
            .chain(&self.deleted)
            .map(|entry| entry.item.first)
            .collect()
    }
    pub fn traversal(&self) -> &Traversal {
        &self.stats
    }
    pub fn part(&self) -> &Partition {
        &self.volume.part
    }
    pub fn active(&self) -> u8 {
        self.volume.active
    }
    pub fn mirrored(&self) -> bool {
        self.volume.mirrored
    }
    pub fn backup(&self) -> u16 {
        self.volume.backup
    }
    pub fn cluster_bytes(&self) -> u64 {
        self.volume.cluster
    }

    pub fn quick(r: &mut Reader<'_>, part: Partition, limits: Limits) -> Result<Self> {
        Self::quick_with_lengths(r, part, limits, false)
    }

    pub fn quick_with_lengths(
        r: &mut Reader<'_>,
        part: Partition,
        limits: Limits,
        collect: bool,
    ) -> Result<Self> {
        let start = Instant::now();
        let mut volume = Volume::new(r, part)?;
        let mut visited = BTreeSet::new();
        let root = volume.root;
        let bytes = if let Some(fixed) = volume.fixed {
            let mut bytes = vec![0; fixed.length() as usize];
            r.read(fixed, 0, &mut bytes)?;
            bytes
        } else {
            let chain = volume.chain(r, root, None, false, false)?;
            visited.extend(chain.clusters());
            volume.read_chain(r, &chain, DIRECTORY_BYTES)?
        };
        if volume.part.format == Format::Exfat {
            volume.system_files(r, &bytes, &mut visited)?
        }
        let owned = Owned(visited.iter().map(|&c| (c, c + 1)).collect());
        let mut catalog = Self {
            volume,
            limits,
            stats: Traversal::default(),
            directories: vec![root],
            failed: vec![],
            visited,
            owned,
            live: VecDeque::new(),
            deleted: VecDeque::new(),
            pending: vec![],
            files: vec![],
            deleted_lengths: collect.then(BTreeMap::new),
        };
        catalog.parse_dir(r, &bytes, root, Some(""), false, false)?;
        catalog.stats.initial_s = start.elapsed().as_secs_f64();
        let start = Instant::now();
        catalog.walk(r)?;
        catalog.resolve(r)?;
        catalog.stats.additional_s = start.elapsed().as_secs_f64();
        catalog
            .stats
            .finish(catalog.live.len() + catalog.deleted.len());
        Ok(catalog)
    }

    fn accept(&mut self, r: &mut Reader<'_>, p: Pending) -> Result<()> {
        if p.item.is_dir {
            if self.live.len() + self.deleted.len() >= 1_000_000 {
                self.stats.unvisited += 1;
                self.stats.budget_reached = true;
            } else if p.deleted {
                self.deleted.push_back(p)
            } else {
                self.live.push_back(p)
            }
        } else if !p.deleted {
            // Live names are never results. Reserve their extents before
            // following deleted directory links or accepting residual files.
            match self
                .volume
                .chain(r, p.item.first, Some(p.item.size), p.item.contiguous, false)
                .and_then(|c| self.owned.claim(&c))
            {
                Ok(()) => (),
                Err(err) => {
                    r.checkpoint()?;
                    self.stats.invalid_records += 1;
                    self.stats.note(p.parent, p.slot, err);
                }
            }
        } else if (self.pending.len() + self.files.len()) as u64 >= self.limits.candidates {
            self.stats.budget_reached = true
        } else {
            self.pending.push(p)
        }
        Ok(())
    }

    fn parse_dir(
        &mut self,
        r: &mut Reader<'_>,
        data: &[u8],
        parent: u32,
        path: Option<&str>,
        deleted: bool,
        orphan: bool,
    ) -> Result<()> {
        let ex = self.volume.part.format == Format::Exfat;
        let mut i = 0;
        let mut start = 0;
        while i + 32 <= data.len() && !self.stats.budget_reached {
            if i % 4096 == 0 {
                r.checkpoint()?
            }
            let b = &data[i..i + 32];
            if b[0] == 0 {
                break;
            }
            let slot = i as u64 / 32;
            i += 32;
            let result = if ex {
                if !matches!(b[0], 5 | 133) {
                    continue;
                }
                exfat::parse(&data[i - 32..], &self.volume.upcase).map(|(item, len)| {
                    i += len - 32;
                    item
                })
            } else {
                if b[11] == 15 {
                    if b[0] & 64 != 0 && b[0] != 229 {
                        start = i - 32;
                    }
                    continue;
                }
                let lfns = &data[start..i - 32];
                start = i;
                if b[11] & 8 != 0 || &b[..11] == b".          " || &b[..11] == b"..         " {
                    continue;
                }
                legacy::parse(b, lfns, self.volume.part.format, orphan)
            };
            match result {
                Ok(mut item) => {
                    let joined = path
                        .zip(item.name.as_deref())
                        .map(|(a, b)| format!("{a}/{b}"));
                    if joined.is_some() {
                        // Avoid duplicating the filename in both `name` and `path`.
                        item.name = None;
                    } else if self.volume.part.format == Format::Fat32
                        && !orphan
                        && !item.is_dir
                        && item.deleted
                        && item.name.is_none()
                    {
                        // A partial short name must never be joined into an original path.
                        item.name = legacy::deleted_alias_hint(b);
                    }
                    if joined.as_ref().is_some_and(|v| v.len() > 32768) {
                        return Err(Error::Limit);
                    }
                    self.accept(
                        r,
                        Pending {
                            deleted: deleted || item.deleted,
                            item,
                            path: joined,
                            parent,
                            slot,
                            orphan,
                        },
                    )?
                }
                Err(error) => {
                    self.stats.invalid_records += 1;
                    self.stats.note(parent, slot, error)
                }
            }
        }
        Ok(())
    }

    // Sweep unclaimed clusters in bounded sequential chunks. Keep an overlap
    // for sets spanning cluster boundaries. Never promote an orphan's name
    // to an absolute path, or infer linkage through a used cluster.
    pub fn expand(&mut self, r: &mut Reader<'_>) -> Result<()> {
        if self.stats.orphan_searched || !self.stats.complete {
            return Err(Error::InvalidSession);
        }
        let start = Instant::now();
        for f in &self.files {
            for run in &f.chain.runs {
                self.owned.cover(run.first, run.first + run.count);
            }
        }
        let cluster = self.volume.cluster as usize;
        let end = self.volume.count + 2;
        let mut c = 2;
        let mut skip = 0usize;
        let mut bytes = vec![0; cluster.max(2 << 20) + 2 * cluster.min(1024)];
        while c < end && !self.stats.budget_reached {
            let n = (end - c).min(((2 << 20) / cluster).max(1) as u32);
            r.checkpoint()?;
            if skip == 0
                && (self.owned.covers(c, c + n)
                    || (self.volume.part.format == Format::Exfat
                        && self.volume.all_allocated(c, n)?))
            {
                c += n;
                continue;
            }
            let len =
                ((end - c) as usize * cluster).min(n as usize * cluster + 2 * cluster.min(1024));
            // Speculative free-space reads are still checked against the
            // sealed image. Only parsed records become preview dependencies.
            bytes[..len].copy_from_slice(r.checked_block(
                self.volume.heap,
                self.volume.offset(c)?,
                len,
                false,
            )?);
            for i in 0..n {
                let first = c + i;
                if !self.available(first)? {
                    skip = skip.saturating_sub(cluster);
                    continue;
                }
                let at = i as usize * cluster;
                self.stats.orphan_clusters += 1;
                skip = self.orphan(r, first, &bytes[at..len.min(at + cluster + 1024)], skip)?;
                if self.stats.budget_reached {
                    break;
                }
            }
            c += n
        }
        self.resolve(r)?;
        self.stats.orphan_s = start.elapsed().as_secs_f64();
        self.stats.orphan_searched = c == end && !self.stats.budget_reached;
        self.stats.finish(self.live.len() + self.deleted.len());
        Ok(())
    }

    fn available(&self, c: u32) -> Result<bool> {
        Ok(!self.owned.overlaps(c, c + 1)
            && (self.volume.part.format != Format::Exfat || !self.volume.allocated(c)?))
    }

    fn orphan(
        &mut self,
        r: &mut Reader<'_>,
        parent: u32,
        data: &[u8],
        mut i: usize,
    ) -> Result<usize> {
        let cluster = self.volume.cluster as usize;
        let ex = self.volume.part.format == Format::Exfat;
        while i < cluster && !self.stats.budget_reached {
            if i.is_multiple_of(65536) {
                r.checkpoint()?
            }
            let pos = i;
            i += 32;
            let b = &data[pos..];
            let (item, len) = if ex {
                if b[0] != 5 {
                    continue;
                }
                let Ok(parsed) = exfat::parse(b, &self.volume.upcase) else {
                    continue;
                };
                parsed
            } else {
                if b[0] != 229 || (b[11] != 15 && !legacy::orphan_alias(b)) {
                    continue;
                }
                let n = b
                    .as_chunks::<32>()
                    .0
                    .iter()
                    .take(21)
                    .take_while(|s| s[0] == 229 && s[11] == 15)
                    .count();
                if n > 20 || b.len() < (n + 1) * 32 || b[n * 32] != 229 {
                    continue;
                }
                let Ok(item) =
                    legacy::parse(&b[n * 32..], &b[..n * 32], self.volume.part.format, true)
                else {
                    continue;
                };
                if n > 0 && item.name.is_none() {
                    continue;
                }
                (item, (n + 1) * 32)
            };
            let mut free = true;
            for j in 1..=(pos + len - 1) / cluster {
                free &= self.available(parent + j as u32)?
            }
            if !free {
                continue;
            }
            let at = self.volume.offset(parent)? + pos as u64;
            r.source.dependency(self.volume.heap.sub(at, len as u64)?);
            // Never follow a back-link into an already parsed orphan block.
            self.owned.cover(parent, parent + 1);
            i = pos + len;
            self.accept(
                r,
                Pending {
                    item,
                    path: None,
                    parent,
                    slot: pos as u64 / 32,
                    orphan: true,
                    deleted: true,
                },
            )?;
            self.walk(r)?;
        }
        // A deleted long name can occupy up to 21 slots. Its continuation
        // does not start a new LFN, even across a read-buffer boundary.
        Ok(i.saturating_sub(cluster))
    }

    pub fn extract(
        &self,
        r: &mut Reader<'_>,
        index: usize,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<()> {
        let file = self.files.get(index).ok_or(Error::InvalidSelection)?;
        let mut remaining = file.size;
        let mut buf = vec![0; remaining.min(1 << 20) as usize];
        for run in &file.chain.runs {
            let mut at = self.volume.offset(run.first)?;
            let mut len = remaining.min(run.count as u64 * self.volume.cluster);
            while len > 0 {
                let n = len.min(buf.len() as u64) as usize;
                r.read(self.volume.heap, at, &mut buf[..n])?;
                write(&buf[..n])?;
                remaining -= n as u64;
                len -= n as u64;
                at += n as u64;
            }
        }
        if remaining != 0 {
            return Err(Error::Truncated);
        }
        Ok(())
    }
}

impl Owned {
    fn cover(&mut self, mut first: u32, mut end: u32) {
        while let Some((&start, &stop)) = self.0.range(..end).next_back() {
            if stop <= first {
                break;
            }
            self.0.remove(&start);
            first = first.min(start);
            end = end.max(stop);
        }
        self.0.insert(first, end);
    }
}

impl Catalog {
    fn walk(&mut self, r: &mut Reader<'_>) -> Result<()> {
        while !self.stats.budget_reached {
            let Some(p) = self.live.pop_front().or_else(|| self.deleted.pop_front()) else {
                break;
            };
            r.checkpoint()?;
            let c = p.item.first;
            if self.visited.contains(&c) {
                self.stats.duplicates += 1;
                self.stats.note(p.parent, p.slot, Error::Cycle);
                continue;
            }
            if self.stats.directories + self.stats.failed >= self.limits.directories {
                if p.deleted {
                    self.deleted.push_front(p)
                } else {
                    self.live.push_front(p)
                }
                self.stats.budget_reached = true;
                break;
            }
            let length = (self.volume.part.format == Format::Exfat).then_some(p.item.size);
            let data = (|| {
                if !p.item.size.is_multiple_of(self.volume.cluster) || p.item.size > DIRECTORY_BYTES
                {
                    return Err(Error::InvalidRecord);
                }
                let chain = self
                    .volume
                    .chain(r, c, length, p.item.contiguous, p.deleted)?;
                if self.volume.part.format == Format::Fat32 && p.item.size != 0 {
                    // A residual size can corroborate the chain, never extend it.
                    // A cleared directory has evidence for just its first cluster.
                    let clusters: u64 = chain.runs.iter().map(|run| u64::from(run.count)).sum();
                    if clusters * self.volume.cluster != p.item.size {
                        return Err(Error::InvalidRecord);
                    }
                    if self.owned.overlaps(c, c + 1) {
                        return Err(Error::Overlap);
                    }
                    let header = r.block(self.volume.heap, self.volume.offset(c)?, 64)?;
                    let parent = if p.parent == self.volume.root {
                        0
                    } else {
                        p.parent
                    };
                    if !legacy::directory_links(header, c, parent) {
                        return Err(Error::InvalidRecord);
                    }
                }
                self.owned.claim(&chain)?;
                self.visited.extend(chain.clusters());
                self.volume.read_chain(r, &chain, DIRECTORY_BYTES)
            })();
            match data {
                Ok(data) => {
                    self.stats.directories += 1;
                    self.directories.push(c);
                    self.parse_dir(r, &data, c, p.path.as_deref(), p.deleted, p.orphan)?
                }
                Err(e) => {
                    r.checkpoint()?;
                    if p.deleted && e == Error::Overlap {
                        self.stats.reused += 1
                    } else {
                        self.failed.push(c);
                        self.stats.failed += 1
                    }
                    self.stats.note(p.parent, p.slot, e)
                }
            }
        }
        Ok(())
    }

    fn resolve(&mut self, r: &mut Reader<'_>) -> Result<()> {
        let pending = std::mem::take(&mut self.pending);
        self.files.reserve_exact(pending.len());
        for p in pending {
            r.checkpoint()?;
            let item = p.item;
            let chain = self
                .volume
                .chain(r, item.first, Some(item.size), item.contiguous, true)
                .and_then(|c| {
                    if c.runs
                        .iter()
                        .any(|run| self.owned.overlaps(run.first, run.first + run.count))
                    {
                        Err(Error::Overlap)
                    } else {
                        Ok(c)
                    }
                });
            if let Some(lengths) = &mut self.deleted_lengths {
                let v = &mut self.volume;
                // A retained chain can disprove a mismatched content join.
                // Only a cleared first link permits an additional search.
                if v.part.format == Format::Exfat
                    && item.deleted
                    && !p.orphan
                    && v.valid(item.first)
                    && (chain.is_ok()
                        || (matches!(chain, Err(Error::InvalidTable))
                            && !v.allocated(item.first)?
                            && v.link(r, item.first)? == 0))
                {
                    let at = v.heap.start() + v.offset(item.first)?;
                    lengths
                        .entry(at)
                        .and_modify(|hint| hint.bytes = 0)
                        .or_insert(DeletedLength {
                            // A competing contiguous record also rules out a
                            // unique association at this first cluster.
                            bytes: if item.contiguous { 0 } else { item.size },
                            cleared: chain.is_err(),
                            path: if chain.is_err() { p.path.clone() } else { None },
                        });
                }
            }
            match chain {
                Ok(chain) => self.files.push(Found {
                    parent: p.parent,
                    slot: p.slot,
                    orphan: p.orphan,
                    deleted_entry: item.deleted,
                    name: item.name,
                    path: p.path,
                    short: item.short,
                    size: item.size,
                    chain,
                }),
                Err(e) => {
                    r.checkpoint()?;
                    self.stats.rejected += 1;
                    if e == Error::Overlap {
                        self.stats.reused += 1
                    }
                    self.stats.note(p.parent, p.slot, e)
                }
            }
        }
        Ok(())
    }
}
