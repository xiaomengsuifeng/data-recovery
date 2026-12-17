#[cfg(test)]
use super::inspect;
use super::{CHECK_BYTES, Info, MAX_BYTES, REASSEMBLY_BYTES, Reject, entropy::Decoder, markers};
use crate::{Error, Reader, Result, allocation::Allocation};
use serde::Serialize;
use std::{collections::BTreeMap, time::Instant};

#[cfg(test)]
const BLOCK: usize = 1 << 20;
const RADIUS: u64 = 4 << 20;
const ORDERED: u64 = 32 << 20;
const MAX_HEADS: usize = 8;
const MAX_TAILS: usize = 128;
const MAX_SPANS: usize = 32;
#[cfg(test)]
const MAX_CHECKS: u64 = 100_000;
const CAP: u64 = REASSEMBLY_BYTES as u64;

#[derive(Debug, Serialize)]
pub struct Candidate {
    pub info: Info,
    pub extents: Vec<[u64; 2]>,
}

impl Candidate {
    fn trimmed(info: Info, mut extents: Vec<[u64; 2]>) -> Self {
        let mut left = info.size as u64;
        for [_, len] in &mut extents {
            *len = (*len).min(left);
            left -= *len;
        }
        extents.retain(|s| s[1] > 0);
        Self { info, extents }
    }

    fn disjoint(&self) -> bool {
        let mut spans = self.extents.clone();
        spans.sort_unstable();
        spans
            .windows(2)
            .all(|pair| pair[0][0] + pair[0][1] <= pair[1][0])
    }
}

#[derive(Debug, Default, Serialize)]
pub struct Attempts {
    pub attempts: u64,
    pub valid: u64,
    pub rejected: BTreeMap<Reject, u64>,
    pub validation_ns: u128,
}

#[derive(Default, Debug, Serialize)]
pub struct Report {
    #[serde(skip)]
    pub candidates: Vec<Candidate>,
    #[serde(skip)]
    pub(crate) invalid_prefix: bool,
    #[serde(skip)]
    pub(crate) metadata_join: bool,
    pub signature_checks: u64,
    pub limited_searches: u64,
    pub tail_limit: u64,
    pub budget_limit: u64,
    pub ambiguous_headers: u64,
    pub overlap_rejections: u64,
    pub single_span_rejections: u64,
    pub tail_starts: u64,
    pub max_heads_tried: usize,
    pub signature_bytes: u64,
    pub signature_read_ns: u128,
    pub validation_budget: u64,
    pub budget_left: u64,
    pub validation_read_ns: u128,
    pub reconstruction_ns: u128,
    pub contiguous: Attempts,
    pub ordered: Attempts,
    pub pairs: Attempts,
    pub entropy_calls: u64,
    pub entropy_decodes: u64,
    pub exact_hits: u64,
    pub prefix_hits: u64,
    pub reused_mcus: u64,
    pub decoded_mcus: u64,
}

struct Search<'a, 'b> {
    reader: &'a mut Reader<'b>,
    map: &'a Allocation,
    cache: Option<&'a mut ReadCache>,
    decoder: Decoder,
    report: Report,
    expected: Option<u64>,
}

/// Only exact ranges already read from this lane's free runs may be reused.
/// Never read ahead into allocated bytes. Extraction still rereads the source.
#[derive(Default, Debug)]
pub(crate) struct ReadCache {
    spans: BTreeMap<u64, (u64, Vec<u8>)>,
    recent: BTreeMap<u64, u64>,
    tick: u64,
    bytes: usize,
}

