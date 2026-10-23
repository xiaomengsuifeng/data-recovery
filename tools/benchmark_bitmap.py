"""Measure in-memory allocation bitmap operations; never reads a disk image."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
from statistics import median
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from recovery_core.carving import Geometry, _unallocated, free_runs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 20:
        parser.error("repeats must be between 1 and 20")
    if args.output.exists():
        parser.error("output already exists")
    size = 1024 * 1024
    cases = {
        "free": bytes(size),
        "allocated": b"\xff" * size,
        "sparse": (bytes(4095) + b"\x80") * 256,
        "mixed": bytes(range(256)) * 16,
    }
    results = []
    for name, bitmap in cases.items():
        volume = Geometry(4096, 4096, len(bitmap) * 8 - 3)
        for operation in ("free_runs", "unallocated"):
            samples, expected = [], None
            for _ in range(args.repeats):
                start = perf_counter()
                if operation == "free_runs":
                    count = total = 0
                    for begin, end in free_runs(bitmap, volume):
                        count += 1
                        total += end - begin
                    result = {"runs": count, "free_bytes": total}
                else:
                    result = _unallocated(bitmap, volume, volume.start + 1, volume.end - 1)
                samples.append(perf_counter() - start)
                if expected is not None and result != expected:
                    raise RuntimeError("Bitmap results changed between runs")
                expected = result
            results.append({"case": name, "operation": operation, "bitmap_bytes": len(bitmap),
                            "median_seconds": median(samples), "samples_seconds": samples,
                            "result": expected})
    report = {"python": sys.version, "platform": platform.platform(), "repeats": args.repeats,
              "scope": "In-memory bitmap operations only; not end-to-end disk throughput", "results": results}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
