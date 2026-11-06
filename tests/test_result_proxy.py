import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from concurrent.futures import ThreadPoolExecutor
from array import array
from dataclasses import replace
import random
import subprocess
import sys
import unittest
from unittest.mock import patch

from recovery_core.control import OperationCancelled, TaskControl, task_scope

try:
    from PySide6.QtCore import (QCoreApplication, QEvent, QModelIndex, QObject,
                               QPersistentModelIndex, QSortFilterProxyModel, Qt,
                               qInstallMessageHandler)
    from PySide6.QtTest import QAbstractItemModelTester
    from PySide6.QtWidgets import QApplication, QTableView
    from recovery_desktop.model import CandidateFilter, CandidateModel
    from recovery_desktop.result_proxy import ResultProxy, prepare_mapping
    QT = True
except ImportError:
    QT = False


def candidate(identifier, name, size=0, **fields):
    return dict(kind='file', id=str(identifier), original_path=name,
                observed_path='/observed.bin', size=size, **fields)


def packed_rows(values):
    return memoryview(array('i', values).tobytes()).cast('i')


@unittest.skipUnless(QT, 'Install desktop dependencies')
class ResultProxyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = CandidateModel()
        self.model.reset([candidate('b', '/目录/b.txt', 7), candidate('a', '/目录/a.jpg', 7),
                          candidate('c', '/其它/c.txt', (1 << 53) + 1)])
        self.proxy = ResultProxy()
        self.proxy.setSourceModel(self.model)

    def rows(self, proxy=None):
        proxy = proxy or self.proxy
        return [proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount())]

    def test_empty_flat_bounds_headers_and_data_forwarding(self):
        empty = ResultProxy()
        self.assertEqual((empty.rowCount(), empty.columnCount()), (0, 0))
        self.assertFalse(empty.hasChildren())
        self.assertFalse(empty.index(0, 0).isValid())
        for row, column in [(-1, 0), (3, 0), (0, -1), (0, 6)]:
            self.assertFalse(self.proxy.index(row, column).isValid())
        root = QModelIndex()
        parent = self.proxy.index(0, 0)
        self.assertEqual((self.proxy.rowCount(parent), self.proxy.columnCount(parent)), (0, 0))
        self.assertFalse(self.proxy.index(0, 0, parent).isValid())
        self.assertFalse(self.proxy.parent(parent).isValid())
        self.assertFalse(self.proxy.hasChildren(parent))
        self.assertFalse(self.proxy.mapToSource(root).isValid())
        self.assertFalse(self.proxy.mapFromSource(root).isValid())
        self.assertFalse(self.proxy.mapToSource(self.model.index(0, 0)).isValid())
        self.assertFalse(self.proxy.mapFromSource(parent).isValid())
        for row in range(3):
            for column in range(6):
                index = self.proxy.index(row, column)
                source = self.proxy.mapToSource(index)
                self.assertEqual(self.proxy.mapFromSource(source), index)
                self.assertEqual(self.proxy.flags(index), self.model.flags(source))
                for role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.UserRole,
                             Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.CheckStateRole):
                    self.assertEqual(self.proxy.data(index, role), self.model.data(source, role))
        self.proxy.configure('absent', '全部类型')
        self.assertFalse(self.proxy.hasChildren())
        self.assertEqual(self.proxy.columnCount(), 6)
        for column, title in enumerate(self.model.headers):
            self.assertEqual(self.proxy.headerData(column, Qt.Orientation.Horizontal), title)

    def test_continuous_sort_filter_matches_existing_and_native_proxies(self):
        names = ['b.txt', 'A.JPG', 'a.jpg', 'Straße.txt', 'STRASSE.TXT', '中文.xlsx',
                 '\U00010000.docx', '\ue000.docx', '😀.png', 'z.MP4', '未知.bin', '\ud800.txt', '\udfff.txt']
        sizes = [0, 7, 7, (1 << 53) - 1, 1 << 53, (1 << 53) + 1, 1 << 62]
        items = [candidate(i, '/目录/' + names[i % len(names)], sizes[i % len(sizes)])
                 for i in range(37)]
        self.model.reset(items)
        old = CandidateFilter()
        old.setSourceModel(self.model)
        for column in (1, 3, 0, 5, 2, 4, -1, 3, 1):
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                with self.subTest(column=column, order=order):
                    for proxy in (self.proxy, old):
                        proxy.sort(column, order)
                    self.assertEqual(self.rows(), self.rows(old))
        randomizer = random.Random(7331)
        for step in range(80):
            if step % 3:
                column, order = randomizer.randrange(-1, 6), randomizer.randrange(2)
                self.proxy.sort(column, Qt.SortOrder(order))
                old.sort(column, Qt.SortOrder(order))
            else:
                query = randomizer.choice(('', '目录', 'strasse', 'a.', 'absent', '中文'))
                kind = randomizer.choice(('全部类型', '图片', '文档', '影音', '其他'))
                self.proxy.configure(query, kind)
                old.configure(query, kind)
            with self.subTest(step=step):
                self.assertEqual(self.rows(), self.rows(old))
        self.assertEqual([item['id'] for item in self.model.items], [str(i) for i in range(37)])
        # Qt's native QVariant comparison mixes int/longlong for large values;
        # exact large sizes above use the existing CandidateFilter as oracle.
        small = CandidateModel()
        small.reset([dict(item, size=i % 5) for i, item in enumerate(items)])
        actual, native = ResultProxy(), QSortFilterProxyModel()
        actual.setSourceModel(small)
        native.setSortRole(Qt.ItemDataRole.UserRole)
        native.setSourceModel(small)
        for column in (1, 3, 0, 5, 2, 4, -1, 1):
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                with self.subTest(native_column=column, order=order):
                    actual.sort(column, order)
                    native.sort(column, order)
                    self.assertEqual(self.rows(actual), self.rows(native))

    def test_stable_ties_preserve_visible_order_and_merge_new_rows(self):
        self.model.reset([candidate(i, '/' + name + '.txt', 7)
                          for i, name in enumerate(('b', 'a', 'c', 'd'))])
        self.proxy.sort(1, Qt.SortOrder.DescendingOrder)
        self.proxy.sort(3)
        self.assertEqual(self.rows(), [3, 2, 0, 1])
        self.proxy.configure('a.txt', '全部类型')
        self.proxy.configure('', '全部类型')
        self.assertEqual(self.rows(), [1, 0, 2, 3])
        self.proxy.sort(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual(self.rows(), [1, 0, 2, 3])
        self.proxy.sort(-1, Qt.SortOrder.DescendingOrder)
        self.assertEqual(self.rows(), [3, 2, 1, 0])
        self.model.reset([candidate('old7', '/keep/a.txt', 7), candidate('new0', '/new/b.txt', 0),
                          candidate('new7', '/new/c.txt', 7), candidate('old8', '/keep/d.txt', 8),
                          candidate('new8', '/new/e.txt', 8)])
        self.proxy.sort(3)
        self.proxy.configure('keep', '全部类型')
        self.assertEqual(self.rows(), [0, 3])
        self.proxy.configure('', '全部类型')
        # Qt inserts the first batch (new0,new7) before old7, then new8 after old8.
        self.assertEqual(self.rows(), [1, 2, 0, 3, 4])
        self.model.reset([candidate(i, '/keep/' + str(i) if i in (1, 3) else '/new/' + str(i))
                          for i in range(4)])
        old = CandidateFilter()
        old.setSourceModel(self.model)
        for proxy in (self.proxy, old):
            proxy.sort(-1, Qt.SortOrder.DescendingOrder)
            proxy.configure('keep', '全部类型')
        self.assertEqual(self.rows(old), [3, 1])
        self.assertEqual(self.rows(), [3, 1])
        # Qt's no-column filter insertion uses source row ascending comparison,
        # even while the existing row map has descending order.
        for proxy in (self.proxy, old):
            proxy.configure('', '全部类型')
        self.assertEqual(self.rows(), self.rows(old))

    def test_persistent_indexes_and_view_current_follow_identity_through_filters(self):
        messages = []
        previous = qInstallMessageHandler(lambda kind, context, message: messages.append(message))
        try:
            tester = QAbstractItemModelTester(self.proxy, QAbstractItemModelTester.FailureReportingMode.Warning)
            view = QTableView()
            view.setModel(self.proxy)
            view.setCurrentIndex(self.proxy.index(1, 1))
            kept = QPersistentModelIndex(self.proxy.index(1, 1))
            hidden = QPersistentModelIndex(self.proxy.index(0, 1))
            self.proxy.sort(1)
            self.assertEqual((kept.row(), kept.data()), (0, 'a.jpg'))
            self.assertEqual(view.currentIndex().data(), 'a.jpg')
            self.proxy.configure('', '图片')
            self.assertEqual(self.proxy.rowCount(), 1)
            self.assertEqual(kept.data(), 'a.jpg')
            self.assertEqual(view.currentIndex().data(), 'a.jpg')
            self.assertFalse(hidden.isValid())
            self.proxy.configure('absent', '图片')
            self.assertEqual(self.proxy.rowCount(), 0)
            self.assertFalse(kept.isValid())
            self.assertFalse(view.currentIndex().isValid())
            self.proxy.configure('', '全部类型')
            self.assertEqual(self.proxy.rowCount(), 3)
            self.assertFalse(kept.isValid())
            self.assertFalse(view.currentIndex().isValid())
            self.model.reset([candidate('new', '/new.txt')])
            self.assertEqual(self.proxy.rowCount(), 1)
            self.assertFalse(any('FAIL!' in message for message in messages), messages)
            view.setModel(None)
            del tester, view
        finally:
            qInstallMessageHandler(previous)

    def test_checkboxes_forward_once_without_sorting_and_keep_hidden_ids(self):
        self.proxy.sort(1)
        changed, selected, layouts = [], [], []
        self.proxy.dataChanged.connect(lambda first, last, roles: changed.append((first.row(), last.row(), roles)))
        self.model.selection_changed.connect(lambda: selected.append(True))
        self.proxy.layoutChanged.connect(lambda: layouts.append(True))
        with patch('recovery_desktop.result_proxy.prepare_mapping', side_effect=AssertionError('checkbox sorted')):
            self.assertTrue(self.proxy.setData(self.proxy.index(0, 0), Qt.CheckState.Checked,
                                               Qt.ItemDataRole.CheckStateRole))
        self.assertEqual((self.model.checked, self.model.checked_size), ({'a'}, 7))
        self.assertEqual(changed, [(0, 0, [Qt.ItemDataRole.CheckStateRole])])
        self.assertEqual((selected, layouts), ([True], []))
        self.proxy.configure('', '文档')
        self.assertEqual(self.model.checked, {'a'})
        changed.clear()
        with patch('recovery_desktop.result_proxy.prepare_mapping', side_effect=AssertionError('checkbox sorted')):
            self.model.set_checked_rows([0, 2])
        self.assertEqual(changed, [(0, 1, [Qt.ItemDataRole.CheckStateRole])])
        self.assertEqual(self.model.checked, {'a', 'b', 'c'})
        self.assertEqual(self.model.checked_size, 14 + (1 << 53) + 1)

    def test_source_noncheck_change_can_reveal_a_previously_empty_filter(self):
        for roles in ([Qt.ItemDataRole.DisplayRole], []):
            with self.subTest(roles=roles):
                self.proxy.configure('needle', '全部类型')
                self.assertEqual(self.proxy.rowCount(), 0)
                self.model.search_text[0] = '/needle.txt'
                self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(0, 5), roles)
                self.assertEqual(self.rows(), [0])
                self.model.search_text[0] = '/other.txt'
                self.model.dataChanged.emit(self.model.index(0, 0), self.model.index(0, 5), roles)
                self.assertEqual(self.proxy.rowCount(), 0)

    def test_source_reset_switch_disconnect_and_destruction(self):
        old = self.model
        self.proxy.sort(3, Qt.SortOrder.DescendingOrder)
        self.proxy.configure('', '文档')
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        self.model.reset([candidate('x', '/x.jpg', 3), candidate('y', '/y.txt', 6)])
        self.assertEqual(self.rows(), [1])
        self.assertFalse(held.isValid())
        replacement = CandidateModel()
        replacement.reset([candidate('z', '/z.txt', 2)])
        self.proxy.setSourceModel(replacement)
        resets, changes = [], []
        self.proxy.modelReset.connect(lambda: resets.append(True))
        self.proxy.dataChanged.connect(lambda *args: changes.append(True))
        old.reset([candidate('old', '/old.txt')])
        old.set_checked_rows([0])
        self.assertEqual((resets, changes), ([], []))
        self.assertEqual(self.proxy.index(0, 1).data(), 'z.txt')
        self.assertFalse(self.proxy.mapFromSource(old.index(0, 1)).isValid())
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        replacement.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual((self.proxy.rowCount(), self.proxy.columnCount()), (0, 0))
        self.assertIsNone(self.proxy.sourceModel())
        self.assertFalse(held.isValid())
        self.proxy.setSourceModel(old)
        self.assertEqual(self.proxy.index(0, 1).data(), 'old.txt')
        self.proxy.setSourceModel(None)
        self.assertFalse(self.proxy.hasChildren())

    def test_unparented_and_parented_proxy_destruction_exits_cleanly(self):
        # An owning Python source reference used to invoke a slot on the proxy
        # while its wrapper was being destroyed, causing a native access violation.
        code = '''
import gc
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication, QTableView
from recovery_desktop.model import CandidateModel
from recovery_desktop.result_proxy import ResultProxy
app = QApplication([])
def build(parented):
    parent = QObject() if parented else None
    model = CandidateModel(parent)
    proxy = ResultProxy(parent)
    proxy.setSourceModel(model)
    view = QTableView()
    view.setModel(proxy)
    view.close()
    if parent is not None:
        parent.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
for parented in (False, True):
    for repeat in range(5):
        build(parented)
        gc.collect()
print('destroyed cleanly')
'''
        result = subprocess.run([sys.executable, '-B', '-X', 'faulthandler', '-c', code],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('destroyed cleanly', result.stdout)

    def test_preparation_is_plain_background_data_and_atomic_gui_install(self):
        self.model.set_checked_rows([0])
        events = []

        def prepare():
            with task_scope(TaskControl(progress=events.append)):
                prepared = CandidateModel.prepare([candidate('new', '/new.txt', 8),
                                                   candidate('image', '/image.jpg', 2)])
                return prepared, prepare_mapping(prepared, '  NEW  ', '文档', 1, Qt.SortOrder.AscendingOrder)

        with ThreadPoolExecutor(1) as pool:
            prepared, mapping = pool.submit(prepare).result(timeout=5)
        self.assertEqual((self.model.checked, self.rows()), ({'b'}, [0, 1, 2]))
        self.assertEqual((tuple(mapping.rows), tuple(mapping.inverse), mapping.query), ((0,), (0, -1), 'new'))
        self.assertFalse(any(isinstance(value, QObject) for value in mapping.rows))
        self.assertEqual(events[-1]['phase'], 'sort_results')
        self.assertEqual((events[-1]['completed'], events[-1]['total']), (2, 2))
        resets, source_resets, selection_snapshots = [], [], []
        self.proxy.modelReset.connect(lambda: resets.append(True))
        self.model.modelReset.connect(lambda: source_resets.append(True))
        self.model.selection_changed.connect(lambda: selection_snapshots.append(
            (self.proxy.rowCount(), self.proxy.index(0, 1).data(), self.proxy.query)))
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        self.proxy.apply_prepared(prepared, mapping)
        self.assertEqual((resets, source_resets), ([True], [True]))
        self.assertEqual(selection_snapshots, [(1, 'new.txt', 'new')])
        self.assertFalse(held.isValid())
        self.assertEqual(self.model.checked, set())
        self.assertEqual(self.proxy.index(0, 1).data(), 'new.txt')
        self.assertEqual((self.proxy.query, self.proxy.kind, self.proxy.sortColumn(), self.proxy.sortOrder()),
                         ('new', '文档', 1, Qt.SortOrder.AscendingOrder))
        with patch('recovery_desktop.result_proxy.prepare_mapping', side_effect=AssertionError('repeated mapping')):
            self.proxy.configure(' NEW ', '文档')
            self.proxy.sort(1)

    def test_cancel_before_during_keys_and_after_sort_does_not_commit(self):
        prepared = CandidateModel.prepare([candidate(i, '/' + str(1024 - i) + '.txt') for i in range(1024)])
        original = prepare_mapping.__globals__['checkpoint']
        for cancel_at in (1, 3, 12, 16):
            control, calls = TaskControl(), []

            def checked():
                calls.append(True)
                if len(calls) == cancel_at:
                    control.cancelled.set()
                original()

            with self.subTest(cancel_at=cancel_at), task_scope(control):
                with patch('recovery_desktop.result_proxy.checkpoint', side_effect=checked):
                    with self.assertRaises(OperationCancelled):
                        prepare_mapping(prepared, '', '全部类型', 1, Qt.SortOrder.AscendingOrder)
            self.assertEqual(self.rows(), [0, 1, 2])
            self.assertEqual(len(calls), cancel_at)

    def test_invalid_or_failed_preparation_and_wrong_thread_preserve_old_state(self):
        self.model.set_checked_rows([0])
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        prepared = CandidateModel.prepare([candidate('new', '/new.txt')])
        mapping = prepare_mapping(prepared, '', '全部类型', 1, Qt.SortOrder.AscendingOrder)
        foreign = CandidateModel.prepare([candidate('other', '/other.txt')])
        invalid = [replace(mapping, rows=packed_rows((1,))), replace(mapping, rows=packed_rows((0, 0))),
                   replace(mapping, inverse=packed_rows((-1,))), replace(mapping, column=6),
                   replace(mapping, query='UPPER'), replace(mapping, order=2),
                   replace(mapping, _candidates=foreign)]
        resets = []
        self.proxy.modelReset.connect(lambda: resets.append(True))
        for value in invalid:
            with self.subTest(mapping=value), self.assertRaises((TypeError, ValueError)):
                self.proxy.apply_prepared(prepared, value)
        with patch('recovery_desktop.result_proxy.prepare_mapping', side_effect=ValueError('bad key')):
            with self.assertRaisesRegex(ValueError, 'bad key'):
                self.proxy.configure('new', '全部类型')
            with self.assertRaisesRegex(ValueError, 'bad key'):
                self.proxy.sort(5)
            with self.assertRaisesRegex(ValueError, 'bad key'):
                self.proxy.setSourceModel(CandidateModel())
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaisesRegex(RuntimeError, 'Qt thread'):
                pool.submit(self.proxy.apply_prepared, prepared, mapping).result(timeout=5)
        self.assertEqual((self.model.checked, self.model.checked_size), ({'b'}, 7))
        self.assertEqual(self.rows(), [0, 1, 2])
        self.assertEqual((held.isValid(), held.data(), resets), (True, 'b.txt', []))

    def test_invalid_mapping_inputs_and_empty_prepared_snapshot(self):
        prepared = CandidateModel.prepare([])
        for kwargs in (dict(query=None), dict(kind=None), dict(column=6), dict(column=True),
                       dict(order=3), dict(previous_rows=[0])):
            options = dict(query='', kind='全部类型', column=1, order=0)
            options.update(kwargs)
            with self.subTest(options=options), self.assertRaises((TypeError, ValueError)):
                prepare_mapping(prepared, **options)
        prepared = CandidateModel.prepare([candidate('x', '/x.txt')])
        for previous in ([0, 0], [-1], [True], ['0']):
            with self.subTest(previous=previous), self.assertRaises(ValueError):
                prepare_mapping(prepared, '', '全部类型', 1, 0, previous)
        empty = CandidateModel.prepare([])
        self.proxy.apply_prepared(empty, prepare_mapping(empty, '', '全部类型', 1, 0))
        self.assertEqual((self.proxy.rowCount(), self.proxy.columnCount()), (0, 6))


if __name__ == '__main__':
    unittest.main()
