use super::*;
use shihui_protocol::desktop::ProgressiveExport;
use std::path::Path;

fn explain(e: Error) -> &'static str {
    use Error::*;
    match e {
        SourceChanged => "源镜像已变化，已停止操作。请重新扫描，并核对之前导出的内容。",
        AccessDenied => "没有读取或写入权限。请检查镜像权限，并选择可写的保存位置。",
        ReportNotSaved => "导出报告和备用报告均未保存。请保留目标目录中的文件，逐一独立核对。",
        Output | AlreadyExists => "无法写入新目录或保存报告。请检查可用空间、权限和保存位置。",
        BadPath | NotImage | Io => {
            "无法打开路径。请检查镜像是否存在，保存位置须为已存在的本地文件夹。"
        }
        MissingRange | Media | ShortRead | Truncated => {
            "镜像不完整或部分损坏，请检查采集报告并补齐缺失区间。"
        }
        InvalidTable | InvalidVolume | BadCrc | Overlap | Bounds | SectorSize => {
            "分区或扇区参数无效，镜像也可能已损坏。请在高级模式核对偏移和扇区大小。"
        }
        Cancelled => "任务已取消。未完成的结果不能用于判断文件是否可恢复。",
        InvalidSession | Version => {
            "会话不完整、版本不兼容或校验失败。请确认文件，或使用原始镜像重新查找。"
        }
        InvalidSelection => "请先在列表中选择文件，导出前需勾选。",
        Limit => "已达到处理上限。预览限 32 MiB，候选上限 100 万，单文件导出上限可在高级模式调整。",
        Unsupported => "该来源或文件系统不支持此操作。请检查镜像类型和深扫选项。",
        EngineExit | Disconnected | Protocol => {
            "引擎通信失败。请检查同目录下的 recovery.exe 是否为配套版本。"
        }
        Busy => "任务正在处理，请稍候。",
        SessionBusy => "会话被占用。请关闭使用该会话的其他程序后重试。",
        SessionReadOnly => {
            "无法安全访问只读会话。请关闭占用程序，将整个会话目录连同日志复制到可写位置后重试。"
        }
        _ => "操作未完成，请检查镜像、保存目录和文件系统。",
    }
}

fn export_status(v: &Value) -> (&'static str, bool) {
    let fallback = v["report_fallback"].as_str();
    let unknown = v["progressive_length_unknown_count"].as_u64().unwrap_or(0);
    let skipped = v["progressive_skipped_count"].as_u64().unwrap_or(0);
    let ok = v["status"] == "completed"
        && v["failed_count"] == 0
        && v["partial_count"] == 0
        && v["skipped_count"] == 0
        && v["source_verification"] == "unchanged";
    (
        if ok && fallback.is_some() {
            "文件已写出，目标目录报告保存失败。请查看右侧的备用报告位置并核对内容。"
        } else if ok && unknown > 0 {
            "导出的渐进式 JPEG 缺少原始长度记录，可能缺失字节。请逐一核对。"
        } else if ok {
            "导出完成，文件内容待核对。请在目标目录检查文件和报告。"
        } else if v["status"] == "source_changed" {
            explain(Error::SourceChanged)
        } else if v["status"] == "cancelled" {
            explain(Error::Cancelled)
        } else if skipped > 0
            && v["skipped_count"] == skipped
            && v["failed_count"] == 0
            && v["partial_count"] == 0
            && v["status"] == "completed"
            && fallback.is_none()
        {
            "已跳过缺少原始长度记录的渐进式 JPEG。可先预览，再按 F9 确认是否导出。"
        } else {
            "部分损坏或导出未完成，请检查报告中的错误和跳过项。"
        },
        !ok || fallback.is_some() || unknown > 0,
    )
}

