use super::*;

pub(super) const MAGIC: &[u8; 8] = b"\x89PNG\r\n\x1a\n";
const MAX: u64 = 256 << 20;
const PAIR: u64 = 8 << 20;
const RADIUS: u64 = 4 << 20;

struct View<'a> {
    head: [u64; 2],
    tail: [u64; 2],
    pos: u64,
    hash: Sha256,
    prefix: Option<&'a mut Vec<u8>>,
}

impl View<'_> {
    fn new(start: u64, head: u64, tail: [u64; 2]) -> Self {
        Self {
            head: [start, head],
            tail,
            pos: 0,
            hash: Sha256::new(),
            prefix: None,
        }
    }
    fn read(&mut self, r: &mut Reader<'_>, lane: &mut Lane, out: &mut [u8]) -> Result<()> {
        if self.pos + out.len() as u64 > self.head[1] + self.tail[1] {
            return Err(Error::InvalidRecord);
        }
        let n = self.head[1].saturating_sub(self.pos).min(out.len() as u64) as usize;
        if n > 0 {
            let pos = self.pos as usize;
            let mut used = 0;
            if let Some(cache) = &mut self.prefix
                && pos < 65536
            {
                r.checkpoint()?;
                used = n.min(65536 - pos);
                let cached = cache.len().saturating_sub(pos).min(used);
                out[..cached].copy_from_slice(&cache[pos..pos + cached]);
                if cached < used {
                    lane.read(
                        r,
                        self.head[0] + self.pos + cached as u64,
                        &mut out[cached..used],
                        true,
                    )?;
                    cache.extend_from_slice(&out[cached..used]);
                }
            }
            if used < n {
                lane.read(
                    r,
                    self.head[0] + self.pos + used as u64,
                    &mut out[used..n],
                    self.tail[1] > 0,
                )?;
            }
        }
        if n < out.len() {
            lane.read(
                r,
                self.tail[0] + (self.pos + n as u64 - self.head[1]),
                &mut out[n..],
                true,
            )?;
        }
        self.pos += out.len() as u64;
        self.hash.update(out);
        Ok(())
    }

    fn parse(
        mut self,
        r: &mut Reader<'_>,
        lane: &mut Lane,
        buf: &mut [u8],
        header: &([u8; 33], [u32; 2]),
    ) -> Result<Found> {
        let (header, dimensions) = header;
        let dimensions = *dimensions;
        self.hash.update(header);
        self.pos = header.len() as u64;
        let (depth, colour) = (header[24], header[25]);
        let (mut palette, mut idat, mut ended, mut bytes) = (false, false, false, 0u64);
        for _ in 1..100_000 {
            let mut b = [0; 8];
            self.read(r, lane, &mut b)?;
            let size = be(&b) as u64;
            let kind = &b[4..];
            if size + 4 + self.pos > self.head[1] + self.tail[1]
                || !kind.iter().all(u8::is_ascii_alphabetic)
                || !kind[2].is_ascii_uppercase()
            {
                return Err(Error::InvalidRecord);
            }
            match kind {
                b"PLTE" => {
                    if palette
                        || idat
                        || matches!(colour, 0 | 4)
                        || !(3..=768).contains(&size)
                        || !size.is_multiple_of(3)
                        || (colour == 3 && size / 3 > 1 << depth)
                    {
                        return Err(Error::InvalidRecord);
                    }
                    palette = true;
                }
                b"IDAT" => {
                    if ended || (colour == 3 && !palette) {
                        return Err(Error::InvalidRecord);
                    }
                    idat = true;
                    bytes += size;
                }
                b"IEND" if size == 0 && bytes > 0 => (),
                b"acTL" | b"fcTL" | b"fdAT" => return Err(Error::InvalidRecord),
                _ if kind[0].is_ascii_uppercase() => return Err(Error::InvalidRecord),
                _ => ended |= idat,
            }
            let mut crc = crc32fast::Hasher::new();
            crc.update(kind);
            let mut left = size as usize;
            while left != 0 {
                let len = buf.len().min(left);
                self.read(r, lane, &mut buf[..len])?;
                crc.update(&buf[..len]);
                left -= len;
            }
            let mut check = [0; 4];
            self.read(r, lane, &mut check)?;
            if crc.finalize().to_be_bytes() != check {
                return Err(Error::BadCrc);
            }
            if kind == b"IEND" {
                let mut extents = vec![[self.head[0], self.pos.min(self.head[1])]];
                if self.pos > self.head[1] {
                    extents.push([self.tail[0], self.pos - self.head[1]]);
                }
                return Ok(Found {
                    kind: Kind::Png,
                    size: self.pos,
                    sha256: hex(&self.hash.finalize()),
                    extents,
                    validation: "png_structure_crc",
                    dimensions: Some(dimensions),
                });
            }
        }
        Err(Error::InvalidRecord)
    }
}

fn be(bytes: &[u8]) -> u32 {
    u32::from_be_bytes(bytes[..4].try_into().unwrap())
}

