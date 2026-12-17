"""Exhaust every two-piece cluster cut on two new originals, separately from blind scoring."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile

from PIL import Image
from check_rust_photo_scale import CLUSTER, offset, volume
from run_rust_pairs import invoke
from rust_baseline import check, digest, load, save
from rust_fat_fixtures import entry
from rust_fragment_series import noise


def media(seed, raw, clusters, cut, reverse, filler):
    gap = len(filler)//CLUSTER
    head, tail = ((6+clusters-cut+gap, 6) if reverse else (6, 6+cut+gap))
    start = 6+(clusters-cut if reverse else cut)
    stop = 6+clusters+gap
    buf = bytearray(seed)
    at = offset(5)+64
    for record in (entry("cut.jpg", head, len(raw), flags=1),
                   entry("busy.bin", stop, (4098-stop)*CLUSTER, deleted=False)):
        buf[at:at+len(record)] = record
        at += len(record)
    for j in range(stop-2, 4096):
        buf[offset(2)+j//8] |= 1 << (j%8)
    buf[offset(start):offset(start+gap)] = filler
    left = cut*CLUSTER
    extents = [[offset(head), left], [offset(tail), len(raw)-left]]
    buf[offset(head):offset(head)+left] = raw[:left]
    buf[offset(tail):offset(tail)+len(raw)-left] = raw[left:]
    check(len(buf) == len(seed) and b"".join(buf[a:a+n] for a, n in extents) == raw, extents)
    return buf, extents


def sweep(root, temp, workers):
    exe = root / "windows-x64/recovery.exe"
    seal = load(root / "freeze.json")
    check(digest(exe) == seal["engine"] and 1 <= workers <= 8, "candidate or worker count")
    folder = root / "cuts"
    folder.mkdir()
    seed = bytes(volume(folder))
    originals, tasks, files = {}, [], {}
    for kind, progressive in [("baseline", False), ("progressive", True)]:
        name = folder / (kind+".jpg")
        dims = (1536, 1024)
        im = Image.frombytes("RGB", dims, noise("all-cuts/"+kind, 3*dims[0]*dims[1]))
        im.save(name, quality=86, progressive=progressive, restart_marker_blocks=23)
        with Image.open(name) as ref:
            ref.load()
            check(ref.size == dims and bool(ref.info.get("progressive")) == progressive, name)
        raw = name.read_bytes()
        check(1 << 20 < len(raw) < 8 << 20 and b"\xff\xdd" in raw, name)
        n = (len(raw)+CLUSTER-1)//CLUSTER
        originals[kind] = dict(sha256=digest(name), size=len(raw), clusters=n)
        files[kind] = raw
        tasks.extend((kind, cut, reverse) for cut in range(1, n) for reverse in (False, True))
    save(folder / "inputs.json", dict(originals=originals, script=digest(Path(__file__)), engine=digest(exe),
         freeze=digest(root / "freeze.json"), cluster=CLUSTER, cases=len(tasks), workers=workers,
         scope="supplemental current engine, both orders, free binary gap, every internal cluster boundary"))

    def one(task):
        kind, cut, reverse = task
        raw = files[kind]
        fill = noise(f"cut-fill/{kind}/{cut}", 9*CLUSTER)
        image, parts = media(seed, raw, originals[kind]["clusters"], cut, reverse, fill)
        with tempfile.TemporaryDirectory(dir=temp, prefix="sweep-") as scratch:
            space = Path(scratch)
            path = space / "input.img"
            with path.open("xb") as f:
                f.write(image)
            sha = digest(path)
            arm = space / "combined"
            result = dict(kind=kind, cut=cut, reverse=reverse, image=sha, extents=parts, exact=False)
            try:
                invoke(exe, path, arm, "combined", sha)
            except (subprocess.TimeoutExpired, RuntimeError) as err:
                check(digest(path) == sha, path)
                result["failure"] = str(err)
                return result
            result["seconds"] = load(arm / "run.json")["seconds"]
            result["warnings"] = load(arm / "scan/session.json")["warnings"]
            rows = load(arm / "export/recovery.json")["results"]
            result["outputs"] = []
            for row in rows:
                check(row["status"] in ("exported_unverified", "partial", "failed", "skipped"), row)
                hit = False
                if row.get("saved_path"):
                    file = (arm / "export" / row["saved_path"]).resolve(strict=True)
                    check(file.is_relative_to(arm / "export") and digest(file) == row["sha256"]
                          and file.stat().st_size == row["actual_size"], file)
                    hit = row["status"] == "exported_unverified" and file.read_bytes() == raw
                    if hit and row.get("carving"):
                        check(row["carving"]["extents"] == parts, row)
                result["outputs"].append(dict(exact=hit, sha256=row.get("sha256"), status=row["status"],
                    validation=(row.get("carving") or {}).get("validation")))
                result["exact"] |= hit
            return result

    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(one, tasks):
            results.append(row)
            if len(results) % 100 == 0:
                print(len(results), "/", len(tasks), flush=True)
    check(digest(exe) == seal["engine"] and len(results) == len(tasks), "incomplete sweep")
    save(folder / "results.json", dict(inputs=digest(folder / "inputs.json"), results=results))
    print(sum(row["exact"] for row in results), "of", len(results), "exact")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--temp", type=Path, required=True)
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()
    sweep(args.root.resolve(), args.temp.resolve(strict=True), args.workers)
