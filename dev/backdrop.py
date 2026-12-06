"""A plain gradient backdrop over the whole screen, just under the dock, for README screenshots: no desktop icons,
files or windows show behind the glass. It doesn't take focus. Closes by itself after N seconds (default 120).

    pythonw dev\\backdrop.py [seconds]
"""
import ctypes, ctypes.wintypes as wt, sys, time

u = ctypes.WinDLL('user32')
g = ctypes.WinDLL('gdi32')
m = ctypes.WinDLL('msimg32')
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM)
u.DefWindowProcW.restype = LRESULT
u.DefWindowProcW.argtypes = [wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM]
u.CreateWindowExW.restype = wt.HWND
u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + \
                             [wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
u.BeginPaint.restype = wt.HDC
u.FindWindowW.restype = wt.HWND


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', ctypes.c_uint), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                ('hCursor', wt.HANDLE), ('hbrBackground', wt.HBRUSH), ('lpszMenuName', wt.LPCWSTR),
                ('lpszClassName', wt.LPCWSTR)]


class TRIVERTEX(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long), ('Red', ctypes.c_ushort), ('Green', ctypes.c_ushort),
                ('Blue', ctypes.c_ushort), ('Alpha', ctypes.c_ushort)]


class GRADIENT_RECT(ctypes.Structure):
    _fields_ = [('UpperLeft', ctypes.c_ulong), ('LowerRight', ctypes.c_ulong)]


W, H = u.GetSystemMetrics(0), u.GetSystemMetrics(1)


def proc(h, msg, wp, lp):
    if msg == 0x000F:   # WM_PAINT: a calm blue-to-teal gradient
        ps = ctypes.create_string_buffer(72)
        hdc = u.BeginPaint(h, ps)
        v = (TRIVERTEX * 2)(TRIVERTEX(0, 0, 0x1e00, 0x3c00, 0x7200, 0), TRIVERTEX(W, H, 0x2a00, 0x9d00, 0x8f00, 0))
        r = GRADIENT_RECT(0, 1)
        m.GradientFill(hdc, v, 2, ctypes.byref(r), 1, 1)   # GRADIENT_FILL_RECT_V
        u.EndPaint(h, ps)
        return 0
    return u.DefWindowProcW(h, msg, wp, lp)


wndproc = WNDPROC(proc)
wc = WNDCLASSW(lpfnWndProc=wndproc, hInstance=ctypes.WinDLL('kernel32').GetModuleHandleW(None),
               lpszClassName='GlassDockReadmeBackdrop')
u.RegisterClassW(ctypes.byref(wc))
# topmost, never activated, not in Alt+Tab
h = u.CreateWindowExW(0x8 | 0x08000000 | 0x80, wc.lpszClassName, 'backdrop', 0x80000000 | 0x10000000,
                      0, 1, W, H - 1, None, None, wc.hInstance, None)   # not exactly full screen: the dock
#                                                                       hides for full-screen apps
for cls in ('GlassDockBody', 'GlassDockMain'):   # keep the dock above it
    d = None
    while True:
        d = u.FindWindowExW(None, d, cls, None)
        if not d:
            break
        u.SetWindowPos(d, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
end = time.time() + (float(sys.argv[1]) if len(sys.argv) > 1 else 120)
msg = wt.MSG()
while time.time() < end:
    while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
        u.DispatchMessageW(ctypes.byref(msg))
    time.sleep(0.02)
