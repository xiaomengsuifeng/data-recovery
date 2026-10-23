import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest

try:
    from PySide6.QtCore import QModelIndex, Qt
    from PySide6.QtWidgets import QApplication
    from recovery_desktop.model import CandidateFilter, CandidateModel
    QT = True
except ImportError:
    QT = False


def candidate(identifier, name, size=0, **fields):
    return dict(kind='file', id=identifier, original_path=name, observed_path='/observed.bin',
                size=size, **fields)


@unittest.skipUnless(QT, 'Install desktop dependencies')
class CandidateModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_empty_model_has_no_children_or_selection_notifications(self):
        model = CandidateModel()
        changed, selected = [], []
        model.dataChanged.connect(lambda *args: changed.append(args))
        model.selection_changed.connect(lambda: selected.append(True))
        model.set_checked_rows([])
        model.clear_checked()
        self.assertEqual((model.rowCount(), model.checked_size), (0, 0))
        self.assertEqual((changed, selected), ([], []))
        self.assertFalse(model.index(0, 0).isValid())
        model.reset([dict(kind='recycle_metadata')])
        self.assertEqual(model.rowCount(), 0)
        self.assertEqual(len(selected), 1)

    def test_single_row_selection_is_idempotent_and_size_is_exact(self):
        model = CandidateModel()
        model.reset([candidate('a', '/零字节.txt', 0)])
        changed, selected = [], []
        model.dataChanged.connect(lambda left, right, roles: changed.append((left.row(), right.row(), roles)))
        model.selection_changed.connect(lambda: selected.append(True))
        index = model.index(0, 0)
        for value in (Qt.CheckState.Checked, Qt.CheckState.Checked.value):
            self.assertTrue(model.setData(index, value, Qt.ItemDataRole.CheckStateRole))
        self.assertEqual(model.checked, {'a'})
        self.assertEqual(model.checked_size, 0)
        self.assertEqual(model.data(index, Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Checked)
        self.assertEqual(changed, [(0, 0, [Qt.ItemDataRole.CheckStateRole])])
        self.assertEqual(len(selected), 1)
        self.assertTrue(model.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole))
        model.clear_checked()
        self.assertEqual(model.checked, set())
        self.assertEqual(model.checked_size, 0)
        self.assertEqual(len(selected), 2)

    def test_bulk_selection_unselection_clear_and_reset(self):
        model = CandidateModel()
        model.reset([candidate('a', '/a.txt', 2), candidate('b', '/b.txt', 1 << 62),
                     candidate('c', '/c.txt', 3)])
        selected, changes = [], []
        model.selection_changed.connect(lambda: selected.append(True))
        model.dataChanged.connect(lambda left, right, roles: changes.append((left.row(), right.row(), roles)))
        model.set_checked_rows([2, 0, 2])
        self.assertEqual((model.checked, model.checked_size), ({'a', 'c'}, 5))
        self.assertEqual(changes, [(0, 2, [Qt.ItemDataRole.CheckStateRole])])
        self.assertEqual(len(selected), 1)
        model.set_checked_rows([1, 0])
        self.assertEqual(model.checked_size, (1 << 62) + 5)
        model.set_checked_rows([0, 2, 2], False)
        self.assertEqual((model.checked, model.checked_size), ({'b'}, 1 << 62))
        model.clear_checked()
        self.assertEqual((model.checked, model.checked_size), (set(), 0))
        model.set_checked_rows([1])
        model.reset([candidate('d', '/d.txt', 7)])
        self.assertEqual((model.checked, model.checked_size), (set(), 0))
        model.set_checked_rows([0])
        self.assertEqual((model.checked, model.checked_size), ({'d'}, 7))
        model.reset([])
        self.assertEqual((model.checked, model.checked_size), (set(), 0))

    def test_numeric_sort_and_case_insensitive_path_and_category_filter(self):
        model = CandidateModel()
        model.reset([candidate('a', '/图片/Photo.JPG', 1024), candidate('b', '/文档/中文.txt', 2),
                     candidate('c', '/影音/clip.MP4', 10), candidate('d', None, 0)])
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        proxy.sort(3)
        self.assertEqual([proxy.data(proxy.index(row, 3), Qt.ItemDataRole.UserRole) for row in range(4)],
                         [0, 2, 10, 1024])
        proxy.sort(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual(proxy.data(proxy.index(0, 1)), 'Photo.JPG')
        for query, kind, name in [('PHOTO', '图片', 'Photo.JPG'), ('  中文  ', '文档', '中文.txt'),
                                  ('影音', '影音', 'clip.MP4'), ('observed', '其他', 'observed.bin')]:
            with self.subTest(query=query, kind=kind):
                proxy.configure(query, kind)
                self.assertEqual(proxy.rowCount(), 1)
                self.assertEqual(proxy.data(proxy.index(0, 1)), name)
        proxy.configure('Photo', '文档')
        self.assertEqual(proxy.rowCount(), 0)

    def test_filter_retains_hidden_selections_and_checkbox_does_not_reorder(self):
        model = CandidateModel()
        model.reset([candidate('a', '/z.txt', 2), candidate('b', '/b.JPG', 4), candidate('c', '/a.txt', 8)])
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        proxy.sort(1)
        proxy.configure('', '文档')
        before = [proxy.data(proxy.index(row, 1)) for row in range(proxy.rowCount())]
        model.set_checked_rows(proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount()))
        self.assertEqual((model.checked, model.checked_size), ({'a', 'c'}, 10))
        self.assertEqual([proxy.data(proxy.index(row, 1)) for row in range(proxy.rowCount())], before)
        proxy.configure('', '图片')
        self.assertEqual(proxy.rowCount(), 1)
        model.set_checked_rows([proxy.mapToSource(proxy.index(0, 0)).row()])
        self.assertEqual((model.checked, model.checked_size), ({'a', 'b', 'c'}, 14))
        model.clear_checked()
        proxy.configure('', '全部类型')
        self.assertEqual(model.checked_size, 0)
        for row in range(3):
            self.assertEqual(proxy.data(proxy.index(row, 0), Qt.ItemDataRole.CheckStateRole), Qt.CheckState.Unchecked)

    def test_display_names_evidence_tooltips_and_unknown_paths_are_preserved(self):
        items = [
            candidate('a', '/Docs/old.txt', 10, recovery_method='ntfs_log', content_status='fragment', warnings=['内容不完整']),
            candidate('b', None, 10, recovery_method='png_carving'),
            candidate('c', None, 10, recovery_method='jpeg_carving', carving={'reconstructed': True}, warnings=['请核对碎片']),
            candidate('d', '/Photos/recycled.JPG', 10, path_evidence='recycle_metadata'),
            candidate('e', None, 10, recovery_method='ntfs_log', warnings=['目录未知']),
            candidate('f', '/历史/old.txt', 10, recovery_method='ntfs_log'),
        ]
        model = CandidateModel()
        model.reset(items)
        names = [model.data(model.index(row, 1)) for row in range(len(items))]
        self.assertEqual(names, ['old.txt（片段）', 'observed.bin', 'observed.bin', 'recycled.JPG', 'observed.bin', 'old.txt'])
        evidence = [model.data(model.index(row, 5)) for row in range(len(items))]
        self.assertEqual(evidence, ['旧日志·不完整片段', '深度扫描·生成名称', 'JPEG 碎片重组·待核对',
                                    '回收站记录', '旧日志·原目录未知', '旧日志·历史名称'])
        self.assertEqual(model.data(model.index(1, 4)), '原目录未知')
        self.assertIn('内容不完整', model.data(model.index(0, 1), Qt.ItemDataRole.ToolTipRole))
        self.assertIn('原名与目录未知', model.data(model.index(1, 1), Qt.ItemDataRole.ToolTipRole))
        self.assertEqual(model.data(model.index(2, 1), Qt.ItemDataRole.ToolTipRole), '请核对碎片')
        self.assertEqual(model.data(model.index(0, 1), Qt.ItemDataRole.UserRole), 'old.txt（片段）')
        self.assertEqual(model.data(model.index(3, 1), Qt.ItemDataRole.UserRole), 'recycled.jpg')

    def test_replacing_rows_refreshes_sort_filter_and_display(self):
        model = CandidateModel()
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        proxy.sort(1)
        proxy.configure('new', '图片')
        model.reset([candidate('a', '/old.txt', 2)])
        self.assertEqual(proxy.rowCount(), 0)
        model.reset([candidate('a', '/NEW.JPG', 1024)])
        self.assertEqual(proxy.rowCount(), 1)
        self.assertEqual(proxy.data(proxy.index(0, 1)), 'NEW.JPG')
        self.assertEqual(proxy.data(proxy.index(0, 3)), '1.0 KiB')

    def test_invalid_foreign_and_out_of_range_indexes_are_rejected(self):
        model, other = CandidateModel(), CandidateModel()
        model.reset([candidate('a', '/a.txt', 2)])
        other.reset([candidate('b', '/b.txt', 4)])
        for index in (QModelIndex(), other.index(0, 0), model.createIndex(2, 0), model.createIndex(0, 9)):
            with self.subTest(row=index.row(), column=index.column()):
                self.assertIsNone(model.data(index))
                self.assertFalse(model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
                self.assertEqual(model.flags(index), Qt.ItemFlag.NoItemFlags)
        self.assertEqual(model.rowCount(model.index(0, 0)), 0)
        self.assertEqual(model.columnCount(model.index(0, 0)), 0)
        self.assertIsNone(model.headerData(-1, Qt.Orientation.Horizontal))
        self.assertIsNone(model.headerData(6, Qt.Orientation.Horizontal))
        self.assertIsNone(model.data(model.index(0, 1), Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(model.setData(model.index(0, 1), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole))
        self.assertTrue(model.flags(model.index(0, 0)) & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertFalse(model.flags(model.index(0, 1)) & Qt.ItemFlag.ItemIsUserCheckable)


if __name__ == '__main__':
    unittest.main()
