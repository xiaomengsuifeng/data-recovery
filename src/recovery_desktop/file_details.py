"""Scrollable plain-text metadata, independent of tooltip/screen limits."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QLabel,
                               QPlainTextEdit, QPushButton, QVBoxLayout)


class FileDetailsDialog(QDialog):
    def __init__(self, name, path, original_known, parent=None):
        super().__init__(parent)
        self.setWindowTitle('文件名称与路径')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('文件名称'))
        self.name_text = self._field(name)
        layout.addWidget(self.name_text, 1)
        layout.addWidget(QLabel('原路径' if original_known else '观察到的路径（原路径未知）'))
        self.path_text = self._field(path)
        layout.addWidget(self.path_text, 2)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.button(QDialogButtonBox.StandardButton.Close).setText('关闭')
        self.copy_name = QPushButton('复制名称')
        self.copy_path = QPushButton('复制路径')
        self.buttons.addButton(self.copy_name, QDialogButtonBox.ButtonRole.ActionRole)
        self.buttons.addButton(self.copy_path, QDialogButtonBox.ButtonRole.ActionRole)
        self.copy_name.clicked.connect(lambda: QApplication.clipboard().setText(name))
        self.copy_path.clicked.connect(lambda: QApplication.clipboard().setText(path))
        self.copy_name.setEnabled(bool(name))
        self.copy_path.setEnabled(bool(path))
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        available = self.screen().availableGeometry()
        self.resize(min(640, max(1, available.width() - 40)),
                    min(440, max(1, available.height() - 80)))

    @staticmethod
    def _field(value):
        field = QPlainTextEdit()
        field.setReadOnly(True)
        field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                      | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        field.setUndoRedoEnabled(False)
        # Do not insert wrapping characters; copying uses the original strings.
        field.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        field.setPlainText(value)
        field.setMinimumSize(0, 40)
        return field
