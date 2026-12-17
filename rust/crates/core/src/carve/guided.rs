//! Extra exFAT search for a deleted entry with a cleared first link.
//! Its length constrains EOI alignment and the sum of all extents.
//! A hit alone does not establish a filename or byte-for-byte correctness.
use super::*;
mod fragments;

const RADIUS: u64 = 4 << 20;
const MAX_PAIRS: u64 = 128;
const CHECK_BYTES: u64 = 64 << 20;

/// Sorted union of already established byte ranges. Candidates from the
/// same pass cannot reserve bytes against one another while being generated.
#[derive(Default)]
pub(super) struct Claims(Vec<[u64; 2]>);

impl Claims {
    pub fn from_files<'a>(files: impl Iterator<Item = &'a Found>) -> Self {
        let mut spans: Vec<_> = files.flat_map(|f| f.extents.iter().copied()).collect();
        spans.sort_unstable();
        let mut claims = Self::default();
        for [at, n] in spans {
            if let Some([_, end]) = claims.0.last_mut()
                && *end >= at
            {
                *end = (*end).max(at + n);
            } else {
                claims.0.push([at, at + n]);
            }
        }
        claims
    }

    pub fn overlaps(&self, path: &[[u64; 2]]) -> bool {
        path.iter().any(|&[at, n]| {
            let i = self.0.partition_point(|&[_, end]| end <= at);
            self.0.get(i).is_some_and(|&[a, _]| a < at + n)
        })
    }
}

// Two deleted entries can be laid out A1 B1 A2 B2. Never choose by decoder
// score or by iteration order. Both cuts must meet another extent exactly,
// and there must be just one disjoint solution across the two complete sets.
fn interleaved(groups: &[Vec<Found>]) -> Option<[&Found; 2]> {
    let [a, b] = groups else { return None };
    if a.len() < 2 || b.len() < 2 || a.len().checked_mul(b.len())? > MAX_PAIRS as usize {
        return None;
    }
    let mut unique = None;
    for first in a {
        let used = Claims::from_files(std::iter::once(first));
        for second in b {
            if !used.overlaps(&second.extents) {
                if unique.is_some() {
                    return None;
                }
                unique = Some([first, second]);
            }
        }
    }
    let mut pair = unique?;
    pair.sort_unstable_by_key(|f| f.extents[0][0]);
    let (&[[a, n], [tail, m]], &[[b, k], [last, _]]) =
        (pair[0].extents.as_slice(), pair[1].extents.as_slice())
    else {
        return None;
    };
    (a + n == b && b + k == tail && tail + m <= last).then_some(pair)
}

/// Only decisions independent of other groups can eliminate alternatives.
/// Every successful round consumes at least one group.
pub(super) fn resolve(
    mut groups: Vec<Vec<Found>>,
    lane: &mut Lane,
    stop: &dyn Fn() -> bool,
) -> Result<()> {
    while !groups.is_empty() {
        if stop() {
            return Err(Error::Cancelled);
        }
        let mut spans = Vec::new();
        for (i, group) in groups.iter().enumerate() {
            if let [file] = group.as_slice() {
                spans.extend(file.extents.iter().map(|&[a, n]| (a, a + n, i)));
            }
        }
        spans.sort_unstable();
        let mut conflict = vec![false; groups.len()];
        let mut right = (0, 0);
        for (at, end, i) in spans {
            if at < right.0 {
                conflict[right.1] = true;
                conflict[i] = true;
            }
            right = right.max((end, i));
        }
        let first = lane.found.len();
        for (group, blocked) in groups.iter_mut().zip(conflict) {
            if group.len() == 1 && !blocked {
                lane.found.append(group);
            }
        }
        if lane.found.len() == first {
            if let Some(pair) = interleaved(&groups) {
                lane.found.extend(pair.into_iter().cloned());
                return Ok(());
            }
            break;
        }
        let claims = Claims::from_files(lane.found[first..].iter());
        for group in &mut groups {
            group.retain(|f| !claims.overlaps(&f.extents));
        }
        groups.retain(|g| !g.is_empty());
    }
    lane.ambiguous += groups.len() as u64;
    Ok(())
}

impl Index {
    // Embedded thumbnails can independently decode with the same tail.
    // Without a matching directory length neither header owns those bytes.
    pub(super) fn reject_shared_tails(&self, lane: &mut Lane) {
        let mut counts = std::collections::BTreeMap::new();
        for f in &lane.found {
            if let [_, tail] = f.extents.as_slice() {
                *counts.entry(*tail).or_insert(0usize) += 1;
            }
        }
        let before = lane.found.len();
        lane.found.retain(|f| {
            !matches!(f.extents.as_slice(), [_, tail] if counts[tail] > 1 && !self.claims_bytes(f))
        });
        lane.ambiguous += (before - lane.found.len()) as u64;
    }