fn directory(p: &Path) -> PathBuf {
    match p.file_name().and_then(|s| s.to_str()) {
        Some(
            "session.json" | "session.sqlite3" | "acquisition.json" | "scan-progress.json"
            | "options.json" | "image.r4",
        ) => p.parent().unwrap_or(p).to_owned(),
        _ => p.to_owned(),
    }
}
fn pick(h: HWND, folder: bool) -> Option<String> {
    // SAFETY: both dialogs run modally, all buffers outlive the call.
    unsafe {
        let mut buf = vec![0u16; 32768];
        if folder {
            let title = wide("选择另一块物理磁盘上的保存目录");
            let info = BROWSEINFOW {
                hwndOwner: h,
                lpszTitle: title.as_ptr(),
                ulFlags: BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE,
                ..Default::default()
            };
            let pidl = SHBrowseForFolderW(&info);
            if pidl.is_null() {
                return None;
            }
            let ok = SHGetPathFromIDListW(pidl, buf.as_mut_ptr());
            CoTaskMemFree(pidl as _);
            if ok == 0 {
                return None;
            }
        } else {
            let filter =
                wide("镜像与会话\0*.img;*.raw;*.dd;*.r4;*.json;*.sqlite3\0所有文件\0*.*\0");
            let mut ofn = OPENFILENAMEW {
                lStructSize: size_of::<OPENFILENAMEW>() as u32,
                hwndOwner: h,
                lpstrFilter: filter.as_ptr(),
                lpstrFile: buf.as_mut_ptr(),
                nMaxFile: buf.len() as u32,
                Flags: OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER,
                ..Default::default()
            };
            if GetOpenFileNameW(&mut ofn) == 0 {
                return None;
            }
        }
        String::from_utf16(&buf[..buf.iter().position(|&c| c == 0)?]).ok()
    }
}
impl App {
    pub(super) fn status(&mut self, t: &str, error: bool) {
        self.error = error;
        self.set(STATUS, t);
        refresh(self.ctrl(STATUS));
    }
    pub(super) fn connect(&mut self) {
        match Bridge::start(self.h as usize) {
            Ok(b) => {
                self.bridge = Some(b);
                self.request(Job::Devices, Action::Devices);
                self.enabled();
            }
            Err(e) => self.status(explain(e), true),
        }
    }
    fn request(&mut self, job: Job, a: Action) {
        if self.job.is_some() {
            return;
        }
        let r = self
            .bridge
            .as_mut()
            .ok_or(Error::EngineExit)
            .and_then(|b| b.request(a));
        if let Err(e) = r {
            self.status(explain(e), true);
            return;
        }
        self.job = Some(job);
        if matches!(job, Job::Open | Job::Scan) {
            self.remembered = if self.mode == Mode::Home && job == Job::Scan {
                self.get(NAME)
            } else {
                String::new()
            };
        }
        let msg = match job {
            Job::Page | Job::Devices => return,
            Job::Probe => "正在读取分区表…",
            Job::Scan => "正在核对镜像并查找文件，搜索尚未完成…",
            Job::Capture => "正在采集并核验镜像…",
            Job::Open => "正在读取会话并建立列表…",
            Job::Mark => "正在更新勾选…",
            Job::Filter => "正在筛选和排序…",
            Job::Preview => "正在核对源镜像并生成预览…",
            Job::Location => "正在读取完整名称与路径…",
            Job::Export => "正在重新核对来源并导出已选文件…",
        };
        self.status(msg, false);
        if job == Job::Mark {
            self.enabled()
        } else {
            self.layout()
        }
    }
    fn destination(&mut self, kind: &str) -> Option<PathBuf> {
        let p = PathBuf::from(self.get(if kind == "export" { TARGET } else { WORK }));
        if !p.is_absolute() {
            self.status("请选择已有的保存目录，并确认它位于另一块物理磁盘。", true);
            return None;
        }
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_micros();
        Some(p.join(format!("shihui-{kind}-{stamp}")))
    }
    pub(super) fn relation(&mut self) {
        if self.mode == Mode::List {
            return;
        }
        let (src, dest) = (self.get(SOURCE), self.get(WORK));
        if src.is_empty() || dest.is_empty() {
            return;
        }
        let disks = |path: &str| {
            let drive = path.get(..1)?;
            if path.as_bytes().get(1) != Some(&b':') {
                return None;
            }
            self.drives
                .as_array()?
                .iter()
                .find(|v| string(&v["drive"]).eq_ignore_ascii_case(drive))?["disks"]
                .as_array()
                .filter(|d| !d.is_empty())
        };
        let (msg, warn) = match (disks(&src), disks(&dest)) {
            (Some(a), Some(b)) if a.iter().any(|disk| b.contains(disk)) => (
                "镜像和保存目录位于同一物理盘。请确认该盘不含待恢复的原始数据。",
                true,
            ),
            (Some(_), Some(_)) => (
                "镜像与保存目录位于不同物理盘。请确认保存目录也与原始数据盘分离。",
                false,
            ),
            _ => (
                "无法核对磁盘关系。请确保保存目录不在待恢复的原始数据盘。",
                true,
            ),
        };
        self.status(msg, warn);
    }
    pub(super) fn clear_parts(&mut self) {
        self.parts.clear();
        self.set(OFFSET, "");
        send(self.ctrl(PARTS), CB_RESETCONTENT, 0, 0);
        self.option(PARTS, "自动选择唯一分区");
        self.choose(PARTS, 0);
    }
    fn source(&mut self, id: i32) {
        let mut image = PathBuf::from(self.get(SOURCE));
        if id == OPEN
            && !matches!(
                image.extension().and_then(|s| s.to_str()),
                Some("json" | "sqlite3")
            )
            && !image.is_dir()
        {
            let Some(s) = pick(self.h, false) else { return };
            self.set(SOURCE, &s);
            image = PathBuf::from(s);
        }
        if !image.is_absolute() {
            self.status("请先选择镜像文件。测试版禁止直接读取实体盘。", true);
            return;
        }
        if id == OPEN {
            let path = directory(&image);
            if image.ends_with("scan-progress.json") {
                if let Some(output) = self.destination("scan") {
                    self.request(Job::Scan, Action::Resume { path, output })
                }
            } else if image.ends_with("acquisition.json") {
                self.mode = Mode::Advanced;
                self.set(SOURCE, &path.join("image.r4").to_string_lossy());
                self.clear_parts();
                self.layout();
                self.source(PROBE);
            } else {
                self.request(Job::Open, Action::Open { path })
            }
            return;
        }
        if self.index(DEVICE) != 0 {
            self.status(
                "实体盘读取尚未开放。请选择「文件镜像」，再选择已有镜像。",
                true,
            );
            return;
        }
        let adv = self.mode == Mode::Advanced;
        let sector = if adv { 512 << self.index(SECTOR) } else { 512 };
        if id == PROBE {
            self.request(Job::Probe, Action::Inspect { image, sector });
            return;
        }
        if matches!(id, CAPTURE | RESUME) {
            let resume = id == RESUME;
            // Resumed captures use the saved options, not a newly edited field.
            let (timeout, retries) = if resume {
                (30, 1)
            } else {
                let (Ok(timeout @ 1..=300), Ok(retries @ 0..=10)) = (
                    self.get(TIMEOUT).parse::<u64>(),
                    self.get(RETRIES).parse::<u64>(),
                ) else {
                    self.status(
                        "采集超时须为 1 至 300 秒，重试次数须为 0 至 10 的整数。",
                        true,
                    );
                    return;
                };
                (timeout, retries)
            };
            if let Some(output) = self.destination("capture") {
                if resume {
                    image = directory(&image)
                }
                self.request(
                    Job::Capture,
                    Action::Acquire {
                        image,
                        output,
                        resume,
                        timeout,
                        retries,
                    },
                )
            }
            return;
        }
        let offset = if !adv || self.get(OFFSET).is_empty() {
            None
        } else if let Ok(n) = self.get(OFFSET).parse::<u64>() {
            Some(n)
        } else {
            self.status("分区偏移应为非负整数，单位是扇区。留空可自动识别。", true);
            return;
        };
        let limit = if adv {
            self.get(LIMIT).parse::<u64>().unwrap_or(0)
        } else {
            100000
        };
        if !(1..=1000000).contains(&limit) {
            self.status("候选上限必须在 1 到 100 万之间。", true);
            return;
        }
        if let Some(output) = self.destination("scan") {
            self.request(
                Job::Scan,
                Action::Scan {
                    image,
                    sector,
                    offset,
                    output,
                    limit,
                    png: adv && self.checked(PNG),
                    jpeg: adv && self.checked(JPEG),
                    office: adv && self.checked(OFFICE),
                    log: adv && self.checked(LOG),
                    assemble: adv && self.checked(ASSEMBLE),
                },
            )
        }
    }
    pub(super) fn act(&mut self, id: i32) {
        if self.mode == Mode::Location && matches!(id, BACK | STOP | RESULTS) {
            self.mode = Mode::List;
            self.status("已返回查找结果，原有勾选保持不变。", false);
            self.layout();
            focus(self.ctrl(TABLE));
            return;
        }
        if id == STOP {
            self.pending_key = None;
            if let Some(b) = &self.bridge
                && self.job.is_some()
            {
                match b.send(Action::Cancel) {
                    Ok(()) => self.status("正在取消，请等待引擎保存可用的进度…", false),
                    Err(e) => self.status(explain(e), true),
                }
            }
            return;
        }
        if id == HELP {
            unsafe {
                MessageBoxW(self.h,wide("F2 开始查找，F3 高级模式，F4 返回结果。用 Tab 移动焦点。\nF5 从镜像查找。F6 打开 session.json、scan-progress.json 或 acquisition.json。\n高级模式可复制镜像并核对完整性。继续采集时选择原采集目录的 options.json。\n\nCtrl+F 搜索，输入后回车。F10 重置筛选。目录筛选包含子目录。\n列表中方向键移动，空格勾选，Ctrl+A 勾选当前结果，回车预览，F9 导出，Esc 取消。\n勾选跨筛选保留，可用「仅已选」复查。文件时间使用 UTC。F11 查看完整路径。预览最多 32 MiB，单文件导出默认 1024 MiB，可在高级模式调整。续采沿用原参数。\n\n文件名和预览不能证明内容完整。请核对导出报告和实际文件。").as_ptr(),wide("拾回使用帮助").as_ptr(),MB_OK);
            }
            return;
        }
        // End/Space can arrive before the owner-data list has requested its
        // last page. Only replay on this same cursor and immutable view.
        if matches!(id, MARK | PREVIEW | LOCATION)
            && self.mode == Mode::List
            && !self.interim
            && matches!(self.job, None | Some(Job::Page))
            && let Some(index) = self.cursor()
            && (self.job.is_some() || self.row(index).is_none())
        {
            self.pending_key = Some((id, index));
            self.page();
            return;
        }
        if self.job.is_some() {
            return;
        }
        if id == SEARCH && self.mode == Mode::List {
            focus(self.ctrl(SEARCH));
            refresh(self.h);
            return;
        }
        if !self.visible.contains(&id) || unsafe { IsWindowEnabled(self.ctrl(id)) } == 0 {
            return;
        }
        match id {
            HOME | ADV | RESULTS => {
                self.mode = match id {
                    ADV => Mode::Advanced,
                    RESULTS => Mode::List,
                    _ => Mode::Home,
                };
                if id != RESULTS {
                    self.status("源镜像以只读方式打开。每次操作都使用新的输出目录。", false);
                }
                self.layout();
                focus(self.ctrl(if id == RESULTS { TABLE } else { SOURCE }));
            }
            FOLDER | BROWSE | CHANGE => {
                if let Some(path) = pick(self.h, id != BROWSE) {
                    self.set(
                        match id {
                            BROWSE => SOURCE,
                            CHANGE => TARGET,
                            _ => WORK,
                        },
                        &path,
                    );
                    if id == BROWSE {
                        self.clear_parts();
                        self.choose(DEVICE, 0);
                    }
                    self.relation();
                }
            }
            OPEN | START | CAPTURE | RESUME | PROBE => self.source(id),
            MORE => {
                if let Some(output) = self.destination("scan") {
                    self.request(Job::Scan, Action::Expand { output })
                }
            }
            APPLY | RESET => {
                if id == RESET {
                    self.reset()
                }
                let filter = Filter {
                    text: self.get(SEARCH),
                    directory: self.get(DIRECTORY),
                    category: self.index(CATEGORY),
                    age: self.index(AGE),
                    size: self.index(SIZE),
                    group: self.index(GROUP),
                    sort: self.index(SORT),
                    prefix: self.checked(PREFIX),
                };
                self.pending_filter = Some(filter.clone());
                self.request(
                    Job::Filter,
                    Action::Page {
                        filter,
                        start: 0,
                        focus: self.focused,
                    },
                );
            }
            MARK | ALL | CLEAR => {
                let start = self.cursor().unwrap_or(0);
                let mode = match id {
                    ALL => Selection::All,
                    CLEAR => Selection::Clear,
                    _ => {
                        let Some(n) = self.cursor().and_then(|i| self.row(i)) else {
                            self.status(explain(Error::InvalidSelection), true);
                            return;
                        };
                        Selection::Toggle(num(&n["row"]))
                    }
                };
                self.request(Job::Mark, Action::Select { mode, start });
            }
            COPY_NAME | COPY_PATH => {
                let edit = self.ctrl(if id == COPY_NAME {
                    FULL_NAME
                } else {
                    FULL_PATH
                });
                focus(edit);
                send(edit, EM_SETSEL, 0, -1);
                send(edit, WM_COPY, 0, 0);
            }
            PREVIEW | LOCATION => {
                if let Some(n) = self.cursor().and_then(|i| self.row(i)) {
                    let row = num(&n["row"]);
                    self.focused = Some(row);
                    if id == LOCATION {
                        self.request(Job::Location, Action::Location { row });
                    } else {
                        self.request(Job::Preview, Action::Preview { row });
                    }
                } else {
                    self.status(explain(Error::InvalidSelection), true)
                }
            }
            EXPORT => {
                let Some(max_file_bytes) = self
                    .get(FILE_MIB)
                    .parse::<u64>()
                    .ok()
                    .and_then(|m| m.checked_mul(1 << 20))
                    .filter(|&n| n != 0 && n <= i64::MAX as u64)
                else {
                    self.status(
                        "请在高级模式中填写有效的单文件上限（MiB 正整数），再按 F4 返回导出。",
                        true,
                    );
                    return;
                };
                if let Some(output) = self.destination("export") {
                    self.request(
                        Job::Export,
                        Action::Export {
                            output,
                            max_file_bytes,
                            progressive: ProgressiveExport::Ask,
                        },
                    )
                }
            }
            REVEAL => {
                if let Some(dir) = &self.output {
                    unsafe {
                        ShellExecuteW(
                            self.h,
                            wide("open").as_ptr(),
                            wide(&dir.to_string_lossy()).as_ptr(),
                            null(),
                            null(),
                            SW_SHOWNORMAL,
                        );
                    }
                }
            }
            _ => (),
        }
    }
    fn reset(&self) {
        self.set(SEARCH, "");
        self.set(DIRECTORY, "");
        for id in [CATEGORY, AGE, SIZE, GROUP, SORT] {
            self.choose(id, 0);
        }
        send(self.ctrl(PREFIX), BM_SETCHECK, 0, 0);
    }

