//! The Windows calls the dock uses, wrapped so the rest of the code can stay ordinary Rust. Window handles travel as
//! plain numbers (`Wnd`, 0 = none), as they do in the Python version.

use std::ffi::c_void;
use std::sync::OnceLock;
use std::time::{SystemTime, UNIX_EPOCH};

use windows::core::{w, Interface, PCWSTR, PWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Dwm::*;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::Security::*;
use windows::Win32::Storage::Packaging::Appx::GetApplicationUserModelId;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Registry::*;
use windows::Win32::System::Threading::*;
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::Shell::PropertiesSystem::*;
use windows::Win32::UI::Shell::*;
use windows::Win32::UI::WindowsAndMessaging::*;

pub type Wnd = isize;

#[inline]
pub fn hw(h: Wnd) -> HWND {
    HWND(h as *mut c_void)
}

#[inline]
pub fn wnd(h: HWND) -> Wnd {
    h.0 as isize
}

/// UTF-16 with the closing zero Windows expects.
pub fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

pub fn from_wide(b: &[u16]) -> String {
    let n = b.iter().position(|&c| c == 0).unwrap_or(b.len());
    String::from_utf16_lossy(&b[..n])
}

/// Seconds since 1970 (wall clock), as Python's time.time().
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

pub fn my_pid() -> u32 {
    std::process::id()
}

// ------------------------------------------------------------------------------------------------ windows

pub fn class_name(h: Wnd) -> String {
    let mut b = [0u16; 256];
    let n = unsafe { GetClassNameW(hw(h), &mut b) };
    String::from_utf16_lossy(&b[..n.max(0) as usize])
}

pub fn text_len(h: Wnd) -> i32 {
    unsafe { GetWindowTextLengthW(hw(h)) }
}

pub fn window_text(h: Wnd) -> String {
    let n = text_len(h);
    if n <= 0 {
        return String::new();
    }
    let mut b = vec![0u16; n as usize + 2];
    let n = unsafe { GetWindowTextW(hw(h), &mut b) };
    String::from_utf16_lossy(&b[..n.max(0) as usize])
}

pub fn window_rect(h: Wnd) -> RECT {
    let mut r = RECT::default();
    unsafe {
        let _ = GetWindowRect(hw(h), &mut r);
    }
    r
}

pub fn cursor_pos() -> (i32, i32) {
    let mut p = POINT::default();
    unsafe {
        let _ = GetCursorPos(&mut p);
    }
    (p.x, p.y)
}

pub fn foreground() -> Wnd {
    wnd(unsafe { GetForegroundWindow() })
}

pub fn set_foreground(h: Wnd) -> bool {
    unsafe { SetForegroundWindow(hw(h)).as_bool() }
}

pub fn is_window(h: Wnd) -> bool {
    h != 0 && unsafe { IsWindow(hw(h)).as_bool() }
}

pub fn is_visible(h: Wnd) -> bool {
    unsafe { IsWindowVisible(hw(h)).as_bool() }
}

pub fn is_iconic(h: Wnd) -> bool {
    unsafe { IsIconic(hw(h)).as_bool() }
}

pub fn is_zoomed(h: Wnd) -> bool {
    unsafe { IsZoomed(hw(h)).as_bool() }
}

pub fn ex_style(h: Wnd) -> u32 {
    unsafe { GetWindowLongPtrW(hw(h), GWL_EXSTYLE) as u32 }
}

pub fn style(h: Wnd) -> u32 {
    unsafe { GetWindowLongPtrW(hw(h), GWL_STYLE) as u32 }
}

pub fn owner(h: Wnd) -> Wnd {
    unsafe { GetWindow(hw(h), GW_OWNER) }.map(wnd).unwrap_or(0)
}

/// The window's outermost owner (a dialog's main window), or the window itself.
pub fn root_owner(h: Wnd) -> Wnd {
    if h == 0 {
        return 0;
    }
    let r = wnd(unsafe { GetAncestor(hw(h), GA_ROOTOWNER) });
    if r != 0 {
        r
    } else {
        h
    }
}

pub fn window_pid(h: Wnd) -> u32 {
    let mut pid = 0;
    unsafe { GetWindowThreadProcessId(hw(h), Some(&mut pid)) };
    pid
}

pub fn find_window(class: &str, title: Option<&str>) -> Wnd {
    let c = wide(class);
    let t = title.map(wide);
    let tp = t.as_ref().map(|t| PCWSTR(t.as_ptr())).unwrap_or(PCWSTR::null());
    unsafe { FindWindowW(PCWSTR(c.as_ptr()), tp) }.map(wnd).unwrap_or(0)
}

pub fn find_window_ex(parent: Wnd, after: Wnd, class: &str) -> Wnd {
    let c = wide(class);
    unsafe { FindWindowExW(hw(parent), hw(after), PCWSTR(c.as_ptr()), PCWSTR::null()) }.map(wnd).unwrap_or(0)
}

pub fn show(h: Wnd, how: SHOW_WINDOW_CMD) {
    unsafe {
        let _ = ShowWindow(hw(h), how);
    }
}

pub const TOPMOST: Wnd = -1;
pub const NOTOPMOST: Wnd = -2;
pub const NOZORDER: u32 = 0x4;
pub const NOSIZE: u32 = 0x1;
pub const NOMOVE: u32 = 0x2;
pub const NOACTIVATE: u32 = 0x10;
pub const SHOWWINDOW: u32 = 0x40;

pub fn set_pos(h: Wnd, after: Wnd, x: i32, y: i32, w: i32, hh: i32, flags: u32) {
    unsafe {
        let _ = SetWindowPos(hw(h), hw(after), x, y, w, hh, SET_WINDOW_POS_FLAGS(flags));
    }
}

pub fn post(h: Wnd, msg: u32, wp: usize, lp: isize) -> bool {
    unsafe { PostMessageW(hw(h), msg, WPARAM(wp), LPARAM(lp)).is_ok() }
}

pub fn set_timer(h: Wnd, id: usize, ms: u32) {
    unsafe {
        SetTimer(hw(h), id, ms, None);
    }
}

pub fn kill_timer(h: Wnd, id: usize) {
    unsafe {
        let _ = KillTimer(hw(h), id);
    }
}

pub fn dwm_set(h: Wnd, attr: i32, value: u32) {
    unsafe {
        let _ = DwmSetWindowAttribute(hw(h), DWMWINDOWATTRIBUTE(attr), &value as *const u32 as *const c_void, 4);
    }
}

/// Hidden by Windows itself: on another desktop, or a suspended Store app.
pub fn is_cloaked(h: Wnd) -> bool {
    let mut v = 0u32;
    unsafe { DwmGetWindowAttribute(hw(h), DWMWA_CLOAKED, &mut v as *mut u32 as *mut c_void, 4).is_ok() && v != 0 }
}

/// The window's visible frame, without the invisible resize border.
pub fn frame_bounds(h: Wnd) -> RECT {
    let mut r = RECT::default();
    let ok = unsafe {
        DwmGetWindowAttribute(hw(h), DWMWA_EXTENDED_FRAME_BOUNDS, &mut r as *mut RECT as *mut c_void, std::mem::size_of::<RECT>() as u32)
    };
    if ok.is_ok() {
        r
    } else {
        window_rect(h)
    }
}

pub fn set_noactivate(h: Wnd, on: bool) {
    unsafe {
        let ex = GetWindowLongPtrW(hw(h), GWL_EXSTYLE);
        let bit = WS_EX_NOACTIVATE.0 as isize;
        SetWindowLongPtrW(hw(h), GWL_EXSTYLE, if on { ex | bit } else { ex & !bit });
    }
}

/// Close a window the way its own X button does (SC_CLOSE); some apps ignore a bare WM_CLOSE from outside.
pub fn close_window(h: Wnd) {
    if !post(h, WM_SYSCOMMAND, SC_CLOSE as usize, 0) {
        post(h, WM_CLOSE, 0, 0);
    }
}

pub fn minimize(h: Wnd) {
    post(h, WM_SYSCOMMAND, SC_MINIMIZE as usize, 0);
}

pub fn primary_monitor() -> (RECT, f32) {
    unsafe {
        let m = MonitorFromPoint(POINT::default(), MONITOR_DEFAULTTOPRIMARY);
        let mut mi = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        let _ = GetMonitorInfoW(m, &mut mi);
        let (mut dx, mut dy) = (0, 0);
        let dpi = if GetDpiForMonitor(m, MDT_EFFECTIVE_DPI, &mut dx, &mut dy).is_ok() && dx > 0 { dx } else { 96 };
        (mi.rcMonitor, dpi as f32 / 96.0)
    }
}

// ------------------------------------------------------------------------------------------------ keys and mouse

pub const VK_WIN: u8 = 0x5B;

fn key(vk: u8, up: bool, extended: bool) {
    let mut f = KEYBD_EVENT_FLAGS(0);
    if up {
        f |= KEYEVENTF_KEYUP;
    }
    if extended {
        f |= KEYEVENTF_EXTENDEDKEY;
    }
    unsafe { keybd_event(vk, 0, f, 0) }
}

pub fn press_keys(vks: &[u8]) {
    for &vk in vks {
        key(vk, false, vk == VK_WIN);
    }
    for &vk in vks.iter().rev() {
        key(vk, true, vk == VK_WIN);
    }
}

/// The right Alt key (extended), held or released: the older way to get Windows' permission to switch windows.
pub fn hold_right_alt(down: bool) {
    key(VK_MENU.0 as u8, !down, true);
}

/// A mouse event with no movement and no buttons. Windows lets the app that sent the last input change the foreground
/// window, so this gives the dock that permission without anything reaching another app.
pub fn send_empty_input() {
    unsafe { mouse_event(MOUSE_EVENT_FLAGS(0), 0, 0, 0, 0) }
}

pub fn key_down(vk: i32) -> bool {
    unsafe { GetAsyncKeyState(vk) as u16 & 0x8000 != 0 }
}

/// The text on the clipboard.
pub fn clipboard_text() -> Option<String> {
    use windows::Win32::System::DataExchange::{CloseClipboard, GetClipboardData, OpenClipboard};
    use windows::Win32::System::Memory::{GlobalLock, GlobalSize, GlobalUnlock};
    unsafe {
        OpenClipboard(HWND::default()).ok()?;
        let text = GetClipboardData(13).ok().and_then(|h| {
            // (13: Unicode text)
            let m = HGLOBAL(h.0);
            let p = GlobalLock(m) as *const u16;
            let text = (!p.is_null()).then(|| from_wide(std::slice::from_raw_parts(p, GlobalSize(m) / 2)));
            let _ = GlobalUnlock(m);
            text
        });
        let _ = CloseClipboard();
        text
    }
}

/// Milliseconds since the last mouse, touchpad or key input.
pub fn idle_ms() -> u32 {
    let mut i = LASTINPUTINFO { cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32, dwTime: 0 };
    unsafe {
        if !GetLastInputInfo(&mut i).as_bool() {
            return 0;
        }
        windows::Win32::System::SystemInformation::GetTickCount().wrapping_sub(i.dwTime)
    }
}

/// Held now, or pressed since the last call.
pub fn key_pressed(vk: i32) -> bool {
    unsafe { GetAsyncKeyState(vk) as u16 & 0x8001 != 0 }
}

// ------------------------------------------------------------------------------------------------ processes

pub fn process_path(pid: u32) -> String {
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else { return String::new() };
        let mut b = [0u16; 1024];
        let mut n = b.len() as u32;
        let ok = QueryFullProcessImageNameW(h, PROCESS_NAME_WIN32, PWSTR(b.as_mut_ptr()), &mut n).is_ok();
        let _ = CloseHandle(h);
        if ok {
            String::from_utf16_lossy(&b[..n as usize])
        } else {
            String::new()
        }
    }
}

