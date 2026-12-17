//! Freeze and check stage membership first. The scanner receives only
//! image, geometry, budgets and selected algorithms.
use super::*;
use std::collections::BTreeMap;

const STAGES: [&str; 5] = [
    "before-delete",
    "after-direct-delete",
    "after-move-to-recycle-bin",
    "after-empty-recycle-bin",
    "after-additional-writes",
];
fn list(v: &Value) -> Result<&Vec<Value>> {
    v.as_array().filter(|a| a.len() <= 10000).ok_or(INVALID)
}
fn path(v: &Value) -> Result<String> {
    key(string(&v["original_path"])?).ok_or(INVALID)
}
fn require(ok: bool) -> Result<()> {
    if ok { Ok(()) } else { Err(INVALID) }
}
fn record(dir: &Directory, name: &str) -> Result<Value> {
    let p = dir.path().join(relative(name)?);
    let (dir, file) = split(&p)?;
    read(&dir, file, 8 << 20)
}
fn extra(dir: &Directory, id: &Value, pressure: u64) -> Result<()> {
    if pressure == 0 {
        return Ok(());
    }
    let v = record(dir, "write-pressure.json")?;
    let files = list(&v["files"])?;
    require(
        v["fixture_id"] == *id
            && v["schema_version"] == 1
            && v["bulk_mib"] == pressure
            && v["stage"] == STAGES[4]
            && v["small_file_count"] == 64
            && files.len() == 64 + pressure as usize,
    )?;
    let mut names = HashSet::new();
    let mut small = 0;
    for f in files {
        let s = relative(string(&f["relative_path"])?)?;
        require(
            s.starts_with("Samples/additional-writes/")
                && s.split('/').count() == 3
                && names.insert(s.to_lowercase()),
        )?;
        hash(&f["sha256"])?;
        match number(&f["size"])? {
            257 => small += 1,
            1048576 => (),
            _ => return Err(INVALID),
        }
    }
    require(small == 64)
}
fn recycle(dir: &Directory, originals: &HashMap<String, &Value>) -> Result<()> {
    let v = record(dir, "recycle-evidence.json")?;
    let mut pairs = HashSet::new();
    let mut seen = HashSet::new();
    for row in list(&v)? {
        let key = path(row)?;
        let item = originals.get(&key).ok_or(INVALID)?;
        let index = relative_path(row, "index_path")?;
        let data = relative_path(row, "content_path")?;
        let (folder, name) = index.rsplit_once('/').ok_or(INVALID)?;
        let rest = name
            .strip_prefix("$I")
            .filter(|s| !s.is_empty())
            .ok_or(INVALID)?;
        require(
            data == format!("{folder}/$R{rest}")
                && pairs.insert(index.to_ascii_lowercase())
                && seen.insert(key)
                && matches!(number(&row["index_version"])?, 1 | 2)
                && item["scenario"] == "recycle-bin"
                && item["size"] == row["size"]
                && hash(&row["sha256"])? == hash(&item["sha256"])?,
        )?;
    }
    require(
        seen.len()
            == originals
                .values()
                .filter(|v| v["scenario"] == "recycle-bin")
                .count(),
    )
}
fn relative_path(row: &Value, k: &str) -> Result<String> {
    let s = string(&row[k])?;
    key(s).ok_or(INVALID)?;
    Ok(s.replace('\\', "/"))
}
fn groups(targets: &Value, originals: &HashMap<String, &Value>, by_size: bool) -> Result<Value> {
    let mut counts = BTreeMap::new();
    for t in list(targets)? {
        let label = if by_size {
            format!("{:020}", number(&t["expected_size"])?)
        } else {
            string(&originals.get(&path(t)?).ok_or(INVALID)?["scenario"])?.to_owned()
        };
        let row = counts.entry(label).or_insert([0usize; 3]);
        row[0] += 1;
        row[1] += usize::from(t["content_matches"] == true);
        row[2] += usize::from(t["path_matches"] == true);
    }
    Ok(Value::Array(
        counts
            .into_iter()
            .map(|(k, n)| {
                let mut r =
                    json!({"total_targets":n[0],"exact_content_matches":n[1],"correct_paths":n[2]});
                if by_size {
                    r["size_bytes"] = json!(k.parse::<u64>().ok())
                } else {
                    r["scenario"] = json!(k)
                }
                r
            })
            .collect(),
    ))
}
pub(crate) fn fixture(
    root: &Path,
    output: &Path,
    png: bool,
    log: bool,
    stop: Stop,
) -> Result<Value> {
    let dir = Directory::open(root)?;
    outside(&dir, output)?;
    let result = record(&dir, "result.json")?;
    let id = &result["fixture_id"];
    let env = record(&dir, "environment.json")?;
    let fs = env["filesystem"].as_str().unwrap_or("NTFS");
    let profile = env["profile"].as_str().unwrap_or("basic");
    let pressure = env
        .get("write_pressure_mib")
        .map(number)
        .transpose()?
        .unwrap_or(0);
    let stages = record(&dir, "stages.json")?;
    let rows = list(&stages)?;
    require(
        result["status"] == "complete"
            && string(id)?.len() == 32
            && string(id)?
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            && env["fixture_id"] == *id
            && result["stages"] == stages
            && matches!(profile, "basic" | "expanded")
            && pressure <= 64
            && (pressure > 0) == (rows.len() == 5)
            && matches!((fs, rows.len()), ("NTFS", 4 | 5) | ("exFAT", 2)),
    )?;
    let generator = hash(&env["script_sha256"])?;
    extra(&dir, id, pressure)?;
    let manifest = record(&dir, "originals.manifest.json")?;
    require(manifest["fixture_id"] == *id && manifest["schema_version"] == 1)?;
    let mut originals = HashMap::new();
    let mut scenarios = HashSet::new();
    for f in list(&manifest["files"])? {
        let rel = relative(string(&f["relative_path"])?)?;
        let k = path(f)?;
        let scenario = string(&f["scenario"])?;
        scenarios.insert(scenario);
        require(
            matches!(
                scenario,
                "direct-file" | "direct-directory" | "recycle-bin" | "retained-control"
            ) && f["synthetic"] == true
                && key(&rel) == Some(k.clone())
                && originals.insert(k, f).is_none(),
        )?;
        let (_, n, h) = actual(&dir.path().join("originals").join(rel), stop)?;
        require(n == number(&f["size"])? && h == hash(&f["sha256"])?)?;
    }
    require(
        scenarios.contains("recycle-bin")
            && scenarios.contains("retained-control")
            && scenarios.iter().any(|s| s.starts_with("direct-")),
    )?;
    if fs == "NTFS" {
        recycle(&dir, &originals)?
    }
    let mut seen = HashSet::new();
    let mut plan = vec![];
    let mut total = 0;
    for (i, row) in rows.iter().enumerate() {
        let image = relative(string(&row["image"])?)?;
        let name = relative(string(&row["manifest"])?)?;
        require(
            row["stage"] == STAGES[i]
                && seen.insert(image.to_ascii_lowercase())
                && seen.insert(name.to_ascii_lowercase()),
        )?;
        let image = dir.path().join(image);
        let (_, size, sha) = actual(&image, stop)?;
        require(number(&row["bytes"])? == size && hash(&row["sha256"])? == sha)?;
        let o = Options {
            full: false,
            image,
            offset: number(&row["offset_sectors"])?,
            sector: number(&row["sector_size"])?
                .try_into()
                .map_err(|_| INVALID)?,
            limit: 100_000,
            png,
            log,
            office: false,
            jpeg: false,
            assemble_png: false,
            assemble_jpeg: false,
        };
        o.validate()?;
        let mut img = shihui_platform::Image::open(&o.image)?;
        let parts = shihui_core::inspect(
            &mut shihui_core::Reader::new(&mut img, stop)?,
            o.sector,
            Some(o.offset),
        )?;
        require(
            parts.len() == 1
                && parts[0].format
                    == if fs == "NTFS" {
                        shihui_core::Format::Ntfs
                    } else {
                        shihui_core::Format::Exfat
                    },
        )?;
        let m = record(&dir, &name)?;
        require(
            m["fixture_id"] == *id
                && m["schema_version"] == 1
                && m["stage"] == STAGES[i]
                && m["sector_size"] == o.sector
                && m["offset_sectors"] == o.offset,
        )?;
        let mut expected: HashMap<_, _> = originals
            .iter()
            .filter(|(_, f)| {
                i > 0
                    && (f["scenario"]
                        .as_str()
                        .is_some_and(|s| s.starts_with("direct-"))
                        || (i >= 3 && f["scenario"] == "recycle-bin"))
            })
            .collect();
        let files = list(&m["files"])?;
        require(files.len() as u64 == number(&row["deleted_target_count"])?)?;
        for f in files {
            let item = expected.remove(&path(f)?).ok_or(INVALID)?;
            require(
                item["size"] == f["size"]
                    && hash(&item["sha256"])? == hash(&f["sha256"])?
                    && item["scenario"] == f["scenario"],
            )?;
        }
        require(expected.is_empty())?;
        total += files.len();
        plan.push((o, sha, m));
    }
    let out = Output::prepare(output)?.create()?;
    save(&out, "validated-inputs.json", &result)?;
    let mut records = vec![];
    let (mut matches, mut correct) = (0, 0);
    let mut status = "passed";
    for (i, (o, sha, reference)) in plan.into_iter().enumerate() {
        let stage = Output::prepare(&out.path().join(STAGES[i]))?.create()?;
        save(&stage, "reference.manifest.json", &reference)?;
        let session = stage.path().join("session");
        let dest = stage.path().join("recovered");
        let scan = super::scan(&session, o, None, stop, |_| Ok(()))?;
        if Store::open(&session, false)?.config.sha256 != sha {
            return Err(Error::SourceChanged);
        }
        let recovered = super::recover(
            &session,
            &dest,
            &[],
            false,
            crate::export::Options::safe(1 << 30),
            stop,
        )?;
        if recovered["source_verification"] != "unchanged" {
            return Err(Error::SourceChanged);
        }
        let v = compare(&dest, &reference, stop)?;
        save(&stage, "verification.json", &v)?;
        matches += number(&v["exact_content_matches"])?;
        correct += number(&v["correct_paths"])?;
        let outcome = if i == 0 {
            "baseline"
        } else if v["all_targets_verified"] == true {
            "passed"
        } else {
            status = "incomplete";
            "incomplete"
        };
        let mut record = json!({"stage":STAGES[i],"status":outcome,"verification":format!("{}/verification.json",STAGES[i]),
            "recovery_status":recovered["status"],"candidate_count":scan["candidate_count"],"carving":null,"ntfs_log":null,
            "by_scenario":groups(&v["targets"],&originals,false)?,"by_size_bytes":groups(&v["targets"],&originals,true)?});
        for k in [
            "total_targets",
            "exact_content_matches",
            "correct_paths",
            "correct_filenames",
            "correct_directories",
        ] {
            record[k] = v[k].clone()
        }
        for k in [
            "exported_unverified_count",
            "partial_count",
            "failed_count",
            "skipped_count",
        ] {
            record["recovery_counts"][k] = recovered[k].clone()
        }
        records.push(record);
    }
    let summary = json!({"schema_version":1,"fixture_id":id,"status":status,"scan_options":{"deep_png":png,"deep_log":log},"profile":profile,
        "write_pressure_mib":pressure,"reference_kind":"fixture_original_copies","original_copies_verified":originals.len(),
        "unique_deleted_targets":rows.last().ok_or(INVALID)?["deleted_target_count"],"generator_sha256":generator,
        "backend":{"native":env!("CARGO_PKG_VERSION")},"planned_target_observations":total,"all_deleted_targets_verified":status=="passed",
        "stages":records,"exact_content_observations":matches,"correct_path_observations":correct});
    save(&out, "fixture-validation.json", &summary)?;
    Ok(summary)
}
