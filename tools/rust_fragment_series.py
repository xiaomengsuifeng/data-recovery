"""Independent R10 JPEG series. The scanner receives anonymous media only."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import random
import struct
import subprocess
import time

from PIL import Image, features, __version__
from rust_baseline import check, digest, load, save
from rust_fat_fixtures import entry, exfat
from rust_fragment_fixtures import encode_bitmaps, ENCODERS

SEED = "exfat-fragments-round6-20261216-e31b94"
SPLITS = {"dev": range(1050, 1140), "tune": range(1140, 1170), "hold": range(1170, 1200)}
SCENARIOS = ("continuous", "chain", "missing", "overwrite", "three", "four", "interleaved")


def noise(key, size):
    return hashlib.shake_256(f"{SEED}/{key}".encode()).digest(size)


def originals(dest, sessions, encoder):
    dest.mkdir()
    for s in sessions:
        for i in (2*s, 2*s+1):
            shape = (143 + (i*13 % 29), 115 + (i*17 % 31))
            if s in SPLITS["hold"]:
                shape = (shape[0]+12, shape[1]+6)
            raw = noise(f"pixels/{i}", shape[0]*shape[1]*3)
            image = Image.frombytes("RGB", shape, raw)
            path = dest / f"{i:04}.jpg"
            if s % 3 == 0:
                # One per pair, alternating independently of physical direction.
                restart = (s // 6 + i) % 2
                image.save(path, quality=79+i%10, progressive=True, subsampling=i%3,
                           restart_marker_blocks=17 if restart else 0)
                data = path.read_bytes()
                check((b"\xff\xdd" in data) == (b"\xff\xd0" in data) == bool(restart), path)
            elif s % 3 == 1:
                image.save(path.with_suffix(".bmp"))
            else:
                with path.open("xb") as f:
                    subprocess.run([encoder, *map(str, shape)], input=raw, stdout=f, check=True, timeout=15)
    encode_bitmaps(dest)
    return dict(pillow=__version__, libjpeg=features.version("jpg"), encoder=digest(encoder))


def layout(template, info, keys, s, scenario, path):
    unit = 512
    image = bytearray(template)
    base = (info["heap"]-2)*unit
    cursor = info["first"]
    pos = base + unit*info["root"] + 64
    image[pos:] = bytes(len(image)-pos)

    def record(*args, **kwargs):
        nonlocal pos
        b = entry(*args, **kwargs)
        image[pos:pos+len(b)] = b
        pos += len(b)

    def occupy(c, count):
        record(f"busy{c}.bin", c, unit*count, deleted=False)
        for j in range(c-2, c+count-2):
            image[base+2*unit+j//8] |= 1 << (j % 8)

    count = {"continuous": 1, "three": 3, "four": 4}.get(scenario, 2)
    interleave = scenario == "interleaved"
    targets, parts = [], {}
    for k in range(2):
        i = 2*s+k
        file = keys / f"{i:04}.jpg"
        raw = file.read_bytes()
        n = (len(raw)+unit-1)//unit
        rng = random.Random(noise(f"placement/{i}/{count}", 16))
        cuts = sorted(rng.sample(range(2, n-1), count-1))
        if count == 2 and (s//3)%5 == 0:
            cuts = [1 if k == 0 else n-1]
        boundaries = [0, *cuts, n]
        for j in range(count):
            parts[k, j] = raw[unit*boundaries[j]:unit*boundaries[j+1]]
        name = "F"+file.name
        with Image.open(file) as im:
            im.load()
            check(im.format == "JPEG" and bool(im.info.get("progressive")) == (s%3 == 0), file)
            shape = list(im.size)
        targets.append(dict(id=i, name=name, original_path="/"+name, size=len(raw), sha256=digest(file),
                            encoder=ENCODERS[s%3], progressive=s%3 == 0, shape=shape, cuts=cuts,
                            extents=[None]*count, damage=None, gap_clusters=0, reverse=False,
                            filler="jpeg" if interleave else ("binary", "zero", "text")[(s//3+k)%3]))
    if interleave:
        order = [(0, 0), (1, 0), (0, 1), (1, 1)]
    else:
        order = []
        for k in range(2):
            indices = list(range(count))
            if count == 2 and (s//3+k)%2:
                indices.reverse()
            elif count > 2:
                random.Random(noise(f"order/{s}/{k}/{count}", 16)).shuffle(indices)
            order.extend((k, j) for j in indices)
    for p, (k, j) in enumerate(order):
        t = targets[k]
        b = parts[k, j]
        a = base + cursor*unit
        image[a:a+len(b)] = b
        t["extents"][j] = [a, len(b)]
        cursor += (len(b)+unit-1)//unit
        if interleave or p == len(order)-1:
            continue
        if order[p+1][0] != k:
            occupy(cursor, 2)
            cursor += 2
            continue
        gap = 3 + noise(f"gap/{s}/{k}/{j}", 1)[0] % 21
        t["gap_clusters"] += gap
        length = gap*unit
        a = base+cursor*unit
        if t["filler"] == "binary":
            image[a:a+length] = noise(f"bytes/{s}/{k}/{j}", length)
        elif t["filler"] == "text":
            image[a:a+length] = (b"report 2026-11: sample *.csv \r\n"*length)[:length]
        if (s//3+2*k+p)%4 == 0:
            occupy(cursor, gap)
        cursor += gap
    if (s // 3) % 3:
        occupy(cursor, 8194-cursor)
    else:
        # Leave the remaining volume searchable, with unrelated binary islands.
        for j in range(40):
            at = base + (cursor + 8 + 3*j)*unit
            image[at:at+unit] = noise(f"residue/{s}/{j}", unit)
    for t in targets:
        extents = t["extents"]
        t["reverse"] = extents[-1][0] < extents[0][0]
        chain = [(a-base)//unit+j for a, length in extents for j in range((length+unit-1)//unit)]
        record(t["name"], chain[0], t["size"], flags=3 if count == 1 else 1)
        if scenario == "chain":
            for c, link in zip(chain, chain[1:]+[0xffffffff]):
                struct.pack_into("<I", image, 128*unit+c*4, link)
        check(hashlib.sha256(b"".join(image[a:a+n] for a, n in extents)).hexdigest() == t["sha256"], t)
        if scenario == "overwrite":
            a, length = extents[-1]
            size = min(128, max(1, length-2))
            mid = a+(length-size)//2
            image[mid:mid+size] = noise(f"damage/{t['id']}", size)
            t["damage"] = [mid, size]
    check(pos <= base + info["first"]*unit and len(image) == len(template), path)
    with path.open("xb") as f:
        f.write(image)
    return targets


def create(out, split, encoder):
    start = time.time_ns()
    if split == "hold":
        from freeze_rust_pairs import sources
        seal = load(out.parent / "freeze.json")
        check(out.name == "hold" and seal["sources"] == sources() and seal["encoder"] == digest(encoder)
              and seal["seed"] == SEED and seal["frozen_ns"] < start, "freeze before holdout")
    out.mkdir(parents=True)
    vault, media = out / "oracle", out / "media"
    vault.mkdir()
    media.mkdir()
    info = exfat(vault / "seed.img", 16)
    template = (vault / "seed.img").read_bytes()
    sessions = SPLITS[split]
    versions = originals(vault / "originals", sessions, encoder)
    cases, truth = [], {}
    for s in sessions:
        for scenario in SCENARIOS:
            key = noise(f"volume/{s}/{scenario}", 12).hex()
            path = media / (key+".img")
            targets = layout(template, info, vault / "originals", s, scenario, path)
            cases.append(dict(key=key, sha256=digest(path), bytes=path.stat().st_size))
            truth[key] = dict(session=s, scenario=scenario, targets=targets)
    save(vault / "truth.json", truth)
    save(out / "inventory.json", dict(split=split, smoke=False, seed=SEED, started_ns=start,
         generator=digest(Path(__file__)), encoders=versions, answer_hash=digest(vault / "truth.json"),
         images=sorted(cases, key=lambda c: c["key"])))
    print(split, len(cases), "images")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--encoder", type=Path, required=True)
    p.add_argument("--split", choices=SPLITS, required=True)
    args = p.parse_args()
    create(args.output.resolve(), args.split, args.encoder.resolve(strict=True))