pub fn process_aumid(pid: u32) -> String {
    unsafe {
        let Ok(h) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else { return String::new() };
        let mut b = [0u16; 512];
        let mut n = b.len() as u32;
        let ok = GetApplicationUserModelId(h, &mut n, PWSTR(b.as_mut_ptr())).is_ok();
        let _ = CloseHandle(h);
        if ok {
            from_wide(&b)
        } else {
            String::new()
        }
    }
}

/// A process's integrity level (0x2000 = normal, 0x3000 = admin), or None if Windows won't say.
fn integrity(process: HANDLE) -> Option<u32> {
    unsafe {
        let mut token = HANDLE::default();
        OpenProcessToken(process, TOKEN_QUERY, &mut token).ok()?;
        let mut b = [0u64; 16]; // aligned room for TOKEN_MANDATORY_LABEL and its SID
        let mut n = 0;
        let ok = GetTokenInformation(token, TokenIntegrityLevel, Some(b.as_mut_ptr() as *mut c_void), 128, &mut n).is_ok();
        let _ = CloseHandle(token);
        if !ok {
            return None;
        }
        let sid = (*(b.as_ptr() as *const TOKEN_MANDATORY_LABEL)).Label.Sid;
        let count = *GetSidSubAuthorityCount(sid) as u32;
        Some(*GetSidSubAuthority(sid, count - 1))
    }
}

