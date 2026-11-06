"""Flat desktop result mapping without per-comparison Qt callbacks.

The general CandidateFilter remains available for configurable Qt sort modes.
This proxy uses the desktop's cached UserRole values and case-sensitive UTF-16
ordering only. Candidate rows and checked IDs remain owned by CandidateModel.
"""
from array import array
from dataclasses import dataclass, field
import weakref

from PySide6.QtCore import QAbstractProxyModel, QModelIndex, QThread, Qt, Slot

from recovery_core.control import checkpoint, progress
from .model import CandidateModel, PreparedCandidates


@dataclass(frozen=True)
class PreparedMapping:
    rows: memoryview
    inverse: memoryview
    query: str
    kind: str
    column: int
    order: int
    _candidates: PreparedCandidates = field(repr=False, compare=False)


def _compact_rows(values):
    packed = values if isinstance(values, array) and values.typecode == 'i' else array('i', values)
    if packed.itemsize != 4:
        raise RuntimeError("Result mappings require 32-bit native integers")
    return memoryview(packed.tobytes()).cast('i')


def _valid_row_buffer(value):
    # A read-only view of a mutable bytearray still permits external mutation.
    # Require immutable backing bytes, not merely the view's readonly flag.
    return (isinstance(value, memoryview) and isinstance(value.obj, bytes)
            and value.readonly and value.ndim == 1 and value.c_contiguous
            and value.format == 'i' and value.itemsize == 4)


def _order_value(order):
    value = order.value if isinstance(order, Qt.SortOrder) else order
    if type(value) is not int or value not in (0, 1):
        raise ValueError("Unsupported result sort order")
    return value


def _validate_candidates(prepared):
    if not isinstance(prepared, PreparedCandidates):
        raise TypeError("Expected prepared candidate caches")
    rows = (prepared.items, prepared.display_rows, prepared.sort_rows, prepared.search_text)
    if any(not isinstance(values, list) for values in rows):
        raise TypeError("Candidate caches must be lists")
    if any(len(values) != len(prepared.items) for values in rows[1:]):
        raise ValueError("Candidate cache lengths do not match")


def _merge_filtered_rows(previous, added, keys, descending):
    """Preserve Qt's stable insertion batches when a filter exposes new rows."""
    merged, low, start = [], 0, 0
    while start < len(added):
        checkpoint()
        first = keys[added[start]]
        high = len(previous) - 1
        position = low
        while position <= high:
            middle = (position + high) // 2
            before = first > keys[previous[middle]] if descending else first < keys[previous[middle]]
            if before:
                high = middle - 1
            else:
                position = middle + 1
        merged.extend(previous[low:position])
        low = position
        end = start + 1
        if low == len(previous):
            end = len(added)
        else:
            boundary = keys[previous[low]]
            while end < len(added):
                if end % 256 == 0:
                    checkpoint()
                after = boundary > keys[added[end]] if descending else boundary < keys[added[end]]
                if after:
                    break
                end += 1
        merged.extend(added[start:end])
        start = end
    merged.extend(previous[low:])
    return merged


