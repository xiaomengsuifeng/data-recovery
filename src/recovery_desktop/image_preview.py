"""Resize a bounded decoded preview without retaining encoded recovery data."""
from PySide6.QtCore import QEvent, QSize, QThread, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy


class ImagePreview(QLabel):
    """Keep one decoded image; rebuild display pixels from it after resizing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._image = QImage()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(140)
        self.setMaximumHeight(340)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def set_image(self, image):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Preview images must be displayed on the GUI thread")
        if not isinstance(image, QImage) or image.isNull():
            raise ValueError("Expected a decoded preview image")
        # QImage's implicit sharing owns the pixels without a second deep copy.
        # Subsequent changes to the caller's image detach from this snapshot.
        self._image = QImage(image)
        self.updateGeometry()
        self._rescale()

    def clear(self):
        self._image = QImage()
        super().clear()
        self.updateGeometry()

    def heightForWidth(self, width):
        if self._image.isNull():
            return 140
        return max(140, min(340, round(max(0, width) * self._image.height() / self._image.width())))

    def sizeHint(self):
        return QSize(240, self.heightForWidth(240))

    def minimumSizeHint(self):
        # The current pixmap must not impose its old width on a shrinking pane.
        return QSize(0, 140)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._rescale()
        return result

    def _rescale(self):
        if self._image.isNull():
            return
        area = self.contentsRect()
        if area.width() <= 0 or area.height() <= 0:
            super().clear()
            return
        ratio = self.devicePixelRatioF()
        target = QSize(max(1, int(area.width() * ratio)),
                       max(1, int(min(area.height(), 340) * ratio)))
        pixels = self._image.scaled(target, Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
        pixmap = QPixmap.fromImage(pixels)
        pixmap.setDevicePixelRatio(ratio)
        self.setPixmap(pixmap)
