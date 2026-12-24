//! The lists that drop down from the Wi-Fi and Bluetooth tiles in Quick Settings: networks to join, paired devices to connect,
//! and a switch at the top. While a list is open, a thread keeps it fresh and does what's clicked, so the dock never waits.

use std::cell::{Cell, RefCell};
use std::sync::atomic::{AtomicI8, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use windows::Devices::Radios::RadioKind;
use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};

use crate::bluetooth::{self, Device};
use crate::dock::WM_APP_PANEL;
use crate::gfx::{font, font_weight, measure, Canvas, Face};
use crate::log;
use crate::network::{Joining, Lock, Nearby, Wlan};
use crate::sysinfo::{demo, shown_net, wifi_glyph};
use crate::theme::Theme;
use crate::win::*;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Which {
    Wifi,
    Bluetooth,
}

/// Something to point at in the list.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Part {
    Switch,
    Row(usize),
    /// The Disconnect button on a connected row. (A click elsewhere on that row does nothing: no accidents.)
    Off(usize),
    Eye,
    Join,
    /// Bluetooth: pair a new device.
    Add,
    /// The settings page in Windows.
    More,
    /// The rest of the list's card: a click there does nothing.
    Card,
}

/// What the panel has to do after a click or a key.
#[derive(Clone, PartialEq, Debug)]
pub enum Then {
    Nothing,
    /// Take keyboard focus, for the password.
    TakeKeys,
    /// Give it back.
    LeaveKeys,
    /// Close the panel and open this.
    Open(&'static str),
}

/// Wi-Fi and Bluetooth for the tiles: 1 on, 0 off, -1 this PC has none.
pub struct Radios {
    pub wifi: AtomicI8,
    pub bluetooth: AtomicI8,
    /// The connected Bluetooth device's name, or "".
    pub device: Mutex<String>,
}

impl Radios {
    pub fn new() -> Radios {
        Radios { wifi: AtomicI8::new(-1), bluetooth: AtomicI8::new(-1), device: Mutex::default() }
    }

    pub fn device(&self) -> String {
        locked(&self.device).clone()
    }

    fn set_device(&self, devices: &[Device]) {
        *locked(&self.device) = devices.iter().find(|d| d.connected).map(shown_name).unwrap_or_default();
    }

