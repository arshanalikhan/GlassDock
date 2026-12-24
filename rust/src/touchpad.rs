//! Touchpad corners and edges.
//!
//! Windows sends the touchpad's raw finger data (WM_INPUT) only while a finger is on the pad, so this costs nothing at rest.
//!
//! - A quick one-finger tap in a corner opens something (`touchpad_corners`, e.g. {"top-left": "shell:AppsFolder\\<app id>"},
//!   or a list for one, two and three taps). A tap: down and up within 0.3 s, moving under 3% of the pad.
//! - Press and hold (`touchpad_holds`): a finger held still in a corner for 0.6 s. Unlike a tap it doesn't click.
//! - Slides (`touchpad_edge_swipes`): one finger that comes down in a corner and slides along the top or bottom edge toward
//!   the other corner is a slider (back and forth, until it lifts). Top: volume, with Windows' own volume keys, so its volume
//!   flyout shows. Bottom: screen brightness. Sliding across most of the pad goes from 0 to 100%.
//!
//! A physical click (pressing the pad down) is neither a tap nor a hold.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::c_void;
use std::rc::Rc;

use windows::Win32::Devices::HumanInterfaceDevice::*;
use windows::Win32::Foundation::HANDLE;
use windows::Win32::UI::Input::KeyboardAndMouse::{VK_VOLUME_DOWN, VK_VOLUME_UP};
use windows::Win32::UI::Input::*;

use crate::brightness::{Brightness, Level};
use crate::dock::{rnd, Dock, T_EDGE, T_HOLD, T_SOON, T_TAPS};
use crate::menus::{app_id, ACTION};
use crate::win::*;
use crate::{debug, log};

/// The corner zones: 16% of the pad's width, 20% of its height.
const ZONE_X: f32 = 0.16;
const ZONE_Y: f32 = 0.20;
const TAP_SECONDS: f64 = 0.30;
const TAP_MOVE: f32 = 0.03;
/// Taps on a corner this close together are counted.
const NEXT_TAP: f64 = 0.45;
const HOLD_MS: u32 = 600;
const HOLD_MOVE: f32 = 0.04;
/// A slide starts in a corner zone, like the taps, so moving the pointer near an edge doesn't count. It becomes one once the
/// finger has moved 8% of the width toward the other corner, within 15% of the height it started at.
const SLIDE_START: f32 = 0.08;
const SLIDE_DRIFT: f32 = 0.15;
/// One volume key (2%) per 1.6% of the width: the width is about 100%.
const VOLUME_STEP: f32 = 0.016;
/// Brightness points per pad width.
const BRIGHTNESS_GAIN: f32 = 125.0;

/// One touchpad: how to read its reports, and each finger's (link, largest x, largest y).
struct Pad {
    preparsed: Vec<u64>,
    fingers: Vec<(u16, f32, f32)>,
}

impl Pad {
    fn data(&self) -> PHIDP_PREPARSED_DATA {
        PHIDP_PREPARSED_DATA(self.preparsed.as_ptr() as isize)
    }

    fn open(device: HANDLE) -> Pad {
        unsafe {
            let mut n = 0;
            GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, None, &mut n);
            let mut pad = Pad { preparsed: vec![0; (n as usize).div_ceil(8).max(1)], fingers: Vec::new() };
            GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, Some(pad.preparsed.as_mut_ptr() as *mut c_void), &mut n);
            let mut caps = HIDP_CAPS::default();
            if HidP_GetCaps(pad.data(), &mut caps) != HIDP_STATUS_SUCCESS {
                return pad;
            }
            let mut n = caps.NumberInputValueCaps;
            let mut values = vec![HIDP_VALUE_CAPS::default(); n.max(1) as usize];
            let _ = HidP_GetValueCaps(HidP_Input, values.as_mut_ptr(), &mut n, pad.data());
            let largest = |usage: u16| -> HashMap<u16, f32> {
                let of = |v: &&HIDP_VALUE_CAPS| v.UsagePage == 1 && v.Anonymous.NotRange.Usage == usage;
                values.iter().take(n as usize).filter(of).map(|v| (v.LinkCollection, v.LogicalMax.max(1) as f32)).collect()
            };
            let (xs, ys) = (largest(0x30), largest(0x31));
            pad.fingers = xs.iter().filter_map(|(link, x)| Some((*link, *x, *ys.get(link)?))).collect();
            pad.fingers.sort_by_key(|f| f.0);
            pad
        }
    }

    /// Whether a button-like usage is on in a report.
    fn pressed(&self, page: u16, link: u16, usage: u16, report: &mut [u8]) -> bool {
        let mut on = [0u16; 16];
        let mut n = on.len() as u32;
        let ok = unsafe { HidP_GetUsages(HidP_Input, page, link, on.as_mut_ptr(), &mut n, self.data(), report) };
        ok == HIDP_STATUS_SUCCESS && on[..(n as usize).min(16)].contains(&usage)
    }

    fn value(&self, page: u16, link: u16, usage: u16, report: &[u8]) -> Option<u32> {
        let mut v = 0;
        let ok = unsafe { HidP_GetUsageValue(HidP_Input, page, link, usage, &mut v, self.data(), report) };
        (ok == HIDP_STATUS_SUCCESS).then_some(v)
    }
}

