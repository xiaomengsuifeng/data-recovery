"""Failure-focused contracts for the clean-unpacked portable package gate."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from tools import run_package_acceptance as gate
from tools import run_packaged_tests as packaged


class PackageAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def make_archive(self, *, missing=None, wrong_digest=False, extra=None):
        contents = {name: ('fixture:' + name).encode() for name in gate.REQUIRED if name != missing}
        contents['src/recovery_core/__init__.py'] = b'pass\n'
        manifest = {'schema_version': 1, 'files': [
            {'path': name, 'size': len(data), 'sha256': '0' * 64 if wrong_digest else hashlib.sha256(data).hexdigest()}
            for name, data in contents.items()]}
        contents['package-manifest.json'] = json.dumps(manifest).encode()
        if extra:
            contents[extra] = b'unlisted'
        archive = self.root / 'fixture.zip'
        with zipfile.ZipFile(archive, 'x') as stream:
            for name, data in contents.items():
                stream.writestr('fixture/' + name, data)
        return archive

    def test_fresh_unpack_matches_manifest_and_every_archive_byte(self):
        archive = self.make_archive()
        package = gate.unpack(archive, self.root / 'unpacked')
        result = gate.verify_integrity(package, archive)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(len(result['files']), len(gate.REQUIRED) + 2)
        self.assertEqual((package / 'runtime/python.exe').read_bytes(), b'fixture:runtime/python.exe')

    def test_missing_qttest_is_rejected_even_when_manifest_agrees(self):
        archive = self.make_archive(missing='runtime/Lib/site-packages/PySide6/QtTest.pyd')
        package = gate.unpack(archive, self.root / 'unpacked')
        with self.assertRaisesRegex(ValueError, 'Missing required.*QtTest'):
            gate.verify_integrity(package, archive)

    def test_incorrect_manifest_hash_is_rejected(self):
        archive = self.make_archive(wrong_digest=True)
        package = gate.unpack(archive, self.root / 'unpacked')
        with self.assertRaisesRegex(ValueError, 'bytes differ'):
            gate.verify_integrity(package, archive)

    def test_unlisted_and_deleted_files_are_rejected(self):
        archive = self.make_archive(extra='unexpected.txt')
        package = gate.unpack(archive, self.root / 'unpacked')
        with self.assertRaisesRegex(ValueError, 'file set differs'):
            gate.verify_integrity(package, archive)
        (package / 'unexpected.txt').unlink()
        (package / 'runtime/python.exe').unlink()
        with self.assertRaisesRegex(ValueError, 'file set differs'):
            gate.verify_integrity(package, archive)

    def test_archive_bytes_cannot_be_replaced_with_updated_manifest(self):
        archive = self.make_archive()
        package = gate.unpack(archive, self.root / 'unpacked')
        manifest = json.loads((package / 'package-manifest.json').read_text())
        name = 'runtime/python.exe'
        (package / name).write_bytes(b'modified')
        for row in manifest['files']:
            if row['path'] == name:
                row.update(size=8, sha256=hashlib.sha256(b'modified').hexdigest())
        (package / 'package-manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'ZIP member'):
            gate.verify_integrity(package, archive)

    def test_unsafe_duplicate_case_and_multiple_roots_rejected_before_extracting(self):
        cases = [('fixture/../escape',), ('fixture/a', 'fixture/A'), ('first/a', 'second/b'),
                 ('fixture/a\\b',), ('fixture/a:b',), ('/fixture/a',)]
        for index, names in enumerate(cases):
            with self.subTest(names=names):
                archive, destination = self.root / f'bad{index}.zip', self.root / f'out{index}'
                with zipfile.ZipFile(archive, 'x') as stream:
                    for name in names:
                        # ZipInfo normally normalizes backslashes on Windows;
                        # retain the hostile name that a foreign ZIP can carry.
                        info = zipfile.ZipInfo('placeholder')
                        info.filename = name
                        stream.writestr(info, b'bad')
                with self.assertRaises(ValueError):
                    gate.unpack(archive, destination)
                self.assertFalse(destination.exists())

    def test_existing_unpack_output_is_preserved(self):
        archive = self.make_archive()
        destination = self.root / 'existing'
        destination.mkdir()
        marker = destination / 'keep.txt'
        marker.write_text('keep')
        with self.assertRaisesRegex(ValueError, 'must be new'):
            gate.unpack(archive, destination)
        self.assertEqual(marker.read_text(), 'keep')

    def test_bad_archive_digest_produces_failed_report_without_running_process(self):
        archive = self.make_archive()
        output = self.root / 'failed'
        with patch.object(gate, 'os', SimpleNamespace(name='nt')), patch.object(gate, 'run_step') as run, redirect_stdout(io.StringIO()):
            result = gate.main(['--archive', str(archive), '--output', str(output), '--expected-tests', '1',
                                '--expected-sha256', '0' * 64])
        self.assertEqual(result, 1)
        run.assert_not_called()
        report = json.loads((output / 'acceptance.json').read_text())
        self.assertEqual(report['status'], 'failed')
        self.assertIn('SHA-256', report['error'])
        self.assertFalse((output / 'unpacked').exists())

    def test_existing_report_directory_is_not_overwritten(self):
        archive = self.make_archive()
        output = self.root / 'existing'
        output.mkdir()
        marker = output / 'acceptance.json'
        marker.write_text('preserve')
        with self.assertRaises(FileExistsError):
            gate.main(['--archive', str(archive), '--output', str(output), '--expected-tests', '1',
                       '--expected-sha256', gate.sha(archive)])
        self.assertEqual(marker.read_text(), 'preserve')

    def test_process_failure_and_launch_error_remain_failed_with_logs(self):
        for name, command in (('nonzero', [sys.executable, '-c', 'print("intentional failure"); raise SystemExit(7)']),
                              ('missing', [str(self.root / 'no-such-program.exe')])):
            with self.subTest(name=name):
                result = gate.run_step(name, command, self.root, self.root, os.environ.copy(), 10)
                self.assertEqual(result['status'], 'failed')
                self.assertEqual(result['command'], command)
                self.assertTrue(Path(result['log']).is_file())
                if name == 'nonzero':
                    self.assertEqual(result['returncode'], 7)
                    self.assertIn('intentional failure', Path(result['log']).read_text())
                else:
                    self.assertIn('error', result)

    def run_fixture_gate(self, failure=None, full=False):
        archive = self.make_archive()
        output = self.root / 'gate-results'
        def run(name, command, target, package, environment, timeout):
            if name == 'package-tests':
                result = {'status': 'passed', 'exit_code': 0, 'skipped': [], 'tests_run': 1,
                          'passed_tests': 1, 'discovered_tests': 1, 'subtests_run': 2,
                          'all_application_modules_from_package': True, 'all_qt_modules_from_package': True}
                if failure == 'skip':
                    result['skipped'] = [{'test': 'example', 'reason': 'QtTest unavailable'}]
                if failure == 'provenance':
                    result['all_qt_modules_from_package'] = False
                (target / 'package-tests').mkdir()
                (target / 'package-tests/tests.json').write_text(json.dumps(result))
            elif name == 'package-pe':
                result = {'passed': failure != 'pe', 'errors': ['missing DLL'] if failure == 'pe' else []}
                (target / 'package-pe.json').write_text(json.dumps(result))
            elif full:
                (target / (name + '-fixture.json')).write_text('{}')
            failed = failure == 'process' and name == 'package-startup'
            return {'name': name, 'command': command, 'status': 'failed' if failed else 'passed',
                    'returncode': 7 if failed else 0}
        patches = (patch.object(gate, 'os', SimpleNamespace(name='nt', environ={})),
                   patch.object(gate, 'run_step', side_effect=run),
                   patch.object(gate, 'verify_source', return_value={'fixture.py': 'source-digest'}),
                   patch.object(gate, 'input_snapshot', return_value={'fixture.py': 'test-digest'}))
        def release(package, target, root):
            return [('extension', ['fixture'], target / 'extension-fixture.json', 'fixture', {'scenario': 'fixture'})]
        with patches[0], patches[1], patches[2], patches[3], redirect_stdout(io.StringIO()), \
                patch.object(gate, 'release_steps', side_effect=release), \
                patch.object(gate, 'validate_evidence', side_effect=ValueError('Incomplete release evidence')
                             if failure == 'evidence' else None) as validate:
            code = gate.main(['--archive', str(archive), '--output', str(output), '--expected-tests', '1',
                              '--expected-sha256', gate.sha(archive)] + (['--full-release'] if full else []))
        if full and failure != 'process':
            validate.assert_called_once_with(output / 'extension-fixture.json', 'fixture',
                                             output / 'unpacked/fixture', expected={'scenario': 'fixture'})
        else:
            validate.assert_not_called()
        return code, json.loads((output / 'acceptance.json').read_text())

    def test_timeout_is_failed_and_process_is_reaped(self):
        result = gate.run_step('timeout', [sys.executable, '-c', 'import time; time.sleep(60)'],
                               self.root, self.root, os.environ.copy(), .2)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('timed out', result['error'])
        self.assertNotIn('cleanup_error', result)
        # An exclusive write can reopen the log once the process tree exits.
        with Path(result['log']).open('ab') as stream:
            stream.write(b'cleanup complete')

    def test_coordinator_pass_requires_all_steps_and_unmodified_package(self):
        code, report = self.run_fixture_gate()
        self.assertEqual(code, 0)
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(len(report['steps']), 3)
        self.assertTrue(report['archive_unchanged'] and report['package_unchanged'])

    def test_full_release_attaches_evidence_digest(self):
        code, report = self.run_fixture_gate(full=True)
        self.assertEqual(code, 0)
        self.assertTrue(report['full_release_requested'])
        self.assertEqual(len(report['steps']), 4)
        self.assertEqual(len(report['steps'][-1]['evidence_sha256']), 64)
        self.assertEqual(report['steps'][-1]['expected_scenario'], {'scenario': 'fixture'})

    def test_full_release_rejects_bad_evidence_despite_successful_process(self):
        code, report = self.run_fixture_gate('evidence', full=True)
        self.assertEqual(code, 1)
        self.assertEqual(report['steps'][-1]['status'], 'failed')
        self.assertIn('Incomplete release evidence', report['steps'][-1]['evidence_error'])

    def test_full_release_stops_after_failed_basic_process(self):
        code, report = self.run_fixture_gate('process', full=True)
        self.assertEqual(code, 1)
        self.assertEqual(len(report['steps']), 3)

    def test_coordinator_rejects_failed_startup_despite_successful_test_report(self):
        code, report = self.run_fixture_gate('process')
        self.assertEqual(code, 1)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['steps'][0]['returncode'], 7)

    def test_coordinator_rejects_skips_even_with_zero_exit_code(self):
        code, report = self.run_fixture_gate('skip')
        self.assertEqual(code, 1)
        self.assertIn('zero skips', report['error'])

    def test_coordinator_rejects_borrowed_runtime_even_with_passing_tests(self):
        code, report = self.run_fixture_gate('provenance')
        self.assertEqual(code, 1)
        self.assertIn('provenance', report['error'])

    def test_coordinator_rejects_dependency_errors_even_with_zero_exit_code(self):
        code, report = self.run_fixture_gate('pe')
        self.assertEqual(code, 1)
        self.assertIn('PE dependency', report['error'])


class PackagedRuntimeProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.package = Path(tempfile.gettempdir()).resolve() / 'isolated-acceptance-fixture'
        self.python = self.package / 'runtime/python.exe'
        self.application = {name: str(self.package / 'src' / (name.replace('.', '/') + '.py'))
                            for name in ('recovery_desktop.app', 'recovery_core.service')}
        self.qt = {'PySide6.QtTest': str(self.package / 'runtime/Lib/site-packages/PySide6/QtTest.pyd')}

    def test_accepts_only_the_supplied_package_runtime(self):
        packaged.validate_module_paths(self.package, self.python, self.application, self.qt)

    def test_rejects_developer_interpreter_or_modules(self):
        with self.assertRaisesRegex(ValueError, 'Python runtime'):
            packaged.validate_module_paths(self.package, sys.executable, self.application, self.qt)
        for kind in ('application', 'qt'):
            with self.subTest(kind=kind):
                application, qt = dict(self.application), dict(self.qt)
                target = application if kind == 'application' else qt
                target[next(iter(target))] = str(self.package.parent / 'other' / 'borrowed.py')
                with self.assertRaisesRegex(ValueError, 'escaped package'):
                    packaged.validate_module_paths(self.package, self.python, application, qt)

    def test_missing_qttest_cannot_silently_skip_regressions(self):
        with self.assertRaisesRegex(ValueError, 'QtTest was not loaded'):
            packaged.validate_module_paths(self.package, self.python, self.application,
                                           {'PySide6.QtCore': str(self.package / 'runtime/Lib/site-packages/PySide6/QtCore.pyd')})


if __name__ == '__main__':
    unittest.main()
