import atexit
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from html import escape
from pathlib import Path
import time
import unittest

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QMimeData, QPoint, Qt
    from PySide6.QtGui import QColor, QImage, QTextDocument
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QToolTip, QWidget
    from recovery_desktop.app import RecoveryWindow, STYLE, preview_tooltip
    from recovery_desktop.image_preview import ImagePreview
    from recovery_desktop.worker import Worker
    QT = True
except ImportError:
    QT = False


def patterned_image(width=640, height=480):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor('#287fa9'))
    for x in range(width):
        for y in range(0, height, 7):
            image.setPixelColor(x, y, QColor(x % 256, y % 256, (x + y) % 256))
    return image


@unittest.skipUnless(QT, 'Install desktop dependencies')
class PreviewTooltipTests(unittest.TestCase):
    def test_empty_and_short_text_preserve_exact_escaped_content(self):
        for text in ('', '短名称.png', '<&>\"\'\n下一行', 'a\u200bb'):
            with self.subTest(text=text):
                self.assertEqual(preview_tooltip(text), '<qt>' + escape(text).replace('\n', '<br>') + '</qt>')

    def test_soft_wraps_preserve_combining_and_astral_graphemes(self):
        for cluster in ('e\u0301', '👩🏽\u200d💻', '👨\u200d👩\u200d👧\u200d👦', '🇨🇳', '✈\ufe0f'):
            with self.subTest(cluster=cluster):
                text = 'A' * 15 + cluster + 'tail'
                self.assertEqual(preview_tooltip(text),
                                 '<qt>' + 'A' * 15 + cluster + '&#8203;tail</qt>')

    def test_soft_wraps_do_not_split_entities_or_remove_original_characters(self):
        for text in ('<&>\"\'' * 20 + '&#8203;', '中文\u200b路径\n' * 20, 'A' * 4096):
            with self.subTest(length=len(text)):
                tooltip = preview_tooltip(text)
                self.assertIn('&#8203;', tooltip)
                self.assertEqual(tooltip.replace('&#8203;', ''),
                                 '<qt>' + escape(text).replace('\n', '<br>') + '</qt>')


