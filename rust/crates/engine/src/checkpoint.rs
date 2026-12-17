//! Deterministic session checkpoints hashed over canonical JSON bytes.
#[cfg(any(test, feature = "r2-qa"))]
use crate::Batch;
use crate::Candidate;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use shihui_core::{Error, Result, hex};
use std::{
    collections::BTreeMap,
    io::{self, BufWriter, Write},
};

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Checkpoint {
    pub sequence: u64,
    pub records: u64,
    pub candidates: u64,
    pub remaining: u64,
    pub pending: usize,
    pub complete: bool,
    pub digest: String,
}

pub(crate) fn digest<T: Serialize>(value: &T) -> Result<String> {
    let bytes = serde_json::to_vec(value).map_err(|_| Error::InvalidSession)?;
    Ok(hex(&Sha256::digest(bytes)))
}

// A checkpoint may cover a million rows. Feed the same JSON bytes into SHA-256
// incrementally, without retaining a second serialized copy of the whole batch.
pub(crate) struct BatchHash<'a> {
    pub hash: Sha256,
    stop: &'a dyn Fn() -> bool,
    pub cancelled: bool,
}
impl<'a> BatchHash<'a> {
    pub fn new(stop: &'a dyn Fn() -> bool) -> Self {
        Self {
            hash: Sha256::new(),
            stop,
            cancelled: false,
        }
    }
}
impl Write for BatchHash<'_> {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        if self.cancelled || (self.stop)() {
            self.cancelled = true;
            return Err(io::Error::other("cancelled"));
        }
        self.hash.update(data);
        Ok(data.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Checkpoint {
    #[cfg(any(test, feature = "r2-qa"))]
    fn batch_digest(&self, batch: &Batch, stop: &dyn Fn() -> bool) -> Result<String> {
        let mut sink = BatchHash::new(stop);
        let mut writer = BufWriter::with_capacity(64 << 10, &mut sink);
        let ok =
            serde_json::to_writer(&mut writer, &(self, batch)).is_ok() && writer.flush().is_ok();
        drop(writer);
        if sink.cancelled {
            return Err(Error::Cancelled);
        }
        if !ok {
            return Err(Error::InvalidSession);
        }
        Ok(hex(&sink.hash.finalize()))
    }

    #[cfg(any(test, feature = "r2-qa"))]
    pub(crate) fn advance(&self, batch: &Batch, stop: &dyn Fn() -> bool) -> Result<Self> {
        if self.complete {
            return Err(Error::InvalidSession);
        }
        let added = batch.files.len() as u64;
        Ok(Self {
            sequence: self.sequence.checked_add(1).ok_or(Error::Overflow)?,
            records: self
                .records
                .checked_add(batch.records)
                .ok_or(Error::Overflow)?,
            candidates: self.candidates.checked_add(added).ok_or(Error::Overflow)?,
            remaining: self.remaining.checked_sub(added).ok_or(Error::Limit)?,
            pending: batch.pending,
            complete: batch.end_of_directory && batch.pending == 0,
            digest: self.batch_digest(batch, stop)?,
        })
    }
}

/// Streams a single native batch directly into the canonical `(Checkpoint, Batch)`
/// JSON SHA-256 digest without retaining a full `Vec<Candidate>` in memory.
pub(crate) struct StreamBatch<'a> {
    writer: BufWriter<BatchHash<'a>>,
    start: Checkpoint,
    records: u64,
    candidates: u64,
}

impl<'a> StreamBatch<'a> {
    pub fn start(start: Checkpoint, records: u64, stop: &'a dyn Fn() -> bool) -> Result<Self> {
        if start.complete {
            return Err(Error::InvalidSession);
        }
        let mut writer = BufWriter::with_capacity(64 << 10, BatchHash::new(stop));
        let ok = writer.write_all(b"[").is_ok()
            && serde_json::to_writer(&mut writer, &start).is_ok()
            && write!(
                writer,
                ",{{\"directory\":null,\"records\":{records},\"files\":["
            )
            .is_ok();
        if !ok {
            return Err(if writer.get_ref().cancelled {
                Error::Cancelled
            } else {
                Error::InvalidSession
            });
        }
        Ok(Self {
            writer,
            start,
            records,
            candidates: 0,
        })
    }

    pub fn push(&mut self, c: &Candidate) -> Result<()> {
        let ok = (self.candidates == 0 || self.writer.write_all(b",").is_ok())
            && serde_json::to_writer(&mut self.writer, c).is_ok();
        if !ok {
            return Err(if self.writer.get_ref().cancelled {
                Error::Cancelled
            } else {
                Error::InvalidSession
            });
        }
        self.candidates = self.candidates.checked_add(1).ok_or(Error::Overflow)?;
        Ok(())
    }

