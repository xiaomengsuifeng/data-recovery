//! One allocation view and one read of each searchable byte. Signature
//! indexing is a barrier: validation jobs never hold a shared scan block.
mod guided;
mod office;
mod png;
mod signatures;
pub use office::excerpt;
pub use signatures::Index;

use crate::{Error, Format, Partition, Reader, Result, Source, allocation::Allocation, hex, jpeg};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{sync::Mutex, time::Instant};

#[derive(Debug, PartialEq, Eq, PartialOrd, Ord, Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Png,
    Jpeg,
    Docx,
    Xlsx,
}

pub const ALL: [Kind; 4] = [Kind::Png, Kind::Jpeg, Kind::Docx, Kind::Xlsx];

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Found {
    pub kind: Kind,
    pub size: u64,
    pub sha256: String,
    pub extents: Vec<[u64; 2]>,
    pub validation: &'static str,
    pub dimensions: Option<[u32; 2]>,
}

#[derive(Default, Debug, Serialize)]
pub struct Lane {
    pub name: &'static str,
    pub signatures: usize,
    pub checked: usize,
    pub ambiguous: u64,
    pub bounded_searches: u64,
    pub budget: u64,
    pub remaining: u64,
    pub validation_bytes: u64,
    pub reconstruction_bytes: u64,
    pub expanded_bytes: u64,
    pub reconstruction_s: f64,
    pub elapsed_s: f64,
    pub incomplete: Option<(&'static str, u64)>,
    #[serde(skip)]
    found: Vec<Found>,
    #[serde(skip)]
    jpeg_cache: jpeg::ReadCache,
    #[serde(skip)]
    png_buffer: Vec<u8>,
}

impl Lane {
    fn charge(&mut self, n: u64) -> Result<()> {
        self.remaining = self.remaining.checked_sub(n).ok_or(Error::Limit)?;
        Ok(())
    }
    fn read(&mut self, r: &mut Reader<'_>, at: u64, dst: &mut [u8], fragment: bool) -> Result<()> {
        self.charge(dst.len() as u64)?;
        r.read(r.root(), at, dst)?;
        if fragment {
            self.reconstruction_bytes += dst.len() as u64;
        } else {
            self.validation_bytes += dst.len() as u64;
        }
        Ok(())
    }
}

pub fn allocation(r: &mut Reader<'_>, part: &Partition) -> Result<Allocation> {
    match part.format {
        Format::Ntfs => crate::ntfs::allocation(r, part),
        _ => crate::fat::allocation(r, part),
    }
}

#[cfg(test)]
mod read_tests {
    use super::*;
    struct Memory(Vec<u8>);
    impl Source for Memory {
        fn size(&self) -> u64 {
            self.0.len() as u64
        }
        fn read_at(&mut self, at: u64, out: &mut [u8]) -> Result<usize> {
            out.copy_from_slice(&self.0[at as usize..][..out.len()]);
            Ok(out.len())
        }
    }
    #[test]
    fn ordinary_zip_is_rejected_without_reading_the_body() {
        let mut data = vec![0; 1 << 20];
        data[..4].copy_from_slice(b"PK\x03\x04");
        let cd = data.len() as u32;
        data.extend([0; 46]);
        let end = data.len() as u64;
        data.extend(b"PK\x05\x06\0\0\0\0\x01\0\x01\0\x2e\0\0\0");
        data.extend(cd.to_le_bytes());
        data.extend([0; 2]);
        let mut src = Memory(data);
        let run = 0..src.size();
        let mut r = Reader::new(&mut src, &|| false).unwrap();
        let mut lane = Lane {
            remaining: 2 << 20,
            ..Default::default()
        };
        assert!(
            office::probe(&mut r, &mut lane, &[0], end, &run)
                .unwrap()
                .is_none()
        );
        assert_eq!(lane.validation_bytes, 22 + 46);
    }
}

#[derive(Debug, Serialize)]
pub struct Report {
    pub searchable_bytes: u64,
    pub signature_bytes: u64,
    pub lanes: Vec<Lane>,
    pub candidates: Vec<Found>,
}

pub struct Settings<'a> {
    pub formats: &'a [Kind],
    pub reassemble: bool,
    pub threads: usize,
    pub limit: usize,
}

