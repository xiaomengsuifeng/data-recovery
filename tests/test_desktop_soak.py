import contextlib
import base64
import gc
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import weakref
import zipfile


SPEC = importlib.util.spec_from_file_location('desktop_soak_tool',
    Path(__file__).resolve().parents[1] / 'tools/run_desktop_soak.py')
soak = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(soak)


def cycles(values, key='private_commit_bytes'):
    result = []
    for value in values:
        resources = dict(working_set_bytes=80 * soak.MIB, private_commit_bytes=160 * soak.MIB,
                         handles=120, threads=8, peak_working_set_bytes=400 * soak.MIB,
                         peak_private_commit_bytes=500 * soak.MIB)
        resources[key] = value
        result.append(dict(live_workers=0, stages={'loaded': dict(resources), 'cleared': dict(resources)}))
    return result


class DesktopSoakGateTests(unittest.TestCase):
    def test_warmup_and_lifetime_high_water_are_not_classified_as_leaks(self):
        samples = cycles([20 * soak.MIB, 80 * soak.MIB] + [160 * soak.MIB] * 6)
        for index, sample in enumerate(samples):
            sample['stages']['cleared']['peak_private_commit_bytes'] = (500 + index * 30) * soak.MIB
        gate = soak.assess_resources(samples, 2)
        self.assertEqual(gate['status'], 'passed')
        self.assertEqual(gate['measured_cycles'], 6)
        self.assertEqual(gate['metrics']['private_commit_bytes']['growth'], 0)

    def test_sustained_memory_growth_fails(self):
        gate = soak.assess_resources(cycles([(160 + i * 8) * soak.MIB for i in range(12)]), 2)
        self.assertEqual(gate['status'], 'failed')
        self.assertIn('private_commit_bytes', gate['failures'])
        self.assertTrue(gate['metrics']['private_commit_bytes']['sustained_growth'])

    def test_jitter_and_temporary_spike_do_not_imply_sustained_growth(self):
        samples = cycles([160 * soak.MIB] * 2 + [160, 170, 160, 190, 162, 160, 170, 160])
        for sample in samples[2:]:
            sample['stages']['loaded']['private_commit_bytes'] *= soak.MIB
            sample['stages']['cleared']['private_commit_bytes'] *= soak.MIB
        self.assertEqual(soak.assess_resources(samples, 2)['status'], 'passed')

    def test_handle_and_thread_growth_fail_separately(self):
        for key, values in (('handles', [120 + i * 5 for i in range(12)]),
                            ('threads', [8 + i for i in range(12)])):
            with self.subTest(key=key):
                gate = soak.assess_resources(cycles(values, key), 2)
                self.assertEqual(gate['failures'], [key])

    def test_transient_absolute_resource_ceiling_also_fails(self):
        samples = cycles([160 * soak.MIB] * 8)
        samples[0]['stages']['loaded']['handles'] = 1025
        gate = soak.assess_resources(samples, 2)
        self.assertEqual(gate['failures'], ['handles'])
        self.assertTrue(gate['metrics']['handles']['ceiling_exceeded'])

    def test_native_initial_handle_baseline_and_its_increment_are_both_checked(self):
        samples = cycles([1200] * 8, 'handles')
        initial = dict(handles=1192, threads=16)
        gate = soak.assess_resources(samples, 2, initial)
        self.assertEqual(gate['status'], 'passed')
        self.assertEqual(gate['metrics']['handles']['effective_ceiling'], 1256)
        samples[0]['stages']['loaded']['handles'] = 1257
        self.assertEqual(soak.assess_resources(samples, 2, initial)['failures'], ['handles'])

    def test_incomplete_invalid_and_retained_worker_samples_are_rejected(self):
        for values, warmup in (([], 2), (cycles([1] * 7), 2), (cycles([1] * 8), 1)):
            with self.subTest(length=len(values), warmup=warmup), self.assertRaises(RuntimeError):
                soak.assess_resources(values, warmup)
        for value in (float('nan'), float('inf'), -1, True):
            sample = cycles([160 * soak.MIB] * 8)
            sample[-1]['stages']['cleared']['private_commit_bytes'] = value
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                soak.assess_resources(sample, 2)
        sample = cycles([160 * soak.MIB] * 8)
        sample[0]['live_workers'] = 1
        with self.assertRaisesRegex(RuntimeError, 'Worker'):
            soak.assess_resources(sample, 2)


