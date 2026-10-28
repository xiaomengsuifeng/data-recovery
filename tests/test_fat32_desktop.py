import contextlib
import io
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from recovery_core import cli
from recovery_core.windows import VolumeSource

try:
    from PySide6.QtCore import QSignalBlocker, Qt
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow, STYLE
    QT = True
except ImportError:
    QT = False


class Fat32CliTests(unittest.TestCase):
    def test_help_describes_fat32_image_deep_scan_scope(self):
        for arguments, expected in ((['--help'], 'FAT32'),
                                    (['scan', '--help'], 'FAT32 镜像支持 PNG/JPEG/DOCX/XLSX 内容深扫')):
            output = io.StringIO()
            with self.subTest(arguments=arguments), contextlib.redirect_stdout(output), \
                    self.assertRaises(SystemExit) as stopped:
                cli.main(arguments)
            self.assertEqual(stopped.exception.code, 0)
            self.assertIn(expected, output.getvalue())

    def test_metadata_scan_preserves_default_options_and_result(self):
        output = io.StringIO()
        report = {'status': 'scanned', 'candidate_count': 2, 'warnings': []}
        with patch.object(cli, 'Tsk') as backend, patch.object(cli, 'scan', return_value=report) as scan, \
                contextlib.redirect_stdout(output):
            result = cli.main(['scan', 'fat32.img', '--output', 'session'])
        self.assertEqual(result, 0)
        self.assertEqual(scan.call_args.args, (Path('fat32.img'), Path('session')))
        self.assertIs(scan.call_args.kwargs['backend'], backend.return_value)
        for option in ('deep_png', 'deep_jpeg', 'deep_office', 'deep_log', 'reassemble_jpeg', 'reassemble_png'):
            self.assertFalse(scan.call_args.kwargs[option])
        self.assertEqual(json.loads(output.getvalue())['candidate_count'], 2)

    def test_png_reassembly_enables_png_scan(self):
        with patch.object(cli, 'Tsk'), patch.object(cli, 'scan', return_value={
                'status': 'scanned', 'candidate_count': 0, 'warnings': []}) as scan, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['scan', 'fat16.img', '--output', 'session', '--reassemble-png']), 0)
        self.assertTrue(scan.call_args.kwargs['deep_png'])
        self.assertTrue(scan.call_args.kwargs['reassemble_png'])


