import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

try:
    from PySide6.QtWidgets import QApplication
    from recovery_core.control import checkpoint
    from recovery_core.windows import VolumeSource
    from recovery_desktop.app import RecoveryWindow, STYLE
    QT = True
except ImportError:
    QT = False


@unittest.skipUnless(QT, "Install desktop dependencies for GUI tests")
class DesktopScanScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.window = RecoveryWindow()
        self.window.choose_source = Mock()
        self.errors = []
        self.window.show_error = self.errors.append
        self.window.workspace.setText(str(self.root))
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        if self.window.worker is not None:
            self.window.cancel_task()
            self.wait_for(lambda: self.window.worker is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.app.processEvents()
        self.assertTrue(condition())

    def select_source(self, mode, filesystem="exFAT"):
        self.window.mode.setCurrentIndex(mode)
        self.window.partition.clear()
        choice = {"filesystem": filesystem, "sector_size": 512, "offset": 0}
        if mode == 1:
            choice["mount"] = "Z:\\"
        elif mode == 2:
            choice["number"] = 99
        else:
            self.window.source_edit.setText(str(self.root / "source.img"))
        self.window.partition.addItem("Simulated source", choice)

    def capture_scan(self):
        self.window.run_task = Mock()
        self.window.start_scan()
        self.window.run_task.assert_called_once()
        self.assertEqual(self.errors, [])
        return self.window.run_task.call_args.args[1]

    def test_scope_choice_and_explanation_are_visible_and_default_to_full(self):
        self.assertTrue(self.window.exfat_full_scan.isChecked())
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.select_source(1)
        self.window.home_scroll.ensureWidgetVisible(self.window.exfat_full_scan)
        self.app.processEvents()
        self.assertTrue(self.window.exfat_full_scan.isVisible())
        self.assertTrue(self.window.exfat_scope_note.isVisible())
        viewport = self.window.home_scroll.viewport()
        checkbox = self.window.exfat_full_scan
        self.assertTrue(viewport.rect().contains(checkbox.mapTo(viewport, checkbox.rect().center())))
        self.assertIn("孤立记录", checkbox.text())
        for detail in ("60 分钟", "可取消", "可达目录"):
            self.assertIn(detail, self.window.exfat_scope_note.text())

    def test_default_full_exfat_volume_captures_scope_and_uses_one_hour_timeout(self):
        self.select_source(1)
        operation = self.capture_scan()
        self.window.exfat_full_scan.setChecked(False)
        self.select_source(0)
        with patch("recovery_desktop.app.Tsk") as backend, patch("recovery_desktop.app.scan") as scan:
            operation()
        backend.assert_called_once_with(self.window.tsk_bin, timeout=3600, exfat_directory_only=False)
        self.assertEqual(scan.call_args.args[0], VolumeSource("Z:\\"))
        self.assertIs(scan.call_args.kwargs["backend"], backend.return_value)

    def test_quick_volume_captures_scope_and_keeps_normal_timeout(self):
        self.select_source(1)
        self.window.exfat_full_scan.setChecked(False)
        operation = self.capture_scan()
        self.window.exfat_full_scan.setChecked(True)
        self.select_source(0)
        with patch("recovery_desktop.app.Tsk") as backend, patch("recovery_desktop.app.scan") as scan:
            operation()
        backend.assert_called_once_with(self.window.tsk_bin, timeout=600, exfat_directory_only=True)
        self.assertEqual(scan.call_args.args[0], VolumeSource("Z:\\"))
        self.assertIs(scan.call_args.kwargs["backend"], backend.return_value)

    def test_images_and_other_full_volumes_keep_zero_argument_backend_compatibility(self):
        for mode, filesystem, full in ((0, "exFAT", False), (0, "exFAT", True),
                                       (0, "NTFS", True), (1, "NTFS", True), (1, "", True)):
            with self.subTest(mode=mode, filesystem=filesystem, full=full):
                self.select_source(mode, filesystem)
                self.window.exfat_full_scan.setChecked(full)
                operation = self.capture_scan()
                backend = object()
                self.window.backend = Mock(side_effect=lambda: backend)
                with patch("recovery_desktop.app.scan") as scan:
                    operation()
                self.window.backend.assert_called_once_with()
                self.assertIs(scan.call_args.kwargs["backend"], backend)
                source = scan.call_args.args[0]
                self.assertIsInstance(source, VolumeSource if mode else Path)

    def test_backend_defaults_do_not_enable_quick_scope_or_extend_timeout(self):
        self.select_source(1)
        self.window.exfat_full_scan.setChecked(False)
        with patch("recovery_desktop.app.Tsk") as backend:
            self.window.backend()
        backend.assert_called_once_with(self.window.tsk_bin, timeout=600, exfat_directory_only=False)

    def test_disk_capture_mode_rejects_scan_without_constructing_backend(self):
        self.select_source(2)
        self.window.run_task = Mock()
        with patch("recovery_desktop.app.Tsk") as backend, patch("recovery_desktop.app.scan") as scan:
            self.window.start_scan()
        self.window.run_task.assert_not_called()
        backend.assert_not_called()
        scan.assert_not_called()
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.assertIn("整盘来源请先创建镜像", self.errors[0])

    def test_scope_is_enabled_only_for_idle_volume_mode(self):
        self.select_source(1)
        self.assertTrue(self.window.exfat_full_scan.isEnabled())
        self.window.set_busy(True)
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.assertTrue(self.window.cancel_button.isEnabled())
        self.select_source(0)
        self.select_source(1)
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.window.set_busy(False)
        self.assertTrue(self.window.exfat_full_scan.isEnabled())
        self.select_source(2)
        self.window.set_busy(False)
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.select_source(0)
        self.window.set_busy(False)
        self.assertFalse(self.window.exfat_full_scan.isEnabled())

    def test_full_scan_worker_keeps_cancel_available_and_restores_scope_control(self):
        self.select_source(1)
        started = threading.Event()

        def scanning(*args, **kwargs):
            started.set()
            while True:
                checkpoint()
                time.sleep(.005)

        with patch("recovery_desktop.app.Tsk") as backend, \
                patch("recovery_desktop.app.scan", side_effect=scanning), \
                patch.object(self.window, "load_report") as loaded:
            self.window.start_scan()
            self.wait_for(started.is_set)
            self.assertFalse(self.window.exfat_full_scan.isEnabled())
            self.assertTrue(self.window.cancel_button.isEnabled())
            self.window.cancel_button.click()
            self.wait_for(lambda: self.window.worker is None)
        backend.assert_called_once_with(self.window.tsk_bin, timeout=3600, exfat_directory_only=False)
        loaded.assert_not_called()
        self.assertEqual(self.errors, [])
        self.assertTrue(self.window.exfat_full_scan.isEnabled())
        self.assertFalse(self.window.cancel_button.isEnabled())
        self.assertIn("任务已取消", self.window.task_label.text())


if __name__ == "__main__":
    unittest.main()
