"""Compare historical-path and bounded bitmap CPU costs with a Git baseline.

No device or recovery-rate measurement: inputs are deterministic in-memory
metadata/bitmaps. Index construction is included in the current path timings.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import ntfs_log
from recovery_core.carving import Geometry, free_runs, free_runs_in_range


def load_path_baseline(revision):
    commit = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}'],
        cwd=ROOT, encoding='utf-8').strip()
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/ntfs_log.py'], cwd=ROOT)
    tree = ast.parse(source)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'original_path')
    namespace = dict(vars(ntfs_log))
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:ntfs_log.py', 'exec'), namespace)
    return namespace['original_path'], commit, hashlib.sha256(source).hexdigest()


def measure(operations, repeats):
    samples = {name: [] for name in operations}
    expected = None
    for repeat in range(repeats):
        order = tuple(operations) if repeat % 2 == 0 else tuple(reversed(operations))
        for name in order:
            started = perf_counter()
            result = operations[name]()
            samples[name].append(perf_counter() - started)
            if expected is not None and result != expected:
                raise RuntimeError(f'Baseline/current results differ: {name}')
            expected = result
    medians = {name: median(values) for name, values in samples.items()}
    return dict(results_identical=True, median_seconds=medians, samples_seconds=samples,
                baseline_over_current=medians['baseline'] / medians['current'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default='5a0eafe')
    parser.add_argument('--directories', type=int, default=5000)
    parser.add_argument('--files', type=int, default=1000)
    parser.add_argument('--bitmap-kib', type=int, default=1024)
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if (not 1 <= args.directories <= 60000 or not 1 <= args.files <= 10000
            or not 64 <= args.bitmap_kib <= 65536 or not 1 <= args.repeats <= 20):
        parser.error('Invalid metadata, bitmap or repetition count')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    baseline_path, commit, baseline_hash = load_path_baseline(args.baseline)
    current = {5: (7, True, True, frozenset())}
    for index in range(args.directories):
        current[10 + index] = (2, True, True, frozenset(((5 | 7 << 48, f'dir-{index}'),)))
    states = [ntfs_log.History(100000 + index, 1, False, index, index, [],
                              frozenset((((10 + index % args.directories) | 2 << 48, f'file-{index}'),)))
              for index in range(args.files)]

    def current_paths():
        choices = ntfs_log._directory_choices(states, current)
        return [ntfs_log.original_path(state, choices, current) for state in states]

    path_result = measure({'baseline': lambda: [baseline_path(state, states, current) for state in states],
                           'current': current_paths}, args.repeats)
    path_result.update(case='historical_paths', directories=args.directories, files=args.files,
                       index_build_included=True)
    print(json.dumps(path_result), flush=True)
    results = [path_result]
    size = args.bitmap_kib * 1024
    cases = {'all_free': bytes(size), 'all_allocated': b'\xff' * size,
             'sparse_allocated': (bytes(511) + b'\x80') * (size // 512),
             'mixed': bytes(range(256)) * (size // 256)}
    for case, bitmap in cases.items():
        volume = Geometry(1536, 4096, len(bitmap) * 8 - 3)
        center = volume.start + (volume.cluster_count // 2) * volume.cluster_size
        start, end = center - 4 * 1024 * 1024, center + 12 * 1024 * 1024

        def full_volume():
            return [(max(a, start), min(b, end)) for a, b in free_runs(bitmap, volume)
                    if max(a, start) < min(b, end)]

        row = measure({'baseline': full_volume,
                       'current': lambda: list(free_runs_in_range(bitmap, volume, start, end))}, args.repeats)
        row.update(case='bitmap_window_' + case, bitmap_bytes=len(bitmap),
                   volume_bytes=volume.end - volume.start, search_bytes=end - start)
        results.append(row)
        print(json.dumps(row), flush=True)
    sources = ['src/recovery_core/ntfs_log.py', 'src/recovery_core/carving.py', 'src/recovery_core/jpeg.py',
               'tools/benchmark_scan_hotspots.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_ntfs_log_sha256=baseline_hash, repeats=args.repeats,
                  scope='In-memory metadata/bitmap CPU cost; no physical I/O, full-scan speed or recovery-rate claim',
                  sources={name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sources},
                  results=results)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
