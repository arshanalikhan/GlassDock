# GlassDock

A small, centred, glass taskbar for Windows 11 that replaces the normal one.

It is one Python file, `glassdock.py`. It uses only Python's standard library and parts that ship with Windows
(user32, gdi32, GDI+, DWM, shell32, ole32, wlanapi). It downloads nothing, installs nothing, and never goes online.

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
- **Wi-Fi, volume and battery**: click for Quick Settings. Scroll over them to change the volume. Right-click for network, sound and power settings.
- **Clock**: click for the calendar and notifications.
- **Auto-hide**: the dock stays visible over the desktop and smaller windows. When the window you're using reaches into
  its spot (for example, a maximized window), it slides away; push the mouse to the bottom edge to bring it back.
  It also moves out of the way for full-screen videos and games.

## Options

Right-click an empty part of the dock: icon size, dark or light glass, frosted glass, corner roundness (subtle,
rounded, Mac-like or pill), magnification, app names, window previews, auto-hide, keeping maximized windows above the
dock, which buttons to show, and start with Windows.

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