impl Settings<'_> {
    pub fn check(&self) -> Result<()> {
        if !(1..=3).contains(&self.threads)
            || !(1..=100_000).contains(&self.limit)
            || self.formats.is_empty()
            || !self.formats.is_sorted_by(|a, b| a < b)
        {
            return Err(Error::Limit);
        }
        Ok(())
    }
}

impl Index {
    fn photo(
        &self,
        r: &mut Reader<'_>,
        map: &Allocation,
        lane: &mut Lane,
        at: u64,
        end: u64,
        reconstruct: bool,
    ) -> Result<(Option<Found>, bool)> {
        let expected = self
            .deleted_lengths
            .get(&at)
            .filter(|e| {
                e.cleared && e.bytes > map.cluster && e.bytes <= jpeg::REASSEMBLY_BYTES as u64
            })
            .map(|e| e.bytes);
        let (item, stats, direct) = jpeg::probe(
            r,
            map,
            at..end,
            reconstruct,
            lane.remaining,
            expected,
            &mut lane.jpeg_cache,
        )?;
        lane.validation_bytes += direct;
        lane.reconstruction_bytes += lane.remaining - stats.budget_left - direct;
        lane.remaining = stats.budget_left;
        lane.ambiguous += stats.ambiguous_headers;
        lane.bounded_searches += stats.limited_searches;
        lane.reconstruction_s += stats.reconstruction_ns as f64 * 1e-9;
        if stats.budget_limit > 0 {
            return Err(Error::Limit);
        }
        if stats.invalid_prefix {
            return Err(Error::InvalidRecord);
        }
        Ok((
            item.map(|c| Found {
                kind: Kind::Jpeg,
                size: c.info.size as u64,
                sha256: c.info.sha256,
                extents: c.extents,
                validation: match c.info.validation {
                    jpeg::Validation::BaselineEntropy => "baseline_entropy",
                    jpeg::Validation::ProgressiveEntropy => "progressive_entropy",
                },
                dimensions: Some([c.info.width, c.info.height]),
            }),
            stats.metadata_join,
        ))
    }
}

// Keep only the actual read under the lock. Each worker has private parser
// state and a private budget, so scheduling cannot change another format.
struct Shared<'a, S>(&'a Mutex<&'a mut S>, u64);
impl<S: Source> Source for Shared<'_, S> {
    fn size(&self) -> u64 {
        self.1
    }
    fn read_at(&mut self, at: u64, dst: &mut [u8]) -> Result<usize> {
        self.0
            .lock()
            .map_err(|_| Error::EngineExit)?
            .read_at(at, dst)
    }
    fn read_checked(&mut self, at: u64, dst: &mut [u8], stop: &dyn Fn() -> bool) -> Result<usize> {
        let mut source = self.0.lock().map_err(|_| Error::EngineExit)?;
        if stop() {
            return Err(Error::Cancelled);
        }
        source.read_checked(at, dst, stop)
    }
}

