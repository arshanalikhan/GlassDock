"""The orange "needs attention" mark: it pulses for a few seconds, then stays steady without redrawing. (Before
2026-12-03 it pulsed until you switched to that window, so one flash from an app you didn't open kept the dock
redrawing 66 times a second, at about 20% of a CPU core.) Uses the dock and a test window for about 25 seconds.

    python -u dev\\flash_test.py
"""
import ctypes, ctypes.wintypes as wt, os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regression_test as rt   # noqa: E402
import stuck_keys_test as sk   # noqa: E402  (its test window)

u = rt.u
k32 = ctypes.WinDLL('kernel32')
k32.OpenProcess.restype = wt.HANDLE
k32.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(ctypes.c_ulonglong)] * 4


class FLASHWINFO(ctypes.Structure):
    _fields_ = [('cbSize', wt.UINT), ('hwnd', wt.HWND), ('dwFlags', wt.DWORD), ('uCount', wt.UINT),
                ('dwTimeout', wt.DWORD)]


def dock_state():
    out = subprocess.run([sys.executable, rt.DOCK, '--state'], capture_output=True, text=True).stdout
    m = re.search(r'animating: (\w+)\s+flashing: (.*)', out)
    return (m.group(1) == 'True', m.group(2).strip()) if m else (None, '')


def dock_cpu():
    """CPU seconds the dock has used so far."""
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(rt.MAIN, ctypes.byref(pid))
    hp = k32.OpenProcess(0x1000, False, pid.value)
    c, e, kt, ut = (ctypes.c_ulonglong() for _ in range(4))
    k32.GetProcessTimes(hp, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut))
    k32.CloseHandle(hp)
    return (kt.value + ut.value) / 1e7


def main():
    logpath = os.path.join(os.environ['TEMP'], 'glassdock-flash.log')
    start_fg = rt.fg()
    pyw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    proc = subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, sk.__file__, '--harness', logpath])
    h = rt.wait_for(lambda: u.FindWindowW(None, sk.TITLE), 5)
    time.sleep(1.2)
    _, apps, _ = rt.state()
    name = next((k for k, v in apps.items() if h in v['wins']), None)
    other = next(k for k, v in apps.items() if v['wins'] and h not in v['wins'])
    rt.check('another app (%s) in front' % other, rt.front(other, apps[other]['wins'][0]), rt.desc(rt.fg()))
    time.sleep(0.5)

    fw = FLASHWINFO(ctypes.sizeof(FLASHWINFO), h, 2, 3, 0)    # FLASHW_TRAY, three flashes
    u.FlashWindowEx(ctypes.byref(fw))
    t0 = time.time()
    time.sleep(0.5)
    anim, flashing = dock_state()
    rt.check('the flash shows on the dock and pulses', anim and name in flashing, 'animating=%s flashing=%s' % (anim, flashing))
    while time.time() - t0 < 15 and dock_state()[0]:
        time.sleep(0.5)
    anim, flashing = dock_state()
    rt.check('then it stops pulsing but stays orange', not anim and name in flashing,
             'after %.1f s: animating=%s flashing=%s' % (time.time() - t0, anim, flashing))
    c0 = dock_cpu()
    time.sleep(4)
    pct = (dock_cpu() - c0) / 4 * 100
    rt.check('the dock is idle meanwhile', pct < 3, '%.1f%% of a CPU core' % pct)
    rt.check('switching to the window clears the orange', rt.front(name, h) and
             rt.wait_for(lambda: dock_state()[1] == '-', 2), 'flashing=%s' % dock_state()[1])

    u.PostMessageW(h, 0x0010, 0, 0)                          # WM_CLOSE
    proc.wait(5)
    if start_fg and u.IsWindow(start_fg):
        _, apps, _ = rt.state()
        back = next((k for k, v in apps.items() if start_fg in v['wins']), None)
        if back:
            rt.front(back, start_fg)
    print('\n%d of %d checks passed' % (sum(ok for _, ok in rt.results), len(rt.results)))


if __name__ == '__main__':
    main()
