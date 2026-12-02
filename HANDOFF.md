# GlassDock: handoff

**Last updated:** 2026-12-02, 11:35 IST. Update this file with every change.

## Status: paused (2026-12-02)

The user stopped GlassDock because of open bugs. It was stopped with `--restore`, so the Windows taskbar is back,
and `start_with_windows` is off (the HKCU Run entry is removed). To resume: double-click `Start GlassDock.pyw`,
then turn **Start with Windows** back on from the dock's menu.

Open bugs and unverified items, to fix next:
1. **Search side-by-side:** the dock once stayed slid left after Search closed, and I couldn't reproduce it.
   Visibility checks and logging were added ("search open/closed" lines); check the log if it recurs.
2. **Apps not opening (flashing orange):** fixed for Start being mistaken for Search (decision log, 2026-12-02),
   but not yet confirmed with the user's real clicks.
3. **Admin apps (Task Manager):** restore from the dock is verified. Minimize and close from the dock are
   unverified, because Windows blocks test-script clicks while an admin window is in front.
4. **System dialogs** (e.g. Shell Infrastructure Host's error box during a Claude app update) show up as their
   own app on the dock. That's correct behaviour, but it confused the user; consider a clearer name or icon.
5. **Last-app switch fade** has never been seen in a screenshot (too quick to capture); confirm it looks smooth.
6. The four-finger swipe is still mapped to Ctrl+Alt+Shift+L in Windows' touchpad settings. It does nothing
   while the dock is off.

## What it is

GlassDock replaces the Windows 11 taskbar with a small, centred glass dock. It's one Python file, `glassdock.py`,
using only the standard library plus Windows DLLs through `ctypes`: user32, gdi32, GDI+, dwmapi, shell32, ole32 and wlanapi.
Nothing is installed, and it never goes online.

- **Machine:** 2880×1800 laptop at 175% scaling, Windows 11 26H2 (build 26300). Dark theme. The Windows taskbar was
  already set to auto-hide before GlassDock.
- **Runs under:** `pythonw.exe` from Python 3.13, which `.pyw` files open with. It also works with Python 3.10 (`python` on PATH).
- **Repository:** https://github.com/arshanalikhan/GlassDock (public). Commit and push after each change.
- **Starts at sign-in:** `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\GlassDock` =
  `"<Python 3.13>\pythonw.exe" "<this folder>\glassdock.py"` (the folder is on the Desktop). When `start_with_windows` is true,
  each launch rewrites this entry, so moving the folder and launching once fixes it.

## Files

| File | Purpose |
|---|---|
| `glassdock.py` | The whole dock (about 3,600 lines) |
| `Start GlassDock.pyw` | Double-click launcher (no console). Restarting hands over from a running copy. |
| `Stop GlassDock.cmd` | `python glassdock.py --restore`. If Python fails, it restarts Explorer. |
| `README.md` | User guide |
| `HANDOFF.md` | This file |
| `dev\` | Test and recovery helpers (see Testing) |
| `%APPDATA%\GlassDock\config.json` | Settings and pins. The dock reloads it when the file changes. |
| `%APPDATA%\GlassDock\glassdock.log` | Log: starts, settings reloads, errors, failed window activations |
| `%APPDATA%\GlassDock\state.txt` | Written by `--state` |

Command-line options: `--quit` (stop and restore the taskbar), `--restore` (works even after a crash), `--state`
(live internals and memory), `--dump` (detection only, without starting the dock).

## Current state

All of this was verified live on this machine.

- Pins: File Explorer, Edge, Chrome, Claude, Gemini, WhatsApp. Anything else running (for example LinkedIn) is appended.
- Click: open, switch, minimize if already in front, or cycle through an app's windows. Middle-click opens a new window.
- Right-click an app: its window list, New window, Pin/Unpin, Close. Drag to reorder pins; drag one up off the dock to unpin it.
- Hover: Mac-style magnification, name labels, and live DWM window thumbnails (click to switch, × to close).
- Status area: Wi-Fi bars and SSID, volume (scroll to change it), battery %, clock and date. These open Quick
  Settings (Win+A) and the calendar (Win+N). **^** shows the real taskbar's hidden tray icons for a moment.
- Start (Win; right-click gives Win+X) and Search (Win+S).
- Windows taskbar: hidden while the dock runs. If the dock dies, Explorer shows it again by itself (tested by killing the dock).
- Glass: a live system blur with Mac-like rounded corners (18 epx), an adaptive tint, gloss and a bright rim
  (decisions 9 and 10). The preview popup is glass too.
- Full-screen apps hide the dock. Smart auto-hide is on (see decision 2).
- Resource use: about 20–28 MB private memory, about 0.2% of one core when idle.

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
   and locale-formatted time and date.
8. **Windows on the taskbar:** `is_task_window()` applies the taskbar rules (visible, not a tool window, unowned,
   not cloaked). `WinInfo` works out each window's app identity in this order: window AUMID, process AUMID, exe.
   UWP frame windows are handled through their CoreWindow child.
9. **TaskbarControl:** hides the old taskbar (ABM auto-hide plus `SW_HIDE`, kept hidden by a WinEvent hook) and
   restores it on exit. Only the main screen's taskbar is hidden.
10. **Dock** (two windows):
    - `body` is the glass layer: a `WS_EX_NOREDIRECTIONBITMAP` window holding the live-glass `Backdrop`
      (`body_bd`). In the fallback it's a plain window with the DWM blur and `DWMWCP_ROUND`.
    - `hwnd` is a layered window that does all drawing and input. It's taller than the body to leave room for magnified icons and labels.
    - A hidden `helper` window owns the popup menus.
    - Timers: anim (15 ms, only while animating), tick (1 s), autohide (100 ms).
    - Events come from the shell hook (window created, destroyed, activated, flashing), the appbar callback
      (full-screen notices) and the TaskbarCreated message (Explorer restarts).
11. **Preview:** a layered popup with DWM thumbnails.
12. **Entry points:** `main()`, plus `stop_running()`, which hands over smoothly between instances.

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

## Known limitations

- No unread badges (for example WhatsApp's count), progress bars or jump lists. Those reach only Explorer's taskbar.
- Tray icons are only reachable through ^ (it briefly shows the real taskbar).
- The dock appears on the main screen only.
- Windows that the old restore bug already un-maximized (Edge, at the time of writing) remember their normal size
  until they're maximized once.

## Testing

All of these are in `dev\`. Run them from the project folder. They assume this screen's geometry: the dock body
starts 35 px into the window, apps start 187 px into the body, 77 px per app, and the shown dock's top is y=1594.

- `python glassdock.py --state`: live app groups, window IDs, status values and memory. Use this first.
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

## Ideas and open items

- A dock on other monitors.
- Optional icon badges for apps that expose counts in their window titles.
- A settings window, instead of menus plus the JSON file.
- Real Wi-Fi and Bluetooth on/off toggles in the Quick Settings panel. Wi-Fi radio via `WlanSetInterface`
  (radio state) is untested: switching Wi-Fi off during a remote session cuts the connection. Bluetooth would need
  the WinRT `Windows.Devices.Radios` API.
