from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from recovery_core.common import RecoveryError
from recovery_core.control import OperationCancelled, TaskControl, task_scope
from recovery_core.tsk_session import Fat32Session, SessionFailure


CHILD_SUPPORT = """
import os, sys, threading, time

def send(pipe, data):
    remaining = memoryview(data)
    while remaining:
        written = pipe.write(remaining)
        if not written:
            raise RuntimeError('short child write')
        remaining = remaining[written:]
    pipe.flush()

def reply(body=b'', diagnostic=b'', status=0):
    send(sys.stdout.buffer, body + b'\\0' + str(status).encode('ascii') + b'\\n')
    send(sys.stderr.buffer, diagnostic + b'\\0END\\n')
"""


class Fat32SessionTests(unittest.TestCase):
    def setUp(self):
        self.children = []
        real_popen = subprocess.Popen

        def observe_popen(*args, **kwargs):
            # Observe the real child; no transport or protocol behavior is mocked.
            self.assertIs(kwargs["shell"], False)
            for pipe in ("stdin", "stdout", "stderr"):
                self.assertEqual(kwargs[pipe], subprocess.PIPE)
            child = real_popen(*args, **kwargs)
            self.children.append(child)
            return child

        observer = patch("recovery_core.tsk_session.subprocess.Popen", side_effect=observe_popen)
        observer.start()
        self.addCleanup(observer.stop)
        self.addCleanup(self.assert_children_reaped)

    def assert_children_reaped(self):
        problems = []
        for child in self.children:
            if child.poll() is None:
                problems.append(f"child {child.pid} was still running")
                child.kill()
                child.wait(timeout=3)
            for name in ("stdin", "stdout", "stderr"):
                pipe = getattr(child, name)
                if not pipe.closed:
                    problems.append(f"child {child.pid} left {name} open")
                    pipe.close()
        problems.extend(t.name for t in threading.enumerate()
                        if t.name.startswith("recovery-fat32-"))
        self.assertEqual(problems, [], "session leaked a process, pipe or I/O thread")

    def session(self, program, *arguments):
        return Fat32Session([sys.executable, "-u", "-B", "-c", CHILD_SUPPORT + program,
                             *arguments])

    def assert_stopped(self):
        self.assertIsNotNone(self.children[-1].poll(), "failure did not reap the helper")
        self.assertEqual([], [t.name for t in threading.enumerate()
                              if t.name.startswith("recovery-fat32-")])

    @contextmanager
    def cancellation(self, *, already_cancelled=False):
        control = TaskControl()
        timer = None
        if already_cancelled:
            control.cancelled.set()
        else:
            timer = threading.Timer(.1, control.cancelled.set)
            timer.start()
        try:
            with task_scope(control):
                yield
        finally:
            if timer is not None:
                timer.cancel()
                timer.join()

    def test_multiple_requests_reuse_process_and_preserve_request_bytes(self):
        program = """
for request in sys.stdin.buffer:
    reply(str(os.getpid()).encode('ascii') + b':' + request)
"""
        with self.session(program) as session:
            response_pid = None
            for request in (b"ROOT\t/\n", b"DIR\t134631442\t/$OrphanFiles/libf/\n",
                            "DIR\t41\t/中文-€/\n".encode("utf-8")):
                actual, diagnostic, status = session.listing(request, limit=1024, timeout=3)
                pid, echoed = actual.split(b":", 1)
                if response_pid is None:
                    response_pid = int(pid)
                    self.assertGreater(response_pid, 0)
                # The Windows venv launcher can have a different PID from Python.
                self.assertEqual(int(pid), response_pid)
                self.assertEqual(echoed, request)
                self.assertEqual((diagnostic, status), (b"", 0))
            self.assertEqual(len(self.children), 1)

    def test_maximum_request_size_is_written_completely(self):
        request = b"x" * (1024 * 1024 - 1) + b"\n"
        with self.session("for request in sys.stdin.buffer: reply(request)\n") as session:
            self.assertEqual(session.listing(request, limit=len(request), timeout=3),
                             (request, b"", 0))

    def test_zero_and_exact_stdout_budgets_exclude_framing(self):
        with self.session("for request in sys.stdin.buffer: reply(b'x' * int(request))\n") as session:
            for size in (0, 1, 65536, 65539):
                with self.subTest(size=size):
                    self.assertEqual(session.listing(f"{size}\n".encode(), limit=size, timeout=3),
                                     (b"x" * size, b"", 0))

    def test_both_large_pipes_are_drained_without_deadlock(self):
        program = """
for request in sys.stdin.buffer:
    writer = threading.Thread(target=send, args=(sys.stderr.buffer, b'e' * 400000 + b'\\0END\\n'))
    writer.start()
    send(sys.stdout.buffer, b'o' * 400000 + b'\\0' + b'0\\n')
    writer.join()
"""
        with self.session(program) as session:
            self.assertEqual(session.listing(b"ROOT\n", limit=400000, timeout=3),
                             (b"o" * 400000, b"e" * 400000, 0))

    def test_exact_stderr_budget_is_returned_without_counting_frame(self):
        with self.session("for request in sys.stdin.buffer: reply(b'ok', b'e' * (1024 * 1024))\n") as session:
            self.assertEqual(session.listing(b"ROOT\n", limit=2, timeout=3),
                             (b"ok", b"e" * (1024 * 1024), 0))

    def test_nul_and_status_split_across_writes_preserve_binary_body(self):
        program = """
for request in sys.stdin.buffer:
    send(sys.stdout.buffer, b'x' * 65536 + b'\\x80\\xff')
    for part in (b'\\0', b'2', b'5', b'5', b'\\n'):
        send(sys.stdout.buffer, part)
        time.sleep(.005)
    for part in (b'\\x80', b'\\0', b'E', b'N', b'D', b'\\n'):
        send(sys.stderr.buffer, part)
        time.sleep(.005)
"""
        with self.session(program) as session:
            self.assertEqual(session.listing(b"ROOT\n", limit=65538, timeout=3),
                             (b"x" * 65536 + b"\x80\xff", b"\x80", 255))

    def test_error_return_and_diagnostic_do_not_desynchronize_next_request(self):
        program = """
for number, request in enumerate(sys.stdin.buffer):
    if number == 0:
        reply(b'partial', b'cannot read directory\\n', 7)
    elif number == 1:
        reply(b'', b'warning\\n', 0)
    else:
        reply(b'next complete listing')
"""
        with self.session(program) as session:
            self.assertEqual(session.listing(b"FIRST\n", limit=100, timeout=3),
                             (b"partial", b"cannot read directory\n", 7))
            self.assertEqual(session.listing(b"SECOND\n", limit=100, timeout=3),
                             (b"", b"warning\n", 0))
            self.assertEqual(session.listing(b"THIRD\n", limit=100, timeout=3),
                             (b"next complete listing", b"", 0))
            self.assertIsNone(self.children[-1].poll())

    def test_eof_before_complete_response_terminates_session(self):
        for stdout, stderr in ((b"", b""), (b"partial", b"\0END\n"),
                               (b"ok\0", b"\0END\n"), (b"ok\0" + b"0\n", b"error")):
            with self.subTest(stdout=stdout, stderr=stderr):
                program = f"sys.stdin.buffer.readline(); send(sys.stdout.buffer, {stdout!r}); send(sys.stderr.buffer, {stderr!r})\n"
                with self.session(program) as session:
                    with self.assertRaises(SessionFailure):
                        session.listing(b"ROOT\n", limit=100, timeout=3)
                    self.assert_stopped()
                    with self.assertRaises(SessionFailure):
                        session.listing(b"RETRY\n", limit=100, timeout=3)

    def test_invalid_stdout_status_or_frame_tail_is_rejected(self):
        for status in (b"x\n", b"-1\n", b"01\n", b"256\n", b"0\r\n",
                       b"0\nextra", b"0\n\0" + b"0\n", b"9" * 17):
            with self.subTest(status=status):
                program = (f"sys.stdin.buffer.readline(); send(sys.stdout.buffer, b'body\\0' + {status!r}); "
                           "send(sys.stderr.buffer, b'\\0END\\n'); time.sleep(30)\n")
                with self.session(program) as session:
                    with self.assertRaises(SessionFailure):
                        session.listing(b"ROOT\n", limit=100, timeout=3)
                    self.assert_stopped()

    def test_nonzero_process_exit_is_not_a_reusable_command_error(self):
        program = "sys.stdin.buffer.readline(); send(sys.stderr.buffer, b'helper crashed'); sys.exit(9)\n"
        with self.session(program) as session:
            with self.assertRaises(SessionFailure):
                session.listing(b"ROOT\n", limit=100, timeout=3)
            self.assert_stopped()
            with self.assertRaises(SessionFailure):
                session.listing(b"RETRY\n", limit=100, timeout=3)

    def test_invalid_stderr_marker_or_frame_tail_is_rejected(self):
        for marker in (b"end\n", b"END\r\n", b"END\nextra", b"END\n\0END\n", b"E" * 17):
            with self.subTest(marker=marker):
                program = ("sys.stdin.buffer.readline(); send(sys.stdout.buffer, b'ok\\0' + b'0\\n'); "
                           f"send(sys.stderr.buffer, b'diagnostic\\0' + {marker!r}); time.sleep(30)\n")
                with self.session(program) as session:
                    with self.assertRaises(SessionFailure):
                        session.listing(b"ROOT\n", limit=100, timeout=3)
                    self.assert_stopped()

    def test_stdout_overflow_terminates_without_allowing_another_request(self):
        for limit in (0, 1, 65536):
            with self.subTest(limit=limit):
                with self.session(f"for request in sys.stdin.buffer: reply(b'x' * {limit + 1})\n") as session:
                    with self.assertRaises(SessionFailure):
                        session.listing(b"ROOT\n", limit=limit, timeout=3)
                    self.assert_stopped()
                    with self.assertRaises(SessionFailure):
                        session.listing(b"RETRY\n", limit=limit + 1, timeout=3)

    def test_stderr_overflow_terminates_even_with_complete_stdout(self):
        with self.session("for request in sys.stdin.buffer: reply(b'ok', b'e' * (1024 * 1024 + 1))\n") as session:
            with self.assertRaises(SessionFailure):
                session.listing(b"ROOT\n", limit=2, timeout=3)
            self.assert_stopped()

    def test_response_timeout_reaps_process(self):
        with self.session("sys.stdin.buffer.readline(); time.sleep(30)\n") as session:
            started = time.monotonic()
            with self.assertRaises(SessionFailure):
                session.listing(b"ROOT\n", limit=100, timeout=.1)
            self.assertLess(time.monotonic() - started, 3)
            self.assert_stopped()

    def test_blocked_stdin_writer_remains_subject_to_timeout(self):
        with self.session("time.sleep(30)\n") as session:
            started = time.monotonic()
            with self.assertRaises(SessionFailure):
                session.listing(b"x" * (1024 * 1024 - 1) + b"\n", limit=0, timeout=.1)
            self.assertLess(time.monotonic() - started, 3)
            self.assert_stopped()

    def test_response_cannot_bypass_timeout_while_request_write_is_blocked(self):
        # This child exits by itself even if a regression joins the blocked writer.
        with self.session("reply(); time.sleep(1)\n") as session:
            started = time.monotonic()
            with self.assertRaises(SessionFailure):
                session.listing(b"x" * (1024 * 1024 - 1) + b"\n", limit=0, timeout=.1)
            self.assertLess(time.monotonic() - started, 3)
            self.assert_stopped()

    def test_task_cancellation_reaps_waiting_process(self):
        with self.session("sys.stdin.buffer.readline(); time.sleep(30)\n") as session:
            with self.cancellation():
                started = time.monotonic()
                with self.assertRaises(OperationCancelled):
                    session.listing(b"ROOT\n", limit=100, timeout=5)
                self.assertLess(time.monotonic() - started, 3)
            self.assert_stopped()

    def test_task_cancellation_reaps_blocked_stdin_writer(self):
        with self.session("time.sleep(30)\n") as session:
            with self.cancellation():
                started = time.monotonic()
                with self.assertRaises(OperationCancelled):
                    session.listing(b"x" * (1024 * 1024 - 1) + b"\n", limit=0, timeout=5)
                self.assertLess(time.monotonic() - started, 3)
            self.assert_stopped()

    def test_preexisting_cancellation_reaps_process_without_request(self):
        with self.session("time.sleep(30)\n") as session:
            with self.cancellation(already_cancelled=True):
                with self.assertRaises(OperationCancelled):
                    session.listing(b"ROOT\n", limit=100, timeout=3)
            self.assert_stopped()

    def test_context_exit_closes_stdin_so_helper_exits_normally(self):
        program = """
from pathlib import Path
for request in sys.stdin.buffer:
    reply(b'ok')
Path(sys.argv[1]).write_text('stdin reached EOF', encoding='utf-8')
"""
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "stdin-eof.txt"
            with self.session(program, str(marker)) as session:
                self.assertEqual(session.listing(b"ROOT\n", limit=2, timeout=3), (b"ok", b"", 0))
            self.assertEqual(marker.read_text("utf-8"), "stdin reached EOF")
            self.assertEqual(self.children[-1].returncode, 0)

    def test_context_exit_kills_helper_that_ignores_eof(self):
        started = time.monotonic()
        with self.session("time.sleep(30)\n"):
            pass
        self.assertLess(time.monotonic() - started, 3)
        self.assert_stopped()

    def test_invalid_requests_and_budgets_do_not_reach_child(self):
        program = "for number, request in enumerate(sys.stdin.buffer): reply(str(number).encode())\n"
        cases = [(request, 10, 3) for request in
                 (None, "ROOT\n", bytearray(b"ROOT\n"), b"", b"\n", b"ROOT", b"ROOT\r\n",
                  b"ROOT\nNEXT\n", b"ROOT\0\n", b"x" * (1024 * 1024) + b"\n")]
        cases += [(b"ROOT\n", limit, 3) for limit in (-1, True, 1.5, None)]
        cases += [(b"ROOT\n", 10, timeout) for timeout in
                  (0, -1, True, float("inf"), float("nan"), None, "3")]
        with self.session(program) as session:
            for request, limit, timeout in cases:
                with self.subTest(request_type=type(request).__name__, limit=limit, timeout=timeout):
                    with self.assertRaises(RecoveryError):
                        session.listing(request, limit=limit, timeout=timeout)
            self.assertEqual(session.listing(b"ROOT\n", limit=10, timeout=3), (b"0", b"", 0))

    def test_session_cannot_list_before_enter_or_after_exit_or_start_twice(self):
        session = self.session("for request in sys.stdin.buffer: reply()\n")
        with self.assertRaises(SessionFailure):
            session.listing(b"ROOT\n", limit=0, timeout=3)
        with session:
            with self.assertRaises(SessionFailure):
                session.__enter__()
            self.assertEqual(session.listing(b"ROOT\n", limit=0, timeout=3), (b"", b"", 0))
        with self.assertRaises(SessionFailure):
            session.listing(b"ROOT\n", limit=0, timeout=3)
        self.assertEqual(len(self.children), 1)


if __name__ == "__main__":
    unittest.main()
