"""Predeclared R10 large JPEG diagnostics. Never pool these with the main experiment."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import time

from PIL import Image
from check_rust_photo_scale import CLUSTER, offset, volume
from freeze_rust_pairs import sources
from run_rust_pairs import invoke, TIMEOUT
from rust_baseline import check, check_package, digest, load, save
from rust_fat_fixtures import entry
from rust_fragment_series import noise

# Progressive, logical cuts (cluster indices or fractions), physical order,
# gap type, width, height, restart interval. Use one new original per case.
CASES = [
    (False, (), (0,), "none", 1600, 1024, 0),
    (True, (), (0,), "none", 1920, 1080, 13),
    (False, (1,), (0, 1), "allocated", 1600, 1024, 0),
    (False, (33,), (1, 0), "binary", 1920, 1080, 0),
    (False, (.5,), (0, 1), "binary", 1920, 1080, 0),
    (False, (-1,), (1, 0), "zero", 1600, 1024, 0),
    (True, (33,), (0, 1), "binary", 1920, 1080, 0),
    (True, (.37,), (1, 0), "allocated", 1920, 1080, 31),
    (True, (-1,), (0, 1), "binary", 1920, 1080, 0),
    (True, (.87,), (0, 1), "zero", 3200, 2304, 29),
    (False, (36, .71), (2, 0, 1), "binary", 1600, 1024, 0),
    (True, (.23, .64), (1, 2, 0), "allocated", 1920, 1080, 37),
    (True, (.16, .82), (0, 1, 2), "binary", 3200, 2304, 0),
    (False, (.19, .45, .87), (2, 0, 3, 1), "zero", 1600, 1024, 0),
    (True, (.17, .39, .91), (3, 1, 0, 2), "binary", 1920, 1080, 19),
    (True, (.08, .41, .76), (0, 1, 2, 3), "allocated", 3840, 2500, 0),
    (True, (.12,), (1, 0), "zero", 3840, 2500, 19),
    (False, (.08,), (1, 0), "binary", 3600, 2400, 0),
    (True, (.09, .19), (2, 0, 1), "allocated", 3840, 2500, 31),
    (False, (.07, .16, .25), (3, 0, 1, 2), "zero", 3840, 2500, 0),
]
ARMS = ("legacy", "previous", "combined")


def build(folder, seed, i):
    progressive, cuts, order, gap, width, height, restart = CASES[i]
    file = folder / "reference.jpg"
    photo = Image.frombytes("RGB", (width, height), noise(f"large/{i}", width * height * 3))
    photo.save(file, quality=84, progressive=progressive, restart_marker_blocks=restart)
    with Image.open(file) as view:
        view.load()
        check(view.format == "JPEG" and view.size == (width, height)
              and bool(view.info.get("progressive")) == progressive, file)
    raw = file.read_bytes()
    n = (len(raw)+CLUSTER-1)//CLUSTER
    breaks = [int(n*x) if isinstance(x, float) else x % n for x in cuts]
    bounds = [0, *breaks, n]
    check(bounds == sorted(set(bounds)) and 1 << 20 < len(raw) <= 8 << 20, bounds)
    check(sorted(order) == list(range(len(bounds)-1)), order)
    image = bytearray(seed)
    pos, cursor = offset(5)+64, 6

    def busy(first, count):
        nonlocal pos
        item = entry(f"B{first}.bin", first, count*CLUSTER, deleted=False)
        image[pos:pos+len(item)] = item
        pos += len(item)
        for j in range(first-2, first-2+count):
            image[offset(2)+j//8] |= 1 << (j%8)

    extents = [None]*len(order)
    for k, j in enumerate(order):
        if k:
            gap_len = 19 + noise(f"large-gap/{i}/{k}", 1)[0] % 47
            if gap == "allocated":
                busy(cursor, gap_len)
            if gap != "zero":
                image[offset(cursor):offset(cursor+gap_len)] = noise(f"filler/{i}/{k}", gap_len*CLUSTER)
            cursor += gap_len
        part = raw[CLUSTER*bounds[j]:CLUSTER*bounds[j+1]]
        at = offset(cursor)
        image[at:at+len(part)] = part
        extents[j] = [at, len(part)]
        cursor += bounds[j+1]-bounds[j]
    check(cursor < 4098 and len(image) == len(seed), order)
    if i < 16:
        busy(cursor, 4098-cursor)
    else:
        check(extents[-1][1] > 4 << 20 and extents[-1][0] < extents[0][0], extents)
    first = (extents[0][0]-offset(2))//CLUSTER+2
    item = entry("photo.jpg", first, len(raw), flags=1 if cuts else 3)
    image[pos:pos+len(item)] = item
    check(pos+len(item) <= offset(6) and b"".join(image[a:a+b] for a, b in extents) == raw, order)
    disk = folder / "input.img"
    with disk.open("xb") as f:
        f.write(image)
    return dict(sha256=digest(file), image=digest(disk), size=len(raw), progressive=progressive,
                pixels=[width, height], cuts=breaks, gap=gap, order=order, extents=extents, restart=restart)


def compare(engine, folder, arm, case):
    disk, original = folder / "input.img", folder / "reference.jpg"
    out = folder / arm
    start = time.monotonic()
    try:
        invoke(engine, disk, out, arm, case["image"])
    except (subprocess.TimeoutExpired, RuntimeError) as err:
        check(digest(disk) == case["image"], disk)
        return dict(exact=False, correct_path=False, failure=type(err).__name__,
                    seconds=time.monotonic()-start)
    meta = load(out / "run.json")
    report = out / "export/recovery.json"
    rows = load(report)["results"] if report.exists() else []
    check(digest(original) == case["sha256"] and meta["seconds"] <= TIMEOUT, folder)
    details = []
    for r in rows:
        check(r["status"] in ("failed", "partial", "skipped", "exported_unverified"), r)
        exact = False
        evidence = r.get("carving") or {}
        if r.get("saved_path"):
            path = (report.parent / r["saved_path"]).resolve(strict=True)
            check(path.is_relative_to(report.parent) and digest(path) == r["sha256"]
                  and path.stat().st_size == r["actual_size"], path)
            exact = (r["status"] == "exported_unverified" and r["sha256"] == case["sha256"]
                     and path.read_bytes() == original.read_bytes())
            if exact and evidence and arm == "combined":
                check(evidence["extents"] == case["extents"], path)
        details.append(dict(status=r["status"], exact=exact, sha256=r.get("sha256"),
                            correct_path=exact and r.get("original_path") == "/photo.jpg",
                            validation=evidence.get("validation"), extents=evidence.get("extents")))
    return dict(exact=any(r["exact"] for r in details), correct_path=any(r["correct_path"] for r in details),
                outputs=details, seconds=meta["seconds"])


def main(root, previous):
    started = time.time_ns()
    seal = load(root / "freeze.json")
    engine = root / "windows-x64/recovery.exe"
    check(seal["sources"] == sources() and started > seal["frozen_ns"] and seal["engine"] == digest(engine)
          and seal["previous"] == digest(previous) and seal["legacy"] == check_package(), "scale protocol")
    out = root / "large"
    out.mkdir()
    seed = volume(out)
    records = []
    for i in range(len(CASES)):
        folder = out / str(i)
        folder.mkdir()
        records.append(build(folder, seed, i))
    check(len({c["sha256"] for c in records}) == len(CASES), "duplicate originals")
    save(out / "inputs.json", dict(freeze=digest(root / "freeze.json"), started_ns=started, records=records,
                                   arms=ARMS, workers=4, timeout=TIMEOUT, cluster=CLUSTER))

    def trial(i):
        folder, row = out / str(i), {}
        n = i % len(ARMS)
        for arm in ARMS[n:] + ARMS[:n]:
            row[arm] = compare(previous if arm == "previous" else engine, folder, arm, records[i])
        save(folder / "result.json", row)
        print(i, {a: v.get("failure", v["exact"]) for a, v in row.items()}, flush=True)
        return row

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(trial, range(len(records))))
    check(seal["engine"] == digest(engine) and seal["previous"] == digest(previous)
          and seal["legacy"] == check_package() and seal["sources"] == sources(), "changed scale inputs")
    save(out / "results.json", dict(inputs=digest(out / "inputs.json"), results=results))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--previous", type=Path, required=True)
    args = p.parse_args()
    main(args.root.resolve(), args.previous.resolve(strict=True))
