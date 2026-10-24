"""Compare real JPEG scans of synthetic images against a Git revision, without touching devices."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import struct
import subprocess
import sys
import tempfile
from time import perf_counter
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recovery_core import jpeg


class BitmapBackend:
    def __init__(self, bitmap):
        self.bitmap = bitmap

    def extract_bitmap(self, image, offset, sector_size, output, limit):
        output.write(self.bitmap)


def minimal_jpeg():
    def segment(marker, payload):
        return bytes((255, marker)) + struct.pack(">H", len(payload) + 2) + payload

    # Two baseline blocks, each with one-bit DC=0 and AC=EOB Huffman codes.
    counts = bytes([1]) + bytes(15)
    return (b"\xff\xd8" + segment(0xdb, b"\0" + bytes([1]) * 64)
            + segment(0xc0, b"\x08\0\x08\0\x10\x01\x01\x11\0")
            + segment(0xc4, b"\0" + counts + b"\0" + b"\x10" + counts + b"\0")
            + segment(0xda, b"\x01\x01\0\0\x3f\0") + b"\x0f\xff\xd9")


def make_image(path, count):
    sectors, start = count * 2, 3 * 512
    data = bytearray((3 + sectors + 1) * 512)
    data[start + 3:start + 11] = b"NTFS    "
    struct.pack_into("<H", data, start + 11, 512)
    data[start + 13] = 1
    struct.pack_into("<Q", data, start + 40, sectors)
    data[start + 510:start + 512] = b"\x55\xaa"
    payload = minimal_jpeg()
    for index in range(count):
        at = start + (2 * index + 1) * 512
        data[at:at + len(payload)] = payload
    with path.open("xb") as stream:
        stream.write(data)
    return b"\x55" * ((sectors + 7) // 8)


def load_baseline(revision):
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"], cwd=ROOT,
        encoding="utf-8").strip()
    source = subprocess.check_output(["git", "show", commit + ":src/recovery_core/jpeg.py"], cwd=ROOT)
    module = ModuleType("recovery_core._jpeg_benchmark_baseline")
    module.__package__ = "recovery_core"
    exec(compile(source, f"{commit}:src/recovery_core/jpeg.py", "exec"), module.__dict__)
    return module, commit, hashlib.sha256(source).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", default="HEAD", help="Git commit/ref containing the comparison JPEG scanner.")
    parser.add_argument("--counts", type=int, nargs="+", default=[1000, 5000])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20 or any(not 1 <= count <= 10000 for count in args.counts):
        parser.error("Use 1 to 20 repetitions and candidate counts between 1 and 10000.")
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Output must be a new file in an existing directory.")
    baseline, commit, baseline_hash = load_baseline(args.baseline)
    report = dict(python=sys.version, platform=platform.platform(), repeats=args.repeats,
                  baseline_commit=commit, baseline_jpeg_sha256=baseline_hash,
                  current_jpeg_sha256=hashlib.sha256(Path(jpeg.__file__).read_bytes()).hexdigest(),
                  scope="Actual JPEG parser and scanner over synthetic alternating allocated/free 512-byte clusters; "
                        "shared current dependencies, no journal context, no physical device or end-to-end recovery timing.",
                  results=[])
    with tempfile.TemporaryDirectory(prefix="jpeg-benchmark-", dir=args.output.parent) as temporary:
        for count in args.counts:
            image = Path(temporary) / f"jpeg-{count}.img"
            bitmap = make_image(image, count)
            source_hash = hashlib.sha256(image.read_bytes()).hexdigest()
            variants = {"baseline": baseline.scan_jpeg, "current": jpeg.scan_jpeg}
            samples = {name: [] for name in variants}
            expected = None
            for repeat in range(args.repeats):
                # Alternate order to reduce systematic filesystem-cache/order effects.
                order = tuple(variants) if repeat % 2 == 0 else tuple(reversed(variants))
                for name in order:
                    started = perf_counter()
                    result = variants[name](image, 3, 512, backend=BitmapBackend(bitmap), max_candidates=count)
                    samples[name].append(perf_counter() - started)
                    if len(result[0]) != count or result[1]["signature_checks"] != count:
                        raise RuntimeError("Unexpected candidate or signature count")
                    if expected is not None and result != expected:
                        raise RuntimeError("Candidate descriptors or scan summary differ")
                    expected = result
            if hashlib.sha256(image.read_bytes()).hexdigest() != source_hash:
                raise RuntimeError("Synthetic source image changed")
            row = dict(candidate_count=count, image_bytes=image.stat().st_size, source_sha256=source_hash,
                       results_identical=True, source_unchanged=True,
                       timings={name: dict(median_seconds=median(times), samples_seconds=times)
                                for name, times in samples.items()})
            report["results"].append(row)
            print(json.dumps(row), flush=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
