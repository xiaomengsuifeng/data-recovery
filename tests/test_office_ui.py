import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QT = True
except ImportError:
    QT = False

if QT:
    from recovery_desktop.app import RecoveryWindow, STYLE
    from recovery_desktop.model import CandidateModel, CandidateFilter


@unittest.skipUnless(QT, 'Install desktop dependencies for GUI tests')
class OfficeUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle('Fusion')
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.window = RecoveryWindow()
        self.errors = []
        self.window.show_error = self.errors.append
        self.window.backend = lambda: object()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.wait_task()
        self.window.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def wait_task(self):
        deadline = time.monotonic() + 10
        while self.window.worker is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.app.processEvents()
        self.assertIsNone(self.window.worker)

    def prepare_scan(self):
        self.window.source_edit.setText(str(self.root / 'source.img'))
        self.window.workspace.setText(str(self.root))
        self.window.partition.clear()
        self.window.partition.addItem('Test exFAT', {'offset': 128, 'sector_size': 512, 'filesystem': 'exfat'})

    def test_office_scan_option_is_forwarded_and_locked_while_busy(self):
        self.prepare_scan()
        self.assertFalse(self.window.deep_office.isChecked())
        self.window.deep_office.setChecked(True)
        report = {'status': 'scanned', 'candidates': [], 'source': {'path': str(self.root / 'source.img')}}
        with patch('recovery_desktop.app.scan', return_value=report) as scan:
            self.window.start_scan()
            self.assertFalse(self.window.deep_office.isEnabled())
            self.wait_task()
        self.assertFalse(self.errors)
        self.assertIs(scan.call_args.kwargs['deep_office'], True)
        self.assertEqual(scan.call_args.kwargs['offset'], 128)
        self.assertIs(scan.call_args.kwargs['deep_png'], False)
        self.assertIs(scan.call_args.kwargs['deep_jpeg'], False)
        self.assertTrue(self.window.deep_office.isEnabled())
        self.assertTrue(self.window.deep_office.isChecked())
        self.assertEqual(self.window.pages.currentIndex(), 1)

    def test_office_option_defaults_to_false_for_normal_scan(self):
        self.prepare_scan()
        report = {'status': 'scanned', 'candidates': [], 'source': {'path': 'source.img'}}
        with patch('recovery_desktop.app.scan', return_value=report) as scan:
            self.window.start_scan()
            self.wait_task()
        self.assertIs(scan.call_args.kwargs['deep_office'], False)
        self.assertFalse(self.errors)

    def test_switching_to_device_modes_clears_office_and_keeps_it_disabled(self):
        self.window.choose_source = lambda: None
        for mode in (1, 2):
            with self.subTest(mode=mode):
                self.window.mode.setCurrentIndex(0)
                self.window.deep_office.setChecked(True)
                self.window.mode.setCurrentIndex(mode)
                self.assertFalse(self.window.deep_office.isChecked())
                self.assertFalse(self.window.deep_office.isEnabled())
                self.window.set_busy(True)
                self.window.set_busy(False)
                self.assertFalse(self.window.deep_office.isEnabled())
                self.window.mode.setCurrentIndex(0)
                self.assertTrue(self.window.deep_office.isEnabled())
                self.assertFalse(self.window.deep_office.isChecked())

    def test_office_controls_restore_after_failure_and_cancellation(self):
        self.prepare_scan()
        self.window.deep_office.setChecked(True)
        for error in (RecoveryError('Office validation budget exceeded'), OperationCancelled()):
            with self.subTest(error=type(error).__name__), patch('recovery_desktop.app.scan', side_effect=error):
                self.window.start_scan()
                self.wait_task()
                self.assertTrue(self.window.deep_office.isEnabled())
                self.assertTrue(self.window.deep_office.isChecked())
                self.assertFalse(self.window.cancel_button.isEnabled())
        self.assertEqual(len(self.errors), 1)
        self.assertIn('budget exceeded', self.errors[0])
        self.assertIn('已取消', self.window.task_label.text())

    def test_office_progress_and_scrollable_controls_remain_visible(self):
        self.window.on_progress({'phase': 'office', 'completed': 3, 'total': 4})
        self.assertIn('DOCX / XLSX', self.window.task_label.text())
        self.assertEqual(self.window.progress_bar.value(), 750)
        self.window.resize(1020, 720)
        self.app.processEvents()
        for control in (self.window.deep_office, self.window.scan_button):
            self.window.home_scroll.ensureWidgetVisible(control)
            self.app.processEvents()
            center = control.mapTo(self.window.home_scroll.viewport(), control.rect().center())
            self.assertTrue(self.window.home_scroll.viewport().rect().contains(center))
            self.assertGreaterEqual(control.height(), control.sizeHint().height())

    def test_office_candidates_are_documents_with_generated_names_and_clear_limits(self):
        model = CandidateModel()
        candidates = [
            {'id': f'{number:024x}', 'kind': 'file', 'original_path': None, 'size': 1024,
             'observed_path': f'/Carved/Office/{kind}_0000000000001000.{kind}',
             'recovery_method': 'office_carving', 'path_evidence': 'content_signature_only',
             'carving': {'format': kind}}
            for number, kind in enumerate(('docx', 'xlsx'))
        ]
        model.reset(candidates)
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        proxy.configure('', '文档')
        self.assertEqual(proxy.rowCount(), 2)
        for row in range(2):
            self.assertEqual(model.data(model.index(row, 2)), '文档')
            self.assertEqual(model.data(model.index(row, 4)), '原目录未知')
            self.assertEqual(model.data(model.index(row, 5)), '深度扫描·生成名称')
            tip = model.data(model.index(row, 1), Qt.ItemDataRole.ToolTipRole)
            self.assertIn('原名与目录未知', tip)
            self.assertIn('ZIP', tip)
            self.assertIn('不代表文档内容与删除前一致', tip)
        proxy.configure('', '图片')
        self.assertEqual(proxy.rowCount(), 0)