#[test]
fn prefix_cache_never_includes_a_previous_tail() {
    struct Bytes;
    impl Source for Bytes {
        fn size(&self) -> u64 {
            64
        }
        fn read_at(&mut self, at: u64, out: &mut [u8]) -> Result<usize> {
            for (i, b) in out.iter_mut().enumerate() {
                *b = at as u8 + i as u8;
            }
            Ok(out.len())
        }
    }
    let mut src = Bytes;
    let mut r = Reader::new(&mut src, &|| false).unwrap();
    let mut lane = Lane {
        remaining: 64,
        ..Default::default()
    };
    let mut prefix = vec![];
    for tail in [16, 32] {
        let mut view = View::new(0, 4, [tail, 2]);
        view.prefix = Some(&mut prefix);
        let mut b = [0; 6];
        view.read(&mut r, &mut lane, &mut b).unwrap();
        assert_eq!(b, [0, 1, 2, 3, tail as u8, tail as u8 + 1]);
    }
    assert_eq!(lane.reconstruction_bytes, 8);
}
fn ihdr(b: &[u8; 33]) -> Result<[u32; 2]> {
    let dim = [be(&b[16..]), be(&b[20..])];
    if &b[..8] != MAGIC
        || &b[8..16] != b"\0\0\0\rIHDR"
        || crc32fast::hash(&b[12..29]) != be(&b[29..])
        || dim.iter().any(|n| !(1..=0x7fffffff).contains(n))
        || !matches!(
            (b[25], b[24]),
            (0, 1 | 2 | 4 | 8 | 16) | (2 | 4 | 6, 8 | 16) | (3, 1 | 2 | 4 | 8)
        )
        || b[26..28] != [0, 0]
        || b[28] > 1
    {
        return Err(Error::InvalidRecord);
    }
    Ok(dim)
}

pub(super) fn probe(
    r: &mut Reader<'_>,
    map: &Allocation,
    lane: &mut Lane,
    start: u64,
    end: u64,
    reassemble: bool,
) -> Result<Option<Found>> {
    let mut header = [0; 33];
    if end - start < header.len() as u64 {
        return Err(Error::InvalidRecord);
    }
    lane.read(r, start, &mut header, false)?;
    let header = (header, ihdr(&header)?);
    let mut buf = std::mem::take(&mut lane.png_buffer);
    buf.resize(65536, 0);
    let view = View::new(start, (end - start).min(MAX), [0, 0]);
    let result = view.parse(r, lane, &mut buf, &header);
    let now = Instant::now();
    let result = match result {
        Err(Error::InvalidRecord | Error::BadCrc) if reassemble => {
            pairs(r, map, lane, start, end, &mut buf, header)
        }
        other => {
            lane.png_buffer = buf;
            return other.map(Some);
        }
    };
    lane.png_buffer = buf;
    lane.reconstruction_s += now.elapsed().as_secs_f64();
    result
}

fn pairs(
    r: &mut Reader<'_>,
    map: &Allocation,
    lane: &mut Lane,
    start: u64,
    end: u64,
    buf: &mut [u8],
    header: ([u8; 33], [u32; 2]),
) -> Result<Option<Found>> {
    let origin = map.area.start();
    let first = origin + ((start - origin) / map.cluster + 1) * map.cluster;
    let last = end.min(start.saturating_add(PAIR - 1));
    let cuts: Vec<_> = (first..=last)
        .step_by(map.cluster as usize)
        .take(8)
        .filter(|cut| cut - start >= 33)
        .collect();
    if cuts.is_empty() {
        return Ok(None);
    }
    let right = start.saturating_add(RADIUS);
    let mut locations = vec![];
    for range in map.free_runs(
        start.saturating_sub(RADIUS)..right.saturating_add(PAIR),
        r.cancelled,
    ) {
        let run = range?;
        if run.start >= right {
            break;
        }
        let at = origin + (run.start - origin).div_ceil(map.cluster) * map.cluster;
        for tail in (at..right.min(run.end)).step_by(map.cluster as usize) {
            if !(start..first).contains(&tail) {
                locations.push((tail, run.end));
            }
        }
    }
    locations.sort_unstable_by_key(|&(at, _)| (at.abs_diff(start), at));
    if locations.len() > 128
        || last - first >= 8 * map.cluster
        || right < map.end()
        || start - origin > RADIUS
    {
        lane.bounded_searches += 1;
    }
    let mut match_file: Option<Found> = None;
    let mut prefix = header.0.to_vec();
    for (tail, end) in locations.into_iter().take(128) {
        for &cut in &cuts {
            r.checkpoint()?;
            if (start..=cut).contains(&tail) {
                continue;
            }
            let head = cut - start;
            let n = (if tail < start { end.min(start) } else { end } - tail).min(PAIR - head);
            let mut view = View::new(start, head, [tail, n]);
            view.prefix = Some(&mut prefix);
            let file = match view.parse(r, lane, buf, &header) {
                Ok(f) if f.extents.len() == 2 => f,
                Ok(_) | Err(Error::InvalidRecord | Error::BadCrc) => continue,
                Err(e) => return Err(e),
            };
            if match_file.as_ref().is_some_and(|f| f.sha256 != file.sha256) {
                lane.ambiguous += 1;
                return Ok(None);
            }
            match_file.get_or_insert(file);
        }
    }
    Ok(match_file)
}
