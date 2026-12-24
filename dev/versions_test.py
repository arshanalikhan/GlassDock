r"""Checks the dock's features on screen, with small windows of its own, so your apps are left alone. It tests whichever
version is running (Python or Rust), so both can be held to the same list.

    python -u dev\versions_test.py [group ...]     no name: every group, except "switches", which turns Windows light and dark
    python -u dev\versions_test.py menus > menus.txt     the text of every menu, to compare the versions

It uses the real mouse and keyboard for about two minutes. When you touch the mouse, it closes its windows, puts back what it
was changing, waits until you've left the PC alone for 20 seconds and starts that group again.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import time
import winreg

u = ctypes.WinDLL('user32', use_last_error=True)
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
dwm = ctypes.WinDLL('dwmapi')
HWND, HMENU = wt.HWND, wt.HMENU
u.GetForegroundWindow.restype = HWND
u.FindWindowW.restype = HWND
u.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
u.FindWindowExW.restype = HWND
u.FindWindowExW.argtypes = [HWND, HWND, wt.LPCWSTR, wt.LPCWSTR]
u.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wt.RECT)]
u.GetWindowTextW.argtypes = [HWND, wt.LPWSTR, ctypes.c_int]
u.GetClassNameW.argtypes = [HWND, wt.LPWSTR, ctypes.c_int]
for _f in ('IsIconic', 'IsZoomed', 'IsWindowVisible', 'IsWindow'):
    getattr(u, _f).argtypes = [HWND]
u.GetAncestor.restype = HWND
u.GetAncestor.argtypes = [HWND, ctypes.c_uint]
u.ShowWindow.argtypes = [HWND, ctypes.c_int]
u.SetWindowPos.argtypes = [HWND, HWND] + [ctypes.c_int] * 4 + [ctypes.c_uint]
u.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
u.SetWindowLongW.argtypes = [HWND, ctypes.c_int, ctypes.c_long]
u.PostMessageW.argtypes = [HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageTimeoutW.argtypes = [HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint,
                                  ctypes.POINTER(ctypes.c_size_t)]
u.GetSubMenu.restype = HMENU
u.GetSubMenu.argtypes = [HMENU, ctypes.c_int]
u.GetMenuItemCount.argtypes = [HMENU]
u.GetMenuStringW.argtypes = [HMENU, ctypes.c_uint, wt.LPWSTR, ctypes.c_int, ctypes.c_uint]
u.GetMenuState.argtypes = [HMENU, ctypes.c_uint, ctypes.c_uint]
u.GetMenuItemRect.argtypes = [HWND, HMENU, ctypes.c_uint, ctypes.POINTER(wt.RECT)]

HERE = os.path.dirname(os.path.abspath(__file__))
APPDIR = os.path.join(os.environ['APPDATA'], 'GlassDock')
LOG = os.path.join(APPDIR, 'glassdock.log')
CONFIG = os.path.join(APPDIR, 'config.json')
SW, SH = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
WM_APP_STATE = 0x8004
results = []


# ------------------------------------------------------------------------------------------------ looking
def text(h):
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
    return r.left, r.top, r.right, r.bottom


def cloaked(h):
    v = ctypes.c_uint()
    dwm.DwmGetWindowAttribute(HWND(h), 14, ctypes.byref(v), 4)
    return v.value != 0


def fg():
    h = u.GetForegroundWindow()
    return (u.GetAncestor(h, 3) or h) if h else None


def desc(h):
    return '%s [%s]' % (text(h)[:40], cls(h)) if h else 'None'


def dock_window():
    return u.FindWindowW('GlassDockMain', None)


def shown(class_name):
    h = u.FindWindowW(class_name, None)
    return h if h and u.IsWindowVisible(h) else None


def shell_panel(title):
    h = u.FindWindowW('Windows.UI.Core.CoreWindow', title)
    return h if h and u.IsWindowVisible(h) and not cloaked(h) else None


class State:
    """What the dock says about itself."""

    def __init__(self):
        res = ctypes.c_size_t()
        if not u.SendMessageTimeoutW(dock_window(), WM_APP_STATE, 0, 0, 2, 3000, ctypes.byref(res)):
            raise RuntimeError('the dock does not answer')
        with open(os.path.join(APPDIR, 'state.txt'), encoding='utf-8') as f:
            self.text = f.read()
        lines = self.text.splitlines()
        self.buttons = {k: int(v) for k, v in re.findall(r'(\w+)@(\d+)', next(l for l in lines if l.startswith('buttons:')))}
        self.apps, self.names, cur = {}, {}, None
        for line in lines:
            m = re.match(r'^  (\S.*?)\s+pinned=(\S+)\s+key=(.*) x=(\S+)$', line)
            if m:
                # the test windows can all be called "Python" on the dock: go by their id
                name = m.group(3) if m.group(3).startswith('run:glassdock.test.') else m.group(1).strip()
                self.names[name] = m.group(1).strip()
                cur = self.apps[name] = {'x': int(m.group(4)) if m.group(4) != '?' else None, 'wins': [],
                                                       'pinned': m.group(2) == 'True', 'key': m.group(3)}
                continue
            m = re.match(r'^      ([0-9a-f]+)\s', line)
            if m and cur:
                cur['wins'].append(int(m.group(1), 16))
        m = re.search(r'dock (\d+)x(\d+) at \((-?\d+),(-?\d+)\)  hidden-for-fullscreen=(\w+)  autohide-offset=(-?\d+)', self.text)
        self.w, self.h, self.x, self.y = (int(m.group(i)) for i in (1, 2, 3, 4))
        self.fullscreen, self.offset = m.group(5) == 'True', int(m.group(6))
        self.flashing = re.search(r'flashing: (.*)', self.text).group(1)
        self.active = re.search(r'active app: (.*)', self.text).group(1)
        self.volume = re.search(r' volume=(\S+) muted=(\w+)', self.text).groups()


def settings():
    with open(CONFIG, encoding='utf-8') as f:
        return f.read()


def pins():
    return [p.get('name') for p in json.loads(settings())['pins']]


def wait_for(pred, timeout=2.0, step=0.03):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


# ------------------------------------------------------------------------------------------------ the user comes first
class UserIsHere(Exception):
    pass


_mouse = None


def cursor():
    p = wt.POINT()
    u.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def idle_seconds():
    class Info(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint), ('dwTime', ctypes.c_uint)]
    i = Info(8, 0)
    u.GetLastInputInfo(ctypes.byref(i))
    return ((ctypes.windll.kernel32.GetTickCount() - i.dwTime) & 0xFFFFFFFF) / 1000.0


def wait_until_idle(seconds=20):
    told = False
    while idle_seconds() < seconds:
        if not told:
            print('(waiting until the mouse and keyboard have been left alone for %d s)' % seconds, flush=True)
            told = True
        time.sleep(1)


def check_user():
    if _mouse and max(abs(a - b) for a, b in zip(cursor(), _mouse)) > 3:
        raise UserIsHere()


def move(x, y):
    global _mouse
    check_user()
    u.SetCursorPos(int(x), int(y))
    _mouse = cursor()


def press(button='left', up=False):
    check_user()
    down_up = {'left': (2, 4), 'right': (8, 0x10), 'middle': (0x20, 0x40)}[button]
    u.mouse_event(down_up[up], 0, 0, 0, 0)


def click(x, y, button='left', hold=0.05):
    move(x, y)
    time.sleep(0.08)
    move(x + 1, y)
    time.sleep(0.08)
    press(button)
    time.sleep(hold)
    press(button, up=True)


def wheel(x, y, notches):
    move(x, y)
    time.sleep(0.05)
    u.mouse_event(0x800, 0, 0, ctypes.c_uint(120 * notches).value, 0)


def keys(*vks):
    for vk in vks:
        u.keybd_event(vk, 0, 1 if vk == 0x5B else 0, 0)
    for vk in reversed(vks):
        u.keybd_event(vk, 0, 2 | (1 if vk == 0x5B else 0), 0)


# ------------------------------------------------------------------------------------------------ using the dock
def x_of(name):
    s = State()
    return s.apps[name]['x'] if name in s.apps else s.buttons[name]


def raise_dock(x):
    """Push the mouse to the bottom edge at x, so the dock is up, and return the dock's middle height."""
    move(x, SH - 1)
    s = wait_for(lambda: (lambda s: s if s.offset == 0 else None)(State()), 3) or State()
    return s.y + s.h // 2


