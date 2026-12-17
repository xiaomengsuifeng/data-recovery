//! T.81 Annex G. AC refinement consumes a bit for every previously nonzero
//! coefficient. One 64-bit significance mask per real block suffices. Padded
//! interleaved DC blocks never appear in the single-component AC scans.
use super::{Frame, Parsed, Reject, Selector, State, Table, check};

const MAX_CHECKPOINTS: usize = 16;
const MAX_SAVED_WORDS: usize = 512 << 10;

struct Checkpoint {
    examined: usize,
    end: usize,
    masks: [Vec<u64>; 4],
    words: usize,
}

#[derive(Default)]
pub(in crate::jpeg) struct Progressive {
    masks: [Vec<u64>; 4],
    pub cursor: usize,
    saved_input: Vec<u8>,
    checkpoints: Vec<Checkpoint>,
    saved_words: usize,
    reuse_index: Option<usize>,
    reuse_until: usize,
    #[cfg(test)]
    pub reused_scans: usize,
}

impl Progressive {
    pub fn reset(&mut self, data: &[u8], share: bool) {
        self.cursor = 0;
        for mask in &mut self.masks {
            mask.clear();
        }
        self.reuse_index = None;
        self.reuse_until = 0;
        if !share || self.checkpoints.is_empty() {
            return;
        }
        let common = self
            .saved_input
            .iter()
            .zip(data)
            .position(|(a, b)| a != b)
            .unwrap_or(self.saved_input.len().min(data.len()));
        if let Some(index) = self
            .checkpoints
            .iter()
            .rposition(|cp| cp.examined <= common)
        {
            self.reuse_index = Some(index);
            self.reuse_until = self.checkpoints[index].end;
        }
    }

    // The key includes the marker terminating the scan, including fill bytes.
    // A partial entropy buffer must never become a verified checkpoint.
    pub fn reuse(&mut self, end: usize) -> bool {
        if end > self.reuse_until {
            return false;
        }
        if end == self.reuse_until
            && let Some(index) = self.reuse_index
        {
            self.masks.clone_from(&self.checkpoints[index].masks);
        }
        #[cfg(test)]
        {
            self.reused_scans += 1;
        }
        true
    }

    pub fn save(&mut self, input: &[u8], end: usize) {
        let words = self.masks.iter().map(Vec::len).sum::<usize>();
        if input.len() > super::PREFIX_BYTES || end >= input.len() || words > 256 << 10 {
            return;
        }
        let common = self
            .saved_input
            .iter()
            .zip(input)
            .position(|(a, b)| a != b)
            .unwrap_or(self.saved_input.len().min(input.len()));
        if common == input.len() {
            return;
        }
        if common < self.saved_input.len() {
            let new_header = self
                .checkpoints
                .first()
                .is_none_or(|cp| common < cp.examined);
            if !new_header && input.len() <= self.saved_input.len() {
                return;
            }
            self.checkpoints.retain(|cp| cp.examined <= common);
            self.saved_words = self.checkpoints.iter().map(|cp| cp.words).sum();
            self.saved_input.truncate(common);
        }
        if self.checkpoints.len() >= MAX_CHECKPOINTS || self.saved_words + words > MAX_SAVED_WORDS {
            let Some(last) = self.checkpoints.last_mut() else {
                return;
            };
            let next_words = self.saved_words - last.words + words;
            if input.len() < last.examined * 2 || next_words > MAX_SAVED_WORDS {
                return;
            }
            self.saved_words = next_words;
            self.saved_input.extend_from_slice(&input[common..]);
            last.examined = input.len();
            last.end = end;
            last.masks.clone_from(&self.masks);
            last.words = words;
            self.reuse_index = None;
            self.reuse_until = 0;
            return;
        }
        self.saved_input.extend_from_slice(&input[common..]);
        self.checkpoints.push(Checkpoint {
            examined: input.len(),
            end,
            masks: self.masks.clone(),
            words,
        });
        self.saved_words += words;
        self.reuse_index = None;
        self.reuse_until = 0;
    }