    /// Read them all (off the dock's thread: it can take a moment). True if something changed.
    pub fn read(&self) -> bool {
        let before = (self.wifi.load(Ordering::Relaxed), self.bluetooth.load(Ordering::Relaxed), self.device());
        self.wifi.store(as_radio(Wlan::open().switched_on()), Ordering::Relaxed);
        let on = bluetooth::switched_on();
        self.bluetooth.store(as_radio(on), Ordering::Relaxed);
        self.set_device(&if on == Some(true) { bluetooth::devices() } else { Vec::new() });
        before != (self.wifi.load(Ordering::Relaxed), self.bluetooth.load(Ordering::Relaxed), self.device())
    }
}

fn shown_name(d: &Device) -> String {
    if demo() {
        d.kind().into()
    } else {
        d.name.clone()
    }
}

fn as_radio(on: Option<bool>) -> i8 {
    on.map_or(-1, i8::from)
}

/// What the thread has found out, and what it's doing.
#[derive(Default)]
struct List {
    on: Option<bool>,
    /// It has been read at least once.
    read: bool,
    /// Windows doesn't show networks to apps while Location is off.
    not_allowed: bool,
    nets: Vec<Nearby>,
    devices: Vec<Device>,
    /// The row something is happening to, or didn't work for, and the words for it.
    busy: Option<(String, &'static str)>,
    failed: Option<(String, &'static str)>,
}

enum Ask {
    Switch(bool),
    Join(Nearby, Option<String>),
    Leave,
    Connect(Device, bool),
}

/// One line of the list, ready to draw.
#[derive(Clone)]
struct Row {
    id: String,
    glyph: String,
    name: String,
    /// At the right: "Connected", "Connecting…"
    note: String,
    lit: bool,
    /// At the right while the mouse is on it: what a click does, or "" if nothing.
    action: &'static str,
    locked: bool,
    /// A click opens the password box.
    asks: bool,
}

/// The password being typed.
struct Entry {
    net: Nearby,
    text: String,
    visible: bool,
}

// sizes in effective pixels
const X: f32 = 12.0;
const Y: f32 = 88.0;
const W: f32 = 328.0;
const HEAD: f32 = 44.0;
const ROW: f32 = 38.0;
const FIELD: f32 = 44.0;
const FOOT: f32 = 38.0;
/// Six rows; more scroll.
const MOST: f32 = 6.0 * ROW;

pub struct Dropdown {
    h: Wnd,
    radios: Arc<Radios>,
    which: Cell<Option<Which>>,
    leaving: Cell<bool>,
    ask: RefCell<Option<Sender<Ask>>>,
    list: RefCell<Arc<Mutex<List>>>,
    rows: RefCell<Vec<Row>>,
    entry: RefCell<Option<Entry>>,
    scroll: Cell<f32>,
    /// The password box has just opened.
    follow: Cell<bool>,
    /// How much of the card is showing, and how tall it wants to be: it glides from one to the other.
    height: Cell<f32>,
    wanted: Cell<f32>,
    spots: RefCell<Vec<(Part, [f32; 4])>>,
    /// The caret in the password box: visible right now, and when a key was last pressed (it doesn't blink away then).
    caret: Cell<bool>,
    typed: Cell<f64>,
}

fn locked<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl Dropdown {
    /// `h`: the panel's window, which gets WM_APP_PANEL when there's something new to draw.
    pub fn new(h: Wnd, radios: Arc<Radios>) -> Dropdown {
        Dropdown {
            h,
            radios,
            which: Cell::new(None),
            leaving: Cell::new(false),
            ask: RefCell::new(None),
            list: RefCell::default(),
            rows: RefCell::default(),
            entry: RefCell::new(None),
            scroll: Cell::new(0.0),
            follow: Cell::new(false),
            height: Cell::new(0.0),
            wanted: Cell::new(0.0),
            spots: RefCell::default(),
            caret: Cell::new(false),
            typed: Cell::new(0.0),
        }
    }

    /// The open list, if any.
    pub fn open_for(&self) -> Option<Which> {
        self.which.get().filter(|_| !self.leaving.get())
    }

    pub fn open(&self, which: Which) {
        self.close_at_once();
        let (ask, asked) = channel();
        let list = Arc::new(Mutex::new(List::default()));
        let worker = Worker { asked, list: list.clone(), radios: self.radios.clone(), h: self.h };
        *self.list.borrow_mut() = list;
        *self.ask.borrow_mut() = Some(ask);
        self.which.set(Some(which));
        std::thread::spawn(move || {
            unsafe {
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            }
            match which {
                Which::Wifi => worker.wifi(),
                Which::Bluetooth => worker.bluetooth(),
            }
        });
    }

    /// Switch the open list's radio on or off.
    pub fn switch(&self, on: bool) {
        locked(&self.list.borrow()).on = Some(on); // shown at once
        self.send(Ask::Switch(on));
    }

    fn send(&self, a: Ask) {
        if let Some(s) = &*self.ask.borrow() {
            let _ = s.send(a);
        }
    }

    /// Slide the list back up.
    pub fn close(&self) {
        self.leaving.set(self.which.get().is_some());
        *self.ask.borrow_mut() = None; // the thread ends
        *self.entry.borrow_mut() = None;
    }

    pub fn close_at_once(&self) {
        self.close();
        self.which.set(None);
        self.leaving.set(false);
        self.height.set(0.0);
        self.scroll.set(0.0);
        self.spots.borrow_mut().clear();
    }

    pub fn typing(&self) -> bool {
        self.entry.borrow().is_some()
    }

    /// For `--state`: rows showing, the ones that ask for a password, and characters typed.
    pub fn state(&self) -> (usize, Vec<usize>, Option<usize>) {
        let typed = self.entry.borrow().as_ref().map(|e| e.text.chars().count());
        if self.which.get().is_none() {
            return (0, Vec::new(), typed);
        }
        let rows = self.rows.borrow();
        (rows.len(), rows.iter().enumerate().filter(|r| r.1.asks).map(|r| r.0).collect(), typed)
    }

    /// One step of the slide, every 15 ms. True when the panel needs drawing again.
    pub fn step(&self) -> bool {
        if self.which.get().is_none() {
            return false;
        }
        let to = if self.leaving.get() { 0.0 } else { self.wanted.get() };
        let d = to - self.height.get();
        if d.abs() > 0.5 {
            self.height.set(self.height.get() + d * 0.32);
            return true;
        }
        if self.leaving.get() {
            self.close_at_once();
            return true;
        }
        let caret = self.typing() && ((now() - self.typed.get()) * 1.9) as i64 % 2 == 0;
        self.height.replace(to) != to || self.caret.replace(caret) != caret
    }

    // ---------------------------------------------------------------------------------------- what's in it

    fn make_rows(&self, which: Which) -> Vec<Row> {
        let list = self.list.borrow();
        let l = locked(&list);
        // what's happening to a row comes before what it is; only "Connected" is coloured
        let word = |id: &str, on: bool, note: &str| match (&l.busy, &l.failed) {
            (Some((b, t)), _) if b == id => (t.to_string(), false),
            (_, Some((f, t))) if f == id => (t.to_string(), false),
            _ => (note.to_string(), on),
        };
        if l.on == Some(false) {
            return Vec::new();
        }
        match which {
            Which::Wifi => l
                .nets
                .iter()
                // the one you're typing a password for stays, even when its signal comes and goes
                .chain(self.entry.borrow().iter().map(|e| &e.net).filter(|n| !l.nets.iter().any(|o| o.name == n.name)))
                .map(|n| {
                    let saved = !n.profile.is_empty();
                    let (note, lit) = word(&n.name, n.connected, if n.connected { "Connected" } else if saved { "Saved" } else { "" });
                    let action = if n.connected { "Disconnect" } else { "Connect" };
                    let locked = n.lock != Lock::Open && !saved;
                    let asks = locked && n.lock == Lock::Password;
                    Row { id: n.name.clone(), glyph: wifi_glyph(Some(n.signal)), name: shown_net(&n.name), note, lit, action, locked, asks }
                })
                .collect(),
            Which::Bluetooth => l
                .devices
                .iter()
                .map(|d| {
                    let id = format!("{:?}", d.id);
                    let state = match d.battery {
                        Some(b) if d.connected => format!("{b}%  ·  Connected"),
                        _ if d.connected => "Connected".into(),
                        _ => "Not connected".into(),
                    };
                    let (note, lit) = word(&id, d.connected, &state);
                    let action = match (d.on_demand(), d.connected) {
                        (false, _) => "",
                        (_, true) => "Disconnect",
                        (_, false) => "Connect",
                    };
                    Row { id, glyph: d.glyph().into(), name: shown_name(d), note, lit, action, locked: false, asks: false }
                })
                .collect(),
        }
    }

    /// What to say when there's nothing to list.
    fn message(&self, which: Which) -> &'static str {
        let list = self.list.borrow();
        let l = locked(&list);
        match (which, l.on, l.read) {
            (Which::Wifi, Some(false), _) => "Wi-Fi is off",
            (Which::Bluetooth, Some(false), _) => "Bluetooth is off",
            (Which::Wifi, _, _) if l.not_allowed => "Windows shows networks only while Location is on",
            (Which::Wifi, ..) => "Looking for networks…",
            (Which::Bluetooth, _, false) => "Looking for your devices…",
            (Which::Bluetooth, _, true) => "No paired devices yet",
        }
    }

    // ---------------------------------------------------------------------------------------- drawing

    /// How far it's open, 0 to 1.
    pub fn openness(&self) -> f32 {
        if self.which.get().is_none() {
            return 0.0;
        }
        (self.height.get() / self.wanted.get().max(1.0)).clamp(0.0, 1.0)
    }

    /// The open list, over the tiles below it. `s`: the display's scale.
    pub fn draw(&self, c: &Canvas, t: &Theme, s: f32, hover: Option<Part>) {
        let Some(which) = self.which.get() else { return };
        let rows = self.make_rows(which);
        let typing_at = self.entry.borrow().as_ref().and_then(|e| rows.iter().position(|r| r.id == e.net.name));
        let content = rows.len() as f32 * ROW + if typing_at.is_some() { FIELD } else { 0.0 };
        let area = if rows.is_empty() { 56.0 } else { content.min(MOST) };
        self.wanted.set(HEAD + area + FOOT);
        if let Some(i) = typing_at.filter(|_| self.follow.replace(false)) {
            self.scroll.set(self.scroll.get().max((i + 1) as f32 * ROW + FIELD - area)); // the whole password box in view
        }
        self.scroll.set(self.scroll.get().clamp(0.0, (content - area).max(0.0)));
        let showing = self.height.get().min(HEAD + area + FOOT);
        if showing < 1.0 {
            return;
        }
        let (x, y, w, h, r) = (X * s, Y * s, W * s, showing * s, (12.0 * s).min(showing * s / 2.0));
        let mut spots: Vec<(Part, [f32; 4])> = Vec::new();
        c.ring_shadow(x, y, w, h, r, s, if t.light { 0.6 } else { 1.5 }, !t.light);
        c.clip_rrect(x, y, w, h, r);
        let [from, to] = if t.light { [0xFFFDFDFE, 0xFFF4F4F7] } else { [0xFF33333A, 0xFF232329] };
        c.fill_rrect_gradient(x, y, w, h, 0.1, from, to, None);
        let back = if t.light { 0x12000000 } else { 0x18FFFFFF };
        let rule = if t.light { 0x1A000000 } else { 0x22FFFFFF };

        // the title and the switch
        let on = locked(&self.list.borrow()).on.unwrap_or(true);
        let title = if which == Which::Wifi { "Wi-Fi" } else { "Bluetooth" };
        c.text_at(title, font_weight(Face::Ui, 13.5 * s, true), t.text, x + 14.0 * s, y, 180.0 * s, HEAD * s, 0, 1, false);
        let [sx, sy, sw, sh] = [x + w - 54.0 * s, y + 12.0 * s, 40.0 * s, 20.0 * s];
        if on {
            c.fill_rrect(sx, sy, sw, sh, sh / 2.0, t.accent);
            c.fill_ellipse(sx + sw - 16.0 * s, sy + 4.0 * s, 12.0 * s, 12.0 * s, if t.light { 0xFFFFFFFF } else { 0xFF101014 });
        } else {
            c.stroke_rrect(sx + 0.5, sy + 0.5, sw - 1.0, sh - 1.0, sh / 2.0, t.text2, 1.0 * s);
            c.fill_ellipse(sx + 4.0 * s, sy + 4.0 * s, 12.0 * s, 12.0 * s, t.text2);
        }
        spots.push((Part::Switch, [sx - 8.0 * s, y + 4.0 * s, sw + 18.0 * s, 36.0 * s]));
        c.line(x, y + HEAD * s, x + w, y + HEAD * s, rule, 1.0);

        // the rows, cut off at the area's edges (and at the card's, while it slides)
        let top = y + HEAD * s;
        let bottom = (top + area * s).min(y + h);
        if rows.is_empty() {
            c.text(self.message(which), font(Face::Ui, 12.0 * s), t.text2, x, top, w, area * s);
        } else if bottom > top + 1.0 {
            c.clip_rrect(x, top, w, bottom - top, 0.1);
            let mut ry = top - self.scroll.get() * s;
            for (i, row) in rows.iter().enumerate() {
                let rh = if typing_at == Some(i) { ROW + FIELD } else { ROW } * s;
                if ry + rh > top && ry < bottom {
                    let pointed = matches!(hover, Some(Part::Row(n) | Part::Off(n)) if n == i);
                    let on_off = hover == Some(Part::Off(i));
                    let off = self.draw_row(c, t, s, row, [x + 6.0 * s, ry + 2.0 * s, w - 12.0 * s, rh - 4.0 * s], pointed, on_off, back);
                    if let Some(r) = off.filter(|r| r[1] >= top && r[1] + r[3] <= bottom) {
                        spots.push((Part::Off(i), r));
                    }
                    if typing_at == Some(i) {
                        self.draw_field(c, t, s, x + 14.0 * s, ry + ROW * s, w - 28.0 * s, hover, &mut spots);
                    }
                    let (a, b) = (ry.max(top), (ry + rh).min(bottom));
                    spots.push((Part::Row(i), [x, a, w, b - a]));
                }
                ry += rh;
            }
            if content > area {
                let (track, thumb) = (area * s - 8.0 * s, (area * s - 8.0 * s) * area / content);
                let at = self.scroll.get() / (content - area) * (track - thumb);
                c.fill_rrect(x + w - 5.0 * s, top + 4.0 * s + at, 3.0 * s, thumb, 1.5 * s, t.dim);
            }
            c.clip_rrect(x, y, w, h, r);
        }

        // the bottom line
        let fy = y + (HEAD + area) * s;
        if fy < y + h {
            c.line(x, fy, x + w, fy, rule, 1.0);
            let small = font(Face::Ui, 12.0 * s);
            let mut link = |part: Part, glyph: &str, text: &str, lx: f32| {
                let lw = 34.0 * s + measure(text, small).0;
                if hover == Some(part) {
                    c.fill_rrect(lx, fy + 4.0 * s, lw, (FOOT - 8.0) * s, 7.0 * s, back);
                }
                let color = if hover == Some(part) { t.text } else { t.text2 };
                c.text(glyph, font(Face::Icon, 12.0 * s), color, lx + 6.0 * s, fy, 18.0 * s, FOOT * s);
                c.text_at(text, small, color, lx + 27.0 * s, fy, lw, FOOT * s, 0, 1, false);
                spots.push((part, [lx, fy, lw, FOOT * s]));
                lx + lw + 4.0 * s
            };
            let left = x + 6.0 * s;
            if which == Which::Bluetooth {
                let next = link(Part::Add, "\u{E710}", "Pair a new device", left);
                link(Part::More, "\u{E713}", "More settings", next);
            } else {
                let place = locked(&self.list.borrow()).not_allowed;
                link(Part::More, "\u{E713}", if place { "Location settings" } else { "More Wi-Fi settings" }, left);
            }
        }
        c.reset_clip();
        c.stroke_rrect(x + 0.5, y + 0.5, w - 1.0, h - 1.0, r, if t.light { 0x30000000 } else { 0x38FFFFFF }, 1.0);
        spots.push((Part::Card, [x, y, w, h]));
        *self.spots.borrow_mut() = spots;
        *self.rows.borrow_mut() = rows;
    }

    /// Returns where its Disconnect button is, if it shows one.
    #[allow(clippy::too_many_arguments)]
    fn draw_row(&self, c: &Canvas, t: &Theme, s: f32, row: &Row, [x, y, w, h]: [f32; 4], pointed: bool, on_off: bool, back: u32) -> Option<[f32; 4]> {
        if pointed && (!row.action.is_empty() || h > ROW * s) {
            c.fill_rrect(x, y, w, h, 8.0 * s, back);
        }
        let line = (ROW - 4.0) * s;
        c.text(&row.glyph, font(Face::Icon, 15.0 * s), if row.lit { t.accent } else { t.text }, x + 6.0 * s, y, 24.0 * s, line);
        let small = font(Face::Ui, 11.0 * s);
        let clickable = pointed && !row.action.is_empty() && !row.note.ends_with('…') && h < ROW * s;
        let (note, color) = if clickable {
            (row.action, t.accent)
        } else {
            (row.note.as_str(), if row.lit { t.accent } else { t.text2 })
        };
        let nw = if note.is_empty() { 0.0 } else { measure(note, small).0 + 6.0 * s };
        let mut right = x + w - 8.0 * s;
        let off = (clickable && row.lit).then(|| [right - nw - 5.0 * s, y + 5.0 * s, nw + 10.0 * s, line - 10.0 * s]);
        if let Some([bx, by, bw, bh]) = off {
            c.fill_rrect(bx, by, bw, bh, 7.0 * s, if on_off { t.accent } else { back });
        }
        let color = match (off, on_off, t.light) {
            (Some(_), true, false) => 0xFF000000,
            (Some(_), true, true) => 0xFFFFFFFF,
            _ => color,
        };
        match off {
            Some([bx, by, bw, bh]) => c.text(note, small, color, bx, by, bw, bh),
            None => c.text_at(note, small, color, right - nw, y, nw, line, 2, 1, false),
        }
        right -= nw;
        if row.locked && note.is_empty() {
            c.text("\u{E72E}", font(Face::Icon, 11.0 * s), t.dim, right - 18.0 * s, y, 18.0 * s, line);
            right -= 20.0 * s;
        }
        let left = x + 36.0 * s;
        c.text_at(&row.name, font(Face::Ui, 12.5 * s), t.text, left, y, right - left - 4.0 * s, line, 0, 1, true);
        off
    }

    /// The password box under a network's row, with an eye to show what's typed and a Connect button.
    #[allow(clippy::too_many_arguments)]
    fn draw_field(&self, c: &Canvas, t: &Theme, s: f32, x: f32, y: f32, w: f32, hover: Option<Part>, spots: &mut Vec<(Part, [f32; 4])>) {
        let entry = self.entry.borrow();
        let Some(e) = &*entry else { return };
        let (bw, h) = (76.0 * s, 32.0 * s);
        let fw = w - bw - 8.0 * s;
        c.fill_rrect(x, y, fw, h, 7.0 * s, if t.light { 0x10000000 } else { 0x30000000 });
        c.stroke_rrect(x + 0.5, y + 0.5, fw - 1.0, h - 1.0, 7.0 * s, t.accent, 1.0 * s);
        let f = font(Face::Ui, 12.5 * s);
        let (tx, room) = (x + 10.0 * s, fw - 44.0 * s);
        let mut end = tx;
        if e.text.is_empty() {
            c.text_at("Password", f, t.dim, tx, y, room, h, 0, 1, false);
        } else {
            let mut typed: Vec<char> = if e.visible { e.text.chars().collect() } else { vec!['●'; e.text.chars().count()] };
            while typed.len() > 1 && measure(&typed.iter().collect::<String>(), f).0 > room {
                typed.remove(0); // the end is what you're typing
            }
            let typed: String = typed.into_iter().collect();
            c.text_at(&typed, f, t.text, tx, y, room + 8.0 * s, h, 0, 1, false);
            end = tx + measure(&typed, f).0 - 2.0 * s;
        }
        if self.caret.get() {
            c.line(end, y + 8.0 * s, end, y + h - 8.0 * s, t.text, 1.2 * s);
        }
        let eye = [x + fw - 32.0 * s, y, 30.0 * s, h];
        c.text(if e.visible { "\u{ED1A}" } else { "\u{E7B3}" }, font(Face::Icon, 13.0 * s), if hover == Some(Part::Eye) { t.text } else { t.text2 }, eye[0], y, eye[2], h);
        let go = [x + w - bw, y, bw, h];
        let ready = e.ready();
        c.fill_rrect(go[0], y, bw, h, 7.0 * s, if ready { t.accent } else if t.light { 0x14000000 } else { 0x1FFFFFFF });
        let color = match (ready, t.light) {
            (true, false) => 0xFF000000,
            (true, true) => 0xFFFFFFFF,
            _ => t.dim,
        };
        c.text("Connect", font(Face::Ui, 12.0 * s), color, go[0], y, bw, h);
        spots.push((Part::Eye, eye));
        spots.push((Part::Join, go));
    }

    // ---------------------------------------------------------------------------------------- mouse and keys

    pub fn hit(&self, x: f32, y: f32) -> Option<Part> {
        let within = |r: &[f32; 4]| r[0] <= x && x < r[0] + r[2] && r[1] <= y && y < r[1] + r[3];
        self.spots.borrow().iter().find(|(_, r)| within(r)).map(|s| s.0)
    }

    pub fn wheel(&self, up: bool) {
        self.scroll.set(self.scroll.get() + if up { -ROW } else { ROW }); // (kept within its limits when drawing)
    }

    pub fn click(&self, part: Part) -> Then {
        let Some(which) = self.open_for() else { return Then::Nothing };
        match part {
            Part::Switch => {
                let on = locked(&self.list.borrow()).on.unwrap_or(true);
                *self.entry.borrow_mut() = None;
                self.switch(!on);
                return Then::LeaveKeys;
            }
            Part::Row(i) | Part::Off(i) => {
                let Some(id) = self.rows.borrow().get(i).filter(|r| !r.lit || part == Part::Off(i)).map(|r| r.id.clone()) else {
                    return Then::Nothing;
                };
                return self.click_row(which, &id);
            }
            Part::Eye => {
                if let Some(e) = &mut *self.entry.borrow_mut() {
                    e.visible = !e.visible;
                }
            }
            Part::Join => return self.submit(),
            Part::Add => return Then::Open("DevicePairingWizard.exe"),
            Part::More if which == Which::Bluetooth => return Then::Open("ms-settings:bluetooth"),
            Part::More if locked(&self.list.borrow()).not_allowed => return Then::Open("ms-settings:privacy-location"),
            Part::More => return Then::Open("ms-settings:network-wifi"),
            Part::Card => {}
        }
        Then::Nothing
    }

    fn click_row(&self, which: Which, id: &str) -> Then {
        let (net, device, retry) = {
            let list = self.list.borrow();
            let l = locked(&list);
            if l.busy.is_some() {
                return Then::Nothing; // one thing at a time
            }
            let failed = l.failed.as_ref().is_some_and(|f| f.0 == id);
            (l.nets.iter().find(|n| n.name == id).cloned(), l.devices.iter().find(|d| format!("{:?}", d.id) == id).cloned(), failed)
        };
        if self.entry.borrow().as_ref().is_some_and(|e| e.net.name == id) {
            return Then::Nothing; // a click beside the password box
        }
        *self.entry.borrow_mut() = None;
        match (which, net, device) {
            (Which::Wifi, Some(n), _) if n.connected => self.send(Ask::Leave),
            // a new network, or one whose saved password didn't work
            (Which::Wifi, Some(n), _) if n.lock == Lock::Password && (n.profile.is_empty() || retry) => {
                *self.entry.borrow_mut() = Some(Entry { net: n, text: String::new(), visible: false });
                self.typed.set(now());
                self.follow.set(true);
                return Then::TakeKeys;
            }
            (Which::Wifi, Some(n), _) if n.lock == Lock::Account && n.profile.is_empty() => return Then::Open("ms-availablenetworks:"),
            (Which::Wifi, Some(n), _) => self.send(Ask::Join(n, None)),
            (Which::Bluetooth, _, Some(d)) if d.on_demand() => {
                let on = !d.connected;
                self.send(Ask::Connect(d, on));
            }
            _ => {}
        }
        Then::LeaveKeys
    }

    /// A typed character.
    pub fn key(&self, ch: char) -> Then {
        match ch {
            '\r' => return self.submit(),
            '\u{1b}' => {
                *self.entry.borrow_mut() = None;
                return Then::LeaveKeys;
            }
            _ => {}
        }
        self.typed.set(now());
        self.caret.set(true);
        if let Some(e) = &mut *self.entry.borrow_mut() {
            match ch {
                '\u{8}' => drop(e.text.pop()),
                '\u{7f}' => e.text.clear(), // Ctrl+Backspace
                '\u{16}' => e.text.extend(clipboard_text().unwrap_or_default().trim_end_matches(['\r', '\n']).chars().filter(|c| !c.is_control())),
                c if !c.is_control() => e.text.push(c),
                _ => {}
            }
            while e.text.chars().count() > 64 {
                e.text.pop();
            }
        }
        Then::Nothing
    }

    fn submit(&self) -> Then {
        if !self.entry.borrow().as_ref().is_some_and(Entry::ready) {
            return Then::Nothing;
        }
        if let Some(e) = self.entry.take() {
            self.send(Ask::Join(e.net, Some(e.text)));
        }
        Then::LeaveKeys
    }
}

impl Entry {
    /// Wi-Fi passwords have 8 to 63 characters (or 64 as hexadecimal digits).
    fn ready(&self) -> bool {
        (8..=64).contains(&self.text.chars().count())
    }
}

// ------------------------------------------------------------------------------------------------ the thread behind it

struct Worker {
    /// Closed when the list closes, which ends the thread.
    asked: Receiver<Ask>,
    list: Arc<Mutex<List>>,
    radios: Arc<Radios>,
    h: Wnd,
}

impl Worker {
    fn tell(&self, change: impl FnOnce(&mut List)) {
        change(&mut locked(&self.list));
        post(self.h, WM_APP_PANEL, 0, 0);
    }

