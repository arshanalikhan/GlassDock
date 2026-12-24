//! Settings, %APPDATA%\GlassDock\config.json. The Python version uses the same file, so settings carry over.

use std::cell::{Cell, RefCell};
use std::fs;
use std::path::PathBuf;
use std::time::UNIX_EPOCH;

use serde_json::{json, Map, Value};

use crate::log;
use crate::logfile::app_dir;
use crate::win::*;

pub const APPS_FOLDER: &str = r"shell:AppsFolder\";

pub struct Config {
    map: RefCell<Map<String, Value>>,
    /// When we last wrote the file ourselves, so our own saves aren't read back.
    saved: Cell<f64>,
}

/// An app kept on the dock: a name, plus an app ID or a path.
#[derive(Clone)]
pub struct Pin(pub Map<String, Value>);

impl Pin {
    pub fn new(name: &str, aumid: &str, path: &str) -> Pin {
        let mut m = Map::new();
        m.insert("name".into(), json!(name));
        if !path.is_empty() {
            m.insert("path".into(), json!(path));
        }
        if !aumid.is_empty() || !path.is_empty() {
            m.insert("aumid".into(), json!(aumid));
        }
        Pin(m)
    }

    pub fn get(&self, key: &str) -> &str {
        self.0.get(key).and_then(Value::as_str).unwrap_or("")
    }

    pub fn key(&self) -> String {
        let id = ["aumid", "path", "name"].iter().map(|k| self.get(k)).find(|v| !v.is_empty()).unwrap_or("?");
        format!("pin:{}", id.to_lowercase())
    }
}

fn defaults() -> Map<String, Value> {
    let v = json!({
        "icon_size": 30,
        "magnify": true,
        "magnify_amount": 0.45,
        "labels": true,
        "previews": true,
        "theme": "auto",                    // auto | dark | light
        "frosted": false,                   // stronger tint (more frosted, less see-through)
        "corner_radius": 18,                // in effective pixels; needs live glass (otherwise Windows' 8 is used)
        "autohide": true,                   // hide only while the active window needs the space
        "reserve_space": false,             // reserving space shrinks the desktop, which rearranges desktop icons
        "hide_windows_taskbar": true,
        "show_search": true,
        "show_taskview": false,
        "show_battery_percent": true,
        "show_date": true,
        "show_settings_button": true,       // a gear at the right end that opens the dock's menu
        "fix_stuck_on_top": true,           // an app stuck always-on-top hides apps the dock opens: turn that off
        "show_speed": true,                 // internet speed left of the Wi-Fi icon
        "touchpad_corners": {},             // {"top-left": "shell:AppsFolder\\<app id>"}: a quick tap there opens it
        "touchpad_double_tap": false,
        "touchpad_edge_swipes": true,       // slide along the touchpad's top edge: volume; bottom edge: brightness
        "touchpad_slide_speed": "normal",   // slow | normal | fast
        "touchpad_slide_reverse": false,    // true: sliding left turns volume and brightness up
        "touchpad_holds": {},               // {"bottom-left": "glassdock:play-pause"}: press and hold a corner
        "show_cpu_ram": true,               // CPU and memory use, left of the internet speed
        "speed_bits": false,                // false: KB/s, then MB/s from 1024 KB/s; true: Mbps
        "last_app_hotkey": "ctrl+alt+shift+L",
        "switch_animation": true,
        "start_with_windows": false,
        "margin": 8,
        "pins": null
    });
    match v {
        Value::Object(m) => m,
        _ => Map::new(),
    }
}

pub fn config_path() -> PathBuf {
    app_dir().join("config.json")
}

