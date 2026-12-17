"""Synthetic PNG, JPEG and OOXML inputs for the Rust recovery checks."""
import random
import struct
import zlib


def chunk(kind, data=b""):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(*, width=4, height=3, depth=8, colour=2, payload=None):
    header = struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, 0)
    raw = b"\0\x20\x80\xc0\xff\x00\x10\x30\x90\xee\x01\x02\x03" * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", payload or zlib.compress(raw)) + chunk(b"IEND")


def original(seed=1):
    rng = random.Random(seed)
    pixels = b''.join(b'\0' + rng.randbytes(16 * 3) for _ in range(16))
    return png(width=16, height=16, payload=zlib.compress(pixels))


def segment(marker, payload):
    return bytes((255, marker)) + struct.pack(">H", len(payload) + 2) + payload


def qt_jpeg(progressive=False):
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QImage, QImageWriter
    rng = random.Random(619)
    image = QImage(96, 80, QImage.Format.Format_RGB32)
    for y in range(image.height()):
        for x in range(image.width()):
            image.setPixel(x, y, 0xff000000 | rng.randrange(1 << 24))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buffer, b"jpeg")
    writer.setQuality(88)
    writer.setProgressiveScanWrite(progressive)
    if not writer.write(image):
        raise AssertionError(writer.errorString())
    return bytes(data)


TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"


def parts(kind="docx", *, main=None, strict=False):
    main = main or ("word/document.xml" if kind == "docx" else "xl/workbook.xml")
    mime = DOCX if kind == "docx" else XLSX
    vocabulary = "wordprocessingml" if kind == "docx" else "spreadsheetml"
    root = "document" if kind == "docx" else "workbook"
    ns = (f"http://purl.oclc.org/ooxml/{vocabulary}/main" if strict
          else f"http://schemas.openxmlformats.org/{vocabulary}/2006/main")
    relationship = "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument" if strict else OFFICE
    return [
        ("[Content_Types].xml", (f'<Types xmlns="{TYPES}"><Default Extension="rels" '
         f'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
         f'<Default Extension="xml" ContentType="application/xml"/>'
         f'<Default Extension="bin" ContentType="application/octet-stream"/>'
         f'<Override PartName="/{main}" ContentType="{mime}"/></Types>').encode()),
        ("_rels/.rels", (f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" '
         f'Type="{relationship}" Target="{main}"/></Relationships>').encode()),
        (main, f'<m:{root} xmlns:m="{ns}"><m:body>independent test</m:body></m:{root}>'.encode()),
    ]


def archive(items=None, *, kind="docx", method=0, descriptor=None, comment=b"", extra=b"",
            central_order=None, payload_transform=None):
    """Independent ZIP writer: also permits deliberately invalid layouts."""
    local, central = bytearray(), []
    for name, body in items if items is not None else parts(kind):
        raw = name.encode("utf-8")
        flags = 0x800 | (8 if descriptor is not None else 0)
        crc = zlib.crc32(body)
        if method == 8:
            compressor = zlib.compressobj(wbits=-15)
            payload = compressor.compress(body) + compressor.flush()
        else:
            payload = body
        if payload_transform is not None:
            payload = payload_transform(payload)
        sizes = (crc, len(payload), len(body))
        offset = len(local)
        local.extend(struct.pack("<4s5H3I2H", b"PK\x03\x04", 20, flags, method, 0, 0,
                                 *(sizes if descriptor is None else (0, 0, 0)), len(raw), len(extra)))
        local.extend(raw + extra + payload)
        if descriptor is not None:
            local.extend((b"PK\x07\x08" if descriptor else b"") + struct.pack("<III", *sizes))
        central.append(struct.pack("<4s6H3I5H2I", b"PK\x01\x02", 20, 20, flags, method, 0, 0,
                                   *sizes, len(raw), len(extra), 0, 0, 0, 0, offset) + raw + extra)
    if central_order is not None:
        central = [central[index] for index in central_order]
    directory = b"".join(central)
    end = struct.pack("<4s4H2IH", b"PK\x05\x06", 0, 0, len(central), len(central),
                      len(directory), len(local), len(comment))
    return bytes(local) + directory + end + comment


def changed(data, offset, value, fmt="<I"):
    data = bytearray(data)
    struct.pack_into(fmt, data, offset, value)
    return bytes(data)


def overlapping_archives():
    """Two valid interpretations can share an unknown-length stored header."""
    prefix = archive([('prefix.txt', b'prefix')])
    cd = prefix.index(b'PK\x01\x02')
    eocd = prefix.index(b'PK\x05\x06')
    prefix_local, prefix_central = prefix[:cd], prefix[cd:eocd]
    start = len(prefix_local)
    name = b'payload.bin'
    header_size = 30 + len(name)

    def central(payload):
        crc, size = zlib.crc32(payload), len(payload)
        return struct.pack('<4s6H3I5H2I', b'PK\x01\x02', 20, 20, 0x808,
                           0, 0, 0, crc, size, size, len(name), 0, 0, 0, 0, 0, start) + name

    def descriptor(payload):
        return b'PK\x07\x08' + struct.pack('<III', zlib.crc32(payload), len(payload), len(payload))

    def end(directory, offset):
        return struct.pack('<4s4H2IH', b'PK\x05\x06', 0, 0, 2, 2, len(directory), offset, 0)

    short = b'A'
    directory = prefix_central + central(short)
    cd_start = start + header_size + len(short) + len(descriptor(short))
    body = short + descriptor(short) + directory + end(directory, cd_start) + b'Z'
    inner = archive([('payload.bin', body)] + parts(), descriptor=True)
    yield 'inner extends beyond outer', prefix_local + inner, start, inner, cd_start + len(directory)

    inner = archive([('payload.bin', short)] + parts(), descriptor=True)
    outer_body = inner[header_size:]
    directory = prefix_central + central(outer_body)
    locals_ = prefix_local + inner + descriptor(outer_body)
    outer = locals_ + directory + end(directory, len(locals_))
    yield 'inner contained in outer', outer, start, inner, len(locals_) + len(directory)
