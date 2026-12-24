//! Clicks, focus and switching windows. Windows guards which app may come to the front, so this is the delicate part;
//! every step here was learned from the Python version (see HANDOFF.md, decisions 11 to 13).

use std::rc::Rc;

use windows::Win32::Foundation::BOOL;
use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::apps::{clear_topmost_over, Group};
use crate::config::APPS_FOLDER;
use crate::dock::*;
use crate::groups::cut;
use crate::win::*;
use crate::{debug, log};

/// The desktop and Windows' own pop-ups (Start, Search, Quick Settings, menus): never a reason to hide the dock.
pub fn is_shell_surface(h: Wnd) -> bool {
    [
        "Progman",
        "WorkerW",
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "Windows.UI.Core.CoreWindow",
        "XamlExplorerHostIslandWindow",
        "TopLevelWindowForOverflowXamlIsland",
        "NotifyIconOverflowWindow",
        "Xaml_WindowedPopupClass",
        "#32768",
        "ControlCenterWindow",
    ]
    .contains(&class_name(h).as_str())
}

/// Windows' hidden-icons popup, when it's open.
fn tray_popup() -> Wnd {
    ["TopLevelWindowForOverflowXamlIsland", "NotifyIconOverflowWindow"]
        .into_iter()
        .map(|c| find_window(c, None))
        .find(|&h| h != 0 && is_visible(h) && !is_cloaked(h))
        .unwrap_or(0)
}

impl Dock {
    pub fn launch(&self, g: &Rc<Group>) {
        let (path, pin_id) = (g.pin_text("path"), g.pin_text("aumid"));
        let id = if pin_id.is_empty() { g.aumid.borrow().clone() } else { pin_id };
        let exe = g.exe.borrow().clone();
        let ok = if !path.is_empty() {
            shell_open(&path, Some(&g.pin_text("args")))
        } else if !id.is_empty() {
            shell_open(&format!("{APPS_FOLDER}{id}"), None)
        } else {
            !exe.is_empty() && shell_open(&exe, None)
        };
        if ok {
            g.launched.set(now());
            self.start_anim();
        }
        // the dock keeps focus until the new window takes it, as the Windows taskbar does; if nothing shows up, hand it back
        // after a while
        set_timer(self.hwnd.get(), T_REFOCUS, if ok { 10_000 } else { 100 });
    }

    // ---------------------------------------------------------------------------------------- focus

    /// Whether a click on this item makes the dock the active window for a moment. Windows only lets the active app bring
    /// another window to the front, so clicks on app icons do, as on the Windows taskbar: the app you click then comes
    /// forward even over admin windows (Task Manager) and Windows' own panels. The exception is the single window of the
    /// app you're in, which the click minimizes; Windows then activates the next window by itself. Other buttons leave your
    /// window active, so Start, the clock and the rest keep toggling normally. While an admin window is in front, though,
    /// Windows drops the keystrokes those buttons send, so then they take focus too.
    pub fn click_takes_focus(&self, it: Option<&Item>) -> bool {
        let Some(it) = it else { return false };
        let fg = foreground();
        let root = if fg != 0 && !self.is_own(fg) { root_owner(fg) } else { 0 };
        if let Some(g) = &it.group {
            let wins: Vec<Wnd> = g.wins().into_iter().filter(|&h| is_window(h)).collect();
            return !(wins.len() == 1 && wins[0] == root && !is_iconic(root));
        }
        matches!(it.kind, Kind::Start | Kind::Search | Kind::TaskView | Kind::Clock | Kind::Tray)
            && root != 0
            && !is_shell_surface(root)
            && runs_above_us(root)
    }

    /// Windows decides whether a click activates a window from the window's style, before the window hears of the click.
    /// Without WS_EX_NOACTIVATE every click on the dock would take focus from your window, even one the dock then declines,
    /// leaving no window active. So it's off only over items that take focus.
    pub fn set_click_focus(&self, take: bool) {
        if self.click_focus.replace(take) != take {
            set_noactivate(self.hwnd.get(), !take);
        }
    }

