//! Window previews: live thumbnails above an app's icon.

use std::cell::{Cell, RefCell};
use std::rc::Rc;

use windows::Win32::Foundation::{BOOL, RECT};
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::apps::Group;
use crate::dock::*;
use crate::draw::draw_panel;
use crate::gfx::{font, Face, Surface};
use crate::glass::Backdrop;
use crate::win::*;

/// One window in the preview. Positions are in the preview's own pixels: x, y, width, height.
#[derive(Clone, Copy)]
struct Card {
    window: Wnd,
    at: [f32; 4],
    picture: [f32; 4],
    close: [f32; 4],
    /// No live picture: it's minimized, or Windows won't give one.
    blank: bool,
}

pub struct Preview {
    pub body: Wnd,
    pub hwnd: Wnd,
    glass: Option<Backdrop>,
    pub visible: Cell<bool>,
    /// Over a window card a click takes focus for a moment, as on the dock's icons.
    click_focus: Cell<bool>,
    group: RefCell<Option<Rc<Group>>>,
    cards: RefCell<Vec<Card>>,
    thumbs: RefCell<Vec<isize>>,
    /// The card under the mouse, and whether that's on its close button.
    hover: Cell<Option<(usize, bool)>>,
    tracking: Cell<bool>,
    surface: RefCell<Option<Surface>>,
    x: Cell<i32>,
    y: Cell<i32>,
    w: Cell<i32>,
    h: Cell<i32>,
}

fn inside(r: [f32; 4], x: f32, y: f32) -> bool {
    r[0] <= x && x < r[0] + r[2] && r[1] <= y && y < r[1] + r[3]
}

impl Preview {
    pub fn new(d: &Dock) -> Preview {
        let (body, glass) = d.make_body("GlassDock preview", d.hwnd.get());
        let ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_LAYERED;
        let hwnd = d.window(CLS_PREVIEW, "GlassDock preview", ex, body);
        style_window(hwnd);
        d.own.borrow_mut().extend([body, hwnd]);
        Preview {
            body,
            hwnd,
            glass,
            visible: Cell::new(false),
            click_focus: Cell::new(false),
            group: RefCell::new(None),
            cards: RefCell::default(),
            thumbs: RefCell::default(),
            hover: Cell::new(None),
            tracking: Cell::new(false),
            surface: RefCell::new(None),
            x: Cell::new(0),
            y: Cell::new(0),
            w: Cell::new(0),
            h: Cell::new(0),
        }
    }

    pub fn live(&self) -> bool {
        self.glass.is_some()
    }

    /// Showing this app right now.
    pub fn shows(&self, g: &Rc<Group>) -> bool {
        self.visible.get() && self.group.borrow().as_ref().is_some_and(|o| Rc::ptr_eq(o, g))
    }

    fn radius(&self, s: f32) -> f32 {
        if self.live() {
            (self.h.get() as f32 / 2.0).min(14.0 * s)
        } else {
            WINDOWS_CORNER * s
        }
    }

    fn set_click_focus(&self, take: bool) {
        if self.click_focus.replace(take) != take {
            set_noactivate(self.hwnd, !take);
        }
    }

    pub fn contains_cursor(&self) -> bool {
        let (x, y) = cursor_pos();
        self.visible.get()
            && self.x.get() <= x
            && x < self.x.get() + self.w.get()
            && self.y.get() <= y
            && y < self.y.get() + self.h.get()
    }

    fn clear_thumbs(&self) {
        for t in self.thumbs.take() {
            unsafe {
                let _ = DwmUnregisterThumbnail(t);
            }
        }
    }

    /// A live picture of a window, fitted into `at`. False when Windows won't give one.
    fn add_thumb(&self, h: Wnd, at: [f32; 4]) -> bool {
        unsafe {
            let Ok(t) = DwmRegisterThumbnail(hw(self.hwnd), hw(h)) else { return false };
            self.thumbs.borrow_mut().push(t);
            let size = DwmQueryThumbnailSourceSize(t).unwrap_or_default();
            let (sw, sh) = (size.cx.max(1) as f32, size.cy.max(1) as f32);
            let k = (at[2] / sw).min(at[3] / sh);
            let (w, h) = (sw * k, sh * k);
            let (x, y) = (at[0] + (at[2] - w) / 2.0, at[1] + (at[3] - h) / 2.0);
            let p = DWM_THUMBNAIL_PROPERTIES {
                dwFlags: DWM_TNP_RECTDESTINATION | DWM_TNP_VISIBLE | DWM_TNP_OPACITY | DWM_TNP_SOURCECLIENTAREAONLY,
                rcDestination: RECT { left: x as i32, top: y as i32, right: (x + w) as i32, bottom: (y + h) as i32 },
                opacity: 255,
                fVisible: BOOL(1),
                fSourceClientAreaOnly: BOOL(0),
                ..Default::default()
            };
            let _ = DwmUpdateThumbnailProperties(t, &p);
        }
        true
    }

