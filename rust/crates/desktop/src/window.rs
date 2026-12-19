//! Win32 owns all controls. HWNDs, fonts and paint buffers never leave this thread.
//! Reentrant messages from controls cannot borrow the application twice.
#![allow(unsafe_op_in_unsafe_fn)]
mod actions;
mod layout;
mod paint;
use crate::bridge::{Bridge, READY};
use paint::*;
use serde_json::Value;
use shihui_core::Error;
use shihui_protocol::desktop::{Action, Filter, Selection};
use std::{
    cell::RefCell,
    path::PathBuf,
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::*,
    Graphics::Gdi::*,
    System::{Com::*, LibraryLoader::GetModuleHandleW},
    UI::{
        Controls::{Dialogs::*, *},
        HiDpi::*,
        Input::KeyboardAndMouse::*,
        Shell::*,
        WindowsAndMessaging::*,
    },
};

const HOME: i32 = 101;
const ADV: i32 = 102;
const RESULTS: i32 = 103;
const HELP: i32 = 104;
const DEVICE: i32 = 110;
const SOURCE: i32 = 111;
const BROWSE: i32 = 112;
const WORK: i32 = 113;
const FOLDER: i32 = 114;
const START: i32 = 115;
const OPEN: i32 = 116;
const OFFSET: i32 = 117;
const PARTS: i32 = 118;
const PROBE: i32 = 119;
const SECTOR: i32 = 120;
const PNG: i32 = 121;
const JPEG: i32 = 122;
const OFFICE: i32 = 123;
const LOG: i32 = 124;
const ASSEMBLE: i32 = 125;
const CAPTURE: i32 = 126;
const RESUME: i32 = 127;
const LIMIT: i32 = 128;
const NAME: i32 = 129;
const TIMEOUT: i32 = 130;
const RETRIES: i32 = 131;
const FILE_MIB: i32 = 132;
const SEARCH: i32 = 201;
const DIRECTORY: i32 = 202;
const CATEGORY: i32 = 203;
const AGE: i32 = 204;
const SIZE: i32 = 205;
const GROUP: i32 = 206;
const SORT: i32 = 207;
const APPLY: i32 = 208;
const RESET: i32 = 209;
const TABLE: i32 = 210;
const MARK: i32 = 211;
const ALL: i32 = 212;
const CLEAR: i32 = 213;
const PREVIEW: i32 = 214;
const EXPORT: i32 = 215;
const MORE: i32 = 216;
const TARGET: i32 = 217;
const CHANGE: i32 = 218;
const STOP: i32 = 219;
const REVEAL: i32 = 220;
const PREFIX: i32 = 221;
const DETAILS: i32 = 222;
const STATUS: i32 = 223;
const COUNT: i32 = 224;
const SCOPE: i32 = 225;
const PANEL: i32 = 226;
const LOCATION: i32 = 227;
const FULL_NAME: i32 = 228;
const FULL_PATH: i32 = 229;
const COPY_NAME: i32 = 230;
const COPY_PATH: i32 = 231;
const BACK: i32 = 232;
const LABEL: i32 = 300;
const PAGE: u32 = WM_APP + 2;
const HIGHLIGHT: u32 = WM_APP + 3;
const ACT: u32 = WM_APP + 4;

fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(Some(0)).collect()
}
fn rgb(color: u32) -> u32 {
    color.swap_bytes() >> 8
}
fn rect(x: i32, y: i32, w: i32, h: i32) -> RECT {
    RECT {
        left: x,
        top: y,
        right: x + w,
        bottom: y + h,
    }
}
fn text(h: HWND) -> String {
    unsafe {
        let mut buf = vec![0; GetWindowTextLengthW(h).clamp(0, 65535) as usize + 1];
        let n = GetWindowTextW(h, buf.as_mut_ptr(), buf.len() as i32);
        String::from_utf16_lossy(&buf[..n as usize])
    }
}
fn send(h: HWND, msg: u32, w: usize, l: isize) -> isize {
    unsafe { SendMessageW(h, msg, w, l) }
}
fn child(h: HWND, id: i32) -> HWND {
    unsafe { GetDlgItem(h, id) }
}
fn put(h: HWND, t: &str) {
    unsafe {
        SetWindowTextW(h, wide(t).as_ptr());
    }
}
fn enable(h: HWND, on: bool) {
    unsafe {
        EnableWindow(h, on.into());
    }
}
fn focus(h: HWND) {
    unsafe {
        SetFocus(h);
    }
}
fn post(h: HWND, m: u32, p: usize) {
    unsafe {
        PostMessageW(h, m, p, 0);
    }
}
fn refresh(h: HWND) {
    unsafe {
        InvalidateRect(h, null(), 1);
    }
}
fn fill(dc: HDC, r: RECT, color: u32) {
    unsafe {
        let b = CreateSolidBrush(rgb(color));
        FillRect(dc, &r, b);
        DeleteObject(b);
    }
}
fn string(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}
fn num(v: &Value) -> u32 {
    v.as_u64().unwrap_or(0) as u32
}
fn bytes(n: u64) -> String {
    if n >= 1 << 30 {
        format!("{:.1} GB", n as f64 / (1u64 << 30) as f64)
    } else if n >= 1 << 20 {
        format!("{:.1} MB", n as f64 / (1 << 20) as f64)
    } else if n >= 1024 {
        format!("{:.1} KB", n as f64 / 1024.)
    } else {
        format!("{n} B")
    }
}
fn date(t: i64) -> String {
    if !(1..=253402300799).contains(&t) {
        return "未知".into();
    }
    // Gregorian civil date in UTC, March-based 400-year cycles.
    let d = t / 86400 + 719468;
    let era = d / 146097;
    let day = d % 146097;
    let y = (day - day / 1460 + day / 36524 - day / 146096) / 365;
    let doy = day - (365 * y + y / 4 - y / 100);
    let m = (5 * doy + 2) / 153;
    let dd = doy - (153 * m + 2) / 5 + 1;
    format!(
        "{:04}-{:02}-{dd:02}",
        era * 400 + y + i64::from(m >= 10),
        (m + 2) % 12 + 1
    )
}
fn rank(v: &Value) -> &'static str {
    match num(&v["rank"]) {
        0 => "有路径",
        1 => "残留名称",
        2 => "路径未知",
        _ => "无名空文件",
    }
}
fn label(v: &Value) -> String {
    if string(&v["name"]).is_empty() {
        format!("未命名文件 #{}", num(&v["row"]))
    } else {
        string(&v["name"]).to_owned()
    }
}
fn name_only(path: &str) -> bool {
    !path.is_empty() && !path.contains(['/', '\\'])
}
fn location_label(v: &Value) -> &str {
    let path = string(&v["path"]);
    if num(&v["rank"]) == 1 && name_only(path) {
        "原路径未知"
    } else {
        path
    }
}
#[derive(Clone, Copy, PartialEq)]
enum Mode {
    Home,
    Advanced,
    List,
    Location,
}
#[derive(Clone, Copy, PartialEq)]
enum Job {
    Devices,
    Probe,
    Scan,
    Open,
    Capture,
    Page,
    Filter,
    Mark,
    Preview,
    Location,
    Export,
}
struct App {
    h: HWND,
    bridge: Option<Bridge>,
    job: Option<Job>,
    mode: Mode,
    scale: i32,
    fixed: bool,
    fonts: [HFONT; FONT_COUNT],
    controls: Vec<i32>,
    visible: Vec<i32>,
    fields: Vec<(i32, RECT)>,
    parts: Vec<u64>,
    scope: String,
    session: PathBuf,
    full: bool,
    partial: bool,
    output: Option<PathBuf>,
    filter: Filter,
    pending_filter: Option<Filter>,
    count: u32,
    total: u32,
    selected: u32,
    focused: Option<u32>,
    wanted: Option<u32>,
    pending_key: Option<(i32, u32)>,
    pages: std::collections::VecDeque<(u32, Vec<Value>)>,
    thumbnail: Option<(i32, i32, Vec<u8>)>,
    error: bool,
    interim: bool,
    remembered: String,
    drives: Value,
}
thread_local! { static STATE:RefCell<Option<App>>=const{RefCell::new(None)}; }
impl App {
    fn ctrl(&self, id: i32) -> HWND {
        child(self.h, id)
    }
    fn set(&self, id: i32, s: &str) {
        put(self.ctrl(id), s)
    }
    fn get(&self, id: i32) -> String {
        text(self.ctrl(id)).trim().trim_matches('"').to_owned()
    }
    fn px(&self, x: i32) -> i32 {
        (x * self.scale + 50) / 100
    }
    fn area(&self) -> (i32, i32) {
        let mut r = RECT::default();
        unsafe {
            GetClientRect(self.h, &mut r);
        }
        (r.right * 100 / self.scale, r.bottom * 100 / self.scale)
    }
    fn index(&self, id: i32) -> u8 {
        send(self.ctrl(id), CB_GETCURSEL, 0, 0).max(0) as u8
    }
    fn checked(&self, id: i32) -> bool {
        send(self.ctrl(id), BM_GETCHECK, 0, 0) == 1
    }
    fn choose(&self, id: i32, index: usize) {
        send(self.ctrl(id), CB_SETCURSEL, index, 0);
    }
    fn row(&self, i: u32) -> Option<&Value> {
        self.pages
            .iter()
            .find(|(start, _)| *start == i / 100 * 100)
            .and_then(|(_, rows)| rows.get((i % 100) as usize))
    }
    fn cursor(&self) -> Option<u32> {
        let n = send(
            self.ctrl(TABLE),
            LVM_GETNEXTITEM,
            usize::MAX,
            LVNI_FOCUSED as isize,
        );
        (n >= 0 && n < self.count as isize).then_some(n as u32)
    }
    fn jump(&self, n: u32) {
        if n >= self.count {
            return;
        }
        let table = self.ctrl(TABLE);
        let flags = LVIS_FOCUSED | LVIS_SELECTED;
        let item = LVITEMW {
            stateMask: flags,
            state: flags,
            ..Default::default()
        };
        send(
            table,
            LVM_SETITEMSTATE,
            n as usize,
            &item as *const _ as isize,
        );
        send(table, LVM_ENSUREVISIBLE, n as usize, 0);
    }
    unsafe fn notify(&mut self, l: isize) -> isize {
        let hdr = &*(l as *const NMHDR);
        if hdr.idFrom != TABLE as usize {
            return 0;
        }
        match hdr.code {
            NM_CUSTOMDRAW => return self.draw_list(&mut *(l as *mut NMLVCUSTOMDRAW)),
            LVN_GETDISPINFOW => {
                let item = &mut (*(l as *mut NMLVDISPINFOW)).item;
                if item.mask & LVIF_TEXT == 0 || item.pszText.is_null() || item.cchTextMax < 1 {
                    return 0;
                }
                let i = item.iItem as u32;
                let value = if let Some(v) = self.row(i) {
                    match item.iSubItem {
                        0 => {
                            if v["marked"] == true {
                                "☑".to_string()
                            } else {
                                "☐".to_string()
                            }
                        }
                        1 => label(v),
                        2 => bytes(v["size"].as_u64().unwrap_or(0)),
                        3 => rank(v).to_owned(),
                        4 => date(v["mtime"].as_i64().unwrap_or(0)),
                        _ => location_label(v).to_string(),
                    }
                } else {
                    if i < self.count && !self.interim && self.wanted != Some(i / 100 * 100) {
                        self.wanted = Some(i / 100 * 100);
                        post(self.h, PAGE, 0);
                    }
                    "…".into()
                };
                let s = wide(&value);
                let len = (s.len() - 1).min(item.cchTextMax as usize - 1);
                std::ptr::copy_nonoverlapping(s.as_ptr(), item.pszText, len);
                *item.pszText.add(len) = 0;
            }
            LVN_ITEMCHANGED => post(self.h, HIGHLIGHT, 0),
            NM_CLICK | NM_DBLCLK => {
                let n = &*(l as *const NMITEMACTIVATE);
                if n.iItem >= 0 {
                    if n.iSubItem == 0 && hdr.code == NM_CLICK {
                        post(self.h, ACT, MARK as usize)
                    } else if n.iSubItem > 0 && hdr.code == NM_DBLCLK {
                        post(self.h, ACT, PREVIEW as usize)
                    }
                }
            }
            _ => (),
        }
        0
    }
    unsafe fn dispatch(&mut self, msg: u32, w: usize, l: isize) -> Option<isize> {
        match msg {
            WM_SIZE if w != SIZE_MINIMIZED as usize => self.layout(),
            WM_DPICHANGED if !self.fixed => {
                self.scale = ((w & 65535) as i32 * 100 / 96).clamp(75, 400);
                self.make_fonts();
                let r = &*(l as *const RECT);
                SetWindowPos(
                    self.h,
                    null_mut(),
                    r.left,
                    r.top,
                    r.right - r.left,
                    r.bottom - r.top,
                    SWP_NOZORDER | SWP_NOACTIVATE,
                );
                self.layout();
            }
            WM_GETMINMAXINFO => {
                let bounds = &mut *(l as *mut MINMAXINFO);
                bounds.ptMinTrackSize = POINT {
                    x: self.px(900),
                    y: self.px(500),
                };
                // Fixed-scale QA captures may exceed the local monitor. Leave
                // the standard interactive drag/maximize bounds untouched.
                if self.fixed {
                    bounds.ptMaxTrackSize.x = bounds.ptMaxTrackSize.x.max(self.px(1240));
                    bounds.ptMaxTrackSize.y = bounds.ptMaxTrackSize.y.max(self.px(830));
                }
            }
            WM_ERASEBKGND => return Some(1),
            WM_PAINT => self.paint(),
            WM_LBUTTONDOWN => {
                let pt = POINT {
                    x: l as i16 as i32,
                    y: (l >> 16) as i16 as i32,
                };
                // The padding around each borderless native edit belongs to the parent.
                for &(id, ref r) in &self.fields {
                    if PtInRect(r, pt) != 0 && IsWindowEnabled(self.ctrl(id)) != 0 {
                        focus(self.ctrl(id));
                        refresh(self.h);
                        break;
                    }
                }
            }
            WM_DRAWITEM => {
                let item = &*(l as *const DRAWITEMSTRUCT);
                if item.CtlID == STATUS as u32 {
                    self.draw_status(item);
                } else {
                    self.draw_button(item);
                }
                return Some(1);
            }
            WM_CTLCOLORSTATIC | WM_CTLCOLOREDIT => {
                let id = GetDlgCtrlID(l as HWND);
                let dc = w as HDC;
                let (fg, bg) = match id {
                    COUNT => (TEAL, WHITE),
                    SCOPE => (MUTED, PAPER),
                    _ if id == LABEL + DEVICE && self.mode == Mode::Home => (MUTED, WHITE),
                    _ => (INK, WHITE),
                };
                SetTextColor(dc, rgb(fg));
                SetBkColor(dc, rgb(bg));
                SetDCBrushColor(dc, rgb(bg));
                return Some(GetStockObject(DC_BRUSH) as isize);
            }
            WM_NOTIFY if l != 0 => return Some(self.notify(l)),
            WM_COMMAND => {
                let id = (w & 65535) as i32;
                match (w >> 16) as u32 {
                    BN_CLICKED => self.act(id),
                    CBN_SELCHANGE if id == PARTS => {
                        let i = self.index(PARTS) as usize;
                        self.set(
                            OFFSET,
                            &i.checked_sub(1)
                                .and_then(|i| self.parts.get(i))
                                .map(u64::to_string)
                                .unwrap_or_default(),
                        );
                    }
                    CBN_SELCHANGE if id == DEVICE && self.index(DEVICE) > 0 => self.status(
                        "实体盘读取尚未开放。请使用只读镜像，并将结果保存在另一块物理磁盘。",
                        true,
                    ),
                    EN_CHANGE if id == SOURCE || id == WORK => {
                        if id == SOURCE {
                            self.clear_parts()
                        }
                        self.relation();
                    }
                    EN_SETFOCUS | EN_KILLFOCUS => refresh(self.h),
                    _ => (),
                }
            }
            ACT => self.act(w as i32),
            HIGHLIGHT => self.highlight(),
            PAGE => self.page(),
            READY | WM_TIMER => self.drain(),
            WM_DESTROY => {
                PostQuitMessage(0);
            }
            _ => return None,
        }
        Some(0)
    }
}
unsafe extern "system" fn procedure(h: HWND, msg: u32, w: usize, l: isize) -> isize {
    let result = STATE.with(|s| s.try_borrow_mut().ok()?.as_mut()?.dispatch(msg, w, l));
    result.unwrap_or_else(|| DefWindowProcW(h, msg, w, l))
}
unsafe fn shortcut(msg: &MSG) -> bool {
    if msg.message != WM_KEYDOWN {
        return false;
    }
    let id = GetDlgCtrlID(msg.hwnd);
    let key = msg.wParam as u16;
    let ctrl = GetKeyState(VK_CONTROL as i32) < 0;
    let action = match key {
        VK_F1 => HELP,
        VK_F2 => HOME,
        VK_F3 => ADV,
        VK_F4 => RESULTS,
        VK_F5 => START,
        VK_F6 => OPEN,
        VK_F7 => MARK,
        VK_F8 => PREVIEW,
        VK_F9 => EXPORT,
        VK_F10 => RESET,
        VK_F11 => LOCATION,
        VK_ESCAPE => STOP,
        VK_SPACE if id == TABLE => MARK,
        VK_RETURN if id == TABLE => PREVIEW,
        VK_RETURN if matches!(id, SEARCH | DIRECTORY) => APPLY,
        VK_RETURN if matches!(id, SOURCE | WORK | OFFSET | NAME | LIMIT) => START,
        65 if ctrl && id == TABLE => ALL,
        70 if ctrl => SEARCH,
        _ => return false,
    };
    let h = GetAncestor(msg.hwnd, GA_ROOT);
    SendMessageW(h, ACT, action as usize, 0);
    true
}
pub fn run() {
    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let com = CoInitializeEx(null(), COINIT_APARTMENTTHREADED as u32) >= 0;
        InitCommonControlsEx(&INITCOMMONCONTROLSEX {
            dwSize: size_of::<INITCOMMONCONTROLSEX>() as u32,
            dwICC: ICC_LISTVIEW_CLASSES | ICC_STANDARD_CLASSES,
        });
        let name = wide("ShihuiDesktop");
        let instance = GetModuleHandleW(null());
        let class = WNDCLASSW {
            lpfnWndProc: Some(procedure),
            hInstance: instance,
            lpszClassName: name.as_ptr(),
            hCursor: LoadCursorW(null_mut(), IDC_ARROW),
            ..Default::default()
        };
        if RegisterClassW(&class) == 0 {
            return;
        }
        let args = std::env::args().collect::<Vec<_>>();
        let scale = args
            .windows(2)
            .find(|x| x[0] == "--scale")
            .and_then(|x| x[1].parse::<i32>().ok())
            .filter(|n| matches!(n, 100 | 125 | 150 | 200));
        let dpi = scale
            .unwrap_or((GetDpiForSystem() * 100 / 96) as i32)
            .clamp(75, 400);
        let mut area = RECT::default();
        SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut area as *mut _ as _, 0);
        let width = (1240 * dpi / 100).min(area.right - area.left);
        let height = (830 * dpi / 100).min(area.bottom - area.top);
        let h = CreateWindowExW(
            WS_EX_CONTROLPARENT,
            name.as_ptr(),
            wide("拾回  ·  文件恢复   |   测试版").as_ptr(),
            WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN,
            (area.right + area.left - width) / 2,
            (area.bottom + area.top - height) / 2,
            width,
            height,
            null_mut(),
            null_mut(),
            instance,
            null(),
        );
        if h.is_null() {
            return;
        }
        let mut app = App::new(h, dpi, scale.is_some());
        app.create();
        app.layout();
        app.connect();
        STATE.with(|s| *s.borrow_mut() = Some(app));
        SetTimer(h, 1, 300, None);
        ShowWindow(
            h,
            if scale.is_some() {
                SW_SHOWNOACTIVATE
            } else {
                SW_SHOW
            },
        );
        focus(child(h, SOURCE));
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
            if shortcut(&msg) || IsDialogMessageW(h, &msg) != 0 {
                continue;
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        STATE.with(|s| {
            if let Some(app) = s.borrow_mut().take() {
                for f in app.fonts {
                    DeleteObject(f);
                }
            }
        });
        if com {
            CoUninitialize()
        }
    }
}
