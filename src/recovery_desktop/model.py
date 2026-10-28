from pathlib import PureWindowsPath

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QSortFilterProxyModel, Signal
from PySide6.QtGui import QColor


def format_size(value):
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:,.0f} {unit}" if unit == "B" else f"{size:,.1f} {unit}"
        size /= 1024


def filename(item):
    return PureWindowsPath(item.get("original_path") or item["observed_path"]).name


def category(item):
    return _category_for_suffix(PureWindowsPath(filename(item)).suffix.lower())


def _category_for_suffix(suffix):
    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".gif", ".bmp", ".webp", ".heic", ".raw", ".cr2"}:
        return "图片"
    if suffix in {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".md", ".csv", ".odt"}:
        return "文档"
    if suffix in {".mp4", ".mov", ".mkv", ".avi", ".mp3", ".wav", ".flac", ".m4a"}:
        return "影音"
    return "其他"


def _casefold_shared(value):
    folded = value.casefold()
    return value if folded == value else folded


class CandidateModel(QAbstractTableModel):
    """Candidate rows are replaced through reset; derived values stay cached."""
    selection_changed = Signal()
    headers = ("", "文件名称", "类型", "大小", "原位置", "名称信息")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []
        self.checked = set()
        self.checked_size = 0
        self._display_rows = []
        self._sort_rows = []
        self.search_text = []

    def reset(self, candidates):
        items = [dict(c) for c in candidates if c["kind"] == "file"]
        display, directories = [], {}
        for item in items:
            values = self._display_values(item)
            directory = directories.setdefault(values[4], values[4])
            display.append((*values[:4], directory, values[5]))
        sorts = [tuple(item["size"] if column == 3 else _casefold_shared(value)
                       for column, value in enumerate(values)) for item, values in zip(items, display)]
        searches = [_casefold_shared(item.get("original_path") or item["observed_path"]) for item in items]
        self.beginResetModel()
        self.items = items
        self._display_rows, self._sort_rows, self.search_text = display, sorts, searches
        self.checked = set()
        self.checked_size = 0
        self.endResetModel()
        self.selection_changed.emit()

    @staticmethod
    def _display_values(item):
        path = item.get("original_path")
        parsed = PureWindowsPath(path or item["observed_path"])
        evidence = "原名待确认" if not path else ("回收站记录" if "recycle_metadata" in item.get("path_evidence", "") else "文件记录")
        if item.get("recovery_method") in ("fat12_metadata", "fat16_metadata", "fat32_metadata"):
            evidence = "名称待核对" if path else "原名待确认"
        if item.get("recovery_method") in ("png_carving", "jpeg_carving", "office_carving"):
            evidence = "深度扫描·生成名称"
            if item.get("carving", {}).get("reconstructed"):
                evidence = item["recovery_method"].removesuffix("_carving").upper() + " 碎片重组·待核对"
        display_name = parsed.name
        if item.get("recovery_method") == "ntfs_log":
            evidence = "旧日志·历史名称" if path else "旧日志·原目录未知"
            if item.get("content_status") == "fragment":
                evidence = "旧日志·不完整片段"
                display_name += "（片段）"
        return ("", display_name, _category_for_suffix(parsed.suffix.lower()), format_size(item["size"]),
                str(parsed.parent) if path else "原目录未知", evidence)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if (orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole
                and 0 <= section < len(self.headers)):
            return self.headers[section]
        return None

    def _valid_index(self, index):
        return (index.isValid() and index.model() is self and 0 <= index.row() < len(self.items)
                and 0 <= index.column() < len(self.headers))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not self._valid_index(index):
            return None
        item, column = self.items[index.row()], index.column()
        if role == Qt.ItemDataRole.UserRole:
            return self._sort_rows[index.row()][column]
        if column == 0 and role == Qt.ItemDataRole.CheckStateRole:
            return Qt.CheckState.Checked if item["id"] in self.checked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display_rows[index.row()][column]
        if role == Qt.ItemDataRole.ToolTipRole:
            if item.get("recovery_method") == "jpeg_carving":
                return "\n".join(item.get("warnings", []))
            if item.get("recovery_method") in ("ntfs_log", "fat12_metadata", "fat16_metadata", "fat32_metadata"):
                return (item.get("original_path") or item["observed_path"]) + "\n" + "\n".join(item.get("warnings", []))
            if item.get("recovery_method") == "png_carving":
                return "PNG 内容扫描：原名与目录未知，结构与 CRC 不证明原件一致。\n" + "\n".join(item.get("warnings", []))
            if item.get("recovery_method") == "office_carving":
                return "Office 内容扫描：显示名称由程序生成，原名与目录未知。\n连续 ZIP 结构与 CRC 已校验，不代表文档内容与删除前一致；保存后仍需核对。"
            return (item.get("original_path") or item["observed_path"]) + "\n文件内容需通过预览或保存后检查。"
        if role == Qt.ItemDataRole.ForegroundRole and column == 5:
            return QColor("#9b681a" if not item.get("original_path") or item.get("recovery_method") in ("fat12_metadata", "fat16_metadata", "fat32_metadata") else "#18786c")
        return None

    def flags(self, index):
        if not self._valid_index(index):
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        return base | Qt.ItemFlag.ItemIsUserCheckable if index.column() == 0 else base

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if self._valid_index(index) and index.column() == 0 and role == Qt.ItemDataRole.CheckStateRole:
            self.set_checked_rows((index.row(),), value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value))
            return True
        return False

    def set_checked_rows(self, rows, checked=True):
        """Apply a batch once, retaining selections hidden by the proxy filter."""
        first, last = len(self.items), -1
        for row in rows:
            item = self.items[row]
            identifier = item["id"]
            if (identifier in self.checked) == checked:
                continue
            if checked:
                self.checked.add(identifier)
                self.checked_size += item["size"]
            else:
                self.checked.remove(identifier)
                self.checked_size -= item["size"]
            first, last = min(first, row), max(last, row)
        if last >= 0:
            self.dataChanged.emit(self.index(first, 0), self.index(last, 0), [Qt.ItemDataRole.CheckStateRole])
            self.selection_changed.emit()

    def clear_checked(self):
        if self.checked:
            self.checked.clear()
            self.checked_size = 0
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, 0),
                                  [Qt.ItemDataRole.CheckStateRole])
            self.selection_changed.emit()


class CandidateFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.query = ""
        self.kind = "全部类型"
        self.setSortRole(Qt.ItemDataRole.UserRole)

    def lessThan(self, left, right):
        if (self.sortRole() != Qt.ItemDataRole.UserRole
                or self.sortCaseSensitivity() != Qt.CaseSensitivity.CaseSensitive
                or self.isSortLocaleAware()):
            return super().lessThan(left, right)
        rows = self.sourceModel()._sort_rows
        left_value, right_value = rows[left.row()][left.column()], rows[right.row()][right.column()]
        if left.column() == 3 or (left_value.isascii() and right_value.isascii()):
            return left_value < right_value
        # QString sorts UTF-16 code units, unlike Python's Unicode code points.
        return (left_value.encode("utf-16-be", errors="surrogatepass")
                < right_value.encode("utf-16-be", errors="surrogatepass"))

    def configure(self, query, kind):
        query = query.casefold().strip()
        if (self.query, self.kind) == (query, kind):
            return
        self.query, self.kind = query, kind
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        return ((not self.query or self.query in model.search_text[row])
                and (self.kind == "全部类型" or model._display_rows[row][2] == self.kind))
