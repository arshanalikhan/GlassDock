//! The dock: its window, layout, timers and messages. Everything runs on one thread. Windows can call back into the dock
//! while the dock is calling Windows, so state lives in cells and no borrow is held across such a call.

use std::cell::{Cell, OnceCell, RefCell};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;
use std::sync::atomic::{AtomicPtr, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};
use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Gdi::{BeginPaint, EndPaint, FillRect, GetStockObject, BLACK_BRUSH, HBRUSH, PAINTSTRUCT};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Accessibility::{SetWinEventHook, HWINEVENTHOOK};
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::Shell::*;
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::apps::{Group, WinInfo};
use crate::config::{autostart_blocked, config_path, modified, set_autostart, unblock_autostart, Config, Pin};
use crate::gfx::{font, measure, sample_luma, Face, Img, Surface};
use crate::glass::{set_blur, set_menu_theme, Backdrop, Composition};
use crate::panel::QuickPanel;
use crate::preview::Preview;
use crate::switcher::SwitchOverlay;
use crate::sysinfo::{Net, SysInfo};
use crate::taskbar::TaskbarControl;
use crate::theme::Theme;
use crate::logfile::debugging;
use crate::touchpad::TouchpadTaps;
use crate::usage::DataUsage;
use crate::win::*;
use crate::{debug, icons, log};

pub const CLS_BODY: &str = "GlassDockBody";
pub const CLS_MAIN: &str = "GlassDockMain";
pub const CLS_PREVIEW: &str = "GlassDockPreview";
pub const CLS_HELPER: &str = "GlassDockHelper";
pub const CLS_PANEL: &str = "GlassDockPanel";

pub const T_ANIM: usize = 1;
pub const T_TICK: usize = 2;
pub const T_REFRESH: usize = 3;
pub const T_AUTOHIDE: usize = 4;
pub const T_PREV_SHOW: usize = 5;
pub const T_PREV_HIDE: usize = 6;
pub const T_TRAY: usize = 7;
pub const T_FLYOUT: usize = 8;
pub const T_SOON: usize = 9;
pub const T_PANEL: usize = 10;
pub const T_SWITCH: usize = 11;
pub const T_SEARCH: usize = 12;
pub const T_ACTIVATE: usize = 13;
pub const T_REFOCUS: usize = 14;
pub const T_HOTKEY: usize = 15;
pub const T_TAPS: usize = 16;
/// Closes the brightness connection a while after the last bottom-edge swipe.
pub const T_EDGE: usize = 17;
/// A finger held still in a touchpad corner.
pub const T_HOLD: usize = 18;
/// Looks for a window stuck always-on-top over the app just brought forward.
pub const T_ON_TOP: usize = 19;

pub const WM_APPBAR: u32 = WM_APP + 1;
pub const WM_APP_RENDER: u32 = WM_APP + 2;
pub const WM_APP_HANDOVER: u32 = WM_APP + 3;
pub const WM_APP_STATE: u32 = WM_APP + 4;
/// The brightness reader or the Bluetooth switch has news.
pub const WM_APP_PANEL: u32 = WM_APP + 5;
/// A made-up touchpad finger, while debugging (see TouchpadTaps::pretend).
pub const WM_APP_FINGER: u32 = WM_APP + 6;

/// Seconds an orange "needs attention" mark pulses before it stays steady (and stops redrawing).
pub const FLASH_PULSE: f64 = 5.0;
const HOTKEY_LAST_APP: i32 = 1;
/// The radius Windows uses for its own rounded corners, in effective pixels.
pub const WINDOWS_CORNER: f32 = 8.0;

pub const MA_ACTIVATED: isize = 1;
pub const MA_NOT_ACTIVATED: isize = 3;
pub const WM_POINTERACTIVATE_: u32 = 0x024B;
pub const WM_MOUSELEAVE_: u32 = 0x02A3;

/// Round to whole pixels, halves to the even number, as Python does: both versions lay out alike.
pub fn rnd(v: f32) -> i32 {
    v.round_ties_even() as i32
}

pub fn lo(v: isize) -> i32 {
    (v & 0xFFFF) as u16 as i16 as i32
}

pub fn hi(v: isize) -> i32 {
    ((v >> 16) & 0xFFFF) as u16 as i16 as i32
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Kind {
    Start,
    Search,
    TaskView,
    Sep,
    App,
    Tray,
    Status,
    Clock,
    Settings,
}

impl Kind {
    /// Icons that grow under the mouse.
    pub fn magnifies(self) -> bool {
        matches!(self, Kind::Start | Kind::Search | Kind::TaskView | Kind::App)
    }

    pub fn name(self) -> &'static str {
        match self {
            Kind::Start => "start",
            Kind::Search => "search",
            Kind::TaskView => "taskview",
            Kind::Sep => "sep",
            Kind::App => "app",
            Kind::Tray => "tray",
            Kind::Status => "status",
            Kind::Clock => "clock",
            Kind::Settings => "settings",
        }
    }
}

/// One button on the dock, in the dock's own pixels.
pub struct Item {
    pub kind: Kind,
    pub x: i32,
    pub w: i32,
    pub group: Option<Rc<Group>>,
    pub scale: Cell<f32>,
    pub target: Cell<f32>,
}

impl Item {
    pub fn ident(&self) -> String {
        self.group.as_ref().map(|g| g.key.clone()).unwrap_or_else(|| self.kind.name().into())
    }