    // A regular two-piece join can pass entropy checks even when its tail
    // starts in a second photo. Let that photo resolve its own layout first
    // if the apparent cut left unexplained bytes before its directory start.
    pub(super) fn disputed_gap(&self, f: &Found) -> bool {
        let &[[start, n], [tail, _]] = f.extents.as_slice() else {
            return false;
        };
        let cut = start + n;
        cut < tail
            && self
                .deleted_lengths
                .range(cut..tail)
                .any(|(&at, e)| at > cut && e.cleared && self.hits[1].binary_search(&at).is_ok())
    }

    pub(super) fn claims_bytes(&self, photo: &Found) -> bool {
        photo.validation.starts_with("exfat_size_")
            || (photo.extents.len() > 1 && self.has_deleted_length(photo))
    }

    pub fn has_deleted_length(&self, photo: &Found) -> bool {
        photo
            .extents
            .first()
            .and_then(|p| self.deleted_lengths.get(&p[0]))
            .is_some_and(|e| e.cleared && e.bytes != 0 && e.bytes == photo.size)
    }

    /// A cleared chain is not a filename. Only associate the unique, checked
    /// directory entry when start and length agree. Ordered extents must
    /// account for every successive free run up to the final byte.
    pub fn directory_hint(
        &self,
        map: &Allocation,
        f: &Found,
        stop: &dyn Fn() -> bool,
    ) -> Result<Option<(&str, bool)>> {
        let Some((&[first, n], rest)) = f.extents.split_first() else {
            return Ok(None);
        };
        let Some(entry) = self.deleted_lengths.get(&first) else {
            return Ok(None);
        };
        let Some(path) = entry.path.as_deref() else {
            return Ok(None);
        };
        if f.kind != Kind::Jpeg
            || !entry.cleared
            || entry.bytes == 0
            || entry.bytes != f.size
            || rest.is_empty()
            || rest.iter().try_fold(n, |len, &[_, m]| len.checked_add(m)) != Some(f.size)
            || n == 0
            || rest.iter().any(|&[_, m]| m == 0)
            || !path.rsplit_once('.').is_some_and(|(_, e)| {
                e.eq_ignore_ascii_case("jpg") || e.eq_ignore_ascii_case("jpeg")
            })
        {
            return Ok(None);
        }
        let mut end = first.checked_add(n).ok_or(Error::Overflow)?;
        for &[start, len] in rest {
            if start <= end {
                return Ok(Some((path, false)));
            }
            end = start.checked_add(len).ok_or(Error::Overflow)?;
        }
        if f.extents.len() > 4 || self.deleted_lengths.range(first + 1..end).next().is_some() {
            return Ok(Some((path, false)));
        }
        let mut ranges = map.free_runs(first..end, stop);
        for &[start, len] in &f.extents {
            if ranges.next().transpose()? != Some(start..start + len) {
                return Ok(Some((path, false)));
            }
        }
        Ok(Some((path, true)))
    }
}

#[test]
fn unanchored_thumbnails_cannot_both_use_the_same_tail() {
    let thumbnail = |head: u64| Found {
        kind: Kind::Jpeg,
        size: 1024,
        sha256: head.to_string(),
        extents: vec![[head, 512], [8192, 512]],
        validation: "baseline_entropy",
        dimensions: None,
    };
    let mut index = Index::default();
    for anchored in [false, true] {
        let mut lane = Lane {
            found: vec![thumbnail(512), thumbnail(2048)],
            ..Lane::default()
        };
        if anchored {
            index.deleted_lengths.insert(
                2048,
                crate::fat::DeletedLength {
                    bytes: 1024,
                    cleared: true,
                    path: None,
                },
            );
        }
        index.reject_shared_tails(&mut lane);
        assert_eq!(lane.ambiguous, if anchored { 1 } else { 2 });
        assert_eq!(
            lane.found,
            if anchored {
                vec![thumbnail(2048)]
            } else {
                vec![]
            }
        );
    }
}

#[test]
fn regular_joins_only_reserve_bytes_with_independent_length_evidence() {
    use crate::fat::DeletedLength;
    let mut index = Index::default();
    let entry = |bytes| DeletedLength {
        bytes,
        cleared: true,
        path: None,
    };
    let mut file = Found {
        kind: Kind::Jpeg,
        size: 1920,
        sha256: String::new(),
        extents: vec![[512, 512], [3072, 1408]],
        validation: "baseline_entropy",
        dimensions: None,
    };
    index.set_deleted_lengths([(512, entry(1921)), (1536, entry(2300))].into());
    assert!(!index.claims_bytes(&file));
    assert!(!index.disputed_gap(&file)); // A directory record alone is insufficient.
    index.hits[1] = vec![512, 1536];
    assert!(index.disputed_gap(&file));
    file.extents = vec![[512, 1024], [3072, 896]];
    assert!(!index.disputed_gap(&file)); // The head ends exactly at the next SOI.
    index.deleted_lengths.get_mut(&512).unwrap().bytes = file.size;
    assert!(index.claims_bytes(&file));
    file.extents = vec![[512, 512], [0, 1408]];
    assert!(!index.disputed_gap(&file));
    file.validation = "exfat_size_baseline_entropy";
    assert!(index.claims_bytes(&file));
}

