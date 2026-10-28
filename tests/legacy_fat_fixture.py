"""Independent FAT12/16 directory/FAT states, never an OS deletion claim."""
import hashlib
import json
from pathlib import Path
import struct

from fat32_fixture import directory_entry


def set_entry(table, cluster, value, bits):
    at = cluster * bits // 8
    if bits == 16:
        struct.pack_into("<H", table, at, value)
    else:
        pair = int.from_bytes(table[at:at + 2], "little")
        pair = (pair & 15) | (value << 4) if cluster & 1 else (pair & 0xf000) | value
        table[at:at + 2] = pair.to_bytes(2, "little")


def create_fixture(directory: Path, *, bits=12, offset=0, sector=512, per_cluster=1):
    if bits not in (12, 16) or sector not in (512, 1024, 2048, 4096):
        raise ValueError("Invalid fixture geometry")
    directory = Path(directory)
    directory.mkdir()
    originals = directory / "originals"
    originals.mkdir()
    count = 2048 if bits == 12 else 8192
    fat_sectors = (((count + 2) * bits + 7) // 8 + sector - 1) // sector
    roots = max(128, sector // 32)
    heap = 1 + 2 * fat_sectors + roots * 32 // sector
    sectors = heap + count * per_cluster
    cluster_size = sector * per_cluster
    boot = bytearray(sector)
    boot[:11] = b"\xeb\x3c\x90MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, sector, per_cluster, 1, 2, roots,
                     sectors if sectors <= 65535 else 0, 0xf8, fat_sectors, 63, 255, offset,
                     0 if sectors <= 65535 else sectors)
    boot[36], boot[38] = 0x80, 0x29
    struct.pack_into("<I", boot, 39, 0xFAC12028 + bits)
    boot[43:62] = b"SYNTHETIC  " + f"FAT{bits}   ".encode()
    boot[510:512] = b"\x55\xaa"
    table = bytearray(fat_sectors * sector)
    eoc = (1 << bits) - 1
    for cluster, value in {0: eoc - 7, 1: eoc, 2: 4, 4: eoc, 60: eoc, 70: eoc}.items():
        set_entry(table, cluster, value, bits)
    root = directory_entry(b"SAMPLES    ", 2, 0, long_name="Samples", directory=True)
    entries = bytearray()
    writes, files = [], []

    def add(name, short, clusters, payload, *, expectation="match", long_name=True, current=None, nested=False, deleted=True):
        nonlocal entries
        relative = "Samples/" + ("deleted-folder/" if nested else "") + name
        original = originals / relative
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(payload)
        files.append(dict(relative_path=relative, original_path="/" + relative, size=len(payload),
                          sha256=hashlib.sha256(payload).hexdigest(), expectation=expectation))
        data = payload if current is None else current
        for index, cluster in enumerate(clusters):
            writes.append((cluster, data[index * cluster_size:(index + 1) * cluster_size]))
        entry = directory_entry(short, clusters[0] if clusters else 0, len(payload),
                                long_name=name if long_name else None, deleted=deleted)
        if not nested:
            entries.extend(entry)
        return entry

    add("contiguous.txt", b"CONTIG~1TXT", [20, 21], b"C" * cluster_size + b"tail" * 23)
    add("中文长文件名.txt", b"CHINES~1TXT", [30], "独立 FAT 原件\n".encode())
    add("SHORT.TXT", b"SHORT   TXT", [31], b"Unknown first name byte.\n", long_name=False)
    add("empty.txt", b"EMPTY   TXT", [], b"")
    entries.extend(directory_entry(b"DELETE~1   ", 3, 0, long_name="deleted-folder", deleted=True, directory=True))
    child = directory_entry(b".          ", 3, 0, directory=True) + directory_entry(b"..         ", 2, 0, directory=True)
    child += add("report.txt", b"REPORT  TXT", [40], b"Deleted directory content.\n", nested=True)
    add("fragmented.bin", b"FRAGME~1BIN", [50, 52], b"A" * cluster_size + b"B" * 100, expectation="not_match")
    writes.append((51, b"unrelated" * (cluster_size // 9)))
    add("reused.bin", b"REUSED  BIN", [60], b"Original deleted content", current=b"Current unrelated bytes!", expectation="not_match")
    add("active.txt", b"ACTIVE  TXT", [70], b"Live data", expectation="excluded", deleted=False)
    if len(entries) > 2 * cluster_size:
        raise ValueError("Fixture directory overflow")
    image = directory / f"fat{bits}.img"
    with image.open("xb") as stream:
        stream.truncate((offset + sectors) * sector)
        if offset:
            mbr = bytearray(512)
            struct.pack_into("<B3sB3sII", mbr, 446, 0, bytes(3), 1 if bits == 12 else 6,
                             bytes(3), offset, sectors)
            mbr[510:512] = b"\x55\xaa"
            stream.write(mbr)
        for relative, data in [(0, boot), (1, table), (1 + fat_sectors, table),
                               (1 + 2 * fat_sectors, root)]:
            stream.seek((offset + relative) * sector)
            stream.write(data)
        for cluster, data in [(2, entries[:cluster_size]), (4, entries[cluster_size:]), (3, child)] + writes:
            stream.seek((offset + heap + (cluster - 2) * per_cluster) * sector)
            stream.write(data)
    report = dict(kind="synthetic_legacy_fat", image=image.name, bits=bits, offset=offset, sector_size=sector,
                  cluster_size=cluster_size, heap=heap, fat_sectors=fat_sectors, cluster_count=count, files=files)
    (directory / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
