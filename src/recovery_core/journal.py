"""Durable, bounded progress files and exclusive ownership of resumable work."""
from __future__ import annotations

import copy
import json
import os
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from .common import RecoveryError

_stage = ContextVar("scan_stage", default=None)
_SCALAR_TYPES = frozenset((str, int, float, bool, type(None)))
_MISSING = object()


def _snapshot(value, memo=None):
    """Copy checkpoint containers without dispatching deepcopy for every scalar.

    Keep aliases/cycles through one memo. Other types (including stage-result
    tuples) delegate to deepcopy with that same memo.
    """
    kind = type(value)
    if kind in _SCALAR_TYPES:
        return value
    if memo is None:
        memo = {}
    identity = id(value)
    previous = memo.get(identity, _MISSING)
    if previous is not _MISSING:
        return previous
    if kind is dict:
        result = {}
        memo[identity] = result
        for key, item in value.items():
            key = key if type(key) in _SCALAR_TYPES else _snapshot(key, memo)
            result[key] = item if type(item) in _SCALAR_TYPES else _snapshot(item, memo)
        return result
    if kind is list:
        result = []
        memo[identity] = result
        for item in value:
            result.append(item if type(item) in _SCALAR_TYPES else _snapshot(item, memo))
        return result
    return copy.deepcopy(value, memo)


def atomic_json(path: Path, value: dict, *, exclusive: bool = False):
    """Publish complete JSON; exclusive results must never replace another file."""
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > 64 * 1024 * 1024:
        raise RecoveryError("Progress file exceeds the 64 MiB limit.")
    if path.is_symlink():
        raise RecoveryError("Progress file must not be a symbolic link.")
    fd, name = tempfile.mkstemp(prefix=".progress-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # Windows rename refuses existing destinations, including on FAT
            # and exFAT where hard links are unavailable. POSIX rename replaces
            # files, so publish with an exclusive hard link on those systems.
            if os.name == "nt":
                os.rename(temporary, path)
            else:
                os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def exclusive_job(directory: Path):
    path = directory / ".job-lock"
    if path.is_symlink():
        raise RecoveryError("Invalid job lock.")
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RecoveryError("此任务已在另一个窗口运行，请等待其结束。") from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def partial() -> dict | None:
    context = _stage.get()
    return _snapshot(context[0]["stages"].get(context[1], {}).get("partial")) if context else None


def save_partial(value: dict):
    context = _stage.get()
    if context:
        state, name, path = context
        state["stages"][name] = {"partial": _snapshot(value)}
        atomic_json(path, state)


def run_stage(state: dict, name: str, path: Path | None, function):
    if name in state["stages"] and "result" in state["stages"][name]:
        return _snapshot(state["stages"][name]["result"])
    token = _stage.set((state, name, path) if path else None)
    try:
        value = function()
    finally:
        _stage.reset(token)
    state["stages"][name] = {"result": _snapshot(value)}
    if path:
        atomic_json(path, state)
    return value
