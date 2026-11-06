"""Portable acceptance provenance and validation-material packaging contracts."""
import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from tools import build_windows_bundle as bundle
from tools import run_fat32_acceptance as acceptance


class Fat32InstalledRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "package"
        self.root.mkdir()
        self.executable = self.root / "runtime/python.exe"
        self.tsk = self.root / "vendor/tsk/bin"
        self.modules = {
            "recovery_core": str(self.root / "src/recovery_core/__init__.py"),
            "recovery_core.service": str(self.root / "src/recovery_core/service.py"),
            "recovery_desktop.app": str(self.root / "src/recovery_desktop/app.py"),
            "PySide6.QtWidgets": str(self.root / "runtime/Lib/site-packages/PySide6/QtWidgets.pyd"),
            "shiboken6.Shiboken": str(self.root / "runtime/Lib/site-packages/shiboken6/Shiboken.pyd"),
            "fat32_fixture": str(self.root / "validation/fat32_fixture.py"),
            "run_fat32_acceptance": str(self.root / "validation/run_fat32_acceptance.py"),
            "run_fat32_desktop_acceptance": str(self.root / "validation/run_fat32_desktop_acceptance.py"),
        }
        self.root_patch = patch.object(acceptance, "ROOT", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def test_accepts_one_package_for_interpreter_modules_fixture_and_backend(self):
        acceptance.validate_installed_runtime(self.executable, self.modules, self.tsk)

    def test_rejects_repo_or_other_package_module_before_acceptance(self):
        for name in self.modules:
            for outside in (Path(__file__).resolve().parent / "foreign.py",
                            self.root.parent / "other-package/src/foreign.py"):
                with self.subTest(module=name, outside=outside):
                    modules = dict(self.modules, **{name: str(outside)})
                    with self.assertRaisesRegex(AssertionError, "import escaped"):
                        acceptance.validate_installed_runtime(self.executable, modules, self.tsk)

    def test_rejects_same_package_wrong_source_directory(self):
        for name, wrong in (("fat32_fixture", "tests/fat32_fixture.py"),
                            ("recovery_core.service", "validation/service.py"),
                            ("PySide6.QtWidgets", "src/PySide6/QtWidgets.pyd"),
                            ("shiboken6.Shiboken", "src/shiboken6/Shiboken.pyd"),
                            ("run_fat32_acceptance", "tools/run_fat32_acceptance.py")):
            with self.subTest(module=name):
                modules = dict(self.modules, **{name: str(self.root / wrong)})
                with self.assertRaisesRegex(AssertionError, "import escaped"):
                    acceptance.validate_installed_runtime(self.executable, modules, self.tsk)

    def test_rejects_other_interpreter_and_backend(self):
        with self.assertRaisesRegex(AssertionError, "Python runtime"):
            acceptance.validate_installed_runtime(sys.executable, self.modules, self.tsk)
        with self.assertRaisesRegex(AssertionError, "TSK directory"):
            acceptance.validate_installed_runtime(self.executable, self.modules,
                                                  self.root.parent / "other-package/vendor/tsk/bin")

    def test_hashes_actual_package_sources_and_independent_generator(self):
        paths = {"src/recovery_core/__init__.py": "packaged core",
                 "src/recovery_core/service.py": "packaged service",
                 "src/recovery_desktop/__init__.py": "packaged desktop",
                 "src/recovery_desktop/app.py": "packaged window",
                 "validation/run_fat32_acceptance.py": "packaged core acceptance",
                 "validation/run_fat32_desktop_acceptance.py": "packaged desktop acceptance",
                 "validation/fat32_fixture.py": "packaged independent generator"}
        for relative, content in paths.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        desktop = SimpleNamespace(__file__=str(self.root / "src/recovery_desktop/__init__.py"))
        with patch.object(acceptance, "__file__", str(self.root / "validation/run_fat32_acceptance.py")), \
                patch.object(acceptance.recovery_core, "__file__", str(self.root / "src/recovery_core/__init__.py")), \
                patch.object(acceptance.fat32_fixture, "__file__", str(self.root / "validation/fat32_fixture.py")), \
                patch.dict(sys.modules, recovery_desktop=desktop):
            hashes = acceptance.sources(desktop_script=self.root / "validation/run_fat32_desktop_acceptance.py")
        self.assertEqual(hashes, {path: hashlib.sha256(content.encode()).hexdigest()
                                  for path, content in paths.items()})


class Fat32EmbeddedQtTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.container = self.root / "runtime/Lib/site-packages/shiboken6/shiboken6.abi3.dll"
        self.container.parent.mkdir(parents=True)
        self.member = "shibokensupport/feature.py"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(self.member, b"independent support module bytes\n")
            archive.writestr("outside.py", b"unexpected namespace")
        self.archive_bytes = data.getvalue()
        encoded = base64.encodebytes(self.archive_bytes).decode("ascii")
        self.chunks = [encoded[:80], encoded[80:]]
        self.container.write_bytes(b"synthetic DLL\0" + b"\0".join(chunk.encode("ascii") for chunk in self.chunks))

        class EmbeddableZipImporter:
            pass

        self.importer = EmbeddableZipImporter
        self.bootstrap = SimpleNamespace(zipstring_sequence=self.chunks, EmbeddableZipImporter=self.importer)
        self.loader = self.importer()
        self.loader.zfile = zipfile.ZipFile(io.BytesIO(self.archive_bytes))
        self.addCleanup(self.loader.zfile.close)
        self.module = SimpleNamespace(__file__=self.member, __loader__=self.loader,
                                      __spec__=SimpleNamespace(origin=None))
        self.name = "PySide6.support.feature"
        self.root_patch = patch.object(acceptance, "ROOT", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.bootstrap_patch = patch.dict(sys.modules, signature_bootstrap=self.bootstrap)
        self.bootstrap_patch.start()
        self.addCleanup(self.bootstrap_patch.stop)

    def test_valid_virtual_module_is_bound_to_exact_packaged_dll_zip_and_member(self):
        result = acceptance.embedded_qt_evidence({self.name: self.module}, self.container)
        evidence = result[self.name]
        self.assertTrue(evidence["source_verified"])
        self.assertEqual(evidence["member"], self.member)
        self.assertEqual(evidence["container"], str(self.container))
        self.assertEqual(evidence["container_sha256"], acceptance.digest(self.container))
        self.assertEqual(evidence["archive_sha256"], hashlib.sha256(self.archive_bytes).hexdigest())
        self.assertEqual(evidence["sha256"], hashlib.sha256(self.loader.zfile.read(self.member)).hexdigest())

    def test_wrong_loader_origin_or_member_cannot_impersonate_embedded_module(self):
        for field, value, message in (("__loader__", object(), "loader"),
                ("__spec__", SimpleNamespace(origin=str(self.root / "foreign.py")), "origin"),
                ("__spec__", None, "origin"),
                ("__file__", "outside.py", "member"),
                ("__file__", "shibokensupport/../outside.py", "member"),
                ("__file__", "shibokensupport/missing.py", "member")):
            with self.subTest(field=field, value=value), patch.object(self.module, field, value), \
                    self.assertRaisesRegex(AssertionError, message):
                acceptance.embedded_qt_evidence({self.name: self.module}, self.container)
        with self.assertRaisesRegex(AssertionError, "member"):
            acceptance.embedded_qt_evidence({"recovery_core.feature": self.module}, self.container)

    def test_changed_loader_zip_or_missing_dll_chunks_are_rejected(self):
        other = io.BytesIO()
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr(self.member, b"injected different code")
        with zipfile.ZipFile(io.BytesIO(other.getvalue())) as archive, \
                patch.object(self.loader, "zfile", archive), \
                self.assertRaisesRegex(AssertionError, "loader bytes differ"):
            acceptance.embedded_qt_evidence({self.name: self.module}, self.container)
        self.container.write_bytes(b"DLL without the claimed ZIP bytes")
        with self.assertRaisesRegex(AssertionError, "chunks are absent"):
            acceptance.embedded_qt_evidence({self.name: self.module}, self.container)

    def test_foreign_container_and_missing_bootstrap_fail_closed(self):
        with self.assertRaisesRegex(AssertionError, "container escaped"):
            acceptance.embedded_qt_evidence({self.name: self.module}, self.root / "foreign.dll")
        with patch.dict(sys.modules, signature_bootstrap=None), self.assertRaisesRegex(AssertionError, "bootstrap"):
            acceptance.embedded_qt_evidence({self.name: self.module}, self.container)


class Fat32AcceptanceEntryTests(unittest.TestCase):
    def test_old_or_missing_helper_capability_fails_before_any_acceptance_case(self):
        for capability in (None, "fat32-recovery-v1", "fat32-recovery-v99"):
            with self.subTest(capability=capability), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "evidence"
                backend = SimpleNamespace(versions={"fat32-recovery": capability}, executables={})
                with patch.object(sys, "argv", ["run_fat32_acceptance.py", "--output", str(output),
                                                 "--tsk-bin", str(root)]), \
                        patch.object(acceptance, "runtime_evidence", return_value={}), \
                        patch.object(acceptance, "sources", return_value={}), \
                        patch.object(acceptance, "Tsk", return_value=backend), \
                        patch.object(acceptance, "check_case") as check_case, redirect_stdout(io.StringIO()):
                    self.assertEqual(acceptance.main(), 1)
                check_case.assert_not_called()
                evidence = json.loads((output / "acceptance.json").read_text(encoding="utf-8"))
                self.assertFalse(evidence["passed"])
                self.assertIn(acceptance.FAT32_CAPABILITY, evidence["error"]["message"])
                self.assertEqual(evidence["cases"], [])

    def test_enhanced_helper_runs_active_second_as_a_positive_case(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "evidence"
            backend = SimpleNamespace(versions={"fat32-recovery": acceptance.FAT32_CAPABILITY}, executables={})
            with patch.object(sys, "argv", ["run_fat32_acceptance.py", "--output", str(output),
                                             "--tsk-bin", str(root)]), \
                    patch.object(acceptance, "runtime_evidence", return_value={}), \
                    patch.object(acceptance, "sources", return_value={}), \
                    patch.object(acceptance, "Tsk", return_value=backend), \
                    patch.object(acceptance, "check_case", return_value={"passed": True}) as check_case, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(acceptance.main(), 0)
            self.assertEqual([(call.args[0].name, call.kwargs) for call in check_case.call_args_list],
                             [("mirrored", {"resume": True}), ("mbr-offset", {"offset": 128}),
                              ("active-first", {"active_fat": 0}), ("active-second", {"active_fat": 1})])
            evidence = json.loads((output / "acceptance.json").read_text(encoding="utf-8"))
            self.assertTrue(evidence["passed"])
            self.assertEqual(len(evidence["cases"]), 4)
            self.assertNotIn("active_second_rejected", evidence)

    def test_upstream_active_second_failure_is_preserved_only_as_a_diagnostic(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backend = SimpleNamespace(command=lambda *args: ["fls.exe"], timeout=1)
            completed = subprocess.CompletedProcess(["fls.exe"], 1, b"partial upstream listing\n", b"old FAT layout\n")
            with patch.object(acceptance.subprocess, "run", return_value=completed):
                result = acceptance.native_listing(backend, root / "fixture.img", 0, root, active_fat=1)
            self.assertEqual(result["returncode"], 1)
            self.assertEqual(result["role"], "upstream_diagnostic")
            self.assertFalse(result["validates_enhanced_recovery"])
            self.assertFalse(result["exit_success_required"])
            self.assertEqual((root / "native-fls.stdout.bin").read_bytes(), completed.stdout)
            self.assertEqual((root / "native-fls.stderr.bin").read_bytes(), completed.stderr)
            self.assertEqual(result["stdout_sha256"], hashlib.sha256(completed.stdout).hexdigest())
            self.assertEqual(json.loads((root / "native-fls.json").read_text(encoding="utf-8")), result)

    def test_upstream_baseline_rejection_still_fails_with_preserved_diagnostics(self):
        for active_fat in (None, 0):
            with self.subTest(active_fat=active_fat), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                backend = SimpleNamespace(command=lambda *args: ["fls.exe"], timeout=1)
                completed = subprocess.CompletedProcess(["fls.exe"], 1, b"", b"invalid baseline\n")
                with patch.object(acceptance.subprocess, "run", return_value=completed), \
                        self.assertRaisesRegex(AssertionError, "Native TSK rejected"):
                    acceptance.native_listing(backend, root / "fixture.img", 0, root, active_fat=active_fat)
                evidence = json.loads((root / "native-fls.json").read_text(encoding="utf-8"))
                self.assertTrue(evidence["exit_success_required"])
                self.assertFalse(evidence["validates_enhanced_recovery"])

    def test_existing_evidence_directory_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            marker = output / "keep.txt"
            marker.write_text("existing evidence", encoding="utf-8")
            with patch.object(sys, "argv", ["run_fat32_acceptance.py", "--output", str(output),
                                             "--tsk-bin", str(output)]), patch.object(acceptance, "Tsk") as tsk:
                with self.assertRaises(FileExistsError):
                    acceptance.main()
            tsk.assert_not_called()
            self.assertEqual(marker.read_text(encoding="utf-8"), "existing evidence")

    def test_installed_flag_rejects_source_python_before_creating_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "new-evidence"
            with patch.object(sys, "argv", ["run_fat32_acceptance.py", "--installed-runtime",
                                             "--output", str(output), "--tsk-bin", str(output)]):
                with self.assertRaisesRegex(AssertionError, "Python runtime"):
                    acceptance.main()
            self.assertFalse(output.exists())

    def test_source_mode_reports_actual_imports_and_fixture_digest(self):
        evidence = acceptance.runtime_evidence(False, acceptance.ROOT / "vendor/tsk/bin")
        self.assertFalse(evidence["installed_runtime"])
        self.assertEqual(evidence["modules"]["fat32_fixture"],
                         str(Path(acceptance.fat32_fixture.__file__).resolve()))
        self.assertEqual(acceptance.sources()["tests/fat32_fixture.py"],
                         acceptance.digest(acceptance.fat32_fixture.__file__))

    def test_isolated_import_uses_adjacent_fixture_without_adding_repository_src(self):
        # Simulate embedded Python's fixed module search path without building a
        # distributable or depending on an installed Windows runtime archive.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            validation = root / "validation"
            validation.mkdir()
            (validation / "run_fat32_acceptance.py").write_bytes(Path(acceptance.__file__).read_bytes())
            (validation / "run_fat32_desktop_acceptance.py").write_bytes(
                (acceptance.ROOT / "tools/run_fat32_desktop_acceptance.py").read_bytes())
            (validation / "fat32_fixture.py").write_bytes(Path(acceptance.fat32_fixture.__file__).read_bytes())
            for name in ("run_fat32_acceptance.py", "run_fat32_desktop_acceptance.py"):
                with self.subTest(tool=name):
                    program = (
                        "import importlib.util, pathlib, sys; "
                        "sys.argv=['test', '--installed-runtime']; "
                        f"sys.path.append({str(acceptance.ROOT / 'src')!r}); "
                        "before=list(sys.path); "
                        f"spec=importlib.util.spec_from_file_location('packaged_acceptance', {str(validation / name)!r}); "
                        "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
                        f"assert pathlib.Path(sys.modules['fat32_fixture'].__file__).parent == pathlib.Path({str(validation)!r}); "
                        "added=len(sys.path)-len(before); "
                        f"assert added > 0 and sys.path == [{str(validation)!r}] * added + before"
                    )
                    completed = subprocess.run([sys.executable, "-I", "-B", "-c", program],
                                               capture_output=True, text=True, timeout=30)
                    self.assertEqual(completed.returncode, 0, completed.stderr)


class Fat32ValidationMaterialTests(unittest.TestCase):
    def test_runtime_lock_extracts_qttest_acceptance_components(self):
        lock = json.loads((bundle.ROOT / "tools/runtime-lock.json").read_text(encoding="utf-8"))
        runtime = next(item for item in lock["archives"]
                       if item["filename"].startswith("PySide6_Essentials-"))
        components = ("PySide6/QtTest.pyd", "PySide6/QtTest.pyi", "PySide6/Qt6Test.dll")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path, output = root / "runtime.whl", root / "runtime"
            with zipfile.ZipFile(archive_path, "x") as archive:
                for relative in (*components, "PySide6/QtNetwork.pyd"):
                    archive.writestr(relative, relative.encode("ascii"))
            bundle.unpack(archive_path, output, runtime.get("prefix", ""), runtime["include"])
            for relative in components:
                with self.subTest(component=relative):
                    self.assertEqual((output / relative).read_bytes(), relative.encode("ascii"))
            self.assertFalse((output / "PySide6/QtNetwork.pyd").exists())

    def test_helper_staging_requires_bound_complete_fault_evidence(self):
        for fault in (None, 'failed', 'cases', 'result_hash', 'harness_hash', 'report_failed',
                      'missing_cases', 'selftest', 'changed_source'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / 'package'
                (output / 'vendor/tsk/bin').mkdir(parents=True)
                inputs = ('tools/native/fat32_scan.cpp', 'tools/build_fat32_helper.py',
                          'tools/runtime-lock.json', 'tools/native/test_fat32_io.cpp',
                          'tools/native/test_fat32_io.py', 'tests/fat32_fixture.py')
                for relative in (*inputs, 'tools/native/README.md'):
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(relative, encoding='utf-8')

                def build_helper(command, **_kwargs):
                    build_output = Path(command[command.index('--output') + 1])
                    helper = build_output / 'bin/fat32-scan.exe'
                    harness = build_output / 'io-test/test-fat32-io.exe'
                    for path in (helper, harness):
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(path.name.encode())
                    report = {'passed': fault != 'report_failed', 'cases': [{}] * (14 if fault == 'missing_cases' else 15),
                              'harness_sha256': bundle.sha(harness), 'aligned_sticky_selftest': {
                                  'returncode': 1 if fault == 'selftest' else 0,
                                  'stdout': 'aligned_read_and_sticky_failure_cases=36\n'}}
                    result = build_output / 'io-test-result.json'
                    result.write_text(json.dumps(report), encoding='utf-8')
                    gate = {'passed': fault != 'failed', 'cases': 50 if fault == 'cases' else 51,
                            'result': result.name, 'result_sha256': bundle.sha(result),
                            'harness': 'io-test/test-fat32-io.exe', 'harness_sha256': bundle.sha(harness)}
                    if fault in ('result_hash', 'harness_hash'):
                        gate['result_sha256' if fault == 'result_hash' else 'harness_sha256'] = 'bad'
                    evidence = {'outputs': {'bin/fat32-scan.exe': bundle.sha(helper)},
                                'inputs': {relative: bundle.sha(root / relative) for relative in inputs},
                                'io_gate': gate}
                    (build_output / 'build-manifest.json').write_text(json.dumps(evidence), encoding='utf-8')
                    if fault == 'changed_source':
                        (root / 'tools/native/test_fat32_io.cpp').write_bytes(b'changed')
                    return subprocess.CompletedProcess(command, 0, b'', b'')

                with patch.object(bundle, 'ROOT', root), patch.object(bundle.subprocess, 'run', side_effect=build_helper):
                    if fault:
                        with self.assertRaises(ValueError):
                            bundle.stage_fat32_helper(root / 'cache', output)
                        self.assertFalse((output / 'vendor/tsk/bin/fat32-scan.exe').exists())
                    else:
                        bundle.stage_fat32_helper(root / 'cache', output)
                        for name in ('test_fat32_io.cpp', 'test_fat32_io.py'):
                            self.assertEqual((output / 'native' / name).read_bytes(),
                                             (root / 'tools/native' / name).read_bytes())
                        self.assertTrue(json.loads((output / 'native/io-test-result.json').read_text())['passed'])
                        self.assertFalse((output / 'native/test-fat32-io.exe').exists())

    def test_builder_includes_fixture_and_tools_in_manifest_and_zip(self):
        # A tiny fake runtime tests packaging mechanics only; no release is built.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, cache, output = root / "source", root / "cache", root / "output"
            cache.mkdir()
            source_files = (
                "src/recovery_core/__init__.py", "docs/windows-testing.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
                "tools/windows/launch.pyw", "tools/windows/Install-Shortcut.ps1", "tools/windows/check_package.py",
                "tools/windows/New-RecoveryFixture.ps1", "tools/windows/Invoke-RecoveryValidation.ps1",
                "tools/windows/Invoke-LiveVolumeValidation.ps1", "tools/live_volume_validation.py",
                "tools/run_desktop_acceptance.py", "tools/run_extended_acceptance.py", "tools/run_office_acceptance.py",
                "tools/usb_recovery_validation.py", "tools/run_fat32_acceptance.py",
                "tools/run_fat32_desktop_acceptance.py", "tools/run_fat32_carving_acceptance.py",
                "tools/run_fat_extensions_acceptance.py", "tests/legacy_fat_fixture.py",
                "tools/native/test_fat32_features.py",
                "tests/fat32_fixture.py", "tests/fat32_carving_fixture.py", "tests/integration/fixture-source.md")
            for relative in source_files:
                path = source / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture for " + relative, encoding="utf-8")
            runtime = cache / "runtime.zip"
            with zipfile.ZipFile(runtime, "x") as archive:
                for relative in ("runtime/pythonw.exe", "runtime/python313.dll",
                                 "runtime/Lib/site-packages/PySide6/QtWidgets.pyd",
                                 "runtime/Lib/site-packages/PySide6/QtTest.pyd",
                                 "runtime/Lib/site-packages/PySide6/Qt6Test.dll",
                                 "runtime/Lib/site-packages/PySide6/plugins/platforms/qwindows.dll",
                                 "vendor/tsk/bin/fls.exe", "vendor/tsk/bin/icat.exe"):
                    archive.writestr(relative, b"test placeholder")
            lock = {"version": "unit-test", "archives": [{"filename": runtime.name, "target": ".",
                    "size": runtime.stat().st_size, "sha256": bundle.sha(runtime)}]}
            (source / "tools/runtime-lock.json").write_text(json.dumps(lock), encoding="utf-8")
            def compiled_helper(_cache, destination):
                for relative, data in (("vendor/tsk/bin/fat32-scan.exe", b"synthetic compiled helper"),
                                       ("native/fat32-helper-build.json", b"{}"),
                                       ("native/fat32_scan.cpp", b"synthetic native source"),
                                       ("native/test_fat32_io.cpp", b"synthetic fault harness"),
                                       ("native/test_fat32_io.py", b"synthetic fault runner"),
                                       ("native/io-test-result.json", b"{}")):
                    path = destination / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)

            with patch.object(bundle, "ROOT", source), patch.object(bundle, "stage_fat32_helper", compiled_helper):
                zip_path = bundle.build(cache, output)
            manifest = json.loads((output / "package-manifest.json").read_text(encoding="utf-8"))
            entries = {entry["path"]: entry for entry in manifest["files"]}
            with zipfile.ZipFile(zip_path) as archive:
                for relative in ("vendor/tsk/bin/fat32-scan.exe", "native/fat32-helper-build.json", "native/fat32_scan.cpp",
                                 "runtime/Lib/site-packages/PySide6/QtTest.pyd",
                                 "runtime/Lib/site-packages/PySide6/Qt6Test.dll",
                                 "native/test_fat32_io.cpp", "native/test_fat32_io.py", "native/io-test-result.json"):
                    expected = (output / relative).read_bytes()
                    self.assertEqual(entries[relative]["sha256"], hashlib.sha256(expected).hexdigest())
                    self.assertEqual(archive.read("output/" + relative), expected)
                for origin in ("tools/run_fat32_acceptance.py", "tools/run_fat32_desktop_acceptance.py",
                               "tools/run_fat32_carving_acceptance.py", "tests/fat32_fixture.py",
                               "tools/run_fat_extensions_acceptance.py", "tests/legacy_fat_fixture.py",
                               "tests/fat32_carving_fixture.py", "tools/native/test_fat32_features.py"):
                    with self.subTest(origin=origin):
                        destination = "validation/" + Path(origin).name
                        expected = (source / origin).read_bytes()
                        self.assertEqual((output / destination).read_bytes(), expected)
                        self.assertEqual(entries[destination]["sha256"], hashlib.sha256(expected).hexdigest())
                        self.assertEqual(entries[destination]["size"], len(expected))
                        self.assertEqual(archive.read("output/" + destination), expected)
            self.assertFalse((output / "tests/fat32_fixture.py").exists())

            unpack = bundle.unpack
            for filename in ("QtTest.pyd", "Qt6Test.dll"):
                with self.subTest(missing_component=filename):
                    missing = "runtime/Lib/site-packages/PySide6/" + filename
                    incomplete = root / ("missing-" + filename)

                    def unpack_without_component(archive, target, prefix="", include=None):
                        unpack(archive, target, prefix, include)
                        (target / missing).unlink()

                    with patch.object(bundle, "ROOT", source), \
                            patch.object(bundle, "stage_fat32_helper", compiled_helper), \
                            patch.object(bundle, "unpack", unpack_without_component):
                        with self.assertRaisesRegex(ValueError, "Missing package component") as error:
                            bundle.build(cache, incomplete)
                    self.assertIn(missing, str(error.exception))
                    self.assertFalse((incomplete / "package-manifest.json").exists())
                    self.assertFalse(incomplete.with_name(incomplete.name + ".zip").exists())


if __name__ == "__main__":
    unittest.main()
