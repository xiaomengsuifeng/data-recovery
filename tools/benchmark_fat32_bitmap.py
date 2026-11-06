"""Compare FAT32 allocation mapping with a frozen Git implementation.

Inputs are deterministic in-memory FAT tables. Every timing sample must have
identical bitmap bytes and read positions/sizes; physical I/O is not measured.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import replace
import hashlib
from io import BytesIO
import json
from pathlib import Path
import platform
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import filesystems
from benchmark_scan_hotspots import measure


class Source:
    def __init__(self, data):
        self.data = data
        self.reads = []

    def open(self, mode, *, buffering):
        if mode != 'rb' or buffering != 0:
            raise RuntimeError('Expected an unbuffered read-only source')
        self.stream = BytesIO(self.data)
        self.reads = []
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def seek(self, offset):
        return self.stream.seek(offset)

    def read(self, size):
        self.reads.append((self.stream.tell(), size))
        return self.stream.read(size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default='0cf75f5ea87d2f35c2734967f9509701a17a601e')
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error('Repetition count must be between 1 and 20')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    commit = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', args.baseline + '^{commit}'],
        cwd=ROOT, encoding='utf-8').strip()
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/filesystems.py'], cwd=ROOT)
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'fat32_bitmap')
    namespace = dict(vars(filesystems))
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:filesystems.py', 'exec'), namespace)
    baseline = namespace['fat32_bitmap']

    count, sector = 1048579, 512
    fat_sectors = ((count + 2) * 4 + sector - 1) // sector
    heap = 32 + 2 * fat_sectors
    volume = filesystems.Fat32(0, sector, heap + count, 32, fat_sectors,
                              2, heap, sector, count, 2)
    zero = bytes(65536)
    dense = struct.pack('<I', 0x0fffffff) * 16384
    patterns = {'all_free': zero, 'all_allocated': dense,
                'sparse_allocated': zero * 15 + dense,
                'mixed_blocks': zero + dense,
                'alternating_entries': struct.pack('<II', 0, 0x0fffffff),
                'high_bits_only': struct.pack('<I', 0xf0000000)}
    results = []
    for name, pattern in patterns.items():
        payload = (pattern * ((count * 4 + len(pattern) - 1) // len(pattern)))[:count * 4]
        table = b'\xff' * 8 + payload + b'\xff' * (fat_sectors * sector - 8 - len(payload))
        data = bytes(32 * sector) + table * 2
        for mirrored in (False, True):
            selected = replace(volume, mirrored=mirrored, active_fat=1)

            def run(function):
                image = Source(data)
                bitmap = function(image, selected)
                if not image.stream.closed:
                    raise RuntimeError('Source was not closed')
                return bitmap, image.reads

            row = measure({'baseline': lambda: run(baseline),
                           'current': lambda: run(filesystems.fat32_bitmap)}, args.repeats)
            row.update(pattern=name, mirrored=mirrored, clusters=count,
                       metadata_bytes=count * 4 * (2 if mirrored else 1),
                       input_sha256=hashlib.sha256(data).hexdigest())
            results.append(row)
            print(json.dumps(row), flush=True)
    paths = ['src/recovery_core/filesystems.py', 'tools/benchmark_fat32_bitmap.py',
             'tools/benchmark_scan_hotspots.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_filesystems_sha256=hashlib.sha256(source).hexdigest(), repeats=args.repeats,
                  scope='In-memory FAT allocation mapping; no device I/O or recovery-rate measurement',
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
                  results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
