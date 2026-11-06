import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest

try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel
    from recovery_desktop.app import RecoveryWindow
    from recovery_desktop.file_details import FileDetailsDialog
    QT = True
except ImportError:
    QT = False


@unittest.skipUnless(QT, 'Install desktop dependencies')
class FileDetailsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = RecoveryWindow()
        self.clipboard = self.app.clipboard().text()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.app.clipboard().setText(self.clipboard)

    def select(self, path, original=True):
        self.window.load_report('test', dict(status='scanned', source=dict(path='source.img'),
            candidates=[dict(id='a' * 24, inode='65-128-1', kind='file', size=7,
                original_path=path if original else None, observed_path=path)]))
        self.window.table.setCurrentIndex(self.window.proxy.index(0, 1))

    def test_long_unicode_path_scrolls_and_copies_original_text(self):
        name = '<&>👩🏽\u200d💻e\u0301' + 'a' * 4096 + '.txt'
        path = '/目录/' * 600 + name
        self.select(path)
        self.window.show_file_details()
        dialog = self.window.details_dialog
        self.app.processEvents()
        self.assertTrue(dialog.name_text.isReadOnly())
        self.assertEqual(dialog.name_text.toPlainText(), name)
        self.assertEqual(dialog.path_text.toPlainText(), path)
        self.assertGreater(dialog.path_text.horizontalScrollBar().maximum(), 0)
        dialog.path_text.setFocus()
        QTest.keyClick(dialog.path_text, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(dialog.path_text.textCursor().atEnd())
        self.assertGreater(dialog.path_text.horizontalScrollBar().value(), 0)
        for button, expected in ((dialog.copy_name, name), (dialog.copy_path, path)):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            self.assertEqual(self.app.clipboard().text(), expected)
        self.assertLessEqual(dialog.height(), dialog.screen().availableGeometry().height())
        self.window.show_file_details()
        self.assertIs(self.window.details_dialog, dialog)

    def test_unknown_path_is_not_presented_as_original(self):
        self.select('/observed/unknown.txt', original=False)
        self.window.show_file_details()
        dialog = self.window.details_dialog
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        self.assertIn('观察到的路径（原路径未知）', labels)
        self.assertNotIn('原路径', labels)
        self.assertEqual(dialog.path_text.toPlainText(), '/observed/unknown.txt')

    def test_empty_selection_and_selection_change_release_details(self):
        self.assertFalse(self.window.file_details_button.isEnabled())
        self.assertTrue(self.window.details_button.isEnabled())
        self.window.show_file_details()
        self.assertIsNone(self.window.details_dialog)
        self.select('/before.txt')
        self.window.show_file_details()
        self.select('/after.txt')
        self.assertIsNone(self.window.details_dialog)
        self.window.show_file_details()
        self.assertEqual(self.window.details_dialog.name_text.toPlainText(), 'after.txt')
        self.window.close()
        self.assertIsNone(self.window.details_dialog)

    def test_escape_closes_and_empty_fields_disable_copy(self):
        dialog = FileDetailsDialog('', '', False, self.window)
        dialog.open()
        self.app.processEvents()
        self.assertFalse(dialog.copy_name.isEnabled())
        self.assertFalse(dialog.copy_path.isEnabled())
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertFalse(dialog.isVisible())

    def test_copy_buttons_preserve_line_endings(self):
        dialog = FileDetailsDialog('a\r\nb', 'c\r\nd', True, self.window)
        dialog.copy_name.click()
        self.assertEqual(self.app.clipboard().text(), 'a\r\nb')
        dialog.copy_path.click()
        self.assertEqual(self.app.clipboard().text(), 'c\r\nd')
        dialog.close()