    pub fn centre(&self) -> f32 {
        self.x as f32 + self.w as f32 / 2.0
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Part {
    Load,
    Speed,
    Net,
    Volume,
    Battery,
    Percent,
}

/// What the status and clock widths depend on: when it changes, the dock lays itself out again.
#[derive(PartialEq, Clone)]
struct Signature(bool, bool, String, String, [bool; 5]);

pub struct Flyout {
    pub item: Rc<Item>,
    pub class: &'static str,
    pub title: Option<&'static str>,
    pub since: f64,
    pub right: bool,
}

#[derive(Clone, Copy, PartialEq)]
pub enum TrayStep {
    Focus,
    Open,
    Shown,
    Done,
}

pub struct Dock {
    pub cfg: Config,
    hinst: HINSTANCE,
    pub comp: Composition,
    /// The blurred glass, and the see-through window above it that everything is drawn on.
    pub body: Cell<Wnd>,
    pub hwnd: Cell<Wnd>,
    pub helper: Cell<Wnd>,
    glass: OnceCell<Option<Backdrop>>,
    preview: OnceCell<Preview>,
    panel: OnceCell<QuickPanel>,
    switcher: OnceCell<SwitchOverlay>,
    taps: OnceCell<TouchpadTaps>,
    pub own: RefCell<HashSet<Wnd>>,

    theme: RefCell<Rc<Theme>>,
    pub sys: SysInfo,
    pub usage: DataUsage,
    pub taskbar: TaskbarControl,
    /// (name, app ID) of every Start menu app, for the corners menu.
    pub start_apps: Arc<Mutex<Vec<(String, String)>>>,
    pub start_apps_at: Cell<f64>,
    /// Quick Settings' Keep awake tile (not saved).
    pub keep_awake: Cell<bool>,

    pub groups: RefCell<Vec<Rc<Group>>>,
    pub run_order: RefCell<Vec<String>>,
    pub wininfo: RefCell<HashMap<Wnd, WinInfo>>,
    pub last_infos: RefCell<Vec<WinInfo>>,
    pub pin_cache: RefCell<HashMap<String, (String, String)>>,
    pub topmost_seen: RefCell<Option<HashSet<Wnd>>>,
    items: RefCell<Vec<Rc<Item>>>,
    pub glyphs: RefCell<HashMap<Kind, Rc<Img>>>,
    icon_key: Cell<Option<(i32, u32, u32)>>,

    pub hover: RefCell<Option<Rc<Item>>>,
    pub hover_load: Cell<bool>,
    pub press: RefCell<Option<Rc<Item>>>,
    press_xy: Cell<(i32, i32)>,
    pub mouse: Cell<Option<(i32, i32)>>,
    tracking: Cell<bool>,
    pub pressing: Cell<bool>,
    pub dragging: Cell<bool>,
    pub drag_group: RefCell<Option<Rc<Group>>>,
    pub drag_x: Cell<f32>,
    pub drag_dx: Cell<f32>,
    pub drag_remove: Cell<bool>,

    pub surface: RefCell<Option<Surface>>,
    pub pending_render: Cell<bool>,
    anim_on: Cell<bool>,
    /// Window -> when Windows last flashed it; orange on the dock until you switch to it.
    pub flashing: RefCell<HashMap<Wnd, f64>>,
    /// Brightness behind the dock (adaptive glass tint).
    pub luma: Cell<Option<f32>>,

    pub last_fg: Cell<Wnd>,
    /// The window you were using when a click gave the dock focus.
    pub click_fg: Cell<Wnd>,
    pub click_focus: Cell<bool>,
    pub active: RefCell<Option<Rc<Group>>>,
    /// Windows, most recently used first.
    pub mru: RefCell<Vec<Wnd>>,
    pub dismissing: Cell<Wnd>,
    pub pending_activate: Cell<Wnd>,
    pub pending_since: Cell<f64>,
    pub on_top_check: Cell<Wnd>,
    pub flyout: RefCell<Option<Flyout>>,
    pub tray_step: Cell<TrayStep>,
    pub tray_since: Cell<f64>,
    pub tray_prev: Cell<Wnd>,
    pub tray_popup: Cell<Wnd>,
    hotkey_since: Cell<f64>,

    pub fs_hidden: Cell<bool>,
    appbar_fs: Cell<bool>,
    pub hide_offset: Cell<f32>,
    pub hide_target: Cell<f32>,
    hide_since: Cell<f64>,
    /// Sideways slide while Windows Search sits beside the dock.
    pub shift_x: Cell<f32>,
    pub shift_target: Cell<f32>,
    pub menu_open: Cell<bool>,
    tick: Cell<u64>,
    cfg_time: Cell<f64>,
    pub prev_candidate: RefCell<Option<Rc<Group>>>,
    appbar: Cell<bool>,
    appbar_key: Cell<Option<(i32, i32, i32, i32)>>,
    signature: RefCell<Option<Signature>>,
    pub quitting: Cell<bool>,

    pub mon: Cell<RECT>,
    pub scale: Cell<f32>,
    pub win_x: Cell<i32>,
    pub win_y: Cell<i32>,
    pub win_w: Cell<i32>,
    pub win_h: Cell<i32>,
    pub bx: Cell<i32>,
    pub by: Cell<i32>,
    pub body_w: Cell<i32>,
    pub body_h: Cell<i32>,
    pub side_pad: Cell<i32>,
    pub top_extra: Cell<i32>,
    pub margin: Cell<i32>,
    pub radius: Cell<f32>,
    pub icon_px: Cell<f32>,
    pub icon_top: Cell<f32>,

    /// Windows tells us when another window comes to the front (see came_forward).
    foreground_hook: Cell<bool>,
    autohide_ms: Cell<u32>,
    wm_shellhook: u32,
    wm_taskbar_created: u32,
}

static DOCK: AtomicPtr<Dock> = AtomicPtr::new(std::ptr::null_mut());

/// The running dock, once it exists. It is never freed.
pub fn dock() -> Option<&'static Dock> {
    let p = DOCK.load(Ordering::Acquire);
    if p.is_null() {
        None
    } else {
        Some(unsafe { &*p })
    }
}

/// The last whole second the window thread was alive, and what it was doing, for the watchdog.
pub static HEARTBEAT: AtomicU64 = AtomicU64::new(0);
static DOING: AtomicU32 = AtomicU32::new(0);

/// What the window thread did last, for the log.
pub fn doing() -> String {
    let d = DOING.load(Ordering::Relaxed);
    format!("last message 0x{:04x}, timer {}", d & 0xFFFF, d >> 16)
}

/// If the dock's window thread stops responding for 20 s, note what it was doing in the log.
fn start_watchdog() {
    std::thread::spawn(|| {
        let (mut last, mut same) = (0, 0);
        loop {
            std::thread::sleep(std::time::Duration::from_secs(5));
            let hb = HEARTBEAT.load(Ordering::Relaxed);
            same = if hb == last { same + 1 } else { 0 }; // counted in checks, so time asleep doesn't count
            last = hb;
            if same == 4 {
                log!("not responding for 20 s; {}", doing());
            }
        }
    });
}

impl Dock {
    pub fn create(cfg: Config) -> Result<&'static Dock, String> {
        let hinst: HINSTANCE = unsafe { GetModuleHandleW(None) }.map_err(|e| e.to_string())?.into();
        unsafe {
            for name in [CLS_BODY, CLS_MAIN, CLS_PREVIEW, CLS_HELPER, CLS_PANEL] {
                let n = wide(name);
                let wc = WNDCLASSEXW {
                    cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
                    lpfnWndProc: Some(wndproc),
                    hInstance: hinst,
                    hCursor: LoadCursorW(HINSTANCE::default(), IDC_ARROW).unwrap_or_default(),
                    lpszClassName: PCWSTR(n.as_ptr()),
                    ..Default::default()
                };
                RegisterClassExW(&wc);
            }
        }
        let theme = Rc::new(Theme::new(&cfg));
        let d = Box::leak(Box::new(Dock {
            hinst,
            comp: Composition::new(),
            body: Cell::new(0),
            hwnd: Cell::new(0),
            helper: Cell::new(0),
            glass: OnceCell::new(),
            preview: OnceCell::new(),
            panel: OnceCell::new(),
            switcher: OnceCell::new(),
            taps: OnceCell::new(),
            own: RefCell::default(),
            theme: RefCell::new(theme),
            sys: SysInfo::new(),
            usage: DataUsage::load(),
            taskbar: TaskbarControl::default(),
            start_apps: Arc::default(),
            start_apps_at: Cell::new(0.0),
            keep_awake: Cell::new(false),
            groups: RefCell::default(),
            run_order: RefCell::default(),
            wininfo: RefCell::default(),
            last_infos: RefCell::default(),
            pin_cache: RefCell::default(),
            topmost_seen: RefCell::new(None),
            items: RefCell::default(),
            glyphs: RefCell::default(),
            icon_key: Cell::new(None),
            hover: RefCell::new(None),
            hover_load: Cell::new(false),
            press: RefCell::new(None),
            press_xy: Cell::new((0, 0)),
            mouse: Cell::new(None),
            tracking: Cell::new(false),
            pressing: Cell::new(false),
            dragging: Cell::new(false),
            drag_group: RefCell::new(None),
            drag_x: Cell::new(0.0),
            drag_dx: Cell::new(0.0),
            drag_remove: Cell::new(false),
            surface: RefCell::new(None),
            pending_render: Cell::new(false),
            anim_on: Cell::new(false),
            flashing: RefCell::default(),
            luma: Cell::new(None),
            last_fg: Cell::new(0),
            click_fg: Cell::new(0),
            click_focus: Cell::new(false),
            active: RefCell::new(None),
            mru: RefCell::default(),
            dismissing: Cell::new(0),
            pending_activate: Cell::new(0),
            pending_since: Cell::new(0.0),
            on_top_check: Cell::new(0),
            flyout: RefCell::new(None),
            tray_step: Cell::new(TrayStep::Done),
            tray_since: Cell::new(0.0),
            tray_prev: Cell::new(0),
            tray_popup: Cell::new(0),
            hotkey_since: Cell::new(0.0),
            fs_hidden: Cell::new(false),
            appbar_fs: Cell::new(false),
            hide_offset: Cell::new(0.0),
            hide_target: Cell::new(0.0),
            hide_since: Cell::new(0.0),
            shift_x: Cell::new(0.0),
            shift_target: Cell::new(0.0),
            menu_open: Cell::new(false),
            tick: Cell::new(0),
            cfg_time: Cell::new(modified(&config_path())),
            prev_candidate: RefCell::new(None),
            appbar: Cell::new(false),
            appbar_key: Cell::new(None),
            signature: RefCell::new(None),
            quitting: Cell::new(false),
            mon: Cell::new(RECT::default()),
            scale: Cell::new(1.0),
            win_x: Cell::new(0),
            win_y: Cell::new(0),
            win_w: Cell::new(0),
            win_h: Cell::new(0),
            bx: Cell::new(0),
            by: Cell::new(0),
            body_w: Cell::new(0),
            body_h: Cell::new(0),
            side_pad: Cell::new(0),
            top_extra: Cell::new(0),
            margin: Cell::new(0),
            radius: Cell::new(0.0),
            icon_px: Cell::new(0.0),
            icon_top: Cell::new(0.0),
            foreground_hook: Cell::new(false),
            autohide_ms: Cell::new(0),
            wm_shellhook: unsafe { RegisterWindowMessageW(w!("SHELLHOOK")) },
            wm_taskbar_created: unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) },
            cfg,
        }));
        d.usage.import_windows();
        d.refresh_start_apps();

        let (body, glass) = d.make_body("GlassDock", 0);
        d.body.set(body);
        let _ = d.glass.set(glass);
        // WS_EX_NOACTIVATE is switched off while the mouse is over an app icon (see set_click_focus)
        d.hwnd.set(d.window(CLS_MAIN, "GlassDock", WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_LAYERED, body));
        d.helper.set(d.window(CLS_HELPER, "GlassDock menu", WS_EX_TOOLWINDOW, 0));
        if d.hwnd.get() == 0 || body == 0 {
            return Err("Windows didn't create the dock's window".into());
        }
        style_window(d.hwnd.get());
        d.own.borrow_mut().extend([body, d.hwnd.get(), d.helper.get()]);
        DOCK.store(d as *const Dock as *mut Dock, Ordering::Release);
        let _ = d.preview.set(Preview::new(d));
        let _ = d.panel.set(QuickPanel::new(d));
        set_menu_theme(d.theme().light);
        log!("glass: {}", if d.live_glass() { "live (any corner radius)" } else { "standard blur (Windows corner radius)" });
        Ok(d)
    }

    pub fn theme(&self) -> Rc<Theme> {
        self.theme.borrow().clone()
    }

    pub fn preview(&self) -> &Preview {
        self.preview.get().expect("preview")
    }

    pub fn panel(&self) -> &QuickPanel {
        self.panel.get().expect("panel")
    }

    pub fn switcher(&self) -> &SwitchOverlay {
        self.switcher.get().expect("switcher")
    }

    pub fn s(&self) -> f32 {
        self.scale.get()
    }

    pub fn live_glass(&self) -> bool {
        matches!(self.glass.get(), Some(Some(_)))
    }

    pub fn is_own(&self, h: Wnd) -> bool {
        self.own.borrow().contains(&h)
    }

    pub fn items(&self) -> Vec<Rc<Item>> {
        self.items.borrow().clone()
    }

    pub fn group_list(&self) -> Vec<Rc<Group>> {
        self.groups.borrow().clone()
    }

    pub fn window(&self, class: &str, title: &str, ex: WINDOW_EX_STYLE, owner: Wnd) -> Wnd {
        let (c, t) = (wide(class), wide(title));
        unsafe {
            CreateWindowExW(ex, PCWSTR(c.as_ptr()), PCWSTR(t.as_ptr()), WS_POPUP, 0, 0, 1, 1, hw(owner), HMENU::default(), self.hinst, None)
        }
        .map(wnd)
        .unwrap_or_else(|e| {
            log!("could not create the window {title}: {e}");
            0
        })
    }

    /// The blurred glass layer under the dock or a pop-up. Live glass can take any corner radius. If that's unavailable,
    /// Windows' standard blur is used, which only Windows' own rounding clips.
    pub fn make_body(&self, title: &str, owner: Wnd) -> (Wnd, Option<Backdrop>) {
        let ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT;
        if self.comp.ok() {
            let h = self.window(CLS_BODY, title, ex | WS_EX_NOREDIRECTIONBITMAP, owner);
            style_window(h);
            if let Some(b) = self.comp.backdrop(h) {
                return (h, Some(b));
            }
            unsafe {
                let _ = DestroyWindow(hw(h));
            }
        }
        let h = self.window(CLS_BODY, title, ex, owner);
        style_window(h);
        dwm_set(h, 33, 2); // Windows' own rounded corners
        set_blur(h, &self.theme());
        (h, None)
    }

    /// Standard-blur fallback only: apply the blur again after a theme change.
    fn refresh_blur(&self) {
        let t = self.theme();
        if !self.live_glass() {
            set_blur(self.body.get(), &t);
        }
        if let Some(p) = self.preview.get().filter(|p| !p.live()) {
            set_blur(p.body, &t);
        }
        if let Some(p) = self.panel.get().filter(|p| !p.live()) {
            set_blur(p.body, &t);
        }
    }

    // ---------------------------------------------------------------------------------------- lifecycle

    pub fn run(&'static self) {
        start_watchdog();
        self.start();
        let mut m = MSG::default();
        unsafe {
            while GetMessageW(&mut m, HWND::default(), 0, 0).0 > 0 {
                let _ = TranslateMessage(&m);
                DispatchMessageW(&m);
            }
        }
    }

    fn start(&self) {
        self.sys.poll_all();
        self.refresh_windows(false);
        self.relayout();
        show(self.body.get(), SW_SHOWNOACTIVATE);
        show(self.hwnd.get(), SW_SHOWNOACTIVATE);
        unsafe {
            let _ = RegisterShellHookWindow(hw(self.hwnd.get()));
        }
        *self.mru.borrow_mut() = self.last_infos.borrow().iter().map(|i| i.hwnd).collect(); // front to back
        let _ = self.switcher.set(SwitchOverlay::new(self));
        let _ = self.taps.set(TouchpadTaps::new(self.hwnd.get()));
        self.register_hotkey();
        self.update_appbar();
        if self.cfg.flag("hide_windows_taskbar") {
            self.taskbar.engage(&self.cfg);
        }
        if self.cfg.flag("start_with_windows") {
            set_autostart(true);
            if autostart_blocked() {
                log!("auto-start: the dock is switched off in Windows' start-up list");
            }
        }
        let h = self.hwnd.get();
        set_timer(h, T_TICK, 1000);
        set_timer(h, T_SEARCH, 60);
        self.foreground_hook.set(unsafe {
            let (e, how) = (EVENT_SYSTEM_FOREGROUND, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS);
            !SetWinEventHook(e, e, HMODULE::default(), Some(came_forward), 0, 0, how).is_invalid()
        });
        self.start_autohide();
        log!("GlassDock (Rust) started; {} apps on the dock", self.groups.borrow().len());
    }

    /// Stop the dock. On a handover to a new one, the Windows taskbar stays hidden.
    pub fn quit(&self, handover: bool) {
        if self.quitting.replace(true) {
            return;
        }
        self.usage.save();
        self.preview().hide();
        self.panel().hide();
        unsafe {
            let _ = DeregisterShellHookWindow(hw(self.hwnd.get()));
        }
        self.remove_appbar();
        if self.taskbar.active() {
            self.taskbar.release(&self.cfg, handover);
        } else {
            self.cfg.save();
        }
        if !handover {
            crate::state::restore_shell_panels();
        }
        let mut all = vec![self.panel().hwnd, self.panel().body, self.preview().hwnd, self.preview().body];
        if let Some(s) = self.switcher.get() {
            s.finish();
            all.push(s.hwnd);
        }
        all.extend([self.hwnd.get(), self.body.get(), self.helper.get()]);
        for h in all {
            unsafe {
                let _ = DestroyWindow(hw(h));
            }
        }
        unsafe { PostQuitMessage(0) }
    }

    /// Bring the Windows taskbar back when something went wrong, or Windows is shutting down.
    pub fn emergency_restore(&self) {
        self.usage.save();
        if self.taskbar.active() {
            self.taskbar.release(&self.cfg, false);
        }
        self.remove_appbar();
        crate::state::restore_shell_panels();
    }

    pub fn restart(&self) {
        match std::env::current_exe().and_then(|p| std::process::Command::new(p).spawn()) {
            Ok(_) => {}
            Err(e) => log!("restart failed: {e}"),
        }
    }

    // ---------------------------------------------------------------------------------------- settings

    pub fn set_opt(&self, key: &str, v: Value) {
        self.cfg.set(key, v);
        self.apply_config();
    }

    pub fn toggle(&self, key: &str) {
        self.set_opt(key, json!(!self.cfg.flag(key)));
    }

    pub fn set_start_with_windows(&self, on: bool) {
        if on {
            unblock_autostart();
        }
        self.set_opt("start_with_windows", json!(on));
    }

    pub fn save_config(&self) {
        self.cfg.save();
        self.cfg_time.set(modified(&config_path()));
    }

    fn apply_config(&self) {
        self.save_config();
        self.use_theme();
        self.icon_key.set(None);
        self.pin_cache.borrow_mut().clear();
        if self.cfg.flag("hide_windows_taskbar") {
            if !self.taskbar.active() {
                self.taskbar.engage(&self.cfg);
            }
        } else if self.taskbar.active() {
            self.taskbar.release(&self.cfg, false);
        }
        set_autostart(self.cfg.flag("start_with_windows"));
        if self.cfg.flag("autohide") {
            self.start_autohide();
        } else {
            kill_timer(self.hwnd.get(), T_AUTOHIDE);
            self.come_up();
        }
        self.refresh_windows(false);
        self.relayout();
        self.register_hotkey(); // last_app_hotkey may have changed in the settings file
    }

    fn use_theme(&self) {
        *self.theme.borrow_mut() = Rc::new(Theme::new(&self.cfg));
        self.refresh_blur();
        set_menu_theme(self.theme().light);
    }

    /// Settings edited in the file take effect within two seconds.
    fn check_config_file(&self) {
        let t = modified(&config_path());
        if t == 0.0 || t == self.cfg_time.get() {
            return;
        }
        self.cfg_time.set(t);
        if t == self.cfg.saved_at() {
            return; // our own save
        }
        match self.cfg.reload() {
            Ok(_) => {
                self.apply_config();
                log!("settings reloaded");
            }
            Err(e) => log!("settings file has an error, ignoring: {e}"),
        }
    }

    pub fn pin(&self, g: &Group) {
        let (aumid, exe) = (g.aumid.borrow().clone(), g.exe.borrow().clone());
        let p = if !aumid.is_empty() && shell_item_exists(&format!("{}{aumid}", crate::config::APPS_FOLDER)) {
            Pin::new(&g.name(), &aumid, "")
        } else if !exe.is_empty() {
            Pin::new(&g.name(), "", &exe)
        } else {
            return;
        };
        let mut pins = self.cfg.pins();
        pins.push(p);
        self.cfg.set_pins(&pins);
        self.apply_config();
    }

    pub fn unpin(&self, key: &str) {
        let pins: Vec<Pin> = self.cfg.pins().into_iter().filter(|p| p.key() != key).collect();
        self.cfg.set_pins(&pins);
        self.apply_config();
    }

    // ---------------------------------------------------------------------------------------- layout

    pub fn icon_box(&self) -> i32 {
        let mag = if self.cfg.flag("magnify") { self.cfg.num("magnify_amount") } else { 0.0 };
        (self.cfg.num("icon_size") * self.s() * (1.0 + mag)).ceil() as i32 + 2
    }

    fn rebuild_glyphs(&self) {
        let (b, t) = (self.icon_box(), self.theme());
        *self.glyphs.borrow_mut() = HashMap::from([
            (Kind::Start, Rc::new(icons::start_logo(b))),
            (Kind::Search, Rc::new(icons::glyph("\u{E721}", b, t.text, 0.5))),
            (Kind::TaskView, Rc::new(icons::glyph("\u{E7C4}", b, t.text, 0.5))),
        ]);
    }

    /// The parts of the status item and their widths. The speed and CPU/memory readouts have a fixed width (their widest
    /// value), so the dock doesn't change width as the numbers change.
    pub fn status_parts(&self) -> Vec<(Part, f32)> {
        let s = self.s();
        let small = font(Face::Ui, 11.0 * s);
        let wide = |t: &str| measure(t, small).0;
        let mut p = Vec::with_capacity(6);
        if self.cfg.flag("show_cpu_ram") {
            p.push((Part::Load, wide("RAM") + 5.0 * s + wide("100%") + 2.0 * s));
        }
        if self.cfg.flag("show_speed") {
            let widest = if self.cfg.flag("speed_bits") { ["888 Mbps", "8.8 Gbps"] } else { ["1023 KB/s", "1023 MB/s"] };
            p.push((Part::Speed, wide("↓") + 3.0 * s + wide(widest[0]).max(wide(widest[1])) + 2.0 * s));
        }
        p.push((Part::Net, 20.0 * s));
        p.push((Part::Volume, 20.0 * s));
        if let Some(b) = self.sys.get().battery {
            p.push((Part::Battery, 20.0 * s));
            if self.cfg.flag("show_battery_percent") {
                p.push((Part::Percent, measure(&format!("{}%", b.percent), font(Face::Ui, 12.0 * s)).0 + 2.0 * s));
            }
        }
        p
    }

    /// (left, width) of one part of the status item, in the item's own pixels.
    pub fn status_part_at(&self, part: Part) -> Option<(f32, f32)> {
        let mut x = 10.0 * self.s();
        for (p, w) in self.status_parts() {
            if p == part {
                return Some((x, w));
            }
            x += w + 6.0 * self.s();
        }
        None
    }

    fn status_signature(&self) -> Signature {
        let st = self.sys.get();
        let c = &self.cfg;
        Signature(
            st.battery.is_some(),
            st.battery.is_some_and(|b| b.percent >= 100),
            st.time,
            st.date,
            ["show_battery_percent", "show_date", "show_speed", "speed_bits", "show_cpu_ram"].map(|k| c.flag(k)),
        )
    }

    pub fn relayout(&self) {
        let (mon, s) = primary_monitor();
        self.mon.set(mon);
        self.scale.set(s);
        let cfg = &self.cfg;
        self.sys.set_speed_options(cfg.flag("show_speed"), cfg.flag("speed_bits"));
        let icon = (cfg.num("icon_size") as i32).clamp(18, 64);
        cfg.set("icon_size", json!(icon));
        let mag = if cfg.flag("magnify") { cfg.num("magnify_amount") } else { 0.0 };
        let key = Some((icon, s.to_bits(), mag.to_bits()));
        if self.icon_key.replace(key) != key {
            self.groups.borrow().iter().for_each(|g| *g.icon.borrow_mut() = None);
            self.rebuild_glyphs();
        }
        let icon = icon as f32;
        self.icon_px.set(icon * s);
        self.body_h.set(rnd((icon + 20.0) * s));
        self.icon_top.set(8.5 * s);
        let cell = rnd((icon + 14.0) * s) as f32;
        self.radius.set(if self.live_glass() {
            (self.body_h.get() as f32 / 2.0).min(cfg.num("corner_radius").max(4.0) * s)
        } else {
            WINDOWS_CORNER * s // must equal Windows' rounded corner, which clips that blur
        });
        let (pad, sep) = (rnd(6.0 * s), rnd(13.0 * s) as f32);

        let old: HashMap<String, (f32, f32)> = self.items.borrow().iter().map(|i| (i.ident(), (i.scale.get(), i.target.get()))).collect();
        let mut items: Vec<Rc<Item>> = Vec::new();
        let mut x = pad;
        let mut add = |kind: Kind, w: f32, group: Option<Rc<Group>>| {
            let it = Item { kind, x, w: rnd(w), group, scale: Cell::new(1.0), target: Cell::new(1.0) };
            if let Some(&(sc, t)) = old.get(&it.ident()) {
                it.scale.set(sc);
                it.target.set(t);
            }
            x += it.w;
            items.push(Rc::new(it));
        };
        add(Kind::Start, cell, None);
        if cfg.flag("show_search") {
            add(Kind::Search, cell, None);
        }
        if cfg.flag("show_taskview") {
            add(Kind::TaskView, cell, None);
        }
        let groups = self.group_list();
        if !groups.is_empty() {
            add(Kind::Sep, sep, None);
            groups.into_iter().for_each(|g| add(Kind::App, cell, Some(g)));
        }
        add(Kind::Sep, sep, None);
        add(Kind::Tray, 24.0 * s, None);
        let parts = self.status_parts();
        add(Kind::Status, parts.iter().map(|p| p.1).sum::<f32>() + 6.0 * s * (parts.len() - 1) as f32 + 20.0 * s, None);
        let st = self.sys.get();
        let tw = measure(&st.time, font(Face::Ui, 12.5 * s)).0;
        let dw = if cfg.flag("show_date") { measure(&st.date, font(Face::Ui, 11.5 * s)).0 } else { 0.0 };
        add(Kind::Clock, tw.max(dw) + 22.0 * s, None);
        if cfg.flag("show_settings_button") {
            add(Kind::Settings, 26.0 * s, None);
        }
        *self.items.borrow_mut() = items;
        self.body_w.set(x + pad);
        *self.signature.borrow_mut() = Some(self.status_signature());
        self.side_pad.set(rnd(20.0 * s));
        self.top_extra.set(rnd((icon * mag + 46.0) * s));
        self.margin.set(rnd(cfg.num("margin") * s));
        self.place();
        self.update_appbar();
        self.sample_backdrop();
        self.render();
    }

    /// Put the glass where it belongs: centred at the bottom, plus any slide in progress.
    pub fn place(&self) {
        let m = self.mon.get();
        let (bw, bh) = (self.body_w.get(), self.body_h.get());
        let bx = m.left + (m.right - m.left - bw).div_euclid(2) + rnd(self.shift_x.get());
        let by = m.bottom - self.margin.get() - bh + rnd(self.hide_offset.get());
        self.bx.set(bx);
        self.by.set(by);
        self.win_x.set(bx - self.side_pad.get());
        self.win_y.set(by - self.top_extra.get());
        self.win_w.set(bw + 2 * self.side_pad.get());
        self.win_h.set(self.top_extra.get() + bh + self.margin.get());
        set_pos(self.body.get(), TOPMOST, bx, by, bw, bh, NOACTIVATE);
        if let Some(Some(g)) = self.glass.get() {
            g.set_shape(bw, bh, self.radius.get());
        }
    }

    // ---------------------------------------------------------------------------------------- screen space

    fn appbar_data(&self) -> APPBARDATA {
        APPBARDATA { cbSize: std::mem::size_of::<APPBARDATA>() as u32, hWnd: hw(self.hwnd.get()), ..Default::default() }
    }

    fn update_appbar(&self) {
        if !self.appbar.get() {
            let mut d = self.appbar_data();
            d.uCallbackMessage = WM_APPBAR;
            if unsafe { SHAppBarMessage(ABM_NEW, &mut d) } != 0 {
                self.appbar.set(true);
                self.appbar_key.set(None);
            }
        }
        if !self.appbar.get() {
            return;
        }
        let reserve = self.cfg.flag("reserve_space") && !self.cfg.flag("autohide");
        let h = if reserve { self.body_h.get() + self.margin.get() + rnd(4.0 * self.s()) } else { 0 };
        let m = self.mon.get();
        let key = Some((h, m.left, m.right, m.bottom));
        if self.appbar_key.replace(key) == key {
            return;
        }
        let mut d = self.appbar_data();
        d.uEdge = ABE_BOTTOM;
        d.rc = RECT { left: m.left, top: m.bottom - h, right: m.right, bottom: m.bottom };
        unsafe {
            SHAppBarMessage(ABM_QUERYPOS, &mut d);
            d.rc.top = d.rc.bottom - h;
            SHAppBarMessage(ABM_SETPOS, &mut d);
        }
    }

    fn remove_appbar(&self) {
        if self.appbar.replace(false) {
            unsafe {
                SHAppBarMessage(ABM_REMOVE, &mut self.appbar_data());
            }
        }
    }

    // ---------------------------------------------------------------------------------------- animation

    pub fn start_anim(&self) {
        if !self.anim_on.replace(true) {
            set_timer(self.hwnd.get(), T_ANIM, 15);
        }
    }

    pub fn animating(&self) -> bool {
        self.anim_on.get()
    }

    pub fn request_render(&self) {
        if !self.pending_render.replace(true) {
            post(self.hwnd.get(), WM_APP_RENDER, 0, 0);
        }
    }

    /// Fully out of sight: slid away (auto-hide) or hidden for a full-screen app.
    fn hidden(&self) -> bool {
        self.fs_hidden.get() || (self.hide_target.get() > 0.0 && self.hide_offset.get() == self.hide_target.get())
    }

    /// How big each icon should be for where the mouse is.
    pub fn update_targets(&self) {
        let mag = if self.cfg.flag("magnify") { self.cfg.num("magnify_amount") } else { 0.0 };
        let mouse = self.mouse.get().filter(|_| !self.dragging.get() && !self.menu_open.get() && mag > 0.0);
        let radius = (self.icon_px.get() + 14.0 * self.s()) * 2.3;
        for it in self.items() {
            it.target.set(match mouse {
                Some((mx, _)) if it.kind.magnifies() => {
                    let d = (mx as f32 - self.side_pad.get() as f32 - it.centre()).abs();
                    1.0 + mag * 0.5 * (1.0 + (std::f32::consts::PI * (d / radius).min(1.0)).cos())
                }
                _ => 1.0,
            });
        }
        self.start_anim();
    }

    fn on_anim(&self) {
        let mut busy = false;
        for it in self.items() {
            let d = it.target.get() - it.scale.get();
            if d.abs() > 0.002 {
                it.scale.set(it.scale.get() + d * 0.32);
                busy = true;
            } else {
                it.scale.set(it.target.get());
            }
        }
        let t = now();
        for g in self.groups.borrow().iter().filter(|g| g.launched.get() > 0.0) {
            busy = true;
            if t - g.launched.get() > 8.0 {
                g.launched.set(0.0);
            }
        }
        // an orange mark pulses for a few seconds, then stays steady, so the dock doesn't redraw forever
        if self.flashing.borrow().values().any(|f| t - f < FLASH_PULSE) {
            busy = true;
        }
        let glide = |v: &Cell<f32>, target: f32, k: f32| {
            let d = target - v.get();
            if d.abs() > 0.5 {
                v.set(v.get() + d * k);
                Some(true)
            } else if v.get() != target {
                v.set(target);
                Some(false)
            } else {
                None
            }
        };
        if let Some(moving) = glide(&self.shift_x, self.shift_target.get(), 0.24) {
            busy |= moving;
            self.place();
        }
        if let Some(moving) = glide(&self.hide_offset, self.hide_target.get(), 0.28) {
            busy |= moving;
            self.place();
            if !moving && self.hide_target.get() == 0.0 {
                self.sample_backdrop(); // just slid up: match the tint to what's behind it now
            }
        }
        self.render();
        if !busy {
            self.anim_on.set(false);
            kill_timer(self.hwnd.get(), T_ANIM);
        }
    }

    /// Measure how bright the area around the dock is, so the glass tint keeps icons and text readable.
    fn sample_backdrop(&self) {
        if !self.live_glass() || self.fs_hidden.get() || self.hide_offset.get() > 2.0 || self.win_w.get() == 0 {
            return;
        }
        let (x, y, w, by, bh) = (self.win_x.get(), self.win_y.get(), self.win_w.get(), self.by.get(), self.body_h.get());
        let l = sample_luma(&[(x, y - 3, w, 2), (x - 3, by, 2, bh), (x + w + 1, by, 2, bh)]);
        if let Some(l) = l {
            if self.luma.get().is_none_or(|old| (l - old).abs() > 0.04) {
                self.luma.set(Some(l));
                self.request_render();
            }
        }
    }

    // ---------------------------------------------------------------------------------------- mouse

    pub fn hit(&self, x: i32, y: i32) -> Option<Rc<Item>> {
        let (bx, by) = (x - self.side_pad.get(), y - self.top_extra.get());
        let s = self.s();
        if by as f32 > self.body_h.get() as f32 + 2.0 * s {
            return None;
        }
        let it = self.items.borrow().iter().find(|i| i.x <= bx && bx < i.x + i.w)?.clone();
        if by < 0 {
            // only magnified icons poke above the dock
            let over = self.icon_px.get() * (it.scale.get() - 1.0) + 2.0 * s;
            return (it.kind.magnifies() && by as f32 >= -over).then_some(it);
        }
        (it.kind != Kind::Sep).then_some(it)
    }

    fn hovered(&self) -> Option<Rc<Item>> {
        self.hover.borrow().clone()
    }

    fn set_hover(&self, it: Option<Rc<Item>>) {
        let same = match (&it, &*self.hover.borrow()) {
            (Some(a), Some(b)) => Rc::ptr_eq(a, b),
            (None, None) => true,
            _ => false,
        };
        if same {
            return;
        }
        *self.hover.borrow_mut() = it.clone();
        if !self.pressing.get() {
            self.set_click_focus(self.click_takes_focus(it.as_deref()));
        }
        let h = self.hwnd.get();
        let app = it.and_then(|i| i.group.clone()).filter(|g| !g.windows.borrow().is_empty());
        let p = self.preview();
        match app {
            Some(g) if self.cfg.flag("previews") && !self.dragging.get() && !self.menu_open.get() => {
                kill_timer(h, T_PREV_HIDE);
                if !p.shows(&g) {
                    set_timer(h, T_PREV_SHOW, if p.visible.get() { 90 } else { 520 });
                }
                *self.prev_candidate.borrow_mut() = Some(g);
            }
            _ => {
                kill_timer(h, T_PREV_SHOW);
                if p.visible.get() {
                    set_timer(h, T_PREV_HIDE, 320);
                }
            }
        }
    }

    fn on_mouse_move(&self, x: i32, y: i32) {
        if !self.tracking.replace(true) {
            track_leave(self.hwnd.get());
        }
        self.mouse.set(Some((x, y)));
        if self.cfg.flag("autohide") {
            self.hide_target.set(0.0);
        }
        let press = self.press.borrow().clone().filter(|_| self.pressing.get());
        if let Some(press) = press {
            let (px, py) = self.press_xy.get();
            let s = self.s();
            if !self.dragging.get()
                && press.group.as_ref().is_some_and(|g| g.pinned())
                && ((x - px).abs() as f32 > 7.0 * s || (y - py).abs() as f32 > 12.0 * s)
            {
                self.dragging.set(true);
                *self.drag_group.borrow_mut() = press.group.clone();
                self.drag_dx.set(px as f32 - (self.side_pad.get() as f32 + press.centre()));
                self.preview().hide();
            }
            if self.dragging.get() {
                self.drag_x.set(x as f32);
                self.drag_remove.set((y as f32) < self.top_extra.get() as f32 - 40.0 * s);
                self.drag_reorder();
                self.render();
                return;
            }
        }
        self.set_hover(self.hit(x, y));
        let load = self.on_load_part(x);
        if self.hover_load.replace(load) != load {
            self.request_render(); // the label changes between the CPU/memory part and the rest
        }
        self.update_targets();
    }

    /// The pointer is over the CPU and memory readout.
    fn on_load_part(&self, x: i32) -> bool {
        let Some(it) = self.hovered().filter(|i| i.kind == Kind::Status) else { return false };
        let rx = (x - self.side_pad.get() - it.x) as f32;
        self.status_part_at(Part::Load).is_some_and(|(l, w)| rx < l + w + 3.0 * self.s())
    }

    /// Move the dragged pin to where the mouse is.
    fn drag_reorder(&self) {
        let Some(g) = self.drag_group.borrow().clone() else { return };
        let mut pins = self.cfg.pins();
        let Some(cur) = pins.iter().position(|p| p.key() == g.key) else { return };
        let centre = self.drag_x.get() - self.drag_dx.get() - self.side_pad.get() as f32;
        let new = self
            .items
            .borrow()
            .iter()
            .filter(|i| i.group.as_ref().is_some_and(|o| o.pinned() && !Rc::ptr_eq(o, &g)) && i.centre() < centre)
            .count();
        if new != cur {
            let p = pins.remove(cur);
            pins.insert(new.min(pins.len()), p);
            self.cfg.set_pins(&pins);
            let infos = self.last_infos.borrow().clone();
            self.build_groups(&infos, false);
            self.relayout();
        }
    }

    fn on_mouse_leave(&self) {
        self.tracking.set(false);
        self.mouse.set(None);
        if !self.pressing.get() {
            self.set_hover(None);
        }
        self.update_targets();
        self.hide_since.set(now());
    }

    fn on_left_down(&self, x: i32, y: i32) {
        let it = self.hit(x, y);
        debug!("press at {x},{y} on {:?}", it.as_ref().map(|i| i.ident()));
        self.press_xy.set((x, y));
        self.pressing.set(it.is_some());
        let some = it.is_some();
        *self.press.borrow_mut() = it;
        if some {
            unsafe { SetCapture(hw(self.hwnd.get())) };
            kill_timer(self.hwnd.get(), T_PREV_SHOW);
            self.render();
        }
    }

    fn on_left_up(&self, x: i32, y: i32) {
        let was = self.press.borrow().clone();
        let dragged = self.dragging.replace(false);
        self.pressing.set(false);
        unsafe {
            let _ = ReleaseCapture();
        }
        if dragged {
            let g = self.drag_group.take();
            if self.drag_remove.replace(false) {
                if let Some(g) = g {
                    self.unpin(&g.key);
                }
            } else {
                self.save_config();
            }
            self.relayout();
            self.give_back_focus(0);
        } else {
            let it = self.hit(x, y);
            debug!("release at {x},{y} on {:?} (pressed on {:?})", it.as_ref().map(|i| i.ident()), was.as_ref().map(|i| i.ident()));
            match (it, was) {
                (Some(it), Some(was)) if Rc::ptr_eq(&it, &was) => {
                    self.preview().hide();
                    if it.kind != Kind::Status {
                        self.panel().hide();
                    }
                    let launched = LAST_LAUNCH.get();
                    self.click(&it);
                    if self.quitting.get() {
                        return; // the click was "Quit dock" in the gear's menu
                    }
                    if LAST_LAUNCH.get() == launched {
                        set_timer(self.hwnd.get(), T_REFOCUS, 1500); // safety net: the dock never keeps focus
                    }
                }
                _ => self.give_back_focus(0), // pressed, then let go somewhere else
            }
        }
        *self.press.borrow_mut() = None;
        if x >= 0 && x < self.win_w.get() && y >= 0 && y < self.win_h.get() {
            self.on_mouse_move(x, y);
        } else {
            self.on_mouse_leave();
        }
        self.request_render();
    }

    fn on_right_up(&self, x: i32, y: i32) {
        match self.hit(x, y) {
            Some(it) => match (it.kind, &it.group) {
                (Kind::App, Some(g)) => self.popup(self.app_menu(g)),
                (Kind::Start, _) => press_keys(&[VK_WIN, b'X']),
                (Kind::Status | Kind::Tray, _) => self.popup(self.status_menu()),
                (Kind::Clock, _) => self.popup(self.clock_menu()),
                _ => self.popup(self.dock_menu()),
            },
            None => self.popup(self.dock_menu()),
        }
    }

    fn on_wheel(&self, delta: i32, sx: i32, sy: i32) {
        let it = self.hit(sx - self.win_x.get(), sy - self.win_y.get());
        if it.is_some_and(|i| matches!(i.kind, Kind::Status | Kind::Tray | Kind::Clock)) {
            press_keys(&[if delta > 0 { VK_VOLUME_UP } else { VK_VOLUME_DOWN }.0 as u8]);
            set_timer(self.hwnd.get(), T_SOON, 60);
        }
    }

    // ---------------------------------------------------------------------------------------- once a second

    fn on_tick(&self) {
        HEARTBEAT.fetch_add(1, Ordering::Relaxed);
        let n = self.tick.get() + 1;
        self.tick.set(n);
        let before = self.sys.get();
        self.sys.poll_clock();
        if !self.hidden() {
            self.sys.poll_volume();
        }
        self.sys.poll_speed();
        if self.cfg.flag("show_cpu_ram") {
            self.sys.poll_load();
        }
        let name = self.sys.net_name.borrow().clone();
        let st = self.sys.get();
        let pick = |v: [&str; 3]| v.into_iter().find(|s| !s.is_empty()).unwrap_or("").to_string();
        let net = match st.net {
            Net::Wifi => pick([&st.ssid, &name, "Wi-Fi"]),
            Net::Ethernet => pick([&name, "Ethernet", ""]),
            Net::Offline => String::new(),
        };
        let (down, up) = self.sys.delta.get();
        self.usage.add(&net, down, up);
        if n % 4 == 1 {
            self.sys.poll_network();
        } else {
            self.sys.take_network();
        }
        if n % 10 == 1 {
            self.sys.poll_battery();
        }
        if n % 3 == 0 {
            self.refresh_windows(true);
        }
        if n % 2 == 0 {
            self.check_config_file();
        }
        self.taskbar.enforce();
        if n % 2 == 0 {
            self.sample_backdrop();
        }
        if n % 5 == 0 && self.taskbar.active() {
            self.taskbar.install_hook();
        }
        self.check_fullscreen();
        if self.sys.get() != before {
            self.status_changed();
        }
    }

    pub fn ticks(&self) -> u64 {
        self.tick.get()
    }

    fn status_changed(&self) {
        let new = Some(self.status_signature());
        if *self.signature.borrow() != new {
            self.relayout();
        } else {
            self.request_render();
        }
        let p = self.panel();
        if p.visible.get() && p.drag.get().is_none() {
            p.render();
        }
    }

    // ---------------------------------------------------------------------------------------- hiding

    fn check_fullscreen(&self) {
        let busy = unsafe { SHQueryUserNotificationState() }.is_ok_and(|s| matches!(s.0, 2..=4));
        self.set_fullscreen(busy || self.appbar_fs.get() || self.foreground_covers_screen());
    }

    /// A borderless window covering the whole screen (video, game, F11 browser) is active.
    fn foreground_covers_screen(&self) -> bool {
        let fg = foreground();
        if fg == 0 || self.is_own(fg) || ["Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"].contains(&class_name(fg).as_str()) {
            return false;
        }
        let (r, m) = (window_rect(fg), self.mon.get());
        if !(r.left <= m.left && r.top <= m.top && r.right >= m.right && r.bottom >= m.bottom) || is_zoomed(fg) {
            return false; // (an ordinary maximized window counts as not covering)
        }
        style(fg) & WS_CAPTION.0 != WS_CAPTION.0
    }

    fn set_fullscreen(&self, fs: bool) {
        if self.fs_hidden.replace(fs) == fs {
            return;
        }
        if fs {
            self.preview().hide();
            self.panel().hide();
            show(self.hwnd.get(), SW_HIDE);
            show(self.body.get(), SW_HIDE);
        } else {
            self.sys.poll_volume();
            self.place();
            show(self.body.get(), SW_SHOWNOACTIVATE);
            show(self.hwnd.get(), SW_SHOWNOACTIVATE);
            set_pos(self.body.get(), TOPMOST, 0, 0, 0, 0, NOMOVE | NOSIZE | NOACTIVATE);
            self.render();
        }
    }

    fn start_autohide(&self) {
        if self.cfg.flag("autohide") {
            self.autohide_ms.set(100);
            set_timer(self.hwnd.get(), T_AUTOHIDE, 100);
        }
    }

    /// Slide back up. The volume isn't read while the dock is out of sight, so read it now.
    fn come_up(&self) {
        if self.hide_target.replace(0.0) != 0.0 {
            self.sys.poll_volume();
            self.start_anim();
        }
    }

    fn on_autohide(&self) {
        if !self.cfg.flag("autohide") {
            return;
        }
        // look at the mouse less often while nobody is using the PC
        let ms = if idle_ms() > 1000 { 250 } else { 100 };
        if self.autohide_ms.replace(ms) != ms {
            set_timer(self.hwnd.get(), T_AUTOHIDE, ms);
        }
        let (x, y) = cursor_pos();
        let (m, s) = (self.mon.get(), self.s());
        let (bh, mg, bx, bw) = (self.body_h.get(), self.margin.get(), self.bx.get() as f32, self.body_w.get() as f32);
        let away = (bh + mg) as f32 + 6.0 * s;
        let in_x = bx - 40.0 * s <= x as f32 && x as f32 <= bx + bw + 40.0 * s;
        // at the bottom edge, or (once it's up) anywhere between the dock's top and the screen's bottom
        let near = in_x && (y >= m.bottom - 2 || (self.hide_target.get() == 0.0 && y as f32 >= (m.bottom - mg - bh) as f32 - 6.0 * s));
        let busy = self.mouse.get().is_some()
            || self.menu_open.get()
            || self.preview().visible.get()
            || self.pressing.get()
            || self.panel().visible.get()
            || self.shift_target.get() != 0.0;
        if near || busy || !self.active_window_needs_space() {
            self.hide_since.set(now());
            self.come_up();
        } else if now() - self.hide_since.get() > 0.7 && self.hide_target.get() != away {
            self.hide_target.set(away);
            self.start_anim();
        }
    }

    /// True when the window you're using reaches into the dock's spot (so the dock should step aside).
    fn active_window_needs_space(&self) -> bool {
        let fg = foreground();
        if fg == 0 || self.is_own(fg) || is_iconic(fg) || is_cloaked(fg) || crate::focus::is_shell_surface(fg) {
            return false;
        }
        let (r, m) = (frame_bounds(fg), self.mon.get());
        let top = m.bottom - self.margin.get() - self.body_h.get();
        let bx = self.bx.get();
        r.bottom > top && r.top < m.bottom && r.right > bx && r.left < bx + self.body_w.get()
    }

    /// When Windows Search is open, slide the dock left and sit the Search panel beside it, so Windows' search box (at the
    /// bottom left of that panel) lines up next to the dock instead of covering it.
    fn watch_search(&self) {
        let fg = foreground();
        let panel = fg != 0 && class_name(fg) == SHELL_PANEL;
        if !panel && self.shift_target.get() == 0.0 && self.foreground_hook.get() {
            return kill_timer(self.hwnd.get(), T_SEARCH); // came_forward starts it again
        }
        // a closed Search panel can stay "foreground" while hidden, so it must also be visible and not cloaked
        let mut search = panel && window_text(fg) == "Search" && is_visible(fg) && !is_cloaked(fg);
        let m = self.mon.get();
        if search {
            // Windows 11's Start menu is the same window, also titled "Search". Only real Search reaches the bottom of the
            // screen (its search box sits there). Start stays centred and the dock stays put.
            let r = window_rect(fg);
            if r.bottom < m.bottom - 2 {
                search = false;
                let want = m.left + (m.right - m.left - (r.right - r.left)) / 2;
                if (r.left - want).abs() > 2 {
                    set_pos(fg, 0, want, r.top, 0, 0, NOSIZE | NOACTIVATE | NOZORDER);
                }
            }
        }
        if search && !self.fs_hidden.get() {
            let s = self.s();
            let r = window_rect(fg);
            let gap = (18.0 * s) as i32;
            let bw = self.body_w.get();
            let total = bw + gap + (r.right - r.left);
            let left = m.left + ((8.0 * s) as i32).max((m.right - m.left - total).div_euclid(2));
            let target = left - (m.left + (m.right - m.left - bw).div_euclid(2));
            if target as f32 != self.shift_target.get() {
                log!("search open: dock slides left by {} px", -target);
                self.shift_target.set(target as f32);
                self.come_up();
                self.preview().hide();
                self.panel().hide();
                self.start_anim();
            }
            let want = left + bw + gap;
            if r.left != want {
                set_pos(fg, 0, want, r.top, 0, 0, NOSIZE | NOACTIVATE | NOZORDER);
            }
        } else if self.shift_target.get() != 0.0 {
            if self.pressing.get() {
                return; // a click on the dock closed Search: slide back once the button is up, so the click lands
            }
            log!("search closed: dock slides back (foreground: {})", if fg != 0 { class_name(fg) } else { "none".into() });
            self.shift_target.set(0.0);
            self.start_anim();
        }
    }

    // ---------------------------------------------------------------------------------------- shortcut and shell events

    fn register_hotkey(&self) {
        let h = hw(self.hwnd.get());
        let text = self.cfg.text("last_app_hotkey");
        unsafe {
            let _ = UnregisterHotKey(h, HOTKEY_LAST_APP);
            if let Some((mods, vk)) = parse_hotkey(&text) {
                if RegisterHotKey(h, HOTKEY_LAST_APP, HOT_KEY_MODIFIERS(mods), vk).is_err() {
                    log!("could not register the last-app shortcut '{text}' (another app may use it)");
                }
            }
        }
    }

    /// The last-app shortcut: switch once its keys are up. A gesture or a person can hold Ctrl+Alt+Shift past the moment
    /// the shortcut fires; switching then sends their key-ups to the next app, and the app you left is left with them
    /// pressed but never released.
    fn on_hotkey(&self) {
        let held = [VK_SHIFT.0, VK_CONTROL.0, VK_MENU.0, VK_LWIN.0, VK_RWIN.0].iter().any(|&k| key_down(k as i32));
        if held && now() - self.hotkey_since.get() < 1.5 {
            set_timer(self.hwnd.get(), T_HOTKEY, 15);
            return;
        }
        kill_timer(self.hwnd.get(), T_HOTKEY);
        self.switch_to_last();
    }

    fn on_shell(&self, code: usize, h: Wnd) {
        match code {
            4 | 0x8004 => {
                // a window came to the front
                self.flashing.borrow_mut().remove(&h);
                self.update_active(true);
                self.check_fullscreen();
                set_timer(self.hwnd.get(), T_REFRESH, 80);
            }
            0x8006 if h != 0 && h != foreground() => {
                self.flashing.borrow_mut().insert(h, now()); // (another flash restarts the pulse)
                self.start_anim();
            }
            // a window opened, closed, was replaced, or changed its title or icon
            1 | 2 | 6 | 13 => set_timer(self.hwnd.get(), T_REFRESH, 120),
            _ => {}
        }
    }

    fn on_timer(&self, id: usize) {
        let h = self.hwnd.get();
        match id {
            T_ANIM => self.on_anim(),
            T_TICK => self.on_tick(),
            T_REFRESH => {
                kill_timer(h, T_REFRESH);
                self.refresh_windows(true);
            }
            T_AUTOHIDE => self.on_autohide(),
            T_PREV_SHOW => {
                kill_timer(h, T_PREV_SHOW);
                if let Some(it) = self.hovered() {
                    let wanted = match (&it.group, &*self.prev_candidate.borrow()) {
                        (Some(g), Some(c)) => Rc::ptr_eq(g, c) && !g.windows.borrow().is_empty(),
                        _ => false,
                    };
                    if wanted && !self.pressing.get() && !self.menu_open.get() {
                        self.show_preview(&it);
                    }
                }
            }
            T_PREV_HIDE => {
                kill_timer(h, T_PREV_HIDE);
                let p = self.preview();
                if !p.contains_cursor() && !self.hovered().and_then(|i| i.group.clone()).is_some_and(|g| p.shows(&g)) {
                    p.hide();
                    self.request_render();
                }
            }
            T_TRAY => self.on_tray_timer(),
            T_FLYOUT => self.on_flyout_timer(),
            T_PANEL => self.panel().watch(),
            T_SWITCH => self.switcher().frame(),
            T_SEARCH => self.watch_search(),
            T_ACTIVATE => {
                let fg = foreground();
                if fg != 0
                    && class_name(fg) == "Windows.UI.Core.CoreWindow"
                    && is_visible(fg)
                    && !is_cloaked(fg)
                    && now() - self.pending_since.get() < 1.2
                {
                    return; // Search or Start is still closing: wait for it
                }
                kill_timer(h, T_ACTIVATE);
                let w = self.pending_activate.replace(0);
                if is_window(w) {
                    self.activate(w);
                }
                self.dismissing.set(0);
            }
            T_SOON => {
                kill_timer(h, T_SOON);
                self.sys.poll_volume();
                self.request_render();
            }
            T_REFOCUS => {
                kill_timer(h, T_REFOCUS);
                self.give_back_focus(0);
            }
            T_HOTKEY => self.on_hotkey(),
            T_ON_TOP => {
                kill_timer(h, T_ON_TOP);
                self.fix_stuck_on_top();
            }
            T_TAPS | T_EDGE | T_HOLD => {
                if let Some(t) = self.taps.get() {
                    t.on_timer(self, id);
                }
            }
            _ => {}
        }
    }

    fn show_preview(&self, it: &Item) {
        let cx = (self.win_x.get() + self.side_pad.get()) as f32 + it.centre();
        let bottom = self.by.get() as f32 - self.icon_px.get() * (it.scale.get() - 1.0) - 10.0 * self.s();
        if let Some(g) = &it.group {
            self.preview().show(self, g, cx, bottom);
        }
        self.request_render();
    }

    fn on_explorer_restart(&self) {
        log!("Explorer restarted; re-applying");
        self.appbar.set(false);
        self.update_appbar();
        if self.taskbar.active() {
            self.taskbar.engage(&self.cfg);
        }
    }

    // ---------------------------------------------------------------------------------------- messages

    /// Handle a message for the dock's own window; None leaves it to Windows.
    fn on_main(&self, msg: u32, wp: usize, lp: isize) -> Option<isize> {
        match msg {
            WM_MOUSEMOVE => self.on_mouse_move(lo(lp), hi(lp)),
            WM_MOUSELEAVE_ => self.on_mouse_leave(),
            WM_LBUTTONDOWN => self.on_left_down(lo(lp), hi(lp)),
            WM_LBUTTONUP => self.on_left_up(lo(lp), hi(lp)),
            WM_RBUTTONUP => self.on_right_up(lo(lp), hi(lp)),
            WM_MBUTTONUP => {
                if let Some(g) = self.hit(lo(lp), hi(lp)).and_then(|i| i.group.clone()) {
                    self.launch(&g);
                }
            }
            WM_MOUSEWHEEL => self.on_wheel(hi(wp as isize), lo(lp), hi(lp)),
            WM_CAPTURECHANGED => {
                if (self.pressing.get() || self.dragging.get()) && lp != self.hwnd.get() {
                    self.pressing.set(false);
                    self.dragging.set(false);
                    self.drag_remove.set(false);
                    *self.drag_group.borrow_mut() = None;
                    *self.press.borrow_mut() = None;
                    self.relayout();
                }
            }
            WM_MOUSEACTIVATE | WM_POINTERACTIVATE_ => return Some(self.on_mouse_activate()), // (touch and pen send the second)
            WM_ACTIVATE => {
                let how = wp & 0xFFFF;
                debug!("dock {}", ["deactivated", "activated (not by a click)", "activated by a click"].get(how).unwrap_or(&"?"));
                if how == 1 && !self.pressing.get() {
                    // focus came back to the dock without a click (a Windows panel opened from the dock closed, or Windows
                    // picked the dock after a window closed): pass it on
                    set_timer(self.hwnd.get(), T_REFOCUS, 60);
                }
                return None;
            }
            WM_SYSCOMMAND if wp & 0xFFF0 == SC_CLOSE as usize => {} // Alt+F4 while the dock has focus must not quit it
            WM_TIMER => self.on_timer(wp),
            WM_APP_RENDER => {
                if self.hidden() {
                    self.pending_render.set(false); // out of sight: sliding back up draws every frame anyway
                } else if self.pending_render.get() {
                    self.render();
                }
            }
            WM_APPBAR => match wp as u32 {
                ABN_FULLSCREENAPP => {
                    self.appbar_fs.set(lp != 0);
                    self.check_fullscreen();
                }
                ABN_POSCHANGED => {
                    self.appbar_key.set(None);
                    self.update_appbar();
                }
                _ => {}
            },
            WM_SETTINGCHANGE => {
                let area = if lp != 0 { unsafe { PCWSTR(lp as *const u16).to_string() }.unwrap_or_default() } else { String::new() };
                let work_area = wp == SPI_SETWORKAREA.0 as usize;
                if area == "ImmersiveColorSet" {
                    self.use_theme();
                    self.icon_key.set(None);
                    self.panel().theme_changed(); // e.g. its own Dark mode tile was clicked
                }
                if area == "intl" {
                    self.sys.poll_clock();
                }
                if !work_area && (area == "ImmersiveColorSet" || area == "intl") {
                    self.relayout();
                }
            }
            WM_DISPLAYCHANGE | WM_DPICHANGED => {
                self.icon_key.set(None);
                self.relayout();
            }
            WM_INPUT => {
                if let Some(t) = self.taps.get() {
                    t.on_input(self, lp);
                }
                return None;
            }
            WM_APP_PANEL => {
                if let Some(t) = self.taps.get() {
                    t.on_brightness(); // the edge-swipe brightness was read
                }
            }
            WM_HOTKEY => {
                if wp == HOTKEY_LAST_APP as usize {
                    self.hotkey_since.set(now());
                    self.on_hotkey();
                }
            }
            WM_APP_FINGER if debugging() => {
                if let Some(t) = self.taps.get() {
                    t.pretend(self, wp, lo(lp), hi(lp));
                }
            }
            WM_APP_HANDOVER => self.quit(true),
            WM_APP_STATE => {
                self.write_state();
                return Some(1);
            }
            WM_CLOSE => self.quit(false),
            WM_QUERYENDSESSION => return Some(1),
            WM_ENDSESSION => {
                if wp != 0 {
                    self.emergency_restore();
                }
            }
            m if m == self.wm_shellhook => self.on_shell(wp, lp),
            m if m == self.wm_taskbar_created => self.on_explorer_restart(),
            _ => return None,
        }
        Some(0)
    }

    fn dispatch(&self, h: Wnd, msg: u32, wp: usize, lp: isize) -> Option<isize> {
        if h == self.hwnd.get() {
            return self.on_main(msg, wp, lp);
        }
        if let Some(p) = self.preview.get().filter(|p| p.hwnd == h) {
            return p.on_msg(self, msg, wp, lp);
        }
        if let Some(p) = self.panel.get().filter(|p| p.hwnd == h) {
            return p.on_msg(self, msg, wp, lp);
        }
        match msg {
            WM_PAINT => {
                let mut ps = PAINTSTRUCT::default();
                unsafe {
                    let dc = BeginPaint(hw(h), &mut ps);
                    FillRect(dc, &ps.rcPaint, HBRUSH(GetStockObject(BLACK_BRUSH).0)); // black = see-through glass
                    let _ = EndPaint(hw(h), &ps);
                }
                Some(0)
            }
            WM_ERASEBKGND => Some(1),
            WM_MOUSEACTIVATE if h != self.helper.get() => Some(MA_NOT_ACTIVATED),
            WM_NCHITTEST if h == self.body.get() => Some(HTTRANSPARENT as isize),
            _ => None,
        }
    }
}

