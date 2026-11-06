import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import patch

from recovery_core.preview import describe, MAX_TEXT
from test_document_preview import document, xml_text

try:
    from PySide6.QtCore import QThread, QTimer
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow
    from recovery_desktop.preview_image import decode_preview_image, INVALID_IMAGE
    from recovery_desktop.worker import Worker
    from test_preview_image import encoded_image
    QT = True
except ImportError:
    QT = False


@unittest.skipUnless(QT, 'Install desktop dependencies')
class DesktopPreviewWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = RecoveryWindow()
        self.errors = []
        self.window.show_error = self.errors.append
        self.window.backend = lambda: None
        self.window.load_report(Path('synthetic'), dict(status='scanned', source={'path': 'synthetic.img'},
            candidates=[dict(id=f'{i:024x}', inode=f'{i}-128-1', kind='file', size=10,
                             original_path=f'/photo{i}.png', observed_path=f'/photo{i}.png') for i in range(2)]))
        self.window.table.setCurrentIndex(self.window.proxy.index(0, 1))
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        if self.window.worker:
            self.window.cancel_task()
            self.pump(lambda: self.window.worker is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def pump(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            self.app.processEvents()
            time.sleep(.001)
        self.app.processEvents()

    def result(self):
        return dict(kind='image', data=encoded_image(300, 200), note='content unverified',
                    candidate_id=self.window.current_item()['id'])

    def test_request_decodes_in_worker_and_displays_on_gui_thread(self):
        original = self.result()
        decode_threads, display_threads = [], []
        display = self.window.display_preview
        def decode(value):
            decode_threads.append(QThread.currentThread())
            return decode_preview_image(value)
        def show(value):
            display_threads.append(QThread.currentThread())
            self.assertNotIn('data', value)
            display(value)
        with patch('recovery_desktop.app.preview', return_value=original), \
                patch('recovery_desktop.app.decode_preview_image', side_effect=decode), \
                patch.object(self.window, 'display_preview', side_effect=show):
            self.window.request_preview()
            self.pump(lambda: self.window.worker is None)
        self.assertEqual(len(decode_threads), 1)
        self.assertNotEqual(decode_threads[0], self.app.thread())
        self.assertEqual(display_threads, [self.app.thread()])
        self.assertFalse(self.window.preview_image.pixmap().isNull())
        self.assertEqual(self.errors, [])

    def test_document_excerpt_displays_exact_prefix_as_plain_text(self):
        content = '<script>plain text</script>\n' + '中文' * MAX_TEXT
        payload = document([('word/document.xml', xml_text([content]))])

        def load(session, identifier, backend):
            return dict(describe(payload, 'report.docx'), candidate_id=identifier)

        with patch('recovery_desktop.app.preview', side_effect=load):
            self.window.request_preview()
            self.pump(lambda: self.window.worker is None)
        self.assertEqual(self.window.preview_text.toPlainText(), content[:MAX_TEXT])
        self.assertEqual(self.window.task_label.text(), '预览完成')
        self.assertTrue(self.window.preview_image.isHidden())
        self.assertEqual(self.errors, [])

    def test_cancel_document_parse_stops_before_later_member_and_clears_worker(self):
        from xml.etree import ElementTree as ET
        payload = document([('xl/sharedStrings.xml', b'<root>first</root>'),
                            ('xl/worksheets/sheet1.xml', b'<root>later</root>')])
        entered, release = Event(), Event()
        parsed, cancelled, heartbeat = [], [], []
        original = ET.fromstring

        def parse(raw):
            result = original(raw)
            parsed.append(raw)
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Document parser gate timeout')
            return result

        def load(session, identifier, backend):
            return dict(describe(payload, 'report.xlsx'), candidate_id=identifier)

        with patch('recovery_desktop.app.preview', side_effect=load), \
                patch('recovery_core.preview.ElementTree.fromstring', side_effect=parse):
            try:
                self.window.request_preview()
                self.pump(entered.is_set)
                self.window.worker.cancelled.connect(lambda: cancelled.append(True))
                QTimer.singleShot(0, lambda: heartbeat.append(True))
                self.pump(lambda: bool(heartbeat))
                self.window.cancel_task()
            finally:
                release.set()
            self.pump(lambda: self.window.worker is None)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(cancelled, [True])
        self.assertEqual(self.window.preview_note.text(), '')
        self.assertEqual(self.window.preview_text.toPlainText(), '')
        self.assertEqual(self.errors, [])

    def test_cancel_during_decode_keeps_gui_responsive_and_discards_result(self):
        original = self.result()
        entered, release = Event(), Event()
        heartbeat = []
        def decode(value):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Decoder gate timeout')
            return decode_preview_image(value)
        with patch('recovery_desktop.app.preview', return_value=original), \
                patch('recovery_desktop.app.decode_preview_image', side_effect=decode):
            try:
                self.window.request_preview()
                self.pump(entered.is_set)
                QTimer.singleShot(0, lambda: heartbeat.append(True))
                self.pump(lambda: bool(heartbeat))
                self.window.cancel_task()
            finally:
                release.set()
            self.pump(lambda: self.window.worker is None)
        self.assertTrue(self.window.preview_image.isHidden())
        self.assertEqual(self.window.preview_note.text(), '')
        self.assertEqual(self.errors, [])

    def test_late_result_after_cancel_close_or_current_change_is_ignored(self):
        result = decode_preview_image(self.result())
        worker = Worker(lambda: None, self.window)
        self.window.worker = worker
        worker.cancel()
        self.window.display_preview(result)
        self.window.worker = None
        worker.deleteLater()
        self.assertEqual(self.window.preview_note.text(), '')
        self.window._closing = True
        self.window.display_preview(result)
        self.window._closing = False
        self.assertEqual(self.window.preview_note.text(), '')
        self.window.table.setCurrentIndex(self.window.proxy.index(1, 1))
        self.window.display_preview(result)
        self.assertEqual(self.window.preview_note.text(), '')

    def test_invalid_retry_replaces_visible_image_with_error(self):
        original = self.result()
        self.window.display_preview(decode_preview_image(original))
        self.assertFalse(self.window.preview_image.isHidden())
        self.window.display_preview(decode_preview_image(dict(original, data=b'invalid')))
        self.assertTrue(self.window.preview_image.isHidden())
        self.assertFalse(self.window.preview_text.isHidden())
        self.assertEqual(self.window.preview_text.toPlainText(), INVALID_IMAGE)

    def test_decode_failure_preserves_session_and_checked_files(self):
        original = self.result()
        self.window.select_visible()
        checked, report = set(self.window.model.checked), self.window.report
        with patch('recovery_desktop.app.preview', return_value=original), \
                patch('recovery_desktop.app.decode_preview_image', side_effect=MemoryError('allocation failure')):
            self.window.request_preview()
            self.pump(lambda: self.window.worker is None)
        self.assertEqual(self.errors, ['allocation failure'])
        self.assertIs(self.window.report, report)
        self.assertEqual(self.window.model.checked, checked)
        self.assertTrue(self.window.preview_image.isHidden())

    def test_invalid_image_request_finishes_with_error_status(self):
        original = dict(self.result(), data=b'invalid')
        with patch('recovery_desktop.app.preview', return_value=original):
            self.window.request_preview()
            self.pump(lambda: self.window.worker is None)
        self.assertEqual(self.window.preview_text.toPlainText(), INVALID_IMAGE)
        self.assertEqual(self.window.task_label.text(), '图像预览未完成，请查看提示。')
        self.assertTrue(self.window.preview_button.isEnabled())
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
