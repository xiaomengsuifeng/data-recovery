#!/usr/bin/env python3
"""Run repository tests against an isolated package's Python, Qt and application.

The repository supplies test fixtures/tools only. Product modules are preloaded
from the package and their origins are checked before and after the suite.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import traceback
import unittest

ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_module_paths(package, executable, application, qt):
    package = Path(package).resolve()
    require(Path(executable).resolve() == package / 'runtime/python.exe', 'Wrong packaged Python runtime')
    require(bool(application) and bool(qt), 'Missing application/Qt module provenance')
    require('recovery_desktop.app' in application and 'recovery_core.service' in application,
            'Application startup modules were not loaded')
    require('PySide6.QtTest' in qt, 'Packaged QtTest was not loaded')
    for modules, folder in ((application, package / 'src'), (qt, package / 'runtime/Lib/site-packages')):
        for name, path in modules.items():
            require(Path(path).is_absolute() and Path(path).resolve().is_relative_to(folder),
                    'Module import escaped package: ' + name)


def collect_provenance(package):
    application, qt, embedded = {}, {}, {}
    bootstrap = sys.modules['signature_bootstrap']
    chunks = bootstrap.zipstring_sequence
    dll = package / 'runtime/Lib/site-packages/shiboken6/shiboken6.abi3.dll'
    dll_bytes = dll.read_bytes()
    require(isinstance(chunks, list) and bool(chunks) and all(isinstance(chunk, str) for chunk in chunks),
            'Invalid embedded Qt ZIP chunks')
    require(all(chunk.encode('ascii') in dll_bytes for chunk in chunks), 'Embedded Qt ZIP escaped packaged DLL')
    embedded_zip = base64.b64decode(''.join(chunks))
    for name, module in list(sys.modules.items()):
        path = getattr(module, '__file__', None)
        if not path:
            continue
        prefix = name.split('.')[0]
        if prefix in ('recovery_core', 'recovery_desktop'):
            application[name] = str(Path(path).resolve())
        elif prefix in ('PySide6', 'shiboken6'):
            if Path(path).is_absolute():
                qt[name] = str(Path(path).resolve())
            else:
                loader = module.__loader__
                require(isinstance(loader, bootstrap.EmbeddableZipImporter), 'Unexpected virtual Qt loader')
                require(loader.zfile.fp.getvalue() == embedded_zip, 'Embedded Qt loader bytes differ')
                require(path in loader.zfile.namelist() and path.startswith('shibokensupport/')
                        and module.__spec__.origin is None, 'Unexpected embedded Qt member')
                embedded[name] = {'member': path, 'sha256': hashlib.sha256(loader.zfile.read(path)).hexdigest()}
    validate_module_paths(package, sys.executable, application, qt)
    return {'application_module_paths': application, 'qt_module_paths': qt,
            'qt_embedded_modules': embedded, 'all_application_modules_from_package': True,
            'all_qt_modules_from_package': True,
            'embedded_qt_zip': {'sha256': hashlib.sha256(embedded_zip).hexdigest(),
                                'container': str(dll), 'container_sha256': hashlib.sha256(dll_bytes).hexdigest(),
                                'all_chunks_found_in_packaged_dll': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--expected-tests', type=int, required=True)
    args = parser.parse_args(argv)
    if args.expected_tests < 1:
        parser.error('expected-tests must be positive')
    package, output = args.package.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.dont_write_bytecode = True
    report = {'schema_version': 1, 'status': 'failed', 'exit_code': 1, 'package': str(package),
              'executable': sys.executable, 'python': sys.version, 'expected_tests': args.expected_tests,
              'physical_media_tested': False, 'require_no_skips': True}
    try:
        require(os.name == 'nt', 'Packaged suite requires Windows')
        require(Path(sys.executable).resolve() == package / 'runtime/python.exe', 'Wrong packaged Python runtime')
        for directory in (package / 'src/recovery_core', package / 'src/recovery_desktop'):
            importlib.import_module(directory.name)
            for path in sorted(directory.rglob('*.py')):
                if path.stem not in ('__main__', '__init__'):
                    importlib.import_module('.'.join(path.relative_to(package / 'src').with_suffix('').parts))
        importlib.import_module('PySide6.QtTest')
        report['provenance_before'] = collect_provenance(package)
        sys.path.append(str(ROOT))
        from tools.run_automated_tests import RecordedResult, summarize
        # This helper also supports source suites; its source path is not needed here.
        sys.path[:] = [path for path in sys.path if Path(path).resolve() != ROOT / 'src']
        with (output / 'tests.log').open('x', encoding='utf-8') as log:
            suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'))
            discovered = suite.countTestCases()
            require(discovered == args.expected_tests, 'Unexpected discovered test count')
            result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=RecordedResult).run(suite)
        report.update(summarize(result, require_no_skips=True), discovered_tests=discovered)
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        report.update(collect_provenance(package), qt_platform=app.platformName(),
                      is_admin=bool(ctypes.windll.shell32.IsUserAnAdmin()))
        require(report['qt_platform'] == 'offscreen', 'Unexpected Qt platform')
        require(result.testsRun == discovered, 'Test suite did not complete')
    except Exception as error:
        report.update(status='failed', exit_code=1, acceptance_error=str(error), traceback=traceback.format_exc())
    with (output / 'tests.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps({key: report[key] for key in ('status', 'exit_code', 'expected_tests')}, ensure_ascii=False))
    return report['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())
