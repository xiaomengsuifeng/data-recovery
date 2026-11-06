"""Bounded, passive previews. Never launches recovered files or evaluates markup."""
from __future__ import annotations

import codecs
import io
from pathlib import Path
import struct
import zipfile
from xml.etree import ElementTree

from .common import RecoveryError, check_identity, read_json
from .control import checkpoint
from .service import _validate_candidates, extract_candidate, validate_geometry
from .windows import ensure_safe_locations

MAX_PREVIEW_BYTES = 32 * 1024 * 1024
MAX_TEXT = 32000
MAX_PREVIEW_ZIP_ENTRIES = 4096
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif", ".tif", ".tiff"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".log", ".xml", ".html", ".ini", ".py", ".js", ".css", ".yaml", ".yml"}


def _check_zip_directory(data: bytes) -> None:
    """Bound directory objects before ZipFile builds them; leave contents to it."""
    checkpoint()
    end = len(data) - 22
    if not (end >= 0 and data[end:end + 4] == b"PK\x05\x06" and data[-2:] == b"\0\0"):
        end = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if end < 0 or end + 22 > len(data):
        raise zipfile.BadZipFile("Missing ZIP end record")
    count = struct.unpack_from("<H", data, end + 10)[0]
    size = struct.unpack_from("<I", data, end + 12)[0]
    directory_end = end
    # Match ZipFile's supported ZIP64 footer layout, including prefixed ZIPs.
    # Central-directory offsets are relative to the archive, not necessarily
    # to the beginning of data, so locate it from the actual footer position.
    if end >= 76 and data[end - 20:end - 16] == b"PK\x06\x07" and data[end - 76:end - 72] == b"PK\x06\x06":
        count, size = struct.unpack_from("<QQ", data, end - 76 + 32)
        directory_end -= 76
    position = directory_end - size
    if position < 0:
        raise zipfile.BadZipFile("Invalid ZIP directory size")
    if count > MAX_PREVIEW_ZIP_ENTRIES:
        raise RecoveryError("文档包含过多 ZIP 项（最多 4,096 项），暂不展开预览。")
    count = 0
    # Do not trust the declared count: ZipFile reads all entries in size bytes.
    while position < directory_end:
        checkpoint()
        if count >= MAX_PREVIEW_ZIP_ENTRIES:
            raise RecoveryError("文档包含过多 ZIP 项（最多 4,096 项），暂不展开预览。")
        if position + 46 > directory_end or data[position:position + 4] != b"PK\x01\x02":
            raise zipfile.BadZipFile("Invalid ZIP directory entry")
        lengths = struct.unpack_from("<HHH", data, position + 28)
        position += 46 + sum(lengths)
        if position > directory_end:
            raise zipfile.BadZipFile("Truncated ZIP directory entry")
        count += 1
    checkpoint()


def _text_excerpt(root, limit: int) -> str:
    """Match the joined XML text prefix without constructing the full text."""
    checkpoint()
    if not limit:
        return ""
    pieces = []
    for text in filter(str.strip, root.itertext()):
        checkpoint()
        if pieces:
            pieces.append(" ")
            limit -= 1
        piece = text[:limit]
        pieces.append(piece)
        limit -= len(piece)
        if not limit:
            break
    checkpoint()
    return "".join(pieces)