    /// Note which window you were in when a click is about to take focus from it.
    pub fn note_click_from(&self) {
        let fg = foreground(); // usually none by now: Windows has already taken focus off your window
        if fg != 0 && !self.is_own(fg) {
            self.click_fg.set(root_owner(fg));
        } else if fg == 0 {
            self.click_fg.set(self.last_fg.get());
        }
    }

    pub fn on_mouse_activate(&self) -> isize {
        self.note_click_from();
        let take = self.click_focus.get();
        let from = self.click_fg.get();
        debug!(
            "click on the dock: {}; you were in {}",
            if take { "taking focus" } else { "leaving focus" },
            if from != 0 { cut(&window_text(from), 30) } else { "none".into() }
        );
        if take {
            MA_ACTIVATED
        } else {
            MA_NOT_ACTIVATED
        }
    }

    /// If the dock still holds focus (after a drag, a cancelled click, a launch that never opened a window, or a Windows panel
    /// that closed and handed focus back to the dock), pass it to the window you were using, or the next one along, or else
    /// the desktop. `skip`: a window that's going away.
    pub fn give_back_focus(&self, skip: Wnd) {
        let fg = foreground();
        if (fg != 0 && !self.is_own(fg)) || self.menu_open.get() || self.pressing.get() || self.pending_activate.get() != 0 {
            return;
        }
        let task: Vec<Wnd> = self.groups.borrow().iter().flat_map(|g| g.wins()).collect();
        let mut order = vec![self.click_fg.get()];
        order.extend(self.mru.borrow().iter());
        for h in order {
            if h != 0 && h != skip && task.contains(&h) && is_window(h) && is_visible(h) && !is_iconic(h) && !is_cloaked(h) {
                let ok = set_foreground(h);
                debug!("focus handed back to {h:x} ({}): {ok}", cut(&window_text(h), 30));
                return;
            }
        }
        let desk = wnd(unsafe { GetShellWindow() });
        if desk != 0 {
            let ok = set_foreground(desk);
            debug!("focus handed back to the desktop: {ok}");
        }
    }

    // ---------------------------------------------------------------------------------------- switching

