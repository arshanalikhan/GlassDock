//! Drawing the dock: the glass slab, icons, status, clock and labels.

use std::rc::Rc;

use crate::apps::Group;
use crate::dock::{Dock, Item, Kind, Part, FLASH_PULSE};
use crate::gfx::{font, measure, Canvas, Face, Img, Surface};
use crate::theme::Theme;
use crate::sysinfo::{battery_glyph, shown_net, volume_glyph, wifi_glyph, Net};
use crate::usage::format_bytes;
use crate::win::now;

/// The glass of a pop-up (window previews, Quick Settings), filling a window of this size.
pub fn draw_panel(c: &Canvas, t: &Theme, w: f32, h: f32, r: f32, s: f32) {
    c.fill_rrect(0.0, 0.0, w, h, r, t.panel_fill);
    c.fill_rrect_gradient(0.0, 0.0, w, h, r, t.glaze_top, t.glaze_bottom, None);
    let rim = (0.8 * s).max(1.0);
    c.stroke_rrect_gradient(rim / 2.0, rim / 2.0, w - rim, h - rim, (r - rim / 2.0).max(0.5), t.rim_top, t.rim_bottom, rim);
}

impl Dock {
    pub fn render(&self) {
        self.pending_render.set(false);
        if self.hwnd.get() == 0 || self.quitting.get() || self.win_w.get() == 0 {
            return;
        }
        // load missing icons first: that calls into the shell, which can call back into the dock
        for g in self.group_list() {
            self.group_icon(&g);
        }
        let (w, h) = (self.win_w.get(), self.win_h.get());
        let Ok(mut slot) = self.surface.try_borrow_mut() else { return };
        if slot.as_ref().is_none_or(|s| (s.w, s.h) != (w, h)) {
            *slot = Some(Surface::new(w, h));
        }
        let Some(surface) = slot.as_ref() else { return };
        let c = &surface.c;
        c.clear();
        let (bx, by) = (self.side_pad.get() as f32, self.top_extra.get() as f32);
        self.draw_glass(c, bx, by);
        let dragged = self.drag_group.borrow().clone().filter(|_| self.dragging.get());
        for it in self.items() {
            if !matches!((&it.group, &dragged), (Some(a), Some(b)) if Rc::ptr_eq(a, b)) {
                self.draw_item(c, &it, bx, by);
            }
        }
        let hover = self.hover.borrow().clone();
        if dragged.is_some() {
            self.draw_drag(c, by);
        } else if let Some(it) = hover {
            let preview_up = self.preview().visible.get() && it.kind == Kind::App;
            if self.cfg.flag("labels") && !self.pressing.get() && !self.menu_open.get() && !preview_up {
                self.draw_label(c, &it, bx, by);
            }
        }
        surface.present(self.hwnd.get(), self.win_x.get(), self.win_y.get());
    }

    /// The glass slab: soft shadow, light tint over the live blur, gloss on the upper half, a bright edge that catches the
    /// light from above, and a fine dark outline for definition.
    fn draw_glass(&self, c: &Canvas, bx: f32, by: f32) {
        let (s, t) = (self.s(), self.theme());
        let (w, h, r) = (self.body_w.get() as f32, self.body_h.get() as f32, self.radius.get());
        c.ring_shadow(bx, by, w, h, r, s, 1.25, !t.light);
        c.fill_rrect(bx, by, w, h, r, if self.live_glass() { t.tint(self.luma.get()) } else { t.fill });
        c.fill_rrect_gradient(bx, by, w, h, r, t.glaze_top, t.glaze_bottom, None);
        c.clip_rrect(bx, by, w, h, r);
        c.fill_rrect_gradient(bx, by, w, h * 0.52, 0.1, t.sheen_a, t.sheen_b, None);
        c.reset_clip();
        let rim = (0.8 * s).max(1.0);
        c.stroke_rrect_gradient(bx + rim / 2.0, by + rim / 2.0, w - rim, h - rim, (r - rim / 2.0).max(0.5), t.rim_top, t.rim_bottom, rim);
        c.stroke_rrect(bx - 0.5, by - 0.5, w + 1.0, h + 1.0, r + 0.5, t.outline, 1.0);
    }

