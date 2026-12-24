//! Network, volume, battery, clock, internet speed, CPU and memory, read straight from Windows.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::c_void;
use std::sync::OnceLock;
use std::time::Duration;

use windows::core::PCWSTR;
use windows::Win32::Devices::Bluetooth::*;
use windows::Win32::Foundation::*;
use windows::Win32::Globalization::*;
use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
use windows::Win32::Media::Audio::*;
use windows::Win32::NetworkManagement::IpHelper::{FreeMibTable, GetIfTable2, MIB_IF_TABLE2};
use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_ALL};
use windows::Win32::System::Power::{GetSystemPowerStatus, SYSTEM_POWER_STATUS};
use windows::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
use windows::Win32::System::Threading::GetSystemTimes;

pub use crate::network::Net;
use crate::network::Watcher;
use crate::win::{from_wide, now};

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Battery {
    pub percent: u32,
    pub charging: bool,
    pub saver: bool,
}

/// Everything the dock shows about the PC. Two equal copies mean nothing needs redrawing.
#[derive(Clone, PartialEq, Debug)]
pub struct Status {
    pub net: Net,
    pub ssid: String,
    /// 0..100, or None if Windows won't say.
    pub signal: Option<u32>,
    pub internet: bool,
    /// 0..1, or None without an audio device.
    pub volume: Option<f32>,
    pub muted: bool,
    pub battery: Option<Battery>,
    pub time: String,
    pub date: String,
    pub down: String,
    pub up: String,
    pub cpu: String,
    pub ram: String,
}

pub struct SysInfo {
    network: Watcher,
    audio: Option<IMMDeviceEnumerator>,
    st: RefCell<Status>,
    pub long_date: RefCell<String>,
    /// The connected network as Windows lists it.
    pub net_name: RefCell<String>,
    pub speed_on: Cell<bool>,
    pub bits: Cell<bool>,
    /// Bytes a second over the last tick, down and up.
    pub speed: Cell<(f64, f64)>,
    /// Bytes since the last tick, down and up (for the per-network totals).
    pub delta: Cell<(u64, u64)>,
    last_octets: RefCell<Option<HashMap<u64, (u64, u64)>>>,
    last_read: Cell<f64>,
    /// Microphone: on, muted, or None if there's none.
    pub mic: Cell<Option<bool>>,
    pub cpu: Cell<Option<f64>>,
    /// Percent in use, bytes in use, bytes in all.
    pub ram: Cell<Option<(u32, u64, u64)>>,
    cpu_times: Cell<Option<(u64, u64)>>,
}