/// True for an admin window such as Task Manager: Windows drops keystrokes the dock sends while it's in front.
pub fn runs_above_us(h: Wnd) -> bool {
    static OWN: OnceLock<u32> = OnceLock::new();
    let own = *OWN.get_or_init(|| integrity(unsafe { GetCurrentProcess() }).unwrap_or(0x2000));
    let pid = if h != 0 { window_pid(h) } else { 0 };
    if pid == 0 {
        return false;
    }
    unsafe {
        let Ok(p) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else { return true };
        let r = integrity(p);
        let _ = CloseHandle(p);
        r.map(|r| r > own).unwrap_or(true)
    }
}

// ------------------------------------------------------------------------------------------------ the shell

pub const PKEY_FILE_DESCRIPTION: PROPERTYKEY =
    PROPERTYKEY { fmtid: windows::core::GUID::from_u128(0x0CEF7D53_FA64_11D1_A203_0000F81FEDEE), pid: 3 };
pub const PKEY_APP_ID: PROPERTYKEY =
    PROPERTYKEY { fmtid: windows::core::GUID::from_u128(0x9F4C2855_9F79_4B39_A8D0_E1D42DE1D5F3), pid: 5 };

fn store_text(store: &IPropertyStore, key: &PROPERTYKEY) -> String {
    unsafe {
        match store.GetValue(key) {
            Ok(v) if !v.is_empty() => v.to_string(),
            _ => String::new(),
        }
    }
}

