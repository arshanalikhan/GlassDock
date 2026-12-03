"""Live regression test of the dock's clicks, focus hand-offs and panels. Uses the real mouse and keyboard for
about two minutes, with the dock running and these apps open with one window each: Microsoft Edge and Gemini
(change APP_A / APP_B for others). It opens and closes File Explorer and Notepad itself; File Explorer must be
pinned and not open.

    python -u dev\\regression_test.py

Prints PASS/FAIL per check and the dock's new log lines (start the dock with GLASSDOCK_DEBUG=1 set for focus
details). Admin windows (Task Manager) can't be tested this way: while one is in front, Windows drops input
that scripts send (UIPI).
"""
import ctypes, ctypes.wintypes as wt, json, os, re, subprocess, sys, time

u = ctypes.WinDLL('user32', use_last_error=True)
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
HWND = wt.HWND
u.GetForegroundWindow.restype = HWND
u.FindWindowW.restype = HWND
u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
u.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wt.RECT)]
u.GetWindowTextW.argtypes = [HWND, wt.LPWSTR, ctypes.c_int]
u.GetClassNameW.argtypes = [HWND, wt.LPWSTR, ctypes.c_int]
for f in ('IsIconic', 'IsZoomed', 'IsWindowVisible', 'IsWindow'):
    getattr(u, f).argtypes = [HWND]
u.GetAncestor.restype = HWND
u.GetAncestor.argtypes = [HWND, ctypes.c_uint]
u.PostMessageW.argtypes = [HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
dwm = ctypes.WinDLL('dwmapi')

HERE = os.path.dirname(os.path.abspath(__file__))
DOCK = os.path.join(HERE, '..', 'glassdock.py')
APPDIR = os.path.join(os.environ['APPDATA'], 'GlassDock')
LOG = os.path.join(APPDIR, 'glassdock.log')
APP_A, APP_B = 'Microsoft Edge', 'Gemini'
results = []


# ---------------------------------------------------------------- helpers
def title(h):
    b = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(h, b, 256)
    return b.value


def cls(h):
    b = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, b, 256)
    return b.value


def rect(h):
    r = wt.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


def cloaked(h):
    v = ctypes.c_uint()
    dwm.DwmGetWindowAttribute(HWND(h), 14, ctypes.byref(v), 4)
    return v.value != 0


def fg():
    h = u.GetForegroundWindow()
    return (u.GetAncestor(h, 3) or h) if h else None    # GA_ROOTOWNER


def desc(h):
    return '%s [%s]' % (title(h)[:40], cls(h)) if h else 'None'


def ours(h):
    return bool(h) and cls(h).startswith('GlassDock')


def state():
    out = subprocess.run([sys.executable, DOCK, '--state'], capture_output=True, text=True).stdout
    buttons = {k: int(v) for k, v in re.findall(r'(\w+)@(\d+)', next(l for l in out.splitlines() if l.startswith('buttons:')))}
    apps, cur = {}, None
    for line in out.splitlines():
        m = re.match(r'^  (\S.*?)\s+pinned=(\S+)\s+key=(.*) x=(\S+)$', line)
        if m:
            cur = m.group(1).strip()
            apps[cur] = {'x': int(m.group(4)) if m.group(4) != '?' else None, 'wins': [], 'pinned': m.group(2) == 'True'}
            continue
        m = re.match(r'^      ([0-9a-f]+)\s', line)
        if m and cur:
            apps[cur]['wins'].append(int(m.group(1), 16))
    body = re.search(r'dock (\d+)x(\d+) at \((-?\d+),(-?\d+)\)', out)
    return buttons, apps, (int(body.group(3)), int(body.group(4)))


def x_of(name):
    b, a, _ = state()
    return a[name]['x'] if name in a else b[name]


def body_x():
    return state()[2][0]


def pins():
    with open(os.path.join(APPDIR, 'config.json'), encoding='utf-8') as f:
        return [p.get('name') for p in json.load(f)['pins']]


