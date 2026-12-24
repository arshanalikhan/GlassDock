//! Data used on each network (Wi-Fi by name, or Ethernet), per day, kept in usage.json on this PC. Every network's totals
//! stay visible after you disconnect (Windows only shows the network you're on). The Python version uses the same file.

use std::collections::BTreeMap;
use std::fs;
use std::sync::{Arc, Mutex, MutexGuard};

use serde_json::{json, Value};
use windows::Foundation::DateTime;
use windows::Networking::Connectivity::{DataUsageGranularity, NetworkInformation, NetworkUsageStates, TriStates};
use windows::Win32::Foundation::{FILETIME, SYSTEMTIME};
use windows::Win32::System::SystemInformation::GetLocalTime;
use windows::Win32::System::Time::{SystemTimeToFileTime, TzSpecificLocalTimeToSystemTime};

use crate::log;
use crate::logfile::app_dir;
use crate::win::now;

type Days = BTreeMap<String, [u64; 2]>;

#[derive(Default)]
struct Inner {
    nets: BTreeMap<String, Days>,
    dirty: bool,
    saved: f64,
}

#[derive(Clone)]
pub struct DataUsage(Arc<Mutex<Inner>>);

/// One network's totals in bytes, down and up together.
#[derive(Clone, Debug, PartialEq)]
pub struct Row {
    pub net: String,
    pub today: u64,
    pub month: u64,
    pub all: u64,
    pub last30: u64,
}

// ------------------------------------------------------------------------------------------------ dates

/// Days since 1970-01-01 of a calendar date.
fn day_number(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y.rem_euclid(400);
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468
}

fn date_of(n: i64) -> (i64, i64, i64) {
    let z = n + 719468;
    let era = z.div_euclid(146097);
    let doe = z.rem_euclid(146097);
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (yoe + era * 400 + (m <= 2) as i64, m, doy - (153 * mp + 2) / 5 + 1)
}

fn date_text(n: i64) -> String {
    let (y, m, d) = date_of(n);
    format!("{y:04}-{m:02}-{d:02}")
}

fn today_number() -> i64 {
    let t = unsafe { GetLocalTime() };
    day_number(t.wYear as i64, t.wMonth as i64, t.wDay as i64)
}

/// Local midnight of a day, as Windows counts time (100 ns steps since 1601, UTC).
fn midnight(n: i64) -> i64 {
    let (y, m, d) = date_of(n);
    let local = SYSTEMTIME { wYear: y as u16, wMonth: m as u16, wDay: d as u16, ..Default::default() };
    let (mut utc, mut ft) = (SYSTEMTIME::default(), FILETIME::default());
    unsafe {
        let _ = TzSpecificLocalTimeToSystemTime(None, &local, &mut utc);
        let _ = SystemTimeToFileTime(&utc, &mut ft);
    }
    (ft.dwHighDateTime as i64) << 32 | ft.dwLowDateTime as i64
}

// ------------------------------------------------------------------------------------------------ totals

impl Inner {
    fn save(&mut self) {
        if !self.dirty {
            return;
        }
        let v: Value = self.nets.iter().map(|(n, d)| (n.clone(), json!(d))).collect::<serde_json::Map<_, _>>().into();
        let tmp = app_dir().join("usage.json.tmp");
        match fs::write(&tmp, v.to_string()).and_then(|_| fs::rename(&tmp, app_dir().join("usage.json"))) {
            Ok(_) => {
                self.dirty = false;
                self.saved = now();
            }
            Err(e) => log!("could not save data usage: {e}"),
        }
    }
}

