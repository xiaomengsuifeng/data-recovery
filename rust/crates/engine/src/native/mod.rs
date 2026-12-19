//! Standard worker. Only recipes cross a process restart. Replay the recipe
//! against a fresh source index and compare every row before using a selection.
pub(crate) mod capture;
mod guard;
#[cfg(test)]
mod properties;
mod render;
mod task;
pub(crate) mod verify;

use crate::{Checkpoint, Config, checkpoint::digest, export, store::Store};
use guard::Guard;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use shihui_core::{Error, Result};
use shihui_platform::{Directory, Output};
use std::{
    io::{Read, Write},
    path::{Path, PathBuf},
};
use task::Task;
// FAT32 deleted directories can change the candidate stream replayed on export.
pub(crate) const ALGORITHM: &str = "native-image-v7";
pub(super) type Stop<'a> = &'a (dyn Fn() -> bool + Sync);
#[derive(Debug, Default, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(crate) struct Options {
    pub image: PathBuf,
    pub sector: u32,
    pub offset: u64,
    pub limit: u64,
    pub log: bool,
    pub png: bool,
    pub jpeg: bool,
    pub office: bool,
    pub assemble_png: bool,
    pub assemble_jpeg: bool,
    pub full: bool,
}
impl Options {
    fn validate(&self) -> Result<()> {
        if !matches!(self.sector, 512 | 1024 | 2048 | 4096) {
            return Err(Error::SectorSize);
        }
        self.offset
            .checked_mul(self.sector as u64)
            .ok_or(Error::Overflow)?;
        if !(1..=crate::MAX_CANDIDATES).contains(&self.limit) {
            return Err(Error::Limit);
        }
        if (self.assemble_png && !self.png) || (self.assemble_jpeg && !self.jpeg) {
            return Err(Error::Protocol);
        }
        Ok(())
    }
}
#[derive(Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Recipe {
    native_version: u32,
    options: Options,
    source: Config,
    stamp: String,
}
const NATIVE_VERSION: u32 = 7;
pub(crate) fn read<T: serde::de::DeserializeOwned>(
    dir: &Directory,
    name: &str,
    max: u64,
) -> Result<T> {
    let file = dir.read_file(name)?;
    let mut data = Vec::new();
    file.take(max + 1)
        .read_to_end(&mut data)
        .map_err(|_| Error::Io)?;
    if data.len() as u64 > max {
        return Err(Error::Limit);
    }
    decode(&data)
}
fn decode<T: serde::de::DeserializeOwned>(data: &[u8]) -> Result<T> {
    let bytes = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data);
    // Bound structural amplification even for a compact array of nulls.
    let (mut quoted, mut escape, mut depth, mut tokens) = (false, false, 0u32, 0usize);
    for &b in bytes {
        if escape {
            escape = false;
            continue;
        }
        if quoted && b == b'\\' {
            escape = true;
            continue;
        }
        if b == b'"' {
            quoted = !quoted;
            continue;
        }
        if quoted {
            continue;
        }
        match b {
            b'[' | b'{' => {
                depth += 1;
                tokens += 1;
            }
            b']' | b'}' => depth = depth.checked_sub(1).ok_or(Error::InvalidSession)?,
            b',' => tokens += 1,
            _ => (),
        }
        if depth > 64 || tokens > 2_000_000 {
            return Err(Error::Limit);
        }
    }
    serde_json::from_slice(bytes).map_err(|_| Error::InvalidSession)
}
pub(crate) fn save(dir: &Directory, name: &str, value: &impl Serialize) -> Result<()> {
    let mut file = std::io::BufWriter::new(dir.new_file(name)?);
    serde_json::to_writer(&mut file, value).map_err(|_| Error::Output)?;
    file.flush()
        .and_then(|_| file.get_ref().sync_all())
        .map_err(|_| Error::Output)
}
fn start_checkpoint(recipe: &Recipe) -> Result<Checkpoint> {
    Ok(Checkpoint {
        sequence: 0,
        records: 0,
        candidates: 0,
        remaining: recipe.options.limit,
        pending: 1,
        complete: false,
        digest: digest(recipe)?,
    })
}
fn receipt(recipe: &Recipe, cp: &Checkpoint, warnings: &[&str]) -> Value {
    json!({"schema_version":2,"engine":ALGORITHM,"status":if cp.complete{"completed"}else{"partial"},
        "prototype_version":env!("CARGO_PKG_VERSION"),"source":recipe.source,"options":recipe.options,
        "candidate_count":cp.candidates,"index":"session.sqlite3","checkpoint":cp,"warnings":warnings})
}
fn resume_path(dir: &Path) -> Result<PathBuf> {
    let dir = Directory::open(dir)?;
    let name = dir
        .path()
        .file_name()
        .and_then(|v| v.to_str())
        .ok_or(Error::BadPath)?;
    Ok(dir.path().with_file_name(format!("{name}-resumed")))
}
pub(crate) fn scan(
    path: &Path,
    o: Options,
    previous: Option<&Path>,
    stop: Stop,
    notify: impl FnMut(&Checkpoint) -> Result<()>,
) -> Result<Value> {
    observe(path, o, previous, stop, notify, |_, _| Ok(()), None).map(|(report, _)| report)
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn observe(
    path: &Path,
    mut o: Options,
    previous: Option<&Path>,
    stop: Stop,
    mut notify: impl FnMut(&Checkpoint) -> Result<()>,
    mut progress: impl FnMut(usize, &[crate::Candidate]) -> Result<()>,
    expected: Option<&Config>,
) -> Result<(Value, Previews)> {
    let output = Output::prepare(path)?;
    let prior = previous
        .map(|path| {
            let old = Store::open(path, false)?;
            if old.dir.session_file("session.json")?.is_some() {
                return Err(Error::AlreadyExists);
            }
            let saved: Recipe = read(&old.dir, "scan-progress.json", 128 << 10)?;
            if saved.native_version != NATIVE_VERSION || saved.source.algorithm != ALGORITHM {
                return Err(Error::Version);
            }
            Ok((old, saved))
        })
        .transpose()?;
    let guard = Guard::build(&o, prior.as_ref().map(|(_, r)| r.stamp.as_str()), stop)?;
    if expected.is_some_and(|old| old != &guard.config) {
        return Err(Error::SourceChanged);
    }
    o.image = guard.config.path.clone();
    let recipe = Recipe {
        native_version: NATIVE_VERSION,
        options: o,
        source: guard.config.clone(),
        stamp: guard.stamp.clone(),
    };
    let mut committed = None;
    if let Some((old, saved)) = prior {
        if digest(&saved)? != digest(&recipe)? || old.config != recipe.source {
            return Err(Error::SourceChanged);
        }
        if let Some(saved) = old.checkpoint()? {
            committed = Some((old, saved));
        }
    }
    let mut store = Store::create(output, &recipe.source)?;
    save(&store.dir, "scan-progress.json", &recipe)?;
    #[cfg(feature = "r4-qa")]
    if crate::export::fault("scan_cancel") {
        return Err(Error::Cancelled);
    }
    let (mut task, derived) = Task::scan(guard, &recipe, stop)?;
    let start = start_checkpoint(&recipe)?;
    let meta = derived.meta();
    let prior_ref = committed.as_ref().map(|(old, saved)| (old, saved));
    let (cp, ids) = store.commit_stream(&start, &meta, prior_ref, stop, |emit| {
        task.stream_candidates(stop, &mut progress, emit)?;
        task.guard.check(stop)
    })?;
    let receipt = receipt(&recipe, &cp, &derived.warnings);
    #[cfg(feature = "r4-qa")]
    if crate::export::fault("before_receipt") {
        return Err(Error::Cancelled);
    }
    save(&store.dir, "session.json", &receipt)?;
    notify(&cp)?;
    task.guard.close();
    let session_path = store.dir.path().join("session.json");
    let identity = store.identity.clone();
    drop(store);
    Ok((
        json!({"status":receipt["status"],"candidate_count":cp.candidates,"warnings":derived.warnings,
        "session":session_path,"full_hashes":task.guard.hashes,
        "resume_mode":previous.map(|_|"verified_replay")}),
        Previews {
            task,
            ids,
            recipe,
            cp,
            receipt,
            identity,
        },
    ))
}

pub(crate) fn resume(
    path: &Path,
    out: Option<PathBuf>,
    stop: Stop,
    notify: impl FnMut(&Checkpoint) -> Result<()>,
) -> Result<Value> {
    let dir = Directory::open(path)?;
    let recipe: Recipe = read(&dir, "scan-progress.json", 128 << 10)?;
    if recipe.native_version != NATIVE_VERSION || recipe.source.algorithm != ALGORITHM {
        return Err(Error::Version);
    }
    scan(
        &out.unwrap_or(resume_path(path)?),
        recipe.options,
        Some(path),
        stop,
        notify,
    )
}
fn replay(store: &Store, stop: Stop) -> Result<Previews> {
    let recipe: Recipe = read(&store.dir, "scan-progress.json", 128 << 10)?;
    if recipe.native_version != NATIVE_VERSION || recipe.source.algorithm != ALGORITHM {
        return Err(Error::Version);
    }
    if recipe.source != store.config || recipe.options.image != store.config.path {
        return Err(Error::InvalidSession);
    }
    let guard = Guard::build(&recipe.options, Some(&recipe.stamp), stop)?;
    if guard.config != recipe.source {
        return Err(Error::SourceChanged);
    }
    let (mut task, derived) = Task::scan(guard, &recipe, stop)?;
    let start = start_checkpoint(&recipe)?;
    let meta = derived.meta();
    let (cp, ids) = store.compare_stream(&start, &meta, stop, |emit| {
        task.stream_candidates(stop, &mut |_, _| Ok(()), emit)
    })?;
    let saved: Value = read(&store.dir, "session.json", 256 << 10)?;
    if store.checkpoint()?.as_ref() != Some(&cp)
        || receipt(&recipe, &cp, &derived.warnings) != saved
    {
        return Err(Error::InvalidSession);
    }
    task.guard.check(stop)?;
    Ok(Previews {
        task,
        ids,
        recipe,
        cp,
        receipt: saved,
        identity: store.identity.clone(),
    })
}

/// Trusted only inside the worker that derived this batch. Never reconstruct
/// the block seals or the extraction plan from the writable session database.
pub struct Previews {
    task: Task,
    ids: Vec<[u8; 32]>,
    recipe: Recipe,
    cp: Checkpoint,
    receipt: Value,
    identity: String,
}
impl Previews {
    pub fn open(path: &Path, stop: Stop) -> Result<Self> {
        Self::from_store(&Store::open(path, false)?, stop)
    }
    pub(crate) fn from_store(store: &Store, stop: Stop) -> Result<Self> {
        let mut session = store.read_snapshot(|s| replay(s, stop))?;
        session.task.guard.close();
        Ok(session)
    }
    fn check_session(&self, store: &Store) -> Result<()> {
        if store.identity != self.identity
            || store.config != self.recipe.source
            || read::<Recipe>(&store.dir, "scan-progress.json", 128 << 10)? != self.recipe
            || read::<Value>(&store.dir, "session.json", 256 << 10)? != self.receipt
            || crate::store::checkpoint(&store.conn)?.as_ref() != Some(&self.cp)
        {
            return Err(Error::InvalidSession);
        }
        Ok(())
    }
    fn index(&self, row: u32, id: &str) -> Result<usize> {
        let i = row.checked_sub(1).ok_or(Error::InvalidSelection)? as usize;
        let want = crate::store::decode_id(id)?;
        if self.ids.get(i) != Some(&want) {
            return Err(Error::InvalidSession);
        }
        Ok(i)
    }
    pub(crate) fn preview_row(
        &mut self,
        store: &Store,
        row: u32,
        id: &str,
        stop: Stop,
    ) -> Result<Value> {
        self.check_session(store)?;
        self.preview_at(self.index(row, id)?, stop)
    }
    pub(crate) fn export_rows(
        &mut self,
        store: &Store,
        dest: &Path,
        rows: &[u32],
        ids: &[String],
        options: export::Options,
        stop: Stop,
    ) -> Result<Value> {
        let target = Output::prepare(dest)?;
        if options.max_file_bytes == 0 || options.max_file_bytes > i64::MAX as u64 {
            return Err(Error::Bounds);
        }
        if rows.is_empty() || rows.len() != ids.len() {
            return Err(Error::InvalidSelection);
        }
        let indices = rows
            .iter()
            .zip(ids)
            .map(|(&row, id)| self.index(row, id))
            .collect::<Result<Vec<_>>>()?;
        let start = start_checkpoint(&self.recipe)?;
        let chosen = store.read_snapshot(|s| {
            self.check_session(s)?;
            s.verify_native(&start, &self.cp, &self.ids, rows, stop)
        })?;
        self.task.indices = indices;
        self.task.guard.hashes = 0;
        let result = (|| {
            self.task
                .guard
                .begin(true, Some(&self.recipe.stamp), stop)?;
            export::batch(
                &mut self.task,
                &chosen,
                store.dir.path(),
                target,
                options,
                stop,
            )
        })();
        self.task.guard.close();
        self.task.indices.clear();
        result
    }
    pub fn preview(&mut self, id: &str, stop: Stop) -> Result<Value> {
        let want = crate::store::decode_id(id)?;
        let i = self
            .ids
            .iter()
            .position(|item| *item == want)
            .ok_or(Error::InvalidSelection)?;
        self.preview_at(i, stop)
    }
    fn preview_at(&mut self, i: usize, stop: Stop) -> Result<Value> {
        let id = shihui_core::hex(self.ids.get(i).ok_or(Error::InvalidSelection)?);
        let size = self.task.size(i)?;
        if size > 32 << 20 {
            return Err(Error::Limit);
        }
        let previous = self.task.guard.hashes;
        let full = self.task.needs_full(i);
        let result = (|| {
            self.task.guard.begin(full, None, stop)?;
            let mut data = Vec::with_capacity(size as usize);
            let hash = self.task.copy(i, stop, |b| {
                if b.len() > size as usize - data.len() {
                    return Err(Error::Bounds);
                }
                data.extend_from_slice(b);
                Ok(())
            })?;
            if data.len() as u64 != size {
                return Err(Error::ShortRead);
            }
            let view = render::render(&data, stop)?;
            #[cfg(feature = "r4-qa")]
            if crate::export::fault("preview_changed") {
                return Err(Error::SourceChanged);
            }
            self.task.guard.check(stop)?;
            Ok(json!({"id":id,"size":size,"sha256":hash,"view":view,
                "progressive_length_unknown":self.task.progressive_without_length(i),
                "source_verification":if full{"full_recheck"}else{"related_ranges_verified"},
                "index_build_hashes":1,"extra_full_hashes":self.task.guard.hashes-previous,
                "verified_block_bytes":self.task.guard.bytes}))
        })();
        self.task.guard.close();
        result
    }
}

pub(crate) fn recover(
    path: &Path,
    dest: &Path,
    ids: &[String],
    selected: bool,
    options: export::Options,
    stop: Stop,
) -> Result<Value> {
    recover_from_store(
        &Store::open(path, false)?,
        dest,
        ids,
        selected,
        options,
        stop,
    )
}

pub(crate) fn recover_from_store(
    store: &Store,
    dest: &Path,
    ids: &[String],
    selected: bool,
    options: export::Options,
    stop: Stop,
) -> Result<Value> {
    let target = Output::prepare(dest)?;
    if options.max_file_bytes == 0 || options.max_file_bytes > i64::MAX as u64 {
        return Err(Error::Bounds);
    }
    let (mut task, chosen) = store.read_snapshot(|s| {
        let Previews {
            mut task,
            ids: all_ids,
            ..
        } = replay(s, stop)?;
        if !selected && ids.is_empty() {
            let (indices, chosen) = s.candidates_where(|i| task.default_payload(i))?;
            task.indices = indices;
            return Ok((task, chosen));
        }
        let chosen = s.chosen(ids, selected)?;
        let indices = all_ids
            .iter()
            .enumerate()
            .map(|(i, id)| (*id, i))
            .collect::<std::collections::HashMap<_, _>>();
        for c in &chosen {
            let id = crate::store::decode_id(&c.id)?;
            let &i = indices.get(&id).ok_or(Error::InvalidSelection)?;
            task.indices.push(i);
        }
        Ok((task, chosen))
    })?;
    export::batch(&mut task, &chosen, store.dir.path(), target, options, stop)
}

pub fn exit_code(v: &Value) -> u8 {
    match v["status"].as_str() {
        Some("cancelled") => 130,
        Some("failed" | "source_changed") => 2,
        Some("completed_with_errors" | "partial" | "incomplete") => 1,
        _ if v.get("recovery_completed").is_some()
            && (v["recovery_completed"] != true
                || v["exact_content_matches"] != v["total_targets"]) =>
        {
            1
        }
        _ => u8::from(
            ["failed_count", "skipped_count", "partial_count"]
                .iter()
                .any(|&k| v[k].as_u64().unwrap_or(0) > 0),
        ),
    }
}
