import json
import os
import unittest
from unittest.mock import patch
import test_core

from recovery_core import journal
from recovery_core.common import RecoveryError, read_json
from recovery_core.service import resume_scan, scan


class ScanPublicationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_core.ServiceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def assert_resumable(self):
        fixture = self.fixture
        self.assertFalse((fixture.session / "session.json").exists())
        state = read_json(fixture.session / "scan-progress.json")
        self.assertEqual(state["status"], "failed")
        self.assertIn("result", state["stages"]["metadata"])
        self.assertEqual(list(fixture.session.glob(".progress-*.tmp")), [])
        with patch.object(fixture.backend, "scan", side_effect=AssertionError("must reuse completed metadata")):
            result = resume_scan(fixture.session, backend=fixture.backend)
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(read_json(fixture.session / "session.json"), result)
        self.assertEqual(read_json(fixture.session / "scan-progress.json")["status"], "completed")

    def test_interrupted_serialization_leaves_completed_stages_resumable(self):
        original = json.JSONEncoder.iterencode

        def encode(encoder, value, *args, **kwargs):
            if isinstance(value, dict) and value.get("status") == "scanned":
                yield '{"schema_version":1,'
                raise OSError("injected interruption while writing final JSON")
            yield from original(encoder, value, *args, **kwargs)

        with patch.object(json.JSONEncoder, "iterencode", encode), self.assertRaises(OSError):
            scan(self.fixture.image, self.fixture.session, backend=self.fixture.backend)
        self.assert_resumable()

    def test_final_temp_write_failure_keeps_progress(self):
        fdopen = journal.os.fdopen

        class FailedWriter:
            def __init__(self, *args, **kwargs):
                self.stream = fdopen(*args, **kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def write(self, data):
                self.stream.write(data[:16])
                raise OSError("injected full disk during final write")

        self.fail_final_publish("recovery_core.journal.os.fdopen", FailedWriter)

    def test_final_fsync_failure_keeps_progress(self):
        self.fail_final_publish("recovery_core.journal.os.fsync", OSError("injected final fsync failure"))

    def test_final_publication_failure_keeps_progress(self):
        operation = "rename" if os.name == "nt" else "link"
        self.fail_final_publish(f"recovery_core.journal.os.{operation}", OSError("injected publication failure"))

    def fail_final_publish(self, target, effect):
        original = journal.atomic_json

        def publish(path, value, **kwargs):
            if path.name == "session.json":
                with patch(target, side_effect=effect):
                    return original(path, value, **kwargs)
            return original(path, value, **kwargs)

        with patch.object(journal, "atomic_json", publish), self.assertRaises(OSError):
            scan(self.fixture.image, self.fixture.session, backend=self.fixture.backend)
        self.assert_resumable()

    def test_competing_existing_session_is_never_overwritten(self):
        original = journal.atomic_json
        previous = b'{"schema_version":1,"status":"foreign"}\n'

        def publish(path, value, **kwargs):
            if path.name == "session.json":
                path.write_bytes(previous)
            return original(path, value, **kwargs)

        with patch.object(journal, "atomic_json", publish), self.assertRaises(FileExistsError):
            scan(self.fixture.image, self.fixture.session, backend=self.fixture.backend)
        self.assertEqual((self.fixture.session / "session.json").read_bytes(), previous)
        self.assertEqual(list(self.fixture.session.glob(".progress-*.tmp")), [])
        with self.assertRaises(RecoveryError):
            resume_scan(self.fixture.session, backend=self.fixture.backend)
        self.assertEqual((self.fixture.session / "session.json").read_bytes(), previous)

    def test_completed_session_survives_later_checkpoint_failure(self):
        original = journal.atomic_json

        def publish(path, value, **kwargs):
            if path.name == "scan-progress.json" and value["status"] == "completed":
                raise OSError("injected checkpoint failure after publication")
            return original(path, value, **kwargs)

        with patch.object(journal, "atomic_json", publish), self.assertRaises(OSError):
            scan(self.fixture.image, self.fixture.session, backend=self.fixture.backend)
        path = self.fixture.session / "session.json"
        before = path.read_bytes()
        with patch.object(self.fixture.backend, "scan", side_effect=AssertionError("must keep published result")):
            result = resume_scan(self.fixture.session, backend=self.fixture.backend)
        self.assertEqual(result, read_json(path))
        self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