    fn busy(&self, id: &str, what: &'static str) {
        self.tell(|l| (l.busy, l.failed) = (Some((id.into(), what)), None));
    }

    fn done(&self, id: &str, wrong: Option<&'static str>) {
        self.tell(|l| (l.busy, l.failed) = (None, wrong.map(|w| (id.to_string(), w))));
    }

    fn switch(&self, kind: RadioKind, on: bool, is_on: impl Fn() -> Option<bool>) {
        let radio = if kind == RadioKind::WiFi { &self.radios.wifi } else { &self.radios.bluetooth };
        radio.store(on as i8, Ordering::Relaxed);
        self.tell(|l| (l.on, l.read) = (Some(on), false));
        let got = bluetooth::switch(kind, Some(on));
        log!("{} switched {} (Quick Settings){}", if kind == RadioKind::WiFi { "Wi-Fi" } else { "Bluetooth" }, if on { "on" } else { "off" },
            if got == Some(on) { String::new() } else { format!("; Windows says {got:?}") });
        // Windows takes a moment to notice
        for _ in 0..12 {
            std::thread::sleep(Duration::from_millis(250));
            if is_on() == Some(on) {
                break;
            }
        }
    }

    // ---------------------------------------------------------------------------------------- Wi-Fi

    fn wifi(&self) {
        let w = Wlan::open();
        w.scan();
        let mut looked = now();
        loop {
            self.read_wifi(&w);
            let soon = now() - looked < 6.0; // it's still looking around
            match self.asked.recv_timeout(Duration::from_millis(if soon { 600 } else { 1500 })) {
                Ok(Ask::Switch(on)) => {
                    self.switch(RadioKind::WiFi, on, || w.switched_on());
                    looked = 0.0;
                }
                Ok(Ask::Join(n, password)) => self.join(&w, &n, password.as_deref()),
                Ok(Ask::Leave) => {
                    w.leave();
                    std::thread::sleep(Duration::from_millis(500));
                }
                Ok(Ask::Connect(..)) => {}
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return,
            }
            if now() - looked > 12.0 {
                w.scan();
                looked = now();
            }
        }
    }

