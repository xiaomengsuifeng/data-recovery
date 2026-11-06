"""Prepare bounded image previews on the caller's worker thread.

QImage owns its pixels and can cross the worker signal. QPixmap and widgets stay
in the GUI thread; encoded recovery bytes are not kept in the returned result.
"""
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImageReader

from recovery_core.control import checkpoint
from recovery_core.preview import MAX_PREVIEW_BYTES


INVALID_IMAGE = "图像尺寸超出预览上限，或图像头部已损坏。"
UNREADABLE_IMAGE = "图像未能解码。可以尝试保存后检查。"
TOO_LARGE = "此文件超过 32 MiB 预览上限。可直接选择并保存，恢复不受此预览限制。"


def decode_preview_image(result):
    """Return a new image result with ``image`` or ``image_error`` instead of data.

    Text results pass through unchanged. Cancellation is checked before and
    after decoding; a Qt image decoder itself cannot be interrupted mid-call.
    """
    checkpoint()
    if result.get("kind") != "image":
        return result
    prepared = {key: value for key, value in result.items() if key != "data"}
    data = result.get("data")
    if not isinstance(data, (bytes, bytearray)) or not data:
        prepared["image_error"] = INVALID_IMAGE
    elif len(data) > MAX_PREVIEW_BYTES:
        prepared["image_error"] = TOO_LARGE
    else:
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        try:
            reader = QImageReader(buffer)
            reader.setAllocationLimit(64)
            size = reader.size()
            if not size.isValid() or size.width() * size.height() > 40_000_000:
                prepared["image_error"] = INVALID_IMAGE
            else:
                reader.setAutoTransform(True)
                reader.setScaledSize(size.scaled(680, 480, Qt.AspectRatioMode.KeepAspectRatio))
                checkpoint()
                image = reader.read()
                if image.isNull():
                    prepared["image_error"] = UNREADABLE_IMAGE
                else:
                    prepared["image"] = image
        finally:
            buffer.close()
    checkpoint()
    return prepared
