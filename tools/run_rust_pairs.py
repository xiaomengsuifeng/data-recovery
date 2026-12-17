"""Run pinned engines in separate processes. The runner never reads the oracle."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import platform
import subprocess
import time

from rust_baseline import ROOT, PACKAGE, check, check_package, digest, load, save

ARMS = ("legacy", "metadata", "content", "combined")
SERIES_ARMS = (*ARMS, "previous")
# The last frozen R10 build, before the fragment review.
PREVIOUS_SHA = "02232b62d0e1106310a08855a0ff428bf677f8456a6d2827c560089590e3a5ff"
OLD = Path(__file__).with_name("rust_legacy_pair.py").resolve()
TIMEOUT = 120


def commands(engine, image, folder, arm, offset=0, mode="jpeg"):
    scan, dest = folder / "scan", folder / "export"
    if arm == "legacy":
        return [[PACKAGE / "runtime/python.exe", "-B", "-X", "utf8", OLD, image, folder, offset, mode]]
    if arm == "content":
        check(mode == "jpeg", "the content control only measures JPEG")
        return [[engine.with_name("r7_search.exe"), image, offset, "jpeg", 3, dest]]
    flags = ["--deep-jpeg", "--reassemble-jpeg"] if arm in ("combined", "previous") and mode == "jpeg" else []
    if mode == "ntfs-log":
        flags = ["--deep-log", "--deep-png"]
    return [[engine, "scan", image, "--output", scan, "--offset", offset, *flags],
            [engine, "recover", scan, "--destination", dest]]


def invoke(engine, image, folder, arm, expected, offset=0, mode="jpeg"):
    check(image.is_file() and digest(image) == expected, "source changed")
    folder.mkdir(parents=True)
    steps = []
    start = time.monotonic()
    for cmd in commands(engine, image, folder, arm, offset, mode):
        cmd = list(map(str, cmd))
        p = subprocess.run(cmd, cwd=PACKAGE if arm == "legacy" else ROOT,
                           capture_output=True, timeout=max(0.1, TIMEOUT-(time.monotonic()-start)))
        steps.append(dict(argv=cmd, code=p.returncode, stdout=p.stdout.decode("utf-8", "replace"),
                          stderr=p.stderr.decode("utf-8", "replace")))
        if p.returncode not in (0, 1) or arm == "legacy" and p.returncode != 0:
            save(folder / "failed.json", steps)
            raise RuntimeError((folder, steps[-1]["stderr"][-400:], steps[-1]["stdout"][:300]))
    seconds = time.monotonic()-start
    check(digest(image) == expected, "source changed after scan or export")
    report = folder / "export/recovery.json"
    if report.exists():
        data = load(report)
        check(data["status"] == "completed" and data["source_verification"] == "unchanged", report)
        if arm == "content":
            check(data.get("diagnostic") == "jpeg_content_only", report)
        count = len(data["results"])
    else:
        count = 0
        check(arm == "legacy" and json.loads(steps[0]["stdout"])["count"] == 0, folder)
    save(folder / "run.json", dict(steps=steps, input_sha256=expected, seconds=seconds, count=count,
                                  report_sha256=digest(report) if report.exists() else None))


def run(engine, dataset, output, arms, workers, previous=None):
    manifest = dataset / "inventory.json"
    inventory = load(manifest)
    helper = engine.with_name("r7_search.exe")
    content_hash = digest(helper) if "content" in arms else None
    if "previous" in arms:
        check(previous and digest(previous) == PREVIOUS_SHA, "wrong reference binary")
    if inventory.get("started_ns") and inventory["split"] == "hold":
        from freeze_rust_pairs import sources
        seal = load(dataset.parent / "freeze.json")
        check(seal["sources"] == sources() and digest(engine) == seal["engine"]
              and content_hash == seal["content_helper"]
              and seal["arms"] == list(arms) and workers == seal["workers"]
              and seal["frozen_ns"] < inventory["started_ns"], "holdout protocol")
    check(1 <= workers <= 8 and len(arms) == len(set(arms)), "workers / arms")
    output.mkdir(parents=True)
    config = dict(engine=digest(engine), content_helper=content_hash,
                  legacy=check_package(), driver=digest(Path(__file__)),
                  legacy_helper=digest(OLD), inventory=digest(manifest), timeout_s=TIMEOUT, workers=workers,
                  arms=arms, os=platform.platform(), cpu=platform.processor(), start_ns=time.time_ns())
    if "previous" in arms:
        config["previous"] = digest(previous)
    save(output / "config.json", config)

    def trial(case):
        key = case["key"]
        image = (dataset / "media" / (key + ".img")).resolve(strict=True)
        check(image.parent == dataset / "media" and image.stat().st_size == case["bytes"], image)
        # Rotate first arm deterministically. Timing is descriptive with concurrent jobs.
        n = int(key[:4], 16) % len(arms)
        for arm in arms[n:] + arms[:n]:
            invoke(previous if arm == "previous" else engine, image, output / key / arm, arm, case["sha256"])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, _ in enumerate(pool.map(trial, inventory["images"]), 1):
            if i % 30 == 0:
                print(i, "images", flush=True)
    check(config["engine"] == digest(engine) and config["inventory"] == digest(manifest), "inputs changed")
    if "content" in arms:
        check(digest(helper) == content_hash, "content control changed")
    if "previous" in arms:
        check(digest(previous) == config["previous"], "previous binary changed")
    save(output / "finished.json", dict(ended_ns=time.time_ns(), cases=len(inventory["images"]),
                                       config=digest(output / "config.json")))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dataset", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--arms", choices=SERIES_ARMS, nargs="+", default=list(ARMS))
    p.add_argument("--previous", type=Path)
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()
    run(args.engine.resolve(strict=True), args.dataset.resolve(), args.output.resolve(), args.arms, args.workers,
        args.previous.resolve(strict=True) if args.previous else None)
