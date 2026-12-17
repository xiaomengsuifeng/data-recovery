//! Bounded JPEG carving. Validation establishes syntax and extent integrity,
//! never an original filename or that the pixels match a deleted file.
mod entropy;
mod markers;
pub(crate) mod metadata;
mod search;
#[cfg(test)]
mod tests;
pub use search::{Candidate, Report};
pub(crate) use search::{ReadCache, probe};
#[cfg(test)]
use search::{extract, search};

use serde::Serialize;
use sha2::{Digest, Sha256};

pub const MAX_BYTES: usize = 64 << 20;
pub const REASSEMBLY_BYTES: usize = 8 << 20;
const CHECK_BYTES: usize = 64 << 10;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Validation {
    BaselineEntropy,
    ProgressiveEntropy,
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Info {
    pub width: u32,
    pub height: u32,
    pub size: usize,
    pub sha256: String,
    pub validation: Validation,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Reject {
    Incomplete,
    Marker,
    Frame,
    Table,
    Scan,
    EmptyEntropy,
    Coefficient,
    Huffman,
    Padding,
    Restart,
    ExtraEntropy,
    ShortEntropy,
    Cancelled,
}
type Parsed<T> = Result<T, Reject>;

fn check(stop: &dyn Fn() -> bool) -> Parsed<()> {
    if stop() {
        Err(Reject::Cancelled)
    } else {
        Ok(())
    }
}

fn digest(data: &[u8], stop: &dyn Fn() -> bool) -> Parsed<String> {
    let mut sha = Sha256::new();
    for chunk in data.chunks(CHECK_BYTES) {
        check(stop)?;
        sha.update(chunk);
    }
    Ok(crate::hex(&sha.finalize()))
}

pub fn inspect(data: &[u8], baseline_only: bool, stop: &dyn Fn() -> bool) -> Parsed<Info> {
    markers::parse(data, baseline_only, &mut entropy::Decoder::default(), stop)
}

/// Reuse bounded baseline checkpoints and progressive mask capacity within
/// one header. A failed MCU is a hint, never proof of where a file broke.
pub(crate) struct FragmentDecoder(entropy::Decoder);

impl FragmentDecoder {
    pub fn new() -> Self {
        let mut decoder = entropy::Decoder::new(5);
        decoder.trace = true;
        Self(decoder)
    }

    pub fn inspect(&mut self, data: &[u8], stop: &dyn Fn() -> bool) -> (Parsed<Info>, usize) {
        let result = markers::parse(data, false, &mut self.0, stop);
        (result, self.0.cursor)
    }

    pub fn first_scan(&self) -> Option<usize> {
        self.0.first_scan
    }

    /// A partial window may prove a syntax error, but cannot prove a
    /// successful layout or rule out a truncated entropy stream.
    pub fn bounded(
        &mut self,
        data: &[u8],
        remaining: &mut u64,
        stop: &dyn Fn() -> bool,
    ) -> crate::Result<Option<Info>> {
        let n = data.len().min(*remaining as usize);
        if n < 2 {
            return Err(crate::Error::JpegBudget);
        }
        self.0.trace = false;
        let result = markers::parse(&data[..n], false, &mut self.0, stop);
        self.0.trace = true;
        *remaining -= self.0.examined as u64;
        match result {
            Err(Reject::Cancelled) => Err(crate::Error::Cancelled),
            Err(Reject::Incomplete) if n < data.len() => Err(crate::Error::JpegBudget),
            Ok(info) if info.size == data.len() => Ok(Some(info)),
            _ => Ok(None),
        }
    }
}

#[cfg(test)]
fn inspect_fragment(data: &[u8], stop: &dyn Fn() -> bool) -> (Parsed<Info>, usize) {
    FragmentDecoder::new().inspect(data, stop)
}