@unittest.skipUnless(QT, 'Install desktop dependencies')
class ImagePreviewLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Production embeds the label in a panel. A top-level Windows window
        # imposes its own minimum title-bar width, unrelated to this widget.
        self.host = QWidget()
        self.host.resize(500, 450)
        self.widget = ImagePreview(self.host)
        self.widget.resize(320, 240)
        self.host.show()
        self.widget.show()
        self.app.processEvents()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_resize_rebuilds_from_original_without_cumulative_pixel_loss(self):
        source = patterned_image()
        self.widget.set_image(source)
        original = self.widget.pixmap().toImage()
        self.assertEqual((self.widget.pixmap().deviceIndependentSize().width(),
                          self.widget.pixmap().deviceIndependentSize().height()), (320, 240))
        self.widget.resize(73, 140)
        self.app.processEvents()
        small = self.widget.pixmap()
        self.assertLessEqual(small.deviceIndependentSize().width(), 73)
        self.assertLessEqual(small.deviceIndependentSize().height(), 140)
        self.widget.resize(320, 240)
        self.app.processEvents()
        self.assertEqual(self.widget.pixmap().toImage(), original)
        self.assertEqual(self.widget._image, source)

    def test_source_ownership_survives_caller_mutation_and_clear_releases_it(self):
        source = patterned_image(80, 40)
        self.widget.set_image(source)
        before = self.widget.pixmap().toImage()
        source.fill(QColor('red'))
        self.widget.resize(319, 240)
        self.widget.resize(320, 240)
        self.app.processEvents()
        self.assertEqual(self.widget.pixmap().toImage(), before)
        self.widget.clear()
        self.assertTrue(self.widget._image.isNull())
        self.assertTrue(self.widget.pixmap().isNull())
        self.widget.resize(200, 200)
        self.app.processEvents()
        self.assertTrue(self.widget.pixmap().isNull())

    def test_empty_invalid_and_minimum_width(self):
        for image in (None, b'encoded', QImage()):
            with self.subTest(image=type(image).__name__):
                with self.assertRaises(ValueError):
                    self.widget.set_image(image)
        self.assertTrue(self.widget.pixmap().isNull())
        self.widget.set_image(patterned_image(12, 80))
        self.widget.resize(1, 140)
        self.app.processEvents()
        self.assertLessEqual(self.widget.pixmap().deviceIndependentSize().width(), 1)
        self.assertLessEqual(self.widget.pixmap().deviceIndependentSize().height(), 140)
        self.widget.resize(0, 140)
        self.app.processEvents()
        self.assertTrue(self.widget.pixmap().isNull())
        self.widget.resize(100, 140)
        self.app.processEvents()
        self.assertFalse(self.widget.pixmap().isNull())

    def test_dpr_change_preserves_logical_bounds_and_uses_physical_pixels(self):
        class RatioPreview(ImagePreview):
            ratio = 1.0
            def devicePixelRatioF(self):
                return self.ratio
        widget = RatioPreview()
        try:
            widget.resize(240, 180)
            widget.set_image(patterned_image())
            for ratio in (1.0, 1.25, 1.5, 2.0):
                with self.subTest(ratio=ratio):
                    widget.ratio = ratio
                    QCoreApplication.sendEvent(widget, QEvent(QEvent.Type.DevicePixelRatioChange))
                    pixmap = widget.pixmap()
                    self.assertEqual(pixmap.devicePixelRatio(), ratio)
                    self.assertEqual((pixmap.width(), pixmap.height()), (round(240 * ratio), round(180 * ratio)))
                    self.assertEqual((pixmap.deviceIndependentSize().width(), pixmap.deviceIndependentSize().height()),
                                     (240, 180))
            self.assertEqual(widget._image.size(), patterned_image().size())
        finally:
            widget.deleteLater()

    def test_setting_image_from_worker_is_rejected_before_widget_mutation(self):
        errors = []
        image = patterned_image(30, 20)
        worker = Worker(lambda: self.widget.set_image(image))
        worker.failed.connect(errors.append)
        try:
            worker.start()
            deadline = time.monotonic() + 5
            while worker.isRunning():
                self.assertLess(time.monotonic(), deadline)
                self.app.processEvents()
                time.sleep(.001)
            self.app.processEvents()
            self.assertEqual(errors, ['Preview images must be displayed on the GUI thread'])
            self.assertTrue(self.widget._image.isNull())
            self.assertTrue(self.widget.pixmap().isNull())
        finally:
            worker.wait()
            worker.deleteLater()


