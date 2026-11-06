"""Compare NTFS historical extent grouping with a frozen Git implementation.

Measures deterministic in-memory bitmap work, not disk I/O or recovery rate.
Each timing sample must return exactly the same extent groups as the baseline.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import ntfs_log
from recovery_core.carving import Geometry
from benchmark_scan_hotspots import measure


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
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/ntfs_log.py'], cwd=ROOT)
    function = next(node for node in ast.parse(source).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'available_ranges')
    namespace = dict(vars(ntfs_log))
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:ntfs_log.py', 'exec'), namespace)
    baseline = namespace['available_ranges']

    volume = Geometry(1048576, 4096, 131073)
    required = (volume.cluster_count + 7) // 8
    patterns = {'all_free': b'\0', 'all_allocated': b'\xff',
                'sparse_allocated': bytes(511) + b'\x80',
                'mixed': bytes(range(256)), 'alternating': b'\x55'}
    layouts = {
        'contiguous': ([(0, 1, 65536)], 256 * 1024 * 1024),
        'fragmented': ([(index * 2048, 1 + (31 - index) * 4096, 2048) for index in range(32)],
                       256 * 1024 * 1024 - 37),
    }
    results = []
    for layout, (mapping, initialized) in layouts.items():
        for name, pattern in patterns.items():
            bitmap = (pattern * ((required + len(pattern) - 1) // len(pattern)))[:required]
            inputs = (mapping, 256 * 1024 * 1024, initialized, volume, bitmap)
            row = measure({'baseline': lambda: baseline(*inputs),
                           'current': lambda: ntfs_log.available_ranges(*inputs)}, args.repeats)
            row.update(layout=layout, pattern=name, file_bytes=inputs[1], initialized_bytes=initialized,
                       mappings=len(mapping), bitmap_bytes=len(bitmap))
            results.append(row)
            print(json.dumps(row), flush=True)
    paths = ['src/recovery_core/ntfs_log.py', 'src/recovery_core/carving.py',
             'tools/benchmark_log_ranges.py', 'tools/benchmark_scan_hotspots.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_ntfs_log_sha256=hashlib.sha256(source).hexdigest(), repeats=args.repeats,
                  scope='In-memory extent grouping only; no physical I/O or recovery-rate measurement',
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
                  results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
