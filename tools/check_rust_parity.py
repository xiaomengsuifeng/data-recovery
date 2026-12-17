"""Additional R9 parity checks against the real desktop, on file images only."""
import argparse
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from check_rust_desktop import Client, desktop, digest, load, require, save
from rust_fat_fixtures import entry, exfat


def document(kind, fault=None):
    data = BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as z:
        if kind == "pptx":
            prefix = "application/vnd.openxmlformats-"
            rel = "http://schemas.openxmlformats.org/package/2006/relationships"
            typ = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
            ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
            z.writestr("[Content_Types].xml",
                       '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                       f'<Default Extension="rels" ContentType="{prefix}package.relationships+xml"/>'
                       f'<Override PartName="/ppt/presentation.xml" ContentType="{prefix}officedocument.presentationml.presentation.main+xml"/>'
                       f'<Override PartName="/ppt/slides/slide1.xml" ContentType="{prefix}officedocument.presentationml.slide+xml"/></Types>')
            z.writestr("_rels/.rels", f'<Relationships xmlns="{rel}"><Relationship Id="rId1" Type="{typ}" Target="ppt/presentation.xml"/></Relationships>')
            z.writestr("ppt/presentation.xml", f'<presentation xmlns="{ns}"/>')
            z.writestr("ppt/slides/slide1.xml",
                       f'<sld xmlns="{ns if fault != "ns" else "wrong"}"><a:t xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">拾回 PPTX</a:t></sld>')
        else:
            z.writestr("mimetype", "application/vnd.oasis.opendocument.text", ZIP_STORED)
            prefix = "urn:oasis:names:tc:opendocument:xmlns:"
            z.writestr("content.xml", ('<!DOCTYPE root>' if fault == "dtd" else '') +
                       f'<document-content xmlns="{prefix}office:1.0" xmlns:t="{prefix}text:1.0">'
                       '<body><text><t:p>拾回 <t:span>ODT</t:span></t:p></text></body></document-content>')
            if fault == "large":
                z.writestr("data.xml", "<x>" + "a" * (2 << 20) + "</x>")
            if fault == "script":
                z.writestr("Basic/module.xml", "<script/>")
            if fault == "crc":
                z.writestr("trailer", "FINAL", ZIP_STORED)
    return data.getvalue().replace(b"FINAL", b"FLNAL") if fault == "crc" else data.getvalue()


def fixture(folder):
    from PIL import Image
    source = folder / "media.img"
    info = exfat(folder / "template.img", 32)
    image = bytearray((folder / "template.img").read_bytes())
    first, heap = info["first"], info["heap"]
    pos = (heap + info["root"] - 2) * 512 + 64
    image[pos:] = bytes(len(image) - pos)
    files = {}
    for ext in ("gif", "bmp", "webp", "tiff"):
        buf = BytesIO()
        Image.new("RGB", (96, 48), (15, 170, 90)).save(buf, format=ext, lossless=True)
        files["ok." + ext] = buf.getvalue()
        files["bad." + ext] = buf.getvalue()[:12]
    for ext in ("pptx", "odt"):
        files["ok." + ext] = document(ext)
    for fault in ("script", "crc", "large", "dtd"):
        files[fault + ".odt"] = document("odt", fault)
    files["bad.pptx"] = document("pptx", "ns")
    files["limit.bin"] = b"x" * (1 + (1 << 20))
    for name, data in files.items():
        at = (heap + first - 2) * 512
        image[pos:pos+96] = entry(name, first, len(data))
        image[at:at+len(data)] = data
        first += (len(data)+511)//512
        pos += 96
    source.write_bytes(image)
    return source, files


def worker(engine, source, files, out):
    scan = out / "scan"
    subprocess.run([engine, "scan", source, "--offset", "0", "--output", scan],
                   check=True, stdout=subprocess.DEVNULL, timeout=30)
    views = {}
    client = Client(engine)
    try:
        rows = client.call("open", path=str(scan))["rows"]
        require(len(rows) == len(files), f"expected {len(files)} got {len(rows)}")
        for r in rows:
            name = r["name"]
            if name == "limit.bin":
                continue
            v = client.call("preview", row=r["row"])
            view = v["view"]
            require(v["sha256"] == sha256(files[name]).hexdigest(), name)
            if not name.startswith("ok."):
                require(view["kind"] == "hex" and view["reason"], (name, str(view)[:100]))
            elif name.endswith((".odt", ".pptx")):
                ext = name[3:]
                require(view["kind"] == "office" and view["format"] == ext
                        and "拾回 " + ext.upper() in view["text"], (name, str(view)[:100]))
            else:
                require(view["kind"] == "image" and (view["width"], view["height"]) == (96, 48)
                        and bytes.fromhex(view["rgba_hex"])[:4] == bytes([15, 170, 90, 255]), name)
            views[name] = {k: val for k, val in view.items() if k not in ("hex", "rgba_hex")}
    finally:
        client.close()
    save(out / "views.json", views)


