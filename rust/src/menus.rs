//! What the dock's right-click menus offer, and what a touchpad corner can run.

use std::path::Path;
use std::rc::Rc;

use serde_json::{json, Map, Value};
use windows::core::{PCWSTR, PWSTR};
use windows::Win32::Foundation::BOOL;
use windows::Win32::System::Power::{SetThreadExecutionState, ES_CONTINUOUS, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED};
use windows::Win32::System::Shutdown::LockWorkStation;
use windows::Win32::UI::Controls::Dialogs::*;
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::WindowsAndMessaging::SwitchToThisWindow;

use crate::apps::Group;
use crate::config::{autostart_blocked, config_path, APPS_FOLDER};
use crate::dock::{Dock, T_REFOCUS, T_SOON};
use crate::groups::cut;
use crate::log;
use crate::menu::Menu;
use crate::sysinfo::shown_net;
use crate::usage::format_bytes;
use crate::win::*;

const SHOW_DESKTOP: &str = "shell:::{3080F90D-D7AD-11D9-BD98-0000947B0257}";
const EXPLORER: &str = r"shell:AppsFolder\Microsoft.Windows.Explorer";
/// Marks a built-in action among the things a touchpad corner can open.
pub const ACTION: &str = "glassdock:";
pub const CORNERS: [&str; 4] = ["top-left", "top-right", "bottom-left", "bottom-right"];
/// Built-in actions a touchpad corner can run: (id, menu label).
const ACTIONS: [(&str, &str); 10] = [
    ("play-pause", "Play / pause"),
    ("next-track", "Next track"),
    ("previous-track", "Previous track"),
    ("mute", "Mute / unmute"),
    ("screenshot", "Screenshot (snip)"),
    ("lock", "Lock the PC"),
    ("clipboard", "Clipboard history"),
    ("task-view", "Task View"),
    ("last-app", "Jump to the last app"),
    ("close-window", "Close the window in front"),
];

/// Text for a menu, where a single & marks a shortcut letter.
fn plain(s: &str) -> String {
    s.replace('&', "&&")
}

/// The app ID in "shell:AppsFolder\<app id>".
pub fn app_id(target: &str) -> Option<&str> {
    let n = APPS_FOLDER.len();
    target.get(..n).filter(|p| p.eq_ignore_ascii_case(APPS_FOLDER)).map(|_| &target[n..])
}