    fn read_wifi(&self, w: &Wlan) {
        let on = w.switched_on();
        self.radios.wifi.store(as_radio(on), Ordering::Relaxed);
        let found = if on == Some(true) { w.nearby() } else { Ok(Vec::new()) };
        self.tell(|l| {
            l.on = on;
            l.read = true;
            l.not_allowed = found.is_err();
            let mut nets = found.unwrap_or_default();
            // signals change all the time: keep the order, or rows would jump about under the mouse
            let place = |n: &Nearby| l.nets.iter().position(|o| o.ssid == n.ssid).unwrap_or(usize::MAX);
            nets.sort_by_key(|n| (!n.connected, n.profile.is_empty(), place(n)));
            l.nets = nets;
        });
    }

    fn join(&self, w: &Wlan, n: &Nearby, password: Option<&str>) {
        self.busy(&n.name, "Connecting…");
        let began = now();
        let asked = w.join(n, password);
        let (mut joined, mut wrong) = (false, 0);
        while asked.is_ok() && !joined && wrong < 3 && now() - began < 20.0 {
            std::thread::sleep(Duration::from_millis(300));
            self.read_wifi(w); // (it shows that you've left the old one)
            match w.joining(n) {
                Joining::Joined => joined = now() - began > 0.5,
                Joining::Failed if now() - began > 2.5 => wrong += 1, // (before that it's still leaving the old network)
                _ => wrong = 0,
            }
        }
        match &asked {
            Ok(()) => log!("Wi-Fi: joining a network {}", if joined { "worked" } else { "didn't work" }),
            Err(e) => log!("Wi-Fi: joining a network didn't start: {e}"),
        }
        if !joined && password.is_some() {
            w.forget(n); // or Windows would go on trying with the wrong password
        }
        let why = if n.lock == Lock::Password { "Check the password" } else { "Couldn't connect" };
        self.done(&n.name, (!joined).then_some(why));
    }

