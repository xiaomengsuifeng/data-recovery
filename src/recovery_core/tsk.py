from __future__ import annotations

import os
import io
import codecs
import ctypes
import locale
import math
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from .common import RecoveryError
from .control import checkpoint, progress
from .filesystems import identify, fat32_boot_geometry
from .journal import partial, save_partial
from .tsk_session import Fat32Session, SessionFailure

ATTRIBUTE_ID = re.compile(r"^[0-9]+-128-[0-9]+$")
REGULAR_BODY_MODE = re.compile(r"^[r-]/r[rwxstST-]{9}$")
STDERR_LIMIT = 1024 * 1024
PIPE_CHUNK_BYTES = 64 * 1024
EXFAT_DIRECTORY_LIMIT = 2000
EXFAT_DIRECTORY_QUEUE_LIMIT = 100000
EXFAT_DIRECTORY_CANDIDATE_LIMIT = 100000
METADATA_DIRECTORY_LIMIT = 100000
METADATA_CANDIDATE_LIMIT = 100000
METADATA_WARNING_LIMIT = 100000
FAT32_CAPABILITY = "fat32-recovery-v3"


def _output_encoding() -> str:
    # Windows TSK uses setlocale(LC_ALL, "") and wide printf in text mode;
    # redirected listings use the native ANSI code page, not Python's UTF-8
    # mode. Unix TSK writes its internal UTF-8 directly. Never guess per record.
    return locale.getencoding() if os.name == "nt" else "utf-8"


def _decode_output(data: bytes, encoding: str | None = None, *, errors="strict") -> str:
    encoding = encoding or _output_encoding()
    code_page = re.fullmatch(r"cp([0-9]+)", encoding, re.IGNORECASE)
    if os.name != "nt" or code_page is None:
        return data.decode(encoding, errors=errors)
    code_page = int(code_page[1])
    try:
        # Python's portable cp936 table omits Windows NLS mappings such as
        # Euro (80) and user-defined characters (AAA1, A140).
        return codecs.code_page_decode(code_page, data, errors, True)[0]
    except UnicodeDecodeError as error:
        # Windows also emits reversible user-defined bytes (FF -> U+F8F5)
        # that MB_ERR_INVALID_CHARS rejects. Accept these only if native
        # decoding and strict encoding reproduce every byte without best fit
        # or default-character substitution. Truncated/invalid input fails.
        convert = ctypes.WinDLL("kernel32", use_last_error=True).MultiByteToWideChar
        convert.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_char_p,
                            ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int]
        convert.restype = ctypes.c_int
        count = convert(code_page, 0, data, len(data), None, 0)
        if count <= 0:
            raise
        buffer = ctypes.create_unicode_buffer(count)
        if convert(code_page, 0, data, len(data), buffer, count) != count:
            raise
        text = buffer[:count]
        try:
            # CPython's strict native encoder uses WC_NO_BEST_FIT_CHARS and
            # rejects lpUsedDefaultChar, unlike a permissive round trip.
            encoded = codecs.code_page_encode(code_page, text, "strict")[0]
        except UnicodeError:
            raise error from None
        if encoded != data:
            raise error
        return text