@unittest.skipUnless(QT, 'Install desktop dependencies for GUI tests')
class Fat32DesktopTests(unittest.TestCase):
    def test_candidate_name_uncertainty_and_warnings_are_visible(self):
        from recovery_core.tsk import parse_body
        from recovery_desktop.model import CandidateModel
        items, _ = parse_body(
            "0|/中文.txt (deleted)|24|r/rrwxrwxrwx|0|0|29|1|2|0|4\n"
            "0|/_HORT.TXT (deleted)|28|r/rrwxrwxrwx|0|0|43|1|2|0|4\n", "fat32")
        for index, item in enumerate(items):
            item["id"] = str(index) * 24
        model = CandidateModel()
        model.reset(items)
        self.assertEqual(model.data(model.index(0, 5)), "名称待核对")
        self.assertEqual(model.data(model.index(1, 5)), "原名待确认")
        self.assertEqual(model.data(model.index(1, 4)), "原目录未知")
        for row in range(2):
            tooltip = model.data(model.index(row, 5), Qt.ItemDataRole.ToolTipRole)
            self.assertIn("簇链", tooltip)
            self.assertEqual(model.data(model.index(row, 5), Qt.ItemDataRole.ForegroundRole).name(), "#9b681a")
        self.assertIn("首字符", model.data(model.index(1, 5), Qt.ItemDataRole.ToolTipRole))

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle('Fusion')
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
            self.wait_for_worker()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait_for_worker(self):
        deadline = time.monotonic() + 5
        while self.window.worker is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.app.processEvents()
        self.assertIsNone(self.window.worker)

    def options(self):
        return (self.window.deep_png, self.window.deep_jpeg, self.window.deep_office,
                self.window.deep_log, self.window.reassemble_jpeg, self.window.reassemble_png)

    def content_options(self):
        return (self.window.deep_png, self.window.deep_jpeg, self.window.deep_office,
                self.window.reassemble_jpeg)

    def select(self, filesystem, mode=0):
        self.window.mode.setCurrentIndex(mode)
        self.window.partition.clear()
        choice = {'filesystem': filesystem, 'offset': 0, 'sector_size': 512}
        if mode == 1:
            choice['mount'] = 'Z:\\'
        else:
            self.window.source_edit.setText(str(self.root / 'fat32.img'))
        self.window.partition.addItem(filesystem, choice)

    def test_image_switch_preserves_supported_options_and_clears_non_ntfs_log(self):
        self.assertFalse(self.window.deep_log.isEnabled())
        self.select('NTFS')
        for option in self.options():
            option.setChecked(True)
        for filesystem in ('FAT32', 'exFAT', 'NTFS'):
            with self.subTest(filesystem=filesystem):
                self.select(filesystem)
                self.assertTrue(all(option.isChecked() and option.isEnabled() for option in self.content_options()))
                self.assertEqual(self.window.deep_log.isEnabled(), filesystem == 'NTFS')
                self.assertFalse(self.window.deep_log.isChecked())
                self.assertEqual(self.window.fat32_scope_note.isVisible(), filesystem == 'FAT32')
                if filesystem == 'FAT32':
                    self.assertIn('内容深扫', self.window.fat32_scope_note.text())
                    self.assertIn('原名和目录未知', self.window.fat32_scope_note.text())
        self.window.deep_jpeg.setChecked(False)
        self.assertFalse(self.window.reassemble_jpeg.isChecked())
        self.assertFalse(self.window.reassemble_jpeg.isEnabled())

    def test_busy_restore_preserves_image_options_and_device_switch_clears_them(self):
        self.select('FAT32')
        for option in self.content_options():
            option.setChecked(True)
        self.window.set_busy(True)
        self.select('NTFS')
        self.assertTrue(all(not option.isEnabled() for option in self.options()))
        self.assertTrue(all(option.isChecked() for option in self.content_options()))
        self.select('FAT32')
        self.window.set_busy(False)
        self.assertTrue(all(option.isChecked() and option.isEnabled() for option in self.content_options()))
        self.assertFalse(self.window.deep_log.isEnabled())
        self.assertTrue(self.window.scan_button.isEnabled())
        self.select('FAT32', mode=1)
        self.assertTrue(all(not option.isChecked() and not option.isEnabled() for option in self.options()))
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.window.set_busy(True)
        self.window.set_busy(False)
        self.assertFalse(self.window.exfat_full_scan.isEnabled())
        self.assertTrue(all(not option.isChecked() and not option.isEnabled() for option in self.options()))

    def test_legacy_fat_png_options_capture_and_reset(self):
        for filesystem in ('FAT12', 'FAT16'):
            with self.subTest(filesystem=filesystem):
                self.select(filesystem)
                self.assertTrue(self.window.fat32_scope_note.isVisible())
                self.window.deep_png.setChecked(True)
                self.assertTrue(self.window.reassemble_png.isEnabled())
                self.window.reassemble_png.setChecked(True)
                self.window.run_task = Mock()
                self.window.start_scan()
                operation = self.window.run_task.call_args.args[1]
                self.window.deep_png.setChecked(False)
                self.assertFalse(self.window.reassemble_png.isChecked())
                self.assertFalse(self.window.reassemble_png.isEnabled())
                self.window.backend = Mock(return_value=object())
                with patch('recovery_desktop.app.scan') as scan:
                    operation()
                self.assertTrue(scan.call_args.kwargs['deep_png'])
                self.assertTrue(scan.call_args.kwargs['reassemble_png'])
                self.window.deep_png.setChecked(True)
                self.window.reassemble_png.setChecked(True)
                self.select(filesystem, mode=1)
                self.assertFalse(self.window.reassemble_png.isEnabled())
                self.assertFalse(self.window.reassemble_png.isChecked())
    def test_ntfs_log_reload_selection_cannot_start_on_unknown_source(self):
        self.select('NTFS')
        self.window.deep_log.setChecked(True)
        self.window.partition.clear()
        self.assertTrue(self.window.deep_log.isChecked())
        self.assertFalse(self.window.deep_log.isEnabled())
        self.window.run_task = Mock()
        self.window.start_scan()
        self.window.run_task.assert_not_called()
        self.window.partition.addItem('Unknown image', {'offset': 0, 'sector_size': 512})
        self.window.start_scan()
        self.window.run_task.assert_not_called()
        self.assertIn('未知文件系统', self.errors[-1])
        self.select('NTFS')
        self.assertTrue(self.window.deep_log.isChecked())
        self.assertTrue(self.window.deep_log.isEnabled())
        self.select('NTFS', mode=1)
        self.assertFalse(self.window.deep_log.isChecked())
        self.assertFalse(self.window.deep_log.isEnabled())

    def test_fat32_scan_captures_metadata_only_and_uses_full_volume_timeout(self):
        for mode in (0, 1):
            with self.subTest(mode=mode):
                self.select('FAT32', mode)
                if mode:
                    self.assertIn('60 分钟', self.window.fat32_scope_note.text())
                else:
                    self.assertNotIn('60 分钟', self.window.fat32_scope_note.text())
                self.window.exfat_full_scan.setChecked(False)
                self.window.run_task = Mock()
                self.window.start_scan()
                self.window.run_task.assert_called_once()
                operation = self.window.run_task.call_args.args[1]
                self.select('exFAT', mode=1)
                backend = object()
                self.window.backend = Mock(return_value=backend)
                with patch('recovery_desktop.app.scan') as scan:
                    operation()
                self.window.backend.assert_called_once_with(**({'timeout': 3600} if mode else {}))
                self.assertIs(scan.call_args.kwargs['backend'], backend)
                self.assertIsInstance(scan.call_args.args[0], VolumeSource if mode else Path)
                for option in ('deep_png', 'deep_jpeg', 'deep_office', 'deep_log', 'reassemble_jpeg'):
                    self.assertFalse(scan.call_args.kwargs[option])
        self.assertEqual(self.errors, [])

    def test_image_deep_scan_options_are_captured_before_later_ui_changes(self):
        for selected in ('deep_png', 'deep_jpeg', 'deep_office', 'reassemble_jpeg', 'all'):
            with self.subTest(selected=selected):
                self.select('FAT32')
                for option in self.content_options():
                    option.setChecked(False)
                expected = {name: selected in (name, 'all') for name in
                            ('deep_png', 'deep_jpeg', 'deep_office', 'reassemble_jpeg')}
                if expected['reassemble_jpeg']:
                    expected['deep_jpeg'] = True
                for name, checked in expected.items():
                    getattr(self.window, name).setChecked(checked)
                self.window.run_task = Mock()
                self.window.start_scan()
                self.window.run_task.assert_called_once()
                operation = self.window.run_task.call_args.args[1]
                self.select('exFAT', mode=1)
                backend = object()
                self.window.backend = Mock(return_value=backend)
                with patch('recovery_desktop.app.scan') as scan:
                    operation()
                self.window.backend.assert_called_once_with()
                self.assertIsInstance(scan.call_args.args[0], Path)
                self.assertIs(scan.call_args.kwargs['backend'], backend)
                self.assertFalse(scan.call_args.kwargs['deep_log'])
                for name, checked in expected.items():
                    self.assertEqual(scan.call_args.kwargs[name], checked)
        self.assertEqual(self.errors, [])

    def test_stale_log_option_is_rejected_for_non_ntfs_images(self):
        for filesystem in ('FAT32', 'exFAT'):
            with self.subTest(filesystem=filesystem):
                self.select(filesystem)
                self.window.deep_log.setChecked(True)
                self.window.run_task = Mock()
                self.window.start_scan()
                self.window.run_task.assert_not_called()
                self.assertIn('仅支持 NTFS 镜像', self.errors[-1])
                self.assertIn(filesystem, self.errors[-1])

    def test_stale_live_volume_deep_options_are_rejected_before_worker(self):
        self.window.run_task = Mock()
        for filesystem in ('FAT32', 'exFAT', 'NTFS'):
            self.select(filesystem, mode=1)
            for option in self.options():
                with self.subTest(filesystem=filesystem, option=option.text()):
                    with QSignalBlocker(option):
                        option.setChecked(True)
                    self.window.start_scan()
                    self.window.run_task.assert_not_called()
                    self.assertIn('请先创建镜像', self.errors[-1])
                    with QSignalBlocker(option):
                        option.setChecked(False)

    def test_loading_fat32_partition_finishes_with_correct_controls(self):
        choice = {'filesystem': 'fat32', 'offset': 0, 'sector_size': 512,
                  'size': 64 * 1024 * 1024, 'label': 'FAT32 合成镜像'}
        self.window.deep_png.setChecked(True)
        with patch('recovery_desktop.app.inspect_image', return_value=[choice]) as inspect:
            self.window.load_image(self.root / 'fat32.img')
            self.wait_for_worker()
        inspect.assert_called_once_with(self.root / 'fat32.img')
        self.assertEqual(self.window.partition.currentData(), choice)
        self.assertTrue(self.window.deep_png.isChecked())
        self.assertTrue(all(option.isEnabled() for option in self.content_options()[:-1]))
        self.assertFalse(self.window.reassemble_jpeg.isEnabled())
        self.assertFalse(self.window.deep_log.isEnabled())
        self.assertFalse(self.window.deep_log.isChecked())
        self.assertIn('FAT32', self.window.task_label.text())
        self.assertEqual(self.errors, [])

    def test_help_explains_image_scope_and_content_uncertainty(self):
        with patch('recovery_desktop.app.QMessageBox.information') as shown:
            self.window.show_help()
        text = shown.call_args.args[2]
        self.assertIn('NTFS / exFAT / FAT12 / FAT16 / FAT32 镜像支持 PNG / JPEG / DOCX / XLSX', text)
        self.assertIn('内容结果原名和目录未知', text)
        self.assertIn('旧日志恢复仅支持 NTFS 镜像', text)
        self.assertNotIn('FAT32 当前仅支持元数据恢复', text)

    def test_ntfs_volume_does_not_use_unchecked_exfat_strategy(self):
        self.select('NTFS', mode=1)
        self.window.exfat_full_scan.setChecked(False)
        self.window.run_task = Mock()
        self.window.start_scan()
        operation = self.window.run_task.call_args.args[1]
        self.window.backend = Mock(side_effect=lambda: object())
        with patch('recovery_desktop.app.scan'):
            operation()
        self.window.backend.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
