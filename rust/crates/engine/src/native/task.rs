use super::{Guard, Recipe, Stop};
use crate::{Candidate, Config, checkpoint::digest, export::Extraction, store::StreamMeta};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use shihui_core::{
    Error, Format, Reader, Result,
    allocation::Allocation,
    carve::{self, Kind},
    fat, hex, inspect, ntfs,
};
use std::{collections::BTreeMap, io::Write};

enum Files {
    Fat(Box<fat::Catalog>),
    Ntfs(Box<ntfs::Catalog>),
}
pub(super) struct Derived {
    pub records: u64,
    pub skipped: BTreeMap<&'static str, u64>,
    pub warnings: Vec<&'static str>,
    pub end_of_directory: bool,
    pub pending: usize,
    pub count: usize,
}
impl Derived {
    pub fn meta(&self) -> StreamMeta<'_> {
        StreamMeta {
            records: self.records,
            count: self.count,
            skipped: &self.skipped,
            end_of_directory: self.end_of_directory,
            pending: self.pending,
        }
    }
}
pub(super) struct Task {
    pub guard: Guard,
    catalog: Files,
    allocation: Option<Allocation>,
    found: Vec<carve::Found>,
    directory_hints: BTreeMap<usize, (String, bool)>,
    progressive_without_length: Vec<usize>,
    first_carved: usize,
    pub indices: Vec<usize>,
}
impl Task {
    pub fn progressive_without_length(&self, i: usize) -> bool {
        self.progressive_without_length.binary_search(&i).is_ok()
    }

    pub fn size(&self, i: usize) -> Result<u64> {
        if let Some(f) = self.carved(i) {
            return Ok(f.size);
        }
        match &self.catalog {
            Files::Ntfs(c) => Ok(c.files().get(i).ok_or(Error::InvalidSelection)?.size),
            Files::Fat(c) => Ok(c.files().get(i).ok_or(Error::InvalidSelection)?.size),
        }
    }
    pub fn default_payload(&self, i: usize) -> bool {
        match &self.catalog {
            Files::Ntfs(c) => c
                .files()
                .get(i)
                .is_none_or(|f| f.method != "recycle_metadata"),
            Files::Fat(_) => true,
        }
    }
    pub fn scan(mut guard: Guard, recipe: &Recipe, stop: Stop) -> Result<(Self, Derived)> {
        let o = &recipe.options;
        let guided = o.assemble_jpeg;
        let mut warnings = vec![];
        let mut skipped = BTreeMap::new();
        let mut records;
        let mut r = Reader::new(&mut guard, stop)?;
        let mut parts = inspect(&mut r, o.sector, Some(o.offset))?;
        let part = parts.pop().ok_or(Error::InvalidTable)?;
        if !parts.is_empty() {
            return Err(Error::InvalidTable);
        }
        let mut formats = vec![];
        if o.png {
            formats.push(Kind::Png)
        }
        if o.jpeg {
            formats.push(Kind::Jpeg)
        }
        if o.office {
            formats.extend([Kind::Docx, Kind::Xlsx])
        }
        let mut allocation = None;
        let mut catalog = if part.format == Format::Ntfs {
            let (cat, map) =
                ntfs::Catalog::scan_with_allocation(&mut r, &part, o.limit, o.log, false)?;
            if !formats.is_empty() {
                allocation = Some(map);
            }
            records = cat.stats.records;
            skipped = cat.stats.rejected.clone();
            Files::Ntfs(Box::new(cat))
        } else {
            if o.log {
                return Err(Error::Unsupported);
            }
            let mut cat = fat::Catalog::quick_with_lengths(
                &mut r,
                part,
                fat::Limits {
                    directories: 1_000_000,
                    candidates: o.limit,
                },
                guided,
            )?;
            if o.full && cat.traversal().complete {
                cat.expand(&mut r)?;
            }
            allocation = cat.finish_scan(&mut r, !formats.is_empty())?;
            let stats = cat.traversal();
            if !stats.complete || (o.full && !stats.orphan_searched) {
                warnings.push("incomplete_directory_traversal")
            }
            records = stats.directories + cat.files().len() as u64;
            Files::Fat(Box::new(cat))
        };
        guard.recording = false;
        let first_carved = match &catalog {
            Files::Ntfs(c) => c.files().len(),
            Files::Fat(c) => c.files().len(),
        };
        let mut found = vec![];
        let mut directory_hints = BTreeMap::new();
        let mut progressive_without_length = Vec::new();
        if let Some(map) = &allocation {
            let mut index = carve::Index::default();
            if guided && let Files::Fat(cat) = &mut catalog {
                index.set_deleted_lengths(cat.take_deleted_lengths());
            }
            index.scan(&mut Reader::new(&mut guard, stop)?, map, &formats, |_| {
                Ok(())
            })?;
            // Reuse a single signature index even with independent assembly flags.
            for reassemble in [false, true] {
                let group = formats
                    .iter()
                    .copied()
                    .filter(|k| {
                        let wants = match k {
                            Kind::Png => o.assemble_png,
                            Kind::Jpeg => o.assemble_jpeg,
                            _ => false,
                        };
                        wants == reassemble
                    })
                    .collect::<Vec<_>>();
                if group.is_empty() {
                    continue;
                }
                let settings = carve::Settings {
                    formats: &group,
                    threads: 3,
                    reassemble,
                    limit: o.limit.min(100_000) as usize,
                };
                let report = index.validate(&mut guard, map, &settings, stop)?;
                for lane in report.lanes {
                    if let Some((reason, _)) = lane.incomplete {
                        warnings.push(reason)
                    }
                }
                found.extend(report.candidates);
            }
            found.sort_by_key(|f| (f.extents[0][0], f.kind));
            let remaining = (o.limit as usize).saturating_sub(first_carved);
            if found.len() > remaining {
                found.truncate(remaining);
                warnings.push("candidate_limit")
            }
            for (offset, f) in found.iter().enumerate() {
                // An entropy-valid progressive scan can still be missing a
                // byte. Keep length evidence separate from filename evidence.
                if f.validation == "progressive_entropy" && !index.has_deleted_length(f) {
                    progressive_without_length.push(first_carved + offset);
                }
                if let Some((name, ordered)) = index.directory_hint(map, f, stop)? {
                    directory_hints.insert(first_carved + offset, (name.to_owned(), ordered));
                }
            }
            records += found.len() as u64;
        }
        let end_of_directory = warnings.is_empty();
        let pending = usize::from(!warnings.is_empty());
        let count = first_carved + found.len();
        Ok((
            Self {
                guard,
                catalog,
                allocation,
                found,
                directory_hints,
                progressive_without_length,
                first_carved,
                indices: vec![],
            },
            Derived {
                records,
                skipped,
                warnings,
                end_of_directory,
                pending,
                count,
            },
        ))
    }

