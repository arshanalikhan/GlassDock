//! Quick Settings: a glass panel above the status icons, with tiles, live volume and brightness sliders, data used and the
//! battery.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::atomic::Ordering;
use std::sync::Arc;

use windows::Win32::UI::Input::KeyboardAndMouse::{ReleaseCapture, SetCapture};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::brightness::{Brightness, Level};
use crate::dock::*;
use crate::draw::draw_panel;
use crate::dropdown::{Dropdown, Part, Radios, Then, Which};
use crate::gfx::{font, Canvas, Face, Surface};
use crate::glass::Backdrop;
use crate::log;
use crate::sysinfo::{battery_glyph, shown_net, volume_glyph, Net};
use crate::theme::{dark_mode_on, set_dark_mode, Theme};
use crate::usage::format_bytes;
use crate::win::*;

#[derive(Clone, Copy, PartialEq, Debug)]
enum Tile {
    Wifi,
    Bluetooth,
    Airplane,
    Saver,
    Night,
    Dark,
    Mic,
    Awake,
    More,
}

/// Tile, icon, label, and the settings page it opens. Tiles without a page switch something here and the panel stays open, and
/// so do Wi-Fi and Bluetooth: they open a list (their page is for a PC that has neither).
const TILES: [(Tile, &str, &str, &str); 9] = [
    (Tile::Wifi, "\u{E701}", "Wi-Fi", "ms-settings:network-wifi"),
    (Tile::Bluetooth, "\u{E702}", "Bluetooth", "ms-settings:bluetooth"),
    (Tile::Airplane, "\u{E709}", "Airplane mode", "ms-settings:network-airplanemode"),
    (Tile::Saver, "\u{E863}", "Energy saver", "ms-settings:batterysaver"),
    (Tile::Night, "\u{E708}", "Night light", "ms-settings:nightlight"),
    (Tile::Dark, "\u{E7A1}", "Dark mode", ""),
    (Tile::Mic, "\u{E720}", "Microphone", ""),
    (Tile::Awake, "\u{EC32}", "Keep awake", ""),
    (Tile::More, "\u{E712}", "More", ""),
];
const ROWS: usize = TILES.len().div_ceil(3);

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Slider {
    Brightness,
    Volume,
}

/// Something you can point at in the panel.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Spot {
    Tile(Tile),
    Icon(Slider),
    Track(Slider),
    Gear,
    /// The list that has dropped down from a tile.
    List(Part),
}

pub struct QuickPanel {
    pub body: Wnd,
    pub hwnd: Wnd,
    glass: Option<Backdrop>,
    pub visible: Cell<bool>,
    /// The dock item the panel opened from.
    item: RefCell<Option<Rc<Item>>>,
    /// Where everything is: x, y, width, height.
    spots: RefCell<Vec<(Spot, [f32; 4])>>,
    hover: Cell<Option<Spot>>,
    press: Cell<Option<Spot>>,
    pub drag: Cell<Option<Slider>>,
    tracking: Cell<bool>,
    surface: RefCell<Option<Surface>>,
    brightness: RefCell<Option<Brightness>>,
    brightness_sent: Cell<f64>,
    radios: Arc<Radios>,
    list: Dropdown,
    sliding: Cell<bool>,
    dark: Cell<bool>,
    x: Cell<i32>,
    y: Cell<i32>,
    w: Cell<i32>,
    h: Cell<i32>,
}

impl QuickPanel {
    pub fn new(d: &Dock) -> QuickPanel {
        let (body, glass) = d.make_body("GlassDock quick settings", d.hwnd.get());
        let ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_LAYERED;
        let hwnd = d.window(CLS_PANEL, "GlassDock quick settings", ex, body);
        style_window(hwnd);
        d.own.borrow_mut().extend([body, hwnd]);
        let radios = Arc::new(Radios::new());
        QuickPanel {
            body,
            hwnd,
            glass,
            visible: Cell::new(false),
            item: RefCell::new(None),
            spots: RefCell::default(),
            hover: Cell::new(None),
            press: Cell::new(None),
            drag: Cell::new(None),
            tracking: Cell::new(false),
            surface: RefCell::new(None),
            brightness: RefCell::new(None),
            brightness_sent: Cell::new(0.0),
            list: Dropdown::new(hwnd, radios.clone()),
            sliding: Cell::new(false),
            radios,
            dark: Cell::new(false),
            x: Cell::new(0),
            y: Cell::new(0),
            w: Cell::new(0),
            h: Cell::new(0),
        }
    }