pub fn modified(p: &PathBuf) -> f64 {
    fs::metadata(p).and_then(|m| m.modified()).ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

impl Config {
    pub fn load() -> Config {
        let mut map = defaults();
        match fs::read_to_string(config_path()) {
            Ok(t) => match serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')) {
                Ok(Value::Object(file)) => map.extend(file),
                Ok(_) => {}
                Err(e) => log!("config unreadable, using defaults: {e}"),
            },
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => log!("config unreadable, using defaults: {e}"),
        }
        let cfg = Config { map: RefCell::new(map), saved: Cell::new(0.0) };
        if !cfg.get("pins").is_array() {
            cfg.set_pins(&default_pins());
            cfg.save();
        }
        cfg
    }

    /// Read the file again after someone edited it. With a mistake in it, the settings stay as they are.
    pub fn reload(&self) -> Result<(), String> {
        let text = fs::read_to_string(config_path()).map_err(|e| e.to_string())?;
        let Value::Object(file) = serde_json::from_str(text.trim_start_matches('\u{feff}')).map_err(|e| e.to_string())? else {
            return Err("it isn't a list of settings".into());
        };
        let mut new = defaults();
        new.extend(file);
        if !new.get("pins").is_some_and(Value::is_array) {
            new.insert("pins".into(), self.get("pins"));
        }
        *self.map.borrow_mut() = new;
        Ok(())
    }

    pub fn save(&self) {
        let text = serde_json::to_string_pretty(&*self.map.borrow()).unwrap_or_default();
        let (p, tmp) = (config_path(), app_dir().join("config.json.tmp"));
        match fs::write(&tmp, text).and_then(|_| fs::rename(&tmp, &p)) {
            Ok(_) => self.saved.set(modified(&p)),
            Err(e) => log!("could not save config: {e}"),
        }
    }

    pub fn saved_at(&self) -> f64 {
        self.saved.get()
    }

    pub fn get(&self, key: &str) -> Value {
        self.map.borrow().get(key).cloned().unwrap_or(Value::Null)
    }

    pub fn set(&self, key: &str, v: Value) {
        self.map.borrow_mut().insert(key.into(), v);
    }

    pub fn take(&self, key: &str) -> Option<Value> {
        self.map.borrow_mut().shift_remove(key)
    }

    /// On or off. Anything that isn't false, 0 or empty counts as on.
    pub fn flag(&self, key: &str) -> bool {
        match self.map.borrow().get(key) {
            None | Some(Value::Null) => false,
            Some(Value::Bool(b)) => *b,
            Some(Value::Number(n)) => n.as_f64() != Some(0.0),
            Some(Value::String(s)) => !s.is_empty(),
            Some(Value::Array(a)) => !a.is_empty(),
            Some(Value::Object(o)) => !o.is_empty(),
        }
    }

    pub fn num(&self, key: &str) -> f32 {
        self.map.borrow().get(key).and_then(Value::as_f64).unwrap_or(0.0) as f32
    }

    pub fn text(&self, key: &str) -> String {
        self.map.borrow().get(key).and_then(Value::as_str).unwrap_or("").to_string()
    }

    pub fn pins(&self) -> Vec<Pin> {
        match self.map.borrow().get("pins") {
            Some(Value::Array(a)) => a.iter().filter_map(|v| v.as_object().cloned().map(Pin)).collect(),
            _ => Vec::new(),
        }
    }

    pub fn set_pins(&self, pins: &[Pin]) {
        self.set("pins", Value::Array(pins.iter().map(|p| Value::Object(p.0.clone())).collect()));
    }
}

// ------------------------------------------------------------------------------------------------ first-run pins

/// Names in the taskbar's own list of pins, in order. It's a binary blob with file names and app IDs in it.
fn taskband_names() -> Vec<String> {
    let Some(blob) = reg_bytes(r"Software\Microsoft\Windows\CurrentVersion\Explorer\Taskband", "Favorites") else { return Vec::new() };
    let mut found: Vec<(usize, String)> = Vec::new();
    for start in 0..2 {
        let mut run = String::new();
        let mut at = 0;
        for (i, c) in blob.get(start..).unwrap_or(&[]).chunks_exact(2).chain(std::iter::once(&[0u8, 0][..])).enumerate() {
            let ch = u16::from_le_bytes([c[0], c[1]]);
            if (0x20..=0x7e).contains(&ch) {
                if run.is_empty() {
                    at = i * 2 + start;
                }
                run.push(ch as u8 as char);
            } else {
                if run.len() >= 4 {
                    found.push((at, std::mem::take(&mut run)));
                }
                run.clear();
            }
        }
    }
    found.sort();
    let mut out: Vec<String> = Vec::new();
    for (_, n) in found {
        if (n.to_lowercase().ends_with(".lnk") || is_store_id(&n)) && !out.contains(&n) {
            out.push(n);
        }
    }
    out
}

