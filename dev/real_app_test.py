"""Check a real app through the dock: if it's minimized but remembers being maximized, restore it from
the dock (it must come back maximized), then minimize it again so nothing changes. Finally bring BACK forward.

    python dev\\real_app_test.py "Gemini" "Claude"

Names are the app names shown by `python glassdock.py --state`. Geometry assumes this laptop (see restore_test.py).
Note: after a window minimizes, Windows activates the next window. If that's BACK, clicking BACK on the dock would
minimize it (correct dock behaviour), so BACK is only clicked when it isn't already in front.
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time

user32 = ctypes.WinDLL('user32')
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
DOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'glassdock.py')
APP, BACK = sys.argv[1], sys.argv[2]

out = subprocess.run([sys.executable, DOCK, '--state'], capture_output=True, text=True).stdout.splitlines()
slots, wins, k = {}, {}, -1
for line in out:
    if line.startswith('  ') and not line.startswith('      ') and 'pinned=' in line:
        k += 1
        slots[line.split(' pinned=')[0].strip()] = k
    elif line.startswith('      ') and k >= 0:
        wins.setdefault(k, []).append(int(line.split()[0], 16))
hw = wins[slots[APP]][0]
back_hw = wins.get(slots[BACK], [None])[0]


class WP(ctypes.Structure):
    _fields_ = [('length', wt.UINT), ('flags', wt.UINT), ('showCmd', wt.UINT), ('a', wt.POINT), ('b', wt.POINT),
                ('rc', wt.RECT)]


wp = WP(); wp.length = ctypes.sizeof(WP); user32.GetWindowPlacement(hw, ctypes.byref(wp))
print('%s: minimized=%s remembers-maximized=%s' % (APP, bool(user32.IsIconic(hw)), bool(wp.flags & 2)))
if not (user32.IsIconic(hw) and wp.flags & 2):
    print('needs a minimized window that was maximized; nothing to do')
    sys.exit(0)
dock = user32.FindWindowW('GlassDockMain', None)
old = wt.POINT(); user32.GetCursorPos(ctypes.byref(old))


def click(slot):
    r = wt.RECT(); user32.GetWindowRect(dock, ctypes.byref(r))
    x = int(r.left + 35 + 187 + 77 * slot + 38)
    user32.SetCursorPos(x, 1799)
    end = time.time() + 3
    while time.time() < end:
        user32.GetWindowRect(dock, ctypes.byref(r))
        if r.top == 1594:
            break
        time.sleep(0.05)
    user32.SetCursorPos(x, 1742); time.sleep(0.1); user32.SetCursorPos(x + 1, 1742); time.sleep(0.2)
    user32.mouse_event(0x2, 0, 0, 0, 0); time.sleep(0.05); user32.mouse_event(0x4, 0, 0, 0, 0)
    time.sleep(1.2)


click(slots[APP])
ok = user32.IsZoomed(hw) and not user32.IsIconic(hw)
print('after restore click: maximized=%s -> %s' % (bool(user32.IsZoomed(hw)), 'PASS' if ok else 'FAIL'))
click(slots[APP])
print('minimized again: %s' % bool(user32.IsIconic(hw)))
if back_hw and user32.GetForegroundWindow() != back_hw:
    click(slots[BACK])
user32.SetCursorPos(old.x, old.y)
