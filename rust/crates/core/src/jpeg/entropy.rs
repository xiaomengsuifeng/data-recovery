use super::markers::{Frame, Selector};
use super::{CHECK_BYTES, Parsed, Reject, check};
use std::collections::HashMap;

mod progressive;
pub(super) use progressive::Progressive;

/// Canonical codes by length, excluding the all-ones padding code.
pub(super) struct Table {
    first: [u32; 16],
    offsets: [usize; 17],
    symbols: [u8; 256],
    fast: Option<[u16; 256]>,
}

impl Table {
    pub fn new(counts: &[u8], symbols: &[u8], lookup: bool) -> Parsed<Self> {
        if symbols.is_empty() || symbols.len() > 256 {
            return Err(Reject::Table);
        }
        let mut first = [0; 16];
        let mut offsets = [0; 17];
        let mut code = 0;
        for (i, &count) in counts.iter().enumerate() {
            first[i] = code;
            code += u32::from(count);
            if count > 0 && code >= 2 << i {
                return Err(Reject::Table);
            }
            offsets[i + 1] = offsets[i] + usize::from(count);
            code <<= 1;
        }
        let fast = lookup.then(|| {
            let mut entries = [0; 256];
            for i in 0..8 {
                let span = 128 >> i;
                let mut at = first[i] as usize * span;
                for &value in &symbols[offsets[i]..offsets[i + 1]] {
                    entries[at..at + span].fill(((i as u16 + 1) << 8) | u16::from(value));
                    at += span;
                }
            }
            entries
        });
        let mut values = [0; 256];
        values[..symbols.len()].copy_from_slice(symbols);
        Ok(Self {
            first,
            offsets,
            symbols: values,
            fast,
        })
    }
}

#[derive(Default, Clone, Copy)]
struct State {
    at: usize,
    bits: u8,
    buffer: u64,
    mcu: u32,
    restart: u8,
}

impl State {
    // Only prefetch plain bytes. Stuffing, restart markers and the last
    // bytes of a scan always use the exact byte path below.
    #[inline]
    fn prefetch(&mut self, data: &[u8]) {
        if let Some(chunk) = data.get(self.at..self.at + 8) {
            let word = u64::from_be_bytes(chunk.try_into().unwrap());
            let ff = (!word).wrapping_sub(0x0101_0101_0101_0101) & word & 0x8080_8080_8080_8080;
            if ff == 0 {
                self.buffer = (self.buffer << 48) | (word >> 16);
                self.bits += 48;
                self.at += 6;
            }
        }
    }

    #[inline]
    fn position(&self) -> usize {
        self.at - usize::from(self.bits / 8)
    }

    // Never bind a checkpoint or padding check to unconsumed lookahead.
    fn consumed(mut self) -> Self {
        self.at = self.position();
        self.buffer >>= self.bits / 8 * 8;
        self.bits %= 8;
        self
    }

    #[inline]
    fn take(&mut self, data: &[u8], n: u8) -> Parsed<u32> {
        if self.bits < n {
            self.prefetch(data);
        }
        while self.bits < n {
            let byte = *data.get(self.at).ok_or(Reject::ShortEntropy)?;
            self.at += 1;
            if byte == 255 {
                if data.get(self.at) != Some(&0) {
                    return Err(Reject::Restart);
                }
                self.at += 1;
            }
            self.buffer = (self.buffer << 8) | u64::from(byte);
            self.bits += 8;
        }
        self.bits -= n;
        let value = self.buffer >> self.bits;
        self.buffer &= (1 << self.bits) - 1;
        Ok(value as u32)
    }

    fn symbol(&mut self, data: &[u8], table: &Table) -> Parsed<u8> {
        if let Some(lut) = &table.fast {
            if self.bits < 8 {
                self.prefetch(data);
            }
            if self.bits >= 8 {
                let entry = lut[(self.buffer >> (self.bits - 8)) as usize];
                let len = (entry >> 8) as u8;
                if len != 0 {
                    self.bits -= len;
                    self.buffer &= (1 << self.bits) - 1;
                    return Ok(entry as u8);
                }
            } else if let Some(&byte) = data.get(self.at) {
                let window = (self.buffer << 8) | u64::from(byte);
                let entry = lut[(window >> self.bits) as usize];
                let len = (entry >> 8) as u8;
                if len != 0 {
                    self.take(data, len)?;
                    return Ok(entry as u8);
                }
            }
        }
        let mut code = 0;
        for i in 0..16 {
            code = (code << 1) | self.take(data, 1)?;
            let index = code.wrapping_sub(table.first[i]) as usize;
            if index < table.offsets[i + 1] - table.offsets[i] {
                return Ok(table.symbols[index + table.offsets[i]]);
            }
        }
        Err(Reject::Huffman)
    }

