import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

from recovery_core.control import checkpoint

try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow, prepare_mapping
    from recovery_desktop.model import CandidateModel
    QT = True
except ImportError:
    QT = False


def report(count, prefix='照片'):
    return dict(status='scanned', source=dict(path='source.img'), candidates=[
        dict(id=f'{index:024x}', inode=f'{65 + index}-128-1', kind='file', size=index,
             original_path=f'/旅行/{prefix}{index}.txt', observed_path=f'/observed/{index}')
        for index in range(count)])


@unittest.skipUnless(QT, 'Install desktop dependencies')
class DesktopResponsivenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = RecoveryWindow()
        self.window.backend = Mock(return_value=object())
        self.errors = []
        self.window.show_error = self.errors.append
        self.old = report(2, '旧结果')
        self.window.load_report(Path('previous'), self.old)
        self.window.model.set_checked_rows([0])

    def tearDown(self):
        if self.window.worker:
            self.window.cancel_task()
            self.wait_for(lambda: self.window.worker is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = time.monotonic() + 10
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.app.processEvents()
        self.assertTrue(condition())

    def assert_old(self):
        self.assertIs(self.window.report, self.old)
        self.assertEqual(self.window.session, Path('previous'))
        self.assertEqual(self.window.model.items, self.old['candidates'])
        self.assertEqual(self.window.model.checked, {'0' * 24})

    def test_background_preparation_and_main_thread_commit_with_progress(self):
        new = report(10)
        main_thread = threading.get_ident()
        preparation_threads, commit_threads, phases = [], [], []
        commit_states = []
        release = threading.Event()
        original = CandidateModel.prepare
        def prepare(candidates):
            preparation_threads.append(threading.get_ident())
            while not release.wait(.002):
                checkpoint()
            return original(candidates)
        self.window.model.modelReset.connect(lambda: commit_threads.append(threading.get_ident()))
        self.window.model.modelAboutToBeReset.connect(lambda: commit_states.append(
            (self.window.cancel_button.isEnabled(), self.window.task_label.text())))
        done = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch.object(CandidateModel, 'prepare', side_effect=prepare):
            self.window.load_report('next', new, query='照片1', kind='文档', completed=done)
            self.assert_old()
            self.assertIsNotNone(self.window.worker)
            self.assertFalse(self.window.search.isEnabled())
            self.window.worker.changed.connect(lambda event: phases.append(event['phase']))
            release.set()
            self.wait_for(lambda: self.window.worker is None)
        self.assertEqual(commit_threads, [main_thread])
        self.assertEqual(commit_states, [(False, '正在显示候选文件…')])
        self.assertEqual(len(preparation_threads), 1)
        self.assertNotEqual(preparation_threads[0], main_thread)
        self.assertIs(self.window.report, new)
        self.assertEqual(self.window.proxy.rowCount(), 1)
        self.assertIn('prepare_results', phases)
        self.assertTrue(self.window.search.isEnabled())
        done.assert_called_once_with()
        self.assertEqual(self.errors, [])

    def test_cancel_preparation_preserves_session_filters_and_selection(self):
        self.window.search.setText('旧结果')
        started = threading.Event()
        def prepare(_):
            started.set()
            while True:
                checkpoint()
                time.sleep(.002)
        done = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch.object(CandidateModel, 'prepare', side_effect=prepare):
            self.window.load_report('new', report(10), query='new', completed=done)
            self.wait_for(started.is_set)
            # The GUI event loop must remain available during preparation.
            ping = []
            QTimer.singleShot(0, lambda: ping.append(True))
            self.wait_for(lambda: bool(ping))
            self.window.cancel_button.click()
            self.wait_for(lambda: self.window.worker is None)
        self.assert_old()
        self.assertEqual(self.window.search.text(), '旧结果')
        self.assertTrue(self.window.search.isEnabled())
        done.assert_not_called()
        self.assertEqual(self.errors, [])

    def test_async_validation_or_preparation_failure_keeps_previous_state(self):
        for mode in ('invalid', 'allocation'):
            with self.subTest(mode=mode), patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3):
                new = report(10)
                if mode == 'invalid':
                    new['candidates'][5]['id'] = new['candidates'][0]['id']
                    self.window.load_report('invalid', new)
                    self.wait_for(lambda: self.window.worker is None)
                else:
                    with patch.object(CandidateModel, 'prepare', side_effect=MemoryError('cache failure')):
                        self.window.load_report('invalid', new)
                        self.wait_for(lambda: self.window.worker is None)
                self.assert_old()
        self.assertEqual(len(self.errors), 2)

    def test_scan_worker_handoff_stays_busy_and_completes_only_after_preparation(self):
        self.window.partition.clear()
        self.window.partition.addItem('NTFS', dict(filesystem='ntfs', offset=0, sector_size=512))
        self.window.source_edit.setText('source.img')
        self.window.workspace.setText('workspace')
        self.window.initial_search.setText('照片1')
        new = report(10)
        started, release = threading.Event(), threading.Event()
        original = CandidateModel.prepare
        def prepare(candidates):
            started.set()
            while not release.wait(.002):
                checkpoint()
            return original(candidates)
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.scan', return_value=new), \
                patch.object(CandidateModel, 'prepare', side_effect=prepare):
            self.window.start_scan()
            self.wait_for(started.is_set)
            self.assertFalse(self.window.scan_button.isEnabled())
            self.assertEqual(self.window.initial_search.text(), '照片1')
            self.assert_old()
            release.set()
            self.wait_for(lambda: self.window.worker is None)
        self.assertIs(self.window.report, new)
        self.assertEqual(self.window.proxy.rowCount(), 1)
        self.assertEqual(self.window.initial_search.text(), '')
        self.assertIsNone(self.window._pending_load)

    def test_cancel_after_worker_result_is_queued_does_not_commit(self):
        done = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3):
            self.window.load_report('next', report(10), completed=done)
            # Finish without processing the queued result signal, then cancel.
            self.assertTrue(self.window.worker.wait(5000))
            self.window.cancel_task()
            self.wait_for(lambda: self.window.worker is None)
        self.assert_old()
        done.assert_not_called()
        self.assertIn('已取消', self.window.task_label.text())

    def test_cancel_after_scan_result_is_queued_does_not_start_loading(self):
        for count in (0, 10):
            with self.subTest(count=count), patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3):
                new = report(count)
                self.window.run_task('scanning', lambda: new,
                                     lambda result: self.window.load_report('next', result))
                self.assertTrue(self.window.worker.wait(5000))
                self.window.cancel_task()
                self.wait_for(lambda: self.window.worker is None)
                self.assert_old()
                self.assertIsNone(self.window._pending_load)
                self.assertIn('已取消', self.window.task_label.text())

    def test_cancel_queued_handoff_keeps_old_state(self):
        done = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3):
            def delivered(result):
                self.window.load_report('next', result, completed=done)
                self.assertIsNotNone(self.window._pending_load)
                self.window.cancel_task()
            self.window.run_task('scanning', lambda: report(10), delivered)
            self.wait_for(lambda: self.window.worker is None)
        self.assert_old()
        self.assertIsNone(self.window._pending_load)
        self.assertIn('已取消', self.window.task_label.text())
        done.assert_not_called()

    def test_close_during_loading_cancels_and_does_not_replace_result(self):
        started = threading.Event()
        def prepare(_):
            started.set()
            while True:
                checkpoint()
                time.sleep(.002)
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch.object(CandidateModel, 'prepare', side_effect=prepare):
            self.window.show()
            self.window.load_report('next', report(10))
            self.wait_for(started.is_set)
            self.window.close()
            self.wait_for(lambda: self.window.worker is None)
        self.assertFalse(self.window.isVisible())
        self.assert_old()

    def test_burst_typing_is_coalesced_and_enter_applies_latest_query(self):
        self.window.load_report('typing', report(20, 'file'))
        with patch('recovery_desktop.app.DEBOUNCED_SEARCH_COUNT', 3), \
                patch.object(self.window.proxy, 'configure', wraps=self.window.proxy.configure) as configured:
            QTest.keyClicks(self.window.search, 'file19')
            self.assertEqual(configured.call_count, 0)
            self.assertTrue(self.window.filter_timer.isActive())
            self.wait_for(lambda: not self.window.filter_timer.isActive())
            configured.assert_called_once_with('file19', '全部类型')
            self.assertEqual(self.window.proxy.rowCount(), 1)
            self.window.search.setText('file1')
            QTest.keyClick(self.window.search, Qt.Key.Key_Return)
            self.assertEqual(configured.call_count, 2)
            self.assertFalse(self.window.filter_timer.isActive())
            self.assertEqual(self.window.proxy.rowCount(), 11)

    def test_select_preview_kind_and_clear_flush_pending_search(self):
        self.window.load_report('typing', report(20, 'file'))
        with patch('recovery_desktop.app.DEBOUNCED_SEARCH_COUNT', 3):
            self.window.search.setText('file19')
            self.window.select_visible()
            self.assertEqual(self.window.model.checked, {f'{19:024x}'})
            self.window.search.setText('file1')
            self.window.kind.setCurrentText('文档')
            self.assertFalse(self.window.filter_timer.isActive())
            self.assertEqual(self.window.proxy.rowCount(), 11)
            self.window.table.setCurrentIndex(self.window.proxy.index(0, 0))
            self.window.search.setText('absent')
            with patch.object(self.window, 'run_task') as task:
                self.window.request_preview()
                task.assert_not_called()
            self.assertEqual(self.window.proxy.rowCount(), 0)
            self.window.search.clear()
            self.assertEqual(self.window.proxy.rowCount(), 20)
            self.assertEqual(self.window.model.checked, {f'{19:024x}'})

    def test_new_report_discards_pending_query_without_later_reapplication(self):
        with patch('recovery_desktop.app.DEBOUNCED_SEARCH_COUNT', 3):
            self.window.model.reset(report(20)['candidates'])
            self.window.search.setText('stale')
            self.assertTrue(self.window.filter_timer.isActive())
            self.window.load_report('empty', report(0), query='new')
            self.assertFalse(self.window.filter_timer.isActive())
            self.assertEqual(self.window.proxy.query, 'new')
            self.assertEqual(self.window.model.rowCount(), 0)

    def test_search_threshold_is_independent_and_whitespace_applies_immediately(self):
        self.window.load_report('typing', report(20, 'file'))
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.DEBOUNCED_SEARCH_COUNT', 21):
            self.window.search.setText('file19')
            self.assertFalse(self.window.filter_timer.isActive())
            self.assertEqual(self.window.proxy.rowCount(), 1)
        with patch('recovery_desktop.app.DEBOUNCED_SEARCH_COUNT', 20):
            self.window.search.setText('file1')
            self.assertTrue(self.window.filter_timer.isActive())
            self.assertEqual(self.window.filter_timer.interval(), 75)
            self.window.search.setText('  ')
            self.assertFalse(self.window.filter_timer.isActive())
            self.assertEqual(self.window.proxy.rowCount(), 20)
            self.assertTrue(self.window.filter_status.isHidden())

    def test_initial_filter_and_order_are_prepared_off_thread_before_install(self):
        new = report(30)
        new['candidates'][19]['size'] = (1 << 53) + 1
        self.window.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        calls, visible_at_reset = [], []
        self.window.proxy.modelReset.connect(
            lambda: visible_at_reset.append(self.window.proxy.rowCount()))

        def prepare(*args):
            calls.append((threading.get_ident(), args[1:]))
            return prepare_mapping(*args)

        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.prepare_mapping', side_effect=prepare):
            self.window.load_report('filtered', new, query='照片1', kind='文档')
            self.wait_for(lambda: self.window.worker is None)
        self.assertEqual(len(calls), 1)
        self.assertNotEqual(calls[0][0], threading.get_ident())
        self.assertEqual(calls[0][1], ('照片1', '文档', 3, Qt.SortOrder.DescendingOrder))
        self.assertEqual(visible_at_reset, [11])
        self.assertEqual(self.window.proxy.rowCount(), 11)
        self.assertEqual(self.window.current_item(), None)
        self.assertEqual(self.window.proxy.mapToSource(self.window.proxy.index(0, 0)).row(), 19)
        self.window.search.clear()
        self.assertEqual(self.window.proxy.rowCount(), 30)
        self.assertEqual(self.errors, [])

    def test_mapping_failure_or_cancellation_preserves_old_report_and_filters(self):
        self.window.search.setText('旧结果')
        done = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3):
            with patch('recovery_desktop.app.prepare_mapping', side_effect=MemoryError('mapping allocation')):
                self.window.load_report('new', report(10), query='照片', completed=done)
                self.wait_for(lambda: self.window.worker is None)
            self.assert_old()
            self.assertEqual(self.window.search.text(), '旧结果')
            self.assertEqual(self.errors, ['mapping allocation'])
            started = threading.Event()

            def prepare(*args):
                started.set()
                while True:
                    checkpoint()
                    time.sleep(.002)

            with patch('recovery_desktop.app.prepare_mapping', side_effect=prepare):
                self.window.load_report('new', report(10), query='照片', completed=done)
                self.wait_for(started.is_set)
                self.window.cancel_button.click()
                self.wait_for(lambda: self.window.worker is None)
            self.assert_old()
            self.assertEqual(self.window.search.text(), '旧结果')
            done.assert_not_called()

    def test_sort_and_filter_keep_current_file_and_checkbox_identity(self):
        new = report(30, 'file')
        self.window.load_report('identity', new)
        selected = self.window.proxy.mapFromSource(self.window.model.index(19, 1))
        self.window.table.setCurrentIndex(selected)
        self.window.preview_text.setPlainText('loaded preview')
        self.window.model.set_checked_rows([19, 0])
        identifier = new['candidates'][19]['id']
        for column in (3, 1, 5, 0):
            for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
                self.window.table.sortByColumn(column, order)
                self.app.processEvents()
                self.assertEqual(self.window.current_item()['id'], identifier)
                self.assertEqual(self.window.model.checked, {identifier, '0' * 24})
                self.assertEqual(self.window.model.checked_size, 19)
                self.assertEqual(self.window.preview_text.toPlainText(), 'loaded preview')
        self.window.search.setText('file1')
        self.assertEqual(self.window.current_item()['id'], identifier)
        self.assertEqual(self.window.preview_text.toPlainText(), 'loaded preview')
        self.window.search.setText('file0')
        self.assertEqual(self.window.proxy.rowCount(), 1)
        self.assertIsNone(self.window.current_item())
        self.assertEqual(self.window.preview_text.toPlainText(), '')
        self.assertEqual(self.window.preview_name.text(), '文件预览')
        self.window.search.setText('absent')
        self.assertIsNone(self.window.current_item())
        with patch.object(self.window, 'run_task') as task:
            self.window.request_preview()
            task.assert_not_called()
        self.window.search.clear()
        self.assertEqual(self.window.proxy.rowCount(), 30)
        self.assertEqual(self.window.model.checked, {identifier, '0' * 24})


if __name__ == '__main__':
    unittest.main()
