"""End-to-end check that a maximized window comes back maximized after minimizing and restoring it
from the dock. Creates its own test window; uses the real mouse for about 6 seconds.

    python dev\\restore_test.py

Screen geometry below assumes this laptop (2880x1800 at 175%, icon size 30): dock body starts 35 px
inside the dock window, apps start 187 px into the body, 77 px per app, the shown dock's top is y=1594.
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time, tkinter as tk

user32 = ctypes.WinDLL('user32')
kernel32 = ctypes.WinDLL('kernel32')
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
DOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'glassdock.py')
TITLE = 'GlassDock restore test'

root = tk.Tk()
root.title(TITLE)
root.geometry('640x420+300+200')
root.update()
hw = int(root.wm_frame(), 16)


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        root.update()
        time.sleep(0.02)


root.state('zoomed')
pump(0.3)
fgw = user32.GetForegroundWindow()
if fgw != hw:   # no Alt-key trick here: Alt alone opens Tk's window menu and blocks root.update()
    t_fg, t_me = user32.GetWindowThreadProcessId(fgw, None), kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(t_me, t_fg, True); user32.SetForegroundWindow(hw); user32.AttachThreadInput(t_me, t_fg, False)
pump(2.5)
print('start: maximized=%s minimized=%s' % (bool(user32.IsZoomed(hw)), bool(user32.IsIconic(hw))))

out = subprocess.run([sys.executable, DOCK, '--state'], capture_output=True, text=True).stdout.splitlines()
slot, k = None, -1
for line in out:
    if line.startswith('  ') and not line.startswith('      ') and 'pinned=' in line:
        k += 1
    elif line.startswith('      ') and TITLE in line:
        slot = k
if slot is None:
    print('test window not found on the dock'); root.destroy(); sys.exit(1)
print('dock slot of test window:', slot)

dock = user32.FindWindowW('GlassDockMain', None)
r = wt.RECT(); user32.GetWindowRect(dock, ctypes.byref(r))
x = int(r.left + 35 + 187 + 77 * slot + 38)
old = wt.POINT(); user32.GetCursorPos(ctypes.byref(old))


def dock_top():
    rr = wt.RECT(); user32.GetWindowRect(dock, ctypes.byref(rr))
    return rr.top


def click_when_up():
    user32.SetCursorPos(x, 1799)                    # bottom edge: the dock slides up
    end = time.time() + 3
    while dock_top() != 1594 and time.time() < end:
        pump(0.05)
    user32.SetCursorPos(x, 1742); pump(0.1)
    user32.SetCursorPos(x + 1, 1742); pump(0.2)
    user32.mouse_event(0x2, 0, 0, 0, 0); pump(0.05); user32.mouse_event(0x4, 0, 0, 0, 0)


for attempt in range(2):
    click_when_up(); pump(1.2)
    if user32.IsIconic(hw):
        break
print('after minimize click: minimized=%s' % bool(user32.IsIconic(hw)))
click_when_up(); pump(1.6)
ok = user32.IsZoomed(hw) and not user32.IsIconic(hw)
print('after restore click: maximized=%s minimized=%s -> %s' % (bool(user32.IsZoomed(hw)), bool(user32.IsIconic(hw)),
                                                               'PASS' if ok else 'FAIL'))
user32.SetCursorPos(old.x, old.y)
root.destroy()
