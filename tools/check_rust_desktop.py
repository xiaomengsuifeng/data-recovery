"""R9 Windows integration checks. Drives the actual desktop and worker; no raw disks."""
from __future__ import annotations

import argparse
import ctypes as C
from ctypes import wintypes as W
import json
from pathlib import Path
import shutil
import struct
import subprocess
import time
from collections import Counter
from contextlib import contextmanager

from rust_baseline import ROOT, load, save, digest
from rust_resources import require, assess_resources

U = C.windll.user32
G = C.windll.gdi32
K = C.windll.kernel32
U.SetProcessDpiAwarenessContext(C.c_void_p(-4))
for dll, names in ((U, "GetDlgItem GetDC GetWindow GetTopWindow"),
                   (G, "CreateCompatibleDC CreateCompatibleBitmap SelectObject"),
                   (K, "OpenProcess CreateToolhelp32Snapshot")):
    for name in names.split():
        getattr(dll, name).restype = C.c_void_p
U.SendMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
U.SendMessageW.restype = W.LPARAM
ptr = C.c_void_p
KIT = ROOT / "artifacts/r8-preview-20261216-1346/clean-x64"
NTFS = KIT / "ntfs0/after-direct-delete.img"
SYNTH = ROOT / "artifacts/r2-session-20261216-0835/p6"
BINARY = ROOT / "rust/target/release/shihui.exe"


def wait(check, seconds=20):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        value = check()
        if value:
            return value
        time.sleep(.008)
    raise TimeoutError(str(check))


def window(pid):
    h = U.GetTopWindow(None)
    p = W.DWORD()
    name = C.create_unicode_buffer(100)
    while h:
        U.GetWindowThreadProcessId(ptr(h), C.byref(p))
        U.GetClassNameW(ptr(h), name, len(name))
        if p.value == pid and name.value == "ShihuiDesktop" and U.IsWindowVisible(ptr(h)):
            return h
        h = U.GetWindow(ptr(h), 2)


class Desktop:
    def __init__(self, exe, scale):
        self.p = subprocess.Popen([exe, "--scale", str(scale)], cwd=exe.parent)
        self.h = wait(lambda: window(self.p.pid))
        self.worker = wait(lambda: next((pid for pid, v in processes().items()
                                        if v[0] == self.p.pid and v[2] == "recovery.exe"), None))
        self.ready()

    def child(self, n):
        return U.GetDlgItem(ptr(self.h), n) if n else self.h

    def text(self, n=223):
        buf = C.create_unicode_buffer(32768)
        U.SendMessageW(self.child(n), 13, len(buf), C.addressof(buf))
        return buf.value.strip()

    def set(self, n, value):
        buf = C.create_unicode_buffer(str(value))
        require(U.SendMessageW(self.child(n), 12, 0, C.addressof(buf)), "Set text failed")

    def msg(self, n, msg, a=0, b=0):
        return U.SendMessageW(self.child(n), msg, a, b)

    def enabled(self, n):
        return U.IsWindowEnabled(ptr(self.child(n)))

    def visible(self, n):
        return U.IsWindowVisible(ptr(self.child(n)))

    def focus_id(self):
        class GuiInfo(C.Structure):
            _fields_ = [("size", W.DWORD), ("flags", W.DWORD), ("active", W.HWND),
                        ("focus", W.HWND), ("others", W.HWND * 4), ("rect", W.RECT)]
        v = GuiInfo()
        v.size = C.sizeof(v)
        thread = U.GetWindowThreadProcessId(ptr(self.h), None)
        require(thread and U.GetGUIThreadInfo(thread, C.byref(v)), "no GUI thread")
        return U.GetDlgCtrlID(ptr(v.focus))

    def ready(self):
        try:
            # The worker status changes before the Stop button is laid out.
            wait(lambda: self.enabled(101) and not self.visible(219)
                 and not self.text().startswith(("正在", "任务进行中")), 45)
        except TimeoutError:
            raise RuntimeError(self.text())

    def action(self, n, sync=True):
        require(self.visible(n) and self.enabled(n), f"button {n} disabled: {self.text()}")
        self.msg(n, 0xF5)
        if sync:
            self.ready()

    def key(self, vk, n=0, sync=True):
        target = ptr(self.child(n))
        require(U.PostMessageW(target, 256, vk, 1) and U.PostMessageW(target, 257, vk, 0xc0000001),
                "failed to post key")
        # SendMessage can overtake posted keys. Queue a marker on the same
        # GUI thread using the timeout edit's unused modified bit, restoring
        # the bit afterwards. No text, focus or selection is changed.
        get_modified, set_modified = 184, 185
        previous = bool(self.msg(130, get_modified))
        require(U.PostMessageW(ptr(self.child(130)), set_modified, int(not previous), 0),
                "failed to post key marker")
        wait(lambda: bool(self.msg(130, get_modified)) != previous, 10)
        self.msg(130, set_modified, int(previous))
        if sync:
            self.ready()

    def choose(self, n, i):
        require(self.msg(n, 0x14e, i) == i, "combobox selection failed")
        self.msg(0, 273, (1 << 16) | n, self.child(n))

    def count(self):
        return self.msg(210, 0x1004)

    def resize(self, w, h):
        U.SetWindowPos(ptr(self.h), None, 0, 0, w, h, 0x16)
        time.sleep(.08)
        r = W.RECT()
        require(U.GetWindowRect(ptr(self.h), C.byref(r)), "window bounds")
        require((r.right-r.left, r.bottom-r.top) == (w, h), f"unexpected window size {r.right-r.left}x{r.bottom-r.top}")

    def snap(self, path):
        from PySide6.QtGui import QImage
        time.sleep(.075)
        rect = W.RECT()
        U.GetClientRect(ptr(self.h), C.byref(rect))
        w, h = rect.right, rect.bottom
        screen = ptr(U.GetDC(ptr(self.h)))
        dc = ptr(G.CreateCompatibleDC(screen))
        bitmap = ptr(G.CreateCompatibleBitmap(screen, w, h))
        old = ptr(G.SelectObject(dc, bitmap))
        try:
            require(U.PrintWindow(ptr(self.h), dc, 3), "PrintWindow failed")
            G.SelectObject(dc, old)
            info = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, w*h*4, 0, 0, 0, 0)
            buf = C.create_string_buffer(w*h*4)
            require(G.GetDIBits(dc, bitmap, 0, h, buf, info, 0) == h, "capture failed")
            img = QImage(buf.raw, w, h, w*4, QImage.Format_RGB32)
            require(not path.exists() and img.save(str(path)), "image write failed")
        finally:
            G.DeleteObject(bitmap)
            G.DeleteDC(dc)
            U.ReleaseDC(ptr(self.h), screen)

    def close(self):
        U.PostMessageW(ptr(self.h), 16, 0, 0)
        require(self.p.wait(timeout=8) == 0, "window crashed")
        require(self.worker not in processes(), "worker still running")