    pub(super) fn page(&mut self) {
        if self.job.is_some() || self.interim {
            return;
        }
        if let Some((id, index)) = self.pending_key.take()
            && self.cursor() == Some(index)
        {
            if self.row(index).is_some() {
                self.act(id);
                return;
            }
            self.pending_key = Some((id, index));
            self.wanted = Some(index / 100 * 100);
        }
        if let Some(start) = self.wanted.take()
            && start < self.count
            && self.row(start).is_none()
        {
            self.request(
                Job::Page,
                Action::Page {
                    filter: self.filter.clone(),
                    start,
                    focus: None,
                },
            )
        }
    }
    fn cache(&mut self, v: &mut Value, replace: bool) {
        let start = num(&v["start"]);
        if replace {
            self.pages.clear();
            self.wanted = None;
        }
        if self.pages.len() >= 5 {
            self.pages.pop_front();
        }
        if let Value::Array(rows) = v["rows"].take() {
            self.pages.push_back((start, rows))
        }
        let table = self.ctrl(TABLE);
        if replace {
            send(
                table,
                LVM_SETITEMCOUNT,
                self.count as usize,
                LVSICF_NOSCROLL as isize,
            );
        }
        refresh(table);
    }
    pub(super) fn highlight(&mut self) {
        if self.interim {
            return;
        }
        let Some(r) = self.cursor().and_then(|i| self.row(i)) else {
            return;
        };
        let n = num(&r["row"]);
        if self.focused == Some(n) {
            return;
        }
        let path = location_label(r);
        let hint = if num(&r["rank"]) == 1 && string(&r["name"]).starts_with('?') {
            "\r\nFAT32 短名开头的 ? 表示首字节已丢失。"
        } else {
            ""
        };
        let details = format!(
            "{}\r\n\r\n{}   ·   {}\r\n{}\r\n\r\n{path}{hint}\r\n\r\n候选编号\r\n{}",
            label(r),
            bytes(r["size"].as_u64().unwrap_or(0)),
            rank(r),
            date(r["mtime"].as_i64().unwrap_or(0)),
            string(&r["id"])
        );
        self.focused = Some(n);
        self.set(PANEL, "文件详情");
        self.set(DETAILS, &details);
        if self.thumbnail.take().is_some() {
            self.layout()
        }
    }
    fn preview(&mut self, v: &Value) {
        let Some(r) = self.cursor().and_then(|i| self.row(i)) else {
            return;
        };
        if r["id"] != v["id"] {
            self.status("当前文件已切换，请重新预览。", false);
            return;
        }
        let name = label(r);
        let view = &v["view"];
        self.thumbnail = None;
        let content = match string(&view["kind"]) {
            "image" => {
                let (w, h) = (
                    num(&view["thumbnail_width"]),
                    num(&view["thumbnail_height"]),
                );
                let s = string(&view["rgba_hex"]);
                if !(1..=256).contains(&w)
                    || !(1..=256).contains(&h)
                    || s.len() != (w * h * 8) as usize
                    || !s.bytes().all(|c| c.is_ascii_hexdigit())
                {
                    self.status(explain(Error::Protocol), true);
                    return;
                }
                let mut data = (0..s.len())
                    .step_by(2)
                    .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap_or(0))
                    .collect::<Vec<_>>();
                for p in data.as_chunks_mut::<4>().0 {
                    p.swap(0, 2)
                }
                self.thumbnail = Some((w as i32, h as i32, data));
                format!("图片   {} × {}", view["width"], view["height"])
            }
            "text" | "office" => format!(
                "内容摘录\r\n{}",
                string(&view["text"]).replace('\n', "\r\n")
            ),
            _ => format!("十六进制片段\r\n{}", string(&view["hex"])),
        };
        self.set(PANEL, "内容预览");
        self.set(
            DETAILS,
            &format!(
                "{name}\r\n\r\n{content}\r\n\r\nSHA-256\r\n{}",
                string(&v["sha256"])
            ),
        );
        if v["progressive_length_unknown"] == true {
            self.status(
                "渐进式 JPEG 缺少原始长度记录。即使能预览，也可能缺失字节。默认跳过导出。",
                true,
            );
        } else {
            self.status("已核对来源。预览仅供辨认，导出后仍需检查文件。", false);
        }
    }
    fn list(&mut self, job: Job, v: &mut Value) {
        let opened = matches!(job, Job::Scan | Job::Open);
        if job == Job::Filter
            && let Some(f) = self.pending_filter.take()
        {
            self.filter = f;
        }
        if opened {
            let remembered = std::mem::take(&mut self.remembered);
            self.interim = false;
            self.mode = Mode::List;
            self.session = string(&v["session"]).into();
            self.partial = v["info"]["partial"] == true;
            self.full =
                v["info"]["full"] == true || v["format"] == "ntfs" || v["info"]["quick"] != true;
            self.scope = if self.partial {
                "搜索尚未完成，部分损坏或已达上限。请核对会话中的警告。"
            } else if v["info"]["full"] == true {
                "已搜索目录和孤立目录项。文件完整性仍需核对。"
            } else if self.full {
                "已按指定条件搜索。文件完整性仍需核对。"
            } else {
                "当前为目录搜索。FAT / exFAT 可继续搜索孤立目录项。"
            }
            .into();
            self.set(SCOPE, &self.scope);
            self.set(MORE, "继续完整搜索");
            self.reset();
            self.filter = Filter::default();
            self.set(SEARCH, &remembered);
            self.set(TARGET, &self.get(WORK));
            self.output = None;
        }
        self.count = num(&v["count"]);
        self.total = num(&v["total"]);
        self.selected = num(&v["selected"]);
        self.cache(v, job != Job::Page);
        if job == Job::Page {
            self.highlight();
            return;
        }
        self.set(
            COUNT,
            &format!(
                "显示 {} / {} 项      已勾选 {} 项",
                self.count, self.total, self.selected
            ),
        );
        if job != Job::Mark || self.filter.group == 5 || self.count == 0 {
            self.focused = None;
            self.thumbnail = None;
            self.set(PANEL, "文件详情");
            let details = if self.count > 0 {
                "选择文件查看详情。按空格勾选，按回车预览。"
            } else if self.selected > 0 {
                "已勾选的文件仍会导出。\r\n\r\n按 F10 重置筛选，再用「仅已选」核对。"
            } else {
                "暂无可查看的文件。"
            };
            self.set(DETAILS, details);
            let i = if job == Job::Mark {
                self.cursor().unwrap_or(0)
            } else {
                num(&v["focus"])
            };
            self.jump(i.min(self.count.saturating_sub(1)));
        }
        self.status(
            if self.count == 0 && self.total > 0 {
                "筛选结果为空。可调整条件或按 F10 重置筛选。"
            } else if self.partial {
                "搜索尚未完成，当前结果只覆盖部分范围。"
            } else if self.count == 0 {
                "当前搜索范围内没有命中。可更改分区或启用深扫。"
            } else {
                "空格勾选，回车预览。导出包含跨筛选保留的勾选，可按「仅已选」核对。"
            },
            false,
        );
        if opened && !self.get(SEARCH).is_empty() {
            post(self.h, ACT, APPLY as usize);
        }
    }
    fn accept(&mut self, job: Job, mut v: Value) {
        if v["partitions"].is_array() {
            self.mode = Mode::Advanced;
            self.clear_parts();
            for p in v["partitions"].as_array().into_iter().flatten() {
                self.parts.push(p["offset"].as_u64().unwrap_or(0));
                self.option(
                    PARTS,
                    &format!(
                        "{}   LBA {}   {}",
                        string(&p["format"]).to_uppercase(),
                        p["offset"],
                        bytes(p["volume_bytes"].as_u64().unwrap_or(0))
                    ),
                );
            }
            if self.parts.len() == 1 {
                self.choose(PARTS, 1);
                self.set(OFFSET, &self.parts[0].to_string());
            }
            self.status(
                &format!(
                    "已识别 {} 个分区。请确认所需分区和偏移，再按 F5 查找。",
                    self.parts.len()
                ),
                self.parts.is_empty(),
            );
            self.layout();
            return;
        }
        match job {
            Job::Devices => {
                self.drives = v["drives"].clone();
                for d in v["drives"].as_array().into_iter().flatten() {
                    self.option(
                        DEVICE,
                        &format!("{} 盘   ·   实体盘暂未开放", string(&d["drive"])),
                    );
                }
            }
            Job::Capture => {
                self.set(SOURCE, string(&v["image"]));
                self.clear_parts();
                let c = &v["coverage"];
                let ok = v["status"] == "completed"
                    && c["sealed"] == true
                    && c["pending"] == 0
                    && c["bad"] == 0;
                self.status(
                    &format!(
                        "已核对 {} 字节，缺失 {} 字节，损坏 {} 字节。{}",
                        c["good"],
                        c["pending"],
                        c["bad"],
                        if ok {
                            "可识别分区并查找。"
                        } else {
                            "请继续采集。"
                        }
                    ),
                    !ok,
                );
            }
            Job::Location => {
                if !self
                    .cursor()
                    .and_then(|i| self.row(i))
                    .is_some_and(|r| r["id"] == v["id"] && r["row"] == v["row"])
                {
                    self.status("当前文件已切换，请重新查看。", false);
                    return;
                }
                let path = string(&v["path"]);
                let residual = v["original"] == false && name_only(path);
                let label = if v["original"] == true {
                    "完整原路径"
                } else if path.is_empty() || residual {
                    "没有可用路径（原路径未知）"
                } else {
                    "观察到的路径（原路径未知）"
                };
                self.set(
                    LABEL + FULL_NAME,
                    if residual {
                        "残留名称"
                    } else {
                        "文件名称"
                    },
                );
                self.set(LABEL + FULL_PATH, label);
                self.set(FULL_PATH, if residual { "" } else { path });
                self.set(
                    FULL_NAME,
                    path.rsplit(['/', '\\']).next().unwrap_or_default(),
                );
                self.mode = Mode::Location;
                self.status(
                    "可选中并复制文字。按 Ctrl+End 查看末尾，Esc 返回结果。",
                    false,
                );
                self.layout();
                focus(self.ctrl(if residual { FULL_NAME } else { FULL_PATH }));
                return;
            }
            Job::Export if v["status"] == "confirmation_required" => {
                let count = num(&v["progressive_count"]);
                let message = format!(
                    "已选文件中有 {count} 张渐进式 JPEG 缺少原始长度记录。即使预览正常，也可能缺失字节。\n\n是否接受风险，在本次导出中包含这些图片？\n选“否”会跳过这些图片，继续导出其他已选文件。选“取消”将停止整次导出。"
                );
                // SAFETY: the owner and both strings live through the modal call.
                let choice = unsafe {
                    MessageBoxW(
                        self.h,
                        wide(&message).as_ptr(),
                        wide("确认导出风险").as_ptr(),
                        MB_YESNOCANCEL | MB_DEFBUTTON2 | MB_ICONWARNING,
                    )
                };
                let progressive = match choice {
                    IDYES => ProgressiveExport::Allow,
                    IDNO => ProgressiveExport::Skip,
                    _ => {
                        self.status("已取消导出，未写入文件。", false);
                        self.layout();
                        return;
                    }
                };
                self.request(
                    Job::Export,
                    Action::Export {
                        output: string(&v["output"]).into(),
                        max_file_bytes: v["max_file_bytes"].as_u64().unwrap_or(0),
                        progressive,
                    },
                );
                return;
            }
            Job::Export => {
                let path = string(&v["output"]);
                self.output = Some(path.into());
                self.thumbnail = None;
                self.set(PANEL, "导出报告");
                let fallback = v["report_fallback"].as_str();
                let report = fallback
                    .map(|p| format!("目标目录报告写入失败，请查看备用报告\r\n{p}"))
                    .unwrap_or_else(|| "请查看 recovery.json 并逐一核对内容。".to_owned());
                let unknown = v["progressive_length_unknown_count"].as_u64().unwrap_or(0);
                let skipped = v["progressive_skipped_count"].as_u64().unwrap_or(0);
                let warning = if skipped > 0 {
                    format!("已跳过 {skipped} 张缺少原始长度记录的渐进式 JPEG，仍可预览。\r\n\r\n")
                } else if unknown > 0 {
                    format!(
                        "已按本次确认导出 {unknown} 张渐进式 JPEG，缺少原始长度记录，可能缺失字节。\r\n\r\n"
                    )
                } else {
                    String::new()
                };
                self.set(DETAILS,&format!("{warning}待核对导出  {} 项\r\n不完整片段  {} 项\r\n失败  {} 项\r\n跳过  {} 项\r\n\r\n{}\r\n\r\n{}",v["exported_unverified_count"],v["partial_count"],v["failed_count"],v["skipped_count"],path,report));
                let (message, warn) = export_status(&v);
                self.status(message, warn)
            }
            Job::Preview => self.preview(&v),
            _ => self.list(job, &mut v),
        }
        if !matches!(job, Job::Page | Job::Devices | Job::Mark)
            || (job == Job::Mark && self.filter.group == 5)
        {
            self.layout();
            if self.mode == Mode::List {
                self.highlight();
                focus(self.ctrl(TABLE))
            }
        } else {
            self.enabled();
            if job == Job::Devices {
                focus(self.ctrl(SOURCE));
                self.relation();
            }
        }
    }

    pub(super) fn drain(&mut self) {
        while let Some(received) = self.bridge.as_ref().and_then(|b| b.rx.try_recv().ok()) {
            let Ok(mut event) = received else {
                self.bridge = None;
                self.job = None;
                self.status(explain(Error::EngineExit), true);
                self.layout();
                return;
            };
            if event.id == 0 {
                if event.data["version"] != shihui_protocol::desktop::VERSION {
                    self.bridge = None;
                    self.status(explain(Error::Version), true);
                    return;
                }
                continue;
            }
            if !self.bridge.as_ref().is_some_and(|b| event.id == b.id) {
                continue;
            }
            let Some(job) = self.job else { continue };
            if !event.done {
                if let Some(n) = event.data["provisional"].as_u64() {
                    if !self.interim {
                        self.interim = true;
                        self.mode = Mode::List;
                        self.session.clear();
                        self.thumbnail = None;
                        self.focused = None;
                        self.set(
                            SCOPE,
                            "搜索尚未完成，仅展示前 100 项临时结果。写入会话后可预览和导出。",
                        );
                        self.set(DETAILS, "源镜像和候选仍在核对中。");
                        self.set(PANEL, "等待核对");
                        self.layout();
                    }
                    self.count = n.min(100) as u32;
                    self.cache(&mut event.data, true);
                    self.set(COUNT, &format!("已发现 {n} 项，正在核对…"));
                } else {
                    self.status(
                        &format!("任务进行中，已处理 {} 条记录…", event.data["records"]),
                        false,
                    )
                }
                break;
            }
            self.job = None;
            if let Some(e) = event.error {
                self.pending_key = None;
                self.pending_filter = None;
                if self.interim {
                    self.interim = false;
                    self.mode = Mode::Advanced;
                    self.pages.clear();
                }
                self.status(explain(e), true);
                if job == Job::Preview {
                    self.thumbnail = None;
                    self.set(PANEL, "无法预览");
                    self.set(DETAILS, explain(e));
                }
                self.layout();
            } else {
                self.accept(job, event.data)
            }
            self.page();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn progressive_skip_does_not_hide_other_export_problems() {
        let mut report = json!({
            "status": "completed", "source_verification": "unchanged",
            "failed_count": 0, "partial_count": 0, "skipped_count": 0,
            "progressive_skipped_count": 0, "progressive_length_unknown_count": 0,
        });
        assert!(!export_status(&report).1);
        report["progressive_length_unknown_count"] = json!(1);
        let (message, warn) = export_status(&report);
        assert!(warn && message.contains("可能缺失字节"));
        report["progressive_length_unknown_count"] = json!(0);
        report["progressive_skipped_count"] = json!(1);
        report["skipped_count"] = json!(1);
        let (message, warn) = export_status(&report);
        assert!(warn && message.contains("F9"));
        for (field, value) in [
            ("failed_count", json!(1)),
            ("partial_count", json!(1)),
            ("skipped_count", json!(2)),
            ("report_fallback", json!("backup.json")),
        ] {
            let mut mixed = report.clone();
            mixed[field] = value;
            let (message, warn) = export_status(&mixed);
            assert!(warn && message.contains("错误和跳过项"), "{field}");
        }
        for (status, error) in [
            ("source_changed", Error::SourceChanged),
            ("cancelled", Error::Cancelled),
        ] {
            report["status"] = json!(status);
            assert_eq!(export_status(&report), (explain(error), true));
        }
    }
}
