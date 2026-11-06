"""Compare metadata traversal journals using synthetic listings and real disk writes."""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from recovery_core import journal, tsk


def fixture(count):
    root = ''.join(f'0|/dir-{i} (deleted)|{i+10}|d/drwxrwxrwx|0|0|4096|1|2|3|4\n'
                   for i in range(count))
    return {None: root, **{str(i+10): f'0|/dir-{i}/file.txt (deleted)|{i+10000}|r/rrwxrwxrwx|0|0|1|1|2|3|4\n'
                          for i in range(count)}}


def run(scan, listings, path, *, audit=False):
    backend = tsk.Tsk.__new__(tsk.Tsk)
    calls = []
    def listing(image, offset, sector_size, **kwargs):
        inode = kwargs.get('inode')
        calls.append(inode)
        return listings[inode]
    backend._listing = listing
    state = {'schema_version': 1, 'stages': {}}
    publications = []
    publish = journal.atomic_json
    def observed_publish(path, value):
        publish(path, value)
        publications.append(path.stat().st_size)

    with ExitStack() as stack:
        stack.enter_context(patch.object(tsk, 'identify', return_value='exfat'))
        if audit:
            stack.enter_context(patch.object(journal, 'atomic_json', observed_publish))
            fsync = stack.enter_context(patch.object(journal.os, 'fsync', wraps=journal.os.fsync))
            replace = stack.enter_context(patch.object(journal.os, 'replace', wraps=journal.os.replace))
        started = perf_counter()
        result = journal.run_stage(state, 'metadata', path,
                                   lambda: scan(backend, Path('synthetic.img'), 3, 512))
        elapsed = perf_counter() - started
        durability = {'fsync': fsync.call_count, 'replace': replace.call_count} if audit else {}
    raw = path.read_bytes()
    if json.loads(raw) != json.loads(json.dumps(state)) or list(path.parent.glob('.progress-*.tmp')):
        raise RuntimeError('Invalid final checkpoint or leaked temporary publication')
    if audit and durability != dict(fsync=len(publications), replace=len(publications)):
        raise RuntimeError('Publication durability operations do not match')
    path.unlink()
    return (result, backend.traversal_summary, calls, raw), elapsed, dict(
        publications=len(publications), bytes_published=sum(publications), **durability)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default='0cf75f5ea87d2f35c2734967f9509701a17a601e')
    parser.add_argument('--counts', type=int, nargs='+', default=[0, 100, 1000])
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20 or any(not 0 <= count <= 5000 for count in args.counts):
        parser.error('Use 1..20 repeats and 0..5000 directories')
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error('Output must be a new file in an existing directory')
    commit = subprocess.check_output(['git', 'rev-parse', '--verify', '--end-of-options',
                                     args.baseline + '^{commit}'], cwd=ROOT, encoding='utf-8').strip()
    source = subprocess.check_output(['git', 'show', commit + ':src/recovery_core/tsk.py'], cwd=ROOT)
    cls = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == 'Tsk')
    function = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == '_scan')
    namespace = dict(vars(tsk), identify=lambda *args: 'exfat')
    exec(compile(ast.Module(body=[function], type_ignores=[]), f'{commit}:Tsk._scan', 'exec'), namespace)
    variants = dict(baseline=namespace['_scan'], current=tsk.Tsk._scan)
    results = []
    with tempfile.TemporaryDirectory(prefix='metadata-benchmark-', dir=args.output.parent) as temporary:
        path = Path(temporary) / 'progress.json'
        for count in args.counts:
            listings = fixture(count)
            expected = None
            samples = {name: [] for name in variants}
            audits = {}
            for repeat in range(args.repeats):
                order = tuple(variants) if repeat % 2 == 0 else tuple(reversed(variants))
                for name in order:
                    value, elapsed, _ = run(variants[name], listings, path)
                    if expected is not None and value != expected:
                        raise RuntimeError('Candidates, warnings, summary, requests or final bytes differ')
                    expected = value
                    samples[name].append(elapsed)
            if len(expected[0][0]) != count or expected[0][1] or not expected[1]['complete']:
                raise RuntimeError('Fixture did not completely traverse all expected candidates')
            for name, scan in variants.items():
                value, _, audits[name] = run(scan, listings, path, audit=True)
                if value != expected:
                    raise RuntimeError('Audit altered traversal results')
            row = dict(directories=count, input_sha256=hashlib.sha256(
                json.dumps(list(listings.items()), ensure_ascii=False).encode()).hexdigest(),
                seconds=samples, median_seconds={name: median(values) for name, values in samples.items()},
                audits=audits, results_identical=True,
                final_checkpoint_sha256=hashlib.sha256(expected[3]).hexdigest())
            results.append(row)
            print(json.dumps(row), flush=True)
    paths = ['src/recovery_core/tsk.py', 'src/recovery_core/journal.py', 'tools/benchmark_metadata_journal.py']
    report = dict(python=sys.version, platform=platform.platform(), baseline_commit=commit,
                  baseline_tsk_sha256=hashlib.sha256(source).hexdigest(), repeats=args.repeats,
                  scope='Real metadata parser and checkpoint I/O over prebuilt synthetic TSK listings. '
                        'Excludes TSK execution, image/device reads and GUI. Timed runs have no publication '
                        'observer; separate audit runs count bytes, fsync and replace with normal real clock.',
                  sources={p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths}, results=results)
    with args.output.open('x', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')


if __name__ == '__main__':
    main()
