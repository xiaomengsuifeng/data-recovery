import unittest
import test_core
from unittest.mock import patch

from recovery_core.common import read_json
from recovery_core.control import TaskControl, task_scope
from recovery_core.service import _candidate_id, recover, safe_relative_path, scan
from test_core import FakeBackend, body


class RecoveryPathTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_core.ServiceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def export(self, names):
        fixture = self.fixture
        payloads = {f"{65 + i}-128-1": f"{i:05d}".encode() for i in range(len(names))}
        backend = FakeBackend("".join(body(name, f"{65 + i}-128-1") for i, name in enumerate(names)), payloads)
        before = fixture.image.read_bytes()
        scan(fixture.image, fixture.session, backend=backend)
        result = recover(fixture.session, fixture.destination, backend=backend)
        self.assertEqual(result["exported_unverified_count"], len(names), result["results"])
        self.assertEqual(result["failed_count"], 0)
        paths = [row["saved_path"] for row in result["results"]]
        self.assertEqual(len({path.casefold() for path in paths}), len(names))
        self.assertEqual([(fixture.destination / path).read_bytes() for path in paths], list(payloads.values()))
        self.assertEqual(read_json(fixture.destination / "recovery.json"), result)
        self.assertEqual(fixture.image.read_bytes(), before)
        return paths

    def test_file_before_directory_with_same_name(self):
        paths = self.export(["/a", "/a/b.txt", "/a/c.txt"])
        self.assertTrue(paths[0].startswith("files/a__"))
        self.assertEqual(paths[1:], ["files/a/b.txt", "files/a/c.txt"])

    def test_directory_before_file_with_same_name(self):
        paths = self.export(["/a/b.txt", "/a"])
        self.assertEqual(paths[0], "files/a/b.txt")
        self.assertTrue(paths[1].startswith("files/a__"))

    def test_case_insensitive_directory_conflict(self):
        paths = self.export(["/A", "/a/b.txt"])
        self.assertTrue(paths[0].startswith("files/A__"))
        self.assertEqual(paths[1], "files/a/b.txt")

    def test_nested_files_and_directories_keep_original_directories(self):
        paths = self.export(["/a", "/a/b", "/a/b/c.txt", "/a/d.txt"])
        self.assertTrue(paths[0].startswith("files/a__"))
        self.assertTrue(paths[1].startswith("files/a/b__"))
        self.assertEqual(paths[2:], ["files/a/b/c.txt", "files/a/d.txt"])

    def test_generated_suffix_cannot_alias_a_directory(self):
        identifier = _candidate_id("65-128-1", "/a.txt")
        paths = self.export(["/a.txt", "/a.txt/child", f"/a__{identifier}.txt/other"])
        self.assertEqual(paths[0], f"files/a__{identifier}_2.txt")
        self.assertEqual(paths[1:], ["files/a.txt/child", f"files/a__{identifier}.txt/other"])

    def test_generated_suffix_cannot_alias_an_existing_file(self):
        identifier = _candidate_id("66-128-1", "/a.txt")
        paths = self.export([f"/a__{identifier}.txt", "/a.txt", "/a.txt/child"])
        self.assertEqual(paths[1], f"files/a__{identifier}_2.txt")

    def test_twenty_level_paths_reserve_each_ancestor_without_false_prefix_conflicts(self):
        parent = "/" + "/".join(["d"] * 19)
        names = ["/d", parent, parent + "/file", "/da", "/da/file"]
        paths = self.export(names)
        self.assertTrue(paths[0].startswith("files/d__"))
        self.assertTrue(paths[1].startswith("files" + parent + "__"))
        self.assertEqual(paths[2], "files" + parent + "/file")
        self.assertTrue(paths[3].startswith("files/da__"))
        self.assertEqual(paths[4], "files/da/file")

    def test_similar_directory_prefix_does_not_rename_unrelated_file(self):
        paths = self.export(["/a", "/a-long/b.txt", "/a0/c.txt"])
        self.assertEqual(paths[0], "files/a")

    def test_cancel_during_path_planning_stops_before_any_extraction_and_saves_report(self):
        fixture = self.fixture
        names = [f"/directory-{i}/child/file" for i in range(100)]
        backend = FakeBackend("".join(body(name, f"{65 + i}-128-1") for i, name in enumerate(names)))
        scan(fixture.image, fixture.session, backend=backend)
        control = TaskControl()

        def cancel_after_path(name):
            value = safe_relative_path(name)
            control.cancelled.set()
            return value

        with task_scope(control), patch("recovery_core.service.safe_relative_path", side_effect=cancel_after_path) as convert, \
                patch.object(backend, "extract", side_effect=AssertionError("no partial plan may be exported")):
            report = recover(fixture.session, fixture.destination, backend=backend)
        self.assertEqual(convert.call_count, 1)
        self.assertEqual(report["status"], "cancelled")
        self.assertEqual(report["selected_count"], len(names))
        self.assertEqual(report["processed_count"], 0)
        self.assertEqual(report["results"], [])
        self.assertEqual(report["source_verification"], "not_completed_due_to_cancellation")
        self.assertFalse((fixture.destination / "files").exists())
        self.assertEqual(read_json(fixture.destination / "recovery.json"), report)


if __name__ == "__main__":
    unittest.main()
