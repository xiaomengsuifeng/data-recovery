import copy
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import carving, jpeg, journal, office
from recovery_core.common import read_json
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from test_carving import BitmapBackend, make_image, png
from test_jpeg import minimal_jpeg
from test_office import document


class JournalThrottlingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "progress.json"
        self.state = {"schema_version": 1, "stages": {}}

    def test_first_partial_interval_boundary_and_completed_result(self):
        now = [10.0]
        value = {"cursor": 1, "candidates": [{"warnings": ["safe"]}]}
        with patch.object(journal, "monotonic", side_effect=lambda: now[0]), \
                patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish:
            def operation():
                journal.save_partial(value, min_interval=1)
                self.assertEqual(publish.call_count, 1)
                now[0] = 10.999
                value["cursor"] = 2
                journal.save_partial(value, min_interval=1)
                self.assertEqual(publish.call_count, 1)
                self.assertEqual(journal.partial()["cursor"], 2)
                self.assertEqual(read_json(self.path)["stages"]["png"]["partial"]["cursor"], 1)
                now[0] = 11.0
                value["cursor"] = 3
                journal.save_partial(value, min_interval=1)
                self.assertEqual(publish.call_count, 2)
                self.assertEqual(read_json(self.path)["stages"]["png"]["partial"]["cursor"], 3)
                value["cursor"] = 4
                journal.save_partial(value, min_interval=1)
                self.assertEqual(publish.call_count, 2)
                return {"complete": True}

            self.assertEqual(journal.run_stage(self.state, "png", self.path, operation), {"complete": True})
            self.assertEqual(publish.call_count, 3)
        self.assertEqual(read_json(self.path)["stages"]["png"], {"result": {"complete": True}})
        self.assertIsNone(journal.partial())

    def test_default_calls_publish_every_partial_without_throttling(self):
        with patch.object(journal, "monotonic", return_value=10), \
                patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish:
            def operation():
                for cursor in range(3):
                    journal.save_partial({"cursor": cursor})
                    self.assertEqual(read_json(self.path)["stages"]["metadata"]["partial"], {"cursor": cursor})
                    self.assertEqual(publish.call_count, cursor + 1)
                return []

            journal.run_stage(self.state, "metadata", self.path, operation)
            self.assertEqual(publish.call_count, 4)

    def test_cancel_and_failure_flush_isolated_last_safe_partial(self):
        for failure in (OperationCancelled(), ValueError("scan failed")):
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(journal, "monotonic", return_value=10), \
                    patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish:
                state = {"schema_version": 1, "stages": {}}
                value = {"cursor": 1, "candidates": [{"warnings": ["safe"]}]}

                def operation():
                    journal.save_partial(value, min_interval=1)
                    value["cursor"] = 2
                    journal.save_partial(value, min_interval=1)
                    value["cursor"] = 999
                    value["candidates"][0]["warnings"].append("unsafe next block")
                    returned = journal.partial()
                    returned["candidates"].clear()
                    self.assertEqual(publish.call_count, 1)
                    raise failure

                with self.assertRaises(type(failure)) as raised:
                    journal.run_stage(state, "png", self.path, operation)
                self.assertIs(raised.exception, failure)
                self.assertEqual(publish.call_count, 2)
                self.assertEqual(read_json(self.path)["stages"]["png"], {
                    "partial": {"cursor": 2, "candidates": [{"warnings": ["safe"]}]}})
                self.assertIsNone(journal.partial())

    def test_failed_forced_flush_preserves_disk_and_exposes_both_errors(self):
        cancelled = OperationCancelled()
        disk_failure = OSError("disk full during cancellation")
        publish = journal.atomic_json

        def operation():
            journal.save_partial({"cursor": 1}, min_interval=1)
            journal.save_partial({"cursor": 2}, min_interval=1)
            raise cancelled

        with patch.object(journal, "monotonic", return_value=10), \
                patch.object(journal, "atomic_json") as writes:
            # The first call still performs a real atomic publication.
            writes.side_effect = lambda path, state: publish(path, state) if writes.call_count == 1 else self._raise(disk_failure)
            with self.assertRaises(OSError) as raised:
                journal.run_stage(self.state, "png", self.path, operation)
            self.assertEqual(writes.call_count, 2)
        self.assertIs(raised.exception, disk_failure)
        self.assertIs(raised.exception.__context__, cancelled)
        self.assertEqual(read_json(self.path)["stages"]["png"], {"partial": {"cursor": 1}})
        self.assertEqual(self.state["stages"]["png"], {"partial": {"cursor": 2}})
        self.assertIsNone(journal.partial())

    @staticmethod
    def _raise(failure):
        raise failure

    def test_failed_regular_publication_is_not_retried_on_stage_exit(self):
        now = [10.0]
        failure = OSError("publish failed")
        publish = journal.atomic_json

        def operation():
            journal.save_partial({"cursor": 1}, min_interval=1)
            journal.save_partial({"cursor": 2}, min_interval=1)
            now[0] = 11.0
            journal.save_partial({"cursor": 3}, min_interval=1)

        with patch.object(journal, "monotonic", side_effect=lambda: now[0]), \
                patch.object(journal, "atomic_json") as writes:
            writes.side_effect = lambda path, state: publish(path, state) if writes.call_count == 1 else self._raise(failure)
            with self.assertRaises(OSError) as raised:
                journal.run_stage(self.state, "png", self.path, operation)
            self.assertEqual(writes.call_count, 2)
        self.assertIs(raised.exception, failure)
        self.assertEqual(read_json(self.path)["stages"]["png"], {"partial": {"cursor": 1}})
        self.assertEqual(self.state["stages"]["png"], {"partial": {"cursor": 3}})

    def test_result_snapshot_failure_flushes_last_safe_partial(self):
        failure = TypeError("uncopyable result")

        class Uncopyable:
            def __deepcopy__(self, memo):
                raise failure

        def operation():
            journal.save_partial({"cursor": 1}, min_interval=1)
            journal.save_partial({"cursor": 2}, min_interval=1)
            return Uncopyable()

        with patch.object(journal, "monotonic", return_value=10), \
                patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish, \
                self.assertRaises(TypeError) as raised:
            journal.run_stage(self.state, "png", self.path, operation)
        self.assertIs(raised.exception, failure)
        self.assertEqual(publish.call_count, 2)
        self.assertEqual(read_json(self.path)["stages"]["png"], {"partial": {"cursor": 2}})

    def test_new_stage_and_nested_stage_have_independent_publish_times(self):
        inner = {"schema_version": 1, "stages": {}}
        inner_path = self.root / "inner.json"

        def outer():
            journal.save_partial({"cursor": 1}, min_interval=1)
            journal.run_stage(inner, "jpeg", inner_path,
                              lambda: journal.save_partial({"cursor": 99}, min_interval=1))
            self.assertEqual(journal.partial(), {"cursor": 1})
            journal.save_partial({"cursor": 2}, min_interval=1)
            raise OperationCancelled()

        with patch.object(journal, "monotonic", return_value=10), \
                patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish:
            with self.assertRaises(OperationCancelled):
                journal.run_stage(self.state, "png", self.path, outer)
            self.assertEqual([call.args[0] for call in publish.call_args_list],
                             [self.path, inner_path, inner_path, self.path])
            resumed = read_json(self.path)

            def resume():
                self.assertEqual(journal.partial(), {"cursor": 2})
                journal.save_partial({"cursor": 3}, min_interval=1)
                self.assertEqual(read_json(self.path)["stages"]["png"]["partial"], {"cursor": 3})
                return "done"

            journal.run_stage(resumed, "png", self.path, resume)
            self.assertEqual(publish.call_count, 6)

    def test_disabled_persistence_and_empty_failure_do_not_publish(self):
        def operation():
            journal.save_partial({"cursor": 1}, min_interval=1)
            self.assertIsNone(journal.partial())
            raise OperationCancelled()

        with patch.object(journal, "atomic_json", side_effect=AssertionError("must not publish")):
            with self.assertRaises(OperationCancelled):
                journal.run_stage(self.state, "png", None, operation)
            with self.assertRaises(ValueError):
                journal.run_stage(self.state, "png", self.path, lambda: self._raise(ValueError("no safe block")))
        self.assertEqual(self.state, {"schema_version": 1, "stages": {}})

    def test_real_content_cancel_and_resume_flushes_deferred_blocks_for_each_format(self):
        for stage, phase, module, function, block, payload in (
                ("png", "carving", carving, carving.scan_png, "SCAN_BLOCK", png()),
                ("jpeg", "jpeg", jpeg, jpeg.scan_jpeg, "BLOCK", minimal_jpeg()),
                ("office", "office", office, office.scan_office, "SCAN_BLOCK", document())):
            with self.subTest(stage=stage):
                image = make_image(self.root / f"{stage}.img", [(512, payload), (8192, payload)])
                digest = hashlib.sha256(image.read_bytes()).hexdigest()
                path = self.root / f"{stage}.json"
                state = {"schema_version": 1, "stages": {}}
                backend = BitmapBackend()
                snapshots = []
                control = TaskControl()
                save = journal.save_partial

                def scan():
                    return function(image, 3, 512, backend=backend, max_candidates=4)

                def changed(event):
                    if event["phase"] == phase and event["completed"] >= 4096:
                        control.cancelled.set()

                def save_block(value, **kwargs):
                    self.assertEqual(kwargs, {"min_interval": 1})
                    snapshots.append(copy.deepcopy(value))
                    save(value, **kwargs)

                control.progress = changed
                with patch.object(module, block, 512), patch.object(journal, "monotonic", return_value=10):
                    expected = scan()
                    with patch.object(module, "save_partial", side_effect=save_block), \
                            patch.object(journal, "atomic_json", wraps=journal.atomic_json) as publish, \
                            task_scope(control), self.assertRaises(OperationCancelled):
                        journal.run_stage(state, stage, path, scan)
                    self.assertGreater(len(snapshots), 3)
                    self.assertGreater(snapshots[-1]["cursor"], snapshots[0]["cursor"])
                    self.assertEqual(publish.call_count, 2)
                    saved = read_json(path)
                    self.assertEqual(saved["stages"][stage], {"partial": snapshots[-1]})
                    self.assertEqual(len(saved["stages"][stage]["partial"]["candidates"]), 1)
                    self.assertEqual(journal.run_stage(saved, stage, path, scan), expected)
                self.assertEqual(len(expected[0]), 2)
                self.assertIn("result", read_json(path)["stages"][stage])
                self.assertEqual(hashlib.sha256(image.read_bytes()).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