impl ReadCache {
    pub fn read(
        &mut self,
        r: &mut Reader<'_>,
        mut at: u64,
        mut dst: &mut [u8],
        left: &mut u64,
    ) -> Result<()> {
        while !dst.is_empty() {
            r.checkpoint()?;
            self.tick += 1;
            let n = if let Some((&start, (age, b))) = self.spans.range_mut(..=at).next_back()
                && at - start < b.len() as u64
            {
                self.recent.remove(age);
                *age = self.tick;
                self.recent.insert(self.tick, start);
                let part = &b[(at - start) as usize..];
                let n = part.len().min(dst.len());
                dst[..n].copy_from_slice(&part[..n]);
                n
            } else {
                // Never widen a read beyond the caller's checked free run.
                // Split only at the next cached span or 64 KiB page boundary.
                let page = CHECK_BYTES - at as usize % CHECK_BYTES;
                let end = at + dst.len().min(page) as u64;
                let n = (self.spans.range(at..end).next().map_or(end, |(&p, _)| p) - at) as usize;
                *left = left.checked_sub(n as u64).ok_or(Error::JpegBudget)?;
                r.read(r.root(), at, &mut dst[..n])?;
                if n > 2 {
                    while self.bytes + n > 32 << 20 || self.spans.len() >= 1024 {
                        let (_, oldest) = self.recent.pop_first().unwrap();
                        self.bytes -= self.spans.remove(&oldest).unwrap().1.len();
                    }
                    self.spans.insert(at, (self.tick, dst[..n].to_vec()));
                    self.recent.insert(self.tick, at);
                    self.bytes += n;
                }
                n
            };
            at += n as u64;
            dst = &mut dst[n..];
        }
        Ok(())
    }
}

fn attempt(
    decoder: &mut Decoder,
    stats: &mut Attempts,
    data: &[u8],
    stop: &dyn Fn() -> bool,
) -> Result<std::result::Result<Info, Reject>> {
    let now = Instant::now();
    let result = markers::parse(data, false, decoder, stop);
    stats.validation_ns += now.elapsed().as_nanos();
    stats.attempts += 1;
    match &result {
        Err(Reject::Cancelled) => return Err(Error::Cancelled),
        Err(e) => *stats.rejected.entry(*e).or_default() += 1,
        Ok(_) => stats.valid += 1,
    }
    Ok(result)
}

fn append(reader: &mut Reader<'_>, at: u64, n: usize, dst: &mut Vec<u8>) -> Result<()> {
    let old = dst.len();
    dst.resize(old + n, 0);
    for (i, chunk) in dst[old..].chunks_mut(CHECK_BYTES).enumerate() {
        reader.read(reader.root(), at + (i * CHECK_BYTES) as u64, chunk)?;
    }
    Ok(())
}

impl Search<'_, '_> {
    fn read(&mut self, at: u64, len: u64, dst: &mut Vec<u8>) -> Result<()> {
        let now = Instant::now();
        if let Some(cache) = self.cache.as_mut() {
            let first = dst.len();
            dst.resize(first + len as usize, 0);
            cache.read(
                self.reader,
                at,
                &mut dst[first..],
                &mut self.report.budget_left,
            )?;
            self.report.validation_read_ns += now.elapsed().as_nanos();
            return Ok(());
        }
        self.report.budget_left = self
            .report
            .budget_left
            .checked_sub(len)
            .ok_or(Error::JpegBudget)?;
        append(self.reader, at, len as usize, dst)?;
        self.report.validation_read_ns += now.elapsed().as_nanos();
        Ok(())
    }