    // ---------------------------------------------------------------------------------------- Bluetooth

    fn bluetooth(&self) {
        loop {
            self.read_bluetooth();
            match self.asked.recv_timeout(Duration::from_millis(1500)) {
                Ok(Ask::Switch(on)) => self.switch(RadioKind::Bluetooth, on, bluetooth::switched_on),
                Ok(Ask::Connect(d, on)) => self.connect(&d, on),
                Ok(_) => {}
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return,
            }
        }
    }

    fn read_bluetooth(&self) {
        let on = bluetooth::switched_on();
        self.radios.bluetooth.store(as_radio(on), Ordering::Relaxed);
        let devices = if on == Some(true) { bluetooth::devices() } else { Vec::new() };
        self.radios.set_device(&devices);
        self.tell(|l| (l.on, l.read, l.devices) = (on, true, devices));
    }

    fn connect(&self, d: &Device, on: bool) {
        let id = format!("{:?}", d.id);
        self.busy(&id, if on { "Connecting…" } else { "Disconnecting…" });
        let began = now();
        let mut done = false;
        if bluetooth::connect(d, on) {
            while !done && now() - began < 12.0 {
                std::thread::sleep(Duration::from_millis(400));
                done = bluetooth::devices().iter().any(|o| o.id == d.id && o.connected == on);
            }
        }
        log!("Bluetooth: {} a device {}", if on { "connecting" } else { "disconnecting" }, if done { "worked" } else { "didn't work" });
        self.done(&id, (!done).then_some(if on { "Not reachable" } else { "Still connected" }));
    }
}