class DesktopSoakEvidenceTests(unittest.TestCase):
    def test_cycle_journal_flushes_samples_without_retaining_rows(self):
        class Sample(dict):
            pass
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cycles.jsonl'
            with path.open('x', encoding='utf-8') as stream:
                journal = soak.CycleJournal(stream)
                row = Sample(cycle=1, label='恢复😀')
                reference = weakref.ref(row)
                journal.append(row)
                del row
                gc.collect()
                self.assertIsNone(reference())
                self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['label'], '恢复😀')
                with self.assertRaisesRegex(RuntimeError, 'sequential'):
                    journal.append(dict(cycle=3))
                journal.append(dict(cycle=2))
            self.assertEqual([row['cycle'] for row in soak.read_cycle_log(path, 2)], [1, 2])

    def test_incomplete_reordered_or_damaged_cycle_logs_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cycles.jsonl'
            for content in ('', '{"cycle":1}\n', '{"cycle":1}\n{"cycle":1}\n',
                            '{"cycle":2}\n{"cycle":1}\n', '{"cycle":true}\n{"cycle":2}\n',
                            '{"cycle":1}\n{"cycle":'):
                with self.subTest(content=content):
                    path.write_text(content, encoding='utf-8')
                    with self.assertRaises((RuntimeError, json.JSONDecodeError)):
                        soak.read_cycle_log(path, 2)

    def test_flush_failure_is_not_counted_as_a_completed_cycle(self):
        class FailingStream(io.StringIO):
            def flush(self):
                raise OSError('evidence disk failure')
        journal = soak.CycleJournal(FailingStream())
        with self.assertRaisesRegex(OSError, 'disk failure'):
            journal.append(dict(cycle=1))
        self.assertEqual(journal.rows, 0)

    def test_workflow_failure_keeps_original_error_and_partial_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'failed.json'
            def interrupted(count, requested, record, package, on_cycle, sink):
                sink.append(dict(cycle=1, evidence='completed before failure'))
                on_cycle()
                raise RuntimeError('original worker failure')
            with patch.dict(os.environ), patch.object(soak, 'run_workflows', side_effect=interrupted), \
                    patch.object(soak, 'snapshot_inputs', return_value={'test.py': {'sha256': 'unchanged'}}), \
                    contextlib.redirect_stdout(io.StringIO()):
                if os.name != 'nt':
                    self.skipTest('Windows-only command entry point')
                result = soak.main(['--output', str(output), '--cycles', '8', '--warmup', '2', '--count', '2'])
            record = json.loads(output.read_text(encoding='utf-8'))
            journal = output.with_suffix('.cycles.jsonl')
            self.assertEqual(result, 1)
            self.assertEqual(record['status'], 'failed')
            self.assertIn('original worker failure', record['errors'])
            self.assertEqual(record['cycles'], [dict(cycle=1, evidence='completed before failure')])
            self.assertEqual(record['cycle_log'], dict(path=str(journal), rows=1, sha256=soak.digest(journal)))
            self.assertNotIn('resource_gate', record)

    def test_virtual_qt_members_are_bound_to_the_runtime_dll_and_zip_loader(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory).resolve()
            member = 'shibokensupport/example.py'
            memory = io.BytesIO()
            with zipfile.ZipFile(memory, 'w') as archive:
                archive.writestr(member, 'embedded code')
            raw = memory.getvalue()
            chunks = [base64.b64encode(raw).decode('ascii') + '\n']
            dll = package / 'runtime/Lib/site-packages/shiboken6/shiboken6.abi3.dll'
            dll.parent.mkdir(parents=True)
            dll.write_bytes(b'container' + chunks[0].encode('ascii'))
            class Importer:
                def __init__(self, data):
                    self.zfile = zipfile.ZipFile(io.BytesIO(data))
            loader = Importer(raw)
            self.addCleanup(loader.zfile.close)
            modules = {
                'recovery_desktop.app': SimpleNamespace(__file__=package / 'src/recovery_desktop/app.py'),
                'PySide6.QtCore': SimpleNamespace(__file__=package / 'runtime/Lib/site-packages/PySide6/QtCore.pyd'),
                'PySide6.support': SimpleNamespace(__file__=member, __loader__=loader,
                                                   __spec__=SimpleNamespace(origin=None)),
                'signature_bootstrap': SimpleNamespace(zipstring_sequence=chunks, EmbeddableZipImporter=Importer),
            }
            result = soak.module_provenance(modules, package / 'src', package)
            self.assertEqual(result['PySide6.support']['container_sha256'], soak.digest(dll))
            modules['PySide6.support'].__loader__ = object()
            with self.assertRaisesRegex(RuntimeError, 'loader'):
                soak.module_provenance(modules, package / 'src', package)
            modules['PySide6.support'].__loader__ = loader
            dll.write_bytes(b'different runtime')
            with self.assertRaisesRegex(RuntimeError, 'escaped'):
                soak.module_provenance(modules, package / 'src', package)

    def test_module_provenance_rejects_developer_application_or_qt_in_package_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory).resolve()
            source = package / 'src'
            modules = {'recovery_desktop.app': SimpleNamespace(__file__=source / 'recovery_desktop/app.py'),
                       'PySide6.QtCore': SimpleNamespace(__file__=package / 'runtime/Lib/site-packages/PySide6/QtCore.pyd')}
            self.assertEqual(set(soak.module_provenance(modules, source, package)), set(modules))
            for name in modules:
                changed = dict(modules)
                changed[name] = SimpleNamespace(__file__=package.parent / 'developer.py')
                with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'outside'):
                    soak.module_provenance(changed, source, package)
            with self.assertRaisesRegex(RuntimeError, 'incomplete'):
                soak.module_provenance({}, source, package)

    def test_package_snapshot_checks_bytes_members_and_manifest_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory).resolve()
            member = package / 'app.py'
            member.write_text('original', encoding='utf-8')
            manifest = package / 'package-manifest.json'
            row = dict(path='app.py', size=member.stat().st_size, sha256=soak.digest(member))
            manifest.write_text(json.dumps(dict(files=[row])), encoding='utf-8')
            self.assertEqual(set(soak.snapshot_inputs(package / 'src', package)), {'app.py', 'package-manifest.json'})
            member.write_text('modified', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'manifest'):
                soak.snapshot_inputs(package / 'src', package)
            member.write_text('original', encoding='utf-8')
            (package / 'extra.py').write_text('unexpected', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'manifest'):
                soak.snapshot_inputs(package / 'src', package)
            for name in ('../escape.py', '/absolute.py', 'C:/escape.py', 'sub\\escape.py'):
                manifest.write_text(json.dumps(dict(files=[dict(row, path=name)])), encoding='utf-8')
                with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'Unsafe'):
                    soak.snapshot_inputs(package / 'src', package)

    def test_source_snapshot_detects_changes_without_importing_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory).resolve()
            code = source / 'app.py'
            code.write_text('raise RuntimeError("never import fixture")', encoding='utf-8')
            first = soak.snapshot_inputs(source)
            code.write_text('different', encoding='utf-8')
            self.assertNotEqual(first, soak.snapshot_inputs(source))

    def test_cli_rejects_overwrite_bad_bounds_package_runtime_and_inside_package_output(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            root = Path(directory).resolve()
            output = root / 'result.json'
            accepted = soak.parse_args(['--output', str(output), '--cycles', '8', '--warmup', '2', '--count', '2'])
            self.assertEqual(accepted.count, 2)
            for flags in (['--count', '1'], ['--count', '100001'], ['--cycles', '1001'],
                          ['--cycles', '8', '--warmup', '3'], ['--warmup', '1']):
                with self.subTest(flags=flags), self.assertRaises(SystemExit):
                    soak.parse_args(['--output', str(output)] + flags)
            with self.assertRaises(SystemExit):
                soak.parse_args(['--output', str(output), '--package', str(root / 'package')])
            with patch.object(sys, 'executable', str(root / 'package/runtime/python.exe')):
                with self.assertRaises(SystemExit):
                    soak.parse_args(['--output', str(root / 'package/result.json'), '--package', str(root / 'package')])
            output.write_text('preserve earlier evidence', encoding='utf-8')
            with self.assertRaises(SystemExit):
                soak.parse_args(['--output', str(output)])
            self.assertEqual(output.read_text(), 'preserve earlier evidence')

    def test_existing_companion_journal_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            output = Path(directory) / 'new.json'
            journal = output.with_suffix('.cycles.jsonl')
            journal.write_text('earlier interrupted evidence', encoding='utf-8')
            with self.assertRaises(SystemExit):
                soak.main(['--output', str(output)])
            self.assertEqual(journal.read_text(encoding='utf-8'), 'earlier interrupted evidence')
            self.assertFalse(output.exists())

    def test_incorrect_platform_does_not_create_a_passing_report(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.json'
            with patch.object(soak.os, 'name', 'posix'), self.assertRaises(RuntimeError):
                # Validate before patching os.name because pathlib chooses OS path types.
                with patch.object(soak, 'parse_args', return_value=SimpleNamespace(output=output)):
                    soak.main([])
            self.assertFalse(output.exists())


class DesktopSoakCleanupTests(unittest.TestCase):
    def test_real_worker_error_is_reported_and_window_deleted(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try:
            from PySide6.QtCore import QObject
            from PySide6.QtWidgets import QApplication
            import recovery_desktop.app as app_module
            import shiboken6
        except ImportError:
            self.skipTest('Install desktop dependencies')
        app = QApplication.instance() or QApplication([])
        original = app_module.RecoveryWindow
        windows, receivers = [], []
        def fail():
            raise RuntimeError('synthetic Worker failure')
        def create(*args):
            window = original(*args)
            windows.append(window)
            def start_failure():
                receivers.append(window.show_error.__self__)
                window.run_task('Error-path verification', fail, lambda _: None)
            window.show = start_failure
            return window
        # The package runner preloads its application copy; bind the probe to
        # that loaded source root rather than the repository's helper location.
        application_source = Path(app_module.__file__).resolve().parents[1]
        record = dict(source=str(application_source), cycles=[], errors=[])
        with patch.object(app_module, 'RecoveryWindow', side_effect=create), \
                patch.object(QApplication, 'platformName', return_value='windows'):
            with self.assertRaisesRegex(RuntimeError, 'synthetic Worker failure'):
                soak.run_workflows(2, 8, record, None)
        self.assertIn('synthetic Worker failure', record['errors'])
        self.assertEqual(record['initial_module_paths']['recovery_desktop.app'],
                         str(Path(app_module.__file__).resolve()))
        self.assertEqual(record['error_receiver'], 'QObject.Slot(str)')
        self.assertIsInstance(receivers[0], QObject)
        self.assertGreaterEqual(receivers[0].metaObject().indexOfSlot('receive(QString)'), 0)
        self.assertEqual(record['cleanup'], dict(window_deleted=True, live_workers=0, errors=[]))
        self.assertFalse(shiboken6.isValid(windows[0]))
        self.assertEqual(record['cycles'], [])
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