@contextmanager
def desktop(exe=BINARY, scale=100):
    app = Desktop(exe, scale)
    try:
        yield app
    finally:
        app.close()


def processes():
    class Entry(C.Structure):
        _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD),
                    ("heap", C.c_size_t), ("module", W.DWORD), ("threads", W.DWORD),
                    ("parent", W.DWORD), ("priority", W.LONG), ("flags", W.DWORD),
                    ("exe", W.WCHAR * 260)]
    snap = ptr(K.CreateToolhelp32Snapshot(2, 0))
    entry = Entry()
    entry.size = C.sizeof(entry)
    found = {}
    try:
        more = K.Process32FirstW(snap, C.byref(entry))
        while more:
            found[entry.pid] = (entry.parent, entry.threads, entry.exe)
            more = K.Process32NextW(snap, C.byref(entry))
        require(found, "process snapshot failed")
    finally:
        K.CloseHandle(snap)
    return found


def resources(app):
    from rust_resources import MemoryCounters
    ps = processes()
    group = {app.p.pid}
    while True:
        children = {pid for pid, item in ps.items() if item[0] in group} - group
        if not children:
            break
        group |= children
    require(app.worker in group and sum(ps[pid][2] == "recovery.exe" for pid in group) == 1, f"unexpected processes {group}")
    total = Counter()
    for pid in group:
        m, handles = MemoryCounters(), W.DWORD()
        m.cb = C.sizeof(m)
        handle = ptr(K.OpenProcess(0x410, False, pid))
        try:
            require(K.K32GetProcessMemoryInfo(handle, C.byref(m), m.cb), "memory sample")
            require(K.GetProcessHandleCount(handle, C.byref(handles)), "handle sample")
            total.update(working_set_bytes=m.WorkingSetSize, private_commit_bytes=m.PrivateUsage,
                         peak_private_commit_bytes=m.PeakPagefileUsage,
                         handles=handles.value, threads=ps[pid][1])
        finally:
            K.CloseHandle(handle)
    return dict(total)


