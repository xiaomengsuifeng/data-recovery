import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from tools import validate_windows
from tools.validate_windows import run_step, test_result_summary


class ValidationStepTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)
        self.environment = dict(os.environ, PYTHONUTF8="1")

    def invoke(self, program, **kwargs):
        return run_step("check", [sys.executable, "-c", program], self.output,
                        self.environment, **kwargs)

    def test_success_records_stdout_stderr_and_unicode(self):
        result = self.invoke("import sys; print('中文路径'); print('diagnostic', file=sys.stderr)")
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["returncode"], 0)
        log = (self.output / result["log"]).read_text(encoding="utf-8")
        self.assertIn("中文路径", log)
        self.assertIn("diagnostic", log)

    def test_nonzero_exit_is_not_reported_as_a_pass(self):
        result = self.invoke("raise SystemExit(7)")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["returncode"], 7)

    def test_timeout_stops_the_check_and_preserves_its_log(self):
        result = self.invoke("import time; print('started', flush=True); time.sleep(30)", timeout=.5)
        self.assertEqual(result["status"], "timed_out")
        self.assertIsNone(result["returncode"])
        self.assertLess(result["elapsed_seconds"], 5)
        log = (self.output / result["log"]).read_text(encoding="utf-8")
        self.assertIn("Exceeded", log)
        (self.output / result["log"]).unlink()

    def test_missing_executable_is_a_failed_check(self):
        result = run_step("missing", [str(self.output / "not-installed.exe")],
                          self.output, self.environment)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["error"])

    @unittest.skipUnless(os.name == "nt", "Windows process-tree cleanup")
    def test_timeout_releases_files_held_by_descendants(self):
        held = self.output / "held.txt"
        program = "import sys,time; f=open(sys.argv[1], 'w'); f.write('child'); f.flush(); time.sleep(30)"
        parent = ("import subprocess,sys,time; "
                  f"subprocess.Popen([sys.executable, '-c', {program!r}, {str(held)!r}]); time.sleep(30)")
        result = self.invoke(parent, timeout=1)
        self.assertEqual(result["status"], "timed_out")
        self.assertNotIn("cleanup_error", result)
        self.assertEqual(held.read_text(), "child")
        # Windows refuses this unlink if the descendant still has it open.
        held.unlink()
        (self.output / result["log"]).unlink()

    @unittest.skipUnless(os.name == "nt", "Windows nested process-tree cleanup")
    def test_nested_controller_releases_inner_descendants_and_both_logs(self):
        inner = self.output / "inner"
        inner.mkdir()
        held = inner / "held.txt"
        leaf = "import sys,time; f=open(sys.argv[1], 'w'); f.write('nested child'); f.flush(); time.sleep(30)"
        parent = ("import subprocess,sys,time; "
                  f"subprocess.Popen([sys.executable, '-c', {leaf!r}, {str(held)!r}]); time.sleep(30)")
        # Embedded Python ignores the working directory and PYTHONPATH. Pass
        # helper locations explicitly, keeping the parent's application copy.
        application_root = Path(sys.modules["recovery_core.common"].__file__).resolve().parents[1]
        helper_root = Path(validate_windows.__file__).resolve().parents[1]
        controller = (
            "import os,sys; from pathlib import Path; "
            f"sys.path[:0]=[{str(application_root)!r}, {str(helper_root)!r}]; "
            "import recovery_core.common; from tools.validate_windows import run_step; "
            f"result=run_step('nested', [sys.executable, '-c', {parent!r}], Path({str(inner)!r}), dict(os.environ), timeout=1); "
            "assert result['status']=='timed_out', result; assert 'cleanup_error' not in result, result; "
            f"held=Path({str(held)!r}); assert held.read_text()=='nested child'; held.unlink(); "
            f"Path({str(inner / 'nested.log')!r}).unlink(); print('nested tree and log released', flush=True)")
        result = self.invoke(controller, timeout=15)
        self.assertEqual(result["status"], "passed", (self.output / result["log"]).read_text())
        self.assertIn("nested tree and log released", (self.output / result["log"]).read_text())
        (self.output / result["log"]).unlink()

    def _mock_timeout(self, name, *, capture_error=None, taskkill_result=0, taskkill_error=None, wait_error=None):
        events = []
        child = MagicMock()
        child.__enter__.return_value = child
        child.pid = 123
        child.poll.side_effect = [None, 0]
        child.wait.side_effect = [subprocess.TimeoutExpired(["check"], .1), 0]
        descendants = Mock()

        def capture(pid):
            events.append("capture")
            self.assertEqual(pid, child.pid)
            if capture_error:
                raise capture_error
            return descendants

        def taskkill(*args, **kwargs):
            events.append("taskkill")
            if taskkill_error:
                raise taskkill_error
            return SimpleNamespace(returncode=taskkill_result)

        def wait(timeout):
            events.append("wait")
            self.assertEqual(timeout, 15)
            if wait_error:
                raise wait_error

        descendants.wait.side_effect = wait
        descendants.close.side_effect = lambda: events.append("close")
        # Isolate this module's OS branch without changing pathlib's platform;
        # the control-flow tests also run on non-Windows CI.
        with patch.object(validate_windows, "os", SimpleNamespace(name="nt", environ=os.environ)), \
                patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
                patch.object(subprocess, "Popen", return_value=child), \
                patch.object(subprocess, "run", side_effect=taskkill), \
                patch.object(validate_windows, "_WindowsDescendants", side_effect=capture):
            result = run_step(name, ["check"], self.output, self.environment, timeout=.1)
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(result["error"], "Exceeded 0.1 seconds")
        self.assertIsNone(result["returncode"])
        self.assertEqual(child.wait.call_count, 2)
        return result, events

    def test_timeout_retains_descendants_before_termination_and_waits_before_close(self):
        result, events = self._mock_timeout("ordering")
        self.assertEqual(events, ["capture", "taskkill", "wait", "close"])
        self.assertNotIn("cleanup_error", result)

    def test_cleanup_failures_do_not_hide_timeout_or_skip_handle_cleanup(self):
        scenarios = (
            ({"capture_error": OSError("snapshot failed")}, "snapshot failed", ["capture", "taskkill"]),
            ({"taskkill_result": 5}, "taskkill exited with 5", ["capture", "taskkill", "wait", "close"]),
            ({"taskkill_error": OSError("taskkill unavailable")}, "taskkill unavailable", ["capture", "taskkill", "wait", "close"]),
            ({"taskkill_error": subprocess.TimeoutExpired(["taskkill"], 15)}, "timed out", ["capture", "taskkill", "wait", "close"]),
            ({"wait_error": TimeoutError("descendant still running")}, "descendant still running", ["capture", "taskkill", "wait", "close"]),
            ({"wait_error": OSError("wait failed")}, "wait failed", ["capture", "taskkill", "wait", "close"]),
        )
        for index, (kwargs, message, expected) in enumerate(scenarios):
            with self.subTest(message=message):
                result, events = self._mock_timeout(f"failure-{index}", **kwargs)
                self.assertIn(message, result["cleanup_error"])
                self.assertEqual(events, expected)

    def test_existing_log_cannot_be_overwritten(self):
        log = self.output / "check.log"
        log.write_bytes(b"previous evidence")
        with self.assertRaises(FileExistsError):
            self.invoke("pass")
        self.assertEqual(log.read_bytes(), b"previous evidence")


class ValidationSummaryTests(unittest.TestCase):
    def test_empty_suite_does_not_pass(self):
        self.assertFalse(test_result_summary(unittest.TestResult())["passed"])

    def test_skips_failures_and_errors_remain_distinct(self):
        class Cases(unittest.TestCase):
            def test_ok(self):
                pass

            def test_skip(self):
                self.skipTest("privilege unavailable")

            def test_failure(self):
                self.fail("bad output")

            def test_error(self):
                raise ValueError("bad input")

        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Cases).run(result)
        summary = test_result_summary(result)
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["tests_run"], 4)
        self.assertEqual(len(summary["failures"]), 1)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(summary["skipped"][0]["reason"], "privilege unavailable")

    def test_success_with_skip_keeps_the_skip_visible(self):
        result = unittest.TestResult()
        test = unittest.FunctionTestCase(lambda: None)
        test.run(result)
        result.startTest(test)
        result.addSkip(test, "symlink privilege unavailable")
        result.stopTest(test)
        summary = test_result_summary(result)
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["tests_run"], 2)
        self.assertEqual(len(summary["skipped"]), 1)


if __name__ == "__main__":
    unittest.main()
