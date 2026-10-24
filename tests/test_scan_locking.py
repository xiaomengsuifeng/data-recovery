from contextlib import ExitStack
from pathlib import Path
import tempfile
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import patch

from recovery_core import common, jpeg, journal, service
from recovery_core.common import RecoveryError, read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_carving import BitmapBackend, make_image
from test_jpeg import minimal_jpeg


class ScanLockingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = make_image(self.root / "test.img", [
            (512, minimal_jpeg()), (2048, minimal_jpeg()),
        ])
        self.output = self.root / "scan"
        self.path = self.output / "scan-progress.json"
        self.backend = BitmapBackend()
        self.enterContext(patch.object(jpeg, "BLOCK", 512))

    def stop_at(self, completed):
        def changed(event):
            if event["phase"] == "jpeg" and event["completed"] >= completed:
                raise OperationCancelled()
        return TaskControl(progress=changed)

    def pause_scan(self):
        with task_scope(self.stop_at(1024)), self.assertRaises(OperationCancelled):
            service.scan(self.image, self.output, backend=self.backend, offset=3, deep_jpeg=True)
        state = read_json(self.path)
        self.assertEqual(state["status"], "paused")
        self.assertEqual(len(state["stages"]["jpeg"]["partial"]["candidates"]), 1)
        return state

    def assert_locked(self):
        with self.assertRaisesRegex(RecoveryError, "另一个窗口"):
            with journal.exclusive_job(self.output):
                pass

    def guarded(self, function, name, calls):
        def call(*args, **kwargs):
            self.assert_locked()
            calls.append(name)
            result = function(*args, **kwargs)
            self.assert_locked()
            return result
        return call

    def test_locked_resume_rejects_before_reading_or_validating(self):
        self.pause_scan()
        previous = self.path.read_bytes()
        with ExitStack() as stack:
            stack.enter_context(journal.exclusive_job(self.output))
            mocks = [stack.enter_context(patch.object(owner, name)) for owner, name in (
                (service, "read_json"), (service, "check_identity"),
                (service, "regular_file"), (service, "validate_geometry"),
                (service, "identify"), (self.backend, "scan"),
                (common, "sha256_file"),
            )]
            with self.assertRaisesRegex(RecoveryError, "另一个窗口"):
                service.resume_scan(self.output, backend=self.backend)
            for mocked in mocks:
                mocked.assert_not_called()
        self.assertEqual(self.path.read_bytes(), previous)

    def test_resume_holds_lock_from_read_through_publication(self):
        self.pause_scan()
        calls = []
        with ExitStack() as stack:
            for owner, name in (
                (service, "read_json"), (service, "check_identity"),
                (service, "validate_geometry"), (service, "identify"),
                (jpeg, "scan_jpeg"), (journal, "atomic_json"),
            ):
                stack.enter_context(patch.object(owner, name, self.guarded(getattr(owner, name), name, calls)))
            stack.enter_context(patch.object(self.backend, "scan", side_effect=AssertionError("metadata repeated")))
            result = service.resume_scan(self.output, backend=self.backend)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(calls[0], "read_json")
        self.assertEqual(calls.count("check_identity"), 2)
        for name in ("validate_geometry", "identify", "scan_jpeg", "atomic_json"):
            self.assertIn(name, calls)
        self.assertEqual(read_json(self.output / "session.json"), result)
        self.assertEqual(read_json(self.path)["status"], "completed")
        with journal.exclusive_job(self.output):
            pass

    def test_scan_holds_lock_through_publication(self):
        calls = []
        with ExitStack() as stack:
            for owner, name in (
                (self.backend, "scan"), (jpeg, "scan_jpeg"),
                (service, "check_identity"), (journal, "atomic_json"),
            ):
                stack.enter_context(patch.object(owner, name, self.guarded(getattr(owner, name), name, calls)))
            result = service.scan(self.image, self.output, backend=self.backend, offset=3, deep_jpeg=True)
        self.assertEqual(result["candidate_count"], 2)
        for name in ("scan", "scan_jpeg", "check_identity", "atomic_json"):
            self.assertIn(name, calls)
        self.assertEqual(read_json(self.output / "session.json"), result)
        self.assertEqual(read_json(self.path)["status"], "completed")
        with journal.exclusive_job(self.output):
            pass

    def test_preflight_errors_release_lock_and_preserve_checkpoint(self):
        self.pause_scan()
        previous = self.path.read_bytes()
        for name in ("read_json", "check_identity", "validate_geometry"):
            with self.subTest(failure=name):
                error = RecoveryError(f"injected {name} failure")
                with patch.object(service, name, side_effect=error), self.assertRaises(RecoveryError) as raised:
                    service.resume_scan(self.output, backend=self.backend)
                self.assertIs(raised.exception, error)
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertFalse((self.output / "session.json").exists())
                with journal.exclusive_job(self.output):
                    pass

    def test_cancelled_identity_check_releases_lock_and_preserves_checkpoint(self):
        self.pause_scan()
        previous = self.path.read_bytes()
        control = TaskControl()
        control.cancelled.set()
        with task_scope(control), patch.object(common, "sha256_file", wraps=common.sha256_file) as source_hash:
            with self.assertRaises(OperationCancelled):
                service.resume_scan(self.output, backend=self.backend)
        source_hash.assert_called_once_with(self.image)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertFalse((self.output / "session.json").exists())
        with journal.exclusive_job(self.output):
            pass

    def test_competing_resume_cannot_replace_paused_progress(self):
        before = self.pause_scan()
        previous = self.path.read_bytes()
        snapshot_read, release_reader = Event(), Event()
        original_read = service.read_json
        captured, outcomes = [], []

        def read_with_gate(path):
            value = original_read(path)
            if current_thread() is worker and path == self.path:
                captured.append(value)
                snapshot_read.set()
                if not release_reader.wait(10):
                    raise AssertionError("Main thread did not release checkpoint reader")
            return value

        def resume_worker():
            try:
                with task_scope(self.stop_at(3072)):
                    service.resume_scan(self.output, backend=self.backend)
            except BaseException as exc:
                outcomes.append(exc)

        worker = Thread(target=resume_worker, daemon=True)
        with patch.object(service, "read_json", side_effect=read_with_gate):
            worker.start()
            try:
                self.assertTrue(snapshot_read.wait(10), "Worker did not reach checkpoint read")
                self.assertEqual(captured, [before])
                with task_scope(self.stop_at(0)), self.assertRaisesRegex(RecoveryError, "另一个窗口"):
                    service.resume_scan(self.output, backend=self.backend)
                self.assertEqual(self.path.read_bytes(), previous)
            finally:
                release_reader.set()
                worker.join(10)
            self.assertFalse(worker.is_alive(), "Resume worker did not finish")
        self.assertEqual(len(outcomes), 1)
        self.assertIsInstance(outcomes[0], OperationCancelled)
        after = read_json(self.path)
        self.assertEqual(after["status"], "paused")
        partial = after["stages"]["jpeg"]["partial"]
        self.assertGreater(partial["cursor"], before["stages"]["jpeg"]["partial"]["cursor"])
        self.assertEqual(len(partial["candidates"]), 2)
        self.assertEqual(partial["checks"], 2)
        with journal.exclusive_job(self.output):
            pass
        with patch.object(self.backend, "scan", side_effect=AssertionError("metadata repeated")):
            result = service.resume_scan(self.output, backend=self.backend)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["jpeg"]["signature_checks"], 2)


if __name__ == "__main__":
    unittest.main()
