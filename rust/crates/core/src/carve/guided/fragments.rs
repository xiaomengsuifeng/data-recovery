//! Generate cluster-aligned layouts before decoding. Free runs are hard
//! boundaries. A failed MCU, byte stuffing and low-entropy gaps only propose
//! cuts. No proposal is accepted without checking the complete JPEG stream.
use super::{CHECK_BYTES, MAX_PAIRS, RADIUS};
use crate::{
    Error, Result,
    carve::{Found, Kind},
    jpeg,
};
use std::{collections::BTreeSet, ops::Range};

type Run = (Range<u64>, Vec<u8>);
type Extent = [u64; 2];

#[derive(Clone, Copy, PartialEq)]
enum Gaps {
    Entropy,
    Zero,
    Ascii,
}

fn bytes(runs: &[Run], [at, n]: Extent) -> Option<&[u8]> {
    let (range, data) = runs.get(runs.partition_point(|(r, _)| r.end <= at))?;
    let i = at.checked_sub(range.start)? as usize;
    data.get(i..i + n as usize)
}

// An unstuffed reserved code inside entropy, a blank cluster or plain text
// often marks a free gap. Legal scan/table/restart markers remain in the run.
fn gap(block: &[u8]) -> bool {
    block.is_ascii()
        || memchr::memchr_iter(255, block).any(|i| block.get(i+1).is_some_and(|&code|
            !matches!(code, 0 | 0xc0 | 0xc2 | 0xc4 | 0xd0..=0xdb | 0xdd | 0xe0..=0xef | 0xfe | 0xff)))
}

fn padded_eoi(block: &[u8]) -> bool {
    block
        .iter()
        .rposition(|&v| v != 0)
        .is_some_and(|p| p > 0 && block[p - 1..=p] == [255, 217])
}

struct Plan<'a> {
    runs: &'a [Run],
    claims: &'a super::Claims,
    start: u64,
    size: u64,
    cluster: u64,
    max_head: u64,
    limit: usize,
    paths: BTreeSet<Vec<Extent>>,
    screen: Option<Screen>,
}

// At the first SOS we know exactly where entropy starts. An illegal marker
// or an early EOI disproves a proposed layout without a Huffman decode.
// Stop at the next legal segment; its payload may contain arbitrary bytes.
struct Screen {
    scan: usize,
    remaining: u64,
}
impl Screen {
    fn possible(&mut self, runs: &[Run], path: &[Extent]) -> Result<bool> {
        if self.scan as u64 > path[0][1] {
            return Ok(true);
        }
        let mut ff = false;
        for (i, &extent) in path.iter().enumerate() {
            let mut data = bytes(runs, extent).ok_or(Error::Bounds)?;
            if i == 0 {
                data = &data[self.scan..];
            }
            while !data.is_empty() {
                if !ff {
                    let n = memchr::memchr(255, data).map_or(data.len(), |p| p + 1);
                    self.remaining = self
                        .remaining
                        .checked_sub(n as u64)
                        .ok_or(Error::JpegBudget)?;
                    ff = data[n - 1] == 255;
                    data = &data[n..];
                    continue;
                }
                self.remaining = self.remaining.checked_sub(1).ok_or(Error::JpegBudget)?;
                match data[0] {
                    255 => (),
                    0 | 0xd0..=0xd7 => ff = false,
                    0xd9 => return Ok(i + 1 == path.len() && data.len() == 1),
                    0xc4 | 0xda | 0xdb | 0xdd | 0xe0..=0xef | 0xfe => return Ok(true),
                    _ => return Ok(false),
                }
                data = &data[1..];
            }
        }
        Ok(true)
    }
}

