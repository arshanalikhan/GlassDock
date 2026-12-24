# GlassDock: handoff

**Last updated:** 2026-12-25, 00:45 IST. Update this file with every change.

**There are two versions** (since 2026-12-24, at the user's request, both on `main`): `glassdock.py` (Python) and `rust\`
(Rust, builds to `GlassDock.exe`). They must keep looking and working the same, so **a change goes into both**; see
[The Rust version](#the-rust-version). Unless a section says otherwise, it describes both: names of functions are the Python
ones, and the Rust ones are the same or nearly so.

## Status: running again (2026-12-03)

On 2026-12-02 the user paused GlassDock because of open bugs. On 2026-12-03 they asked for them to be found and
fixed. All six are dealt with (below), along with the problems found while testing (change log, 2026-12-03).
The dock is running, and **Start with Windows** is back on at the user's request (the HKCU Run entry is
restored; see "Starts at sign-in").

The open bugs from 2026-12-02, and what came of them:
1. **Search side-by-side (the app clicked didn't open; the dock didn't come back):** pressing on the dock closes
   Search, and the dock slid back before the button came up, so the release landed on empty space. The slide-back
   now waits for the button. The dock staying slid left was fixed on 2026-12-02 (Search counts only while visible)
   and didn't come back in testing.
2. **Apps not opening (flashing orange):** root cause found. The dock never took focus, and Windows only lets the
   app in front bring another window forward. Holding Alt usually got around that, but not over Windows' own
   panels or admin windows, where Windows flashed the app orange instead. Clicks on app icons now make the dock
   the active window for a moment, as the Windows taskbar does (decision 11).
3. **Admin apps (Task Manager):** minimize, restore from the dock and close from the preview's × are verified
   (`dev\admin_app_test.py`). Clicking the dock *while* an admin window is in front can't be script-tested
   (Windows drops script input then); decision 11 covers that case.
4. **System dialogs:** a window of a Windows host process (`sihost.exe`, `dllhost.exe`, `rundll32.exe`) with no
   app ID now shows its own title (or "Windows message") and icon, as on the Windows taskbar, instead of
   "Shell Infrastructure Host".
5. **Last-app switch fade:** captured with `dev\fade_capture.py`. At 90 ms the old app is half faded over the new
   one, and it's gone by 0.24 s. It looks smooth.
6. The four-finger swipe is still mapped to Ctrl+Alt+Shift+L and works again now that the dock runs.

Verified on 2026-12-03: `dev\regression_test.py` 29 of 29, `dev\admin_app_test.py` 5 of 5, and quitting brings
back the Windows taskbar (auto-hide, as before) with the notifications panel at the right edge.

**Open: two-finger scrolling "freezes"** (reported 2026-12-03 in Claude; on 2026-12-02, up/down swipes flipped Edge
back and forward). Not reproduced: scripts can't produce touchpad scrolling. Two dock bugs that were active then
are fixed (change log, 2026-12-03 evening): an endless redraw at about 20% of a CPU core, and stray key presses
into apps on every four-finger swipe. Ruled out by tests: the switch overlay catching scrolls, stuck keys system-wide,
memory pressure, app hangs. If it happens again, quit the dock and try the same scroll: that tells the dock and the
app apart.

## What it is

GlassDock replaces the Windows 11 taskbar with a small, centred glass dock. The Python version is one file, `glassdock.py`,
using only the standard library plus Windows DLLs through `ctypes`: user32, gdi32, GDI+, dwmapi, shell32, ole32 and wlanapi.
The Rust version uses the same Windows functions through Microsoft's `windows` crate. Nothing is installed, and it never goes
online.

- **Machine:** 2880×1800 laptop at 175% scaling, Windows 11 26H2 (build 26300). Dark theme. The Windows taskbar was
  already set to auto-hide before GlassDock.
- **Runs under:** `pythonw.exe` from Python 3.13, which `.pyw` files open with. It also works with Python 3.10 (`python` on PATH).
- **Repository:** https://github.com/arshanalikhan/GlassDock (public). Commit and push after each change. Nothing personal
  goes in, not in examples or these notes either: no network, account, folder or shortcut names, and no window titles.
- **Starts at sign-in:** `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\GlassDock` =
  `"<Python 3.13>\pythonw.exe" "<this folder>\Start GlassDock.pyw"` (the folder is on the Desktop). When `start_with_windows` is true,
  each launch rewrites this entry, so moving the folder and launching once fixes it.

## Files

| File | Purpose |
|---|---|
| `glassdock.py` | The whole Python version (about 6,300 lines) |
| `Start GlassDock.pyw` | Launcher (no console), used by double-click, auto-start and Restart dock. It imports glassdock.py, so Python loads a compiled copy from `__pycache__` instead of compiling 6,000 lines at each start: 14.5 MB in Task Manager instead of 34. Restarting hands over from a running copy. |
| `rust\` | The Rust version: `src\` (its modules are listed in [The Rust version](#the-rust-version)), `build.rs` (icon, version details, manifest), `icon.ico` and `art\make_icon.py`, which draws it |
| `rust\build.cmd` | Builds the Rust version and puts `GlassDock.exe` in the main folder |
| `GlassDock.exe` | The built Rust version. Not committed (git-ignored). |
| `Stop GlassDock.cmd` | `--restore` with `GlassDock.exe` if it's there, otherwise with `glassdock.py`. If that fails, it restarts Explorer. |
| `README.md` | User guide |
| `HANDOFF.md` | This file |
| `dev\` | Test and recovery helpers (see Testing) |
| `%APPDATA%\GlassDock\config.json` | Settings and pins. The dock reloads it when the file changes. |
| `%APPDATA%\GlassDock\glassdock.log` | Log: starts, settings reloads, errors, failed window activations |
| `%APPDATA%\GlassDock\state.txt` | Written by `--state` |

Command-line options: `--quit` (stop and restore the taskbar), `--restore` (works even after a crash), `--state`
(live internals and memory), `--dump` (detection only, without starting the dock). Starting the dock with the
environment variable `GLASSDOCK_DEBUG=1` adds `[debug]` log lines for every focus hand-off.

## The Rust version

**Why:** the user asked what a Rust version would change, saw the measured comparison (less memory and processor time, a faster
start, no Python needed; harder to change, has to be built) and chose to have both. Measured with `dev\measure.py`
on 2026-12-24 (one core = 1000 ms a second):

| | Rust | Python |
|---|---|---|
| Memory in Task Manager, 38 s after starting | 8.5–8.8 MB (private 12.4) | 14.4–14.7 MB (private 20.2) |
| Processor, out of sight | 2.9 and 3.8 ms a second | 5.9 ms a second |
| Processor, on screen | 6.8 and 7.0 ms a second | 8.6 ms a second |
| From double-click to the dock on screen | 0.30 s | 0.49 s |

The user runs the Rust version (since 2026-12-24, 23:47). Auto-start follows whichever was started last.

**Same outside, same inside.** Same window classes, app messages, timer numbers, settings file, usage file, log and `--state`
text. That's what lets either one take over from the other (`WM_APP_HANDOVER`), and lets every test in `dev\` run against
either one. Layout and drawing are the same to the pixel: compared on 2026-12-24, Quick Settings was identical, and the dock
differed only in the live numbers. All 427 menu lines are the same too.

**Modules** (`rust\src`):

| File | What's in it |
|---|---|
| `main.rs` | Command line, taking over from a running dock, what happens on an error or a crash |
| `dock.rs` | `Dock`: state, layout, timers, mouse, auto-hide, full screen, Search, the message handler |
| `draw.rs`, `gfx.rs`, `theme.rs`, `glass.rs` | Drawing the dock; GDI+; colours; the live glass (Windows.UI.Composition) |
| `groups.rs`, `apps.rs`, `icons.rs` | Which apps are on the dock and which windows belong to them; app names, Start menu apps; icons |
| `focus.rs`, `switcher.rs` | Clicks, focus, switching windows, Windows' own panels, the hidden icons; the last-app fade |
| `menu.rs`, `menus.rs` | A menu whose items run closures; what the menus offer, touchpad-corner settings and actions |
| `preview.rs`, `panel.rs`, `dropdown.rs`, `brightness.rs` | Window previews; Quick Settings; its Wi-Fi and Bluetooth lists; screen brightness |
| `touchpad.rs` | Corner taps, holds and edge slides from raw touchpad data |
| `sysinfo.rs`, `network.rs`, `bluetooth.rs`, `usage.rs` | Clock, sound, battery, speed, CPU and memory; which network, and joining one; the radios and paired devices; data used |
| `taskbar.rs`, `config.rs`, `win.rs`, `logfile.rs`, `state.rs` | Hiding the Windows taskbar; settings and auto-start; Win32 helpers; the log; `--state`, `--dump`, `--restore` |

**What's different inside, and why:**

- **Windows calls back while the dock is calling Windows** (SetWindowPos, menus, COM). So `Dock` is never borrowed mutably: every
  method takes `&self`, state is in `Cell`/`RefCell`, and **no `RefCell` borrow may be held across a call that can run other
  window messages**. Breaking that rule panics ("already borrowed"); the message handler catches it, logs it and carries on.
- **Crashes.** Python's ctypes turns an access violation into an exception; Rust can't. `on_crash` logs where it happened, brings the
  taskbar back, and starts a new dock if this one had run for over a minute (so it can't loop). Tested by making a thread
  crash inside the running dock, just after the start (`dev\lifecycle_test.py`) and after some minutes (the new dock was
  there in 0.4 s).
- **No PowerShell anywhere.** Brightness talks to WMI directly on a thread of its own (the Python version starts a PowerShell
  process of about 26 MB for as long as Quick Settings is open). Bluetooth, the Start menu's app list and Windows' data
  usage history are asked directly too, so `dev\bt_radio.ps1` and `dev\import_usage.ps1` are only used by Python.
- **Rounding:** Python rounds halves to the even number, Rust's `round()` away from zero. `rnd()` and `round_ties_even()` keep the
  layout the same.

**Building.** `rust\build.cmd`, or `cargo build` for a quick debug build (`rust\target\debug\GlassDock.exe`).

- Toolchain: `stable-x86_64-pc-windows-gnu`, minimal profile, installed in the user's profile on 2026-12-24 (about 840 MB in
  `%USERPROFILE%\.rustup` and `.cargo`; not on PATH). It needs no Visual Studio. `rustup self uninstall` removes it.
- This PC also has an old, incomplete `C:\MinGW` on PATH. Rust's own linker must come first, which `build.cmd` takes care of. In
  another shell, put `...\lib\rustlib\x86_64-pc-windows-gnu\bin\self-contained` of the toolchain at the start of PATH.
- **The `windows` crate stays at 0.58.** Newer ones link with raw-dylib, which on this toolchain needs an assembler that Rust doesn't
  bring along.
- `build.rs` writes the resource object (icon, version, manifest) byte by byte, because `rc.exe` and `windres` aren't there either.
- `build.cmd` passes `--remap-path-prefix`, or the exe would contain the path of the user's folder.
- A fresh clone from GitHub builds with `rust\build.cmd` alone (checked 2026-12-24, 1 min 8 s).
- Still to do, if the user wants it: a GitHub release with `GlassDock.exe`, so others needn't install Rust.

## Current state

All of this was verified live on this machine.

- Pins: File Explorer, Edge, Chrome, Claude, Gemini. Anything else running (for example LinkedIn) is appended.
  WhatsApp used to be pinned; it was already unpinned when work resumed on 2026-12-03.
- Click: open, switch, minimize if already in front, or cycle through an app's windows. Middle-click opens a new window.
- Right-click an app: its window list, New window, Pin/Unpin, Close. Drag to reorder pins; drag one up off the dock to unpin it.
- Hover: Mac-style magnification, name labels, and live DWM window thumbnails (click to switch, × to close).
- Status area: internet speed (↓ download over ↑ upload, every second), Wi-Fi bars and SSID, volume (scroll to
  change it), battery %, clock and date. These open Quick Settings (Win+A) and the calendar (Win+N). **^** shows the
  real taskbar's hidden tray icons for a moment.
- Start (Win; right-click gives Win+X) and Search (Win+S).
- Windows taskbar: hidden while the dock runs. If the dock dies, Explorer shows it again by itself (tested by killing the dock).
  Quitting also puts Windows' calendar and notifications panel back at the right edge (decision 12).
- Glass: a live system blur with Mac-like rounded corners (18 epx), an adaptive tint, gloss and a bright rim
  (decisions 9 and 10). The preview popup is glass too.
- Full-screen apps hide the dock. Smart auto-hide is on (see decision 2).
- Resource use when idle: about 32 MB private memory and 67 MB working set (measured 2026-12-03; the fixes that
  day added about 0.5 MB), and about 0.2% of one core (measured 2026-12-01).

## Code map (`glassdock.py`, top to bottom)

1. **Win32 plumbing:** structures, `fn()` prototypes and constants.
2. **COM helpers:** `vtcall()` calls vtable methods. Used for IShellItem, IShellItemImageFactory (icons),
   IPropertyStore (AUMIDs), IMMDevice/IAudioEndpointVolume (volume) and INetworkListManager (internet).
3. **GDI+ drawing:** `Canvas` (rounded rects, text, images, shadows); `Surface` (a DIB plus `UpdateLayeredWindow`).
4. **Icons:** shell image factory, then the window's HICON, then a letter tile. Glyphs use Segoe Fluent Icons.
5. **Config and pins:** `DEFAULTS`, `default_pins()` (reads the old taskbar's pins), `set_autostart()`.
6. **Theme:** dark or light colours and the accent palette. `Theme.tint(luma)` gives the adaptive glass tint, and
   `sample_luma()` measures how bright the screen is around the dock. `set_blur()` is the standard-blur fallback
   (SetWindowCompositionAttribute).
6b. **Live glass:** `Composition` (one compositor per process, on a DispatcherQueue for this thread) and `Backdrop`
   (a DesktopWindowTarget whose root SpriteVisual is painted with `CreateHostBackdropBrush` and clipped by a
   `CompositionGeometricClip` of a rounded rectangle). `Dock.make_body()` builds a live-glass layer, or falls back
   to the standard blur.
7. **SysInfo:** wlanapi for SSID and signal, NLM for internet, Core Audio for volume, GetSystemPowerStatus for battery,
   locale-formatted time and date, and `poll_speed` (decision 14) for the internet speed, `poll_load` (CPU from GetSystemTimes,
   memory from GlobalMemoryStatusEx) and `poll_mic` / `set_mic` (Core Audio's default capture endpoint, decision 19).
8. **Windows on the taskbar:** `is_task_window()` applies the taskbar rules (visible, not a tool window, unowned,
   not cloaked). `WinInfo` works out each window's app identity in this order: window AUMID, process AUMID, exe.
   UWP frame windows are handled through their CoreWindow child. `is_host_exe()` names windows of Windows host
   processes by their title. `integrity_rid()` / `runs_above_us()` spot admin windows.
9. **TaskbarControl:** hides the old taskbar (ABM auto-hide plus `SW_HIDE`, kept hidden by a WinEvent hook) and
   restores it on exit. Only the main screen's taskbar is hidden.
10. **Dock** (two windows):
    - `body` is the glass layer: a `WS_EX_NOREDIRECTIONBITMAP` window holding the live-glass `Backdrop`
      (`body_bd`). In the fallback it's a plain window with the DWM blur and `DWMWCP_ROUND`.
    - `hwnd` is a layered window that does all drawing and input. It's taller than the body to leave room for magnified icons and labels.
    - A hidden `helper` window owns the popup menus.
    - Timers: anim (15 ms, only while animating), tick (1 s; also the heartbeat that `start_watchdog`'s thread
      checks), autohide (100 ms), search (60 ms), and the one-shot refocus (`T_REFOCUS`).
    - Focus (decision 11): `click_takes_focus`, `set_click_focus`, `on_mouse_activate`, `give_back_focus`.
    - Events come from the shell hook (window created, destroyed, activated, flashing), the appbar callback
      (full-screen notices) and the TaskbarCreated message (Explorer restarts).
11. **Preview:** a layered popup with DWM thumbnails.
11b. **TouchpadTaps:** raw touchpad input: corner taps, press and hold, edge slides (decisions 15, 18, 19).
   **QuickPanel:** the glass Quick Settings panel; `SWITCHES` are the tiles that act in place (dark, mic, awake).
   `CORNER_ACTIONS` / `Dock.run_action` are the built-in corner actions; `Dock.target_menu` builds each gesture's
   submenu.
12. **Entry points:** `main()`, plus `stop_running()`, which hands over smoothly between instances.
    `restore_taskbar()` (for `--restore`) and quitting both call `restore_shell_panels()` (decision 12).

## Key decisions and why

1. **The dock doesn't reserve screen space by default** (`reserve_space: false`). The AppBar reservation shrinks
   the desktop work area. Explorer keeps a separate saved icon layout per grid size (registry `Shell\Bags\1\Desktop\IconLayouts`),
   so on 2026-12-01 a shorter desktop got a re-flowed layout and the user's icons were scrambled. Giving the desktop its
   full height back made Explorer re-apply the saved full-height layout (grid "21×10"), and all 67 icons matched.
   The menu item now warns about this: "Keep windows above the dock (rearranges desktop icons)".
2. **Smart auto-hide** (`autohide: true`) replaces the reservation. The dock stays visible unless the foreground
   window's frame (DWMWA_EXTENDED_FRAME_BOUNDS) overlaps the dock's spot. Moving the mouse to the bottom edge
   reveals it. Once it's up, it stays up while the mouse is anywhere between its top and the screen bottom.
   Shell pop-ups (Start, search, quick settings, menus) never hide it.
3. **Restoring minimized windows:** if `WINDOWPLACEMENT` has `WPF_RESTORETOMAXIMIZED`, call
   `ShowWindowAsync(SW_SHOWMAXIMIZED)`; otherwise `SW_RESTORE`. Never call `SwitchToThisWindow` on a minimized window.
   Before 2026-12-01 the code used `SW_RESTORE` plus a `SwitchToThisWindow` fallback. That double restore
   un-maximized windows ("opens in a small window"). `SW_SHOWMAXIMIZED` can't be undone by a second restore.
4. Chrome uses per-profile window IDs (`Chrome.UserData.ProfileN`); these group under the pinned `Chrome`.
   `_crx_` IDs (web apps) stay separate.
5. Gemini runs from a versioned folder (`Gemini\app-1.21.1\Gemini.exe`), while its shortcut points to the launcher
   one folder up. `same_app_exe()` matches them.
6. Window identities are re-read for each window's first 20 s, because apps set their AUMID late (this caused a duplicate Chrome icon).
7. The tray (^) sends Win+B and Enter to the still-hidden taskbar, and the popup is moved above the dock.
   The taskbar is never shown (see the change log for 2026-12-02). The taskbar re-hides once the overflow closes and
   the mouse leaves; even if it still has focus, focus goes back to the previous app.
8. Full-screen detection uses `SHQueryUserNotificationState`, `ABN_FULLSCREENAPP`, and a check for a borderless,
   non-maximized foreground window that covers the screen.
9. **Rounded glass corners need Windows.UI.Composition.** The DWM blur (`SetWindowCompositionAttribute`, and
   the Windows 11 system backdrop) can only be clipped by Windows' own rounding: `DWMWCP_ROUND`, which is
   8 effective px (14 px at 175%).

   Tested on build 26300, these left square blurred corners, which the user saw as "edges": `SetWindowRgn`,
   per-pixel alpha, a colour key, a `DwmEnableBlurBehindWindow` region, and the system backdrop with a region.

   The user wants Mac-like corners, so the glass layer is now a `WS_EX_NOREDIRECTIONBITMAP` window with
   `DWMWA_USE_HOSTBACKDROPBRUSH` (17). Its Composition visual uses `HostBackdropBrush` (the live, GPU-blurred
   desktop behind the window, the same blur acrylic uses) and a rounded `CompositionGeometricClip`, so any radius
   is antialiased and has no CPU cost.
   - The vtable slots and IIDs come from `Windows.UI.winmd` via `dev\winmd_dump.ps1`. Overloads are listed with
     their parameters, because picking the wrong slot crashes.
   - `corner_radius` defaults to 18 epx. The menu offers 8, 13, 18 and pill.
   - If Composition fails (it logs `glass: standard blur`), the dock falls back to the DWM blur with
     `DWMWCP_ROUND` and an 8 epx drawn radius.
10. **Adaptive tint:** every 2 s while visible (and right after sliding up), the dock samples thin screen strips
    just outside its window and sets the tint from their average brightness. It stays clear over dark backgrounds
    and turns smokier over bright ones (the reverse in light theme), so the white icons and text stay readable.
    With Windows transparency effects off, the tint is nearly opaque.
11. **The dock takes focus for clicks that switch apps** (2026-12-03), as the Windows taskbar does. Windows only
    lets the app in front (or one it allows) bring a window forward. The dock used to never take focus and held Alt
    during the switch instead. That fails over Windows' own panels (Start, Search) and admin windows, and Windows
    then flashes the app orange.
    - The main window keeps `WS_EX_NOACTIVATE` except while the mouse is over an item whose click should take
      focus (`set_click_focus`, decided by `click_takes_focus`). That's every app icon, except the app you're in
      when it has one window that isn't minimized: the click minimizes it, and Windows then activates the next
      window itself. Start, Search, Task view, the clock and ^ take focus only while an admin window is in front,
      because Windows drops the keystrokes they send to it.
    - Why toggle the style instead of answering `WM_MOUSEACTIVATE`: for a window without `WS_EX_NOACTIVATE`,
      Windows takes focus from your window *before* it sends `WM_MOUSEACTIVATE`. Answering `MA_NOACTIVATE` then
      leaves no window active at all.
    - Launches: `shell_open` calls `AllowSetForegroundWindow(ASFW_ANY)`, and the dock keeps focus until the new
      window takes it, with a 10 s fallback (`T_REFOCUS`).
    - `give_back_focus` passes focus on whenever the dock is left holding it (after a drag, a press released
      elsewhere, a launch that opened nothing, or a Windows panel that closed): to the window you were in
      (`click_fg`), else the most recent window, else the desktop. `WM_ACTIVATE` without a click starts it after 60 ms.
    - Menus: the chosen action runs while the menu still has focus, so whatever it opens comes to the front.
    - The preview's window cards take focus the same way; its × doesn't.
    - Alt+F4 while the dock briefly has focus is ignored (`SC_CLOSE`), so it can't quit the dock.
    - Switches that don't start with a click (the last-app shortcut, menus) first send an empty mouse event
      (`send_empty_input`): Windows lets the app that sent the last input change the foreground, and no key
      reaches any app. Holding (right) Alt is only the last fallback. On the English (India) layout, right Alt
      is AltGr, so it used to press Ctrl+Alt into the app you left on every four-finger swipe.
    - The last-app shortcut switches only once Ctrl, Alt, Shift and Win are up (`on_hotkey_timer`, at most
      1.5 s), so their key-ups reach the app you're leaving instead of the next one.
12. **Windows' calendar and notifications panel** (`Windows.UI.Core.CoreWindow` titled "Notification Center")
    reopens at its last position and size. Once the dock had moved it, Windows' own taskbar opened it in the wrong
    place, cut off at the top. It can only be moved or resized while closed (cloaked); resizing an open one closes
    it. So the dock sizes and places it for the space above the dock just before sending Win+N
    (`preplace_notifications`), and quitting, `--restore` and the crash restore put it back at the right edge above
    the taskbar (`restore_shell_panels`). Windows places Start, Search and Quick Settings afresh each time.
13. **The orange "needs attention" mark pulses for 5 s (`FLASH_PULSE`), then stays steady** until you switch to
    that window, as on the Windows taskbar. `self.flashing` maps each window to when it last flashed. Before
    2026-12-03 it pulsed until you switched to the window, redrawing the dock 66 times a second meanwhile (about
    20% of a CPU core, even with the dock hidden).
14. **Internet speed** (2026-12-04, the user asked for it because Windows has no built-in option):
    - `SysInfo.poll_speed`, once a second in the tick, reads `GetIfTable2` (`MIB_IF_ROW2`, 1352 bytes; 0.4 ms a
      call) and adds up `InOctets` / `OutOctets` of hardware interfaces that are up and aren't filter layers
      (`Flags` bit 0 set, bit 1 clear, not loopback). On this laptop that's only the Killer Wi-Fi adapter. Its five
      filter layers (WFP, QoS, Wi-Fi filters) repeat the same bytes and would multiply the speed.
    - Each interface is compared with its own last reading, so an adapter that connects or resets doesn't show its
      whole history as one burst. Any error is logged once and the readout goes blank. The tick also keeps the
      Windows taskbar hidden, so this code must never raise.
    - `format_speed`: never more than three digits. Default (`speed_bits: false`, the user's choice) is KB/s,
      switching to MB/s at 1024 KB/s and GB/s at 1024 MB/s (so up to '1023 KB/s'); `true` gives Mbps.
    - Data used per network (2026-12-04, user request): each tick's byte deltas (`SysInfo.delta`) go to
      `DataUsage` under the network's name, per day, in `%APPDATA%\GlassDock\usage.json` (saved every 60 s and on
      quit). The name comes from the Network List Manager (`_network_name`, INetwork::GetName), because Windows
      withholds the SSID from wlanapi without Location permission (signal shows None for the same reason).
      Shown in the status icons' right-click menu, **Data used per network**. Counting runs even when the speed
      readout is hidden.
    - History import: at start-up a background thread runs `dev\import_usage.ps1` (Windows PowerShell 5.1,
      WinRT `ConnectionProfile.GetNetworkUsageAsync` per day for every profile from `GetConnectionProfiles`) and
      merges it, each day keeping the larger count; `DataUsage.lock` guards the data. Windows refuses ranges of
      60 days or more, so it asks for 59. The network is named by INetwork::GetDescription ("HOME_WIFI"), which
      matches Windows' profile names; GetName can add a number ("HOME_WIFI 2"). First run: 107 days, 6 networks.
    - Windows 11 (2026 updates) only has an on-demand speed test (right-click the network icon, a Bing/Ookla
      page), not a live readout.
    - Drawing: the status item's first part, at a fixed width (`speed_w`: an arrow plus the widest value), so
      the dock never changes width with the numbers. ↓ download on top, ↑ upload below, values right-aligned.
    - The dock redraws only when the shown text changes, and not at all while it's hidden (`hidden()` in
      `status_changed`). Measured: 0.47% of one core while hidden (as before), 1.46% while shown.
    - Settings: `show_speed` (on by default) and `speed_bits`, in the **Buttons** menu and the status icons'
      right-click menu. Clicking the speed opens Quick Settings, like the other status icons.

15. **Touchpad corner taps** (2026-12-06, user request; the user first asked about tapping the screen, but this
    Acer Swift SFG14-71 has no touchscreen and no accelerometer). `TouchpadTaps` registers for raw touchpad input
    (HID usage page 0x0D, usage 0x05, RIDEV_INPUTSINK so it works in the background) and parses WM_INPUT with
    hid.dll (`HidP_GetUsages` tip switch 0x42, X/Y 0x30/0x31, contact count 0x54). A tap = one finger, down and
    up within 0.3 s, moving under 3% of the pad, starting in a corner zone (16% × 20%); then `shell_open` of
    `touchpad_corners[corner]` after `send_empty_input` (so the app comes forward). The pad reports 3204 × 1945
    units. Set for the user: top-left → WhatsApp Beta (`shell:AppsFolder\5319275A.51895FA4EA97F_cv1g1gvanyjgm!App`).
    Windows still treats the tap as a click at the pointer. Logic tested with simulated finger data (6 cases);
    a real tap is logged as "touchpad top-left tap: opening …".
    - Tapping again while the corner's app is in front minimizes it (matched by app ID, or by the pin key for
      pinned apps like File Explorer).
    - A corner may hold a list `[one tap, two taps, three taps]`. The dock counts taps on the same corner that
      follow within 0.45 s (`T_TAPS` timer, `fire`) and runs the matching one; with the last one in the list, it
      runs at once.
    - **Touchpad corners** menu (right-click the dock): corner → One/Two/Three taps → the app in front, Show
      desktop, File Explorer or Nothing (`corners_menu`, `set_corner`, `describe_target`).
    - **Choose a program or shortcut…** (2026-12-08, user request: users shouldn't need Notepad) in each tap
      submenu: Windows' Open dialog (`pick_file`, comdlg32 `GetOpenFileNameW` with OFN_NODEREFERENCELINKS, so a
      .lnk is stored as the .lnk, keeping its arguments such as a Claude profile). A file set earlier shows ticked
      by name. Only websites still need the settings file.
    - **An app** (2026-12-08, user request: the file dialog can't reach Store apps): every Start menu app by first
      letter (`apps_menu`). The list comes from `Get-StartApps` (`list_start_apps`, ~0.5–0.8 s, ~140 apps) on a
      thread at start-up and again when the corners menu opens if over a minute old; targets are
      `shell:AppsFolder\<AppID>`; `describe_target` names them from that list.
    - The Open dialog opens behind your windows by default (the dock never takes focus), so `pick_file` centres it
      and brings it forward; the dock's own windows are never listed as apps (`MY_PID` in `is_task_window`).
    - Restart bug found here: a dock inside the Open dialog's message loop lost its window on WM_CLOSE but kept
      running, so a restart left two docks stacked and the stuck one took every click ("no app opens").
      `stop_running` now waits for the old process (5 s) and ends it if needed. Tested with the dialog open.
  - **Gear button** (2026-12-08, user request: with many apps the dock had no empty space left to right-click for
    its menu): item kind `settings` after the clock (`show_settings_button`, default on, switch under Buttons);
    a click opens `dock_menu`. Right-click on Search or a divider still opens it too.
    - The user's setup: top-left = the main Claude, and two more copies of it through shortcuts on the Desktop (two and
      three taps); bottom-left = WhatsApp,
      top-right = Show desktop (`shell:::{3080F90D-D7AD-11D9-BD98-0000947B0257}`), bottom-right = File Explorer.
      All three Claude copies share one app ID, so a single tap while one of the others is in front minimizes that.
16. **Data used per network** also shows in the Quick Settings panel and in the status icons' hover label. The
    panel shows a small table (2026-12-07, user request): columns Today / This month / Last 30 days (today plus the
    29 days before), rows All networks and the current network. One line of text didn't fit the panel's width, so
    it's a table with right-aligned columns; the panel is 410 px tall (x scale) to fit it. `DataUsage.summary()`
    rows are (network, today, month, since-first-day, last 30 days). Hover and the per-network menu still say
    "since 6 Oct", never "all time": Windows keeps only 59 days, so nothing older exists on the PC.
17. **Demo mode for screenshots:** `GLASSDOCK_DEMO=1` shows generic network names ("Home Wi-Fi", …) via
    `shown_net`. `dev\backdrop.py` puts a plain gradient window over the screen, just under the dock, so no desktop
    icons, files or windows show behind the glass. For README screenshots without personal details.
18. **Touchpad edge swipes** (2026-12-10, user request): one finger that comes down in a corner zone (the same
    16% × 20% as taps) and slides along the top or bottom edge toward the other corner becomes a slider, until it
    lifts (`TouchpadTaps._edge`). It starts once the finger moved 8% of the width toward the other side while
    staying within 15% of the height it started at; starting in a corner keeps ordinary pointer moves near an
    edge from counting. Top edge: volume, by pressing Windows' volume keys (one 2% step per 1.6% of the width), so
    Windows' own volume flyout shows; `T_SOON` refreshes the dock's speaker icon. Bottom edge: brightness, 125
    points per pad width, through a `BrightnessHelper` (the same hidden PowerShell/WMI process as Quick Settings)
    started on the first swipe, sent at most every 60 ms, and closed 30 s after the last swipe (`T_EDGE`); its
    first read takes about a second, and a move made before that is applied when it arrives (`on_brightness`,
    via `WM_APP_PANEL` to the dock window). Windows shows no brightness flyout for WMI changes; the screen itself
    is the feedback. On by default (`touchpad_edge_swipes`); a switch at the bottom of the Touchpad corners menu.
    The pointer still moves while you swipe (raw input can't hold it back). The user confirmed both edges work.
19. **More options** (2026-12-10; the user picked them from a list of suggestions, and confirmed all of them work):
    - **Built-in corner actions:** a corner target may be `glassdock:<id>` (`CORNER_ACTIONS`): play-pause,
      next-track, previous-track (media keys), mute, screenshot (Win+Shift+S), lock (`LockWorkStation`, because
      Windows ignores a sent Win+L), clipboard (Win+V), task-view, last-app (`switch_to_last`) and close-window
      (`close_window` on the foreground root, never the desktop, the taskbar or the dock). `TouchpadTaps.open` runs
      them through `Dock.run_action`. Each gesture's menu has an **An action** submenu (`target_menu`).
    - **Press and hold** (`touchpad_holds`, {corner: target}): a finger comes down in a corner that has a hold action,
      `T_HOLD` fires after 0.6 s, and if the finger is still down, alone, still (under 4% of the pad) and the pad
      isn't pressed, the action runs (`on_hold`); the lift then does nothing and no slide can start. A held finger
      doesn't click, unlike a tap. `set_corner(corner, 0, target)` stores holds.
    - **Physical clicks** are now ignored by taps and holds: each report's Button page (0x09) usage 1 on link
      collection 0 is the pad being pressed down (`self.button`, `self.clicked`), so clicking or dragging from a bottom
      corner of a clickpad doesn't fire anything.
    - **Slide speed and direction:** `touchpad_slide_speed` (slow 0.6, normal 1.0, fast 1.6) and
      `touchpad_slide_reverse` scale and flip both slides (`_gain`).
    - **Quick Settings tiles:** Dark mode (`dark_mode_on` / `set_dark_mode`: AppsUseLightTheme and
      SystemUsesLightTheme, then the ImmersiveColorSet broadcast on a thread; the dock repaints the panel when the
      broadcast arrives), Microphone (`set_mic` mutes the default capture device for roles 0 and 2; the tile shows
      F781, a crossed-out mic, while muted) and Keep awake (`Dock.set_keep_awake`: SetThreadExecutionState with
      ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED on the dock's thread; not saved, so a restart ends
      it; the status hover label says "Keep awake on"). The panel grew a third row of tiles (it is 76 epx taller).
      Glyphs checked by rendering Segoe Fluent Icons: E7A1 dark mode, E720 / F781 mic, EC32 keep awake.
    - **CPU and memory readout** (`show_cpu_ram`, on by default): a 'load' status part left of the speed, two lines
      (CPU, RAM) like the speed, red at 90% or more. `on_load_part` decides whether the pointer is over it: the hover
      label then shows memory in GB, and a click opens Task Manager instead of Quick Settings.
      `status_part_at` gives each status part's position (the state dump's `load@` and `speed@` use it).
    - Memory after these: Task Manager showed about 22 MB (private working set) a few minutes after start.

20. **Wi-Fi and Bluetooth lists in Quick Settings** (2026-12-25, user request: "when I open Bluetooth and Wi-Fi there should
    be a dropdown option, unlike Windows"). Python: `QuickList`, `Wlan`, `bluetooth_devices`; Rust: `dropdown.rs`, `network.rs`,
    `bluetooth.rs`. The two draw the same, to the pixel sizes.
    - A click on the tile opens the list, and switches the radio on if it was off (the user says "open" for switching on).
      The rest of the panel dims, and the card slides down over it: overlaying keeps the panel's size, and so its place above
      the dock. Switching off is the switch at the top of the list.
    - While a list is open, one thread reads (every 0.6 to 1.5 s) and does what's clicked, in order. Its queue closing ends it.
      The window only draws the latest result. Rows keep their order while signals change, or they'd jump under the mouse.
    - **Wi-Fi:** `WlanGetAvailableNetworkList`, each network once (Windows lists a saved one twice). Joining a new one saves a
      profile first, as Windows does, and deletes it again if it doesn't connect, or Windows would go on trying with a wrong
      password. Since Windows 11 24H2 the list needs Location to be on; then error 5, and the list says so. Networks with a user
      name (802.1X) go to Windows' own list (`ms-availablenetworks:`).
    - **Bluetooth:** paired devices from the device tree (SetupAPI, `BTHENUM` and `BTHLE`), put together by container id: name,
      class, connected, battery. Connecting works for sound devices only: `KSPROPERTY_ONESHOT_RECONNECT` and `_DISCONNECT` on the
      Bluetooth driver behind the sound device, as Windows' own sound settings do. A headset has two or three such parts and
      often only one accepts. With Bluetooth off they all answer "path not found".
    - Passwords: typed in the panel, which takes keyboard focus only while the box is open (`take_keys`). They go to
      `WlanSetProfile` and nowhere else. Never log them.
    - A connected row reacts only to its Disconnect button. A click on the row itself did it in the first version: too easy to
      do by accident.
    - Reading whether Bluetooth is off used to block the Python panel for about a second (a PowerShell call); now it's on a
      thread, and asked only once.

## Known limitations

- No unread badges (for example WhatsApp's count), progress bars or jump lists. Those reach only Explorer's taskbar.
- Tray icons are only reachable through ^ (it briefly shows the real taskbar).
- The dock appears on the main screen only.
- A window that set itself "always on top" (WS_EX_TOPMOST) covers whatever the dock brings forward: the app does
  become active, but stays hidden behind it. Seen 2026-12-08 with the Claude desktop app's main window ("LinkedIn
  won't open"); clearing that flag (SetWindowPos HWND_NOTOPMOST) fixed it. GlassDock only makes its own windows
  topmost. To diagnose clicks, start the dock with GLASSDOCK_DEBUG=1: the log shows each press, release and decision.
  It kept happening, sometimes, with different apps (Edge, File Explorer, Claude), and couldn't be reproduced on
  demand (dock clicks, minimize, last-app fade all checked), so the dock now handles it: `fix_stuck_on_top` (on by
  default) runs `clear_topmost_over` 0.35 s after each activate, turning off always-on-top on another app's window
  that covers a third or more of the one brought forward (never GlassDock's own). Tested with a forced topmost
  Explorer window over LinkedIn. It also logs "a window became always-on-top: ... ; in front: ..." whenever an app
  window gains the flag, to find what sets it.
- No CPU temperature (checked 2026-12-13, user request): the only sensor Windows gives apps here is the ACPI zone
  `\_TZ.TZ00` (Win32_PerfFormattedData_Counters_ThermalZoneInformation), which stays at 27.9 °C even under
  full load, so it's a placeholder. A real reading needs a third-party kernel driver (LibreHardwareMonitor with
  PawnIO); the user decided anything Windows doesn't ship isn't worth installing, so the dock has no temperature.
- Windows that the old restore bug already un-maximized (Edge, at the time of writing) remember their normal size
  until they're maximized once.

## Testing

All of these are in `dev\`. Run them from the project folder with the dock running, and leave the mouse and
keyboard alone while they run. The older scripts assume this screen's geometry: the dock body starts 35 px into
the window, apps start 187 px into the body, 77 px per app, and the shown dock's top is y=1594. The 2026-12-03
scripts read positions from `--state` instead.

- `python glassdock.py --state`, or `GlassDock.exe --state`: live app groups, window IDs, status values and memory, of
  whichever version is running. Use this first. Its `buttons:` line and each app's `x=` give on-screen centres for test
  scripts.
- **For both versions, after every change:**
  - `python -u dev\versions_test.py [group ...]`: about 77 checks of everything the dock does, with real clicks on windows of
    its own (`dev\test_windows.py`), so the user's apps are left alone: switching, minimizing, cycling, the last-app
    shortcut, Start and Search, dragging, pinning, previews, Quick Settings, the hidden icons, the calendar, auto-hide, full
    screen, menus, opening an app. It tests whichever version is running, and waits when the user touches the mouse. The
    groups are `click switch start drag preview panel lists windows hide menu launch`; `menus` prints every menu instead, so the
    versions' menus can be compared with `diff`. The very first opening of the calendar after Windows starts fails the
    "nothing cut off" check in both versions: its window doesn't exist before, so the dock can't size it (from the
    second time on it's right).
  - `python -u dev\lifecycle_test.py`: 14 checks, no mouse: starting, restarting, taking over in both directions, `--quit`,
    `--restore` after being killed, a crash inside the Rust dock. The Windows taskbar must come back each time and never
    show in between.
  - `python -u dev\measure.py python rust`: start-up time, memory and processor time of each, measured the same way.
- `python -u dev\touchpad_test.py`: 15 checks of taps, holds and slides in the Rust version, with made-up fingers
  (`WM_APP_FINGER`, only accepted with `GLASSDOCK_DEBUG=1`). It uses corner actions of its own and puts the settings, volume
  and brightness back.
- `python dev\draw_panel.py [folder]`: draws Quick Settings with either list into picture files, without showing anything on
  screen (made-up names and devices; needs Pillow). It makes docs\wifi_list.png and docs\bluetooth_list.png, and with a folder
  also the light theme. Use it to look at a change without disturbing the user.
- `cargo test` in `rust\`: the few parts that can be tested without a screen (dates, sizes, shortcuts, rounding, corners).
- `python -u dev\regression_test.py`: 29 checks with real clicks on the dock, about 2 minutes:
  - switching, minimizing (focus then goes to a window, not the dock) and restoring;
  - clicking an app with Start or Search open;
  - a small drag; launching an app that isn't running; a press released elsewhere;
  - a preview card; quick clicks outside the Quick Settings panel;
  - ^; the last-app shortcut; the clock's panel; the right-click menu.

  It prints PASS or FAIL for each check, then puts back the pins and the window you were in.
- `python -u dev\admin_app_test.py`: Task Manager minimized (`SC_MINIMIZE`), restored from the dock, and closed
  from the preview's ×.
- `python -u dev\fade_capture.py`: grabs the screen at a few moments of the last-app switch, into `%TEMP%\glassdock-fade`.
- `python -u dev\stuck_keys_test.py`: 14 checks. A test window records the key messages it gets; the shortcut
  (keys held 0.3 s, then a quick press) must leave it no key pressed without its release, the dock must press
  no keys itself, and scrolls over it must see no modifier held. The old dock failed 4 of these checks.
- `python -u dev\speed_test.py`: the internet speed readout. The dock reports a speed, keeps its width while the
  numbers change, a click on the speed opens Quick Settings, and turning `show_speed` off and on in config.json
  narrows and restores the dock. `--state` prints a `speed:` line, and `speed@x` in `buttons:`.
- `python -u dev\flash_test.py`: flashes a test window, then checks the pulse stops within seconds, the dock
  idles (under 3% of a core) and switching to the window clears the orange. `--state` prints `animating:` and `flashing:`.
- `python dev\restore_test.py`: makes its own maximized test window, then minimizes and restores it through the dock. Prints PASS or FAIL.
- `python dev\real_app_test.py "Gemini" "Claude"`: the same check on a real app that's minimized but remembers being maximized.
- `python dev\desk_icons.py save|load <file.json>`: snapshot or restore desktop icon positions (reads Explorer's desktop list view across processes).
- `python dev\layouts.py <icons.json>`: decodes `IconLayouts` and compares each stored grid with a snapshot.
  Records are `[f32 col][f32 row][u16 item index]`, and items are a list of UTF-16 names.
- `dev\shot.ps1 -X -Y -W -H -Out -Scale`: DPI-aware screenshot of a screen region.
- `python dev\corner_test.py [light]`: puts stripes behind the dock and saves 10× captures of its corners to
  `%TEMP%\glassdock-corners`. A square blurred patch outside a corner means the blur isn't clipped. The light
  variant also shows the adaptive tint, which should be smoky enough there for the white icons to read.
- `dev\winmd_dump.ps1 -Names ICompositor,IVisual,...`: prints WinRT interface IIDs and method order with
  parameters from `Windows.UI.winmd`. Use it before adding any Composition call.

Gotchas:
- In tests, never press Alt alone to take focus. In Tk it opens the window menu and blocks `update()`.
- Only click the dock once it's fully up.
- After a window minimizes, Windows activates the next window. Clicking that app's icon then minimizes it, which is correct.
- Pipe-buffered Python output hides progress, so use `python -u` and `timeout`.
- While an admin window (Task Manager) is in front, Windows drops input that scripts inject, so tests can't click
  the dock then.
- Let the dock settle before a drag test. A drag while it was still sliding once swapped two of the user's pins.
- The dock re-centres by a pixel or two when the clock's text changes width, so compare positions with a tolerance.
- Facts checked on 2026-12-03, so nobody chases them again:
  - Windows corrects an app's `GetKeyState` once keys are released, even if the app never got the key-ups.
  - A key-up sent while an admin window is in front still registers; keys don't get stuck system-wide that way.
  - The switch overlay doesn't catch input: `WindowFromPoint` skips it, and scrolls during the fade reach the app.
- Any script that injects input may then change the foreground itself, so a probe of the focus lock
  must not click anything first.

## Change log

- **2026-12-01:** Initial build and live tests.
  - Grouping fixes (Gemini launcher, Chrome profiles); stopped the dock reloading its own saves; tray reveal fix; full-screen fallback.
  - AppBar position is only re-sent when its size changes.
  - Moved to `Desktop\GlassDock`; Start with Windows turned on.
  - Desktop icon incident: reservation off, smart auto-hide on, README updated.
  - Restore-maximized fix (verified with a test window, Gemini and Claude). Smoother reveal while the mouse moves onto the dock.
  - Activations that fail are now logged.
  - Corner fix: square blurred corners showed outside the rounded dock. The blur windows now use Windows' rounded
    corners and the drawn radius matches (8 epx). Verified at 10× on dark and light stripes, and on the preview popup.
  - Mac-like corners and clearer glass: live glass through Windows.UI.Composition (`HostBackdropBrush` plus a
    rounded clip), with an 18 epx radius and a Corners menu.
    - New glass look: light adaptive tint, top-lit glaze, gloss on the upper half, gradient bright rim, dark outline
      and a stronger soft shadow. The preview popup uses the same glass, with a 14 epx radius.
    - Verified: clean corners at 10× on dark and light stripes, the real wallpaper, and the preview; restore_test still passes.
  - Published to GitHub (`arshanalikhan/GlassDock`), then made public.
- **2026-12-02:**
  - Fix: clicking an app on the dock while another app was in front failed. Windows' focus-stealing lock rejected
    `SetForegroundWindow` and flashed the target orange instead. Clicks on the dock don't count as permission,
    because the dock never takes focus. `activate()` now holds Alt during the switch, as PowerToys and others do,
    which Windows accepts. The "not in front" log lines show if it ever fails again.
  - README: install steps for other laptops.
  - ^ button: the taskbar is never shown now. Win+B focuses the tray even while `Shell_TrayWnd` is hidden.
    `on_tray_timer` runs a small sequence: wait for the tray to have focus, then send Enter (only then, so it
    can't reach your app), then wait for the popup (`TopLevelWindowForOverflowXamlIsland`) and move it above the
    dock's ^ (`adopt_tray_popup`). When the popup closes, focus goes back to your app. Verified: taskbar visible
    in 0 of 96 samples during the click.
  - Quick Settings (`ControlCenterWindow`, Win+A) and calendar/notifications (`Windows.UI.Core.CoreWindow`
    titled "Notification Center", Win+N) normally open at the bottom-right. `open_flyout` / `on_flyout_timer`
    watch for the panel to come to the front, then `SetWindowPos` it so it's centered above the clicked dock
    item, just over the dock. These are full-height windows with their content at the bottom, so we align the
    window's bottom edge. Their look is Windows' own, so apps can't restyle them.
  - Our own glass Quick Settings panel (`QuickPanel`) now opens from the status icons:
    - Six tiles: Wi-Fi (lit and showing the SSID when connected), Bluetooth, Airplane mode, Energy saver (lit when
      on) and Night light each open their `ms-settings:` page. **More** opens Windows' panel through `open_flyout`.
    - Volume slider through Core Audio `SetMasterVolumeLevelScalar` (slot 7) and `SetMute` (slot 14), in
      `SysInfo.set_volume` / `set_mute`. Click the speaker to mute; the mouse wheel changes volume.
    - Brightness slider through WMI `WmiMonitorBrightnessMethods`, run by `BrightnessHelper`: a hidden Windows
      PowerShell child (about 0.5 s to start), alive only while the panel is open, reading `get` / `set N` lines.
      If there's no WMI brightness (desktop monitors), it shows "Not available".
    - Battery footer and a settings gear.
    - Closes on any click outside (polled with `GetAsyncKeyState` in `watch`), or by clicking the status icons again.
    - Verified: volume and brightness 10 → 20 → 10, read back from Windows.
  - Clock: calendar and notifications (Win+N) open against the right edge, as the user prefers. Windows reuses
    that panel and keeps its last position, so after the earlier move it stayed near the middle. The clock now uses
    `open_flyout(..., align_right=True)` to pin it to the right edge, just above the dock, every time.
  - Windows Search side by side: its panel (`Windows.UI.Core.CoreWindow` titled "Search", about 1,500 px wide,
    reaching the bottom of the screen, with its search box at the bottom-left) used to cover the dock.
    `watch_search` (60 ms timer `T_SEARCH`) centres the dock plus the panel as one row: the dock slides left
    (`shift_x` → `shift_target`, animated in `on_anim`, applied in `place`) and the panel is `SetWindowPos`'d
    so its box sits right of the dock. When Search closes, the dock slides back. Works for the dock's button and
    Win+S. The slide is large (about 770 px) because the panel is wide. Resizing the panel narrower doesn't
    work: Windows closes it.
  - Clicking an app while Start or Search is open: Windows lets nothing come forward over its shell panels, so
    `activate` failed and the dock stayed shifted. Now, if the foreground is a `Windows.UI.Core.CoreWindow`, the
    dock sends Escape and waits (`T_ACTIVATE`, polling every 40 ms, up to 1.2 s) until the panel has closed,
    then switches. Verified: Search open → click Gemini → Gemini in front, with the dock back at centre.
  - The user once saw the dock stay slid left after Search vanished; I couldn't reproduce it. Likely cause: Windows
    can keep a closed Search panel as the foreground window while it's hidden. Search (and the
    "Start/Search is open" check in `activate`) now count only when the panel is visible and not cloaked.
    The slides are logged ("search open: dock slides left …" / "search closed: …"), so if it happens again
    the log shows why.
  - Start vs Search (serious bug): on this build, Start is the same SearchHost `CoreWindow`, also titled
    "Search". So opening Start slid the dock left and dragged Start sideways. Clicking an app while Start was
    open then failed, and the failed switches made Windows flash those apps orange ("orange apps won't open").
    Now only a panel that reaches the screen bottom counts as Search; for Start the dock stays put and Start is
    re-centred. `activate` again closes any `CoreWindow` (visible or not) with Escape before switching.
    Verified: Start open → click Edge opens Edge with the dock unmoved; Search open → click Gemini opens Gemini;
    a flashing Edge opens on click.
  - Admin apps (Task Manager auto-elevates for admin users): UIPI blocks the dock (medium integrity) from
    `ShowWindowAsync` (fails with access denied) and from plain `WM_CLOSE`, but `WM_SYSCOMMAND` gets through.
    So a minimized window falls back to `SC_RESTORE` when `ShowWindowAsync` fails, and closing uses
    `close_window()` = `SC_CLOSE`, falling back to `WM_CLOSE`. Verified: minimized Task Manager restores from the
    dock. Test caveat: while an elevated window is in front, UIPI also drops `mouse_event` input injected by
    test scripts, so click tests can't run against it (real clicks are fine).
  - Jump to last app: `RegisterHotKey` for `last_app_hotkey` (default Ctrl+Alt+Shift+L, `parse_hotkey`).
    The user maps four-finger swipe left/right to it in Windows' Advanced gestures, because apps can't read
    touchpad gestures directly.
    - `switch_to_last` picks the first window in the MRU list (`note_used`, fed by `update_active`, seeded from
      z-order) that belongs to a different app group than the current one.
    - `SwitchOverlay` makes it smooth: it activates the target at once, while a DWM thumbnail of the app you're
      leaving shrinks 6% and fades out over 0.24 s. The thumbnail sits on a transparent, click-through,
      `WS_EX_NOREDIRECTIONBITMAP` window.
    - Why the old app fades out rather than the new one zooming in: Chromium and Electron apps stop painting when
      fully covered, so a thumbnail of the incoming window could be blank.
    - Verified: Claude → Gemini → Claude with the shortcut. The fade itself wasn't captured on screen (the
      screenshot tool starts too slowly).
  - Paused by the user because of open bugs (stopped with `--restore`, Start with Windows off).
- **2026-12-03:** Resumed to find and fix the open bugs (see Status).
  - Focus (decision 11): the dock takes focus for app clicks, so switching works over Start, Search and admin
    windows, and `give_back_focus` makes sure it never keeps focus. This is the root fix for the orange apps.
  - Search: the slide-back waits for the mouse button, so a click that closes Search still opens the app.
  - Admin apps: Task Manager minimize, restore and close verified. Start, Search, Task view, the clock and ^ take
    focus while an admin window is in front, since Windows drops keystrokes sent to it.
  - System dialogs from Windows host processes show their own title and icon ("Windows message" if untitled).
  - Notifications panel (decision 12): put back at the right edge on quit and restore, since it had kept the
    dock's position and opened cut off; sized for the space above the dock before Win+N.
  - Quick Settings panel: polls every 30 ms and also reads "pressed since the last check", so even a quick click
    outside closes it. The click that opened it is cleared first.
  - A changed `last_app_hotkey` in the settings file now takes effect on reload, without a restart.
  - Menu actions (Open, settings pages, Edit settings file…) run while the menu still has focus, so what they
    open comes to the front. Edit settings file now goes through `shell_open`.
  - Alt+F4 can't quit the dock while it briefly has focus. Quitting also closes the last-app switch overlay.
  - Watchdog thread: if the 1 s tick stops for 20 s, every thread's stack goes to the log. The dock once hung
    while starting, and it couldn't be reproduced.
  - `GLASSDOCK_DEBUG=1` logs focus hand-offs; README troubleshooting says how. `--state` prints button positions.
  - New tests: `dev\regression_test.py` (29 of 29 pass), `dev\admin_app_test.py` (5 of 5), `dev\fade_capture.py`.
  - Memory at idle: 32.4 MB private, against 31.9 MB for the version before these changes.
  - Start with Windows turned back on at the user's request. The Run entry is verified: Python 3.13's
    `pythonw.exe` running this folder's `glassdock.py`.
  - Evening: the user reported two-finger scrolling freezing in Claude (see Status, "Open"). Found and fixed:
    - The dock used 18–24% of a CPU core while hidden: Edge had flashed once, and the orange pulse redrew
      the dock 66 times a second until Edge was switched to. Now it pulses for 5 s and stays steady (decision 13).
      Measured after the fix: 0.4–1.2%.
    - Every four-finger swipe pressed keys into apps. The shortcut switched while its keys were still down, so
      the app you left kept Ctrl, Alt and Shift pressed without releases. The fallback that got permission
      to switch pressed right Alt (AltGr = Ctrl+Alt on this layout) into it as well. Now the switch waits for the
      keys to come up, and permission comes from an empty mouse event (decision 11). `dev\stuck_keys_test.py`:
      the old dock failed 4 of 14 checks, the new one passes all 14.
    - Ruled out by tests: the overlay catching scrolls, keys stuck system-wide (Windows corrects both cases),
      memory pressure (4 GB free, no paging) and app hangs (none logged).
    - Rechecked: `dev\regression_test.py` 29 of 29, `dev\admin_app_test.py` 5 of 5, `dev\flash_test.py` 5 of 5.
- **2026-12-04:** Internet speed on the dock (decision 14), at the user's request: ↓ download over ↑ upload, left of
  the Wi-Fi icon.
  - Verified against Windows' own counters, at idle and during a 25 MB download (it read 1.2 MB/s mid-download).
    `dev\speed_test.py` passes 5 of 5. Screenshots looked right; CPU is 0.47% of a core hidden, 1.46% shown.
  - My first restart with it crashed at start-up (a variable used before it was set in `speed_w`). The safety net
    brought the Windows taskbar back and showed its error message; fixed within a minute.
  - `dev\regression_test.py` couldn't run that day: it needs Edge and Gemini open with one window each and File
    Explorer closed. Gemini was closed and a File Explorer window was open, and the user's windows weren't closed
    for a test. The click, focus and panel code wasn't touched; `speed_test.py` covers the status area.
  - Units: briefly Mbps by default, then back to bytes at the user's request: KB/s, MB/s from 1024 KB/s.
  - Data used per network (decision 14 notes): counted per day in usage.json; Windows' 59-day history imported
    at start-up (`dev\import_usage.ps1`, WinRT). 107 days for 6 networks on the first run.
  - Bug: the dock froze (a black block) every 60 s. `DataUsage.add` saved while holding a non-reentrant lock that
    `save` took again. The watchdog's stack dump in the log showed it at once; fixed with an RLock.
  - Menu labels showed "Network internet settings": `&` is a shortcut marker in Windows menus; now `&&`.
  - "All time" was wrong (253 GB isn't two years of use): relabeled "since 6 Oct".
- **2026-12-06:**
  - The user asked about tapping the screen; this laptop has no touchscreen and no motion sensor, so: touchpad
    corner taps (decision 15), with toggle, one/two/three taps and a menu to set them. All verified with real taps.
  - Quick Settings panel: a Data used row (decision 16).
  - README rewritten with every feature, an overview and a measured Memory and battery table: 32.5 MB (Task
    Manager), about 1% of one core (0.8–1.4% hidden over three 20 s windows), Python itself about 4 MB; Explorer
    (which hosts the Windows taskbar) about 320 MB.
- **2026-12-07:**
  - Quick Settings data row became a table: today, this month, last 30 days (decision 16). The user confirmed it
    fits.
  - README: two videos in docs/ (glassdock-launch.mp4, 56 s landscape, narrated; glassdock-reel.mp4, 60 s vertical,
    music only), both with "Epic Trailer" by Rafael Krux (CC BY 4.0), credited in the README and in each video.
    Their sources (HyperFrames projects) are in brag-output/, which is not committed. Versions with the Samsung
    Note9 film audio exist there for the user's personal use only and must never be committed or published.
    GitHub doesn't play a repo's MP4 in the README or file view, so the pictures link to the raw file (a download).
  - Bluetooth tile in the Quick Settings panel (user report: it always showed off): it now reads the radio when
    the panel opens (`bluetooth_on()`, BluetoothApis: radio listed and connectable, about 4 ms; no radio listed
    falls back to the radio API) and a click switches it with Windows' radio API through `dev\bt_radio.ps1`
    (`bluetooth_switch`, about 1 s, on a thread; the panel stays open). The user confirmed off and on work.
  - Demo mode and backdrop for README screenshots (decision 17). The first capture run was stopped by the user
    partway: dock.png, quick_settings.png and data_menu.png were taken (in %TEMP%\gd-shots, not yet checked or
    committed); the user's corner settings were restored from the backup and the dock restarted normally.
- **2026-12-10:**
  - Touchpad edge swipes: slide from one top corner to the other for volume, along the bottom edge for
    brightness (decision 18). The user confirmed both work.
  - More options from a list of suggestions (decision 19): built-in corner actions, press and hold, slide speed and
    direction, Dark mode / Microphone / Keep awake tiles, CPU and memory readout. Simulated touchpad tests (holds,
    actions, physical clicks, slide speed and direction: 10 cases) passed; the user confirmed all of them work.
    docs/quick_settings.png retaken (2026-12-12) with the new row, in demo mode over dev\backdrop.py.
- **2026-12-12:**
  - README screenshots retaken: docs/quick_settings.png (the new row of tiles; demo mode over dev\backdrop.py) and
    docs/dock.png (now with the CPU/RAM readout; taken once RAM was at 50%, so the readout isn't red: the user asked
    for a low reading; pointer parked just past the dock's right end at the bottom edge, which keeps an auto-hidden
    dock up without magnifying anything).
  - Both videos updated with the new features. Landscape (narrated, Heart): 74.5 s, 14 scenes; new `load`, `hold`
    and `edges` scenes and a longer `quick` (new panel, the three new tiles outlined), narration lines quick2, load,
    hold, edges; the timeline comes from brag-output\work\make_landscape_index.py (also cuts both music tracks to
    the new length). Vertical (music only, 60 s on the track's beats): `hold`, `edges` and `load` replace the
    corners-menu shot, the 3D tile wall and auto-hide; the Quick Settings words are now Dark mode / Microphone / Keep
    awake / One click (brag-output\work\make_vertical.py). Icons in the new scenes use Segoe Fluent Icons from
    assets\fonts (a copy of C:\Windows\Fonts\SegoeIcons.ttf, declared with @font-face; brag-output isn't
    committed). work\render_all.sh renders the public (Krux, credited) and personal (Samsung) versions of both;
    docs\glassdock-launch.mp4 and docs\glassdock-reel.mp4 are the public ones re-encoded at about 0.65 Mbit/s.

- **2026-12-24:**
  - Icon crash fixed. On 2026-12-20 the dock logged "access violation" while drawing an icon (it carried on). Cause:
    `GdipCloneBitmapAreaI` copies pixels only when it converts them, so an icon that was already premultiplied went on
    reading `pixels_to_img`'s buffer after it was freed. On this PC that's 5 of 140 apps (AnyDesk, Antigravity IDE,
    Intel RST, NotebookLM, Windows Performance Analyzer) and every icon taken from a window. `Img` now keeps the
    buffer. `dev\icon_memory_test.py` checks every Start menu app's icon: 6 of 141 wrong before, 0 now.
  - Memory: started from a compiled copy (see `Start GlassDock.pyw`). Task Manager shows 14.5 MB instead of 34, private
    bytes 20 instead of 39 (each measured twice, 38 s after starting). A `PYTHONDONTWRITEBYTECODE` environment
    variable turns that off (Claude Code sets it in its own shells, so start the dock without it when measuring).
  - Auto-start had been off since 2026-12-12 19:41: Windows has its own switch per program
    (`...\Explorer\StartupApproved\Run`, an odd first byte means off), which leaves the Run entry in place but skips
    it. Eight programs were switched off within 24 s, probably by hand in Settings, where the dock is listed as
    "Python". The menu's **Start with Windows** now shows what Windows will really do, and ticking it clears that
    switch (`autostart_blocked`, `unblock_autostart`).
  - **The Rust version** (see its section), with the same features. Found on the way, and fixed in the Python version too:
    - **The dock could freeze while Windows looked up the Wi-Fi.** The watchdog caught it at 22:42: over 20 s inside
      `WlanQueryInterface`, on the thread that handles clicks. The network is now asked on a thread of its own
      (`_watch_network`, `network.rs`) and the dock shows the latest answer.
    - "Calendar & notifications" had a single `&` (Windows took it for a shortcut marker); so did window titles with one.
    - **The app in front** in the corners menu stored a wrong target for an app pinned by its file, which has no app ID.
  - **Less work while out of sight, in both versions.** Measured inside the running dock, about 60% of its processor time
    while hidden went to things nobody sees. Now it draws nothing then (it used to redraw every 3 s); it no longer looks 16
    times a second whether Search is in front, because Windows announces that (`came_forward`, a WinEvent hook on
    EVENT_SYSTEM_FOREGROUND; `watch_search` then runs only until the panel is gone); it doesn't read the volume then
    (`come_up` reads it when the dock slides back); and it looks at the mouse every 250 ms instead of 100 once nobody has
    touched the PC for a second. Out of sight: Python 8.8 → 5.9 ms a second, Rust 6.3 → 3.8 and 2.9.
  - Tests that work for both versions: `versions_test.py` (68 of 68 for each), `lifecycle_test.py` (14 of 14), `measure.py`;
    `touchpad_test.py` for Rust (15 of 15). With real fingers, the Rust version's log showed the right positions and
    lengths; the user hasn't yet confirmed the corner actions there. Not tested: switching Bluetooth on from the Rust
    version (it could connect the user's headphones), `reserve_space` in the Rust version (it rearranges the desktop icons),
    and signing in with the Rust version as the one that starts.

- **2026-12-25:** Wi-Fi and Bluetooth lists in Quick Settings, in both versions (decision 20). `versions_test.py` has a group
  for them (`lists`, 9 checks) that never joins, leaves or switches anything, because that would cut the user's connection.
  The user switched Bluetooth on from the list and said both lists work. By then the log showed no network joined and no
  device connected through them, so those two count as untested until it has a line "joining a network worked" and
  "connecting a device worked". Switching Wi-Fi off hasn't been tried either.
  bt_radio.ps1 now does Wi-Fi too. The user's own touchpad slides show up in the Rust version's log, so those work there.
  - Both videos updated for the Rust version and the lists. Landscape: 83.9 s, 15 scenes; a new `lists` scene right after
    `quick` (a pointer opens Wi-Fi, picks a network, opens Bluetooth, connects the headphones) and a new `stats` (2 versions,
    9 MB of memory in Rust, Never online), with new narration lines `lists` and `stats` (Heart, speed 0.92). Vertical: still
    60 s and on the beat; `quick` now runs 8 s and ends with the lists, and `stats` says Rust or Python / 9 MB in Rust /
    <1% CPU / Never online. `apps`, `load` and `end` are shorter to make room.
    The lists are not a mock-up: brag-output\work\make_list_frames.py has the dock draw all 27 steps through `picture()` in
    `dev\draw_panel.py`, with made-up names. After changing how the panel looks, run that, then make_landscape_index.py and
    make_vertical.py, then render_all.sh.
    Fixed on the way: the gradient headings had the tails of g, y and commas cut off (`background-clip: text` stops at the
    line's box), so each has `padding-bottom: .22em; margin-bottom: -.22em`. Always run make_vertical.py right before
    render_all.sh: that script puts the credit on the same line as the reel's fade to black and later deletes that line.

## Ideas and open items

- A dock on other monitors.
- Optional icon badges for apps that expose counts in their window titles.
- A settings window, instead of menus plus the JSON file.
- Pairing a new Bluetooth device inside the list (now it opens Windows' DevicePairingWizard.exe).
