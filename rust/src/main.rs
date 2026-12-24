//! GlassDock, a small, centred, glass taskbar for Windows 11. This is the Rust version; glassdock.py is the Python one. They
//! look and work the same, share their settings, and starting either one takes over from the other.
#![windows_subsystem = "windows"]

mod apps;
mod bluetooth;
mod brightness;
mod config;
mod dock;
mod draw;
mod dropdown;
mod focus;
mod gfx;
mod glass;
mod groups;
mod icons;
mod logfile;
mod menu;
mod menus;
mod network;
mod panel;
mod preview;
mod state;
mod switcher;
mod sysinfo;
mod taskbar;
mod theme;
mod touchpad;
mod usage;
mod win;

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::time::Duration;

use windows::core::{w, PCWSTR};
use windows::Win32::Foundation::{CloseHandle, HMODULE, WAIT_OBJECT_0};
use windows::Win32::System::Com::{CoInitializeEx, COINIT_APARTMENTTHREADED};
use windows::Win32::System::Console::{AttachConsole, GetStdHandle, ATTACH_PARENT_PROCESS, STD_OUTPUT_HANDLE};
use windows::Win32::System::Diagnostics::Debug::{SetUnhandledExceptionFilter, EXCEPTION_POINTERS};
use windows::Win32::System::LibraryLoader::{
    GetModuleFileNameW, GetModuleHandleExW, GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS, GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
};
use windows::Win32::System::Threading::*;
use windows::Win32::UI::HiDpi::{SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, WM_CLOSE};

use crate::config::Config;
use crate::dock::{Dock, CLS_MAIN, HEARTBEAT, WM_APP_HANDOVER};
use crate::win::*;

const HELP: &str = "GlassDock, a small, centred, glass taskbar for Windows 11.

  GlassDock.exe             start the dock, or restart it
  GlassDock.exe --quit      stop it and bring the Windows taskbar back
  GlassDock.exe --restore   the same, also after a crash
  GlassDock.exe --state     what the running dock is doing
  GlassDock.exe --dump      what the dock sees on this PC";

fn main() {
    logfile::init();
    std::panic::set_hook(Box::new(|p| {
        // a mistake that repeats with every redraw shouldn't fill the log
        static SEEN: AtomicU32 = AtomicU32::new(0);
        if SEEN.fetch_add(1, Ordering::Relaxed) < 50 {
            log!("error: {p}");
        }
    }));
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    gfx::start();
    let arg = std::env::args().nth(1).unwrap_or_default();
    if !arg.is_empty() {
        use_console();
    }
    match arg.as_str() {
        "" => run(),
        "--state" => state::print_state(),
        "--dump" => state::dump(),
        "--quit" => {
            if !stop_running(false) {
                println!("GlassDock is not running.");
            }
        }
        "--restore" => {
            stop_running(false);
            state::restore_taskbar();
            println!("Windows taskbar restored.");
        }
        _ => println!("{HELP}"),
    }
}

/// A windowed program has no console of its own: write to the one it was started from.
fn use_console() {
    unsafe {
        if GetStdHandle(STD_OUTPUT_HANDLE).map_or(true, |h| h.is_invalid()) {
            let _ = AttachConsole(ATTACH_PARENT_PROCESS);
        }
    }
}

fn run() {
    stop_running(true);
    unsafe { SetUnhandledExceptionFilter(Some(on_crash)) };
    let cfg = Config::load();
    let ran = std::panic::catch_unwind(|| match Dock::create(cfg) {
        Ok(d) => {
            RUNNING.store(true, Ordering::Relaxed);
            d.run();
            RUNNING.store(false, Ordering::Relaxed);
            Ok(())
        }
        Err(e) => Err(e),
    });
    let error = match ran {
        Ok(Ok(())) => return,
        Ok(Err(e)) => e,
        Err(_) => "the dock's own code failed".into(),
    };
    log!("fatal: {error}");
    match dock::dock() {
        Some(d) => d.emergency_restore(),
        None => taskbar::show_all(),
    }
    let text = format!(
        "GlassDock stopped because of an error. Your Windows taskbar is back.\n\nDetails: {}",
        logfile::log_path().display()
    );
    unsafe { MessageBoxW(None, PCWSTR(wide(&text).as_ptr()), w!("GlassDock"), MB_ICONERROR) };
}

/// Ask a running dock (either version) to quit. On a handover it leaves the Windows taskbar hidden for the next dock.
fn stop_running(handover: bool) -> bool {
    let h = find_window(CLS_MAIN, None);
    if h == 0 {
        return false;
    }
    let pid = window_pid(h);
    // wait for the process itself, not just its window: a dock inside a dialog's own message loop (the Open dialog) can lose
    // its window and still run, keeping its other windows on screen
    let process = unsafe { OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_TERMINATE, false, pid) };
    post(h, if handover { WM_APP_HANDOVER } else { WM_CLOSE }, 0, 0);
    match process {
        Ok(p) => unsafe {
            if WaitForSingleObject(p, 5000) != WAIT_OBJECT_0 {
                let _ = TerminateProcess(p, 1);
                WaitForSingleObject(p, 2000);
                log!("the running dock (pid {pid}) did not quit in 5 s; ended it");
            }
            let _ = CloseHandle(p);
        },
        Err(_) => {
            for _ in 0..100 {
                std::thread::sleep(Duration::from_millis(50));
                if find_window(CLS_MAIN, None) == 0 {
                    break;
                }
            }
        }
    }
    true
}

static RUNNING: AtomicBool = AtomicBool::new(false);

/// The last thing that runs when the dock crashes inside Windows' code: note where, bring the Windows taskbar back, and start
/// a new dock, unless this one had only just started.
unsafe extern "system" fn on_crash(info: *const EXCEPTION_POINTERS) -> i32 {
    static ONCE: AtomicBool = AtomicBool::new(false);
    if !ONCE.swap(true, Ordering::SeqCst) {
        if let Some(r) = info.as_ref().and_then(|i| i.ExceptionRecord.as_ref()) {
            log!("crashed: 0x{:08x} at {}; {}", r.ExceptionCode.0, place(r.ExceptionAddress as usize), dock::doing());
        }
        if RUNNING.load(Ordering::Relaxed) {
            state::restore_taskbar();
            if HEARTBEAT.load(Ordering::Relaxed) > 60 {
                if let Ok(me) = std::env::current_exe() {
                    log!("starting a new dock");
                    let _ = std::process::Command::new(me).spawn();
                }
            }
        }
    }
    1 // end the process, without Windows' error dialog
}

/// "gdiplus.dll+0x1234"
unsafe fn place(address: usize) -> String {
    let mut m = HMODULE::default();
    let how = GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT;
    if GetModuleHandleExW(how, PCWSTR(address as *const u16), &mut m).is_err() {
        return format!("0x{address:x}");
    }
    let mut b = [0u16; 512];
    GetModuleFileNameW(m, &mut b);
    let path = from_wide(&b);
    format!("{}+0x{:x}", path.rsplit('\\').next().unwrap_or("?"), address - m.0 as usize)
}
