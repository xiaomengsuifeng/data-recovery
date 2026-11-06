"""Compare PNG fragment search with its frozen whole-volume implementation.

Use deterministic virtual image bytes; compare candidates, remaining budgets
and every source read as well as timing. This is not a physical I/O benchmark.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import platform
import struct
import subprocess
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import png_fragments
from recovery_core.carving import Geometry, SIGNATURE
from benchmark_scan_hotspots import measure


class VirtualImage:
    def __init__(self, segments):
        self.segments = segments
        self.position = self.reads = self.read_bytes = 0
        self.trace = hashlib.sha256()

    def seek(self, offset):
        self.position = offset

    def read(self, length):
        data = bytearray(length)
        for start, payload in self.segments:
            lower = max(start, self.position)
            upper = min(start + len(payload), self.position + length)
            if lower < upper:
                data[lower - self.position:upper - self.position] = payload[lower - start:upper - start]
        self.trace.update(struct.pack('<QQ', self.position, length))
        self.trace.update(data)
        self.position += length
        self.reads += 1
        self.read_bytes += length
        return bytes(data)


def chunk(kind, data=b''):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default='0cf75f5ea87d2f35c2734967f9509701a17a601e')
    parser.add_argument('--bitmap-kib', type=int, default=256)
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if not 64 <= args.bitmap_kib <= 8192 or not 1 <= args.repeats <= 20:
        parser.error('Bitmap must be 64..8192 KiB and repetitions 1..20')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    commit = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', args.baseline + '^{commit}'],
        cwd=ROOT, encoding='utf-8').strip()
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/png_fragments.py'], cwd=ROOT)
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'reconstruct')
    namespace = dict(vars(png_fragments))
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:png_fragments.py', 'exec'), namespace)
    baseline = namespace['reconstruct']
    size = args.bitmap_kib * 1024
    volume = Geometry(1536, 4096, size * 8 - 3)
    cluster = volume.cluster_count // 2
    start = volume.start + cluster * volume.cluster_size
    tail = start + 4 * volume.cluster_size
    header = SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
    prefix = header + chunk(b'tEXt', b'k\0' + b'x' * (volume.cluster_size - len(header) - 14))
    suffix = chunk(b'IDAT', zlib.compress(b'\0\x10\x20\x30')) + chunk(b'IEND')
    expected_hash = hashlib.sha256(prefix + suffix).hexdigest()
    patterns = {'free': b'\0', 'allocated': b'\xff', 'sparse': bytes(511) + b'\x80',
                'mixed': bytes(range(256)), 'alternating': b'\x55'}
    results = []
    for name, pattern in patterns.items():
        bitmap = bytearray((pattern * ((size + len(pattern) - 1) // len(pattern)))[:size])
        for free in (cluster, cluster + 4):
            bitmap[free // 8] &= ~(1 << (free % 8))
        bitmap = bytes(bitmap)
        stop = cluster + 1
        while stop < volume.cluster_count and not bitmap[stop // 8] & (1 << (stop % 8)):
            stop += 1
        run_end = volume.start + stop * volume.cluster_size
        for recoverable in (False, True):
            segments = [(start, prefix if recoverable else header)]
            if recoverable:
                segments.append((tail, suffix))

            def run(function):
                stream = VirtualImage(segments)
                budget = [64 * 1024 * 1024]
                outcome = function(stream, start, run_end, volume, bitmap, budget)
                if bool(outcome[0]) != recoverable or (recoverable and outcome[0][0]['sha256'] != expected_hash):
                    raise RuntimeError('Unexpected reconstruction result')
                return outcome, budget[0], stream.reads, stream.read_bytes, stream.trace.hexdigest()

            row = measure({'baseline': lambda: run(baseline),
                           'current': lambda: run(png_fragments.reconstruct)}, args.repeats)
            row.update(pattern=name, recoverable=recoverable, bitmap_bytes=size,
                       volume_bytes=volume.end - volume.start, cluster_size=volume.cluster_size,
                       candidates_budget_and_reads_identical=True)
            results.append(row)
            print(json.dumps(row), flush=True)
    paths = ['src/recovery_core/png_fragments.py', 'src/recovery_core/carving.py',
             'tools/benchmark_png_search.py', 'tools/benchmark_scan_hotspots.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_png_sha256=hashlib.sha256(source).hexdigest(), repeats=args.repeats,
                  scope='In-memory reconstruction only; no physical I/O, full-scan speed or recovery-rate claim',
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
                  results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