    fn align(&mut self) -> Parsed<()> {
        *self = self.consumed();
        if self.buffer != (1 << self.bits) - 1 {
            return Err(Reject::Padding);
        }
        self.buffer = 0;
        self.bits = 0;
        Ok(())
    }

    fn restart(&mut self, data: &[u8], stop: &dyn Fn() -> bool) -> Parsed<()> {
        self.align()?;
        while data.get(self.at..self.at + 2) == Some(&[255, 255]) {
            self.at += 1;
            if self.at.is_multiple_of(CHECK_BYTES) {
                check(stop)?;
            }
        }
        if data.get(self.at..self.at + 2) != Some(&[255, 0xd0 + self.restart]) {
            return Err(Reject::Restart);
        }
        self.at += 2;
        self.restart = (self.restart + 1) % 8;
        Ok(())
    }

    fn block(&mut self, data: &[u8], dc: &Table, ac: &Table) -> Parsed<()> {
        let size = self.symbol(data, dc)?;
        if size > 11 {
            return Err(Reject::Coefficient);
        }
        self.take(data, size)?;
        let mut coefficient = 1;
        while coefficient < 64 {
            let symbol = self.symbol(data, ac)?;
            let (run, size) = (symbol >> 4, symbol & 15);
            match (run, size) {
                (0, 0) => break,
                (15, 0) => coefficient += 16,
                (_, 1..=10) => {
                    coefficient += run + 1;
                    if coefficient > 64 {
                        return Err(Reject::Coefficient);
                    }
                    self.take(data, size)?;
                }
                _ => return Err(Reject::Coefficient),
            }
        }
        if coefficient > 64 {
            return Err(Reject::Coefficient);
        }
        Ok(())
    }
}

const EXACT_BYTES: usize = 8 << 20;
const PREFIX_BYTES: usize = 256 << 10;
const MAX_STATES: usize = 2048;

#[derive(Default)]
struct Prefix {
    input: Vec<u8>,
    start: usize,
    states: Vec<State>,
    limit: usize,
}

impl Prefix {
    fn resume(&self, input: &[u8], start: usize) -> State {
        if start != self.start || self.states.is_empty() || !self.input.starts_with(&input[..start])
        {
            return State::default();
        }
        let a = &self.input[start..];
        let b = &input[start..];
        let common = a
            .iter()
            .zip(b)
            .position(|(x, y)| x != y)
            .unwrap_or(a.len().min(b.len()));
        self.states
            .iter()
            .rev()
            .find(|s| s.at <= common)
            .copied()
            .unwrap_or_default()
    }
}

/// Owned by one search. The complete marker stream up to the entropy
/// boundary binds the tables, frame, selectors and restart interval. Hash
/// lookup is followed by byte equality, never digest equality alone.
#[derive(Default)]
pub(super) struct Decoder {
    pub progressive: Progressive,
    pub trace: bool,
    pub cursor: usize,
    pub examined: usize,
    pub first_scan: Option<usize>,
    pub mask: u8,
    pub calls: u64,
    pub mcus: u64,
    pub hits: u64,
    pub resumes: u64,
    pub reused_mcus: u64,
    exact: HashMap<Vec<u8>, (usize, Parsed<()>)>,
    bytes: usize,
    prefix: Prefix,
    scratch: Prefix,
}

impl Decoder {
    pub fn new(mask: u8) -> Self {
        Self {
            mask,
            ..Self::default()
        }
    }

