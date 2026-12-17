use super::entropy::{Decoder, Table};
use super::{CHECK_BYTES, Info, MAX_BYTES, Parsed, Reject, Validation, check, digest};

pub(super) struct Component {
    id: u8,
    pub h: u32,
    pub v: u32,
    quantizer: usize,
    seen: bool,
    bits: [u8; 64],
}

pub(super) struct Selector {
    pub index: usize,
    pub dc: usize,
    pub ac: usize,
}

#[derive(Default)]
pub(super) struct Frame {
    pub width: u32,
    pub height: u32,
    pub interval: u32,
    pub components: Vec<Component>,
    pub dc: [Option<Table>; 4],
    pub ac: [Option<Table>; 4],
    quantizers: [bool; 4],
    progressive: bool,
}

fn number(data: &[u8]) -> u32 {
    u16::from_be_bytes([data[0], data[1]]).into()
}

impl Frame {
    // Sampling factors and selectors were checked in begin() and selectors().
    pub(super) fn scan_units(&self, selectors: &[Selector]) -> u32 {
        let max_h = self.components.iter().map(|c| c.h).max().unwrap();
        let max_v = self.components.iter().map(|c| c.v).max().unwrap();
        let (h, v) = if selectors.len() == 1 {
            let c = &self.components[selectors[0].index];
            (c.h, c.v)
        } else {
            (1, 1)
        };
        (self.width * h).div_ceil(8 * max_h) * (self.height * v).div_ceil(8 * max_v)
    }

    fn begin(&mut self, payload: &[u8], progressive: bool) -> Parsed<()> {
        if !self.components.is_empty() || payload.len() < 6 || payload[0] != 8 {
            return Err(Reject::Frame);
        }
        self.progressive = progressive;
        self.height = number(&payload[1..]);
        self.width = number(&payload[3..]);
        let count = usize::from(payload[5]);
        if !(1..=40_000_000).contains(&(self.width * self.height))
            || !matches!(count, 1 | 3 | 4)
            || payload.len() != 6 + 3 * count
        {
            return Err(Reject::Frame);
        }
        let mut blocks = 0;
        for c in payload[6..].as_chunks::<3>().0 {
            let (h, v) = (u32::from(c[1] >> 4), u32::from(c[1] & 15));
            blocks += h * v;
            if self.components.iter().any(|x| x.id == c[0])
                || !(1..=4).contains(&h)
                || !(1..=4).contains(&v)
                || blocks > 10
                || c[2] > 3
            {
                return Err(Reject::Frame);
            }
            self.components.push(Component {
                id: c[0],
                h,
                v,
                quantizer: c[2].into(),
                seen: false,
                bits: [255; 64],
            });
        }
        Ok(())
    }

    fn quantization(&mut self, mut data: &[u8]) -> Parsed<()> {
        while let Some(&tag) = data.first() {
            let precision = usize::from(tag >> 4) + 1;
            let id = usize::from(tag & 15);
            let end = 1 + precision * 64;
            if precision > 2
                || id > 3
                || end > data.len()
                || data[1..end]
                    .chunks_exact(precision)
                    .any(|v| v.iter().all(|x| *x == 0))
            {
                return Err(Reject::Table);
            }
            self.quantizers[id] = true;
            data = &data[end..];
        }
        Ok(())
    }

    fn huffman(&mut self, mut data: &[u8], lookup: bool) -> Parsed<()> {
        while let Some(&tag) = data.first() {
            let counts = data.get(1..17).ok_or(Reject::Table)?;
            let n = counts.iter().map(|&x| usize::from(x)).sum::<usize>();
            let id = usize::from(tag & 15);
            if n > 256 || id > 3 || tag >> 4 > 1 || data.len() < 17 + n {
                return Err(Reject::Table);
            }
            let tables = if tag >> 4 == 0 {
                &mut self.dc
            } else {
                &mut self.ac
            };
            tables[id] = Some(Table::new(counts, &data[17..17 + n], lookup)?);
            data = &data[17 + n..];
        }
        Ok(())
    }

