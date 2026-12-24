//! App icons: from the shell, from a window, or drawn.

use std::ffi::c_void;

use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::UI::Shell::{IShellItemImageFactory, SIIGBF_BIGGERSIZEOK, SIIGBF_ICONONLY};
use windows::Win32::UI::WindowsAndMessaging::*;

use crate::gfx::{font, font_weight, top_down, Face, Img};
use crate::win::{hw, shell_item, Wnd};

/// BGRA pixels, top row first, as Windows gives them: with no alpha at all, with plain alpha, or premultiplied.
fn from_bgra(mut raw: Vec<u8>, w: i32, h: i32) -> Option<Img> {
    if raw.chunks_exact(4).all(|p| p[3] == 0) {
        raw.chunks_exact_mut(4).for_each(|p| p[3] = 255);
    } else if raw.chunks_exact(4).any(|p| p[0] > p[3] || p[1] > p[3] || p[2] > p[3]) {
        for p in raw.chunks_exact_mut(4) {
            let a = p[3] as u32;
            for c in &mut p[..3] {
                *c = ((*c as u32 * a + 127) / 255) as u8;
            }
        }
    }
    Img::from_pixels(raw, w, h)
}

fn from_hbitmap(b: HBITMAP) -> Option<Img> {
    unsafe {
        let mut bm = BITMAP::default();
        GetObjectW(b, std::mem::size_of::<BITMAP>() as i32, Some(&mut bm as *mut BITMAP as *mut c_void));
        let (w, h) = (bm.bmWidth, bm.bmHeight.abs());
        let img = if w > 0 && h > 0 {
            let mut raw = vec![0u8; (w * h * 4) as usize];
            let dc = GetDC(HWND::default());
            GetDIBits(dc, b, 0, h as u32, Some(raw.as_mut_ptr() as *mut c_void), &mut top_down(w, h), DIB_RGB_COLORS);
            ReleaseDC(HWND::default(), dc);
            from_bgra(raw, w, h)
        } else {
            None
        };
        let _ = DeleteObject(b);
        img
    }
}

/// The icon of anything the shell knows: a file, a program, or shell:AppsFolder\<app ID>.
pub fn shell_image(name: &str, size: i32) -> Option<Img> {
    let f: IShellItemImageFactory = shell_item(name)?;
    let b = unsafe { f.GetImage(SIZE { cx: size, cy: size }, SIIGBF_ICONONLY | SIIGBF_BIGGERSIZEOK) }.ok()?;
    from_hbitmap(b)
}

pub fn from_hicon(icon: HICON, size: i32) -> Option<Img> {
    let draw = |flags: DI_FLAGS| unsafe {
        let dc = CreateCompatibleDC(HDC::default());
        let mut bits: *mut c_void = std::ptr::null_mut();
        let n = (size * size * 4) as usize;
        let mut out = vec![0u8; n];
        if let Ok(dib) = CreateDIBSection(dc, &top_down(size, size), DIB_RGB_COLORS, &mut bits, HANDLE::default(), 0) {
            let old = SelectObject(dc, dib);
            std::ptr::write_bytes(bits as *mut u8, 0, n);
            let _ = DrawIconEx(dc, 0, 0, icon, size, size, 0, HBRUSH::default(), flags);
            let _ = GdiFlush();
            std::ptr::copy_nonoverlapping(bits as *const u8, out.as_mut_ptr(), n);
            SelectObject(dc, old);
            let _ = DeleteObject(dib);
        }
        let _ = DeleteDC(dc);
        out
    };
    let mut img = draw(DI_NORMAL);
    if img.chunks_exact(4).all(|p| p[3] == 0) {
        // an icon without alpha: take it from its mask (white = transparent)
        let mask = draw(DI_MASK);
        for (p, m) in img.chunks_exact_mut(4).zip(mask.chunks_exact(4)) {
            if m[0] > 127 {
                p.fill(0);
            } else {
                p[3] = 255;
            }
        }
    }
    Img::from_pixels(img, size, size)
}

/// The icon a window shows in its title bar.
pub fn window_hicon(h: Wnd) -> Option<HICON> {
    unsafe {
        for kind in [ICON_BIG, ICON_SMALL2, ICON_SMALL] {
            let mut res = 0usize;
            let ok = SendMessageTimeoutW(hw(h), WM_GETICON, WPARAM(kind as usize), LPARAM(0), SMTO_ABORTIFHUNG, 80, Some(&mut res));
            if ok.0 != 0 && res != 0 {
                return Some(HICON(res as *mut c_void));
            }
        }
        for i in [GCLP_HICON, GCLP_HICONSM] {
            let v = GetClassLongPtrW(hw(h), i);
            if v != 0 {
                return Some(HICON(v as *mut c_void));
            }
        }
    }
    None
}

/// A coloured tile with the app's first letter, when it has no icon.
pub fn letter(name: &str, size: i32) -> Img {
    let name = if name.is_empty() { "?" } else { name };
    let pairs = [
        (0xFF4F8DF7, 0xFF2456C7),
        (0xFF39C489, 0xFF158A5A),
        (0xFFF2884B, 0xFFCC4F1D),
        (0xFFB473F5, 0xFF7B3FCB),
        (0xFFF25C7A, 0xFFC02A4B),
        (0xFF4CC3D9, 0xFF1F8AA5),
    ];
    let (top, bottom) = pairs[name.chars().map(|c| c as usize).sum::<usize>() % 6];
    let s = size as f32;
    Img::drawn(size, |c| {
        let m = s * 0.1;
        c.fill_rrect_gradient(m, m, s - 2.0 * m, s - 2.0 * m, s * 0.22, top, bottom, None);
        let first: String = name.chars().next().map(|c| c.to_uppercase().collect()).unwrap_or_default();
        c.text(&first, font_weight(Face::Ui, s * 0.42, true), 0xFFFFFFFF, 0.0, 0.0, s, s);
    })
}

pub fn glyph(ch: &str, size: i32, color: u32, em: f32) -> Img {
    let s = size as f32;
    Img::drawn(size, |c| c.text(ch, font(Face::Icon, s * em), color, 0.0, 0.0, s, s))
}

pub fn start_logo(size: i32) -> Img {
    let s = size as f32;
    Img::drawn(size, |c| {
        let logo = s * 0.74;
        let gap = logo * 0.07;
        let q = (logo - gap) / 2.0;
        let o = (s - logo) / 2.0;
        for dx in [0.0, 1.0] {
            for dy in [0.0, 1.0] {
                let (x, y) = (o + dx * (q + gap), o + dy * (q + gap));
                c.fill_rrect_gradient(x, y, q, q, q * 0.12, 0xFF64D2FF, 0xFF0A62D6, Some([o, o, o + logo, o + logo]));
            }
        }
    })
}
