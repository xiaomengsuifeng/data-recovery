"""Bounded, cancellable requests to the isolated FAT32 TSK helper.

TSK emits C strings, which cannot contain a NUL. The helper terminates each
stdout/stderr response with NUL and a short ASCII status line. Reading both
pipes concurrently preserves the existing output budgets without temp files.
"""
from __future__ import annotations

import math
import os
import queue
import re
import subprocess
import threading
import time

from .common import RecoveryError
from .control import checkpoint


class SessionFailure(RecoveryError):
    """The process cannot safely accept another directory request."""


class Fat32Session:
    def __init__(self, command: list[str]):
        self.command = command
        self.process = None
        self.broken = False

    def __enter__(self):
        if self.process is not None:
            raise SessionFailure("FAT32 helper session was already started.")
        self.process = subprocess.Popen(
            self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, shell=False, bufsize=0,
            env=dict(os.environ, LC_ALL="C", TZ="UTC"),
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
        return self

    def _stop(self):
        self.broken = True
        if self.process is None:
            return
        while True:
            try:
                if self.process.poll() is None:
                    self.process.kill()
                self.process.wait()
                return
            except KeyboardInterrupt:
                continue

    def __exit__(self, *_):
        if self.process is None:
            return
        try:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self._stop()
        finally:
            self._stop()
            self.process.stdout.close()
            self.process.stderr.close()

    def listing(self, request: bytes, *, limit: int, timeout: float) -> tuple[bytes, bytes, int]:
        if (not isinstance(request, bytes) or not request.endswith(b"\n")
                or b"\n" in request[:-1] or b"\r" in request or b"\0" in request
                or len(request) > 1024 * 1024 or len(request) < 2
                or type(limit) is not int or limit < 0
                or type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
            raise RecoveryError("Invalid FAT32 helper request, output budget or timeout.")
        if self.process is None or self.broken or self.process.poll() is not None:
            raise SessionFailure("FAT32 helper session is not running.")
        failures = queue.Queue(maxsize=1)
        failed = threading.Event()
        done = threading.Event()
        responses = {}
        readers = []

        def read_frame(pipe, label, budget):
            body, status = bytearray(), bytearray()
            framed = False
            try:
                while not failed.is_set():
                    block = pipe.read(64 * 1024)
                    if not block:
                        raise SessionFailure(f"FAT32 helper {label} ended before its response frame.")
                    if not framed:
                        before, marker, after = block.partition(b"\0")
                        if len(body) + len(before) > budget:
                            raise SessionFailure(f"FAT32 helper {label} exceeded the configured size limit.")
                        body.extend(before)
                        if not marker:
                            continue
                        framed, block = True, after
                    status.extend(block)
                    if len(status) > 16:
                        raise SessionFailure(f"Invalid FAT32 helper {label} status frame.")
                    if b"\n" not in status:
                        continue
                    if (label == "output" and not re.fullmatch(rb"(?:0|[1-9][0-9]{0,2})\n", status)
                            or label == "diagnostic output" and status != b"END\n"):
                        raise SessionFailure(f"Invalid FAT32 helper {label} status frame.")
                    code = int(status) if label == "output" else 0
                    if code > 255:
                        raise SessionFailure("Invalid FAT32 helper return code.")
                    responses[label] = bytes(body), code
                    done.set()
                    return
            except BaseException as exc:
                try:
                    failures.put_nowait(exc)
                except queue.Full:
                    pass
                failed.set()
                done.set()

        def write_request():
            try:
                pending = memoryview(request)
                while pending and not failed.is_set():
                    written = self.process.stdin.write(pending)
                    if not written:
                        raise SessionFailure("FAT32 helper did not accept its request.")
                    pending = pending[written:]
                self.process.stdin.flush()
            except BaseException as exc:
                try:
                    failures.put_nowait(exc)
                except queue.Full:
                    pass
                failed.set()
                done.set()

        try:
            checkpoint()
            deadline = time.monotonic() + timeout
            for pipe, label, budget in ((self.process.stdout, "output", limit),
                                       (self.process.stderr, "diagnostic output", 1024 * 1024)):
                reader = threading.Thread(target=read_frame, args=(pipe, label, budget),
                                          name="recovery-fat32-" + label)
                readers.append(reader)
                reader.start()
            writer = threading.Thread(target=write_request, name="recovery-fat32-request")
            readers.append(writer)
            writer.start()
            while len(responses) != 2 or writer.is_alive():
                checkpoint()
                if failed.is_set():
                    raise failures.get_nowait()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SessionFailure(f"FAT32 helper timed out after {timeout:g} seconds.")
                done.wait(min(.025, remaining))
                done.clear()
            if failed.is_set():
                raise failures.get_nowait()
            return responses["output"][0], responses["diagnostic output"][0], responses["output"][1]
        except BaseException as exc:
            failed.set()
            self._stop()
            if isinstance(exc, OSError):
                raise SessionFailure("FAT32 helper communication failed.") from exc
            raise
        finally:
            for reader in readers:
                if reader.ident is not None:
                    reader.join()