fn settings(page: &'static str) -> impl FnOnce(&Dock) + 'static {
    move |_| {
        shell_open(page, None);
    }
}

fn edit_settings(_: &Dock) {
    shell_open("notepad.exe", Some(&format!("\"{}\"", config_path().display())));
}

impl Dock {
    /// Show a menu above the dock and run what's picked.
    pub fn popup(&self, menu: Menu) {
        let (x, _) = cursor_pos();
        let y = self.by.get() - (8.0 * self.s()) as i32;
        self.menu_open.set(true);
        self.preview().hide();
        *self.hover.borrow_mut() = None;
        self.set_click_focus(false);
        self.request_render();
        let mut prev = foreground();
        if prev == 0 || self.is_own(prev) {
            // a right-click on an app icon already took focus from it
            prev = if self.click_fg.get() != 0 { self.click_fg.get() } else { self.last_fg.get() };
        }
        let helper = self.helper.get();
        set_foreground(helper);
        let action = menu.run(helper, x, y);
        self.menu_open.set(false);
        // run the choice while the menu still has focus: that's what lets a window you picked, or an app or settings page it
        // opens, come to the front
        let launched = LAST_LAUNCH.get();
        if let Some(run) = action {
            run(self);
        }
        let fg = foreground();
        if (fg == 0 || fg == helper) && is_window(prev) && !self.is_own(prev) {
            if LAST_LAUNCH.get() != launched {
                self.click_fg.set(prev); // keep focus until the new window takes it (give_back_focus after 10 s)
                set_timer(self.hwnd.get(), T_REFOCUS, 10_000);
            } else {
                set_foreground(prev);
            }
        }
        self.request_render();
    }

    pub fn app_menu(&self, g: &Rc<Group>) -> Menu {
        let m = Menu::new();
        let wins: Vec<Wnd> = g.wins().into_iter().filter(|&h| is_window(h)).collect();
        if wins.len() > 1 {
            for &h in wins.iter().take(15) {
                let t = Some(window_text(h)).filter(|t| !t.is_empty()).unwrap_or_else(|| g.name());
                let t = if t.chars().count() > 60 { cut(&t, 60) + "…" } else { t };
                m.item(&plain(&t), move |d| d.activate(h));
            }
            m.sep();
        }
        let (one, two) = (g.clone(), g.clone());
        m.item(if wins.is_empty() { "Open" } else { "New window" }, move |d| d.launch(&one));
        if g.pinned() {
            m.item("Unpin from dock", move |d| d.unpin(&two.key));
        } else {
            m.item("Pin to dock", move |d| d.pin(&two));
        }
        if !wins.is_empty() {
            m.sep();
            m.item(if wins.len() == 1 { "Close window" } else { "Close all windows" }, move |_| wins.into_iter().for_each(close_window));
        }
        m
    }

    pub fn status_menu(&self) -> Menu {
        let m = Menu::new();
        m.item("Network && internet settings", settings("ms-settings:network"));
        m.item("Wi-Fi networks", settings("ms-availablenetworks:"));
        m.item("Bluetooth && devices", settings("ms-settings:bluetooth"));
        m.sep();
        m.item("Sound settings", settings("ms-settings:sound"));
        m.item("Volume mixer", settings("ms-settings:apps-volume"));
        m.item("Mute / unmute", |_| press_keys(&[VK_VOLUME_MUTE.0 as u8]));
        m.sep();
        m.item("Power && battery", settings("ms-settings:batterysaver"));
        m.item("Quick settings", |_| press_keys(&[VK_WIN, b'A']));
        m.sep();
        let used = m.sub("Data used per network");
        let rows = self.usage.summary();
        if rows.is_empty() {
            used.add("Nothing counted yet", false, false, |_| {});
        } else {
            let since = self.usage.since();
            let line = |name: &str, today: u64, month: u64, all: u64| {
                format!("{name}:  today {}  ·  this month {}  ·  since {since}: {}", format_bytes(today), format_bytes(month), format_bytes(all))
            };
            let sum = |f: fn(&crate::usage::Row) -> u64| rows.iter().map(f).sum::<u64>();
            used.item(&line("All networks", sum(|r| r.today), sum(|r| r.month), sum(|r| r.all)), |_| {});
            used.add("(Windows keeps only the last 59 days; older use isn’t recorded anywhere)", false, false, |_| {});
            used.sep();
            for r in &rows {
                used.item(&line(&plain(&shown_net(&r.net)), r.today, r.month, r.all), |_| {});
            }
        }
        m.sep();
        let speed = self.cfg.flag("show_speed");
        self.switch(&m, "Show internet speed", "show_speed", true);
        self.switch(&m, "Speed in Mbps (bits)", "speed_bits", speed);
        self.switch(&m, "Show CPU and memory use", "show_cpu_ram", true);
        m.item("Task Manager", settings("taskmgr.exe"));
        m
    }

    pub fn clock_menu(&self) -> Menu {
        let m = Menu::new();
        m.item("Calendar && notifications", |_| press_keys(&[VK_WIN, b'N']));
        m.item("Adjust date and time", settings("ms-settings:dateandtime"));
        m.item("Notification settings", settings("ms-settings:notifications"));
        m.sep();
        m.item("Show desktop", |_| press_keys(&[VK_WIN, b'D']));
        m
    }

    /// A menu item that switches a setting on and off.
    fn switch(&self, m: &Menu, text: &str, key: &'static str, enabled: bool) {
        m.add(text, self.cfg.flag(key), enabled, move |d| d.toggle(key));
    }

    /// A menu item that sets a setting to one of several values.
    fn choice(&self, m: &Menu, text: &str, key: &'static str, value: Value) {
        let now = self.cfg.get(key);
        let on = now == value || matches!((now.as_f64(), value.as_f64()), (Some(a), Some(b)) if a == b);
        m.check(text, on, move |d| d.set_opt(key, value));
    }

    pub fn dock_menu(&self) -> Menu {
        let m = Menu::new();
        m.item("Task Manager", settings("taskmgr.exe"));
        m.item("Windows Settings", settings("ms-settings:"));
        m.item("Show desktop", |_| press_keys(&[VK_WIN, b'D']));
        m.item("Show hidden tray icons", |d| d.open_tray());
        m.sep();
        let size = m.sub("Icon size");
        for (label, v) in [("Small", 24), ("Medium", 30), ("Large", 36), ("Extra large", 44)] {
            self.choice(&size, label, "icon_size", json!(v));
        }
        let look = m.sub("Appearance");
        for (label, v) in [("Follow Windows", "auto"), ("Dark glass", "dark"), ("Light glass", "light")] {
            self.choice(&look, label, "theme", json!(v));
        }
        look.sep();
        self.switch(&look, "Frosted glass (less see-through)", "frosted", true);
        look.sep();
        let live = self.live_glass();
        for (label, v) in [("Corners: subtle", 8), ("Corners: rounded", 13), ("Corners: Mac-like", 18), ("Corners: pill", 99)] {
            let on = live && self.cfg.num("corner_radius") == v as f32;
            look.add(label, on, live, move |d| d.set_opt("corner_radius", json!(v)));
        }
        self.corners_menu(&m.sub("Touchpad corners"));
        let b = m.sub("Buttons");
        self.switch(&b, "Search", "show_search", true);
        self.switch(&b, "Task View", "show_taskview", true);
        self.switch(&b, "Battery percentage", "show_battery_percent", true);
        self.switch(&b, "Internet speed", "show_speed", true);
        self.switch(&b, "Internet speed in Mbps (bits)", "speed_bits", self.cfg.flag("show_speed"));
        self.switch(&b, "CPU and memory use", "show_cpu_ram", true);
        self.switch(&b, "Date under the time", "show_date", true);
        self.switch(&b, "Settings button (the gear)", "show_settings_button", true);
        self.switch(&m, "Magnify icons on hover", "magnify", true);
        self.switch(&m, "Show app names on hover", "labels", true);
        self.switch(&m, "Window previews on hover", "previews", true);
        self.switch(&m, "Auto-hide when a window needs the space", "autohide", true);
        self.switch(&m, "Keep windows above the dock (rearranges desktop icons)", "reserve_space", !self.cfg.flag("autohide"));
        self.switch(&m, "Hide the Windows taskbar", "hide_windows_taskbar", true);
        let auto = self.cfg.flag("start_with_windows") && !autostart_blocked(); // what Windows will really do
        m.check("Start with Windows", auto, move |d| d.set_start_with_windows(!auto));
        m.item("Edit settings file…", edit_settings);
        m.sep();
        m.item("Restart dock", |d| d.restart());
        m.item("Quit dock (bring back the taskbar)", |d| d.quit(false));
        m
    }

    /// Keep the PC and the screen from going to sleep while the dock runs (like PowerToys Awake). Not saved: it ends when you
    /// switch it off, quit or restart the dock.
    pub fn set_keep_awake(&self, on: bool) {
        self.keep_awake.set(on);
        let what = if on { ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED } else { ES_CONTINUOUS };
        unsafe { SetThreadExecutionState(what) };
        log!("keep awake {}", if on { "on" } else { "off" });
    }

    // ---------------------------------------------------------------------------------------- touchpad corners

    fn settings_map(&self, key: &str) -> Map<String, Value> {
        match self.cfg.get(key) {
            Value::Object(m) => m,
            _ => Map::new(),
        }
    }

    /// What a corner opens on one tap, two taps and so on.
    pub fn corner_actions(&self, corner: &str) -> Vec<Option<String>> {
        let text = |v: &Value| v.as_str().filter(|s| !s.is_empty()).map(String::from);
        match self.settings_map("touchpad_corners").get(corner) {
            Some(Value::Array(a)) => a.iter().map(text).collect(),
            Some(v) => text(v).map(|t| vec![Some(t)]).unwrap_or_default(),
            None => Vec::new(),
        }
    }

    pub fn corner_hold(&self, corner: &str) -> Option<String> {
        self.settings_map("touchpad_holds").get(corner).and_then(Value::as_str).filter(|s| !s.is_empty()).map(String::from)
    }

    /// `taps` 1, 2 or 3: stored as a plain value for one action, or a list [one, two, three taps] for more. `taps` 0: press
    /// and hold, kept apart in `touchpad_holds`.
    fn set_corner(&self, corner: &str, taps: usize, target: Option<String>) {
        if taps == 0 {
            let mut holds = self.settings_map("touchpad_holds");
            match target {
                Some(t) => holds.insert(corner.into(), json!(t)),
                None => holds.shift_remove(corner),
            };
            return self.set_opt("touchpad_holds", Value::Object(holds));
        }
        let mut acts = self.corner_actions(corner);
        if acts.len() < taps {
            acts.resize(taps, None);
        }
        acts[taps - 1] = target;
        while acts.last().is_some_and(Option::is_none) {
            acts.pop();
        }
        let mut corners = self.settings_map("touchpad_corners");
        match acts.len() {
            0 => corners.shift_remove(corner),
            1 => corners.insert(corner.into(), json!(acts[0])),
            _ => corners.insert(corner.into(), json!(acts)),
        };
        self.set_opt("touchpad_corners", Value::Object(corners));
    }

    /// The dock app with this app ID.
    pub fn group_with_id(&self, id: &str) -> Option<Rc<Group>> {
        let id = id.to_lowercase();
        self.group_list().into_iter().find(|g| {
            g.aumid.borrow().to_lowercase() == id || g.key.split_once(':').map(|k| k.1).unwrap_or(&g.key).to_lowercase() == id
        })
    }

    /// A short name for what a touchpad corner opens: an app, "Show desktop", a shortcut's name...
    fn describe_target(&self, target: Option<&str>) -> String {
        let Some(target) = target.filter(|t| !t.is_empty()) else { return "nothing".into() };
        if target == SHOW_DESKTOP {
            return "Show desktop".into();
        }
        if let Some(a) = target.strip_prefix(ACTION) {
            return ACTIONS.iter().find(|(id, _)| *id == a).map(|(_, l)| *l).unwrap_or(a).into();
        }
        if let Some(id) = app_id(target) {
            if let Some(g) = self.group_with_id(id) {
                return g.name();
            }
            let apps = self.start_apps.lock().unwrap_or_else(|e| e.into_inner());
            if let Some((name, _)) = apps.iter().find(|(_, i)| i.eq_ignore_ascii_case(id)) {
                return name.clone();
            }
            if id.eq_ignore_ascii_case("Microsoft.Windows.Explorer") {
                return "File Explorer".into();
            }
            return id.split(['!', '_']).next().unwrap_or(id).into();
        }
        Path::new(target).file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_else(|| target.into())
    }

    /// The app you were using when you opened the menu: its name, and what to open for it.
    fn front_app(&self) -> Option<(String, String)> {
        let h = if self.click_fg.get() != 0 { self.click_fg.get() } else { self.last_fg.get() };
        let g = self.group_list().into_iter().find(|g| g.has(h))?;
        let id = g.aumid.borrow().clone();
        let target = if id.is_empty() { Some(g.pin_text("path")).filter(|p| !p.is_empty()).unwrap_or_else(|| g.exe.borrow().clone()) } else { format!("{APPS_FOLDER}{id}") };
        (!target.is_empty()).then(|| (g.name(), target))
    }

    fn corners_menu(&self, m: &Menu) {
        self.refresh_start_apps();
        let front = self.front_app();
        for corner in CORNERS {
            let acts = self.corner_actions(corner);
            let title = corner.replace('-', " ");
            let cm = m.sub(&(title[..1].to_uppercase() + &title[1..]));
            for (taps, label) in [(1, "One tap"), (2, "Two taps"), (3, "Three taps"), (0, "Press and hold")] {
                let cur = if taps == 0 {
                    cm.sep();
                    self.corner_hold(corner)
                } else {
                    acts.get(taps - 1).cloned().flatten()
                };
                let sub = cm.sub(&format!("{label}: {}", plain(&self.describe_target(cur.as_deref()))));
                self.target_menu(&sub, corner, taps, cur.as_deref(), front.as_ref());
            }
        }
        m.sep();
        let slides = self.cfg.flag("touchpad_edge_swipes");
        self.switch(m, "Slide along the top edge for volume, the bottom edge for brightness", "touchpad_edge_swipes", true);
        let sp = m.sub("Slide speed");
        for (label, v) in [("Slow", "slow"), ("Normal", "normal"), ("Fast", "fast")] {
            sp.add(label, self.cfg.text("touchpad_slide_speed") == v, slides, move |d| d.set_opt("touchpad_slide_speed", json!(v)));
        }
        self.switch(m, "Reverse slide direction (sliding left turns it up)", "touchpad_slide_reverse", slides);
        m.sep();
        m.item("Websites and other targets: edit settings file…", edit_settings);
    }

    /// What one corner gesture runs: one, two or three taps (`taps` 1 to 3), or press and hold (`taps` 0).
    fn target_menu(&self, m: &Menu, corner: &'static str, taps: usize, cur: Option<&str>, front: Option<&(String, String)>) {
        let set = |m: &Menu, text: &str, target: Option<String>| {
            let on = cur.map(str::to_lowercase) == target.as_deref().map(str::to_lowercase);
            m.check(text, on, move |d| d.set_corner(corner, taps, target));
        };
        if let Some((name, target)) = front {
            set(m, &format!("The app in front: {}", plain(name)), Some(target.clone()));
        }
        set(m, "Show desktop", Some(SHOW_DESKTOP.into()));
        set(m, "File Explorer", Some(EXPLORER.into()));
        set(m, "Nothing", None);
        m.sep();
        if let Some(c) = cur {
            let listed = c == SHOW_DESKTOP || c == EXPLORER || c.starts_with(ACTION) || front.is_some_and(|f| f.1 == c);
            if !listed {
                m.check(&plain(&self.describe_target(cur)), true, |_| {}); // set earlier: a file, an app...
            }
        }
        let am = m.sub("An action");
        for (id, label) in ACTIONS {
            set(&am, label, Some(format!("{ACTION}{id}")));
        }
        // every Start menu app, grouped by first letter, like All apps in Start
        let pm = m.sub("An app");
        let apps = self.start_apps.lock().unwrap_or_else(|e| e.into_inner());
        if apps.is_empty() {
            pm.add("Loading the app list…", false, false, |_| {});
        }
        let letter = |name: &str| name.chars().next().map(|c| c.to_ascii_uppercase()).filter(char::is_ascii_uppercase).unwrap_or('#');
        for l in std::iter::once('#').chain('A'..='Z') {
            let mut here = apps.iter().filter(|(n, _)| letter(n) == l).peekable();
            if here.peek().is_some() {
                let lm = pm.sub(&l.to_string());
                for (name, id) in here {
                    set(&lm, &plain(name), Some(format!("{APPS_FOLDER}{id}")));
                }
            }
        }
        m.item("A program or shortcut file…", move |d| d.choose_corner_file(corner, taps));
    }

    /// Windows' Open dialog: pick any program, shortcut or file for a corner.
    fn choose_corner_file(&self, corner: &str, taps: usize) {
        let how = ["press and hold", "one tap", "two taps", "three taps"][taps];
        if let Some(path) = pick_file(&format!("Choose what {}, {how} opens", corner.replace('-', " "))) {
            log!("touchpad {corner}, {how}: set to {path}");
            self.set_corner(corner, taps, Some(path));
        }
    }

    /// Run one of the built-in ACTIONS.
    pub fn run_action(&self, id: &str) {
        match id {
            "play-pause" => press_keys(&[VK_MEDIA_PLAY_PAUSE.0 as u8]),
            "next-track" => press_keys(&[VK_MEDIA_NEXT_TRACK.0 as u8]),
            "previous-track" => press_keys(&[VK_MEDIA_PREV_TRACK.0 as u8]),
            "mute" => {
                press_keys(&[VK_VOLUME_MUTE.0 as u8]);
                set_timer(self.hwnd.get(), T_SOON, 150);
            }
            "screenshot" => press_keys(&[VK_WIN, VK_SHIFT.0 as u8, b'S']),
            // (Windows ignores a sent Win+L)
            "lock" => unsafe {
                let _ = LockWorkStation();
            },
            "clipboard" => press_keys(&[VK_WIN, b'V']),
            "task-view" => press_keys(&[VK_WIN, VK_TAB.0 as u8]),
            "last-app" => self.switch_to_last(),
            "close-window" => {
                let fg = foreground();
                let root = if fg != 0 { root_owner(fg) } else { 0 };
                // never the desktop, the dock or the Windows taskbar
                let shell = ["Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"];
                if root != 0 && !self.is_own(root) && !shell.contains(&class_name(root).as_str()) {
                    close_window(root);
                }
            }
            _ => log!("unknown corner action: {id}"),
        }
    }
}

/// Windows' standard Open dialog for one existing file. A shortcut comes back as the .lnk itself (not what it points to), so
/// its own settings (arguments, profile, start folder) still apply.
fn pick_file(title: &str) -> Option<String> {
    let kinds = wide("Programs and shortcuts\0*.lnk;*.exe;*.url;*.bat;*.cmd;*.appref-ms\0All files\0*.*\0");
    let (t, start) = (wide(title), wide(&format!(r"{}\Desktop", std::env::var("USERPROFILE").unwrap_or_default())));
    let mut path = [0u16; 1024];
    let mut o = OPENFILENAMEW {
        lStructSize: std::mem::size_of::<OPENFILENAMEW>() as u32,
        lpstrFilter: PCWSTR(kinds.as_ptr()),
        nFilterIndex: 1,
        lpstrFile: PWSTR(path.as_mut_ptr()),
        nMaxFile: path.len() as u32,
        lpstrInitialDir: PCWSTR(start.as_ptr()),
        lpstrTitle: PCWSTR(t.as_ptr()),
        Flags: OFN_EXPLORER | OFN_NODEREFERENCELINKS | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR,
        ..Default::default()
    };
    let title = title.to_string();
    std::thread::spawn(move || bring_dialog_forward(&title));
    let ok = unsafe { GetOpenFileNameW(&mut o) }.as_bool();
    ok.then(|| from_wide(&path)).filter(|p| !p.is_empty())
}

/// The dock never takes focus, so Windows opens the dialog behind your windows, at the screen's corner. Centre it and bring
/// it to the front as soon as it exists.
fn bring_dialog_forward(title: &str) {
    for _ in 0..150 {
        let h = find_window("#32770", Some(title));
        if h == 0 || !is_visible(h) {
            std::thread::sleep(std::time::Duration::from_millis(20));
            continue;
        }
        let (r, (m, _)) = (window_rect(h), primary_monitor());
        let x = m.left + ((m.right - m.left - (r.right - r.left)) / 2).max(0);
        let y = m.top + ((m.bottom - m.top - (r.bottom - r.top)) / 2 - 40).max(0);
        set_pos(h, 0, x, y, 0, 0, NOSIZE | NOZORDER);
        send_empty_input();
        set_foreground(h);
        if foreground() != h {
            hold_right_alt(true);
            set_foreground(h);
            hold_right_alt(false);
        }
        if foreground() != h {
            unsafe { SwitchToThisWindow(hw(h), BOOL(1)) };
        }
        return;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn app_ids() {
        assert_eq!(app_id(r"shell:AppsFolder\MSEdge"), Some("MSEdge"));
        assert_eq!(app_id(r"SHELL:appsfolder\a!b"), Some("a!b"));
        assert_eq!(app_id(r"C:\x.exe"), None);
        assert_eq!(app_id("é"), None);
    }
}
