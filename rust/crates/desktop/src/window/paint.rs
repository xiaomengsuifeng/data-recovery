use super::*;

pub(super) const INK: u32 = 0x172f3b;
pub(super) const MUTED: u32 = 0x556b78;
pub(super) const TEAL: u32 = 0x00796c;
pub(super) const MINT: u32 = 0x69e0c5;
pub(super) const PALE: u32 = 0xe3f5ef;
pub(super) const PAPER: u32 = 0xf4f7f9;
pub(super) const NAV: u32 = 0x112932;
pub(super) const LINE: u32 = 0xdce5e9;
pub(super) const WHITE: u32 = 0xffffff;
const EDGE: u32 = 0xc8d6dc;

pub(super) const BODY: usize = 0;
pub(super) const SMALL: usize = 1;
pub(super) const STRONG: usize = 2;
pub(super) const HEADING: usize = 3;
pub(super) const TITLE: usize = 4;
pub(super) const KEY: usize = 5;
pub(super) const ICON: usize = 6;
pub(super) const SYMBOL: usize = 7;
pub(super) const FONT_STYLES: [(i32, i32); 8] = [
    (15, 400),
    (14, 400),
    (15, 600),
    (17, 600),
    (27, 700),
    (12, 400),
    (16, 400),
    (22, 400),
];
pub(super) const FONT_COUNT: usize = FONT_STYLES.len();

impl App {
    pub(super) fn bounds(&self, x: i32, y: i32, w: i32, h: i32) -> RECT {
        RECT {
            left: self.px(x),
            top: self.px(y),
            right: self.px(x + w),
            bottom: self.px(y + h),
        }
    }

    pub(super) unsafe fn panel(&self, dc: HDC, r: RECT, radius: i32, bg: u32, edge: u32) {
        let pen = SelectObject(dc, GetStockObject(DC_PEN));
        let brush = SelectObject(dc, GetStockObject(DC_BRUSH));
        let old_pen = SetDCPenColor(dc, rgb(edge));
        let old_brush = SetDCBrushColor(dc, rgb(bg));
        let d = self.px(radius * 2);
        RoundRect(dc, r.left, r.top, r.right, r.bottom, d, d);
        SetDCPenColor(dc, old_pen);
        SetDCBrushColor(dc, old_brush);
        SelectObject(dc, pen);
        SelectObject(dc, brush);
    }

