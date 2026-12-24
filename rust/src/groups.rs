//! Which apps are on the dock: pins first, then whatever else is running, each with its windows.

use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use windows::core::GUID;
use windows::Win32::UI::Shell::PropertiesSystem::PROPERTYKEY;
use windows::Win32::UI::WindowsAndMessaging::WS_EX_TOPMOST;

use crate::apps::*;
use crate::config::{Pin, APPS_FOLDER};
use crate::dock::Dock;
use crate::gfx::Img;
use crate::win::*;
use crate::{icons, log};

pub fn cut(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// Where a shortcut leads.
fn target_path(name: &str) -> String {
    const PKEY_TARGET: PROPERTYKEY = PROPERTYKEY { fmtid: GUID::from_u128(0xB9B4B3FC_2B51_4A42_B5D8_324146AFCF25), pid: 2 };
    file_property(name, &PKEY_TARGET)
}

/// (app ID, program) a pin stands for, lower case.
pub fn pin_target(pin: &Pin) -> (String, String) {
    let aumid = pin.get("aumid").trim().to_string();
    let mut exe = match pin.get("path") {
        p if p.to_lowercase().ends_with(".lnk") => target_path(p),
        p => p.to_string(),
    };
    if exe.is_empty() && !aumid.is_empty() {
        exe = if aumid.eq_ignore_ascii_case("Microsoft.Windows.Explorer") {
            format!(r"{}\explorer.exe", std::env::var("WINDIR").unwrap_or(r"C:\Windows".into()))
        } else {
            target_path(&format!("{APPS_FOLDER}{aumid}"))
        };
    }
    let exe = exe.to_lowercase();
    (aumid.to_lowercase(), if exe.ends_with(".exe") { exe } else { String::new() })
}

/// A pin on the dock, with the app ID and program it stands for (lower case).
struct Pinned {
    group: Rc<Group>,
    aumid: String,
    exe: String,
}

/// The pin a window belongs to, if any.
fn pin_for(pinned: &[Pinned], aumid: &str, exe: &str) -> Option<Rc<Group>> {
    let find = |f: &dyn Fn(&Pinned) -> bool| pinned.iter().find(|p| f(p)).map(|p| p.group.clone());
    if aumid.is_empty() {
        return find(&|p| same_app_exe(&p.exe, exe));
    }
    if let Some(g) = find(&|p| p.aumid == aumid) {
        return Some(g);
    }
    if !aumid.contains("_crx_") {
        // browser profiles use IDs like "Chrome.UserData.Profile2"; web apps (_crx_) stay separate
        let profile = |p: &Pinned| {
            !p.aumid.is_empty()
                && aumid.strip_prefix(&p.aumid).is_some_and(|r| r.starts_with('.'))
                && (p.exe.is_empty() || same_app_exe(&p.exe, exe))
        };
        if let Some(g) = find(&profile) {
            return Some(g);
        }
    }
    find(&|p| p.aumid.is_empty() && same_app_exe(&p.exe, exe))
}

impl Dock {
    /// What a pin stands for, looked up once.
    fn pin_info(&self, pin: &Pin) -> (String, String) {
        let key = pin.key();
        if let Some(i) = self.pin_cache.borrow().get(&key) {
            return i.clone();
        }
        let info = pin_target(pin);
        self.pin_cache.borrow_mut().insert(key, info.clone());
        info
    }

    pub fn refresh_windows(&self, layout: bool) {
        let own = self.own.borrow().clone();
        let open = task_windows(&own);
        let alive: HashSet<Wnd> = open.iter().copied().collect();
        self.wininfo.borrow_mut().retain(|h, _| alive.contains(h));
        let t = now();
        let mut infos = Vec::with_capacity(open.len());
        for &h in &open {
            let old = self.wininfo.borrow().get(&h).cloned();
            // re-read young windows: apps often set their identity a moment after the window appears
            let info = match old {
                Some(i) if i.complete && t - i.born >= 20.0 && self.ticks() % 30 != 29 => i,
                old => {
                    let mut i = WinInfo::new(h);
                    i.born = old.map(|o| o.born).unwrap_or(t);
                    self.wininfo.borrow_mut().insert(h, i.clone());
                    i
                }
            };
            infos.push(info);
        }
        *self.last_infos.borrow_mut() = infos.clone();
        self.flashing.borrow_mut().retain(|h, _| alive.contains(h));
        self.note_topmost(&open);
        self.build_groups(&infos, layout);
    }

    /// Log any app window that becomes always-on-top, to find what sets it (apps then seem not to open from the dock).
    fn note_topmost(&self, open: &[Wnd]) {
        let top: HashSet<Wnd> = open.iter().copied().filter(|&h| ex_style(h) & WS_EX_TOPMOST.0 != 0).collect();
        let before = self.topmost_seen.replace(Some(top.clone()));
        for h in before.iter().flat_map(|b| top.difference(b)) {
            let fg = foreground();
            let exe = self.wininfo.borrow().get(h).map(|i| i.exe.clone()).unwrap_or_default();
            log!(
                "a window became always-on-top: {} ({}); in front: {}",
                cut(&window_text(*h), 40),
                exe.rsplit('\\').next().filter(|e| !e.is_empty()).unwrap_or("?"),
                if fg != 0 { cut(&window_text(fg), 40) } else { "none".into() }
            );
        }
    }

    pub fn build_groups(&self, infos: &[WinInfo], layout: bool) {
        let old = self.group_list();
        // an app keeps its group (and icon) for as long as it's on the dock
        let keep = |key: &str| old.iter().find(|g| g.key == key).cloned().unwrap_or_else(|| Group::new(key));

        let mut pinned: Vec<Pinned> = Vec::new();
        for p in self.cfg.pins() {
            let key = p.key();
            if pinned.iter().any(|o| o.group.key == key) {
                continue;
            }
            let g = keep(&key);
            let (aumid, exe) = self.pin_info(&p);
            *g.aumid.borrow_mut() = p.get("aumid").to_string();
            if !p.get("name").is_empty() {
                *g.name.borrow_mut() = p.get("name").to_string();
            }
            *g.pin.borrow_mut() = Some(p);
            pinned.push(Pinned { group: g, aumid, exe });
        }

        let mut loose: Vec<Rc<Group>> = Vec::new();
        let mut windows: HashMap<String, Vec<Wnd>> = HashMap::new();
        for i in infos {
            let g = pin_for(&pinned, &i.aumid.to_lowercase(), &i.exe.to_lowercase()).unwrap_or_else(|| {
                let key = format!("run:{}", i.key);
                if let Some(g) = loose.iter().find(|g| g.key == key) {
                    return g.clone();
                }
                let g = keep(&key);
                *g.pin.borrow_mut() = None;
                *g.aumid.borrow_mut() = i.aumid.clone();
                *g.exe.borrow_mut() = i.exe.clone();
                loose.push(g.clone());
                g
            });
            windows.entry(g.key.clone()).or_default().push(i.hwnd);
            if g.exe.borrow().is_empty() {
                *g.exe.borrow_mut() = i.exe.clone();
            }
        }

        // running apps keep the order they first appeared in
        let order = {
            let mut o = self.run_order.borrow_mut();
            for g in &loose {
                if !o.contains(&g.key) {
                    o.push(g.key.clone());
                }
            }
            o.retain(|k| loose.iter().any(|g| &g.key == k));
            o.clone()
        };
        let mut groups: Vec<Rc<Group>> = pinned.into_iter().map(|p| p.group).collect();
        groups.extend(order.iter().filter_map(|k| loose.iter().find(|g| &g.key == k).cloned()));
        for g in &groups {
            let w = windows.remove(&g.key).unwrap_or_default();
            if g.name.borrow().is_empty() {
                let (aumid, exe) = (g.aumid.borrow().clone(), g.exe.borrow().clone());
                let name = app_name(&aumid, &exe, w.first().copied());
                *g.name.borrow_mut() = name;
            }
            if g.launched.get() > 0.0 && (!w.is_empty() || now() - g.launched.get() > 8.0) {
                g.launched.set(0.0);
            }
            *g.windows.borrow_mut() = w;
        }
        let same = old.len() == groups.len() && old.iter().zip(&groups).all(|(a, b)| a.key == b.key);
        *self.groups.borrow_mut() = groups;
        self.update_active(false);
        let hovered = self.hover.borrow().as_ref().and_then(|i| i.group.clone());
        if hovered.is_some_and(|g| !self.groups.borrow().iter().any(|o| o.key == g.key)) {
            *self.hover.borrow_mut() = None;
            self.set_click_focus(false);
        }
        if layout {
            if same {
                self.request_render();
            } else {
                self.relayout();
            }
        }
    }

    pub fn update_active(&self, render: bool) {
        let fg = foreground();
        if fg != 0 && !self.is_own(fg) {
            self.last_fg.set(root_owner(fg));
            self.note_used(self.last_fg.get());
        }
        let last = self.last_fg.get();
        let a = if last != 0 { self.groups.borrow().iter().find(|g| g.has(last)).cloned() } else { None };
        let changed = match (&a, &*self.active.borrow()) {
            (Some(a), Some(b)) => !Rc::ptr_eq(a, b),
            (None, None) => false,
            _ => true,
        };
        *self.active.borrow_mut() = a;
        if changed && render {
            self.request_render();
        }
        let hover = self.hover.borrow().clone();
        if hover.is_some() && !self.pressing.get() && self.hwnd.get() != 0 {
            self.set_click_focus(self.click_takes_focus(hover.as_deref())); // it depends on which window is in front
        }
    }

    fn note_used(&self, h: Wnd) {
        let mut m = self.mru.borrow_mut();
        if h == 0 || m.first() == Some(&h) {
            return;
        }
        m.retain(|&o| o != h);
        m.insert(0, h);
        m.truncate(60);
    }

    /// An app's icon: from its pin, its app ID, its program, its window, or else its first letter.
    pub fn group_icon(&self, g: &Rc<Group>) -> Rc<Img> {
        if let Some(i) = g.icon.borrow().clone() {
            return i;
        }
        let size = self.icon_box();
        let app = |id: String| if id.is_empty() { id } else { format!("{APPS_FOLDER}{id}") };
        let mut sources = vec![g.pin_text("icon"), app(g.pin_text("aumid")), g.pin_text("path"), app(g.aumid.borrow().clone())];
        let exe = g.exe.borrow().clone();
        if !exe.to_lowercase().contains("\\windowsapps\\") && (g.pinned() || !is_host_exe(&exe)) {
            sources.push(exe);
        }
        let img = sources
            .iter()
            .filter(|s| !s.is_empty())
            .find_map(|s| icons::shell_image(s, size))
            .or_else(|| g.wins().into_iter().find_map(|h| icons::from_hicon(icons::window_hicon(h)?, size)))
            .unwrap_or_else(|| icons::letter(&g.name(), size));
        let img = Rc::new(img);
        *g.icon.borrow_mut() = Some(img.clone());
        img
    }

    /// Reload the Start menu's app list in the background (at start-up, and when the corners menu opens if the list is over a
    /// minute old, so newly installed apps show up).
    pub fn refresh_start_apps(&self) {
        if now() - self.start_apps_at.get() < 60.0 {
            return;
        }
        self.start_apps_at.set(now());
        let list = self.start_apps.clone();
        std::thread::spawn(move || {
            let apps = start_menu_apps();
            if !apps.is_empty() {
                *list.lock().unwrap_or_else(|e| e.into_inner()) = apps;
            }
        });
    }
}