impl Plan<'_> {
    fn propose(&mut self, head: u64, middle: &[Extent], end: u64, tail_min: u64) -> Result<()> {
        if head == 0 || head > self.max_head || !head.is_multiple_of(self.cluster) {
            return Ok(());
        }
        let used = head + middle.iter().map(|e| e[1]).sum::<u64>();
        if used >= self.size || self.size - used > end - tail_min {
            return Ok(());
        }
        let tail = end - (self.size - used);
        if end - tail == 1 {
            let [a, n] = middle.last().copied().unwrap_or([self.start, head]);
            if bytes(self.runs, [a + n - 1, 1]) != Some(&[255][..]) {
                return Ok(());
            }
        }
        let mut path = Vec::with_capacity(middle.len() + 2);
        path.push([self.start, head]);
        // When a cut is inside an APP/COM payload its length still fixes
        // the next marker. Reject impossible continuations before they
        // consume a layout slot, including a marker in the third piece.
        let marker = bytes(self.runs, [self.start, head]).map(|b| self.app_end(b, 2) as u64);
        let mut logical = head;
        for &[at, n] in middle.iter().chain(&[[tail, self.size - used]]) {
            if let Some(p) = marker
                && (logical..logical + n).contains(&p)
                && bytes(self.runs, [at + (p - logical), 1]) != Some(&[255][..])
            {
                return Ok(());
            }
            // Keep the same read window. For a long prefix a continuation
            // close to the break can be far away from the SOI.
            if (at.abs_diff(self.start) >= RADIUS
                && at.abs_diff(self.start.saturating_add(logical)) >= RADIUS
                && !(at + n <= self.start && self.start - (at + n) < RADIUS))
                || path.last().is_some_and(|e| e[0] + e[1] == at)
                || path.iter().any(|&[p, m]| p < at + n && at < p + m)
            {
                return Ok(());
            }
            path.push([at, n]);
            logical += n;
        }
        if self.claims.overlaps(&path) {
            return Ok(());
        }
        if let Some(screen) = &mut self.screen
            && !self.paths.contains(&path)
            && !screen.possible(self.runs, &path)?
        {
            return Ok(());
        }
        self.paths.insert(path);
        if self.paths.len() > self.limit {
            return Err(Error::JpegBudget);
        }
        Ok(())
    }

    fn pieces(&self, stop: &dyn Fn() -> bool, gaps: Gaps) -> Result<(Vec<Extent>, Vec<Extent>)> {
        let mut pieces = vec![];
        let mut ends = vec![];
        let rem = (self.size - 1) % self.cluster + 1;
        for (range, data) in self.runs {
            let mut begin = range.start;
            for (i, block) in data.chunks(self.cluster as usize).enumerate() {
                let at = range.start + i as u64 * self.cluster;
                if stop() {
                    return Err(Error::Cancelled);
                }
                let end = i * self.cluster as usize + rem as usize;
                if data.get(end - 1) == Some(&217) && (rem == 1 || data[end - 2] == 255) {
                    let single = rem == 1 && (i == 0 || data[end - 2] != 255);
                    let min = if single { at } else { range.start };
                    if !self.claims.overlaps(&[[at, rem]]) {
                        ends.push([range.start + end as u64, min]);
                    }
                }
                let soi = block.starts_with(&[255, 216, 255]);
                // An APP payload may contain plain text or arbitrary binary
                // data. Keep a second hypothesis across those soft boundaries.
                let excluded = !soi
                    && block.len() == self.cluster as usize
                    && match gaps {
                        Gaps::Zero => block.iter().all(|&b| b == 0),
                        Gaps::Ascii => block.is_ascii(),
                        Gaps::Entropy => gap(block),
                    };
                if soi || excluded || at == self.start {
                    if begin < at {
                        pieces.push([begin, at - begin]);
                    }
                    begin = if excluded { at + self.cluster } else { at };
                }
                if begin <= at && padded_eoi(block) {
                    let next = at + block.len() as u64;
                    pieces.push([begin, next - begin]);
                    begin = next;
                }
            }
            if begin < range.end {
                pieces.push([begin, range.end - begin]);
            }
        }
        Ok((pieces, ends))
    }

    fn generate(&mut self, cursor: u64, stop: &dyn Fn() -> bool) -> Result<()> {
        self.layouts(cursor, stop, Gaps::Entropy, 2)?;
        if self.has_metadata() {
            self.layouts(cursor, stop, Gaps::Zero, 2)?;
            // Binary profile data need not escape FF bytes. Keep text
            // gaps as an alternative without splitting on reserved codes.
            self.layouts(cursor, stop, Gaps::Ascii, 2)?;
        }
        Ok(())
    }

    // Follow declared APP/COM lengths, including the distance still owed
    // when the last segment extends beyond the supplied prefix.
    fn app_end(&self, data: &[u8], mut p: usize) -> usize {
        loop {
            while data.get(p..p + 2) == Some(&[255, 255]) {
                p += 1;
            }
            let Some(&[255, 0xe0..=0xef | 0xfe, hi, lo]) = data.get(p..p + 4) else {
                break;
            };
            let len = u16::from_be_bytes([hi, lo]) as usize;
            if len < 2 {
                break;
            }
            p += 2 + len;
        }
        p
    }

    fn has_metadata(&self) -> bool {
        bytes(self.runs, [self.start, self.max_head])
            .is_some_and(|p| self.app_end(p, 2) > self.cluster as usize)
    }

    // A thumbnail EOI followed by zero padding may split a legitimate
    // middle piece. Only bridge soft gaps if the declared marker lengths
    // land on a JPEG table or frame inside the same free run.
    fn app_middle(&self, pieces: &[Extent], [a, n]: Extent, owed: usize) -> Option<Extent> {
        let (range, data) = self
            .runs
            .get(self.runs.partition_point(|(r, _)| r.end <= a))?;
        let data = data.get((a - range.start) as usize..)?;
        let pos = self.app_end(data, owed);
        if pos < n as usize
            || !matches!(
                data.get(pos..pos + 2),
                Some([255, 0xdb | 0xc0 | 0xc2 | 0xc4 | 0xdd])
            )
        {
            return None;
        }
        let marker = a + pos as u64;
        let &[b, len] = pieces.get(pieces.partition_point(|&[p, m]| p + m <= marker))?;
        let size = b + len - a;
        (b <= marker
            && b + len <= range.end
            && size.is_multiple_of(self.cluster)
            && size + self.cluster < self.size)
            .then_some([a, size])
    }

    fn layouts(
        &mut self,
        cursor: u64,
        stop: &dyn Fn() -> bool,
        gaps: Gaps,
        trim: u64,
    ) -> Result<()> {
        let metadata = gaps != Gaps::Entropy;
        let c = self.cluster;
        let (pieces, mut ends) = self.pieces(stop, gaps)?;
        if ends.is_empty() {
            return Ok(());
        }
        let edge = pieces
            .iter()
            .find(|p| p[0] == self.start)
            .map_or(0, |p| p[1]);
        // APP segments can legally contain any bytes, including false gap
        // signals. Conversely a decoder can consume bytes of a real gap.
        // Retain both hypotheses if parsing reached the allocation boundary.
        let allocation = (self.max_head.is_multiple_of(c)
            && self.max_head > edge
            && cursor >= edge
            && (cursor / c + 1) * c >= self.max_head)
            .then_some(self.max_head);
        let at = cursor / c * c;
        let heads = [
            edge,
            self.max_head / c * c,
            at.saturating_sub(c),
            at,
            at + c,
        ];
        let exhaustive = self.max_head / c <= 64 && self.size <= (512 << 10);
        let owed = metadata
            .then(|| bytes(self.runs, [self.start, edge]))
            .flatten()
            .and_then(|b| self.app_end(b, 2).checked_sub(b.len()));
        let mut inner = Vec::new();
        for &e @ [a, n] in &pieces {
            if a == self.start || !n.is_multiple_of(c) || n + c >= self.size {
                continue;
            }
            if let Some(owed) = owed
                && let Some(merged) = self.app_middle(&pieces, e, owed)
            {
                inner.push(merged);
            }
            if let Some(b) = bytes(self.runs, e)
                && !b.starts_with(&[255, 216, 255])
                && !padded_eoi(b)
            {
                inner.push(e);
            }
        }
        inner.retain(|part| !self.claims.overlaps(&[*part]));
        inner.sort_unstable_by_key(|&[_, n]| n);
        // A failed MCU can start in the last intact cluster. Keep both
        // cut hypotheses when APP data may have obscured the edge.
        let mut multi_heads = vec![edge];
        multi_heads.extend(allocation);
        if (metadata || at > edge) && at > 0 && at <= self.max_head && !multi_heads.contains(&at) {
            multi_heads.push(at);
        }
        if self.size % c == 1 {
            let head_ff = self.max_head == self.size - 1
                && bytes(self.runs, [self.start + self.size - 2, 1]) == Some(&[255][..]);
            // A stray FF on a tiny island cannot make every isolated D9
            // plausible. Even the longest two middles must cover the file.
            let longest = multi_heads
                .iter()
                .max()
                .copied()
                .unwrap_or(0)
                .min(self.max_head)
                + inner.iter().rev().take(2).map(|e| e[1]).sum::<u64>();
            let middle_ff = longest >= self.size - 1
                && inner.iter().any(|&[a, n]| {
                    (0..=trim).any(|trim| {
                        n > trim * c
                            && bytes(self.runs, [a + n - trim * c - 1, 1]) == Some(&[255][..])
                    })
                });
            if !head_ff && !middle_ff {
                ends.retain(|&[end, min]| end - min > 1);
            }
        }
        if ends.len() > MAX_PAIRS as usize {
            return Err(Error::JpegBudget);
        }
        let mut hidden_cuts = MAX_PAIRS;
        for [end, min] in ends {
            if stop() {
                return Err(Error::Cancelled);
            }
            let suffix = pieces
                .get(pieces.partition_point(|&[a, n]| a + n < end))
                .filter(|&&[a, _]| a < end);
            if trim == 2 && exhaustive {
                for head in (c..=self.max_head).step_by(c as usize) {
                    self.propose(head, &[], end, min)?;
                }
            } else if trim == 2 {
                for head in heads {
                    self.propose(head, &[], end, min)?;
                }
                if let Some(&[a, _]) = suffix {
                    self.propose(self.size.saturating_sub(end - a), &[], end, min)?;
                }
            }
            // Middle runs must fit between a plausible prefix and suffix.
            // Test both orders. A few random filler clusters can resemble
            // entropy, so use the known length to trim uncertain edges.
            let Some(&[last, _]) = suffix else { continue };
            // A short binary gap can look exactly like entropy, merging a
            // middle and the tail into one piece. On the fallback pass the
            // directory length fixes the gap width. Bound even rejected cuts.
            if trim > 2 && edge > 0 && last != self.start {
                for &[a, n] in &inner {
                    let Some(skip) = (edge + n + end - last).checked_sub(self.size) else {
                        continue;
                    };
                    if skip == 0 || skip > trim * c || a == last || n == c {
                        continue;
                    }
                    let mut split = last + c;
                    while split + skip < end {
                        if stop() {
                            return Err(Error::Cancelled);
                        }
                        hidden_cuts = hidden_cuts.checked_sub(1).ok_or(Error::JpegBudget)?;
                        self.propose(edge, &[[a, n], [last, split - last]], end, split + skip)?;
                        split += c;
                    }
                }
            }
            // A middle run needs positive length evidence. When the two
            // observed ends already account for the file, random islands
            // in a long gap must not consume the multi-extent budget.
            if last == self.start || (trim == 2 && edge + (end - last) >= self.size) {
                continue;
            }
            let middle = |plan: &mut Plan, parts: &[Extent]| -> Result<()> {
                if parts.iter().any(|p| p[0] == last) {
                    return Ok(());
                }
                let rest = (end - last) + parts.iter().map(|p| p[1]).sum::<u64>();
                for &head in &multi_heads {
                    let sum = head + rest;
                    if head == 0 || sum < plan.size || sum - plan.size > trim * c {
                        continue;
                    }
                    let excess = sum - plan.size;
                    // An isolated one-cluster island is weak evidence. Only use
                    // it when the other boundaries already explain the length.
                    if excess > 0 && parts.len() == 2 && parts.iter().any(|p| p[1] == c) {
                        continue;
                    }
                    let mut spans = [[0; 2]; 2];
                    spans[..parts.len()].copy_from_slice(parts);
                    plan.trim(&mut spans[..parts.len()], 0, head, excess, end, last)?;
                }
                Ok(())
            };
            // A noisy free volume can have many islands but very few pairs
            // with feasible lengths. Bound the pair search independently of
            // single middles and only count physically possible layouts.
            for &one in &inner {
                if stop() {
                    return Err(Error::Cancelled);
                }
                middle(self, &[one])?;
                if one[0] == last {
                    continue;
                }
                // Sorted lengths let unrelated islands fall outside the
                // search entirely. A real second middle may add up to two
                // trimmable clusters, but a singleton may never be trimmed.
                for &head in &multi_heads {
                    if head == 0 {
                        continue;
                    }
                    let used = head + (end - last) + one[1];
                    if used > self.size + (trim - 1) * c {
                        continue;
                    }
                    let low = self.size.saturating_sub(used);
                    let high = if one[1] == c {
                        low
                    } else {
                        self.size + trim * c - used
                    };
                    let from = inner.partition_point(|p| p[1] < low);
                    let to = inner.partition_point(|p| p[1] <= high);
                    for &two in &inner[from..to] {
                        if one == two || two[0] == last || (two[1] == c && used + c != self.size) {
                            continue;
                        }
                        if stop() {
                            return Err(Error::Cancelled);
                        }
                        self.trim(
                            &mut [one, two],
                            0,
                            head,
                            used + two[1] - self.size,
                            end,
                            last,
                        )?;
                    }
                }
            }
        }
        Ok(())
    }

    fn uncertain(&self, at: u64) -> bool {
        bytes(self.runs, [at, self.cluster])
            .is_some_and(|b| !b.is_ascii() && !b.starts_with(&[255, 216, 255]) && !padded_eoi(b))
    }

    fn trim(
        &mut self,
        parts: &mut [Extent],
        i: usize,
        edge: u64,
        excess: u64,
        end: u64,
        last: u64,
    ) -> Result<()> {
        let step = self.cluster as usize;
        if i == parts.len() {
            for n in (0..=excess.min(edge - 1)).step_by(step) {
                if (n == 0 || self.uncertain(self.start + edge))
                    && (n == excess
                        || last
                            .checked_sub(self.cluster)
                            .is_some_and(|p| self.uncertain(p)))
                {
                    self.propose(edge - n, parts, end, last)?;
                }
            }
        } else {
            let [a, n] = parts[i];
            for cut in (0..=excess.min(n - 1)).step_by(step) {
                for shift in (0..=cut).step_by(step) {
                    if (shift > 0
                        && !a.checked_sub(self.cluster).is_some_and(|p| {
                            self.uncertain(p)
                                || (shift == cut
                                    && self.uncertain(a)
                                    && bytes(self.runs, [p, self.cluster]).is_some_and(padded_eoi))
                        }))
                        || (shift < cut && !self.uncertain(a + n))
                    {
                        continue;
                    }
                    parts[i] = [a + shift, n - cut];
                    self.trim(parts, i + 1, edge, excess - cut, end, last)?;
                }
            }
            parts[i] = [a, n];
        }
        Ok(())
    }
}

