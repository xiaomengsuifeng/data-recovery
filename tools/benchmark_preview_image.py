"""Compare former GUI image decoding with the current worker preview pipeline.

The baseline argument executes one method from a trusted saved app.py. Timing
includes actual QLabel rendering and worker completion, but excludes recovery
reads/source verification and fixture encoding. No physical media are accessed.
"""
from __future__ import annotations

import argparse
import ast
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
from PySide6.QtCore import QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice, QTimer, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import QApplication
from recovery_desktop.app import RecoveryWindow
from recovery_desktop.preview_image import decode_preview_image
from recovery_desktop.worker import Worker


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def old_display(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    window = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                  and node.name == "RecoveryWindow")
    method = next(node for node in window.body if isinstance(node, ast.FunctionDef)
                  and node.name == "display_preview")
    namespace = dict(QByteArray=QByteArray, QBuffer=QBuffer, QIODevice=QIODevice,
                     QImageReader=QImageReader, QPixmap=QPixmap, Qt=Qt)
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["display_preview"]


def encoded_image(width, height, name):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#ffffff"))
    painter = QPainter(image)
    for x in range(0, width, 16):
        painter.fillRect(x, 0, min(16, width - x), height,
                         QColor((x * 13) % 256, (x * 7) % 256, (x * 3) % 256))
    for y in range(0, height, 32):
        painter.fillRect(0, y, width, min(8, height - y), QColor("#172e37"))
    painter.end()
    encoded = QByteArray()
    buffer = QBuffer(encoded)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, name), name
    buffer.close()
    return bytes(encoded)


def rendered_signature(window):
    pixmap = window.preview_image.pixmap()
    assert pixmap is not None and not pixmap.isNull(), window.preview_text.toPlainText()
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return dict(width=image.width(), height=image.height(),
                sha256=hashlib.sha256(image.constBits()).hexdigest())


def measure(app, window, result, display, *, worker):
    window.current_changed()
    app.processEvents()
    errors = []
    window.show_error = errors.append
    ticks, state = [], {}
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(time.perf_counter()))

    def start():
        state["started"] = time.perf_counter()
        ticks.append(state["started"])
        if worker:
            window.run_task("正在生成本地预览…", lambda: decode_preview_image(result), window.display_preview)
        else:
            display(window, result)
        state["returned"] = time.perf_counter()

    timer.start()
    QTimer.singleShot(0, start)
    deadline = time.monotonic() + 30
    try:
        while "returned" not in state or window.worker is not None:
            if time.monotonic() >= deadline:
                raise RuntimeError("Preview benchmark timed out")
            app.processEvents()
            time.sleep(.001)
        # Include queued painting, result delivery and worker cleanup.
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not window.findChildren(Worker), "Finished preview worker was not released"
        finished = time.perf_counter()
    finally:
        timer.stop()
        if window.worker:
            window.cancel_task()
            while window.worker:
                app.processEvents()
                time.sleep(.001)
    ticks.append(finished)
    assert not errors, errors
    assert window.task_label.text() == "预览完成", window.task_label.text()
    return dict(complete_seconds=finished-state["started"],
                call_return_seconds=state["returned"]-state["started"],
                max_event_gap_seconds=max(b-a for a, b in zip(ticks, ticks[1:])),
                rendered=rendered_signature(window))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-app", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--width", type=int, default=4000)
    parser.add_argument("--height", type=int, default=4000)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; preserve previous evidence")
    if not 1 <= args.repeat <= 10 or not 1 <= args.width * args.height <= 16_000_000:
        parser.error("Use 1..10 repeats and at most 16 million positive pixels")
    if min(args.width, args.height) < 1:
        parser.error("Image dimensions must be positive")
    args.baseline_app = args.baseline_app.resolve(strict=True)
    files = [Path(__file__).resolve(), args.baseline_app,
             ROOT / "src/recovery_desktop/app.py", ROOT / "src/recovery_desktop/preview_image.py",
             ROOT / "src/recovery_desktop/worker.py"]
    before = {str(path): digest(path) for path in files}
    display = old_display(args.baseline_app)
    app = QApplication.instance() or QApplication([])
    window = RecoveryWindow()
    window.load_report("synthetic-preview", dict(status="scanned", source=dict(path="合成图像"), candidates=[
        dict(id="a" * 24, inode="65-128-1", kind="file", size=1,
             original_path="/合成图像/preview.png", observed_path="/合成图像/preview.png")]))
    window.table.setCurrentIndex(window.proxy.mapFromSource(window.model.index(0, 1)))
    window.show()
    app.processEvents()
    measurements = []
    try:
        for name in ("PNG", "JPEG"):
            data = encoded_image(args.width, args.height, name)
            result = dict(kind="image", data=data, note="合成图像解码基准，不读取磁盘。", candidate_id="a" * 24)
            display(window, result)
            expected = rendered_signature(window)
            # Warm both paths; exclude plugin initialization from recorded runs.
            assert measure(app, window, result, display, worker=True)["rendered"] == expected
            samples = {"baseline": [], "current": []}
            for repeat in range(args.repeat):
                order = ("baseline", "current") if repeat % 2 == 0 else ("current", "baseline")
                for version in order:
                    sample = measure(app, window, result, display, worker=version == "current")
                    assert sample["rendered"] == expected, (name, version)
                    samples[version].append(sample)
            medians = {version: {key: statistics.median(sample[key] for sample in rows)
                                for key in ("complete_seconds", "call_return_seconds", "max_event_gap_seconds")}
                       for version, rows in samples.items()}
            measurements.append(dict(format=name, dimensions=[args.width, args.height],
                                     encoded_bytes=len(data), encoded_sha256=hashlib.sha256(data).hexdigest(),
                                     rendered=expected, samples=samples, medians=medians))
            print(json.dumps(dict(format=name, medians=medians), ensure_ascii=True), flush=True)
    finally:
        window.close()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    after = {str(path): digest(path) for path in files}
    assert before == after, "Benchmark inputs changed"
    report = dict(status="passed", platform=platform.platform(), python=sys.version, qt=qt_version,
                  qt_platform=app.platformName(), repeat=args.repeat, source_hashes=before,
                  source_unchanged=True, measurements=measurements,
                  scope="Actual window preview rendering; baseline executes trusted saved display_preview. "
                        "Current uses its worker and GUI renderer. Excludes recovery I/O and source hashes. "
                        "10 ms GUI heartbeat; completion includes worker finish, not just call return.")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