def run_bounded(command: list[str], output, *, limit: int, timeout: float) -> None:
    """Copy at most limit stdout bytes and 1 MiB stderr, then reap the child.

    Both pipes are drained concurrently using threads because Windows anonymous
    pipes cannot be polled with select(). Only the stdout reader writes output;
    it is joined before this function returns or raises, so callers may safely
    close/hash the destination. TSK runs directly without a shell.
    """
    if (type(limit) is not int or limit < 0 or type(timeout) not in (int, float)
            or not math.isfinite(timeout) or timeout <= 0):
        raise RecoveryError("Invalid TSK output budget or timeout.")
    environment = dict(os.environ, LC_ALL="C", TZ="UTC")
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=environment, shell=False,
                               bufsize=0, **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
    diagnostic = bytearray()
    failures: queue.Queue[BaseException] = queue.Queue(maxsize=1)
    failed = threading.Event()
    readers: list[threading.Thread] = []

    def copy_pipe(pipe, budget: int, *, is_stdout: bool) -> None:
        try:
            remaining = budget
            while not failed.is_set():
                # One extra byte distinguishes exact-budget EOF from overflow.
                block = pipe.read(min(PIPE_CHUNK_BYTES, remaining + 1))
                if not block:
                    break
                accepted = block[:remaining]
                if is_stdout:
                    pending = memoryview(accepted)
                    while pending:
                        written = output.write(pending)
                        if written is None or written <= 0 or written > len(pending):
                            raise OSError("Destination did not accept the TSK output bytes.")
                        pending = pending[written:]
                else:
                    diagnostic.extend(accepted)
                remaining -= len(accepted)
                if len(block) > len(accepted):
                    label = "output" if is_stdout else "diagnostic output"
                    raise RecoveryError(f"TSK {label} exceeded the configured size limit.")
        except BaseException as exc:
            try:
                failures.put_nowait(exc)
            except queue.Full:
                pass
            failed.set()
        finally:
            pipe.close()

    def stop_and_reap() -> None:
        # A full pipe is never waited on before terminating its writer. Retry
        # cleanup on a second Ctrl+C so no reader can outlive the output stream.
        failed.set()
        while True:
            try:
                if process.poll() is None:
                    process.kill()
                process.wait()
                for reader in readers:
                    if reader.ident is not None:
                        reader.join()
                return
            except KeyboardInterrupt:
                continue

    try:
        for pipe, budget, is_stdout in ((process.stdout, limit, True),
                                       (process.stderr, STDERR_LIMIT, False)):
            reader = threading.Thread(target=copy_pipe, args=(pipe, budget),
                                      kwargs={"is_stdout": is_stdout},
                                      name=f"recovery-tsk-{'stdout' if is_stdout else 'stderr'}")
            readers.append(reader)
            reader.start()
        deadline = time.monotonic() + timeout
        while True:
            checkpoint()
            if failed.is_set():
                raise failures.get_nowait()
            if process.poll() is not None and all(not reader.is_alive() for reader in readers):
                break
            remaining_time = deadline - time.monotonic()
            if remaining_time <= 0:
                raise RecoveryError(f"TSK timed out after {timeout:g} seconds.")
            failed.wait(min(0.025, remaining_time))
        # Readers have finished, including the final budget check and pipe close.
        # Diagnostics may display replacement characters, but any nonempty
        # diagnostic still fails the operation; names always decode strictly.
        detail = _decode_output(diagnostic[:8192], errors="replace").strip()
        if process.returncode:
            raise RecoveryError(f"TSK exited with {process.returncode}: {detail}")
        if detail:
            raise RecoveryError(f"TSK reported a diagnostic: {detail}")
    finally:
        stop_and_reap()
        # Also close pipes for which thread startup failed.
        process.stdout.close()
        process.stderr.close()
        output.flush()