    pub fn live(&self) -> bool {
        self.glass.is_some()
    }

    /// For `--state`: the open list, its rows, the characters typed in it, and the switches.
    pub fn state(&self) -> String {
        let open = match self.list.open_for() {
            Some(Which::Wifi) => "wifi",
            Some(Which::Bluetooth) => "bt",
            None => "-",
        };
        let (rows, asks, typed) = self.list.state();
        let on = |r: i8| ["None", "False", "True"][(r + 1) as usize];
        format!(
            "{open} rows={rows} asks={asks:?} typed={} radios={{'wifi': {}, 'bt': {}}}",
            typed.map_or("None".into(), |n| n.to_string()),
            on(self.radios.wifi.load(Ordering::Relaxed)),
            on(self.radios.bluetooth.load(Ordering::Relaxed))
        )
    }

    // ---------------------------------------------------------------------------------------- show and hide

    pub fn show(&self, d: &Dock, item: &Rc<Item>) {
        let (s, m) = (d.s(), d.mon.get());
        *self.item.borrow_mut() = Some(item.clone());
        let (w, h) = ((352.0 * s) as i32, ((258 + ROWS * 76) as f32 * s) as i32);
        self.w.set(w);
        self.h.set(h);
        let cx = (d.win_x.get() + d.side_pad.get()) as f32 + item.centre();
        self.x.set((cx - w as f32 / 2.0).min((m.right - w) as f32 - 8.0 * s).max(m.left as f32 + 8.0 * s) as i32);
        self.y.set(((m.bottom - d.margin.get() - d.body_h.get() - h) as f32 - 12.0 * s) as i32);
        d.sys.poll_volume();
        d.sys.poll_battery();
        d.sys.poll_network();
        d.sys.poll_mic();
        self.dark.set(dark_mode_on());
        if d.sys.get().net == Net::Wifi {
            self.radios.wifi.store(1, Ordering::Relaxed);
        }
        self.read_radios();
        if self.brightness.borrow().is_none() {
            *self.brightness.borrow_mut() = Some(Brightness::open(self.hwnd));
        }
        self.layout(s);
        self.render();
        set_pos(self.body, TOPMOST, self.x.get(), self.y.get(), w, h, NOACTIVATE);
        if let Some(g) = &self.glass {
            g.set_shape(w, h, (h as f32 / 2.0).min(18.0 * s));
        }
        show(self.body, SW_SHOWNOACTIVATE);
        show(self.hwnd, SW_SHOWNOACTIVATE);
        self.visible.set(true);
        key_pressed(1); // forget the click that opened the panel (see watch)
        key_pressed(2);
        set_timer(d.hwnd.get(), T_PANEL, 30); // often enough to catch even a quick click outside
    }

    pub fn hide(&self) {
        if !self.visible.replace(false) {
            return;
        }
        if let Some(d) = dock() {
            kill_timer(d.hwnd.get(), T_PANEL);
        }
        self.take_keys(false);
        self.list.close_at_once();
        show(self.hwnd, SW_HIDE);
        show(self.body, SW_HIDE);
        if self.drag.take().is_some() {
            unsafe {
                let _ = ReleaseCapture();
            }
        }
        *self.brightness.borrow_mut() = None;
    }

    /// Keyboard focus, while a Wi-Fi password is being typed. The rest of the time the panel leaves it with your app.
    fn take_keys(&self, take: bool) {
        let Some(d) = dock() else { return };
        if take {
            d.note_click_from();
            set_noactivate(self.hwnd, false);
            if !set_foreground(self.hwnd) || foreground() != self.hwnd {
                send_empty_input();
                set_foreground(self.hwnd);
            }
        } else if ex_style(self.hwnd) & WS_EX_NOACTIVATE.0 == 0 {
            set_noactivate(self.hwnd, true);
            if foreground() == self.hwnd {
                d.give_back_focus(0);
            }
        }
    }