impl SysInfo {
    pub fn new() -> SysInfo {
        SysInfo {
            network: Watcher::start(),
            audio: unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }.ok(),
            st: RefCell::new(Status {
                net: Net::Offline,
                ssid: String::new(),
                signal: None,
                internet: false,
                volume: None,
                muted: false,
                battery: None,
                time: String::new(),
                date: String::new(),
                down: String::new(),
                up: String::new(),
                cpu: String::new(),
                ram: String::new(),
            }),
            long_date: RefCell::default(),
            net_name: RefCell::default(),
            speed_on: Cell::new(true),
            bits: Cell::new(false),
            speed: Cell::new((0.0, 0.0)),
            delta: Cell::new((0, 0)),
            last_octets: RefCell::new(None),
            last_read: Cell::new(0.0),
            mic: Cell::new(None),
            cpu: Cell::new(None),
            ram: Cell::new(None),
            cpu_times: Cell::new(None),
        }
    }

    /// A copy of what's shown now.
    pub fn get(&self) -> Status {
        self.st.borrow().clone()
    }

    pub fn poll_all(&self) {
        self.poll_clock();
        self.poll_volume();
        self.poll_battery();
        self.network.wait(Duration::from_millis(700));
        self.take_network();
    }

    pub fn poll_clock(&self) {
        let null = PCWSTR::null();
        let mut b = [0u16; 80];
        unsafe {
            GetTimeFormatEx(null, TIME_NOSECONDS, None, null, Some(&mut b));
            let time = from_wide(&b);
            GetDateFormatEx(null, DATE_SHORTDATE, None, null, Some(&mut b), null);
            let date = from_wide(&b);
            GetDateFormatEx(null, DATE_LONGDATE, None, null, Some(&mut b), null);
            *self.long_date.borrow_mut() = from_wide(&b);
            let mut st = self.st.borrow_mut();
            st.time = time;
            st.date = date;
        }
    }

    // -------------------------------------------------------------------------------------------- CPU and memory

    /// CPU use over the last tick (Windows' idle, kernel and user times for all cores; kernel time includes idle) and
    /// memory in use, as Task Manager's Performance page counts them.
    pub fn poll_load(&self) {
        let (mut i, mut k, mut u) = (FILETIME::default(), FILETIME::default(), FILETIME::default());
        let n = |t: FILETIME| (t.dwHighDateTime as u64) << 32 | t.dwLowDateTime as u64;
        if unsafe { GetSystemTimes(Some(&mut i), Some(&mut k), Some(&mut u)) }.is_ok() {
            let cur = (n(i), n(k) + n(u));
            if let Some(prev) = self.cpu_times.replace(Some(cur)) {
                if cur.1 > prev.1 {
                    let (total, idle) = ((cur.1 - prev.1) as f64, (cur.0 - prev.0) as f64);
                    self.cpu.set(Some((100.0 * (total - idle) / total).clamp(0.0, 100.0)));
                }
            }
        }
        let mut ms = MEMORYSTATUSEX { dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32, ..Default::default() };
        if unsafe { GlobalMemoryStatusEx(&mut ms) }.is_ok() {
            self.ram.set(Some((ms.dwMemoryLoad, ms.ullTotalPhys - ms.ullAvailPhys, ms.ullTotalPhys)));
        }
        let mut st = self.st.borrow_mut();
        st.cpu = self.cpu.get().map(|c| format!("{:.0}%", c)).unwrap_or("–".into());
        st.ram = self.ram.get().map(|r| format!("{}%", r.0)).unwrap_or("–".into());
    }

    // -------------------------------------------------------------------------------------------- internet speed

    pub fn set_speed_options(&self, on: bool, bits: bool) {
        self.speed_on.set(on);
        self.bits.set(bits);
        if !on {
            *self.last_octets.borrow_mut() = None;
        }
        self.show_speed();
    }

    fn show_speed(&self) {
        let (d, u) = self.speed.get();
        let text = |v| if self.speed_on.get() { format_speed(v, self.bits.get()) } else { String::new() };
        let mut st = self.st.borrow_mut();
        st.down = text(d);
        st.up = text(u);
    }

    /// Download and upload speed over the last tick, from Windows' own traffic counters. Only real adapters count:
    /// hardware interfaces that are up and aren't filter layers (which repeat the same bytes). Each is compared with
    /// its own last reading, so an adapter that connects or resets doesn't show its whole history as one burst.
    pub fn poll_speed(&self) {
        self.delta.set((0, 0));
        let t = now();
        let mut cur = HashMap::new();
        unsafe {
            let mut table: *mut MIB_IF_TABLE2 = std::ptr::null_mut();
            if GetIfTable2(&mut table).is_err() || table.is_null() {
                return;
            }
            let rows = std::slice::from_raw_parts((*table).Table.as_ptr(), (*table).NumEntries as usize);
            for r in rows {
                let f = r.InterfaceAndOperStatusFlags._bitfield;
                if f & 1 != 0 && f & 2 == 0 && r.OperStatus.0 == 1 && r.Type != 24 {
                    cur.insert(r.InterfaceLuid.Value, (r.InOctets, r.OutOctets)); // (24 = loopback)
                }
            }
            FreeMibTable(table as *const c_void);
        }
        let dt = t - self.last_read.replace(t);
        let prev = self.last_octets.replace(Some(cur.clone()));
        if let (Some(prev), true) = (prev, dt > 0.0) {
            let (mut down, mut up) = (0u64, 0u64);
            for (id, (i, o)) in &cur {
                if let Some((pi, po)) = prev.get(id) {
                    down += i.saturating_sub(*pi);
                    up += o.saturating_sub(*po);
                }
            }
            self.delta.set((down, up));
            self.speed.set((down as f64 / dt, up as f64 / dt));
        }
        self.show_speed();
    }

    // -------------------------------------------------------------------------------------------- sound

    /// The default speakers (or microphone). Role eConsole is the default device, eCommunications the one for calls.
    fn endpoint(&self, flow: EDataFlow, role: ERole) -> Option<IAudioEndpointVolume> {
        unsafe { self.audio.as_ref()?.GetDefaultAudioEndpoint(flow, role).ok()?.Activate(CLSCTX_ALL, None).ok() }
    }

    pub fn poll_volume(&self) {
        let mut v = (None, false);
        if let Some(e) = self.endpoint(eRender, eConsole) {
            unsafe {
                let level = e.GetMasterVolumeLevelScalar().unwrap_or(0.0);
                v = (Some((level * 1000.0).round() / 1000.0), e.GetMute().map(|m| m.as_bool()).unwrap_or(false));
            }
        }
        let mut st = self.st.borrow_mut();
        (st.volume, st.muted) = v;
    }

    pub fn set_volume(&self, level: f32) {
        let level = level.clamp(0.0, 1.0);
        if let Some(e) = self.endpoint(eRender, eConsole) {
            unsafe {
                let _ = e.SetMasterVolumeLevelScalar(level, std::ptr::null());
            }
        }
        let muted = self.st.borrow().muted;
        if level > 0.0 && muted {
            self.set_mute(false);
        }
        self.st.borrow_mut().volume = Some(level);
    }

    pub fn set_mute(&self, muted: bool) {
        if let Some(e) = self.endpoint(eRender, eConsole) {
            unsafe {
                let _ = e.SetMute(muted, std::ptr::null());
            }
        }
        self.st.borrow_mut().muted = muted;
    }

    pub fn poll_mic(&self) {
        let m = self.endpoint(eCapture, eConsole).and_then(|e| unsafe { e.GetMute() }.ok());
        self.mic.set(m.map(|m| !m.as_bool()));
    }

    /// Mute or unmute the microphone: the default one, and the default for calls if that's another one.
    pub fn set_mic(&self, on: bool) {
        for role in [eConsole, eCommunications] {
            if let Some(e) = self.endpoint(eCapture, role) {
                unsafe {
                    let _ = e.SetMute(!on, std::ptr::null());
                }
            }
        }
        self.poll_mic();
    }

    // -------------------------------------------------------------------------------------------- battery, network

    pub fn poll_battery(&self) {
        let mut s = SYSTEM_POWER_STATUS::default();
        let ok = unsafe { GetSystemPowerStatus(&mut s) }.is_ok() && s.BatteryFlag & 128 == 0 && s.BatteryFlag != 255;
        self.st.borrow_mut().battery =
            ok.then(|| Battery { percent: (s.BatteryLifePercent as u32).min(100), charging: s.ACLineStatus == 1, saver: s.SystemStatusFlag == 1 });
    }

    /// Show the latest answer about the network, and ask for a new one.
    pub fn poll_network(&self) {
        self.network.ask();
        self.take_network();
    }

    pub fn take_network(&self) {
        let n = self.network.latest();
        *self.net_name.borrow_mut() = n.name;
        let mut st = self.st.borrow_mut();
        (st.net, st.ssid, st.signal, st.internet) = (n.net, n.ssid, n.signal, n.internet);
    }
}