def prepare_mapping(prepared, query, kind, column, order, previous_rows=None, *, filtering=False,
                    previous_filter=None):
    """Prepare only Python data; stable ties retain previously visible order.

    Sorting keeps existing tie order. Filtering inserts newly exposed rows in
    the same stable batches as Qt 6's QSortFilterProxyModel.
    previous_filter describes previous_rows on this same candidate snapshot;
    a narrower condition can only retain rows from that ordered snapshot.
    No source model, QModelIndex or other QObject is accessed here.
    """
    _validate_candidates(prepared)
    if not isinstance(query, str) or not isinstance(kind, str):
        raise TypeError("Result filters must be strings")
    if type(column) is not int or not -1 <= column < 6:
        raise ValueError("Invalid result sort column")
    order = _order_value(order)
    query = query.casefold().strip()
    count = len(prepared.items)
    if previous_filter is not None:
        if (not filtering or previous_rows is None or not isinstance(previous_filter, tuple)
                or len(previous_filter) != 2 or not all(isinstance(value, str) for value in previous_filter)
                or previous_filter[0] != previous_filter[0].casefold().strip()):
            raise ValueError("Invalid previous result filter")
    progress("sort_results", 0, 0, "正在筛选候选文件…")
    if (previous_filter is not None and previous_filter[0] in query
            and (previous_filter[1] == "全部类型" or previous_filter[1] == kind)):
        # Retain existing order, including ties, without visiting hidden rows or
        # allocating sort keys. Source resets and data changes use the full path.
        rows, inverse, seen = [], array('i', [-1]) * count, bytearray(count)
        checkpoint()
        for position, row in enumerate(previous_rows):
            if position % 256 == 0:
                checkpoint()
            if type(row) is not int or not 0 <= row < count or seen[row]:
                raise ValueError("Invalid previous result mapping")
            seen[row] = 1
            if ((not query or query in prepared.search_text[row])
                    and (kind == "全部类型" or prepared.display_rows[row][2] == kind)):
                inverse[row] = len(rows)
                rows.append(row)
        checkpoint()
        mapping = PreparedMapping(_compact_rows(rows), _compact_rows(inverse), query, kind, column, order, prepared)
        checkpoint()
        progress("sort_results", count, count, "候选文件排列完成")
        return mapping
    accepted, seen = bytearray(count), bytearray(count)
    for row in range(count):
        if row % 256 == 0:
            checkpoint()
        accepted[row] = ((not query or query in prepared.search_text[row])
                         and (kind == "全部类型" or prepared.display_rows[row][2] == kind))
    rows = []
    if previous_rows is not None:
        for position, row in enumerate(previous_rows):
            if position % 256 == 0:
                checkpoint()
            if type(row) is not int or not 0 <= row < count or seen[row]:
                raise ValueError("Invalid previous result mapping")
            seen[row] = 1
            if accepted[row]:
                rows.append(row)
    retained = len(rows)
    for row in range(count):
        if row % 256 == 0:
            checkpoint()
        if accepted[row] and not seen[row]:
            rows.append(row)
    progress("sort_results", 0, 0, "正在排列候选文件…")
    if filtering and retained == len(rows):
        # A narrower filter keeps the already ordered visible rows verbatim.
        checkpoint()
    elif column == -1:
        checkpoint()
        if filtering and previous_rows is not None:
            added = sorted(rows[retained:], reverse=bool(order))
            rows = _merge_filtered_rows(rows[:retained], added, range(count), False)
        else:
            rows.sort(reverse=bool(order))
    else:
        keys = [None] * count
        for position, row in enumerate(rows):
            if position % 256 == 0:
                checkpoint()
            value = prepared.sort_rows[row][column]
            keys[row] = value if column == 3 else value.encode("utf-16-be", errors="surrogatepass")
        checkpoint()
        if filtering and previous_rows is not None:
            added = sorted(rows[retained:], key=keys.__getitem__, reverse=bool(order))
            rows = _merge_filtered_rows(rows[:retained], added, keys, bool(order))
        else:
            rows.sort(key=keys.__getitem__, reverse=bool(order))
    checkpoint()
    inverse = array('i', [-1]) * count
    for position, row in enumerate(rows):
        if position % 256 == 0:
            checkpoint()
        inverse[row] = position
    mapping = PreparedMapping(_compact_rows(rows), _compact_rows(inverse), query, kind, column, order, prepared)
    checkpoint()
    progress("sort_results", count, count, "候选文件排列完成")
    return mapping