    /// Streams derived candidates one by one, moving path strings out of the
    /// filesystem catalog and dropping each `Candidate` immediately after `emit`.
    pub fn stream_candidates(
        &mut self,
        stop: Stop,
        progress: &mut dyn FnMut(usize, &[Candidate]) -> Result<()>,
        emit: &mut dyn FnMut(&Candidate) -> Result<()>,
    ) -> Result<()> {
        let mut head = Vec::with_capacity(100);
        let mut seen = 0usize;
        let mut push = |item: Option<Candidate>| -> Result<()> {
            if let Some(c) = item {
                emit(&c)?;
                seen += 1;
                if head.len() < 100 {
                    head.push(c);
                }
                if seen.is_multiple_of(4096) {
                    progress(seen, &head)?;
                }
            } else {
                progress(seen, &head)?;
            }
            Ok(())
        };
        let config = &self.guard.config;
        match &mut self.catalog {
            Files::Ntfs(cat) => {
                for f in cat.files_mut() {
                    if stop() {
                        return Err(Error::Cancelled);
                    }
                    let id = digest(&(config, &*f))?;
                    let (path, name) = f.compact();
                    let raw = if path.is_some() {
                        Vec::new()
                    } else {
                        f.observed
                            .as_ref()
                            .or(name.as_ref())
                            .map_or(vec![], |n| n.as_bytes().to_vec())
                    };
                    push(Some(Candidate {
                        id,
                        inode: format!("{}:{}", f.record.unwrap_or_default(), f.sequence),
                        path,
                        raw,
                        size: f.size,
                        mtime: f.mtime,
                        crtime: f.crtime,
                    }))?;
                }
            }
            Files::Fat(cat) => {
                for f in cat.files_mut() {
                    if stop() {
                        return Err(Error::Cancelled);
                    }
                    let id = digest(&(config, &*f))?;
                    let path = f.path.take();
                    let name = f.name.take();
                    let raw = if path.is_some() {
                        Vec::new()
                    } else {
                        name.map_or(vec![], String::into_bytes)
                    };
                    push(Some(Candidate {
                        id,
                        inode: format!("{}:{}", f.parent, f.slot),
                        path,
                        raw,
                        size: f.size,
                        mtime: 0,
                        crtime: 0,
                    }))?;
                }
            }
        }
        push(None)?;
        if self.allocation.is_some() {
            for (offset, f) in self.found.iter().enumerate() {
                if stop() {
                    return Err(Error::Cancelled);
                }
                let hint = self.directory_hints.get(&(self.first_carved + offset));
                push(Some(Candidate {
                    id: digest(&(config, f))?,
                    inode: f.extents[0][0].to_string(),
                    path: hint
                        .filter(|(_, ordered)| *ordered)
                        .map(|(path, _)| path.clone()),
                    raw: hint
                        .filter(|(_, ordered)| !*ordered)
                        .map_or_else(Vec::new, |(path, _)| path.as_bytes().to_vec()),
                    size: f.size,
                    mtime: 0,
                    crtime: 0,
                }))?;
            }
            push(None)?;
        }
        Ok(())
    }
    fn carved(&self, i: usize) -> Option<&carve::Found> {
        self.found.get(i.checked_sub(self.first_carved)?)
    }
    pub fn needs_full(&self, i: usize) -> bool {
        self.carved(i).is_some_and(|f| f.extents.len() > 1)
    }
    pub fn copy(
        &mut self,
        i: usize,
        stop: &dyn Fn() -> bool,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<String> {
        self.guard.check(stop)?;
        let mut r = Reader::new(&mut self.guard, stop)?;
        if i >= self.first_carved {
            return carve::extract(
                &mut r,
                self.allocation.as_ref().ok_or(Error::InvalidSession)?,
                self.found
                    .get(i - self.first_carved)
                    .ok_or(Error::InvalidSelection)?,
                write,
            );
        }
        match &self.catalog {
            Files::Ntfs(cat) => cat.extract(&mut r, i, write),
            Files::Fat(cat) => {
                let mut sha = Sha256::new();
                cat.extract(&mut r, i, |b| {
                    write(b)?;
                    sha.update(b);
                    Ok(())
                })?;
                Ok(hex(&sha.finalize()))
            }
        }
    }
}
impl Extraction for Task {
    fn progressive_length_unknown(&self, index: usize) -> bool {
        self.progressive_without_length(self.indices[index])
    }
    fn config(&self) -> &Config {
        &self.guard.config
    }
    fn method(&self) -> &'static str {
        match &self.catalog {
            Files::Ntfs(_) => "ntfs_metadata",
            Files::Fat(c) => match c.part().format {
                Format::Exfat => "exfat_metadata",
                Format::Fat32 => "fat32_metadata",
                _ => "fat_metadata",
            },
        }
    }
    fn fragment(&self, index: usize) -> Option<u64> {
        if let Files::Ntfs(cat) = &self.catalog {
            let f = cat.files().get(self.indices[index])?;
            return f.fragment().then_some(f.file_offset);
        }
        None
    }
    fn describe(&self, index: usize, candidate: &Candidate, row: &mut Value) {
        let i = self.indices[index];
        if let Some(f) = self.carved(i) {
            row["carving"] = json!(f);
            row["recovery_method"] = json!("content_carving");
            row["content_status"] = json!("unverified");
            if let Some((path, ordered)) = self.directory_hints.get(&i) {
                row["observed_path"] = json!(path);
                row["path_evidence"] = json!(if *ordered {
                    "exfat_entry_ordered_free_runs"
                } else {
                    "exfat_entry_hint_only"
                });
            }
        } else if let Files::Ntfs(cat) = &self.catalog {
            ntfs_describe(&cat.files()[i], row)
        } else if let Files::Fat(cat) = &self.catalog
            && let Some(short) = &cat.files()[i].short
            && let Ok(name) = std::str::from_utf8(&candidate.raw)
            && name.starts_with('?')
        {
            // '?' is illegal in both FAT name forms. It exists only in the display hint.
            row["observed_path_hex"] = json!("");
            row["short_name_hex"] = json!(hex(short));
            row["residual_name"] = json!(name);
        }
    }
    fn warnings(&self, index: usize) -> Vec<&'static str> {
        let i = self.indices[index];
        if let Some(f) = self.carved(i) {
            let mut w = vec!["content_unverified"];
            if self
                .directory_hints
                .get(&i)
                .is_some_and(|(_, ordered)| *ordered)
            {
                w.push("inferred_cluster_chain");
            } else {
                w.push("unknown_original_path");
            }
            if f.extents.len() > 1 {
                w.push("bounded_reassembly")
            }
            if self.progressive_without_length(i) {
                w.push("progressive_length_unknown");
            } else if f.validation.starts_with("exfat_size_")
                || f.validation == "progressive_entropy"
            {
                w.push("deleted_length_hint");
            }
            return w;
        }
        match &self.catalog {
            Files::Ntfs(cat) => ntfs_warnings(&cat.files()[i]),
            Files::Fat(cat) => fat_warnings(&cat.files()[i]),
        }
    }
    fn file_name(&self, index: usize) -> Option<String> {
        let i = self.indices[index];
        if self
            .directory_hints
            .get(&i)
            .is_some_and(|(_, ordered)| *ordered)
        {
            return None;
        }
        let f = self.carved(i)?;
        let ext = match f.kind {
            Kind::Png => "png",
            Kind::Jpeg => "jpg",
            Kind::Docx => "docx",
            Kind::Xlsx => "xlsx",
        };
        Some(format!("{:016x}-{index}.{ext}", f.extents[0][0]))
    }
    fn extract_to(
        &mut self,
        index: usize,
        _: &Candidate,
        stop: &dyn Fn() -> bool,
        file: &mut std::fs::File,
    ) -> Result<String> {
        #[cfg(feature = "r4-qa")]
        if crate::export::fault("export_cancel") && index == 1 {
            return Err(Error::Cancelled);
        }
        #[cfg(feature = "r4-qa")]
        if crate::export::fault("full") {
            return Err(Error::Output);
        }
        #[cfg(feature = "r4-qa")]
        if crate::export::fault("short") {
            return self.copy(self.indices[index], stop, |b| {
                file.write_all(&b[..b.len() / 2])
                    .map_err(|_| Error::Output)?;
                Err(Error::Output)
            });
        }
        self.copy(self.indices[index], stop, |b| {
            file.write_all(b).map_err(|_| Error::Output)
        })
    }
    fn verify_source(&mut self, stop: &dyn Fn() -> bool) -> Result<()> {
        self.guard.full(stop)?;
        #[cfg(feature = "r4-qa")]
        if crate::export::fault("end_changed") {
            return Err(Error::SourceChanged);
        }
        Ok(())
    }
    fn full_hashes(&self) -> Option<u64> {
        Some(self.guard.hashes)
    }
}