    fn continuous(&mut self, start: u64, end: u64) -> Result<Option<Candidate>> {
        let max = (end - start).min(MAX_BYTES as u64);
        let mut len = max.min(CHECK_BYTES as u64);
        let mut data = Vec::new();
        loop {
            if self.cache.is_none() {
                data.clear();
            }
            let used = data.len() as u64;
            self.read(start + used, len - used, &mut data)?;
            match attempt(
                &mut self.decoder,
                &mut self.report.contiguous,
                &data,
                self.reader.cancelled,
            )? {
                Ok(info) => {
                    return Ok(Some(Candidate {
                        extents: vec![[start, info.size as u64]],
                        info,
                    }));
                }
                Err(Reject::Incomplete) if len < max => len = (len * 2).min(max),
                Err(reason) => {
                    // No cluster-aligned continuation can repair a syntax
                    // error already present before the first possible cut.
                    if self.cache.is_some() {
                        let left =
                            self.map.cluster - (start - self.map.area.start()) % self.map.cluster;
                        let n = data.len().min(left as usize);
                        if self.decoder.examined <= n
                            && matches!(
                                reason,
                                Reject::Marker | Reject::Table | Reject::Scan | Reject::Frame
                            )
                        {
                            self.report.invalid_prefix = true;
                        } else if n >= 2 {
                            match markers::parse(
                                &data[..n],
                                false,
                                &mut self.decoder,
                                self.reader.cancelled,
                            ) {
                                Err(Reject::Cancelled) => return Err(Error::Cancelled),
                                Err(
                                    Reject::Marker | Reject::Table | Reject::Scan | Reject::Frame,
                                ) => self.report.invalid_prefix = true,
                                _ => (),
                            }
                        }
                    }
                    return Ok(None);
                }
            }
        }
    }

