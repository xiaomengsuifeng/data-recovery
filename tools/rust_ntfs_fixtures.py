"""Controlled changes to independent, hash-pinned synthetic Windows images."""
from pathlib import Path
import struct

from rust_baseline import check, digest, inputs
from rust_fat_fixtures import payload

BOOT = 128*512
MFT = 44_433_408
BITMAP = BOOT + 10830*4096
BEFORE = "f82b747247575d48cdc9d15f3175d40190f8fef769a9572b4c6189901ffc5e06"


def put(b, offset, fmt, *values):
    struct.pack_into("<"+fmt, b, offset, *values)


def record(src, number, name, data, parent=5 | (5 << 48)):
    """Build one free FILE record with a resident stream, including USA."""
    r = bytearray(1024)
    r[:176] = src[MFT+41*1024:MFT+41*1024+176]
    put(r, 16, "HHHH", 2, 0, 56, 0)
    put(r, 44, "I", number)
    r[176:242] = src[MFT+41*1024+176:MFT+41*1024+242]
    raw = name.encode("utf-16le")
    n = 66+len(raw)
    end = (176+n+7) & ~7
    put(r, 156, "I", end-152)
    put(r, 168, "I", n)
    put(r, 176, "Q", parent)
    put(r, 216, "QQ", (len(data)+7) & ~7, len(data))
    put(r, 240, "BB", len(raw)//2, 1)
    r[242:242+len(raw)] = raw
    size = (24+len(data)+7) & ~7
    check(end+size+8 <= 1024, "resident overflow")
    put(r, end, "II6xHIH", 128, size, 1, len(data), 24)
    r[end+24:end+24+len(data)] = data
    put(r, end+size, "I", 0xffffffff)
    put(r, 24, "I", end+size+8)
    for i in (1, 2):
        off = i*512-2
        r[48+2*i:50+2*i] = r[off:off+2]
        r[off:off+2] = r[48:50]
    return r


def batch(target: Path):
    image = inputs()["ntfs"][0].with_name("before-delete.img")
    check(digest(image) == BEFORE, "different P3 base")
    b = bytearray(image.read_bytes())
    # Extend the contiguous $MFT from 64 to 320 clusters. Reserve the added
    # clusters in $Bitmap but leave the new file slots free in $MFT::$BITMAP.
    check(not any(b[BITMAP+1362:BITMAP+1394]), "not free")
    b[BITMAP+1362:BITMAP+1394] = b"\xff"*32
    put(b, MFT+256+24, "Q", 319)
    put(b, MFT+256+40, "QQQ", *([320*4096]*3))
    put(b, MFT+256+64, "BHH3x", 0x22, 320, 10832)
    b[BOOT+8192:BOOT+9216] = b[MFT:MFT+1024]
    for i in range(1000):
        at = MFT+(256+i)*1024
        b[at:at+1024] = record(b, 256+i, f"item{i:04}.bin", payload(i))
    with target.open("xb") as f:
        f.write(memoryview(b)[BOOT:BOOT+259968*512])
    return digest(target)

def special(image, target):
    """Construct NTFS-only boundaries absent from the old Windows test matrix."""
    b = bytearray(image.read_bytes())
    ref = 1 << 48

    def install(number, r):
        start = MFT+number*1024
        check(b[start:start+4] == bytes(4) and len(r) == 1024 and
              not b[BOOT+10831*4096+number//8] & 1 << (number % 8), "slot unavailable")
        b[start:start+1024] = r

    def end_at(r, pos):
        put(r, pos, "II", 0xffffffff, 0)
        put(r, 24, "I", pos+8)
        # No data beyond the terminator participates in the record.

    def data_start(r):
        return 152+struct.unpack_from("<I", r, 156)[0]

    payload = b"data in the extension only"
    for number in (80, 82):
        base = record(b, number, f"list-{number}.txt", b"")
        p = data_start(base)
        ext = record(b, number+1, "extension", payload)
        at = data_start(ext)
        length = struct.unpack_from("<I", ext, at+4)[0]
        ext[56:56+length] = ext[at:at+length]
        end_at(ext, 56+length)
        put(ext, 32, "Q", (number if number == 80 else 80) | ref)
        put(base, p, "II6xHIH2x", 0x20, 120, 3, 96, 24)
        for i, (kind, owner, tag) in enumerate([(16, number, 0), (48, number, 2), (128, number+1, 1)]):
            put(base, p+24+i*32, "IHBBQQH6x", kind, 32, 0, 0, 0, owner | ref, tag)
        end_at(base, p+120)
        install(number, base)
        install(number+1, ext)

    # A non-contiguous run list with a negative LCN delta, an explicit hole
    # and an initialized prefix shorter than the logical end of the stream.
    for lcn, letter in [(1800, b"A"), (1803, b"B")]:
        check(not b[BITMAP+lcn//8] & 1 << (lcn % 8), "cluster unavailable")
        at = BOOT+lcn*4096
        b[at:at+4096] = letter*4096
    for number, name, pairs, size, valid, sparse in [
        (84, "signed.bin", b"\x21\x01\x0b\x07\x11\x01\xfd\0", 4103, 4103, False),
        (85, "sparse.bin", b"\x21\x01\x08\x07\x01\x01\x11\x01\x03\0", 8197, 8197, True),
        (86, "prefix.bin", b"\x21\x01\x08\x07\0", 3333, 1234, False),
    ]:
        r = record(b, number, name, b"")
        p = data_start(r)
        mapping = 72 if sparse else 64
        n = (mapping+len(pairs)+7) & ~7
        attrs = bytearray(n)
        count = (size+4095)//4096
        put(attrs, 0, "IIBBHHHQQHH4xQQQ", 128, n, 1, 0, 64, 0x8000 if sparse else 0, 1,
            0, count-1, mapping, 0, count*4096, size, valid)
        if sparse:
            put(attrs, 64, "Q", 8192)
            put(r, 112, "I", 0x220)
        attrs[mapping:mapping+len(pairs)] = pairs
        r[p:p+n] = attrs
        end_at(r, p+n)
        install(number, r)

    parent = 5 | (5 << 48)
    names = []
    for number in range(87, 91):
        name = "文"*72+str(number)
        names.append(name)
        r = record(b, number, name, b"", parent)
        put(r, 22, "H", 2)
        end_at(r, data_start(r))
        install(number, r)
        parent = number | ref
    install(91, record(b, 91, "原件😀.txt", b"unicode", parent))
    install(92, record(b, 92, "orphan.bin", b"orphan", 95 | ref))
    install(93, record(b, 93, "empty.bin", b""))
    with target.open("xb") as stream:
        stream.write(b)
    return {80: ("/list-80.txt", payload), 84: ("/signed.bin", b"B"*4096+b"A"*7),
            85: ("/sparse.bin", b"A"*4096+bytes(4096)+b"B"*5), 86: ("/prefix.bin", b"A"*1234),
            91: ("/"+"/".join(names+["原件😀.txt"]), b"unicode"), 92: (None, b"orphan"), 93: ("/empty.bin", b"")}