fn ntfs_describe(f: &ntfs::File, row: &mut Value) {
    row["recovery_method"] = json!(f.method);
    if let Some(observed) = &f.observed {
        row["observed_path"] = json!(observed);
    }
    row["path_evidence"] = json!(f.evidence);
    row["content_status"] = json!(if f.fragment() {
        "fragment"
    } else {
        "unverified"
    });
    row["file_offset"] = json!(f.file_offset);
    row["original_size"] = json!(f.original_size);
    if let Some(meta) = &f.recycle {
        row["recycle_metadata"] = json!(meta);
        row["original_path"] = json!(meta.original_path);
    }
    if f.method == "ntfs_log" {
        row["ntfs_log"] = json!({"record":f.record,"sequence":f.sequence,"initialization_lsn":f.evidence_lsns.first(),
            "evidence_lsns":f.evidence_lsns,"original_size":f.original_size,"file_offset":f.file_offset,
            "extents":f.extents,"sha256":f.sha256,"allocation":"unallocated_clusters"});
    }
}

fn ntfs_warnings(f: &ntfs::File) -> Vec<&'static str> {
    let mut out = vec![];
    if f.fragment() {
        out.push("incomplete_fragment")
    }
    if f.method == "ntfs_log" {
        out.push("historical_mapping_unverified")
    }
    if f.recycle.is_some() {
        out.push("recycle_association_unverified")
    }
    if !f.has_path() {
        out.push("unknown_original_path")
    }
    out
}

fn fat_warnings(file: &fat::Found) -> Vec<&'static str> {
    let mut warnings = vec![];
    if file.orphan {
        warnings.push("orphan_record")
    }
    if file.short.is_some() && file.deleted_entry {
        warnings.push("short_first_byte_lost")
    }
    match file.chain.method {
        "cleared_inferred" => warnings.push("contiguous_inference"),
        "retained_chain" => warnings.push("possible_reuse"),
        _ => (),
    }
    warnings
}
