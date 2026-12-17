//! Per-open, non-serializable digest table. Neither SQLite nor a receipt
//! can provide a block hash. All parsers consume slices of the checked buffer.
use crate::{Config, acquisition, checkpoint::digest};
use sha2::{Digest, Sha256};
use shihui_core::{Error, Reader, Result, Source, Window, hex};
use shihui_platform::Image;
use std::{collections::BTreeSet, path::Path, sync::Arc};

const BLOCK: u64 = 4 << 20;
const MAX_BLOCKS: u64 = 1 << 22;
const SLOTS: usize = 4;

#[derive(Default)]
struct Slot {
    ordinal: Option<u64>,
    data: Vec<u8>,
}

fn seal(key: &str, ordinal: u64, data: &[u8]) -> [u8; 32] {
    Sha256::new()
        .chain_update(key)
        .chain_update(ordinal.to_le_bytes())
        .chain_update((data.len() as u64).to_le_bytes())
        .chain_update(data)
        .finalize()
        .into()
}
fn source(
    path: &Path,
    sector: u32,
    stop: &dyn Fn() -> bool,
) -> Result<(Image, Option<String>, Option<String>)> {
    if let Some(s) = acquisition::captured(path, stop)? {
        if !s.coverage.complete() || s.seal.is_none() {
            return Err(Error::MissingRange);
        }
        if s.source.sector != sector {
            return Err(Error::SectorSize);
        }
        Ok((s.image, Some(s.chain), s.seal))
    } else {
        Ok((Image::open(path)?, None, None))
    }
}

pub(super) struct Guard {
    pub config: Config,
    image: Option<Image>,
    pub stamp: String,
    key: String,
    blocks: Arc<[[u8; 32]]>,
    metadata: BTreeSet<u64>,
    pub recording: bool,
    cache: [Slot; SLOTS],
    pub bytes: u64,
    pub hashes: u64,
}
impl Guard {
    pub fn build(
        o: &super::Options,
        required_stamp: Option<&str>,
        stop: &dyn Fn() -> bool,
    ) -> Result<Self> {
        o.validate()?;
        let (mut img, capture, expected) = source(&o.image, o.sector, stop)?;
        let stamp = img.stamp()?;
        if required_stamp.is_some_and(|expected| expected != stamp) {
            return Err(Error::SourceChanged);
        }
        let size = img.size();
        let count = size.div_ceil(BLOCK);
        if count > MAX_BLOCKS {
            return Err(Error::Limit);
        }
        let key = digest(&(img.path(), &stamp, size, o.sector, o.offset, &capture))?;
        let mut r = Reader::new(&mut img, stop)?;
        let mut all = Sha256::new();
        let mut blocks = Vec::with_capacity(count as usize);
        for i in 0..count {
            let at = i * BLOCK;
            let bytes = r.block(r.root(), at, BLOCK.min(size - at) as usize)?;
            all.update(bytes);
            blocks.push(seal(&key, i, bytes));
        }
        let sha256 = hex(&all.finalize());
        if expected.is_some_and(|e| e != sha256) || img.stamp()? != stamp {
            return Err(Error::SourceChanged);
        }
        let config = Config {
            capture,
            algorithm: super::ALGORITHM.into(),
            path: img.path().to_owned(),
            size,
            sha256,
            sector: o.sector,
            offset: o.offset,
            limit: o.limit,
            code_page: 65001,
        };
        Ok(Self {
            config,
            image: Some(img),
            stamp,
            key,
            blocks: blocks.into(),
            metadata: BTreeSet::new(),
            recording: true,
            cache: Default::default(),
            bytes: 0,
            hashes: 1,
        })
    }
    pub fn close(&mut self) {
        self.image = None;
        for slot in &mut self.cache {
            slot.ordinal = None;
        }
    }
    pub fn check(&self, stop: &dyn Fn() -> bool) -> Result<()> {
        if stop() {
            return Err(Error::Cancelled);
        }
        if self.image.as_ref().ok_or(Error::InvalidSession)?.stamp()? != self.stamp {
            return Err(Error::SourceChanged);
        }
        if let Some(expected) = &self.config.capture {
            let (_, generation, seal) = source(&self.config.path, self.config.sector, stop)?;
            if generation.as_ref() != Some(expected) || seal.as_ref() != Some(&self.config.sha256) {
                return Err(Error::SourceChanged);
            }
        }
        Ok(())
    }
    pub fn full(&mut self, stop: &dyn Fn() -> bool) -> Result<()> {
        self.check(stop)?;
        let image = self.image.as_mut().ok_or(Error::InvalidSession)?;
        self.hashes += 1;
        if Reader::new(image, stop)?.sha256(|_, _| Ok(()))? != self.config.sha256 {
            return Err(Error::SourceChanged);
        }
        self.check(stop)
    }
    pub fn begin(
        &mut self,
        full: bool,
        required_stamp: Option<&str>,
        stop: &dyn Fn() -> bool,
    ) -> Result<()> {
        self.close();
        if stop() {
            return Err(Error::Cancelled);
        }
        let (img, capture, seal) = source(&self.config.path, self.config.sector, stop)?;
        let now = img.stamp()?;
        // Windows ChangeTime can advance for an unrelated edit. File ID,
        // creation time and last-write time still have to agree. On Unix,
        // compare device/inode. Content integrity never relies on timestamps.
        let identity = |stamp: &str| {
            stamp
                .split(':')
                .take(if cfg!(windows) { 5 } else { 2 })
                .collect::<Vec<_>>()
                .join(":")
        };
        if required_stamp.is_some_and(|expected| expected != now)
            || capture != self.config.capture
            || seal.is_some_and(|h| h != self.config.sha256)
            || img.size() != self.config.size
            || identity(&now) != identity(&self.stamp)
        {
            return Err(Error::SourceChanged);
        }
        self.image = Some(img);
        self.stamp = now;
        self.bytes = 0;
        if full {
            return self.full(stop);
        }
        for i in self.metadata.iter().copied().collect::<Vec<_>>() {
            if stop() {
                return Err(Error::Cancelled);
            }
            self.load(i, stop)?;
        }
        self.check(stop)
    }
    fn load(&mut self, i: u64, stop: &dyn Fn() -> bool) -> Result<()> {
        if stop() {
            return Err(Error::Cancelled);
        }
        if let Some(hit) = self.cache.iter().position(|s| s.ordinal == Some(i)) {
            self.cache[..=hit].rotate_right(1);
            return Ok(());
        }
        let expected = self.blocks.get(i as usize).ok_or(Error::Bounds)?;
        let start = i * BLOCK;
        // The replacement is private until the entire block has been sealed.
        let slot = &mut self.cache[SLOTS - 1];
        slot.ordinal = None;
        slot.data
            .resize(BLOCK.min(self.config.size - start) as usize, 0);
        let data = &mut slot.data;
        let n = self
            .image
            .as_mut()
            .ok_or(Error::InvalidSession)?
            .read_at(start, data)?;
        if n == 0 {
            return Err(Error::Truncated);
        }
        if n != data.len() {
            return Err(Error::ShortRead);
        }
        if stop() {
            return Err(Error::Cancelled);
        }
        if &seal(&self.key, i, data) != expected {
            return Err(Error::SourceChanged);
        }
        slot.ordinal = Some(i);
        self.bytes += data.len() as u64;
        self.cache.rotate_right(1);
        Ok(())
    }
}
impl Source for Guard {
    fn independent_reader(&self) -> Result<Option<Self>> {
        if self.recording {
            return Ok(None);
        }
        let path = self.image.as_ref().ok_or(Error::InvalidSession)?.path();
        let image = if self.config.capture.is_some() {
            let directory =
                shihui_platform::Directory::open(path.parent().ok_or(Error::InvalidSession)?)?;
            Image::capture_member(&directory)?
        } else {
            Image::open(path)?
        };
        if image.size() != self.config.size || image.stamp()? != self.stamp {
            return Err(Error::SourceChanged);
        }
        Ok(Some(Self {
            config: self.config.clone(),
            image: Some(image),
            stamp: self.stamp.clone(),
            key: self.key.clone(),
            blocks: Arc::clone(&self.blocks),
            metadata: BTreeSet::new(),
            recording: false,
            cache: Default::default(),
            bytes: 0,
            hashes: 0,
        }))
    }