    fn reconstruct(&mut self, start: u64, run_end: u64) -> Result<Option<Candidate>> {
        let stop = self.reader.cancelled;
        let mut found = None;
        let mut data = Vec::new();
        let mut spans = Vec::new();
        for range in self
            .map
            .free_runs(start..start.saturating_add(ORDERED + CAP), stop)
        {
            let run = range?;
            if self.cache.is_some() && run.start == start && run.end - start >= CAP {
                // The continuous attempt already covered this entire option.
                break;
            }
            if run.start - start > ORDERED
                || spans.len() == MAX_SPANS
                || data.len() >= REASSEMBLY_BYTES
            {
                break;
            }
            let n = (run.end - run.start).min(CAP - data.len() as u64);
            if self.cache.is_none() && n > self.report.budget_left {
                self.report.limited_searches += 1;
                self.report.budget_limit += 1;
                return Ok(None);
            }
            self.read(run.start, n, &mut data)?;
            spans.push([run.start, n]);
            match attempt(&mut self.decoder, &mut self.report.ordered, &data, stop)? {
                Ok(info) => {
                    let candidate = Candidate::trimmed(info, spans);
                    if self.accept_join(&data, &candidate)? {
                        found = Some(candidate);
                    }
                    break;
                }
                Err(Reject::Incomplete) => continue,
                Err(_) => break,
            }
        }

        let origin = self.map.area.start();
        let cluster = self.map.cluster;
        let boundary = origin + ((start - origin) / cluster + 1) * cluster;
        let cuts: Vec<_> = (boundary..=run_end.min(start.saturating_add(CAP - 1)))
            .step_by(cluster as usize)
            .take(MAX_HEADS)
            .collect();
        let Some(&last) = cuts.last() else {
            return Ok(found);
        };
        self.report.max_heads_tried = self.report.max_heads_tried.max(cuts.len());
        let mut prefix = Vec::new();
        if self.cache.is_some() || last - start <= self.report.budget_left {
            self.read(start, last - start, &mut prefix)?;
        }

        // Only the tail START has to be inside the radius. The data it
        // contributes may extend up to the full remaining reconstruction cap.
        let mut locations = Vec::new();
        for range in self.map.free_runs(
            start.saturating_sub(RADIUS)..start.saturating_add(RADIUS + CAP),
            stop,
        ) {
            let run = range?;
            let end = run.end.min(start.saturating_add(RADIUS));
            if run.start >= end {
                break;
            }
            let first = origin + (run.start - origin).div_ceil(cluster) * cluster;
            for tail in (first..end).step_by(cluster as usize) {
                if !(start..=boundary).contains(&tail) {
                    locations.push((tail, run.start, run.end));
                }
            }
        }
        locations.sort_by_key(|&(tail, _, _)| (tail.abs_diff(start), tail < start));
        if locations.len() > MAX_TAILS {
            self.report.limited_searches += 1;
            self.report.tail_limit += 1;
        }
        // Many tail/cut pairs address the same final bytes. Keep those
        // tiny probes local to this header, outside the shared page cache.
        let mut endings = BTreeMap::new();
        let mut suffix = Vec::new();
        let mut probe_page = Vec::new();
        let mut probe_start = 0;
        for (tail, run_start, end) in locations.into_iter().take(MAX_TAILS) {
            self.report.tail_starts += 1;
            let mut maximum = (end - tail).min(CAP - (boundary - start));
            let mut eligible = [true; MAX_HEADS];
            if let Some(expected) = self.expected {
                // The directory entry already vetoes a different length.
                // Test EOI before copying or decoding entire suffixes.
                maximum = 0;
                for (i, &cut) in cuts.iter().enumerate() {
                    let head = cut - start;
                    eligible[i] = false;
                    if cut == tail || head >= expected || expected - head > end - tail {
                        continue;
                    }
                    let n = expected - head;
                    if tail < cut && tail + n > start {
                        continue;
                    }
                    let len = n.min(2);
                    let offset = tail + n - len;
                    let ending = match endings.entry((offset, len)) {
                        std::collections::btree_map::Entry::Occupied(e) => *e.get(),
                        std::collections::btree_map::Entry::Vacant(e) => {
                            // Group nearby cut positions in one checked page, clamped
                            // to this free run. A tight budget or straddling marker
                            // falls back to the exact bytes, without cache admission.
                            let page = CHECK_BYTES as u64;
                            let begin = (offset / page * page).max(run_start);
                            let stop = (offset / page * page).saturating_add(page).min(end);
                            if self.cache.is_some()
                                && offset + len <= stop
                                && self.report.budget_left >= page + expected
                                && (probe_start != begin || probe_page.is_empty())
                            {
                                probe_page.clear();
                                self.read(begin, stop - begin, &mut probe_page)?;
                                probe_start = begin;
                            }
                            let bytes = if offset >= probe_start
                                && offset + len - probe_start <= probe_page.len() as u64
                            {
                                &probe_page[(offset - probe_start) as usize
                                    ..(offset + len - probe_start) as usize]
                            } else {
                                suffix.clear();
                                self.read(offset, len, &mut suffix)?;
                                &suffix[..]
                            };
                            let ok = if len == 1 {
                                bytes == [217]
                            } else {
                                bytes == [255, 217]
                            };
                            *e.insert(ok)
                        }
                    };
                    if ending && (n != 1 || prefix[head as usize - 1] == 255) {
                        eligible[i] = true;
                        maximum = maximum.max(n);
                    }
                }
            }
            let mut amount = if self.expected.is_some() {
                maximum
            } else {
                maximum.min(CHECK_BYTES as u64)
            };
            while amount > 0 {
                suffix.clear();
                let read = if prefix.is_empty() {
                    Err(Error::JpegBudget)
                } else {
                    self.read(tail, amount, &mut suffix)
                };
                if read == Err(Error::JpegBudget) {
                    self.report.limited_searches += 1;
                    self.report.budget_limit += 1;
                    return Ok(found);
                }
                read?;
                let mut incomplete = false;
                for (i, &cut) in cuts.iter().enumerate() {
                    if tail == cut || !eligible[i] {
                        continue;
                    }
                    self.reader.checkpoint()?;
                    let head = cut - start;
                    let len = amount.min(CAP - head);
                    data.clear();
                    data.extend_from_slice(&prefix[..head as usize]);
                    data.extend_from_slice(&suffix[..len as usize]);
                    let info =
                        match attempt(&mut self.decoder, &mut self.report.pairs, &data, stop)? {
                            Ok(info) => info,
                            Err(Reject::Incomplete) => {
                                incomplete |= head + amount < CAP;
                                continue;
                            }
                            Err(_) => {
                                // A definitive syntax error before an observed
                                // marker cannot be repaired by extending this tail.
                                eligible[i] = false;
                                continue;
                            }
                        };
                    let candidate = Candidate::trimmed(info, vec![[start, head], [tail, len]]);
                    if candidate.extents.len() != 2 {
                        self.report.single_span_rejections += 1;
                        continue;
                    }
                    if !candidate.disjoint() {
                        self.report.overlap_rejections += 1;
                        continue;
                    }
                    if !self.accept_join(&data, &candidate)? {
                        continue;
                    }
                    if found
                        .as_ref()
                        .is_some_and(|prev| prev.info.sha256 != candidate.info.sha256)
                    {
                        self.report.ambiguous_headers += 1;
                        return Ok(None);
                    }
                    // Equivalent content uses the last physical match.
                    found = Some(candidate);
                }
                if !incomplete || amount == maximum {
                    break;
                }
                amount = (amount * 2).min(maximum);
            }
        }
        Ok(found)
    }

