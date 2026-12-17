"""R7 independent byte placements. No Rust candidate data enters a fixture."""
import hashlib
import shutil
import struct
import sys
from rust_baseline import ROOT, HISTORY, REFERENCE, check, digest, inputs, load
from rust_fat_fixtures import exfat

sys.path.insert(0, str(ROOT/"tests"))
from fat32_carving_fixture import jpeg_bytes, office_bytes, png_bytes
from legacy_fat_fixture import create_fixture as legacy, set_entry
from test_carving import chunk, png
from test_jpeg import qt_jpeg, segment
from test_png_fragments import original
from test_ooxml import archive, changed, parts
from test_ooxml_index import overlapping_archives


def sha(data):
    return hashlib.sha256(data).hexdigest()


def insert(path, writes):
    check(path.resolve(strict=True).is_relative_to((ROOT/".tmp").resolve()), path)
    with path.open("r+b") as f:
        for at, data in writes:
            check(at >= 0 and at + len(data) <= path.stat().st_size, "placement")
            f.seek(at)
            f.write(data)


def clean(root, name, bits=16):
    folder = root/name
    m = legacy(folder, bits=bits)
    image = folder/m["image"]
    heap = m["heap"]*512
    return image, heap


def occupy(image, clusters, *, one_copy=False):
    table_size = struct.unpack_from("<H", image.read_bytes(), 22)[0]*512
    table = bytearray(image.read_bytes()[512:512+table_size])
    for c in clusters:
        set_entry(table, c+2, 0xffff, 16)
    insert(image, [(512+i*table_size, table) for i in range(1 if one_copy else 2)])


def mixed(root):
    payloads = [("png", png_bytes()), ("jpeg", jpeg_bytes()),
                ("docx", office_bytes("docx")), ("xlsx", office_bytes("xlsx"))]
    for bits in [12, 16]:
        image, heap = clean(root, f"fat{bits}", bits)
        begin = heap+128*512
        expected = [(begin+i*4096, k, data) for i, (k, data) in enumerate(payloads)]
        insert(image, [(at, data) for at, k, data in expected])
        yield f"fat{bits}", image, 0, 512, expected
    image = root/"exfat.img"
    begin = (exfat(image, 3)["heap"]+256)*512
    expected = [(begin+i*4096, k, data) for i, (k, data) in enumerate(payloads)]
    insert(image, [(at, data) for at, k, data in expected])
    yield "exfat", image, 0, 512, expected
    source = inputs()["ntfs"][0]
    check(digest(source) == REFERENCE["ntfs"][0], source)
    image = root/"ntfs.img"
    shutil.copyfile(source, image)
    expected = [((32 << 20)+i*8192, k, data) for i, (k, data) in enumerate(payloads)]
    insert(image, [(at, data) for at, k, data in expected])
    photo = source.parent/"originals/Samples/deleted-folder/photo.png"
    check(digest(photo)=="80f6aa4011f80868be3fb61a48bf5679fe0152cc6e51a7c8c59b3bbd56a91510", photo)
    yield "ntfs", image, 128, 512, [(5918720, "png", photo.read_bytes())]+expected
    for group, parent in [("oct", ROOT/"artifacts/fat32-content-package-20261027"),
                          ("nov", HISTORY/"package-gate")]:
        images = sorted(parent.rglob("fat32-carving.img"))
        check(len(images) == 3, images)
        for i, image in enumerate(images):
            m = load(image.with_name("manifest.json"))
            originals = {f["format"]:(image.parent/m["originals"]/f["relative_path"]).read_bytes()
                         for f in m["files"]}
            expected = [(x["image_offset"], x["format"], originals[x["format"]])
                        for x in m["placements"] if x["expected"] == "match"]
            check(len(expected) == 4 and all(sha(originals[x["format"]]) == x["sha256"]
                  for x in m["files"]), image)
            yield f"fat32-{group}-{i}", image, m["offset"], m["sector_size"], expected


def fragments(root, ambiguous=False):
    image, heap = clean(root, "conflict" if ambiguous else "pairs")
    # Make distinct valid tails with a common prefix ending at a cluster cut.
    head = original()[:33]+chunk(b"tEXt", b"key\0"+b"a"*(512-33-12-4))
    a, b = head+original(1)[33:], head+original(2)[33:]
    jhead = b"\xff\xd8"+segment(0xe1, b"a"*506)
    j, k = jhead+jpeg_bytes()[2:], jhead+segment(0xfe, b"different")+jpeg_bytes()[2:]
    check(len(head) == len(jhead) == 512, "cuts")
    writes = [(200, head), (201, b"X"*512), (190, a[512:]), (210, (b if ambiguous else a)[512:]),
              (500, jhead), (501, b"Y"*512), (510, j[512:]), (520, (k if ambiguous else j)[512:])]
    # The two fragment searches are intentionally in different free runs.
    occupy(image, [201, 300, 501, 550])
    insert(image, [(heap+i*512, data) for i, data in writes])
    return image, [] if ambiguous else [(heap+200*512, "png", a), (heap+500*512, "jpeg", j)]


