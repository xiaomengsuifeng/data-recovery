"""Measure Python memory retained by a candidate model in a fresh process."""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import platform
import sys
import tracemalloc

from benchmark_candidates import ROOT, candidates
from PySide6 import __version__ as qt_version
from PySide6.QtWidgets import QApplication
from recovery_desktop.model import CandidateModel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=100000)
    args = parser.parse_args()
    if not 1 <= args.count <= 100000:
        parser.error("count must be between 1 and 100000")
    if args.output.exists():
        parser.error("Output already exists; preserve previous evidence.")
    app = QApplication.instance() or QApplication([])
    items = candidates(args.count)
    model = CandidateModel()
    model.reset(items[:1])
    model.reset([])
    gc.collect()
    tracemalloc.start()
    try:
        baseline, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        model.reset(items)
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        assert model.rowCount() == args.count
        model.reset([])
        gc.collect()
        cleared, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        app.processEvents()
    report = dict(
        python=sys.version, platform=platform.platform(), qt=qt_version, count=args.count,
        model_sha256=hashlib.sha256((ROOT / "src/recovery_desktop/model.py").read_bytes()).hexdigest(),
        scope="Python allocations during model.reset only; excludes input candidates, Qt native memory, "
              "process RSS and proxy sorting. Run each measurement in a fresh process.",
        retained_reset_bytes=retained - baseline, peak_reset_bytes=peak - baseline,
        retained_after_clear_bytes=cleared - baseline,
    )
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