def wait_for(pred, timeout=2.0, step=0.04):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


MAIN = u.FindWindowW('GlassDockMain', None)
SHOWN_TOP = 1594


def settle():
    """Wait until the dock stops sliding sideways (Search) and is fully up."""
    last = None
    for _ in range(40):
        bx = body_x()
        if bx == last:
            return
        last = bx
        time.sleep(0.1)


def reveal(x):
    """Push the mouse to the bottom edge so the dock is up, then hover the spot."""
    u.SetCursorPos(int(x), 1799)
    wait_for(lambda: rect(MAIN)[1] == SHOWN_TOP, 3)
    time.sleep(0.05)


def mouse(x, y, button='left', hold=0.06):
    down, up = {'left': (2, 4), 'right': (8, 0x10), 'middle': (0x20, 0x40)}[button]
    u.SetCursorPos(int(x), int(y)); time.sleep(0.12)
    u.SetCursorPos(int(x) + 1, int(y)); time.sleep(0.15)
    u.mouse_event(down, 0, 0, 0, 0); time.sleep(hold); u.mouse_event(up, 0, 0, 0, 0)


def click_dock(name, button='left', hold=0.06):
    x = x_of(name)
    reveal(x)
    mouse(x, 1742, button, hold)


def keys(*vks):
    for vk in vks:
        u.keybd_event(vk, 0, 1 if vk == 0x5B else 0, 0)
    for vk in reversed(vks):
        u.keybd_event(vk, 0, 2 | (1 if vk == 0x5B else 0), 0)


def check(name, ok, detail=''):
    results.append((name, bool(ok)))
    print('%-4s %-52s %s' % ('PASS' if ok else 'FAIL', name, detail), flush=True)


def shell_panel_open(title_):
    h = u.FindWindowW('Windows.UI.Core.CoreWindow', title_)
    return h if h and u.IsWindowVisible(h) and not cloaked(h) else None


def front(name, h):
    """Put an app in front through the dock (and check it got there)."""
    if fg() != h:
        click_dock(name)
        wait_for(lambda: fg() == h)
    return fg() == h