/// The window class of Search, Start and Windows' other panels.
const SHELL_PANEL: &str = "Windows.UI.Core.CoreWindow";

/// Another window came to the front. If it's one of Windows' panels, watch it until it's gone (see watch_search).
unsafe extern "system" fn came_forward(_: HWINEVENTHOOK, _: u32, h: HWND, _: i32, _: i32, _: u32, _: u32) {
    if let Some(d) = dock().filter(|_| class_name(wnd(h)) == SHELL_PANEL) {
        set_timer(d.hwnd.get(), T_SEARCH, 60);
        post(d.hwnd.get(), WM_TIMER, T_SEARCH, 0);
    }
}

/// No window animations, no border, no Windows rounding, and not shown while peeking at the desktop.
pub fn style_window(h: Wnd) {
    dwm_set(h, 3, 1);
    dwm_set(h, 12, 1);
    dwm_set(h, 34, 0xFFFFFFFE);
    dwm_set(h, 33, 1);
}

pub fn track_leave(h: Wnd) {
    let mut t = TRACKMOUSEEVENT { cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32, dwFlags: TME_LEAVE, hwndTrack: hw(h), dwHoverTime: 0 };
    unsafe {
        let _ = TrackMouseEvent(&mut t);
    }
}

/// "ctrl+alt+shift+L" -> (modifiers, virtual key) for RegisterHotKey.
fn parse_hotkey(text: &str) -> Option<(u32, u32)> {
    let mut mods = 0x4000; // no repeat
    let mut key = None;
    for part in text.to_lowercase().replace(' ', "").split('+') {
        match part {
            "ctrl" | "control" => mods |= 0x2,
            "alt" => mods |= 0x1,
            "shift" => mods |= 0x4,
            "win" | "windows" => mods |= 0x8,
            p if p.len() == 1 && p.as_bytes()[0].is_ascii_alphanumeric() => key = Some(p.as_bytes()[0].to_ascii_uppercase() as u32),
            p => match p.strip_prefix('f').and_then(|n| n.parse::<u32>().ok()) {
                Some(n @ 1..=24) => key = Some(0x6F + n),
                _ => return None,
            },
        }
    }
    key.map(|k| (mods, k))
}