    fn selectors(&mut self, data: &[u8]) -> Parsed<Vec<Selector>> {
        let n = usize::from(*data.first().ok_or(Reject::Scan)?);
        if n == 0 || n > self.components.len() || data.len() != 4 + 2 * n {
            return Err(Reject::Scan);
        }
        let mut result = Vec::<Selector>::with_capacity(n);
        let ss = usize::from(data[1 + 2 * n]);
        let se = usize::from(data[2 + 2 * n]);
        let (high, low) = (data[3 + 2 * n] >> 4, data[3 + 2 * n] & 15);
        for pair in data[1..1 + 2 * n].as_chunks::<2>().0 {
            let index = self
                .components
                .iter()
                .position(|c| c.id == pair[0])
                .ok_or(Reject::Scan)?;
            let c = &mut self.components[index];
            let dc = usize::from(pair[1] >> 4);
            let ac = usize::from(pair[1] & 15);
            if dc > 3
                || ac > 3
                || result.iter().any(|s| s.index == index)
                || !self.quantizers[c.quantizer]
            {
                return Err(Reject::Scan);
            }
            if !self.progressive {
                if (ss, se, high, low) != (0, 63, 0, 0)
                    || c.seen
                    || self.dc[dc].is_none()
                    || self.ac[ac].is_none()
                {
                    return Err(Reject::Scan);
                }
            } else {
                if ss > se
                    || se > 63
                    || high > 13
                    || low > 13
                    || (high > 0 && low + 1 != high)
                    // Only the table used by this scan must be defined. Keep
                    // both selector range checks above, even on refinement.
                    || (ss == 0 && (se != 0 || (high == 0 && self.dc[dc].is_none())))
                    || (ss > 0 && (n != 1 || self.ac[ac].is_none() || c.bits[0] == 255))
                {
                    return Err(Reject::Scan);
                }
                for bit in &mut c.bits[ss..=se] {
                    if *bit != if high == 0 { 255 } else { high } {
                        return Err(Reject::Scan);
                    }
                    *bit = low;
                }
            }
            c.seen = true;
            result.push(Selector { index, dc, ac });
        }
        Ok(result)
    }
}

fn skip_fill(data: &[u8], mut at: usize, stop: &dyn Fn() -> bool) -> Parsed<usize> {
    while data.get(at) == Some(&255) {
        at += 1;
        if at.is_multiple_of(CHECK_BYTES) {
            check(stop)?;
        }
    }
    if at == data.len() {
        Err(Reject::Incomplete)
    } else {
        Ok(at)
    }
}

pub(super) fn entropy_end(
    data: &[u8],
    mut at: usize,
    stop: &dyn Fn() -> bool,
    expected_restarts: Option<u32>,
    examined: &mut usize,
) -> Parsed<usize> {
    *examined = data.len();
    let mut next = at;
    let mut restart = 0;
    while at < data.len() {
        if at >= next {
            check(stop)?;
            next = at + CHECK_BYTES;
        }
        let end = next.min(data.len());
        let block = &data[at..end];
        let Some(index) = memchr::memchr(255, block) else {
            at = end;
            continue;
        };
        let marker = at + index;
        let code = skip_fill(data, marker, stop)?;
        if !matches!(data[code], 0 | 0xd0..=0xd7) {
            *examined = code + 1;
            if expected_restarts.is_some_and(|n| n != restart) {
                return Err(Reject::Restart);
            }
            return Ok(marker);
        }
        // The sequence restarts at RST0 in every scan. Reject impossible
        // splices during marker traversal, before building coefficient masks.
        if let Some(total) = expected_restarts
            && data[code] != 0
        {
            if restart >= total || data[code] != 0xd0 + (restart % 8) as u8 {
                *examined = code + 1;
                return Err(Reject::Restart);
            }
            restart += 1;
        }
        at = code + 1;
    }
    Err(Reject::Incomplete)
}