    /// Every 30 ms: slide the open list, and close the panel on a click anywhere outside it and the dock's status icons.
    pub fn watch(&self) {
        if self.list.step() {
            self.render();
        } else if self.sliding.replace(false) {
            if let Some(d) = dock() {
                set_timer(d.hwnd.get(), T_PANEL, 30);
            }
        }
        // both keys are asked every time, so a click quicker than the timer is still seen
        let (left, right) = (key_pressed(1), key_pressed(2));
        if !self.visible.get() || !(left || right) || self.drag.get().is_some() {
            return;
        }
        let Some(d) = dock() else { return };
        let (x, y) = cursor_pos();
        let within = |l: i32, t: i32, w: i32, h: i32| l <= x && x < l + w && t <= y && y < t + h;
        let on_status = self.item.borrow().as_ref().is_some_and(|i| {
            within(d.win_x.get() + d.side_pad.get() + i.x, d.by.get(), i.w, d.body_h.get())
        });
        if !on_status && !within(self.x.get(), self.y.get(), self.w.get(), self.h.get()) {
            self.hide();
        }
    }

    pub fn theme_changed(&self) {
        self.dark.set(dark_mode_on());
        if self.visible.get() {
            self.render();
        }
    }

    // ---------------------------------------------------------------------------------------- layout

    fn layout(&self, s: f32) {
        let w = self.w.get() as f32;
        let (pad, gap, th) = (16.0 * s, 10.0 * s, 66.0 * s);
        let tw = (w - 2.0 * pad - 2.0 * gap) / 3.0;
        let mut spots = Vec::with_capacity(TILES.len() + 5);
        for (i, t) in TILES.iter().enumerate() {
            let (col, row) = ((i % 3) as f32, (i / 3) as f32);
            spots.push((Spot::Tile(t.0), [pad + col * (tw + gap), pad + row * (th + gap), tw, th]));
        }
        let sliders = self.sliders_y(s);
        for (which, y) in [(Slider::Brightness, sliders), (Slider::Volume, sliders + 46.0 * s)] {
            spots.push((Spot::Icon(which), [pad, y, 32.0 * s, 36.0 * s]));
            spots.push((Spot::Track(which), [pad + 42.0 * s, y, w - 2.0 * pad - 92.0 * s, 36.0 * s]));
        }
        spots.push((Spot::Gear, [w - pad - 36.0 * s, self.footer_y(s) + 8.0 * s, 36.0 * s, 32.0 * s]));
        *self.spots.borrow_mut() = spots;
    }

    fn sliders_y(&self, s: f32) -> f32 {
        (16 + ROWS * 66 + (ROWS - 1) * 10 + 18) as f32 * s
    }

    /// The data table: headings, all networks, the network you're on.
    fn data_y(&self, s: f32) -> f32 {
        self.sliders_y(s) + 94.0 * s
    }

    fn footer_y(&self, s: f32) -> f32 {
        self.data_y(s) + 80.0 * s
    }

    fn at(&self, spot: Spot) -> [f32; 4] {
        self.spots.borrow().iter().find(|s| s.0 == spot).map(|s| s.1).unwrap_or_default()
    }

    fn hit(&self, x: i32, y: i32) -> Option<Spot> {
        let s = dock()?.s();
        let (x, y) = (x as f32, y as f32);
        if let Some(part) = self.list.hit(x, y) {
            return Some(Spot::List(part));
        }
        let spots = self.spots.borrow();
        let hit = |(spot, r): &&(Spot, [f32; 4])| {
            let more = if matches!(spot, Spot::Track(_)) { 10.0 * s } else { 0.0 }; // a slider is easier to grab at its ends
            r[0] - more <= x && x < r[0] + r[2] + more && r[1] <= y && y < r[1] + r[3]
        };
        spots.iter().find(hit).map(|s| s.0)
    }

    fn level(&self) -> Level {
        self.brightness.borrow().as_ref().map_or(Level::Unknown, |b| b.level())
    }

    // ---------------------------------------------------------------------------------------- drawing

