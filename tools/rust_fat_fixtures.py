"""Independent R5 image generator. File output only, no production readers."""
import hashlib
import struct
import sys

from rust_baseline import ROOT, REFERENCE, check, digest, inputs

SEED = b"shihui-d3-fat-v1"


def payload(i):
    return hashlib.shake_256(SEED+i.to_bytes(4, "little")).digest(1 + 37*i % 511)


def rotate(data, bits=16, skip=()):
    value = 0
    for i, b in enumerate(data):
        if i not in skip:
            value = ((value >> 1) + ((value & 1) << (bits-1)) + b) % (1 << bits)
    return value


def entry(name, first, length, folder=False, deleted=True, flags=3):
    raw = name.encode("utf-16le")
    count = (len(raw)+29)//30
    b = bytearray((count+2)*32)
    b[0:2] = bytes([133, count+1])
    b[4] = 16 if folder else 32
    b[8:20] = bytes.fromhex("4f83355d")*3
    b[22:25] = b"\xa0"*3
    b[32:36] = bytes([192, flags, 0, len(raw)//2])
    struct.pack_into("<H", b, 36, rotate(name.upper().encode("utf-16le")))
    struct.pack_into("<Q4xIQ", b, 40, length, first, length)
    for i in range(count):
        j = 64+32*i
        b[j] = 193
        b[j+2:j+32] = raw[30*i:30*i+30].ljust(30, b"\x00")
    struct.pack_into("<H", b, 2, rotate(b, skip=(2, 3)))
    if deleted:
        for i in range(0, len(b), 32):
            b[i] &= 127
    return b


def exfat(path, count, live=0, *, min_clusters=8192):
    """Take only boot code and the Unicode up-case table from the frozen sample."""
    check(0 <= live < count <= 35001, count)
    source = inputs()["exfat"][0]
    check(digest(source) == REFERENCE["exfat"][0], "frozen seed")
    with source.open("rb") as f:
        f.seek(128*512)
        boot = bytearray(f.read(11*512))
        f.seek((128+384+8)*512)
        upcase = f.read(5836)
    check(rotate(upcase, 32) == 0xe619d30d, "up-case table")
    # Rebuild a raw 512-byte-cluster volume. Root starts after both system files.
    check(8192 <= min_clusters <= 131072, "fixture size")
    clusters = max(min_clusters, count*2+512)
    bitmap = bytearray((clusters+7)//8)
    fat = bytearray(((clusters+2)*4+511)//512*512)
    heap = 128+len(fat)//512
    struct.pack_into("<QQIIIII", boot, 64, 0, heap+clusters, 128, len(fat)//512, heap, clusters, 0)
    boot[109] = 0
    boot[112] = 255
    struct.pack_into("<II", fat, 0, 0xfffffff8, 0xffffffff)
    data = bytearray(clusters*512)

    def write(c, b):
        data[(c-2)*512:(c-2)*512+len(b)] = b

    def chain(c, size):
        end = c+(size+511)//512
        for i in range(c, end):
            struct.pack_into("<I", fat, i*4, i+1 if i+1 < end else 0xffffffff)
            bitmap[(i-2)//8] |= 1 << ((i-2) % 8)
        return end

    up = chain(2, len(bitmap))
    root = chain(up, len(upcase))
    first = chain(root, 64+96*count)
    struct.pack_into("<I", boot, 96, root)
    system = bytearray(64)
    system[0], system[32] = 129, 130
    struct.pack_into("<IQ", system, 20, 2, len(bitmap))
    struct.pack_into("<I", system, 36, rotate(upcase, 32))
    struct.pack_into("<IQ", system, 52, up, len(upcase))
    write(root, system)
    write(up, upcase)
    for i in range(count):
        pos = (root-2)*512+64+96*i
        data[pos:pos+96] = entry(f"D{i:05}", first+i, 512, True, i >= live)
        if i < live:
            bitmap[(first+i-2)//8] |= 1 << ((first+i-2) % 8)
    # The last deleted directory has a deleted subdirectory. One independent
    # unlinked directory provides a separate orphan-only target.
    tail = first+count-1
    write(tail, entry("deep", tail+1, 512, True))
    write(tail+1, entry("last.txt", tail+2, len(payload(1))))
    write(tail+2, payload(1))
    write(tail+3, entry("lost.txt", tail+4, len(payload(2))))
    write(tail+4, payload(2))
    write(2, bitmap)
    header = boot+struct.pack("<I", rotate(boot, 32, (106, 107, 112)))*128
    with path.open("xb") as f:
        f.write(header*2)
        f.seek(128*512)
        f.write(fat)
        f.write(data)
    return dict(root=root, first=first, tail=tail, heap=heap, count=count, live=live,
                sha256=digest(path), bytes=path.stat().st_size, seed=SEED.decode())


def batch(path, files=1000):
    sys.path.insert(0, str(ROOT / "tests"))
    from fat32_fixture import directory_entry, FAT_SECTORS, RESERVED_SECTORS, TOTAL_SECTORS, DATA_SECTOR, EOC
    boot = bytearray(512)
    boot[:11] = b"\xeb\x58\x90MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, 512, 1, RESERVED_SECTORS, 2,
                     0, 0, 0xF8, 0, 63, 255, 0, TOTAL_SECTORS)
    struct.pack_into("<IHHIHH", boot, 36, FAT_SECTORS, 0, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    boot[71:90] = b"SYNTHETIC  FAT32   "
    boot[510:512] = b"\x55\xaa"
    table = bytearray(FAT_SECTORS*512)
    struct.pack_into("<II", table, 0, 0x0ffffff8, EOC)
    rows = bytearray()
    check(1 <= files <= 35001, files)
    first = 1000 if files <= 1000 else 8000
    for i in range(files):
        rows.extend(directory_entry(f"B{i:07}BIN".encode(), first+i, len(payload(i)),
                                    long_name=f"item{i:04}.bin", deleted=True))
    count = (len(rows)+511)//512
    check(2+count <= first, "directory overlaps file data")
    for i in range(2, 2+count):
        struct.pack_into("<I", table, i*4, i+1 if i < count+1 else EOC)
    with path.open("xb") as f:
        f.truncate(TOTAL_SECTORS*512)
        for b in (0, 6):
            f.seek(b*512)
            f.write(boot)
        f.seek(RESERVED_SECTORS*512)
        f.write(table*2)
        f.write(rows)
        for i in range(files):
            f.seek((DATA_SECTOR+first-2+i)*512)
            f.write(payload(i))
    return dict(count=files, sha256=digest(path), bytes=path.stat().st_size, seed=SEED.decode(),
                file_bytes=sum(len(payload(i)) for i in range(files)))