@unittest.skipUnless(QT, 'Install desktop dependencies')
class DesktopPreviewLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() == 'offscreen':
            # Qt 6.8's offscreen clipboard must release Python QMimeData before
            # interpreter teardown. This isolated clipboard is not the OS one.
            atexit.register(cls.app.clipboard().clear)

    def setUp(self):
        self.window = RecoveryWindow()
        self.name = '中文照片-' + 'A' * 170 + '&<原件>.png'
        self.path = '/原始目录/多层目录/' + self.name
        self.window.load_report(Path('synthetic-layout'), dict(status='scanned', source={'path': 'synthetic.img'},
            candidates=[dict(id=f'{i:024x}', inode=f'{i}-128-1', kind='file', size=10,
                             original_path=path, observed_path=path)
                        for i, path in enumerate((self.path, '/second.png'))]))
        self.window.show()
        self.window.table.setCurrentIndex(self.window.proxy.mapFromSource(self.window.model.index(0, 1)))
        self.app.processEvents()
        self.clipboard = QMimeData()
        current = self.app.clipboard().mimeData()
        if current is not None:
            for format_name in current.formats():
                self.clipboard.setData(format_name, current.data(format_name))

    def tearDown(self):
        self.app.clipboard().setMimeData(self.clipboard)
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def show_image(self):
        self.window.display_preview(dict(kind='image', image=patterned_image(), note='待核对',
                                         candidate_id=self.window.current_item()['id']))
        self.app.processEvents()

    def test_complete_long_name_and_path_can_be_selected_copied_and_inspected(self):
        self.assertEqual(self.window.preview_name.text(), self.name)
        self.assertIn(self.path, self.window.preview_info.text())
        for detail in (self.window.preview_name, self.window.preview_info):
            with self.subTest(widget=detail.objectName()):
                self.assertEqual(detail.textFormat(), Qt.TextFormat.PlainText)
                self.assertEqual(detail.toolTip().replace('&#8203;', ''),
                                 '<qt>' + escape(detail.text()).replace('\n', '<br>') + '</qt>')
                detail.setFocus()
                QTest.keyClick(detail, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
                QTest.keyClick(detail, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
                self.assertEqual(self.app.clipboard().text(), detail.text())

    def test_long_metadata_tooltips_fit_small_screen_without_losing_text(self):
        previous_style = self.app.styleSheet()
        self.app.setStyleSheet(STYLE)
        try:
            for detail in (self.window.preview_name, self.window.preview_info):
                with self.subTest(widget=detail.objectName()):
                    QToolTip.showText(detail.mapToGlobal(QPoint(8, 8)), detail.toolTip(), detail)
                    deadline = time.monotonic() + 2
                    while True:
                        self.app.processEvents()
                        matches = [widget for widget in self.app.topLevelWidgets()
                                   if widget.isVisible() and widget.windowType() == Qt.WindowType.ToolTip
                                   and isinstance(widget, QLabel) and widget.text() == detail.toolTip()]
                        if len(matches) == 1:
                            break
                        self.assertLess(time.monotonic(), deadline, 'Matching tooltip did not appear')
                        QTest.qWait(20)
                    tooltip = matches[0]
                    available = tooltip.screen().availableGeometry()
                    bounds = tooltip.frameGeometry()
                    self.assertLessEqual(bounds.width(), min(720, available.width()))
                    self.assertLessEqual(bounds.height(), min(426, available.height()))
                    self.assertTrue(available.contains(bounds), (bounds, available))
                    document = QTextDocument()
                    document.setHtml(tooltip.text())
                    self.assertEqual(document.toPlainText().replace('\u200b', ''), detail.text())
        finally:
            QToolTip.hideText()
            self.app.setStyleSheet(previous_style)

    def test_splitter_resizes_image_and_roundtrip_preserves_pixels(self):
        self.show_image()
        splitter = self.window.table.parentWidget()
        original_sizes = splitter.sizes()
        original = self.window.preview_image.pixmap().toImage()
        original_width = self.window.preview_image.width()
        splitter.setSizes([300, 650])
        self.app.processEvents()
        self.assertGreater(self.window.preview_image.width(), original_width)
        self.assertLessEqual(self.window.preview_image.pixmap().deviceIndependentSize().width(),
                             self.window.preview_image.contentsRect().width())
        splitter.setSizes(original_sizes)
        self.app.processEvents()
        self.assertEqual(self.window.preview_image.pixmap().toImage(), original)

    def test_switch_clear_error_text_and_close_release_old_image(self):
        self.show_image()
        self.window.table.setCurrentIndex(self.window.proxy.mapFromSource(self.window.model.index(1, 1)))
        self.assertTrue(self.window.preview_image._image.isNull())
        self.assertTrue(self.window.preview_image.pixmap().isNull())
        self.assertTrue(self.window.preview_image.isHidden())
        self.assertNotIn(self.name, self.window.preview_name.toolTip())
        self.show_image()
        self.window.display_preview(dict(kind='image', image_error='损坏', note='待核对',
                                         candidate_id=self.window.current_item()['id']))
        self.assertTrue(self.window.preview_image._image.isNull())
        self.assertTrue(self.window.preview_image.pixmap().isNull())
        self.show_image()
        self.window.display_preview(dict(kind='text', text='文字预览', note='待核对',
                                         candidate_id=self.window.current_item()['id']))
        self.assertTrue(self.window.preview_image._image.isNull())
        self.assertTrue(self.window.preview_image.isHidden())
        self.assertFalse(self.window.preview_text.isHidden())
        self.show_image()
        self.window.close()
        self.assertTrue(self.window.preview_image._image.isNull())
        self.assertTrue(self.window.preview_image.pixmap().isNull())


if __name__ == '__main__':
    unittest.main()