    pub fn render(&self) {
        let Some(d) = dock() else { return };
        let (w, h) = (self.w.get(), self.h.get());
        if w == 0 {
            return;
        }
        let (s, t) = (d.s(), d.theme());
        let Ok(mut slot) = self.surface.try_borrow_mut() else { return };
        if slot.as_ref().is_none_or(|s| (s.w, s.h) != (w, h)) {
            *slot = Some(Surface::new(w, h));
        }
        let Some(surface) = slot.as_ref() else { return };
        let c = &surface.c;
        c.clear();
        draw_panel(c, &t, w as f32, h as f32, (h as f32 / 2.0).min(18.0 * s), s);
        self.draw_tiles(d, c, &t, s, |_| true);
        self.draw_sliders(d, c, &t, s);
        self.draw_data(d, c, &t, s);
        self.draw_footer(d, c, &t, s);
        let on_list = match self.hover.get() {
            Some(Spot::List(part)) => Some(part),
            _ => None,
        };
        if let Some(open) = self.list.open_for() {
            // the rest steps back, except the tile the list hangs from
            let dim = (if t.light { 80.0 } else { 105.0 } * self.list.openness()) as u32;
            c.fill_rrect(0.0, 0.0, w as f32, h as f32, (h as f32 / 2.0).min(18.0 * s), dim << 24 | if t.light { 0xFFFFFF } else { 0 });
            self.draw_tiles(d, c, &t, s, |tile| Self::drops_down(tile) == Some(open));
        }
        self.list.draw(c, &t, s, on_list);
        surface.present(self.hwnd, self.x.get(), self.y.get());
    }

    fn hover_color(t: &Theme) -> u32 {
        if t.light {
            0x22000000
        } else {
            0x30FFFFFF
        }
    }

    fn draw_tiles(&self, d: &Dock, c: &Canvas, t: &Theme, s: f32, which: impl Fn(Tile) -> bool) {
        let (st, mic) = (d.sys.get(), d.sys.mic.get());
        for (tile, glyph, label, _) in TILES.into_iter().filter(|t| which(t.0)) {
            let (mut glyph, mut label) = (glyph, label.to_string());
            let on = match tile {
                Tile::Wifi => self.radios.wifi.load(Ordering::Relaxed) == 1,
                Tile::Bluetooth => self.radios.bluetooth.load(Ordering::Relaxed) == 1,
                Tile::Saver => st.battery.is_some_and(|b| b.saver),
                Tile::Dark => self.dark.get(),
                Tile::Mic => mic == Some(true),
                Tile::Awake => d.keep_awake.get(),
                Tile::Airplane | Tile::Night | Tile::More => false,
            };
            match (tile, st.net, mic) {
                (Tile::Wifi, Net::Wifi, _) if !st.ssid.is_empty() => label = shown_net(&st.ssid),
                (Tile::Wifi, Net::Ethernet, _) if !on => label = "Ethernet".into(),
                (Tile::Wifi, net, _) if on && net != Net::Wifi => label = "Not connected".into(),
                (Tile::Bluetooth, ..) if on && !self.radios.device().is_empty() => label = self.radios.device(),
                (Tile::Mic, _, Some(false)) => {
                    label = "Mic muted".into();
                    glyph = "\u{F781}"; // a microphone crossed out
                }
                (Tile::Mic, _, None) => label = "No microphone".into(),
                _ => {}
            }
            let [x, y, w, h] = self.at(Spot::Tile(tile));
            let back = if on {
                t.accent
            } else if self.hover.get() == Some(Spot::Tile(tile)) {
                Self::hover_color(t)
            } else if t.light {
                0x14000000
            } else {
                0x1FFFFFFF
            };
            c.fill_rrect(x, y, w, h, 12.0 * s, back);
            let color = match (on, t.light) {
                (true, false) => 0xFF000000,
                (true, true) => 0xFFFFFFFF,
                _ => t.text,
            };
            c.text(glyph, font(Face::Icon, 17.0 * s), color, x, y + 9.0 * s, w, 24.0 * s);
            c.text_at(&label, font(Face::Ui, 11.5 * s), color, x + 6.0 * s, y + 37.0 * s, w - 12.0 * s, 20.0 * s, 1, 1, true);
            if let Some(which) = Self::drops_down(tile) {
                let arrow = if self.list.open_for() == Some(which) { "\u{E70E}" } else { "\u{E70D}" };
                c.text(arrow, font(Face::Icon, 9.0 * s), color, x + w - 24.0 * s, y + 6.0 * s, 18.0 * s, 16.0 * s);
            }
        }
    }

