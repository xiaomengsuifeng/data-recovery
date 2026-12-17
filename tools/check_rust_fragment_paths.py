"""Replay a closed JPEG series as regression data. Never add it to blind scores."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess

from run_rust_pairs import invoke, TIMEOUT
from rust_baseline import check, digest, load, save


def inspect(folder, expected):
    report = folder / "export/recovery.json"
    check(digest(report) == load(folder / "run.json")["report_sha256"], report)
    rows = load(report)["results"]
    for row in rows:
        f = (report.parent / row["saved_path"]).resolve(strict=True)
        check(f.is_relative_to(report.parent) and digest(f) == row["sha256"]
              and f.stat().st_size == row["actual_size"], f)
        original, name = expected[row["sha256"]]
        check(row["status"] == "exported_unverified" and f.read_bytes() == original.read_bytes()
              and row["original_path"] in (None, name), f)
    return rows


def compare(engine, output, item):
    key, image, sha, reference, expected = item
    folder = output / key
    invoke(engine, image, folder, "combined", sha)
    old = inspect(reference, expected)
    new = inspect(folder, expected)
    before = load(reference / "scan/session.json")
    after = load(folder / "scan/session.json")
    check(all(before[k] == after[k] for k in ("candidate_count", "status", "warnings")), key)
    added = []
    for a, b in zip(old, new, strict=True):
        check(all(a.get(k) == b.get(k) for k in ("candidate_id", "sha256", "status", "actual_size",
                                                 "content_status", "recovery_method", "observed_path"))
              and a.get("carving") == b.get("carving"), key)
        if a["original_path"] != b["original_path"]:
            check(not a["original_path"] and b["original_path"] == b["observed_path"]
                  and b["path_evidence"] == "exfat_entry_ordered_free_runs"
                  and len(b["carving"]["extents"]) in (3, 4), b)
            added.append(b["original_path"])
        else:
            check(a["warnings"] == b["warnings"] and a["saved_path"] == b["saved_path"], key)
    return dict(key=key, rows=len(new), added=added, image=sha, report=digest(folder / "export/recovery.json"))


def cases(previous):
    for split in ("dev", "tune", "hold"):
        source = previous / split
        inv = load(source / "inventory.json")
        truth = source / "oracle/truth.json"
        check(digest(truth) == inv["answer_hash"], split)
        answers = load(truth)
        for record in inv["images"]:
            key = record["key"]
            expected = {t["sha256"]: (source / "oracle/originals" / t["name"][1:], t["original_path"])
                        for t in answers[key]["targets"]}
            yield (key, source / "media" / (key+".img"), record["sha256"],
                   previous / (split+"-final") / key / "combined", expected)
    for i, rec in enumerate(load(previous / "large/inputs.json")["records"]):
        source = previous / "large" / str(i)
        yield ("large-"+str(i), source / "input.img", rec["image"], source / "combined",
               {rec["sha256"]: (source / "reference.jpg", "/photo.jpg")})


def main(root, previous):
    output = root / "path-regression"
    output.mkdir()
    engine = root / "windows-x64/recovery.exe"
    binary = digest(engine)
    check(load(previous / "audit.json")["freeze"] == digest(previous / "freeze.json"), previous)
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda item: compare(engine, output, item), cases(previous)))
    check(len(results) == 1066 and results[-1]["added"] == ["/photo.jpg"], "lost ordered path")
    # Opening a copy of the old task must reproduce even its unknown path.
    old = previous / "large/15/combined"
    replay = output / "replay"
    shutil.copytree(old / "scan", replay / "scan")
    cmd = list(map(str, [engine, "recover", replay / "scan", "--destination", replay / "export"]))
    subprocess.run(cmd, check=True, capture_output=True, timeout=TIMEOUT)
    rows = load(replay / "export/recovery.json")["results"]
    check(rows == load(old / "export/recovery.json")["results"] and len(rows) == 1
          and rows[0]["original_path"] is None and digest(replay / "export" / rows[0]["saved_path"])
          == digest(old.parent / "reference.jpg") and digest(engine) == binary, "recipe changed")
    save(output / "results.json", dict(engine=binary, previous=digest(previous / "freeze.json"),
         script=digest(Path(__file__)), replay=cmd, cases=results))
    print(len(results), "images,", sum(r["rows"] for r in results), "outputs,",
          sum(len(r["added"]) for r in results), "paths added, legacy recipe unchanged")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("previous", type=Path)
    args = p.parse_args()
    main(args.root.resolve(), args.previous.resolve())