    pub fn scan(
        &mut self,
        data: &[u8],
        frame: &Frame,
        selectors: &[Selector],
        payload: &[u8],
        stop: &dyn Fn() -> bool,
    ) -> Parsed<()> {
        let params = &payload[payload.len() - 3..];
        let (ss, se, refine) = (params[0], params[1], params[2] >> 4 != 0);
        let first = &selectors[0];
        let single = selectors.len() == 1;
        let total = frame.scan_units(selectors);
        let masks = &mut self.masks[first.index];
        if ss != 0 && masks.is_empty() {
            masks.resize(total as usize, 0);
        }
        let ac = if ss != 0 {
            Some(frame.ac[first.ac].as_ref().ok_or(Reject::Table)?)
        } else {
            None
        };
        let mut dc = [(None, 0); 4];
        if ss == 0 {
            for (slot, s) in dc.iter_mut().zip(selectors) {
                let c = &frame.components[s.index];
                let table = if refine {
                    None
                } else {
                    Some(frame.dc[s.dc].as_ref().ok_or(Reject::Table)?)
                };
                *slot = (table, if single { 1 } else { c.h * c.v });
            }
        }
        let mut state = State::default();
        let mut eob = 0;
        for mcu in 0..total {
            self.cursor = state.position();
            if mcu.is_multiple_of(256) {
                check(stop)?;
            }
            if frame.interval != 0 && mcu > 0 && mcu.is_multiple_of(frame.interval) {
                if eob != 0 {
                    return Err(Reject::Restart);
                }
                state.restart(data, stop)?;
            }
            if let Some(table) = ac {
                state.ac_band(
                    data,
                    table,
                    ss..=se,
                    refine,
                    &mut masks[mcu as usize],
                    &mut eob,
                )?;
            } else {
                for &(table, count) in &dc[..selectors.len()] {
                    for _ in 0..count {
                        let size = match table {
                            None => 1,
                            Some(table) => state.symbol(data, table)?,
                        };
                        if size > 11 {
                            return Err(Reject::Coefficient);
                        }
                        state.take(data, size)?;
                    }
                }
            }
        }
        self.cursor = state.position();
        if eob != 0 {
            return Err(Reject::Coefficient);
        }
        state.align()?;
        if state.at != data.len() {
            return Err(Reject::ExtraEntropy);
        }
        Ok(())
    }
}

impl State {
    fn ac_band(
        &mut self,
        data: &[u8],
        table: &Table,
        band: std::ops::RangeInclusive<u8>,
        refine: bool,
        mask: &mut u64,
        eob: &mut u32,
    ) -> Parsed<()> {
        let (mut k, end) = band.into_inner();
        while k <= end && *eob == 0 {
            let symbol = self.symbol(data, table)?;
            let (run, size) = (symbol >> 4, symbol & 15);
            if size == 0 && run != 15 {
                *eob = (1 << run) + self.take(data, run)?;
                break;
            }
            if size > 10 || (refine && size > 1) {
                return Err(Reject::Coefficient);
            }
            // The sign bit of a newly significant coefficient precedes the
            // correction bits of older coefficients passed on the way to it.
            self.take(data, size)?;
            if !refine {
                // Selectors already proved this band has never been sent.
                k += run;
                if k > end {
                    return Err(Reject::Coefficient);
                }
                if size != 0 {
                    *mask |= 1u64 << k;
                }
                k += 1;
                continue;
            }
            let mut zeros = run;
            loop {
                if k > end {
                    return Err(Reject::Coefficient);
                }
                let bit = 1u64 << k;
                k += 1;
                if *mask & bit != 0 {
                    self.take(data, 1)?;
                } else if zeros != 0 {
                    zeros -= 1;
                } else {
                    if size != 0 {
                        *mask |= bit;
                    }
                    break;
                }
            }
        }
        if *eob != 0 {
            *eob -= 1;
            if refine && k <= end {
                let range = (u64::MAX << k) & (u64::MAX >> (63 - end));
                let mut bits = (*mask & range).count_ones() as u8;
                while bits > 0 {
                    let n = bits.min(16);
                    self.take(data, n)?;
                    bits -= n;
                }
            }
        }
        Ok(())
    }
}
