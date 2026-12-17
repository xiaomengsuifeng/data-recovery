"""Mixed residual data on one fully searchable exFAT heap. Separate from holdout."""
from __future__ import annotations

import argparse
from io import BytesIO
from pathlib import Path
import struct
import time

from PIL import Image
from check_rust_photo_scale import CLUSTER, offset, volume
from freeze_rust_pairs import sources
from run_rust_pairs import invoke
from rust_baseline import check, digest, load, save
from rust_fat_fixtures import entry, rotate
from rust_fragment_series import noise

EXTERNAL = {
    "Samsung_Digimax_i50_MP3.jpg": "e61da5ee8d7ba1726bd0a887216ed5ae7ca38c97fcf7aac11b808e1c269e1722",
    "Canon_40D.jpg": "6bfdabd4fc33d112283c147acccc574e770bbe6fbdbc3d4da968ba7b606ecc2f",
}


def medium(folder, external):
    # 16,384 clusters. The first four hold the bitmap, upcase table and root.
    seed = volume(folder)
    heap, clusters = 264, 16384
    boot = bytearray(seed[:11*512])
    struct.pack_into("<QQIIIII", boot, 64, 0, heap+clusters*8, 128, heap-128, heap, clusters, 5)
    hdr = boot + struct.pack("<I", rotate(boot, 32, (106, 107, 112)))*128
    disk = bytearray(heap*512+clusters*CLUSTER)
    disk[:len(hdr)*2] = hdr*2
    disk[128*512:128*512+24] = seed[128*512:128*512+24]

    def at(c):
        return heap*512+(c-2)*CLUSTER

    disk[at(2):at(6)] = seed[offset(2):offset(6)]
    struct.pack_into("<Q", disk, at(5)+24, clusters//8)
    metadata = {}
    for name, key in (("Samsung_Digimax_i50_MP3.jpg", "exif"), ("Canon_40D.jpg", "icc_profile")):
        path = external/name
        check(digest(path) == EXTERNAL[name], name)
        with Image.open(path) as im:
            metadata[key] = im.info[key]
    records = []
    # Two reverse tails longer than 4 MiB. A cut inside a long XMP block
    # and one after the APP markers exercise the multi-piece path.
    for i, (breaks, order) in enumerate([([137], [1, 0]), ([97], [1, 0]),
                                         ([3, 431], [2, 0, 1]), ([88, 438, 852], [0, 1, 2, 3])]):
        shape = (3432, 2384)
        frame = Image.frombytes("RGB", shape, noise(f"pressure/frame/{i}", 3*shape[0]*shape[1]))
        buffer = BytesIO()
        frame.save(buffer, format="JPEG", quality=85, progressive=bool(i % 2),
                   restart_marker_blocks=23 if i % 2 else 0, **metadata)
        xml = (b'http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta xmlns:x="adobe:ns:meta/">'
               b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               b'<rdf:Description xmlns:p="urn:example:sample" p:text="' +
               noise(f"pressure/text/{i}", 10000).hex().encode() +
               b'"/></rdf:RDF></x:xmpmeta>')
        raw = b"\xff\xd8\xff\xe1"+struct.pack(">H", len(xml)+2)+xml+buffer.getvalue()[2:]
        if i == 0:
            length = (1-len(raw)) % CLUSTER + CLUSTER
            raw = raw[:2]+b"\xff\xfe"+struct.pack(">H", length-2)+noise("comment", length-4)+raw[2:]
            check(len(raw) % CLUSTER == 1, i)
        file = folder/f"{i}.jpg"
        with file.open("xb") as f:
            f.write(raw)
        with Image.open(file) as view:
            view.load()
            check(view.size == shape and bool(view.info.get("progressive")) == bool(i % 2), i)
        check(4 << 20 < len(raw) <= 8 << 20, len(raw))
        physical = 6 + 4096*i
        bounds = [0, *(b*CLUSTER for b in breaks), len(raw)]
        spans = [None]*len(order)
        for j in order:
            piece = raw[bounds[j]:bounds[j+1]]
            pos = at(physical)
            disk[pos:pos+len(piece)] = piece
            spans[j] = [pos, len(piece)]
            physical += (len(piece)+CLUSTER-1)//CLUSTER + 11
        check(b"".join(disk[a:a+n] for a, n in spans) == raw, i)
        if i < 2:
            check(spans[-1][1] > 4 << 20 and spans[-1][0] < spans[0][0], spans)
        first = (spans[0][0]-at(2))//CLUSTER + 2
        item = entry(f"p{i}.jpg", first, len(raw), flags=1)
        pos = at(5)+64+96*i
        check(len(item) == 96, len(item))
        disk[pos:pos+len(item)] = item
        records.append(dict(name=file.name, sha256=digest(file), size=len(raw), extents=spans,
                            progressive=bool(i % 2), cuts=breaks))
        # Widely separated binary islands, false end bytes, ZIP/PNG fragments
        # and syntactically impossible JPEG headers. No allocation padding.
        check(physical+3*192 < 4096*(i+1), physical)
        for j in range(192):
            a = at(physical+3*j)
            b = bytearray(noise(f"pressure/island/{i}/{j}", CLUSTER))
            b[0] = 217
            if j % 16 == 0:
                b[128:134] = b"\xff\xd8\xff\xc0\x00\x01"
                b[256:260] = b"PK\x03\x04"
                b[512:520] = b"\x89PNG\r\n\x1a\n"
            disk[a:a+CLUSTER] = b
    path = folder/"mixed.img"
    with path.open("xb") as f:
        f.write(disk)
    check(len(disk) == heap*512+clusters*CLUSTER, len(disk))
    return dict(sha256=digest(path), bytes=len(disk), searchable=(clusters-4)*CLUSTER, records=records)


def evaluate(engine, folder, arm, case):
    dest = folder/arm
    invoke(engine, folder/"mixed.img", dest, arm, case["sha256"])
    originals = {x["sha256"]: (folder/x["name"]).read_bytes() for x in case["records"]}
    outputs = []
    for r in load(dest/"export/recovery.json")["results"]:
        check(r["status"] == "exported_unverified", r)
        p = (dest/"export"/r["saved_path"]).resolve(strict=True)
        check(p.is_relative_to(dest/"export") and digest(p) == r["sha256"], p)
        data = p.read_bytes()
        key = r["sha256"]
        exact = key in originals and data == originals[key]
        spans = r["carving"]["extents"]
        if exact:
            check(spans == next(x["extents"] for x in case["records"] if x["sha256"] == key), p)
        outputs.append(dict(sha256=key, exact=exact, extents=spans,
                            nested=not exact and any(data in raw for raw in originals.values())))
    return dict(outputs=outputs, exact=len({x["sha256"] for x in outputs if x["exact"]}),
                other=sum(not x["exact"] and not x["nested"] for x in outputs),
                warnings=load(dest/"scan/session.json")["warnings"], seconds=load(dest/"run.json")["seconds"])


def main(root, previous, external):
    seal = load(root/"freeze.json")
    engine = root/"windows-x64/recovery.exe"
    started = time.time_ns()
    check(started > seal["frozen_ns"] and seal["sources"] == sources()
          and digest(engine) == seal["engine"] and digest(previous) == seal["previous"], "protocol")
    folder = root/"pressure"
    folder.mkdir()
    case = medium(folder, external)
    save(folder/"inputs.json", dict(started_ns=started, freeze=digest(root/"freeze.json"), **case))
    results = {}
    for arm, exe in (("previous", previous), ("combined", engine)):
        row = evaluate(exe, folder, arm, case)
        results[arm] = row
        print(arm, row["exact"], row["other"], row["warnings"], flush=True)
    check(all(digest(folder/x["name"]) == x["sha256"] for x in case["records"]), "original changed")
    save(folder/"results.json", dict(inputs=digest(folder/"inputs.json"), results=results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--external", type=Path, required=True)
    args = parser.parse_args()
    main(args.root.resolve(), args.previous.resolve(strict=True), args.external.resolve(strict=True))
