"""Measure busy resume rejection on synthetic files; never access a device."""
from __future__ import annotations

import argparse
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
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from recovery_core import common, journal, service
from recovery_core.control import OperationCancelled


class PausedBackend:
    versions = {"fls": "resume-lock-benchmark", "icat": "resume-lock-benchmark"}

    def scan(self, *args):
        raise OperationCancelled()


def load_baseline(revision):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        cwd=ROOT, encoding="utf-8").strip()
    source = subprocess.check_output(["git", "show", commit + ":src/recovery_core/service.py"], cwd=ROOT)
    module = ModuleType("recovery_core._resume_benchmark_baseline")
    module.__package__ = "recovery_core"
    exec(compile(source, f"{commit}:src/recovery_core/service.py", "exec"), module.__dict__)
    return module, commit, hashlib.sha256(source).hexdigest()


def attempt(engine, directory, backend, *, audit=False):
    calls = {"checkpoint_reads": 0, "source_hash_calls": 0, "source_hash_bytes": 0}
    original_read, original_hash = engine.read_json, common.sha256_file

    def read(path):
        calls["checkpoint_reads"] += 1
        return original_read(path)

    def source_hash(path):
        calls["source_hash_calls"] += 1
        calls["source_hash_bytes"] += path.stat().st_size
        return original_hash(path)

    with ExitStack() as stack:
        stack.enter_context(patch.object(backend, "scan", side_effect=AssertionError("Busy resume reached backend")))
        if audit:
            stack.enter_context(patch.object(engine, "read_json", read))
            stack.enter_context(patch.object(common, "sha256_file", source_hash))
        started = perf_counter()
        try:
            engine.resume_scan(directory, backend=backend)
        except common.RecoveryError as exc:
            elapsed, error = perf_counter() - started, str(exc)
        else:
            raise AssertionError("Busy resume was not rejected")
    if error != "此任务已在另一个窗口运行，请等待其结束。":
        raise AssertionError(f"Unexpected rejection: {error}")
    return elapsed, calls, error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", default="HEAD")
    parser.add_argument("--sizes-mib", type=int, nargs="+", default=[16, 128])
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20 or any(not 1 <= size <= 1024 for size in args.sizes_mib):
        parser.error("Use 1..20 repeats and image sizes of 1..1024 MiB.")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Output must be a new file in an existing directory.")
    baseline, commit, baseline_hash = load_baseline(args.baseline)
    report = dict(python=sys.version, platform=platform.platform(), repeats=args.repeats,
                  baseline_commit=commit, baseline_service_sha256=baseline_hash,
                  current_service_sha256=hashlib.sha256(Path(service.__file__).read_bytes()).hexdigest(),
                  shared_journal_sha256=hashlib.sha256(Path(journal.__file__).read_bytes()).hexdigest(),
                  scope="Busy resume rejection only, with a real task lock and full baseline source hashing. "
                        "Synthetic zero-filled files in a warm filesystem cache; metadata backend is synthetic. "
                        "Only service varies. Separate untimed audits count reads and hash bytes; "
                        "not a scan throughput or physical-media benchmark.", results=[])
    with tempfile.TemporaryDirectory(prefix="resume-lock-benchmark-", dir=args.output.parent) as temporary:
        root = Path(temporary)
        for size_mib in args.sizes_mib:
            size = size_mib * 1024 * 1024
            image = root / "source.img"
            boot = bytearray(512)
            boot[3:11], boot[11:13], boot[13] = b"NTFS    ", (512).to_bytes(2, "little"), 1
            boot[40:48], boot[510:512] = (size // 512).to_bytes(8, "little"), b"\x55\xaa"
            with image.open("wb") as stream:
                stream.write(boot)
                stream.truncate(size)
            source_before = common.sha256_file(image)
            backend, directory = PausedBackend(), root / f"scan-{size_mib}-{len(report['results'])}"
            try:
                service.scan(image, directory, backend=backend)
            except OperationCancelled:
                pass
            checkpoint = directory / "scan-progress.json"
            saved = checkpoint.read_bytes()
            if common.read_json(checkpoint)["status"] != "paused":
                raise AssertionError("Setup did not create a paused checkpoint")
            variants = {"baseline": baseline, "current": service}
            samples = {name: [] for name in variants}
            audits = {}
            with journal.exclusive_job(directory):
                for repeat in range(args.repeats):
                    order = tuple(variants) if repeat % 2 == 0 else tuple(reversed(variants))
                    for name in order:
                        elapsed, _, _ = attempt(variants[name], directory, backend)
                        samples[name].append(elapsed)
                for name, engine in variants.items():
                    _, calls, error = attempt(engine, directory, backend, audit=True)
                    expected = (dict(checkpoint_reads=1, source_hash_calls=1, source_hash_bytes=size)
                                if name == "baseline" else dict.fromkeys(calls, 0))
                    if calls != expected:
                        raise AssertionError((name, calls, expected))
                    audits[name] = calls
            if (checkpoint.read_bytes() != saved or common.sha256_file(image) != source_before
                    or (directory / "session.json").exists() or list(directory.glob(".progress-*.tmp"))):
                raise AssertionError("Busy resume changed the source, progress or published output")
            row = dict(image_bytes=size, source_sha256=source_before, source_unchanged=True,
                       checkpoint_unchanged=True, session_absent=True, temporary_files_absent=True,
                       error=error, audits=audits,
                       timings={name: dict(median_seconds=median(times), samples_seconds=times)
                                for name, times in samples.items()})
            report["results"].append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
