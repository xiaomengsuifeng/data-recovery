use super::*;
use windows_sys::Win32::System::SystemServices::{SS_CENTERIMAGE, SS_NOPREFIX, SS_OWNERDRAW};

impl App {
    pub(super) fn new(h: HWND, scale: i32, fixed: bool) -> Self {
        Self {
            h,
            scale,
            fixed,
            bridge: None,
            job: None,
            mode: Mode::Home,
            fonts: [null_mut(); FONT_COUNT],
            controls: vec![],
            visible: vec![],
            fields: vec![],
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
            0,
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
        for (i, (size, weight)) in FONT_STYLES.into_iter().enumerate() {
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
                wide(if i >= ICON {
                    "Segoe Fluent Icons"
                } else {
                    "Microsoft YaHei UI"
                })
                .as_ptr(),
            );
        }
        for &id in &self.controls {
            let font = match id {
                TABLE | SCOPE | STATUS | DETAILS | PREFIX | PNG | JPEG | OFFICE | LOG
                | ASSEMBLE => SMALL,
                PANEL => HEADING,
                _ if matches!(id - LABEL, SOURCE | WORK | NAME | FULL_NAME | FULL_PATH) => STRONG,
                _ if id >= LABEL => SMALL,
                _ => BODY,
            };
            send(self.ctrl(id), WM_SETFONT, self.fonts[font] as usize, 1);
        }
        // A report view takes its row height from the small image list. The
        // control owns the current list and returns the old one on DPI changes.
        let rows = ImageList_Create(1, self.px(30), ILC_COLOR32, 0, 1);
        if rows != 0 {
            let previous = send(
                self.ctrl(TABLE),
                LVM_SETIMAGELIST,
                LVSIL_SMALL as usize,
                rows,
            );
            if previous != 0 {
                ImageList_Destroy(previous);
            }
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
            "来源类型",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.combo(DEVICE, &["本地文件镜像"]);
        self.add(
            LABEL + SOURCE,
            "STATIC",
            "文件镜像",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(SOURCE, "选择镜像文件，或粘贴镜像、会话路径");
        self.button(BROWSE, "浏览文件");
        self.add(
            LABEL + WORK,
            "STATIC",
            "保存位置",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(WORK, "选择用于保存会话和恢复文件的现有文件夹");
        self.button(FOLDER, "选择目录");
        self.add(
            LABEL + NAME,
            "STATIC",
            "记得名称",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(NAME, "选填，输入文件名或路径的一部分");
        self.combo(SECTOR, &["512 字节", "1024 字节", "2048 字节", "4096 字节"]);
        self.add(
            LABEL + OFFSET,
            "STATIC",
            "起始扇区",
            SS_NOPREFIX | SS_CENTERIMAGE,
        );
        self.edit(OFFSET, "自动识别");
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
            (FILE_MIB, "单文件导出上限（MiB）", "1024"),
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
            LVS_OWNERDATA | LVS_REPORT | LVS_SHOWSELALWAYS | LVS_SINGLESEL | LVS_NOSORTHEADER,
        );
        let t = self.ctrl(TABLE);
        SetWindowTheme(t, wide("Explorer").as_ptr(), null());
        send(t, LVM_SETTEXTCOLOR, 0, rgb(INK) as isize);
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
        self.add(PANEL, "STATIC", "文件详情", SS_NOPREFIX | SS_CENTERIMAGE);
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
            "选择镜像开始查找，或按 F6 打开已有会话。",
            SS_OWNERDRAW,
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
            let rc = self.bounds(x, y, w.max(1), h.max(1));
            MoveWindow(
                ctrl,
                rc.left,
                rc.top,
                rc.right - rc.left,
                if combo {
                    self.px(240)
                } else {
                    rc.bottom - rc.top
                },
                1,
            );
            if combo {
                // Moving a native dropdown can reset its field height. Keep
                // the system's own border metrics when matching the other controls.
                let mut actual = RECT::default();
                GetWindowRect(ctrl, &mut actual);
                let content = send(ctrl, CB_GETITEMHEIGHT, usize::MAX, 0) as i32;
                let frame = actual.bottom - actual.top - content;
                send(
                    ctrl,
                    CB_SETITEMHEIGHT,
                    usize::MAX,
                    (rc.bottom - rc.top - frame) as isize,
                );
            }
            ShowWindow(ctrl, SW_SHOWNA);
        }
    }

    fn field(&mut self, id: i32, x: i32, y: i32, w: i32, h: i32) {
        self.fields.push((id, self.bounds(x, y, w, h)));
        let inset = if w < 100 { 6 } else { 11 };
        self.place(id, x + inset, y + (h - 22) / 2, w - inset * 2, 22);
    }

    pub(super) fn layout(&mut self) {
        let (w, h) = self.area();
        let m = Metrics::new(w, h, self.mode);
        self.visible.clear();
        self.fields.clear();
        let edge = if m.narrow { 8 } else { 14 };
        for (i, id) in [HOME, ADV, RESULTS].into_iter().enumerate() {
            self.place(
                id,
                edge,
                m.nav_top() + i as i32 * 54,
                m.sidebar - 2 * edge,
                46,
            )
        }
        self.place(HELP, edge, h - 110, m.sidebar - 2 * edge, 42);
        let busy = self.job.is_some() && !matches!(self.job, Some(Job::Devices | Job::Page));
        self.place(
            STATUS,
            m.x,
            m.bottom + 8,
            m.span - if busy { 110 } else { 0 },
            m.b,
        );
        if busy {
            self.place(STOP, m.right() - 100, m.bottom + 8, 100, m.b)
        }
        match self.mode {
            Mode::Home => self.home(&m),
            Mode::Advanced => self.advanced(&m),
            Mode::Location => self.location(&m),
            Mode::List => self.results(&m),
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

    fn paths(&mut self, x: i32, width: i32, source_y: i32, work_y: i32, height: i32) {
        for (id, button, y) in [(SOURCE, BROWSE, source_y), (WORK, FOLDER, work_y)] {
            self.field(id, x, y, width - 122, height);
            self.place(button, x + width - 112, y, 112, height);
        }
    }

    fn start_actions(&mut self, m: &Metrics, y: i32, height: i32) {
        self.place(OPEN, m.right() - 331, y, 145, height);
        self.place(START, m.right() - 174, y, 174, height);
    }

    fn home(&mut self, m: &Metrics) {
        let x = m.x + m.pad;
        let width = m.span - 2 * m.pad;
        let Home {
            step,
            action_y,
            label_y,
            input_y,
            b,
        } = m.home();
        let inset = if m.short { 34 } else { 52 };
        for (id, offset) in [(SOURCE, 0), (WORK, step)] {
            self.place(LABEL + id, x + inset, label_y + offset, 130, 30);
        }
        self.place(LABEL + DEVICE, x + width - 302, label_y, 72, 30);
        self.place(DEVICE, x + width - 230, label_y, 230, 30);
        self.paths(x, width, input_y, input_y + step, b);
        let name_y = m.top + step * 2 + (step * 2 / 3 - b) / 2;
        self.place(LABEL + NAME, x + inset, name_y, 86, b);
        self.field(NAME, x + inset + 100, name_y, width - inset - 100, b);
        send(
            self.ctrl(LABEL + DEVICE),
            WM_SETFONT,
            self.fonts[SMALL] as usize,
            1,
        );
        self.start_actions(m, action_y, m.action_height());
    }

    fn advanced(&mut self, m: &Metrics) {
        let (step, action_y) = m.advanced();
        let label = m.x + m.pad;
        let x = label + if m.narrow { 86 } else { 116 };
        let width = m.right() - m.pad - x;
        let b = m.b;
        let y = |row| m.top + 6 + row * step + (step - b) / 2;
        send(
            self.ctrl(LABEL + DEVICE),
            WM_SETFONT,
            self.fonts[STRONG] as usize,
            1,
        );
        for (i, id) in [DEVICE, SOURCE, WORK].into_iter().enumerate() {
            self.place(LABEL + id, label, y(i as i32), x - label, b);
        }
        self.place(DEVICE, x, y(0), width.min(315), b);
        self.paths(x, width, y(1), y(2), b);
        self.place(SECTOR, x, y(3), 108, b);
        self.place(LABEL + OFFSET, x + 121, y(3), 62, b);
        self.field(OFFSET, x + 184, y(3), 104, b);
        self.place(PARTS, x + 298, y(3), width - 420, b);
        self.place(PROBE, x + width - 112, y(3), 112, b);
        let gap = ((width - 590) / 5).clamp(0, 20);
        let mut left = x;
        for (id, size) in [
            (PNG, 58),
            (JPEG, 62),
            (OFFICE, 110),
            (LOG, 97),
            (ASSEMBLE, 114),
        ] {
            self.place(id, left, y(4), size, b);
            left += size + gap;
        }
        self.field(LIMIT, x + width - 78, y(4), 78, b);
        let space = ((width - 555) / 2).clamp(10, 46);
        left = x;
        for (id, label_w, input_w) in [(TIMEOUT, 108, 66), (RETRIES, 72, 59), (FILE_MIB, 164, 86)] {
            self.place(LABEL + id, left, y(5), label_w, b);
            self.field(id, left + label_w, y(5), input_w, b);
            left += label_w + input_w + space;
        }
        self.place(CAPTURE, m.x, action_y, 108, m.action_height());
        self.place(RESUME, m.x + 118, action_y, 108, m.action_height());
        self.start_actions(m, action_y, m.action_height());
    }

    fn location(&mut self, m: &Metrics) {
        let x = m.x + m.pad;
        let width = m.span - m.pad * 2;
        let (split, end) = m.location();
        for (id, copy, y, bottom) in [
            (FULL_NAME, COPY_NAME, m.top, split - 12),
            (FULL_PATH, COPY_PATH, split, end),
        ] {
            self.place(LABEL + id, x, y + 10, width - 125, m.b);
            self.place(copy, x + width - 114, y + 10, 114, m.b);
            self.place(id, x, y + m.b + 17, width, bottom - y - m.b - 29);
        }
        self.place(BACK, m.right() - 156, end + 12, 156, m.b);
    }

    fn results(&mut self, m: &Metrics) {
        let b = m.b;
        if m.short {
            self.place(SCOPE, m.x + 145, 11, m.span - 310, 32);
        } else {
            self.place(SCOPE, m.x, m.top - 39, m.span - 8, 26);
        }
        let r = m.results();
        let x = m.x + r.pad;
        let width = m.span - r.pad * 2;
        let y = m.top + r.pad;
        let space = width - 302;
        let search_w = space * 57 / 100;
        self.field(SEARCH, x, y, search_w, b);
        self.place(PREFIX, x + search_w + 12, y, 88, b);
        self.field(DIRECTORY, x + search_w + 108, y, space - search_w, b);
        self.place(APPLY, x + width - 184, y, 82, b);
        self.place(RESET, x + width - 94, y, 94, b);
        for (i, id) in [CATEGORY, AGE, SIZE, GROUP, SORT].into_iter().enumerate() {
            let left = i as i32 * (width + 9) / 5;
            let right = (i as i32 + 1) * (width + 9) / 5 - 9;
            self.place(id, x + left, y + b + 8, right - left, b);
        }

        let tw = r.table_w;
        let head = r.head;
        let more = !self.full && !self.interim;
        self.place(
            COUNT,
            x,
            r.top + 1,
            tw - 2 * r.pad - if more { 148 } else { 0 },
            head - 2,
        );
        if more {
            self.place(MORE, m.x + tw - r.pad - 140, r.top + (head - b) / 2, 140, b);
        }
        self.place(
            TABLE,
            m.x + 2,
            r.top + head,
            tw - 4,
            r.tools - r.top - head - r.pad,
        );
        // A scrollbar uses the monitor's DPI even in a fixed-scale test window.
        let scroll = unsafe { GetSystemMetricsForDpi(SM_CXVSCROLL, GetDpiForWindow(self.h)) };
        let available = tw - 4 - (scroll * 100 + self.scale - 1) / self.scale - 3;
        for (i, size) in column_widths(available).into_iter().enumerate() {
            send(
                self.ctrl(TABLE),
                LVM_SETCOLUMNWIDTH,
                i,
                self.px(size) as isize,
            );
        }
        for (i, id) in [MARK, ALL, CLEAR].into_iter().enumerate() {
            self.place(id, x + 96 * i as i32, r.tools, 88, b);
        }
        if self.output.is_some() {
            self.place(REVEAL, m.x + tw - r.pad - 107, r.tools, 107, b);
        }
        let dx = m.x + tw + m.gap + r.pad;
        let side = m.right() - r.pad - dx;
        self.place(PANEL, dx, r.top + 1, side, head - 2);
        let img = r.image_height(self.thumbnail.is_some());
        let details_y = r.top + head + r.pad + img;
        self.place(DETAILS, dx, details_y, side, r.tools - r.pad - details_y);
        self.place(PREVIEW, dx, r.tools, side - 120, b);
        self.place(LOCATION, dx + side - 112, r.tools, 112, b);
        let export_y = m.bottom - b;
        self.field(TARGET, m.x + 80, export_y, m.span - 365, b);
        self.place(CHANGE, m.right() - 275, export_y, 104, b);
        self.place(EXPORT, m.right() - 161, export_y, 161, b);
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
            if matches!(id, PREFIX | PNG | JPEG | OFFICE | LOG | ASSEMBLE) {
                refresh(self.ctrl(id));
            }
        }
    }
}

// All positions are logical pixels. Controls and their painted surfaces use
// the same calculations, including when the window moves to a different DPI.
struct Metrics {
    sidebar: i32,
    narrow: bool,
    short: bool,
    x: i32,
    span: i32,
    top: i32,
    bottom: i32,
    pad: i32,
    gap: i32,
    b: i32,
}

struct Home {
    step: i32,
    action_y: i32,
    label_y: i32,
    input_y: i32,
    b: i32,
}

struct Results {
    top: i32,
    head: i32,
    table_w: i32,
    tools: i32,
    pad: i32,
}

impl Results {
    fn image_height(&self, has_image: bool) -> i32 {
        if !has_image {
            return 0;
        }
        let room = self.tools - self.top - self.head - 2 * self.pad;
        (room * 55 / 100).min(240).min(room - 66).max(0)
    }
}

impl Metrics {
    fn new(w: i32, h: i32, mode: Mode) -> Self {
        let narrow = w < 1100;
        let short = h < 610;
        let sidebar = if narrow { 128 } else { 200 };
        let margin = if narrow { 14 } else { 32 };
        let mut span = w - sidebar - 2 * margin;
        if mode != Mode::List {
            span = span.min(1040);
        }
        Self {
            sidebar,
            narrow,
            short,
            x: sidebar + (w - sidebar - span) / 2,
            span,
            top: if short { 54 } else { 98 },
            bottom: h - if short { 46 } else { 56 },
            pad: if narrow { 16 } else { 26 },
            gap: if short || narrow { 10 } else { 16 },
            b: if short { 30 } else { 36 },
        }
    }

    fn nav_top(&self) -> i32 {
        if self.short { 78 } else { 122 }
    }

    fn right(&self) -> i32 {
        self.x + self.span
    }

    fn action_height(&self) -> i32 {
        if self.short { 34 } else { 46 }
    }

    fn warning(&self) -> i32 {
        if self.short { 36 } else { 50 }
    }

    fn home(&self) -> Home {
        let fixed = self.warning() + 12 + self.gap + self.action_height();
        let step = ((self.bottom - self.top - fixed) * 3 / 8).min(172);
        let b = if self.short { 30 } else { 40 };
        let offset = if self.short { 39 } else { 51 };
        let label_y = self.top + (step - b - offset) / 2;
        Home {
            step,
            action_y: self.top + 2 * step + step * 2 / 3 + self.warning() + 12 + self.gap,
            label_y,
            input_y: label_y + offset,
            b,
        }
    }

    fn advanced(&self) -> (i32, i32) {
        let fixed = self.warning() + 2 * self.gap + self.action_height() + 12;
        let step = ((self.bottom - self.top - fixed) / 6).min(78);
        (step, self.top + 6 * step + fixed - self.action_height())
    }

    fn location(&self) -> (i32, i32) {
        let end = self.bottom - self.b - 12;
        (self.top + (end - self.top) * 2 / 5, end)
    }

    fn results(&self) -> Results {
        let pad = if self.short || self.narrow { 8 } else { 14 };
        let side = (self.span * 31 / 100).clamp(236, 365);
        Results {
            top: self.top + 2 * (self.b + pad) + 8 + self.gap,
            table_w: self.span - self.gap - side,
            head: if self.short { 36 } else { 50 },
            tools: self.bottom - self.b * 2 - self.gap - pad,
            pad,
        }
    }
}

fn column_widths(width: i32) -> [i32; 6] {
    let (check, size, evidence, date) = if width < 580 {
        (32, 66, 72, 104)
    } else {
        (40, 80, 88, 122)
    };
    let flexible = width - check - size - evidence - date;
    let name = (flexible * 56 / 100).clamp(92, 460);
    [check, name, size, evidence, date, (flexible - name).max(68)]
}

impl App {
    pub(super) unsafe fn paint(&self) {
        let mut ps = PAINTSTRUCT::default();
        let dc = BeginPaint(self.h, &mut ps);
        let (w, h) = self.area();
        let m = Metrics::new(w, h, self.mode);
        fill(dc, ps.rcPaint, PAPER);
        self.draw_header(dc, &m, h);
        match self.mode {
            Mode::Home | Mode::Advanced => self.draw_form(dc, &m),
            Mode::List => self.draw_results(dc, &m),
            Mode::Location => {
                let (split, end) = m.location();
                for (y, bottom) in [(m.top, split - 12), (split, end)] {
                    self.panel(dc, self.bounds(m.x, y, m.span, bottom - y), 12, WHITE, LINE);
                }
            }
        }
        self.draw_fields(dc);
        EndPaint(self.h, &ps);
    }

    unsafe fn draw_header(&self, dc: HDC, m: &Metrics, h: i32) {
        let r = |x, y, w, h| self.bounds(x, y, w, h);
        let side = m.sidebar;
        fill(dc, r(0, 0, side, h + 1), NAV);
        let brand_x = if m.narrow { 14 } else { 26 };
        let brand_y = (m.nav_top() - 60) / 2;
        let logo = r(brand_x, brand_y, 38, 38);
        self.panel(dc, logo, 11, MINT, MINT);
        self.print(dc, logo, "\u{e81c}", SYMBOL, NAV, DT_CENTER);
        self.print(
            dc,
            r(brand_x + 49, brand_y, side - brand_x - 49, 38),
            "拾回",
            TITLE,
            WHITE,
            0,
        );
        let line_x = if m.narrow { 12 } else { 22 };
        for y in [m.nav_top() - 18, h - 58] {
            fill(dc, r(line_x, y, side - 2 * line_x, 1), 0x29444d);
        }
        self.panel(dc, r(line_x + 4, h - 33, 8, 8), 4, MINT, MINT);
        self.print(
            dc,
            r(line_x + 22, h - 46, side - 40, 34),
            "本地离线",
            SMALL,
            0xb8cdd3,
            0,
        );
        if !m.narrow {
            self.print(
                dc,
                r(side - 75, h - 46, 48, 34),
                "测试版",
                KEY,
                0x9bb4be,
                DT_RIGHT,
            );
        }

        let (title, hint) = match self.mode {
            Mode::Home => (
                "查找丢失的文件",
                "从本地磁盘镜像中查找文件，预览后再按需导出。",
            ),
            Mode::Advanced => ("高级模式", "核对分区位置，选择需要深度搜索的文件类型。"),
            Mode::Location => (
                "完整名称与路径",
                "核对文件来源。可复制全文，也可以选中一段文字。",
            ),
            Mode::List if self.interim => ("正在查找", ""),
            Mode::List => ("查找结果", ""),
        };
        let y = if m.short { 7 } else { 18 };
        self.print(dc, r(m.x, y, m.span - 180, 40), title, TITLE, INK, 0);
        if !m.short && !hint.is_empty() {
            self.print(
                dc,
                r(m.x, m.top - 39, m.span - 8, 26),
                hint,
                SMALL,
                MUTED,
                0,
            );
        }
        let x = m.right() - 124;
        self.panel(dc, r(x, y + 4, 124, 32), 16, PALE, 0xccebe2);
        self.print(
            dc,
            r(x + 13, y + 4, 20, 32),
            "\u{ea18}",
            ICON,
            TEAL,
            DT_CENTER,
        );
        self.print(dc, r(x + 40, y + 4, 80, 32), "镜像只读", SMALL, 0x076758, 0);
    }

    unsafe fn draw_form(&self, dc: HDC, m: &Metrics) {
        let r = |x, y, w, h| self.bounds(x, y, w, h);
        let x = m.x + m.pad;
        let width = m.span - 2 * m.pad;
        let warning = if self.mode == Mode::Home {
            let Home {
                step,
                action_y,
                label_y,
                ..
            } = m.home();
            self.panel(
                dc,
                r(m.x, m.top, m.span, action_y - m.gap - m.top),
                12,
                WHITE,
                LINE,
            );
            for at in [1, 2] {
                fill(dc, r(x, m.top + step * at, width, 1), LINE);
            }
            let icon_size = if m.short { 26 } else { 38 };
            let first = label_y + 15;
            for (mid, icon) in [
                (first, "\u{eda2}"),
                (first + step, "\u{f12b}"),
                (m.top + 2 * step + step / 3, "\u{e8ac}"),
            ] {
                let tile = r(x, mid - icon_size / 2, icon_size, icon_size);
                self.panel(dc, tile, 8, PALE, PALE);
                self.print(
                    dc,
                    tile,
                    icon,
                    if m.short { ICON } else { SYMBOL },
                    TEAL,
                    DT_CENTER,
                );
            }
            r(x, action_y - m.gap - 12 - m.warning(), width, m.warning())
        } else {
            let (step, action_y) = m.advanced();
            self.panel(dc, r(m.x, m.top, m.span, step * 6 + 12), 12, WHITE, LINE);
            fill(dc, r(x, m.top + 6 + step * 3, width, 1), LINE);
            let field_x = x + if m.narrow { 86 } else { 116 };
            self.print(
                dc,
                r(field_x + 332, m.top + 6, x + width - field_x - 332, step),
                "仅支持文件镜像，实体盘暂未开放。",
                SMALL,
                MUTED,
                0,
            );
            for (i, name) in [(3, "分区设置"), (4, "深度搜索"), (5, "任务参数")] {
                self.print(
                    dc,
                    r(x, m.top + 6 + i * step, field_x - x, step),
                    name,
                    STRONG,
                    INK,
                    0,
                );
            }
            self.print(
                dc,
                r(x + width - 146, m.top + 6 + 4 * step, 64, step),
                "候选上限",
                SMALL,
                MUTED,
                0,
            );
            r(m.x, action_y - m.gap - m.warning(), m.span, m.warning())
        };
        self.panel(dc, warning, 8, 0xfff6e7, 0xf7e5c4);
        let mut note = warning;
        note.left += self.px(15);
        self.print(dc, note, "\u{e7ba}", ICON, 0xa66110, 0);
        note.left += self.px(28);
        self.print(
            dc,
            note,
            "请停止向原盘写入数据。将会话和恢复文件保存到另一块物理磁盘，避免覆盖原文件。",
            SMALL,
            0x88500e,
            0,
        );
    }

    unsafe fn draw_results(&self, dc: HDC, m: &Metrics) {
        let r = |x, y, w, h| self.bounds(x, y, w, h);
        let list = m.results();
        self.panel(
            dc,
            r(m.x, m.top, m.span, list.top - m.gap - m.top),
            10,
            WHITE,
            LINE,
        );
        let dx = m.x + list.table_w + m.gap;
        for (x, width) in [(m.x, list.table_w), (dx, m.right() - dx)] {
            self.panel(
                dc,
                r(x, list.top, width, list.tools + m.b + list.pad - list.top),
                10,
                WHITE,
                LINE,
            );
            fill(dc, r(x + 1, list.top + list.head - 1, width - 2, 1), LINE);
            fill(dc, r(x + 1, list.tools - list.pad, width - 2, 1), LINE);
        }
        let img = list.image_height(self.thumbnail.is_some());
        if img > 0 {
            self.draw_thumbnail(
                dc,
                r(
                    dx + list.pad,
                    list.top + list.head + list.pad / 2,
                    m.right() - dx - 2 * list.pad,
                    img,
                ),
            );
        }
        self.print(
            dc,
            r(m.x, m.bottom - m.b, 79, m.b),
            "导出位置",
            STRONG,
            INK,
            0,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Client dimensions exclude the system frame. Exercise both sides of
    // the compact layout thresholds as well as a maximized window.
    const WIDTHS: [i32; 6] = [870, 878, 1099, 1100, 1224, 1920];
    const HEIGHTS: [i32; 6] = [430, 444, 609, 610, 791, 1200];

    #[test]
    fn form_controls_clear_the_warning_and_status_bar() {
        for w in WIDTHS {
            for h in HEIGHTS {
                let m = Metrics::new(w, h, Mode::Home);
                let home = m.home();
                assert!(home.label_y >= m.top);
                assert!(home.input_y >= home.label_y + 30);
                assert!(home.input_y + home.b < m.top + home.step);
                let warning_y = home.action_y - m.gap - 12 - m.warning();
                assert!(warning_y - (m.top + 2 * home.step) >= home.b);
                assert!(home.action_y + m.action_height() <= m.bottom);

                let (step, y) = m.advanced();
                assert!(step > m.b);
                assert!(m.top + 6 * step + 12 < y - m.gap - m.warning());
                assert!(y + m.action_height() <= m.bottom);
                let (split, end) = m.location();
                assert!(split - 12 - m.top - m.b - 29 >= 40);
                assert!(end - split - m.b - 29 >= 40);
            }
        }
    }

    #[test]
    fn results_fit_with_scrollbar_and_export_actions() {
        for w in WIDTHS {
            let m = Metrics::new(w, 791, Mode::List);
            let list = m.results();
            let available = list.table_w - 4 - 26 - 3;
            let widths = column_widths(available);
            assert_eq!(widths.iter().sum::<i32>(), available);
            assert!(widths[1] >= 92 && widths[5] >= 68);
            assert!(list.table_w - 2 * list.pad >= 3 * 96 + 107);
            let side = m.span - list.table_w - m.gap - 2 * list.pad;
            assert!(side >= 120 + 82);
        }
    }

    #[test]
    fn preview_keeps_room_for_file_details() {
        for h in HEIGHTS {
            let m = Metrics::new(878, h, Mode::List);
            let list = m.results();
            let room = list.tools - list.top - list.head - 2 * list.pad;
            assert_eq!(list.image_height(false), 0);
            assert!((1..=240).contains(&list.image_height(true)));
            assert!(room - list.image_height(true) >= 66);
        }
    }
}