// Replacing a hole in a continuous free run with the beginning of a
// different JPEG tail can decode cleanly. A separate padded EOI past the
// borrowed bytes is conflicting physical evidence. Stay in the same run
// and stop at a new header or a text/zero gap.
fn borrows_tail(runs: &[Run], path: &[Extent], cluster: u64) -> bool {
    path.windows(3).any(|three| {
        let &[[a, n], [other, m], [back, len]] = three else {
            return false;
        };
        if a + n + m != back || bytes(runs, [a, n + m + len]).is_none() {
            return false;
        }
        let mut at = other + m;
        while at - (other + m) < 64 << 10 {
            let Some(block) = bytes(runs, [at, cluster]) else {
                break;
            };
            if block.is_ascii()
                || block.starts_with(&[255, 216, 255])
                || path.iter().any(|&[p, l]| p < at + cluster && at < p + l)
            {
                break;
            }
            if padded_eoi(block) {
                return true;
            }
            at += cluster;
        }
        false
    })
}

pub(super) fn assemble(
    runs: &[Run],
    (start, size): (u64, u64),
    cluster: u64,
    stop: &dyn Fn() -> bool,
    claims: &super::Claims,
) -> Result<Vec<Found>> {
    let index = runs.partition_point(|(r, _)| r.end <= start);
    let run = &runs.get(index).ok_or(Error::Bounds)?.0;
    let prefix_len = (run.end - start).min(size - 1);
    let prefix = bytes(runs, [start, prefix_len]).ok_or(Error::Bounds)?;
    let mut decoder = jpeg::FragmentDecoder::new();
    let (trace, cursor) = decoder.inspect(prefix, stop);
    if trace == Err(jpeg::Reject::Cancelled) {
        return Err(Error::Cancelled);
    }
    let mut remaining = CHECK_BYTES - prefix_len;
    let mut plan = Plan {
        runs,
        claims,
        start,
        size,
        cluster,
        max_head: prefix_len,
        limit: MAX_PAIRS as usize,
        screen: decoder
            .first_scan()
            .filter(|_| size <= 512 << 10)
            .map(|scan| Screen { scan, remaining }),
        paths: BTreeSet::new(),
    };
    plan.generate(cursor as u64, stop)?;
    let mut found: Vec<Found> = Vec::new();
    let mut joined = Vec::with_capacity(size as usize);
    let mut previous_head = 0;
    let mut tried = BTreeSet::new();
    for pass in 0..2 {
        if pass == 1 {
            if !found.is_empty() || plan.screen.is_none() || plan.has_metadata() {
                break;
            }
            tried.clone_from(&plan.paths);
            if let Some(screen) = &mut plan.screen {
                screen.remaining = remaining;
            }
            plan.layouts(cursor as u64, stop, Gaps::Entropy, 4)?;
        }
        if let Some(screen) = &plan.screen {
            remaining = screen.remaining;
        }
        for path in plan.paths.difference(&tried) {
            if stop() {
                return Err(Error::Cancelled);
            }
            // In lexicographic order consecutive layouts often share a large
            // head. Preserve only the identical first extent between layouts.
            let head = path[0][1] as usize;
            joined.truncate(head.min(previous_head));
            previous_head = head;
            if joined.len() < head {
                joined.extend_from_slice(&prefix[joined.len()..head]);
            }
            for &extent in &path[1..] {
                joined.extend_from_slice(bytes(runs, extent).ok_or(Error::Bounds)?);
            }
            let info = {
                let Some(info) = decoder.bounded(&joined, &mut remaining, stop)? else {
                    continue;
                };
                match jpeg::metadata::validate(&joined, path, stop) {
                    Ok(_) => info,
                    Err(jpeg::Reject::Cancelled) => return Err(Error::Cancelled),
                    Err(_) => continue,
                }
            };
            if borrows_tail(runs, path, cluster)
                || found.iter().any(|prev| prev.sha256 == info.sha256)
            {
                continue;
            }
            found.push(Found {
                kind: Kind::Jpeg,
                size,
                sha256: info.sha256,
                extents: path.clone(),
                validation: match info.validation {
                    jpeg::Validation::BaselineEntropy => "exfat_size_baseline_entropy",
                    jpeg::Validation::ProgressiveEntropy => "exfat_size_progressive_entropy",
                },
                dimensions: Some([info.width, info.height]),
            });
        }
    }
    Ok(found)
}

