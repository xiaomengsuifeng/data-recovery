import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import common, verification
from recovery_core.control import OperationCancelled, TaskControl, task_scope


EMPTY_HASH = hashlib.sha256(b'').hexdigest()


class VerificationCancellationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.exports = self.root / 'exports'
        self.exports.mkdir()
        self.manifest = self.root / 'manifest.json'
        self.control = TaskControl()

    def prepare(self, count=3, *, outputs=False, missing=False):
        targets, results = [], []
        for index in range(count):
            name = f'item-{index}.txt'
            targets.append(dict(original_path='/' + name, size=0, sha256=EMPTY_HASH))
            if outputs:
                if not missing:
                    (self.exports / name).write_bytes(b'')
                results.append(dict(candidate_id=str(index), original_path='/' + name,
                                    observed_path='/' + name, expected_size=0, actual_size=0,
                                    sha256=EMPTY_HASH, saved_path=name, status='exported_unverified'))
        self.manifest.write_text(json.dumps(dict(schema_version=1, files=targets)), encoding='utf-8')
        (self.exports / 'recovery.json').write_text(json.dumps(
            dict(schema_version=1, status='completed', results=results)), encoding='utf-8')

    def test_hash_cancelled_before_read_including_empty_file(self):
        for data in (b'', b'x'):
            path = self.root / 'input.bin'
            path.write_bytes(data)
            opened = []
            original_open = Path.open

            def observe(path, *args, **kwargs):
                opened.append(path)
                return original_open(path, *args, **kwargs)

            self.control.cancelled.set()
            with self.subTest(size=len(data)), patch.object(Path, 'open', new=observe), \
                    task_scope(self.control), self.assertRaises(OperationCancelled):
                common.sha256_file(path)
            self.assertEqual(opened, [])

    def test_hash_cancel_during_empty_read_closes_source(self):
        path = self.root / 'empty.bin'
        path.write_bytes(b'')
        stream = path.open('rb')
        original_read = stream.read

        def read(size):
            data = original_read(size)
            self.control.cancelled.set()
            return data

        with patch.object(Path, 'open', return_value=stream), patch.object(stream, 'read', side_effect=read), \
                task_scope(self.control), self.assertRaises(OperationCancelled):
            common.sha256_file(path)
        self.assertTrue(stream.closed)

    def test_precancelled_empty_and_metadata_only_verification(self):
        for count in (0, 256):
            self.prepare(count)
            self.control.cancelled.set()
            with self.subTest(targets=count), task_scope(self.control), self.assertRaises(OperationCancelled):
                verification.verify(self.exports, self.manifest)

    def test_cancel_during_empty_manifest_load_is_not_reported_as_completed(self):
        self.prepare(0)
        original_load = verification._load_json

        def load(path, label):
            result = original_load(path, label)
            if label == 'manifest':
                self.control.cancelled.set()
            return result

        with patch.object(verification, '_load_json', side_effect=load), task_scope(self.control), \
                self.assertRaises(OperationCancelled):
            verification.verify(self.exports, self.manifest)

    def test_cancel_during_manifest_validation(self):
        self.prepare(256)
        original_key = verification._path_key
        calls = []

        def key(value):
            calls.append(value)
            self.control.cancelled.set()
            return original_key(value)

        with patch.object(verification, '_path_key', side_effect=key), task_scope(self.control), \
                self.assertRaises(OperationCancelled):
            verification.verify(self.exports, self.manifest)
        self.assertEqual(len(calls), 1)

    def test_cancel_during_report_validation(self):
        self.prepare(outputs=True)
        original_digest = verification._digest
        calls = []

        def digest(value, label, **kwargs):
            if label == 'Recovery sha256':
                calls.append(value)
                self.control.cancelled.set()
            return original_digest(value, label, **kwargs)

        with patch.object(verification, '_digest', side_effect=digest), task_scope(self.control), \
                self.assertRaises(OperationCancelled):
            verification.verify(self.exports, self.manifest)
        self.assertEqual(len(calls), 1)

    def test_cancel_after_missing_output_stops_before_next_file(self):
        self.prepare(outputs=True, missing=True)
        original_safe = verification._safe_file
        calls = []

        def safe(root, parts):
            if parts != ('recovery.json',):
                calls.append(parts)
                self.control.cancelled.set()
            return original_safe(root, parts)

        with patch.object(verification, '_safe_file', side_effect=safe), task_scope(self.control), \
                self.assertRaises(OperationCancelled):
            verification.verify(self.exports, self.manifest)
        self.assertEqual(len(calls), 1)

    def test_cancel_after_reading_outputs_before_content_matching(self):
        self.prepare(outputs=True)
        original_key = verification._path_key
        calls = []

        def key(value):
            calls.append(value)
            if len(calls) == 6:  # Three manifest paths, then three read outputs.
                self.control.cancelled.set()
            return original_key(value)

        with patch.object(verification, '_path_key', side_effect=key), task_scope(self.control), \
                self.assertRaises(OperationCancelled):
            verification.verify(self.exports, self.manifest)
        self.assertEqual(len(calls), 6)

    def test_uncancelled_empty_outputs_still_verify_and_inputs_stay_unchanged(self):
        self.prepare(outputs=True)
        before = {path: path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        with task_scope(self.control):
            report = verification.verify(self.exports, self.manifest)
        self.assertTrue(report['all_targets_verified'])
        self.assertEqual(report['verified_output_files'], 3)
        self.assertEqual(before, {path: path.read_bytes() for path in before})


if __name__ == '__main__':
    unittest.main()