# ---------------------------------------------------------------- tests
def main():
    log_start = os.path.getsize(LOG)
    pins0 = pins()
    _, apps, _ = state()
    A, B = apps[APP_A]['wins'][0], apps[APP_B]['wins'][0]
    first = fg()
    front(APP_A, A)    # start from a known state: A in front, B behind
    body0 = body_x()
    print('start: foreground', desc(first), '| dock body x', body0, '| pins', pins0, flush=True)

    # 1. switch, minimize, restore
    click_dock(APP_B)
    check('click %s: it comes to the front' % APP_B, wait_for(lambda: fg() == B), desc(fg()))
    zoomed = bool(u.IsZoomed(B))
    click_dock(APP_B)
    mini = wait_for(lambda: u.IsIconic(B))
    time.sleep(0.3)
    check('click it again: it minimizes', mini)
    check('  ...and focus goes to a window, not the dock', fg() and not ours(fg()), desc(fg()))
    click_dock(APP_B)
    check('click it again: it comes back', wait_for(lambda: fg() == B and not u.IsIconic(B)), desc(fg()))
    check('  ...the way it was (maximized=%s)' % zoomed, bool(u.IsZoomed(B)) == zoomed)
    click_dock(APP_A)
    check('click %s: it comes to the front' % APP_A, wait_for(lambda: fg() == A), desc(fg()))

    # 2. Start and Search open, then click an app
    keys(0x5B)
    start_open = wait_for(lambda: shell_panel_open('Search'), 2)
    time.sleep(0.4)
    click_dock(APP_B)
    check('Start open, click %s: it comes to the front' % APP_B, wait_for(lambda: fg() == B), desc(fg()))
    time.sleep(0.3)
    # (the dock re-centres by a few px when the clock's text changes width)
    check('  ...Start closed, dock did not move', start_open and not shell_panel_open('Search')
          and abs(body_x() - body0) <= 12, 'start seen=%s, body x %s' % (bool(start_open), body_x()))
    keys(0x5B, ord('S'))
    srch = wait_for(lambda: shell_panel_open('Search'), 2)
    settle()
    check('Search open: dock slides left', srch and body_x() < body0, 'body x %s -> %s' % (body0, body_x()))
    click_dock(APP_A)
    check('Search open, click %s: it comes to the front' % APP_A, wait_for(lambda: fg() == A), desc(fg()))
    time.sleep(0.3)
    settle()
    check('  ...Search closed, dock back in the middle', not shell_panel_open('Search') and abs(body_x() - body0) <= 12,
          'body x %s' % body_x())

    # 3. drag a pinned icon a little (no reorder): focus returns to the app you were in
    front(APP_A, A)
    settle()
    cx = x_of('Claude')
    reveal(cx)
    u.SetCursorPos(cx, 1742); time.sleep(0.2)
    u.mouse_event(2, 0, 0, 0, 0)
    for dx in range(0, 32, 4):
        u.SetCursorPos(cx + dx, 1742); time.sleep(0.03)
    u.mouse_event(4, 0, 0, 0, 0)
    time.sleep(0.4)
    check('drag an icon a little: focus goes back to %s' % APP_A, fg() == A, desc(fg()))
    check('  ...pin order unchanged', pins() == pins0, str(pins()))

    # 4. launch a pinned app that isn't running (File Explorer)
    front(APP_A, A)
    click_dock('File Explorer')
    ex = wait_for(lambda: cls(fg()) == 'CabinetWClass' and fg(), 6)
    check('click File Explorer (not running): new window in front', ex, desc(fg()))
    if ex:
        u.PostMessageW(ex, 0x10, 0, 0)
        time.sleep(0.8)

    # 5. pressed on an icon, let go on another one: no click, focus stays with your app
    subprocess.Popen(['notepad.exe'])
    np_ = wait_for(lambda: cls(fg()) == 'Notepad' and fg(), 6)
    time.sleep(1.0)
    _, apps_n, _ = state()
    note = next((k for k, v in apps_n.items() if np_ in v['wins']), None)
    front(APP_A, A)
    if note:
        nx = x_of(note)
        reveal(nx)
        u.SetCursorPos(nx, 1742); time.sleep(0.2)
        u.mouse_event(2, 0, 0, 0, 0)
        u.SetCursorPos(nx - 160, 1742); time.sleep(0.15)
        u.mouse_event(4, 0, 0, 0, 0)
        time.sleep(0.4)
        check('press on Notepad, let go elsewhere: focus back to %s' % APP_A, fg() == A, desc(fg()))
    else:
        check('press on Notepad, let go elsewhere: focus back', False, 'Notepad not found on the dock')
    if np_ and u.IsWindow(np_):
        u.PostMessageW(np_, 0x10, 0, 0)
        time.sleep(0.6)

    # 6. preview card click
    front(APP_B, B)
    ax = x_of(APP_A)
    reveal(ax)
    u.SetCursorPos(ax, 1742); time.sleep(0.1); u.SetCursorPos(ax + 1, 1742)
    pv = u.FindWindowW('GlassDockPreview', None)
    shown = wait_for(lambda: u.IsWindowVisible(pv), 2)
    if shown:
        l, t, r, b = rect(pv)
        mouse(l + 14 + 150, t + 14 + 140)
        check('preview: click the window card, it comes forward', wait_for(lambda: fg() == A), desc(fg()))
        check('  ...preview closed', not u.IsWindowVisible(pv))
    else:
        check('preview: shows on hover', False)

    # 7. our Quick Settings panel closes on a quick click outside
    front(APP_A, A)
    panel = u.FindWindowW('GlassDockPanel', None)
    for hold in (0.06, 0.015):
        click_dock('status')
        vis = wait_for(lambda: u.IsWindowVisible(panel), 1.5)
        time.sleep(0.3)
        mouse(x_of('sep1'), 1742, hold=hold)     # a divider on the dock: does nothing itself
        closed = wait_for(lambda: not u.IsWindowVisible(panel), 0.5)
        check('panel: %d ms click outside closes it' % (hold * 1000), vis and closed, 'shown=%s' % bool(vis))
    check('  ...focus still with %s' % APP_A, fg() == A, desc(fg()))

    # 8. ^ hidden icons
    front(APP_A, A)
    click_dock('tray')
    tb = u.FindWindowW('Shell_TrayWnd', None)
    seen_taskbar = 0
    pop = None
    end = time.time() + 2.5
    while time.time() < end and not pop:
        seen_taskbar += bool(u.IsWindowVisible(tb))
        for n in ('TopLevelWindowForOverflowXamlIsland', 'NotifyIconOverflowWindow'):
            h = u.FindWindowW(n, None)
            if h and u.IsWindowVisible(h) and not cloaked(h):
                pop = h
        time.sleep(0.02)
    time.sleep(0.3)
    dock_top = state()[2][1]
    check('^: hidden icons open above the dock', pop and rect(pop)[3] <= dock_top,
          '%s, dock top %d' % (rect(pop), dock_top) if pop else '')
    check('  ...Windows taskbar never shown', seen_taskbar == 0, '%d samples' % seen_taskbar)
    keys(0x1B)
    check('  ...Escape: focus back to %s' % APP_A, wait_for(lambda: fg() == A, 2), desc(fg()))


    # 9. last-app shortcut flips between the two apps
    def hotkey():
        for vk in (0x11, 0x12, 0x10, 0x4C):
            u.keybd_event(vk, 0, 0, 0)
        for vk in (0x4C, 0x10, 0x12, 0x11):
            u.keybd_event(vk, 0, 2, 0)


    front(APP_B, B)
    front(APP_A, A)
    u.SetCursorPos(1440, 700)
    time.sleep(0.3)
    hotkey()
    check('shortcut: jumps to the last app (%s)' % APP_B, wait_for(lambda: fg() == B, 1.5), desc(fg()))
    time.sleep(0.5)
    hotkey()
    check('shortcut again: back to %s' % APP_A, wait_for(lambda: fg() == A, 1.5), desc(fg()))
    time.sleep(0.4)

    # 10. clock: calendar and notifications at the right edge, above the dock, nothing cut off
    click_dock('clock')
    nc = wait_for(lambda: shell_panel_open('Notification Center'), 2)
    time.sleep(0.4)
    r = rect(nc) if nc else None
    dock_top = state()[2][1]
    check('clock: panel at the right edge above the dock', r and r[2] == 2880 and r[1] >= 0 and r[3] <= dock_top,
          '%s, dock top %d' % (r, dock_top))
    keys(0x1B)
    check('  ...Escape: focus back to %s' % APP_A, wait_for(lambda: fg() == A, 2), desc(fg()))

    # 11. right-click menu: Open (File Explorer isn't running), the new window comes forward
    click_dock('File Explorer', 'right')
    time.sleep(0.5)
    keys(0x28)
    keys(0x0D)
    ex = wait_for(lambda: cls(fg()) == 'CabinetWClass' and fg(), 6)
    check('menu > Open: File Explorer opens in front', ex, desc(fg()))
    if ex:
        u.PostMessageW(ex, 0x10, 0, 0)
        time.sleep(0.8)
    check('pins as they were', pins() == pins0, str(pins()))

    # clean up: put the app you started in back in front
    _, apps, _ = state()
    home = next((k for k, v in apps.items() if first in v['wins']), None)
    if home:
        front(home, first)
    u.SetCursorPos(1440, 900)

    with open(LOG, encoding='utf-8') as f:
        f.seek(log_start)
        new = f.read().strip()
    print('\nnew log lines:\n' + (new or '(none)'))
    print('\n%d of %d checks passed' % (sum(ok for _, ok in results), len(results)))


if __name__ == '__main__':
    main()
