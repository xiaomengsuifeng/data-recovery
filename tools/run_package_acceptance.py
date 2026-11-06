#!/usr/bin/env python3
"""Unpack and verify a Windows ZIP, then run strict checks in that clean copy.

Needs the repository's audit extra (pefile). Never modifies the input ZIP or
existing package, writes devices, elevates, commits, or publishes artifacts.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import time
import traceback
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
from tools.release_checks import release_steps, validate_evidence
REQUIRED = ('runtime/python.exe', 'runtime/Lib/site-packages/PySide6/QtTest.pyd',
            'runtime/Lib/site-packages/PySide6/Qt6Test.dll', 'check_package.py')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def safe_name(name):
    value = PurePosixPath(name)
    require(bool(name) and value.as_posix() == name and not value.is_absolute()
            and '\\' not in name and ':' not in name and '..' not in value.parts,
            'Unsafe archive/manifest path: ' + name)
    return value


def unpack(archive, destination):
    """Validate all names first, then exclusively extract files under one root."""
    require(not destination.exists(), 'Unpack destination must be new')
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        require(0 < len(entries) <= 20000 and sum(item.file_size for item in entries) <= 4 * 1024**3,
                'Unexpected archive file count or expanded size')
        names, roots = set(), set()
        for item in entries:
            require(item.orig_filename == item.filename, 'Normalized archive name rejected')
            name = item.filename.rstrip('/') if item.is_dir() else item.filename
            parts = safe_name(name).parts
            require(name.casefold() not in names, 'Duplicate archive member')
            names.add(name.casefold())
            roots.add(parts[0])
            require(item.is_dir() or len(parts) >= 2, 'Archive must contain a package root directory')
            require((item.external_attr >> 16) & 0o170000 != 0o120000, 'Symlink archive member rejected')
        require(len(roots) == 1, 'Archive must have one package root')
        destination.mkdir(parents=True, exist_ok=False)
        for item in entries:
            path = destination.joinpath(*PurePosixPath(item.filename).parts)
            if item.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as incoming, path.open('xb') as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
    return destination / roots.pop()


def snapshot(root):
    result = {}
    for path in sorted(root.rglob('*')):
        require(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
                'Package link/path escaped unpacked directory')
        if path.is_file():
            result[path.relative_to(root).as_posix()] = {'size': path.stat().st_size, 'sha256': sha(path)}
    return result


def input_snapshot():
    return {str(path.relative_to(ROOT)): sha(path)
            for folder in ('tests', 'tools') for path in (ROOT / folder).rglob('*')
            if path.is_file() and path.suffix in ('.py', '.json', '.cpp', '.h', '.ps1')
            and '__pycache__' not in path.parts}


def verify_integrity(package, archive):
    manifest = json.loads((package / 'package-manifest.json').read_text(encoding='utf-8'))
    require(manifest.get('schema_version') == 1 and isinstance(manifest.get('files'), list), 'Invalid manifest')
    expected, names = {}, set()
    for row in manifest['files']:
        name = row['path']
        safe_name(name)
        require(name.casefold() not in names, 'Duplicate manifest path')
        names.add(name.casefold())
        require(name != 'package-manifest.json', 'Manifest cannot list itself')
        expected[name] = {'size': row['size'], 'sha256': row['sha256']}
    for name in REQUIRED:
        require(name in expected, 'Missing required package component: ' + name)
    actual = snapshot(package)
    require(set(actual) == set(expected) | {'package-manifest.json'}, 'Package/manifest file set differs')
    require(all(actual[name] == row for name, row in expected.items()), 'Package bytes differ from manifest')
    with zipfile.ZipFile(archive) as source:
        entries = [item for item in source.infolist() if not item.is_dir()]
        require(len(entries) == len(actual) and {item.filename for item in entries}
                == {package.name + '/' + name for name in actual}, 'ZIP file set differs')
        for name, row in actual.items():
            member = package.name + '/' + name
            require(source.getinfo(member).file_size == row['size'], 'ZIP member size differs: ' + name)
            with source.open(member) as incoming:
                require(hashlib.file_digest(incoming, 'sha256').hexdigest() == row['sha256'],
                        'ZIP member bytes differ: ' + name)
    return {'status': 'passed', 'manifest_sha256': actual['package-manifest.json']['sha256'], 'files': actual}


def verify_source(package):
    source = {path.relative_to(ROOT / 'src').as_posix(): sha(path)
              for path in (ROOT / 'src').rglob('*.py') if '__pycache__' not in path.parts}
    bundled = {path.relative_to(package / 'src').as_posix(): sha(path)
               for path in (package / 'src').rglob('*.py') if '__pycache__' not in path.parts}
    require(source and source == bundled, 'Package product source differs from tested checkout')
    return source


def run_step(name, command, output, package, environment, timeout):
    started = time.monotonic()
    row = {'name': name, 'command': command, 'cwd': str(package), 'status': 'failed', 'returncode': None,
           'log': str(output / (name + '.log'))}
    try:
        with Path(row['log']).open('xb') as log:
            process = subprocess.Popen(command, cwd=package, env=environment, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, shell=False)
            try:
                row['returncode'] = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                descendants = None
                try:
                    if os.name == 'nt':
                        from tools.validate_windows import _WindowsDescendants
                        descendants = _WindowsDescendants(process.pid)
                        taskkill = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/taskkill.exe'
                        cleanup = subprocess.run([str(taskkill), '/PID', str(process.pid), '/T', '/F'],
                                                 stdout=log, stderr=subprocess.STDOUT, check=False, timeout=30,
                                                 creationflags=subprocess.CREATE_NO_WINDOW)
                        if cleanup.returncode:
                            row['cleanup_error'] = 'taskkill returned ' + str(cleanup.returncode)
                except Exception as error:
                    row['cleanup_error'] = str(error)
                finally:
                    try:
                        if process.poll() is None:
                            process.kill()
                        process.wait(timeout=30)
                        if descendants is not None:
                            descendants.wait(timeout=30)
                    finally:
                        if descendants is not None:
                            descendants.close()
                raise RuntimeError('Package check timed out')
        row['status'] = 'passed' if row['returncode'] == 0 else 'failed'
    except Exception as error:
        row['error'] = str(error)
    row['elapsed_seconds'] = round(time.monotonic() - started, 6)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--expected-tests', type=int, required=True)
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--timeout', type=int, default=1200, help='Maximum seconds per subprocess')
    parser.add_argument('--full-release', action='store_true',
                        help='Also require synthetic recovery, 100 native desktop cycles, and four detail-window scales')
    args = parser.parse_args(argv)
    if args.expected_tests < 1 or args.timeout < 1 or not re.fullmatch('[0-9a-fA-F]{64}', args.expected_sha256):
        parser.error('Positive counts/timeouts and a SHA-256 digest are required')
    archive, output = args.archive.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = {'schema_version': 1, 'status': 'failed', 'started_utc': datetime.now(timezone.utc).isoformat(),
              'archive': str(archive), 'expected_tests': args.expected_tests, 'require_no_skips': True,
              'physical_media_tested': False, 'published': False, 'steps': []}
    report['full_release_requested'] = args.full_release
    try:
        require(os.name == 'nt', 'Package execution acceptance requires Windows')
        report['archive_sha256'] = sha(archive)
        report['archive_bytes'] = archive.stat().st_size
        require(report['archive_sha256'] == args.expected_sha256.lower(), 'Unexpected archive SHA-256')
        inputs = input_snapshot()
        package = unpack(archive, output / 'unpacked')
        report['package'] = str(package)
        report['integrity_before'] = verify_integrity(package, archive)
        report['source_files'] = verify_source(package)
        environment = dict(os.environ, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', QT_QPA_PLATFORM='offscreen')
        for key in ('PYTHONPATH', 'PYTHONHOME', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'):
            environment.pop(key, None)
        temporary = output / 'temporary'
        temporary.mkdir()
        environment.update(TEMP=str(temporary), TMP=str(temporary))
        python = [str(package / 'runtime/python.exe'), '-B']
        commands = [
            ('package-startup', python + [str(package / 'check_package.py')]),
            ('package-tests', python + [str(ROOT / 'tools/run_packaged_tests.py'), '--package', str(package),
                                       '--output', str(output / 'package-tests'), '--expected-tests', str(args.expected_tests)]),
            ('package-pe', [sys.executable, '-B', str(ROOT / 'tools/audit_windows_pe.py'), str(package),
                            '--output', str(output / 'package-pe.json')]),
        ]
        for name, command in commands:
            row = run_step(name, command, output, package, environment, args.timeout)
            report['steps'].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
        if args.full_release:
            require(all(row['status'] == 'passed' for row in report['steps']), 'Basic package checks failed')
            environment['QT_QPA_PLATFORM'] = 'windows'
            for name, command, evidence, kind, expected in release_steps(package, output, ROOT):
                row = run_step(name, command, output, package, environment, args.timeout)
                row['evidence'] = str(evidence)
                row['expected_scenario'] = expected
                try:
                    require(row['status'] == 'passed', 'Release process failed')
                    validate_evidence(evidence, kind, package, expected=expected)
                    row['evidence_sha256'] = sha(evidence)
                except Exception as error:
                    row.update(status='failed', evidence_error=str(error))
                report['steps'].append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
        report['integrity_after'] = verify_integrity(package, archive)
        require(report['integrity_before'] == report['integrity_after'], 'Package changed during acceptance')
        require(sha(archive) == report['archive_sha256'], 'Archive changed during acceptance')
        require(verify_source(package) == report['source_files'], 'Product source changed during acceptance')
        require(input_snapshot() == inputs, 'Test/tool inputs changed during acceptance')
        report['test_tool_inputs'] = inputs
        tests = json.loads((output / 'package-tests/tests.json').read_text(encoding='utf-8'))
        pe = json.loads((output / 'package-pe.json').read_text(encoding='utf-8'))
        require(all(row['status'] == 'passed' for row in report['steps']), 'One or more package processes failed')
        require(tests['status'] == 'passed' and tests['exit_code'] == 0 and tests['skipped'] == []
                and tests['tests_run'] == tests['passed_tests'] == tests['discovered_tests'] == args.expected_tests,
                'Package suite did not pass with zero skips')
        require(tests['all_application_modules_from_package'] and tests['all_qt_modules_from_package'],
                'Package runtime provenance failed')
        require(pe['passed'] is True and pe['errors'] == [], 'PE dependency audit failed')
        report.update(status='passed', package_unchanged=True, archive_unchanged=True, source_inputs_unchanged=True,
                      tests_run=tests['tests_run'], subtests_run=tests['subtests_run'], skipped=0,
                      test_report_sha256=sha(output / 'package-tests/tests.json'), pe_report_sha256=sha(output / 'package-pe.json'))
    except Exception as error:
        report.update(error=str(error), traceback=traceback.format_exc())
    report['completed_utc'] = datetime.now(timezone.utc).isoformat()
    with (output / 'acceptance.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'status': report['status'], 'report': str(output / 'acceptance.json'),
                      'error': report.get('error')}, ensure_ascii=False))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