    fn item_image(&self, it: &Item) -> Option<Rc<Img>> {
        match &it.group {
            Some(g) => g.icon.borrow().clone(),
            None => self.glyphs.borrow().get(&it.kind).cloned(),
        }
    }

    fn draw_item(&self, c: &Canvas, it: &Rc<Item>, bx: f32, by: f32) {
        let (s, t) = (self.s(), self.theme());
        let bh = self.body_h.get() as f32;
        let (x0, w) = (bx + it.x as f32, it.w as f32);
        let (cx, cy) = (x0 + w / 2.0, by + bh / 2.0);
        let is = |o: &Option<Rc<Item>>| o.as_ref().is_some_and(|o| Rc::ptr_eq(o, it));
        let hovered = is(&self.hover.borrow());
        let pressed = hovered && self.pressing.get() && is(&self.press.borrow());
        let magnify = self.cfg.flag("magnify") && self.cfg.num("magnify_amount") > 0.0;
        if hovered && (matches!(it.kind, Kind::Tray | Kind::Status | Kind::Clock) || (it.kind.magnifies() && !magnify)) {
            c.fill_rrect(x0 + 2.0 * s, by + 5.0 * s, w - 4.0 * s, bh - 10.0 * s, 8.0 * s, if pressed { t.pressed } else { t.hover });
        }
        match it.kind {
            Kind::Sep => c.line(cx, cy - 11.0 * s, cx, cy + 11.0 * s, t.sep, (0.8 * s).max(1.0)),
            Kind::Start | Kind::Search | Kind::TaskView | Kind::App => {
                let size = self.icon_px.get() * it.scale.get() * if pressed { 0.9 } else { 1.0 };
                let bottom = by + self.icon_top.get() + self.icon_px.get();
                let mut lift = 0.0;
                if let Some(g) = it.group.as_ref().filter(|g| g.launched.get() > 0.0) {
                    let bounce = ((now() - g.launched.get()) / 0.55) as f32; // it bounces while the app starts
                    if bounce < 4.0 {
                        lift = (bounce * std::f32::consts::PI).sin().abs() * 9.0 * s;
                    }
                }
                if let Some(img) = self.item_image(it) {
                    c.image(&img, cx - size / 2.0, bottom - size - lift, size, size);
                }
                if let Some(g) = it.group.as_ref().filter(|g| !g.windows.borrow().is_empty()) {
                    self.draw_mark(c, g, cx, by + bh - 5.5 * s);
                }
            }
            Kind::Tray => c.text("\u{E70E}", font(Face::Icon, 12.0 * s), t.text2, x0, cy - 12.0 * s, w, 24.0 * s),
            Kind::Settings => c.text("\u{E713}", font(Face::Icon, 14.0 * s), t.text2, x0, cy - 12.0 * s, w, 24.0 * s),
            Kind::Status => self.draw_status(c, x0, cy),
            Kind::Clock => {
                let st = self.sys.get();
                if self.cfg.flag("show_date") {
                    c.text_at(&st.time, font(Face::Ui, 12.5 * s), t.text, x0, cy - 18.0 * s, w, 18.0 * s, 1, 2, false);
                    c.text_at(&st.date, font(Face::Ui, 11.5 * s), t.text2, x0, cy + 0.5 * s, w, 17.0 * s, 1, 0, false);
                } else {
                    c.text(&st.time, font(Face::Ui, 13.5 * s), t.text, x0, cy - 12.0 * s, w, 24.0 * s);
                }
            }
        }
    }

