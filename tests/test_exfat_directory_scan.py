"""Exercise the optional live exFAT scope without opening any device."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.tsk import Tsk


def entry(name, inode, *, mode="r/rrwxrwxrwx", size=1, suffix=" (deleted)"):
    return f"0|{name}{suffix}|{inode}|{mode}|0|0|{size}|1|2|3|4\n"


def directory(name, inode, *, suffix=""):
    return entry(name, inode, mode="d/drwxrwxrwx", size=4096, suffix=suffix)


class ExfatDirectoryScanTests(unittest.TestCase):
    def backend(self, enabled=True):
        backend = Tsk.__new__(Tsk)
        backend.exfat_directory_only = enabled
        backend.executables = {"fls": "unused-fls"}
        backend.timeout = 3
        return backend

    def scan(self, listings, *, calls=None):
        calls = [] if calls is None else calls

        def output(command, stream, *, limit, timeout):
            calls.append(command)
            for flag in ("-r", "-d", "-D", "-F"):
                self.assertNotIn(flag, command)
            self.assertEqual((limit, timeout), (32 * 1024 * 1024, 3))
            value = listings[command[-1]]
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                value = value()
            stream.write(value.encode("utf-8"))

        with patch("recovery_core.tsk.identify", return_value="exfat"), \
                patch("recovery_core.tsk._output_encoding", return_value="utf-8"), \
                patch("recovery_core.tsk.run_bounded", side_effect=output), \
                patch("recovery_core.tsk.partial", side_effect=AssertionError("live checkpoint read")), \
                patch("recovery_core.tsk.save_partial", side_effect=AssertionError("live checkpoint write")):
            rows, warnings = self.backend().scan(Path(r"\\.\Z:"), 0, 512)
        return rows, warnings, calls

    def test_constructor_defaults_to_complete_scan_and_requires_explicit_boolean(self):
        def version(command, output, **kwargs):
            output.write(b"The Sleuth Kit ver 4.15.0\n")

        with patch("recovery_core.tsk.shutil.which", return_value="unused-tool"), \
                patch("recovery_core.tsk.run_bounded", side_effect=version):
            self.assertFalse(Tsk().exfat_directory_only)
            self.assertTrue(Tsk(timeout=7, exfat_directory_only=True).exfat_directory_only)
        for value in (None, 1, "yes", [], {}):
            with self.subTest(value=value), self.assertRaises(RecoveryError):
                Tsk(exfat_directory_only=value)

    def test_default_ntfs_and_image_sources_keep_complete_strategy(self):
        cases = ((False, "exfat", r"\\.\Z:"), (True, "ntfs", r"\\.\Z:"),
                 (True, "exfat", "fixture.img"), (True, "exfat", r"C:\fixture.img"),
                 (True, "exfat", r"\\.\PhysicalDrive72"), (True, "exfat", "Z:"),
                 (True, "exfat", r"\\server\share\fixture.img"))
        for enabled, filesystem, image in cases:
            backend = self.backend(enabled)
            backend._listing = Mock(return_value="")
            backend._scan_exfat_directories = Mock(side_effect=AssertionError("wrong scan scope"))
            with self.subTest(enabled=enabled, filesystem=filesystem, image=image), \
                    patch("recovery_core.tsk.identify", return_value=filesystem), \
                    patch("recovery_core.tsk.partial", return_value=None), \
                    patch("recovery_core.tsk.save_partial"):
                self.assertEqual(backend.scan(Path(image), 0, 512), ([], []))
            self.assertEqual(backend._listing.call_count, 1)
            self.assertEqual(backend._listing.call_args.kwargs, {"directories": None})
            self.assertTrue(backend.traversal_summary["complete"])
            backend._scan_exfat_directories.assert_not_called()

    def test_complete_listing_command_is_unchanged(self):
        for directories in (False, True):
            with self.subTest(directories=directories), \
                    patch("recovery_core.tsk.identify", return_value="exfat"), \
                    patch("recovery_core.tsk.run_bounded") as run:
                self.backend()._listing(Path("fixture.img"), 3, 512, directories=directories)
            self.assertEqual(run.call_args.args[0], ["unused-fls", "-i", "raw", "-f", "exfat",
                "-b", "512", "-o", "3", "-r", "-d", "-D" if directories else "-F",
                "-m", "/", "fixture.img"])

    def test_reachable_live_and_deleted_directories_preserve_chinese_empty_and_pipe_names(self):
        rows, warnings, calls = self.scan({
            "2": entry("/empty.txt", 10, size=0) + directory("/样本", 3)
                 + directory("/删除目录", 4, suffix=" (deleted)")
                 + entry("/$OrphanFiles", 999, mode="V/V---------", suffix=""),
            "3": entry("/样本/中文|说明.txt", 11) + entry("/样本/live.txt", 12, suffix="")
                 + directory("/样本/子目录", 5),
            "4": entry("/删除目录/inside.txt", 13),
            "5": entry("/样本/子目录/叶子.txt", 14),
        })
        self.assertEqual([row["original_path"] for row in rows],
                         ["/empty.txt", "/样本/中文|说明.txt", "/删除目录/inside.txt", "/样本/子目录/叶子.txt"])
        self.assertEqual(rows[0]["size"], 0)
        self.assertTrue(all(row["recovery_method"] == "exfat_metadata" for row in rows))
        self.assertEqual([call[-1] for call in calls], ["2", "3", "4", "5"])
        self.assertEqual([call[call.index("-m") + 1] for call in calls],
                         ["/", "/样本/", "/删除目录/", "/样本/子目录/"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("仅包含可达目录", warnings[0])
        self.assertIn("未做全卷孤立记录搜索", warnings[0])
        self.assertIn("完整搜索", warnings[0])
        self.assertIn("镜像", warnings[0])

    def test_directory_cycles_duplicates_virtual_reallocated_and_unsafe_entries_are_not_followed(self):
        root = directory("/kept", 3) + directory("/alias", 3) + directory("/cycle", 2)
        for name, inode, mode, suffix in (
            ("/reused", "4", "d/drwxrwxrwx", " (deleted-realloc)"),
            ("/$OrphanFiles", "5", "V/V---------", ""),
            ("/.", "6", "d/drwxrwxrwx", ""),
            ("/../escape", "7", "d/drwxrwxrwx", " (deleted)"),
            ("/control\tname", "8", "d/drwxrwxrwx", ""),
            ("/named:stream", "9", "d/drwxrwxrwx", ""),
            ("/back\\slash", "10", "d/drwxrwxrwx", ""),
            ("/wrong-record", "11-144-1", "d/drwxrwxrwx", ""),
            ("/overflow-record", "9" * 21, "d/drwxrwxrwx", ""),
            ("relative", "12", "d/drwxrwxrwx", ""),
            ("/contradictory", "13", "r/drwxrwxrwx", ""),
        ):
            root += entry(name, inode, mode=mode, suffix=suffix)
        root += entry("/reallocated.txt", 20, suffix=" (deleted-realloc)")
        duplicate = entry("/kept/file.txt", 30)
        rows, warnings, calls = self.scan({"2": root, "3": directory("/kept/back", 2) + duplicate * 2})
        self.assertEqual([call[-1] for call in calls], ["2", "3"])
        self.assertEqual([row["original_path"] for row in rows], ["/kept/file.txt"])
        self.assertTrue(any("reallocated" in warning for warning in warnings))

    def test_same_record_with_distinct_observed_paths_keeps_both_candidates(self):
        rows, _, _ = self.scan({"2": entry("/one.txt", 10) + entry("/two.txt", 10)})
        self.assertEqual([row["original_path"] for row in rows], ["/one.txt", "/two.txt"])

    def test_empty_listing_reports_only_explicit_scope(self):
        rows, warnings, calls = self.scan({"2": ""})
        self.assertEqual(rows, [])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(len(calls), 1)

    def test_root_listing_or_format_failure_is_fatal(self):
        for failure in (RecoveryError("injected source failure"), OSError("injected I/O failure"), "broken body"):
            with self.subTest(failure=failure), self.assertRaises((RecoveryError, OSError)):
                self.scan({"2": failure})

    def test_failed_child_keeps_other_candidates_and_reports_incomplete_directory(self):
        for failure in (RecoveryError("injected source failure"), OSError("injected I/O failure"), "broken body"):
            with self.subTest(failure=failure):
                rows, warnings, calls = self.scan({
                    "2": entry("/root.txt", 10) + directory("/failed", 3) + directory("/good", 4),
                    "3": failure,
                    "4": entry("/good/child.txt", 11),
                })
                self.assertEqual([row["original_path"] for row in rows], ["/root.txt", "/good/child.txt"])
                self.assertEqual([call[-1] for call in calls], ["2", "3", "4"])
                self.assertTrue(any("/failed/" in warning and "未能完整扫描" in warning for warning in warnings))

    def test_directory_budget_preserves_results_and_reports_unvisited_directories(self):
        with patch("recovery_core.tsk.EXFAT_DIRECTORY_LIMIT", 2):
            rows, warnings, calls = self.scan({
                "2": directory("/one", 3) + directory("/two", 4), "3": entry("/one/file.txt", 10),
            })
        self.assertEqual([call[-1] for call in calls], ["2", "3"])
        self.assertEqual(len(rows), 1)
        self.assertTrue(any("2 个目录" in warning and "尚未扫描" in warning for warning in warnings))

    def test_queue_budget_does_not_silently_drop_pending_directories(self):
        with patch("recovery_core.tsk.EXFAT_DIRECTORY_QUEUE_LIMIT", 1):
            rows, warnings, calls = self.scan({
                "2": entry("/root.txt", 10) + directory("/one", 3) + directory("/two", 4),
            })
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(calls), 1)
        self.assertTrue(any("1 个待处理目录" in warning and "尚未扫描" in warning for warning in warnings))

    def test_candidate_budget_counts_unique_candidates_and_reports_overflow(self):
        for overflow in (False, True):
            with self.subTest(overflow=overflow), patch("recovery_core.tsk.EXFAT_DIRECTORY_CANDIDATE_LIMIT", 1):
                listing = entry("/one.txt", 10) * 2
                if overflow:
                    listing += entry("/two.txt", 11)
                rows, warnings, _ = self.scan({"2": listing})
                self.assertEqual(len(rows), 1)
                self.assertEqual(any("1 个候选" in warning for warning in warnings), overflow)

    def test_cancellation_before_launch_during_output_and_in_child_propagates(self):
        for phase in ("before", "output", "child"):
            control, calls = TaskControl(), []
            listing = {"2": directory("/child", 3), "3": OperationCancelled()}
            if phase == "before":
                control.cancelled.set()
            elif phase == "output":
                def cancel():
                    control.cancelled.set()
                    return entry("/file.txt", 10)
                listing["2"] = cancel
            with self.subTest(phase=phase), task_scope(control), self.assertRaises(OperationCancelled):
                self.scan(listing, calls=calls)
            self.assertEqual(len(calls), {"before": 0, "output": 1, "child": 2}[phase])


if __name__ == "__main__":
    unittest.main()
