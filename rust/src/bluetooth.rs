//! Bluetooth: the switch, the paired devices, and connecting headphones and speakers. Some of this takes a moment, so it's
//! called from threads other than the dock's own.

use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, Ordering};

use windows::core::{GUID, PCWSTR};
use windows::Devices::Radios::*;
use windows::Win32::Devices::Bluetooth::*;
use windows::Win32::Devices::DeviceAndDriverInstallation::*;
use windows::Win32::Devices::Properties::{DEVPKEY_Device_ContainerId, DEVPKEY_Device_FriendlyName, DEVPROPKEY, DEVPROPTYPE};
use windows::Win32::Foundation::{CloseHandle, HANDLE, HWND};
use windows::Win32::Media::Audio::*;
use windows::Win32::Media::KernelStreaming::*;
use windows::Win32::System::Com::StructuredStorage::PropVariantToGUID;
use windows::Win32::System::Com::{CoCreateInstance, CoTaskMemFree, CLSCTX_ALL, STGM_READ};
use windows::Win32::UI::Shell::PropertiesSystem::PROPERTYKEY;

use crate::log;
use crate::win::{from_wide, wide};

// ------------------------------------------------------------------------------------------------ the switches

/// The Bluetooth radio: on, off, or None if this PC has none.
pub fn switched_on() -> Option<bool> {
    /// This PC has Bluetooth.
    static HERE: AtomicBool = AtomicBool::new(false);
    unsafe {
        let p = BLUETOOTH_FIND_RADIO_PARAMS { dwSize: std::mem::size_of::<BLUETOOTH_FIND_RADIO_PARAMS>() as u32 };
        let mut radio = HANDLE::default();
        match BluetoothFindFirstRadio(&p, &mut radio) {
            Ok(find) => {
                HERE.store(true, Ordering::Relaxed);
                let on = BluetoothIsConnectable(radio).as_bool();
                let _ = CloseHandle(radio);
                let _ = BluetoothFindRadioClose(find);
                Some(on)
            }
            // no radio listed: either no Bluetooth at all, or it's switched off (Windows' other list still has it; asking
            // that takes longer, so once is enough)
            Err(_) => {
                if !HERE.load(Ordering::Relaxed) {
                    HERE.store(switch(RadioKind::Bluetooth, None).is_some(), Ordering::Relaxed);
                }
                HERE.load(Ordering::Relaxed).then_some(false)
            }
        }
    }
}

/// Switch Bluetooth or Wi-Fi on or off, like Windows' own tiles, or only read it (None). Returns its state after.
pub fn switch(kind: RadioKind, want: Option<bool>) -> Option<bool> {
    let find = || -> windows::core::Result<Option<Radio>> {
        for r in Radio::GetRadiosAsync()?.get()? {
            if r.Kind()? == kind {
                return Ok(Some(r));
            }
        }
        Ok(None)
    };
    let run = || -> windows::core::Result<Option<bool>> {
        let Some(r) = find()? else { return Ok(None) };
        if let Some(on) = want {
            if Radio::RequestAccessAsync()?.get()? != RadioAccessStatus::Allowed {
                log!("Windows didn't allow switching the radio");
                return Ok(None);
            }
            r.SetStateAsync(if on { RadioState::On } else { RadioState::Off })?.get()?;
        }
        Ok(find()?.map(|r| r.State()).transpose()?.map(|s| s == RadioState::On))
    };
    run().unwrap_or_else(|e| {
        log!("radio: {e}");
        None
    })
}

// ------------------------------------------------------------------------------------------------ paired devices

/// A paired device. Windows gives everything that belongs to one (its phone part, its audio part...) the same id.
#[derive(Clone, PartialEq, Debug)]
pub struct Device {
    pub id: GUID,
    pub name: String,
    /// What it says it is (Bluetooth's "class of device"), or 0.
    class: u32,
    pub connected: bool,
    pub battery: Option<u8>,
    /// It plays or records sound.
    audio: bool,
}

impl Device {
    /// Windows can connect headphones and speakers when asked. Mice, keyboards and phones connect by themselves.
    pub fn on_demand(&self) -> bool {
        self.audio && !matches!((self.class >> 8) & 0x1F, 1 | 2)
    }

