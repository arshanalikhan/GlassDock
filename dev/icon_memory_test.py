"""Icons must own the pixels they draw. Loads every Start menu app's icon and a window icon with the dock's own code,
uses memory the way a running program does, and checks that no icon's pixels changed and that drawing each one works.
No windows, nothing on the running system changes. (Before 2026-12-24, icons already in GDI+'s own format, such as
AnyDesk's, went on reading memory that had been freed; that crashed the dock on 2026-12-20.)

    python dev\\icon_memory_test.py [folder with glassdock.py]
"""
import ctypes, os, sys
sys.dont_write_bytecode = True
sys.stdout.reconfigure(encoding='utf-8', errors='replace')
folder = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, folder)
sys.argv = ['test']
import glassdock as g

g.CoInitializeEx(None, 2)
g.gdip_start()
get_pixel = ctypes.WinDLL('gdiplus').GdipBitmapGetPixel
get_pixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]


def pixels(img):
    c, out = ctypes.c_uint(), []
    for y in range(1, img.h, 9):
        for x in range(1, img.w, 9):
            get_pixel(img.bmp, x, y, ctypes.byref(c))
            out.append(c.value)
    return out


icons = []
for name, aid in g.list_start_apps():
    img = g.shell_image('shell:AppsFolder\\' + aid, 79)
    if img:
        icons.append((name, img, pixels(img)))
load_icon = ctypes.windll.user32.LoadIconW
load_icon.argtypes, load_icon.restype = [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p
img = g.hicon_to_img(load_icon(None, 32512), 79)          # Windows' default program icon, as from a window
icons.append(('(a window icon)', img, pixels(img)))
junk = [ctypes.create_string_buffer(b'\xEE' * n, n) for n in (24964, 24965, 16384, 65536) for _ in range(60)]
surface, bad = g.Surface(100, 100), []
for name, img, before in icons:
    try:
        surface.c.image(img, 0, 0, 52.5, 52.5)
        if pixels(img) != before:
            bad.append(name + ': pixels changed')
    except OSError as e:
        bad.append('%s: %s' % (name, e))
print('%d icons checked, %d wrong%s' % (len(icons), len(bad), ''.join('\n  FAIL ' + b for b in bad)))
sys.exit(1 if bad else 0)
