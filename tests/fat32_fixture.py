"""Independent, synthetic FAT32 bytes; no recovery implementation is imported.

Layout follows Microsoft's FAT specification (BPB, FAT32, and LFN records):
https://www.scs.stanford.edu/~zyedidia/docs/_other/fat.pdf
These fixtures model directory/FAT states, not an operating-system deletion.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct

SECTOR_SIZE = 512
RESERVED_SECTORS = 32
FAT_SECTORS = 520
CLUSTER_COUNT = 65536
DATA_SECTOR = RESERVED_SECTORS + 2 * FAT_SECTORS
TOTAL_SECTORS = DATA_SECTOR + CLUSTER_COUNT
EOC = 0x0FFFFFFF


def _checksum(short: bytes) -> int:
    value = 0
    for byte in short:
        value = (((value & 1) << 7) + (value >> 1) + byte) & 255
    return value


def directory_entry(short: bytes, cluster: int, size: int, *, long_name=None,
                    deleted=False, directory=False) -> bytes:
    """Build the actual VFAT name slots and the following 32-byte short entry."""
    if len(short) != 11:
        raise ValueError("Short filename must occupy exactly 11 bytes")
    result = bytearray()
    if long_name is not None:
        encoded = long_name.encode("utf-16le")
        units = list(struct.unpack("<" + "H" * (len(encoded) // 2), encoded)) + [0]
        units += [0xFFFF] * (-len(units) % 13)
        count = len(units) // 13
        for ordinal in range(count, 0, -1):
            slot = bytearray(32)
            slot[0] = 0xE5 if deleted else ordinal | (0x40 if ordinal == count else 0)
            slot[11:14] = bytes((0x0F, 0, _checksum(short)))
            chunk = struct.pack("<13H", *units[(ordinal - 1) * 13:ordinal * 13])
            slot[1:11], slot[14:26], slot[28:32] = chunk[:10], chunk[10:22], chunk[22:]
            result.extend(slot)
    slot = bytearray(32)
    slot[:11] = short
    slot[0] = 0xE5 if deleted else short[0]
    slot[11] = 0x10 if directory else 0x20
    date = ((2026 - 1980) << 9) | (10 << 5) | 26
    struct.pack_into("<HHH", slot, 14, 12 << 11, date, date)
    struct.pack_into("<H", slot, 20, cluster >> 16)
    struct.pack_into("<HHHI", slot, 22, 12 << 11, date, cluster & 0xFFFF, size)
    return bytes(result + slot)


def create_fixture(directory: Path, *, offset: int = 0, active_fat: int | None = None) -> dict:
    """Create a NEW sparse 32.5 MiB image and independent original manifest.

    None means mirrored FATs. 0/1 selects an active FAT with mirroring disabled;
    the inactive FAT deliberately has a wrong retained chain to expose backends
    that silently use the wrong table. No physical device API is used.
    """
    if type(offset) is not int or not 0 <= offset <= 2048:
        raise ValueError("Invalid synthetic image offset")
    if active_fat is not None and (type(active_fat) is not int or active_fat not in (0, 1)):
        raise ValueError("Invalid active FAT index")
    directory = Path(directory)
    directory.mkdir()
    originals = directory / "originals"
    originals.mkdir()
    image = directory / "fat32.img"
    boot = bytearray(512)
    boot[:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, 512, 1, RESERVED_SECTORS, 2,
                     0, 0, 0xF8, 0, 63, 255, offset, TOTAL_SECTORS)
    struct.pack_into("<IHHIHH", boot, 36, FAT_SECTORS,
                     0 if active_fat is None else 0x80 | active_fat, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    struct.pack_into("<I", boot, 67, 0xFAC32026)
    boot[71:90] = b"SYNTHETIC  FAT32   "
    boot[510:512] = b"\x55\xaa"
    fsinfo = bytearray(512)
    struct.pack_into("<I", fsinfo, 0, 0x41615252)
    struct.pack_into("<III", fsinfo, 484, 0x61417272, 0xFFFFFFFF, 0xFFFFFFFF)
    struct.pack_into("<I", fsinfo, 508, 0xAA550000)
    fat = bytearray(FAT_SECTORS * 512)
    chains = {0: 0x0FFFFFF8, 1: EOC, 2: EOC, 3: 5, 5: EOC,
              10: 14, 14: EOC, 60: EOC, 70: EOC}
    for cluster, next_cluster in chains.items():
        struct.pack_into("<I", fat, cluster * 4, next_cluster)
    root = directory_entry(b"SAMPLES    ", 3, 0, long_name="Samples", directory=True)
    samples = bytearray()
    manifest = []
    writes = []

    def add(name, short, clusters, payload, *, expectation="match", long_name=True,
            current=None, nested=False, deleted=True):
        nonlocal samples
        original = originals / "Samples" / ("deleted-folder" if nested else "") / name
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(payload)
        relative = original.relative_to(originals).as_posix()
        manifest.append(dict(relative_path=relative, original_path="/" + relative,
                             size=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
                             expectation=expectation, clusters=clusters, deleted=deleted))
        data = payload if current is None else current
        for position, cluster in enumerate(clusters):
            writes.append((cluster, data[position * 512:(position + 1) * 512]))
        entry = directory_entry(short, clusters[0] if clusters else 0, len(payload),
                                long_name=name if long_name else None, deleted=deleted)
        if not nested:
            samples.extend(entry)
        return entry

    add("retained-chain.txt", b"RETAIN~1TXT", [10, 14], (b"retained-head\n" * 40 + b"retained-tail\n" * 40)[:900],
        expectation="partial")
    add("cleared-contiguous.txt", b"CONTIG~1TXT", [20, 21], (b"contiguous-unallocated\n" * 45)[:900])
    add("中文长文件名-验证.txt", b"CHINES~1TXT", [30], "独立 FAT32 中文原件。\n".encode("utf-8"))
    add("SHORT.TXT", b"SHORT   TXT", [31], b"Deleted short name loses its first letter.\n", long_name=False)
    add("empty.txt", b"EMPTY   TXT", [], b"")
    samples.extend(directory_entry(b"DELETE~1   ", 4, 0, long_name="deleted-folder", deleted=True, directory=True))
    child = (directory_entry(b".          ", 4, 0, directory=True)
             + directory_entry(b"..         ", 3, 0, directory=True))
    child += add("report.txt", b"REPORT  TXT", [40], b"File in a deleted directory.\n", nested=True)
    add("fragmented-cleared.bin", b"FRAGME~1BIN", [50, 52], b"A" * 512 + b"B" * 388,
        expectation="not_match")
    writes.append((51, b"UNRELATED-FRAGMENT" * 28))
    add("reused-data.bin", b"REUSED~1BIN", [60], b"Original deleted bytes\n" * 10,
        current=b"New unrelated content!\n" * 10, expectation="not_match")
    add("active.txt", b"ACTIVE  TXT", [70], b"Allocated live file must not become a deleted candidate.\n",
        deleted=False, expectation="excluded")
    if len(samples) > 1024 or len(child) > 512:
        raise AssertionError("Fixture directory overflow")
    with image.open("xb") as stream:
        stream.truncate((offset + TOTAL_SECTORS) * 512)
        if offset:
            mbr = bytearray(512)
            struct.pack_into("<B3sB3sII", mbr, 446, 0, bytes(3), 0x0C, bytes(3), offset, TOTAL_SECTORS)
            mbr[510:512] = b"\x55\xaa"
            stream.write(mbr)
        for sector, data in ((0, boot), (6, boot), (1, fsinfo), (7, fsinfo)):
            stream.seek((offset + sector) * 512)
            stream.write(data)
        for table in range(2):
            table_bytes = bytearray(fat)
            if active_fat is not None and table != active_fat:
                struct.pack_into("<I", table_bytes, 3 * 4, 6)
                struct.pack_into("<I", table_bytes, 6 * 4, EOC)
                struct.pack_into("<I", table_bytes, 10 * 4, 11)
                struct.pack_into("<I", table_bytes, 11 * 4, EOC)
            stream.seek((offset + RESERVED_SECTORS + table * FAT_SECTORS) * 512)
            stream.write(table_bytes)
        for cluster, data in [(2, root), (3, samples[:512]), (5, samples[512:]), (4, child)] + writes:
            stream.seek((offset + DATA_SECTOR + cluster - 2) * 512)
            stream.write(data)
    result = dict(schema_version=1, kind="synthetic_fat32", image=image.name, originals="originals",
                  offset=offset, sector_size=512, cluster_count=CLUSTER_COUNT, active_fat=active_fat,
                  files=manifest, limitations=["Synthetic directory/FAT states, not real media deletion",
                  "Deleted 8.3 first character is unknown", "Fragmented cleared/reused data are negative controls"])
    with (directory / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    return result
