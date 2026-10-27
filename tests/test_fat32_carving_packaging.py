"""Content acceptance must execute and identify the portable package's code."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import run_fat32_carving_acceptance as acceptance


class Fat32CarvingRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'package'
        self.root.mkdir()
        self.script = self.root / 'validation/run_fat32_carving_acceptance.py'
        self.fixture = self.root / 'validation/fat32_carving_fixture.py'
        self.backend = self.root / 'vendor/tsk/bin'
        self.shared = dict(installed_runtime=True, executable=str(self.root / 'runtime/python.exe'),
                           modules={'run_fat32_acceptance': str(self.root / 'validation/run_fat32_acceptance.py')},
                           embedded_qt_modules={'PySide6.support.feature': {'source_verified': True}})
        self.enterContext(patch.object(acceptance, 'ROOT', self.root))
        self.enterContext(patch.object(acceptance, '__file__', str(self.script)))
        self.enterContext(patch.object(acceptance.fat32_carving_fixture, '__file__', str(self.fixture)))

    def test_extends_shared_gate_with_exact_content_fixture_and_tool(self):
        with patch.object(acceptance, 'metadata_runtime_evidence', return_value=copy.deepcopy(self.shared)) as shared:
            result = acceptance.runtime_evidence(True, self.backend)
        shared.assert_called_once_with(True, self.backend)
        self.assertEqual(result['modules']['fat32_carving_fixture'], str(self.fixture))
        self.assertEqual(result['modules']['run_fat32_carving_acceptance'], str(self.script))
        self.assertEqual(result['embedded_qt_modules'], self.shared['embedded_qt_modules'])

    def test_foreign_or_wrong_directory_fixture_and_tool_are_rejected(self):
        for owner, attribute, relative in ((acceptance, '__file__', 'run_fat32_carving_acceptance.py'),
                (acceptance.fat32_carving_fixture, '__file__', 'fat32_carving_fixture.py')):
            for wrong in (self.root / 'tests' / relative, self.root.parent / 'other-package/validation' / relative):
                with self.subTest(file=relative, wrong=wrong), patch.object(owner, attribute, str(wrong)), \
                        patch.object(acceptance, 'metadata_runtime_evidence', return_value=copy.deepcopy(self.shared)), \
                        self.assertRaisesRegex(AssertionError, 'import escaped'):
                    acceptance.runtime_evidence(True, self.backend)

    def test_shared_checker_from_another_package_cannot_approve_itself(self):
        for wrong in (self.root / 'tools/run_fat32_acceptance.py',
                      self.root.parent / 'other-package/validation/run_fat32_acceptance.py'):
            evidence = copy.deepcopy(self.shared)
            evidence['modules']['run_fat32_acceptance'] = str(wrong)
            with self.subTest(wrong=wrong), \
                    patch.object(acceptance, 'metadata_runtime_evidence', return_value=evidence), \
                    self.assertRaisesRegex(AssertionError, 'run_fat32_acceptance'):
                acceptance.runtime_evidence(True, self.backend)

    def test_shared_python_engine_and_qt_rejections_are_not_ignored(self):
        for reason in ('Python runtime', 'TSK directory', 'Qt import escaped', 'Embedded Qt loader bytes differ'):
            with self.subTest(reason=reason), \
                    patch.object(acceptance, 'metadata_runtime_evidence', side_effect=AssertionError(reason)), \
                    self.assertRaisesRegex(AssertionError, reason):
                acceptance.runtime_evidence(True, self.backend)


class Fat32CarvingEntryTests(unittest.TestCase):
    def test_source_flag_does_not_claim_installed_origin_and_hashes_actual_sources(self):
        import recovery_core.service
        import recovery_desktop.app

        root = Path(__file__).resolve().parents[1]
        self.assertEqual(acceptance.ROOT, root)
        evidence = acceptance.runtime_evidence(False, acceptance.ROOT / 'vendor/tsk/bin')
        self.assertFalse(evidence['installed_runtime'])
        hashes = acceptance.source_hashes()
        for name, module, relative in (
                ('run_fat32_carving_acceptance', acceptance, 'tools/run_fat32_carving_acceptance.py'),
                ('run_fat32_acceptance', sys.modules['run_fat32_acceptance'], 'tools/run_fat32_acceptance.py'),
                ('fat32_carving_fixture', acceptance.fat32_carving_fixture, 'tests/fat32_carving_fixture.py'),
                ('fat32_fixture', sys.modules['fat32_fixture'], 'tests/fat32_fixture.py')):
            path = root / relative
            self.assertEqual(Path(module.__file__).resolve(), path)
            self.assertEqual(evidence['modules'][name], str(path))
            self.assertEqual(hashes[relative], hashlib.sha256(path.read_bytes()).hexdigest())
        # The package suite preloads its application before importing repo tests.
        # Source mode records those actual imports without claiming package validation.
        for module in (recovery_core.service, recovery_desktop.app):
            path = Path(module.__file__).resolve()
            self.assertEqual(evidence['modules'][module.__name__], str(path))
            self.assertEqual(hashes[path.relative_to(root).as_posix()],
                             hashlib.sha256(path.read_bytes()).hexdigest())

    def test_installed_mode_refuses_source_interpreter_before_output_or_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'new-evidence'
            with patch.object(sys, 'argv', ['acceptance', '--installed-runtime', '--no-desktop',
                    '--output', str(output), '--tsk-bin', str(output)]), \
                    patch.object(acceptance.fat32_carving_fixture, 'create_fixture') as create_fixture:
                with self.assertRaisesRegex(AssertionError, 'Python runtime'):
                    acceptance.main()
                create_fixture.assert_not_called()
            self.assertFalse(output.exists())

    def test_existing_output_and_invalid_arguments_create_no_fixture(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            marker = output / 'keep.txt'
            marker.write_text('preserve evidence', encoding='utf-8')
            argv = ['acceptance', '--no-desktop', '--output', str(output), '--tsk-bin', str(output)]
            with patch.object(sys, 'argv', argv), \
                    patch.object(acceptance.fat32_carving_fixture, 'create_fixture') as create_fixture:
                with self.assertRaises(FileExistsError):
                    acceptance.main()
                create_fixture.assert_not_called()
            self.assertEqual(marker.read_text(encoding='utf-8'), 'preserve evidence')
            for option in (['--offset', '-1'], ['--offset', '2049'], ['--sector-size', '1024']):
                with self.subTest(option=option), patch.object(sys, 'argv', argv + option), \
                        patch.object(acceptance, 'runtime_evidence') as runtime, \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                    acceptance.main()
                self.assertEqual(failure.exception.code, 2)
                runtime.assert_not_called()

    def test_final_runtime_failure_is_preserved_in_failed_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'new-evidence'
            runtime = acceptance.runtime_evidence(False, acceptance.ROOT / 'vendor/tsk/bin')
            with patch.object(sys, 'argv', ['acceptance', '--no-desktop', '--output', str(output),
                                           '--tsk-bin', str(output)]), \
                    patch.object(acceptance, 'runtime_evidence',
                                 side_effect=[runtime, AssertionError('Final import escaped')]), \
                    patch.object(acceptance.fat32_carving_fixture, 'create_fixture',
                                 side_effect=RuntimeError('Stopped before constructing a fixture')), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(acceptance.main(), 1)
            report = json.loads((output / 'fat32-carving-acceptance.json').read_text(encoding='utf-8'))
            self.assertEqual(report['status'], 'failed')
            self.assertEqual(report['runtime_error'], 'Final import escaped')
            self.assertFalse(report['source_code_unchanged'])
            self.assertFalse((output / 'fixture').exists())

    def test_isolated_packaged_import_only_adds_adjacent_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            validation = Path(temporary) / 'package/validation'
            validation.mkdir(parents=True)
            for relative in ('tools/run_fat32_carving_acceptance.py', 'tools/run_fat32_acceptance.py',
                             'tests/fat32_fixture.py', 'tests/fat32_carving_fixture.py'):
                (validation / Path(relative).name).write_bytes((acceptance.ROOT / relative).read_bytes())
            script = validation / 'run_fat32_carving_acceptance.py'
            program = (
                'import importlib.util, pathlib, sys; '
                "sys.argv=['acceptance', '--installed-runtime']; "
                f'sys.path.append({str(acceptance.ROOT / "src")!r}); '
                'before=list(sys.path); '
                f"spec=importlib.util.spec_from_file_location('packaged_content', {str(script)!r}); "
                'module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); '
                f"assert pathlib.Path(module.fat32_carving_fixture.__file__).parent == pathlib.Path({str(validation)!r}); "
                f"assert pathlib.Path(sys.modules['fat32_fixture'].__file__).parent == pathlib.Path({str(validation)!r}); "
                'added=len(sys.path)-len(before); '
                f'assert added > 0 and sys.path == [{str(validation)!r}] * added + before'
            )
            completed = subprocess.run([sys.executable, '-I', '-B', '-c', program],
                                       capture_output=True, text=True, timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == '__main__':
    unittest.main()
