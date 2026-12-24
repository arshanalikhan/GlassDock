//! Right-click menus. Each item runs a closure on the dock.

use std::cell::RefCell;
use std::rc::Rc;

use windows::core::PCWSTR;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::dock::Dock;
use crate::win::{hw, post, wide, Wnd};

pub type Action = Box<dyn FnOnce(&Dock)>;

pub struct Menu {
    h: HMENU,
    actions: Rc<RefCell<Vec<Option<Action>>>>,
}

impl Menu {
    pub fn new() -> Menu {
        Menu { h: unsafe { CreatePopupMenu() }.unwrap_or_default(), actions: Rc::default() }
    }

    pub fn item(&self, text: &str, action: impl FnOnce(&Dock) + 'static) {
        self.add(text, false, true, action);
    }

    pub fn check(&self, text: &str, checked: bool, action: impl FnOnce(&Dock) + 'static) {
        self.add(text, checked, true, action);
    }

    /// An item's `&` must be doubled, or Windows takes it as a shortcut marker.
    pub fn add(&self, text: &str, checked: bool, enabled: bool, action: impl FnOnce(&Dock) + 'static) {
        let mut a = self.actions.borrow_mut();
        a.push(Some(Box::new(action)));
        let mut f = MF_STRING;
        if checked {
            f |= MF_CHECKED;
        }
        if !enabled {
            f |= MF_GRAYED;
        }
        let t = wide(text);
        unsafe {
            let _ = AppendMenuW(self.h, f, a.len(), PCWSTR(t.as_ptr()));
        }
    }

    pub fn sep(&self) {
        unsafe {
            let _ = AppendMenuW(self.h, MF_SEPARATOR, 0, PCWSTR::null());
        }
    }

    pub fn sub(&self, text: &str) -> Menu {
        let m = Menu { h: unsafe { CreatePopupMenu() }.unwrap_or_default(), actions: self.actions.clone() };
        let t = wide(text);
        unsafe {
            let _ = AppendMenuW(self.h, MF_POPUP, m.h.0 as usize, PCWSTR(t.as_ptr()));
        }
        m
    }

    /// Show the menu above a point and wait for a choice.
    pub fn run(self, owner: Wnd, x: i32, y: i32) -> Option<Action> {
        let how = TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_CENTERALIGN | TPM_NONOTIFY;
        let n = unsafe { TrackPopupMenuEx(self.h, how.0, x, y, hw(owner), None) }.0;
        post(owner, WM_NULL, 0, 0);
        unsafe {
            let _ = DestroyMenu(self.h); // destroys sub-menus too
        }
        let mut a = self.actions.borrow_mut();
        a.get_mut((n as usize).checked_sub(1)?)?.take()
    }
}
