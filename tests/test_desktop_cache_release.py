import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock, patch

from recovery_core.common import RecoveryError
from recovery_core.control import checkpoint

try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import LARGE_RESULT_COUNT, RecoveryWindow
    from recovery_desktop.model import CandidateModel
    from recovery_desktop.runtime_cache import release_type_cache
    QT = True
except ImportError:
    QT = False


def report(count, offset=0):
    return dict(status='scanned', source=dict(path='source.img'), candidates=[
        dict(id=f'{offset + index:024x}', inode=f'{offset + index + 65}-128-1',
             kind='file', size=index + 1, original_path=f'/目录/文件{index}.txt',
             observed_path=f'/observed/{offset + index}')
        for index in range(count)])


@unittest.skipUnless(QT, 'Install desktop dependencies')
class DesktopCacheReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = RecoveryWindow()
        self.errors = []
        self.window.show_error = self.errors.append
        self.old = report(3)
        self.window.load_report('previous', self.old)
        self.window.model.set_checked_rows([0])
        self.window.table.setCurrentIndex(self.window.proxy.index(0, 1))

    def tearDown(self):
        if self.window.worker:
            self.window.cancel_task()
            self.wait_for(lambda: self.window.worker is None)
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.001)
        self.app.processEvents()
        self.assertTrue(condition())

    def assert_old(self):
        self.assertIs(self.window.report, self.old)
        self.assertEqual(self.window.session, Path('previous'))
        self.assertEqual(self.window.model.items, self.old['candidates'])
        self.assertEqual(self.window.model.checked, {'0' * 24})

    def test_successful_large_replacement_releases_after_state_and_preview_reset(self):
        native_clear = release_type_cache
        for count in (0, 2, 4):
            with self.subTest(new_count=count):
                self.window.load_report('previous', self.old)
                self.window.model.set_checked_rows([0])
                self.window.table.setCurrentIndex(self.window.proxy.index(0, 1))
                self.window.preview_image.set_image(QImage(8, 8, QImage.Format.Format_RGB32))
                self.window.preview_note.setText('old preview')
                old_caches = (self.window.model.items, self.window.model._display_rows,
                              self.window.model._sort_rows, self.window.model.search_text)
                new = report(count, offset=100)
                cleared_threads = []

                def release():
                    cleared_threads.append(get_ident())
                    self.assertIs(self.window.report, new)
                    self.assertEqual(self.window.session, Path('next'))
                    self.assertEqual(self.window.model.items, new['candidates'])
                    for old, current in zip(old_caches, (self.window.model.items,
                            self.window.model._display_rows, self.window.model._sort_rows,
                            self.window.model.search_text)):
                        self.assertIsNot(old, current)
                    self.assertEqual(self.window.model.checked, set())
                    self.assertEqual(self.window.preview_note.text(), '')
                    self.assertTrue(self.window.preview_image.pixmap().isNull())
                    self.assertEqual(self.window.search.text(), '文件1')
                    self.assertEqual(self.window.kind.currentText(), '文档')
                    if callable(native_clear):
                        native_clear()

                with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                        patch('recovery_desktop.app.release_type_cache', new=release):
                    self.window.load_report('next', new, query='文件1', kind='文档')
                    self.wait_for(lambda: self.window.worker is None)
                self.assertEqual(cleared_threads, [get_ident()])
                self.assertEqual(self.window.proxy.rowCount(), int(count > 1))
                self.assertEqual(self.errors, [])

    def test_real_threshold_and_small_replacements(self):
        with patch('recovery_desktop.app.release_type_cache') as clear:
            self.window.load_report('large', report(LARGE_RESULT_COUNT, offset=100))
            self.wait_for(lambda: self.window.worker is None)
            clear.assert_not_called()
            self.window.load_report('empty', report(0))
            clear.assert_called_once_with()
            self.window.load_report('small', report(2))
            self.window.load_report('small-again', report(1))
            clear.assert_called_once_with()
        self.assertEqual(self.errors, [])

    def test_old_model_count_not_new_or_filtered_count_controls_release(self):
        self.window.search.setText('absent')
        self.assertEqual(self.window.proxy.rowCount(), 0)
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.release_type_cache') as clear:
            self.window.load_report('small', report(2, offset=100))
            clear.assert_called_once_with()
            self.window.load_report('large-again', report(4, offset=200))
            self.wait_for(lambda: self.window.worker is None)
            clear.assert_called_once_with()
        self.assertEqual(self.window.model.rowCount(), 4)
        self.assertEqual(self.errors, [])

    def test_absent_public_api_keeps_successful_replacement(self):
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.runtime_cache._type_cache_clearer', return_value=None):
            new = report(0)
            self.window.load_report('empty', new)
        self.assertIs(self.window.report, new)
        self.assertEqual(self.window.model.rowCount(), 0)
        self.assertEqual(self.errors, [])

    def test_validation_and_preparation_failures_do_not_release_or_replace(self):
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.release_type_cache') as clear:
            for count in (2, 4):
                new = dict(report(count, offset=100), status='scanning')
                if count < 3:
                    with self.assertRaises(RecoveryError):
                        self.window.load_report('invalid', new)
                else:
                    self.window.load_report('invalid', new)
                    self.wait_for(lambda: self.window.worker is None)
                self.assert_old()
            with patch.object(CandidateModel, 'prepare', side_effect=MemoryError('cache allocation')):
                self.window.load_report('failed', report(4, offset=200))
                self.wait_for(lambda: self.window.worker is None)
            clear.assert_not_called()
        self.assert_old()
        self.assertEqual(len(self.errors), 2)
        self.assertEqual(self.errors[-1], 'cache allocation')

    def test_cancel_during_preparation_preserves_old_data_without_release(self):
        entered, release = Event(), Event()
        original = CandidateModel.prepare

        def prepare(candidates):
            entered.set()
            while not release.wait(.001):
                checkpoint()
            return original(candidates)

        completed = Mock()
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.release_type_cache') as clear, \
                patch.object(CandidateModel, 'prepare', side_effect=prepare):
            try:
                self.window.load_report('cancelled', report(4, offset=100), completed=completed)
                self.wait_for(entered.is_set)
                self.window.cancel_task()
            finally:
                release.set()
            self.wait_for(lambda: self.window.worker is None)
            clear.assert_not_called()
        self.assert_old()
        completed.assert_not_called()
        self.assertEqual(self.errors, [])

    def test_queued_late_result_after_cancel_or_close_does_not_release(self):
        for close in (False, True):
            with self.subTest(close=close), patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                    patch('recovery_desktop.app.release_type_cache') as clear:
                self.window.load_report('late', report(4, offset=100))
                self.assertTrue(self.window.worker.wait(5000))
                if close:
                    self.window.close()
                else:
                    self.window.cancel_task()
                self.wait_for(lambda: self.window.worker is None)
                clear.assert_not_called()
                self.assert_old()
        self.assertEqual(self.errors, [])

    def test_filter_sort_preview_and_unrelated_worker_do_not_release(self):
        with patch('recovery_desktop.app.LARGE_RESULT_COUNT', 3), \
                patch('recovery_desktop.app.release_type_cache') as clear:
            self.window.search.setText('文件1')
            self.window.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
            self.window.table.setCurrentIndex(self.window.proxy.index(0, 1))
            identifier = self.window.current_item()['id']
            self.window.display_preview(dict(kind='text', candidate_id=identifier,
                                             note='unverified', text='preview'))
            finished = []
            self.window.run_task('other work', lambda: 'done', finished.append)
            self.wait_for(lambda: self.window.worker is None)
            clear.assert_not_called()
        self.assertEqual(finished, ['done'])
        self.assertEqual(self.window.preview_text.toPlainText(), 'preview')
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
