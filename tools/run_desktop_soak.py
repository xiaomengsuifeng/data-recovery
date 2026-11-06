"""Exercise repeated Windows desktop workflows in one process without device I/O.

Use the chosen package's runtime/python.exe with --package for packaged evidence.
Only preview recovery I/O is injected; Qt decoding, workers and widgets are real.
Resource gates detect bounded sustained growth, not every possible memory leak.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import gc
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import statistics
import sys
from threading import Event
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024
LIMITS = {
    'working_set_bytes': {'ceiling': 768 * MIB, 'growth': 16 * MIB, 'slope': MIB},
    'private_commit_bytes': {'ceiling': 1024 * MIB, 'growth': 16 * MIB, 'slope': MIB},
    'handles': {'ceiling': 4096, 'above_initial': 64, 'growth': 8, 'slope': 0.25},
    'threads': {'ceiling': 64, 'above_initial': 8, 'growth': 2, 'slope': 0.1},
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class CycleJournal:
    """Flush each sample without retaining objects allocated during the workload."""
    def __init__(self, stream):
        self.stream = stream
        self.rows = 0

    def append(self, row):
        require(isinstance(row, dict) and type(row.get('cycle')) is int
                and row['cycle'] == self.rows + 1, 'Cycle samples must be sequential')
        self.stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        self.stream.flush()
        self.rows += 1


def read_cycle_log(path, expected_rows):
    rows = []
    with path.open(encoding='utf-8') as stream:
        for index, line in enumerate(stream, 1):
            row = json.loads(line)
            require(isinstance(row, dict) and type(row.get('cycle')) is int
                    and row['cycle'] == index, 'Cycle log has missing, duplicate or reordered samples')
            rows.append(row)
    require(len(rows) == expected_rows, 'Cycle log length differs from completed samples')
    return rows


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def snapshot_inputs(source, package=None):
    """Bind all packaged bytes or all application source bytes; reject symlinks."""
    root = package or source
    paths = sorted(path for path in root.rglob('*') if path.is_file()
                   and (package is not None or path.suffix == '.py'))
    require(paths, 'No application/package inputs found')
    values = {}
    for path in paths:
        require(not path.is_symlink() and path.resolve().is_relative_to(root), 'Input escapes root')
        values[path.relative_to(root).as_posix()] = {'size': path.stat().st_size, 'sha256': digest(path)}
    if package is not None:
        manifest = json.loads((package / 'package-manifest.json').read_text(encoding='utf-8'))
        expected = {}
        for row in manifest['files']:
            name = row['path']
            parts = PurePosixPath(name)
            require(not parts.is_absolute() and '..' not in parts.parts and ':' not in name
                    and '\\' not in name and name not in expected, 'Unsafe or duplicate manifest path')
            expected[name] = {'size': row['size'], 'sha256': row['sha256']}
        require('package-manifest.json' in values, 'Missing package manifest')
        require({name: row for name, row in values.items() if name != 'package-manifest.json'} == expected,
                'Package differs from its manifest')
    return values


def module_provenance(modules, source, package=None):
    paths = {}
    embedded_zip = None
    for name, module in modules.items():
        prefix = name.split('.')[0]
        if prefix not in ('recovery_core', 'recovery_desktop', 'PySide6', 'shiboken6'):
            continue
        filename = getattr(module, '__file__', None)
        if not filename:
            continue
        if prefix in ('PySide6', 'shiboken6') and not Path(filename).is_absolute():
            bootstrap = modules.get('signature_bootstrap')
            require(bootstrap is not None, 'Missing embedded Qt bootstrap')
            if embedded_zip is None:
                chunks = bootstrap.zipstring_sequence
                dll = ((package / 'runtime/Lib/site-packages/shiboken6') if package else
                       Path(modules['shiboken6'].__file__).resolve().parent) / 'shiboken6.abi3.dll'
                require(isinstance(chunks, list) and bool(chunks)
                        and all(isinstance(chunk, str) for chunk in chunks), 'Invalid embedded Qt ZIP chunks')
                dll_bytes = dll.read_bytes()
                require(all(chunk.encode('ascii') in dll_bytes for chunk in chunks),
                        'Embedded Qt ZIP escaped runtime DLL')
                embedded_zip = base64.b64decode(''.join(''.join(chunks).split()), validate=True)
                dll_sha = hashlib.sha256(dll_bytes).hexdigest()
            loader = module.__loader__
            require(isinstance(loader, bootstrap.EmbeddableZipImporter), 'Unexpected virtual Qt loader')
            require(loader.zfile.fp.getvalue() == embedded_zip, 'Embedded Qt loader bytes differ')
            require(filename in loader.zfile.namelist() and filename.startswith('shibokensupport/')
                    and module.__spec__.origin is None, 'Unexpected virtual Qt member')
            paths[name] = dict(member=filename, sha256=hashlib.sha256(loader.zfile.read(filename)).hexdigest(),
                               container=str(dll), container_sha256=dll_sha)
            continue
        path = Path(filename).resolve()
        expected = source if prefix in ('recovery_core', 'recovery_desktop') else (
            package / 'runtime/Lib/site-packages' if package else None)
        if expected is not None:
            require(path.is_relative_to(expected), 'Module loaded outside expected runtime: ' + name)
        paths[name] = str(path)
    require('recovery_desktop.app' in paths and 'PySide6.QtCore' in paths,
            'Application or Qt module provenance is incomplete')
    return paths


class MemoryCounters(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize',
        'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
        'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


class ThreadEntry(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in
                ('dwSize', 'cntUsage', 'th32ThreadID', 'th32OwnerProcessID')]
    _fields_ += [('tpBasePri', wintypes.LONG), ('tpDeltaPri', wintypes.LONG), ('dwFlags', wintypes.DWORD)]


def process_resources():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessHandleCount.restype = wintypes.BOOL
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Thread32First.argtypes = kernel.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
    kernel.Thread32First.restype = kernel.Thread32Next.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    current = kernel.GetCurrentProcess()
    memory, handles = MemoryCounters(), wintypes.DWORD()
    memory.cb = ctypes.sizeof(memory)
    if not kernel.K32GetProcessMemoryInfo(current, ctypes.byref(memory), memory.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.GetProcessHandleCount(current, ctypes.byref(handles)):
        raise ctypes.WinError(ctypes.get_last_error())
    snapshot = kernel.CreateToolhelp32Snapshot(4, 0)  # TH32CS_SNAPTHREAD
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    threads, entry = 0, ThreadEntry()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        found = kernel.Thread32First(snapshot, ctypes.byref(entry))
        while found:
            threads += entry.th32OwnerProcessID == os.getpid()
            entry.dwSize = ctypes.sizeof(entry)
            found = kernel.Thread32Next(snapshot, ctypes.byref(entry))
        require(ctypes.get_last_error() == 18 and threads > 0, 'Windows thread enumeration failed')
    finally:
        if not kernel.CloseHandle(snapshot):
            raise ctypes.WinError(ctypes.get_last_error())
    return {'working_set_bytes': memory.WorkingSetSize, 'private_commit_bytes': memory.PrivateUsage,
            'peak_working_set_bytes': memory.PeakWorkingSetSize,
            'peak_private_commit_bytes': memory.PeakPagefileUsage,
            'handles': handles.value, 'threads': threads}


def assess_resources(cycles, warmup, initial_resources=None):
    """Evaluate cleared snapshots, ignoring OS lifetime peaks as leak signals."""
    require(2 <= warmup and len(cycles) - warmup >= 6, 'Need warmup and at least six measured cycles')
    require(all(cycle['live_workers'] == 0 for cycle in cycles), 'A finished Worker remains alive')
    measured = cycles[warmup:]
    result, failures = {}, []
    for key, limits in LIMITS.items():
        values = [cycle['stages']['cleared'][key] for cycle in measured]
        all_values = [stage[key] for cycle in cycles for stage in cycle['stages'].values()]
        require(all(isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and value >= 0 for value in all_values), 'Invalid resource sample: ' + key)
        midpoint = (len(values) - 1) / 2
        slope = sum((index - midpoint) * value for index, value in enumerate(values)) / sum(
            (index - midpoint) ** 2 for index in range(len(values)))
        growth = statistics.median(values[-3:]) - statistics.median(values[:3])
        stage_max = max(all_values)
        ceiling = limits['ceiling']
        if 'above_initial' in limits:
            baseline = (initial_resources or cycles[0]['stages']['cleared'])[key]
            require(isinstance(baseline, int) and baseline >= 0, 'Invalid initial resource sample')
            ceiling = min(ceiling, baseline + limits['above_initial'])
        exceeded = stage_max > ceiling
        growing = growth > limits['growth'] and slope > limits['slope']
        result[key] = dict(first_three_median=statistics.median(values[:3]),
                           last_three_median=statistics.median(values[-3:]), growth=growth,
                           slope_per_cycle=slope, all_stages_maximum=stage_max,
                           effective_ceiling=ceiling,
                           ceiling_exceeded=exceeded, sustained_growth=growing)
        if exceeded or growing:
            failures.append(key)
    return {'status': 'failed' if failures else 'passed', 'failures': failures, 'metrics': result,
            'warmup_cycles': warmup, 'measured_cycles': len(measured), 'limits': LIMITS,
            'method': 'OLS slope and last/first three cleared-cycle medians must both exceed tolerance; '
                      'absolute ceilings apply to all sampled stages. OS peaks are lifetime values only.'}


def fixture(count, offset=0):
    return dict(status='scanned', source={'path': 'synthetic-only-no-disk-access.img'}, candidates=[
        dict(id=f'{i + offset:024x}', inode=f'{i + offset}-128-1', kind='file', size=i * 31,
             observed_path=f'/observed/{i + offset}.dat',
             original_path=f'/恢复目录/Folder{i % 23}/照片😀{i:08d}.{"txt" if i % 2 else "png"}')
        for i in range(count)])


def close_window(window, app, wait_for_worker):
    """Always attempt window disposal, including after an already-recorded error."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from recovery_desktop.worker import Worker
    import shiboken6

    failures, live_workers = [], None
    try:
        if window.worker:
            window.cancel_task()
            wait_for_worker()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        gc.collect()
        live_workers = len(window.findChildren(Worker))
        require(live_workers == 0, 'Finished Worker was not deleted')
    except Exception as error:
        failures.append(str(error) or type(error).__name__)
    finally:
        # Never delete a parent of a still-running QThread after a real timeout.
        if window.worker is None:
            try:
                window.close()
            except Exception as error:
                failures.append(str(error) or type(error).__name__)
            finally:
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
    deleted = not shiboken6.isValid(window)
    if not deleted:
        failures.append('Desktop window was not deleted')
    return dict(window_deleted=deleted, live_workers=live_workers, errors=failures)