def click_dock(name, button='left', hold=0.05):
    x = x_of(name)
    y = raise_dock(x)
    click(x_of(name), y, button, hold)


def front(name, h):
    """Bring a test window to the front through the dock."""
    if fg() != h:
        click_dock(name)
        wait_for(lambda: fg() == h)
    return fg() == h


def rest():
    """The mouse out of the way."""
    move(SW // 2, SH // 3)
    time.sleep(0.15)


def check(name, ok, detail=''):
    group.append((name, bool(ok), detail))


# ------------------------------------------------------------------------------------------------ menus
def menu_window(after=None):
    h = u.FindWindowExW(None, after, '#32768', None)
    return h if h and u.IsWindowVisible(h) else None


def menu_handle(w):
    res = ctypes.c_size_t()
    u.SendMessageTimeoutW(w, 0x01E1, 0, 0, 2, 1000, ctypes.byref(res))    # MN_GETHMENU
    return res.value


def menu_items(m):
    """(text, checked, enabled, sub-menu) of every item; a separator is ''."""
    out = []
    for i in range(u.GetMenuItemCount(m)):
        b = ctypes.create_unicode_buffer(300)
        u.GetMenuStringW(m, i, b, 300, 0x400)
        st = u.GetMenuState(m, i, 0x400)
        out.append((b.value, bool(st & 8), not st & 3, u.GetSubMenu(m, i)))
    return out


def open_menu(name, button='right'):
    click_dock(name, button)
    w = wait_for(menu_window, 1.5)
    time.sleep(0.15)
    return w


def pick(*path):
    """Click through an open menu by the items' text (the start of it is enough)."""
    m = menu_handle(menu_window())
    for step in path:
        items = menu_items(m)
        i = next((i for i, it in enumerate(items) if it[0].startswith(step)), None)
        if i is None:
            raise RuntimeError('no "%s" in the menu: %s' % (step, [it[0] for it in items]))
        r = wt.RECT()
        if not u.GetMenuItemRect(None, m, i, ctypes.byref(r)):
            raise RuntimeError('no place on screen for the menu item ' + step)
        click((r.left + r.right) // 2, (r.top + r.bottom) // 2)
        time.sleep(0.35)
        m = items[i][3]


def close_menus():
    for _ in range(4):
        if not menu_window():
            break
        keys(0x1B)
        time.sleep(0.1)


def dump_menu(m, depth=0, skip_apps=True):
    for t, checked, enabled, sub in menu_items(m):
        print('  ' * depth + ('---' if not t and not sub else ('[x] ' if checked else '') + t + ('' if enabled else '  (off)')))
        if sub:
            if skip_apps and t == 'An app':
                subs = menu_items(sub)
                print('  ' * (depth + 1) + '%d letters, %d apps' % (len(subs), sum(len(menu_items(s[3])) for s in subs if s[3])))
            else:
                dump_menu(sub, depth + 1, skip_apps)


# ------------------------------------------------------------------------------------------------ test windows
class TestApp:
    def __init__(self, name, count=1, x=300, y=200, w=700, h=420):
        self.name = 'Dock test ' + name
        self.p = subprocess.Popen([sys.executable, os.path.join(HERE, 'test_windows.py'), 'GlassDock.Test.' + name, self.name]
                                  + [str(v) for v in (count, x, y, w, h)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  creationflags=0x08000000)
        self.wins = [int(v) for v in self.p.stdout.readline().split()]
        self.wins = [u.GetAncestor(h, 2) or h for h in self.wins]

    @property
    def on_dock(self):
        """Its name in State().apps."""
        return next((n for n, a in State().apps.items() if set(self.wins) & set(a['wins'])), None)

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


def set_volume(level, muted):
    """Back to a volume level, with Windows' volume keys (2% each)."""
    if level == 'None':
        return
    if (State().volume[1] == 'True') != muted:
        keys(0xAD)
    for _ in range(60):
        d = float(State().volume[0]) - float(level)
        if abs(d) < 0.011:
            break
        keys(0xAE if d > 0 else 0xAF)
        time.sleep(0.17)                  # (the dock reads the new level 0.06 s after a key it sends, or once a second)


def with_apps(*specs):
    apps = [TestApp(*s) if isinstance(s, tuple) else TestApp(s) for s in specs]
    wait_for(lambda: all(a.on_dock for a in apps), 4)
    time.sleep(0.5)
    return apps


# ------------------------------------------------------------------------------------------------ the checks
def t_click(a, b, c):
    A, B = a.wins[0], b.wins[0]
    an, bn, cn = a.on_dock, b.on_dock, c.on_dock
    check('the test windows are on the dock, two in one group', an and bn and cn and len(State().apps[cn]['wins']) == 2,
          '%s, %s, %s' % (an, bn, cn))
    front(an, A)
    click_dock(bn)
    check('click an app: it comes to the front', wait_for(lambda: fg() == B), desc(fg()))
    check('  ...and is marked as the active app', wait_for(lambda: State().active == State().names[bn]), State().active)
    click_dock(bn)
    check('click it again: it minimizes', wait_for(lambda: u.IsIconic(B)))
    time.sleep(0.3)
    check('  ...and focus goes to a window, not the dock', fg() and not cls(fg()).startswith('GlassDock'), desc(fg()))
    click_dock(bn)
    check('click it again: it comes back', wait_for(lambda: fg() == B and not u.IsIconic(B)), desc(fg()))
    u.ShowWindow(B, 3)
    time.sleep(0.4)
    click_dock(bn)
    wait_for(lambda: u.IsIconic(B))
    time.sleep(0.2)
    click_dock(bn)
    check('a maximized window comes back maximized', wait_for(lambda: fg() == B and u.IsZoomed(B)), desc(fg()))
    u.ShowWindow(B, 9)
    time.sleep(0.4)
    click_dock(cn)
    first = wait_for(lambda: fg() if fg() in c.wins else None)
    click_dock(cn)
    second = wait_for(lambda: fg() if fg() in c.wins and fg() != first else None)
    check('an app with two windows: clicks take turns between them', first and second, '%s, then %s' % (desc(first), desc(second)))
    # pressed on an icon, let go on another one: no click, focus stays with your app
    front(an, A)
    y = raise_dock(x_of(bn))
    move(x_of(bn), y)
    time.sleep(0.15)
    press()
    time.sleep(0.05)
    move(x_of('sep1'), y)
    time.sleep(0.1)
    press(up=True)
    time.sleep(0.4)
    check('press on an icon, let go elsewhere: nothing opens, focus stays', fg() == A, desc(fg()))
    # another app's window stuck on top of it
    front(bn, B)
    u.SetWindowPos(B, HWND(-1), *rect(A)[:2], 700, 420, 0x10)
    time.sleep(0.3)
    click_dock(an)
    wait_for(lambda: fg() == A)
    check('a window stuck always-on-top is freed when it covers the app you click',
          wait_for(lambda: not u.GetWindowLongW(B, -20) & 8, 1.5) and fg() == A, desc(fg()))
    # asking for attention
    class FLASHW(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint), ('hwnd', HWND), ('dwFlags', wt.DWORD), ('uCount', ctypes.c_uint), ('dwTimeout', wt.DWORD)]
    f = FLASHW(ctypes.sizeof(FLASHW), B, 3, 3, 0)
    u.FlashWindowEx(ctypes.byref(f))
    check('an app that wants attention is marked', wait_for(lambda: State().names[bn] in State().flashing, 2), State().flashing)
    click_dock(bn)
    wait_for(lambda: fg() == B)
    check('  ...until you switch to it', wait_for(lambda: State().flashing == '-', 2), State().flashing)


def t_switch(a, b, c):
    """The last-app shortcut."""
    A, B = a.wins[0], b.wins[0]
    front(b.on_dock, B)
    front(a.on_dock, A)
    rest()
    combo = (0x11, 0x12, 0x10, 0x4C)
    keys(*combo)
    check('last-app shortcut: jumps to the app before', wait_for(lambda: fg() == B, 1.5), desc(fg()))
    time.sleep(0.5)
    keys(*combo)
    check('  ...and back', wait_for(lambda: fg() == A, 1.5), desc(fg()))
    time.sleep(0.4)
    check('  ...no picture left over the screen', not any(
        text(h) == 'GlassDock switch' and u.IsWindowVisible(h) for h in all_windows('GlassDockBody')))
    held = [vk for vk in combo if u.GetAsyncKeyState(vk) & 0x8000]
    check('  ...no key left pressed', not held, str(held))


def all_windows(class_name):
    out, h = [], None
    while True:
        h = u.FindWindowExW(None, h, class_name, None)
        if not h:
            return out
        out.append(h)


def t_start(a, b, c):
    """Windows' Start and Search with the dock."""
    A, B = a.wins[0], b.wins[0]
    front(b.on_dock, B)
    x0 = State().x
    click_dock('start')
    opened = wait_for(lambda: shell_panel('Search'), 2)
    time.sleep(0.4)
    check('Start button opens Start', opened)
    click_dock(a.on_dock)
    check('  ...click an app: it comes to the front', wait_for(lambda: fg() == A), desc(fg()))
    time.sleep(0.3)
    check('  ...Start closed, dock in place', not shell_panel('Search') and abs(State().x - x0) <= 14, 'x %d -> %d' % (x0, State().x))
    if 'search' in State().buttons:
        click_dock('search')
        opened = wait_for(lambda: shell_panel('Search'), 2)
        time.sleep(0.9)
        check('Search button opens Search, the dock slides left', opened and State().x < x0 - 20, 'x %d -> %d' % (x0, State().x))
        s = State()
        check('  ...and Search sits beside it', opened and rect(opened)[0] >= s.x + s.w, 'dock ends at %d, Search from %d' % (
            s.x + s.w, rect(opened)[0] if opened else 0))
        click_dock(b.on_dock)
        check('  ...click an app: it comes to the front', wait_for(lambda: fg() == B), desc(fg()))
        time.sleep(1.0)
        check('  ...Search closed, dock back in the middle', not shell_panel('Search') and abs(State().x - x0) <= 14,
              'x %d' % State().x)


def t_drag(a, b, c):
    """Dragging, pinning and unpinning."""
    before = pins()
    A = a.wins[0]
    front(a.on_dock, A)
    names = [n for n, app in State().apps.items() if app['pinned']]
    one, two = names[1], names[2]

    def drag(x1, x2, y2=None):
        y = raise_dock(x1)
        move(x1, y)
        time.sleep(0.15)
        press()
        for i in range(1, 9):
            move(x1 + (x2 - x1) * i / 8, y + ((y2 if y2 is not None else y) - y) * i / 8)
            time.sleep(0.02)
        time.sleep(0.1)
        press(up=True)
        time.sleep(0.4)

    drag(x_of(one), x_of(one) + 30)
    check('drag a pin a little: the order stays', pins() == before, str(pins()))
    check('  ...and focus stays with your app', fg() == A, desc(fg()))
    drag(x_of(one), x_of(two) + 12)
    swapped = pins()
    check('drag a pin past the next: they trade places', swapped.index(one) == before.index(one) + 1, str(swapped))
    drag(x_of(one), x_of(two) - 12)
    check('  ...and back', pins() == before, str(pins()))
    # pin the test app from its menu, then pull it off the dock
    open_menu(a.on_dock)
    pick('Pin to dock')
    time.sleep(0.6)
    check('menu > Pin to dock', len(pins()) == len(before) + 1, str(pins()))
    name = next((n for n, app in State().apps.items() if A in app['wins']), None)
    check('  ...its window stays on the pin', name and State().apps[name]['pinned'], str(name))
    x = x_of(name)
    drag(x, x, State().y - 260)
    check('pull it off the dock: unpinned', pins() == before, str(pins()))
    check('  ...still there while it runs', a.on_dock is not None and not State().apps[a.on_dock]['pinned'], str(a.on_dock))


def t_preview(a, b, c):
    A = a.wins[0]
    front(a.on_dock, A)
    x = x_of(c.on_dock)
    y = raise_dock(x)
    move(x, y)
    time.sleep(0.05)
    move(x + 1, y)
    pv = wait_for(lambda: shown('GlassDockPreview'), 2)
    check('hover an app: its windows show', pv)
    if not pv:
        return
    time.sleep(0.2)
    l, t, r, bt = rect(pv)
    s = State()
    check('  ...above the dock, in the middle of the icon', bt <= s.y and abs((l + r) / 2 - x) < 8, '%s, dock top %d' % ((l, t, r, bt), s.y))
    first = s.apps[c.on_dock]['wins'][0]
    move(l + (r - l) // 4, t + (bt - t) // 2)
    time.sleep(0.15)
    click(l + (r - l) // 4, t + (bt - t) // 2)
    check('click a window there: it comes to the front', wait_for(lambda: fg() == first), desc(fg()))
    check('  ...and the preview closes', wait_for(lambda: not shown('GlassDockPreview'), 1))
    # the close button of the first card
    front(a.on_dock, A)
    y = raise_dock(x)
    move(x, y)
    time.sleep(0.05)
    move(x + 1, y)
    pv = wait_for(lambda: shown('GlassDockPreview'), 2)
    time.sleep(0.2)
    k = s.h / 50.0                                       # the display scale (the dock is icon size + 20 high)
    first = State().apps[c.on_dock]['wins'][0]
    l, t, r, bt = rect(pv)
    middle = (l + r) // 2
    move(middle - 24 * k, t + 22 * k)
    time.sleep(0.1)
    click(middle - 24 * k, t + 22 * k)
    check('the X on a preview closes that window', wait_for(lambda: not u.IsWindowVisible(first), 2), desc(first))
    u.ShowWindow(first, 8)
    rest()
    check('previews go away with the mouse', wait_for(lambda: not shown('GlassDockPreview'), 2))


def t_panel(a, b, c):
    """Quick Settings."""
    A = a.wins[0]
    front(a.on_dock, A)
    s = State()
    k = s.h / 50.0
    for hold in (0.06, 0.015):
        click_dock('status')
        vis = wait_for(lambda: shown('GlassDockPanel'), 1.5)
        time.sleep(0.25)
        click(x_of('sep1'), s.y + s.h // 2 if State().offset else State().y + s.h // 2, hold=hold)
        check('Quick Settings opens; a %d ms click outside closes it' % (hold * 1000),
              vis and wait_for(lambda: not shown('GlassDockPanel'), 0.6))
    check('  ...focus still with your app', fg() == A, desc(fg()))
    click_dock('status')
    p = wait_for(lambda: shown('GlassDockPanel'), 1.5)
    if not p:
        return
    time.sleep(0.3)
    l, t, r, bt = rect(p)
    vol0 = State().volume
    row = t + (16 + 3 * 66 + 2 * 10 + 18 + 18) * k       # the brightness row; volume is 46 below
    track = (l + 58 * k, r - 66 * k)
    if vol0[0] != 'None':
        x = track[0] + (track[1] - track[0]) * 0.30
        move(x, row + 46 * k)
        press()
        move(x + 2, row + 46 * k)
        time.sleep(0.05)
        press(up=True)
        v = wait_for(lambda: abs(float(State().volume[0]) - 0.30) < 0.03, 1)
        check('volume slider: the speaker follows', v, 'volume %s' % State().volume[0])
        click(l + 32 * k, row + 46 * k)
        check('  ...its icon mutes', wait_for(lambda: State().volume[1] == 'True', 1), str(State().volume))
        click(l + 32 * k, row + 46 * k)
        check('  ...and unmutes', wait_for(lambda: State().volume[1] == 'False', 1), str(State().volume))
        x = track[0] + (track[1] - track[0]) * float(vol0[0])
        move(x, row + 46 * k)
        press()
        time.sleep(0.05)
        press(up=True)
        wait_for(lambda: abs(float(State().volume[0]) - float(vol0[0])) < 0.02, 1)
        wheel(x, row + 46 * k, 1)
        check('  ...the wheel turns it up', wait_for(lambda: float(State().volume[0]) > float(vol0[0]) + 0.005, 1),
              '%s -> %s' % (vol0[0], State().volume[0]))
        wheel(x, row + 46 * k, -1)
        if vol0[1] == 'True':
            click(l + 32 * k, row + 46 * k)
    keep = (l + (16 + 1.5 * (352 - 52) / 3 + 10) * k, t + (16 + 2 * 76 + 33) * k)
    size = os.path.getsize(LOG)
    click(*keep)
    time.sleep(0.2)
    click(*keep)
    time.sleep(0.2)
    with open(LOG, encoding='utf-8') as f:
        f.seek(size)
        new = f.read()
    check('Keep awake switches on and off, the panel stays open', 'keep awake on' in new and 'keep awake off' in new
          and shown('GlassDockPanel'), new.strip().replace('\n', ' | '))
    click(x_of('sep1'), State().y + s.h // 2)
    wait_for(lambda: not shown('GlassDockPanel'), 1)
    # the wheel over the status icons
    if vol0[0] != 'None':
        x = x_of('status') + 90
        y = raise_dock(x)
        wheel(x, y, 1)
        check('the wheel over the status icons changes the volume', wait_for(
            lambda: float(State().volume[0]) > float(vol0[0]) + 0.005, 1.5), '%s -> %s' % (vol0[0], State().volume[0]))
        wheel(x, y, -1)
        rest()
        time.sleep(2.5)       # Windows' own volume pop-up covers part of the dock meanwhile


def t_lists(a, b, c):
    """The Wi-Fi and Bluetooth lists in Quick Settings. It never joins, leaves or switches anything."""
    A = a.wins[0]
    front(a.on_dock, A)
    k = State().h / 50.0

    def info():
        m = re.search(r"^list: (\S+) rows=(\d+) asks=\[(.*?)\] typed=(\S+) radios=(.*)$", State().text, re.M)
        return m.group(1), int(m.group(2)), [int(i) for i in m.group(3).split(', ') if i], m.group(4), m.group(5)
    click_dock('status')
    p = wait_for(lambda: shown('GlassDockPanel'), 1.5)
    time.sleep(0.5)
    l, t, r, bt = rect(p)
    if "'wifi': True" not in info()[4]:
        return check('(Wi-Fi is off or missing: its list was not tested)', True)
    click(l + 66 * k, t + 60 * k)
    check('click Wi-Fi: a list drops down with the networks around you', wait_for(lambda: info()[0] == 'wifi' and info()[1], 5), str(info()))
    time.sleep(3)                                                    # until it has looked around
    if 'net=wifi' in State().text:
        click(l + 120 * k, t + (88 + 44 + 19) * k)
        time.sleep(0.8)
        check('  ...a click on the network you are on changes nothing', 'net=wifi' in State().text and info()[3] == 'None', str(info()))
    row = next((i for i in info()[2] if i < 5), None)
    if row is not None:
        click(l + 120 * k, t + (88 + 44 + 19 + 38 * row) * k)
        check('  ...a new network asks for its password, and the keyboard goes there', wait_for(lambda: info()[3] == '0' and fg() != A, 1),
              '%s, %s' % (info(), desc(fg())))
        keys(0x58)
        keys(0x59)
        check('  ...typing works', wait_for(lambda: info()[3] == '2', 1), str(info()))
        keys(0x08)
        check('  ...and Backspace', wait_for(lambda: info()[3] == '1', 1), str(info()))
        keys(0x1B)
        check('  ...Escape: the box closes, the keyboard goes back to your app', wait_for(lambda: info()[3] == 'None' and fg() == A, 1), desc(fg()))
    click(l + 200 * k, bt - 26 * k)
    check('a click elsewhere closes the list, not the panel', wait_for(lambda: info()[0] == '-', 1) and shown('GlassDockPanel'), str(info()))
    if "'bt': True" in info()[4]:
        click(l + 176 * k, t + 60 * k)
        check('click Bluetooth: a list drops down', wait_for(lambda: info()[0] == 'bt', 2), str(info()))
    click(x_of('sep1'), State().y + State().h // 2)
    check('a click outside closes everything', wait_for(lambda: not shown('GlassDockPanel') and info()[0] == '-', 1), str(info()))
    check('  ...focus still with your app', fg() == A, desc(fg()))


def t_windows(a, b, c):
    """Windows' own panels, opened from the dock."""
    A = a.wins[0]
    front(a.on_dock, A)
    click_dock('tray')
    bar = u.FindWindowW('Shell_TrayWnd', None)
    seen, pop, end = 0, None, time.time() + 2.5
    while time.time() < end and not pop:
        seen += bool(u.IsWindowVisible(bar))
        for n in ('TopLevelWindowForOverflowXamlIsland', 'NotifyIconOverflowWindow'):
            h = shown(n)
            if h and not cloaked(h):
                pop = h
        time.sleep(0.02)
    time.sleep(0.3)
    top = State().y
    check('^ opens the hidden icons, above the dock', pop and rect(pop)[3] <= top, '%s, dock top %d' % (rect(pop) if pop else None, top))
    check('  ...the Windows taskbar never shows', seen == 0, 'seen %d times' % seen)
    keys(0x1B)
    check('  ...Escape: focus back to your app', wait_for(lambda: fg() == A, 2), desc(fg()))
    click_dock('clock')
    nc = wait_for(lambda: shell_panel('Notification Center'), 2)
    time.sleep(0.5)
    r = rect(nc) if nc else (0, 0, 0, 0)
    top = State().y
    check('the clock opens the calendar at the right edge, above the dock', nc and r[2] == SW and r[1] >= 0 and r[3] <= top,
          '%s, dock top %d' % (r, top))
    keys(0x1B)
    check('  ...Escape: focus back to your app', wait_for(lambda: fg() == A, 2), desc(fg()))
    time.sleep(0.3)
    bar_seen = u.IsWindowVisible(bar)
    check('  ...the Windows taskbar stays hidden', not bar_seen)


def t_hide(a, b, c):
    """Auto-hide and full screen."""
    A = a.wins[0]
    front(a.on_dock, A)
    rest()
    check('the dock stays while nothing needs its space', wait_for(lambda: State().offset == 0, 2), 'offset %d' % State().offset)
    u.ShowWindow(A, 3)
    away = wait_for(lambda: State().offset > 80, 3)
    check('maximize a window: the dock slides away', away, 'offset %d' % State().offset)
    move(SW // 2, SH - 1)
    check('mouse to the bottom edge: it comes up', wait_for(lambda: State().offset == 0, 2), 'offset %d' % State().offset)
    rest()
    check('  ...and goes again', wait_for(lambda: State().offset > 80, 3), 'offset %d' % State().offset)
    u.ShowWindow(A, 9)
    check('restore the window: it stays up', wait_for(lambda: State().offset == 0, 3), 'offset %d' % State().offset)
    # a borderless window over the whole screen, like a video
    style, place = u.GetWindowLongW(A, -16), rect(A)
    u.SetWindowLongW(A, -16, ctypes.c_long(style & ~0x00CF0000).value)
    u.SetWindowPos(A, None, 0, 0, SW, SH, 0x24)
    check('a full-screen app: the dock is gone', wait_for(lambda: State().fullscreen and not u.IsWindowVisible(dock_window()), 3))
    u.SetWindowLongW(A, -16, style)
    u.SetWindowPos(A, None, place[0], place[1], place[2] - place[0], place[3] - place[1], 0x24)
    check('  ...and back afterwards', wait_for(lambda: not State().fullscreen and u.IsWindowVisible(dock_window()), 4))


def t_menu(a, b, c):
    """Menus that do something."""
    A = a.wins[0]
    cn = c.on_dock
    front(a.on_dock, A)
    want = next(h for h in c.wins if h != State().apps[cn]['wins'][0])
    title = text(want)
    open_menu(cn)
    pick(title)
    check('an app\'s menu lists its windows; picking one brings it forward', wait_for(lambda: fg() == want), desc(fg()))
    front(a.on_dock, A)
    s = State()
    open_menu('settings', 'left')
    check('the gear opens the dock\'s menu', menu_window())
    pick('Buttons', 'Date under the time')
    time.sleep(0.4)
    check('menu > Buttons > Date: the clock gets narrower', State().w < s.w, '%d -> %d' % (s.w, State().w))
    check('  ...focus back to your app', wait_for(lambda: fg() == A, 1), desc(fg()))
    open_menu('settings', 'left')
    pick('Buttons', 'Date under the time')
    time.sleep(0.4)
    check('  ...and back', abs(State().w - s.w) <= 12, '%d, was %d' % (State().w, s.w))
    icons = State().h
    open_menu('sep2')
    pick('Icon size', 'Large')
    time.sleep(0.5)
    check('menu > Icon size > Large: the dock grows', State().h > icons, '%d -> %d' % (icons, State().h))
    open_menu('sep2')
    pick('Icon size', 'Medium')
    time.sleep(0.5)
    check('  ...and back', State().h == icons, str(State().h))
    open_menu(cn)
    pick('Close all windows')
    check('menu > Close all windows', wait_for(lambda: not any(u.IsWindowVisible(h) for h in c.wins), 2))
    for h in c.wins:
        u.ShowWindow(h, 8)
    time.sleep(0.5)


def t_launch(a, b, c):
    """Opening an app: a second File Explorer window, closed again afterwards."""
    A = a.wins[0]
    front(a.on_dock, A)
    old = {h for h in all_windows('CabinetWClass') if u.IsWindowVisible(h)}      # (Windows keeps a hidden one ready)
    open_menu('File Explorer')
    pick('New window' if State().apps['File Explorer']['wins'] else 'Open')
    new = wait_for(lambda: next((h for h in all_windows('CabinetWClass') if h not in old and u.IsWindowVisible(h)), None), 6)
    check('menu > New window: File Explorer opens in front', new and wait_for(lambda: fg() == new, 3), desc(fg()))
    if new:
        u.PostMessageW(new, 0x10, 0, 0)
        wait_for(lambda: not u.IsWindow(new), 3)


def t_switches(a, b, c):
    """Dark mode and the microphone in Quick Settings: each off and on again."""
    front(a.on_dock, a.wins[0])
    s = State()
    k = s.h / 50.0

    def dark():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            return not winreg.QueryValueEx(key, 'AppsUseLightTheme')[0]

    def tile(col, row):
        p = shown('GlassDockPanel') or (click_dock('status'), wait_for(lambda: shown('GlassDockPanel'), 1.5))[1]
        l, t, _, _ = rect(p)
        click(l + (66 + 110 * col) * k, t + (49 + 76 * row) * k)

    before = dark()
    tile(2, 1)
    check('Dark mode switches Windows', wait_for(lambda: dark() != before, 2))
    time.sleep(2)
    check('  ...the panel stays open', shown('GlassDockPanel'))
    tile(2, 1)
    check('  ...and back', wait_for(lambda: dark() == before, 2))
    time.sleep(2)
    size = os.path.getsize(LOG)
    tile(0, 2)
    time.sleep(0.4)
    tile(0, 2)
    time.sleep(0.4)
    with open(LOG, encoding='utf-8') as f:
        f.seek(size)
        new = [l.split(' ', 2)[2] for l in f.read().splitlines() if 'microphone' in l]
    check('Microphone: muted and on again', sorted(new) == ['microphone muted (Quick Settings)', 'microphone on (Quick Settings)'], str(new))
    click(x_of('sep1'), State().y + s.h // 2)


GROUPS = {'click': t_click, 'switch': t_switch, 'start': t_start, 'drag': t_drag, 'preview': t_preview, 'panel': t_panel,
          'lists': t_lists,
          'windows': t_windows, 'hide': t_hide, 'menu': t_menu, 'launch': t_launch, 'switches': t_switches}


def menus():
    """Print every menu, for comparing the versions."""
    for name, button in (('settings', 'left'), ('status', 'right'), ('clock', 'right'), ('File Explorer', 'right')):
        w = open_menu(name, button)
        print('== ' + name)
        dump_menu(menu_handle(w))
        close_menus()
        time.sleep(0.2)
    rest()


def main():
    global group, _mouse
    sys.stdout.reconfigure(encoding='utf-8')
    if not dock_window():
        sys.exit('No dock is running.')
    names = sys.argv[1:] or [g for g in GROUPS if g != 'switches']
    log_start, pins0 = os.path.getsize(LOG), pins()
    wait_until_idle()
    if names == ['menus']:
        return menus()
    print(State().text.splitlines()[0], flush=True)
    first = fg()
    windows = ('A', 1, 300, 200), ('B', 1, 1500, 260), ('C', 2, 900, 640)
    apps = with_apps(*windows)
    try:
        for name in names:
            for attempt in range(4):
                group = []
                _mouse = None
                t0 = time.time()
                saved, volume = settings(), State().volume
                try:
                    GROUPS[name](*apps)
                    rest()
                    break
                except UserIsHere:
                    u.mouse_event(4, 0, 0, 0, 0)
                    close_menus()
                    for a in apps:
                        a.close()
                    if json.loads(settings()) != json.loads(saved):
                        with open(CONFIG, 'w', encoding='utf-8') as f:
                            f.write(saved)
                    if State().volume != volume:
                        set_volume(volume[0], volume[1] == 'True')
                    print('(you moved the mouse: "%s" starts again when you are done)' % name, flush=True)
                    time.sleep(2)
                    wait_until_idle()
                    first = fg()
                    apps = with_apps(*windows)
                except Exception as e:
                    close_menus()
                    check('the "%s" checks ran to the end' % name, False, '%s: %s' % (type(e).__name__, e))
                    break
            else:
                group = [('"%s" was not finished: the mouse was in use' % name, False, '')]
            print('-- %s (%.0f s)' % (name, time.time() - t0))
            for n, ok, detail in group:
                print('%s %-74s %s' % ('PASS' if ok else 'FAIL', n, detail if not ok else ''), flush=True)
            results.extend(group)
        check_pins = pins() == pins0
        print('%s pins as they were' % ('PASS' if check_pins else 'FAIL'))
    finally:
        for a in apps:
            a.close()
        if first and u.IsWindow(first):
            time.sleep(0.3)
            keys(0x12)      # lets this script bring a window forward
            u.SetForegroundWindow(first)
    with open(LOG, encoding='utf-8') as f:
        f.seek(log_start)
        new = [l for l in f.read().splitlines() if '[debug]' not in l]
    print('\nnew log lines:\n' + ('\n'.join(new) or '(none)'))
    print('\n%d of %d checks passed' % (sum(r[1] for r in results), len(results)))


if __name__ == '__main__':
    main()