unsafe extern "system" fn wndproc(h: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    DOING.store(msg & 0xFFFF | if msg == WM_TIMER { (wp.0 as u32) << 16 } else { 0 }, Ordering::Relaxed);
    // a mistake in one handler is logged (see main.rs) and the dock carries on
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| dock().and_then(|d| d.dispatch(wnd(h), msg, wp.0, lp.0))));
    match r {
        Ok(Some(v)) => LRESULT(v),
        _ => DefWindowProcW(h, msg, wp, lp),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hotkeys() {
        assert_eq!(parse_hotkey("ctrl+alt+shift+L"), Some((0x4007, 0x4C)));
        assert_eq!(parse_hotkey("Win + F12"), Some((0x4008, 0x7B)));
        assert_eq!(parse_hotkey("ctrl+nonsense"), None);
        assert_eq!(parse_hotkey(""), None);
    }

    #[test]
    fn rounding_matches_python() {
        assert_eq!((rnd(10.5), rnd(11.5), rnd(87.5), rnd(-0.5)), (10, 12, 88, 0));
    }

    #[test]
    fn mouse_positions_can_be_negative() {
        assert_eq!((lo(0xFFFE_FFFFu32 as isize), hi(0xFFFE_FFFFu32 as isize)), (-1, -2));
    }
}
