"""Measure complete Windows Qt result workflows in fresh child processes.

Only run --source-root/--baseline-src against trusted Python source.
Windows private commit and working set include Python, Qt and input reports.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


class MemoryCounters(ctypes.Structure):
    # PROCESS_MEMORY_COUNTERS_EX, documented by Microsoft Learn.
    _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
            'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
            'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


def process_memory():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return dict(working_set_bytes=counters.WorkingSetSize,
                peak_working_set_bytes=counters.PeakWorkingSetSize,
                private_commit_bytes=counters.PrivateUsage,
                peak_private_commit_bytes=counters.PeakPagefileUsage)


def fixture(count, offset=0):
    return dict(status='scanned', source={'path': 'synthetic-only.img'}, candidates=[
        dict(id=f'{i + offset:024x}', inode=f'{i + offset}-128-1', kind='file', size=i * 31,
             observed_path=f'/observed/{i + offset}.dat',
             original_path=f'/恢复目录/Folder{i % 23}/照片😀{i:08d}.{"txt" if i % 2 else "JPG"}')
        for i in range(count)])


def mapping_bytes(proxy):
    """Unique Python mapping storage, separate from OS process accounting."""
    seen = set()
    def size(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        total = sys.getsizeof(value)
        if isinstance(value, (tuple, list)):
            total += sum(size(item) for item in value)
        elif isinstance(value, memoryview):
            total += size(value.obj)
        return total
    return size(proxy._rows) + size(proxy._inverse)


def run_child(source, count):
    sys.path.insert(0, str(source))
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow
    from recovery_desktop.worker import Worker
    import recovery_desktop.app as imported
    assert Path(imported.__file__).resolve().is_relative_to(source)
    app = QApplication([])
    window = RecoveryWindow()
    errors = []
    window.show_error = errors.append
    window.show()
    def settle():
        deadline = time.monotonic() + 90
        while window.worker is not None:
            assert time.monotonic() < deadline, 'Result load timeout'
            app.processEvents()
            time.sleep(.001)
        app.processEvents()
        # processEvents() alone does not drain DeferredDelete without app.exec().
        # Release finished workers and their captured reports before snapshots.
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        gc.collect()
        assert not errors, errors
        assert not window.findChildren(Worker), 'Finished worker retained by benchmark event loop'
    stages = {}
    settle()
    stages['empty_window'] = process_memory()
    report = fixture(count)
    stages['input_report'] = process_memory()
    window.load_report('synthetic-session', report)
    settle()
    assert window.model.rowCount() == window.proxy.rowCount() == count
    stages['loaded'] = process_memory()
    mapping = mapping_bytes(window.proxy)
    window.kind.setCurrentText('文档')
    window.select_visible()
    assert window.model.checked == {item['id'] for item in report['candidates'] if item['size'] // 31 % 2}
    stages['filtered_selected'] = process_memory()
    # Exercise the old/new snapshot overlap used when opening another session.
    replacement = fixture(count, count)
    del report
    window.load_report('replacement-session', replacement)
    settle()
    assert window.model.items[0]['id'] == f'{count:024x}' and not window.model.checked
    stages['replaced'] = process_memory()
    window.load_report('empty-session', fixture(0))
    del replacement
    settle()
    assert not window.model.items and window.proxy.rowCount() == 0
    stages['cleared'] = process_memory()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    result = dict(stages=stages, mapping_storage_bytes=mapping, platform=app.platformName(),
                  imported_app=imported.__file__, count=count)
    print(json.dumps(result))


def source_hashes(source):
    return {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in ('recovery_core', 'recovery_desktop')
            for p in sorted((source / directory).glob('*.py'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--baseline-src', type=Path)
    parser.add_argument('--source-root', type=Path, default=ROOT / 'src')
    parser.add_argument('--count', type=int, default=100000)
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Windows process memory counters are required')
    if not 1 <= args.count <= 100000 or args.repeat < 1:
        parser.error('count must be 1..100000 and repeat positive')
    source = args.source_root.resolve()
    if args.child:
        run_child(source, args.count)
        return
    if args.output is None or args.output.exists():
        parser.error('A new --output JSON path is required')
    versions = {'current': source}
    if args.baseline_src:
        versions = {'baseline': args.baseline_src.resolve(), **versions}
    before = {label: source_hashes(path) for label, path in versions.items()}
    samples = {label: [] for label in versions}
    for iteration in range(args.repeat):
        labels = list(versions)
        if iteration % 2:
            labels.reverse()
        for label in labels:
            completed = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--child',
                '--source-root', str(versions[label]), '--count', str(args.count)],
                capture_output=True, encoding='utf-8', timeout=180, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
            if completed.returncode:
                raise RuntimeError(completed.stderr + completed.stdout)
            samples[label].append(json.loads(completed.stdout))
    after = {label: source_hashes(path) for label, path in versions.items()}
    assert before == after, 'Sources changed during benchmark'
    medians = {label: {stage: {key: statistics.median(run['stages'][stage][key] for run in runs)
                            for key in runs[0]['stages'][stage]} for stage in runs[0]['stages']}
               for label, runs in samples.items()}
    result = dict(status='passed', python=sys.version, system=platform.platform(), count=args.count,
        repeat=args.repeat, samples=samples, median_stages=medians,
        mapping_storage_bytes={label: statistics.median(run['mapping_storage_bytes'] for run in runs)
                               for label, runs in samples.items()},
        source_hashes=before, source_unchanged=True,
        tool_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        scope='Fresh processes; actual Qt windows; includes input reports, Python and Qt. '
              'OS peaks are lifetime peaks, not sampled or phase-local peaks. No recovery disk I/O.')
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(dict(status=result['status'], mapping_storage_bytes=result['mapping_storage_bytes'],
                         median_stages=medians), indent=2))


if __name__ == '__main__':
    main()
