//! Independent of the candidate planner. Report digests never earn credit.
use super::*;
use sha2::{Digest, Sha256};
use shihui_core::hex;
use std::collections::{HashMap, HashSet, VecDeque};
mod fixture;
pub(crate) use fixture::fixture;

const INVALID: Error = Error::InvalidRecord;
const MAX: u64 = 64 << 20;
pub(super) fn outside(dir: &Directory, out: &Path) -> Result<()> {
    let (parent, name) = split(out)?;
    shihui_platform::check_name(name)?;
    let norm = |p: &Path| PathBuf::from(p.to_string_lossy().to_uppercase());
    if norm(parent.path()).starts_with(norm(dir.path())) {
        return Err(Error::BadPath);
    }
    Ok(())
}
pub(super) fn string(v: &Value) -> Result<&str> {
    v.as_str().filter(|s| !s.is_empty()).ok_or(INVALID)
}
pub(super) fn number(v: &Value) -> Result<u64> {
    v.as_u64().ok_or(INVALID)
}
pub(super) fn hash(v: &Value) -> Result<String> {
    let s = string(v)?.to_ascii_lowercase();
    if !crate::commands::valid_id(&s) {
        return Err(INVALID);
    }
    Ok(s)
}
fn key(s: &str) -> Option<String> {
    let path = s.replace('\\', "/");
    let p = if path.as_bytes().first().is_some_and(u8::is_ascii_alphabetic)
        && path.get(1..3) == Some(":/")
    {
        &path[3..]
    } else {
        path.strip_prefix('/').unwrap_or(&path)
    };
    if p.contains(':')
        || p.bytes().any(|b| b < 32)
        || p.split('/').any(|s| matches!(s, "" | "." | ".."))
    {
        return None;
    }
    Some(format!("/{}", p.to_ascii_lowercase()))
}
fn relative(s: &str) -> Result<String> {
    let name = s.replace('\\', "/");
    for part in name.split('/') {
        shihui_platform::check_name(part)?
    }
    Ok(name)
}
pub(super) fn split(path: &Path) -> Result<(Directory, &str)> {
    let dir = path.parent().ok_or(Error::BadPath)?;
    let dir = if dir.as_os_str().is_empty() || dir == Path::new(".") {
        Directory::open(&std::env::current_dir().map_err(|_| Error::Io)?)?
    } else {
        Directory::open(dir)?
    };
    Ok((
        dir,
        path.file_name()
            .and_then(|s| s.to_str())
            .ok_or(Error::BadPath)?,
    ))
}
fn actual(path: &Path, stop: Stop) -> Result<(String, u64, String)> {
    let (dir, name) = split(path)?;
    let mut file = dir.read_file(name)?;
    let id = shihui_platform::file_identity(&file)?;
    let before = file.metadata().map_err(|_| Error::Io)?;
    let mut sha = Sha256::new();
    let mut buf = vec![0; 1 << 20];
    let mut count = 0;
    loop {
        if stop() {
            return Err(Error::Cancelled);
        }
        let n = file.read(&mut buf).map_err(|_| Error::Io)?;
        if n == 0 {
            break;
        }
        sha.update(&buf[..n]);
        count += n as u64;
    }
    let after = file.metadata().map_err(|_| Error::Io)?;
    if count != before.len()
        || count != after.len()
        || before.modified().ok() != after.modified().ok()
        || shihui_platform::file_identity(&dir.read_file(name)?)? != id
    {
        return Err(Error::SourceChanged);
    }
    Ok((id, count, hex(&sha.finalize())))
}
pub(crate) fn run(
    root: &Path,
    manifest: &Path,
    output: Option<PathBuf>,
    stop: Stop,
) -> Result<Value> {
    let (dir, name) = split(manifest)?;
    let reference = read(&dir, name, MAX)?;
    let result = compare(root, &reference, stop)?;
    if let Some(p) = output {
        let (dir, name) = split(&p)?;
        save(&dir, name, &result)?
    }
    Ok(result)
}
pub(super) fn outputs(root: &Path, report: &Value, stop: Stop) -> Result<Vec<Value>> {
    if report["schema_version"] != 1
        || !matches!(
            report["status"].as_str(),
            Some("completed" | "source_changed" | "cancelled" | "failed")
        )
    {
        return Err(Error::InvalidSession);
    }
    let mut ids = HashSet::new();
    let mut names = HashSet::new();
    let mut files = HashSet::new();
    let mut outputs = vec![];
    for row in report["results"].as_array().ok_or(INVALID)? {
        if stop() {
            return Err(Error::Cancelled);
        }
        let status = string(&row["status"])?;
        if !ids.insert(string(&row["candidate_id"])?)
            || !matches!(
                status,
                "exported_unverified" | "partial" | "failed" | "skipped"
            )
        {
            return Err(INVALID);
        }
        for k in ["expected_size", "actual_size"] {
            if !row[k].is_null() {
                number(&row[k])?;
            }
        }
        for k in ["original_path", "observed_path"] {
            if !row[k].is_null() && !row[k].is_string() {
                return Err(INVALID);
            }
        }
        let claim = if row["sha256"].is_null() {
            None
        } else {
            Some(hash(&row["sha256"])?)
        };
        let mut v = json!({"candidate_id":row["candidate_id"],"saved_path":row["saved_path"],"reported_status":status,
            "status":"not_exported","actual_size":null,"actual_sha256":null});
        if row["saved_path"].is_null() {
            if matches!(status, "partial" | "exported_unverified") {
                return Err(INVALID);
            }
        } else {
            let name = relative(string(&row["saved_path"])?)?;
            if !names.insert(name.to_ascii_lowercase()) {
                return Err(INVALID);
            }
            let p = root.join(name);
            match actual(&p, stop) {
                Ok((id, size, sha)) => {
                    if !files.insert(id) {
                        return Err(INVALID);
                    }
                    if matches!(status, "partial" | "exported_unverified") {
                        v["status"] = json!("read_verified");
                        v["actual_size"] = json!(size);
                        v["actual_sha256"] = json!(sha);
                        v["report_size_matches"] =
                            json!(row["actual_size"].as_u64().map(|s| s == size));
                        v["report_hash_matches"] = json!(claim.map(|h| h == sha));
                        if row["content_status"] == "fragment" {
                            v["excluded_reason"] = json!("known_fragment")
                        }
                    }
                }
                Err(Error::SourceChanged) => v["status"] = json!("changed_during_verification"),
                Err(Error::Io) if !p.exists() => v["status"] = json!("missing"),
                Err(Error::Io | Error::AccessDenied) => v["status"] = json!("unreadable"),
                Err(e) => return Err(e),
            }
        }
        outputs.push(v)
    }
    Ok(outputs)
}
fn compare(root: &Path, manifest: &Value, stop: Stop) -> Result<Value> {
    let dir = Directory::open(root)?;
    let report: Value = read(&dir, "recovery.json", MAX)?;
    if manifest["schema_version"] != 1 {
        return Err(Error::Version);
    }
    let outputs = outputs(dir.path(), &report, stop)?;
    let mut paths: HashMap<String, Vec<&Value>> = HashMap::new();
    let mut by_content = HashMap::new();
    let mut by_exact = HashMap::new();
    let mut usable = 0;
    for (i, v) in outputs.iter().enumerate() {
        if v["status"] != "read_verified" || !v["excluded_reason"].is_null() {
            continue;
        }
        usable += 1;
        let content = (number(&v["actual_size"])?, hash(&v["actual_sha256"])?);
        if let Some(path) = report["results"][i]["original_path"].as_str().and_then(key) {
            paths
                .entry(path.clone())
                .or_default()
                .push(&v["candidate_id"]);
            by_exact.entry((path, content.clone())).or_insert(i);
        }
        by_content
            .entry(content)
            .or_insert_with(VecDeque::new)
            .push_back(i);
    }
    let mut seen = HashSet::new();
    let mut used = HashSet::new();
    let mut targets = vec![];
    for t in manifest["files"].as_array().ok_or(INVALID)? {
        let p = key(string(&t["original_path"])?).ok_or(INVALID)?;
        if !seen.insert(p.clone()) {
            return Err(INVALID);
        }
        let content = (number(&t["size"])?, hash(&t["sha256"])?);
        let chosen = by_exact.get(&(p.clone(), content.clone())).copied();
        if let Some(i) = chosen {
            used.insert(i);
        }
        targets.push((t, p, content, chosen));
    }
    let total = targets.len();
    let (mut complete, mut names, mut dirs) = (0, 0, 0);
    let mut details = vec![];
    for (target, p, content, mut chosen) in targets {
        if stop() {
            return Err(Error::Cancelled);
        }
        if chosen.is_none()
            && let Some(queue) = by_content.get_mut(&content)
        {
            while let Some(i) = queue.pop_front() {
                if used.insert(i) {
                    chosen = Some(i);
                    break;
                }
            }
        }
        let row = chosen.map_or(&Value::Null, |i| &report["results"][i]);
        let other = row["original_path"].as_str().and_then(key);
        let same = other.as_ref() == Some(&p);
        let name = other
            .as_ref()
            .is_some_and(|x| x.rsplit('/').next() == p.rsplit('/').next());
        let folder = other
            .as_ref()
            .is_some_and(|x| x.rsplit_once('/').map(|t| t.0) == p.rsplit_once('/').map(|t| t.0));
        complete += usize::from(same);
        names += usize::from(name);
        dirs += usize::from(folder);
        let ids = paths.remove(&p).unwrap_or_default();
        details.push(json!({"original_path":target["original_path"],"expected_size":content.0,"expected_sha256":content.1,
            "content_matches":chosen.is_some(),"path_matches":same,"filename_matches":name,"directory_matches":folder,
            "matched_candidate_id":row["candidate_id"],"matched_saved_path":row["saved_path"],"reported_original_path":row["original_path"],
            "status":if chosen.is_some(){"exact_content"}else if ids.is_empty(){"not_found"}else{"content_mismatch_or_consumed"},"path_candidate_ids":ids}));
    }
    let done = report["status"] == "completed";
    let rate = |n: usize| (total > 0).then(|| n as f64 / total as f64);
    Ok(
        json!({"schema_version":1,"recovery_status":report["status"],"recovery_completed":done,
        "all_targets_verified":total>0&&complete==total&&done,"total_targets":total,"exact_content_matches":used.len(),
        "correct_paths":complete,"correct_filenames":names,"correct_directories":dirs,"content_match_rate":rate(used.len()),
        "path_match_rate":rate(complete),"filename_match_rate":rate(names),"directory_match_rate":rate(dirs),
        "verified_output_files":usable,"targets":details,"outputs":outputs}),
    )
}