    /// A general name, for screenshots.
    pub fn kind(&self) -> &'static str {
        match self.glyph() {
            "\u{E8EA}" => "Phone",
            "\u{E7F6}" => "Headphones",
            "\u{E7F5}" => "Speaker",
            _ => "Mouse",
        }
    }

    /// An icon for what it is.
    pub fn glyph(&self) -> &'static str {
        match ((self.class >> 8) & 0x1F, (self.class >> 2) & 0x3F) {
            (1, _) => "\u{E7F8}",                      // a computer
            (2, _) => "\u{E8EA}",                      // a phone
            (4, 5) => "\u{E7F5}",                      // a speaker
            (4, _) => "\u{E7F6}",                      // headphones
            (5, m) if m & 0x10 != 0 => "\u{E92E}",      // a keyboard
            (5, m) if m & 0x20 != 0 => "\u{E962}",      // a mouse
            (5, _) => "\u{E7FC}",                      // a game controller
            _ if self.audio => "\u{E7F6}",
            _ => "\u{E702}",
        }
    }
}

const fn key(fmtid: u128, pid: u32) -> DEVPROPKEY {
    DEVPROPKEY { fmtid: GUID::from_u128(fmtid), pid }
}

/// A device's class, whether it's connected, and its battery in percent.
const CLASS: DEVPROPKEY = key(0x2bd67d8b_8beb_48d5_87e0_6cda3428040a, 10);
const CONNECTED: DEVPROPKEY = key(0x83da6326_97a6_4088_9453_a1923f573b29, 15);
const BATTERY: DEVPROPKEY = key(0x104ea319_6ee2_4701_bd47_8ddbf425bbe5, 2);

/// Every paired device, connected ones first, then by name.
pub fn devices() -> Vec<Device> {
    let mut out: Vec<Device> = Vec::new();
    let sound: Vec<GUID> = endpoints().into_iter().map(|e| e.0).collect();
    for bus in ["BTHENUM", "BTHLE"] {
        let name = wide(bus);
        unsafe {
            let Ok(set) = SetupDiGetClassDevsW(None, PCWSTR(name.as_ptr()), HWND::default(), DIGCF_ALLCLASSES) else { continue };
            let mut info = SP_DEVINFO_DATA { cbSize: std::mem::size_of::<SP_DEVINFO_DATA>() as u32, ..Default::default() };
            let mut i = 0;
            while SetupDiEnumDeviceInfo(set, i, &mut info).is_ok() {
                i += 1;
                let get = |k: &DEVPROPKEY| {
                    let (mut kind, mut b, mut n) = (DEVPROPTYPE(0), [0u8; 512], 0u32);
                    SetupDiGetDevicePropertyW(set, &info, k, &mut kind, Some(&mut b), Some(&mut n), 0).ok()?;
                    Some(b[..(n as usize).min(512)].to_vec())
                };
                let words = |b: Vec<u8>| from_wide(&b.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect::<Vec<_>>());
                let Some(id) = get(&DEVPKEY_Device_ContainerId).and_then(|b| guid(&b)) else { continue };
                let mut path = [0u16; 260];
                let _ = SetupDiGetDeviceInstanceIdW(set, &info, Some(&mut path), None);
                let itself = from_wide(&path).to_uppercase().starts_with(&format!("{bus}\\DEV_"));
                let at = match out.iter().position(|d| d.id == id) {
                    Some(at) => at,
                    None => {
                        out.push(Device { id, name: String::new(), class: 0, connected: false, battery: None, audio: sound.contains(&id) });
                        out.len() - 1
                    }
                };
                let d = &mut out[at];
                if itself {
                    if d.name.is_empty() {
                        d.name = get(&DEVPKEY_Device_FriendlyName).map(words).unwrap_or_default();
                    }
                    if let Some(c) = get(&CLASS).filter(|c| d.class == 0 && c.len() == 4) {
                        d.class = u32::from_le_bytes([c[0], c[1], c[2], c[3]]);
                    }
                    d.connected |= get(&CONNECTED).is_some_and(|b| b.first().is_some_and(|b| *b != 0));
                }
                if let Some(b) = get(&BATTERY).and_then(|b| b.first().copied()).filter(|b| (1..=100).contains(b)) {
                    d.battery = Some(b);
                }
            }
            let _ = SetupDiDestroyDeviceInfoList(set);
        }
    }
    out.retain(|d| !d.name.trim().is_empty());
    out.sort_by_key(|d| (!d.connected, !d.audio, d.name.to_lowercase()));
    out
}

fn guid(b: &[u8]) -> Option<GUID> {
    let part = |r: std::ops::Range<usize>| b.get(r);
    Some(GUID {
        data1: u32::from_le_bytes(part(0..4)?.try_into().ok()?),
        data2: u16::from_le_bytes(part(4..6)?.try_into().ok()?),
        data3: u16::from_le_bytes(part(6..8)?.try_into().ok()?),
        data4: part(8..16)?.try_into().ok()?,
    })
}

// ------------------------------------------------------------------------------------------------ headphones and speakers

/// Every sound device Windows knows, also ones that aren't connected, with the id of the device it's part of.
fn endpoints() -> Vec<(GUID, IMMDevice)> {
    const CONTAINER: PROPERTYKEY = PROPERTYKEY { fmtid: GUID::from_u128(0x8c7ed206_3f8a_4827_b3ab_ae9e1faefc6c), pid: 2 };
    let list = || -> windows::core::Result<Vec<(GUID, IMMDevice)>> {
        unsafe {
            let e: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
            let all = e.EnumAudioEndpoints(eAll, DEVICE_STATE(DEVICE_STATEMASK_ALL))?;
            let mut out = Vec::new();
            for i in 0..all.GetCount()? {
                let d = all.Item(i)?;
                let id = d.OpenPropertyStore(STGM_READ).and_then(|s| s.GetValue(&CONTAINER)).and_then(|v| PropVariantToGUID(&v));
                if let Ok(id) = id {
                    out.push((id, d));
                }
            }
            Ok(out)
        }
    };
    list().unwrap_or_default()
}

/// Ask Windows to connect or disconnect headphones or a speaker, as its own sound settings do. It answers at once; whether it
/// worked shows in `devices` some seconds later.
pub fn connect(device: &Device, on: bool) -> bool {
    let ask = |d: &IMMDevice| -> windows::core::Result<()> {
        unsafe {
            // the sound device is wired to the Bluetooth driver, and that's what takes the request
            let wire: IDeviceTopology = d.Activate(CLSCTX_ALL, None)?;
            let other = wire.GetConnector(0)?.GetDeviceIdConnectedTo()?;
            let e: IMMDeviceEnumerator = CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
            let driver = e.GetDevice(PCWSTR(other.0));
            CoTaskMemFree(Some(other.0 as *const c_void));
            let control: IKsControl = driver?.Activate(CLSCTX_ALL, None)?;
            let what = if on { KSPROPERTY_ONESHOT_RECONNECT } else { KSPROPERTY_ONESHOT_DISCONNECT };
            let p = KSIDENTIFIER {
                Anonymous: KSIDENTIFIER_0 { Anonymous: KSIDENTIFIER_0_0 { Set: KSPROPSETID_BtAudio, Id: what.0 as u32, Flags: KSPROPERTY_TYPE_GET } },
            };
            let mut n = 0;
            control.KsProperty(&p, std::mem::size_of::<KSIDENTIFIER>() as u32, std::ptr::null_mut(), 0, &mut n)
        }
    };
    // a headset has a part for music and one for calls, and often only one of them takes the request
    let answers: Vec<_> = endpoints().iter().filter(|e| e.0 == device.id).map(|(_, d)| ask(d)).collect();
    let asked = answers.iter().any(|a| a.is_ok());
    if !asked {
        log!("Bluetooth: Windows didn't take the request: {:?}", answers.into_iter().filter_map(|a| a.err()).map(|e| e.message()).collect::<Vec<_>>());
    }
    asked
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The way to the Bluetooth driver works: asks devices that aren't connected to disconnect, which changes nothing.
    /// cargo test driver -- --ignored --nocapture
    #[test]
    #[ignore]
    fn driver() {
        unsafe {
            let _ = windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_MULTITHREADED);
        }
        for d in devices().iter().filter(|d| d.on_demand() && !d.connected) {
            println!("headphones or speaker: asked {}", connect(d, false));
        }
    }

    /// cargo test paired -- --ignored --nocapture
    #[test]
    #[ignore]
    fn paired() {
        unsafe {
            let _ = windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_MULTITHREADED);
        }
        println!("switched on: {:?}", switched_on());
        let t = std::time::Instant::now();
        let all = devices();
        println!("{} devices in {} ms", all.len(), t.elapsed().as_millis());
        for d in all {
            println!("  class {:#x} connected {} battery {:?} audio {} name of {} letters", d.class, d.connected, d.battery, d.audio, d.name.len());
        }
    }
}
