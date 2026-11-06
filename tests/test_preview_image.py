import gc
import os
import struct
import time
import unittest
from unittest.mock import patch
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from recovery_core.control import OperationCancelled, TaskControl, task_scope

try:
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QThread
    from PySide6.QtGui import QColor, QImage, QImageReader
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.preview_image import (
        decode_preview_image, INVALID_IMAGE, TOO_LARGE, UNREADABLE_IMAGE,
    )
    from recovery_desktop.worker import Worker
    QT = True
except ImportError:
    QT = False


def encoded_image(width=1600, height=1200, format_name="PNG"):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#2980b9"))
    image.setPixelColor(0, 0, QColor("#e74c3c"))
    raw = QByteArray()
    buffer = QBuffer(raw)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, format_name):
        raise AssertionError("Could not encode test image")
    buffer.close()
    return bytes(raw)


def png_dimensions(data, width, height):
    data = bytearray(data)
    data[16:24] = struct.pack(">II", width, height)
    data[29:33] = struct.pack(">I", zlib.crc32(data[12:29]))
    return bytes(data)


@unittest.skipUnless(QT, "Install desktop dependencies")
class PreviewImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def image_result(self, data):
        return dict(kind="image", data=data, candidate_id="a" * 24,
                    note="内容待核对。", size=len(data) if data is not None else 0,
                    expected_size=123)

    def test_real_encoded_images_preserve_metadata_and_own_their_pixels(self):
        for format_name in ("PNG", "JPEG", "BMP"):
            with self.subTest(format=format_name):
                original = self.image_result(encoded_image(format_name=format_name))
                data = original["data"]
                result = decode_preview_image(original)
                self.assertIsNot(result, original)
                self.assertEqual(result["kind"], "image")
                self.assertEqual(result["candidate_id"], original["candidate_id"])
                self.assertEqual(result["note"], original["note"])
                self.assertEqual(result["size"], original["size"])
                self.assertEqual(result["expected_size"], original["expected_size"])
                self.assertNotIn("data", result)
                self.assertNotIn("image_error", result)
                self.assertIs(original["data"], data)
                del original, data
                gc.collect()
                image = result["image"]
                self.assertEqual((image.width(), image.height()), (640, 480))
                pixel = image.pixelColor(image.width() // 2, image.height() // 2)
                self.assertLess(abs(pixel.red() - 0x29), 3)
                self.assertLess(abs(pixel.green() - 0x80), 3)
                self.assertLess(abs(pixel.blue() - 0xb9), 3)

    def test_jpeg_exif_orientation_is_applied(self):
        data = encoded_image(800, 400, "JPEG")
        # Little-endian TIFF IFD with Orientation=6 (90 degrees clockwise).
        exif = b"Exif\0\0II" + struct.pack("<HIH", 42, 8, 1)
        exif += struct.pack("<HHIHHI", 0x112, 3, 1, 6, 0, 0)
        data = data[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + data[2:]
        image = decode_preview_image(self.image_result(data))["image"]
        self.assertEqual((image.width(), image.height()), (340, 680))

    def test_non_image_results_pass_through(self):
        for result in ({}, dict(kind="text", text="中文预览", format="hex")):
            with self.subTest(result=result):
                self.assertIs(decode_preview_image(result), result)

    def test_missing_empty_invalid_and_unrecognized_bytes_are_friendly_errors(self):
        for data in (None, b"", bytearray(), "not bytes", b"not an image"):
            with self.subTest(data=data):
                result = decode_preview_image(dict(kind="image", data=data, candidate_id="target"))
                self.assertEqual(result["image_error"], INVALID_IMAGE)
                self.assertEqual(result["candidate_id"], "target")
                self.assertNotIn("image", result)
                self.assertNotIn("data", result)
        self.assertEqual(decode_preview_image(dict(kind="image"))["image_error"], INVALID_IMAGE)

    def test_input_byte_limit_rejects_before_qt_allocation(self):
        data = encoded_image(4, 3)
        with patch("recovery_desktop.preview_image.MAX_PREVIEW_BYTES", len(data) - 1), \
                patch("recovery_desktop.preview_image.QImageReader") as reader:
            self.assertEqual(decode_preview_image(self.image_result(data))["image_error"], TOO_LARGE)
        reader.assert_not_called()
        with patch("recovery_desktop.preview_image.MAX_PREVIEW_BYTES", len(data)):
            self.assertIn("image", decode_preview_image(self.image_result(data)))

    def test_pixel_limit_rejects_real_png_header_before_decode(self):
        data = png_dimensions(encoded_image(4, 3), 10_000, 4_001)
        reads = []
        class Reader(QImageReader):
            def read(self):
                reads.append(True)
                return super().read()
        with patch("recovery_desktop.preview_image.QImageReader", Reader):
            self.assertEqual(decode_preview_image(self.image_result(data))["image_error"], INVALID_IMAGE)
        self.assertEqual(reads, [])

    def test_exact_pixel_limit_reaches_decoder_and_uses_allocation_guard(self):
        data = png_dimensions(encoded_image(4, 3), 10_000, 4_000)
        configured = []
        class Reader(QImageReader):
            def read(self):
                configured.append((self.allocationLimit(), self.autoTransform(), self.scaledSize()))
                # The bounded header is valid, while its small pixel payload is not.
                return QImage()
        with patch("recovery_desktop.preview_image.QImageReader", Reader):
            result = decode_preview_image(self.image_result(data))
        self.assertEqual(result["image_error"], UNREADABLE_IMAGE)
        self.assertEqual(len(configured), 1)
        limit, transform, size = configured[0]
        self.assertEqual(limit, 64)
        self.assertTrue(transform)
        self.assertEqual((size.width(), size.height()), (680, 272))

    def test_corrupt_pixel_payload_is_a_decode_error(self):
        data = bytearray(encoded_image(4, 3))
        position = 8
        while data[position + 4:position + 8] != b"IDAT":
            position += 12 + struct.unpack(">I", data[position:position + 4])[0]
        data[position + 8] ^= 0xff
        result = decode_preview_image(self.image_result(data))
        self.assertEqual(result["image_error"], UNREADABLE_IMAGE)
        self.assertNotIn("image", result)

    def test_cancellation_before_and_during_decode_does_not_return_image(self):
        data = encoded_image(4, 3)
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), patch("recovery_desktop.preview_image.QImageReader") as reader:
            with self.assertRaises(OperationCancelled):
                decode_preview_image(self.image_result(data))
        reader.assert_not_called()
        control.cancelled.clear()
        class Reader(QImageReader):
            def read(self):
                image = super().read()
                control.cancelled.set()
                return image
        with task_scope(control), patch("recovery_desktop.preview_image.QImageReader", Reader):
            with self.assertRaises(OperationCancelled):
                decode_preview_image(self.image_result(data))

    def test_worker_decodes_off_gui_thread_and_delivers_owned_qimage(self):
        result = self.image_result(encoded_image())
        threads, images, failures = [], [], []
        class Reader(QImageReader):
            def read(self):
                threads.append(QThread.currentThread())
                return super().read()
        worker = Worker(lambda: decode_preview_image(result))
        worker.result_ready.connect(images.append)
        worker.failed.connect(failures.append)
        try:
            with patch("recovery_desktop.preview_image.QImageReader", Reader):
                worker.start()
                deadline = time.monotonic() + 5
                while worker.isRunning() and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.001)
                self.assertTrue(worker.wait(1000))
                self.app.processEvents()
        finally:
            worker.cancel()
            worker.wait()
        self.assertEqual(failures, [])
        self.assertEqual(len(threads), 1)
        self.assertIsNot(threads[0], self.app.thread())
        self.assertEqual(len(images), 1)
        worker.deleteLater()
        del result
        gc.collect()
        self.assertFalse(images[0]["image"].isNull())
        self.assertEqual(images[0]["image"].width(), 640)


if __name__ == "__main__":
    unittest.main()