    fn accept_join(&mut self, data: &[u8], candidate: &Candidate) -> Result<bool> {
        if self
            .expected
            .is_some_and(|n| n != candidate.info.size as u64)
        {
            return Ok(false);
        }
        match super::metadata::validate(
            &data[..candidate.info.size],
            &candidate.extents,
            self.reader.cancelled,
        ) {
            Ok(crossed) => {
                self.report.metadata_join = crossed;
                Ok(true)
            }
            Err(Reject::Cancelled) => Err(Error::Cancelled),
            Err(_) => Ok(false),
        }
    }
}

/// R7 has already located the signature. Keep the R3 decoder and all
/// reconstruction guards, but charge the two kinds of reads separately.
pub(crate) fn probe(
    reader: &mut Reader<'_>,
    map: &Allocation,
    run: std::ops::Range<u64>,
    reassemble: bool,
    budget: u64,
    expected: Option<u64>,
    cache: &mut ReadCache,
) -> Result<(Option<Candidate>, Report, u64)> {
    let (start, end) = (run.start, run.end);
    let mut task = Search {
        reader,
        map,
        cache: reassemble.then_some(cache),
        decoder: Decoder::new(7),
        expected,
        report: Report {
            budget_left: budget,
            ..Report::default()
        },
    };
    let mut candidate = match task.continuous(start, end) {
        Err(Error::JpegBudget) => {
            task.report.budget_limit += 1;
            None
        }
        other => other?,
    };
    let direct = budget - task.report.budget_left;
    if candidate.is_none()
        && reassemble
        && !task.report.invalid_prefix
        && task.report.budget_limit == 0
    {
        let now = Instant::now();
        candidate = match task.reconstruct(start, end) {
            Err(Error::JpegBudget) => {
                task.report.budget_limit += 1;
                None
            }
            other => other?,
        };
        task.report.reconstruction_ns = now.elapsed().as_nanos();
    }
    if task.report.budget_limit != 0 {
        candidate = None;
    }
    Ok((candidate, task.report, direct))
}

