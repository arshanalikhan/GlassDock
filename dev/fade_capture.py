"""Capture the last-app switch while it happens: presses the shortcut, then grabs the screen at a few moments during
the 0.24 s fade, in-process (an external screenshot tool starts too slowly). Saves BMPs to %TEMP%\\glassdock-fade.

    python -u dev\\fade_capture.py
"""
import ctypes, ctypes.wintypes as wt, os, struct, time

u = ctypes.WinDLL('user32')
g = ctypes.WinDLL('gdi32')
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
H = ctypes.c_void_p
u.GetDC.restype = H; u.GetDC.argtypes = [H]
u.ReleaseDC.argtypes = [H, H]
g.CreateCompatibleDC.restype = H; g.CreateCompatibleDC.argtypes = [H]
g.CreateCompatibleBitmap.restype = H; g.CreateCompatibleBitmap.argtypes = [H, ctypes.c_int, ctypes.c_int]
g.SelectObject.restype = H; g.SelectObject.argtypes = [H, H]
g.StretchBlt.argtypes = [H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, H, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, ctypes.c_int, ctypes.c_uint]
g.SetStretchBltMode.argtypes = [H, ctypes.c_int]
g.GetDIBits.argtypes = [H, H, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
g.DeleteObject.argtypes = [H]
g.DeleteDC.argtypes = [H]

SW, SH = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
W, H_ = SW // 3, SH // 3
OUT = os.path.join(os.environ['TEMP'], 'glassdock-fade')
os.makedirs(OUT, exist_ok=True)


def grab():
    """Shrunk copy of the screen as raw 32-bit rows (bottom-up)."""
    scr = u.GetDC(None)
    mem = g.CreateCompatibleDC(scr)
    bmp = g.CreateCompatibleBitmap(scr, W, H_)
    old = g.SelectObject(mem, bmp)
    g.SetStretchBltMode(mem, 3)     # COLORONCOLOR: fast
    g.StretchBlt(mem, 0, 0, W, H_, scr, 0, 0, SW, SH, 0x00CC0020 | 0x40000000)   # SRCCOPY | CAPTUREBLT
    g.SelectObject(mem, old)
    hdr = struct.pack('<IiiHHIIiiII', 40, W, H_, 1, 32, 0, 0, 0, 0, 0, 0)
    bi = ctypes.create_string_buffer(hdr, 44)
    buf = ctypes.create_string_buffer(W * H_ * 4)
    g.GetDIBits(mem, bmp, 0, H_, buf, bi, 0)
    g.DeleteObject(bmp)
    g.DeleteDC(mem)
    u.ReleaseDC(None, scr)
    return buf.raw


def save(raw, path):
    with open(path, 'wb') as f:
        f.write(b'BM' + struct.pack('<IHHI', 54 + len(raw), 0, 0, 54))
        f.write(struct.pack('<IiiHHIIiiII', 40, W, H_, 1, 32, 0, len(raw), 0, 0, 0, 0))
        f.write(raw)


def hotkey():
    for vk in (0x11, 0x12, 0x10, 0x4C):
        u.keybd_event(vk, 0, 0, 0)
    for vk in (0x4C, 0x10, 0x12, 0x11):
        u.keybd_event(vk, 0, 2, 0)


u.SetCursorPos(SW // 2, SH // 3)
shots = [(0.0, grab())]
hotkey()
t0 = time.perf_counter()
for target in (0.03, 0.07, 0.11, 0.16, 0.5):
    while time.perf_counter() - t0 < target:
        pass
    shots.append((time.perf_counter() - t0, grab()))
for i, (t, raw) in enumerate(shots):
    p = os.path.join(OUT, 'fade_%d_%03dms.bmp' % (i, t * 1000))
    save(raw, p)
    print(p)