    fn draw_sliders(&self, d: &Dock, c: &Canvas, t: &Theme, s: f32) {
        let st = d.sys.get();
        let level = self.level();
        // value (None while it's being read), or what to say when there's nothing to control
        let bright = match level {
            Level::At(v) => Ok(Some(v as f32 / 100.0)),
            Level::Unknown => Ok(None),
            Level::Missing => Err("Not available"),
        };
        let volume = match st.volume {
            Some(_) if st.muted => Ok(Some(0.0)),
            Some(v) => Ok(Some(v)),
            None => Err("No audio device"),
        };
        let rows = [(Slider::Brightness, "\u{E706}".to_string(), bright), (Slider::Volume, volume_glyph(st.volume, st.muted), volume)];
        for (which, glyph, value) in rows {
            let [x, y, w, h] = self.at(Spot::Icon(which));
            if which == Slider::Volume && self.hover.get() == Some(Spot::Icon(which)) {
                c.fill_rrect(x, y, w, h, 8.0 * s, Self::hover_color(t));
            }
            c.text(&glyph, font(Face::Icon, 16.0 * s), if value.is_ok() { t.text } else { t.dim }, x, y, w, h);
            let [x, y, w, h] = self.at(Spot::Track(which));
            let cy = y + h / 2.0;
            c.fill_rrect(x, cy - 2.0 * s, w, 4.0 * s, 2.0 * s, if t.light { 0x30000000 } else { 0x40FFFFFF });
            let v = match value {
                Err(why) => {
                    c.text(why, font(Face::Ui, 11.0 * s), t.dim, x, y, w, h);
                    continue;
                }
                Ok(None) => continue,
                Ok(Some(v)) => v,
            };
            let kx = x + w * v;
            c.fill_rrect(x, cy - 2.0 * s, (kx - x).max(4.0 * s), 4.0 * s, 2.0 * s, t.accent);
            c.fill_ellipse(kx - 9.0 * s, cy - 9.0 * s, 18.0 * s, 18.0 * s, if t.light { 0xFFFAFAFA } else { 0xFFFFFFFF });
            c.fill_ellipse(kx - 5.0 * s, cy - 5.0 * s, 10.0 * s, 10.0 * s, t.accent);
            c.text_at(&rnd(v * 100.0).to_string(), font(Face::Ui, 12.5 * s), t.text, x + w + 8.0 * s, y, 44.0 * s, h, 2, 1, false);
        }
    }

    /// Data used: all networks today, this month and the last 30 days, then the network you're on.
    fn draw_data(&self, d: &Dock, c: &Canvas, t: &Theme, s: f32) {
        let (y, w) = (self.data_y(s), self.w.get() as f32);
        self.draw_rule(c, t, y - 4.0 * s);
        c.text("\u{E774}", font(Face::Icon, 16.0 * s), t.text, 16.0 * s, y + 21.0 * s, 28.0 * s, 26.0 * s); // a globe
        let rows = d.usage.summary();
        if rows.is_empty() {
            let f = font(Face::Ui, 12.5 * s);
            c.text_at("Data used: nothing counted yet", f, t.text2, 48.0 * s, y + 4.0 * s, w - 60.0 * s, 26.0 * s, 0, 1, false);
            return;
        }
        // a small table, so every number fits
        let (x0, right, label_w) = (48.0 * s, w - 16.0 * s, 88.0 * s);
        let col_w = (right - x0 - label_w) / 3.0;
        let col = |i: usize| x0 + label_w + i as f32 * col_w;
        for (i, head) in ["Today", "This month", "Last 30 days"].into_iter().enumerate() {
            c.text_at(head, font(Face::Ui, 10.0 * s), t.dim, col(i) - 8.0 * s, y + 2.0 * s, col_w + 8.0 * s, 18.0 * s, 2, 1, false);
        }
        let all = rows.iter().fold([0; 3], |a, r| [a[0] + r.today, a[1] + r.month, a[2] + r.last30]);
        let mut lines = vec![("All networks".to_string(), all, font(Face::Ui, 12.5 * s), t.text)];
        let st = d.sys.get();
        let net = if st.ssid.is_empty() { d.sys.net_name.borrow().clone() } else { st.ssid };
        if let Some(r) = rows.iter().find(|r| r.net == net) {
            lines.push((shown_net(&net), [r.today, r.month, r.last30], font(Face::Ui, 11.5 * s), t.text2));
        }
        for (k, (label, sizes, f, color)) in lines.into_iter().enumerate() {
            let ry = y + (22.0 + k as f32 * 26.0) * s;
            c.text_at(&label, f, color, x0, ry, label_w - 6.0 * s, 24.0 * s, 0, 1, true);
            for (i, n) in sizes.into_iter().enumerate() {
                c.text_at(&format_bytes(n), f, color, col(i), ry, col_w, 24.0 * s, 2, 1, false);
            }
        }
    }

