"""Generate independent originals on the host; this module never accesses a device."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib


def png(seed: bytes) -> bytes:
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    pixels = b''.join(b'\0' + bytes((seed[(x + y) % len(seed)] + x) % 256 for x in range(64 * 3)) for y in range(48))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, 48, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def prepare(output: Path, *, docx: Path | None = None, xlsx: Path | None = None,
            fat32: bool = False) -> dict:
    output = output.absolute()
    if type(fat32) is not bool:
        raise ValueError('The FAT32 fixture profile must be explicitly enabled or disabled.')
    if output.exists() or not output.parent.is_dir():
        raise ValueError('Originals output must be new with an existing parent.')
    seed = secrets.token_bytes(64)
    samples = {
        'Samples/empty.txt': b'',
        'Samples/中文说明.txt': ('USB 删除恢复验收 ' + seed.hex() + '\n').encode('utf-8'),
        'Samples/长文本.txt': (('USB 长文本 ' + seed.hex() + '\n') * 512).encode('utf-8'),
        'Samples/random-512KiB.bin': secrets.token_bytes(512 * 1024),
        'Samples/photo.png': png(seed),
        'Samples/deleted-folder/inside.txt': secrets.token_bytes(8192).hex().encode('ascii'),
        'Samples/deleted-folder/图片.png': png(seed[::-1]),
        'Samples/长目录名字-恢复验收/很长的中文文件名-验证名称和目录-' + 'abcd' * 20 + '.txt': seed.hex().encode('ascii'),
    }
    if fat32:
        # Force long-name entries for the positive name checks, then exercise
        # deletion of a real 8.3 name separately without inventing its initial.
        for old, new in (('Samples/empty.txt', 'Samples/empty-file.txt'),
                         ('Samples/photo.png', 'Samples/photo-image.png'),
                         ('Samples/deleted-folder/inside.txt', 'Samples/deleted-folder/inside-file.txt')):
            samples[new] = samples.pop(old)
        samples['Samples/SHORT.TXT'] = ('FAT32 short-name content ' + seed.hex()).encode('ascii')
    for suffix, original in (('docx', docx), ('xlsx', xlsx)):
        if original is not None:
            if not original.is_file() or original.is_symlink() or not 0 < original.stat().st_size <= 64 * 1024 * 1024:
                raise ValueError('Office original must be a regular file of 1..64 MiB.')
            # Check independent input before any device can be formatted. This
            # is a fixture sanity check, not the recovery engine's parser.
            main, expected_root = (
                ('word/document.xml', '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document')
                if suffix == 'docx' else
                ('xl/workbook.xml', '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}workbook'))
            try:
                with zipfile.ZipFile(original) as archive:
                    entries = archive.infolist()
                    names = [item.filename for item in entries]
                    if (len(entries) > 4096 or len(set(names)) != len(names)
                            or sum(item.file_size for item in entries) > 128 * 1024 * 1024
                            or any(item.flag_bits & 1 for item in entries)
                            or not {'[Content_Types].xml', '_rels/.rels', main} <= set(names)
                            or archive.getinfo(main).file_size > 8 * 1024 * 1024
                            or archive.testzip() is not None
                            or ET.fromstring(archive.read(main)).tag != expected_root):
                        raise ValueError('Office original is not the requested ordinary document type.')
            except (OSError, zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, NotImplementedError) as exc:
                raise ValueError('Invalid Office original.') from exc
            samples['Samples/Office/独立文档.' + suffix] = original.read_bytes()
    output.mkdir()
    records = []
    for name, data in samples.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as stream:
            stream.write(data)
        records.append(dict(original_path='/' + name, size=len(data), sha256=hashlib.sha256(data).hexdigest()))
    if fat32:
        large_name = 'Samples/large-independent-64MiB.bin'
        digest = hashlib.sha256()
        with (output / large_name).open('xb') as stream:
            for _ in range(64):
                chunk = secrets.token_bytes(1024 * 1024)
                stream.write(chunk)
                digest.update(chunk)
        records.append(dict(original_path='/' + large_name, size=64 * 1024 * 1024,
                            sha256=digest.hexdigest()))
        for record in records:
            record['path_expectation'] = ('unknown_short_initial' if record['original_path'] == '/Samples/SHORT.TXT'
                                          else 'original_path')
    manifest = dict(schema_version=1, files=records)
    if fat32:
        manifest['fixture_profile'] = 'fat32-deletion-v1'
    with (output / 'reference.manifest.json').open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--docx', type=Path)
    parser.add_argument('--xlsx', type=Path)
    parser.add_argument('--fat32', action='store_true',
                        help='Add FAT32 long/short-name evidence and an independent 64 MiB file.')
    args = parser.parse_args()
    print(json.dumps({'targets': len(prepare(args.output, docx=args.docx, xlsx=args.xlsx, fat32=args.fat32)['files'])}))
