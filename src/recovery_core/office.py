"""Conservative, contiguous DOCX/XLSX carving in unallocated image clusters."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .carving import geometry, allocation_bitmap, free_runs, _unallocated
from .common import RecoveryError
from .control import checkpoint, progress
from .filesystems import identify
from .journal import partial, save_partial
from .ooxml import InvalidOffice, inspect_office, MAX_OFFICE_BYTES, MAX_EXPANDED_BYTES, EndRecordIndex

SIGNATURE = b"PK\x03\x04"
SCAN_BLOCK = 1024 * 1024
READ_BLOCK = 64 * 1024
MAX_SIGNATURE_CHECKS = 100000
VALIDATION = "zip_structure_crc_and_opc"


def observed_path(start: int, kind: str) -> str:
    return f"/Carved/Office/{kind}_{start:016x}.{kind}"


def validate_candidate(candidate: dict) -> None:
    if not isinstance(candidate, dict):
        raise RecoveryError("Invalid Office carving candidate.")
    info = candidate.get("carving")
    if not isinstance(info, dict) or info.get("format") not in ("docx", "xlsx"):
        raise RecoveryError("Invalid Office carving descriptor.")
    start = info.get("image_offset")
    if (type(start) is not int or not 0 <= start < 1 << 63
            or type(candidate.get("size")) is not int or not 22 <= candidate["size"] <= MAX_OFFICE_BYTES
            or candidate.get("recovery_method") != "office_carving"
            or candidate.get("inode") is not None or candidate.get("original_path") is not None
            or candidate.get("kind") != "file" or candidate.get("path_evidence") != "content_signature_only"
            or candidate.get("observed_path") != observed_path(start, info["format"])
            or not isinstance(info.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", info["sha256"])
            or info.get("allocation") != "unallocated_clusters" or info.get("validation") != VALIDATION):
        raise RecoveryError("Invalid or unsupported Office carving candidate.")


def scan_office(image: Path, offset: int, sector_size: int, *, backend, max_candidates: int):
    volume = geometry(image, offset, sector_size)
    progress("office", message="读取文档扫描的未分配空间信息")
    bitmap = allocation_bitmap(image, offset, sector_size, volume, backend)
    volume_bytes = volume.end - volume.start
    # Charge both parsing reads and decompression to a resumable global budget.
    # A small image can still contain one highly compressed supported document.
    initial_budget = 4 * volume_bytes + MAX_EXPANDED_BYTES
    budget = [initial_budget]
    candidates = []
    cursor = accepted_end = volume.start
    scanned_bytes = attempts = 0
    saved = partial()
    if saved is not None:
        fields = {"candidates", "cursor", "accepted_end", "scanned_bytes", "attempts", "budget"}
        if not isinstance(saved, dict) or set(saved) != fields:
            raise RecoveryError("Invalid Office scan checkpoint.")
        candidates, cursor, accepted_end = saved["candidates"], saved["cursor"], saved["accepted_end"]
        scanned_bytes, attempts, budget[0] = saved["scanned_bytes"], saved["attempts"], saved["budget"]
        if (not isinstance(candidates, list) or len(candidates) > max_candidates
                or any(type(value) is not int for value in (cursor, accepted_end, scanned_bytes, attempts, budget[0]))
                or not volume.start <= cursor <= volume.end or not volume.start <= accepted_end <= volume.end
                or not 0 <= scanned_bytes <= volume_bytes or not 0 <= attempts <= MAX_SIGNATURE_CHECKS
                or not 0 <= budget[0] <= initial_budget or attempts < len(candidates)):
            raise RecoveryError("Invalid Office scan checkpoint counters.")
        previous_end = volume.start
        for candidate in candidates:
            validate_candidate(candidate)
            start = candidate["carving"]["image_offset"]
            end = start + candidate["size"]
            if (not previous_end <= start < cursor or not _unallocated(bitmap, volume, start, end)):
                raise RecoveryError("Invalid saved Office candidate range.")
            previous_end = end
        if not previous_end <= accepted_end <= max(cursor, previous_end):
            raise RecoveryError("Invalid Office scan checkpoint accepted range.")
    with image.open("rb") as stream:
        for start, end in free_runs(bitmap, volume):
            if cursor >= end:
                continue
            position = max(start, cursor)
            end_records = EndRecordIndex(stream, end, budget)
            accepted_end = max(accepted_end, start)
            tail = b""
            if position > start:
                stream.seek(max(start, position - 3))
                tail = stream.read(min(3, position - start))
            while position < end:
                progress("office", position - volume.start, volume_bytes, "查找 DOCX / XLSX 文档内容")
                checkpoint()
                stream.seek(position)
                size = min(SCAN_BLOCK, end - position)
                block = stream.read(size)
                if len(block) != size:
                    raise RecoveryError("Source image became unreadable during Office scanning.")
                scanned_bytes += len(block)
                data = tail + block
                base = position - len(tail)
                search = 0
                while (found := data.find(SIGNATURE, search)) != -1:
                    checkpoint()
                    search = found + len(SIGNATURE)
                    absolute = base + found
                    if absolute < accepted_end:
                        continue
                    attempts += 1
                    if attempts > MAX_SIGNATURE_CHECKS:
                        raise RecoveryError("Office signature count limit exceeded; scan incomplete.")
                    try:
                        info = inspect_office(stream, absolute, end, budget=budget, end_records=end_records)
                    except InvalidOffice:
                        continue
                    if len(candidates) >= max_candidates:
                        raise RecoveryError("Office carving exceeds --max-candidates; increase it explicitly.")
                    candidates.append({
                        "inode": None, "kind": "file", "size": info["size"],
                        "observed_path": observed_path(absolute, info["format"]), "original_path": None,
                        "path_evidence": "content_signature_only", "recovery_method": "office_carving",
                        "carving": {"format": info["format"], "image_offset": absolute,
                                    "sha256": info["sha256"], "allocation": "unallocated_clusters",
                                    "validation": VALIDATION},
                        "warnings": ["按文档内容生成名称，原文件名与目录未知。",
                                     "ZIP 结构、CRC 与文档部件关系通过；尚未证明与删除前内容一致，可能与其他候选重复。"],
                    })
                    accepted_end = absolute + info["size"]
                tail = data[-3:]
                position += len(block)
                save_partial(dict(candidates=candidates, cursor=position, accepted_end=accepted_end,
                                  scanned_bytes=scanned_bytes, attempts=attempts, budget=budget[0]), min_interval=1)
    progress("office", volume_bytes, volume_bytes, "Office 文档内容扫描完成")
    return candidates, {
        "status": "completed", "formats": ["docx", "xlsx"],
        "scope": identify(image, offset, sector_size) + "_unallocated_clusters",
        "candidate_count": len(candidates), "scanned_bytes": scanned_bytes,
        "signature_checks": attempts, "max_file_bytes": MAX_OFFICE_BYTES,
        "max_expanded_bytes": MAX_EXPANDED_BYTES,
    }


def extract_office(image: Path, offset: int, sector_size: int, candidate: dict, output, *, backend) -> None:
    validate_candidate(candidate)
    volume = geometry(image, offset, sector_size)
    start = candidate["carving"]["image_offset"]
    end = start + candidate["size"]
    bitmap = allocation_bitmap(image, offset, sector_size, volume, backend)
    if not _unallocated(bitmap, volume, start, end):
        raise RecoveryError("Office byte range is outside unallocated clusters; rescan the image.")
    with image.open("rb") as stream:
        try:
            info = inspect_office(stream, start, end)
        except InvalidOffice as exc:
            raise RecoveryError(f"Office candidate no longer validates: {exc}") from exc
        if (info["size"] != candidate["size"] or info["sha256"] != candidate["carving"]["sha256"]
                or info["format"] != candidate["carving"]["format"]):
            raise RecoveryError("Office candidate differs from its scan; rescan the image.")
        stream.seek(start)
        remaining = candidate["size"]
        digest = hashlib.sha256()
        while remaining:
            checkpoint()
            block = stream.read(min(READ_BLOCK, remaining))
            if not block:
                raise RecoveryError("Source image became unreadable during Office extraction.")
            if output.write(block) != len(block):
                raise RecoveryError("Short write during Office extraction; the saved result is partial.")
            digest.update(block)
            remaining -= len(block)
        if digest.hexdigest() != info["sha256"]:
            raise RecoveryError("Office bytes changed during extraction; the saved result is partial.")