def office_cases():
    positive = []
    for kind in ("docx", "xlsx"):
        for method in (0, 8):
            for descriptor in (None, False, True):
                for strict in (True, False):
                    data = archive(parts(kind, strict=strict), method=method, descriptor=descriptor,
                                   central_order=[2, 0, 1], comment=b"comment PK\x05\x06")
                    positive.append((kind, data))
    p = parts(main="alternate/body.xml")
    p[2] = p[2][0], p[2][1].decode().encode("utf-16")
    positive.append(("docx", archive(p)))
    positive.append(("docx", archive(comment=bytes(65280))))
    good = archive()
    cd = good.index(b"PK\x01\x02")
    damaged = [good[:-16], good[:cd], archive(method=8, payload_transform=lambda b: b+b"junk"),
               archive(descriptor=True)[:-27], archive(extra=b"\x01\x00\x00\x00"),
               archive(parts()+[("payload.bin", b"x"*((1 << 20)+1))], method=8),
               archive(parts()+[("vbaProject.bin", b"macro")]), archive(parts()+[("../bad.bin", b"")]),
               archive(parts()+[("word/DOCUMENT.xml", b"<dup/>")]),
               archive(parts()+[("deep.xml", b"<a>"*129+b"</a>"*129)]),
               archive(parts()+[("many.xml", b"<a>"+b"<b/>"*100000+b"</a>")], method=0),
               archive(parts()+[("dtd.xml", b"<!DOCTYPE a [<!ENTITY b 'x'>]><a>&b;</a>")]),
               archive(parts()+[("broken.xml", b"<a>")]), archive(parts()+[("extra.zz", b"?")])]
    for i, old, new in [(0,b"document.main",b"macroEnabled.main"), (1,b"word/document",b"bad/missing"),
                       (2,b"document",b"workbook"), (0,b"/content-types",b"/invalid"),
                       (1,b"officeDocument",b"vbaproject")]:
        rows = parts()
        name, body = rows[i]
        check(old in body, old)
        rows[i] = name, body.replace(old, new)
        damaged.append(archive(rows))
    for pos in (14, cd+16, cd+20, cd+24, cd+42, len(good)-10):
        damaged.append(changed(good, pos, 1))
    crc = bytearray(good)
    crc[50] ^= 1
    damaged.append(bytes(crc))
    return positive, damaged


def edges(root):
    image, heap = clean(root, "edges")
    positive, damaged = office_cases()
    good = png_bytes()
    bad = good[:-1]+bytes([good[-1]^1])
    damaged += [bad, good[:29], png(width=0), png(depth=3), png(colour=3),
                good[:33]+chunk(b"acTL", bytes(8))+good[33:],
                good[:33]+chunk(b"TEST")+good[33:], good[:33]+chunk(b"IDAT")+chunk(b"IEND"),
                good[:-12]+chunk(b"tEXt")+chunk(b"IDAT", b"a")+good[-12:],
                jpeg_bytes()[:-1], b"\xff\xd8\xff\x00", bytes(512), b"not a file"]
    thumbnail = jpeg_bytes()
    outer = thumbnail[:2]+segment(0xe1, thumbnail)+thumbnail[2:]
    positive += [("png", good), ("png", good), ("jpeg", outer), ("jpeg", qt_jpeg(True))]
    at = heap+65536
    expected, writes = [], []
    for kind, data in positive:
        expected.append((at, kind, data))
        if data == outer:
            expected.append((at+6, "jpeg", thumbnail))
        writes.append((at, data))
        at += len(data)+41
    for _, container, pos, inner, _ in overlapping_archives():
        writes.append((at, container))
        expected.append((at+pos, "docx", inner))
        at += len(container)+41
    for data in damaged:
        writes.append((at, data))
        at += len(data)+31
    check(at < heap+2*(1 << 20), "edge fixture overlap")
    # One allocated cluster with a complete signature, one mirrored conflict.
    occupy(image, [5000, 5003, 5010, 5100])
    occupy(image, [5000, 5003, 5010, 5100, 5020], one_copy=True)
    writes.extend([(heap+5000*512, thumbnail), (heap+5020*512, thumbnail),
                   (heap+5003*512-4, good), (heap+5010*512-3, good[:3]), (heap+5011*512, good[3:])])
    cut = archive()[:-1]
    writes.append((heap+5100*512-len(cut), cut))
    final = image.stat().st_size-len(good)
    writes.append((final, good))
    expected.append((final, "png", good))
    insert(image, writes)
    return image, expected, len(damaged)+1


def pressure(root):
    image, heap = clean(root, "alternating")
    occupy(image, range(128,8192,2))
    insert(image, [(heap+i*512,jpeg_bytes()) for i in range(128,192)])
    yield "alternating", image, False, 32
    image, heap = clean(root, "dense")
    insert(image, [(heap+65536,(b"PK\x03\x04"+bytes(10)+b"PK\x05\x06"+bytes(20))*20000),
                   (heap+(1<<20),(png_bytes()[:8]+bytes(26))*15000),
                   (heap+(2<<20),(b"\xff\xd8\xff\x00"+bytes(4))*100)])
    yield "dense", image, False, 0
    yield "hits", HISTORY/"package-gate/fat32-raw/fixture/fat32-carving.img", False, 4
    yield "fragments", fragments(root)[0], True, 2