#[test]
fn replacing_an_overwritten_span_must_not_borrow_another_jpeg_tail() {
    let mut data = vec![155; 16 * 512];
    let path = [[0, 512], [2048, 1024], [5120, 512], [3584, 800]];
    let end = 13 * 512;
    data[end - 2..end].copy_from_slice(&[255, 217]);
    let mut runs = [(0..data.len() as u64, data)];
    assert!(borrows_tail(&runs, &path, 512));
    assert!(!borrows_tail(
        &runs,
        &[[2048, 512], [5120, 512], [3584, 800]],
        512
    ));
    runs[0].1[5632..5635].copy_from_slice(&[255, 216, 255]);
    assert!(!borrows_tail(&runs, &path, 512));
    runs[0].1[5632..6144].fill(0);
    assert!(!borrows_tail(&runs, &path, 512));
}

#[test]
fn fallback_finds_a_short_binary_gap_hidden_in_the_last_piece() {
    let mut first = vec![146; 3 * 512];
    first[..3].copy_from_slice(&[255, 216, 255]);
    let mut last = vec![133; 9 * 512];
    last[9 * 512 - 2..].copy_from_slice(&[255, 217]);
    let runs = [
        (0..1536, first),
        (2048..3072, vec![141; 1024]),
        (4096..8704, last),
    ];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 1536 + 1024 + 5 * 512,
        cluster: 512,
        max_head: 1536,
        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.layouts(1535, &|| false, Gaps::Entropy, 4).unwrap();
    assert!(
        plan.paths
            .contains(&vec![[0, 1536], [2048, 1024], [4096, 1536], [7680, 1024]])
    );
}

