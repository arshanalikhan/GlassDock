//! Laptop screen brightness, which Windows only offers through WMI. WMI answers slowly, so a thread does the talking. It runs
//! while Quick Settings is open and for a while after a slide along the touchpad's bottom edge, then ends.

use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;

use windows::core::{w, BSTR, VARIANT};
use windows::Win32::System::Com::*;
use windows::Win32::System::Rpc::{RPC_C_AUTHN_WINNT, RPC_C_AUTHZ_NONE};
use windows::Win32::System::Wmi::*;

use crate::dock::WM_APP_PANEL;
use crate::log;
use crate::win::{post, Wnd};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Level {
    /// Not read yet.
    Unknown,
    /// This screen has no brightness control.
    Missing,
    /// 0 to 100.
    At(i32),
}

enum Ask {
    Read,
    Set(i32),
}

const UNKNOWN: i32 = -1;
const MISSING: i32 = -2;

/// Dropping it ends the thread.
pub struct Brightness {
    ask: Sender<Ask>,
    level: Arc<AtomicI32>,
}

impl Brightness {
    /// Connect and read the brightness. `notify` gets WM_APP_PANEL whenever it has been read.
    pub fn open(notify: Wnd) -> Brightness {
        let (ask, asked) = channel();
        let level = Arc::new(AtomicI32::new(UNKNOWN));
        let shared = level.clone();
        std::thread::spawn(move || unsafe {
            let com = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
            if let Err(e) = serve(&asked, &shared, notify) {
                log!("brightness: {e}");
                shared.store(MISSING, Ordering::Relaxed);
                post(notify, WM_APP_PANEL, 0, 0);
            }
            if com {
                CoUninitialize();
            }
        });
        let b = Brightness { ask, level };
        b.read();
        b
    }

    pub fn read(&self) {
        let _ = self.ask.send(Ask::Read);
    }

    pub fn set(&self, percent: i32) {
        self.show(percent);
        let _ = self.ask.send(Ask::Set(percent));
    }

    /// Show a level without setting the screen yet (while a slider moves).
    pub fn show(&self, percent: i32) {
        self.level.store(percent, Ordering::Relaxed);
    }

    pub fn level(&self) -> Level {
        match self.level.load(Ordering::Relaxed) {
            UNKNOWN => Level::Unknown,
            MISSING => Level::Missing,
            v => Level::At(v),
        }
    }
}

unsafe fn serve(asked: &Receiver<Ask>, level: &AtomicI32, notify: Wnd) -> windows::core::Result<()> {
    let locator: IWbemLocator = CoCreateInstance(&WbemLocator, None, CLSCTX_INPROC_SERVER)?;
    let none = BSTR::new();
    let wmi = locator.ConnectServer(&BSTR::from(r"ROOT\WMI"), &none, &none, &none, WBEM_FLAG_CONNECT_USE_MAX_WAIT.0, &none, None)?;
    CoSetProxyBlanket(&wmi, RPC_C_AUTHN_WINNT, RPC_C_AUTHZ_NONE, None, RPC_C_AUTHN_LEVEL_CALL, RPC_C_IMP_LEVEL_IMPERSONATE, None, EOAC_NONE)?;
    let mut setter = None;
    while let Ok(first) = asked.recv() {
        // a moving slider asks faster than the screen can follow: only the newest level counts
        let (mut set, mut read) = (None, false);
        for ask in std::iter::once(first).chain(asked.try_iter()) {
            match ask {
                Ask::Set(v) => set = Some(v),
                Ask::Read => read = true,
            }
        }
        if let Some(percent) = set {
            if setter.is_none() {
                setter = Some(Setter::find(&wmi)?);
            }
            if let Some(Err(e)) = setter.as_ref().map(|s| s.set(&wmi, percent)) {
                log!("brightness: could not set {percent}%: {e}");
            }
        }
        if read {
            let v = first_of(&wmi, "SELECT CurrentBrightness FROM WmiMonitorBrightness")
                .and_then(|o| property(&o, w!("CurrentBrightness")))
                .and_then(|v| i32::try_from(&v).ok());
            level.store(v.map_or(MISSING, |v| v.clamp(0, 100)), Ordering::Relaxed);
            post(notify, WM_APP_PANEL, 0, 0);
        }
    }
    Ok(())
}

unsafe fn first_of(wmi: &IWbemServices, query: &str) -> Option<IWbemClassObject> {
    let how = WBEM_FLAG_FORWARD_ONLY | WBEM_FLAG_RETURN_IMMEDIATELY;
    let found = wmi.ExecQuery(&BSTR::from("WQL"), &BSTR::from(query), how, None).ok()?;
    let mut one = [None];
    let mut n = 0;
    let _ = found.Next(3000, &mut one, &mut n);
    one[0].take()
}

unsafe fn property(o: &IWbemClassObject, name: windows::core::PCWSTR) -> Option<VARIANT> {
    let mut v = VARIANT::default();
    o.Get(name, 0, &mut v, None, None).ok()?;
    Some(v)
}

/// The screen's WmiSetBrightness method, ready to call.
struct Setter {
    screen: BSTR,
    args: IWbemClassObject,
}

impl Setter {
    unsafe fn find(wmi: &IWbemServices) -> windows::core::Result<Setter> {
        let missing = || windows::core::Error::new(windows::Win32::Foundation::E_NOTIMPL, "this screen has no brightness control");
        let screen = first_of(wmi, "SELECT * FROM WmiMonitorBrightnessMethods").ok_or_else(missing)?;
        let path = property(&screen, w!("__PATH")).and_then(|v| BSTR::try_from(&v).ok()).ok_or_else(missing)?;
        let mut class = None;
        wmi.GetObject(&BSTR::from("WmiMonitorBrightnessMethods"), WBEM_GENERIC_FLAG_TYPE(0), None, Some(&mut class), None)?;
        let mut args = None;
        class.ok_or_else(missing)?.GetMethod(w!("WmiSetBrightness"), 0, &mut args, std::ptr::null_mut())?;
        Ok(Setter { screen: path, args: args.ok_or_else(missing)? })
    }

    unsafe fn set(&self, wmi: &IWbemServices, percent: i32) -> windows::core::Result<()> {
        let args = self.args.SpawnInstance(0)?;
        args.Put(w!("Timeout"), 0, &VARIANT::from(1i32), 0)?;
        args.Put(w!("Brightness"), 0, &VARIANT::from(percent.clamp(0, 100) as u8), 0)?;
        wmi.ExecMethod(&self.screen, &BSTR::from("WmiSetBrightness"), WBEM_GENERIC_FLAG_TYPE(0), None, &args, None, None)
    }
}
