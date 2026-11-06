#!/usr/bin/env python3
"""Compare real desktop scan-result and selection paths against a saved baseline app."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time
import types
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6 import __version__ as qt_version
from PySide6.QtWidgets import QApplication
from recovery_desktop.app import RecoveryWindow
from recovery_desktop.model import CandidateFilter


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def candidates(count):
    return [dict(id=f'{number:024x}', kind='file', inode=f'{number}-128-1', size=number,
                 original_path=f'/Documents/{count-number:08d}.' + ('txt' if number % 2 else 'JPG'),
                 observed_path=f'/observed/{number}.dat') for number in range(count)]


def scan_completion(window, items):
    # Use each version's actual start_scan success callback, including its
    # load_report and initial-filter setup; the backend itself is not invoked.
    window.model.reset([])
    window.search.clear()
    window.kind.setCurrentIndex(0)
    window.initial_search.setText('Documents')
    window.initial_kind.setCurrentText('文档')
    window.source_edit.setText('synthetic.img')
    window.workspace.setText('synthetic-workspace')
    window.partition.clear()
    window.partition.addItem('NTFS', {'filesystem': 'ntfs', 'offset': 0, 'sector_size': 512})
    with patch.object(window, 'run_task') as task:
        window.start_scan()
    assert task.call_count == 1
    completed = task.call_args.args[2]
    report = {'status': 'scanned', 'source': {'path': 'synthetic.img'}, 'candidates': items}
    started = time.perf_counter()
    completed(report)
    elapsed = time.perf_counter() - started
    assert window.report is report and window.model.rowCount() == len(items)
    assert window.proxy.rowCount() == len(items) // 2
    assert window.search.text() == 'Documents' and window.kind.currentText() == '文档'
    return elapsed


def measure(window, items):
    loaded = scan_completion(window, items)
    started = time.perf_counter()
    window.select_visible()
    filtered_selection = time.perf_counter() - started
    expected_filtered = {item['id'] for index, item in enumerate(items) if index % 2}
    assert window.model.checked == expected_filtered
    window.clear_selection()
    window.search.clear()
    window.kind.setCurrentIndex(0)
    assert window.proxy.rowCount() == len(items)
    started = time.perf_counter()
    window.select_visible()
    all_selection = time.perf_counter() - started
    assert window.model.checked == {item['id'] for item in items}
    assert window.model.checked_size == sum(item['size'] for item in items)
    window.clear_selection()
    return {'scan_completion_with_initial_filters_seconds': loaded,
            'select_filtered_seconds': filtered_selection, 'select_all_seconds': all_selection}


def counted_filters(window, count):
    original, calls = CandidateFilter.filterAcceptsRow, []

    def counted(self, row, parent):
        calls.append(row)
        return original(self, row, parent)

    with patch.object(CandidateFilter, 'filterAcceptsRow', counted):
        scan_completion(window, candidates(count))
    return {'candidate_count': count, 'filter_accepts_row_calls': len(calls)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-app', type=Path, required=True,
                        help='Trusted previous app.py exported without changing current src.')
    parser.add_argument('--baseline-ref', default='', help='Provenance label for the saved baseline source.')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--counts', nargs='+', type=int, default=[1000, 10000, 100000])
    parser.add_argument('--repeat', type=int, default=3)
    args = parser.parse_args(argv)
    if args.repeat < 1 or any(count < 1 or count > 100000 for count in args.counts):
        parser.error('Use positive repetitions and candidate counts between 1 and 100000.')
    if not args.baseline_app.is_file() or args.output.exists():
        parser.error('Provide an existing baseline source and a new output file.')

    baseline_path = args.baseline_app.resolve()
    baseline = types.ModuleType('recovery_desktop._benchmark_baseline_app')
    baseline.__package__ = 'recovery_desktop'
    baseline.__file__ = str(baseline_path)
    exec(compile(baseline_path.read_bytes(), str(baseline_path), 'exec'), baseline.__dict__)
    files = {'baseline_app': baseline_path, 'current_app': ROOT / 'src/recovery_desktop/app.py',
             'shared_model': ROOT / 'src/recovery_desktop/model.py', 'benchmark': Path(__file__).resolve()}
    hashes = {name: digest(path) for name, path in files.items()}
    app = QApplication.instance() or QApplication([])
    windows = {'baseline': baseline.RecoveryWindow(), 'current': RecoveryWindow()}
    report = {'python': sys.version, 'platform': platform.platform(), 'qt': qt_version,
              'qt_platform': app.platformName(), 'baseline_ref': args.baseline_ref,
              'source_paths': {name: str(path) for name, path in files.items()},
              'source_sha256': hashes, 'repeat': args.repeat,
              'scope': 'Both real app implementations share the unchanged current model; no disk source or native window is opened.',
              'measurements': []}
    try:
        for count in args.counts:
            items = candidates(count)
            samples = {name: [] for name in windows}
            for repetition in range(args.repeat):
                # Alternate ordering to reduce systematic warm-cache bias.
                order = tuple(windows) if repetition % 2 == 0 else tuple(reversed(windows))
                for name in order:
                    sample = measure(windows[name], items)
                    samples[name].append(sample)
                    print(json.dumps({'count': count, 'run': repetition + 1, 'implementation': name,
                                      'sample': sample}), flush=True)
            report['measurements'].append({'count': count, 'samples': samples, 'medians': {
                name: {key: statistics.median(row[key] for row in values) for key in values[0]}
                for name, values in samples.items()}})
        for window in windows.values():
            window.model.reset([])
        # Count separately so instrumentation does not alter timed samples.
        report['filter_call_counts'] = {name: counted_filters(window, 1000) for name, window in windows.items()}
        report['source_sha256_after'] = {name: digest(path) for name, path in files.items()}
        assert report['source_sha256_after'] == hashes, 'Source changed while measuring'
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    finally:
        for window in windows.values():
            window.close()
        app.processEvents()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
