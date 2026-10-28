"""Explicit fault gate for a separately compiled, test-only native executable."""
from pathlib import Path
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / 'tests'))
from fat32_fixture import create_fixture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--harness', required=True, type=Path)
    parser.add_argument('--result', required=True, type=Path)
    args = parser.parse_args()
    binary = args.harness.resolve(strict=True)
    report = {'schema_version': 1, 'passed': False, 'harness': str(binary),
              'harness_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(), 'cases': []}
    try:
        with tempfile.TemporaryDirectory(prefix='shihui-fat32-io-') as temp:
            directory = Path(temp) / 'fixture'
            create_fixture(directory)
            image = directory / 'fat32.img'
            for mode in ('error', 'eof', 'short'):
                for phase in ('geometry', 'fs', 'extract', 'icat', 'listing'):
                    command = [str(binary), phase, mode]
                    request = None
                    if phase == 'listing':
                        command += [str(image), '512', '0']
                        request = b'ROOT\t/\nDIR\t2\t/\n'
                    else:
                        command += ['--extract', str(image), '512', '0', '24' if phase == 'icat' else '21']
                    result = subprocess.run(command, input=request, capture_output=True, timeout=30)
                    entry = {'phase': phase, 'mode': mode, 'returncode': result.returncode,
                             'stdout_size': len(result.stdout), 'stdout_sha256': hashlib.sha256(result.stdout).hexdigest(),
                             'stderr': result.stderr.decode('utf-8', errors='replace')}
                    report['cases'].append(entry)
                    assert b'injected_reads=0' not in result.stderr and b'injected_reads=' in result.stderr, entry
                    if phase == 'listing':
                        assert result.returncode == 0 and result.stdout.count(b'\x001\n') == 2, entry
                        assert b'\x000\n' not in result.stdout, entry
                    else:
                        assert result.returncode not in (0, 90), entry
                        # Direct read failure must never publish any raw bytes.
                        if phase in ('geometry', 'fs', 'extract'):
                            assert result.stdout == b'', entry
            result = subprocess.run([str(binary), '--selftest'], capture_output=True, timeout=30)
            report['aligned_sticky_selftest'] = {'returncode': result.returncode,
                                                'stdout': result.stdout.decode('ascii'),
                                                'stderr': result.stderr.decode('utf-8', errors='replace')}
            assert result.returncode == 0 and result.stdout.strip() == b'aligned_read_and_sticky_failure_cases=36', report
        report['passed'] = True
    finally:
        with args.result.open('x', encoding='utf-8') as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
    print('FAT32 I/O gate passed: 15 product failure paths + 36 aligned/sticky cases')


if __name__ == '__main__':
    main()