def parse_body(text: str, filesystem: str = "ntfs") -> tuple[list[dict], list[str]]:
    if filesystem not in ("ntfs", "exfat", "fat12", "fat16", "fat32"):
        raise RecoveryError("Unsupported metadata filesystem.")
    candidates, warnings = [], []
    seen = set()
    for number, line in enumerate(text.splitlines(), 1):
        checkpoint()
        if not line:
            continue
        try:
            # The filename may itself contain '|'; fixed numeric suffix fields
            # are parsed from the right, never interpreted as a destination.
            _, remaining = line.split("|", 1)
            name, inode, mode, uid, gid, size, atime, mtime, ctime, crtime = remaining.rsplit("|", 9)
            int(uid); int(gid)
            for value in (atime, mtime, ctime, crtime):
                int(value)
            size_value = int(size)
            if size_value < 0 or size_value > (1 << 63) - 1:
                raise ValueError("invalid size")
        except ValueError:
            raise RecoveryError(f"Unrecognized fls body record at line {number}.") from None
        if name.endswith(" (deleted-realloc)"):
            warnings.append(f"Skipped reallocated metadata at line {number}.")
            continue
        if not name.endswith(" (deleted)"):
            warnings.append(f"Skipped entry without deletion evidence at line {number}.")
            continue
        name = name[:-len(" (deleted)")]
        # NTFS deleted names may have unknown name type '-' while metadata still
        # identifies a regular file ('-/r...'). Neither directory metadata nor a
        # contradictory directory/symlink name type is a regular-file candidate.
        valid_inode = ATTRIBUTE_ID.fullmatch(inode) if filesystem == "ntfs" else re.fullmatch(r"[0-9]+", inode)
        if not valid_inode or not REGULAR_BODY_MODE.fullmatch(mode):
            warnings.append(f"Skipped unsupported attribute/type at line {number}.")
            continue
        if ":" in name or any(ord(c) < 32 for c in name):
            warnings.append(f"Skipped named stream or control-character name at line {number}.")
            continue
        key = inode, name
        if key in seen:
            continue
        seen.add(key)
        candidates.append({"inode": inode, "observed_path": name, "size": size_value,
                           "original_path": name, "path_evidence": "filesystem_entry",
                           "warnings": [], "kind": "file"})
        if filesystem == "exfat":
            candidates[-1]["recovery_method"] = "exfat_metadata"
        elif filesystem in ("fat12", "fat16", "fat32"):
            if size_value > 0xffffffff:
                raise RecoveryError(f"Invalid {filesystem.upper()} file size at line {number}.")
            item = candidates[-1]
            item["recovery_method"] = filesystem + "_metadata"
            item["path_evidence"] = filesystem + "_directory_entry_unverified"
            item["warnings"].append(f"{filesystem.upper()} 删除可能清除簇链；引擎按残留记录推测数据位置，导出后需核对内容。")
            # fls substitutes '_' for a deleted 8.3 name's erased first byte.
            # It does not distinguish that placeholder from a literal '_'.
            # Be conservative for any affected component, including parents.
            if any(part.startswith("_") for part in name.replace("\\", "/").split("/")):
                item["original_path"] = None
                item["path_evidence"] = filesystem + "_name_incomplete"
                item["warnings"].append(f"{filesystem.upper()} 路径含下划线开头的名称，可能缺少短文件名首字符；保留观察路径，不猜测原名。")
            else:
                item["warnings"].append(f"{filesystem.upper()} 名称来自残留目录项，长文件名关联未经独立原件验证。")
    return candidates, warnings


