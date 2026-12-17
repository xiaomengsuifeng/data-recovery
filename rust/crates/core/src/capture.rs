//! Healthy runs first. Only confirmed media errors enter the subdivision queue.
use crate::{Error, Result, Window, valid_sector};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, VecDeque};

pub const BLOCK: u64 = 16 << 20;
const MAX_RANGES: usize = 1_000_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Span {
    pub at: u64,
    pub len: u64,
}

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Record {
    pub span: Span,
    // None is an exhausted media error. An absent record is still pending.
    pub sha256: Option<String>,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct Gap {
    pub span: Span,
    pub state: &'static str,
}

pub struct Coverage {
    size: u64,
    sector: u64,
    rows: BTreeMap<u64, Record>,
    pub good: u64,
    pub bad: u64,
}

impl Coverage {
    pub fn new(size: u64, sector: u32) -> Result<Self> {
        valid_sector(sector)?;
        if size == 0 {
            return Err(Error::Empty);
        }
        if size.div_ceil(BLOCK) > MAX_RANGES as u64 {
            return Err(Error::Limit);
        }
        Ok(Self {
            size,
            sector: sector.into(),
            rows: BTreeMap::new(),
            good: 0,
            bad: 0,
        })
    }
    pub fn add(&mut self, row: Record) -> Result<()> {
        let Span { at, len } = row.span;
        Window::whole(self.size).sub(at, len)?;
        if self.rows.len() >= MAX_RANGES {
            return Err(Error::Limit);
        }
        if len == 0
            || len > BLOCK
            || !at.is_multiple_of(self.sector)
            || (at + len != self.size && !len.is_multiple_of(self.sector))
            || (row.sha256.is_none() && len > self.sector)
            || row.sha256.as_ref().is_some_and(|h| {
                h.len() != 64
                    || !h
                        .bytes()
                        .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
            })
        {
            return Err(Error::InvalidRecord);
        }
        if self
            .rows
            .range(..at + len)
            .next_back()
            .is_some_and(|(_, r)| r.span.at + r.span.len > at)
        {
            return Err(Error::Overlap);
        }
        if row.sha256.is_some() {
            self.good += len
        } else {
            self.bad += len
        }
        self.rows.insert(at, row);
        Ok(())
    }
    pub fn records(&self) -> impl Iterator<Item = &Record> {
        self.rows.values()
    }
    pub fn missing(&self, request: Span) -> Result<Vec<Gap>> {
        let Span { at, len } = request;
        Window::whole(self.size).sub(at, len)?;
        let end = at + len;
        let mut next = at;
        let mut gaps = vec![];
        let mut gap = |start, stop, state| {
            if start < stop {
                gaps.push(Gap {
                    span: Span {
                        at: start,
                        len: stop - start,
                    },
                    state,
                });
            }
        };
        for r in self.rows.range(..end).map(|(_, r)| r) {
            let right = (r.span.at + r.span.len).min(end);
            if right <= next {
                continue;
            }
            gap(next, r.span.at, "pending");
            if r.sha256.is_none() {
                gap(next.max(r.span.at), right, "bad");
            }
            next = right;
        }
        gap(next, end, "pending");
        Ok(gaps)
    }
    pub fn complete(&self) -> bool {
        self.good == self.size
    }
    pub fn pending(&self) -> u64 {
        self.size - self.good - self.bad
    }
    pub fn outstanding(&self) -> Result<Vec<Span>> {
        Ok(self
            .missing(Span {
                at: 0,
                len: self.size,
            })?
            .into_iter()
            .map(|g| g.span)
            .collect())
    }
}

#[derive(Debug, Default, Serialize)]
pub struct Reads {
    pub requests: u64,
    pub requested_bytes: u64,
    pub retry_bytes: u64,
    pub failed_requests: u64,
}

/// Each invocation owns exactly one read. No bytes from failed attempts
/// reach the commit callback. A second sector failure requires a fresh
/// identity check, performed by the read adapter on every media error.
pub fn collect(
    pending: Vec<Span>,
    sector: u32,
    read: impl FnMut(Span, &mut Vec<u8>) -> Result<()>,
    commit: impl FnMut(Span, Option<&[u8]>) -> Result<()>,
) -> Result<Reads> {
    collect_with(pending, sector, BLOCK, 1, read, commit)
}

pub fn collect_with(
    pending: Vec<Span>,
    sector: u32,
    block: u64,
    retries: u64,
    mut read: impl FnMut(Span, &mut Vec<u8>) -> Result<()>,
    mut commit: impl FnMut(Span, Option<&[u8]>) -> Result<()>,
) -> Result<Reads> {
    valid_sector(sector)?;
    let sector = u64::from(sector);
    let mut stats = Reads::default();
    if block < sector || block > BLOCK || !block.is_multiple_of(sector) || retries > 10 {
        return Err(Error::Bounds);
    }
    let mut data = Vec::new();
    let mut queue = VecDeque::new();
    for span in pending {
        if span.len == 0
            || span.at.checked_add(span.len).is_none()
            || !span.at.is_multiple_of(sector)
        {
            return Err(Error::Bounds);
        }
        queue.push_back((span, block));
    }
    while let Some((span, step)) = queue.pop_front() {
        let mut at = span.at;
        let end = at + span.len;
        while at < end {
            let part = Span {
                at,
                len: step.min(end - at),
            };
            if stats.requests >= 4 * MAX_RANGES as u64 {
                return Err(Error::Limit);
            }
            let mut attempt = |retry: bool| {
                stats.requests += 1;
                stats.requested_bytes += part.len;
                if retry {
                    stats.retry_bytes += part.len
                }
                match read(part, &mut data) {
                    Ok(()) if data.len() == part.len as usize => Ok(true),
                    Ok(()) => Err(Error::ShortRead),
                    Err(Error::Media) => {
                        stats.failed_requests += 1;
                        Ok(false)
                    }
                    Err(e) => Err(e),
                }
            };
            if attempt(step != block)? {
                commit(part, Some(&data))?;
            } else if part.len <= sector {
                // Defer even a short last sector until all healthy blocks ran.
                if step == sector {
                    let mut ok = false;
                    for _ in 0..retries {
                        if attempt(true)? {
                            ok = true;
                            break;
                        }
                    }
                    commit(part, ok.then_some(data.as_slice()))?;
                } else {
                    queue.push_back((part, sector));
                }
            } else {
                if queue.len() >= MAX_RANGES {
                    return Err(Error::Limit);
                }
                let smaller = (step / 16 / sector).max(1) * sector;
                queue.push_back((part, smaller));
            }
            at += part.len;
        }
    }
    Ok(stats)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_intersections_include_metadata_and_real_zero_is_not_a_gap() {
        let mut c = Coverage::new(2049, 512).unwrap();
        let good = |at, len| Record {
            span: Span { at, len },
            sha256: Some("0".repeat(64)),
        };
        c.add(good(1024, 512)).unwrap();
        c.add(good(0, 512)).unwrap();
        c.add(Record {
            span: Span { at: 512, len: 512 },
            sha256: None,
        })
        .unwrap();
        c.add(good(2048, 1)).unwrap();
        assert_eq!(
            c.missing(Span { at: 500, len: 1100 }).unwrap(),
            vec![
                Gap {
                    span: Span { at: 512, len: 512 },
                    state: "bad"
                },
                Gap {
                    span: Span { at: 1536, len: 64 },
                    state: "pending"
                }
            ]
        );
        assert!(c.missing(Span { at: 0, len: 512 }).unwrap().is_empty());
        assert!(c.missing(Span { at: 513, len: 0 }).unwrap().is_empty());
        assert_eq!(
            c.missing(Span {
                at: u64::MAX,
                len: 4
            }),
            Err(Error::Overflow)
        );
        assert_eq!(c.add(good(0, 1024)), Err(Error::Overlap));
        assert_eq!(c.add(good(1, 512)), Err(Error::InvalidRecord));
        assert_eq!(c.add(good(2048, 2)), Err(Error::Bounds));
        assert_eq!(c.add(good(512, 0)), Err(Error::InvalidRecord));
        assert_eq!((c.good, c.bad, c.pending()), (1025, 512, 512));
    }

    #[test]
    fn defer_faults_then_reduce_to_one_sector_and_retry_boundedly() {
        for sector in [512, 1024, 2048, 4096] {
            let len = 2 * BLOCK + 13;
            let mut c = Coverage::new(len, sector).unwrap();
            let mut offsets = vec![];
            let stats = collect(
                c.outstanding().unwrap(),
                sector,
                |s, buf| {
                    offsets.push(s.at);
                    buf.resize(s.len as usize, 0);
                    if s.at == 0 || s.at + s.len == len {
                        Err(Error::Media)
                    } else {
                        Ok(())
                    }
                },
                |span, data| {
                    c.add(Record {
                        span,
                        sha256: data.map(|_| "a".repeat(64)),
                    })
                },
            )
            .unwrap();
            assert_eq!(&offsets[..3], &[0, BLOCK, BLOCK * 2]);
            assert!(stats.retry_bytes > 0 && stats.requests < 100);
            assert_eq!((c.bad, c.pending()), (sector as u64 + 13, 0));
        }
    }

    #[test]
    fn compare_with_byte_map_for_random_unaligned_intersections() {
        let mut seed = 971612u64;
        let mut rand = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            seed >> 32
        };
        let mut reference = vec!["pending"; 512 * 128 + 63];
        let size = reference.len() as u64;
        let mut map = Coverage::new(size, 512).unwrap();
        for i in (0..129).rev() {
            let span = Span {
                at: i * 512,
                len: (size - i * 512).min(512),
            };
            let state = rand() % 3;
            if state == 0 {
                continue;
            }
            map.add(Record {
                span,
                sha256: (state == 1).then(|| "1".repeat(64)),
            })
            .unwrap();
            reference[span.at as usize..(span.at + span.len) as usize].fill(if state == 1 {
                "good"
            } else {
                "bad"
            });
        }
        for _ in 0..4096 {
            let at = rand() % (size + 1);
            let len = (rand() % 2049).min(size - at);
            let mut seen = vec!["good"; len as usize];
            for gap in map.missing(Span { at, len }).unwrap() {
                let lo = (gap.span.at - at) as usize;
                seen[lo..lo + gap.span.len as usize].fill(gap.state);
            }
            assert_eq!(seen, reference[at as usize..(at + len) as usize]);
        }
    }

    #[test]
    fn short_buffers_and_failed_commits_cannot_advance() {
        let run = vec![Span {
            at: 0,
            len: BLOCK + 512,
        }];
        let mut reads = 0;
        let result = collect(
            run.clone(),
            512,
            |part, buf| {
                reads += 1;
                buf.resize(part.len as usize, 0);
                Ok(())
            },
            |_, _| Err(Error::Output),
        );
        assert_eq!(result.unwrap_err(), Error::Output);
        assert_eq!(reads, 1);
        assert_eq!(
            collect(run, 512, |_, _| Ok(()), |_, _| panic!()).unwrap_err(),
            Error::ShortRead
        );
    }

    #[test]
    fn uncertain_failures_never_become_permanent_media_errors() {
        assert!(matches!(Coverage::new(0, 512), Err(Error::Empty)));
        assert!(matches!(Coverage::new(1, 513), Err(Error::SectorSize)));
        assert!(matches!(Coverage::new(u64::MAX, 512), Err(Error::Limit)));
        for e in [
            Error::ShortRead,
            Error::Truncated,
            Error::Timeout,
            Error::Disconnected,
            Error::SourceChanged,
            Error::Cancelled,
            Error::AccessDenied,
            Error::Io,
        ] {
            assert_eq!(
                collect(
                    vec![Span { at: 0, len: 512 }],
                    512,
                    |_, _| Err(e),
                    |_, _| panic!()
                )
                .unwrap_err(),
                e
            );
        }
    }
}