def describe(data: bytes, name: str) -> dict:
    checkpoint()
    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return {"kind": "image", "data": data, "note": "可显示的图像不代表文件与删除前完全一致。"}
    if suffix in {".docx", ".xlsx", ".pptx", ".odt"}:
        try:
            _check_zip_directory(data)
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if suffix == ".docx":
                    chosen = ["word/document.xml"]
                elif suffix == ".xlsx":
                    chosen = [n for n in names if n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/sheet")][:12]
                elif suffix == ".pptx":
                    chosen = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))[:12]
                else:
                    chosen = ["content.xml"]
                pieces = []
                remaining = MAX_TEXT
                for name in chosen:
                    checkpoint()
                    info = archive.getinfo(name)
                    if info.file_size > 2 * 1024 * 1024:
                        raise RecoveryError("文档内容过大，暂不展开预览。")
                    raw = archive.read(name)
                    checkpoint()
                    if b"\0" in raw or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                        raise RecoveryError("此文档包含不支持的 XML 声明。")
                    root = ElementTree.fromstring(raw)
                    # Continue parsing every selected member even after the
                    # text limit, so later XML/CRC failures remain visible.
                    text = _text_excerpt(root, remaining)
                    pieces.append(text)
                    remaining = max(0, remaining - len(text) - 2)
                checkpoint()
                return {"kind": "text", "text": "\n\n".join(pieces)[:MAX_TEXT], "note": "文档文字摘录；未执行宏，未还原排版。"}
        except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, OSError) as exc:
            return {"kind": "text", "text": "文档结构未能解析。可以尝试保存文件后检查。", "note": str(exc)}
    if suffix in TEXT_EXTENSIONS:
        # Four-byte characters plus a BOM must still yield MAX_TEXT characters.
        sample = data[:MAX_TEXT * 4 + 4]
        for encoding in ("utf-8-sig", "utf-16" if sample[:2] in (b"\xff\xfe", b"\xfe\xff") else "gb18030"):
            try:
                # An unfinished character at the sampling boundary is not an
                # encoding failure. At actual EOF it must still be rejected.
                decoder = codecs.getincrementaldecoder(encoding)()
                value = decoder.decode(sample, final=len(sample) == len(data))
                if "\0" not in value:
                    return {"kind": "text", "text": value[:MAX_TEXT], "note": "文字预览最多显示 32,000 个字符。"}
            except UnicodeError:
                pass
    lines = []
    for start in range(0, min(len(data), 2048), 16):
        block = data[start:start + 16]
        readable = "".join(chr(b) if 32 <= b < 127 else "." for b in block)
        lines.append(f"{start:08x}  {block.hex(' '):47}  {readable}")
    return {"kind": "text", "format": "hex", "text": "\n".join(lines),
            "note": "内容未能按支持的格式显示；以下为前 2 KiB 字节，仍可保存文件。"}


def preview(session: Path, candidate_id: str, backend) -> dict:
    report = read_json(session / "session.json")
    _validate_candidates(report.get("candidates"))
    selected = [item for item in report["candidates"] if item["id"] == candidate_id]
    if len(selected) != 1:
        raise RecoveryError("预览目标不存在。")
    item = selected[0]
    if item["size"] > MAX_PREVIEW_BYTES:
        raise RecoveryError("此文件超过 32 MiB 预览上限。可直接选择并保存，恢复不受此预览限制。")
    if backend.versions != report["backend"]["versions"]:
        raise RecoveryError("恢复引擎版本已变化，请重新扫描。")
    check_identity(report["source"])
    ensure_safe_locations(report["source"], session)
    if (item.get("recovery_method") in ("fat12_metadata", "fat16_metadata", "fat32_metadata")
            and report["source"].get("kind") != "windows_volume"):
        validate_geometry(Path(report["source"]["path"]), report["offset"], report["sector_size"])
    with io.BytesIO() as output:
        extract_candidate(Path(report["source"]["path"]), report["offset"], report["sector_size"],
                          item, output, backend=backend)
        data = output.getvalue()
    check_identity(report["source"])
    result = describe(data, item["original_path"] or item["observed_path"])
    if item.get("recovery_method") in ("png_carving", "jpeg_carving", "office_carving"):
        result["note"] = "深度扫描生成名称，原名与目录未知。 " + result["note"]
        if item.get("recovery_method") == "office_carving":
            result["note"] = "ZIP 结构与 CRC 通过不代表文档正文与删除前一致。 " + result["note"]
        if item.get("carving", {}).get("reconstructed"):
            format_name = item['carving']['format'].upper()
            result["note"] = format_name + " 碎片推测重组，可能存在错误拼接，请核对图片内容。 " + result["note"]
    if item.get("recovery_method") == "ntfs_log":
        result["note"] = "旧日志关联的历史文件，内容仍需核对。 " + result["note"]
        if item["content_status"] == "fragment":
            info = item["ntfs_log"]
            result["note"] = (f"不完整片段：原文件 {info['original_size']} 字节，从字节 {info['file_offset']} 开始，"
                              f"本片段 {item['size']} 字节。 " + result["note"])
    if item.get("recovery_method") in ("fat12_metadata", "fat16_metadata", "fat32_metadata"):
        filesystem = item['recovery_method'].removesuffix('_metadata').upper()
        result["note"] = filesystem + " 删除记录提取，簇链和名称可能不完整；可预览不代表与原件一致。 " + result["note"]
    result.update(candidate_id=candidate_id, size=len(data), expected_size=item["size"])
    if len(data) != item["size"]:
        result["note"] = "读取长度与记录不同，内容可能不完整。 " + result["note"]
    return result