    /// Bring a window to the front. A minimized window comes back the way it was: maximized if it was maximized, otherwise at
    /// its normal size.
    pub fn activate(&self, h: Wnd) {
        let fg0 = foreground();
        let from = if fg0 != 0 { class_name(fg0) } else { String::new() };
        if from == "Windows.UI.Core.CoreWindow" && self.dismissing.get() != h {
            // Start or Search is open: Windows lets nothing come forward over it. Close it, then switch.
            self.dismissing.set(h);
            press_keys(&[0x1B]); // Escape
            self.pending_activate.set(h);
            self.pending_since.set(now());
            set_timer(self.hwnd.get(), T_ACTIVATE, 40);
            return;
        }
        self.dismissing.set(0);
        let minimized = is_iconic(h);
        unsafe {
            let _ = AllowSetForegroundWindow(window_pid(h));
            if minimized {
                let mut p = WINDOWPLACEMENT { length: std::mem::size_of::<WINDOWPLACEMENT>() as u32, ..Default::default() };
                let max = GetWindowPlacement(hw(h), &mut p).is_ok() && p.flags.0 & WPF_RESTORETOMAXIMIZED.0 != 0;
                // SW_SHOWMAXIMIZED can't be undone by a second restore (SW_RESTORE on a maximized window shrinks it)
                if !ShowWindowAsync(hw(h), if max { SW_SHOWMAXIMIZED } else { SW_RESTORE }).as_bool() {
                    // some windows (e.g. Task Manager) refuse that from other apps but accept the same request their own
                    // title bar sends; it restores to how it was, maximized or not
                    post(h, WM_SYSCOMMAND, SC_RESTORE as usize, 0);
                }
            }
        }
        if !set_foreground(h) || foreground() != h {
            // Windows' focus-stealing lock: only the app that sent the last input may change the foreground. After a click on
            // an app icon that's the dock, so the switch above just works. Other routes (the last-app shortcut, menus) send an
            // empty input event first, which gives that permission without any key reaching your apps.
            send_empty_input();
            set_foreground(h);
        }
        if foreground() != h {
            // Older fallback, which does send keys: hold Alt during the switch. The Alt-up lands in the new window without
            // its matching Alt-down, so no menu opens there.
            debug!("activate: falling back to the Alt key for {h:x}");
            hold_right_alt(true);
            set_foreground(h);
            hold_right_alt(false);
        }
        if foreground() != h && !set_foreground(h) {
            let fg = foreground();
            unsafe {
                let theirs = if fg != 0 { GetWindowThreadProcessId(hw(fg), None) } else { 0 };
                let mine = GetCurrentThreadId();
                if theirs != 0 && theirs != mine {
                    let _ = AttachThreadInput(mine, theirs, BOOL(1));
                    set_foreground(h);
                    let _ = AttachThreadInput(mine, theirs, BOOL(0));
                }
                // last resort for windows that are already open (it would restore a minimized one at the wrong size)
                if !minimized && foreground() != h {
                    SwitchToThisWindow(hw(h), BOOL(1));
                }
            }
            let fg = foreground();
            if fg != h && !minimized {
                log!("activate: {h:x} not in front; foreground is {}", if fg != 0 { class_name(fg) } else { "none".into() });
            }
        }
        debug!("activate {h:x} ({}) from {from}: in front now: {}", cut(&window_text(h), 30), foreground() == h);
        self.last_fg.set(h);
        self.flashing.borrow_mut().remove(&h);
        self.update_active(true);
        if self.cfg.flag("fix_stuck_on_top") {
            // a moment later, so a minimized window has come back to its real size first
            self.on_top_check.set(h);
            set_timer(self.hwnd.get(), T_ON_TOP, 350);
        }
    }

    pub fn fix_stuck_on_top(&self) {
        let h = self.on_top_check.replace(0);
        let own = self.own.borrow().clone();
        for f in clear_topmost_over(h, &own) {
            log!(
                "activate: \"{}\" was always-on-top over \"{}\"; turned that off",
                cut(&window_text(f), 40),
                cut(&window_text(h), 40)
            );
        }
    }

    fn click_app(&self, g: &Rc<Group>) {
        let wins: Vec<Wnd> = g.wins().into_iter().filter(|&h| is_window(h)).collect();
        debug!("click on {}: windows {wins:x?}, foreground {:x}, last {:x}", g.name(), foreground(), self.last_fg.get());
        let Some(&first) = wins.first() else { return self.launch(g) };
        let mut fg = foreground();
        if fg == 0 || self.is_own(fg) {
            fg = self.last_fg.get();
        }
        let fg = root_owner(fg);
        if !wins.contains(&fg) || is_iconic(fg) {
            self.activate(first);
        } else if wins.len() > 1 {
            self.activate(wins[wins.len() - 1]); // cycle through the app's windows
        } else {
            minimize(fg);
            self.last_fg.set(0);
            *self.active.borrow_mut() = None;
            self.request_render();
            // normally the dock didn't take focus for this click and Windows activates the next window by itself
            self.give_back_focus(fg);
        }
    }

    /// Straight to the last *app* you used (another window of the current app doesn't count).
    pub fn switch_to_last(&self) {
        let fg = foreground();
        let cur = if fg != 0 && !self.is_own(fg) { root_owner(fg) } else { self.last_fg.get() };
        let groups = self.group_list();
        let group_of = |h: Wnd| groups.iter().find(|g| g.has(h));
        let here = group_of(cur);
        let mut order = self.mru.borrow().clone();
        order.extend(groups.iter().flat_map(|g| g.wins()));
        let target = order.into_iter().find(|&h| {
            h != cur
                && is_window(h)
                && match (group_of(h), here) {
                    (Some(g), Some(c)) => !Rc::ptr_eq(g, c),
                    (Some(_), None) => true,
                    _ => false,
                }
        });
        let Some(h) = target else { return };
        let fade = self.cfg.flag("switch_animation") && is_window(cur) && !is_iconic(cur) && is_visible(cur);
        if fade {
            self.switcher().go(self, cur, h);
        } else {
            self.activate(h);
        }
    }

