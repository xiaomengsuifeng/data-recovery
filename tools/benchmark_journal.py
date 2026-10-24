"""Compare durable checkpoints on synthetic JPEG scans; never access a device."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import copy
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

from benchmark_jpeg_scan import BitmapBackend, make_image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from recovery_core import journal, jpeg


def load_baseline(revision):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        cwd=ROOT, encoding="utf-8").strip()
    source = subprocess.check_output(["git", "show", commit + ":src/recovery_core/journal.py"], cwd=ROOT)
    module = ModuleType("recovery_core._journal_benchmark_baseline")
    module.__package__ = "recovery_core"
    exec(compile(source, f"{commit}:src/recovery_core/journal.py", "exec"), module.__dict__)
    return module, commit, hashlib.sha256(source).hexdigest()


def run(engine, image, bitmap, count, metadata, checkpoint, *, audit=False):
    state = {"schema_version": 1, "stages": {"metadata": {"result": copy.deepcopy(metadata)}}}
    publications = []
    calls = {"fsync": 0, "replace": 0}
    original_publish = engine.atomic_json

    def publish(path, value, **kwargs):
        original_publish(path, value, **kwargs)
        data = path.read_bytes()
        publications.append((len(data), hashlib.sha256(data).hexdigest()))

    def counted(name, operation):
        def invoke(*args, **kwargs):
            calls[name] += 1
            return operation(*args, **kwargs)
        return invoke

    with ExitStack() as stack:
        stack.enter_context(patch.object(jpeg, "partial", engine.partial))
        stack.enter_context(patch.object(jpeg, "save_partial", engine.save_partial))
        if audit:
            stack.enter_context(patch.object(engine, "atomic_json", publish))
            for name in calls:
                stack.enter_context(patch.object(engine.os, name, counted(name, getattr(engine.os, name))))
        started = perf_counter()
        result = engine.run_stage(state, "jpeg", checkpoint, lambda: jpeg.scan_jpeg(
            image, 3, 512, backend=BitmapBackend(bitmap), max_candidates=count))
        elapsed = perf_counter() - started
    if len(result[0]) != count or result[1]["signature_checks"] != count:
        raise RuntimeError("Unexpected candidates or signature checks")
    if state["stages"]["metadata"]["result"] != metadata:
        raise RuntimeError("Completed metadata stage changed")
    if list(checkpoint.parent.glob(".progress-*.tmp")):
        raise RuntimeError("Temporary checkpoint files remain")
    checkpoint.unlink()
    return result, elapsed, publications, calls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", default="HEAD")
    parser.add_argument("--counts", type=int, nargs="+", default=[400, 1000])
    parser.add_argument("--metadata-counts", type=int, nargs="+", default=[0, 1000])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if (not 1 <= args.repeats <= 20 or any(not 1 <= n <= 5000 for n in args.counts)
            or any(not 0 <= n <= 10000 for n in args.metadata_counts)):
        parser.error("Use 1..20 repeats, 1..5000 JPEG candidates and 0..10000 metadata candidates.")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Output must be a new file in an existing directory.")
    baseline, commit, baseline_hash = load_baseline(args.baseline)
    report = dict(python=sys.version, platform=platform.platform(), repeats=args.repeats,
                  baseline_commit=commit, baseline_journal_sha256=baseline_hash,
                  current_journal_sha256=hashlib.sha256(Path(journal.__file__).read_bytes()).hexdigest(),
                  jpeg_sha256=hashlib.sha256(Path(jpeg.__file__).read_bytes()).hexdigest(),
                  scope="Real JPEG parser over synthetic alternating free/allocated clusters, with one durable "
                        "checkpoint per free run. Only journal varies. Timed runs have no publication observer; "
                        "separate audit runs verify every checkpoint byte hash, fsync and replace count. "
                        "Includes synthetic completed metadata; excludes metadata discovery and physical media.",
                  results=[])
    with tempfile.TemporaryDirectory(prefix="journal-benchmark-", dir=args.output.parent) as temporary:
        root = Path(temporary)
        for count in args.counts:
            image = root / f"jpeg-{count}.img"
            bitmap = make_image(image, count)
            before = hashlib.sha256(image.read_bytes()).hexdigest()
            seed = jpeg.scan_jpeg(image, 3, 512, backend=BitmapBackend(bitmap), max_candidates=count)[0][0]
            for metadata_count in args.metadata_counts:
                metadata = ([dict(copy.deepcopy(seed), id=f"metadata-{i}",
                                  original_path=f"资料/目录-{i % 10}/图片-{i}.jpg")
                             for i in range(metadata_count)], ["synthetic completed metadata"])
                variants = {"baseline": baseline, "current": journal}
                samples = {name: [] for name in variants}
                expected = None
                for repeat in range(args.repeats):
                    order = tuple(variants) if repeat % 2 == 0 else tuple(reversed(variants))
                    for name in order:
                        result, elapsed, _, _ = run(variants[name], image, bitmap, count, metadata, root / "progress.json")
                        if expected is not None and result != expected:
                            raise RuntimeError("Candidate descriptors or summaries differ")
                        expected = result
                        samples[name].append(elapsed)
                audits = {}
                for name, engine in variants.items():
                    result, _, publications, calls = run(engine, image, bitmap, count, metadata,
                                                        root / "progress.json", audit=True)
                    if result != expected or calls != {"fsync": count + 1, "replace": count + 1}:
                        raise RuntimeError("Audited output or durability operation count differs")
                    audits[name] = (publications, calls)
                if audits["baseline"] != audits["current"]:
                    raise RuntimeError("Checkpoint bytes or publication sequence differs")
                if hashlib.sha256(image.read_bytes()).hexdigest() != before:
                    raise RuntimeError("Synthetic source image changed")
                publications, calls = audits["current"]
                row = dict(candidate_count=count, completed_metadata_candidates=metadata_count,
                           source_sha256=before, source_unchanged=True, results_identical=True,
                           checkpoint_sequence_identical=True, checkpoint_count=len(publications),
                           total_checkpoint_bytes=sum(size for size, _ in publications),
                           final_checkpoint_bytes=publications[-1][0], durability_calls=calls,
                           checkpoint_sequence_sha256=hashlib.sha256(json.dumps(publications).encode()).hexdigest(),
                           timings={name: dict(median_seconds=median(times), samples_seconds=times)
                                    for name, times in samples.items()})
                report["results"].append(row)
                print(json.dumps(row), flush=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
