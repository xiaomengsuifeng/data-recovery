"""Create a fresh, fully written D3 FAT32 image with no intended carving hits."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct

from rust_baseline import check, digest, save

GIB = 1024 ** 3


def generate(output: Path, gib: int):
    check(gib in (8, 128), "only the agreed D3 sizes")
    check(shutil.disk_usage(output.parent).free >= (gib + 8) * GIB, "not enough free space")
    total = gib * GIB // 512
    # 32 KiB clusters, two FAT copies sized for the upper bound on cluster count.
    fat = (total // 64 + 2 + 127) // 128
    header = bytearray(32 * 512)
    header[:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHB", header, 11, 512, 64, 32, 2)
    header[21] = 0xf8
    struct.pack_into("<IIIIHH", header, 32, total, fat, 0, 2, 1, 6)
    header[82:90] = b"FAT32   "
    header[510:512] = b"\x55\xaa"
    header[512:516] = b"RRaA"
    header[996:1000] = b"rrAa"
    header[1000:1008] = b"\xff" * 8
    header[1022:1024] = b"\x55\xaa"
    header[3072:4096] = header[:1024]
    table = bytearray(fat * 512)
    struct.pack_into("<III", table, 0, 0x0ffffff8, 0xffffffff, 0x0fffffff)
    data = hashlib.shake_256(b"shihui-D3-v1").digest(4 * 1024 ** 2)
    # Exclude ZIP, PNG and JPEG prefixes, including those at block boundaries.
    data = data.translate(bytes.maketrans(b"\xff\x89P", b"\x01\x02\x03"))
    expected = hashlib.sha256()
    with output.open("xb") as stream:
        def write(block):
            check(stream.write(block) == len(block), "short write")
            expected.update(block)

        for block in (header, table, table, bytes(32768)):
            write(block)
        while stream.tell() < gib * GIB:
            write(data[:gib * GIB - stream.tell()])
        stream.flush()
        os.fsync(stream.fileno())
    check(output.stat().st_size == gib * GIB and digest(output) == expected.hexdigest(), "readback")
    with output.open("rb") as stream:
        boot = stream.read(512)
        stream.seek(6 * 512)
        check(boot == stream.read(512) and boot[510:] == b"\x55\xaa", "boot sector")
    sector, per_cluster, reserved, copies = struct.unpack_from("<HBHB", boot, 11)
    sectors, fat_sectors = struct.unpack_from("<II", boot, 32)
    check((sector, per_cluster, reserved, copies) == (512, 64, 32, 2) and sectors == total, "geometry")
    clusters = (sectors - reserved - copies * fat_sectors) // per_cluster
    check(65525 <= clusters < 0x0ffffff5 and (clusters + 2) * 4 <= fat_sectors * sector, "FAT size")
    return {"file": output.name, "sha256": expected.hexdigest(), "bytes": gib * GIB,
            "seed": "shihui-D3-v1", "sector": 512, "offset": 0, "clusters": clusters,
            "expected_targets": 0, "purpose": "I/O only, synthetic repeating 4 MiB data", "readback": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory")
    parser.add_argument("--gib", type=int, choices=(8, 128), required=True)
    args = parser.parse_args()
    args.output.mkdir()
    report = generate(args.output / "pressure.img", args.gib)
    save(args.output / "pressure.json", report)
    print(report)