impl DataUsage {
    pub fn load() -> DataUsage {
        let mut inner = Inner { saved: now(), ..Default::default() };
        if let Ok(t) = fs::read_to_string(app_dir().join("usage.json")) {
            match serde_json::from_str::<BTreeMap<String, Days>>(&t) {
                Ok(n) => inner.nets = n,
                Err(e) => {
                    // keep the unreadable file instead of writing over it
                    log!("data usage file unreadable, starting a new one: {e}");
                    let _ = fs::rename(app_dir().join("usage.json"), app_dir().join("usage.unreadable.json"));
                }
            }
        }
        DataUsage(Arc::new(Mutex::new(inner)))
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Count bytes for a network today. Saves once a minute.
    pub fn add(&self, net: &str, down: u64, up: u64) {
        if net.is_empty() || down + up == 0 {
            return;
        }
        let mut i = self.lock();
        let day = i.nets.entry(net.into()).or_default().entry(date_text(today_number())).or_default();
        day[0] += down;
        day[1] += up;
        i.dirty = true;
        if now() - i.saved > 60.0 {
            i.save();
        }
    }

    pub fn save(&self) {
        self.lock().save();
    }

    /// Merge in Windows' own per-network history: the last 59 days, for every network it remembers. Each day keeps the
    /// larger of the two counts. Runs on a background thread at start-up.
    pub fn import_windows(&self) {
        let me = self.clone();
        std::thread::spawn(move || match windows_history(59) {
            Ok(nets) => {
                let (mut merged, count) = (0, nets.len());
                let mut i = me.lock();
                for (net, days) in nets {
                    let mine = i.nets.entry(net).or_default();
                    for (day, v) in days {
                        let old = mine.entry(day).or_default();
                        if v[0] + v[1] > old[0] + old[1] {
                            *old = v;
                            merged += 1;
                        }
                    }
                }
                if merged > 0 {
                    i.dirty = true;
                    i.save();
                }
                drop(i);
                log!("data usage: merged {merged} days from Windows for {count} networks");
            }
            Err(e) => log!("data usage import failed: {e}"),
        });
    }

    /// "6 Oct": the first day on record. Windows keeps only 59 days, so totals start there, not at the PC's first day.
    pub fn since(&self) -> String {
        const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
        let i = self.lock();
        let Some(first) = i.nets.values().flat_map(|d| d.keys()).min() else { return String::new() };
        let mut p = first.split('-').skip(1).filter_map(|p| p.parse::<usize>().ok());
        match (p.next(), p.next()) {
            (Some(m), Some(d)) if (1..=12).contains(&m) => format!("{d} {}", MONTHS[m - 1]),
            _ => first.clone(),
        }
    }

    /// Every network's totals, most used this month first. The last 30 days are today and the 29 days before it.
    pub fn summary(&self) -> Vec<Row> {
        let n = today_number();
        let (today, first30) = (date_text(n), date_text(n - 29));
        let month = &today[..7];
        let i = self.lock();
        let mut rows: Vec<Row> = i
            .nets
            .iter()
            .map(|(net, days)| {
                let sum = |keep: &dyn Fn(&str) -> bool| days.iter().filter(|(d, _)| keep(d)).map(|(_, v)| v[0] + v[1]).sum();
                Row {
                    net: net.clone(),
                    today: sum(&|d| d == today),
                    month: sum(&|d| d.starts_with(month)),
                    all: sum(&|_| true),
                    last30: sum(&|d| d >= first30.as_str()),
                }
            })
            .collect();
        rows.sort_by(|a, b| (b.month, b.all).cmp(&(a.month, a.all)));
        rows
    }
}

/// What Settings > Data usage shows, per network and day: Windows' connectivity API, asked directly.
fn windows_history(days: i64) -> windows::core::Result<BTreeMap<String, Days>> {
    let first = today_number() - days;
    let start = DateTime { UniversalTime: midnight(first) };
    let end = DateTime { UniversalTime: ((now() + 11_644_473_600.0) * 1e7) as i64 };
    let states = NetworkUsageStates { Roaming: TriStates::DoNotCare, Shared: TriStates::DoNotCare };
    let mut out = BTreeMap::new();
    for p in NetworkInformation::GetConnectionProfiles()? {
        let name = p.ProfileName()?.to_string();
        if name.is_empty() || out.contains_key(&name) {
            continue;
        }
        let list = match p.GetNetworkUsageAsync(start, end, DataUsageGranularity::PerDay, states).and_then(|o| o.get()) {
            Ok(l) => l,
            Err(e) => {
                log!("no usage history for one network: {e}");
                continue;
            }
        };
        let mut mine = Days::new();
        for (i, u) in list.into_iter().enumerate() {
            let v = [u.BytesReceived()?, u.BytesSent()?];
            if v != [0, 0] {
                mine.insert(date_text(first + i as i64), v);
            }
        }
        if !mine.is_empty() {
            out.insert(name, mine);
        }
    }
    Ok(out)
}

/// "935 MB", "14.8 GB"
pub fn format_bytes(n: u64) -> String {
    let mut v = n as f64;
    for unit in ["B", "KB", "MB"] {
        if v < 1024.0 {
            return if unit == "B" || v >= 100.0 { format!("{v:.0} {unit}") } else { format!("{v:.1} {unit}") };
        }
        v /= 1024.0;
    }
    if v >= 100.0 {
        format!("{v:.0} GB")
    } else {
        format!("{v:.1} GB")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates_round_trip() {
        assert_eq!(date_text(0), "1970-01-01");
        for (y, m, d) in [(2026, 12, 24), (2024, 2, 29), (2027, 3, 1), (2000, 1, 1)] {
            assert_eq!(date_of(day_number(y, m, d)), (y, m, d));
        }
        assert_eq!(date_text(day_number(2027, 1, 5) - 29), "2026-12-07");
    }

    #[test]
    fn sizes() {
        assert_eq!(format_bytes(512), "512 B");
        assert_eq!(format_bytes(1536), "1.5 KB");
        assert_eq!(format_bytes(935 * 1024 * 1024), "935 MB");
        assert_eq!(format_bytes(255 * 1024 * 1024 * 1024), "255 GB");
    }
}
