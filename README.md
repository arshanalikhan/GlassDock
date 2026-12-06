# GlassDock

A small, centred, glass taskbar for Windows 11 that replaces the normal one.

It is one Python file, `glassdock.py`. It uses only Python's standard library and parts that ship with Windows
(user32, gdi32, GDI+, DWM, shell32, ole32, wlanapi). It downloads nothing, installs nothing, and never goes online.

## Install on your laptop

1. **Install Python 3.10 or newer** from [python.org](https://www.python.org/downloads/windows/) or the
   Microsoft Store. On python.org's installer, tick **Add python.exe to PATH**. You don't need any extra packages.
2. **Download GlassDock.** Open a terminal in a permanent place, such as your Documents folder (the dock runs from
   there), and run:

   ```powershell
   git clone https://github.com/arshanalikhan/GlassDock
   ```

   No git? On this GitHub page, click **Code → Download ZIP** and extract it instead.
3. **Start it.** Double-click **Start GlassDock.pyw**. The Windows taskbar hides and the dock appears.
   If double-clicking opens the file in an editor instead, open a terminal in the folder and run
   `pythonw glassdock.py`.
4. **Make it start automatically:** right-click an empty part of the dock and choose **Start with Windows**.
5. **Set up your apps:** on first run, the dock pins File Explorer, Edge, Chrome and your old taskbar's pins.
   To pin anything else, open the app, right-click its icon on the dock and choose **Pin to dock**.

**Needs:** Windows 11. The rounded live glass uses Windows 11's graphics engine; if it isn't available, the dock
uses a plainer blur with smaller corners.

**To uninstall:** untick **Start with Windows**, double-click **Stop GlassDock.cmd**, then delete the folder and
`%APPDATA%\GlassDock`. Your normal taskbar returns as it was.

## Start and stop

| What | How |
|---|---|
| Start (or restart) | Double-click **Start GlassDock.pyw** |
| Stop, and bring back the Windows taskbar | Double-click **Stop GlassDock.cmd**, or right-click the dock, then **Quit dock** |
| Start automatically when you sign in | Right-click the dock, then **Start with Windows** |

If the dock ever crashes or is force-closed, Windows brings its own taskbar back by itself.
**Stop GlassDock.cmd** also works when the dock is frozen.

## What's on the dock

- **Start** (left-click opens Start; right-click opens the Win+X power menu) and **Search**.
- **Apps**: pinned apps plus anything running. A dot means the app is running, and a blue pill marks the app you're using.
  An orange pulse means the app wants your attention.
  - Click: open the app, switch to it, or minimize it if it's already in front. If it has several windows, clicking cycles through them.
  - Hover: live previews of its windows. Click a preview to switch to it; the × closes that window.
  - Middle-click: open a new window.
  - Right-click: a list of its windows, **New window**, **Pin/Unpin**, **Close**.
  - Drag a pinned icon sideways to reorder it. Drag it up off the dock to remove it.
- **^** shows the hidden tray icons (OneDrive, PenScreen and so on).
- **Internet speed**: live download (↓) and upload (↑) speed, updated every second next to the Wi-Fi icon: KB/s,
  then MB/s from 1024 KB/s. Windows only has an on-demand speed test, not a live readout. To show Mbps instead,
  or to hide it, right-click it (or use **Buttons** in the dock's menu).
- **Data used**: hover over the status icons to see how much data this PC has used today and since the first day on record (every network added up). Windows deletes its records after 59 days,
  so that starts about two months back, not at the PC's first day; from then on the dock keeps its own running total.
- **Data used per network**: the dock adds up what you download and upload on each Wi-Fi network (by name) and on
  Ethernet, per day. Right-click the status icons → **Data used per network** shows today, this month and all time
  for every network, including ones you're not connected to (Windows' own page only shows the current one). Each time
  the dock starts, it also pulls in Windows' own record (the last 59 days, for every network Windows remembers), so
  older usage shows up too and nothing is lost while the dock isn't running. It's kept only on this PC, in
  `%APPDATA%\GlassDock\usage.json`, and keeps growing beyond Windows' 59 days.
- **Wi-Fi, volume and battery**: click for the glass Quick Settings panel:
  - tiles for Wi-Fi, Bluetooth, Airplane mode, Energy saver and Night light (each opens its Windows settings page), plus **More**, which opens Windows' full panel;
  - live volume and brightness sliders (click the speaker to mute, or scroll over the panel);
  - battery status and a settings button.

  Click outside the panel to close it. Scroll over the dock's status icons to change the volume, or right-click them for network, sound and power settings.
- **Clock**: click for the calendar and notifications.
- **Auto-hide**: the dock stays visible over the desktop and smaller windows. When the window you're using reaches into
  its spot (for example, a maximized window), it slides away; push the mouse to the bottom edge to bring it back.
  It also moves out of the way for full-screen videos and games.

## Touchpad corner taps

A quick one-finger tap in a corner of the touchpad can open an app (it needs a precision touchpad, which most
Windows laptops have). Set it up from the dock: right-click an empty part of it → **Touchpad corners** → a corner →
**One tap / Two taps / Three taps** → the app in front, Show desktop, File Explorer or Nothing. Anything else (any app,
shortcut or website) goes in the settings file, for example:

```json
"touchpad_corners": { "top-left": "shell:AppsFolder\\5319275A.51895FA4EA97F_cv1g1gvanyjgm!App" }
```

Corners: `top-left`, `top-right`, `bottom-left`, `bottom-right`. The value is anything Windows can open: an app ID
as `shell:AppsFolder\<AppID>` (`Get-StartApps` in Windows PowerShell lists them), a program path or a website.
Only a short, still tap inside the corner counts (a press longer than 0.3 s, a drag or two fingers don't), and the
tap still clicks where the pointer is, as any touchpad tap does. A corner can also hold a list, [one tap, two taps, three taps], e.g. `"top-left": ["shell:AppsFolder\\...Claude", "C:\\path\\second.lnk", "C:\\path\\third.lnk"]`: the dock waits 0.45 s after a tap for more before acting. Tapping again while that app is in front minimizes it, so you're back in the app you were using (or the desktop). Set `"touchpad_double_tap": true` to need two taps.
It costs nothing while you aren't touching the touchpad.

## Jump to your last app (four-finger swipe)

Press **Ctrl+Alt+Shift+L** and GlassDock switches straight to the last app you used, with a smooth fade.
Press it again to flip back, like a quick Cmd+Tab on a Mac. Other windows of the app you're in are skipped.

To trigger it with a four-finger swipe:

1. Open **Settings → Bluetooth & devices → Touchpad → Advanced gestures**.
2. Under **Configure four-finger gestures**, open the dropdown next to **Swipe left**. The list scrolls:
   **Custom shortcut** is near the bottom, below the volume options. Choose it.
3. Click **Start recording**, press **Ctrl+Alt+Shift+L** together, then click **Stop recording**.
4. Do the same for **Swipe right**.
5. Try it: inside any app, swipe with four fingers, and you land in your last app. Swipe again to flip back.

This replaces Windows' default four-finger swipe, which switches virtual desktops. To use a different shortcut,
change `last_app_hotkey` in the settings file. To turn off the fade, set `switch_animation` to `false`.

## Options

Right-click an empty part of the dock: icon size, dark or light glass, frosted glass, corner roundness (subtle,
rounded, Mac-like or pill), magnification, app names, window previews, auto-hide, keeping maximized windows above the
dock, which buttons to show (including the internet speed and its units), and start with Windows.

The glass is a live blur of whatever is behind the dock. Its tint adapts: clearer over dark backgrounds and smokier
over bright ones, so icons and text stay readable. **Frosted glass** makes it less see-through.

Settings are stored in `%APPDATA%\GlassDock\config.json`. **Edit settings file…** opens it; changes apply when you save.
Each pin can be `{"name": ..., "aumid": ...}` (an app ID, as `Get-StartApps` in Windows PowerShell shows it) or
`{"name": ..., "path": "C:\\path\\to\\app.exe", "args": "..."}`, with an optional `"icon"` file.

## Good to know

- **Desktop icons:** **Keep windows above the dock** is off on purpose. It makes Windows shrink the desktop to leave
  room for the dock, and Windows then rearranges the desktop icons to fit the smaller space. Your arrangement comes
  back once the full space is restored.

- Apps' unread-count badges and download progress bars are only drawn by the Windows taskbar. Its tray icons (the **^** area) are reused as-is.
- Windows' own shortcuts still work: Win, Win+S, Win+A, Win+N, Win+X, Win+D, Win+Tab.
- On a second monitor, the normal Windows taskbar stays.
- To troubleshoot, run `python glassdock.py --state` while the dock is running, or `python glassdock.py --dump`.
  The log is in `%APPDATA%\GlassDock\glassdock.log`.
- If an app you click doesn't come to the front, open a terminal in the GlassDock folder, start the dock this way
  and try again. The log then records each step of the switch (lines marked `[debug]`):

  ```powershell
  $env:GLASSDOCK_DEBUG = '1'; pythonw glassdock.py
  ```
