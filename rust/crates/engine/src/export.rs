//! Plan relative names before extraction. A path is never an authority to write.
use crate::Candidate;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use shihui_core::{Error, Result, hex};
use shihui_platform::{Directory, Output, check_name};
use shihui_protocol::desktop::ProgressiveExport;
use std::{
    collections::{BTreeMap, BTreeSet},
    io::{Read, Write},
    path::Path,
};

fn relative(c: &Candidate) -> Vec<String> {
    if let Some(path) = c.path.as_deref().and_then(|p| p.strip_prefix('/')) {
        let parts: Vec<_> = path.split('/').collect();
        if parts.len() <= 64
            && parts
                .iter()
                .all(|p| check_name(p).is_ok() && p.encode_utf16().count() <= 220)
        {
            return parts.into_iter().map(str::to_string).collect();
        }
    }
    vec!["_unknown".to_string(), format!("{}.bin", c.id)]
}

fn plan(
    candidates: &[Candidate],
    fragment: impl Fn(usize) -> Option<u64>,
) -> (BTreeSet<String>, Vec<String>) {
    let mut dirs = BTreeSet::from(["files".to_owned()]);
    let mut spelling = BTreeMap::new();
    let mut names = Vec::with_capacity(candidates.len());
    for (index, candidate) in candidates.iter().enumerate() {
        let mut parts = relative(candidate);
        let mut file = parts.pop().expect("a fallback is always available");
        if let Some(offset) = fragment(index) {
            file.push_str(&format!(".fragment-{offset:x}"));
        }
        let mut parent = "files".to_string();
        for name in parts {
            let child = format!("{parent}/{name}");
            parent = spelling
                .entry(child.to_uppercase())
                .or_insert(child)
                .clone();
            dirs.insert(parent.clone());
        }
        names.push((parent, file));
    }
    // Give directories priority over files, independent of enumeration order.
    let mut used: BTreeSet<_> = dirs.iter().map(|p| p.to_uppercase()).collect();
    let mut suffixes = BTreeMap::new();
    let mut files = Vec::new();
    for (parent, name) in names {
        let mut target = format!("{parent}/{name}");
        let n = suffixes.entry(target.to_uppercase()).or_insert(1u64);
        while !used.insert(target.to_uppercase()) {
            *n += 1;
            target = match name.rsplit_once('.') {
                Some((stem, ext)) if !stem.is_empty() => format!("{parent}/{stem} ({n}).{ext}"),
                _ => format!("{parent}/{name} ({n})"),
            };
        }
        files.push(target);
    }
    (dirs, files)
}

pub(crate) fn reread(dir: &Directory, name: &str) -> Result<(u64, String)> {
    let mut file = dir.read_file(name)?;
    let mut hash = Sha256::new();
    let mut bytes = 0;
    let mut buf = [0u8; 65536];
    loop {
        let n = file.read(&mut buf).map_err(|_| Error::Output)?;
        if n == 0 {
            break;
        }
        hash.update(&buf[..n]);
        bytes += n as u64;
    }
    Ok((bytes, hex(&hash.finalize())))
}

// The common writer owns name allocation, syncing, read-back and reporting.
// Backends are responsible for binding a candidate to the verified source.
pub(crate) trait Extraction {
    fn progressive_length_unknown(&self, _index: usize) -> bool {
        false
    }
    fn full_hashes(&self) -> Option<u64> {
        None
    }
    fn file_name(&self, _index: usize) -> Option<String> {
        None
    }
    fn finish_row(&self, _index: usize, _row: &mut Value) {}
    fn fragment(&self, _index: usize) -> Option<u64> {
        None
    }
    fn describe(&self, _index: usize, _candidate: &Candidate, _row: &mut Value) {}
    fn config(&self) -> &crate::Config;
    fn method(&self) -> &'static str;
    fn warnings(&self, _index: usize) -> Vec<&'static str> {
        vec![]
    }
    fn extract_to(
        &mut self,
        index: usize,
        c: &Candidate,
        stop: &dyn Fn() -> bool,
        file: &mut std::fs::File,
    ) -> Result<String>;
    fn verify_source(&mut self, stop: &dyn Fn() -> bool) -> Result<()>;
}