class ResultProxy(QAbstractProxyModel):
    """A flat, fixed-sort-mode proxy for CandidateModel snapshots."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.query, self.kind = "", "全部类型"
        self._column, self._order = -1, 0
        self._rows = self._inverse = _compact_rows(())
        self._source = None
        self._installing = self._resetting = False
        self._pending_mapping = None

    @property
    def _source(self):
        return self._source_ref() if self._source_ref is not None else None

    @_source.setter
    def _source(self, source):
        # A proxy does not own its source. A strong Python reference can release
        # the source during proxy wrapper destruction and invoke its dead slots.
        self._source_ref = weakref.ref(source) if source is not None else None

    def _check_thread(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("Result mappings must be applied on the proxy's Qt thread")

    def _snapshot(self):
        source = self._source
        if source is None:
            return PreparedCandidates([], [], [], [])
        return PreparedCandidates(source.items, source._display_rows, source._sort_rows, source.search_text)

    def _connections(self):
        return (("modelAboutToBeReset", self._source_about_reset),
                ("modelReset", self._source_reset),
                ("dataChanged", self._source_data_changed),
                ("headerDataChanged", self._source_header_changed),
                ("destroyed", self._source_destroyed))

    def setSourceModel(self, source):
        self._check_thread()
        if source is not None and not isinstance(source, CandidateModel):
            raise TypeError("ResultProxy requires a CandidateModel")
        if source is self._source:
            return
        if source is not None and source.thread() != self.thread():
            raise RuntimeError("Result source must belong to the proxy's Qt thread")
        prepared = (PreparedCandidates(source.items, source._display_rows, source._sort_rows, source.search_text)
                    if source is not None else PreparedCandidates([], [], [], []))
        mapping = prepare_mapping(prepared, self.query, self.kind, self._column, self._order)
        self.beginResetModel()
        if self._source is not None:
            for name, slot in self._connections():
                getattr(self._source, name).disconnect(slot)
        super().setSourceModel(source)
        self._source = source
        if source is not None:
            for name, slot in self._connections():
                getattr(source, name).connect(slot)
        self._install(mapping)
        self.endResetModel()

    def _install(self, mapping):
        # Independent views keep an external PreparedMapping.release() from
        # invalidating installed rows; backing bytes remain shared and immutable.
        self._rows, self._inverse = memoryview(mapping.rows), memoryview(mapping.inverse)
        self.query, self.kind = mapping.query, mapping.kind
        self._column, self._order = mapping.column, mapping.order

    def apply_prepared(self, prepared_candidates, mapping):
        """Validate before one GUI-thread source/proxy snapshot installation."""
        self._check_thread()
        if self._source is None or self._source.thread() != self.thread():
            raise RuntimeError("ResultProxy requires a source on its Qt thread")
        _validate_candidates(prepared_candidates)
        if not isinstance(mapping, PreparedMapping):
            raise TypeError("Expected prepared result mapping")
        bound = mapping._candidates
        _validate_candidates(bound)
        if any(left is not right for left, right in zip(
                (prepared_candidates.items, prepared_candidates.display_rows,
                 prepared_candidates.sort_rows, prepared_candidates.search_text),
                (bound.items, bound.display_rows, bound.sort_rows, bound.search_text))):
            raise ValueError("Result mapping belongs to different candidate caches")
        if (not _valid_row_buffer(mapping.rows) or not _valid_row_buffer(mapping.inverse)
                or type(mapping.column) is not int or not -1 <= mapping.column < 6
                or not isinstance(mapping.query, str) or not isinstance(mapping.kind, str)
                or mapping.query != mapping.query.casefold().strip()):
            raise ValueError("Invalid prepared result mapping")
        _order_value(mapping.order)
        inverse = array('i', [-1]) * len(prepared_candidates.items)
        for position, row in enumerate(mapping.rows):
            if type(row) is not int or not 0 <= row < len(inverse) or inverse[row] != -1:
                raise ValueError("Invalid prepared result row")
            inverse[row] = position
        if inverse != mapping.inverse:
            raise ValueError("Result inverse mapping does not match")
        self.beginResetModel()
        self._installing = True
        self._pending_mapping = mapping
        try:
            self._source.apply_prepared(prepared_candidates)
            self._install(mapping)
        finally:
            self._installing = False
            self._pending_mapping = None
            self.endResetModel()

    def _source_about_reset(self):
        if not self._installing:
            self.beginResetModel()
            self._resetting = True
            self._rows = self._inverse = _compact_rows(())

    def _source_reset(self):
        if self._installing:
            # CandidateModel emits selection_changed after modelReset. Its
            # observers must already see the new row count and filter snapshot.
            self._install(self._pending_mapping)
            return
        try:
            self._install(prepare_mapping(self._snapshot(), self.query, self.kind, self._column, self._order))
        finally:
            self._resetting = False
            self.endResetModel()

    @Slot()
    def _source_destroyed(self):
        self.beginResetModel()
        self._source = None
        self._rows = self._inverse = _compact_rows(())
        self.endResetModel()

    def _source_header_changed(self, orientation, first, last):
        self.headerDataChanged.emit(orientation, first, last)

    def _source_data_changed(self, first, last, roles):
        if self._installing or self._resetting:
            return
        if not roles or any(role != Qt.ItemDataRole.CheckStateRole for role in roles):
            self._replace(prepare_mapping(self._snapshot(), self.query, self.kind,
                                          self._column, self._order, self._rows))
        visible = [self._inverse[row] for row in range(first.row(), last.row() + 1)
                   if 0 <= row < len(self._inverse) and self._inverse[row] >= 0]
        if visible:
            self.dataChanged.emit(self.index(min(visible), first.column()),
                                  self.index(max(visible), last.column()), roles)

    def _replace(self, mapping):
        if mapping.rows == self._rows:
            self._install(mapping)
            return
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        sources = [(self._rows[index.row()], index.column()) for index in old]
        self._install(mapping)
        updated = [self.index(self._inverse[row], column) if self._inverse[row] >= 0 else QModelIndex()
                   for row, column in sources]
        self.changePersistentIndexList(old, updated)
        self.layoutChanged.emit()

    def configure(self, query, kind):
        self._check_thread()
        if not isinstance(query, str) or not isinstance(kind, str):
            raise TypeError("Result filters must be strings")
        query = query.casefold().strip()
        if (query, kind) != (self.query, self.kind):
            self._replace(prepare_mapping(self._snapshot(), query, kind,
                                          self._column, self._order, self._rows, filtering=True,
                                          previous_filter=(self.query, self.kind)))

    def visible_source_rows(self):
        """Return an immutable source-row snapshot for GUI-thread bulk actions."""
        self._check_thread()
        return tuple(self._rows)

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        self._check_thread()
        order = _order_value(order)
        if type(column) is not int or not -1 <= column < 6:
            raise ValueError("Invalid result sort column")
        if (column, order) != (self._column, self._order):
            self._replace(prepare_mapping(self._snapshot(), self.query, self.kind,
                                          column, order, self._rows))

    def sortColumn(self):
        return self._column

    def sortOrder(self):
        return Qt.SortOrder(self._order)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self._source is None else len(self._source.headers)

    def hasChildren(self, parent=QModelIndex()):
        return not parent.isValid() and bool(self._rows) and self.columnCount() > 0

    def index(self, row, column, parent=QModelIndex()):
        if not parent.isValid() and 0 <= row < len(self._rows) and 0 <= column < self.columnCount():
            return self.createIndex(row, column)
        return QModelIndex()

    def parent(self, index):
        return QModelIndex()

    def mapToSource(self, index):
        if (self._source is not None and index.isValid() and index.model() is self
                and 0 <= index.row() < len(self._rows) and 0 <= index.column() < self.columnCount()):
            return self._source.index(self._rows[index.row()], index.column())
        return QModelIndex()

    def mapFromSource(self, index):
        if (self._source is not None and index.isValid() and index.model() is self._source
                and 0 <= index.row() < len(self._inverse) and 0 <= index.column() < self.columnCount()):
            return self.index(self._inverse[index.row()], index.column())
        return QModelIndex()