class Client:
    def __init__(self, exe):
        self.process = subprocess.Popen([exe, "--desktop-worker"], stdin=-1, stdout=-1,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
        self.seq = -1
        self.call("hello", version=2)

    def call(self, op, **kw):
        self.seq += 1
        data = json.dumps(dict(id=self.seq, action=dict(op=op, **kw)), ensure_ascii=False).encode()
        p = self.process
        p.stdin.write(struct.pack("<I", len(data)) + data)
        p.stdin.flush()
        while True:
            size, = struct.unpack("<I", p.stdout.read(4))
            require(0 < size <= 1 << 20, "unbounded frame")
            result = json.loads(p.stdout.read(size))
            require(result["id"] == self.seq and not result["error"], str(result)[:150])
            if result["done"]:
                return result["data"]

    def close(self):
        self.process.stdin.close()
        require(self.process.wait(timeout=5) == 0, "worker exit failed")


def blind(exe, scratch, out):
    """Rank fresh native sessions. Earlier JSON-only sessions must stay untouched."""
    from check_rust_native_review import Worker
    from rust_fat_fixtures import batch, entry, exfat, payload
    from fat32_fixture import directory_entry, DATA_SECTOR
    from rust_payloads import png

    reports = []
    for name, folder, n, count in (("exfat", "usb-full-traversal-20261025/native-full-r2", 10, 36833),
                                   ("fat32", "fat32-usb-acceptance-20261026/native-full-r6", 12, 11025)):
        archived = next((ROOT / "artifacts" / folder).glob("scan-*/session.json"))
        before = digest(archived)
        disk = scratch / (name + "-rank.img")
        session = scratch / (name + "-rank")
        names = [f"item{i:04}.bin" for i in range(n)]
        sizes = [0] + [len(payload(i)) for i in range(1, n)]
        if name == "exfat":
            m = exfat(disk, n, min_clusters=65536)
            with disk.open("r+b") as f:
                f.seek((m["heap"] + m["root"] - 2) * 512 + 64)
                for i in range(n):
                    f.write(entry(names[i], m["first"] + i if i else 0, sizes[i], flags=3 if i else 1))
                for i in range(1, n):
                    f.seek((m["heap"] + m["first"] - 2 + i) * 512)
                    f.write(payload(i))
        else:
            batch(disk, n)
            with disk.open("r+b") as f:
                f.seek(DATA_SECTOR * 512)
                f.write(directory_entry(b"B0000000BIN", 0, 0, long_name=names[0], deleted=True))
        # Include separate, byte-valid files with identical content but no name.
        # Every physical occurrence must remain separately selectable.
        photo = png()
        with disk.open("r+b") as f:
            f.seek(2 << 20)
            f.write(photo.ljust(512, b"\0") * (count - n))
        original = digest(disk)
        client = Worker(exe.with_name("recovery.exe"))
        try:
            client.call("open", path=str(archived.parent), error="invalid_session")
            first = client.call("scan", image=str(disk), sector=512, offset=0, output=str(session),
                                limit=50000, png=True, jpeg=False, office=False, log=False, assemble=False)
            order = list(first["rows"])
            for start in range(100, first["total"], 100):
                order += client.call("page", filter={}, start=start, focus=None)["rows"]
        finally:
            client.close()
        require(not load(session / "session.json")["warnings"], "incomplete native rank scan")
        ids = {r["id"] for r in order}
        require(len(ids) == len(order) == count == first["total"], f"folded candidates {first['total']}")
        positions = [i for i, r in enumerate(order, 1) if r["name"] in names]
        require(positions == list(range(1, n+1)), f"blind rank {positions}")
        require({r["name"]: r["size"] for r in order[:n]} == dict(zip(names, sizes)), "named targets")
        empty = [i for i in positions if order[i-1]["size"] == 0]
        require(len(empty) == 1 and all(r["rank"] == 2 and r["size"] == len(photo)
                                       for r in order[n:]), "empty or unnamed targets")
        with desktop(exe) as app:
            app.set(111, session / "session.json")
            app.key(117)
            require(app.count() == count and not app.enabled(215), "unexpected initial selection")
            for i, record in enumerate(order[:n]):
                if i:
                    app.key(40, 210)
                wait(lambda: app.msg(210, 0x100c, -1, 1) == i and record["id"] in app.text(222), 3)
        require(digest(archived) == before and digest(disk) == original, "input changed")
        reports.append(dict(name=name, count=count, first=positions[0], last=positions[-1],
                            empty=empty, folded=0, ranks=positions, sha256=original,
                            rejected_archive=before, source="synthetic native scan"))
    save(out / "blind.json", reports)
    return reports


def p6_pages(qa, session, out):
    from rust_index_reference import ordering
    client = Client(qa.with_name("recovery.exe"))
    count = 1_000_000
    reports = {}
    try:
        before = time.perf_counter()
        first = client.call("open", path=str(session))
        reports["reopen_ms"] = (time.perf_counter()-before)*1000
        require(first["total"] == count, "reopen failed")
        for name, f in [("name", {"sort": 1}), ("size_desc", {"sort": 3}),
                        ("prefix", {"prefix": True, "text": "中文", "sort": 1}),
                        ("substring", {"text": "sumé", "sort": 1})]:
            expected = ordering(count, name)
            timings = []
            for page in range(101):
                start = 0 if page == 0 else (page * 7547 % (len(expected)//100))*100
                before = time.perf_counter()
                result = client.call("page", filter=f, start=start, focus=None)
                elapsed = (time.perf_counter()-before)*1000
                timings.append(round(elapsed, 3))
                actual = [int(row["id"], 16) for row in result["rows"]]
                require(result["count"] == len(expected) and actual == expected[start:start+100],
                        f"{name} mismatch at {start}")
            reports[name] = dict(count=len(expected), first_ms=timings[0],
                                 p95_ms=sorted(timings[1:])[94], measurements_ms=timings[1:])
    finally:
        client.close()
    save(out / "pages.json", reports)
    require(all(r["p95_ms"] <= 150 for r in reports.values() if isinstance(r, dict)), "slow page")
    return reports


def prepare_stress(scratch, count):
    src = SYNTH / f"full-{count}"
    dest = scratch / src.name
    dest.mkdir()
    require((src / "session.sqlite3-wal").stat().st_size == 0, "fixture changed")
    for name in ("session.sqlite3", "writer.lock"):
        shutil.copyfile(src / name, dest / name)
    return dest


def stress_window(exe, session, count, cycles, out):
    logs, latencies = [], []
    expected = f"{1:064x}"
    last = f"{((count-1)//37)*37:064x}"
    with desktop(exe) as app:
        # Sample every 500 ms for eight seconds before opening a session.
        startup = []
        for _ in range(16):
            startup.append(resources(app))
            time.sleep(.5)
        initial = resources(app)
        for i in range(cycles):
            if app.visible(210):
                app.action(101)
            app.set(111, session)
            app.action(116)
            require(app.count() == count and expected in app.text(222), "wrong initial row")
            sampled = {"opened": resources(app)}
            # Post both keys without a sleep. The target page is not loaded yet.
            for key in (35, 32):
                U.PostMessageW(ptr(app.child(210)), 256, key, 1)
                U.PostMessageW(ptr(app.child(210)), 257, key, 0xc0000001)
            wait(lambda: last in app.text(222) and "已勾选 1 项" in app.text(224), 3)
            app.ready()
            app.choose(207, 1+i%3)
            app.action(208)
            require(last in app.text(222), "sort misplaced focus")
            app.choose(206, 5)
            app.action(208)
            require(app.count() == 1 and last in app.text(222), "mark moved")
            sampled["selected"] = resources(app)
            app.action(213)
            require(app.count() == 0, "marked filter stale")
            app.action(209)
            app.set(201, "中文-")
            app.choose(203, 2)
            app.action(208)
            require(0 < app.count() < count and "中文-" in app.text(222), "name filter failed")
            app.action(212)
            require(f"已勾选 {app.count()} 项" in app.text(224), "filtered batch selection failed")
            app.action(213)
            app.action(209)
            require(app.count() == count and "已勾选 0 项" in app.text(224), "reset failed")
            sampled["cleared"] = resources(app)
            require(not app.visible(219) and app.enabled(101), "operation still active")
            logs.append(dict(cycle=i+1, stages=sampled, live_workers=0))
        if count == 1_000_000:
            # Original order in this seeded group makes row i's id exactly i.
            app.choose(207, 5)
            app.action(208)
            for page in range(1, 101):
                pos = (page * 7547 % (count // 100)) * 100 + 45
                start = time.perf_counter()
                app.msg(210, 0x1013, pos, 0)  # LVM_ENSUREVISIBLE
                top = app.msg(210, 0x1027)  # LVM_GETTOPINDEX
                require(abs(top-pos) <= 30, "scroll failed")
                # A list-view may pump messages while tracking a press. SendMessage
                # for DOWN would block the driver before it can deliver UP.
                table = ptr(app.child(210))
                point = (34 << 16) + 103
                require(U.PostMessageW(table, 513, 1, point), "mouse down")
                require(U.PostMessageW(table, 514, 0, point), "mouse up")
                wait(lambda: f"{top:064x}" in app.text(222), 3)
                latencies.append(round((time.perf_counter()-start)*1000, 3))
            logs[-1]["stages"]["jumped"] = resources(app)
        peak = max(v["peak_private_commit_bytes"] for cycle in logs for v in cycle["stages"].values())
        metrics = assess_resources(logs, warmup=3, initial_resources=initial) if cycles >= 11 else {}
    report = dict(peak_sum_bytes=peak, startup=startup, initial=initial, cycles=cycles, samples=logs, resources=metrics,
                  worker_exited=True, measurement="Desktop and descendants, one idle worker reused. "
                  "Peak is the sum of process lifetime high water marks.")
    if latencies:
        report.update(window_p95_ms=sorted(latencies)[94], window_max_ms=max(latencies),
                      window_ms=latencies)
    save(out / f"window-{count}.json", report)
    require(not latencies or report["window_p95_ms"] <= 150, "window slower than 150 ms")
    require(peak <= 1024**3 and not metrics.get("failures"), str(metrics.get("failures")))
    return peak


def checked_export(folder, expected):
    report = load(folder / "recovery.json")
    require(report["status"] == "completed" and report["source_verification"] == "unchanged",
            "incomplete export")
    found = []
    for item in report["results"]:
        path = (folder / item["saved_path"]).resolve()
        require(path.is_relative_to(folder.resolve()) and item["status"] == "exported_unverified",
                "unexpected export")
        found.append((path.stat().st_size, digest(path)))
    require(sorted(found) == sorted((f["size"], f["sha256"]) for f in expected), "wrong file restored")
    return dict(count=len(found), hashes=found, report=digest(folder / "recovery.json"))


def visual(exe, scale, scratch, out, small=False):
    name = "small" if small else str(scale)
    work = scratch / name
    work.mkdir()
    shots = out / name
    shots.mkdir()
    expected = load(NTFS.with_suffix(".manifest.json"))["files"]
    with desktop(exe, scale) as app:
        width, height = ((920, 530) if small else (1240*scale//100, 830*scale//100))
        app.resize(width, height)
        app.snap(shots / "home.png")
        app.key(114)
        require(app.visible(117), "advanced mode not reachable")
        app.set(113, work)
        app.set(111, NTFS)
        app.set(117, "x")
        app.key(116)
        require("非负整数" in app.text(), "invalid LBA not rejected")
        app.snap(shots / "error.png")
        app.set(117, "128")
        app.key(116)
        require(app.count() == 4, app.text())
        app.snap(shots / "results.png")
        app.key(35, 210)
        app.key(13, 210, sync=False)
        wait(lambda: "已核对来源" in app.text(), 15)
        app.ready()
        require("图片" in app.text(222) and "photo.png" in app.text(222), app.text() + app.text(222)[:100])
        app.snap(shots / "preview.png")
        app.key(32, 210)
        wait(lambda: app.enabled(215))
        app.key(120)
        wait(lambda: "导出完成" in app.text(), 15)
        require("导出完成" in app.text(), app.text())
        app.snap(shots / "export.png")
        report = checked_export(next(work.glob("shihui-export-*")),
                                [r for r in expected if r["relative_path"].endswith("photo.png")])
    return dict(scale=scale, width=width, height=height, verified=report)


def accessibility(app):
    command = r"""$ErrorActionPreference='Stop'
    [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
    Add-Type -AssemblyName Accessibility
    Add-Type -ReferencedAssemblies Accessibility -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using Accessibility;
public static class AccessibleTest {
    [DllImport("oleacc.dll")]
    static extern int AccessibleObjectFromWindow(IntPtr window,uint id,ref Guid iid,[MarshalAs(UnmanagedType.Interface)]out IAccessible result);
    public static string Read(long hwnd){
        IAccessible obj;
        Guid guid = typeof(IAccessible).GUID;
        Marshal.ThrowExceptionForHR(AccessibleObjectFromWindow(new IntPtr(hwnd),0xfffffffc,ref guid,out obj));
        return obj.get_accRole(0)+"|"+obj.get_accName(0)+"|"+obj.get_accState(0);
    }
}
"@
    foreach($window in @(__HANDLES__)){ [AccessibleTest]::Read($window) }
    """
    ids = [111, 113, 115, 116, 129]
    cmd = command.replace("__HANDLES__", ",".join(str(app.child(n)) for n in ids))
    result = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive",
                                      "-Command", cmd], encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
    return dict(zip(ids, result.splitlines(), strict=True))


def workflow(exe, scratch, out):
    record = {}
    work = scratch / "中文会话"
    work.mkdir()
    source = work / ("甲乙恢复目录" * 18) / ("文档归档" * 20) / "只读扫描示例.img"
    source.parent.mkdir(parents=True)
    shutil.copyfile(NTFS, source)
    require(len(str(source)) > 260, "need long path")
    with desktop(exe) as a:
        fields = accessibility(a)
        for n, name in [(111, "文件镜像"), (113, "保存位置"), (115, "查找文件"),
                        (116, "打开会话"), (129, "记得名称")]:
            role, label, state = fields[n].split("|")
            require(role == ("43" if n in (115, 116) else "42") and name in label and
                    int(state) & 0x100000, "accessibility")
        record["msaa"] = fields
        a.key(114)
        a.set(111, source)
        a.set(113, work)
        a.set(117, 128)
        a.key(116)
        require(a.count() == 4, a.text())
        record["source_path_chars"] = len(str(source))
        session = next(work.glob("shihui-scan-*"))
        for c in "中文":
            a.msg(201, 258, ord(c), 1)
        a.key(13, 201)
        require(a.count() == 1 and "中文.txt" in a.text(222), "Unicode search")
        a.key(32, 210)
        wait(lambda: a.enabled(215))
        a.key(121)
        a.set(202, "/Samples/deleted-folder")
        a.action(208)
        require(a.count() == 2 and "已勾选 1 项" in a.text(224), "folder scope")
        a.action(212)
        a.choose(207, 3)
        a.action(208)
        a.choose(206, 5)
        a.set(202, "")
        a.action(208)
        require(a.count() == 3, "batch selection")
        a.key(120)
        manifest = load(NTFS.with_suffix(".manifest.json"))["files"]
        record["selection"] = checked_export(next(work.glob("shihui-export-*")),
                                             [r for r in manifest if "large-note.txt" not in r["relative_path"]])
        a.action(213)
        a.action(209)
        a.key(32, 210)
        wait(lambda: a.enabled(215))
        a.set(201, "找不到的文件")
        a.action(208)
        require(a.count() == 0 and "筛选结果为空" in a.text(), "empty search")
        require(a.enabled(215) and "仍会导出" in a.text(222), "hidden selection notice")
        a.action(213)
        require(not a.enabled(215) and "已勾选 0 项" in a.text(224)
                and "暂无可查看的文件" in a.text(222), "cleared hidden selection")
        a.key(121)
        a.choose(203, 1)
        a.choose(204, 5)
        a.choose(205, 2)
        a.action(208)
        require(a.count() == 1 and "photo.png" in a.text(222), "time/type/size")
        a.key(121)
        for i in range(12):
            a.key(36 if i % 2 == 0 else 35, 210)
            a.key(119)
            require(("内容摘录" if i % 2 == 0 else "图片") in a.text(222), a.text())
        record["previews"] = 12
        a.key(113)
        a.key(115)
        require(a.count() == 4 and a.visible(210), "return to list")
        a.key(113)
        a.set(111, session / "session.json")
        a.key(117)
        require(a.count() == 4 and "已勾选 0 项" in a.text(224), "reopen")
        # Only the test's new local copy is mutated. The fixture is never opened for writing.
        with source.open("r+b") as f:
            f.seek(11)
            f.write(b"\x00\x00")
        a.key(119)
        require("源镜像已变化" in a.text(), a.text())
        record["changed"] = a.text()
        a.key(113)
        a.set(111, work / "missing.img")
        a.key(116)
        require("无法打开路径" in a.text(), a.text())
        a.set(111, NTFS)
        a.action(115, sync=False)
        a.key(27)
        require("已取消" in a.text(), a.text())
        record["cancelled"] = a.text()
        # This ACL belongs solely to a newly generated scratch file.
        private = work / "denied.img"
        private.write_bytes(bytes(1024))
        acl = ["icacls.exe", str(private)]
        subprocess.run([*acl, "/deny", "*S-1-1-0:(RD)"], check=True, stdout=-1, creationflags=0x08000000)
        try:
            a.set(111, private)
            a.key(116)
            require("权限" in a.text(), a.text())
            record["denied"] = a.text()
        finally:
            subprocess.run([*acl, "/remove:d", "*S-1-1-0"], check=True, stdout=-1, creationflags=0x08000000)
    save(out / "workflow.json", record)
    return record


def keyboard(exe, scratch):
    work = scratch / "键盘任务"
    work.mkdir()
    with desktop(exe) as a:
        # Only send characters/keystrokes to the current tab stop on our thread.
        def key(vk):
            a.key(vk, a.focus_id())

        def type_into(n, value):
            require(a.focus_id() == n, f"Tab skipped {n}")
            for char in str(value):
                a.msg(n, 258, ord(char), 1)
            require(a.text(n) == str(value), "typed text changed")

        type_into(111, KIT / "fat12-512-0.img")
        key(9)
        key(9)
        type_into(113, work)
        key(9)
        key(9)
        type_into(129, "contiguous.txt")
        key(116)
        wait(lambda: a.focus_id() == 210 and a.count() == 1 and "contiguous.txt" in a.text(222))
        require(not a.enabled(215), "implicit selection")
        key(13)
        require("内容预览" in a.text(226), a.text())
        key(32)
        wait(lambda: a.enabled(215))
        key(120)
        wait(lambda: "导出完成" in a.text())
        return checked_export(next(work.glob("shihui-export-*")),
            [f for f in load(KIT / "fat12-512-0.json")["files"] if f["relative_path"].endswith("contiguous.txt")])


def extra_checks(exe, scratch, out):
    from rust_fat_fixtures import batch
    work = scratch / "interrupt"
    work.mkdir()
    many = work / "many.img"
    checks = {"fixture": batch(many, 35001)}
    with desktop(exe) as app:
        app.set(111, KIT / "fat12-512-0.img")
        app.set(113, work)
        for c in "中文":
            app.msg(129, 258, ord(c), 1)
        app.key(116)
        wait(lambda: app.count() == 1 and "中文" in app.text(222))
        checks["remembered"] = app.count()
        app.action(102)
        app.set(111, many)
        app.set(128, 100000)
        app.action(115, sync=False)
        wait(lambda: app.visible(219) and "搜索尚未完成" in app.text(225) and app.count() > 0, 15)
        require(not app.enabled(215) and not app.enabled(214), "uncommitted results actionable")
        checks["interim_count"] = app.count()
        pending = sorted(work.glob("shihui-scan-*"))[-1]
        app.key(27)
        require("已取消" in app.text() and not (pending / "session.json").exists(), app.text())
        app.set(111, pending / "scan-progress.json")
        app.key(117)
        require(app.count() == 35001 and checks["fixture"]["sha256"] == digest(many), app.text())
        checks["resumed_count"] = app.count()
        app.action(102)
        app.set(111, KIT / "fat12-512-0.img")
        app.set(128, 1)
        app.action(115)
        require("搜索尚未完成" in app.text() and app.count() == 1, app.text())
        checks["partial"] = app.text()
        app.action(102)
        damaged = work / "damaged.img"
        damaged.write_bytes(bytes(4096))
        app.set(111, damaged)
        app.action(115)
        require("损坏" in app.text() or "不支持" in app.text(), app.text())
        checks["damaged"] = app.text()
        app.set(111, NTFS)
        app.set(117, 128)
        app.action(115, sync=False)
        require(app.visible(219), "scan not running on close")
    checks["closed_while_busy"] = True
    save(out / "interruption.json", checks)
    return checks


def fingerprints():
    sources = [NTFS, NTFS.with_name("before-delete.img"), KIT/"exfat/after-direct-delete.img",
               KIT/"fragmented.img", KIT/"load35001.img", KIT/"fat12-512-0.img"]
    return {p.relative_to(KIT).as_posix(): [p.stat().st_size, digest(p)] for p in sources}


def local(exe, scratch, out):
    inputs = fingerprints()
    report = dict(sources=inputs, shihui=digest(exe), recovery=digest(exe.with_name("recovery.exe")))
    report["visual"] = [visual(exe, scale, scratch, out) for scale in [100, 125, 150, 200]]
    report["visual"].append(visual(exe, 100, scratch, out, True))
    report["blind"] = blind(exe, scratch, out)
    report["keyboard"] = keyboard(exe, scratch)
    report["workflow"] = workflow(exe, scratch, out)
    report["folder"] = folder_export(exe, scratch, out)
    report["depth"] = depth(exe, scratch, out)
    report["capture_resume"] = capture_resume(exe, scratch, out)
    report["interruption"] = extra_checks(exe, scratch, out)
    require(fingerprints() == inputs, "fixture changed")
    report["unchanged"] = True
    report["manual_screenshot_review_required"] = True
    report["human_participants"] = 0
    save(out / "local.json", report)


def depth(exe, scratch, out):
    work = scratch / "depth"
    work.mkdir()
    record = {}
    with desktop(exe) as a:
        a.action(102)
        a.set(113, work)
        a.set(111, KIT / "fat12-512-0.img")
        a.action(126)
        require("缺失 0 字节" in a.text(), a.text())
        record["coverage"] = a.text()
        a.action(119)
        require("已识别 1 个分区" in a.text() and a.text(117) == "0", a.text())
        a.action(121)
        a.action(115)
        require(a.count() > 0, a.text())
        a.set(201, "contiguous.txt")
        a.action(208)
        require(a.count() == 1, a.text())
        a.action(211)
        a.action(215)
        record["from_capture"] = checked_export(next(work.glob("shihui-export-*")),
            [f for f in load(KIT / "fat12-512-0.json")["files"] if f["relative_path"].endswith("contiguous.txt")])
        a.action(102)
        a.action(121)
        a.set(111, KIT / "exfat/after-direct-delete.img")
        a.set(117, "128")
        a.action(115)
        quick = a.count()
        require(quick and "目录搜索" in a.text(225), a.text())
        a.action(216)
        require(a.count() >= quick and "已搜索目录和孤立" in a.text(225), a.text())
        record["exfat"] = [quick, a.count()]
        a.action(102)
        a.set(111, KIT / "load35001.img")
        a.action(115)
        require(a.count() == 1 and "last.txt" in a.text(222), a.text())
        a.action(216)
        require(a.count() == 2, a.text())
        a.set(201, "lost.txt")
        a.action(208)
        require(a.count() == 1 and "lost.txt" in a.text(222), a.text())
        a.action(211)
        a.action(215)
        from hashlib import sha256
        from rust_fat_fixtures import payload
        orphan = payload(2)
        record["orphan"] = checked_export(sorted(work.glob("shihui-export-*"))[-1],
            [{"size": len(orphan), "sha256": sha256(orphan).hexdigest()}])
        a.action(102)
        a.set(111, KIT / "fragmented.img")
        a.set(117, 128)
        a.action(122)
        a.action(125)
        a.action(115)
        total = a.count()
        a.choose(206, 3)
        a.action(208)
        require(a.count() == 1 and total > 1, a.text(224))
        a.action(214)
        require("图片" in a.text(222), a.text())
        a.action(211)
        a.action(215)
        dest = sorted(work.glob("shihui-export-*"))[-1]
        record["unknown_path"] = checked_export(dest, load(KIT / "jpeg.json")["files"])
        require(load(dest/"recovery.json")["results"][0]["original_path"] is None, "invented path")
        a.action(102)
        a.set(111, NTFS.with_name("before-delete.img"))
        a.set(117, 128)
        a.action(122)
        a.action(125)
        a.action(115)
        require(a.count() == 0 and "没有命中" in a.text(), a.text())
        record["no_match"] = a.text()
    save(out / "depth.json", record)
    return record


def folder_export(exe, scratch, out):
    checks = {}
    for fs, source in [("ntfs", NTFS), ("exfat", KIT / "exfat/after-direct-delete.img")]:
        work = scratch / ("folder-" + fs)
        work.mkdir()
        before = digest(source)
        expected = [r for r in load(source.with_suffix(".manifest.json"))["files"]
                    if r["relative_path"].startswith("Samples/deleted-folder/")]
        require(len(expected) == 2 and any("/nested/" in f["relative_path"] for f in expected),
                "incomplete folder reference")
        with desktop(exe) as app:
            app.action(102)
            app.set(111, source)
            app.set(113, work)
            app.set(117, 128)
            app.key(116)
            app.set(202, "/Samples/deleted-folder")
            app.action(208)
            require(app.count() == len(expected) and not app.enabled(215), "folder selection")
            app.action(212)
            app.key(120)
            require("导出完成" in app.text(), app.text())
        dest, = work.glob("shihui-export-*")
        record = checked_export(dest, expected)
        tree = dest / "files"
        actual = {p.relative_to(tree).as_posix(): (p.stat().st_size, digest(p))
                  for p in tree.rglob("*") if p.is_file()}
        require(actual == {r["relative_path"]: (r["size"], r["sha256"]) for r in expected},
                f"folder hierarchy or contents changed: {actual}")
        require(digest(source) == before, "folder source changed")
        checks[fs] = dict(record, source_sha256=before, files=actual)
    save(out / "folder.json", checks)
    return checks


def capture_resume(exe, scratch, out):
    work = scratch / "capture-resume"
    work.mkdir()
    original = digest(NTFS)
    with desktop(exe) as a:
        a.action(102)
        a.set(113, work)
        a.set(111, NTFS)
        a.action(126, sync=False)
        wait(lambda: "已处理" in a.text() and a.visible(219), 10)
        a.key(27)
        require("已取消" in a.text(), a.text())
        old = next(work.glob("shihui-capture-*"))

        def snapshots():
            return {p.name: digest(p) for p in old.iterdir() if p.is_file()}

        before = snapshots()
        a.set(111, old / "image.r4")
        a.action(119)
        blocked = a.text()
        require("不完整" in blocked, blocked)
        a.set(111, old / "options.json")
        a.action(127)
        require("缺失 0 字节" in a.text(), a.text())
        new, = [p for p in work.glob("shihui-capture-*") if p != old]
        report = load(new / "acquisition.json")["coverage"]
        require(0 < report["stats"]["reused"] < NTFS.stat().st_size and report["sealed"]
                and report["good"] == NTFS.stat().st_size and report["pending"] == report["bad"] == 0
                and digest(new / "image.r4") == digest(NTFS) == original and before == snapshots(), report)
        a.set(111, new / "acquisition.json")
        # F6 is posted. The previous idle state is observable until dispatch.
        previous = a.text()
        a.key(117, sync=False)
        wait(lambda: a.text() != previous, 10)
        a.ready()
        reopened = a.text()
        # Read the LBA from the original MBR independently of the UI.
        with NTFS.open("rb") as f:
            offset, = struct.unpack_from("<I", f.read(512), 446 + 8)
        require("已识别 1 个分区" in reopened and offset == 128 and a.text(117) == str(offset),
                (reopened, offset, a.text(117)))
        record = {"cancelled": True, "incomplete_rejected": blocked, "resumed": report,
                  "previous_unchanged": True, "same_sha256": original, "reopened": reopened, "lba": offset}
    save(out / "capture-resume.json", record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=BINARY)
    parser.add_argument("--qa", type=Path, help="same desktop with a separate r2-qa worker")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import tempfile
    out = args.output.resolve()
    out.mkdir()
    root = ROOT / ".tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="r9-desktop-", dir=root) as tmp:
        scratch = Path(tmp)
        exe = args.exe.resolve()
        local(exe, scratch, out)
        if args.qa:
            qa = args.qa.resolve()
            require(digest(qa) == digest(exe), "QA must run the same UI")
            for size, cycles in [(100_000, 100), (1_000_000, 3)]:
                session = prepare_stress(scratch, size)
                stress_window(qa, session, size, cycles, out)
            p6_pages(qa, session, out)


if __name__ == "__main__":
    main()