#[cfg(test)]
pub(super) fn search(
    reader: &mut Reader<'_>,
    map: &Allocation,
    reassemble: bool,
    limit: u64,
    optimizations: u8,
) -> Result<Report> {
    if optimizations > 7 {
        return Err(Error::Bounds);
    }
    reader.checkpoint()?;
    reader.root().sub(map.area.start(), map.area.length())?;
    if !(1..=100_000).contains(&limit) {
        return Err(Error::Limit);
    }
    let stop = reader.cancelled;
    let budget = map
        .area
        .length()
        .checked_mul(2)
        .ok_or(Error::Overflow)?
        .max(16 << 20);
    let mut task = Search {
        reader,
        map,
        cache: None,
        decoder: Decoder::new(optimizations),
        expected: None,
        report: Report {
            validation_budget: budget,
            budget_left: budget,
            ..Report::default()
        },
    };
    let mut block = vec![0; BLOCK + 2];
    for range in map.free_runs(map.area.start()..map.end(), stop) {
        let run = range?;
        let mut at = run.start;
        let mut carry = 0;
        while at < run.end {
            let n = (run.end - at).min(BLOCK as u64) as usize;
            let now = Instant::now();
            task.reader.read(
                map.area,
                at - map.area.start(),
                &mut block[carry..carry + n],
            )?;
            task.report.signature_bytes += n as u64;
            task.report.signature_read_ns += now.elapsed().as_nanos();
            let bytes = &block[..carry + n];
            let mut index = 0;
            while index + 3 <= bytes.len() {
                let region = &bytes[index + 1..bytes.len() - 1];
                let Some(pos) = memchr::memchr(216, region) else {
                    break;
                };
                index += pos;
                if !bytes[index..].starts_with(&[255, 216, 255]) {
                    index += 1;
                    continue;
                }
                let start = at - carry as u64 + index as u64;
                index += 1;
                task.report.signature_checks += 1;
                if task.report.signature_checks > MAX_CHECKS {
                    return Err(Error::JpegSignatures);
                }
                let mut candidate = task.continuous(start, run.end)?;
                if candidate.is_none() && reassemble {
                    let now = Instant::now();
                    candidate = task.reconstruct(start, run.end)?;
                    task.report.reconstruction_ns += now.elapsed().as_nanos();
                }
                if let Some(c) = candidate {
                    if task.report.candidates.len() as u64 >= limit {
                        return Err(Error::Limit);
                    }
                    task.report.candidates.push(c);
                }
            }
            let used = carry + n;
            carry = used.min(2);
            block.copy_within(used - carry..used, 0);
            at += n as u64;
        }
    }
    task.reader.checkpoint()?;
    task.report.entropy_calls = task.decoder.calls;
    task.report.entropy_decodes = task.decoder.calls - task.decoder.hits;
    task.report.exact_hits = task.decoder.hits;
    task.report.prefix_hits = task.decoder.resumes;
    task.report.reused_mcus = task.decoder.reused_mcus;
    task.report.decoded_mcus = task.decoder.mcus;
    Ok(task.report)
}

/// Re-read only from freshly confirmed free ranges. Never trust a stored
/// digest, the first successful decoding, or an extent that overlaps itself.
#[cfg(test)]
pub(super) fn extract(reader: &mut Reader<'_>, map: &Allocation, c: &Candidate) -> Result<Vec<u8>> {
    reader.checkpoint()?;
    let size = c.info.size;
    let fragmented = c.extents.len() > 1;
    if !(4..=MAX_BYTES).contains(&size)
        || !(1..=MAX_SPANS).contains(&c.extents.len())
        || (fragmented && size > REASSEMBLY_BYTES)
    {
        return Err(Error::InvalidRecord);
    }
    let mut remaining = size as u64;
    for &[start, len] in &c.extents {
        let end = start.checked_add(len).ok_or(Error::Overflow)?;
        remaining = remaining.checked_sub(len).ok_or(Error::Bounds)?;
        if len == 0
            || map
                .free_runs(start..end, reader.cancelled)
                .next()
                .transpose()?
                != Some(start..end)
        {
            return Err(Error::SourceChanged);
        }
    }
    if remaining != 0 || !c.disjoint() {
        return Err(Error::InvalidRecord);
    }
    let mut data = Vec::with_capacity(size);
    for &[start, len] in &c.extents {
        append(reader, start, len as usize, &mut data)?;
    }
    let validated = inspect(&data, false, reader.cancelled);
    let info = validated.map_err(|e| match e {
        Reject::Cancelled => Error::Cancelled,
        _ => Error::SourceChanged,
    })?;
    if info != c.info {
        return Err(Error::SourceChanged);
    }
    Ok(data)
}