pub fn window_aumid(h: Wnd) -> String {
    unsafe { SHGetPropertyStoreForWindow::<_, IPropertyStore>(hw(h)) }.map(|s| store_text(&s, &PKEY_APP_ID)).unwrap_or_default()
}

pub fn file_property(path: &str, key: &PROPERTYKEY) -> String {
    let p = wide(path);
    unsafe { SHGetPropertyStoreFromParsingName::<_, _, IPropertyStore>(PCWSTR(p.as_ptr()), None, GPS_DEFAULT) }
        .map(|s| store_text(&s, key))
        .unwrap_or_default()
}

pub fn shell_item<T: Interface>(name: &str) -> Option<T> {
    let n = wide(name);
    unsafe { SHCreateItemFromParsingName::<_, _, T>(PCWSTR(n.as_ptr()), None) }.ok()
}

pub fn shell_item_exists(name: &str) -> bool {
    shell_item::<IShellItem>(name).is_some()
}

pub fn item_name(item: &IShellItem, kind: SIGDN) -> String {
    unsafe {
        match item.GetDisplayName(kind) {
            Ok(p) => {
                let s = p.to_string().unwrap_or_default();
                CoTaskMemFree(Some(p.0 as *const c_void));
                s
            }
            Err(_) => String::new(),
        }
    }
}

