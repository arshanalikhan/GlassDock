"""Stuck-modifier check for the last-app shortcut (the four-finger swipe sends Ctrl+Alt+Shift+L).

The dock must switch only once Ctrl, Alt and Shift are up, so their key-ups reach the app you're leaving. If it
switches earlier, those key-ups go to the next app, and the app you left has the keys pressed but never released.
Windows still corrects GetKeyState there (checked below by scrolling), but an app that follows keys through its key
messages doesn't. The dock also must not press keys of its own to get permission to switch (it used to press the
right Alt key, which the English (India) layout turns into Ctrl+Alt).

This opens a small test window that records the key messages it gets and which modifiers it thinks are down,
makes it the app in front, sends the shortcut (with the keys held for a moment, as a gesture does), comes back
to the window through the dock, and scrolls over it. Uses the real mouse and keyboard for about 30 seconds,
with the dock running.

    python -u dev\\stuck_keys_test.py
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time

TITLE = 'GlassDock stuck-key test'


def harness(logpath):
    """The test window: logs the modifiers its own thread sees (GetKeyState), as an app would."""
    u = ctypes.WinDLL('user32', use_last_error=True)
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [('style', ctypes.c_uint), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                    ('cbWndExtra', ctypes.c_int), ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                    ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH), ('lpszMenuName', wt.LPCWSTR),
                    ('lpszClassName', wt.LPCWSTR)]

    u.DefWindowProcW.restype = LRESULT
    u.DefWindowProcW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
    u.CreateWindowExW.restype = wt.HWND
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    u.GetKeyState.restype = ctypes.c_short
    u.GetAsyncKeyState.restype = ctypes.c_short
    u.GetForegroundWindow.restype = wt.HWND
    u.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, ctypes.c_uint, ctypes.c_void_p]
    u.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, ctypes.c_uint, ctypes.c_uint]
    u.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]

    out = open(logpath, 'a', encoding='utf-8', buffering=1)
    t0 = time.time()
    mods = (('Shift', 0x10), ('Ctrl', 0x11), ('Alt', 0x12))

    def held(get):
        return '+'.join(n for n, vk in mods if get(vk) & 0x8000) or 'none'

    def log(*parts):
        out.write('%.3f %s\n' % (time.time() - t0, ' '.join(str(p) for p in parts)))

    names = {0x100: 'keydown', 0x101: 'keyup', 0x104: 'syskeydown', 0x105: 'syskeyup'}
    last = [None]

    def proc(h, msg, wp, lp):
        if msg in names:
            log('key', names[msg], '%#x' % wp)
        elif msg == 0x020A:                      # WM_MOUSEWHEEL
            log('wheel', 'held=%s' % held(u.GetKeyState), 'wparam-shift=%d' % bool(wp & 4),
                'in-front=%d' % (u.GetForegroundWindow() == h))
            return 0
        elif msg == 0x0006:                      # WM_ACTIVATE
            log('activate' if wp & 0xFFFF else 'deactivate', 'held=%s' % held(u.GetKeyState))
        elif msg == 0x0113:                      # WM_TIMER
            s = held(u.GetKeyState)
            if s != last[0]:
                last[0] = s
                log('state', 'held=%s' % s, 'really-held=%s' % held(u.GetAsyncKeyState))
            return 0
        elif msg == 0x0002:                      # WM_DESTROY
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(h, msg, wp, lp)

    wndproc = WNDPROC(proc)
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = ctypes.WinDLL('kernel32').GetModuleHandleW(None)
    wc.hbrBackground = 6                         # COLOR_WINDOW + 1
    wc.lpszClassName = 'GlassDockStuckKeyTest'
    u.RegisterClassW(ctypes.byref(wc))
    # WS_OVERLAPPEDWINDOW | WS_VISIBLE, and topmost, so it stays visible (and scrollable) behind other apps
    h = u.CreateWindowExW(0x8, wc.lpszClassName, TITLE, 0x00CF0000 | 0x10000000, 300, 300, 900, 600,
                          None, None, wc.hInstance, None)
    u.SetTimer(h, 1, 25, None)
    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import regression_test as rt   # noqa: E402  (its helpers; importing runs nothing)
    u = rt.u
    logpath = os.path.join(os.environ['TEMP'], 'glassdock-stuck-keys.log')
    open(logpath, 'w').close()
    start_fg = rt.fg()
    pyw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    proc = subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, os.path.abspath(__file__),
                             '--harness', logpath])
    h = rt.wait_for(lambda: u.FindWindowW(None, TITLE), 5)
    if not h:
        print('test window did not open')
        return 1
    time.sleep(1.2)                               # let the dock pick it up
    _, apps, _ = rt.state()
    name = next((k for k, v in apps.items() if h in v['wins']), None)
    print('test window on the dock as', name)

    def lines():
        with open(logpath, encoding='utf-8') as f:
            return f.read().splitlines()

    def wheel():
        l, t, r, b = rt.rect(h)
        u.SetCursorPos((l + r) // 2, (t + b) // 2)
        time.sleep(0.2)
        u.mouse_event(0x0800, 0, 0, -120, 0)       # MOUSEEVENTF_WHEEL, one notch down
        time.sleep(0.3)

    def shortcut(hold):
        for vk in (0x11, 0x12, 0x10, 0x4C):        # Ctrl, Alt, Shift, L down
            u.keybd_event(vk, 0, 0, 0)
        time.sleep(hold)
        for vk in (0x4C, 0x10, 0x12, 0x11):
            u.keybd_event(vk, 0, 2, 0)

    for hold in (0.3, 0.0):
        print('\n--- shortcut with the keys held %.1f s' % hold)
        rt.check('test window in front', rt.front(name, h), rt.desc(rt.fg()))
        time.sleep(0.4)
        mark = len(lines())
        shortcut(hold)
        time.sleep(0.8)
        rt.check('shortcut switched away from it', rt.fg() != h, rt.desc(rt.fg()))
        wheel()                                    # scroll over it while it's in the background
        rt.check('back to it through the dock', rt.front(name, h), rt.desc(rt.fg()))
        time.sleep(0.4)
        wheel()
        new = lines()[mark:]
        for line in new:
            print('   ', line)
        # key messages it got before it was brought back: [kind, virtual key]
        away = new[:next((i for i, l in enumerate(new) if ' activate ' in l), len(new))]
        got = [l.split()[2:4] for l in away if ' key ' in l]
        downs = {vk: sum(1 for k, v in got if v == vk and k.endswith('keydown')) for vk in ('0x10', '0x11', '0x12')}
        half = [vk for vk in downs if downs[vk] and next(k for k, v in reversed(got) if v == vk).endswith('keydown')]
        rt.check('the window it left got the key-ups too', not half, 'pressed but never released: %s' % (half or 'none'))
        rt.check('the dock pressed no keys of its own', all(n <= 1 for n in downs.values()),
                 'key-downs per key (Shift, Ctrl, Alt): %s' % list(downs.values()))
        wheels = [l.split(' wheel ', 1)[1] for l in new if ' wheel ' in l] + ['(none)', '(none)']
        rt.check('scroll while it is behind: no keys held', 'held=none' in wheels[0], wheels[0])
        rt.check('scroll once it is back in front: no keys held', 'held=none' in wheels[1], wheels[1])
    u.PostMessageW(h, 0x0010, 0, 0)                # WM_CLOSE
    proc.wait(5)
    if start_fg and u.IsWindow(start_fg):
        _, apps, _ = rt.state()
        back = next((k for k, v in apps.items() if start_fg in v['wins']), None)
        if back:
            rt.front(back, start_fg)
    print('\n%d of %d checks passed' % (sum(ok for _, ok in rt.results), len(rt.results)))
    return 0


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--harness':
        harness(sys.argv[2])
    else:
        sys.exit(main())
