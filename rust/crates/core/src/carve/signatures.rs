use super::*;
use memchr::memmem::Finder;

const BLOCK: usize = 1 << 20;
const KEEP: usize = 7;
const NEEDLES: [&[u8]; 4] = [png::MAGIC, b"\xff\xd8\xff", b"PK\x03\x04", b"PK\x05\x06"];
const MAX_HITS: usize = 100_000;

/// Only a block whose bytes were fully read and dispatched can advance this
/// cursor. The pending jobs are offsets, never validated extents or paths.
#[derive(Debug, Default, PartialEq, Eq, Serialize)]
pub struct Index {
    cursor: u64,
    tail: Vec<u8>,
    pub signature_bytes: u64,
    pub(super) hits: [Vec<u64>; 4],
    pub(super) overflow_at: [Option<u64>; 4],
    #[serde(skip)]
    pub(super) deleted_lengths: std::collections::BTreeMap<u64, crate::fat::DeletedLength>,
}

struct Searchers([Option<Finder<'static>>; 4]);

impl Searchers {
    fn new(formats: &[Kind]) -> Self {
        let office = formats.iter().any(|k| matches!(k, Kind::Docx | Kind::Xlsx));
        let enabled = [
            formats.contains(&Kind::Png),
            formats.contains(&Kind::Jpeg),
            office,
            office,
        ];
        Self(std::array::from_fn(|i| {
            enabled[i].then(|| Finder::new(NEEDLES[i]))
        }))
    }
}

impl Index {
    pub fn set_deleted_lengths(
        &mut self,
        lengths: std::collections::BTreeMap<u64, crate::fat::DeletedLength>,
    ) {
        self.deleted_lengths = lengths;
    }

    pub fn cursor(&self) -> u64 {
        self.cursor
    }

    fn push(&mut self, searchers: &Searchers, at: u64, data: &[u8]) {
        if at != self.cursor {
            self.tail.clear();
        }
        let carry = self.tail.len();
        let mut boundary = [0; 2 * KEEP];
        let n = data.len().min(KEEP);
        boundary[..carry].copy_from_slice(&self.tail);
        boundary[carry..carry + n].copy_from_slice(&data[..n]);
        for (i, finder) in searchers.0.iter().enumerate() {
            let Some(finder) = finder else {
                continue;
            };
            if self.overflow_at[i].is_some() {
                continue;
            }
            let len = NEEDLES[i].len();
            let mut record = |pos| {
                if self.hits[i].len() >= MAX_HITS {
                    self.overflow_at[i].get_or_insert(pos);
                    false
                } else {
                    self.hits[i].push(pos);
                    true
                }
            };
            // Include only matches whose last byte arrived in this block.
            for j in carry.saturating_sub(len - 1)..carry {
                if boundary[j..carry + n].starts_with(NEEDLES[i])
                    && !record(at - (carry - j) as u64)
                {
                    break;
                }
            }
            let mut from = 0;
            while let Some(p) = finder.find(&data[from..]) {
                from += p;
                if !record(at + from as u64) {
                    break;
                }
                from += 1; // overlapping JPEG starts are possible
            }
        }
        self.tail.clear();
        if n == KEEP {
            self.tail.extend_from_slice(&data[data.len() - KEEP..]);
        } else {
            self.tail
                .extend_from_slice(&boundary[(carry + n).saturating_sub(KEEP)..carry + n]);
        }
        self.signature_bytes += data.len() as u64;
        self.cursor = at + data.len() as u64;
    }

    pub fn scan(
        &mut self,
        r: &mut Reader<'_>,
        map: &Allocation,
        formats: &[Kind],
        mut progress: impl FnMut(&Self) -> Result<()>,
    ) -> Result<()> {
        let searchers = Searchers::new(formats);
        let mut next = self.signature_bytes;
        for range in map.free_runs(self.cursor..map.end(), r.cancelled) {
            let run = range?;
            let mut at = run.start;
            while at < run.end {
                let n = (run.end - at).min(BLOCK as u64) as usize;
                self.push(&searchers, at, r.block(r.root(), at, n)?);
                at += n as u64;
                if self.signature_bytes >= next {
                    progress(self)?;
                    next = self.signature_bytes + (64 << 20);
                }
            }
        }
        r.checkpoint()?;
        if self.signature_bytes != map.free_bytes() {
            return Err(Error::InvalidSession);
        }
        progress(self)
    }

    /// Rebuild the saved prefix while hashing the image on reopen. Even a
    /// rewritten checkpoint with a matching checksum cannot inject work or
    /// silently skip signatures. This adds no separate prefix I/O.
    pub fn replay(
        cursor: u64,
        r: &mut Reader<'_>,
        map: &Allocation,
        formats: &[Kind],
    ) -> Result<(Self, String)> {
        if cursor > map.end() {
            return Err(Error::InvalidSession);
        }
        let searchers = Searchers::new(formats);
        let mut replay = Self::default();
        let mut digest = Sha256::new();
        let mut at = 0;
        let stop = r.cancelled;
        while at < r.root().length() {
            let size = (r.root().length() - at).min(BLOCK as u64);
            let bytes = r.block(r.root(), at, size as usize)?;
            digest.update(bytes);
            if at < cursor {
                for range in map.free_runs(at..cursor.min(at + size), stop) {
                    let run = range?;
                    replay.push(
                        &searchers,
                        run.start,
                        &bytes[(run.start - at) as usize..(run.end - at) as usize],
                    );
                }
            }
            at += size;
        }
        if replay.cursor != cursor {
            return Err(Error::InvalidSession);
        }
        Ok((replay, hex(&digest.finalize())))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Window;

    #[test]
    fn all_crossings_last_possible_start_and_discontinuous_runs() {
        let search = Searchers::new(&ALL);
        for (i, &magic) in NEEDLES.iter().enumerate() {
            for split in 1..magic.len() {
                let mut a = Index::default();
                a.push(&search, 123, &magic[..split]);
                a.push(&search, 123 + split as u64, &magic[split..]);
                a.push(&search, 123 + magic.len() as u64, &[0; 8]);
                assert_eq!(a.hits[i], [123]);
                let mut b = Index::default();
                b.push(&search, 123, &magic[..split]);
                b.push(&search, 124 + split as u64, &magic[split..]);
                assert!(b.hits[i].is_empty());
            }
            for n in 0..magic.len() {
                let mut a = Index::default();
                a.push(&search, 0, &magic[..n]);
                assert!(a.hits[i].is_empty());
            }
            let mut a = Index::default();
            for (n, byte) in magic.iter().enumerate() {
                a.push(&search, (1 << 40) + n as u64, &[*byte]);
            }
            assert_eq!(a.hits[i], [1 << 40]);
        }
        let mut a = Index::default();
        a.push(&search, 0, b"\xff\xd8\xff\xd8\xff");
        assert_eq!(a.hits[1], [0, 2]);
    }

    struct Sparse {
        size: u64,
        reads: Vec<(u64, usize)>,
        short: bool,
    }
    impl Source for Sparse {
        fn size(&self) -> u64 {
            self.size
        }
        fn read_at(&mut self, at: u64, b: &mut [u8]) -> Result<usize> {
            self.reads.push((at, b.len()));
            b.fill(0);
            b[..4].copy_from_slice(&png::MAGIC[4..]);
            let n = b.len();
            b[n - 4..].copy_from_slice(&png::MAGIC[..4]);
            Ok(n - usize::from(self.short))
        }
    }

    #[test]
    fn sparse_high_offset_gaps_discard_tails_and_short_reads_never_advance() {
        let base = 1 << 40;
        let mut src = Sparse {
            size: base + 4096,
            reads: vec![],
            short: false,
        };
        let mut map = Allocation::new(
            Window::whole(src.size).sub(base, 4096).unwrap(),
            512,
            vec![0b1010_0000],
        )
        .unwrap();
        map.exclude(base + 1023..base + 1025);
        assert_eq!(map.free_bytes(), 4 * 512);
        let mut i = Index::default();
        i.scan(
            &mut Reader::new(&mut src, &|| false).unwrap(),
            &map,
            &ALL,
            |_| Ok(()),
        )
        .unwrap();
        assert_eq!(
            src.reads,
            [(base, 512), (base + 1536, 1024), (base + 3072, 512)]
        );
        assert_eq!(i.signature_bytes, 2048);
        assert!(i.hits.iter().all(Vec::is_empty));
        src.short = true;
        let mut i = Index::default();
        assert_eq!(
            i.scan(
                &mut Reader::new(&mut src, &|| false).unwrap(),
                &map,
                &ALL,
                |_| Ok(())
            ),
            Err(Error::ShortRead)
        );
        assert_eq!(i, Index::default());
    }

    #[test]
    fn allocation_counts_ignore_padding_and_cancel_cannot_skip_an_unread_block() {
        for byte in 0..=255u8 {
            for n in 1..=8 {
                let map =
                    Allocation::new(Window::whole(n * 512), 512, vec![byte, 0, 0, 0, 0, 0, 0, 0])
                        .unwrap();
                let expected = (0..n).filter(|b| byte & (1 << b) == 0).count() as u64 * 512;
                assert_eq!(map.free_bytes(), expected);
                assert_eq!(
                    map.free_runs(0..map.end(), &|| false)
                        .map(|x| {
                            let a = x.unwrap();
                            a.end - a.start
                        })
                        .sum::<u64>(),
                    expected
                );
            }
        }
        let mut src = Sparse {
            size: 2 << 20,
            reads: vec![],
            short: false,
        };
        let map = Allocation::new(Window::whole(src.size), 512, vec![0; 512]).unwrap();
        let mut index = Index::default();
        let mut r = Reader::new(&mut src, &|| false).unwrap();
        assert_eq!(
            index.scan(&mut r, &map, &ALL, |_| Err(Error::Cancelled)),
            Err(Error::Cancelled)
        );
        assert_eq!(index.signature_bytes, 1 << 20);
        let (mut saved, _) = Index::replay(index.cursor(), &mut r, &map, &ALL).unwrap();
        assert_eq!(saved, index);
        saved.scan(&mut r, &map, &ALL, |_| Ok(())).unwrap();
        assert_eq!(saved.hits[0], [(1 << 20) - 4]);
    }
}