impl Index {
    fn lane(
        &self,
        i: usize,
        r: &mut Reader<'_>,
        map: &Allocation,
        o: &Settings<'_>,
    ) -> Result<Lane> {
        let now = Instant::now();
        let area = map.area.length();
        let budget = match i {
            0 => 2 * area,
            1 => (2 * area).max(16 << 20),
            _ => 4 * area + (256 << 20),
        };
        let mut lane = Lane {
            name: ["png", "jpeg", "office"][i],
            signatures: self.hits[i].len(),
            budget,
            remaining: budget,
            ..Default::default()
        };
        let mut counts = [0usize; 4];
        let mut missed = Vec::new();
        let mut disputed = Vec::new();
        let mut runs = map.free_runs(map.area.start()..map.end(), r.cancelled);
        let mut run = 0..0;
        let markers = if i == 2 { &self.hits[3] } else { &self.hits[i] };
        for &at in markers {
            r.checkpoint()?;
            while at >= run.end {
                run = runs.next().ok_or(Error::InvalidSession)??;
            }
            if at < run.start {
                return Err(Error::InvalidSession);
            }
            lane.checked += 1;
            let mut metadata_join = false;
            let item = match i {
                0 => png::probe(r, map, &mut lane, at, run.end, o.reassemble),
                1 => self
                    .photo(r, map, &mut lane, at, run.end, o.reassemble)
                    .map(|(item, crossed)| {
                        metadata_join = crossed;
                        item
                    }),
                _ => office::probe(r, &mut lane, &self.hits[2], at, &run),
            };
            if i == 1
                && o.reassemble
                && let Ok(found) = &item
                && let Some(hint) = self.deleted_lengths.get(&at)
                && hint.bytes > map.cluster
                && hint.bytes <= jpeg::REASSEMBLY_BYTES as u64
            {
                if found
                    .as_ref()
                    .is_none_or(|f| f.size != hint.bytes && (f.extents.len() > 1 || hint.cleared))
                {
                    if hint.cleared {
                        missed.push((at, hint.bytes, None));
                    }
                    continue;
                }
                if hint.cleared
                    && found
                        .as_ref()
                        .is_some_and(|f| metadata_join || self.disputed_gap(f))
                {
                    disputed.push((at, hint.bytes, item?));
                    continue;
                }
            }
            let file = match item {
                Ok(Some(file)) if o.formats.contains(&file.kind) => file,
                Ok(_) | Err(Error::InvalidRecord) | Err(Error::BadCrc) => continue,
                Err(Error::Limit) => {
                    lane.incomplete = Some(("validation_budget", at));
                    break;
                }
                Err(e) => return Err(e),
            };
            let count = &mut counts[file.kind as usize];
            if *count == o.limit {
                lane.incomplete.get_or_insert(("candidate_limit", at));
                continue;
            }
            *count += 1;
            lane.found.push(file);
        }
        if i == 1 && o.reassemble {
            self.reject_shared_tails(&mut lane);
        }
        // All original attempts get first use of the existing read budget.
        missed.extend(disputed);
        if lane.incomplete.is_none() && !missed.is_empty() {
            let then = Instant::now();
            let claims =
                guided::Claims::from_files(lane.found.iter().filter(|f| self.claims_bytes(f)));
            let mut groups = Vec::new();
            let mut pending = 0;
            for (at, size, original) in missed {
                if lane.found.len() + groups.len() == o.limit {
                    lane.incomplete = Some(("candidate_limit", at));
                    break;
                }
                match guided::pair(r, map, &mut lane, at, size, &claims) {
                    Ok(mut choices) => {
                        if let Some(f) = original
                            && !claims.overlaps(&f.extents)
                            && !choices.iter().any(|other| other.sha256 == f.sha256)
                        {
                            choices.push(f);
                        }
                        if !choices.is_empty() {
                            pending += choices.len();
                            if pending > 100_000 {
                                lane.incomplete.get_or_insert(("candidate_limit", at));
                                break;
                            }
                            groups.push(choices);
                        }
                    }
                    Err(Error::JpegBudget) => {
                        lane.bounded_searches += 1;
                        lane.incomplete.get_or_insert(("jpeg_fragment_budget", at));
                    }
                    Err(Error::Limit) => {
                        lane.incomplete = Some(("validation_budget", at));
                        break;
                    }
                    Err(e) => return Err(e),
                }
            }
            guided::resolve(groups, &mut lane, r.cancelled)?;
            lane.reconstruction_s += then.elapsed().as_secs_f64();
        }
        if let Some(offset) = self.overflow_at[i..=if i == 2 { 3 } else { i }]
            .iter()
            .flatten()
            .min()
        {
            lane.incomplete.get_or_insert(("signature_limit", *offset));
        }
        lane.jpeg_cache = jpeg::ReadCache::default();
        lane.elapsed_s = now.elapsed().as_secs_f64();
        Ok(lane)
    }