/// Taps on one corner being counted.
struct Pending {
    corner: &'static str,
    count: usize,
    at: f64,
    actions: Vec<Option<String>>,
}

/// A slide along an edge in progress.
#[derive(Clone, Copy)]
struct Slide {
    top: bool,
    /// The finger's position last turned into volume or brightness, and where it is now.
    done: f32,
    x: f32,
    /// A brightness worked out but not sent yet.
    unsent: bool,
}

pub struct TouchpadTaps {
    /// The dock's window, which gets the timers.
    h: Wnd,
    pads: RefCell<HashMap<isize, Rc<Pad>>>,
    buffer: RefCell<Vec<u64>>,
    /// When and where the finger came down, and where it is now (0 to 1 across the pad).
    down: Cell<Option<(f64, f32, f32)>>,
    cur: Cell<(f32, f32)>,
    /// Another finger joined.
    multi: Cell<bool>,
    /// The pad is pressed down in the latest report, or was during this touch.
    button: Cell<bool>,
    clicked: Cell<bool>,
    last_tap: Cell<Option<(f64, &'static str)>>,
    pending: RefCell<Option<Pending>>,
    slide: Cell<Option<Slide>>,
    /// The corner whose press-and-hold clock is running, and whether this touch ran a hold.
    hold: Cell<Option<&'static str>>,
    held: Cell<bool>,
    brightness: RefCell<Option<Brightness>>,
    /// The brightness we last worked out, once it has been read.
    level: Cell<Option<f32>>,
    level_sent: Cell<f64>,
    /// A slide that ended before the brightness was read: how far it went.
    late: Cell<Option<f32>>,
}

fn corner_at(x: f32, y: f32) -> Option<&'static str> {
    let (left, right) = (x < ZONE_X, x > 1.0 - ZONE_X);
    let (top, bottom) = (y < ZONE_Y, y > 1.0 - ZONE_Y);
    match (top, bottom, left, right) {
        (true, _, true, _) => Some("top-left"),
        (true, _, _, true) => Some("top-right"),
        (_, true, true, _) => Some("bottom-left"),
        (_, true, _, true) => Some("bottom-right"),
        _ => None,
    }
}

/// Slide speed and direction from the settings: negative when reversed.
fn gain(d: &Dock) -> f32 {
    let speed = match d.cfg.text("touchpad_slide_speed").as_str() {
        "slow" => 0.6,
        "fast" => 1.6,
        _ => 1.0,
    };
    if d.cfg.flag("touchpad_slide_reverse") {
        -speed
    } else {
        speed
    }
}

impl TouchpadTaps {
    pub fn new(h: Wnd) -> TouchpadTaps {
        // every precision touchpad, also while another app is in front
        let pad = RAWINPUTDEVICE { usUsagePage: 0x0D, usUsage: 0x05, dwFlags: RIDEV_INPUTSINK, hwndTarget: hw(h) };
        if let Err(e) = unsafe { RegisterRawInputDevices(&[pad], std::mem::size_of::<RAWINPUTDEVICE>() as u32) } {
            log!("touchpad taps unavailable: {e}");
        }
        TouchpadTaps {
            h,
            pads: RefCell::default(),
            buffer: RefCell::default(),
            down: Cell::new(None),
            cur: Cell::new((0.0, 0.0)),
            multi: Cell::new(false),
            button: Cell::new(false),
            clicked: Cell::new(false),
            last_tap: Cell::new(None),
            pending: RefCell::new(None),
            slide: Cell::new(None),
            hold: Cell::new(None),
            held: Cell::new(false),
            brightness: RefCell::new(None),
            level: Cell::new(None),
            level_sent: Cell::new(0.0),
            late: Cell::new(None),
        }
    }

