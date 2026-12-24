//! Colours of the glass and everything on it, dark or light. Colours are 0xAARRGGBB.

use crate::config::Config;
use crate::win::{reg_bytes, reg_dword};

const PERSONALIZE: &str = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";

pub fn system_light() -> bool {
    reg_dword(PERSONALIZE, "SystemUsesLightTheme") == Some(1)
}

/// Windows' app mode is dark (Settings > Personalization > Colors).
pub fn dark_mode_on() -> bool {
    reg_dword(PERSONALIZE, "AppsUseLightTheme") == Some(0)
}

/// Switch Windows (apps and the system: taskbar, Start, the dock's "Follow Windows" glass) to dark or light, as
/// Settings does: two registry values, then the broadcast that tells open apps to repaint.
pub fn set_dark_mode(dark: bool) {
    let v = (!dark as u32).to_le_bytes();
    let kind = windows::Win32::System::Registry::REG_DWORD;
    if !(crate::win::reg_set(PERSONALIZE, "AppsUseLightTheme", kind, &v) && crate::win::reg_set(PERSONALIZE, "SystemUsesLightTheme", kind, &v)) {
        crate::log!("dark mode switch failed");
        return;
    }
    crate::win::announce_colors();
}

fn accent_color(light: bool) -> u32 {
    let i = if light { 4 } else { 1 } * 4;
    match reg_bytes(r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent", "AccentPalette") {
        Some(p) if p.len() >= i + 3 => 0xFF000000 | (p[i] as u32) << 16 | (p[i + 1] as u32) << 8 | p[i + 2] as u32,
        _ if light => 0xFF0067C0,
        _ => 0xFF4CC2FF,
    }
}

#[derive(Clone)]
pub struct Theme {
    pub light: bool,
    pub frosted: bool,
    pub accent: u32,
    pub flash: u32,
    pub fill: u32,
    pub glaze_top: u32,
    pub glaze_bottom: u32,
    pub sheen_a: u32,
    pub sheen_b: u32,
    pub rim_top: u32,
    pub rim_bottom: u32,
    pub outline: u32,
    pub text: u32,
    pub text2: u32,
    pub dim: u32,
    pub hover: u32,
    pub pressed: u32,
    pub sep: u32,
    pub dot: u32,
    pub label_bg: u32,
    pub label_border: u32,
    pub label_text: u32,
    pub panel_fill: u32,
    pub card_hover: u32,
    /// AABBGGRR, for the standard-blur fallback.
    pub blur_tint: u32,
    tint_rgb: u32,
    tint_range: (u32, u32),
}

impl Theme {
    pub fn new(cfg: &Config) -> Theme {
        let mode = cfg.text("theme");
        let light = if mode == "auto" || mode.is_empty() { system_light() } else { mode == "light" };
        let frosted = cfg.flag("frosted");
        // with transparency off, Windows shows no blur: stay readable
        let clear = reg_dword(PERSONALIZE, "EnableTransparency") != Some(0);
        let accent = accent_color(light);
        if !light {
            let tint = if !clear { 0xEE } else if frosted { 0x84 } else { 0x3C };
            Theme {
                light,
                frosted,
                accent,
                flash: 0xFFFFB13B,
                fill: tint << 24 | 0x16161C,
                glaze_top: 0x1AFFFFFF,
                glaze_bottom: 0x04FFFFFF,
                sheen_a: 0x24FFFFFF,
                sheen_b: 0x00FFFFFF,
                rim_top: 0xA8FFFFFF,
                rim_bottom: 0x1CFFFFFF,
                outline: 0x4D000000,
                text: 0xFFFFFFFF,
                text2: 0xCCFFFFFF,
                dim: 0x55FFFFFF,
                hover: 0x1FFFFFFF,
                pressed: 0x12FFFFFF,
                sep: 0x33FFFFFF,
                dot: 0xA0FFFFFF,
                label_bg: 0xEE2A2A2E,
                label_border: 0x2AFFFFFF,
                label_text: 0xFFFFFFFF,
                panel_fill: if !clear { 0xEE1E1E22 } else { 0x8A1A1A20 },
                card_hover: 0x1AFFFFFF,
                blur_tint: 0x60202020,
                tint_rgb: 0x16161C,
                tint_range: if !clear { (0xEE, 0xEE) } else if frosted { (0x84, 0xB4) } else { (0x3C, 0xA0) },
            }
        } else {
            let tint = if !clear { 0xF0 } else if frosted { 0x96 } else { 0x40 };
            Theme {
                light,
                frosted,
                accent,
                flash: 0xFFFFB13B,
                fill: tint << 24 | 0xF7F7FA,
                glaze_top: 0x4DFFFFFF,
                glaze_bottom: 0x12FFFFFF,
                sheen_a: 0x4DFFFFFF,
                sheen_b: 0x00FFFFFF,
                rim_top: 0xF2FFFFFF,
                rim_bottom: 0x5CFFFFFF,
                outline: 0x2B000000,
                text: 0xFF1B1B1F,
                text2: 0xB3000000,
                dim: 0x45000000,
                hover: 0x18000000,
                pressed: 0x0E000000,
                sep: 0x2A000000,
                dot: 0x8A000000,
                label_bg: 0xF5FAFAFB,
                label_border: 0x1C000000,
                label_text: 0xFF1B1B1F,
                panel_fill: if !clear { 0xF0F5F5F7 } else { 0xA6F5F5F7 },
                card_hover: 0x14000000,
                blur_tint: 0x60F5F5F5,
                tint_rgb: 0xF7F7FA,
                tint_range: if !clear { (0xF0, 0xF0) } else if frosted { (0x96, 0xC4) } else { (0x40, 0xAC) },
            }
        }
    }

    /// Glass tint for a backdrop of average brightness `luma` (0..1): clear over dark backgrounds and smokier over
    /// bright ones in the dark theme, the reverse in the light one.
    pub fn tint(&self, luma: Option<f32>) -> u32 {
        let (lo, hi) = (self.tint_range.0 as f32, self.tint_range.1 as f32);
        let k = match luma {
            None => 0.0,
            Some(l) if !self.light => ((l - 0.30) / 0.50).clamp(0.0, 1.0),
            Some(l) => ((0.70 - l) / 0.50).clamp(0.0, 1.0),
        };
        ((lo + (hi - lo) * k) as u32) << 24 | self.tint_rgb
    }
}
