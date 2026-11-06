#!/usr/bin/env python3
"""Compare trusted baseline/current search and bulk selection in actual Qt windows."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import platform
import statistics
import sys
import time

from benchmark_desktop_responsiveness import (ROOT, baseline_window, load_timing,
                                              result_window, visible_ids)
from PySide6 import __version__ as qt_version
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QApplication


def candidates(count):
    items = []
    for number in range(count):
        prefix, extension = ('Straße', 'txt') if number % 4 < 2 else ('图片😀', 'JPG')
        groups = ['恢复目录', 'half' if number % 2 == 0 else 'other']
        groups.append('keep' if number % 100 else 'sparse')
        groups.extend((f'第{number % 23}组', f'{prefix}{number:08d}.{extension}'))
        items.append(dict(id=f'{number:024x}', kind='file', inode=f'{number}-128-1',
                          size=(1 << 53) + number, original_path='/' + '/'.join(groups),
                          observed_path=f'/observed/{number}', recovery_method='ntfs_metadata',
                          warnings=[], path_evidence='metadata'))
    return items


def expected_ids(items, query='', kind='全部类型'):
    """Independent fixture oracle; unique names avoid history-dependent sort ties."""
    query = query.casefold().strip()
    matched = [item for item in items
               if query in item['original_path'].casefold()
               and (kind == '全部类型' or (kind == '文档') == item['original_path'].endswith('.txt'))]
    return [item['id'] for item in sorted(matched, key=lambda item:
            PureWindowsPath(item['original_path']).name.casefold().encode('utf-16-be'))]


def configure(app, window, query, kind='全部类型'):
    with QSignalBlocker(window.search), QSignalBlocker(window.kind):
        window.search.setText(query)
        window.kind.setCurrentText(kind)
    started = time.perf_counter()
    window.filter_changed()
    app.processEvents()
    return time.perf_counter() - started


def measure(app, window_type, items):
    with result_window(app, window_type) as (window, errors):
        load_timing(app, window, errors, items)
        metrics, visible = {}, {}
        search_steps = (
            ('half', 'half', '全部类型'),
            ('keep', 'half/keep', '全部类型'),
            ('group', 'half/keep/第1组', '全部类型'),
            ('casefold', 'half/keep/第1组/STRASSE', '全部类型'),
            ('type', 'half/keep/第1组/straße', '文档'),
            ('zero', 'half/keep/第1组/straße-absent', '文档'),
            ('zero_narrower', 'half/keep/第1组/straße-absent-more', '文档'),
            ('backspace', 'half/keep', '文档'),
            ('expand_type', 'half/keep', '全部类型'),
            ('clear', '', '全部类型'),
        )
        for name, query, kind in search_steps:
            metrics[f'filter_{name}_seconds'] = configure(app, window, query, kind)
            expected = expected_ids(items, query, kind)
            assert visible_ids(window) == expected, name
            visible[f'filter_{name}'] = len(expected)
        metrics['narrowing_sequence_seconds'] = sum(metrics[f'filter_{name}_seconds']
                                                  for name, _, _ in search_steps[:7])
        notifications = []
        window.model.selection_changed.connect(lambda: notifications.append(True))
        for name, query in (('all', ''), ('near_all', 'keep'), ('half', 'half'),
                            ('sparse', 'sparse'), ('empty', 'absent')):
            configure(app, window, query)
            expected = set(expected_ids(items, query))
            window.model.clear_checked()
            hidden = next((row for row, item in enumerate(window.model.items)
                           if item['id'] not in expected), None)
            if hidden is not None:
                window.model.set_checked_rows((hidden,))
                expected.add(window.model.items[hidden]['id'])
            current = None
            if window.proxy.rowCount():
                window.table.setCurrentIndex(window.proxy.index(0, 1))
                current = window.current_item()['id']
            notifications.clear()
            started = time.perf_counter()
            window.select_visible()
            app.processEvents()
            metrics[f'select_{name}_seconds'] = time.perf_counter() - started
            assert window.model.checked == expected, name
            assert window.model.checked_size == sum(item['size'] for item in items if item['id'] in expected), name
            assert len(notifications) == bool(window.proxy.rowCount()), name
            assert current is None or window.current_item()['id'] == current, name
            assert visible_ids(window) == expected_ids(items, query), name
            visible[f'select_{name}'] = window.proxy.rowCount()
        assert window.model.items == items
        assert not errors, errors
        return dict(metrics=metrics, visible=visible)


def source_hashes(baseline_dir):
    paths = list((ROOT / 'src/recovery_desktop').glob('*.py'))
    paths += list(baseline_dir.glob('*.py'))
    paths += [Path(__file__), ROOT / 'tools/benchmark_desktop_responsiveness.py']
    return {str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-dir', type=Path, required=True,
                        help='Trusted saved recovery_desktop directory; its Python files will be executed')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 10000, 100000])
    parser.add_argument('--repeat', type=int, default=3)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists; use a new evidence path')
    if args.repeat < 1 or any(not 1 <= count <= 100000 for count in args.counts):
        parser.error('Use positive repeats and candidate counts between 1 and 100000')
    before = source_hashes(args.baseline_dir)
    old = baseline_window(args.baseline_dir)
    from recovery_desktop.app import RecoveryWindow
    app = QApplication.instance() or QApplication([])
    result = dict(python=sys.version, platform=platform.platform(), qt=qt_version,
                  qt_platform=app.platformName(), repeat=args.repeat,
                  scope='Synthetic Unicode candidates in actual Qt windows; no physical media. '
                        'Filter timings include immediate application and pending UI events, not debounce wait.',
                  source_hashes=before, measurements=[])
    for count in args.counts:
        items = candidates(count)
        samples = dict(baseline=[], current=[])
        for repeat in range(args.repeat):
            versions = [('baseline', old), ('current', RecoveryWindow)]
            if repeat % 2:
                versions.reverse()
            for label, window_type in versions:
                sample = measure(app, window_type, items)
                samples[label].append(sample)
                print(json.dumps(dict(count=count, repeat=repeat, version=label, **sample),
                                 ensure_ascii=True), flush=True)
        assert samples['baseline'][0]['visible'] == samples['current'][0]['visible']
        medians = {label: {key: statistics.median(sample['metrics'][key] for sample in values)
                           for key in values[0]['metrics']} for label, values in samples.items()}
        result['measurements'].append(dict(count=count, samples=samples, medians=medians))
    assert source_hashes(args.baseline_dir) == before, 'Sources changed while running the benchmark'
    result.update(status='passed', source_unchanged=True)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