    pub fn on_timer(&self, d: &Dock, id: usize) {
        match id {
            T_TAPS => self.fire(d),
            T_HOLD => self.on_hold(d),
            T_EDGE => {
                kill_timer(self.h, T_EDGE);
                *self.brightness.borrow_mut() = None;
                self.level.set(None);
            }
            _ => {}
        }
    }

    pub fn on_input(&self, d: &Dock, lp: isize) {
        let c = &d.cfg;
        if !c.flag("touchpad_corners") && !c.flag("touchpad_holds") && !c.flag("touchpad_edge_swipes") {
            return;
        }
        if let Some(finger) = self.read(lp) {
            self.track(d, finger);
        }
    }

    /// A made-up finger, for dev\\touchpad_test.py. `how`: 1 it touches the pad, 2 a second one does too, 4 the pad is pressed
    /// down. The position is in 1/30000ths of the pad.
    pub fn pretend(&self, d: &Dock, how: usize, x: i32, y: i32) {
        self.button.set(how & 4 != 0);
        if how & 2 != 0 {
            self.multi.set(true);
        }
        self.track(d, (how & 1 != 0).then_some((x as f32 / 30000.0, y as f32 / 30000.0)));
    }

    /// The first finger on the pad (None when all have lifted), from a WM_INPUT message. None outside when it isn't one.
    fn read(&self, lp: isize) -> Option<Option<(f32, f32)>> {
        const HEADER: usize = std::mem::size_of::<RAWINPUTHEADER>();
        let raw = HRAWINPUT(lp as *mut c_void);
        let mut b = self.buffer.borrow_mut();
        let bytes: &mut [u8] = unsafe {
            let mut n = 0;
            GetRawInputData(raw, RID_INPUT, None, &mut n, HEADER as u32);
            if (n as usize) < HEADER + 8 {
                return None;
            }
            b.resize((n as usize).div_ceil(8), 0);
            let got = GetRawInputData(raw, RID_INPUT, Some(b.as_mut_ptr() as *mut c_void), &mut n, HEADER as u32);
            if got != n {
                return None;
            }
            std::slice::from_raw_parts_mut(b.as_mut_ptr() as *mut u8, n as usize)
        };
        let header = unsafe { std::ptr::read(bytes.as_ptr() as *const RAWINPUTHEADER) };
        if header.dwType != RIM_TYPEHID.0 {
            return None;
        }
        let size = u32::from_le_bytes(bytes[HEADER..HEADER + 4].try_into().ok()?) as usize;
        let report = bytes.get_mut(HEADER + 8..HEADER + 8 + size)?;
        let key = header.hDevice.0 as isize;
        let known = self.pads.borrow().get(&key).cloned();
        let pad = known.unwrap_or_else(|| {
            let p = Rc::new(Pad::open(header.hDevice));
            self.pads.borrow_mut().insert(key, p.clone());
            p
        });
        let mut finger = None;
        for &(link, xmax, ymax) in &pad.fingers {
            if finger.is_none() && pad.pressed(0x0D, link, 0x42, report) {
                // tip switch: touching
                let x = pad.value(1, link, 0x30, report).unwrap_or(0) as f32 / xmax;
                let y = pad.value(1, link, 0x31, report).unwrap_or(0) as f32 / ymax;
                finger = Some((x, y));
            }
        }
        if pad.value(0x0D, 0, 0x54, report).is_some_and(|count| count > 1) {
            self.multi.set(true);
        }
        self.button.set(pad.pressed(0x09, 0, 1, report));
        Some(finger)
    }

    fn track(&self, d: &Dock, finger: Option<(f32, f32)>) {
        let t = now();
        match (finger, self.down.get()) {
            (Some(f), None) => {
                debug!("finger down at {:.2}, {:.2} of the touchpad", f.0, f.1);
                self.down.set(Some((t, f.0, f.1)));
                self.cur.set(f);
                self.multi.set(false);
                self.slide.set(None);
                self.held.set(false);
                self.clicked.set(self.button.get());
                if let Some(corner) = corner_at(f.0, f.1) {
                    if !self.button.get() && d.corner_hold(corner).is_some() {
                        self.hold.set(Some(corner));
                        set_timer(self.h, T_HOLD, HOLD_MS);
                    }
                }
            }
            (Some(f), Some(start)) => {
                self.cur.set(f);
                self.clicked.set(self.clicked.get() || self.button.get());
                if self.multi.get() || self.clicked.get() || self.moved(start) > HOLD_MOVE {
                    self.stop_hold();
                }
                self.follow(d, start, f, t);
            }
            (None, Some(start)) => {
                debug!("finger up after {:.2} s, moved {:.2}{}", t - start.0, self.moved(start), if self.multi.get() { ", not alone" } else { "" });
                self.down.set(None);
                self.stop_hold();
                self.lifted(d, start, t);
            }
            (None, None) => {}
        }
    }