#[test]
fn entropy_screen_handles_split_stuffing_early_eoi_and_next_scan() {
    let mut screen = Screen {
        scan: 2,
        remaining: 128,
    };
    let runs = [(
        0..13,
        vec![255, 216, 255, 0, 17, 255, 217, 255, 218, 255, 3, 255, 217],
    )];
    assert!(screen.possible(&runs, &[[0, 3], [3, 4]]).unwrap());
    assert!(!screen.possible(&runs, &[[0, 3], [3, 5]]).unwrap());
    assert!(!screen.possible(&runs, &[[0, 3], [10, 3]]).unwrap());
    assert!(screen.possible(&runs, &[[0, 3], [8, 5]]).unwrap());
    screen.remaining = 1;
    assert_eq!(
        screen.possible(&runs, &[[0, 3], [3, 4]]),
        Err(Error::JpegBudget)
    );
}

#[test]
fn unrelated_islands_in_a_long_gap_do_not_exhaust_a_two_piece_search() {
    let mut data = vec![0; 160 * 512];
    data[..1024].fill(137);
    data[..3].copy_from_slice(&[255, 216, 255]);
    for i in (3..150).step_by(2) {
        data[i * 512..(i + 1) * 512].fill(158);
    }
    // A short false suffix cannot account for the missing middle. Unrelated
    // one-cluster islands must not discard the valid two-extent layout.
    data[151 * 512..151 * 512 + 288].fill(137);
    data[151 * 512 + 286..151 * 512 + 288].copy_from_slice(&[255, 217]);
    let tail = 154 * 512;
    data[tail..tail + 800].fill(141);
    data[tail + 798..tail + 800].copy_from_slice(&[255, 217]);
    let runs = [(0..data.len() as u64, data)];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 1824,
        cluster: 512,
        max_head: 1823,

        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.generate(1024, &|| false).unwrap();
    assert!(plan.paths.contains(&vec![[0, 1024], [tail as u64, 800]]));
}

