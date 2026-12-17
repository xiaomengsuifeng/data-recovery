"""Construct a deterministic fixed 34 MiB VHD for the isolated Windows R4 probe.
Never mounts an image or invokes a partitioning utility.
"""
import argparse
import hashlib
from pathlib import Path
import struct
from rust_baseline import ROOT, check

SECTORS = 4 * 17 * 1024
FIRST = 2048
COUNT = SECTORS - FIRST


def fixture():
    data = bytearray(SECTORS * 512)
    struct.pack_into("<I", data, 440, 0x4A73B928)
    # CHS values are clamped, LBA defines the sole partition.
    struct.pack_into("<B3sB3sII", data, 446, 0, b"\xfe\xff\xff", 6, b"\xfe\xff\xff", FIRST, COUNT)
    data[510:512] = b"\x55\xaa"
    v = memoryview(data)[FIRST * 512:]
    v[:11] = b"\xeb\x3c\x90SHIHUIR4"
    struct.pack_into("<HBHBHHBHHHII", v, 11, 512, 4, 1, 2, 512, 0, 0xf8, 66, 17, 4, FIRST, COUNT)
    struct.pack_into("<BBBI11s8s", v, 36, 0x80, 0, 0x29, 0xBC8DC040, b"R4TEST     ", b"FAT16   ")
    v[510:512] = b"\x55\xaa"
    for sector in [1, 67]:
        struct.pack_into("<HHH", v, sector*512, 0xfff8, 0xffff, 0xffff)
    message = b"Shihui synthetic read-only volume\r\n"
    struct.pack_into("<11sB14xHI", v, 133*512, b"CHECK   TXT", 32, 2, len(message))
    v[165*512:165*512+len(message)] = message
    footer = bytearray(512)
    struct.pack_into(">8sIIQI4sI4sQQHBBI", footer, 0, b"conectix", 2, 0x10000, 2**64-1,
                     819200000, b"R4QA", 0x10000, b"Wi2k", len(data), len(data), 1024, 4, 17, 2)
    footer[68:84] = bytes.fromhex("7b96c0e8e7444682ac651dbc39a15124")
    struct.pack_into(">I", footer, 64, ~sum(footer) & 0xffffffff)
    return data, v, footer


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parent = parser.parse_args().directory.resolve(strict=True)
    check(parent.is_relative_to((ROOT/".tmp").resolve(strict=True)), "temporary test folder required")
    disk, volume, trailer = fixture()
    with (parent / "r4-test.vhd").open("xb") as stream:
        stream.write(disk)
        stream.write(trailer)
    for label, content in (("vhd", disk+trailer), ("raw", disk), ("volume", volume), ("head", volume[:1<<20])):
        print(label, len(content), hashlib.sha256(content).hexdigest())