    /// How far the finger has gone since it came down (the larger of across and down).
    fn moved(&self, start: (f64, f32, f32)) -> f32 {
        let (x, y) = self.cur.get();
        (x - start.1).abs().max((y - start.2).abs())
    }

    fn lifted(&self, d: &Dock, start: (f64, f32, f32), t: f64) {
        if self.held.get() {
            return; // the hold already ran
        }
        if self.slide.get().is_some() {
            return self.end_slide(d);
        }
        if self.clicked.get() || self.multi.get() || t - start.0 > TAP_SECONDS || self.moved(start) > TAP_MOVE {
            return;
        }
        let Some(corner) = corner_at(start.1, start.2) else { return };
        let actions = d.corner_actions(corner);
        if actions.is_empty() {
            return;
        }
        // several actions: count taps on this corner, then run the one for that count (at once when it's the last there is)
        let count = match &*self.pending.borrow() {
            Some(p) if p.corner == corner && t - p.at < NEXT_TAP => p.count + 1,
            _ => 1,
        };
        let last = count >= actions.len();
        *self.pending.borrow_mut() = Some(Pending { corner, count, at: t, actions });
        if last {
            self.fire(d);
        } else {
            set_timer(self.h, T_TAPS, (NEXT_TAP * 1000.0) as u32);
        }
    }

    fn fire(&self, d: &Dock) {
        kill_timer(self.h, T_TAPS);
        let Some(p) = self.pending.take() else { return };
        if let Some(Some(target)) = p.actions.get(p.count.min(p.actions.len()) - 1) {
            self.open(d, p.corner, target, false);
        }
    }

    // ---------------------------------------------------------------------------------------- press and hold

    fn stop_hold(&self) {
        if self.hold.take().is_some() {
            kill_timer(self.h, T_HOLD);
        }
    }

    /// The finger is still down, still and alone in the corner. A held finger doesn't click (only quick taps do), so nothing
    /// else happens.
    fn on_hold(&self, d: &Dock) {
        kill_timer(self.h, T_HOLD);
        let (Some(corner), Some(start)) = (self.hold.take(), self.down.get()) else { return };
        if self.multi.get() || self.clicked.get() || self.slide.get().is_some() || self.moved(start) > HOLD_MOVE {
            return;
        }
        if let Some(target) = d.corner_hold(corner) {
            self.held.set(true);
            *self.pending.borrow_mut() = None;
            kill_timer(self.h, T_TAPS);
            self.open(d, corner, &target, true);
        }
    }

    // ---------------------------------------------------------------------------------------- slides

    /// A finger moving: start or continue a slide.
    fn follow(&self, d: &Dock, start: (f64, f32, f32), f: (f32, f32), t: f64) {
        if self.held.get() {
            return;
        }
        if self.multi.get() || !d.cfg.flag("touchpad_edge_swipes") {
            return self.end_slide(d);
        }
        let ((x, y), (_, x0, y0)) = (f, start);
        let mut s = match self.slide.get() {
            Some(s) => s,
            None => {
                let from = corner_at(x0, y0);
                let toward = if x0 < 0.5 { x - x0 } else { x0 - x };
                if from.is_none() || (y - y0).abs() > SLIDE_DRIFT || toward < SLIDE_START {
                    return;
                }
                let top = y0 < 0.5;
                log!("touchpad {}", if top { "top-edge swipe: volume" } else { "bottom-edge swipe: brightness" });
                if !top {
                    self.open_brightness();
                }
                Slide { top, done: x0, x, unsent: false }
            }
        };
        s.x = x;
        if s.top {
            let g = gain(d);
            let step = VOLUME_STEP / g.abs();
            let n = ((x - s.done) / step) as i32;
            if n != 0 {
                let vk = if n as f32 * g > 0.0 { VK_VOLUME_UP } else { VK_VOLUME_DOWN };
                for _ in 0..n.abs().min(50) {
                    press_keys(&[vk.0 as u8]);
                }
                s.done += n as f32 * step;
                set_timer(self.h, T_SOON, 150); // the dock's speaker icon catches up
            }
        } else {
            self.brighten(d, &mut s, t, false);
        }
        self.slide.set(Some(s));
    }

