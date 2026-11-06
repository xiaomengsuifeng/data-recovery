import copy
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import ntfs_log
from recovery_core.control import OperationCancelled
from test_ntfs_log import sample


def history(number, name, parent=5, parent_sequence=7, *, directory=False, sequence=2, invalid=None):
    return ntfs_log.History(number, sequence, directory, number, number, [],
                            frozenset(((parent | parent_sequence << 48, name),)), invalid=invalid)


def reference_path(state, histories, current):
    """Resolve each ancestor directly from raw evidence, without an index."""
    if len(state.file_names) != 1 or 5 not in current:
        return None
    reference, name = next(iter(state.file_names))
    path, visited = [name], set()
    for _ in range(64):
        key = reference & ((1 << 48) - 1), reference >> 48
        if key == (5, current[5][0]) and current[5][1:3] == (True, True):
            return '/' + '/'.join(reversed(path))
        names = set()
        row = current.get(key[0])
        if row is not None and row[:3] == (key[1], True, True):
            names.update(row[3])
        for parent in histories:
            if (parent.number, parent.sequence) == key and parent.directory and not parent.invalid:
                names.update(parent.file_names)
        if key in visited or len(names) != 1:
            return None
        visited.add(key)
        reference, name = next(iter(names))
        path.append(name)
    return None


class HistoricalPathTests(unittest.TestCase):
    def setUp(self):
        self.current = {5: (7, True, True, frozenset())}

    def test_current_and_historical_directories_preserve_unicode_paths(self):
        self.current[12] = (3, True, True, frozenset(((5 | 7 << 48, '文档'),)))
        parent = history(20, '旧目录', 12, 3, directory=True)
        item = history(30, '证据.txt', 20, 2)
        choices = ntfs_log._directory_choices([parent, item], self.current)
        self.assertEqual(ntfs_log.original_path(item, choices, self.current), '/文档/旧目录/证据.txt')

    def test_missing_ambiguous_reused_or_invalid_parents_stay_unknown(self):
        item = history(30, 'file.txt', 20, 2)
        valid = history(20, 'folder', directory=True)
        cases = [[], [history(20, 'folder', directory=True, sequence=3)],
                 [history(20, 'folder', directory=True, invalid='incomplete')],
                 [history(20, 'folder')], [valid, history(20, 'other', directory=True)],
                 [history(20, 'loop', 20, 2, directory=True)]]
        for parents in cases:
            with self.subTest(parents=parents):
                choices = ntfs_log._directory_choices(parents, self.current)
                before = copy.deepcopy(choices)
                self.assertIsNone(ntfs_log.original_path(item, choices, self.current))
                self.assertEqual(choices, before)
        # Identical independent observations do not introduce ambiguity.
        choices = ntfs_log._directory_choices([valid, copy.deepcopy(valid)], self.current)
        self.assertEqual(ntfs_log.original_path(item, choices, self.current), '/folder/file.txt')

    def test_current_and_history_conflict_is_preserved(self):
        self.current[20] = (2, True, True, frozenset(((5 | 7 << 48, 'current'),)))
        parents = [history(20, 'historical', directory=True)]
        item = history(30, 'file.txt', 20, 2)
        self.assertIsNone(ntfs_log.original_path(item, ntfs_log._directory_choices(parents, self.current), self.current))
        self.current[20] = (2, False, True, self.current[20][3])
        self.assertEqual(ntfs_log.original_path(item, ntfs_log._directory_choices(parents, self.current), self.current),
                         '/historical/file.txt')

    def test_empty_multiple_names_root_flags_and_depth_limit(self):
        item = history(30, 'file.txt')
        for root in ({}, {5: (7, False, True, ())}, {5: (7, True, False, ())}, {5: (8, True, True, ())}):
            self.assertIsNone(ntfs_log.original_path(item, {}, root))
        for names in (frozenset(), frozenset(((5 | 7 << 48, 'a'), (5 | 7 << 48, 'b')))):
            item.file_names = names
            self.assertIsNone(ntfs_log.original_path(item, {}, self.current))
        for depth in (63, 64):
            parents = [history(20 + i, str(i), 5 if i == 0 else 19 + i,
                               7 if i == 0 else 2, directory=True) for i in range(depth)]
            item = history(1000, 'leaf', 19 + depth, 2)
            result = ntfs_log.original_path(item, ntfs_log._directory_choices(parents, self.current), self.current)
            self.assertEqual(result is None, depth == 64)

    def test_random_evidence_matches_direct_parent_resolution(self):
        rng = random.Random(20261106)
        for _ in range(30):
            parents = [history(rng.randrange(10, 35), f'name-{rng.randrange(8)}',
                               rng.choice((5, *range(10, 35))), rng.choice((2, 7)),
                               directory=bool(rng.randrange(2)), invalid=rng.choice((None, None, 'bad')))
                       for _ in range(40)]
            choices = ntfs_log._directory_choices(parents, self.current)
            for number in range(5, 36):
                item = history(100, 'leaf', number, rng.choice((2, 7)))
                self.assertEqual(ntfs_log.original_path(item, choices, self.current),
                                 reference_path(item, parents, self.current))

    def test_index_construction_is_cancellable_in_both_inputs(self):
        for parents, current in (([], {i: (1, True, True, ()) for i in range(600)}),
                                 ([history(i, 'name', directory=True) for i in range(600)], {})):
            with patch.object(ntfs_log, 'checkpoint', side_effect=[None, OperationCancelled()]), \
                    self.assertRaises(OperationCancelled):
                ntfs_log._directory_choices(parents, current)

    def test_scan_reuses_one_index_for_multiple_candidates(self):
        original_histories = ntfs_log.histories

        def expanded(*args):
            states, current = original_histories(*args)
            file = next(state for state in states if not state.directory)
            for index in range(8):
                added = copy.deepcopy(file)
                added.number += 100 + index
                states.append(added)
                current[added.number] = current[file.number]
            return states, current

        with tempfile.TemporaryDirectory() as temporary:
            image, backend, _, _ = sample(Path(temporary))
            with patch.object(ntfs_log, 'histories', side_effect=expanded), \
                    patch.object(ntfs_log, '_directory_choices', wraps=ntfs_log._directory_choices) as build:
                rows, _ = ntfs_log.scan_log(image, 3, 512, backend=backend)
            self.assertEqual(len(rows), 9)
            self.assertEqual({row['original_path'] for row in rows}, {'/Documents/deleted-folder/证据.txt'})
            self.assertEqual(build.call_count, 1)
