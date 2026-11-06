"""Partition discovery cancellation through real temporary image reads."""
import io
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import struct
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch
import zlib

from recovery_core import partitions
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_desktop_core import boot

try:
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.worker import Worker
    QT = True
except ImportError:
    QT = False


def gpt_image(count=4):
    data = bytearray(512 * 160)
    data[510:512] = b'\x55\xaa'
    data[450] = 238
    struct.pack_into('<II', data, 454, 1, 159)
    entries = bytearray(128 * count)
    entries[-128:-112] = bytes([1]) * 16
    struct.pack_into('<QQ', entries, len(entries) - 96, 40, 103)
    header = bytearray(512)
    header[:8] = b'EFI PART'
    struct.pack_into('<I', header, 12, 92)
    struct.pack_into('<QIII', header, 72, 2, count, 128, zlib.crc32(entries))
    struct.pack_into('<I', header, 16, zlib.crc32(header[:92]))
    data[512:1024] = header
    data[1024:1024 + len(entries)] = entries
    data[40*512:41*512] = boot()
    return bytes(data)


class PartitionCancellationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.image = Path(temporary.name) / 'image.img'
        self.raw = bytes(boot()) + bytes(63*512)
        self.image.write_bytes(self.raw)
        self.control = TaskControl()

    def test_pre_cancelled_does_not_open_image(self):
        self.control.cancelled.set()
        stream = io.BytesIO(self.raw)
        self.addCleanup(stream.close)
        with task_scope(self.control), patch.object(Path, 'open', return_value=stream) as opened, \
                self.assertRaises(OperationCancelled):
            partitions.inspect_image(self.image)
        opened.assert_not_called()

    def test_cancellation_during_read_closes_input_without_later_reads(self):
        for kind, raw, trigger in (('volume', self.raw, 0), ('gpt', gpt_image(), 1024)):
            with self.subTest(kind=kind):
                self.image.write_bytes(raw)
                self.control.cancelled.clear()
                reads = []
                control = self.control
                class Input(io.BytesIO):
                    def read(self, size=-1):
                        at = self.tell()
                        reads.append(at)
                        data = super().read(size)
                        if at == trigger:
                            control.cancelled.set()
                        return data
                stream = Input(raw)
                with patch.object(Path, 'open', return_value=stream), \
                        patch.object(partitions, 'read_boot_sector', side_effect=partitions.RecoveryError('no backup')), \
                        task_scope(self.control), self.assertRaises(OperationCancelled):
                    partitions.inspect_image(self.image)
                self.assertTrue(stream.closed)
                self.assertEqual(reads[-1], trigger)
                self.assertEqual(reads.count(trigger), 1)

    def test_cancelled_empty_gpt_entries_stop_before_next_entry(self):
        raw = gpt_image()
        self.image.write_bytes(raw)
        inspected = []
        control = self.control
        class Entries(bytes):
            def __getitem__(self, key):
                if isinstance(key, slice):
                    inspected.append(key.start)
                    control.cancelled.set()
                return super().__getitem__(key)
        class Input(io.BytesIO):
            def read(self, size=-1):
                at = self.tell()
                data = super().read(size)
                return Entries(data) if at == 1024 and size == 512 else data
        stream = Input(raw)
        with patch.object(Path, 'open', return_value=stream), \
                patch.object(partitions, 'read_boot_sector', side_effect=partitions.RecoveryError('no backup')), \
                task_scope(self.control), self.assertRaises(OperationCancelled):
            partitions.inspect_image(self.image)
        self.assertEqual(inspected, [0])
        self.assertTrue(stream.closed)

    def test_cancel_after_format_validation_does_not_return_success(self):
        identify = partitions.boot_format
        def cancel(raw):
            result = identify(raw)
            self.control.cancelled.set()
            return result
        with patch.object(partitions, 'boot_format', side_effect=cancel), \
                task_scope(self.control), self.assertRaises(OperationCancelled):
            partitions.inspect_image(self.image)

    def test_cancel_after_failed_backup_probe_stops_other_sector_sizes(self):
        self.image.write_bytes(bytes(len(self.raw)))
        def cancel(*args, **kwargs):
            self.control.cancelled.set()
            raise partitions.RecoveryError('not a backup')
        with patch.object(partitions, 'read_boot_sector', side_effect=cancel) as probe, \
                task_scope(self.control), self.assertRaises(OperationCancelled):
            partitions.inspect_image(self.image)
        self.assertEqual(probe.call_count, 1)

    def test_uncancelled_volume_and_gpt_keep_results_and_source_bytes(self):
        for raw, expected in ((self.raw, 0), (gpt_image(), 40)):
            with self.subTest(offset=expected):
                self.image.write_bytes(raw)
                with task_scope(self.control):
                    result, = partitions.inspect_image(self.image)
                self.assertEqual((result['offset'], result['size'], result['filesystem']), (expected, 32768, 'ntfs'))
                self.assertEqual(self.image.read_bytes(), raw)

    @unittest.skipUnless(QT, 'Install desktop dependencies')
    def test_worker_cancel_during_read_emits_cancelled_without_success(self):
        app = QApplication.instance() or QApplication([])
        entered, release = Event(), Event()
        results, errors, cancellations, reads = [], [], [], []
        class Input(io.BytesIO):
            def read(self, size=-1):
                reads.append(self.tell())
                result = super().read(size)
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('Partition read gate timeout')
                return result
        stream = Input(self.raw)
        worker = Worker(lambda: partitions.inspect_image(self.image))
        worker.result_ready.connect(results.append)
        worker.failed.connect(errors.append)
        worker.cancelled.connect(lambda: cancellations.append(True))
        with patch.object(Path, 'open', return_value=stream):
            try:
                worker.start()
                deadline = time.monotonic() + 5
                while not entered.is_set():
                    self.assertLess(time.monotonic(), deadline)
                    app.processEvents()
                    time.sleep(.001)
                worker.cancel()
            finally:
                release.set()
                self.assertTrue(worker.wait(5000))
            app.processEvents()
        self.assertEqual(cancellations, [True])
        self.assertEqual((results, errors), ([], []))
        self.assertEqual(reads, [0])
        self.assertTrue(stream.closed)
        worker.deleteLater()
        app.processEvents()


if __name__ == '__main__':
    unittest.main()