#[test]
fn split_eoi_needs_a_logical_ff_even_amid_many_d9_bytes() {
    let mut data = vec![0; 320 * 512];
    data[..512].fill(191);
    data[511] = 255;
    for block in data.chunks_mut(512).skip(2) {
        block[0] = 217;
    }
    let runs = [(0..data.len() as u64, data)];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 1025,
        cluster: 512,
        max_head: 512,

        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.generate(512, &|| false).unwrap();
    assert!(plan.paths.is_empty());
}

#[test]
fn unrelated_ff_island_cannot_enable_hundreds_of_one_byte_tails() {
    let mut data = vec![0; 420 * 512];
    data[..512].fill(137);
    data[3 * 512..4 * 512].fill(149);
    data[4 * 512 - 1] = 255;
    for i in (6..398).step_by(2) {
        data[i * 512] = 217;
    }
    let runs = [(0..data.len() as u64, data)];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 16 * 512 + 1,
        cluster: 512,
        max_head: 16 * 512,

        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.generate(512, &|| false).unwrap();
    assert!(plan.paths.is_empty());
}

#[test]
fn app_marker_after_two_breaks_must_start_with_ff() {
    let mut data = vec![137; 10 * 512];
    data[..6].copy_from_slice(&[255, 216, 255, 225, 4, 1]); // Next marker at 1029.
    data[8 * 512 + 5] = 255;
    let runs = [(0..data.len() as u64, data)];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 1536,
        cluster: 512,
        max_head: 512,

        screen: None,
        limit: 1,
        paths: BTreeSet::new(),
    };
    for end in [6 * 512, 9 * 512] {
        plan.propose(512, &[[3 * 512, 512]], end, 0).unwrap();
    }
    assert_eq!(plan.paths.len(), 1);
    assert_eq!(plan.paths.first().unwrap()[2], [8 * 512, 512]);
}

