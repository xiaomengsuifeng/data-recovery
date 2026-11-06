#!/usr/bin/env python3
"""Compare trusted local baseline sources with the actual Qt result workflow."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import platform
import statistics
import sys
import time
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6 import __version__ as qt_version
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication


def baseline_window(directory):
    # Explicitly supplied trusted source is executed. The baseline uses its own
    # app, model and worker, so current model changes cannot contaminate it.
    name = '_responsiveness_baseline'
    package = types.ModuleType(name)
    package.__path__ = [str(directory)]
    sys.modules[name] = package
    for child in ('model', 'worker', 'result_proxy', 'app'):
        if child == 'result_proxy' and not (directory / f'{child}.py').exists():
            continue
        spec = importlib.util.spec_from_file_location(f'{name}.{child}', directory / f'{child}.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules[f'{name}.app'].RecoveryWindow


def pump(app, condition, timeout=90):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise RuntimeError('Qt workflow did not complete before deadline')
        app.processEvents()
        time.sleep(.001)
    app.processEvents()


def visible_ids(window):
    return [window.model.items[window.proxy.mapToSource(window.proxy.index(row, 0)).row()]['id']
            for row in range(window.proxy.rowCount())]


def expected_ids(items, column=1, descending=False, *, query='', documents_only=False):
    """Independent fixture oracle: QString code-unit order and exact integer sizes."""
    query = query.casefold().strip()
    visible = [item for item in items if query in item['original_path'].casefold()
               and (not documents_only or PureWindowsPath(item['original_path']).suffix.lower() == '.txt')]
    def key(item):
        if column == 3:
            return item['size']
        return PureWindowsPath(item['original_path']).name.casefold().encode('utf-16-be', errors='surrogatepass')
    return [item['id'] for item in sorted(visible, key=key, reverse=descending)]


@contextmanager
def result_window(app, window_type):
    window = window_type()
    errors = []
    window.show_error = errors.append
    window.show()
    app.processEvents()
    try:
        yield window, errors
    finally:
        if window.worker:
            window.cancel_task()
            pump(app, lambda: window.worker is None)
        window.close()
        window.deleteLater()
        app.processEvents()


def timed_activity(app, action, completed=lambda: True, *, prefix):
    """Time the real public workflow, including event handling after its return."""
    timer = QTimer()
    ticks = []
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
    timer.start()
    started = time.perf_counter()
    ticks.append(started)
    try:
        action()
        returned = time.perf_counter()
        pump(app, completed)
        finished = time.perf_counter()
        ticks.append(finished)
        return {f'{prefix}_seconds': finished-started, f'{prefix}_call_seconds': returned-started,
                f'maximum_{prefix}_event_gap_seconds': max(right-left for left, right in zip(ticks, ticks[1:]))}
    finally:
        timer.stop()


def load_timing(app, window, errors, items, *, prefix='load', query='', kind='全部类型'):
    report = dict(status='scanned', source=dict(path='synthetic.img'), candidates=items)
    measured = timed_activity(app, lambda: window.load_report(Path('synthetic-session'), report, query=query, kind=kind),
                              lambda: window.worker is None and (window.report is report or bool(errors)), prefix=prefix)
    assert not errors, errors
    assert window.model.items == items, 'Loading or filtering changed the full candidate collection'
    assert window.search.text() == query and window.kind.currentText() == kind
    return measured


def measure(app, window_type, items):
    with result_window(app, window_type) as (window, errors):
        measured = load_timing(app, window, errors, items)
        assert visible_ids(window) == expected_ids(items)

        configured = []
        original = window.proxy.configure
        def configure(query, kind):
            configured.append((query, kind))
            return original(query, kind)
        window.proxy.configure = configure
        search_started = time.perf_counter()
        query = '恢复目录'
        for length in range(1, len(query) + 1):
            window.search.setText(query[:length])
            until = time.monotonic() + .02
            pump(app, lambda: time.monotonic() >= until)
        pump(app, lambda: not hasattr(window, 'filter_timer') or not window.filter_timer.isActive())
        search_finished = time.perf_counter()
        assert visible_ids(window) == expected_ids(items, query=query)
        search_count = len(configured)
        window.kind.setCurrentText('文档')
        window.select_visible()
        expected_selected = set(expected_ids(items, documents_only=True))
        selected_size = sum(item['size'] for item in items if item['id'] in expected_selected)
        assert window.model.checked == expected_selected
        assert window.model.checked_size == selected_size
        measured.update(search_burst_seconds=search_finished-search_started,
                        search_configure_calls=search_count, visible=len(items), selected=len(expected_selected))

        # Sort all candidates while retaining an already checked subset. These
        # public table actions follow the same route as clicking each header.
        window.search.clear()
        window.kind.setCurrentText('全部类型')
        pump(app, lambda: not hasattr(window, 'filter_timer') or not window.filter_timer.isActive())
        assert visible_ids(window) == expected_ids(items)
        sort_cases = [('sort_name_descending', 1, Qt.SortOrder.DescendingOrder),
                      ('sort_name_ascending', 1, Qt.SortOrder.AscendingOrder),
                      ('sort_size_descending', 3, Qt.SortOrder.DescendingOrder),
                      ('sort_size_ascending', 3, Qt.SortOrder.AscendingOrder)]
        for prefix, column, direction in sort_cases:
            measured.update(timed_activity(app, lambda: window.table.sortByColumn(column, direction),
                                          lambda: window.worker is None or bool(errors), prefix=prefix))
            assert not errors, errors
            assert visible_ids(window) == expected_ids(items, column, direction == Qt.SortOrder.DescendingOrder)
            assert window.model.checked == expected_selected, 'Sorting changed checked candidate IDs'
            assert window.model.checked_size == selected_size, 'Sorting changed checked byte total'

    # Fresh windows model the first completed scan with captured home-page
    # conditions, rather than accidentally reusing a prior session's sort/filter.
    for scenario, query, kind in [('initial_sparse_load', '第0组', '文档'),
                                  ('initial_empty_load', '不存在的恢复文件', '图片')]:
        with result_window(app, window_type) as (window, errors):
            measured.update(load_timing(app, window, errors, items, prefix=scenario, query=query, kind=kind))
            expected = expected_ids(items, query=query, documents_only=kind == '文档')
            assert visible_ids(window) == expected
            assert window.model.checked == set() and window.model.checked_size == 0
            measured[f'{scenario}_visible'] = len(expected)
            if scenario == 'initial_sparse_load':
                window.select_visible()
                selected = set(expected)
                assert window.model.checked == selected
                assert window.model.checked_size == sum(item['size'] for item in items if item['id'] in selected)
            else:
                assert not expected
                def clear_conditions():
                    window.search.clear()
                    window.kind.setCurrentText('全部类型')
                measured.update(timed_activity(app, clear_conditions,
                    lambda: window.worker is None and (not hasattr(window, 'filter_timer') or not window.filter_timer.isActive()),
                    prefix='initial_empty_clear'))
                assert visible_ids(window) == expected_ids(items), 'Clearing zero-match conditions did not restore every candidate'
                assert window.model.items == items
                assert window.model.checked == set() and window.model.checked_size == 0
        assert not errors, errors
    return measured


def hashes(paths):
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def source_paths(baseline_directory):
    paths = [folder / name for folder in (baseline_directory, ROOT / 'src/recovery_desktop')
             for name in ('app.py', 'model.py', 'worker.py')]
    paths.extend(folder / 'result_proxy.py' for folder in (baseline_directory, ROOT / 'src/recovery_desktop')
                 if (folder / 'result_proxy.py').exists())
    return paths + [Path(__file__).resolve(), ROOT / 'tools/benchmark_candidates.py']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-dir', type=Path, required=True,
                        help='Trusted directory containing baseline app.py, model.py and worker.py (executed).')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--counts', type=int, nargs='+', default=[1000, 10000, 100000])
    parser.add_argument('--repeat', type=int, default=3)
    args = parser.parse_args()
    if args.output.exists() or args.repeat < 1 or any(n < 1 or n > 100000 for n in args.counts):
        parser.error('Use a new output, positive repeats and counts within 1..100000.')
    before = hashes(source_paths(args.baseline_dir))
    from benchmark_candidates import candidates
    from recovery_desktop.app import RecoveryWindow
    baseline = baseline_window(args.baseline_dir)
    app = QApplication.instance() or QApplication([])
    if app.platformName() != 'offscreen':
        parser.error('This benchmark requires QT_QPA_PLATFORM=offscreen.')
    report = dict(python=sys.version, platform=platform.platform(), qt=qt_version,
                  qt_platform=app.platformName(), source_hashes=before,
                  repeat=args.repeat, unicode_names=True, measurements=[])
    for count in args.counts:
        items = candidates(count, unicode_names=True)
        samples = {'baseline': [], 'current': []}
        for repeat in range(args.repeat):
            order = [('baseline', baseline), ('current', RecoveryWindow)]
            if repeat % 2:
                order.reverse()
            for name, window_type in order:
                samples[name].append(measure(app, window_type, items))
                print(json.dumps(dict(count=count, repeat=repeat, version=name, sample=samples[name][-1])), flush=True)
        medians = {name: {key: statistics.median(sample[key] for sample in values) for key in values[0]}
                   for name, values in samples.items()}
        report['measurements'].append(dict(count=count, samples=samples, medians=medians))
    report['source_hashes_after'] = hashes(source_paths(args.baseline_dir))
    report['source_unchanged'] = before == report['source_hashes_after']
    if not report['source_unchanged']:
        raise RuntimeError('Sources changed during benchmark; evidence is invalid')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