    /// Show an app's windows, centred on `cx`, with the bottom at `bottom` (screen pixels).
    pub fn show(&self, d: &Dock, g: &Rc<Group>, cx: f32, bottom: f32) {
        let s = d.s();
        let wins: Vec<Wnd> = g.wins().into_iter().filter(|&h| is_window(h)).take(8).collect();
        if wins.is_empty() {
            return self.hide();
        }
        self.clear_thumbs();
        *self.group.borrow_mut() = Some(g.clone());
        let n = wins.len() as f32;
        let (pad, gap, title_h) = (8.0 * s, 6.0 * s, 30.0 * s);
        let (mut card_w, mut pic_h) = (226.0 * s, 128.0 * s);
        let m = d.mon.get();
        let room = (m.right - m.left) as f32 - 40.0 * s;
        let mut total = n * card_w + (n - 1.0) * gap + 2.0 * pad;
        if total > room {
            let f = room / total;
            card_w *= f;
            pic_h *= f;
            total = room;
        }
        let card_h = title_h + pic_h + 6.0 * s;
        let (w, h) = (total.ceil() as i32, (card_h + 2.0 * pad).ceil() as i32);
        self.w.set(w);
        self.h.set(h);
        self.x.set((cx - w as f32 / 2.0).min((m.right - w) as f32 - 8.0 * s).max(m.left as f32 + 8.0 * s) as i32);
        self.y.set((bottom - h as f32) as i32);
        let mut cards = Vec::with_capacity(wins.len());
        for (i, &window) in wins.iter().enumerate() {
            let (x, y) = (pad + i as f32 * (card_w + gap), pad);
            let picture = [x + 6.0 * s, y + title_h, card_w - 12.0 * s, pic_h];
            let blank = is_iconic(window) || !self.add_thumb(window, picture);
            let close = [x + card_w - 30.0 * s, y + 3.0 * s, 26.0 * s, 24.0 * s];
            cards.push(Card { window, at: [x, y, card_w, card_h], picture, close, blank });
        }
        *self.cards.borrow_mut() = cards;
        self.hover.set(None);
        self.render(d);
        set_pos(self.body, TOPMOST, self.x.get(), self.y.get(), w, h, NOACTIVATE);
        if let Some(b) = &self.glass {
            b.set_shape(w, h, self.radius(s));
        }
        if !self.visible.replace(true) {
            show(self.body, SW_SHOWNOACTIVATE);
            show(self.hwnd, SW_SHOWNOACTIVATE);
        }
    }

    pub fn hide(&self) {
        self.clear_thumbs();
        if self.visible.replace(false) {
            let fg = foreground();
            if fg == self.hwnd || (fg == 0 && self.click_focus.get()) {
                if let Some(d) = dock() {
                    d.give_back_focus(0); // a press on a card that ended elsewhere: don't leave focus here
                }
            }
            show(self.hwnd, SW_HIDE);
            show(self.body, SW_HIDE);
            self.set_click_focus(false);
        }
        *self.group.borrow_mut() = None;
        self.cards.borrow_mut().clear();
    }

