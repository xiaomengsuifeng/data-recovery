"""R10 independent exFAT fixtures. No product parser, no physical media."""
from __future__ import annotations

import argparse
import hashlib
import io
import os
from pathlib import Path
import struct
import subprocess
import zipfile

from rust_baseline import ROOT, check, digest, save
from rust_fat_fixtures import entry, exfat

SPLITS = {"dev": range(90), "tune": range(90, 120), "hold": range(120, 150)}
SCENARIOS = ("continuous", "chain", "missing", "overwrite")
ENCODERS = ("pillow", "gdiplus", "rust-image")
SEED = "r10-exfat-pair-v1"
SECTOR = 512


def noise(key, size):
    return hashlib.shake_256(f"{SEED}/{key}".encode()).digest(size)


def originals(dest, sessions, encoder):
    from PIL import Image, features, __version__
    # Each session contains two distinct, independently seeded frames. There
    # are no recrops, re-encodings, or shared source bytes across splits.
    dest.mkdir()
    for session in sessions:
        for i in range(2*session, 2*session + 2):
            shape = (80, 72) if session % 3 == 2 else ((72, 64), (88, 80), (96, 72))[i % 3]
            if session >= 120 and session % 3 != 2:
                shape = (shape[0]+8, shape[1]+8)
            raw = noise(f"frame/{i}", shape[0]*shape[1]*3)
            image = Image.frombytes("RGB", shape, raw)
            path = dest / f"{i:04}.jpg"
            if session % 3 == 0:
                image.save(path, quality=82, optimize=i % 2 == 1, progressive=(i//6) % 5 == 3 and i % 2 == 1)
            elif session % 3 == 1:
                image.save(path.with_suffix(".bmp"))
            else:
                with path.open("xb") as f:
                    subprocess.run([encoder], input=raw, stdout=f, check=True, timeout=15)
    encode_bitmaps(dest)
    seen = set()
    for path in sorted(dest.glob("*.jpg")):
        with Image.open(path) as im:
            im.load()
            check(im.width >= 72 and im.height >= 64 and im.format == "JPEG", path)
        seen.add(digest(path))
    check(len(seen) == 2*len(sessions), "duplicate or missing original")
    return dict(pillow=__version__, libjpeg=features.version("jpg"), encoder=digest(encoder))


def encode_bitmaps(dest):
    if list(dest.glob("*.bmp")):
        ps = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
foreach ($file in Get-ChildItem -LiteralPath $env:R10_BMP -File -Filter '*.bmp') {
    $picture = [System.Drawing.Bitmap]::new($file.FullName)
    $jpg = [System.IO.Path]::ChangeExtension($file.FullName,'jpg')
    if (Test-Path -LiteralPath $jpg) { throw 'Destination exists' }
    try { $picture.Save($jpg, [System.Drawing.Imaging.ImageFormat]::Jpeg) }
    finally { $picture.Dispose() }
}
"""
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                       env={**os.environ, "R10_BMP": str(dest)}, check=True, timeout=120)


def gap_bytes(i, length):
    # Include the bytes of an actual ZIP containing project text. No embedded JPEGs.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("LICENSE"), (ROOT / "LICENSE").read_bytes(), zipfile.ZIP_DEFLATED)
    return (buf.getvalue() + noise(f"gap/{i}", length))[:length]


def layout(template, info, keys, session, scenario, target):
    image = bytearray(template)
    base = (info["heap"] - 2)*SECTOR
    pos = base + info["root"]*SECTOR + 64
    image[pos:] = bytes(len(image)-pos)
    cursor = info["first"]
    truth = []

    def allocate(c, count, name):
        nonlocal pos
        image[pos:pos+96] = entry(name, c, count*SECTOR, deleted=False)
        pos += 96
        for cluster in range(c, c+count):
            image[base+2*SECTOR+(cluster-2)//8] |= 1 << ((cluster-2) % 8)

    def put(c, b):
        start = base + c*SECTOR
        image[start:start+len(b)] = b
        return [start, len(b)]

    for k in range(2):
        i = 2*session+k
        name = f"J{i:04}.jpg"
        original = keys / name[1:]
        b = original.read_bytes()
        n = (len(b)+511)//512
        # Balance order, free/allocated interleaving and head length within
        # each ten-session encoder stratum. Frame two has the reverse order.
        group = (session//3) % 10
        reverse = (k + group) % 2 == 1
        cuts = (1, 2, 3, 4, 6, 2, 3, 9, 2, 10)
        cut = min(cuts[group], n-1)
        gap = (3, 5, 13, 7, 9, 31, 147, 4, 151, 6)[group]
        free = group in (0, 2, 4, 6, 7, 8, 9)
        if scenario == "continuous":
            head = cursor
            extents = [put(head, b)]
            cursor += n
        else:
            head = cursor + n - cut + gap if reverse else cursor
            tail = cursor if reverse else cursor + cut + gap
            hole = cursor + (n - cut if reverse else cut)
            extents = [put(head, b[:cut*512]), put(tail, b[cut*512:])]
            fill = gap_bytes(i, gap*512) if group % 3 else noise(f"filler/{i}", gap*512)
            put(hole, fill)
            if not free:
                allocate(hole, gap, f"open{k}.bin")
            cursor += n + gap
            if scenario == "chain":
                chain = list(range(head, head+cut)) + list(range(tail, tail+n-cut))
                for c, link in zip(chain, chain[1:] + [0xffffffff]):
                    struct.pack_into("<I", image, 128*512 + c*4, link)
        image[pos:pos+96] = entry(name, head, len(b), flags=3 if scenario == "continuous" else 1)
        pos += 96
        assembled = b"".join(image[a:a+length] for a, length in extents)
        check(assembled == b, "fixture overlap")
        damage = None
        if scenario == "overwrite":
            a, length = extents[-1]
            size = min(96, length-2)
            check(size > 0, i)
            offset = a+(length-size)//2
            damage = [offset, size]
            image[offset:offset+size] = noise(f"overwrite/{i}", size)
        truth.append(dict(id=i, name=name, original_path="/"+name, size=len(b), sha256=digest(original),
                          encoder=ENCODERS[session % 3], progressive=b"\xff\xc2" in b[:400],
                          extents=extents, damage=damage, reverse=reverse if len(extents)>1 else None,
                          gap_clusters=gap if len(extents)>1 else 0, gap_free=free if len(extents)>1 else None,
                          filler=("zip" if group % 3 else "binary") if len(extents)>1 else None))
        allocate(cursor, 3, f"guard{k}.bin")
        cursor += 3
    # The live tail is a regular contiguous allocation. Only the two targets
    # and unallocated gaps are available to the carver.
    allocate(cursor, 8194-cursor, "occupied.bin")
    check(pos <= base + info["first"]*SECTOR, "root overlap")
    with target.open("xb") as f:
        f.write(image)
    with target.open("rb") as f:
        for answer in truth:
            content = bytearray()
            for start, size in answer["extents"]:
                f.seek(start)
                content.extend(f.read(size))
            check((hashlib.sha256(content).hexdigest() == answer["sha256"]) == (scenario != "overwrite"),
                  "fault classification failed")
    return truth


def create(out, split, encoder, smoke=False):
    sessions = range(3) if smoke else SPLITS[split]
    out.mkdir(parents=True)
    vault = out / "oracle"
    vault.mkdir()
    media = out / "media"
    media.mkdir()
    info = exfat(vault / "seed.img", 16)
    template = (vault / "seed.img").read_bytes()
    versions = originals(vault / "originals", sessions, encoder)
    cases, truth = [], {}
    for s in sessions:
        for scenario in SCENARIOS:
            # Engine inputs carry no labels. The answer key stays outside media.
            name = noise(f"volume/{s}/{scenario}", 8).hex()
            path = media / f"{name}.img"
            targets = layout(template, info, vault / "originals", s, scenario, path)
            cases.append(dict(key=name, sha256=digest(path), bytes=path.stat().st_size))
            truth[name] = dict(session=s, scenario=scenario, targets=targets)
    save(vault / "truth.json", truth)
    save(out / "inventory.json", dict(split=split, smoke=smoke, seed=SEED, generator=digest(Path(__file__)),
         encoders=versions, answer_hash=digest(vault / "truth.json"), images=sorted(cases, key=lambda c: c["key"])))
    print(split, len(cases), "images")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--encoder", type=Path, required=True)
    p.add_argument("--split", choices=SPLITS, default="dev")
    p.add_argument("--smoke", action="store_true")
    args = p.parse_args()
    create(args.output.resolve(), args.split, args.encoder.resolve(), args.smoke)
