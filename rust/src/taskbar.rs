//! Hiding the Windows taskbar while the dock runs, and bringing it back.

use std::cell::Cell;
use std::sync::atomic::{AtomicBool, Ordering};

use serde_json::json;
use windows::Win32::Foundation::{HMODULE, HWND, LPARAM};
use windows::Win32::UI::Accessibility::{SetWinEventHook, UnhookWinEvent, HWINEVENTHOOK};
use windows::Win32::UI::Shell::{SHAppBarMessage, ABM_GETSTATE, ABM_SETSTATE, APPBARDATA};
use windows::Win32::UI::WindowsAndMessaging::{EVENT_OBJECT_SHOW, SW_HIDE, SW_SHOWNA};

use crate::config::Config;
use crate::win::*;

const TRAY: &str = "Shell_TrayWnd";
const AUTOHIDE: usize = 1;
/// The taskbar's own auto-hide setting from before the dock hid it, kept in the settings file until it's put back.
pub const ORIGINAL: &str = "_orig_taskbar_state";

/// The main taskbar and the ones on other screens.
pub fn windows() -> Vec<Wnd> {
    let mut out = Vec::new();
    let h = find_window(TRAY, None);
    if h != 0 {
        out.push(h);
    }
    let mut prev = 0;
    loop {
        prev = find_window_ex(0, prev, "Shell_SecondaryTrayWnd");
        if prev == 0 {
            return out;
        }
        out.push(prev);
    }
}

fn data() -> APPBARDATA {
    APPBARDATA { cbSize: std::mem::size_of::<APPBARDATA>() as u32, ..Default::default() }
}

pub fn state() -> usize {
    unsafe { SHAppBarMessage(ABM_GETSTATE, &mut data()) }
}

pub fn set_state(st: usize) {
    let mut d = data();
    d.hWnd = hw(find_window(TRAY, None));
    d.lParam = LPARAM(st as isize);
    unsafe {
        SHAppBarMessage(ABM_SETSTATE, &mut d);
    }
}

pub fn show_all() {
    windows().into_iter().for_each(|h| show(h, SW_SHOWNA));
}

/// The dock is hiding the taskbar. Seen by every thread: after a crash on one, the others must stop hiding it at once.
static HIDING: AtomicBool = AtomicBool::new(false);

#[derive(Default)]
pub struct TaskbarControl {
    hook: Cell<isize>,
    hook_pid: Cell<u32>,
}

impl TaskbarControl {
    pub fn active(&self) -> bool {
        HIDING.load(Ordering::Relaxed)
    }

    pub fn engage(&self, cfg: &Config) {
        if cfg.get(ORIGINAL).is_null() {
            cfg.set(ORIGINAL, json!(state()));
            cfg.save();
        }
        let st = state();
        if st & AUTOHIDE == 0 {
            set_state(st | AUTOHIDE);
        }
        HIDING.store(true, Ordering::Relaxed);
        self.enforce();
        self.install_hook();
    }

    /// Stop hiding it. On a handover to a new dock it stays hidden.
    pub fn release(&self, cfg: &Config, handover: bool) {
        HIDING.store(false, Ordering::Relaxed);
        self.remove_hook();
        if handover {
            return;
        }
        show_all();
        if let Some(orig) = cfg.take(ORIGINAL).and_then(|v| v.as_u64()) {
            if orig as usize != state() {
                set_state(orig as usize);
            }
        }
        cfg.save();
    }

    /// Hide the main screen's taskbar. Other screens keep theirs (the dock lives on the main one).
    pub fn enforce(&self) {
        if !HIDING.load(Ordering::Relaxed) {
            return;
        }
        let h = find_window(TRAY, None);
        if h != 0 && is_visible(h) {
            show(h, SW_HIDE);
        }
    }

    /// Hide it again the moment Windows shows it.
    pub fn install_hook(&self) {
        unsafe extern "system" fn shown(_: HWINEVENTHOOK, _: u32, h: HWND, object: i32, _: i32, _: u32, _: u32) {
            let h = wnd(h);
            if object == 0 && h != 0 && HIDING.load(Ordering::Relaxed) && class_name(h) == TRAY {
                show(h, SW_HIDE);
            }
        }
        let tray = find_window(TRAY, None);
        if tray == 0 {
            return;
        }
        let pid = window_pid(tray);
        if self.hook.get() != 0 && pid == self.hook_pid.get() {
            return;
        }
        self.remove_hook();
        let k = unsafe { SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW, HMODULE::default(), Some(shown), pid, 0, 0) };
        self.hook.set(k.0 as isize);
        self.hook_pid.set(pid);
    }

    fn remove_hook(&self) {
        let k = self.hook.replace(0);
        if k != 0 {
            unsafe {
                let _ = UnhookWinEvent(HWINEVENTHOOK(k as *mut _));
            }
        }
    }
}
