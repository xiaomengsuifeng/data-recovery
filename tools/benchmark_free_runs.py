"""Compare allocation enumeration with the pre-optimization bitwise reference.

Pure in-memory work: results describe bitmap CPU cost, not disk throughput.
The mixed cases contain many small free runs; healthy all-free/allocated fast
paths are measured separately so their performance is not hidden by averages.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recovery_core.carving import Geometry, free_runs
from recovery_core.common import RecoveryError
from recovery_core.control import checkpoint


def bitwise_reference(bitmap, volume):
    """Previous production implementation, retained only for comparison."""
    required = (volume.cluster_count + 7) // 8
    if len(bitmap) < required:
        raise RecoveryError("Truncated allocation bitmap.")
    start = None
    for base in range(0, required, 512):
        checkpoint()
        block = bitmap[base:min(base + 512, required)]
        if block.count(0) == len(block):
            if start is None:
                start = base * 8
            continue
        if block.count(255) == len(block):
            if start is not None:
                yield volume.start + start * volume.cluster_size, volume.start + base * 8 * volume.cluster_size
                start = None
            continue
        for index, value in enumerate(block, base):
            first = index * 8
            if value == 0:
                if start is None:
                    start = first
                continue
            if value == 255:
                if start is not None:
                    yield volume.start + start * volume.cluster_size, volume.start + first * volume.cluster_size
                    start = None
                continue
            for bit in range(min(8, volume.cluster_count - first)):
                cluster = first + bit
                if value & (1 << bit):
                    if start is not None:
                        yield volume.start + start * volume.cluster_size, volume.start + cluster * volume.cluster_size
                        start = None
                elif start is None:
                    start = cluster
    if start is not None:
        yield volume.start + start * volume.cluster_size, volume.end


def consume(function, bitmap, volume):
    count = total = checksum = 0
    for begin, end in function(bitmap, volume):
        count += 1
        total += end - begin
        checksum ^= begin ^ end
    return {"runs": count, "free_bytes": total, "boundary_checksum": checksum}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--bitmap-kib", type=int, default=256)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20 or not 1 <= args.bitmap_kib <= 4096:
        parser.error("repeats must be 1..20 and bitmap-kib must be 1..4096")
    if args.output.exists():
        parser.error("output already exists")
    size = args.bitmap_kib * 1024
    cases = {"all_free": bytes(size), "all_allocated": b"\xff" * size,
             "sparse_allocated": (bytes(511) + b"\x80") * (size // 512),
             "mixed_values": bytes(range(256)) * (size // 256),
             "alternating_clusters": b"\x55" * size}
    results = []
    for name, bitmap in cases.items():
        volume = Geometry(4096, 4096, len(bitmap) * 8 - 3)
        expected = consume(bitwise_reference, bitmap, volume)
        samples = {"reference": [], "current": []}
        operations = (("reference", bitwise_reference), ("current", free_runs))
        for repeat in range(args.repeats):
            # Alternate order so the same version is not always measured first.
            for label, function in operations[::1 if repeat % 2 == 0 else -1]:
                begun = perf_counter()
                actual = consume(function, bitmap, volume)
                samples[label].append(perf_counter() - begun)
                if actual != expected:
                    raise RuntimeError("Bitmap result changed: " + name)
        medians = {label: median(values) for label, values in samples.items()}
        results.append({"case": name, "bitmap_bytes": len(bitmap), "cluster_count": volume.cluster_count,
                        "median_seconds": medians, "samples_seconds": samples, "result": expected,
                        "reference_over_current": medians["reference"] / medians["current"]})
    source = ROOT / "src/recovery_core/carving.py"
    report = {"python": sys.version, "platform": platform.platform(), "repeats": args.repeats,
              "scope": "In-memory bitmap CPU cost only; no image or physical-device IO",
              "source": str(source), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
              "benchmark_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "results": results}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