    /// The mark under a running app: a dot, a pill for the app you're in, orange when it wants attention.
    fn draw_mark(&self, c: &Canvas, g: &Rc<Group>, cx: f32, y: f32) {
        let (s, t) = (self.s(), self.theme());
        let flashed = {
            let f = self.flashing.borrow();
            g.windows.borrow().iter().filter_map(|h| f.get(h).copied()).reduce(f64::max)
        };
        let active = self.active.borrow().as_ref().is_some_and(|a| Rc::ptr_eq(a, g));
        let (color, w) = match flashed {
            Some(at) => {
                let a = if now() - at < FLASH_PULSE { 0.55 + 0.45 * (now() * 6.0).sin() } else { 1.0 };
                (((255.0 * a) as u32) << 24 | t.flash & 0xFFFFFF, 16.0 * s)
            }
            None if active => (t.accent, 16.0 * s),
            None => (t.dot, 6.0 * s),
        };
        c.fill_rrect(cx - w / 2.0, y - 1.5 * s, w, 3.0 * s, 1.5 * s, color);
    }

    fn draw_status(&self, c: &Canvas, x0: f32, cy: f32) {
        let (s, t, st) = (self.s(), self.theme(), self.sys.get());
        let (small, icon) = (font(Face::Ui, 11.0 * s), font(Face::Icon, 16.0 * s));
        // two lines, like the clock's: a label or arrow on the left, the value right-aligned
        let two = |x: f32, w: f32, vx: f32, rows: [(&str, &str, u32); 2]| {
            let [(l1, v1, c1), (l2, v2, c2)] = rows;
            let (y1, y2, h) = (cy - 17.0 * s, cy + 0.5 * s, 16.5 * s);
            c.text_at(l1, small, t.text2, x, y1, w, h, 0, 2, false);
            c.text_at(v1, small, c1, vx, y1, x + w - vx, h, 2, 2, false);
            c.text_at(l2, small, t.text2, x, y2, w, h, 0, 0, false);
            c.text_at(v2, small, c2, vx, y2, x + w - vx, h, 2, 0, false);
        };
        let mut x = x0 + 10.0 * s;
        for (part, w) in self.status_parts() {
            let glyph = |g: &str, color: u32| c.text(g, icon, color, x, cy - 12.0 * s, w, 24.0 * s);
            match part {
                Part::Load => {
                    let warn = |hot: bool| if hot { 0xFFFF6B6B } else { t.text };
                    let cpu = warn(self.sys.cpu.get().is_some_and(|v| v >= 90.0));
                    let ram = warn(self.sys.ram.get().is_some_and(|r| r.0 >= 90));
                    two(x, w, x, [("CPU", &st.cpu, cpu), ("RAM", &st.ram, ram)]);
                }
                Part::Speed => {
                    let vx = x + measure("↓", small).0 + 3.0 * s;
                    two(x, w, vx, [("↓", &st.down, t.text), ("↑", &st.up, t.text)]);
                }
                Part::Net => match st.net {
                    Net::Wifi => {
                        glyph("\u{E701}", t.dim);
                        glyph(&wifi_glyph(st.signal), t.text);
                    }
                    Net::Ethernet => glyph("\u{E839}", t.text),
                    Net::Offline => glyph("\u{F384}", t.text2),
                },
                Part::Volume => glyph(&volume_glyph(st.volume, st.muted), t.text),
                Part::Battery => {
                    if let Some(b) = st.battery {
                        let color = match b.percent {
                            _ if b.charging => t.text,
                            0..=10 => 0xFFFF6B6B,
                            11..=20 => 0xFFFFC83D,
                            _ => t.text,
                        };
                        glyph(&battery_glyph(b), color);
                    }
                }
                Part::Percent => {
                    if let Some(b) = st.battery {
                        let f = font(Face::Ui, 12.0 * s);
                        c.text_at(&format!("{}%", b.percent), f, t.text, x, cy - 12.0 * s, w + 4.0 * s, 24.0 * s, 0, 1, false);
                    }
                }
            }
            x += w + 6.0 * s;
        }
    }