/// "Publisher.App_8wekyb3d8bbwe!App"
fn is_store_id(s: &str) -> bool {
    let word = |t: &str| !t.is_empty() && t.chars().all(|c| c.is_alphanumeric() || "_.-".contains(c));
    let Some((family, app)) = s.split_once('!') else { return false };
    let Some((name, hash)) = family.rsplit_once('_') else { return false };
    word(name) && word(app) && hash.len() == 13 && hash.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
}

/// Pins of the real Windows taskbar, in order.
fn windows_taskbar_pins() -> Vec<Pin> {
    let folder = PathBuf::from(std::env::var_os("APPDATA").unwrap_or_default())
        .join(r"Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar");
    let order = taskband_names();
    let mut links: Vec<String> = fs::read_dir(&folder)
        .map(|d| d.flatten().filter_map(|e| e.file_name().into_string().ok()).filter(|n| n.to_lowercase().ends_with(".lnk")).collect())
        .unwrap_or_default();
    links.sort_by_key(|n| order.iter().position(|o| o.eq_ignore_ascii_case(n)).unwrap_or(999));
    let mut pins: Vec<Pin> = links
        .iter()
        .map(|n| {
            let path = folder.join(n).to_string_lossy().into_owned();
            Pin::new(&n[..n.len() - 4], &file_property(&path, &PKEY_APP_ID), &path)
        })
        .collect();
    for id in order.iter().filter(|n| n.contains('!')) {
        let full = format!("{APPS_FOLDER}{id}");
        if shell_item_exists(&full) {
            let name = shell_display_name(&full);
            pins.push(Pin::new(if name.is_empty() { id } else { &name }, id, ""));
        }
    }
    pins
}

pub fn default_pins() -> Vec<Pin> {
    let mut pins: Vec<Pin> = Vec::new();
    let mut seen: Vec<String> = Vec::new();
    let mut add = |p: Pin| {
        let mut ids = vec![p.key()];
        if !p.get("aumid").is_empty() {
            ids.push(format!("aumid:{}", p.get("aumid").to_lowercase()));
        }
        if !ids.iter().any(|i| seen.contains(i)) {
            seen.extend(ids);
            pins.push(p);
        }
    };
    add(Pin::new("File Explorer", "Microsoft.Windows.Explorer", ""));
    windows_taskbar_pins().into_iter().for_each(&mut add);
    for (name, id) in [("Microsoft Edge", "MSEdge"), ("Google Chrome", "Chrome")] {
        if shell_item_exists(&format!("{APPS_FOLDER}{id}")) {
            add(Pin::new(name, id, ""));
        }
    }
    pins
}

// ------------------------------------------------------------------------------------------------ start with Windows

const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
const APPROVED_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run";
const APP: &str = "GlassDock";

/// True when the dock is switched off in Windows' own start-up list (Settings > Apps > Startup, or Task Manager).
/// The Run entry stays, but Windows skips it. An odd first byte means off.
pub fn autostart_blocked() -> bool {
    reg_bytes(APPROVED_KEY, APP).and_then(|b| b.first().map(|b| b & 1 == 1)).unwrap_or(false)
}

/// Switch the dock back on in Windows' own start-up list.
pub fn unblock_autostart() {
    let on = [2u8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
    if !reg_set(APPROVED_KEY, APP, windows::Win32::System::Registry::REG_BINARY, &on) {
        log!("could not switch auto-start on in Windows' start-up list");
    }
}

pub fn set_autostart(on: bool) {
    if on {
        match std::env::current_exe() {
            Ok(p) => {
                if !reg_set_text(RUN_KEY, APP, &format!("\"{}\"", p.display())) {
                    log!("autostart change failed");
                }
            }
            Err(e) => log!("autostart change failed: {e}"),
        }
    } else {
        reg_delete(RUN_KEY, APP);
    }
}