#[test]
fn interleaving_needs_a_unique_disjoint_pair_and_adjacent_heads() {
    let file = |a, n, b| Found {
        kind: Kind::Jpeg,
        size: 1536,
        sha256: format!("{a}/{b}"),
        extents: vec![[a, n], [b, 1536 - n]],
        validation: "exfat_size_baseline_entropy",
        dimensions: None,
    };
    let a = vec![file(0, 512, 1024), file(0, 1024, 1536)];
    let b = vec![file(1024, 512, 2048), file(1024, 1024, 2560)];
    for groups in [[a.clone(), b.clone()], [b.clone(), a.clone()]] {
        assert_eq!(interleaved(&groups), Some([&a[1], &b[0]]));
    }
    let mut ambiguous = b.clone();
    ambiguous.push(file(1024, 512, 3584));
    assert!(interleaved(&[a.clone(), ambiguous]).is_none());
    let mut gap = a;
    gap[1] = file(0, 512, 1536);
    assert!(interleaved(&[gap, b]).is_none());
}

#[test]
fn reservations_do_not_depend_on_header_order() {
    let file = |first, tail| Found {
        kind: Kind::Jpeg,
        size: 1024,
        sha256: format!("{first}/{tail}"),
        extents: vec![[first, 512], [tail, 512]],
        validation: "exfat_size_baseline_entropy",
        dimensions: None,
    };
    for reverse in [false, true] {
        let mut groups = vec![vec![file(0, 1024)], vec![file(512, 1024), file(512, 1536)]];
        if reverse {
            groups.reverse();
        }
        let mut lane = Lane::default();
        resolve(groups, &mut lane, &|| false).unwrap();
        assert_eq!(lane.found, [file(0, 1024), file(512, 1536)]);
        assert_eq!(lane.ambiguous, 0);
    }
    for reverse in [false, true] {
        let mut groups = vec![
            vec![file(0, 2048)],
            vec![file(512, 2048), file(512, 2560)],
            vec![file(1024, 2560), file(1024, 3072)],
        ];
        if reverse {
            groups.reverse()
        }
        let mut lane = Lane::default();
        resolve(groups, &mut lane, &|| false).unwrap();
        assert_eq!(
            lane.found,
            [file(0, 2048), file(512, 2560), file(1024, 3072)]
        );
        assert_eq!(lane.ambiguous, 0);
    }
    let mut lane = Lane::default();
    assert_eq!(
        resolve(vec![vec![file(0, 1024)]], &mut lane, &|| true),
        Err(Error::Cancelled)
    );
    resolve(
        vec![vec![file(0, 1024)], vec![file(512, 1024)]],
        &mut lane,
        &|| false,
    )
    .unwrap();
    assert!(lane.found.is_empty());
    assert_eq!(lane.ambiguous, 2);
}

pub(super) fn pair(
    r: &mut Reader<'_>,
    map: &Allocation,
    lane: &mut Lane,
    start: u64,
    size: u64,
    claims: &Claims,
) -> Result<Vec<Found>> {
    r.checkpoint()?;
    let cluster = map.cluster;
    if start < map.area.start()
        || start >= map.end()
        || !(start - map.area.start()).is_multiple_of(cluster)
        || !(cluster + 1..=jpeg::REASSEMBLY_BYTES as u64).contains(&size)
    {
        return Ok(vec![]);
    }
    let left = RADIUS + size - cluster;
    let origin = map.area.start();
    let low = start.saturating_sub(left).max(origin);
    let low = origin + (low - origin) / cluster * cluster;
    let window = low..start.saturating_add(RADIUS + size);
    // At most 24 MiB including long reverse tails. The allocation map excludes
    // unread capture ranges. Never concatenate bytes across a gap in a run.
    let mut runs = Vec::new();
    for segment in map.free_runs(window, r.cancelled) {
        let segment = segment?;
        let mut data = vec![0; (segment.end - segment.start) as usize];
        let mut at = segment.start;
        for chunk in data.chunks_mut(64 << 10) {
            r.checkpoint()?;
            let before = lane.remaining;
            let result = lane.jpeg_cache.read(r, at, chunk, &mut lane.remaining);
            lane.reconstruction_bytes += before - lane.remaining;
            result.map_err(|e| {
                if e == Error::JpegBudget {
                    Error::Limit
                } else {
                    e
                }
            })?;
            at += chunk.len() as u64;
        }
        runs.push((segment, data));
    }
    fragments::assemble(&runs, (start, size), cluster, r.cancelled, claims)
}
