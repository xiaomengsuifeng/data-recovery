"""Compare ZIP preview metadata costs with a frozen local preview.py snapshot.

Run only with a trusted baseline source file. Large-directory rejection is an
intentional behavior change, while documents within the budget must match.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import io
import json
from pathlib import Path
import platform
import statistics
import sys
import time
import tracemalloc
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from recovery_core import preview
from recovery_core.common import RecoveryError


def document(count):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as archive:
        for index in range(count):
            name = f'ignored/{index}.txt' if index else 'word/document.xml'
            info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            archive.writestr(info, b'' if index else b'<p>readable text</p>')
    return output.getvalue()


def outcome(describe, data):
    try:
        return {'status': 'preview', 'result': describe(data, 'test.docx')}
    except RecoveryError as exc:
        return {'status': 'rejected', 'message': str(exc)}


def measured(describe, data, repeats):
    expected = outcome(describe, data)
    samples = []
    for _ in range(repeats):
        gc.collect()
        started = time.perf_counter()
        result = outcome(describe, data)
        samples.append(time.perf_counter() - started)
        if result != expected:
            raise RuntimeError('Repeated preview outcome changed')
    gc.collect()
    tracemalloc.start()
    try:
        result = outcome(describe, data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    if result != expected:
        raise RuntimeError('Traced preview outcome changed')
    return dict(outcome=expected, seconds=samples, median_seconds=statistics.median(samples),
                peak_traced_bytes=peak)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error('Repetition count must be between 1 and 20')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    source = args.baseline_file.read_bytes()
    namespace = {'__name__': 'recovery_core._preview_baseline', '__package__': 'recovery_core'}
    exec(compile(source, str(args.baseline_file), 'exec'), namespace)
    results = []
    for count in (1, preview.MAX_PREVIEW_ZIP_ENTRIES, 100001):
        data = document(count)
        baseline = measured(namespace['describe'], data, args.repeats)
        current = measured(preview.describe, data, args.repeats)
        if baseline['outcome']['result']['text'] != 'readable text':
            raise RuntimeError('Baseline failed to preview the fixture')
        if count <= preview.MAX_PREVIEW_ZIP_ENTRIES:
            if baseline['outcome'] != current['outcome']:
                raise RuntimeError('Preview within budget changed')
        elif current['outcome']['status'] != 'rejected':
            raise RuntimeError('Oversized directory was not rejected')
        row = dict(entries=count, zip_bytes=len(data), input_sha256=hashlib.sha256(data).hexdigest(),
                   baseline=baseline, current=current)
        results.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    paths = ['src/recovery_core/preview.py', 'tools/benchmark_preview_zip.py']
    report = dict(python=sys.version, platform=platform.platform(), repeats=args.repeats,
                  baseline_path=str(args.baseline_file.resolve()),
                  baseline_sha256=hashlib.sha256(source).hexdigest(),
                  scope='In-memory ZIP metadata and text preview; excludes fixture construction, '
                        'recovery I/O and Qt. Tracemalloc measures Python allocations, not process memory.',
                  sources={path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths},
                  results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
