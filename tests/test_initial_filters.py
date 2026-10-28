import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from recovery_core.common import RecoveryError
from recovery_core.control import checkpoint

try:
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow, STYLE
    QT = True
except ImportError:
    QT = False


@unittest.skipUnless(QT, 'Install desktop dependencies for GUI tests')
class InitialFilterTests(unittest.TestCase):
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
        self.backend = object()
        self.window.backend = Mock(return_value=self.backend)
        self.errors = []
        self.window.show_error = self.errors.append
        self.window.source_edit.setText(str(self.root / 'source.img'))
        self.window.workspace.setText(str(self.root / 'workspace'))
        self.window.partition.clear()
        self.window.partition.addItem('FAT32', {'filesystem': 'fat32', 'offset': 0, 'sector_size': 512})
        paths = [('/旅行/相片.JPG', '/旅行/相片.JPG'),
                 ('/旅行/计划.DOCX', '/旅行/计划.DOCX'),
                 ('/资料/Straße.txt', '/资料/Straße.txt'),
                 ('/旅行/片段.MP4', '/旅行/片段.MP4'),
                 ('/资料/数据.bin', '/资料/数据.bin'),
                 (None, '/$OrphanFiles/未知.PNG'),
                 ('/旅行/🧭路线.md', '/旅行/🧭路线.md')]
        self.report = {'status': 'scanned', 'source': {'path': str(self.root / 'source.img')},
                       'candidates': [dict(id=f'{index:024x}', inode=f'{65 + index}-128-1',
                                           kind='file', size=10, original_path=original,
                                           observed_path=observed)
                                      for index, (original, observed) in enumerate(paths)]}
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

    def scan_report(self, report=None):
        with patch('recovery_desktop.app.scan', return_value=self.report if report is None else report) as scan:
            self.window.start_scan()
            self.wait_for(lambda: self.window.worker is None)
        return scan

    def visible_ids(self):
        return {self.window.model.items[self.window.proxy.mapToSource(self.window.proxy.index(row, 0)).row()]['id']
                for row in range(self.window.proxy.rowCount())}

    def set_initial(self, query, kind='全部类型'):
        self.window.initial_search.setText(query)
        self.window.initial_kind.setCurrentText(kind)

    def test_empty_conditions_leave_scan_parameters_and_all_candidates_unchanged(self):
        self.assertEqual(self.window.initial_search.text(), '')
        expected_kinds = ['全部类型', '文档', '图片', '影音', '其他']
        for combo in (self.window.initial_kind, self.window.kind):
            self.assertEqual([combo.itemText(i) for i in range(combo.count())], expected_kinds)
        scan = self.scan_report()
        self.assertEqual(scan.call_args.args, (self.root / 'source.img', self.window.session))
        self.assertEqual(scan.call_args.kwargs, dict(backend=self.backend, offset=0, sector_size=512,
            max_candidates=100000, deep_png=False, reassemble_png=False, deep_log=False,
            deep_jpeg=False, reassemble_jpeg=False, deep_office=False))
        self.assertIs(self.window.report, self.report)
        self.assertEqual(self.window.model.items, self.report['candidates'])
        self.assertEqual(self.window.proxy.rowCount(), 7)
        self.assertEqual(self.errors, [])

    def test_name_path_unicode_and_type_combinations_use_existing_filter_semantics(self):
        cases = [('相片', '全部类型', {0}), ('  旅行  ', '文档', {1, 6}),
                 ('STRASSE', '文档', {2}), ('未知', '图片', {5}),
                 ('🧭', '文档', {6}), ('', '图片', {0, 5}),
                 ('', '影音', {3}), ('', '其他', {4}),
                 ('相片', '文档', set()), ('*.JPG', '图片', set())]
        for query, kind, expected in cases:
            with self.subTest(query=query, kind=kind):
                self.set_initial(query, kind)
                self.scan_report()
                self.assertEqual(self.visible_ids(), {f'{index:024x}' for index in expected})
                self.assertEqual(self.window.search.text(), query)
                self.assertEqual(self.window.kind.currentText(), kind)
                self.assertEqual(self.window.model.items, self.report['candidates'])
                self.assertEqual(self.window.initial_search.text(), '')
                self.assertEqual(self.window.initial_kind.currentText(), '全部类型')
        self.assertEqual(self.errors, [])

    def test_conditions_are_captured_at_start_without_changing_scan_backend_arguments(self):
        self.set_initial('旅行', '文档')
        with patch.object(self.window, 'run_task') as run:
            self.window.start_scan()
        operation, loaded = run.call_args.args[1:]
        self.set_initial('later', '影音')
        with patch('recovery_desktop.app.scan', return_value=self.report) as scan:
            loaded(operation())
        self.assertEqual(self.visible_ids(), {'000000000000000000000001', '000000000000000000000006'})
        self.assertEqual(scan.call_args.kwargs['max_candidates'], 100000)
        self.assertEqual(set(scan.call_args.kwargs), {'backend', 'offset', 'sector_size', 'max_candidates',
            'deep_png', 'reassemble_png', 'deep_log', 'deep_jpeg', 'reassemble_jpeg', 'deep_office'})

    def test_no_matches_can_be_cleared_to_show_all_candidates(self):
        self.set_initial('不存在', '图片')
        self.scan_report()
        self.assertTrue(self.window.empty_label.isVisible())
        self.assertIn('7 个候选文件', self.window.results_title.text())
        self.assertIn('显示 0 个', self.window.selected_label.text())
        self.window.search.clear()
        self.window.kind.setCurrentText('全部类型')
        self.assertEqual(self.window.proxy.rowCount(), 7)
        self.assertFalse(self.window.empty_label.isVisible())
        self.assertTrue(self.window.search.isClearButtonEnabled())

    def test_empty_report_remains_valid_with_initial_conditions(self):
        self.set_initial('旅行', '文档')
        self.scan_report(dict(self.report, candidates=[]))
        self.assertEqual(self.window.model.rowCount(), 0)
        self.assertTrue(self.window.empty_label.isVisible())
        self.assertEqual(self.errors, [])

    def test_success_disables_inputs_until_finished_and_clears_next_scan_defaults(self):
        self.set_initial('旅行', '文档')
        with patch('recovery_desktop.app.scan', return_value=self.report):
            self.window.start_scan()
            self.assertFalse(self.window.initial_search.isEnabled())
            self.assertFalse(self.window.initial_kind.isEnabled())
            self.wait_for(lambda: self.window.worker is None)
        self.assertTrue(self.window.initial_search.isEnabled())
        self.assertTrue(self.window.initial_kind.isEnabled())
        self.window.go_home()
        self.scan_report()
        self.assertEqual(self.window.proxy.rowCount(), 7)
        self.assertEqual(self.window.search.text(), '')
        self.assertEqual(self.window.kind.currentText(), '全部类型')

    def test_failed_scan_preserves_conditions_for_retry(self):
        self.set_initial('计划', '文档')
        with patch('recovery_desktop.app.scan', side_effect=RecoveryError('读取失败')):
            self.window.start_scan()
            self.wait_for(lambda: self.window.worker is None)
        self.assertEqual(self.errors, ['读取失败'])
        self.assertEqual(self.window.initial_search.text(), '计划')
        self.assertEqual(self.window.initial_kind.currentText(), '文档')
        self.assertTrue(self.window.initial_search.isEnabled())
        self.assertTrue(self.window.initial_kind.isEnabled())
        self.scan_report()
        self.assertEqual(self.visible_ids(), {'000000000000000000000001'})

    def test_invalid_report_keeps_conditions_and_previous_session(self):
        self.window.load_report(self.root / 'previous', self.report)
        self.set_initial('旅行', '文档')
        self.scan_report(dict(self.report, status='scanning'))
        self.assertIn('扫描记录尚未完成', self.errors[0])
        self.assertEqual(self.window.session, self.root / 'previous')
        self.assertEqual(self.window.initial_search.text(), '旅行')
        self.assertEqual(self.window.initial_kind.currentText(), '文档')

    def test_cancelled_scan_preserves_conditions_for_retry(self):
        self.set_initial('相片', '图片')
        started = threading.Event()

        def scanning(*args, **kwargs):
            started.set()
            while True:
                checkpoint()
                time.sleep(.005)

        with patch('recovery_desktop.app.scan', side_effect=scanning):
            self.window.start_scan()
            self.wait_for(started.is_set)
            self.assertFalse(self.window.initial_search.isEnabled())
            self.assertFalse(self.window.initial_kind.isEnabled())
            self.window.cancel_button.click()
            self.wait_for(lambda: self.window.worker is None)
        self.assertIsNone(self.window.report)
        self.assertEqual(self.window.initial_search.text(), '相片')
        self.assertEqual(self.window.initial_kind.currentText(), '图片')
        self.assertTrue(self.window.initial_search.isEnabled())
        self.assertTrue(self.window.initial_kind.isEnabled())
        self.assertEqual(self.errors, [])
        self.scan_report()
        self.assertEqual(self.visible_ids(), {'000000000000000000000000'})

    def test_opened_session_and_resumed_scan_do_not_inherit_home_or_previous_result_filters(self):
        for action in ('open', 'resume'):
            with self.subTest(action=action):
                self.window.load_report(self.root / 'previous', self.report)
                self.window.search.setText('相片')
                self.window.kind.setCurrentText('图片')
                self.set_initial('未扫描的条件', '影音')
                if action == 'open':
                    with patch('recovery_desktop.app.QFileDialog.getOpenFileName', return_value=(
                            str(self.root / 'other' / 'session.json'), '')), \
                            patch('recovery_desktop.app.read_json', return_value=self.report):
                        self.window.open_session()
                        self.wait_for(lambda: self.window.worker is None)
                else:
                    with patch('recovery_desktop.app.resume_scan', return_value=self.report) as resume:
                        self.window.resume_progress(self.root / 'other' / 'scan-progress.json')
                        self.wait_for(lambda: self.window.worker is None)
                    resume.assert_called_once_with(self.root / 'other', backend=self.backend)
                self.assertEqual(self.window.session, self.root / 'other')
                self.assertEqual(self.window.proxy.rowCount(), 7)
                self.assertEqual(self.window.search.text(), '')
                self.assertEqual(self.window.kind.currentText(), '全部类型')
                self.assertEqual(self.window.initial_search.text(), '未扫描的条件')
        self.assertEqual(self.errors, [])

    def test_invalid_scan_inputs_leave_conditions_available(self):
        self.set_initial('计划', '文档')
        self.window.partition.clear()
        with patch('recovery_desktop.app.scan') as scan:
            self.window.start_scan()
        scan.assert_not_called()
        self.assertIsNone(self.window.worker)
        self.assertEqual(self.window.initial_search.text(), '计划')
        self.assertEqual(self.window.initial_kind.currentText(), '文档')
        self.assertTrue(self.window.initial_search.isEnabled())

    def test_acquisition_mode_disables_scan_only_inputs_without_discarding_them(self):
        self.set_initial('计划', '文档')
        self.window.mode.setCurrentIndex(2)
        self.assertFalse(self.window.initial_search.isEnabled())
        self.assertFalse(self.window.initial_kind.isEnabled())
        self.window.set_busy(False)
        self.assertFalse(self.window.initial_search.isEnabled())
        self.window.mode.setCurrentIndex(0)
        self.assertTrue(self.window.initial_search.isEnabled())
        self.assertTrue(self.window.initial_kind.isEnabled())
        self.assertEqual(self.window.initial_search.text(), '计划')
        self.assertEqual(self.window.initial_kind.currentText(), '文档')


if __name__ == '__main__':
    unittest.main()
