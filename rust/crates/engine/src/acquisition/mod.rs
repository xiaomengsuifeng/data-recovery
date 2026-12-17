//! File only. Live hardware is intentionally unavailable before D8.
mod journal;
mod reader;

use self::{
    journal::{Entry, Identity, Log, Snapshot},
    reader::Reader,
};
use crate::Checkpoint;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use shihui_core::{
    Error, Result,
    capture::{BLOCK, Coverage, Record, Span},
    hex,
};
use shihui_platform::{Image, Output};
use std::{
    fs::File,
    io::{Read, Seek, SeekFrom, Write},
    path::{Path, PathBuf},
    time::Instant,
};

pub(crate) struct Capture {
    pub image: PathBuf,
    pub sector: u32,
    pub resume: Option<PathBuf>,
    pub timeout: u64,
}

fn sha(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

struct Writer {
    file: File,
    log: Log,
    map: Coverage,
    seq: u64,
    write_time: std::time::Duration,
    log_time: std::time::Duration,
}

#[cfg(feature = "r4-qa")]
fn fault(point: &str, seq: u64) -> bool {
    std::env::var("SHIHUI_R4_CUT").ok() == Some(format!("{point}:{seq}"))
}
#[cfg(feature = "r4-qa")]
fn cut(point: &str, seq: u64) {
    if fault(point, seq) {
        eprintln!("r4_cut {point} {seq} {}", std::process::id());
        std::thread::sleep(std::time::Duration::from_secs(30));
        std::process::exit(91)
    }
}

impl Writer {
    fn commit(
        &mut self,
        span: Span,
        data: Option<&[u8]>,
        notify: &mut impl FnMut(&Checkpoint) -> Result<()>,
    ) -> Result<()> {
        self.seq += 1;
        #[cfg(feature = "r4-qa")]
        cut("before_write", self.seq);
        let start = Instant::now();
        let sha256 = if let Some(bytes) = data {
            if bytes.len() as u64 != span.len {
                return Err(Error::ShortRead);
            }
            self.file
                .seek(SeekFrom::Start(span.at))
                .map_err(|_| Error::Output)?;
            #[cfg(feature = "r4-qa")]
            {
                if fault("full", self.seq) {
                    return Err(Error::Output);
                }
                if fault("short_write", self.seq) {
                    self.file
                        .write_all(&bytes[..bytes.len() / 2])
                        .map_err(|_| Error::Output)?;
                    cut("short_write", self.seq);
                    return Err(Error::Output);
                }
            }
            self.file
                .write_all(bytes)
                .and_then(|_| self.file.sync_all())
                .map_err(|_| Error::Output)?;
            Some(sha(bytes))
        } else {
            None
        };
        self.write_time += start.elapsed();
        #[cfg(feature = "r4-qa")]
        cut("after_flush", self.seq);
        let start = Instant::now();
        self.map.add(Record {
            span,
            sha256: sha256.clone(),
        })?;
        self.log.append(Entry::Range(Record { span, sha256 }))?;
        self.log_time += start.elapsed();
        #[cfg(feature = "r4-qa")]
        cut("after_commit", self.seq);
        notify(&Checkpoint {
            sequence: self.seq,
            records: self.seq,
            candidates: 0,
            remaining: self.map.pending(),
            pending: usize::from(self.map.pending() != 0),
            complete: false,
            digest: self.log.chain.clone(),
        })
    }

    fn verify(&mut self, stop: &dyn Fn() -> bool) -> Result<String> {
        if self.map.pending() != 0 {
            return Err(Error::MissingRange);
        }
        let mut buf = vec![];
        let mut all = Sha256::new();
        self.file.rewind().map_err(|_| Error::Output)?;
        for record in self.map.records() {
            if stop() {
                return Err(Error::Cancelled);
            }
            buf.resize(record.span.len as usize, 0);
            self.file.read_exact(&mut buf).map_err(|_| Error::Output)?;
            match &record.sha256 {
                Some(expected) if sha(&buf) != *expected => return Err(Error::Output),
                None if buf.iter().any(|&b| b != 0) => return Err(Error::Output),
                _ => {}
            }
            all.update(&buf);
        }
        Ok(hex(&all.finalize()))
    }
}

pub(crate) fn configured(
    path: &Path,
    options: Capture,
    settings: Option<&crate::native::capture::Settings>,
    stop: &dyn Fn() -> bool,
    mut notify: impl FnMut(&Checkpoint) -> Result<()>,
) -> Result<Value> {
    let start = Instant::now();
    let Capture {
        image,
        sector,
        resume,
        timeout,
    } = options;
    if !(1..=3600).contains(&timeout) {
        return Err(Error::Bounds);
    }
    let output = Output::prepare(path)?;
    let image = Image::open(&image)?;
    let identity = Identity::from(&image, sector)?;
    let map = Coverage::new(identity.bytes, sector)?;
    let src = Reader::new(image, identity.stamp.clone(), timeout)?;
    let mut prior = resume
        .as_ref()
        .map(|p| Snapshot::open(p, stop))
        .transpose()?;
    let mut buf = vec![];
    let check = Span { at: 0, len: 0 };
    if let Some(old) = prior.as_mut() {
        if old.source != identity {
            return Err(Error::SourceChanged);
        }
        if old.coverage.complete() && old.seal.is_some() {
            return Err(Error::AlreadyExists);
        }
        for row in old.coverage.records() {
            if let Some(h) = row.sha256.as_deref() {
                if stop() {
                    return Err(Error::Cancelled);
                }
                Snapshot::read_verified(&mut old.image, row.span, h, &mut buf)?;
                src.fetch(row.span, &mut buf, stop)?;
                if sha(&buf) != h {
                    return Err(Error::SourceChanged);
                }
            }
        }
        old.image.recheck()?;
    }
    src.fetch(check, &mut buf, stop)?;
    let dir = output.create()?;
    if let Some(s) = settings {
        crate::native::save(&dir, "options.json", s)?;
    }
    let file = dir.exclusive_file("image.r4")?;
    file.set_len(identity.bytes)
        .and_then(|_| file.sync_all())
        .map_err(|_| Error::Output)?;
    let previous = prior.as_ref().map(|p| p.chain.clone());
    let log = Log::start(&dir, &identity, previous.clone())?;
    let mut writer = Writer {
        file,
        log,
        map,
        seq: 0,
        write_time: Default::default(),
        log_time: Default::default(),
    };
    let opened = start.elapsed();
    if let Some(old) = prior.as_mut() {
        for row in old.coverage.records() {
            if let Some(h) = row.sha256.as_deref() {
                if stop() {
                    return Err(Error::Cancelled);
                }
                Snapshot::read_verified(&mut old.image, row.span, h, &mut buf)?;
                writer.commit(row.span, Some(&buf), &mut notify)?;
            }
        }
        old.image.recheck()?;
    }
    drop(buf);
    let reused = writer.map.good;
    let block = settings.map_or(BLOCK, |o| o.block_bytes.min(BLOCK));
    let stats = shihui_core::capture::collect_with(
        writer.map.outstanding()?,
        sector,
        block,
        settings.map_or(1, |o| o.retries),
        |span, data| src.fetch(span, data, stop),
        |span, bytes| writer.commit(span, bytes, &mut notify),
    )?;
    let copied = start.elapsed();
    src.fetch(check, &mut vec![], stop)?;
    let hash = writer.verify(stop)?;
    src.fetch(check, &mut vec![], stop)?;
    let verified = start.elapsed();
    writer.log.append(Entry::Seal {
        raw_sha256: hash.clone(),
    })?;
    let mut report = summary(&writer.map, &writer.log.chain, Some(&hash))?;
    report["previous"] = json!(previous);
    report["stats"] = json!({"readers":1,"depth":1,"block":block,"reused":reused,
        "reads":stats,"commits":writer.seq, "open_s":opened.as_secs_f64(),
        "copy_s":(copied-opened).as_secs_f64(),"write_hash_sync_s":writer.write_time.as_secs_f64(),
        "journal_s":writer.log_time.as_secs_f64(),"verify_s":(verified-copied).as_secs_f64()});
    let mut receipt = dir.exclusive_file("acquisition-r4.json")?;
    let raw = serde_json::to_vec_pretty(&report).map_err(|_| Error::Output)?;
    receipt
        .write_all(&raw)
        .and_then(|_| receipt.sync_all())
        .map_err(|_| Error::Output)?;
    Ok(report)
}

fn summary(map: &Coverage, generation: &str, hash: Option<&str>) -> Result<Value> {
    let bytes = map.good + map.bad + map.pending();
    let missing = map.missing(Span { at: 0, len: bytes })?;
    let mut v = json!({"bytes":bytes,"good":map.good,"bad":map.bad,"pending":map.pending(),
        "generation":generation,"raw_sha256":hash,"sealed":hash.is_some(),
        "gap_count":missing.len(),"gaps":&missing[..missing.len().min(512)]});
    if !map.complete() || hash.is_none() {
        v["incomplete"] = json!(if hash.is_none() {
            "unsealed"
        } else {
            "missing_range"
        });
        v["metadata_coverage"] = json!("unknown");
    }
    Ok(v)
}

/// Never open a captured image without verifying its coverage journal.
pub fn captured(path: &Path, stop: &dyn Fn() -> bool) -> Result<Option<Snapshot>> {
    if path.file_name().is_none_or(|v| v != "image.r4") {
        return Ok(None);
    }
    let parent = path.parent().ok_or(Error::BadPath)?;
    Ok(Some(Snapshot::open(parent, stop)?))
}