pub fn shell_display_name(name: &str) -> String {
    shell_item::<IShellItem>(name).map(|i| item_name(&i, SIGDN_NORMALDISPLAY)).unwrap_or_default()
}

thread_local! {
    /// When shell_open last started something.
    pub static LAST_LAUNCH: std::cell::Cell<f64> = const { std::cell::Cell::new(0.0) };
}

/// Open an app, file, folder, settings page or website, as Explorer would.
pub fn shell_open(target: &str, args: Option<&str>) -> bool {
    let t = wide(target);
    let a = args.filter(|a| !a.is_empty()).map(wide);
    LAST_LAUNCH.set(now());
    let r = unsafe {
        // if the dock has focus (it takes it while you click an app), let whatever starts come to the front
        let _ = AllowSetForegroundWindow(ASFW_ANY);
        ShellExecuteW(
            HWND::default(),
            PCWSTR::null(),
            PCWSTR(t.as_ptr()),
            a.as_ref().map(|a| PCWSTR(a.as_ptr())).unwrap_or(PCWSTR::null()),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        )
    };
    if r.0 as isize > 32 {
        return true;
    }
    match std::process::Command::new("explorer.exe").arg(target).spawn() {
        Ok(_) => true,
        Err(e) => {
            crate::log!("launch failed {target} {e}");
            false
        }
    }
}

// ------------------------------------------------------------------------------------------------ the registry (HKCU)

pub fn reg_bytes(key: &str, value: &str) -> Option<Vec<u8>> {
    let (k, v) = (wide(key), wide(value));
    unsafe {
        let mut n = 0u32;
        let ask = |data: Option<*mut c_void>, n: &mut u32| {
            RegGetValueW(HKEY_CURRENT_USER, PCWSTR(k.as_ptr()), PCWSTR(v.as_ptr()), RRF_RT_ANY, None, data, Some(n))
        };
        if ask(None, &mut n).is_err() {
            return None;
        }
        let mut b = vec![0u8; n as usize];
        if ask(Some(b.as_mut_ptr() as *mut c_void), &mut n).is_err() {
            return None;
        }
        b.truncate(n as usize);
        Some(b)
    }
}

pub fn reg_dword(key: &str, value: &str) -> Option<u32> {
    let b = reg_bytes(key, value)?;
    Some(u32::from_le_bytes(b.get(..4)?.try_into().ok()?))
}

pub fn reg_set(key: &str, value: &str, kind: REG_VALUE_TYPE, data: &[u8]) -> bool {
    let (k, v) = (wide(key), wide(value));
    unsafe {
        RegSetKeyValueW(HKEY_CURRENT_USER, PCWSTR(k.as_ptr()), PCWSTR(v.as_ptr()), kind.0, Some(data.as_ptr() as *const c_void), data.len() as u32)
            .is_ok()
    }
}

pub fn reg_set_text(key: &str, value: &str, text: &str) -> bool {
    let b: Vec<u8> = wide(text).iter().flat_map(|c| c.to_le_bytes()).collect();
    reg_set(key, value, REG_SZ, &b)
}

pub fn reg_delete(key: &str, value: &str) {
    let (k, v) = (wide(key), wide(value));
    unsafe {
        let _ = RegDeleteKeyValueW(HKEY_CURRENT_USER, PCWSTR(k.as_ptr()), PCWSTR(v.as_ptr()));
    }
}

/// Tell every open app that Windows' colours changed. It waits on every top-level window, so it runs on a thread.
pub fn announce_colors() {
    std::thread::spawn(|| unsafe {
        let area = w!("ImmersiveColorSet");
        let mut res = 0usize;
        SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, WPARAM(0), LPARAM(area.0 as isize), SMTO_ABORTIFHUNG, 200, Some(&mut res));
    });
}
