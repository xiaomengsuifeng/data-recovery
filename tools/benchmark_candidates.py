#!/usr/bin/env python3
"""Measure the actual Qt candidate model without accessing any recovery source."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import __version__ as qt_version
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from recovery_desktop.app import RecoveryWindow


def candidates(count, *, unicode_names=False):
    suffixes = ("txt", "JPG", "mp4", "bin")
    prefixes = ("照片😀", "报告\ue000", "Straße", "İstanbul") if unicode_names else ("",) * 4
    return [dict(id=f"{number:024x}", kind="file", inode=f"{number}-128-1",
                 size=(number * 7919) % (1 << 32),
                 original_path=f"/恢复目录/第{number % 23}组/{prefixes[number % 4]}{count - number:08d}.{suffixes[number % 4]}",
                 observed_path=f"/observed/{number}.dat") for number in range(count)]


def measure(window, items):
    # Sorting is active before loading, just as in the real results window.
    started = time.perf_counter()
    window.model.reset(items)
    window.proxy.sort(1, Qt.SortOrder.AscendingOrder)
    assert window.proxy.rowCount() == len(items)
    loaded = time.perf_counter()
    window.search.setText("恢复目录")
    window.kind.setCurrentText("文档")
    visible = window.proxy.rowCount()
    assert visible == (len(items) + 3) // 4
    filtered = time.perf_counter()
    window.select_visible()
    assert len(window.model.checked) == visible
    selected = time.perf_counter()
    window.clear_selection()
    assert not window.model.checked
    cleared = time.perf_counter()
    for row in range(min(100, visible)):
        index = window.proxy.mapToSource(window.proxy.index(row, 0))
        window.model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        window.model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    toggled = time.perf_counter()
    window.search.clear()
    window.kind.setCurrentText("全部类型")
    window.model.reset([])
    return dict(reset_and_name_sort_seconds=loaded-started, filter_seconds=filtered-loaded,
                select_visible_seconds=selected-filtered, clear_selection_seconds=cleared-selected,
                toggle_100_rows_seconds=toggled-cleared)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--counts", type=int, nargs="+", default=[1000, 10000, 100000])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--unicode-names", action="store_true", help="Include Chinese, emoji and case-folding filenames.")
    args = parser.parse_args(argv)
    if args.repeat < 1 or any(count < 1 or count > 100000 for count in args.counts):
        parser.error("Use positive repetitions and candidate counts between 1 and 100000.")
    if args.output.exists():
        parser.error("Output already exists; preserve previous evidence.")
    app = QApplication.instance() or QApplication([])
    window = RecoveryWindow()
    report = dict(python=sys.version, platform=platform.platform(), qt=qt_version,
                  qt_platform=os.environ["QT_QPA_PLATFORM"], repeat=args.repeat,
                  unicode_names=args.unicode_names,
                  model_sha256=hashlib.sha256((ROOT / "src/recovery_desktop/model.py").read_bytes()).hexdigest(),
                  measurements=[])
    try:
        for count in args.counts:
            items = candidates(count, unicode_names=args.unicode_names)
            samples = [measure(window, items) for _ in range(args.repeat)]
            result = dict(count=count, samples=samples,
                          medians={key: statistics.median(sample[key] for sample in samples) for key in samples[0]})
            report["measurements"].append(result)
            print(json.dumps(result, ensure_ascii=True), flush=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    finally:
        window.close()
        app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