pub(super) fn parse(
    data: &[u8],
    baseline_only: bool,
    decoder: &mut Decoder,
    stop: &dyn Fn() -> bool,
) -> Parsed<Info> {
    check(stop)?;
    let data = &data[..data.len().min(MAX_BYTES)];
    decoder.examined = data.len().min(2);
    decoder.first_scan = None;
    if !data.starts_with(&[255, 216]) {
        return Err(Reject::Marker);
    }
    let mut frame = Frame::default();
    let share = decoder.mask & 4 != 0;
    decoder.progressive.reset(data, share);
    decoder.cursor = 0;
    let mut at = 2;
    let mut segments = 0;
    while at < data.len() {
        check(stop)?;
        decoder.cursor = at;
        decoder.examined = at + 1;
        if data[at] != 255 {
            return Err(Reject::Marker);
        }
        decoder.examined = data.len();
        at = skip_fill(data, at, stop)?;
        let marker = data[at];
        at += 1;
        decoder.examined = (at + 2).min(data.len());
        match marker {
            0xd9 => {
                if frame.components.is_empty() || frame.components.iter().any(|c| !c.seen) {
                    return Err(Reject::Scan);
                }
                return Ok(Info {
                    width: frame.width,
                    height: frame.height,
                    size: at,
                    sha256: digest(&data[..at], stop)?,
                    validation: if frame.progressive {
                        Validation::ProgressiveEntropy
                    } else {
                        Validation::BaselineEntropy
                    },
                });
            }
            0 | 1 | 0xd0..=0xd8 => return Err(Reject::Marker),
            _ => {}
        }
        let size = number(data.get(at..at + 2).ok_or(Reject::Incomplete)?) as usize;
        if size < 2 {
            return Err(Reject::Marker);
        }
        let Some(payload) = data.get(at + 2..at + size) else {
            decoder.examined = data.len();
            decoder.cursor = data.len();
            return Err(Reject::Incomplete);
        };
        at += size;
        decoder.examined = at;
        segments += 1;
        if segments > 100_000 {
            return Err(Reject::Marker);
        }
        match marker {
            0xc2 if baseline_only => return Err(Reject::Frame),
            0xc0 | 0xc2 => frame.begin(payload, marker == 0xc2)?,
            0xdb => frame.quantization(payload)?,
            0xc4 => frame.huffman(payload, decoder.mask & 1 != 0)?,
            0xdd if payload.len() == 2 => frame.interval = number(payload),
            0xda => {
                let selectors = frame.selectors(payload)?;
                decoder.first_scan.get_or_insert(at);
                let early = (frame.progressive && !decoder.trace).then(|| {
                    // A splice can preserve RST0..RST7 order but drop entire cycles.
                    (frame.scan_units(&selectors) - 1)
                        .checked_div(frame.interval)
                        .unwrap_or(0)
                });
                let end = match entropy_end(data, at, stop, early, &mut decoder.examined) {
                    Err(Reject::Incomplete) if decoder.trace => data.len(),
                    other => other?,
                };
                if end == at {
                    return Err(Reject::EmptyEntropy);
                }
                if !frame.progressive {
                    decoder.validate(&data[..end], at, &frame, &selectors, stop)?;
                } else {
                    let progressive = &mut decoder.progressive;
                    if !progressive.reuse(end) {
                        progressive
                            .scan(&data[at..end], &frame, &selectors, payload, stop)
                            .inspect_err(|_| decoder.cursor = at + progressive.cursor)?;
                        if share && end < data.len() {
                            progressive.save(&data[..decoder.examined], end);
                        }
                    }
                    decoder.cursor = end;
                }
                at = end;
            }
            0xe0..=0xef | 0xfe => (),
            _ => return Err(Reject::Marker),
        }
    }
    Err(Reject::Incomplete)
}
