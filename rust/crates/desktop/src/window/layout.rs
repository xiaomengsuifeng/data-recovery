use super::*;
use windows_sys::Win32::System::SystemServices::{SS_CENTERIMAGE, SS_NOPREFIX};

impl App {
    pub(super) fn new(h: HWND, scale: i32, fixed: bool) -> Self {
        Self {
            h,
            scale,
            fixed,
            bridge: None,
            job: None,
            mode: Mode::Home,
            fonts: [null_mut(); 4],
            controls: vec![],
            visible: vec![],
            parts: vec![],
            scope: String::new(),
            session: PathBuf::new(),
            full: false,
            partial: false,
            output: None,
            filter: Filter::default(),
            pending_filter: None,
            count: 0,
            total: 0,
            selected: 0,
            focused: None,
            wanted: None,
            pending_key: None,
            pages: Default::default(),
            thumbnail: None,
            error: false,
            interim: false,
            remembered: String::new(),
            drives: Value::Null,
        }
    }
    unsafe fn add(&mut self, id: i32, class: &str, caption: &str, style: u32) {
        let edit = class == "EDIT";
        let h = CreateWindowExW(
            if edit { WS_EX_CLIENTEDGE } else { 0 },
            wide(class).as_ptr(),
            wide(caption).as_ptr(),
            WS_CHILD | style | if class == "STATIC" { 0 } else { WS_TABSTOP },
            0,
            0,
            1,
            1,
            self.h,
            id as _,
            GetModuleHandleW(null()),
            null(),
        );
        if edit {
            send(
                h,
                EM_SETLIMITTEXT,
                if matches!(id, SEARCH | DIRECTORY | NAME) {
                    512
                } else {
                    32000
                },
                0,
            );
        }
        self.controls.push(id);
    }
    unsafe fn button(&mut self, id: i32, s: &str) {
        self.add(id, "BUTTON", s, BS_OWNERDRAW as u32)
    }
    unsafe fn edit(&mut self, id: i32, hint: &str) {
        self.add(id, "EDIT", "", ES_AUTOHSCROLL as u32);
        send(
            self.ctrl(id),
            EM_SETCUEBANNER,
            1,
            wide(hint).as_ptr() as isize,
        );
    }
    unsafe fn combo(&mut self, id: i32, items: &[&str]) {
        self.add(id, "COMBOBOX", "", CBS_DROPDOWNLIST as u32 | WS_VSCROLL);
        for &item in items {
            self.option(id, item)
        }
        self.choose(id, 0);
    }
    pub(super) fn option(&self, id: i32, t: &str) {
        send(self.ctrl(id), CB_ADDSTRING, 0, wide(t).as_ptr() as isize);
    }
    pub(super) unsafe fn make_fonts(&mut self) {
        let old = self.fonts;
        for (i, (size, weight)) in [(15, 400), (14, 400), (17, 600), (26, 700)]
            .into_iter()
            .enumerate()
        {
            self.fonts[i] = CreateFontW(
                -self.px(size),
                0,
                0,
                0,
                weight,
                0,
                0,
                0,
                DEFAULT_CHARSET as u32,
                0,
                0,
                CLEARTYPE_QUALITY as u32,
                0,
                wide("Microsoft YaHei UI").as_ptr(),
            );
        }
        for &id in &self.controls {
            send(
                self.ctrl(id),
                WM_SETFONT,
                self.fonts[usize::from(matches!(id, TABLE | SCOPE | STATUS | DETAILS))] as usize,
                1,
            );
        }
        for f in old {
            if !f.is_null() {
                DeleteObject(f);
            }
        }
    }
    pub(super) unsafe fn create(&mut self) {
        for (id, t) in [
            (HOME, "开始查找"),
            (ADV, "高级模式"),
            (RESULTS, "查找结果"),
            (HELP, "使用帮助"),
        ] {
            self.button(id, t)
        }
        self.add(
            LABEL + DEVICE,
            "STATIC",
            "源磁盘",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.combo(DEVICE, &["文件镜像  ·  只读"]);
        self.add(
            LABEL + SOURCE,
            "STATIC",
            "文件镜像",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(SOURCE, "选择镜像文件，或粘贴镜像与会话路径");
        self.button(BROWSE, "浏览文件");
        self.add(
            LABEL + WORK,
            "STATIC",
            "保存位置",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(WORK, "选择另一块物理磁盘上的现有文件夹");
        self.button(FOLDER, "选择目录");
        self.add(
            LABEL + NAME,
            "STATIC",
            "记得名称",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(NAME, "可选，记得的文件名或路径片段");
        self.combo(SECTOR, &["512 字节", "1024 字节", "2048 字节", "4096 字节"]);
        self.edit(OFFSET, "自动识别 LBA");
        self.combo(PARTS, &["自动选择唯一分区"]);
        self.button(PROBE, "识别分区");
        self.edit(LIMIT, "候选上限");
        self.set(LIMIT, "100000");
        for (id, s) in [
            (PNG, "PNG"),
            (JPEG, "JPEG"),
            (OFFICE, "Word / Excel"),
            (LOG, "NTFS 日志"),
            (ASSEMBLE, "尝试碎片重组"),
            (PREFIX, "名称前缀"),
        ] {
            self.add(id, "BUTTON", s, BS_AUTOCHECKBOX as u32);
        }
        self.button(CAPTURE, "采集镜像");
        self.button(RESUME, "继续采集");
        for (id, label, initial) in [
            (TIMEOUT, "采集超时（秒）", "30"),
            (RETRIES, "重试次数", "1"),
            (FILE_MIB, "导出单文件上限（MiB）", "1024"),
        ] {
            self.add(LABEL + id, "STATIC", label, SS_NOPREFIX | SS_CENTERIMAGE);
            self.edit(id, label);
            self.set(id, initial);
        }
        self.button(OPEN, "打开会话  F6");
        self.button(START, "查找文件  F5");
        self.add(SCOPE, "STATIC", "", SS_NOPREFIX | SS_CENTERIMAGE);
        self.edit(SEARCH, "搜索名称或路径  Ctrl+F");
        self.edit(DIRECTORY, "目录及子目录");
        self.button(APPLY, "筛选");
        self.button(RESET, "重置  F10");
        self.combo(
            CATEGORY,
            &["全部类型", "图片", "文档", "影音", "压缩包", "其他 / 未知"],
        );
        self.combo(
            AGE,
            &[
                "修改时间",
                "时间未知",
                "最近一天",
                "最近七天",
                "最近三十天",
                "有时间记录",
            ],
        );
        self.combo(
            SIZE,
            &[
                "全部大小",
                "空文件",
                "小于 1 MB",
                "1 至 100 MB",
                "至少 100 MB",
            ],
        );
        self.combo(
            GROUP,
            &[
                "全部证据",
                "有路径",
                "残留名称",
                "路径未知",
                "无名空文件",
                "仅已选",
            ],
        );
        self.combo(
            SORT,
            &[
                "证据优先",
                "名称升序",
                "小文件优先",
                "大文件优先",
                "最近修改",
                "原始顺序",
            ],
        );
        self.add(COUNT, "STATIC", "", SS_NOPREFIX | SS_CENTERIMAGE);
        self.button(MORE, "继续完整搜索");
        self.add(
            TABLE,
            "SysListView32",
            "文件列表",
            LVS_OWNERDATA
                | LVS_REPORT
                | LVS_SHOWSELALWAYS
                | LVS_SINGLESEL
                | LVS_NOSORTHEADER
                | WS_BORDER,
        );
        let t = self.ctrl(TABLE);
        send(
            t,
            LVM_SETEXTENDEDLISTVIEWSTYLE,
            0,
            (LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER) as isize,
        );
        for (i, s) in [
            "选",
            "文件名称",
            "大小",
            "路径证据",
            "修改日期 UTC",
            "所在路径",
        ]
        .iter()
        .enumerate()
        {
            let mut header = wide(s);
            let col = LVCOLUMNW {
                mask: LVCF_TEXT | LVCF_WIDTH,
                cx: 80,
                pszText: header.as_mut_ptr(),
                ..Default::default()
            };
            send(t, LVM_INSERTCOLUMNW, i, &col as *const _ as isize);
        }
        self.add(PANEL, "STATIC", "   文件详情", SS_NOPREFIX | SS_CENTERIMAGE);
        self.add(
            DETAILS,
            "EDIT",
            "",
            ES_MULTILINE as u32 | ES_READONLY as u32 | ES_AUTOVSCROLL as u32 | WS_VSCROLL,
        );
        self.button(MARK, "勾选  F7");
        self.button(ALL, "全选当前");
        self.button(CLEAR, "清空勾选");
        self.button(PREVIEW, "预览  F8");
        self.button(LOCATION, "完整路径  F11");
        self.button(REVEAL, "打开目录");
        for (id, label, button, copy) in [
            (FULL_NAME, "文件名称", COPY_NAME, "复制名称"),
            (FULL_PATH, "完整路径", COPY_PATH, "复制路径"),
        ] {
            self.add(LABEL + id, "STATIC", label, SS_NOPREFIX | SS_CENTERIMAGE);
            self.add(
                id,
                "EDIT",
                "",
                ES_MULTILINE as u32 | ES_READONLY as u32 | ES_AUTOVSCROLL as u32 | WS_VSCROLL,
            );
            send(self.ctrl(id), EM_SETLIMITTEXT, 131072, 0);
            self.button(button, copy);
        }
        self.button(BACK, "返回结果  Esc");
        self.edit(TARGET, "导出到另一块物理磁盘");
        self.button(CHANGE, "更改目录");
        self.button(EXPORT, "导出已选  F9");
        self.button(STOP, "取消  Esc");
        self.add(
            STATUS,
            "STATIC",
            "   本地离线处理，原始镜像只读打开。",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.make_fonts();
    }
    fn place(&mut self, id: i32, x: i32, y: i32, w: i32, h: i32) {
        self.visible.push(id);
        let ctrl = self.ctrl(id);
        let combo = matches!(
            id,
            DEVICE | PARTS | SECTOR | CATEGORY | AGE | SIZE | GROUP | SORT
        );
        unsafe {
            if combo {
                send(ctrl, CB_SETITEMHEIGHT, usize::MAX, self.px(h - 6) as isize);
            }
            MoveWindow(
                ctrl,
                self.px(x),
                self.px(y),
                self.px(w.max(1)),
                self.px(if combo { 240 } else { h.max(1) }),
                1,
            );
            ShowWindow(ctrl, SW_SHOWNA);
        }
    }
    fn metrics(&self) -> (i32, i32, i32, i32, i32, i32) {
        let (w, h) = self.area();
        let sidebar = if w < 1050 { 112 } else { 178 };
        let pad = if w < 1050 { 15 } else { 28 };
        let top = if h < 610 { 52 } else { 78 };
        let step = ((h - top - 97) / if self.mode == Mode::Advanced { 7 } else { 6 }).clamp(40, 77);
        (w, h, sidebar, pad, top, step)
    }
    pub(super) fn layout(&mut self) {
        let (w, h, sidebar, pad, top, step) = self.metrics();
        let x = sidebar + pad;
        let span = w - x - pad;
        let b = if h < 610 { 30 } else { 36 };
        self.visible.clear();
        for (i, id) in [HOME, ADV, RESULTS].into_iter().enumerate() {
            self.place(id, 10, top + 30 + i as i32 * 53, sidebar - 20, 42)
        }
        self.place(HELP, 10, h - 72, sidebar - 20, 39);
        let busy = self.job.is_some() && !matches!(self.job, Some(Job::Devices | Job::Page));
        self.place(STATUS, x, h - 47, span - if busy { 110 } else { 0 }, 34);
        if busy {
            self.place(STOP, w - pad - 100, h - 47, 100, 34)
        }
        if self.mode == Mode::Location {
            let name_h = ((h - top) / 5).clamp(66, 126);
            self.place(LABEL + FULL_NAME, x, top, span - 126, b);
            self.place(COPY_NAME, w - pad - 116, top, 116, b);
            self.place(FULL_NAME, x, top + b + 6, span, name_h);
            let y = top + b + name_h + 18;
            self.place(LABEL + FULL_PATH, x, y, span - 126, b);
            self.place(COPY_PATH, w - pad - 116, y, 116, b);
            self.place(FULL_PATH, x, y + b + 6, span, h - 70 - 2 * b - y);
            self.place(BACK, w - pad - 150, h - 58 - b, 150, b);
        } else if self.mode != Mode::List {
            let l = x + if span < 800 { 106 } else { 135 };
            let space = w - pad - l - 22;
            let y = top + step + ((step - b) / 2);
            for (i, id) in [DEVICE, SOURCE, WORK, NAME].into_iter().enumerate() {
                if id != NAME || self.mode == Mode::Home {
                    self.place(LABEL + id, x + 18, y + i as i32 * step, l - x - 20, b);
                }
            }
            self.place(DEVICE, l, y, space, b);
            for (i, id, btn) in [(1, SOURCE, BROWSE), (2, WORK, FOLDER)] {
                self.place(id, l, y + step * i, space - 112, b);
                self.place(btn, l + space - 102, y + step * i, 102, b);
            }
            if self.mode == Mode::Home {
                self.place(NAME, l, y + step * 3, space, b);
            } else {
                let row = y + step * 3;
                self.place(SECTOR, l, row, 111, b);
                self.place(OFFSET, l + 120, row, 121, b);
                self.place(PARTS, l + 250, row, space - 361, b);
                self.place(PROBE, l + space - 102, row, 102, b);
                for (id, dx, dw) in [
                    (PNG, 0, 70),
                    (JPEG, 74, 74),
                    (OFFICE, 152, 125),
                    (LOG, 280, 112),
                    (ASSEMBLE, 399, 125),
                ] {
                    self.place(id, l + dx, row + step, dw, b);
                }
                self.place(LIMIT, l + space - 90, row + step, 90, b);
                let y = row + 2 * step;
                for (id, at, label_w, field_w) in [
                    (TIMEOUT, 0, 116, 60),
                    (RETRIES, 192, 78, 54),
                    (FILE_MIB, 342, 179, space - 521),
                ] {
                    self.place(LABEL + id, l + at, y, label_w, b);
                    self.place(id, l + at + label_w, y, field_w.min(144), b);
                }
                self.place(CAPTURE, x, h - 58 - b, 105, b);
                self.place(RESUME, x + 113, h - 58 - b, 105, b);
            }
            self.place(OPEN, w - pad - 305, h - 58 - b, 135, b);
            self.place(START, w - pad - 158, h - 58 - b, 158, b);
        } else {
            self.place(SCOPE, x, top - 12, span, 30);
            let y = top + 22;
            let a = (span - 290) * 56 / 100;
            self.place(SEARCH, x, y, a, b);
            self.place(PREFIX, x + a + 9, y, 97, b);
            self.place(DIRECTORY, x + a + 111, y, span - 290 - a, b);
            self.place(APPLY, w - pad - 169, y, 64, b);
            self.place(RESET, w - pad - 97, y, 97, b);
            let cw = (span - 32) / 5;
            for (i, id) in [CATEGORY, AGE, SIZE, GROUP, SORT].into_iter().enumerate() {
                self.place(id, x + (cw + 8) * i as i32, y + b + 7, cw, b)
            }
            let y = y + 2 * b + 16;
            self.place(COUNT, x, y, span - 164, 32);
            if !self.full && !self.interim {
                self.place(MORE, w - pad - 156, y, 156, 32)
            }
            let y = y + 38;
            let bottom = h - 74 - 2 * b;
            let side = (span * 29 / 100).clamp(224, 345);
            let tw = span - side - 12;
            self.place(TABLE, x, y, tw, bottom - y);
            let flexible = tw - (40 + 84 + 95 + 125) - 24;
            let name = (flexible * 53 / 100).clamp(144, 460);
            for (i, n) in [40, name, 84, 95, 125, (flexible - name).max(136)]
                .into_iter()
                .enumerate()
            {
                send(self.ctrl(TABLE), LVM_SETCOLUMNWIDTH, i, self.px(n) as isize);
            }
            let dx = x + tw + 12;
            self.place(PANEL, dx, y, side, 30);
            let img = self.image_height();
            self.place(DETAILS, dx, y + 30 + img, side, bottom - y - 30 - img);
            for (i, id) in [MARK, ALL, CLEAR, PREVIEW].into_iter().enumerate() {
                self.place(id, x + 100 * i as i32, bottom + 7, 92, b)
            }
            self.place(LOCATION, x + 400, bottom + 7, 125, b);
            if self.output.is_some() {
                self.place(REVEAL, w - pad - 115, bottom + 7, 115, b)
            }
            self.place(TARGET, x, h - 58 - b, span - 274, b);
            self.place(CHANGE, w - pad - 265, h - 58 - b, 103, b);
            self.place(EXPORT, w - pad - 153, h - 58 - b, 153, b);
        }
        for &id in &self.controls {
            if !self.visible.contains(&id) {
                unsafe {
                    ShowWindow(self.ctrl(id), SW_HIDE);
                }
            }
        }
        self.enabled();
        refresh(self.h);
    }
    pub(super) fn enabled(&self) {
        let free = self.job.is_none();
        for &id in &self.visible {
            let on = match id {
                SOURCE if self.job == Some(Job::Devices) => true,
                STOP | HELP | STATUS | COUNT | SCOPE | DETAILS | PANEL | TABLE => true,
                RESULTS => free && !self.session.as_os_str().is_empty() && !self.interim,
                MARK | ALL => free && self.count > 0,
                LOCATION => free && self.count > 0 && !self.interim,
                COPY_NAME => !text(self.ctrl(FULL_NAME)).is_empty(),
                COPY_PATH => !text(self.ctrl(FULL_PATH)).is_empty(),
                CLEAR => free && self.selected > 0,
                PREVIEW => free && self.count > 0,
                EXPORT => free && self.selected > 0,
                _ => free || self.job == Some(Job::Page),
            };
            enable(self.ctrl(id), on);
        }
    }
    fn image_height(&self) -> i32 {
        if self.thumbnail.is_none() {
            return 0;
        }
        let (_, h, _, _, top, _) = self.metrics();
        ((h - top - 280) / 2).clamp(50, 240)
    }

    unsafe fn print(&self, dc: HDC, r: RECT, s: &str, font: usize, color: u32, style: u32) {
        let mut rc = r;
        let old = SelectObject(dc, self.fonts[font]);
        SetTextColor(dc, rgb(color));
        SetBkMode(dc, TRANSPARENT as i32);
        DrawTextW(
            dc,
            wide(s).as_ptr(),
            -1,
            &mut rc,
            style | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS,
        );
        SelectObject(dc, old);
    }
    pub(super) unsafe fn draw_button(&self, item: &DRAWITEMSTRUCT) {
        let id = item.CtlID as i32;
        let nav = matches!(id, HOME | ADV | RESULTS | HELP);
        let active = matches!(
            (self.mode, id),
            (Mode::Home, HOME) | (Mode::Advanced, ADV) | (Mode::List | Mode::Location, RESULTS)
        );
        let primary = matches!(id, START | EXPORT | APPLY | PREVIEW);
        let (mut bg, mut fg) = if active {
            (0x19463f, 0x8df1d3)
        } else if nav {
            (NAV, 0xe0ecea)
        } else if primary {
            (TEAL, WHITE)
        } else {
            (0xe2eeed, 0x165e55)
        };
        if item.itemState & ODS_DISABLED != 0 {
            fg = if nav { 0x849498 } else { 0x637779 };
            if !nav {
                bg = 0xe5ebeb
            }
        } else if item.itemState & ODS_SELECTED != 0 {
            bg = 0x11584f;
            fg = WHITE
        }
        let mut r = item.rcItem;
        let dc = item.hDC;
        fill(dc, r, bg);
        if active {
            fill(dc, rect(0, 0, self.px(4), r.bottom), 0x45d0b4);
        }
        self.print(dc, r, &text(item.hwndItem), 0, fg, DT_CENTER);
        if item.itemState & ODS_FOCUS != 0 {
            InflateRect(&mut r, -3, -3);
            DrawFocusRect(dc, &r);
        }
    }
    pub(super) unsafe fn paint(&self) {
        let mut ps = PAINTSTRUCT::default();
        let dc = BeginPaint(self.h, &mut ps);
        let (w, h, s, p, top, step) = self.metrics();
        let r = |x, y, a, b| rect(self.px(x), self.px(y), self.px(a), self.px(b));
        let x = s + p;
        let span = w - x - p;
        fill(dc, ps.rcPaint, PAPER);
        fill(dc, r(0, 0, s, h + 1), NAV);
        fill(dc, r(20, top / 2 - 12, 6, 25), 0x41c9aa);
        fill(dc, r(28, top / 2 - 5, 6, 18), 0x41c9aa);
        self.print(dc, r(44, 0, s - 44, top), "拾回", 3, WHITE, 0);
        if s > 120 {
            self.print(
                dc,
                r(18, h - 122, s - 30, 32),
                "本地离线   /   测试版",
                1,
                0xa4b9ba,
                0,
            );
        }
        let title = match self.mode {
            Mode::Home => "查找丢失的文件",
            Mode::Advanced => "高级模式",
            Mode::Location => "完整名称与路径",
            Mode::List => {
                if self.interim {
                    "正在查找"
                } else {
                    "查找结果"
                }
            }
        };
        self.print(dc, r(x, 0, span - 200, top), title, 3, INK, 0);
        self.print(
            dc,
            r(w - p - 210, 0, 210, top),
            "只读访问  ·  本机处理",
            1,
            TEAL,
            DT_RIGHT,
        );
        if matches!(self.mode, Mode::Home | Mode::Advanced) {
            fill(dc, r(x, top, span, step - 6), 0xffefd9);
            fill(dc, r(x, top, 4, step - 6), 0xce8138);
            self.print(
                dc,
                r(x + 17, top, span - 28, step - 6),
                "请停止向源盘写入数据。把会话与恢复文件保存到另一块物理磁盘，避免覆盖原文件。",
                0,
                0x864a10,
                0,
            );
            let advanced = self.mode == Mode::Advanced;
            fill(
                dc,
                r(x, top + step, span, step * if advanced { 6 } else { 5 }),
                WHITE,
            );
            if advanced {
                self.print(
                    dc,
                    r(x + 18, top + 4 * step, 118, step),
                    "扇区 / 偏移",
                    0,
                    INK,
                    0,
                );
                self.print(
                    dc,
                    r(x + 18, top + 5 * step, 118, step),
                    "深扫 / 上限",
                    0,
                    INK,
                    0,
                );
                self.print(
                    dc,
                    r(x + 18, top + 6 * step, 100, step),
                    "任务参数",
                    0,
                    INK,
                    0,
                );
            }
            if !advanced {
                self.print(
                    dc,
                    r(x + 18, top + 5 * step, span - 36, step),
                    "当前测试版仅扫描镜像。实体盘只显示盘符，分区选择和内容深扫在高级模式中。",
                    1,
                    MUTED,
                    0,
                );
            }
        } else if self.mode == Mode::List
            && let Some((iw, ih, data)) = &self.thumbnail
        {
            let mut rc = RECT::default();
            GetWindowRect(self.ctrl(DETAILS), &mut rc);
            let mut pt = POINT {
                x: rc.left,
                y: rc.top,
            };
            ScreenToClient(self.h, &mut pt);
            let height = self.px(self.image_height());
            let width = rc.right - rc.left;
            fill(dc, rect(pt.x, pt.y - height, width, height), WHITE);
            let ratio = (width as f32 / *iw as f32).min(height as f32 / *ih as f32);
            let (a, b) = ((*iw as f32 * ratio) as i32, (*ih as f32 * ratio) as i32);
            let info = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: *iw,
                    biHeight: -*ih,
                    biPlanes: 1,
                    biBitCount: 32,
                    ..Default::default()
                },
                ..Default::default()
            };
            SetStretchBltMode(dc, HALFTONE);
            StretchDIBits(
                dc,
                pt.x + (width - a) / 2,
                pt.y - (height + b) / 2,
                a,
                b,
                0,
                0,
                *iw,
                *ih,
                data.as_ptr() as _,
                &info,
                DIB_RGB_COLORS,
                SRCCOPY,
            );
        }
        EndPaint(self.h, &ps);
    }
}
