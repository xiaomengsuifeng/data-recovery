import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from concurrent.futures import ThreadPoolExecutor
from array import array
from dataclasses import replace
import sys
import unittest
from unittest.mock import patch

from recovery_core.control import OperationCancelled, TaskControl, task_scope

try:
    from PySide6.QtCore import QPersistentModelIndex, Qt
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.model import CandidateFilter, CandidateModel
    from recovery_desktop.result_proxy import ResultProxy, prepare_mapping
    QT = True
except ImportError:
    QT = False


def candidates(count):
    names = ('Straße.txt', 'STRASSE.TXT', 'a.jpg', 'b.png', '中文.txt', '😀.txt', 'x.bin')
    return [dict(kind='file', id=str(row), original_path=f'/组{row % 17}/{names[row % len(names)]}',
                 observed_path='/unknown', size=(1 << 53) + row % 4)
            for row in range(count)]


class ReadLog(list):
    def __init__(self, values):
        super().__init__(values)
        self.reads = []

    def __getitem__(self, index):
        self.reads.append(index)
        return super().__getitem__(index)


@unittest.skipUnless(QT, 'Install desktop dependencies')
class IncrementalFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = CandidateModel()
        self.model.reset(candidates(1024))
        self.proxy = ResultProxy()
        self.proxy.setSourceModel(self.model)
        self.proxy.sort(1)

    @staticmethod
    def source_rows(proxy):
        return tuple(proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount()))

    def test_narrowing_reads_only_visible_candidates_and_preserves_order(self):
        self.proxy.sort(3, Qt.SortOrder.DescendingOrder)
        self.proxy.configure('组1/', '全部类型')
        previous = self.proxy.visible_source_rows()
        self.assertGreater(len(previous), 1)
        self.assertLess(len(previous), 100)
        searched = self.model.search_text = ReadLog(self.model.search_text)
        self.proxy.configure('  组1/STRASSE  ', '文档')
        self.assertEqual(tuple(searched.reads), previous)
        expected = tuple(row for row in previous
                         if '组1/strasse' in list.__getitem__(searched, row)
                         and self.model._display_rows[row][2] == '文档')
        self.assertEqual(self.proxy.visible_source_rows(), expected)
        self.assertEqual(self.source_rows(self.proxy), expected)
        self.assertEqual(self.proxy.query, '组1/strasse')
        searched.reads.clear()
        self.proxy.configure('组1/strasse/absent', '文档')
        self.assertEqual(tuple(searched.reads), expected)
        self.assertEqual(self.proxy.rowCount(), 0)
        searched.reads.clear()
        self.proxy.configure('组1/strasse/absent/more', '文档')
        self.assertEqual(searched.reads, [])
        self.assertEqual(self.proxy.visible_source_rows(), ())

    def test_expansion_query_change_and_type_switch_search_all_candidates(self):
        changes = (
            ('组1/strasse', '文档', '组1/', '文档'),
            ('组1/', '文档', '组1/', '全部类型'),
            ('组1/', '文档', '组1/', '图片'),
            ('absent', '全部类型', '中文', '全部类型'),
            ('组1/', '文档', '', '全部类型'),
        )
        for old_query, old_kind, query, kind in changes:
            with self.subTest(old=(old_query, old_kind), new=(query, kind)):
                self.proxy.configure(old_query, old_kind)
                searched = self.model.search_text = ReadLog(self.model.search_text)
                displayed = self.model._display_rows = ReadLog(self.model._display_rows)
                self.proxy.configure(query, kind)
                if query:
                    self.assertEqual(searched.reads, list(range(1024)))
                elif kind != '全部类型':
                    self.assertEqual(displayed.reads, list(range(1024)))
                expected = {row for row, item in enumerate(self.model.items)
                            if (not query or query.casefold() in item['original_path'].casefold())
                            and (kind == '全部类型' or list.__getitem__(displayed, row)[2] == kind)}
                self.assertEqual(set(self.proxy.visible_source_rows()), expected)

    def test_sequences_match_qt_stable_ties_and_unicode_semantics(self):
        native = CandidateFilter()
        native.setSourceModel(self.model)
        sequence = (('', '全部类型'), ('组1', '全部类型'), ('组1/', '全部类型'),
                    ('组1/', '文档'), ('组1/STRASSE', '文档'), ('组1/straße.txt', '文档'),
                    ('组1/', '文档'), ('', '文档'), ('中文', '文档'), ('中文不存在', '文档'),
                    ('中文不存在更多', '文档'), ('', '图片'), ('组1/', '图片'),
                    ('组1/', '全部类型'), ('😀', '全部类型'), ('', '全部类型'))
        for column in (1, 3, -1, 4):
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                for proxy in (self.proxy, native):
                    proxy.sort(column, order)
                for query, kind in sequence:
                    with self.subTest(column=column, order=order, query=query, kind=kind):
                        self.proxy.configure(query, kind)
                        native.configure(query, kind)
                        self.assertEqual(self.proxy.visible_source_rows(), self.source_rows(native))

    def test_snapshot_is_immutable_and_bulk_selection_keeps_hidden_ids(self):
        self.model.set_checked_rows([0])
        self.proxy.configure('组1/', '文档')
        snapshot = self.proxy.visible_source_rows()
        self.assertIsInstance(snapshot, tuple)
        self.assertNotIn(0, snapshot)
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        selected, layouts = [], []
        self.model.selection_changed.connect(lambda: selected.append(True))
        self.proxy.layoutChanged.connect(lambda: layouts.append(True))
        self.model.set_checked_rows(snapshot)
        expected = {'0'} | {self.model.items[row]['id'] for row in snapshot}
        self.assertEqual(self.model.checked, expected)
        self.assertEqual(self.model.checked_size, sum(item['size'] for item in self.model.items
                                                     if item['id'] in expected))
        self.assertEqual((selected, layouts), ([True], []))
        self.assertTrue(held.isValid())
        with self.assertRaises(TypeError):
            snapshot[0] = 0
        self.proxy.configure('absent', '文档')
        self.assertEqual(self.proxy.visible_source_rows(), ())
        self.assertGreater(len(snapshot), 0)
        self.assertEqual(self.model.checked, expected)
        self.model.reset([])
        self.assertGreater(len(snapshot), 0)
        self.assertEqual(self.proxy.visible_source_rows(), ())
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaisesRegex(RuntimeError, 'Qt thread'):
                pool.submit(self.proxy.visible_source_rows).result(timeout=5)

    def test_source_changes_and_resets_refresh_incremental_search(self):
        self.proxy.configure('needle', '全部类型')
        self.assertEqual(self.proxy.rowCount(), 0)
        self.model.search_text[3] = '/needle/abc'
        self.model.dataChanged.emit(self.model.index(3, 0), self.model.index(3, 5), [])
        self.assertEqual(self.proxy.visible_source_rows(), (3,))
        self.proxy.configure('needle/abc', '全部类型')
        self.assertEqual(self.proxy.visible_source_rows(), (3,))
        replacement = candidates(2)
        replacement[1]['original_path'] = '/needle/abc-more.txt'
        self.model.reset(replacement)
        self.assertEqual(self.proxy.visible_source_rows(), (1,))
        self.proxy.configure('needle/abc-more', '文档')
        self.assertEqual(self.proxy.visible_source_rows(), (1,))

    def test_cancellation_during_narrowing_preserves_mapping_checks_and_current(self):
        self.model.set_checked_rows([0])
        held = QPersistentModelIndex(self.proxy.index(0, 1))
        before = self.proxy.visible_source_rows()
        original = prepare_mapping.__globals__['checkpoint']
        for cancel_at in (1, 3, 6):
            calls, control = [], TaskControl()

            def checked():
                calls.append(True)
                if len(calls) == cancel_at:
                    control.cancelled.set()
                original()

            with self.subTest(cancel_at=cancel_at), task_scope(control):
                with patch('recovery_desktop.result_proxy.checkpoint', side_effect=checked):
                    with self.assertRaises(OperationCancelled):
                        self.proxy.configure('组1/', '全部类型')
            self.assertEqual(len(calls), cancel_at)
            self.assertEqual(self.proxy.visible_source_rows(), before)
            self.assertEqual((self.proxy.query, self.proxy.kind), ('', '全部类型'))
            self.assertEqual(self.model.checked, {'0'})
            self.assertTrue(held.isValid())

    def test_invalid_previous_filter_or_rows_are_rejected(self):
        prepared = CandidateModel.prepare(candidates(2))
        for previous_filter in ((), ('',), ('', '全部类型', ''), ['', '全部类型'],
                                (None, '全部类型'), ('', None), ('UPPER', '全部类型')):
            with self.subTest(previous_filter=previous_filter), self.assertRaises(ValueError):
                prepare_mapping(prepared, 'new', '全部类型', 1, 0, (0, 1),
                                filtering=True, previous_filter=previous_filter)
        for previous in (None, (0, 0), (-1,), (2,), (True,), ('0',)):
            with self.subTest(previous=previous), self.assertRaises(ValueError):
                prepare_mapping(prepared, 'new', '全部类型', 1, 0, previous,
                                filtering=True, previous_filter=('', '全部类型'))
        with self.assertRaises(ValueError):
            prepare_mapping(prepared, 'new', '全部类型', 1, 0, (0, 1),
                            previous_filter=('', '全部类型'))

    def test_large_mapping_uses_immutable_compact_storage_and_independent_installed_views(self):
        prepared = CandidateModel.prepare(candidates(100000))
        mapping = prepare_mapping(prepared, '', '全部类型', 1, 0)
        for values in (mapping.rows, mapping.inverse):
            self.assertIsInstance(values, memoryview)
            self.assertIsInstance(values.obj, bytes)
            self.assertTrue(values.readonly)
            self.assertEqual((values.format, values.itemsize, values.nbytes), ('i', 4, 400000))
            with self.assertRaises(TypeError):
                values[0] = 0
        retained_bytes = sum(sys.getsizeof(values) + sys.getsizeof(values.obj)
                             for values in (mapping.rows, mapping.inverse))
        self.assertLess(retained_bytes, 810000)
        leading_rows = tuple(mapping.rows[:5])
        self.proxy.apply_prepared(prepared, mapping)
        mapping.rows.release()
        mapping.inverse.release()
        self.assertEqual(self.proxy.rowCount(), 100000)
        self.assertEqual(self.proxy.visible_source_rows()[:5], leading_rows)
        self.proxy.configure('组1/', '全部类型')
        self.assertEqual(self.proxy.rowCount(), 5883)

    def test_mutable_wrong_shape_released_and_malformed_buffers_are_rejected_before_reset(self):
        prepared = CandidateModel.prepare(candidates(2))
        mapping = prepare_mapping(prepared, '', '全部类型', 1, 0)
        released = memoryview(array('i', [0, 1]).tobytes()).cast('i')
        released.release()
        buffers = (memoryview(array('i', [0, 1])).toreadonly(),
                   memoryview(bytearray(array('i', [0, 1]).tobytes())).cast('i').toreadonly(),
                   memoryview(b'\0' * 8), memoryview(b'\0' * 8).cast('i', (1, 2)),
                   memoryview(b'\0' * 16).cast('i')[::2], released, (0, 1))
        before = self.proxy.visible_source_rows()
        resets = []
        self.proxy.modelReset.connect(lambda: resets.append(True))
        for buffer in buffers:
            for field in ('rows', 'inverse'):
                with self.subTest(field=field, buffer_type=type(buffer)), self.assertRaises(ValueError):
                    self.proxy.apply_prepared(prepared, replace(mapping, **{field: buffer}))
        for field, values in (('rows', (-1, 0)), ('rows', (0, 0)), ('rows', (0, 2)),
                              ('inverse', (0, -2)), ('inverse', (0,)), ('inverse', (0, 1, -1))):
            packed = memoryview(array('i', values).tobytes()).cast('i')
            with self.subTest(field=field, values=values), self.assertRaises(ValueError):
                self.proxy.apply_prepared(prepared, replace(mapping, **{field: packed}))
        self.assertEqual(self.proxy.visible_source_rows(), before)
        self.assertEqual(resets, [])

    def test_cancellation_after_compacting_mapping_does_not_commit(self):
        original = prepare_mapping.__globals__['_compact_rows']
        before = self.proxy.visible_source_rows()
        control, calls = TaskControl(), []

        def compact(values):
            result = original(values)
            calls.append(True)
            if len(calls) == 2:
                control.cancelled.set()
            return result

        with task_scope(control), patch('recovery_desktop.result_proxy._compact_rows', side_effect=compact):
            with self.assertRaises(OperationCancelled):
                self.proxy.configure('组1/', '全部类型')
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.proxy.visible_source_rows(), before)
        self.assertEqual(self.proxy.query, '')


if __name__ == '__main__':
    unittest.main()
