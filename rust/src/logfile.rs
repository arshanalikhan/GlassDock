//! The log, %APPDATA%\GlassDock\glassdock.log. The Python version writes to the same file.

use std::fs;
use std::io::Write;
use std::path::PathBuf;
use std::sync::OnceLock;

use windows::Win32::System::SystemInformation::GetLocalTime;

pub fn app_dir() -> &'static PathBuf {
    static DIR: OnceLock<PathBuf> = OnceLock::new();
    DIR.get_or_init(|| {
        let base = std::env::var_os("APPDATA").or_else(|| std::env::var_os("USERPROFILE")).unwrap_or_default();
        PathBuf::from(base).join("GlassDock")
    })
}

pub fn log_path() -> PathBuf {
    app_dir().join("glassdock.log")
}

/// Create the folder, and start a new log once the old one passes 512 KB.
pub fn init() {
    let _ = fs::create_dir_all(app_dir());
    if fs::metadata(log_path()).map(|m| m.len() > 512 * 1024).unwrap_or(false) {
        let _ = fs::remove_file(log_path());
    }
}

/// "2026-12-24 22:07:44", local time.
pub fn stamp() -> String {
    let t = unsafe { GetLocalTime() };
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond)
}

pub fn write(text: &str) {
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(log_path()) {
        let _ = f.write_all(format!("{} {}\n", stamp(), text).as_bytes());
    }
}

/// Set GLASSDOCK_DEBUG=1 before starting the dock to log focus hand-offs and what each click decides.
pub fn debugging() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| std::env::var("GLASSDOCK_DEBUG").map(|v| v == "1").unwrap_or(false))
}

#[macro_export]
macro_rules! log {
    ($($t:tt)*) => { $crate::logfile::write(&format!($($t)*)) };
}

#[macro_export]
macro_rules! debug {
    ($($t:tt)*) => { if $crate::logfile::debugging() { $crate::logfile::write(&format!("[debug] {}", format!($($t)*))) } };
}
