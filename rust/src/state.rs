//! What the dock is doing right now (`--state`), what it can see of this PC (`--dump`), and putting Windows' own taskbar and
//! panels back. The state text is the same as the Python version's, so the test scripts in dev\ work with either.

use std::collections::BTreeSet;
use std::fs;

use windows::Win32::Foundation::{LPARAM, WPARAM};
use windows::Win32::System::ProcessStatus::{K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
use windows::Win32::System::Threading::GetCurrentProcess;
use windows::Win32::UI::WindowsAndMessaging::{SendMessageTimeoutW, SMTO_ABORTIFHUNG};

use crate::apps::{task_windows, WinInfo};
use crate::config::{Config, APPS_FOLDER};
use crate::dock::{Dock, Kind, Part, CLS_MAIN, WM_APP_STATE};
use crate::groups::{cut, pin_target};
use crate::logfile::{app_dir, stamp};
use crate::sysinfo::{Net, Status, SysInfo};
use crate::taskbar::{self, TaskbarControl};
use crate::win::*;
use crate::{icons, log};

pub const NAME: &str = concat!("GlassDock ", env!("CARGO_PKG_VERSION"), " (Rust)");

/// Megabytes: in RAM, and private to the dock.
fn memory() -> (f64, f64) {
    let mut m = PROCESS_MEMORY_COUNTERS::default();
    let n = std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    unsafe {
        let _ = K32GetProcessMemoryInfo(GetCurrentProcess(), &mut m, n);
    }
    (m.WorkingSetSize as f64 / 1048576.0, m.PagefileUsage as f64 / 1048576.0)
}

fn yes(b: bool) -> &'static str {
    if b {
        "True"
    } else {
        "False"
    }
}

fn or_none<T: std::fmt::Display>(v: Option<T>) -> String {
    v.map_or("None".into(), |v| v.to_string())
}

fn base_name(path: &str) -> &str {
    path.rsplit('\\').next().unwrap_or(path)
}

fn net(st: &Status) -> &'static str {
    match st.net {
        Net::Wifi => "wifi",
        Net::Ethernet => "ethernet",
        Net::Offline => "offline",
    }
}

fn battery(st: &Status) -> String {
    st.battery.map_or("None".into(), |b| format!("({}, {}, {})", b.percent, yes(b.charging), yes(b.saver)))
}

impl Dock {
    pub fn write_state(&self) {
        let (working, private) = memory();
        let groups = self.group_list();
        let flashing: BTreeSet<String> =
            groups.iter().filter(|g| g.wins().iter().any(|h| self.flashing.borrow().contains_key(h))).map(|g| g.name()).collect();
        let time = stamp();
        let mut out = vec![
            format!("{NAME} state at {}", &time[11..]),
            format!("memory: working set {working:.1} MB, private {private:.1} MB"),
            format!(
                "scale {:.2}  dock {}x{} at ({},{})  hidden-for-fullscreen={}  autohide-offset={:.0}",
                self.s(),
                self.body_w.get(),
                self.body_h.get(),
                self.bx.get(),
                self.by.get(),
                yes(self.fs_hidden.get()),
                self.hide_offset.get()
            ),
            format!("windows taskbar: hidden={}", yes(self.taskbar.active())),
            format!("active app: {}", self.active.borrow().as_ref().map_or("-".into(), |g| g.name())),
            format!(
                "animating: {}  flashing: {}",
                yes(self.animating()),
                if flashing.is_empty() { "-".into() } else { flashing.into_iter().collect::<Vec<_>>().join(", ") }
            ),
        ];
        // where each button's centre is on screen (for test scripts that click the dock)
        let left = (self.win_x.get() + self.side_pad.get()) as f32;
        let (mut buttons, mut seps) = (Vec::new(), 0);
        for it in self.items() {
            let name = match it.kind {
                Kind::App => continue,
                Kind::Sep => {
                    seps += 1;
                    format!("sep{seps}")
                }
                k => k.name().to_string(),
            };
            buttons.push(format!("{name}@{}", (left + it.centre()) as i32));
            if it.kind == Kind::Status {
                for (part, name) in [(Part::Load, "load"), (Part::Speed, "speed")] {
                    if let Some((x, w)) = self.status_part_at(part) {
                        buttons.push(format!("{name}@{}", (left + it.x as f32 + x + w / 2.0) as i32));
                    }
                }
            }
        }
        out.push(format!("buttons: {}", buttons.join("  ")));
        out.push("apps:".into());
        for g in &groups {
            let x = self.items().iter().find(|i| i.group.as_ref().is_some_and(|o| o.key == g.key)).map(|i| (left + i.centre()) as i32);
            let x = x.map_or("?".into(), |x| x.to_string());
            out.push(format!("  {:<28} pinned={:<5} key={} x={x}", cut(&g.name(), 28), yes(g.pinned()), g.key));
            for h in g.wins() {
                let i = self.wininfo.borrow().get(&h).cloned();
                let (id, exe) = i.map_or(("?".into(), "?".into()), |i| (i.aumid, base_name(&i.exe).to_string()));
                out.push(format!("      {h:<8x} {} | aumid={id} exe={exe}", cut(&window_text(h), 50)));
            }
        }
        let st = self.sys.get();
        out.push(format!(
            "status: net={} signal={} internet={} volume={} muted={} battery={} time={} {}",
            net(&st),
            or_none(st.signal),
            yes(st.internet),
            or_none(st.volume),
            yes(st.muted),
            battery(&st),
            st.time,
            st.date
        ));
        let (down, up) = self.sys.speed.get();
        out.push(format!("speed: down={down:.0} up={up:.0} bytes/s, shown as \"{}\" / \"{}\"", st.down, st.up));
        out.push(format!("list: {}", self.panel().state()));
        if let Err(e) = fs::write(app_dir().join("state.txt"), out.join("\n") + "\n") {
            log!("could not write the state: {e}");
        }
    }
}