    fn draw_rule(&self, c: &Canvas, t: &Theme, y: f32) {
        c.line(0.0, y, self.w.get() as f32, y, if t.light { 0x1A000000 } else { 0x26FFFFFF }, 1.0);
    }

    fn draw_footer(&self, d: &Dock, c: &Canvas, t: &Theme, s: f32) {
        let y = self.footer_y(s);
        self.draw_rule(c, t, y);
        if let Some(b) = d.sys.get().battery {
            c.text(&battery_glyph(b), font(Face::Icon, 16.0 * s), t.text, 16.0 * s, y + 8.0 * s, 28.0 * s, 32.0 * s);
            let text = format!("{}%{}", b.percent, if b.charging { "  ·  Charging" } else { "" });
            c.text_at(&text, font(Face::Ui, 12.5 * s), t.text, 48.0 * s, y + 8.0 * s, 200.0 * s, 32.0 * s, 0, 1, false);
        }
        let [x, y, w, h] = self.at(Spot::Gear);
        if self.hover.get() == Some(Spot::Gear) {
            c.fill_rrect(x, y, w, h, 8.0 * s, Self::hover_color(t));
        }
        c.text("\u{E713}", font(Face::Icon, 15.0 * s), t.text, x, y, w, h);
    }

    // ---------------------------------------------------------------------------------------- input

    fn slide(&self, d: &Dock, which: Slider, x: i32) {
        let [left, _, w, _] = self.at(Spot::Track(which));
        let percent = rnd(((x as f32 - left) / w).clamp(0.0, 1.0) * 100.0);
        match which {
            Slider::Volume => {
                d.sys.set_volume(percent as f32 / 100.0);
                d.request_render();
            }
            Slider::Brightness => {
                if let (Some(b), Level::At(_)) = (&*self.brightness.borrow(), self.level()) {
                    if now() - self.brightness_sent.get() > 0.08 {
                        self.brightness_sent.set(now());
                        b.set(percent);
                    } else {
                        b.show(percent); // set when the finger lifts, if nothing follows
                    }
                }
            }
        }
        self.render();
    }

    fn drops_down(tile: Tile) -> Option<Which> {
        match tile {
            Tile::Wifi => Some(Which::Wifi),
            Tile::Bluetooth => Some(Which::Bluetooth),
            _ => None,
        }
    }

    /// A click on Wi-Fi or Bluetooth: open its list, or close it. If it was off, that switches it on too. False if this PC has
    /// no such thing.
    fn open_list(&self, which: Which) -> bool {
        let radio = if which == Which::Wifi { &self.radios.wifi } else { &self.radios.bluetooth };
        let on = radio.load(Ordering::Relaxed);
        if on < 0 {
            return false;
        }
        if self.list.open_for() == Some(which) {
            self.close_list();
            return true;
        }
        self.take_keys(false);
        self.list.open(which);
        if on == 0 {
            self.list.switch(true);
        }
        self.slide_list();
        true
    }

    fn close_list(&self) {
        if self.list.open_for().is_some() {
            self.take_keys(false);
            self.list.close();
            self.slide_list();
        }
    }

    fn slide_list(&self) {
        if let Some(d) = dock() {
            self.sliding.set(true);
            set_timer(d.hwnd.get(), T_PANEL, 15); // quicker while it slides
        }
        self.render();
    }

    /// Do what a click or a key in the list asks for.
    fn after(&self, then: Then) {
        match then {
            Then::Nothing => {}
            Then::TakeKeys => self.take_keys(true),
            Then::LeaveKeys => self.take_keys(false),
            Then::Open(what) => {
                self.hide();
                shell_open(what, None);
                return;
            }
        }
        self.render();
    }