    pub(super) unsafe fn print(
        &self,
        dc: HDC,
        r: RECT,
        s: &str,
        font: usize,
        color: u32,
        style: u32,
    ) {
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

    pub(super) unsafe fn draw_status(&self, item: &DRAWITEMSTRUCT) {
        let (dc, r) = (item.hDC, item.rcItem);
        let (bg, icon, color) = if self.error {
            (0xffebe6, "\u{e7ba}", 0xa03521)
        } else {
            (PAPER, "\u{e946}", MUTED)
        };
        fill(dc, r, PAPER);
        if self.error {
            self.panel(dc, r, 6, bg, 0xf5c9bf);
        }
        let mut t = r;
        t.left += self.px(if self.error { 10 } else { 0 });
        self.print(dc, t, icon, ICON, color, 0);
        t.left += self.px(25);
        self.print(dc, t, text(item.hwndItem).trim(), SMALL, color, 0);
    }

    pub(super) unsafe fn draw_button(&self, item: &DRAWITEMSTRUCT) {
        let id = item.CtlID as i32;
        let dc = item.hDC;
        let mut r = item.rcItem;
        let nav = matches!(id, HOME | ADV | RESULTS | HELP);
        let active = matches!(
            (self.mode, id),
            (Mode::Home, HOME) | (Mode::Advanced, ADV) | (Mode::List | Mode::Location, RESULTS)
        );
        let off = item.itemState & ODS_DISABLED != 0;
        let pressed = item.itemState & ODS_SELECTED != 0;
        let hot = item.itemState & ODS_HOTLIGHT != 0
            || send(item.hwndItem, BM_GETSTATE, 0, 0) & BST_HOT as isize != 0;
        let primary = matches!(id, START | EXPORT);
        let label = text(item.hwndItem);
        if nav {
            let (icon, key) = match id {
                HOME => ("\u{e721}", "F2"),
                ADV => ("\u{e713}", "F3"),
                RESULTS => ("\u{e8fd}", "F4"),
                _ => ("\u{e897}", "F1"),
            };
            let bg = if active || pressed {
                0x194943
            } else if hot && !off {
                0x203c45
            } else {
                NAV
            };
            let fg = if off {
                0x829ca6
            } else if active {
                WHITE
            } else {
                0xd2e0e5
            };
            let accent = if active { MINT } else { fg };
            fill(dc, r, NAV);
            self.panel(dc, r, 8, bg, bg);
            if active {
                let mark = rect(
                    self.px(1),
                    r.bottom / 2 - self.px(10),
                    self.px(3),
                    self.px(20),
                );
                self.panel(dc, mark, 2, MINT, MINT);
            }
            let compact = r.right < self.px(135);
            r.left += self.px(if compact { 11 } else { 17 });
            self.print(dc, r, icon, ICON, accent, 0);
            r.left += self.px(if compact { 25 } else { 30 });
            self.print(dc, r, &label, if active { STRONG } else { BODY }, fg, 0);
            if !compact {
                r.right -= self.px(16);
                self.print(
                    dc,
                    r,
                    key,
                    KEY,
                    if active { MINT } else { 0x97adb5 },
                    DT_RIGHT,
                );
            }
        } else {
            let on_paper = matches!(
                id,
                OPEN | START | STOP | EXPORT | CHANGE | CAPTURE | RESUME | BACK
            );
            let accent = matches!(id, APPLY | PREVIEW | MORE | BACK);
            let (bg, fg, border) = if off {
                (0xeaf0f3, 0x687d87, 0xe5ebef)
            } else if primary {
                let color = if pressed {
                    0x00584f
                } else if hot {
                    0x008979
                } else {
                    TEAL
                };
                (color, WHITE, color)
            } else if pressed {
                (0xcdebe4, 0x00594f, TEAL)
            } else if id == STOP {
                (0xfff2ef, 0xa03521, 0xf3c8be)
            } else if hot || accent {
                (PALE, 0x00675a, if hot { TEAL } else { 0xc5e8df })
            } else {
                (WHITE, INK, EDGE)
            };
            fill(dc, r, if on_paper { PAPER } else { WHITE });
            self.panel(dc, r, 7, bg, border);
            let icon = match id {
                START => "\u{e721}",
                EXPORT => "\u{e896}",
                OPEN => "\u{e81c}",
                APPLY => "\u{e71c}",
                BROWSE => "\u{e8a5}",
                FOLDER | REVEAL => "\u{f12b}",
                COPY_NAME | COPY_PATH => "\u{e8c8}",
                BACK => "\u{e72b}",
                _ => "",
            };
            let (title, key) = label.split_once("  ").unwrap_or((&label, ""));
            let big = primary || matches!(id, OPEN | BACK);
            let mut body = r;
            if !icon.is_empty() {
                body.left += self.px(if big { 16 } else { 12 });
                self.print(dc, body, icon, ICON, fg, 0);
                body.left += self.px(if big { 26 } else { 20 });
            }
            if !key.is_empty() {
                let mut k = r;
                k.right -= self.px(if big { 15 } else { 9 });
                self.print(
                    dc,
                    k,
                    key,
                    KEY,
                    if primary && !off { 0xccfff3 } else { fg },
                    DT_RIGHT,
                );
                body.right = k.right - self.px(if key.len() == 3 { 25 } else { 18 });
            } else if !icon.is_empty() {
                body.right -= self.px(8);
            }
            let font = if primary {
                STRONG
            } else if big {
                BODY
            } else {
                SMALL
            };
            self.print(dc, body, title, font, fg, DT_CENTER);
        }
        if item.itemState & ODS_FOCUS != 0 {
            r = item.rcItem;
            InflateRect(&mut r, -self.px(4), -self.px(4));
            DrawFocusRect(dc, &r);
        }
    }

    pub(super) unsafe fn draw_fields(&self, dc: HDC) {
        let focused = GetFocus();
        for &(id, mut r) in &self.fields {
            if focused == self.ctrl(id) {
                self.panel(dc, r, 7, TEAL, TEAL);
                InflateRect(&mut r, -self.px(2), -self.px(2));
                self.panel(dc, r, 5, WHITE, WHITE);
            } else {
                self.panel(dc, r, 7, WHITE, EDGE);
            }
        }
    }

    pub(super) unsafe fn draw_list(&self, draw: &mut NMLVCUSTOMDRAW) -> isize {
        let nm = &draw.nmcd;
        match nm.dwDrawStage {
            CDDS_PREPAINT if self.count == 0 && !self.interim => CDRF_NOTIFYPOSTPAINT as isize,
            CDDS_POSTPAINT if self.count == 0 && !self.interim => {
                let mut r = RECT::default();
                GetClientRect(nm.hdr.hwndFrom, &mut r);
                let mid = (r.bottom + self.px(28)) / 2;
                let (heading, hint) = if self.total == 0 {
                    ("未找到文件", "可在高级模式中调整分区或深度搜索选项")
                } else if self.selected == 0 {
                    ("没有匹配的文件", "按 F10 重置筛选，查看全部文件")
                } else {
                    ("没有匹配的文件", "按 F10 重置筛选，已勾选的文件会保留")
                };
                r.top = mid - self.px(39);
                r.bottom = mid - self.px(15);
                self.print(nm.hdc, r, "\u{e721}", SYMBOL, TEAL, DT_CENTER);
                r.top = mid - self.px(10);
                r.bottom = mid + self.px(15);
                self.print(nm.hdc, r, heading, STRONG, INK, DT_CENTER);
                r.top = mid + self.px(16);
                r.bottom = mid + self.px(42);
                self.print(nm.hdc, r, hint, SMALL, MUTED, DT_CENTER);
                0
            }
            CDDS_PREPAINT => CDRF_NOTIFYITEMDRAW as isize,
            CDDS_ITEMPREPAINT => CDRF_NOTIFYSUBITEMDRAW as isize,
            stage if stage == CDDS_ITEMPREPAINT | CDDS_SUBITEM => {
                // The list view reuses its DC for subsequent columns.
                let (font, color) = match draw.iSubItem {
                    0 => (HEADING, TEAL),
                    1 => (SMALL, INK),
                    _ => (SMALL, MUTED),
                };
                SelectObject(nm.hdc, self.fonts[font]);
                draw.clrText = rgb(color);
                CDRF_NEWFONT as isize
            }
            _ => 0,
        }
    }

    pub(super) unsafe fn draw_thumbnail(&self, dc: HDC, r: RECT) {
        let Some((iw, ih, data)) = &self.thumbnail else {
            return;
        };
        let width = r.right - r.left;
        let height = r.bottom - r.top;
        if width <= 0 || height <= 0 {
            return;
        }
        fill(dc, r, PAPER);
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
            r.left + (width - a) / 2,
            r.top + (height - b) / 2,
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
}
