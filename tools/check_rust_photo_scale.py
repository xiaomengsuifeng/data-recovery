"""Out-of-sample size and cut-position diagnostics, never pool with the JPEG holdout."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct

from PIL import Image
from run_rust_pairs import invoke, TIMEOUT
from rust_baseline import check, check_package, digest, load, save
from rust_fat_fixtures import entry, exfat, rotate
from rust_fragment_fixtures import noise

CLUSTER = 4096
# (first run in clusters, reverse, free gap, additional split)
CASES = [(0, False, True, False), (4, False, False, False), (12, True, True, False),
         (32, False, True, False), (32, True, False, False), (33, False, True, False),
         ("half", False, True, False), (12, False, True, True)]


def volume(out):
    seed = out / "seed.img"
    info = exfat(seed, 16)
    raw = seed.read_bytes()
    boot = bytearray(raw[:11*512])
    upcase = raw[(info["heap"]+2)*512:][:5836]
    check(rotate(upcase, 32) == 0xe619d30d, "upcase")
    # FAT 128..167 sectors, heap starts at sector 168. System entries use
    # cluster 2 (bitmap), 3..4 (upcase), 5 (root). Data starts at cluster 6.
    struct.pack_into("<QQIIIII", boot, 64, 0, 168+4096*8, 128, 40, 168, 4096, 5)
    boot[109] = 3
    hdr = boot + struct.pack("<I", rotate(boot, 32, (106, 107, 112)))*128
    image = bytearray(168*512 + 4096*CLUSTER)
    image[:len(hdr)*2] = hdr*2
    struct.pack_into("<6I", image, 128*512, 0xfffffff8, 0xffffffff, 0xffffffff, 4, 0xffffffff, 0xffffffff)
    image[168*512] = 15
    image[offset(3):offset(3)+len(upcase)] = upcase
    root = offset(5)
    image[root], image[root+32] = 129, 130
    struct.pack_into("<IQ", image, root+20, 2, 512)
    struct.pack_into("<I", image, root+36, rotate(upcase, 32))
    struct.pack_into("<IQ", image, root+52, 3, len(upcase))
    return image


def offset(c):
    return 168*512+(c-2)*CLUSTER


def build(folder, seed, i):
    cut, reverse, free, three = CASES[i]
    jpg = folder / "reference.jpg"
    w, h = 1920, 1080
    photo = Image.frombytes("RGB", (w, h), noise(f"scale/{i}", 3*w*h))
    photo.save(jpg, quality=84)
    data = jpg.read_bytes()
    with Image.open(jpg) as view:
        view.load()
        check(view.size == (w, h) and view.format == "JPEG", jpg)
    n = (len(data)+CLUSTER-1)//CLUSTER
    if cut == "half":
        cut = n//2
    check(0 <= cut < n < 800, jpg)
    image = bytearray(seed)
    pos = offset(5)+64
    gap = 47

    def allocate(name, c, count):
        nonlocal pos
        image[pos:pos+96] = entry(name, c, count*CLUSTER, deleted=False)
        pos += 96
        for j in range(c-2, c-2+count):
            image[offset(2)+j//8] |= 1 << (j%8)

    if not cut:
        runs = [(6, n)]
    else:
        runs = [(6+n-cut+gap, cut), (6, n-cut)] if reverse else [(6, cut), (6+cut+gap, n-cut)]
        if three:
            c, length = runs.pop()
            runs.extend([(c, 40), (c+40+gap, length-40)])
    for j, ((first, blocks), (second, _)) in enumerate(zip(sorted(runs), sorted(runs)[1:])):
        check(first+blocks+gap == second, runs)
        a = offset(first+blocks)
        image[a:offset(second)] = noise(f"scale-gap/{i}/{j}", gap*CLUSTER)
        if not free:
            allocate("work.bin", first+blocks, gap)
    end = max(c+k for c, k in runs)
    allocate("busy.bin", end, 4098-end)
    image[pos:pos+96] = entry("shot.jpg", runs[0][0], len(data), flags=1 if cut else 3)
    extents, cursor = [], 0
    for c, blocks in runs:
        part = data[cursor:cursor+blocks*CLUSTER]
        image[offset(c):offset(c)+len(part)] = part
        extents.append([offset(c), len(part)])
        cursor += len(part)
    check(b"".join(image[a:a+b] for a, b in extents) == data and len(image) == len(seed), runs)
    media = folder / "input.img"
    with media.open("xb") as f:
        f.write(image)
    return dict(sha256=digest(jpg), size=len(data), image=digest(media), extents=extents,
                cut=cut, reverse=reverse, free_gap=free if cut else None)


def main(out, engine):
    out.mkdir()
    seed = volume(out)
    records = []
    for i in range(len(CASES)):
        folder = out / str(i)
        folder.mkdir()
        records.append(build(folder, seed, i))
    info = dict(engine=digest(engine), old=check_package(), script=digest(Path(__file__)), timeout=TIMEOUT,
                pixels=[1920, 1080], cluster=CLUSTER, records=records)
    save(out / "inputs.json", info)

    def pair(i):
        case, folder = records[i], out / str(i)
        for arm in (("legacy", "combined") if i%2 else ("combined", "legacy")):
            invoke(engine, folder / "input.img", folder / arm, arm, case["image"])
        original = folder / "reference.jpg"
        check(digest(original) == case["sha256"], i)
        row = {}
        for arm in ("legacy", "combined"):
            report = folder / arm / "export/recovery.json"
            rows = load(report)["results"] if report.is_file() else []
            exact = 0
            for r in rows:
                if r.get("saved_path"):
                    path = (report.parent / r["saved_path"]).resolve(strict=True)
                    check(path.is_relative_to(report.parent) and digest(path) == r["sha256"], path)
                    if r["status"] == "exported_unverified" and path.read_bytes() == original.read_bytes():
                        exact += 1
            row[arm] = dict(outputs=len(rows), exact=bool(exact), copies=exact)
        save(folder / "result.json", row)
        print(i, row, flush=True)
        return row

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(pair, range(len(records))))
    check(digest(engine) == info["engine"], "engine changed")
    save(out / "results.json", dict(config=digest(out / "inputs.json"), results=results))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--engine", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    main(args.output.resolve(), args.engine.resolve(strict=True))