    fn use_tile(&self, d: &Dock, tile: Tile, page: &str) {
        if Self::drops_down(tile).is_some_and(|which| self.open_list(which)) {
            return;
        }
        let word = |on: bool, yes: &'static str, no: &'static str| if on { yes } else { no };
        match tile {
            Tile::Mic => {
                if let Some(on) = d.sys.mic.get() {
                    d.sys.set_mic(!on);
                    log!("microphone {} (Quick Settings)", word(d.sys.mic.get() == Some(true), "on", "muted"));
                }
            }
            Tile::Dark => {
                self.dark.set(!self.dark.get());
                set_dark_mode(self.dark.get());
                log!("dark mode {} (Quick Settings)", word(self.dark.get(), "on", "off"));
            }
            Tile::Awake => d.set_keep_awake(!d.keep_awake.get()),
            _ => {
                let item = self.item.borrow().clone();
                self.hide();
                if !page.is_empty() {
                    shell_open(page, None);
                } else if let Some(it) = item {
                    d.open_flyout(&it, b'A', "ControlCenterWindow", None, false); // Windows' full panel
                }
                return;
            }
        }
        d.request_render();
        self.render();
    }

    /// Read whether Wi-Fi and Bluetooth are on off this thread, since that can take a moment; the tiles show the last known
    /// state meanwhile.
    fn read_radios(&self) {
        let (radios, h) = (self.radios.clone(), self.hwnd);
        std::thread::spawn(move || {
            if radios.read() {
                post(h, WM_APP_PANEL, 0, 0);
            }
        });
    }

    fn click(&self, d: &Dock, spot: Spot) {
        match spot {
            Spot::List(part) => {
                let then = self.list.click(part);
                self.after(then);
            }
            Spot::Icon(Slider::Volume) => {
                d.sys.set_mute(!d.sys.get().muted);
                d.request_render();
                self.render();
            }
            Spot::Gear => {
                self.hide();
                shell_open("ms-settings:", None);
            }
            Spot::Tile(tile) => {
                let page = TILES.iter().find(|t| t.0 == tile).map_or("", |t| t.3);
                self.use_tile(d, tile, page);
            }
            _ => {}
        }
    }

    pub fn on_msg(&self, d: &Dock, msg: u32, wp: usize, lp: isize) -> Option<isize> {
        let (x, y) = (lo(lp), hi(lp));
        match msg {
            WM_MOUSEACTIVATE => return Some(if self.list.typing() { MA_ACTIVATED } else { MA_NOT_ACTIVATED }),
            WM_CHAR if self.list.typing() => {
                let then = self.list.key(char::from_u32(wp as u32).unwrap_or('\0'));
                self.after(then);
            }
            WM_APP_PANEL => {
                if self.visible.get() {
                    self.render();
                }
            }
            WM_MOUSEMOVE => {
                if !self.tracking.replace(true) {
                    track_leave(self.hwnd);
                }
                if let Some(which) = self.drag.get() {
                    self.slide(d, which, x);
                    return Some(0);
                }
                let at = self.hit(x, y);
                if self.hover.replace(at) != at {
                    self.render();
                }
            }
            WM_MOUSELEAVE_ => {
                self.tracking.set(false);
                if self.hover.take().is_some() {
                    self.render();
                }
            }
            WM_LBUTTONDOWN => {
                let at = self.hit(x, y);
                // a click anywhere else closes the open list (a click on the tiles that have one does that itself)
                if !matches!(at, Some(Spot::List(_) | Spot::Tile(Tile::Wifi | Tile::Bluetooth))) {
                    self.close_list();
                }
                if let Some(Spot::Track(which)) = at {
                    self.drag.set(Some(which));
                    unsafe { SetCapture(hw(self.hwnd)) };
                    self.slide(d, which, x);
                } else {
                    self.press.set(at);
                }
            }
            WM_LBUTTONUP => {
                if let Some(which) = self.drag.take() {
                    unsafe {
                        let _ = ReleaseCapture();
                    }
                    if let (Slider::Brightness, Some(b), Level::At(v)) = (which, &*self.brightness.borrow(), self.level()) {
                        b.set(v);
                    }
                    return Some(0);
                }
                let (at, pressed) = (self.hit(x, y), self.press.take());
                if let Some(spot) = at.filter(|_| at == pressed) {
                    self.click(d, spot);
                }
            }
            WM_MOUSEWHEEL if matches!(self.hover.get(), Some(Spot::List(_))) => {
                self.list.wheel(hi(wp as isize) > 0);
                self.render();
            }
            WM_MOUSEWHEEL => {
                if let Some(v) = d.sys.get().volume {
                    let step = if hi(wp as isize) > 0 { 0.02 } else { -0.02 };
                    d.sys.set_volume(((v + step) * 100.0).round() / 100.0);
                    d.request_render();
                    self.render();
                }
            }
            _ => return None,
        }
        Some(0)
    }
}
