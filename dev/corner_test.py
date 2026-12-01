"""Visual check of the dock's rounded glass corners. Puts high-contrast stripes behind the dock, reveals it,
and saves 10x magnified captures of three corners plus an overview to %TEMP%\\glassdock-corners.
Any square blurred patch outside the rounded corner means the blur isn't clipped (see HANDOFF.md, decision 9).

    python dev\\corner_test.py          (dark stripes)
    python dev\\corner_test.py light    (light stripes)
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time, tkinter as tk

user32 = ctypes.WinDLL('user32')
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
user32.GetWindow.restype = wt.HWND
SHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'shot.ps1')
OUT = os.path.join(os.environ.get('TEMP', '.'), 'glassdock-corners')
os.makedirs(OUT, exist_ok=True)
light = len(sys.argv) > 1 and sys.argv[1] == 'light'

dock = user32.FindWindowW('GlassDockMain', None)
body = user32.GetWindow(dock, 4)          # GW_OWNER: the dock's blur window
b = wt.RECT(); user32.GetWindowRect(body, ctypes.byref(b))
root = tk.Tk()
root.overrideredirect(True)
root.geometry('%dx260+%d+%d' % (b.right - b.left + 200, b.left - 100, 1540))
c = tk.Canvas(root, width=b.right - b.left + 200, height=260, highlightthickness=0, bg='#f2f2f2' if light else 'black')
c.pack()
for i in range(0, b.right - b.left + 200, 8):
    c.create_rectangle(i, 0, i + 4, 260, fill='#3a7bd5' if light else 'white', outline='')
root.update()


def pump(sec):
    end = time.time() + sec
    while time.time() < end:
        root.update(); time.sleep(0.02)


old = wt.POINT(); user32.GetCursorPos(ctypes.byref(old))
user32.SetCursorPos((b.left + b.right) // 2, 1799)      # bottom edge reveals the dock
r = wt.RECT()
end = time.time() + 3
while time.time() < end:
    user32.GetWindowRect(dock, ctypes.byref(r))
    user32.GetWindowRect(body, ctypes.byref(b))
    if b.bottom <= 1800 - 10:
        break
    pump(0.05)
pump(0.5)
user32.GetWindowRect(body, ctypes.byref(b))
tag = 'light' if light else 'dark'
for name, x, y in (('topleft', b.left - 12, b.top - 12), ('topright', b.right - 36, b.top - 12),
                   ('bottomleft', b.left - 12, b.bottom - 24)):
    subprocess.run(['pwsh', '-NoProfile', '-File', SHOT, '-X', str(x), '-Y', str(y), '-W', '48', '-H', '36',
                    '-Out', os.path.join(OUT, '%s_%s.png' % (tag, name)), '-Scale', '10'], capture_output=True)
subprocess.run(['pwsh', '-NoProfile', '-File', SHOT, '-X', str(b.left - 60), '-Y', str(b.top - 40), '-W', '600',
                '-H', '150', '-Out', os.path.join(OUT, '%s_overview.png' % tag), '-Scale', '1'], capture_output=True)
user32.SetCursorPos(old.x, old.y)
root.destroy()
print('saved to', OUT)