    /// The label shown over a button while the mouse is on it.
    pub fn tooltip(&self, it: &Item) -> String {
        let st = self.sys.get();
        match it.kind {
            Kind::App => it.group.as_ref().map(|g| g.name()).unwrap_or_default(),
            Kind::Start => "Start".into(),
            Kind::Search => "Search".into(),
            Kind::TaskView => "Task View".into(),
            Kind::Tray => "Show hidden icons".into(),
            Kind::Settings => "GlassDock settings".into(),
            Kind::Clock => self.sys.long_date.borrow().clone(),
            Kind::Sep => String::new(),
            Kind::Status => {
                if let (true, Some((pct, used, all))) = (self.hover_load.get(), self.sys.ram.get()) {
                    let gb = |n: u64| n as f64 / (1u64 << 30) as f64;
                    let (used, all) = (gb(used), gb(all));
                    return format!("CPU {}  ·  Memory in use {used:.1} of {all:.1} GB ({pct}%)  ·  Click for Task Manager", st.cpu);
                }
                let mut p = vec![match st.net {
                    Net::Wifi if st.ssid.is_empty() => "Wi-Fi".to_string(),
                    Net::Wifi => format!("Wi-Fi: {}", shown_net(&st.ssid)),
                    Net::Ethernet if st.internet => "Ethernet".into(),
                    Net::Ethernet => "Ethernet (no internet)".into(),
                    Net::Offline => "Not connected".into(),
                }];
                let rows = self.usage.summary();
                if !rows.is_empty() {
                    let (today, all) = (rows.iter().map(|r| r.today).sum(), rows.iter().map(|r| r.all).sum());
                    p.push(format!("Data used today {}, since {}: {}", format_bytes(today), self.usage.since(), format_bytes(all)));
                }
                p.push(match st.volume {
                    None => "No audio device".into(),
                    Some(_) if st.muted => "Muted".into(),
                    Some(v) => format!("Volume {:.0}%", v * 100.0),
                });
                if let Some(b) = st.battery {
                    p.push(format!("Battery {}%{}", b.percent, if b.charging { " (charging)" } else { "" }));
                }
                if self.keep_awake.get() {
                    p.push("Keep awake on".into());
                }
                p.join("  ·  ")
            }
        }
    }

    fn draw_label(&self, c: &Canvas, it: &Item, bx: f32, by: f32) {
        let mut text = self.tooltip(it);
        if text.is_empty() {
            return;
        }
        if text.chars().count() > 110 {
            text = text.chars().take(109).chain(['…']).collect();
        }
        let (s, t) = (self.s(), self.theme());
        let f = font(Face::Ui, 12.5 * s);
        let (pw, ph) = (measure(&text, f).0 + 22.0 * s, 27.0 * s);
        let top = if it.kind.magnifies() { by + self.icon_top.get() + self.icon_px.get() * (1.0 - it.scale.get()) } else { by };
        let y = top - 7.0 * s - ph;
        let x = (bx + it.centre() - pw / 2.0).min(self.win_w.get() as f32 - pw - 2.0 * s).max(2.0 * s);
        c.fill_rrect(x, y, pw, ph, 8.0 * s, t.label_bg);
        c.stroke_rrect(x + 0.5, y + 0.5, pw - 1.0, ph - 1.0, 8.0 * s, t.label_border, 1.0);
        c.text(&text, f, t.label_text, x, y - 0.5 * s, pw, ph);
    }

    /// The pin being dragged, over the rest.
    fn draw_drag(&self, c: &Canvas, by: f32) {
        let Some(icon) = self.drag_group.borrow().as_ref().and_then(|g| g.icon.borrow().clone()) else { return };
        let s = self.s();
        let size = self.icon_px.get() * 1.12;
        let cx = self.drag_x.get() - self.drag_dx.get();
        let y = by + self.icon_top.get() + self.icon_px.get() - size - 6.0 * s;
        let remove = self.drag_remove.get();
        c.image_faded(&icon, cx - size / 2.0, y, size, size, if remove { 0.45 } else { 0.92 });
        if remove {
            let t = self.theme();
            let f = font(Face::Ui, 12.0 * s);
            let text = "Remove from dock";
            let (pw, ph) = (measure(text, f).0 + 20.0 * s, 25.0 * s);
            let x = (cx - pw / 2.0).min(self.win_w.get() as f32 - pw - 2.0 * s).max(2.0 * s);
            c.fill_rrect(x, y - ph - 6.0 * s, pw, ph, 8.0 * s, t.label_bg);
            c.text(text, f, t.label_text, x, y - ph - 6.0 * s, pw, ph);
        }
    }
}