    fn render(&self, d: &Dock) {
        let (s, t) = (d.s(), d.theme());
        let g = self.group.borrow().clone();
        let icon = g.as_ref().map(|g| d.group_icon(g));
        let name = g.map(|g| g.name()).unwrap_or_default();
        let cards: Vec<(Card, String)> = self
            .cards
            .borrow()
            .iter()
            .map(|c| (*c, Some(window_text(c.window)).filter(|t| !t.is_empty()).unwrap_or_else(|| name.clone())))
            .collect();
        let (w, h) = (self.w.get(), self.h.get());
        let Ok(mut slot) = self.surface.try_borrow_mut() else { return };
        if slot.as_ref().is_none_or(|s| (s.w, s.h) != (w, h)) {
            *slot = Some(Surface::new(w, h));
        }
        let Some(surface) = slot.as_ref() else { return };
        let c = &surface.c;
        c.clear();
        draw_panel(c, &t, w as f32, h as f32, self.radius(s), s);
        for (i, (card, title)) in cards.iter().enumerate() {
            let hover = self.hover.get().filter(|h| h.0 == i);
            let [x, y, w, h] = card.at;
            if hover.is_some() {
                c.fill_rrect(x, y, w, h, 8.0 * s, t.card_hover);
            }
            if let Some(icon) = &icon {
                c.image(icon, x + 8.0 * s, y + 7.0 * s, 16.0 * s, 16.0 * s);
            }
            let left = x + 30.0 * s;
            let right = if hover.is_some() { card.close[0] - 4.0 * s } else { x + w - 8.0 * s };
            c.text_at(title, font(Face::Ui, 12.0 * s), t.text, left, y + 3.0 * s, right - left, 24.0 * s, 0, 1, true);
            if let Some((_, on_close)) = hover {
                let [x, y, w, h] = card.close;
                if on_close {
                    c.fill_rrect(x, y, w, h, 6.0 * s, 0xFFC42B1C);
                }
                c.text("\u{E8BB}", font(Face::Icon, 10.0 * s), if on_close { 0xFFFFFFFF } else { t.text }, x, y, w, h);
            }
            if card.blank {
                let [x, y, w, h] = card.picture;
                c.fill_rrect(x, y, w, h, 6.0 * s, t.card_hover);
                let size = w.min(h) * 0.42;
                if let Some(icon) = &icon {
                    c.image(icon, x + (w - size) / 2.0, y + (h - size) / 2.0 - 8.0 * s, size, size);
                }
                c.text("Minimized", font(Face::Ui, 11.0 * s), t.text2, x, y + h - 26.0 * s, w, 20.0 * s);
            }
        }
        surface.present(self.hwnd, self.x.get(), self.y.get());
    }

    fn hit(&self, x: i32, y: i32) -> Option<(usize, bool)> {
        let (x, y) = (x as f32, y as f32);
        self.cards.borrow().iter().enumerate().find(|(_, c)| inside(c.at, x, y)).map(|(i, c)| (i, inside(c.close, x, y)))
    }

    pub fn on_msg(&self, d: &Dock, msg: u32, _wp: usize, lp: isize) -> Option<isize> {
        match msg {
            WM_MOUSEACTIVATE | WM_POINTERACTIVATE_ => {
                // a click on a card switches to that window, which needs focus first (see Dock::set_click_focus)
                if !self.click_focus.get() {
                    return Some(MA_NOT_ACTIVATED);
                }
                d.note_click_from();
                return Some(MA_ACTIVATED);
            }
            WM_MOUSEMOVE => {
                if !self.tracking.replace(true) {
                    track_leave(self.hwnd);
                }
                kill_timer(d.hwnd.get(), T_PREV_HIDE);
                let at = self.hit(lo(lp), hi(lp));
                if self.hover.replace(at) != at {
                    self.set_click_focus(matches!(at, Some((_, false)))); // the close button and middle-click only close
                    self.render(d);
                }
            }
            WM_MOUSELEAVE_ => {
                self.tracking.set(false);
                self.set_click_focus(false);
                self.hover.set(None);
                if self.visible.get() {
                    self.render(d);
                }
                set_timer(d.hwnd.get(), T_PREV_HIDE, 300);
            }
            WM_LBUTTONUP | WM_MBUTTONUP => {
                if let Some((i, close)) = self.hit(lo(lp), hi(lp)) {
                    let Some(h) = self.cards.borrow().get(i).map(|c| c.window) else { return Some(0) };
                    if close || msg == WM_MBUTTONUP {
                        close_window(h);
                        let g = self.group.borrow().clone();
                        self.hide();
                        set_timer(d.hwnd.get(), T_REFRESH, 250);
                        if g.is_some() {
                            *d.prev_candidate.borrow_mut() = g;
                        }
                    } else {
                        d.activate(h); // first, while this preview still has the click's focus
                        self.hide();
                    }
                    d.request_render();
                } else if foreground() == self.hwnd {
                    d.give_back_focus(0);
                }
            }
            _ => return None,
        }
        Some(0)
    }
}
