//! Live glass: Windows.UI.Composition paints the blurred desktop behind a window, clipped to any rounded shape.
//! Where that's unavailable, Windows' standard blur is used, which only Windows itself can round.

use std::cell::Cell;
use std::ffi::c_void;

use windows::core::{s, w, Interface, PCSTR};
use windows::Foundation::Numerics::Vector2;
use windows::System::DispatcherQueueController;
use windows::Win32::Foundation::{BOOL, HWND};
use windows::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress, LoadLibraryW};
use windows::Win32::System::WinRT::Composition::ICompositorDesktopInterop;
use windows::Win32::System::WinRT::{CreateDispatcherQueueController, DispatcherQueueOptions, DQTAT_COM_NONE, DQTYPE_THREAD_CURRENT};
use windows::UI::Composition::Desktop::DesktopWindowTarget;
use windows::UI::Composition::{CompositionRoundedRectangleGeometry, Compositor, SpriteVisual};

use crate::log;
use crate::theme::Theme;
use crate::win::{dwm_set, hw, Wnd};

const DWMWA_USE_HOSTBACKDROPBRUSH: i32 = 17;

/// One compositor per process. It needs a DispatcherQueue on this thread, which the message loop serves.
pub struct Composition {
    inner: Option<(DispatcherQueueController, Compositor)>,
}

impl Composition {
    pub fn new() -> Composition {
        let make = || -> windows::core::Result<_> {
            let q = unsafe {
                CreateDispatcherQueueController(DispatcherQueueOptions {
                    dwSize: std::mem::size_of::<DispatcherQueueOptions>() as u32,
                    threadType: DQTYPE_THREAD_CURRENT,
                    apartmentType: DQTAT_COM_NONE,
                })?
            };
            Ok((q, Compositor::new()?))
        };
        match make() {
            Ok(i) => Composition { inner: Some(i) },
            Err(e) => {
                log!("live glass unavailable, using the standard blur: {e}");
                Composition { inner: None }
            }
        }
    }

    pub fn ok(&self) -> bool {
        self.inner.is_some()
    }

    pub fn backdrop(&self, h: Wnd) -> Option<Backdrop> {
        let (_, c) = self.inner.as_ref()?;
        match Backdrop::new(c, h) {
            Ok(b) => Some(b),
            Err(e) => {
                log!("live glass failed for a window: {e}");
                None
            }
        }
    }
}

/// A window-sized sprite painted with the blurred desktop behind it, clipped to a rounded rectangle.
pub struct Backdrop {
    _target: DesktopWindowTarget,
    visual: SpriteVisual,
    geometry: CompositionRoundedRectangleGeometry,
    shape: Cell<(f32, f32, f32)>,
}

impl Backdrop {
    fn new(c: &Compositor, h: Wnd) -> windows::core::Result<Backdrop> {
        dwm_set(h, DWMWA_USE_HOSTBACKDROPBRUSH, 1);
        let interop: ICompositorDesktopInterop = c.cast()?;
        let target = unsafe { interop.CreateDesktopWindowTarget(hw(h), true)? };
        let visual = c.CreateSpriteVisual()?;
        visual.SetBrush(&c.CreateHostBackdropBrush()?)?;
        let geometry = c.CreateRoundedRectangleGeometry()?;
        visual.SetClip(&c.CreateGeometricClipWithGeometry(&geometry)?)?;
        target.SetRoot(&visual)?;
        Ok(Backdrop { _target: target, visual, geometry, shape: Cell::new((0.0, 0.0, -1.0)) })
    }

    pub fn set_shape(&self, w: i32, h: i32, r: f32) {
        let new = (w as f32, h as f32, r);
        if self.shape.replace(new) == new {
            return;
        }
        let size = Vector2 { X: new.0, Y: new.1 };
        let _ = self.visual.SetSize(size);
        let _ = self.geometry.SetSize(size);
        let _ = self.geometry.SetCornerRadius(Vector2 { X: r, Y: r });
    }
}

/// Ask Windows to blur whatever is behind the window (the fallback).
pub fn set_blur(h: Wnd, theme: &Theme) {
    #[repr(C)]
    struct AccentPolicy {
        state: i32,
        flags: i32,
        color: u32,
        animation: i32,
    }
    #[repr(C)]
    struct CompositionData {
        attribute: i32,
        data: *mut c_void,
        size: usize,
    }
    type Set = unsafe extern "system" fn(HWND, *mut CompositionData) -> BOOL;
    let mut a = if theme.frosted {
        AccentPolicy { state: 4, flags: 2, color: theme.blur_tint, animation: 0 } // acrylic
    } else {
        AccentPolicy { state: 3, flags: 0, color: 0, animation: 0 } // blur behind
    };
    unsafe {
        let Ok(user32) = GetModuleHandleW(w!("user32.dll")) else { return };
        if let Some(f) = GetProcAddress(user32, s!("SetWindowCompositionAttribute")) {
            let f: Set = std::mem::transmute(f);
            let mut d = CompositionData { attribute: 19, data: &mut a as *mut _ as *mut c_void, size: std::mem::size_of::<AccentPolicy>() };
            let _ = f(hw(h), &mut d);
        }
    }
}

/// Dark or light right-click menus, to match the dock.
pub fn set_menu_theme(light: bool) {
    unsafe {
        let Ok(ux) = LoadLibraryW(w!("uxtheme.dll")) else { return };
        // by number: SetPreferredAppMode, FlushMenuThemes
        if let Some(f) = GetProcAddress(ux, PCSTR(135 as *const u8)) {
            let f: unsafe extern "system" fn(i32) -> i32 = std::mem::transmute(f);
            f(if light { 3 } else { 2 }); // ForceLight, ForceDark
        }
        if let Some(f) = GetProcAddress(ux, PCSTR(136 as *const u8)) {
            let f: unsafe extern "system" fn() = std::mem::transmute(f);
            f();
        }
    }
}
