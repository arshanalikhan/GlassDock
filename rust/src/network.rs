//! Which network you're on. Windows can take long to answer (once over 20 seconds, with the Wi-Fi driver busy), so a thread
//! does the asking and the dock shows the latest answer. The dock itself never waits.

use std::ffi::c_void;
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use windows::Win32::Foundation::HANDLE;
use windows::Win32::NetworkManagement::WiFi::*;
use windows::Win32::Networking::NetworkListManager::*;
use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, CLSCTX_ALL, COINIT_MULTITHREADED};

use crate::win::from_wide;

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
    wlan: HANDLE,
    networks: Option<INetworkListManager>,
}

impl Source {
    fn open() -> Source {
        let mut wlan = HANDLE::default();
        let mut version = 0;
        unsafe {
            if WlanOpenHandle(2, None, &mut version, &mut wlan) != 0 {
                wlan = HANDLE::default();
            }
            Source { wlan, networks: CoCreateInstance(&NetworkListManager, None, CLSCTX_ALL).ok() }
        }
    }

    fn read(&self) -> Network {
        let (mut internet, mut connected) = (false, true);
        if let Some(n) = &self.networks {
            let c = unsafe { n.GetConnectivity() }.map(|c| c.0).unwrap_or(0);
            internet = c & 0x440 != 0; // IPv4 or IPv6 internet
            connected = c & 0x660 != 0;
        }
        let (net, ssid, signal) = match self.wifi() {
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

    /// (SSID, signal) of the connected Wi-Fi, or None if Wi-Fi isn't connected.
    fn wifi(&self) -> Option<(String, Option<u32>)> {
        if self.wlan.is_invalid() {
            return None;
        }
        unsafe {
            let mut list: *mut WLAN_INTERFACE_INFO_LIST = std::ptr::null_mut();
            if WlanEnumInterfaces(self.wlan, None, &mut list) != 0 || list.is_null() {
                return None;
            }
            let all = std::slice::from_raw_parts((*list).InterfaceInfo.as_ptr(), (*list).dwNumberOfItems as usize);
            let mut out = None;
            if let Some(i) = all.iter().find(|i| i.isState == wlan_interface_state_connected) {
                out = Some((String::new(), None));
                let (mut size, mut data) = (0u32, std::ptr::null_mut::<c_void>());
                let what = wlan_intf_opcode_current_connection;
                if WlanQueryInterface(self.wlan, &i.InterfaceGuid, what, None, &mut size, &mut data, None) == 0 && !data.is_null() {
                    let c = &*(data as *const WLAN_CONNECTION_ATTRIBUTES);
                    let a = &c.wlanAssociationAttributes;
                    let n = (a.dot11Ssid.uSSIDLength as usize).min(32);
                    let mut ssid = String::from_utf8_lossy(&a.dot11Ssid.ucSSID[..n]).into_owned();
                    if ssid.is_empty() {
                        ssid = from_wide(&c.strProfileName);
                    }
                    out = Some((ssid, Some(a.wlanSignalQuality)));
                    WlanFreeMemory(data);
                }
            }
            WlanFreeMemory(list as *const c_void);
            out
        }
    }
}
