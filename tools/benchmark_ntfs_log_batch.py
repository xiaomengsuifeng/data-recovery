"""Compare repeated independent log extraction with one task-local evidence index.

Synthetic image data uses real serialized MFT and LogFile records, supplied by
an in-memory metadata backend. This measures that workload only, not TSK process
startup, physical-device I/O, whole-image identity hashing or recovery success.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import platform
from statistics import median
import sys
import tempfile
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]

from recovery_core import ntfs_log
from test_ntfs_log_batch import batch_sample


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--count', type=int, default=12)
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if not 12 <= args.count <= 35 or not 1 <= args.repeats <= 20:
        parser.error('Use 12..35 candidates and 1..20 repetitions')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    samples = {'independent': [], 'batch': []}
    with tempfile.TemporaryDirectory(prefix='ntfs-log-batch-', dir=args.output.parent) as temporary:
        image, backend, originals = batch_sample(Path(temporary), args.count)
        image_hash = hashlib.sha256(image.read_bytes()).hexdigest()
        candidates, _ = ntfs_log.scan_log(image, 3, 512, backend=backend)
        expected = {path: hashlib.sha256(value).hexdigest() for path, value in originals.items()}
        if len(candidates) != args.count:
            raise AssertionError('Fixture candidate count differs')
        for iteration in range(args.repeats):
            for name in (('independent', 'batch') if iteration % 2 == 0 else ('batch', 'independent')):
                backend.calls.clear()
                outputs = {}
                start = perf_counter()
                batch = ntfs_log.ExtractionBatch(image, 3, 512, backend=backend) if name == 'batch' else None
                for candidate in candidates:
                    output = io.BytesIO()
                    if batch is None:
                        ntfs_log.extract_log(image, 3, 512, candidate, output, backend=backend)
                    else:
                        batch.extract(candidate, output)
                    outputs[candidate['original_path']] = hashlib.sha256(output.getvalue()).hexdigest()
                elapsed = perf_counter() - start
                if outputs != expected:
                    raise AssertionError('Extraction changed output SHA-256')
                expected_reads = 2 if name == 'batch' else 2 * args.count
                if backend.calls != [0, 2] * (expected_reads // 2):
                    raise AssertionError('Unexpected number or order of metadata reads')
                samples[name].append(dict(seconds=elapsed, metadata_reads=len(backend.calls)))
        if hashlib.sha256(image.read_bytes()).hexdigest() != image_hash:
            raise AssertionError('Benchmark changed source image')
    timing = {name: median(row['seconds'] for row in rows) for name, rows in samples.items()}
    paths = ['src/recovery_core/ntfs_log.py', 'src/recovery_core/service.py',
             'tests/test_ntfs_log.py', 'tests/test_ntfs_log_batch.py', 'tools/benchmark_ntfs_log_batch.py']
    report = dict(status='passed', python=sys.version, platform=platform.platform(), count=args.count,
                  repeats=args.repeats, scope=__doc__, samples=samples, median_seconds=timing,
                  median_speedup=timing['independent'] / timing['batch'], source_unchanged=True,
                  image_sha256=image_hash, identical_output_sha256=expected,
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths})
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: report[key] for key in ('status', 'count', 'median_seconds', 'median_speedup')}))


if __name__ == '__main__':
    main()
