"""Independent FAT32 content-only fixture, built without recovery imports.

This models bytes in free/allocated clusters, not an operating-system deletion.
The empty root directory contains no file names or records for any payload.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import struct
from xml.sax.saxutils import escape
import zipfile
import zlib


CLUSTER_COUNT = 65536
RESERVED_SECTORS = 32
SCAN_BOUNDARY = 1024 * 1024
TEXT = "独立 FAT32 内容恢复验证：文档没有目录记录。"


def png_bytes():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    pixels = b''.join(b'\0' + bytes(value for x in range(16)
                                   for value in (x * 13, y * 19, (x + y) * 7)) for y in range(12))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 12, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def jpeg_bytes():
    """16x8 grayscale baseline image: two DC=0/AC=EOB blocks, no encoder dependency."""
    def segment(marker, data):
        return bytes((255, marker)) + struct.pack('>H', len(data) + 2) + data
    counts = bytes([1]) + bytes(15)
    return (b'\xff\xd8' + segment(0xdb, b'\0' + bytes([1]) * 64)
            + segment(0xc0, b'\x08\0\x08\0\x10\x01\x01\x11\0')
            + segment(0xc4, b'\0' + counts + b'\0' + b'\x10' + counts + b'\0')
            + segment(0xda, b'\x01\x01\0\0\x3f\0') + b'\x0f\xff\xd9')


def office_bytes(kind):
    if kind not in ('docx', 'xlsx'):
        raise ValueError('Expected docx or xlsx')
    ct = 'http://schemas.openxmlformats.org/package/2006/content-types'
    rel = 'http://schemas.openxmlformats.org/package/2006/relationships'
    office = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    text = escape(TEXT + ' ' + kind.upper())
    main = 'word/document.xml' if kind == 'docx' else 'xl/workbook.xml'
    mime = ('wordprocessingml.document' if kind == 'docx' else 'spreadsheetml.sheet')
    types = (f'<Types xmlns="{ct}"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="xml" ContentType="application/xml"/>'
             f'<Override PartName="/{main}" ContentType="application/vnd.openxmlformats-officedocument.{mime}.main+xml"/>')
    if kind == 'xlsx':
        types += ('<Override PartName="/xl/worksheets/sheet1.xml" '
                  'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    entries = {'[Content_Types].xml': types + '</Types>',
               '_rels/.rels': f'<Relationships xmlns="{rel}"><Relationship Id="r1" '
               f'Type="{office}officeDocument" Target="{main}"/></Relationships>'}
    if kind == 'docx':
        entries[main] = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    else:
        spreadsheet = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        entries[main] = (f'<workbook xmlns="{spreadsheet}" xmlns:r="{office[:-1]}"><sheets>'
                         '<sheet name="内容" sheetId="1" r:id="r1"/></sheets></workbook>')
        entries['xl/_rels/workbook.xml.rels'] = (f'<Relationships xmlns="{rel}"><Relationship Id="r1" '
                                               f'Type="{office}worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        entries['xl/worksheets/sheet1.xml'] = (f'<worksheet xmlns="{spreadsheet}"><sheetData><row r="1">'
                                             f'<c r="A1" t="inlineStr"><is><t>{text}</t></is></c></row></sheetData></worksheet>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as archive:
        for name, value in entries.items():
            info = zipfile.ZipInfo(name, (2026, 10, 27, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, value.encode('utf-8'))
    return output.getvalue()


def create_fixture(directory, *, offset=0, sector_size=512, active_fat=None):
    if type(offset) is not int or not 0 <= offset <= 2048:
        raise ValueError('Invalid synthetic partition offset')
    if type(sector_size) is not int or sector_size not in (512, 4096):
        raise ValueError('Expected 512 or 4096 bytes per sector')
    if active_fat is not None and (type(active_fat) is not int or active_fat not in (0, 1)):
        raise ValueError('Expected mirrored FAT or active index 0 or 1')
    directory = Path(directory)
    if not directory.is_absolute():
        directory = directory.absolute()
    if str(directory).startswith(('\\\\', '//')):
        raise ValueError('Only ordinary local output directories are accepted')
    directory.mkdir()
    originals = directory / 'originals'
    originals.mkdir()
    fat_sectors = ((CLUSTER_COUNT + 2) * 4 + sector_size - 1) // sector_size
    data_sector = RESERVED_SECTORS + 2 * fat_sectors
    total_sectors = data_sector + CLUSTER_COUNT
    data_start = (offset + data_sector) * sector_size
    boot = bytearray(sector_size)
    boot[:11] = b'\xeb\x58\x90MSWIN4.1'
    struct.pack_into('<HBHBHHBHHHII', boot, 11, sector_size, 1, RESERVED_SECTORS, 2,
                     0, 0, 0xf8, 0, 63, 255, offset, total_sectors)
    struct.pack_into('<IHHIHH', boot, 36, fat_sectors, 0 if active_fat is None else 0x80 | active_fat, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    struct.pack_into('<I', boot, 67, 0xFACE2026)
    boot[71:90] = b'CONTENTONLYFAT32   '
    boot[510:512] = b'\x55\xaa'
    fsinfo = bytearray(sector_size)
    struct.pack_into('<I', fsinfo, 0, 0x41615252)
    struct.pack_into('<III', fsinfo, 484, 0x61417272, 0xffffffff, 0xffffffff)
    struct.pack_into('<I', fsinfo, 508, 0xaa550000)
    fat = bytearray(fat_sectors * sector_size)
    for cluster, value in ((0, 0x0ffffff8), (1, 0x0fffffff), (2, 0x0fffffff)):
        struct.pack_into('<I', fat, cluster * 4, value)
    payloads = {'png': png_bytes(), 'jpeg': jpeg_bytes(), 'docx': office_bytes('docx'), 'xlsx': office_bytes('xlsx')}
    placements, files, writes = [], [], []

    def place(kind, data, position, expected, allocated=False):
        first = (position - data_start) // sector_size + 2
        last = (position + len(data) - 1 - data_start) // sector_size + 2
        if not 2 <= first <= last < CLUSTER_COUNT + 2:
            raise AssertionError('Fixture placement escapes data region')
        if allocated:
            for cluster in range(first, last + 1):
                struct.pack_into('<I', fat, cluster * 4, 0x0fffffff if cluster == last else cluster + 1)
        writes.append((position, data))
        placements.append(dict(format=kind, image_offset=position, size=len(data),
                               sha256=hashlib.sha256(data).hexdigest(), expected=expected,
                               allocated=allocated, clusters=list(range(first, last + 1))))

    for index, (kind, data) in enumerate(payloads.items(), 1):
        suffix = 'jpg' if kind == 'jpeg' else kind
        name = 'independent.' + suffix
        (originals / name).write_bytes(data)
        files.append(dict(original_path='/Independent/' + name, relative_path=name, format=kind,
                          size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                          text_sample=(TEXT + ' ' + kind.upper()) if kind in ('docx', 'xlsx') else None))
        # The first free run begins after the allocated root cluster. Each
        # signature straddles its default 1 MiB scan-block and cluster boundary.
        overlap = 3 if kind == 'png' else 1 if kind == 'jpeg' else 2
        place(kind, data, data_start + sector_size + index * SCAN_BOUNDARY - overlap, 'match')
        place(kind, data, data_start + (7 + index) * SCAN_BOUNDARY + 17, 'allocated_excluded', True)
        damaged = bytearray(data)
        if kind == 'png':
            damaged[29] ^= 1  # IHDR CRC.
        elif kind == 'jpeg':
            damaged[-1] = 0  # Missing EOI marker.
        else:
            damaged[-18:-16] = b'\x01\0'  # Unsupported ZIP disk number.
        place(kind, bytes(damaged), data_start + (15 + index) * SCAN_BOUNDARY + 31, 'invalid_excluded')
        truncated = data[:len(data) // 2]
        boundary = data_start + (23 + index) * SCAN_BOUNDARY
        place(kind, truncated, boundary - len(truncated), 'truncated_excluded')
        struct.pack_into('<I', fat, ((boundary - data_start) // sector_size + 2) * 4, 0x0fffffff)
    image = directory / 'fat32-carving.img'
    with image.open('xb') as stream:
        stream.truncate((offset + total_sectors) * sector_size)
        if offset:
            mbr = bytearray(512)
            struct.pack_into('<B3sB3sII', mbr, 446, 0, bytes(3), 0x0c, bytes(3), offset, total_sectors)
            mbr[510:512] = b'\x55\xaa'
            stream.write(mbr)
        for sector, data in ((0, boot), (6, boot), (1, fsinfo), (7, fsinfo)):
            stream.seek((offset + sector) * sector_size)
            stream.write(data)
        for table in range(2):
            stream.seek((offset + RESERVED_SECTORS + table * fat_sectors) * sector_size)
            copy = bytearray(fat)
            if active_fat is not None and table != active_fat:
                # Deliberately contradict the active copy: selecting/unioning the
                # wrong FAT loses positives and admits allocated negative copies.
                for placement in placements:
                    if placement['expected'] in ('match', 'allocated_excluded'):
                        value = 0x0fffffff if placement['expected'] == 'match' else 0
                        for cluster in placement['clusters']:
                            struct.pack_into('<I', copy, cluster * 4, value)
            stream.write(copy)
        for position, data in writes:
            stream.seek(position)
            stream.write(data)
    manifest = dict(schema_version=1, kind='synthetic_fat32_content_only', image=image.name,
                    originals='originals', offset=offset, sector_size=sector_size, active_fat=active_fat,
                    data_start=data_start, fat_sectors=fat_sectors, cluster_count=CLUSTER_COUNT,
                    total_sectors=total_sectors, directory_records=0, files=files, placements=placements,
                    limitations=['Synthetic bytes, not a real deletion experiment',
                                 'Contiguous content only; original names and directories are unavailable',
                                 'Does not prove fragmented JPEG, encrypted, overwritten or TRIM recovery'])
    with (directory / 'manifest.json').open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest
