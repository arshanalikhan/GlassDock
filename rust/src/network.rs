//! Which network you're on, and the Wi-Fi networks around you. Windows can take long to answer (once over 20 seconds, with
//! the Wi-Fi driver busy), so threads do the asking and the dock shows the latest answer. The dock itself never waits.

use std::ffi::c_void;
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use windows::core::{GUID, PCWSTR};
use windows::Win32::Foundation::HANDLE;
use windows::Win32::NetworkManagement::WiFi::*;
use windows::Win32::Networking::NetworkListManager::*;
use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CLSCTX_ALL, COINIT_MULTITHREADED};

use crate::win::{from_wide, wide};

#[derive(Clone, Copy, PartialEq, Debug, Default)]
pub enum Net {
    Wifi,
    Ethernet,
    #[default]
    Offline,
}

#[derive(Clone, PartialEq, Debug, Default)]
pub struct Network {
    pub net: Net,
    pub ssid: String,
    /// 0..100, or None if Windows won't say.
    pub signal: Option<u32>,
    pub internet: bool,
    /// The connected network as Windows lists it. Unlike the SSID, this needs no location permission.
    pub name: String,
}

pub struct Watcher {
    latest: Arc<Mutex<Network>>,
    ask: SyncSender<()>,
    first: Receiver<()>,
}

impl Watcher {
    /// Start asking; the first answer comes by itself.
    pub fn start() -> Watcher {
        let latest = Arc::new(Mutex::new(Network::default()));
        let (ask, asked) = sync_channel(1);
        let (answered, first) = sync_channel(1);
        let shared = latest.clone();
        std::thread::spawn(move || {
            unsafe {
                let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            }
            let source = Source::open();
            loop {
                let n = source.read();
                *shared.lock().unwrap_or_else(|e| e.into_inner()) = n;
                let _ = answered.try_send(());
                if asked.recv().is_err() {
                    return;
                }
            }
        });
        Watcher { latest, ask, first }
    }

    /// Ask again. While an answer is still on its way, one more question at most waits behind it.
    pub fn ask(&self) {
        let _ = self.ask.try_send(());
    }

    pub fn latest(&self) -> Network {
        self.latest.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    /// Give the first answer a moment, so the dock starts with the right icon.
    pub fn wait(&self, most: Duration) {
        let _ = self.first.recv_timeout(most);
    }
}

struct Source {
    wlan: Wlan,
    networks: Option<INetworkListManager>,
}

impl Source {
    fn open() -> Source {
        Source { wlan: Wlan::open(), networks: unsafe { CoCreateInstance(&NetworkListManager, None, CLSCTX_ALL) }.ok() }
    }

    fn read(&self) -> Network {
        let (mut internet, mut connected) = (false, true);
        if let Some(n) = &self.networks {
            let c = unsafe { n.GetConnectivity() }.map(|c| c.0).unwrap_or(0);
            internet = c & 0x440 != 0; // IPv4 or IPv6 internet
            connected = c & 0x660 != 0;
        }
        let (net, ssid, signal) = match self.wlan.current() {
            Some((ssid, signal)) => (Net::Wifi, ssid, signal),
            None if internet || connected => (Net::Ethernet, String::new(), None),
            None => (Net::Offline, String::new(), None),
        };
        Network { net, ssid, signal, internet, name: self.name().unwrap_or_default() }
    }

    fn name(&self) -> Option<String> {
        unsafe {
            let e = self.networks.as_ref()?.GetNetworks(NLM_ENUM_NETWORK_CONNECTED).ok()?;
            let mut one = [None];
            let mut n = 0;
            e.Next(&mut one, Some(&mut n)).ok()?;
            let net = one[0].as_ref()?;
            // the description is the Wi-Fi's own name, as Windows' usage history files it; the name can carry a number
            // Windows added ("Home 2")
            [net.GetDescription(), net.GetName()].into_iter().flatten().map(|s| s.to_string()).find(|s| !s.is_empty())
        }
    }
}

// ------------------------------------------------------------------------------------------------ the Wi-Fi adapter

/// What a network asks for when you join it.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Lock {
    Open,
    /// A password (WPA2 or WPA3 Personal).
    Password,
    /// A user name, a certificate and so on: only Windows can ask for that.
    Account,
}

/// A Wi-Fi network in range.
#[derive(Clone, PartialEq, Debug)]
pub struct Nearby {
    pub ssid: Vec<u8>,
    pub name: String,
    /// 0 to 100.
    pub signal: u32,
    pub lock: Lock,
    auth: i32,
    /// The name Windows saved it under, or "" if you've never joined it.
    pub profile: String,
    pub connected: bool,
}

/// How a try to join a network is going.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Joining {
    Trying,
    Joined,
    Failed,
}

/// Windows gives the list of networks only to apps that may know where you are.
pub struct NotAllowed;

pub struct Wlan(HANDLE);

impl Drop for Wlan {
    fn drop(&mut self) {
        if !self.0.is_invalid() {
            unsafe { WlanCloseHandle(self.0, None) };
        }
    }
}

// (the handle may be used from any thread)
unsafe impl Send for Wlan {}

fn text(s: &DOT11_SSID) -> &[u8] {
    &s.ucSSID[..(s.uSSIDLength as usize).min(32)]
}

impl Wlan {
    pub fn open() -> Wlan {
        let (mut h, mut version) = (HANDLE::default(), 0);
        let ok = unsafe { WlanOpenHandle(2, None, &mut version, &mut h) } == 0;
        Wlan(if ok { h } else { HANDLE::default() })
    }

    /// The adapter in use (the connected one, or else the first), and its state.
    fn adapter(&self) -> Option<(GUID, WLAN_INTERFACE_STATE)> {
        if self.0.is_invalid() {
            return None;
        }
        unsafe {
            let mut list: *mut WLAN_INTERFACE_INFO_LIST = std::ptr::null_mut();
            if WlanEnumInterfaces(self.0, None, &mut list) != 0 || list.is_null() {
                return None;
            }
            let all = std::slice::from_raw_parts((*list).InterfaceInfo.as_ptr(), (*list).dwNumberOfItems as usize);
            let it = all.iter().find(|i| i.isState == wlan_interface_state_connected).or(all.first());
            let out = it.map(|i| (i.InterfaceGuid, i.isState));
            WlanFreeMemory(list as *const c_void);
            out
        }
    }

    /// Ask the adapter something and read the answer.
    fn query<T, R>(&self, what: WLAN_INTF_OPCODE, read: impl FnOnce(&T) -> R) -> Option<R> {
        let (guid, _) = self.adapter()?;
        let (mut size, mut data) = (0u32, std::ptr::null_mut::<c_void>());
        unsafe {
            if WlanQueryInterface(self.0, &guid, what, None, &mut size, &mut data, None) != 0 || data.is_null() {
                return None;
            }
            let r = read(&*(data as *const T));
            WlanFreeMemory(data);
            Some(r)
        }
    }

    /// (SSID, signal) of the connected Wi-Fi, or None if Wi-Fi isn't connected.
    fn current(&self) -> Option<(String, Option<u32>)> {
        self.adapter().filter(|a| a.1 == wlan_interface_state_connected)?;
        let read = |c: &WLAN_CONNECTION_ATTRIBUTES| {
            let a = &c.wlanAssociationAttributes;
            let ssid = String::from_utf8_lossy(text(&a.dot11Ssid)).into_owned();
            (if ssid.is_empty() { from_wide(&c.strProfileName) } else { ssid }, Some(a.wlanSignalQuality))
        };
        Some(self.query(wlan_intf_opcode_current_connection, read).unwrap_or_default())
    }

    /// Wi-Fi is switched on, or None without a Wi-Fi adapter.
    pub fn switched_on(&self) -> Option<bool> {
        self.query(wlan_intf_opcode_radio_state, |r: &WLAN_RADIO_STATE| {
            let on = |p: &WLAN_PHY_RADIO_STATE| p.dot11SoftwareRadioState == dot11_radio_state_on && p.dot11HardwareRadioState == dot11_radio_state_on;
            r.PhyRadioState.iter().take(r.dwNumberOfPhys as usize).any(on)
        })
    }

    /// Have the adapter look around. It takes about four seconds; `nearby` then knows more.
    pub fn scan(&self) {
        if let Some((guid, _)) = self.adapter() {
            unsafe { WlanScan(self.0, &guid, None, None, None) };
        }
    }

    /// The networks in range, each once: the one you're on, then the ones you've joined before, then the rest, strongest first.
    pub fn nearby(&self) -> Result<Vec<Nearby>, NotAllowed> {
        let Some((guid, _)) = self.adapter() else { return Ok(Vec::new()) };
        let mut out: Vec<Nearby> = Vec::new();
        unsafe {
            let mut list: *mut WLAN_AVAILABLE_NETWORK_LIST = std::ptr::null_mut();
            match WlanGetAvailableNetworkList(self.0, &guid, 0, None, &mut list) {
                0 if !list.is_null() => {}
                5 => return Err(NotAllowed), // access denied
                _ => return Ok(out),
            }
            for n in std::slice::from_raw_parts((*list).Network.as_ptr(), (*list).dwNumberOfItems as usize) {
                let ssid = text(&n.dot11Ssid).to_vec();
                if ssid.is_empty() {
                    continue; // it hides its name
                }
                let auth = n.dot11DefaultAuthAlgorithm.0;
                let new = Nearby {
                    name: String::from_utf8_lossy(&ssid).into_owned(),
                    signal: n.wlanSignalQuality.min(100),
                    lock: match auth {
                        _ if !n.bSecurityEnabled.as_bool() => Lock::Open,
                        4 | 7 | 9 => Lock::Password, // WPA, WPA2 and WPA3 Personal
                        10 => Lock::Open,            // encrypted, but without a password
                        _ => Lock::Account,
                    },
                    auth,
                    profile: from_wide(&n.strProfileName),
                    connected: n.dwFlags & WLAN_AVAILABLE_NETWORK_CONNECTED != 0,
                    ssid,
                };
                // Windows lists a network twice when you've saved it: once by itself, once with its profile
                match out.iter_mut().find(|o| o.ssid == new.ssid) {
                    Some(o) => {
                        o.signal = o.signal.max(new.signal);
                        o.connected |= new.connected;
                        if o.profile.is_empty() {
                            o.profile = new.profile;
                        }
                    }
                    None => out.push(new),
                }
            }
            WlanFreeMemory(list as *const c_void);
        }
        out.sort_by_key(|n| (!n.connected, n.profile.is_empty(), std::cmp::Reverse(n.signal)));
        Ok(out)
    }

    /// Start joining a network. `password`: for one you haven't joined before.
    pub fn join(&self, n: &Nearby, password: Option<&str>) -> Result<(), String> {
        let (guid, _) = self.adapter().ok_or("no Wi-Fi adapter")?;
        let mut profile = n.profile.clone();
        if password.is_some() || (profile.is_empty() && n.auth == DOT11_AUTH_ALGO_OWE.0) {
            self.save(&guid, n, password)?;
            profile = n.name.clone();
        }
        let mut ssid = DOT11_SSID { uSSIDLength: n.ssid.len() as u32, ..Default::default() };
        ssid.ucSSID[..n.ssid.len()].copy_from_slice(&n.ssid);
        let (name, new) = (wide(&profile), profile.is_empty());
        let how = WLAN_CONNECTION_PARAMETERS {
            wlanConnectionMode: if new { wlan_connection_mode_discovery_unsecure } else { wlan_connection_mode_profile },
            strProfile: if new { PCWSTR::null() } else { PCWSTR(name.as_ptr()) },
            pDot11Ssid: if new { &mut ssid } else { std::ptr::null_mut() },
            pDesiredBssidList: std::ptr::null_mut(),
            dot11BssType: dot11_BSS_type_infrastructure,
            dwFlags: 0,
        };
        match unsafe { WlanConnect(self.0, &guid, &how, None) } {
            0 => Ok(()),
            e => Err(format!("Windows error {e}")),
        }
    }

    /// Whether we're on that network yet.
    pub fn joining(&self, n: &Nearby) -> Joining {
        match self.adapter().map(|a| a.1) {
            Some(s) if s == wlan_interface_state_connected => {
                if self.current().is_some_and(|c| c.0.as_bytes() == n.ssid || c.0 == n.name) {
                    Joining::Joined
                } else {
                    Joining::Failed // back on another one
                }
            }
            Some(s) if s == wlan_interface_state_disconnected => Joining::Failed,
            _ => Joining::Trying,
        }
    }

    pub fn leave(&self) {
        if let Some((guid, _)) = self.adapter() {
            unsafe { WlanDisconnect(self.0, &guid, None) };
        }
    }

    /// Have Windows remember a network and its password, as its own list does.
    fn save(&self, guid: &GUID, n: &Nearby, password: Option<&str>) -> Result<(), String> {
        let (xml, mut why) = (wide(&profile_xml(n, password)), 0);
        match unsafe { WlanSetProfile(self.0, guid, 0, PCWSTR(xml.as_ptr()), PCWSTR::null(), true, None, &mut why) } {
            0 => Ok(()),
            e => Err(format!("Windows didn't take the network's settings (error {e}, reason {why})")),
        }
    }

    /// Forget a network we've just saved, after its password turned out wrong.
    pub fn forget(&self, n: &Nearby) {
        if let Some((guid, _)) = self.adapter() {
            let name = wide(&n.name);
            unsafe { WlanDeleteProfile(self.0, &guid, PCWSTR(name.as_ptr()), None) };
        }
    }
}

/// A network's settings in the form Windows wants them.
fn profile_xml(n: &Nearby, password: Option<&str>) -> String {
    let esc = |s: &str| s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    let hex: String = n.ssid.iter().map(|b| format!("{b:02X}")).collect();
    let auth = match n.auth {
        4 => "WPAPSK",
        9 => "WPA3SAE",
        10 => "OWE",
        _ => "WPA2PSK",
    };
    let key = password.map_or(String::new(), |p| {
        format!("<sharedKey><keyType>passPhrase</keyType><protected>false</protected><keyMaterial>{}</keyMaterial></sharedKey>", esc(p))
    });
    format!(
        "<?xml version=\"1.0\"?><WLANProfile xmlns=\"http://www.microsoft.com/networking/WLAN/profile/v1\"><name>{0}</name>\
         <SSIDConfig><SSID><hex>{hex}</hex><name>{0}</name></SSID></SSIDConfig><connectionType>ESS</connectionType>\
         <connectionMode>auto</connectionMode><MSM><security><authEncryption><authentication>{auth}</authentication>\
         <encryption>AES</encryption><useOneX>false</useOneX></authEncryption>{key}</security></MSM></WLANProfile>",
        esc(&n.name)
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn made_up(name: &str, auth: i32) -> Nearby {
        Nearby { ssid: name.as_bytes().to_vec(), name: name.into(), signal: 50, lock: Lock::Password, auth, profile: String::new(), connected: false }
    }

    /// Windows accepts the settings we write, for each kind of network: saved and forgotten again at once.
    /// cargo test profiles -- --ignored
    #[test]
    #[ignore]
    fn profiles() {
        let w = Wlan::open();
        let (guid, _) = w.adapter().expect("a Wi-Fi adapter");
        for (name, auth, password) in [("GlassDock <test> & 2", 7, Some("made up & <long>")), ("GlassDock test 3", 9, Some("made up too")), ("GlassDock test 4", 10, None)] {
            let n = made_up(name, auth);
            let saved = w.save(&guid, &n, password);
            w.forget(&n);
            assert_eq!(saved, Ok(()), "{name}");
        }
    }
}