    // ---------------------------------------------------------------------------------------- buttons

    pub fn click(&self, it: &Rc<Item>) {
        match it.kind {
            Kind::Start => press_keys(&[VK_WIN]),
            Kind::Search => press_keys(&[VK_WIN, b'S']),
            Kind::TaskView => press_keys(&[VK_WIN, 0x09]),
            Kind::App => {
                if let Some(g) = &it.group {
                    self.click_app(g);
                }
            }
            Kind::Tray => self.open_tray(),
            Kind::Settings => self.popup(self.dock_menu()),
            Kind::Status => {
                if self.hover_load.get() {
                    self.panel().hide();
                    shell_open("taskmgr.exe", None);
                } else if self.panel().visible.get() {
                    self.panel().hide();
                } else {
                    self.panel().show(self, it);
                }
            }
            // calendar and notifications open at the right edge. Windows reuses this panel and keeps wherever it was last
            // placed, so pin it to the right every time
            Kind::Clock => self.open_flyout(it, b'N', "Windows.UI.Core.CoreWindow", Some("Notification Center"), true),
            Kind::Sep => {}
        }
    }

    /// Open a Windows panel (Quick Settings with Win+A, calendar and notifications with Win+N) and place it just above the
    /// dock: centred on the clicked item, or against the right edge of the screen.
    pub fn open_flyout(&self, it: &Rc<Item>, key: u8, class: &'static str, title: Option<&'static str>, right: bool) {
        *self.flyout.borrow_mut() = Some(Flyout { item: it.clone(), class, title, since: now(), right });
        if key == b'N' {
            self.preplace_notifications();
        }
        press_keys(&[VK_WIN, key]);
        set_timer(self.hwnd.get(), T_FLYOUT, 15);
    }

    /// Windows opens its calendar and notifications panel wherever it was last put, at its last size. Size and place it for the
    /// space above the dock while it's still closed (resizing an open panel closes it), so it opens in the right spot with
    /// nothing cut off at the top.
    fn preplace_notifications(&self) {
        let h = find_window("Windows.UI.Core.CoreWindow", Some("Notification Center"));
        if h == 0 || (is_visible(h) && !is_cloaked(h)) {
            return;
        }
        let (m, r) = (self.mon.get(), window_rect(h));
        let w = r.right - r.left;
        let bottom = ((m.bottom - self.margin.get() - self.body_h.get()) as f32 - 12.0 * self.s()) as i32;
        if w > 0 && (r.left, r.top, r.right, r.bottom) != (m.right - w, m.top, m.right, bottom) {
            set_pos(h, 0, m.right - w, m.top, w, bottom - m.top, NOACTIVATE | NOZORDER);
        }
    }

    pub fn on_flyout_timer(&self) {
        let f = self.flyout.borrow().as_ref().map(|f| (f.item.clone(), f.class, f.title, f.since, f.right));
        let Some((it, class, title, since, right)) = f else { return kill_timer(self.hwnd.get(), T_FLYOUT) };
        let fg = foreground();
        if fg != 0 && class_name(fg) == class && title.is_none_or(|t| window_text(fg) == t) {
            kill_timer(self.hwnd.get(), T_FLYOUT);
            let (r, m) = (window_rect(fg), self.mon.get());
            let (w, h) = (r.right - r.left, r.bottom - r.top);
            let x = if right {
                m.right - w
            } else {
                let cx = (self.win_x.get() + self.side_pad.get()) as f32 + it.centre();
                (cx - w as f32 / 2.0).min((m.right - w) as f32).max(m.left as f32) as i32
            };
            // the panel sits at the window's bottom
            let bottom = (m.bottom - self.margin.get() - self.body_h.get()) as f32 - 12.0 * self.s();
            set_pos(fg, 0, x, (bottom - h as f32) as i32, 0, 0, NOSIZE | NOACTIVATE | NOZORDER);
        } else if now() - since > 1.5 {
            kill_timer(self.hwnd.get(), T_FLYOUT);
        }
    }