fn write_one(
    scan: &mut impl Extraction,
    index: usize,
    stop: &dyn Fn() -> bool,
    root: &Directory,
    c: &Candidate,
    relative: &str,
    row: &mut Value,
) -> Result<()> {
    let (folder, name) = relative.rsplit_once('/').ok_or(Error::BadPath)?;
    let dir = Directory::open(&root.path().join(folder))?;
    let mut file = dir.new_file(name)?;
    row["saved_path"] = json!(relative);
    let result = scan.extract_to(index, c, stop, &mut file);
    let synced = file.sync_all();
    drop(file);
    let (actual, hash) = reread(&dir, name)?;
    row["actual_size"] = json!(actual);
    row["sha256"] = json!(hash);
    synced.map_err(|_| Error::Output)?;
    if result? != hash || actual != c.size {
        return Err(Error::Output);
    }
    row["status"] = json!("exported_unverified");
    Ok(())
}

pub(crate) struct Options {
    pub max_file_bytes: u64,
    pub progressive: ProgressiveExport,
}

impl Options {
    pub fn safe(max_file_bytes: u64) -> Self {
        Self {
            max_file_bytes,
            progressive: ProgressiveExport::Skip,
        }
    }
}

pub(crate) fn batch(
    scan: &mut impl Extraction,
    candidates: &[Candidate],
    session: &Path,
    target: Output,
    options: Options,
    stop: &dyn Fn() -> bool,
) -> Result<Value> {
    let limit = options.max_file_bytes;
    // Ask only about selected, writable-size candidates, before creating any
    // output. The follow-up request goes through normal source and ID checks.
    if options.progressive == ProgressiveExport::Ask {
        let mut count = 0;
        for (i, c) in candidates.iter().enumerate() {
            if stop() {
                return Err(Error::Cancelled);
            }
            if c.size <= limit && scan.progressive_length_unknown(i) {
                count += 1;
            }
        }
        if count > 0 {
            return Ok(
                json!({"status":"confirmation_required","progressive_count":count,
                "max_file_bytes":limit}),
            );
        }
    }
    let (dirs, mut files) = plan(candidates, |i| scan.fragment(i));
    for (i, path) in files.iter_mut().enumerate() {
        if let Some(name) = scan.file_name(i) {
            check_name(&name)?;
            *path = format!("files/_unknown/{name}");
        }
    }
    if stop() {
        return Err(Error::Cancelled);
    }
    let root = target.create()?;
    let report_file = root.new_file("recovery.json");
    let mut results = Vec::new();
    let (mut failed, mut skipped, mut exported) = (0, 0, 0);
    let mut partial = 0;
    let mut progressive_without_length = 0;
    let mut progressive_skipped = 0;
    let mut trouble = None;
    let mut rejected = BTreeMap::new();
    for dir in dirs {
        if let Err(e) = Output::prepare(&root.path().join(&dir)).and_then(Output::create) {
            rejected.insert(dir, e);
        }
    }
    for (index, (c, relative)) in candidates.iter().zip(files).enumerate() {
        if stop() {
            trouble = Some(Error::Cancelled);
        }
        if trouble.is_some() {
            break;
        }
        let mut row = json!({"candidate_id":c.id,"original_path":c.path,"observed_path":c.path,
            "expected_size":c.size,"recovery_method":scan.method(),
            "path_evidence":if c.path.is_some() {"filesystem_entry"} else {"unknown"},
            "actual_size":0,"sha256":null,"saved_path":null,"status":"failed","warnings":scan.warnings(index)});
        if c.path.is_none() {
            row["observed_path_hex"] = json!(hex(&c.raw));
            row["code_page"] = json!(scan.config().code_page);
        }
        scan.describe(index, c, &mut row);
        let unknown = scan.progressive_length_unknown(index);
        let failure = relative
            .match_indices('/')
            .find_map(|(end, _)| rejected.get(&relative[..end]));
        if c.size > limit {
            skipped += 1;
            row["status"] = json!("skipped");
            row["warnings"] = json!(["max_file_bytes"]);
        } else if unknown && options.progressive != ProgressiveExport::Allow {
            skipped += 1;
            progressive_skipped += 1;
            row["status"] = json!("skipped");
            row["skip_reason"] = json!("progressive_length_unknown");
        } else if let Some(e) = failure {
            failed += 1;
            row["warnings"] = json!([e]);
        } else if let Err(e) = write_one(scan, index, stop, &root, c, &relative, &mut row) {
            failed += 1;
            row["warnings"] = json!([e]);
            if matches!(e, Error::Cancelled | Error::SourceChanged) {
                trouble = Some(e);
            }
        } else if scan.fragment(index).is_some() {
            partial += 1;
            row["status"] = json!("partial");
        } else {
            exported += 1;
            if unknown {
                progressive_without_length += 1;
            }
        }
        scan.finish_row(index, &mut row);
        results.push(row);
    }
    let checked = scan.verify_source(stop);
    if let Err(e) = checked {
        trouble = Some(e);
    }
    let status = match trouble {
        Some(Error::Cancelled) => "cancelled",
        Some(Error::SourceChanged) => "source_changed",
        Some(_) => "failed",
        _ => "completed",
    };
    let config = scan.config();
    let mut report = json!({"schema_version":1,"prototype_version":env!("CARGO_PKG_VERSION"),
        "source":{"path":config.path,"size":config.size,"sha256":config.sha256},
        "status":status,"source_verification":if checked.is_ok() && trouble.is_none() {"unchanged"} else {"unconfirmed"},
        "source_error":checked.err(),"session":session,"destination":root.path(),
        "selected_count":candidates.len(),"processed_count":results.len(),"exported_unverified_count":exported,
        "progressive_length_unknown_count":progressive_without_length,
        "progressive_skipped_count":progressive_skipped,
        "failed_count":failed,"partial_count":partial,"skipped_count":skipped,"error":trouble,
        "integrity_note":"Extraction and a computed SHA-256 do not prove original content."});
    report["results"] = Value::Array(results);
    if let Some(hashes) = scan.full_hashes() {
        report["full_hashes"] = json!(hashes);
    }
    if status == "source_changed" {
        report["requires_recheck"] = json!({"first":0,"count":report["processed_count"]});
    }
    let publish = |file: Result<std::fs::File>, _fallback: bool| -> Result<()> {
        #[cfg(feature = "r4-qa")]
        if fault("both_reports") || (!_fallback && fault("report")) {
            return Err(Error::Output);
        }
        let mut file = std::io::BufWriter::new(file?);
        serde_json::to_writer(&mut file, &report).map_err(|_| Error::Output)?;
        file.flush()
            .and_then(|_| file.get_ref().sync_all())
            .map_err(|_| Error::Output)
    };
    if publish(report_file, false).is_err() {
        let fallback = session.join("recovery-report");
        if scan.full_hashes().is_none()
            || Output::prepare(&fallback)
                .and_then(Output::create)
                .and_then(|dir| publish(dir.new_file("recovery.json"), true))
                .is_err()
        {
            eprintln!(
                "Report not saved. Keep the files in {} and verify them independently.",
                root.path().display()
            );
            return Err(Error::ReportNotSaved);
        }
        eprintln!(
            "Destination report failed. Fallback report saved in {}",
            fallback.display()
        );
        report["report_fallback"] = json!(fallback.join("recovery.json"));
    }
    if scan.full_hashes().is_some() {
        let obj = report.as_object_mut().ok_or(Error::Output)?;
        obj.remove("results");
        obj.remove("source");
        return Ok(report);
    }
    if let Some(e) = trouble {
        return Err(e);
    }
    Ok(
        json!({"exported":exported,"failed":failed,"partial":partial,"skipped":skipped,"source_verification":"unchanged"}),
    )
}

