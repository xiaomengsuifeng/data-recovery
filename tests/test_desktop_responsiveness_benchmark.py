import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import unittest

original_path = sys.path[:]
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
try:
    from benchmark_desktop_responsiveness import expected_ids
    QT = True
except ImportError:
    QT = False
finally:
    sys.path[:] = original_path


@unittest.skipUnless(QT, 'Install desktop dependencies')
class ResponsivenessBenchmarkOracleTests(unittest.TestCase):
    def test_reference_order_uses_utf16_casefold_and_stable_ties(self):
        names = ['\ue000.txt', '😀.txt', 'A.txt', 'a.txt', 'Straße.txt', 'STRASSE.txt']
        items = [dict(id=str(index), original_path=f'/恢复目录/第0组/{name}', size=index)
                 for index, name in enumerate(names)]
        self.assertEqual(expected_ids(items), ['2', '3', '4', '5', '1', '0'])
        self.assertEqual(expected_ids(items, descending=True), ['0', '1', '4', '5', '2', '3'])
        self.assertEqual(expected_ids(items, query=' STRASSE ', documents_only=True), ['4', '5'])
        self.assertEqual(expected_ids(items, query='不存在'), [])
        self.assertEqual(expected_ids([]), [])

    def test_size_oracle_preserves_exact_integers_and_document_membership(self):
        items = [dict(id='large', original_path='/第0组/a.txt', size=(1 << 53) + 1),
                 dict(id='small', original_path='/第0组/b.txt', size=1 << 53),
                 dict(id='image', original_path='/第0组/c.JPG', size=0),
                 dict(id='tie', original_path='/第1组/d.txt', size=1 << 53)]
        self.assertEqual(expected_ids(items, 3), ['image', 'small', 'tie', 'large'])
        self.assertEqual(expected_ids(items, 3, True), ['large', 'small', 'tie', 'image'])
        self.assertEqual(expected_ids(items, 3, query='第0组', documents_only=True), ['small', 'large'])


if __name__ == '__main__':
    unittest.main()
