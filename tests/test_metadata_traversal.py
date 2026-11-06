"""Full metadata traversal using synthetic body output, without reading a source."""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.tsk import Tsk, parse_body


def entry(name, inode, *, mode="r/rrwxrwxrwx", size=1, suffix=" (deleted)"):
    return f"0|{name}{suffix}|{inode}|{mode}|0|0|{size}|1|2|3|4\n"


def directory(name, inode, *, suffix=" (deleted)", mode="d/drwxrwxrwx"):
    return entry(name, inode, mode=mode, size=4096, suffix=suffix)


class MetadataTraversalTests(unittest.TestCase):
    def backend(self):
        backend = Tsk.__new__(Tsk)
        backend.exfat_directory_only = False
        backend.executables = {"fls": "unused-fls"}
        backend.timeout = 3
        return backend

    def scan(self, listings, *, saved=None, calls=None, snapshots=None, backend=None,
             filesystem="exfat", image="fixture.img", save_hook=None):
        calls = [] if calls is None else calls
        backend = self.backend() if backend is None else backend

        def output(command, stream, *, limit, timeout):
            calls.append(command)
            source_index = command.index("-m") + 2
            self.assertEqual(command[source_index], image)
            self.assertEqual(command[:9], ["unused-fls", "-i", "raw", "-f", filesystem,
                                          "-b", "512", "-o", "3"])
            self.assertEqual(timeout, 3)
            if source_index == len(command) - 1:
                key = None
                self.assertEqual(command[9:source_index], ["-r", "-d", "-m", "/"])
                self.assertEqual(limit, 64 * 1024 * 1024)
            else:
                key = command[-1]
                self.assertEqual(len(command), source_index + 2)
                for flag in ("-r", "-d", "-D", "-F"):
                    self.assertNotIn(flag, command)
                self.assertEqual(limit, 32 * 1024 * 1024)
            value = listings[key]
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                value = value()
            stream.write(value.encode("utf-8"))

        def save(value, *, min_interval):
            self.assertEqual(min_interval, 1)
            if save_hook is not None:
                save_hook(value)
            if snapshots is not None:
                snapshots.append(copy.deepcopy(value))

        with patch("recovery_core.tsk.identify", return_value=filesystem), \
                patch("recovery_core.tsk._output_encoding", return_value="utf-8"), \
                patch("recovery_core.tsk.run_bounded", side_effect=output), \
                patch("recovery_core.tsk.partial", return_value=copy.deepcopy(saved)), \
                patch("recovery_core.tsk.save_partial", side_effect=save):
            rows, warnings = backend.scan(Path(image), 3, 512)
        return rows, warnings, calls, backend.traversal_summary

    def assert_summary(self, summary, *, discovered, visited, failed=0, pending=0,
                       budget=False, root_completed=True):
        self.assertEqual(summary, {
            "strategy": "full_metadata", "root_listing_completed": root_completed,
            "directories_discovered": discovered, "directories_visited": visited,
            "directories_failed": failed, "directories_pending": pending,
            "budget_reached": budget,
            "complete": root_completed and not pending and not failed and not budget,
        })

    def test_single_combined_root_and_more_than_2000_directories_reach_last_file(self):
        count = 2001
        listings = {None: "".join(directory(f"/deleted-{i}", i) for i in range(10, 10 + count))}
        listings.update({str(i): "" for i in range(10, 10 + count)})
        listings[str(count + 9)] = entry(f"/deleted-{count + 9}/last.txt", 9000)
        rows, warnings, calls, summary = self.scan(listings)
        self.assertEqual([r["original_path"] for r in rows], [f"/deleted-{count + 9}/last.txt"])
        self.assertEqual(warnings, [])
        self.assertEqual(len(calls), count + 1)
        self.assertEqual(sum("-r" in call for call in calls), 1)
        self.assert_summary(summary, discovered=count, visited=count)

    def test_allocated_directory_connects_deleted_parent_to_deleted_children(self):
        rows, warnings, calls, summary = self.scan({
            None: directory("/deleted", 10),
            "10": directory("/deleted/分配目录", 11, suffix="")
                  + entry("/deleted/live.txt", 20, suffix=""),
            "11": entry("/deleted/分配目录/中文|空.txt", 21, size=0),
        })
        self.assertEqual([(r["original_path"], r["size"]) for r in rows],
                         [("/deleted/分配目录/中文|空.txt", 0)])
        self.assertEqual([c[c.index("-m") + 1] for c in calls], ["/", "/deleted/", "/deleted/分配目录/"])
        self.assertEqual(warnings, [])
        self.assert_summary(summary, discovered=2, visited=2)

    def test_real_orphan_directory_is_followed_but_virtual_and_unsafe_entries_are_not(self):
        root = entry("/$OrphanFiles", 999, mode="V/V---------", suffix="")
        root += directory("/$OrphanFiles/OrphanFile-10", 10, mode="-/drwxrwxrwx")
        for path, inode, mode, suffix in (
            ("/reallocated", "11", "d/drwxrwxrwx", " (deleted-realloc)"),
            ("/.", "12", "d/drwxrwxrwx", ""),
            ("/../escape", "13", "d/drwxrwxrwx", " (deleted)"),
            ("/control\tname", "14", "d/drwxrwxrwx", ""),
            ("/stream:name", "15", "d/drwxrwxrwx", ""),
            ("/back\\slash", "16", "d/drwxrwxrwx", ""),
            ("relative", "17", "d/drwxrwxrwx", ""),
            ("/contradictory", "18", "r/drwxrwxrwx", " (deleted)"),
            ("/wrong-inode", "19-144-1", "d/drwxrwxrwx", " (deleted)"),
            ("/overflow-inode", "9" * 21, "d/drwxrwxrwx", " (deleted)"),
        ):
            root += directory(path, inode, mode=mode, suffix=suffix)
        rows, warnings, calls, summary = self.scan({
            None: root, "10": entry("/$OrphanFiles/OrphanFile-10/file.txt", 30),
        })
        self.assertEqual([c[-1] for c in calls], ["fixture.img", "10"])
        self.assertEqual([r["original_path"] for r in rows], ["/$OrphanFiles/OrphanFile-10/file.txt"])
        self.assertTrue(any("reallocated" in w for w in warnings))
        self.assertTrue(any("unsafe" in w for w in warnings))
        self.assert_summary(summary, discovered=1, visited=1)

    def test_directory_aliases_and_cycles_keep_first_path_without_dropping_file_aliases(self):
        root = directory("/first", 10) + directory("/later", 10)
        root += entry("/one.txt", 30) + entry("/two.txt", 30) + entry("/one.txt", 30)
        rows, warnings, calls, summary = self.scan({
            None: root,
            "10": directory("/first/back", 10) + directory("/first/child", 11)
                  + entry("/first/file.txt", 31),
            "11": directory("/first/child/back", 10) + entry("/first/file.txt", 31),
        })
        self.assertEqual([c[-1] for c in calls], ["fixture.img", "10", "11"])
        self.assertEqual([c[c.index("-m") + 1] for c in calls], ["/", "/first/", "/first/child/"])
        self.assertEqual([r["original_path"] for r in rows], ["/one.txt", "/two.txt", "/first/file.txt"])
        self.assertEqual(warnings, [])
        self.assert_summary(summary, discovered=2, visited=2)

    def test_ntfs_index_attributes_use_base_directory_inode_and_preserve_data_attribute(self):
        rows, warnings, calls, summary = self.scan({
            None: directory("/deleted", "10-144-1"),
            "10": directory("/deleted/allocated", "11-144-2", suffix=""),
            "11": entry("/deleted/allocated/file.txt", "30-128-3"),
        }, filesystem="ntfs")
        self.assertEqual([c[-1] for c in calls], ["fixture.img", "10", "11"])
        self.assertEqual(rows[0]["inode"], "30-128-3")
        self.assertEqual(warnings, [])
        self.assert_summary(summary, discovered=2, visited=2)

    def test_empty_root_is_complete_and_live_source_does_not_write_checkpoint(self):
        for image in ("fixture.img", r"\\.\Z:"):
            snapshots = []
            with self.subTest(image=image):
                rows, warnings, calls, summary = self.scan({None: ""}, image=image, snapshots=snapshots)
                self.assertEqual((rows, warnings), ([], []))
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(snapshots), int(image == "fixture.img"))
                self.assert_summary(summary, discovered=0, visited=0)

    def test_root_command_or_malformed_body_failure_is_fatal_without_completed_checkpoint(self):
        for failure in (RecoveryError("injected root failure"), OSError("injected root I/O"),
                        entry("/valid.txt", 30) + "broken body"):
            backend, snapshots = self.backend(), []
            with self.subTest(failure=failure), self.assertRaises((RecoveryError, OSError)):
                self.scan({None: failure}, backend=backend, snapshots=snapshots)
            self.assertEqual(snapshots, [])
            self.assertIsNone(backend.traversal_summary)

    def test_child_command_or_malformed_body_failure_preserves_other_candidates(self):
        for failure in (RecoveryError("injected child failure"), OSError("injected child I/O"), "broken body"):
            with self.subTest(failure=failure):
                rows, warnings, calls, summary = self.scan({
                    None: entry("/root.txt", 30) + directory("/bad", 10) + directory("/good", 11),
                    "10": failure, "11": entry("/good/file.txt", 31),
                })
                self.assertEqual([r["original_path"] for r in rows], ["/root.txt", "/good/file.txt"])
                self.assertEqual([c[-1] for c in calls], ["fixture.img", "10", "11"])
                self.assertEqual(len(warnings), 1)
                self.assertIn("Deleted directory 10 could not be fully traversed:", warnings[0])
                self.assert_summary(summary, discovered=2, visited=2, failed=1)

    def test_cancellation_before_root_during_root_and_child_propagates(self):
        for phase in ("before", "root", "child"):
            control, calls, snapshots, backend = TaskControl(), [], [], self.backend()
            listings = {None: directory("/child", 10), "10": OperationCancelled()}
            if phase == "before":
                control.cancelled.set()
            elif phase == "root":
                def cancel():
                    control.cancelled.set()
                    return directory("/child", 10)
                listings[None] = cancel
            with self.subTest(phase=phase), task_scope(control), self.assertRaises(OperationCancelled):
                self.scan(listings, calls=calls, snapshots=snapshots, backend=backend)
            self.assertEqual(len(calls), {"before": 0, "root": 1, "child": 2}[phase])
            self.assertIsNone(backend.traversal_summary)
            if phase == "child":
                self.assertEqual(snapshots[-1]["visited"], [])
                self.assertEqual(snapshots[-1]["queue"], [["10", "/child"]])
                self.assertEqual(snapshots[-1]["failed"], 0)
            else:
                self.assertEqual(snapshots, [])

    def test_cancelled_child_is_retried_from_saved_queue_without_repeating_root(self):
        snapshots = []
        with self.assertRaises(OperationCancelled):
            self.scan({None: directory("/first", 10) + directory("/second", 11),
                       "10": entry("/first/file.txt", 30), "11": OperationCancelled()}, snapshots=snapshots)
        self.assertEqual(snapshots[-1]["visited"], ["10"])
        rows, warnings, calls, summary = self.scan({"11": entry("/second/file.txt", 31)}, saved=snapshots[-1])
        self.assertEqual([c[-1] for c in calls], ["11"])
        self.assertEqual([r["original_path"] for r in rows], ["/first/file.txt", "/second/file.txt"])
        self.assertEqual(warnings, [])
        self.assert_summary(summary, discovered=2, visited=2)

    def test_directory_budget_counts_unique_visited_and_pending_and_accepts_exact_limit(self):
        with patch("recovery_core.tsk.METADATA_DIRECTORY_LIMIT", 2):
            rows, warnings, calls, summary = self.scan({
                None: directory("/one", 10) + directory("/alias", 10),
                "10": directory("/one/two", 11) + directory("/one/back", 10),
                "11": entry("/one/two/file.txt", 30) + directory("/one/two/back", 10),
            })
        self.assertEqual(len(rows), 1)
        self.assertEqual(warnings, [])
        self.assertEqual(len(calls), 3)
        self.assert_summary(summary, discovered=2, visited=2)

    def test_directory_budget_overflow_reports_retained_pending_work(self):
        for phase in ("root", "child", "after_visited"):
            listings = {None: entry("/root.txt", 30) + directory("/one", 10)}
            if phase == "root":
                listings[None] += directory("/two", 11)
            else:
                listings["10"] = directory("/one/two", 11)
            limit = 2 if phase == "after_visited" else 1
            if phase == "after_visited":
                listings["11"] = directory("/one/two/three", 12)
            with self.subTest(phase=phase), patch("recovery_core.tsk.METADATA_DIRECTORY_LIMIT", limit):
                rows, warnings, calls, summary = self.scan(listings)
                self.assertEqual([r["original_path"] for r in rows], ["/root.txt"])
                self.assertTrue(any("budget" in w and "unvisited" in w for w in warnings))
                self.assertEqual(len(calls), {"root": 1, "child": 2, "after_visited": 3}[phase])
                self.assert_summary(summary, discovered=limit, visited=limit - 1, pending=1,
                                    budget=True, root_completed=phase != "root")

    def test_candidate_budget_counts_inode_and_path_uniqueness_and_reports_overflow(self):
        for overflow in (False, True):
            listings = {None: entry("/one.txt", 30) * 2 + directory("/child", 10),
                        "10": entry("/one.txt", 30)}
            if overflow:
                listings["10"] += entry("/other-path.txt", 30)
            with self.subTest(overflow=overflow), patch("recovery_core.tsk.METADATA_CANDIDATE_LIMIT", 1):
                rows, warnings, _, summary = self.scan(listings)
                self.assertEqual([r["original_path"] for r in rows], ["/one.txt"])
                self.assertEqual(any("Candidate limit" in w for w in warnings), overflow)
                self.assert_summary(summary, discovered=1, visited=int(not overflow),
                                    pending=int(overflow), budget=overflow)

    def test_old_checkpoint_with_more_than_2000_completed_directories_resumes_tail(self):
        saved = {"candidates": parse_body(entry("/earlier.txt", 9000), "exfat")[0],
                 "warnings": [], "visited": [str(i) for i in range(10, 2011)],
                 "queue": [["10", "/already-complete"], ["2011", "/tail"], ["2011", "/alias"]]}
        rows, warnings, calls, summary = self.scan({"2011": entry("/tail/file.txt", 9001)}, saved=saved)
        self.assertEqual([c[-1] for c in calls], ["2011"])
        self.assertEqual(calls[0][calls[0].index("-m") + 1], "/tail/")
        self.assertEqual([r["original_path"] for r in rows], ["/earlier.txt", "/tail/file.txt"])
        self.assertEqual(warnings, [])
        self.assert_summary(summary, discovered=2002, visited=2002)

    def test_old_checkpoint_retains_prior_failure_in_completion_summary(self):
        warning = "Deleted directory 10 could not be fully traversed: injected failure"
        for explicit_failed in (False, True):
            saved = {"candidates": [], "warnings": [warning], "visited": ["10"], "queue": [["11", "/tail"]]}
            if explicit_failed:
                saved["failed"] = 1
            with self.subTest(explicit_failed=explicit_failed):
                rows, warnings, _, summary = self.scan({"11": entry("/tail/file.txt", 30)}, saved=saved)
                self.assertEqual(len(rows), 1)
                self.assertEqual(warnings, [warning])
                self.assert_summary(summary, discovered=2, visited=2, failed=1)

    def test_budget_stop_then_final_progress_cancellation_remains_incomplete_after_resume(self):
        for phase in ("root_candidates", "root_directories", "child_candidates", "child_directories"):
            snapshots, backend = [], self.backend()
            if phase == "root_candidates":
                listings = {None: entry("/one.txt", 30) + entry("/two.txt", 31)}
            elif phase == "root_directories":
                listings = {None: directory("/one", 10) + directory("/two", 11)}
            else:
                child = entry("/one.txt", 30) + entry("/two.txt", 31) if phase == "child_candidates" \
                    else directory("/one/two", 11)
                listings = {None: directory("/one", 10), "10": child}

            def cancel_final_progress(phase, completed=0, total=0, message=""):
                if phase == "directories" and message == "目录遍历存在未完成范围":
                    raise OperationCancelled()

            with self.subTest(phase=phase), \
                    patch("recovery_core.tsk.METADATA_CANDIDATE_LIMIT", 1), \
                    patch("recovery_core.tsk.METADATA_DIRECTORY_LIMIT", 1):
                with patch("recovery_core.tsk.progress", side_effect=cancel_final_progress), \
                        self.assertRaises(OperationCancelled):
                    self.scan(listings, snapshots=snapshots, backend=backend)
                saved = snapshots[-1]
                self.assertIs(saved.get("budget_reached"), True)
                self.assertIs(saved.get("root_listing_completed"), phase.startswith("child"))
                rows, warnings, calls, summary = self.scan({}, saved=saved)
                self.assertEqual(rows, saved["candidates"])
                self.assertEqual(warnings, saved["warnings"])
                self.assertEqual(calls, [])
                self.assertEqual(summary, backend.traversal_summary)
                self.assertFalse(summary["complete"])

    def test_legacy_budget_warnings_cannot_resume_as_complete(self):
        warnings = (
            "Deleted directory traversal reached its 2,000-record limit; some paths remain unvisited.",
            "Candidate limit reached during directory traversal.",
            "Directory traversal reached its 100,000-unique-record budget; some paths remain unvisited.",
            "Candidate limit reached during directory traversal; some records remain unprocessed.",
        )
        for warning in warnings:
            for with_failed in (False, True):
                saved = {"candidates": [], "warnings": [warning], "queue": [], "visited": []}
                if with_failed:
                    saved["failed"] = 0
                with self.subTest(warning=warning, with_failed=with_failed):
                    snapshots = []
                    rows, notices, calls, summary = self.scan({}, saved=saved, snapshots=snapshots)
                    self.assertEqual((rows, notices, calls), ([], [warning], []))
                    self.assert_summary(summary, discovered=0, visited=0, budget=True, root_completed=False)
                    self.assertIs(snapshots[-1].get("budget_reached"), True)
                    self.assertIs(snapshots[-1].get("root_listing_completed"), False)

    def test_budget_checkpoint_write_failure_propagates_without_completing_directory(self):
        for error in (OSError("injected write failure"), RecoveryError("injected checkpoint failure")):
            backend, snapshots = self.backend(), []

            def fail_budget_save(value):
                if value.get("budget_reached"):
                    raise error

            with self.subTest(error=error), patch("recovery_core.tsk.METADATA_CANDIDATE_LIMIT", 1), \
                    self.assertRaises(type(error)) as caught:
                self.scan({None: directory("/one", 10),
                           "10": entry("/one/first.txt", 30) + entry("/one/second.txt", 31)},
                          backend=backend, snapshots=snapshots, save_hook=fail_budget_save)
            self.assertIs(caught.exception, error)
            self.assertIsNone(backend.traversal_summary)
            self.assertEqual(len(snapshots), 1)
            self.assertEqual(snapshots[0]["visited"], [])
            self.assertEqual(snapshots[0]["queue"], [["10", "/one"]])
            self.assertEqual(snapshots[0]["failed"], 0)

    def test_invalid_new_checkpoint_state_is_rejected_before_starting_tsk(self):
        valid = {"candidates": [], "warnings": [], "visited": [], "queue": [], "failed": 0,
                 "budget_reached": False, "root_listing_completed": True}
        malformed = []
        for field in ("failed", "budget_reached", "root_listing_completed"):
            malformed.append({key: value for key, value in valid.items() if key != field})
        for field in ("budget_reached", "root_listing_completed"):
            for value in (None, 0, 1, "false", [], {}):
                malformed.append(dict(valid, **{field: value}))
        malformed.append(dict(valid, root_listing_completed=False))
        malformed.append(dict(valid, warnings=["Candidate limit reached during directory traversal."]))
        for saved in malformed:
            calls = []
            with self.subTest(saved=saved), self.assertRaises(RecoveryError):
                self.scan({}, saved=saved, calls=calls)
            self.assertEqual(calls, [])

    def test_malformed_saved_state_is_rejected_before_starting_tsk(self):
        valid = {"candidates": [], "warnings": [], "visited": [], "queue": []}
        malformed = [[], {}, dict(valid, extra=True)]
        for key, values in {
            "candidates": (None, {}, [{"inode": "30", "observed_path": "/x", "size": True, "kind": "file"}]),
            "warnings": (None, [False]), "visited": (None, [10], ["10-144-1"]),
            "queue": (None, [["10"]], [[10, "/x"]], [["10", "relative"]], [["10", "/../escape"]]),
            "failed": (True, -1, 1),
        }.items():
            malformed.extend(dict(valid, **{key: value}) for value in values)
        for saved in malformed:
            calls = []
            with self.subTest(saved=saved), self.assertRaises(RecoveryError):
                self.scan({}, saved=saved, calls=calls)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
