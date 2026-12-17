#![forbid(unsafe_code)]

pub mod allocation;
pub mod capture;
pub mod carve;
pub mod fat;
pub mod jpeg;
pub mod ntfs;
mod partitions;
mod volume;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub use partitions::{Layout, Partition, inspect};
pub use volume::Format;

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Error {
    Empty,
    Bounds,
    Overflow,
    SectorSize,
    Truncated,
    ShortRead,
    Timeout,
    Disconnected,
    Io,
    Cancelled,
    NotImage,
    BadPath,
    SourceChanged,
    AlreadyExists,
    AccessDenied,
    Output,
    ReportNotSaved,
    InvalidTable,
    InvalidVolume,
    Unsupported,
    BadCrc,
    Overlap,
    Cycle,
    Limit,
    Protocol,
    Version,
    EngineExit,
    ToolMismatch,
    ToolFailed,
    InvalidRecord,
    InvalidSession,
    Busy,
    SessionBusy,
    SessionReadOnly,
    InvalidSelection,
    StaleCursor,
    JpegBudget,
    JpegSignatures,
    Media,
    MissingRange,
    TopologyUnknown,
    SameDisk,
}

/// Implementations read a regular file or a test source. No write interface.
pub trait Source {
    fn size(&self) -> u64;
    fn read_at(&mut self, offset: u64, dst: &mut [u8]) -> Result<usize>;

    /// An optional independent cursor for parallel, read-only format validation.
    fn independent_reader(&self) -> Result<Option<Self>>
    where
        Self: Sized,
    {
        Ok(None)
    }

    /// Remember a checked range that a later extraction depends on.
    fn dependency(&mut self, _range: Window) {}

    /// Sources that split one request into several reads can check cancellation
    /// between them. Reader checks both sides of every request as well.
    fn read_checked(
        &mut self,
        offset: u64,
        dst: &mut [u8],
        _stop: &dyn Fn() -> bool,
    ) -> Result<usize> {
        self.read_at(offset, dst)
    }
}

/// Byte range wholly inside the parent. No saturating arithmetic or clamping.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Window {
    start: u64,
    length: u64,
}

impl Window {
    pub fn whole(length: u64) -> Self {
        Self { start: 0, length }
    }

    pub fn sub(self, offset: u64, length: u64) -> Result<Self> {
        let end = offset.checked_add(length).ok_or(Error::Overflow)?;
        if end > self.length {
            return Err(Error::Bounds);
        }
        Ok(Self {
            start: self.start.checked_add(offset).ok_or(Error::Overflow)?,
            length,
        })
    }

    pub fn sectors(self, lba: u64, count: u64, sector: u32) -> Result<Self> {
        valid_sector(sector)?;
        let bytes = |n: u64| n.checked_mul(u64::from(sector)).ok_or(Error::Overflow);
        self.sub(bytes(lba)?, bytes(count)?)
    }

    pub fn start(self) -> u64 {
        self.start
    }
    pub fn length(self) -> u64 {
        self.length
    }
}

fn valid_sector(size: u32) -> Result<()> {
    match size {
        512 | 1024 | 2048 | 4096 => Ok(()),
        _ => Err(Error::SectorSize),
    }
}

pub struct Reader<'a> {
    source: &'a mut dyn Source,
    cancelled: &'a dyn Fn() -> bool,
    root: Window,
    scratch: Vec<u8>,
    failed: Option<Error>,
}

impl<'a> Reader<'a> {
    pub fn new(source: &'a mut dyn Source, cancelled: &'a dyn Fn() -> bool) -> Result<Self> {
        let root = Window::whole(source.size());
        if root.length == 0 {
            return Err(Error::Empty);
        }
        Ok(Self {
            source,
            cancelled,
            root,
            scratch: Vec::new(),
            failed: None,
        })
    }

    pub fn root(&self) -> Window {
        self.root
    }

    pub fn checkpoint(&self) -> Result<()> {
        if let Some(error) = self.failed {
            return Err(error);
        }
        if (self.cancelled)() {
            Err(Error::Cancelled)
        } else {
            Ok(())
        }
    }

    pub fn read(&mut self, area: Window, offset: u64, dst: &mut [u8]) -> Result<()> {
        dst.copy_from_slice(self.block(area, offset, dst.len())?);
        Ok(())
    }

    /// Never expose part of a failed read. A failed source has to be reopened.
    pub fn block(&mut self, area: Window, offset: u64, len: usize) -> Result<&[u8]> {
        self.checked_block(area, offset, len, true)
    }

    fn checked_block(
        &mut self,
        area: Window,
        offset: u64,
        len: usize,
        record: bool,
    ) -> Result<&[u8]> {
        self.checkpoint()?;
        // A window constructed against another, larger source cannot bypass this gate.
        self.root.sub(area.start, area.length)?;
        let request = area.sub(offset, len as u64)?;
        if len == 0 {
            return Ok(&[]);
        }
        if len > self.scratch.len() {
            self.scratch.resize(len, 0);
        }
        self.failed =
            match self
                .source
                .read_checked(request.start, &mut self.scratch[..len], self.cancelled)
            {
                Ok(0) => Some(Error::Truncated),
                Ok(n) if n == len => None,
                Ok(_) => Some(Error::ShortRead),
                Err(error) => Some(error),
            };
        self.checkpoint()?;
        if record {
            self.source.dependency(request);
        }
        Ok(&self.scratch[..len])
    }

    pub fn sha256(&mut self, mut progress: impl FnMut(u64, u64) -> Result<()>) -> Result<String> {
        let total = self.root.length;
        const BLOCK: u64 = 1024 * 1024;
        let mut hasher = Sha256::new();
        let mut at = 0;
        while at < total {
            let n = (total - at).min(BLOCK);
            hasher.update(self.block(self.root, at, n as usize)?);
            at += n;
            if at == total || at == BLOCK || at % (16 * BLOCK) == 0 {
                progress(at, total)?;
            }
        }
        self.checkpoint()?;
        Ok(hex(&hasher.finalize()))
    }
}

pub fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut hex = String::with_capacity(2 * bytes.len());
    for byte in bytes {
        write!(&mut hex, "{byte:02x}").expect("writing a string cannot fail");
    }
    hex
}
