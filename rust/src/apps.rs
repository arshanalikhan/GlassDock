//! Which windows belong on a taskbar, and which app each one is.

use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::rc::Rc;

use windows::Win32::Foundation::{BOOL, HWND, LPARAM};
use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
use windows::Win32::UI::Shell::{BHID_EnumItems, IEnumShellItems, IShellItem, SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::config::{Pin, APPS_FOLDER};
use crate::gfx::Img;
use crate::log;
use crate::win::*;

const SKIP_CLASSES: [&str; 14] = [
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "Windows.UI.Core.CoreWindow",
    "XamlExplorerHostIslandWindow",
    "ApplicationManager_ImmersiveShellWindow",
    "Shell_InputSwitchTopLevelWindow",
    "EdgeUiInputTopWndClass",
    "ForegroundStaging",
    "MultitaskingViewFrame",
    "Internet Explorer_Hidden",
];

pub fn is_task_window(h: Wnd, own: &HashSet<Wnd>) -> bool {
    if own.contains(&h) || !is_visible(h) || window_pid(h) == my_pid() {
        return false; // (the dock's own dialogs, such as the Open dialog, aren't apps)
    }
    let ex = ex_style(h);
    if ex & WS_EX_APPWINDOW.0 == 0 && (ex & (WS_EX_TOOLWINDOW.0 | WS_EX_NOACTIVATE.0) != 0 || owner(h) != 0) {
        return false;
    }
    text_len(h) > 0 && !is_cloaked(h) && !SKIP_CLASSES.contains(&class_name(h).as_str())
}

/// Every window that belongs on a taskbar, front to back.
pub fn task_windows(own: &HashSet<Wnd>) -> Vec<Wnd> {
    unsafe extern "system" fn each(h: HWND, l: LPARAM) -> BOOL {
        (*(l.0 as *mut Vec<Wnd>)).push(wnd(h));
        true.into()
    }
    let mut all: Vec<Wnd> = Vec::with_capacity(400);
    unsafe {
        let _ = EnumWindows(Some(each), LPARAM(&mut all as *mut _ as isize));
    }
    all.retain(|&h| is_task_window(h, own));
    all
}

/// Another app's window that is stuck "always on top" hides whatever the dock brings forward: the app becomes active
/// but stays behind it. Turn that off on any such window covering `h` (a third of either window or more), put `h` on
/// top, and return the windows changed. GlassDock's own windows are never touched.
pub fn clear_topmost_over(h: Wnd, own: &HashSet<Wnd>) -> Vec<Wnd> {
    if !is_window(h) || is_iconic(h) {
        return Vec::new();
    }
    let t = window_rect(h);
    let me = window_pid(h);
    let mut fixed = Vec::new();
    for o in task_windows(own) {
        if o == h || is_iconic(o) || ex_style(o) & WS_EX_TOPMOST.0 == 0 || window_pid(o) == me {
            continue;
        }
        let r = window_rect(o);
        let w = (r.right.min(t.right) - r.left.max(t.left)).max(0) as i64;
        let hh = (r.bottom.min(t.bottom) - r.top.max(t.top)).max(0) as i64;
        let area = |r: &windows::Win32::Foundation::RECT| (r.right - r.left) as i64 * (r.bottom - r.top) as i64;
        let small = area(&r).min(area(&t));
        if small > 0 && w * hh * 3 >= small {
            set_pos(o, NOTOPMOST, 0, 0, 0, 0, NOMOVE | NOSIZE | NOACTIVATE);
            fixed.push(o);
        }
    }
    if !fixed.is_empty() {
        set_pos(h, 0, 0, 0, 0, 0, NOMOVE | NOSIZE | NOACTIVATE); // to the top, not topmost
    }
    fixed
}

#[derive(Clone)]
pub struct WinInfo {
    pub hwnd: Wnd,
    pub exe: String,
    pub aumid: String,
    pub key: String,
    /// False while Windows can't say yet what the window is.
    pub complete: bool,
    pub born: f64,
}

impl WinInfo {
    pub fn new(h: Wnd) -> WinInfo {
        let class = class_name(h);
        let pid = window_pid(h);
        let mut exe = process_path(pid);
        let mut aumid = window_aumid(h);
        let mut complete = !exe.is_empty();
        if class == "ApplicationFrameWindow" {
            // a Store app's frame: the app itself is the window inside
            let child = find_window_ex(h, 0, "Windows.UI.Core.CoreWindow");
            if child != 0 {
                let p = window_pid(child);
                let path = process_path(p);
                if !path.is_empty() {
                    exe = path;
                }
                if aumid.is_empty() {
                    aumid = process_aumid(p);
                }
            } else if aumid.is_empty() {
                complete = false;
            }
        }
        if aumid.is_empty() {
            aumid = process_aumid(pid);
        }
        let key = [&aumid, &exe, &class].into_iter().find(|s| !s.is_empty()).map(|s| s.to_lowercase()).unwrap_or_default();
        WinInfo { hwnd: h, exe, aumid, key, complete, born: now() }
    }
}

/// One app on the dock: a pin, running windows, or both.
pub struct Group {
    pub key: String,
    pub pin: RefCell<Option<Pin>>,
    pub windows: RefCell<Vec<Wnd>>,
    pub aumid: RefCell<String>,
    pub exe: RefCell<String>,
    pub name: RefCell<String>,
    pub icon: RefCell<Option<Rc<Img>>>,
    /// When it was clicked to start, while it's still starting (the icon bounces); 0 otherwise.
    pub launched: Cell<f64>,
}

impl Group {
    pub fn new(key: &str) -> Rc<Group> {
        Rc::new(Group {
            key: key.into(),
            pin: RefCell::new(None),
            windows: RefCell::default(),
            aumid: RefCell::default(),
            exe: RefCell::default(),
            name: RefCell::default(),
            icon: RefCell::new(None),
            launched: Cell::new(0.0),
        })
    }

    pub fn wins(&self) -> Vec<Wnd> {
        self.windows.borrow().clone()
    }

    pub fn has(&self, h: Wnd) -> bool {
        self.windows.borrow().contains(&h)
    }

    pub fn name(&self) -> String {
        self.name.borrow().clone()
    }

    pub fn pinned(&self) -> bool {
        self.pin.borrow().is_some()
    }

    pub fn pin_text(&self, key: &str) -> String {
        self.pin.borrow().as_ref().map(|p| p.get(key).to_string()).unwrap_or_default()
    }
}

/// True when a window's program is the pinned one. Also matches apps that keep a small launcher next to versioned
/// folders (Gemini\Gemini.exe starts Gemini\app-1.2\Gemini.exe). Both lower case.
pub fn same_app_exe(pin: &str, win: &str) -> bool {
    if pin.is_empty() || win.is_empty() {
        return false;
    }
    if pin == win {
        return true;
    }
    match (pin.rsplit_once('\\'), win.rsplit_once('\\')) {
        (Some((pd, pn)), Some((wd, wn))) => pn == wn && wd.strip_prefix(pd).is_some_and(|r| r.starts_with('\\')),
        _ => false,
    }
}

fn base_name(path: &str) -> &str {
    path.rsplit('\\').next().unwrap_or(path)
}

/// Windows processes that only show windows for something else, such as sihost.exe, which puts up system message boxes.
/// Their name means nothing to people, so such a window is shown by its own title and icon, as the taskbar does.
pub fn is_host_exe(exe: &str) -> bool {
    !exe.is_empty() && ["sihost.exe", "dllhost.exe", "rundll32.exe"].contains(&base_name(exe).to_lowercase().as_str())
}

pub fn app_name(aumid: &str, exe: &str, h: Option<Wnd>) -> String {
    let title = || h.map(window_text).unwrap_or_default();
    if is_host_exe(exe) && aumid.is_empty() {
        let t = title();
        return if t.is_empty() { "Windows message".into() } else { t };
    }
    if !aumid.is_empty() {
        let n = shell_display_name(&format!("{APPS_FOLDER}{aumid}"));
        if !n.is_empty() && !n.contains('\\') && !n.contains('!') {
            return n;
        }
    }
    if !exe.is_empty() {
        let d = file_property(exe, &PKEY_FILE_DESCRIPTION).trim().to_string();
        if !d.is_empty() {
            return d;
        }
        let stem = base_name(exe).rsplit_once('.').map(|(s, _)| s).unwrap_or(base_name(exe)).to_lowercase();
        let mut c = stem.chars();
        return c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default();
    }
    if h.is_some() {
        title()
    } else {
        "App".into()
    }
}

/// Every app in the Start menu's All apps list, Store apps included: (name, app ID), sorted by name. It takes a moment, so
/// call it off the UI thread.
pub fn start_menu_apps() -> Vec<(String, String)> {
    let list = || -> Option<Vec<(String, String)>> {
        let folder: IShellItem = shell_item("shell:AppsFolder")?;
        let mut out: Vec<(String, String)> = Vec::new();
        let mut seen = HashSet::new();
        unsafe {
            let e: IEnumShellItems = folder.BindToHandler(None, &BHID_EnumItems).ok()?;
            loop {
                let mut batch = [const { None }; 32];
                let mut n = 0;
                let _ = e.Next(&mut batch, Some(&mut n));
                if n == 0 {
                    break;
                }
                for item in batch.into_iter().flatten() {
                    let name = item_name(&item, SIGDN_NORMALDISPLAY).trim().to_string();
                    let id = item_name(&item, SIGDN_PARENTRELATIVEPARSING).trim().to_string();
                    let (ln, li) = (name.to_lowercase(), id.to_lowercase());
                    let uninstaller = ln.split(|c: char| !c.is_alphanumeric()).any(|w| w.starts_with("uninstall"));
                    if name.is_empty() || id.is_empty() || li.starts_with("http://") || li.starts_with("https://") || uninstaller {
                        continue;
                    }
                    if seen.insert(ln) {
                        out.push((name, id));
                    }
                }
            }
        }
        out.sort_by_key(|(n, _)| n.to_lowercase());
        Some(out)
    };
    unsafe {
        let com = CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok();
        let r = list();
        if com {
            CoUninitialize();
        }
        r.unwrap_or_else(|| {
            log!("could not list Start menu apps");
            Vec::new()
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn launcher_next_to_versioned_folder() {
        assert!(same_app_exe(r"c:\a\gemini.exe", r"c:\a\app-1.2\gemini.exe"));
        assert!(!same_app_exe(r"c:\a\gemini.exe", r"c:\ab\gemini.exe"));
        assert!(!same_app_exe("", r"c:\a\x.exe"));
    }
}