// ------------------------------------------------------------------------------------------------ Bluetooth

/// Bluetooth radio: on, off, or None if this PC has none. Instant.
pub fn bluetooth_on() -> Option<bool> {
    unsafe {
        let p = BLUETOOTH_FIND_RADIO_PARAMS { dwSize: std::mem::size_of::<BLUETOOTH_FIND_RADIO_PARAMS>() as u32 };
        let mut radio = HANDLE::default();
        match BluetoothFindFirstRadio(&p, &mut radio) {
            Ok(find) => {
                let on = BluetoothIsConnectable(radio).as_bool();
                let _ = CloseHandle(radio);
                let _ = BluetoothFindRadioClose(find);
                Some(on)
            }
            // no radio listed: either no Bluetooth at all, or it's switched off (Windows' radio list still has it)
            Err(_) => bluetooth_radio(None).filter(|on| !on),
        }
    }
}

/// Switch the Bluetooth radio, like Windows' own tile, or only read it (None). Returns its state after. It can take a
/// moment, so call it off the UI thread when switching.
pub fn bluetooth_radio(want: Option<bool>) -> Option<bool> {
    use windows::Devices::Radios::*;
    let find = || -> windows::core::Result<Option<Radio>> {
        for r in Radio::GetRadiosAsync()?.get()? {
            if r.Kind()? == RadioKind::Bluetooth {
                return Ok(Some(r));
            }
        }
        Ok(None)
    };
    let run = move || -> windows::core::Result<Option<bool>> {
        let Some(r) = find()? else { return Ok(None) };
        if let Some(on) = want {
            if Radio::RequestAccessAsync()?.get()? != RadioAccessStatus::Allowed {
                crate::log!("bluetooth: Windows didn't allow switching the radio");
                return Ok(None);
            }
            r.SetStateAsync(if on { RadioState::On } else { RadioState::Off })?.get()?;
        }
        Ok(find()?.map(|r| r.State()).transpose()?.map(|s| s == RadioState::On))
    };
    // the wait can't happen on the UI thread itself, so do it on another one
    std::thread::spawn(move || {
        run().unwrap_or_else(|e| {
            crate::log!("bluetooth: {e}");
            None
        })
    })
    .join()
    .ok()
    .flatten()
}

// ------------------------------------------------------------------------------------------------ texts and glyphs