#[test]
fn reverse_tail_distance_is_measured_from_the_near_edge() {
    let mut plan = Plan {
        runs: &[],
        claims: &super::Claims::default(),
        start: 6 << 20,
        size: 6 << 20,
        cluster: 512,
        max_head: 1 << 20,

        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.propose(1 << 20, &[], (6 << 20) - 512, 0).unwrap();
    assert_eq!(plan.paths.len(), 1);
}

#[test]
fn marker_trace_does_not_hide_a_free_gap_before_the_allocation_boundary() {
    let mut prefix = vec![138; 5 * 512];
    prefix[..3].copy_from_slice(&[255, 216, 255]);
    prefix[2 * 512..].fill(0);
    let mut tail = vec![139; 512];
    tail[198..200].copy_from_slice(&[255, 217]);
    tail[200..].fill(0);
    let runs = [
        (0..2560, prefix),
        (3072..4096, vec![166; 1024]),
        (5120..5632, tail),
    ];
    let mut plan = Plan {
        runs: &runs,
        claims: &super::Claims::default(),
        start: 0,
        size: 2248,
        cluster: 512,
        max_head: 2048,

        screen: None,
        limit: 128,
        paths: BTreeSet::new(),
    };
    plan.generate(2048, &|| false).unwrap();
    assert!(
        plan.paths
            .contains(&vec![[0, 1024], [3072, 1024], [5120, 200]])
    );
    assert!(plan.paths.contains(&vec![[0, 2048], [5120, 200]]));
}

#[test]
fn too_many_aligned_ends_or_cancellation_never_publish_a_partial_search() {
    let mut data = vec![0; 130 * 512];
    for block in data.chunks_mut(512).skip(1) {
        block[..2].copy_from_slice(&[255, 217]);
    }
    let runs = [(0..data.len() as u64, data)];
    for (cancel, expected) in [(false, Error::JpegBudget), (true, Error::Cancelled)] {
        assert_eq!(
            assemble(&runs, (0, 514), 512, &|| cancel, &super::Claims::default()).unwrap_err(),
            expected
        );
    }
}

#[test]
fn isolated_d9_after_three_or_four_trimmable_clusters() {
    for trim in [3u64, 4] {
        for ff in [false, true] {
            let mut data = vec![0; 24 * 512];
            data[..6 * 512].fill(176);
            data[8 * 512..(10 + trim as usize) * 512].fill(176);
            if ff {
                data[10 * 512 - 1] = 255;
            }
            data[(10 + trim as usize) * 512..][..2].copy_from_slice(&[255, 1]);
            data[20 * 512] = 217;
            let runs = [(0..data.len() as u64, data)];
            let mut plan = Plan {
                runs: &runs,
                claims: &super::Claims::default(),
                start: 0,
                size: 8 * 512 + 1,
                cluster: 512,
                max_head: 6 * 512,
                screen: None,
                limit: 128,
                paths: BTreeSet::new(),
            };
            plan.layouts(0, &|| false, Gaps::Entropy, 4).unwrap();
            assert_eq!(
                plan.paths
                    .contains(&vec![[0, 3072], [4096, 1024], [10240, 1]]),
                ff
            );
        }
    }
}
