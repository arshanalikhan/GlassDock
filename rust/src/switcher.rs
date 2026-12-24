//! A smooth hand-off when jumping to the last app: the new app is brought to the front at once, while a live picture of the
//! app you're leaving (on a see-through, click-through window above everything) shrinks slightly and fades out over it.

use std::cell::Cell;

use windows::Win32::Foundation::{BOOL, RECT};
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::dock::*;
use crate::win::*;

const SECONDS: f64 = 0.24;

pub struct SwitchOverlay {
    pub hwnd: Wnd,
    /// The dock's window, which gets the timer.
    timer: Wnd,
    thumb: Cell<isize>,
    from: Cell<RECT>,
    started: Cell<f64>,
}

impl SwitchOverlay {
    pub fn new(d: &Dock) -> SwitchOverlay {
        let ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_NOREDIRECTIONBITMAP;
        let hwnd = d.window(CLS_BODY, "GlassDock switch", ex, 0);
        style_window(hwnd);
        d.own.borrow_mut().insert(hwnd);
        SwitchOverlay { hwnd, timer: d.hwnd.get(), thumb: Cell::new(0), from: Cell::default(), started: Cell::new(0.0) }
    }

    pub fn go(&self, d: &Dock, prev: Wnd, target: Wnd) {
        self.finish();
        let (m, r) = (d.mon.get(), window_rect(prev));
        self.from.set(RECT { left: r.left - m.left, top: r.top - m.top, right: r.right - m.left, bottom: r.bottom - m.top });
        set_pos(self.hwnd, TOPMOST, m.left, m.top, m.right - m.left, m.bottom - m.top, NOACTIVATE | SHOWWINDOW);
        if let Ok(t) = unsafe { DwmRegisterThumbnail(hw(self.hwnd), hw(prev)) } {
            self.thumb.set(t);
            self.started.set(now());
            self.apply(1.0, 255.0);
        }
        d.activate(target);
        if self.thumb.get() != 0 {
            set_timer(self.timer, T_SWITCH, 10);
        } else {
            self.finish();
        }
    }

    fn apply(&self, scale: f32, opacity: f32) {
        let r = self.from.get();
        let (cx, cy) = ((r.left + r.right) as f32 / 2.0, (r.top + r.bottom) as f32 / 2.0);
        let (w, h) = ((r.right - r.left) as f32 * scale / 2.0, (r.bottom - r.top) as f32 * scale / 2.0);
        let p = DWM_THUMBNAIL_PROPERTIES {
            dwFlags: DWM_TNP_RECTDESTINATION | DWM_TNP_OPACITY | DWM_TNP_VISIBLE,
            rcDestination: RECT { left: (cx - w) as i32, top: (cy - h) as i32, right: (cx + w) as i32, bottom: (cy + h) as i32 },
            opacity: opacity as u8,
            fVisible: BOOL(1),
            ..Default::default()
        };
        unsafe {
            let _ = DwmUpdateThumbnailProperties(self.thumb.get(), &p);
        }
    }

    pub fn frame(&self) {
        if self.thumb.get() == 0 {
            return kill_timer(self.timer, T_SWITCH);
        }
        let p = ((now() - self.started.get()) / SECONDS).clamp(0.0, 1.0) as f32;
        let e = 1.0 - (1.0 - p).powi(3); // ease out
        self.apply(1.0 - 0.06 * e, 255.0 * (1.0 - e));
        if p >= 1.0 {
            self.finish();
        }
    }

    pub fn finish(&self) {
        kill_timer(self.timer, T_SWITCH);
        let t = self.thumb.replace(0);
        if t != 0 {
            unsafe {
                let _ = DwmUnregisterThumbnail(t);
            }
        }
        show(self.hwnd, SW_HIDE);
    }
}
