import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import threading
import unittest
from unittest.mock import patch

from recovery_core.control import OperationCancelled, TaskControl, task_scope

try:
    from PySide6.QtCore import QModelIndex, QObject, QSignalBlocker, QSortFilterProxyModel, Qt
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.model import CandidateFilter, CandidateModel
    QT = True
except ImportError:
    QT = False


def candidate(index, name='/目录/照片😀.JPG', size=1):
    return dict(kind='file', id=str(index), original_path=name, observed_path='/observed.bin', size=size)


@unittest.skipUnless(QT, 'Install desktop dependencies')
class CandidatePreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = CandidateModel()
        self.model.reset([candidate('old', '/old.txt', 7)])
        self.model.set_checked_rows([0])
        self.resets, self.selections = [], []
        self.model.modelReset.connect(lambda: self.resets.append(threading.get_ident()))
        self.model.selection_changed.connect(lambda: self.selections.append(threading.get_ident()))

    def assert_old_model(self):
        self.assertEqual([item['id'] for item in self.model.items], ['old'])
        self.assertEqual((self.model.checked, self.model.checked_size), ({'old'}, 7))
        self.assertEqual(self.model.search_text, ['/old.txt'])
        self.assertEqual((self.resets, self.selections), ([], []))

    def test_prepare_runs_in_background_with_plain_data_and_apply_is_atomic(self):
        original = [candidate(1), dict(kind='recycle_metadata'), candidate(2, '/Straße.txt', (1 << 53) + 1)]
        threads, events = [], []
        display_values = CandidateModel._display_values

        def display(item):
            threads.append(threading.get_ident())
            return display_values(item)

        def prepare():
            with task_scope(TaskControl(progress=events.append)):
                return CandidateModel.prepare(original)

        with patch.object(CandidateModel, '_display_values', side_effect=display), ThreadPoolExecutor(1) as pool:
            prepared = pool.submit(prepare).result(timeout=5)
        self.assert_old_model()
        self.assertTrue(threads)
        self.assertTrue(all(identity != threading.get_ident() for identity in threads))
        for rows in (prepared.items, prepared.display_rows, prepared.sort_rows, prepared.search_text):
            self.assertIsInstance(rows, list)
            self.assertFalse(any(isinstance(value, QObject) for value in rows))
        self.assertEqual((events[0]['completed'], events[-1]['completed'], events[-1]['total']), (0, 3, 3))
        self.assertTrue(all(event['phase'] == 'prepare_results' for event in events))
        original[0].update(id='changed', size=99, original_path='/changed.txt')
        self.model.apply_prepared(prepared)
        self.assertEqual([item['id'] for item in self.model.items], ['1', '2'])
        self.assertEqual(self.model.data(self.model.index(0, 1)), '照片😀.JPG')
        self.assertEqual(self.model.data(self.model.index(1, 3), Qt.ItemDataRole.UserRole), (1 << 53) + 1)
        self.assertEqual((self.model.checked, self.model.checked_size), (set(), 0))
        self.assertEqual((self.resets, self.selections), ([threading.get_ident()], [threading.get_ident()]))

    def test_cancel_before_or_during_preparation_preserves_existing_rows(self):
        for before in (True, False):
            with self.subTest(before=before):
                control = TaskControl()
                events, visited = [], []

                def on_progress(event):
                    events.append(event)
                    if event['completed'] >= 256:
                        control.cancelled.set()

                def items():
                    for index in range(1024):
                        visited.append(index)
                        yield candidate(index)

                control.progress = on_progress
                if before:
                    control.cancelled.set()
                with task_scope(control), self.assertRaises(OperationCancelled):
                    CandidateModel.prepare(items())
                self.assertLessEqual(len(visited), 512)
                if before:
                    self.assertEqual(visited, [])
                else:
                    self.assertEqual(events[-1]['completed'], 256)
                self.assert_old_model()

    def test_repeated_casefolded_directories_share_cache_without_changing_display_or_input(self):
        names = ['/旅行/Straße/FILE.txt', '/旅行/Straße/Other.JPG',
                 '/旅行/STRASSE/Third.txt', '/旅行/İSTANBUL/A.txt', '/旅行/İSTANBUL/B.txt']
        items = [candidate(i, name) for i, name in enumerate(names)]
        prepared = CandidateModel.prepare(items)
        self.assertEqual([row[4] for row in prepared.display_rows],
                         ['\\旅行\\Straße', '\\旅行\\Straße', '\\旅行\\STRASSE',
                          '\\旅行\\İSTANBUL', '\\旅行\\İSTANBUL'])
        for display, sort in zip(prepared.display_rows, prepared.sort_rows):
            self.assertEqual(sort[4], display[4].casefold())
        self.assertIs(prepared.sort_rows[0][4], prepared.sort_rows[1][4])
        self.assertIs(prepared.sort_rows[3][4], prepared.sort_rows[4][4])
        self.assertIs(prepared.display_rows[0][4], prepared.display_rows[1][4])
        self.assertEqual([item['original_path'] for item in items], names)
        items[0]['original_path'] = '/changed.txt'
        self.assertEqual(prepared.items[0]['original_path'], names[0])

    def test_empty_and_generator_inputs_have_complete_progress_and_match_reset(self):
        for items in ([], [dict(kind='recycle_metadata')], [candidate(1), candidate(2, '/notes.txt', 9)]):
            with self.subTest(count=len(items)):
                events = []
                with task_scope(TaskControl(progress=events.append)):
                    prepared = CandidateModel.prepare(iter(items))
                synchronous = CandidateModel()
                synchronous.reset(items)
                self.model.apply_prepared(prepared)
                self.assertEqual(self.model.items, synchronous.items)
                self.assertEqual(self.model._display_rows, synchronous._display_rows)
                self.assertEqual(self.model._sort_rows, synchronous._sort_rows)
                self.assertEqual(self.model.search_text, synchronous.search_text)
                self.assertEqual((events[-1]['completed'], events[-1]['total']), (len(items), len(items)))

    def test_malformed_candidate_and_cache_failure_do_not_mutate_model(self):
        with self.assertRaises(KeyError):
            CandidateModel.prepare([candidate(1), {'id': 'invalid'}])
        self.assert_old_model()
        with patch.object(CandidateModel, '_display_values', side_effect=MemoryError('allocation')):
            with self.assertRaises(MemoryError):
                self.model.reset([candidate(1)])
        self.assert_old_model()

    def test_wrong_thread_and_invalid_prepared_values_fail_before_model_reset(self):
        prepared = CandidateModel.prepare([candidate(1)])
        with ThreadPoolExecutor(1) as pool:
            with self.assertRaisesRegex(RuntimeError, 'Qt thread'):
                pool.submit(self.model.apply_prepared, prepared).result(timeout=5)
        for invalid, error in ((None, TypeError), (replace(prepared, search_text=[]), ValueError)):
            with self.subTest(value=invalid), self.assertRaises(error):
                self.model.apply_prepared(invalid)
        self.assert_old_model()

    def test_flat_table_index_bounds_match_native_table_contract(self):
        for row, column in ((-1, 0), (1, 0), (0, -1), (0, 6)):
            self.assertFalse(self.model.index(row, column).isValid())
        for column in range(6):
            index = self.model.index(0, column)
            self.assertTrue(index.isValid())
            self.assertEqual((index.row(), index.column()), (0, column))
            self.assertIs(index.model(), self.model)
            self.assertFalse(index.parent().isValid())
        self.assertFalse(self.model.index(0, 0, self.model.index(0, 0)).isValid())
        self.assertTrue(self.model.index(0, 0, QModelIndex()).isValid())

    def test_changed_sort_modes_match_native_qt_in_all_columns_and_directions(self):
        names = ['A', 'a', 'ß', 'ss', 'İ', 'i\u0307', '中文', '\ud800', '\udfff', '😀', '\ue000']
        items = [candidate(index, f'/目录/{name}/{name}.txt', index % 4) for index, name in enumerate(names)]
        items += [dict(item, id='tie-' + item['id']) for item in items[:3]]
        self.model.reset(items)
        transitions = [('setSortRole', Qt.ItemDataRole.DisplayRole),
                       ('setSortCaseSensitivity', Qt.CaseSensitivity.CaseInsensitive),
                       ('setSortRole', Qt.ItemDataRole.UserRole),
                       ('setSortCaseSensitivity', Qt.CaseSensitivity.CaseSensitive),
                       ('setSortLocaleAware', True), ('setSortLocaleAware', False)]
        properties = {'setSortRole': 'sortRole', 'setSortCaseSensitivity': 'sortCaseSensitivity',
                      'setSortLocaleAware': 'isSortLocaleAware'}

        def order(proxy):
            return [proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount())]

        for access in ('setter', 'property', 'qt-base-setter', 'qt-base-property'):
            for column in range(6):
                for direction in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                    actual, native = CandidateFilter(), QSortFilterProxyModel()
                    for proxy in (actual, native):
                        proxy.setSourceModel(self.model)
                        proxy.setSortRole(Qt.ItemDataRole.UserRole)
                        proxy.sort(column, direction)
                    for setter, value in transitions:
                        with self.subTest(access=access, column=column, direction=direction, setter=setter, value=value):
                            if access == 'setter':
                                getattr(actual, setter)(value)
                            elif access == 'property':
                                self.assertTrue(actual.setProperty(properties[setter], getattr(value, 'value', value)))
                            elif access == 'qt-base-setter':
                                getattr(QSortFilterProxyModel, setter)(actual, value)
                            else:
                                self.assertTrue(QObject.setProperty(actual, properties[setter], getattr(value, 'value', value)))
                            getattr(native, setter)(value)
                            self.assertEqual(order(actual), order(native))

    def test_invalid_sort_setting_restores_exact_size_sort_mode(self):
        sizes = [(1 << 53) + 1, 1 << 53, 1 << 62, 0, (1 << 53) + 1]
        self.model.reset([candidate(index, size=size) for index, size in enumerate(sizes)])
        proxy = CandidateFilter()
        proxy.setSourceModel(self.model)
        proxy.sort(3)
        with self.assertRaises(TypeError):
            proxy.setSortRole(object())
        proxy.sort(3, Qt.SortOrder.DescendingOrder)
        expected = sorted(range(len(sizes)), key=sizes.__getitem__, reverse=True)
        self.assertEqual([proxy.mapToSource(proxy.index(row, 0)).row() for row in range(len(sizes))], expected)

    def test_blocked_mode_changes_preserve_native_qt_order_and_stable_ties(self):
        items = [candidate(index, f'/目录/{name}/{name}.txt', index % 3)
                 for index, name in enumerate(['a', 'Z', 'A', 'ß', 'ss', '😀', '\ue000'])]
        items += [dict(item, id='tie-' + item['id']) for item in items[:3]]
        self.model.reset(items)
        transitions = [('setSortRole', Qt.ItemDataRole.DisplayRole),
                       ('setSortCaseSensitivity', Qt.CaseSensitivity.CaseInsensitive),
                       ('setSortRole', Qt.ItemDataRole.UserRole),
                       ('setSortCaseSensitivity', Qt.CaseSensitivity.CaseSensitive),
                       ('setSortLocaleAware', True), ('setSortLocaleAware', False)]
        for block in ('manual', 'scoped'):
            for column in range(6):
                for direction in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                    actual, native = CandidateFilter(), QSortFilterProxyModel()
                    for proxy in (actual, native):
                        proxy.setSourceModel(self.model)
                        proxy.setSortRole(Qt.ItemDataRole.UserRole)
                        proxy.sort(column, direction)
                    for setter, value in transitions:
                        with self.subTest(block=block, column=column, direction=direction, setter=setter, value=value):
                            with ExitStack() as stack:
                                for proxy in (actual, native):
                                    if block == 'manual':
                                        previous = proxy.blockSignals(True)
                                        stack.callback(proxy.blockSignals, previous)
                                    else:
                                        stack.enter_context(QSignalBlocker(proxy))
                                    getattr(proxy, setter)(value)
                            self.assertFalse(actual.signalsBlocked())
                            self.assertFalse(native.signalsBlocked())
                            actual_rows = [actual.mapToSource(actual.index(row, 0)).row() for row in range(actual.rowCount())]
                            native_rows = [native.mapToSource(native.index(row, 0)).row() for row in range(native.rowCount())]
                            self.assertEqual(actual_rows, native_rows)

    def test_unblocked_empty_proxy_refreshes_modes_before_reset_or_source_replacement(self):
        items = [candidate(index, f'/目录/{name}/{name}.txt', index % 3)
                 for index, name in enumerate(['a', 'Z', 'A', 'ß', 'ss', '😀', '\ue000'])]
        items += [dict(item, id='tie-' + item['id']) for item in items[:3]]
        modes = [(Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, False),
                 (Qt.ItemDataRole.DisplayRole, Qt.CaseSensitivity.CaseSensitive, False),
                 (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseInsensitive, False),
                 (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, True)]
        for block in ('manual', 'scoped'):
            for operation in ('reset', 'replace-source'):
                for column in range(6):
                    for direction in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                        for role, case, locale in modes:
                            with self.subTest(block=block, operation=operation, column=column,
                                              direction=direction, role=role, case=case, locale=locale):
                                empty = CandidateModel()
                                actual, native = CandidateFilter(), QSortFilterProxyModel()
                                for proxy in (actual, native):
                                    proxy.setSourceModel(empty)
                                    proxy.setSortRole(Qt.ItemDataRole.UserRole)
                                    proxy.sort(column, direction)
                                with ExitStack() as stack:
                                    for proxy in (actual, native):
                                        if block == 'manual':
                                            previous = proxy.blockSignals(True)
                                            stack.callback(proxy.blockSignals, previous)
                                        else:
                                            stack.enter_context(QSignalBlocker(proxy))
                                        proxy.setSortRole(role)
                                        proxy.setSortCaseSensitivity(case)
                                        proxy.setSortLocaleAware(locale)
                                if operation == 'reset':
                                    empty.reset(items)
                                else:
                                    replacement = CandidateModel()
                                    replacement.reset(items)
                                    for proxy in (actual, native):
                                        proxy.setSourceModel(replacement)
                                actual_rows = [actual.mapToSource(actual.index(row, 0)).row() for row in range(actual.rowCount())]
                                native_rows = [native.mapToSource(native.index(row, 0)).row() for row in range(native.rowCount())]
                                self.assertEqual(actual_rows, native_rows)

    def test_blocked_mode_change_with_no_visible_rows_refreshes_before_unfiltering(self):
        items = [candidate(index, f'/目录/{name}.txt', index % 3)
                 for index, name in enumerate(['a', 'Z', 'A', 'ß', 'ss', '😀', '\ue000'])]
        items += [dict(item, id='tie-' + item['id']) for item in items[:3]]
        self.model.reset(items)
        modes = [(Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, False),
                 (Qt.ItemDataRole.DisplayRole, Qt.CaseSensitivity.CaseSensitive, False),
                 (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseInsensitive, False),
                 (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, True)]
        for block in ('manual', 'scoped'):
            for direction in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                for role, case, locale in modes:
                    with self.subTest(block=block, direction=direction, role=role, case=case, locale=locale):
                        actual, native = CandidateFilter(), QSortFilterProxyModel()
                        for proxy in (actual, native):
                            proxy.setSourceModel(self.model)
                            proxy.setSortRole(Qt.ItemDataRole.UserRole)
                            proxy.sort(1, direction)
                        actual.configure('不存在', '全部类型')
                        native.setFilterKeyColumn(1)
                        native.setFilterFixedString('不存在')
                        self.assertEqual((actual.rowCount(), native.rowCount()), (0, 0))
                        with ExitStack() as stack:
                            for proxy in (actual, native):
                                if block == 'manual':
                                    previous = proxy.blockSignals(True)
                                    stack.callback(proxy.blockSignals, previous)
                                else:
                                    stack.enter_context(QSignalBlocker(proxy))
                                proxy.setSortRole(role)
                                proxy.setSortCaseSensitivity(case)
                                proxy.setSortLocaleAware(locale)
                        actual.configure('', '全部类型')
                        native.setFilterFixedString('')
                        actual_rows = [actual.mapToSource(actual.index(row, 0)).row() for row in range(actual.rowCount())]
                        native_rows = [native.mapToSource(native.index(row, 0)).row() for row in range(native.rowCount())]
                        self.assertEqual(actual_rows, native_rows)


if __name__ == '__main__':
    unittest.main()
