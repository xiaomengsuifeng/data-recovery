import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest

try:
    from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt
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

    def test_sort_matches_native_qt_for_unicode_ties_and_sort_settings(self):
        names = ['A', 'a', 'ß', 'ss', 'İ', 'i\u0307', 'Straße', 'STRASSE', '中文',
                 'é', 'e\u0301', '\ud7ff', '\ud800', '\udfff', '\U00010000', '😀', '\ue000', '\uffff']
        sizes = [0, 2, 10, 1024, (1 << 31) - 1]
        items = []
        for extension in ('.txt', '.JPG', '.MP4', '.bin'):
            for index, name in enumerate(names):
                item = candidate(str(len(items)), f'/目录/{names[-index - 1]}/{name}{extension}',
                                 sizes[index % len(sizes)])
                if index % 4 == 0:
                    item['path_evidence'] = 'recycle_metadata'
                elif index % 4 == 1:
                    item.update(recovery_method='ntfs_log', content_status='fragment')
                elif index % 4 == 2:
                    item.update(recovery_method='jpeg_carving', carving={'reconstructed': True})
                items.append(item)
        # Exact duplicate sort values exercise stable tie ordering in every column.
        items.extend(dict(item, id='duplicate-' + item['id']) for item in items[:8])
        model = CandidateModel()
        model.reset(items)
        def source_ids(proxy):
            return [model.items[proxy.mapToSource(proxy.index(row, 0)).row()]['id']
                    for row in range(proxy.rowCount())]

        settings = [
            (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, False),
            (Qt.ItemDataRole.DisplayRole, Qt.CaseSensitivity.CaseSensitive, False),
            (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseInsensitive, False),
            (Qt.ItemDataRole.UserRole, Qt.CaseSensitivity.CaseSensitive, True),
        ]
        for role, case, locale in settings:
            for column in range(model.columnCount()):
                actual, native = CandidateFilter(), QSortFilterProxyModel()
                for proxy in (actual, native):
                    proxy.setSourceModel(model)
                    proxy.setSortRole(role)
                    proxy.setSortCaseSensitivity(case)
                    proxy.setSortLocaleAware(locale)
                for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                    with self.subTest(role=role, case=case, locale=locale, column=column, order=order):
                        actual.sort(column, order)
                        native.sort(column, order)
                        self.assertEqual(source_ids(actual), source_ids(native))
        for row, item in enumerate(items):
            for column in range(model.columnCount()):
                value = model.data(model.index(row, column), Qt.ItemDataRole.UserRole)
                if column == 3:
                    self.assertIsInstance(value, int)
                    self.assertEqual(value, item['size'])
                else:
                    self.assertIsInstance(value, str)
                    self.assertEqual(value, model.data(model.index(row, column)).casefold())

    def test_size_sort_is_exact_across_32_bit_and_53_bit_boundaries(self):
        sizes = [1 << 31, 2, (1 << 53) + 1, 0, 1 << 53, 1 << 62, 1024,
                 (1 << 31) - 1, (1 << 62) - 1, 1 << 53, (1 << 53) - 1]
        model = CandidateModel()
        model.reset([candidate(str(index), '/same.txt', size) for index, size in enumerate(sizes)])
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            with self.subTest(order=order):
                proxy.sort(3, order)
                expected = sorted(range(len(sizes)), key=sizes.__getitem__,
                                  reverse=order == Qt.SortOrder.DescendingOrder)
                self.assertEqual([proxy.mapToSource(proxy.index(row, 3)).row() for row in range(len(sizes))],
                                 expected)
                self.assertEqual([proxy.data(proxy.index(row, 3), Qt.ItemDataRole.UserRole)
                                  for row in range(len(sizes))], [sizes[row] for row in expected])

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
        model.set_checked_rows([0])
        model.reset([])
        self.assertEqual((proxy.rowCount(), model.checked, model.checked_size), (0, set(), 0))
        model.reset([candidate('hidden', '/new.txt', 4), candidate('visible', '/NEW.JPG', 8),
                     candidate('first', '/new-a.JPG', 2)])
        self.assertEqual([proxy.data(proxy.index(row, 1)) for row in range(proxy.rowCount())],
                         ['new-a.JPG', 'NEW.JPG'])
        model.set_checked_rows(proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount()))
        proxy.configure('new', '文档')
        self.assertEqual((proxy.rowCount(), model.checked, model.checked_size), (1, {'visible', 'first'}, 10))
        model.set_checked_rows([proxy.mapToSource(proxy.index(0, 0)).row()])
        proxy.configure('new', '图片')
        model.set_checked_rows([proxy.mapToSource(proxy.index(0, 0)).row()], False)
        self.assertEqual((model.checked, model.checked_size), ({'hidden', 'visible'}, 12))
        model.clear_checked()
        self.assertEqual((model.checked, model.checked_size), (set(), 0))

    def test_reset_copies_candidate_dicts_without_changing_input(self):
        original = candidate('a', '/目录/Photo.JPG', 2)
        model = CandidateModel()
        model.reset([original])
        self.assertEqual(model.items[0], original)
        self.assertIsNot(model.items[0], original)
        original.update(original_path='/elsewhere/changed.txt', size=99, id='changed')
        self.assertEqual(model.data(model.index(0, 1)), 'Photo.JPG')
        self.assertEqual(model.data(model.index(0, 1), Qt.ItemDataRole.UserRole), 'photo.jpg')
        self.assertEqual(model.search_text, ['/目录/photo.jpg'])
        model.set_checked_rows([0])
        self.assertEqual((model.checked, model.checked_size), ({'a'}, 2))

    def test_failed_reset_preserves_rows_caches_selection_and_proxy(self):
        model = CandidateModel()
        model.reset([candidate('a', '/目录/Photo.JPG', 2), candidate('b', '/other.txt', 4)])
        model.set_checked_rows([0, 1])
        proxy = CandidateFilter()
        proxy.setSourceModel(model)
        proxy.sort(1, Qt.SortOrder.DescendingOrder)
        proxy.configure('PHOTO', '图片')
        reset, selected = [], []
        model.modelReset.connect(lambda: reset.append(True))
        model.selection_changed.connect(lambda: selected.append(True))
        cases = [({'id': 'missing-kind'}, KeyError),
                 (candidate('bad', '/bad.txt', None), TypeError),
                 (dict(kind='file', id='missing-path', size=0), KeyError)]
        for malformed, exception in cases:
            with self.subTest(malformed=malformed):
                with self.assertRaises(exception):
                    model.reset([candidate('new', '/new.txt', 8), malformed])
                self.assertEqual([item['id'] for item in model.items], ['a', 'b'])
                self.assertEqual((model.checked, model.checked_size), ({'a', 'b'}, 6))
                self.assertEqual(model.search_text, ['/目录/photo.jpg', '/other.txt'])
                self.assertEqual(proxy.rowCount(), 1)
                self.assertEqual(proxy.data(proxy.index(0, 1)), 'Photo.JPG')
                self.assertEqual(proxy.data(proxy.index(0, 1), Qt.ItemDataRole.UserRole), 'photo.jpg')
                self.assertEqual((reset, selected), ([], []))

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
