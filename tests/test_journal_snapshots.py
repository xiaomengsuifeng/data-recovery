import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from recovery_core import journal
from recovery_core.common import read_json
from recovery_core.control import OperationCancelled


class JournalSnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "progress.json"
        self.state = {"schema_version": 1, "stages": {}}

    def test_partial_input_and_each_return_are_deeply_isolated(self):
        value = {"cursor": 12, "candidates": [{"warnings": ["original"], "extents": [[512, 4]]}]}
        expected = copy.deepcopy(value)

        def operation():
            journal.save_partial(value)
            value["candidates"][0]["warnings"].append("caller changed")
            value["candidates"][0]["extents"][0][1] = 99
            observed = journal.partial()
            self.assertEqual(observed, expected)
            observed["candidates"][0]["warnings"].clear()
            observed["candidates"].append({})
            self.assertEqual(journal.partial(), expected)
            self.assertEqual(self.state["stages"]["jpeg"]["partial"], expected)
            self.assertEqual(read_json(self.path)["stages"]["jpeg"]["partial"], expected)
            raise OperationCancelled()

        with self.assertRaises(OperationCancelled):
            journal.run_stage(self.state, "jpeg", self.path, operation)
        self.assertIsNone(journal.partial())
        self.assertEqual(self.state["stages"]["jpeg"]["partial"], expected)

    def test_new_result_and_cache_hits_are_isolated_from_stage_storage(self):
        value = ([{"warnings": ["original"], "extents": [[512, 4]]}], {"warnings": ["summary"]})
        expected = copy.deepcopy(value)
        result = journal.run_stage(self.state, "jpeg", self.path, lambda: value)
        self.assertIs(result, value)
        result[0][0]["warnings"].append("changed result")
        result[1]["warnings"].clear()

        def repeated():
            self.fail("A completed stage must not run again")

        with patch.object(journal, "atomic_json", side_effect=AssertionError("cache hit must not publish")):
            cached = journal.run_stage(self.state, "jpeg", self.path, repeated)
            self.assertIsInstance(cached, tuple)
            self.assertEqual(cached, expected)
            cached[0][0]["extents"][0][1] = 99
            cached[1]["warnings"].append("changed cache return")
            self.assertEqual(journal.run_stage(self.state, "jpeg", self.path, repeated), expected)
        self.assertEqual(self.state["stages"]["jpeg"]["result"], expected)

    def test_nested_stage_and_disabled_persistence_restore_outer_context(self):
        inner_state = {"schema_version": 1, "stages": {}}
        disabled_state = {"schema_version": 1, "stages": {}}
        failure = ValueError("inner operation failed")

        def inner():
            self.assertIsNone(journal.partial())
            journal.save_partial({"cursor": 20})
            raise failure

        def disabled():
            self.assertIsNone(journal.partial())
            journal.save_partial({"cursor": 99})
            self.assertIsNone(journal.partial())
            return {"complete": [True]}

        def outer():
            journal.save_partial({"cursor": 10})
            with self.assertRaises(ValueError) as raised:
                journal.run_stage(inner_state, "inner", self.root / "inner.json", inner)
            self.assertIs(raised.exception, failure)
            self.assertEqual(journal.partial(), {"cursor": 10})
            with patch.object(journal, "atomic_json", side_effect=AssertionError("path=None must not publish")):
                self.assertEqual(journal.run_stage(disabled_state, "disabled", None, disabled),
                                 {"complete": [True]})
            self.assertNotIn("partial", disabled_state["stages"]["disabled"])
            self.assertEqual(journal.partial(), {"cursor": 10})
            journal.save_partial({"cursor": 11})
            return "outer completed"

        self.assertEqual(journal.run_stage(self.state, "outer", self.path, outer), "outer completed")
        self.assertIsNone(journal.partial())
        self.assertEqual(read_json(self.root / "inner.json")["stages"]["inner"], {"partial": {"cursor": 20}})
        journal.save_partial({"outside": True})
        self.assertEqual(read_json(self.path)["stages"]["outer"], {"result": "outer completed"})

    def test_partial_publication_failure_keeps_new_memory_and_old_disk_then_recovers(self):
        for operation in ("fsync", "replace"):
            with self.subTest(operation=operation):
                state = {"schema_version": 1, "stages": {"jpeg": {"partial": {"cursor": 1}}}}
                journal.atomic_json(self.path, state)
                previous = self.path.read_bytes()
                value = {"cursor": 2, "candidates": [{"warnings": ["saved"]}]}
                expected = copy.deepcopy(value)
                failure = OSError("injected " + operation)
                with patch.object(journal.os, operation, side_effect=failure), self.assertRaises(OSError) as raised:
                    journal.run_stage(state, "jpeg", self.path, lambda: journal.save_partial(value))
                self.assertIs(raised.exception, failure)
                self.assertIsNone(journal.partial())
                value["candidates"][0]["warnings"].append("unsaved mutation")
                self.assertEqual(state["stages"]["jpeg"], {"partial": expected})
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(list(self.root.glob(".progress-*.tmp")), [])

                def resume():
                    self.assertEqual(journal.partial(), expected)
                    journal.save_partial({"cursor": 3})
                    return {"complete": [True]}

                journal.run_stage(state, "jpeg", self.path, resume)
                self.assertEqual(read_json(self.path), state)
                self.assertEqual(state["stages"]["jpeg"], {"result": {"complete": [True]}})

    def test_result_publication_failure_keeps_completed_memory_for_later_save(self):
        for operation in ("fsync", "replace"):
            with self.subTest(operation=operation):
                state = {"schema_version": 1, "stages": {"jpeg": {"partial": {"cursor": 1}}}}
                journal.atomic_json(self.path, state)
                previous = self.path.read_bytes()
                value = {"candidates": [{"warnings": ["complete"]}]}
                expected = copy.deepcopy(value)
                failure = OSError("injected " + operation)
                with patch.object(journal.os, operation, side_effect=failure), self.assertRaises(OSError) as raised:
                    journal.run_stage(state, "jpeg", self.path, lambda: value)
                self.assertIs(raised.exception, failure)
                self.assertIsNone(journal.partial())
                value["candidates"].clear()
                self.assertEqual(state["stages"]["jpeg"], {"result": expected})
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(list(self.root.glob(".progress-*.tmp")), [])
                with patch.object(journal, "atomic_json", side_effect=AssertionError("cache hit must not publish")):
                    cached = journal.run_stage(state, "jpeg", self.path, lambda: self.fail("stage repeated"))
                self.assertEqual(cached, expected)
                journal.atomic_json(self.path, state)
                self.assertEqual(read_json(self.path), state)

    def test_scan_aggregation_does_not_pollute_completed_stage_snapshots(self):
        from recovery_core.service import scan
        from recovery_core.tsk import parse_body
        from test_carving import BitmapBackend, make_image, png
        from test_core import body
        from test_jpeg import minimal_jpeg

        image = make_image(self.root / "source.img", [(512, png()), (2048, minimal_jpeg())])
        backend = BitmapBackend()
        metadata, _ = parse_body(body())
        backend.scan = lambda *args: (metadata, ["metadata warning"])
        completed = []
        original_publish = journal.atomic_json

        def publish(path, value, **kwargs):
            if path.name == "scan-progress.json" and value["status"] == "completed":
                completed.append(value)
            return original_publish(path, value, **kwargs)

        with patch.object(journal, "atomic_json", side_effect=publish):
            report = scan(image, self.root / "scan", backend=backend, offset=3, deep_png=True, deep_jpeg=True)
        state, = completed
        stages = state["stages"]
        self.assertEqual(report["candidate_count"], 3)
        self.assertEqual(len(stages["metadata"]["result"][0]), 1)
        self.assertEqual(stages["metadata"]["result"][1], ["metadata warning"])
        for stage in ("png", "jpeg"):
            self.assertEqual(len(stages[stage]["result"][0]), 1)
            self.assertNotIn("id", stages[stage]["result"][0][0])
        before = copy.deepcopy(stages)
        report["candidates"][1]["warnings"].append("caller changed")
        report["candidates"][2]["carving"]["sha256"] = "caller changed"
        report["warnings"].clear()
        self.assertEqual(stages, before)

    def test_snapshot_preserves_aliases_and_cycles_across_dict_list_and_tuple(self):
        shared = ["中文", 12, 1.5, True, None]
        value = {"list": shared, "tuple": (shared,)}
        value["self"] = value
        shared.append(value)
        for clone in (copy.deepcopy(value), journal._snapshot(value)):
            self.assertIsNot(clone, value)
            self.assertIsNot(clone["list"], shared)
            self.assertIs(clone["self"], clone)
            self.assertIs(clone["list"][-1], clone)
            self.assertIs(clone["tuple"][0], clone["list"])
            self.assertIsInstance(clone["tuple"], tuple)
            self.assertEqual(clone["list"][:-1], shared[:-1])
        bridge = []
        recursive_tuple = (bridge,)
        bridge.append(recursive_tuple)
        for clone in (copy.deepcopy(recursive_tuple), journal._snapshot(recursive_tuple)):
            self.assertIsNot(clone, recursive_tuple)
            self.assertIs(clone[0][0], clone)

    def test_snapshot_fallback_preserves_custom_types_and_shared_memo(self):
        class TaggedList(list):
            pass

        class Custom:
            def __init__(self, payload):
                self.payload = payload

            def __deepcopy__(self, memo):
                result = type(self)(None)
                memo[id(self)] = result
                result.payload = copy.deepcopy(self.payload, memo)
                return result

        shared = [{"warnings": ["original"]}]
        tagged = TaggedList(shared)
        tagged.details = shared
        custom = Custom(shared)
        for pairs in ((('custom', custom), ('shared', shared), ('tagged', tagged)),
                      (('shared', shared), ('tagged', tagged), ('custom', custom))):
            value = dict(pairs)
            for clone in (copy.deepcopy(value), journal._snapshot(value)):
                self.assertIsInstance(clone["custom"], Custom)
                self.assertIsInstance(clone["tagged"], TaggedList)
                self.assertIsNot(clone["shared"], shared)
                self.assertIs(clone["custom"].payload, clone["shared"])
                self.assertIs(clone["tagged"].details, clone["shared"])
                self.assertIs(clone["tagged"][0], clone["shared"][0])
                clone["shared"][0]["warnings"].append("clone mutation")
        self.assertEqual(shared, [{"warnings": ["original"]}])

    def test_snapshot_failure_preserves_old_state_and_original_exception(self):
        failure = TypeError("cannot copy this value")

        class Uncopyable:
            def __deepcopy__(self, memo):
                raise failure

        for phase in ("partial", "result"):
            with self.subTest(phase=phase):
                state = {"schema_version": 1, "stages": {"jpeg": {"partial": {"cursor": 1}}}}
                journal.atomic_json(self.path, state)
                previous = self.path.read_bytes()
                value = {"nested": [Uncopyable()]}

                def operation():
                    if phase == "partial":
                        journal.save_partial(value)
                    return value

                with self.assertRaises(TypeError) as raised:
                    journal.run_stage(state, "jpeg", self.path, operation)
                self.assertIs(raised.exception, failure)
                self.assertEqual(state["stages"]["jpeg"], {"partial": {"cursor": 1}})
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(list(self.root.glob(".progress-*.tmp")), [])
                self.assertIsNone(journal.partial())


if __name__ == "__main__":
    unittest.main()
