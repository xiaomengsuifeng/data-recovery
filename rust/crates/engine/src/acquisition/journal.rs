//! Append-only receipt chain. A torn last line is never an acknowledged
//! record. Resume always creates a new directory, even for a single bad sector.
use crate::checkpoint::digest;
use serde::{Deserialize, Serialize};
use shihui_core::{
    Error, Result, Source,
    capture::{Coverage, Record, Span},
};
use shihui_platform::{Directory, Image};
use std::{
    fs::File,
    io::{BufRead, BufReader, Read, Write},
    path::{Path, PathBuf},
};

pub const LOG: &str = "ranges.r4log";
const MAX_LINE: usize = 65536;
const MAX_LOG: u64 = 256 << 20;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Identity {
    pub path: PathBuf,
    pub bytes: u64,
    pub stamp: String,
    pub sector: u32,
}
impl Identity {
    pub fn from(image: &Image, sector: u32) -> Result<Self> {
        Ok(Self {
            path: image.path().to_owned(),
            bytes: image.size(),
            stamp: image.stamp()?,
            sector,
        })
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields, rename_all = "snake_case")]
pub enum Entry {
    Start {
        version: u32,
        source: Identity,
        previous: Option<String>,
    },
    Range(Record),
    Seal {
        raw_sha256: String,
    },
}

pub struct Log {
    file: File,
    pub chain: String,
    size: u64,
}
impl Log {
    pub fn start(dir: &Directory, source: &Identity, previous: Option<String>) -> Result<Self> {
        let mut log = Self {
            file: dir.exclusive_file(LOG)?,
            chain: String::new(),
            size: 0,
        };
        log.append(Entry::Start {
            version: 1,
            source: source.clone(),
            previous,
        })?;
        Ok(log)
    }
    pub fn append(&mut self, entry: Entry) -> Result<()> {
        let next = digest(&(&self.chain, &entry))?;
        let mut raw = serde_json::to_vec(&(entry, &next)).map_err(|_| Error::Output)?;
        raw.push(b'\n');
        if raw.len() > MAX_LINE || self.size + raw.len() as u64 > MAX_LOG {
            return Err(Error::Limit);
        }
        self.file
            .write_all(&raw)
            .and_then(|_| self.file.sync_all())
            .map_err(|_| Error::Output)?;
        self.size += raw.len() as u64;
        self.chain = next;
        Ok(())
    }
}

pub struct Snapshot {
    pub source: Identity,
    pub coverage: Coverage,
    pub chain: String,
    pub seal: Option<String>,
    pub image: Image,
    _log: File,
}

fn line(input: &mut impl BufRead, chain: &mut String) -> Result<Option<Entry>> {
    let mut bytes = Vec::new();
    let len = input
        .take(MAX_LINE as u64 + 1)
        .read_until(b'\n', &mut bytes)
        .map_err(|_| Error::Io)?;
    if len > MAX_LINE {
        return Err(Error::Limit);
    }
    if bytes.last() != Some(&b'\n') {
        return Ok(None);
    }
    let (entry, hash): (Entry, String) =
        serde_json::from_slice(&bytes).map_err(|_| Error::InvalidSession)?;
    if hash != digest(&(&*chain, &entry))? {
        return Err(Error::InvalidSession);
    }
    *chain = hash;
    Ok(Some(entry))
}

impl Snapshot {
    pub fn open(path: &Path, stop: &dyn Fn() -> bool) -> Result<Self> {
        let dir = Directory::open(path)?;
        let image = Image::capture_member(&dir)?;
        let file = dir.read_file(LOG)?;
        if file.metadata().map_err(|_| Error::Io)?.len() > MAX_LOG {
            return Err(Error::Limit);
        }
        let mut reader = BufReader::new(&file);
        let mut chain = String::new();
        let Some(Entry::Start {
            version: 1, source, ..
        }) = line(&mut reader, &mut chain)?
        else {
            return Err(Error::InvalidSession);
        };
        if source.bytes != image.size() {
            return Err(Error::SourceChanged);
        }
        let mut coverage = Coverage::new(source.bytes, source.sector)?;
        let mut seal = None;
        while let Some(entry) = line(&mut reader, &mut chain)? {
            if stop() {
                return Err(Error::Cancelled);
            }
            if seal.is_some() {
                return Err(Error::InvalidSession);
            }
            match entry {
                Entry::Range(r) => coverage.add(r)?,
                Entry::Seal { raw_sha256 }
                    if coverage.pending() == 0 && crate::commands::valid_id(&raw_sha256) =>
                {
                    seal = Some(raw_sha256);
                    if !reader.fill_buf().map_err(|_| Error::Io)?.is_empty() {
                        return Err(Error::InvalidSession);
                    }
                }
                _ => return Err(Error::InvalidSession),
            }
        }
        Ok(Self {
            source,
            coverage,
            chain,
            seal,
            image,
            _log: file,
        })
    }

    pub fn read_verified(
        image: &mut Image,
        span: Span,
        hash: &str,
        buf: &mut Vec<u8>,
    ) -> Result<()> {
        buf.resize(span.len as usize, 0);
        if image.read_at(span.at, buf)? != buf.len() || super::sha(buf) != hash {
            return Err(Error::SourceChanged);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn interrupted_frames_never_advance_the_receipt_chain() {
        let entry = Entry::Range(Record {
            span: Span { at: 512, len: 512 },
            sha256: None,
        });
        let expected = digest(&("", &entry)).unwrap();
        let mut bytes = serde_json::to_vec(&(entry, &expected)).unwrap();
        bytes.push(b'\n');
        for n in 0..bytes.len() {
            let mut prev = String::new();
            assert!(line(&mut &bytes[..n], &mut prev).unwrap().is_none());
            assert!(prev.is_empty());
        }
        let mut chain = String::new();
        assert!(line(&mut &bytes[..], &mut chain).unwrap().is_some());
        assert_eq!(chain, expected);
        assert!(matches!(
            line(&mut &bytes[..], &mut chain),
            Err(Error::InvalidSession)
        ));
        assert!(matches!(
            line(&mut &vec![0; MAX_LINE + 1][..], &mut chain),
            Err(Error::Limit)
        ));
    }
}
