# GlassDock

A small, centred, glass taskbar for Windows 11 that replaces the normal one.

It comes in **two versions that look and work the same**, one in Rust and one in Python: see
[Which version?](#which-version). Both use only parts that ship with Windows (user32, GDI+, DWM, shell32, wlanapi…).
They download nothing, install nothing, and never go online.

![GlassDock: apps, live internet speed, Wi-Fi, volume, battery and the clock](docs/dock.png)

**Videos** (click a picture to download and play it, about 6 MB each)

<table>
  <tr>
    <td align="center">
      <a href="https://github.com/arshanalikhan/GlassDock/raw/main/docs/glassdock-launch.mp4"><img src="docs/glassdock-launch.jpg" alt="GlassDock launch video, landscape" width="480"></a><br>
      ▶ <a href="https://github.com/arshanalikhan/GlassDock/raw/main/docs/glassdock-launch.mp4">Every feature, narrated</a> (75 s, landscape)
    </td>
    <td align="center">
      <a href="https://github.com/arshanalikhan/GlassDock/raw/main/docs/glassdock-reel.mp4"><img src="docs/glassdock-reel.jpg" alt="GlassDock reel, vertical" width="200"></a><br>
      ▶ <a href="https://github.com/arshanalikhan/GlassDock/raw/main/docs/glassdock-reel.mp4">Reel</a> (60 s, vertical)
    </td>
  </tr>
</table>

<sub>Music in both videos: "Epic Trailer" by Rafael Krux, licensed under
<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>. Narration: Kokoro text-to-speech.</sub>

**At a glance**

- A Mac-like glass dock with your pinned and running apps, live window previews and magnifying icons.
- Start, Search, hidden tray icons, Wi-Fi, volume, battery and the clock, with its own glass Quick Settings panel.
- **Live internet speed** (↓ download, ↑ upload) next to the Wi-Fi icon, which Windows doesn't have, and live **CPU and
  memory use** next to it.
- **Data used on every network**, today, this month, the last 30 days and since the first day on record, even networks you're not on.
- **Wi-Fi and Bluetooth lists that drop down in place**: join a network or connect your headphones without leaving the
  panel, which Windows always makes you do.
- **Quick Settings switches** for **Dark mode**, the **Microphone** and **Keep awake**.
- **Touchpad corner taps**: tap a corner of the touchpad once, twice or three times, or press and hold it, to open an
  app or run an action (play/pause, next track, mute, screenshot, lock…).
- **Touchpad edge slides**: slide along the top edge for volume, along the bottom edge for brightness.
- **Jump to your last app** with a shortcut or a four-finger swipe, with a smooth fade.
- Light: about 9 MB of memory (Rust) or 15 MB (Python), and less than 1% of one CPU core (see **Memory and battery**).

## Which version?

| | **Rust** | **Python** |
|---|---|---|
| What you run | one small program, `GlassDock.exe` (1.3 MB) | `Start GlassDock.pyw`, which runs `glassdock.py` |
| What it needs | nothing (Rust, once, to build it) | Python 3.10 or newer |
| Memory, as Task Manager shows it | about 9 MB | about 15 MB |
| Processor, while the dock is out of sight | 0.3–0.4% of one core | 0.6% of one core |
| Processor, with the dock on screen | 0.7% of one core | 0.9% of one core |
| Starts in | 0.3 seconds | 0.5 seconds |
| To change something | edit `rust\src`, build again (under a minute), restart | edit `glassdock.py`, restart |

**Rust** is the lighter one. **Python** is the easier one to read and change. Everything below is true for both, unless it
says otherwise.

They share their settings, pins and data totals, and starting one takes over from the other, so you can switch whenever you
like: just start the other one. With **Start with Windows** on, the one you started last is the one that comes back when you
sign in.

## Install on your laptop

**1. Download GlassDock.** Open a terminal in a permanent place, such as your Documents folder (the dock runs from there),
and run:

```powershell
git clone https://github.com/arshanalikhan/GlassDock
```

No git? On this GitHub page, click **Code → Download ZIP** and extract it instead.

**2. Start one of the versions.** The Windows taskbar hides and the dock appears.

- **Python:** install Python 3.10 or newer from [python.org](https://www.python.org/downloads/windows/) or the Microsoft
  Store. On python.org's installer, tick **Add python.exe to PATH**. You don't need any extra packages. Then double-click
  **Start GlassDock.pyw**. If that opens the file in an editor instead, open a terminal in the folder and run
  `pythonw glassdock.py`.
- **Rust:** install [Rust](https://rustup.rs) (about 1 GB; Visual Studio isn't needed). In a terminal:

  ```powershell
  winget install Rustlang.Rustup
  ```

  and then, in a new one:

  ```powershell
  rustup default stable-x86_64-pc-windows-gnu
  ```

  Then double-click **rust\build.cmd**. It builds **GlassDock.exe** in about two minutes and puts it in the main folder;
  double-click that. Once it's built you can remove Rust again (`rustup self uninstall`), or copy `GlassDock.exe` to
  another Windows 11 PC.

**3. Make it start automatically:** click the **gear** at the right end of the dock and choose **Start with Windows**.

**4. Set up your apps:** on first run, the dock pins File Explorer, Edge, Chrome and your old taskbar's pins. To pin
anything else, open the app, right-click its icon on the dock and choose **Pin to dock**.

**Needs:** Windows 11. The rounded live glass uses Windows 11's graphics engine; if it isn't available, the dock
uses a plainer blur with smaller corners. Touchpad corner taps need a precision touchpad (most Windows laptops have one).

**To uninstall:** untick **Start with Windows**, double-click **Stop GlassDock.cmd**, then delete the folder and
`%APPDATA%\GlassDock`. Your normal taskbar returns as it was.

## Start and stop

| What | How |
|---|---|
| Start (or restart) | Double-click **GlassDock.exe** or **Start GlassDock.pyw** |
| Stop, and bring back the Windows taskbar | Double-click **Stop GlassDock.cmd**, or right-click the dock, then **Quit dock** |
| Start automatically when you sign in | Click the **gear**, then **Start with Windows**. In Windows' own start-up list (Settings → Apps → Startup) it's shown as "GlassDock", or as "Python" for the Python version: leave that on |

If the dock ever crashes, it brings the Windows taskbar back first. The Rust version then starts itself again, unless it
had only just started. If the dock is frozen, or was ended in Task Manager, **Stop GlassDock.cmd** brings the taskbar back.

## What's on the dock

- **Start** (left-click opens Start; right-click opens the Win+X power menu) and **Search**. When Search opens, the
  dock slides left so the two sit side by side.
- **Apps**: pinned apps plus anything running. A dot means the app is running, and a blue pill marks the app you're
  using. An orange mark means the app wants your attention (it pulses for a few seconds, then stays until you open it).
  - Click: open the app, switch to it, or minimize it if it's already in front. If it has several windows, clicking
    cycles through them. Admin apps such as Task Manager open, minimize and close from the dock too.
  - Hover: live previews of its windows. Click a preview to switch to it; the × closes that window.
  - Middle-click: open a new window.
  - Right-click: a list of its windows, **New window**, **Pin/Unpin**, **Close**.
  - Drag a pinned icon sideways to reorder it. Drag it up off the dock to remove it.
- **^** shows the hidden tray icons, in a popup above the dock.
- **CPU and memory use**, **Internet speed**, **Wi-Fi, volume and battery**: see below.
- **Clock**: click for the calendar and notifications, at the right edge above the dock.
- **Gear** (GlassDock settings): click for the dock's menu, with every setting. Right-clicking an empty part of the
  dock, or the Search button, opens the same menu. Hide the gear under **Buttons**.
- **Auto-hide**: the dock stays visible over the desktop and smaller windows. When the window you're using reaches into
  its spot (for example, a maximized window), it slides away; push the mouse to the bottom edge to bring it back.
  It also moves out of the way for full-screen videos and games.

### Wi-Fi, volume and battery

<img src="docs/quick_settings.png" alt="The glass Quick Settings panel" width="320" align="right">

Click them for the glass Quick Settings panel:

- **Wi-Fi** and **Bluetooth**, which drop down a list right there: [see below](#wi-fi-and-bluetooth-lists). If it was off,
  the same click switches it on;
- switches, lit when they're on, that work right in the panel:
  - **Dark mode**: switches Windows (and the dock, when its glass follows Windows) between dark and light;
  - **Microphone**: mutes and unmutes your mic (it shows a crossed-out mic while muted);
  - **Keep awake**: the PC and screen don't go to sleep while it's on, like PowerToys Awake. It switches off when
    the dock restarts;
- tiles for Airplane mode, Energy saver and Night light (each opens its Windows settings page), plus **More**, which
  opens Windows' full panel;
- live volume and brightness sliders (click the speaker to mute, or scroll over the panel);
- data used **today**, **this month** and in the **last 30 days**, for all networks and for the network you're on;
- battery status and a settings button.

Click outside the panel to close it. Scroll over the status icons to change the volume. Right-click them for network,
sound and power settings, data usage, and the internet speed options. Hovering over them shows the network, the data
used, the volume and the battery.

<br clear="right">

### Wi-Fi and Bluetooth lists

<img src="docs/wifi_list.png" alt="The Wi-Fi list, dropped down in Quick Settings, with a password being typed" width="300"> <img src="docs/bluetooth_list.png" alt="The Bluetooth list with connected headphones" width="300">

Click the **Wi-Fi** or **Bluetooth** tile, and its list drops down over the other tiles. The switch at the top turns it on or
off. Click the tile again, or anywhere else in the panel, to close the list.

**Wi-Fi** shows the networks around you: the one you're on, then the ones you've joined before, then the rest.

- Click a network to join it. A new one asks for its password right there; the eye shows what you've typed.
- To leave the one you're on, point at it and click **Disconnect**. (Only that button does it, so you can't do it by
  accident.)
- A network that wants a user name, as many offices and universities have, opens Windows' own list for that.
- If it says that Windows shows networks only while Location is on: that's a Windows rule for every app. The link below it
  opens the right page.

**Bluetooth** shows your paired devices, with the battery level if a device reports one.

- Click headphones or a speaker to connect them. The tile then shows their name.
- Mice, keyboards and phones connect by themselves, so for those the list only shows whether they are.
- **Pair a new device** opens Windows' pairing window.

Passwords go straight to Windows, which keeps them as it does for its own list. The dock doesn't store or log them.

### CPU and memory use

**CPU** (all cores together) and **RAM** (memory in use) in percent, updated every second, just left of the internet
speed. A value turns red at 90% or more. Hover for memory in GB, and click to open Task Manager. Hide it with
**Show CPU and memory use** in the status icons' right-click menu, or under **Buttons** in the dock's menu.

### Internet speed

Live download (↓) and upload (↑) speed, updated every second, just left of the Wi-Fi icon. Windows 11 only has an
on-demand speed test (a web page), not a live readout.

- It counts only your real network adapters, from Windows' own traffic counters.
- It shows KB/s, switching to MB/s at 1024 KB/s (and GB/s at 1024 MB/s).
- Right-click it to hide it or to show Mbps instead (the unit internet plans use). The same switches are under
  **Buttons** in the dock's menu.

### Data used per network

The dock adds up what you download and upload on each Wi-Fi network (by name) and on Ethernet, per day.

- **Hover** over the status icons: data used today, and since the first day on record (all networks together).
- **Right-click** them → **Data used per network**: an **All networks** total, then each network with today, this
  month and the total since the first day on record. Networks you're not connected to stay on the list; Windows' own
  data usage page only shows the current one.
- Each time it starts, the dock also pulls in Windows' own record: the last 59 days, for every network Windows
  remembers. So older use shows up too, and use while the dock wasn't running isn't lost.
- Windows deletes its records after 59 days, so nothing older exists on the PC; from then on, the dock's own total
  keeps growing.
- It's kept only on this PC, in `%APPDATA%\GlassDock\usage.json`.

![Data used per network, with an All networks total](docs/data_menu.png)

<sub>Screenshots use demo network names.</sub>

## Touchpad corner taps

Tap a corner of the touchpad to open an app. One, two or three quick taps on the same corner can each open
something different, and tapping again while that app is in front minimizes it, so you're back where you were.
Each corner also has a **press and hold** action: rest a finger still in the corner for about half a second.

**Set it up from the dock:** click the **gear** at the right end of the dock → **Touchpad corners** → a corner →
**One tap / Two taps / Three taps / Press and hold** → one of:

- **The app in front**: the app you were using when you opened the menu;
- **Show desktop** (tap again to bring your windows back);
- **File Explorer**;
- **Nothing**;
- **An action**: Play / pause, Next track, Previous track, Mute / unmute, Screenshot (snip), Lock the PC, Clipboard
  history, Task View, Jump to the last app, or Close the window in front;
- **An app** → a letter → any app from the Start menu's All apps list, Store apps included (WhatsApp, LinkedIn…);
- **A program or shortcut file…**: pick any program, shortcut or file in Windows' Open dialog. A shortcut stays a
  shortcut, so its own settings (for example, which browser or app profile it opens) still apply.

Each entry shows what's set now.

![Setting a touchpad corner from the dock's menu](docs/corners_menu.png)

**Websites, or apps you'd rather name by ID,** go in the settings file (**Websites and other targets: edit settings
file…** at the bottom of the same menu):

```json
"touchpad_corners": {
  "top-left": ["shell:AppsFolder\\<app ID>", "C:\\path\\to\\second.lnk", "C:\\path\\to\\third.lnk"],
  "top-right": "shell:::{3080F90D-D7AD-11D9-BD98-0000947B0257}",
  "bottom-right": "shell:AppsFolder\\Microsoft.Windows.Explorer"
},
"touchpad_holds": {
  "bottom-left": "glassdock:play-pause"
}
```

- Corners: `top-left`, `top-right`, `bottom-left`, `bottom-right`.
- A single value is what one tap opens; a list is `[one tap, two taps, three taps]`. `touchpad_holds` holds each
  corner's press-and-hold action.
- A value is anything Windows can open: an app as `shell:AppsFolder\<AppID>` (`Get-StartApps` in Windows PowerShell
  lists app IDs), a shortcut or program path, or a website. Or an action: `glassdock:play-pause`, `next-track`,
  `previous-track`, `mute`, `screenshot`, `lock`, `clipboard`, `task-view`, `last-app` or `close-window`.

**What counts as a tap:** one finger, quick (under 0.3 s) and still, starting in the corner (about a sixth of the pad's
width). Drags, longer presses and two-finger taps are ignored. After a tap, the dock waits about half a second for
more taps before acting, when that corner has two- or three-tap actions. A tap still clicks where the pointer is, as
any touchpad tap does; set `"touchpad_double_tap": true` to make single-action corners need two taps.

**What counts as a hold:** one finger resting still in the corner for 0.6 s. Unlike a tap, a hold doesn't click, so it's
the cleanest trigger for actions such as play/pause. Pressing the pad down (a physical click) is never a tap or a hold,
so clicking or dragging from a bottom corner works as usual.

It costs nothing while you aren't touching the touchpad.

### Slide along an edge: volume and brightness

- **Volume:** put one finger in a top corner and slide along the top edge. Toward the right is louder, toward the
  left is quieter, and Windows' volume flyout shows the level.
- **Brightness:** the same along the bottom edge. Toward the right is brighter. In the Python version, the first slide after
  a while takes about a second to start changing.

You can slide back and forth until you lift your finger; sliding across most of the pad goes from 0 to 100%. The
slide has to start in a corner, so moving the pointer near an edge doesn't change anything (the pointer still moves
while you slide). At the bottom of the **Touchpad corners** menu:

- **Slide speed**: **Slow** (the same slide changes about 60% as much, for fine control), **Normal** or **Fast**
  (about two-thirds of the way across reaches 100%);
- **Reverse slide direction**: sliding left turns volume and brightness up;
- the switch that turns the slides off (`"touchpad_edge_swipes": false`).

## Jump to your last app (four-finger swipe)

Press **Ctrl+Alt+Shift+L** and GlassDock switches straight to the last app you used, with a smooth fade.
Press it again to flip back, like a quick Cmd+Tab on a Mac. Other windows of the app you're in are skipped.
The switch happens when you let go of the keys, so no key stays "held" in the app you leave.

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

Click the **gear** (or right-click an empty part of the dock): icon size, dark or light glass, frosted glass, corner roundness (subtle,
rounded, Mac-like or pill), magnification, app names, window previews, auto-hide, keeping maximized windows above the
dock, touchpad corners and slides, which buttons to show (Search, Task View, battery percentage, date, internet speed
and its units, CPU and memory use), and start with Windows.

The glass is a live blur of whatever is behind the dock. Its tint adapts: clearer over dark backgrounds and smokier
over bright ones, so icons and text stay readable. **Frosted glass** makes it less see-through.

Settings are stored in `%APPDATA%\GlassDock\config.json`. **Edit settings file…** opens it; changes apply when you save.
Each pin can be `{"name": ..., "aumid": ...}` (an app ID, as `Get-StartApps` in Windows PowerShell shows it) or
`{"name": ..., "path": "C:\\path\\to\\app.exe", "args": "..."}`, with an optional `"icon"` file.

## Memory and battery

Measured on a 14" laptop with every feature on (December 2026), both versions the same way:

| | Rust | Python | For comparison |
|---|---|---|---|
| **Memory** (what Task Manager shows) | **about 9 MB** | **about 15 MB** | Explorer, which runs the Windows taskbar, uses about 320 MB (the taskbar is only part of that) |
| **Processor**, dock out of sight | **0.3–0.4%** of one core | **0.6%** of one core | |
| **Processor**, dock on screen | **0.7%** of one core | **0.9%** of one core | |
| **Battery** | uses less than the Python version | no measurable difference | |

Why it's light:

- It only does work when something changes: the clock, the speed readout once a second, or you using the dock. While it's
  out of sight it draws nothing and asks Windows for less.
- Touchpad corner taps cost nothing until you touch the touchpad.
- The internet speed reads Windows' own traffic counters (about half a millisecond a second). The CPU and memory
  readout is two more small calls a second.
- Keep awake is one Windows call, not a running program. Data counting adds a few numbers each second and saves once a
  minute.
- No browser engine, no background service, no downloads. Most of the processor time is Windows' own work, such as drawing,
  which is the same in both versions. In the Python version, Python with the dock's code is about 8 MB of the memory.
- Screen brightness is the one thing Windows is slow to change. The Rust version asks it directly; the Python version uses a
  small helper (about 26 MB) while Quick Settings is open and for 30 seconds after a slide along the touchpad's bottom edge.

To measure it on your PC, build the Rust version and run `python dev\measure.py`.

## Good to know

- **Desktop icons:** **Keep windows above the dock** is off on purpose. It makes Windows shrink the desktop to leave
  room for the dock, and Windows then rearranges the desktop icons to fit the smaller space. Your arrangement comes
  back once the full space is restored.
- Apps' unread-count badges and download progress bars are only drawn by the Windows taskbar. Its tray icons (the
  **^** area) are reused as-is.
- Windows' own shortcuts still work: Win, Win+S, Win+A, Win+N, Win+X, Win+D, Win+Tab.
- On a second monitor, the normal Windows taskbar stays.
- To troubleshoot, run `python glassdock.py --state` or `.\GlassDock.exe --state` while the dock is running (either one shows
  either version), or `--dump`. The log is in `%APPDATA%\GlassDock\glassdock.log`.
- If an app you click doesn't come to the front, open a terminal in the GlassDock folder, start the dock this way
  and try again. The log then records each step of the switch (lines marked `[debug]`):

  ```powershell
  $env:GLASSDOCK_DEBUG = '1'; pythonw glassdock.py      # or .\GlassDock.exe
  ```
