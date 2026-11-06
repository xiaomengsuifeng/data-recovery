import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.app import RecoveryWindow
    QT = True
except ImportError:
    QT = False


@unittest.skipUnless(QT, 'Install desktop dependencies for GUI tests')
class DesktopResultUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = RecoveryWindow()
        self.report = {'status': 'scanned', 'source': {'path': 'image.img'}, 'candidates': [
            dict(id=f'{index:024x}', inode=f'{65 + index}-128-1', kind='file', size=index + 1,
                 original_path=name, observed_path=name)
            for index, name in enumerate(('/旅行/照片.JPG', '/旅行/计划.txt', '/资料/Straße.txt', '/旅行/🧭.PNG'))]}
        self.window.load_report(Path('old-session'), self.report)

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def visible_ids(self):
        return {self.window.model.items[self.window.proxy.mapToSource(self.window.proxy.index(row, 0)).row()]['id']
                for row in range(self.window.proxy.rowCount())}

    def test_report_filters_are_applied_once_without_intermediate_field_signals(self):
        self.window.search.setText('照片')
        self.window.kind.setCurrentText('图片')
        changed = []
        self.window.search.textChanged.connect(lambda value: changed.append(('query', value)))
        self.window.kind.currentTextChanged.connect(lambda value: changed.append(('kind', value)))
        with patch.object(self.window.proxy, 'configure', wraps=self.window.proxy.configure) as configure:
            self.window.load_report(Path('new-session'), self.report, query=' STRASSE ', kind='文档')
        configure.assert_called_once_with(' STRASSE ', '文档')
        self.assertEqual(changed, [])
        self.assertEqual(self.window.search.text(), ' STRASSE ')
        self.assertEqual(self.window.kind.currentText(), '文档')
        self.assertEqual(self.visible_ids(), {'000000000000000000000002'})
        self.assertEqual(self.window.model.items, self.report['candidates'])
        self.assertEqual(self.window.session, Path('new-session'))
        self.assertIn('显示 1 个', self.window.selected_label.text())
        self.assertFalse(self.window.search.signalsBlocked())
        self.assertFalse(self.window.kind.signalsBlocked())
        self.window.search.setText('不存在')
        self.assertEqual(changed, [('query', '不存在')])
        self.assertEqual(self.window.proxy.rowCount(), 0)

    def test_default_report_load_clears_previous_filters_and_selection_once(self):
        self.window.search.setText('旅行')
        self.window.kind.setCurrentText('图片')
        self.window.select_visible()
        with patch.object(self.window.proxy, 'configure', wraps=self.window.proxy.configure) as configure:
            self.window.load_report(Path('reopened'), self.report)
        configure.assert_called_once_with('', '全部类型')
        self.assertEqual(self.window.proxy.rowCount(), 4)
        self.assertEqual(self.window.model.checked, set())
        self.assertEqual(self.window.search.text(), '')
        self.assertEqual(self.window.kind.currentText(), '全部类型')

    def test_scan_completion_passes_captured_filters_directly_to_report_loading(self):
        self.window.partition.clear()
        self.window.partition.addItem('NTFS', {'filesystem': 'ntfs', 'offset': 0, 'sector_size': 512})
        self.window.workspace.setText('workspace')
        self.window.source_edit.setText('image.img')
        self.window.initial_search.setText('旅行')
        self.window.initial_kind.setCurrentText('文档')
        with patch.object(self.window, 'run_task') as task:
            self.window.start_scan()
        completed = task.call_args.args[2]
        self.window.initial_search.setText('later')
        with patch.object(self.window, 'load_report', wraps=self.window.load_report) as loaded, \
                patch.object(self.window.proxy, 'configure', wraps=self.window.proxy.configure) as configure:
            completed(self.report)
        self.assertEqual(loaded.call_args.kwargs['query'], '旅行')
        self.assertEqual(loaded.call_args.kwargs['kind'], '文档')
        self.assertTrue(callable(loaded.call_args.kwargs['completed']))
        configure.assert_called_once_with('旅行', '文档')
        self.assertEqual(self.visible_ids(), {'000000000000000000000001'})
        self.assertEqual(self.window.initial_search.text(), '')
        self.assertEqual(self.window.initial_kind.currentText(), '全部类型')

    def test_validation_and_cache_preparation_failure_preserve_current_session_and_filters(self):
        self.window.search.setText('旅行')
        self.window.kind.setCurrentText('图片')
        self.window.select_visible()
        session, report = self.window.session, self.window.report
        items, checked = list(self.window.model.items), set(self.window.model.checked)
        for failure in ('validation', 'cache'):
            with self.subTest(failure=failure), \
                    patch.object(self.window.proxy, 'configure', wraps=self.window.proxy.configure) as configure:
                if failure == 'validation':
                    with self.assertRaises(RecoveryError):
                        self.window.load_report(Path('bad'), dict(self.report, status='scanning'), query='new', kind='其他')
                else:
                    with patch.object(type(self.window.model), '_display_values', side_effect=MemoryError('cache allocation')), \
                            self.assertRaises(MemoryError):
                        self.window.load_report(Path('bad'), self.report, query='new', kind='其他')
                configure.assert_not_called()
                self.assertEqual(self.window.session, session)
                self.assertIs(self.window.report, report)
                self.assertEqual(self.window.model.items, items)
                self.assertEqual(self.window.model.checked, checked)
                self.assertEqual(self.window.search.text(), '旅行')
                self.assertEqual(self.window.kind.currentText(), '图片')
                self.assertEqual(self.window.proxy.rowCount(), 2)

    def test_all_visible_selection_avoids_mapping_and_is_idempotent_for_any_sort(self):
        selected, changed = [], []
        self.window.model.selection_changed.connect(lambda: selected.append(True))
        self.window.model.dataChanged.connect(lambda left, right, roles: changed.append((left.row(), right.row(), roles)))
        self.window.search.setText('/')
        self.window.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        with patch.object(self.window.proxy, 'mapToSource', wraps=self.window.proxy.mapToSource) as mapped:
            self.window.select_visible()
            self.window.select_visible()
        # Qt maps the invalid root while reading rowCount; no candidate row
        # should cross the proxy for the all-visible shortcut.
        self.assertFalse(any(call.args[0].isValid() for call in mapped.call_args_list))
        self.assertEqual(self.window.model.checked, {candidate['id'] for candidate in self.report['candidates']})
        self.assertEqual(self.window.model.checked_size, 10)
        self.assertEqual(selected, [True])
        self.assertEqual(changed, [(0, 3, [Qt.ItemDataRole.CheckStateRole])])
        self.assertIn('已选择 4 个', self.window.selected_label.text())

    def test_partial_selection_uses_snapshot_and_preserves_hidden_selections(self):
        self.window.model.set_checked_rows([0])
        self.window.kind.setCurrentText('文档')
        self.window.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        selected = []
        self.window.model.selection_changed.connect(lambda: selected.append(True))
        with patch.object(self.window.proxy, 'mapToSource', wraps=self.window.proxy.mapToSource) as mapped:
            self.window.select_visible()
        self.assertFalse(any(call.args[0].isValid() for call in mapped.call_args_list))
        self.assertEqual(self.window.model.checked, {'000000000000000000000000',
            '000000000000000000000001', '000000000000000000000002'})
        self.assertEqual(self.window.model.checked_size, 6)
        self.assertEqual(selected, [True])

    def test_no_matches_selects_nothing_and_does_not_clear_hidden_selection(self):
        self.window.model.set_checked_rows([0])
        self.window.search.setText('不存在')
        selected = []
        self.window.model.selection_changed.connect(lambda: selected.append(True))
        with patch.object(self.window.proxy, 'mapToSource', wraps=self.window.proxy.mapToSource) as mapped:
            self.window.select_visible()
        self.assertFalse(any(call.args[0].isValid() for call in mapped.call_args_list))
        self.assertEqual(self.window.model.checked, {'000000000000000000000000'})
        self.assertEqual(self.window.model.checked_size, 1)
        self.assertEqual(selected, [])

    def test_empty_report_and_selection_remain_empty(self):
        self.window.load_report(Path('empty'), dict(self.report, candidates=[]), query='旅行', kind='文档')
        selected = []
        self.window.model.selection_changed.connect(lambda: selected.append(True))
        self.window.select_visible()
        self.assertEqual(self.window.model.rowCount(), 0)
        self.assertEqual(self.window.proxy.rowCount(), 0)
        self.assertEqual(self.window.model.checked, set())
        self.assertEqual(self.window.model.checked_size, 0)
        self.assertEqual(selected, [])


if __name__ == '__main__':
    unittest.main()