/// Ask the running dock (either version) for its state and print it.
pub fn print_state() {
    let h = find_window(CLS_MAIN, None);
    if h == 0 {
        return println!("GlassDock is not running.");
    }
    let mut answer = 0usize;
    unsafe { SendMessageTimeoutW(hw(h), WM_APP_STATE, WPARAM(0), LPARAM(0), SMTO_ABORTIFHUNG, 3000, Some(&mut answer)) };
    match fs::read_to_string(app_dir().join("state.txt")) {
        Ok(t) => println!("{t}"),
        Err(e) => println!("no state: {e}"),
    }
}

/// What the dock sees on this PC, without starting it.
pub fn dump() {
    let (m, scale) = primary_monitor();
    println!("{NAME}");
    println!("monitor ({}, {}, {}, {}) scale {scale}", m.left, m.top, m.right, m.bottom);
    println!("taskbar autohide state {}", taskbar::state());
    println!("\npins:");
    for p in Config::load().pins() {
        let (_, exe) = pin_target(&p);
        let from = if p.get("aumid").is_empty() { p.get("path").to_string() } else { format!("{APPS_FOLDER}{}", p.get("aumid")) };
        let icon = icons::shell_image(&from, 64).map_or("None".into(), |i| format!("({}, {})", i.w, i.h));
        println!("  {:<22} aumid={:<45} exe={exe} icon={icon}", p.get("name"), p.get("aumid"));
    }
    println!("\ntask windows:");
    for h in task_windows(&Default::default()) {
        let i = WinInfo::new(h);
        let class = cut(&class_name(h), 26);
        println!("  {h:<8x} {class:<26} aumid={:<42} exe={} | {}", cut(&i.aumid, 42), base_name(&i.exe), cut(&window_text(h), 40));
    }
    let sys = SysInfo::new();
    sys.poll_all();
    let st = sys.get();
    println!("\nnetwork {} {:?} signal {} internet {}", net(&st), st.ssid, or_none(st.signal), yes(st.internet));
    println!("volume {} muted {}", or_none(st.volume), yes(st.muted));
    println!("battery {}", battery(&st));
    println!("clock {} | {} | {}", st.time, st.date, sys.long_date.borrow());
}

/// Put Windows' calendar and notifications panel back where Windows keeps it: against the right edge, just above the taskbar.
/// Windows doesn't place that panel itself when it opens; it reuses wherever the panel was last moved, and the dock moves it
/// above itself. Without this it would open too low (over the taskbar) and cut off at the top. Start, Search and Quick
/// Settings are placed afresh by Windows each time, so they need nothing.
pub fn restore_shell_panels() {
    let h = find_window("Windows.UI.Core.CoreWindow", Some("Notification Center"));
    if h == 0 || (is_visible(h) && !is_cloaked(h)) {
        return; // missing, or open right now (moving it then would close it)
    }
    let (m, _) = primary_monitor();
    let bar = find_window("Shell_TrayWnd", None);
    let bar_h = if bar != 0 {
        let r = window_rect(bar);
        (r.bottom - r.top).min((m.bottom - m.top) / 4).max(0)
    } else {
        0
    };
    let r = window_rect(h);
    let w = r.right - r.left;
    let want = (m.right - w, m.top, m.right, m.bottom - bar_h);
    if w > 0 && (r.left, r.top, r.right, r.bottom) != want {
        set_pos(h, 0, want.0, want.1, w, want.3 - want.1, NOACTIVATE | NOZORDER);
        log!("notifications panel moved back to {want:?}");
    }
}

/// Bring the Windows taskbar back, even if the dock was force-closed or crashed.
pub fn restore_taskbar() {
    TaskbarControl::default().release(&Config::load(), false);
    restore_shell_panels();
}