    fn brighten(&self, d: &Dock, s: &mut Slide, t: f64, last: bool) {
        let Some(old) = self.level.get() else { return }; // not read yet: the whole move is applied once it is
        let v = (old + (s.x - s.done) * BRIGHTNESS_GAIN * gain(d)).clamp(0.0, 100.0);
        s.done = s.x;
        self.level.set(Some(v));
        if rnd(v) != rnd(old) || last {
            s.unsent = !(last || t - self.level_sent.get() > 0.06 || v == 0.0 || v == 100.0);
            if !s.unsent {
                self.set_brightness(v);
                self.level_sent.set(t);
            }
        }
    }

    fn set_brightness(&self, v: f32) {
        if let Some(b) = &*self.brightness.borrow() {
            b.set(rnd(v));
        }
    }

    fn end_slide(&self, d: &Dock) {
        let Some(mut s) = self.slide.take() else { return };
        if s.top || self.brightness.borrow().is_none() {
            return;
        }
        if self.level.get().is_none() {
            self.late.set(Some((s.x - s.done) * gain(d))); // applied when the brightness is read
        } else if s.unsent {
            self.brighten(d, &mut s, now(), true);
        }
        set_timer(self.h, T_EDGE, 30_000); // keep the connection a while for the next slide
    }

    fn open_brightness(&self) {
        kill_timer(self.h, T_EDGE);
        self.late.set(None);
        let mut b = self.brightness.borrow_mut();
        match &*b {
            Some(b) => b.read(), // it may have changed since (keys, Quick Settings)
            None => {
                *b = Some(Brightness::open(self.h));
                self.level.set(None);
            }
        }
    }

    /// The brightness has been read.
    pub fn on_brightness(&self) {
        let read = self.brightness.borrow().as_ref().map(|b| b.level());
        let v = match read {
            Some(Level::At(v)) => v as f32,
            Some(Level::Missing) => return log!("touchpad bottom-edge swipe: this screen has no brightness control"),
            _ => return,
        };
        if self.slide.get().is_none() || self.level.get().is_none() {
            self.level.set(Some(v));
        }
        if let (Some(late), Some(v)) = (self.late.take(), self.level.get()) {
            let v = (v + late * BRIGHTNESS_GAIN).clamp(0.0, 100.0);
            self.level.set(Some(v));
            self.set_brightness(v);
        }
    }

    // ---------------------------------------------------------------------------------------- opening things

    fn open(&self, d: &Dock, corner: &'static str, target: &str, hold: bool) {
        let how = if hold { "hold" } else { "tap" };
        if !hold && d.cfg.flag("touchpad_double_tap") {
            let t = now();
            match self.last_tap.replace(Some((t, corner))) {
                Some((at, c)) if c == corner && t - at < 0.5 => self.last_tap.set(None),
                _ => return,
            }
        }
        if let Some(action) = target.strip_prefix(ACTION) {
            log!("touchpad {corner} {how}: {action}");
            return d.run_action(action);
        }
        // tapping again while that app is in front sends it away: back to the app before it, or the desktop
        let fg = foreground();
        let root = if fg != 0 { root_owner(fg) } else { 0 };
        if app_id(target).and_then(|id| d.group_with_id(id)).is_some_and(|g| g.has(root)) {
            log!("touchpad {corner} {how}: {target} is in front, minimizing it");
            return minimize(root);
        }
        log!("touchpad {corner} {how}: opening {target}");
        send_empty_input(); // lets the app that opens come to the front
        shell_open(target, None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn corners() {
        assert_eq!(corner_at(0.1, 0.1), Some("top-left"));
        assert_eq!(corner_at(0.9, 0.1), Some("top-right"));
        assert_eq!(corner_at(0.1, 0.9), Some("bottom-left"));
        assert_eq!(corner_at(0.9, 0.9), Some("bottom-right"));
        assert_eq!(corner_at(0.5, 0.1), None);
        assert_eq!(corner_at(0.1, 0.5), None);
    }
}