def run_workflows(count, cycles, record, package, on_cycle=None, cycle_sink=None):
    from PySide6.QtCore import QBuffer, QCoreApplication, QEvent, QEventLoop, QIODevice, QObject, QTimer, Qt, Slot
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow, STYLE
    from recovery_desktop.worker import Worker
    import recovery_desktop.app as app_module

    record['initial_module_paths'] = module_provenance(dict(sys.modules), Path(record['source']), package)
    app = QApplication.instance() or QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    window = RecoveryWindow(package / 'vendor/tsk/bin' if package else None)
    errors = record.setdefault('errors', [])
    class ErrorReceiver(QObject):
        @Slot(str)
        def receive(self, message):
            errors.append(message)
    error_receiver = ErrorReceiver()
    window.show_error = error_receiver.receive
    record['error_receiver'] = 'QObject.Slot(str)'
    window.backend = lambda: None
    window.show()
    record['qt_platform'] = app.platformName()
    require(record['qt_platform'] == 'windows', 'Native Windows Qt platform is required')

    def pump(condition, timeout=90, *, check_errors=True):
        if not condition():
            loop, timer = QEventLoop(), QTimer()
            deadline = time.monotonic() + timeout
            def poll():
                if condition() or time.monotonic() >= deadline:
                    loop.quit()
            timer.timeout.connect(poll)
            timer.start(2)
            loop.exec()
            timer.stop()
            require(condition(), 'Desktop workflow timed out')
        if check_errors:
            require(not errors, 'Desktop error: ' + repr(errors))

    def settle():
        pump(lambda: window.worker is None)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        gc.collect()
        require(not window.findChildren(Worker), 'Finished Worker was not deleted')

    def image_bytes(image):
        converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
        return bytes(converted.constBits())

    source = QImage(680, 480, QImage.Format.Format_RGB32)
    painter = QPainter(source)
    for i, color in enumerate(('#176f84', '#e7a93b', '#953656', '#a9cbbb')):
        painter.fillRect((i % 2) * 340, (i // 2) * 240, 340, 240, QColor(color))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    require(source.save(buffer, 'PNG'), 'Could not prepare synthetic PNG')
    png = bytes(buffer.data())
    buffer.close()

    def preview_result(identifier):
        return dict(kind='image', data=png, note='Synthetic preview; no recovery source I/O', candidate_id=identifier)

    def gated_preview(cancel):
        window.current_changed()
        initial = window.current_item()['id']
        entered, release = Event(), Event()
        def injected(*_):
            entered.set()
            require(release.wait(10), 'Preview I/O gate timed out')
            return preview_result(initial)
        with patch.object(app_module, 'preview', side_effect=injected):
            try:
                window.request_preview()
                pump(entered.is_set)
                if cancel:
                    window.cancel_task()
                else:
                    window.table.setCurrentIndex(window.proxy.index(1, 1))
                    require(window.current_item()['id'] != initial, 'Late-result target did not change')
            finally:
                release.set()
            settle()
        require(window.preview_image.isHidden() and window.preview_note.text() == '',
                'Cancelled or stale preview became visible')

    try:
        settle()
        # A visible Windows Qt window has delayed native allocations even when
        # completely idle. Record initialization separately from workload growth.
        record['native_initialization_samples'] = []
        initialized = time.monotonic()
        startup = QTimer()
        startup.timeout.connect(lambda: record['native_initialization_samples'].append(
            dict(elapsed_seconds=round(time.monotonic() - initialized, 3), **process_resources())))
        startup.start(500)
        try:
            pump(lambda: time.monotonic() - initialized >= 8, timeout=10)
        finally:
            startup.stop()
        record['native_initialization_seconds'] = round(time.monotonic() - initialized, 3)
        record['initial_resources'] = process_resources()
        for iteration in range(cycles):
            started = time.monotonic()
            offset = iteration * count * 2
            row = {'cycle': iteration + 1, 'stages': {}, 'checks': []}
            window.load_report(Path('synthetic-soak') / str(offset), fixture(count, offset))
            settle()
            require([item['id'] for item in window.model.items] == [f'{i + offset:024x}' for i in range(count)],
                    'Loaded candidate IDs differ')
            require(window.proxy.rowCount() == count and not window.model.checked, 'Load state differs')
            row['stages']['loaded'] = process_resources()
            window.kind.setCurrentText('文档')
            window.select_visible()
            require(window.model.checked == {f'{i + offset:024x}' for i in range(1, count, 2)},
                    'Filtered selection differs')
            require(window.model.checked_size == sum(i * 31 for i in range(1, count, 2)),
                    'Selected size differs')
            row['stages']['filtered_selected'] = process_resources()
            window.load_report(Path('synthetic-soak') / str(offset + count), fixture(count, offset + count))
            settle()
            require([item['id'] for item in window.model.items] == [f'{i + offset + count:024x}' for i in range(count)]
                    and window.proxy.rowCount() == count and not window.model.checked,
                    'Replacement session did not reset candidate/selection state')
            row['stages']['replaced'] = process_resources()
            window.table.setCurrentIndex(window.proxy.index(0, 1))
            identifier = window.current_item()['id']
            with patch.object(app_module, 'preview', return_value=preview_result(identifier)):
                window.request_preview()
                settle()
            pixmap = window.preview_image.pixmap()
            require(not window.preview_image.isHidden() and pixmap is not None and not pixmap.isNull(),
                    'Decoded preview is missing')
            require(abs(pixmap.width() * 480 - pixmap.height() * 680) <= 680,
                    'Preview aspect ratio changed')
            expected = source.scaled(pixmap.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            require(image_bytes(pixmap.toImage()) == image_bytes(expected), 'Displayed preview pixels differ')
            row['preview_pixel_sha256'] = hashlib.sha256(image_bytes(expected)).hexdigest()
            del pixmap, expected
            row['stages']['preview'] = process_resources()
            gated_preview(cancel=True)
            gated_preview(cancel=False)
            row['checks'] = ['all_candidate_ids', 'filtered_selection_and_size', 'replacement_ids_and_reset',
                             'real_decoded_preview_pixels', 'cancelled_preview_discarded', 'late_preview_discarded']
            window.load_report('synthetic-empty', fixture(0))
            settle()
            require(not window.model.items and window.proxy.rowCount() == 0 and not window.model.checked,
                    'Clear retained candidates or selection')
            row['live_workers'] = len(window.findChildren(Worker))
            row['stages']['cleared'] = process_resources()
            row['elapsed_seconds'] = round(time.monotonic() - started, 6)
            (cycle_sink if cycle_sink is not None else record['cycles']).append(row)
            if on_cycle:
                on_cycle()
            print(json.dumps(dict(cycle=iteration + 1, resources=row['stages']['cleared']), ensure_ascii=False), flush=True)
    finally:
        record['cleanup'] = close_window(window, app,
            lambda: pump(lambda: window.worker is None, check_errors=False))
        errors.extend('Cleanup: ' + message for message in record['cleanup']['errors'])


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--count', type=int, default=100000)
    parser.add_argument('--cycles', type=int, default=20)
    parser.add_argument('--warmup', type=int, default=3)
    args = parser.parse_args(argv)
    if not 2 <= args.count <= 100000 or args.cycles > 1000:
        parser.error('count must be 2..100000 and cycles must not exceed 1000')
    if args.warmup < 2 or args.cycles - args.warmup < 6:
        parser.error('warmup must be at least two; cycles must be at least warmup + 6')
    args.output = args.output.resolve()
    args.cycle_log = args.output.with_suffix('.cycles.jsonl')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('--output must be a new file in an existing directory')
    if args.cycle_log.exists() or args.cycle_log == args.output:
        parser.error('The companion .cycles.jsonl must also be a new file')
    if args.package:
        args.package = args.package.resolve()
        if args.output.is_relative_to(args.package):
            parser.error('Keep evidence outside the immutable package')
        if Path(sys.executable).resolve() != args.package / 'runtime/python.exe':
            parser.error('Run with the selected package runtime/python.exe')
    return args


def main(argv=None):
    args = parse_args(argv)
    require(os.name == 'nt', 'Windows process counters and the native Qt platform are required')
    source = args.package / 'src' if args.package else ROOT / 'src'
    sys.dont_write_bytecode = True
    if not args.package:
        sys.path.insert(0, str(source))
    os.environ['QT_QPA_PLATFORM'] = 'windows'
    for name in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QT_SCALE_FACTOR'):
        os.environ.pop(name, None)
    record = dict(schema_version=1, status='running', started_utc=datetime.now(timezone.utc).isoformat(),
                  executable=sys.executable, python=sys.version, package=str(args.package) if args.package else None,
                  source=str(source), count=args.count, requested_cycles=args.cycles, warmup=args.warmup,
                  cycles=[], errors=[], cycle_log=dict(path=str(args.cycle_log), rows=0),
                  physical_media_tested=False, preview_io_injected=True,
                  real_qt_decoding_and_widgets=True, tool_sha256=digest(__file__),
                  scope='One process; synthetic candidate reports and PNG preview I/O. '
                        'No recovery/device I/O. Resource gates detect growth above recorded tolerances; '
                        'passing is not proof that no leak can occur over arbitrary duration.')
    with args.output.open('x', encoding='utf-8') as stream, args.cycle_log.open('x', encoding='utf-8') as cycle_stream:
        journal = CycleJournal(cycle_stream)
        def checkpoint_report():
            record['cycle_log']['rows'] = journal.rows
            stream.seek(0)
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.truncate()
            stream.flush()
        before = None
        try:
            before = snapshot_inputs(source, args.package)
            record['inputs_before'] = before
            checkpoint_report()
            run_workflows(args.count, args.cycles, record, args.package, checkpoint_report, journal)
        except Exception as error:
            record['status'] = 'failed'
            record['errors'].append(str(error) or type(error).__name__)
        finally:
            try:
                cycle_stream.flush()
                record['cycle_log'].update(rows=journal.rows, sha256=digest(args.cycle_log))
                record['cycles'] = read_cycle_log(args.cycle_log, journal.rows)
                require(journal.rows == args.cycles, 'Desktop workload did not complete all requested cycles')
                record['module_paths'] = module_provenance(dict(sys.modules), source, args.package)
                if not record['errors']:
                    record['resource_gate'] = assess_resources(record['cycles'], args.warmup, record['initial_resources'])
                    require(record['resource_gate']['status'] == 'passed', 'Resource growth or ceiling gate failed')
            except Exception as error:
                record['errors'].append(str(error) or type(error).__name__)
            try:
                record['inputs_after'] = snapshot_inputs(source, args.package)
                record['inputs_unchanged'] = before is not None and before == record['inputs_after']
                require(record['inputs_unchanged'], 'Application/package inputs changed during soak')
            except Exception as error:
                record['status'] = 'failed'
                record['errors'].append(str(error) or type(error).__name__)
            record['status'] = 'failed' if record['errors'] else 'passed'
            record['finished_utc'] = datetime.now(timezone.utc).isoformat()
            checkpoint_report()
    print(json.dumps(dict(status=record['status'], cycles=len(record['cycles']), errors=record['errors'],
                          output=str(args.output)), ensure_ascii=False), flush=True)
    return 0 if record['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