def select(app, name):
    app.set(201, name)
    app.action(208)
    require(app.count() == 1 and name in app.text(222), app.text(222))


def controls(exe, source, files, out):
    work = out / "work"
    work.mkdir()
    with desktop(exe) as a:
        a.action(102)
        a.set(113, work)
        a.set(111, source)
        a.set(117, "0")
        for timeout, retries in [(0, 1), (301, 1), (1, 11), (1, "")]:
            a.set(130, timeout)
            a.set(131, retries)
            a.action(126)
            require("采集超时须" in a.text() and not list(work.iterdir()), a.text())
        a.set(130, 300)
        a.set(131, 0)
        a.action(126)
        record, = work.rglob("acquisition.json")
        options = load(record)["options"]
        require(options["timeout"] == 300 and options["retries"] == 0
                and digest(record.parent / "image.r4") == digest(source), options)
        a.set(111, source)
        a.set(132, 0)
        a.key(116)
        for name in ("ok.gif", "ok.bmp", "ok.webp", "ok.tiff", "ok.odt", "ok.pptx"):
            select(a, name)
            a.action(214)
            require(("拾回 " if name.endswith(("pptx", "odt")) else "图片") in a.text(222), a.text(222))
            if name in ("ok.webp", "ok.pptx"):
                a.snap(out / (name + ".png"))
        select(a, "limit.bin")
        a.action(227)
        require(a.text(228) == "limit.bin" and a.text(229).endswith("/limit.bin")
                and "完整原路径" in a.text(529), a.text())
        a.action(232)
        a.action(211)
        a.action(215)
        require("有效的单文件" in a.text(), a.text())
        for limit in (1, 2):
            a.action(102)
            a.set(132, limit)
            a.key(115)
            a.action(215)
            require(("未完成" if limit == 1 else "导出完成") in a.text(), a.text())
        exported = [p for p in work.rglob("*") if p.is_file() and p.stat().st_size == len(files["limit.bin"])]
        require(len(exported) == 1 and exported[0].read_bytes() == files["limit.bin"], exported)
    return options


def history(exe, out):
    path = "/" + "资料与照片/" * 170 + "结尾😀.jpg"
    for original in (True, False):
        folder = out / ("original" if original else "observed")
        folder.mkdir()
        session = folder / "session.json"
        save(session, dict(schema_version=1, status="scanned", candidate_count=1, candidates=[
            dict(id="a"*24, size=42, original_path=path if original else None, observed_path=path)]))
        before = digest(session)
        with desktop(exe, 125) as a:
            a.set(111, session)
            a.key(117)
            a.key(122, 210)
            require(a.visible(229) and a.text(229) == path and a.text(228) == "结尾😀.jpg", a.text())
            require(("完整原路径" if original else "原路径未知") in a.text(529), a.text(529))
            require(a.visible(230) and a.visible(231), "missing copy action")
            a.snap(folder / "location.png")
            a.key(27, 229)
            require(a.visible(210) and not a.enabled(215) and digest(session) == before, "history state changed")
    return len(path)


def reports(exe, source, out, expected):
    states = {}
    for fault in ("report", "both_reports"):
        work = out / fault
        work.mkdir()
        os.environ["SHIHUI_R8_FAULT"] = fault
        try:
            with desktop(exe) as a:
                a.action(102)
                a.set(113, work)
                a.set(111, source)
                a.set(117, "0")
                a.key(116)
                select(a, "ok.odt")
                a.action(211)
                a.action(215)
                states[fault] = a.text()
                if fault == "report":
                    report = Path(a.text(222).splitlines()[-1])
                    require("备用报告" in a.text() and report.is_relative_to(work)
                            and load(report)["exported_unverified_count"] == 1, a.text(222))
                else:
                    # Files are reserved before the injected failure. Neither can hold a report.
                    placeholders = list(work.rglob("recovery.json"))
                    require("均未保存" in a.text() and len(placeholders) == 2
                            and all(p.stat().st_size == 0 for p in placeholders), a.text())
                require(sum(digest(p) == expected for p in work.rglob("*") if p.is_file()) == 1,
                        "exported bytes changed on report failure")
                a.snap(work / "report.png")
        finally:
            del os.environ["SHIHUI_R8_FAULT"]
    return states


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--qa", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    exe, qa, out = args.exe.resolve(), args.qa.resolve(), args.output.resolve()
    out.mkdir(parents=True)
    source, files = fixture(out)
    before = digest(source)
    worker(exe.with_name("recovery.exe"), source, files, out)
    result = dict(desktop=digest(exe), engine=digest(exe.with_name("recovery.exe")),
                  qa_engine=digest(qa.with_name("recovery.exe")), source=before,
                  settings=controls(exe, source, files, out), path_chars=history(exe, out),
                  reports=reports(qa, source, out, sha256(files["ok.odt"]).hexdigest()))
    require(digest(source) == before, "changed image")
    save(out / "parity.json", result)
    print(result)
