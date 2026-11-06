"""Compare actual JPEG validation/extraction against a saved source baseline.

Uses synthetic baseline JPEGs with legal APP padding and tiny entropy scans.
Tracemalloc peaks exclude prepared inputs/imports and are not process RSS.
Extraction reads a temporary image; only its NTFS bitmap backend is synthetic.
No physical device, external engine, or end-to-end recovery speed is measured.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import struct
import sys
import tempfile
from time import perf_counter
import tracemalloc
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recovery_core import jpeg


def padded_jpeg(size):
    def segment(marker, payload):
        return bytes((255, marker)) + struct.pack(">H", len(payload) + 2) + payload

    counts = bytes([1]) + bytes(15)
    original = (b"\xff\xd8" + segment(0xdb, b"\0" + bytes([1]) * 64)
                + segment(0xc0, b"\x08\0\x08\0\x10\x01\x01\x11\0")
                + segment(0xc4, b"\0" + counts + b"\0" + b"\x10" + counts + b"\0")
                + segment(0xda, b"\x01\x01\0\0\x3f\0") + b"\x0f\xff\xd9")
    result = bytearray(original[:2])
    remaining = size - len(original)
    while remaining > 0:
        amount = min(65533, max(0, remaining - 4))
        result.extend(segment(0xe1, b"A" * amount))
        remaining -= amount + 4
    result.extend(original[2:])
    return bytes(result)


class BitmapBackend:
    def __init__(self, bitmap):
        self.bitmap = bitmap
        self.calls = 0

    def extract_bitmap(self, image, offset, sector_size, output, limit):
        self.calls += 1
        output.write(self.bitmap)


class DigestSink:
    """Validate actual output bytes without retaining another full image copy."""
    def __init__(self):
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, block):
        self.size += len(block)
        self.digest.update(block)
        return len(block)


def make_image(path, data):
    sectors = (len(data) + 511) // 512 + 2
    boot = bytearray(512)
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 11, 512)
    boot[13] = 1
    struct.pack_into("<Q", boot, 40, sectors)
    boot[510:512] = b"\x55\xaa"
    with path.open("xb") as stream:
        stream.write(bytes(3 * 512))
        stream.write(boot)
        stream.write(data)
        stream.truncate((sectors + 3) * 512)
    return b"\x01" + bytes((sectors + 7) // 8 - 1)


def file_digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def load_baseline(path):
    source = path.read_bytes()
    module = ModuleType("recovery_core._jpeg_memory_baseline")
    module.__package__ = "recovery_core"
    exec(compile(source, str(path), "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def measure(operations, expected, repeats):
    times = {name: [] for name in operations}
    peaks = {name: [] for name in operations}
    for repeat in range(repeats):
        order = tuple(operations) if repeat % 2 == 0 else tuple(reversed(operations))
        for name in order:
            # Time without allocation tracing; trace a separate identical run.
            gc.collect()
            begun = perf_counter()
            actual = operations[name]()
            times[name].append(perf_counter() - begun)
            if actual != expected:
                raise RuntimeError(f"JPEG result changed: {name}")
            gc.collect()
            tracemalloc.start()
            try:
                actual = operations[name]()
                peaks[name].append(tracemalloc.get_traced_memory()[1])
            finally:
                tracemalloc.stop()
            if actual != expected:
                raise RuntimeError(f"JPEG traced result changed: {name}")
    return {name: {"median_seconds": median(times[name]), "seconds": times[name],
                   "median_peak_traced_bytes": median(peaks[name]), "peak_traced_bytes": peaks[name]}
            for name in operations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-file", type=Path, required=True,
                        help="Trusted saved recovery_core/jpeg.py to execute for comparison.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sizes-mib", type=int, nargs="+", default=[1, 16, 48])
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10 or not args.sizes_mib or any(not 1 <= size <= 63 for size in args.sizes_mib):
        parser.error("Use 1..10 repeats and 1..63 MiB fixture sizes.")
    if not args.baseline_file.is_file() or args.output.exists() or not args.output.parent.is_dir():
        parser.error("Baseline must exist; output must be a new file in an existing directory.")
    baseline, baseline_hash = load_baseline(args.baseline_file)
    variants = {"baseline": baseline, "current": jpeg}
    source = Path(jpeg.__file__)
    source_hash = file_digest(source)
    report = {"python": sys.version, "platform": platform.platform(), "scope": __doc__,
              "baseline_file": str(args.baseline_file.resolve()), "baseline_sha256": baseline_hash,
              "current_file": str(source), "current_sha256": source_hash,
              "benchmark_sha256": file_digest(Path(__file__)), "repeats": args.repeats, "results": []}
    with tempfile.TemporaryDirectory(prefix="jpeg-memory-", dir=args.output.parent) as temporary:
        for mib in args.sizes_mib:
            original = padded_jpeg(mib * 1024 * 1024)
            digest = hashlib.sha256(original).hexdigest()
            expected = {"size": len(original), "sha256": digest, "width": 16, "height": 8,
                        "validation": "baseline_entropy"}
            for input_type in (bytes, bytearray):
                for trailing in (b"", b"unrelated\xff\xd8\xff\xd9" * 256):
                    data = input_type(original + trailing)
                    operations = {name: (lambda module=module: module.inspect_jpeg(data))
                                  for name, module in variants.items()}
                    samples = measure(operations, expected, args.repeats)
                    if data != original + trailing:
                        raise RuntimeError("Parser mutated the source bytes")
                    if input_type is bytearray:
                        data.extend(b"resize check")
                        del data[-len(b"resize check"):]
                    row = {"operation": "inspect", "input_type": input_type.__name__,
                           "jpeg_bytes": len(original), "tail_bytes": len(trailing),
                           "sha256": digest, "results_identical": True, "source_unchanged": True,
                           "samples": samples}
                    report["results"].append(row)
                    print(json.dumps(row), flush=True)
            image = Path(temporary) / f"jpeg-{mib}.img"
            bitmap = make_image(image, original)
            image_hash = file_digest(image)
            candidate = jpeg._candidate(2048, expected, [[2048, len(original)]])
            backend = BitmapBackend(bitmap)

            def extract(module):
                sink = DigestSink()
                module.extract_jpeg(image, 3, 512, candidate, sink, backend=backend)
                return {"size": sink.size, "sha256": sink.digest.hexdigest()}

            operations = {name: (lambda module=module: extract(module)) for name, module in variants.items()}
            samples = measure(operations, {"size": len(original), "sha256": digest}, args.repeats)
            if file_digest(image) != image_hash or backend.calls != args.repeats * 4:
                raise RuntimeError("Source changed or allocation was not checked for each extraction")
            row = {"operation": "extract", "jpeg_bytes": len(original), "sha256": digest,
                   "source_sha256": image_hash, "source_unchanged": True,
                   "allocation_checks": backend.calls, "results_identical": True, "samples": samples}
            report["results"].append(row)
            print(json.dumps(row), flush=True)
    if file_digest(source) != source_hash or file_digest(args.baseline_file) != baseline_hash:
        raise RuntimeError("Benchmark sources changed during measurement")
    report["implementation_sources_unchanged"] = True
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
