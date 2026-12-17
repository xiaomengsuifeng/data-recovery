"""Cross-check the frozen JPEG trial without invoking the product or the scorer."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from PIL import Image
from freeze_rust_pairs import sources
from rust_baseline import check, check_package, digest, load, save


def audit(d):
    seal = load(d / "freeze.json")
    check(seal["sources"] == sources() and seal["legacy"] == check_package(), "inputs changed")
    series = "previous" in seal
    generator = seal.get("generator", "rust_fragment_fixtures.py")
    for key, path in (("engine", "windows-x64/recovery.exe"), ("desktop", "windows-x64/shihui.exe"),
                      ("content_helper", "windows-x64/r7_search.exe"),
                      ("encoder", "lab/r10_jpeg.exe")):
        check(digest(d / path) == seal[key], key)
    hashes = set()
    counts, changes, exceptions = {}, [], []
    losses, partial = [], {}
    for split, sessions in seal["sessions"].items():
        data, run, results = d / split, d / (split + "-final"), d / (split + "-results")
        finish = load(run / "finished.json")
        cfg = load(run / "config.json")
        inv = load(data / "inventory.json")
        scores = load(results / "scores.json")
        check(finish["config"] == digest(run / "config.json") == scores["configs"]["combined"]
              and cfg["engine"] == seal["engine"] and cfg["legacy"] == seal["legacy"]
              and cfg["content_helper"] == seal["content_helper"]
              and cfg["inventory"] == digest(data / "inventory.json") == scores["inputs"]
              and cfg["driver"] == seal["sources"]["tools/run_rust_pairs.py"]
              and cfg["legacy_helper"] == seal["sources"]["tools/rust_legacy_pair.py"]
              and inv["seed"] == seal["seed"] and inv["encoders"]["encoder"] == seal["encoder"]
              and inv["generator"] == seal["sources"]["tools/" + generator]
              and scores["scorer"] == seal["sources"]["tools/score_rust_pairs.py"]
              and inv["answer_hash"] == digest(data / "oracle/truth.json"), split)
        if split == "hold":
            if series:
                check(seal["frozen_ns"] < inv["started_ns"] <= cfg["start_ns"], "holdout generation")
            check(seal["frozen_ns"] < (data / "inventory.json").stat().st_mtime_ns
                  <= cfg["start_ns"] <= finish["ended_ns"], "holdout sequence")
            check(all(cfg[k] == seal[k] for k in ("workers", "arms", "timeout_s", "os", "cpu"))
                  and set(scores["configs"].values()) == {finish["config"]}, "holdout protocol")
        else:
            before = seal["controls"][split]
            check(finish["ended_ns"] < seal["frozen_ns"] and before["config"] == finish["config"]
                  and before["results"] == digest(results / "scores.json")
                  and before["manifest"] == cfg["inventory"], split)
        runs = {arm: run for arm in cfg["arms"]}
        if series:
            if split == "dev":
                ref = d / "dev-reference"
                runs.update(legacy=ref, previous=ref)
                check(load(ref / "finished.json")["config"] == seal["controls"][split]["reference"]
                      and load(ref / "finished.json")["ended_ns"] < seal["frozen_ns"], "reference timing")
            check(set(runs) == set(seal["arms"]) == set(scores["configs"]), "missing arm")
            for arm, where in runs.items():
                source = load(where / "config.json")
                check(source["inventory"] == cfg["inventory"] and source["legacy"] == seal["legacy"]
                      and arm in source["arms"] and source["driver"] == cfg["driver"]
                      and source["legacy_helper"] == cfg["legacy_helper"]
                      and digest(where / "config.json") == scores["configs"][arm]
                      and (arm != "previous" or source["previous"] == seal["previous"]), arm)
        truth = load(data / "oracle/truth.json")
        index = {(r["key"], r["id"]): r for r in load(results / "targets.json")}
        check(len(index) == 2*len(truth) == 2*finish["cases"] == 2*len(sessions)*len(seal["layouts"]), split)
        check({(c["session"], c["scenario"]) for c in truth.values()}
              == {(s, k) for s in sessions for k in seal["layouts"]}, "layout coverage")
        unique = {}
        hits = Counter()
        named_hits = Counter()
        partial[split] = {}
        for item in inv["images"]:
            key = item["key"]
            disk = data / "media" / (key + ".img")
            check(digest(disk) == item["sha256"], key)
            case = truth[key]
            scenario = case["scenario"]
            check(case["session"] in sessions and scenario in seal["layouts"], key)
            originals = {}
            for t in case["targets"]:
                name = data / "oracle/originals" / t["name"][1:]
                if t["id"] not in unique:
                    check(digest(name) == t["sha256"] and t["sha256"] not in hashes, name)
                    hashes.add(t["sha256"])
                    unique[t["id"]] = t["sha256"]
                    with Image.open(name) as im:
                        im.load()
                        check(im.format == "JPEG" and bool(im.info.get("progressive")) == t["progressive"], name)
                check(unique[t["id"]] == t["sha256"] and t["id"]//2 == case["session"], name)
                originals[t["id"]] = name.read_bytes()
            # Dev can reuse the pre-change reference arms. Only hold is the
            # locked comparison. Validate every arm run with the final binary.
            for arm, where in runs.items():
                export = where / key / arm / "export"
                meta = load(export.parent / "run.json")
                report = export / "recovery.json"
                check(meta["input_sha256"] == item["sha256"] and meta["seconds"] <= cfg["timeout_s"], key)
                if meta["report_sha256"]:
                    check(digest(report) == meta["report_sha256"], report)
                    doc = load(report)
                    check(doc["status"] == "completed" and doc["source_verification"] == "unchanged", report)
                    if arm == "content":
                        check(doc.get("diagnostic") == "jpeg_content_only" and
                              Path(meta["steps"][0]["argv"][0]).name == "r7_search.exe", key)
                    rows = doc["results"]
                else:
                    check(arm == "legacy" and not report.exists(), report)
                    rows = []
                check(len(rows) == meta["count"], report)
                paths = set()
                seen, named = set(), set()
                for row in rows:
                    check(row["status"] in ("exported_unverified", "partial", "failed", "skipped"), row)
                    if not row.get("saved_path"):
                        check(row["status"] in ("failed", "skipped"), row)
                        continue
                    file = (export / row["saved_path"]).resolve(strict=True)
                    check(file.is_relative_to(export) and file not in paths and digest(file) == row["sha256"], file)
                    paths.add(file)
                    buf = file.read_bytes()
                    check(len(buf) == row["actual_size"], file)
                    if row["status"] == "partial":
                        record = partial[split].setdefault(arm, dict(files=0, bytes=0, matching=0, unassigned=0))
                        record["files"] += 1
                        record["bytes"] += len(buf)
                        target = next((t for t in case["targets"]
                                       if row.get("original_path") == t["original_path"]), None)
                        if target:
                            record["matching"] += sum(a == b for a, b in zip(buf, originals[target["id"]]))
                        else:
                            record["unassigned"] += len(buf)
                    match = next((i for i, b in originals.items() if buf == b), None)
                    if match is None or row["status"] != "exported_unverified":
                        if arm == "combined":
                            damage = next((t for t in case["targets"] if t["extents"] ==
                                           (row.get("carving") or {}).get("extents")), None)
                            check(damage and damage["damage"] and row["status"] == "exported_unverified"
                                  and row["content_status"] == "unverified", row)
                            with disk.open("rb") as f:
                                actual = bytearray()
                                for off, size in damage["extents"]:
                                    f.seek(off)
                                    actual.extend(f.read(size))
                            check(actual == buf, file)
                            exceptions.append(dict(key=key, id=damage["id"], status=row["status"],
                                                   sha256=row["sha256"], damage=damage["damage"]))
                        continue
                    t = next(t for t in case["targets"] if t["id"] == match)
                    check(len(buf) == t["size"] == row["actual_size"] and t["sha256"] == row["sha256"], file)
                    if arm == "combined" and row.get("carving"):
                        check(t["extents"] == row["carving"]["extents"], file)
                    seen.add(match)
                    if row["original_path"] == t["original_path"]:
                        named.add(match)
                files = {p.resolve() for p in (export / "files").rglob("*") if p.is_file()}
                check(files == paths, export)
                for i in originals:
                    r = index[key, i]
                    check((i in seen) == (arm in r["exact"]) and (i in named) == (arm in r["correct_path"])
                          and r["sha256"] == unique[i] and r["scenario"] == scenario, (key, i, arm))
                    if i in seen:
                        hits[scenario, arm] += 1
                    if i in named:
                        named_hits[scenario, arm] += 1
                    if arm == "combined" and r["delta"]:
                        changes.append(dict(split=split, scenario=scenario, id=i, key=key, delta=r["delta"],
                                            sha256=unique[i], correct_path=i in named))
            for i in originals:
                r = index[key, i]
                check(r["delta"] == int("combined" in r["exact"]) - int("legacy" in r["exact"]), r)
                for field in ("exact", "correct_path"):
                    for arm in ("legacy", "previous"):
                        if arm in r[field] and "combined" not in r[field]:
                            losses.append(dict(split=split, key=key, scenario=scenario, id=i,
                                               reference=arm, metric=field))
        check(len(unique) == len(sessions)*2, split)
        for scenario in seal["layouts"]:
            for arm in runs:
                check(hits[scenario, arm] == scores["sets"][scenario]["arms"][arm].get("exact", 0),
                      (scenario, arm))
                check(named_hits[scenario, arm] == scores["sets"][scenario]["arms"][arm]["correct_paths"],
                      (scenario, arm, "paths"))
        counts[split] = dict(unique=len(unique), cases=len(truth), arms_checked=list(runs))
    check(len(hashes) == 300, "shared originals")
    return dict(freeze=digest(d / "freeze.json"), auditor=digest(Path(__file__)), unique=len(hashes),
                sets=counts, paired_changes=changes, nonexact_combined=exceptions,
                target_losses=losses, partial_bytes=partial)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    d = p.parse_args().root.resolve()
    result = audit(d)
    save(d / "audit.json", result)
    print(result["sets"], "changed", len(result["paired_changes"]), "nonexact", len(result["nonexact_combined"]),
          "losses", len(result["target_losses"]))