    fn dependency(&mut self, range: Window) {
        if self.recording && range.length() != 0 {
            // A directory may be discovered in a block already cached by
            // the orphan sweep, including an entry spanning two blocks.
            let end = range.start() + range.length();
            self.metadata
                .extend(range.start() / BLOCK..end.div_ceil(BLOCK));
        }
    }

    fn size(&self) -> u64 {
        self.config.size
    }
    fn read_at(&mut self, at: u64, dst: &mut [u8]) -> Result<usize> {
        self.read_checked(at, dst, &|| false)
    }
    fn read_checked(&mut self, at: u64, dst: &mut [u8], stop: &dyn Fn() -> bool) -> Result<usize> {
        if at
            .checked_add(dst.len() as u64)
            .is_none_or(|end| end > self.size())
        {
            return Err(Error::Bounds);
        }
        let mut used = 0;
        while used < dst.len() {
            let pos = at + used as u64;
            self.load(pos / BLOCK, stop)?;
            let data = &self.cache[0].data;
            let offset = (pos % BLOCK) as usize;
            let n = (dst.len() - used).min(data.len() - offset);
            dst[used..used + n].copy_from_slice(&data[offset..offset + n]);
            used += n;
        }
        Ok(used)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn seal_binds_source_position_and_tail() {
        let a = seal("generation-1", 1, b"ab");
        assert_ne!(a, seal("generation-2", 1, b"ab"));
        assert_ne!(a, seal("generation-1", 0, b"ab"));
        assert_ne!(a, seal("generation-1", 1, b"ab\0"));
    }
}