    // ---------------------------------------------------------------------------------------- hidden icons

    /// Open Windows' hidden-icons popup without ever showing the taskbar: Win+B focuses the (still hidden) tray, then Enter
    /// opens the popup. Enter is only sent once the tray really has focus, so it can't land in the app you were using.
    pub fn open_tray(&self) {
        self.tray_prev.set(self.last_fg.get());
        self.tray_popup.set(0);
        self.tray_step.set(TrayStep::Focus);
        self.tray_since.set(now());
        press_keys(&[VK_WIN, b'B']);
        set_timer(self.hwnd.get(), T_TRAY, 15);
    }

    /// The hidden-icons popup is open: move it above our ^ button.
    fn adopt_tray_popup(&self, popup: Wnd) {
        self.tray_popup.set(popup);
        let Some(it) = self.items().into_iter().find(|i| i.kind == Kind::Tray) else { return };
        let (r, m, s) = (window_rect(popup), self.mon.get(), self.s());
        let (w, h) = ((r.right - r.left) as f32, (r.bottom - r.top) as f32);
        let cx = (self.win_x.get() + self.side_pad.get()) as f32 + it.centre();
        let x = (cx - w / 2.0).min(m.right as f32 - w - 8.0 * s).max(m.left as f32 + 8.0 * s);
        let y = (m.bottom - self.margin.get() - self.body_h.get()) as f32 - 10.0 * s - h;
        set_pos(popup, 0, x as i32, y as i32, 0, 0, NOSIZE | NOACTIVATE | NOZORDER);
    }

    pub fn on_tray_timer(&self) {
        let fg = foreground();
        let class = if fg != 0 { class_name(fg) } else { String::new() };
        let waited = now() - self.tray_since.get();
        let popup = tray_popup();
        match self.tray_step.get() {
            TrayStep::Focus => {
                if class == "Shell_TrayWnd" {
                    press_keys(&[0x0D]); // Enter
                    self.tray_step.set(TrayStep::Open);
                    self.tray_since.set(now());
                } else if waited > 0.8 {
                    self.tray_step.set(TrayStep::Done); // the tray never got focus: send nothing
                }
            }
            TrayStep::Open => {
                if popup != 0 {
                    self.adopt_tray_popup(popup);
                    self.tray_step.set(TrayStep::Shown);
                    set_timer(self.hwnd.get(), T_TRAY, 200);
                } else if waited > 1.2 {
                    self.tray_step.set(TrayStep::Done);
                }
            }
            TrayStep::Shown => {
                if popup != 0 {
                    if popup != self.tray_popup.get() {
                        self.adopt_tray_popup(popup);
                    }
                    return;
                }
                if ["TopLevelWindowForOverflowXamlIsland", "NotifyIconOverflowWindow", "Xaml_WindowedPopupClass", "#32768"].contains(&class.as_str()) {
                    return; // e.g. a tray icon's right-click menu is open
                }
                self.tray_step.set(TrayStep::Done);
            }
            TrayStep::Done => {}
        }
        if self.tray_step.get() == TrayStep::Done {
            kill_timer(self.hwnd.get(), T_TRAY);
            self.taskbar.enforce();
            // the hidden tray may still hold keyboard focus: hand it back to the app you were using
            let fg = foreground();
            if fg != 0 && ["Shell_TrayWnd", "Shell_SecondaryTrayWnd"].contains(&class_name(fg).as_str()) {
                let prev = self.tray_prev.get();
                if is_window(prev) {
                    self.activate(prev);
                }
            }
        }
    }
}