#[cfg(feature = "r4-qa")]
pub(crate) fn fault(point: &str) -> bool {
    std::env::var("SHIHUI_R8_FAULT").as_deref() == Ok(point)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reserve_directories_before_case_insensitive_file_conflicts() {
        let candidates = [
            "/a",
            "/A/a.txt",
            "/a/A.txt",
            "/A/a (2).txt",
            "/con.txt",
            "/../x",
            "/x:ads",
            "/x. ",
            "",
        ]
        .into_iter()
        .enumerate()
        .map(|(i, s)| Candidate {
            id: format!("{i:064x}"),
            path: (!s.is_empty()).then(|| s.into()),
            raw: s.as_bytes().to_vec(),
            size: 0,
            inode: String::new(),
            mtime: 0,
            crtime: 0,
        })
        .collect::<Vec<_>>();
        let (dirs, names) = plan(&candidates, |_| None);
        assert!(dirs.contains("files/A"));
        assert_eq!(
            &names[..4],
            [
                "files/a (2)",
                "files/A/a.txt",
                "files/A/A (2).txt",
                "files/A/a (2) (2).txt"
            ]
        );
        assert!(names[4..].iter().all(|n| n.starts_with("files/_unknown/")));
        assert_eq!(
            names
                .iter()
                .map(|x| x.to_uppercase())
                .collect::<BTreeSet<_>>()
                .len(),
            candidates.len()
        );
    }

    #[test]
    fn middle_export_gap_preserves_previous_file_prefix_and_next_file() {
        use crate::{Config, checkpoint::digest};
        use shihui_core::{
            Reader, Window,
            allocation::Allocation,
            carve::{self, Found, Kind},
        };
        use shihui_platform::Image;

        struct Task {
            image: Image,
            config: Config,
            map: Allocation,
            files: Vec<Found>,
        }
        impl Extraction for Task {
            fn config(&self) -> &Config {
                &self.config
            }
            fn method(&self) -> &'static str {
                "content_carving"
            }
            fn file_name(&self, i: usize) -> Option<String> {
                Some(format!("{:016x}-{i}.png", self.files[i].extents[0][0]))
            }
            fn finish_row(&self, i: usize, row: &mut Value) {
                let n = row["actual_size"].as_u64().unwrap_or(0);
                let expected = self.files[i].size;
                row["missing"] = if n < expected {
                    json!([[n, expected - n]])
                } else {
                    json!([])
                };
                row["error"] = if row["status"] == "failed" {
                    row["warnings"][0].clone()
                } else {
                    Value::Null
                };
            }
            fn extract_to(
                &mut self,
                i: usize,
                _: &Candidate,
                stop: &dyn Fn() -> bool,
                file: &mut std::fs::File,
            ) -> Result<String> {
                carve::extract(
                    &mut Reader::new(&mut self.image, stop)?,
                    &self.map,
                    &self.files[i],
                    |b| file.write_all(b).map_err(|_| Error::Output),
                )
            }
            fn verify_source(&mut self, _: &dyn Fn() -> bool) -> Result<()> {
                Ok(())
            }
        }

        let path = std::env::temp_dir().join(format!("r7-batch-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir(&path).unwrap();
        let image_path = path.join("batch.img");
        let payload = vec![42u8; 2048];
        let sha = |data: &[u8]| hex(&Sha256::digest(data));
        std::fs::write(&image_path, &payload).unwrap();
        let image = Image::open(&image_path).unwrap();
        let config = Config {
            algorithm: crate::native::ALGORITHM.into(),
            path: image_path,
            sha256: sha(&payload),
            capture: None,
            size: 2048,
            sector: 512,
            offset: 0,
            code_page: 65001,
            limit: 3,
        };
        let make = |extents: Vec<[u64; 2]>| {
            let size = extents.iter().map(|e| e[1]).sum();
            Found {
                kind: Kind::Png,
                size,
                sha256: sha(&payload[..size as usize]),
                extents,
                validation: "test",
                dimensions: None,
            }
        };
        let mut task = Task {
            image,
            config,
            map: Allocation::new(Window::whole(2048), 512, vec![4]).unwrap(),
            files: vec![
                make(vec![[0, 512]]),
                make(vec![[512, 512], [1024, 512]]),
                make(vec![[1536, 512]]),
            ],
        };
        let files: Vec<_> = task
            .files
            .iter()
            .map(|f| Candidate {
                id: digest(f).unwrap(),
                size: f.size,
                path: None,
                raw: vec![],
                inode: String::new(),
                mtime: 0,
                crtime: 0,
            })
            .collect();
        let dest = path.join("export");
        let result = batch(
            &mut task,
            &files,
            &path,
            Output::prepare(&dest).unwrap(),
            Options::safe(u64::MAX),
            &|| false,
        )
        .unwrap();
        assert_eq!(result["exported"], 2);
        assert_eq!(result["failed"], 1);
        let report: Value =
            serde_json::from_slice(&std::fs::read(dest.join("recovery.json")).unwrap()).unwrap();
        let rows = report["results"].as_array().unwrap();
        assert_eq!(rows.len(), 3);
        for (i, row) in rows.iter().enumerate() {
            let data = std::fs::read(dest.join(row["saved_path"].as_str().unwrap())).unwrap();
            assert_eq!(data, payload[..512]);
            assert_eq!(row["actual_size"], 512);
            assert_eq!(row["sha256"], sha(&data));
            if i == 1 {
                assert_eq!(row["status"], "failed");
                assert_eq!(row["error"], "missing_range");
                assert_eq!(row["missing"], json!([[512, 512]]));
            } else {
                assert_eq!(row["status"], "exported_unverified");
                assert_eq!(row["missing"], json!([]));
            }
        }
        drop(task);
        std::fs::remove_dir_all(path).unwrap();
    }
}