    pub fn validate(
        &mut self,
        input: &[u8],
        start: usize,
        frame: &Frame,
        selectors: &[Selector],
        stop: &dyn Fn() -> bool,
    ) -> Parsed<()> {
        check(stop)?;
        self.calls += 1;
        // A cached verdict has no MCU failure cursor.
        let exact = !self.trace && self.mask & 2 != 0 && input.len() <= PREFIX_BYTES;
        if exact
            && let Some(&(split, result)) = self.exact.get(input)
            && split == start
        {
            self.hits += 1;
            return result;
        }
        let share = self.mask & 4 != 0 && start < PREFIX_BYTES;
        let mut next = std::mem::take(&mut self.scratch);
        next.states.clear();
        next.start = start;
        next.limit = if share {
            input.len().min(PREFIX_BYTES)
        } else {
            0
        };
        if share {
            let state = self.prefix.resume(input, start);
            if state.mcu > 0 {
                self.resumes += 1;
                self.reused_mcus += u64::from(state.mcu);
                next.states.extend(
                    self.prefix
                        .states
                        .iter()
                        .take_while(|s| s.mcu <= state.mcu)
                        .copied(),
                );
            }
        }
        let result = self.decode(&input[start..], frame, selectors, stop, &mut next);
        if result == Err(Reject::Cancelled) {
            return result;
        }
        check(stop)?;
        if exact && self.exact.len() < 256 && self.bytes + input.len() <= EXACT_BYTES {
            self.bytes += input.len();
            self.exact.insert(input.to_vec(), (start, result));
        }
        if let Some(last) = next.states.last()
            && (next.states.len() > self.prefix.states.len()
                || start != self.prefix.start
                || !self.prefix.input.starts_with(&input[..start]))
        {
            next.input.clear();
            next.input.extend_from_slice(&input[..start + last.at]);
            std::mem::swap(&mut self.prefix, &mut next);
        }
        self.scratch = next;
        result
    }

    fn decode(
        &mut self,
        data: &[u8],
        frame: &Frame,
        selectors: &[Selector],
        stop: &dyn Fn() -> bool,
        next: &mut Prefix,
    ) -> Parsed<()> {
        let max_h = frame
            .components
            .iter()
            .map(|c| c.h)
            .max()
            .ok_or(Reject::Frame)?;
        let max_v = frame
            .components
            .iter()
            .map(|c| c.v)
            .max()
            .ok_or(Reject::Frame)?;
        let (h, v) = if selectors.len() == 1 {
            let c = &frame.components[selectors[0].index];
            (c.h, c.v)
        } else {
            (1, 1)
        };
        let total = (frame.width * h).div_ceil(8 * max_h) * (frame.height * v).div_ceil(8 * max_v);
        let mut blocks = Vec::with_capacity(10);
        for s in selectors {
            let dc = frame.dc[s.dc].as_ref().ok_or(Reject::Table)?;
            let ac = frame.ac[s.ac].as_ref().ok_or(Reject::Table)?;
            let c = &frame.components[s.index];
            let count = if selectors.len() == 1 { 1 } else { c.h * c.v };
            blocks.extend(std::iter::repeat_n((dc, ac), count as usize));
        }
        let mut state = next.states.last().copied().unwrap_or_default();
        while state.mcu < total {
            self.cursor = next.start + state.position();
            if state.mcu.is_multiple_of(256) {
                check(stop)?;
            }
            if frame.interval > 0 && state.mcu > 0 && state.mcu.is_multiple_of(frame.interval) {
                state.restart(data, stop)?;
            }
            for &(dc, ac) in &blocks {
                state.block(data, dc, ac)?;
            }
            state.mcu += 1;
            self.mcus += 1;
            if state.mcu.is_multiple_of(4)
                && next.states.len() < MAX_STATES
                && state.position() + next.start <= next.limit
            {
                next.states.push(state.consumed());
            }
        }
        self.cursor = next.start + state.position();
        state.align()?;
        if state.at != data.len() {
            return Err(Reject::ExtraEntropy);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lookahead_matches_exact_reads_through_stuffing_and_checkpoints() {
        let mut seed = 41474819u32;
        let mut data = vec![];
        let mut plain = vec![];
        for i in 0..32768 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let b = if i % 79 == 0 { 255 } else { (seed >> 24) as u8 };
            plain.push(b);
            data.push(b);
            if b == 255 {
                data.push(0);
            }
        }
        let mut state = State::default();
        let mut pos = 0;
        for i in 0..40000 {
            let n = (i * 13 % 17) as u8;
            if pos + n as usize > plain.len() * 8 {
                break;
            }
            let mut expected = 0u32;
            for _ in 0..n {
                expected = (expected << 1) | u32::from((plain[pos / 8] >> (7 - pos % 8)) & 1);
                pos += 1;
            }
            assert_eq!(state.take(&data, n).unwrap(), expected);
            if i % 31 == 0 {
                state = state.consumed();
            }
        }
    }
}