class Tsk:
    def __init__(self, binary_directory: Path | None = None, timeout: float = 120, *,
                 exfat_directory_only: bool = False):
        if type(exfat_directory_only) is not bool:
            raise RecoveryError("Invalid exFAT directory scan option.")
        self.exfat_directory_only = exfat_directory_only
        self.timeout = timeout
        self.executables = {}
        self.versions = {}
        for name in ("fls", "icat"):
            if binary_directory:
                binary = binary_directory / (name + (".exe" if os.name == "nt" else ""))
                executable = str(binary.resolve()) if binary.is_file() else None
            else:
                executable = shutil.which(name)
            if not executable:
                raise RecoveryError(f"Missing TSK tool '{name}'. Install The Sleuth Kit or use --tsk-bin.")
            self.executables[name] = executable
            with io.BytesIO() as output:
                run_bounded([executable, "-V"], output, limit=4096, timeout=10)
                output.seek(0)
                self.versions[name] = _decode_output(output.read()).strip()
        if self.versions["fls"] != self.versions["icat"]:
            raise RecoveryError("fls and icat versions differ; use tools from the same release.")
        helper = Path(self.executables["fls"]).with_name("fat32-scan.exe" if os.name == "nt" else "fat32-scan")
        if helper.is_file():
            with io.BytesIO() as output:
                run_bounded([str(helper), "--version"], output, limit=4096, timeout=10)
                version = _decode_output(output.getvalue()).strip()
            if version != self.versions["fls"]:
                raise RecoveryError("FAT32 helper and TSK versions differ; use tools from the same release.")
            self.executables["fat32-scan"] = str(helper)
            self.versions["fat32-scan"] = version
            with io.BytesIO() as output:
                try:
                    run_bounded([str(helper), "--capabilities"], output, limit=4096, timeout=10)
                except RecoveryError as exc:
                    # The original listing-only helper rejects unknown arguments.
                    # Do not treat timeouts, corrupt output or other failures as legacy support.
                    if "Expected image, positive sector size, and nonnegative sector offset." not in str(exc):
                        raise
                else:
                    capability = _decode_output(output.getvalue()).strip()
                    if capability != FAT32_CAPABILITY:
                        raise RecoveryError("Unsupported FAT32 helper capabilities; use the matching portable package.")
                    self.versions["fat32-recovery"] = capability

    def validate_source(self, image: Path, offset: int, sector_size: int) -> None:
        if identify(image, offset, sector_size) != "fat32":
            return
        volume = fat32_boot_geometry(image, offset, sector_size)
        enhanced = (getattr(self, "versions", {}).get("fat32-recovery") == FAT32_CAPABILITY
                    and "fat32-scan" in self.executables)
        if (volume.active_fat or volume.cluster_size > 32768 or volume.boot_sector) and not enhanced:
            raise RecoveryError("此 FAT32 备份引导、活动 FAT 或大簇布局需要新版 FAT32 恢复引擎；请使用最新便携包。")

    def command(self, tool: str, image: Path, offset: int, sector_size: int) -> list[str]:
        return [self.executables[tool], "-i", "raw", "-f", identify(image, offset, sector_size), "-b", str(sector_size),
                "-o", str(offset)]

    def _listing(self, image: Path, offset: int, sector_size: int, *, directories=False,
                 inode: str | None = None, prefix="/", single_directory=False) -> str:
        if inode is not None and not re.fullmatch(r"[0-9]+", inode):
            raise RecoveryError("Invalid directory record.")
        limit = (64 if directories is None and not single_directory else 32) * 1024 * 1024
        session = getattr(self, "_fat32_session", None)
        if session is not None:
            if (not prefix.startswith("/") or not prefix.endswith("/")
                    or any(ord(c) < 32 or c in ":\\" for c in prefix)
                    or any(part in (".", "..") for part in prefix.split("/"))):
                raise RecoveryError("Invalid FAT32 directory prefix.")
            if single_directory and inode is not None:
                request = f"DIR\t{inode}\t{prefix}\n"
            elif inode is None and directories is None and prefix == "/":
                request = "ROOT\t/\n"
            else:
                raise RecoveryError("Unsupported FAT32 helper listing request.")
            raw, diagnostic, code = session.listing(request.encode("utf-8"), limit=limit, timeout=self.timeout)
            detail = _decode_output(diagnostic[:8192], errors="replace").strip()
            # A raw-read failure invalidates the helper's entire cached image,
            # unlike a damaged directory. Preserve the unvisited resume queue.
            # Inspect all bounded diagnostic bytes, not only the display prefix.
            if b"FAT32 source read failed during directory listing." in diagnostic:
                raise SessionFailure(f"FAT32 helper source read failed: {detail}")
            if code:
                raise RecoveryError(f"TSK exited with {code}: {detail}")
            if diagnostic:
                raise RecoveryError(f"TSK reported a diagnostic: {detail}")
            try:
                return _decode_output(raw)
            except UnicodeError as exc:
                raise RecoveryError(f"fls output is not valid {_output_encoding()}; refusing ambiguous names.") from exc
        command = self.command("fls", image, offset, sector_size)
        if not single_directory:
            command += ["-r", "-d"]
            if directories is not None:
                command += ["-D" if directories else "-F"]
        command += ["-m", prefix, str(image)]
        if inode is not None:
            command.append(inode)
        with io.BytesIO() as output:
            # A combined recursive listing replaces two separately bounded
            # file/directory listings. Keep their aggregate output allowance.
            run_bounded(command, output, limit=limit, timeout=self.timeout)
            output.seek(0)
            encoding = _output_encoding()
            try:
                text = _decode_output(output.read(), encoding)
            except UnicodeError as exc:
                raise RecoveryError(f"fls output is not valid {encoding}; refusing ambiguous names.") from exc
        return text

    def scan(self, image: Path, offset: int, sector_size: int) -> tuple[list[dict], list[str]]:
        self.validate_source(image, offset, sector_size)
        helper = getattr(self, "executables", {}).get("fat32-scan")
        if helper and identify(image, offset, sector_size) == "fat32":
            # One FS context retains TSK's parent/orphan caches. The ordinary
            # queue still verifies every discovered directory individually.
            if getattr(self, "_fat32_session", None) is not None:
                raise RecoveryError("FAT32 backend is already scanning.")
            with Fat32Session([helper, str(image), str(sector_size), str(offset)]) as session:
                self._fat32_session = session
                try:
                    return self._scan(image, offset, sector_size)
                finally:
                    self._fat32_session = None
        return self._scan(image, offset, sector_size)

    def _scan(self, image: Path, offset: int, sector_size: int) -> tuple[list[dict], list[str]]:
        self.traversal_summary = None
        filesystem = identify(image, offset, sector_size)
        progress("scan", message="查找已删除的文件记录")
        if (filesystem == "exfat" and getattr(self, "exfat_directory_only", False)
                and re.fullmatch(r"\\\\\.\\[A-Za-z]:", str(image))):
            return self._scan_exfat_directories(image, offset, sector_size)
        saved = partial()
        candidates, warnings, visited, pending, discovered = [], [], set(), deque(), set()
        failed = 0
        budget_reached = root_listing_completed = False
        if saved is not None:
            budget_reached, root_listing_completed = self._validate_traversal_checkpoint(saved, filesystem)
            candidates, warnings = saved["candidates"], saved["warnings"]
            visited = set(saved["visited"])
            discovered.update(visited)
            failed = saved.get("failed", sum(w.startswith("Deleted directory ")
                                              and "could not be fully traversed:" in w for w in warnings))
            for inode, path in saved["queue"]:
                if inode not in discovered:
                    discovered.add(inode)
                    pending.append((inode, path))
            if len(discovered) > METADATA_DIRECTORY_LIMIT:
                raise RecoveryError("Invalid directory traversal checkpoint.")
        known = {(item["inode"], item["observed_path"]) for item in candidates}

        def add_listing(listing):
            nonlocal budget_reached
            for item, directory, notices in self._metadata_records(listing, filesystem):
                if len(warnings) + len(notices) > METADATA_WARNING_LIMIT:
                    raise RecoveryError("Metadata diagnostics exceeded the configured size limit.")
                warnings.extend(notices)
                if item:
                    key = item["inode"], item["observed_path"]
                    if key not in known:
                        if len(candidates) >= METADATA_CANDIDATE_LIMIT:
                            budget_reached = True
                            warnings.append("Candidate limit reached during directory traversal; some records remain unprocessed.")
                            return False
                        known.add(key)
                        candidates.append(item)
                if directory and directory[0] not in discovered:
                    if len(discovered) >= METADATA_DIRECTORY_LIMIT:
                        budget_reached = True
                        warnings.append(f"Directory traversal reached its {METADATA_DIRECTORY_LIMIT:,}-unique-record budget; some paths remain unvisited.")
                        return False
                    discovered.add(directory[0])
                    pending.append(directory)
            return True

        def save():
            # Persist only completed directories. Cancellation during a listing
            # leaves its original queue entry available to a later image resume.
            # Like content scans, retain each safe snapshot but coalesce disk
            # writes; run_stage flushes deferred state on failure/cancellation.
            if not re.fullmatch(r"\\\\\.\\[A-Za-z]:", str(image)):
                save_partial(dict(candidates=candidates, warnings=warnings,
                                  queue=[list(item) for item in pending], visited=sorted(visited), failed=failed,
                                  budget_reached=budget_reached, root_listing_completed=root_listing_completed),
                             min_interval=1)

        if saved is None:
            # Retain TSK's whole-volume orphan search, but perform it only once.
            # Completion means every root output record was processed, not just
            # that fls exited successfully. A budget stop can leave an unseen tail.
            root_listing_completed = add_listing(self._listing(image, offset, sector_size, directories=None))
        save()
        while pending and not budget_reached:
            checkpoint()
            inode, path = pending[0]
            progress("directories", len(visited), len(discovered), path)
            try:
                # All entries are needed here: an allocated child directory can
                # connect a deleted parent to more deleted files. No recursion
                # avoids repeatedly searching already-discovered subtrees.
                listing = self._listing(image, offset, sector_size, inode=inode,
                                        prefix=path.rstrip("/") + "/", single_directory=True)
                add_listing(listing)
            except SessionFailure:
                # A dead or desynchronised process cannot verify remaining
                # directories. End the scan instead of counting them visited.
                raise
            except (RecoveryError, OSError) as exc:
                failed += 1
                if len(warnings) >= METADATA_WARNING_LIMIT:
                    raise RecoveryError("Metadata diagnostics exceeded the configured size limit.") from exc
                warnings.append(f"Deleted directory {inode} could not be fully traversed: {exc}")
            if budget_reached:
                save()
                break
            visited.add(inode)
            pending.popleft()
            save()
        self.traversal_summary = {
            "strategy": "full_metadata", "root_listing_completed": root_listing_completed,
            "directories_discovered": len(discovered), "directories_visited": len(visited),
            "directories_failed": failed, "directories_pending": len(pending),
            "budget_reached": budget_reached,
            "complete": root_listing_completed and not pending and not failed and not budget_reached,
        }
        progress("directories", len(visited), len(discovered),
                 "已发现目录遍历完成" if self.traversal_summary["complete"] else "目录遍历存在未完成范围")
        return candidates, warnings

    @staticmethod
    def _validate_traversal_checkpoint(saved, filesystem):
        """Validate checkpoint contents and recover conservative completion state."""
        fields = {"candidates", "warnings", "queue", "visited"}
        state_fields = {"failed", "budget_reached", "root_listing_completed"}
        if (not isinstance(saved, dict) or set(saved) not in (fields, fields | {"failed"}, fields | state_fields)
                or any(not isinstance(saved[key], list) for key in fields)
                or len(saved["candidates"]) > METADATA_CANDIDATE_LIMIT
                or len(saved["queue"]) > METADATA_DIRECTORY_LIMIT
                or len(saved["visited"]) > METADATA_DIRECTORY_LIMIT
                or len(saved["warnings"]) > METADATA_WARNING_LIMIT
                or any(not isinstance(w, str) for w in saved["warnings"])
                or any(not isinstance(i, str) or not re.fullmatch(r"[0-9]{1,20}", i) for i in saved["visited"])
                or any(not isinstance(p, list) or len(p) != 2 or not isinstance(p[0], str)
                       or not re.fullmatch(r"[0-9]{1,20}", p[0]) or not isinstance(p[1], str)
                       or not p[1].startswith("/") or any(ord(c) < 32 or c in ":\\" for c in p[1])
                       or any(part in (".", "..") for part in p[1].split("/")) for p in saved["queue"])
                or type(saved.get("failed", 0)) is not int
                or not 0 <= saved.get("failed", 0) <= len(saved["visited"])
                or ("budget_reached" in saved and
                    (type(saved["budget_reached"]) is not bool
                     or type(saved["root_listing_completed"]) is not bool))):
            raise RecoveryError("Invalid directory traversal checkpoint.")
        pattern = ATTRIBUTE_ID if filesystem == "ntfs" else re.compile(r"[0-9]{1,20}")
        for item in saved["candidates"]:
            if (not isinstance(item, dict) or not isinstance(item.get("inode"), str)
                    or not pattern.fullmatch(item["inode"])
                    or not isinstance(item.get("observed_path"), str) or not item["observed_path"]
                    or type(item.get("size")) is not int or not 0 <= item["size"] < 1 << 63
                    or item.get("kind") != "file"):
                raise RecoveryError("Invalid directory traversal checkpoint candidate.")
        budget_warning = any(
            w.startswith(("Candidate limit reached during directory traversal",
                          "Directory traversal reached its "))
            or w == "Deleted directory traversal reached its 2,000-record limit; some paths remain unvisited."
            for w in saved["warnings"])
        if "budget_reached" in saved:
            budget_reached = saved["budget_reached"]
            root_listing_completed = saved["root_listing_completed"]
            if (not budget_reached and (not root_listing_completed or budget_warning)):
                raise RecoveryError("Inconsistent directory traversal checkpoint state.")
            return budget_reached, root_listing_completed
        # Legacy checkpoints without a limit warning were saved after root
        # processing. A recorded limit gives no proof that its tail was parsed.
        return budget_warning, not budget_warning

    @staticmethod
    def _metadata_records(text, filesystem):
        """Validate combined body records before classifying real directories."""
        for number, line in enumerate(text.splitlines(), 1):
            checkpoint()
            if not line:
                continue
            children, notices = parse_body(line, filesystem)
            if children:
                yield children[0], None, notices
                continue
            _, rest = line.split("|", 1)
            name, inode, mode, *_ = rest.rsplit("|", 9)
            deleted, reallocated = name.endswith(" (deleted)"), name.endswith(" (deleted-realloc)")
            path = name[:-len(" (deleted)")] if deleted else name
            valid_inode = re.fullmatch(r"[0-9]{1,20}(?:-144-[0-9]+)?" if filesystem == "ntfs"
                                      else r"[0-9]{1,20}", inode)
            if not reallocated and re.fullmatch(r"[d-]/d[rwxstST-]{9}", mode):
                if (valid_inode and path.startswith("/")
                        and not any(ord(c) < 32 or c in ":\\" for c in path)
                        and not any(p in (".", "..") for p in path.split("/"))):
                    yield None, (inode.split("-")[0], path), []
                else:
                    yield None, None, [f"Skipped unsafe or unsupported directory at body line {number}."]
            elif deleted or reallocated:
                yield None, None, notices

    def _scan_exfat_directories(self, image: Path, offset: int, sector_size: int) -> tuple[list[dict], list[str]]:
        """Explicit live-volume scope; do not enter TSK's virtual orphan directory."""
        candidates, known = [], set()
        warnings = ["快速扫描范围仅包含可达目录，未做全卷孤立记录搜索；可选择完整搜索，或先采集镜像再扫描。"]

        def add_warnings(notices):
            # Keep a slot for the incomplete-scope diagnostic, shared across
            # directory errors and skipped records throughout this scan.
            if len(warnings) + len(notices) >= METADATA_WARNING_LIMIT:
                warnings.append(f"快速扫描达到 {METADATA_WARNING_LIMIT:,} 条诊断记录的上限，部分目录项尚未处理。")
                return False
            warnings.extend(notices)
            return True

        pending = deque([("2", "/")])  # TSK's exFAT root inode.
        discovered, visited = {"2"}, set()
        while pending:
            checkpoint()
            if len(visited) >= EXFAT_DIRECTORY_LIMIT:
                warnings.append(f"快速扫描达到 {EXFAT_DIRECTORY_LIMIT:,} 个目录的上限，部分目录尚未扫描。")
                break
            inode, prefix = pending.popleft()
            progress("directories", len(visited), 0, prefix)
            try:
                listing = self._listing(image, offset, sector_size, inode=inode, prefix=prefix,
                                        single_directory=True)
                for line in listing.splitlines():
                    checkpoint()
                    if not line:
                        continue
                    # Validate every body record, including allocated entries;
                    # only parse_body can create deleted-file candidates.
                    children, notices = parse_body(line, "exfat")
                    for item in children:
                        key = item["inode"], item["observed_path"]
                        if key in known:
                            continue
                        if len(candidates) >= EXFAT_DIRECTORY_CANDIDATE_LIMIT:
                            warnings.append(f"快速扫描达到 {EXFAT_DIRECTORY_CANDIDATE_LIMIT:,} 个候选的上限，部分目录项尚未处理。")
                            return candidates, warnings
                        known.add(key)
                        candidates.append(item)
                    if children:
                        continue
                    _, rest = line.split("|", 1)
                    name, child_inode, mode, *_ = rest.rsplit("|", 9)
                    deleted = name.endswith(" (deleted)")
                    reallocated = name.endswith(" (deleted-realloc)")
                    path = name[:-len(" (deleted)")] if deleted else name
                    if (not reallocated and re.fullmatch(r"[d-]/d[rwxstST-]{9}", mode)
                            and re.fullmatch(r"[0-9]{1,20}", child_inode)
                            and path.startswith(prefix) and path != prefix
                            and not any(ord(c) < 32 or c in ":\\" for c in path)
                            and not any(p in (".", "..") for p in path.split("/"))):
                        if child_inode in discovered:
                            continue
                        if len(pending) >= EXFAT_DIRECTORY_QUEUE_LIMIT:
                            warnings.append(f"快速扫描达到 {EXFAT_DIRECTORY_QUEUE_LIMIT:,} 个待处理目录的上限，部分目录尚未扫描。")
                            return candidates, warnings
                        discovered.add(child_inode)
                        pending.append((child_inode, path.rstrip("/") + "/"))
                    elif deleted or reallocated:
                        if not add_warnings(notices):
                            return candidates, warnings
            except (RecoveryError, OSError) as exc:
                if inode == "2":
                    raise
                if not add_warnings([f"目录 {prefix}（记录 {inode}）未能完整扫描：{exc}"]):
                    return candidates, warnings
            visited.add(inode)
        return candidates, warnings

    def extract(self, image: Path, offset: int, sector_size: int, inode: str,
                output, limit: int) -> None:
        filesystem = identify(image, offset, sector_size)
        valid = ATTRIBUTE_ID.fullmatch(inode) if filesystem == "ntfs" else re.fullmatch(r"[0-9]+", inode)
        if not valid:
            raise RecoveryError("Invalid or unsupported filesystem record identifier.")
        if filesystem == "fat32":
            self.validate_source(image, offset, sector_size)
            if getattr(self, "versions", {}).get("fat32-recovery") == FAT32_CAPABILITY:
                command = [self.executables["fat32-scan"], "--extract", str(image),
                           str(sector_size), str(offset), inode]
                run_bounded(command, output, limit=limit, timeout=self.timeout)
                return
        command = self.command("icat", image, offset, sector_size)
        command += ["-r", str(image), inode]
        run_bounded(command, output, limit=limit, timeout=self.timeout)

    def extract_bitmap(self, image: Path, offset: int, sector_size: int, output, limit: int) -> None:
        # A fixed NTFS metadata record, never a user-controlled candidate ID.
        command = self.command("icat", image, offset, sector_size) + [str(image), "6"]
        run_bounded(command, output, limit=limit, timeout=self.timeout)

    def extract_log_metadata(self, image: Path, offset: int, sector_size: int, record: int, output, limit: int) -> None:
        if type(record) is not int or record not in (0, 2):
            raise RecoveryError("Only the fixed $MFT and $LogFile records are supported.")
        command = self.command("icat", image, offset, sector_size) + [str(image), str(record)]
        run_bounded(command, output, limit=limit, timeout=self.timeout)