/// "0 KB/s", "4.2 KB/s", "56 KB/s", "1.2 MB/s" (or Mbps with bits). It never shows more than four digits, so the text
/// keeps about the same width as the numbers change.
pub fn format_speed(bytes_per_s: f64, bits: bool) -> String {
    let (mut v, units, base): (f64, &[&str], f64) = if bits {
        (bytes_per_s * 8.0 / 1e6, &["Mbps", "Gbps"], 1000.0)
    } else {
        (bytes_per_s / 1024.0, &["KB/s", "MB/s", "GB/s"], 1024.0)
    };
    let mut i = 0;
    while v >= base - 0.5 && i < units.len() - 1 {
        v /= base;
        i += 1;
    }
    if v < 0.05 {
        format!("0 {}", units[i])
    } else if v < 9.95 {
        format!("{v:.1} {}", units[i])
    } else {
        format!("{v:.0} {}", units[i])
    }
}

fn glyph(code: u32) -> String {
    char::from_u32(code).map(String::from).unwrap_or_default()
}

pub fn battery_glyph(b: Battery) -> String {
    let level = ((b.percent as f32 / 10.0).round_ties_even() as u32).min(10);
    glyph(match (b.charging, level) {
        (true, 10) => 0xEA93,
        (true, 9) => 0xE83E,
        (true, l) => 0xE85A + l,
        (false, 10) => 0xE83F,
        (false, l) => 0xE850 + l,
    })
}

pub fn volume_glyph(volume: Option<f32>, muted: bool) -> String {
    glyph(match volume {
        None => 0xE74F,
        Some(v) if muted || v <= 0.001 => 0xE74F,
        Some(v) if v < 0.34 => 0xE993,
        Some(v) if v < 0.67 => 0xE994,
        Some(_) => 0xE995,
    })
}

pub fn wifi_glyph(signal: Option<u32>) -> String {
    glyph(match signal {
        None | Some(75..) => 0xE701,
        Some(50..) => 0xE874,
        Some(25..) => 0xE873,
        Some(_) => 0xE872,
    })
}

/// GLASSDOCK_DEMO=1 shows generic network names, for screenshots without personal details.
pub fn demo() -> bool {
    static ON: OnceLock<bool> = OnceLock::new();
    *ON.get_or_init(|| std::env::var("GLASSDOCK_DEMO").map(|v| v == "1").unwrap_or(false))
}

/// The network name to show: the real one, or a generic one in demo mode.
pub fn shown_net(name: &str) -> String {
    const NAMES: [&str; 12] = [
        "Home Wi-Fi",
        "Office Wi-Fi",
        "Phone hotspot",
        "Café Wi-Fi",
        "Library Wi-Fi",
        "Hotel Wi-Fi",
        "Airport Wi-Fi",
        "Train Wi-Fi",
        "Campus Wi-Fi",
        "Friend’s Wi-Fi",
        "Guest Wi-Fi",
        "Ethernet",
    ];
    thread_local! {
        static SEEN: RefCell<Vec<String>> = const { RefCell::new(Vec::new()) };
    }
    if !demo() || name.is_empty() {
        return name.to_string();
    }
    SEEN.with_borrow_mut(|s| {
        let i = s.iter().position(|n| n == name).unwrap_or_else(|| {
            s.push(name.to_string());
            s.len() - 1
        });
        NAMES[i % NAMES.len()].to_string()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What each question to Windows costs: cargo test --release costs -- --ignored --nocapture
    #[test]
    #[ignore]
    fn costs() {
        unsafe {
            let _ = windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_APARTMENTTHREADED);
        }
        let s = SysInfo::new();
        s.poll_all();
        let own = Default::default();
        let time = |name: &str, f: &dyn Fn()| {
            f();
            let t = std::time::Instant::now();
            for _ in 0..200 {
                f();
            }
            println!("{name:<34} {:>7.3} ms", t.elapsed().as_secs_f64() * 5.0);
        };
        time("clock and date", &|| s.poll_clock());
        time("volume", &|| s.poll_volume());
        time("internet speed", &|| s.poll_speed());
        time("CPU and memory", &|| s.poll_load());
        time("battery", &|| s.poll_battery());
        time("list of windows", &|| drop(crate::apps::task_windows(&own)));
        time("full-screen check", &|| {
            let _ = unsafe { windows::Win32::UI::Shell::SHQueryUserNotificationState() };
        });
        time("what's in front (Search)", &|| drop(crate::win::class_name(crate::win::foreground())));
        time("its place (auto-hide)", &|| {
            let h = crate::win::foreground();
            crate::win::is_cloaked(h);
            crate::win::frame_bounds(h);
        });
        time("taskbar still hidden", &|| {
            crate::win::is_visible(crate::win::find_window("Shell_TrayWnd", None));
        });
        time("settings file changed?", &|| {
            crate::config::modified(&crate::config::config_path());
        });
    }
}