    pub fn finish(
        mut self,
        skipped: &BTreeMap<&'static str, u64>,
        end_of_directory: bool,
        pending: usize,
    ) -> Result<Checkpoint> {
        let ok = self
            .writer
            .write_all(b"],\"discovered\":[],\"skipped\":")
            .is_ok()
            && serde_json::to_writer(&mut self.writer, skipped).is_ok()
            && write!(
                self.writer,
                ",\"end_of_directory\":{end_of_directory},\"pending\":{pending}}}]"
            )
            .is_ok()
            && self.writer.flush().is_ok();
        let sink = self
            .writer
            .into_inner()
            .map_err(|_| Error::InvalidSession)?;
        if sink.cancelled {
            return Err(Error::Cancelled);
        }
        if !ok {
            return Err(Error::InvalidSession);
        }
        Ok(Checkpoint {
            sequence: self.start.sequence.checked_add(1).ok_or(Error::Overflow)?,
            records: self
                .start
                .records
                .checked_add(self.records)
                .ok_or(Error::Overflow)?,
            candidates: self
                .start
                .candidates
                .checked_add(self.candidates)
                .ok_or(Error::Overflow)?,
            remaining: self
                .start
                .remaining
                .checked_sub(self.candidates)
                .ok_or(Error::Limit)?,
            pending,
            complete: end_of_directory && pending == 0,
            digest: hex(&sink.hash.finalize()),
        })
    }
}

#[test]
fn stream_batch_matches_checkpoint_advance_byte_for_byte() {
    let start = Checkpoint {
        sequence: 0,
        records: 0,
        candidates: 0,
        remaining: 10,
        pending: 1,
        complete: false,
        digest: digest(&"source").unwrap(),
    };
    let mut skipped = BTreeMap::new();
    skipped.insert("corrupt", 3);
    let files = vec![
        Candidate {
            id: "a".repeat(64),
            inode: "1:1".into(),
            path: Some("/目录/中文.txt".into()),
            raw: vec![],
            size: 79,
            mtime: 100,
            crtime: 90,
        },
        Candidate {
            id: "b".repeat(64),
            inode: "2:0".into(),
            path: None,
            raw: b"orphan.bin".to_vec(),
            size: 0,
            mtime: 0,
            crtime: 0,
        },
    ];
    let batch = Batch {
        directory: None,
        records: 42,
        files: files.clone(),
        discovered: vec![],
        skipped: skipped.clone(),
        end_of_directory: false,
        pending: 1,
    };
    let expected = start.advance(&batch, &|| false).unwrap();
    let mut stream = StreamBatch::start(start.clone(), 42, &|| false).unwrap();
    for c in &files {
        stream.push(c).unwrap();
    }
    let actual = stream.finish(&skipped, false, 1).unwrap();
    assert_eq!(actual, expected);

    // Empty batch also matches identically.
    let empty = Batch::default();
    let expected_empty = start.advance(&empty, &|| false).unwrap();
    let stream_empty = StreamBatch::start(start, 0, &|| false).unwrap();
    let actual_empty = stream_empty.finish(&BTreeMap::new(), false, 0).unwrap();
    assert_eq!(actual_empty, expected_empty);
}

#[test]
fn streamed_checkpoint_preserves_json_and_stops_between_blocks() {
    let cp = Checkpoint {
        sequence: 0,
        records: 0,
        candidates: 0,
        remaining: 1,
        pending: 1,
        complete: false,
        digest: digest(&"source").unwrap(),
    };
    let mut batch = Batch::default();
    assert_eq!(
        cp.advance(&batch, &|| false).unwrap().digest,
        digest(&(&cp, &batch)).unwrap()
    );
    batch.files.push(crate::Candidate {
        id: "test".into(),
        inode: "0:1".into(),
        path: Some("/照片/中文.txt".into()),
        raw: (0..=255).cycle().take(128 << 10).collect(),
        size: 42,
        mtime: -1,
        crtime: 0,
    });
    let calls = std::cell::Cell::new(0);
    let stop = || {
        calls.set(calls.get() + 1);
        calls.get() == 2
    };
    assert_eq!(cp.advance(&batch, &stop), Err(Error::Cancelled));
    assert_eq!(calls.get(), 2);
    assert_eq!(
        cp.advance(&batch, &|| false).unwrap().digest,
        digest(&(&cp, &batch)).unwrap()
    );
    batch.files.push(batch.files[0].clone());
    assert_eq!(cp.advance(&batch, &|| false), Err(Error::Limit));
}