    pub fn validate<S: Source + Send>(
        &self,
        source: &mut S,
        map: &Allocation,
        o: &Settings<'_>,
        stop: &(dyn Fn() -> bool + Sync),
    ) -> Result<Report> {
        o.check()?;
        let searchable_bytes = map.free_bytes();
        if self.signature_bytes != searchable_bytes {
            return Err(Error::InvalidSession);
        }
        let size = source.size();
        let source = Mutex::new(source);
        let mut lanes = vec![];
        let indices: Vec<_> = (0..3)
            .filter(|&i| match i {
                0 => o.formats.contains(&Kind::Png),
                1 => o.formats.contains(&Kind::Jpeg),
                _ => o
                    .formats
                    .iter()
                    .any(|k| matches!(k, Kind::Docx | Kind::Xlsx)),
            })
            .collect();
        let work = |i| {
            let mut view = Shared(&source, size);
            self.lane(i, &mut Reader::new(&mut view, stop)?, map, o)
        };
        for batch in indices.chunks(o.threads) {
            if let [one] = batch {
                lanes.push(work(*one)?);
                continue;
            }
            std::thread::scope(|scope| -> Result<()> {
                let mut handles = Vec::with_capacity(batch.len());
                // Clone only verified read handles, before any lane starts I/O.
                // Generic sources that cannot fork retain serialized reads.
                let mut readers = Vec::with_capacity(batch.len());
                readers.push(None);
                for _ in 1..batch.len() {
                    readers.push(source.lock().map_err(|_| Error::Io)?.independent_reader()?);
                }
                for (&i, reader) in batch.iter().zip(readers) {
                    handles.push(scope.spawn(move || match reader {
                        Some(mut owned) => {
                            self.lane(i, &mut Reader::new(&mut owned, stop)?, map, o)
                        }
                        None => work(i),
                    }));
                }
                for h in handles {
                    lanes.push(h.join().map_err(|_| Error::EngineExit)??);
                }
                Ok(())
            })?;
        }
        if stop() {
            return Err(Error::Cancelled);
        }
        let mut candidates: Vec<_> = lanes
            .iter_mut()
            .flat_map(|l| std::mem::take(&mut l.found))
            .collect();
        candidates.sort_by_key(|f| (f.extents[0][0], f.kind));
        Ok(Report {
            searchable_bytes,
            signature_bytes: self.signature_bytes,
            lanes,
            candidates,
        })
    }
}

pub fn extract(
    r: &mut Reader<'_>,
    map: &Allocation,
    file: &Found,
    mut write: impl FnMut(&[u8]) -> Result<()>,
) -> Result<String> {
    let mut total = 0u64;
    let mut digest = Sha256::new();
    for &[start, len] in &file.extents {
        let end = start.checked_add(len).ok_or(Error::Overflow)?;
        if map.free_runs(start..end, r.cancelled).next().transpose()? != Some(start..end) {
            return Err(Error::MissingRange);
        }
        let mut at = start;
        while at < end {
            let n = (end - at).min(64 << 10);
            let buf = r.block(r.root(), at, n as usize)?;
            digest.update(buf);
            write(buf)?;
            total = total.checked_add(n).ok_or(Error::Overflow)?;
            at += n;
        }
    }
    let actual = hex(&digest.finalize());
    if file.size != total || file.sha256 != actual {
        return Err(Error::SourceChanged);
    }
    Ok(actual)
}
