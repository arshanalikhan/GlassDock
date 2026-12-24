"""Plain windows for versions_test.py to click on. Not run by hand.

    python test_windows.py <app id> <title> <count> <x> <y> <w> <h>

Prints the window handles, then keeps the windows open until its input closes (so they never outlive the test).
Each app id shows up on the dock as an app of its own.
"""
import ctypes
import os
import sys
import threading
import tkinter as tk

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
app_id, title = sys.argv[1:3]
count, x, y, w, h = map(int, sys.argv[3:8])


class PropertyKey(ctypes.Structure):
    _fields_ = [('fmtid', ctypes.c_byte * 16), ('pid', ctypes.c_uint)]


class PropVariant(ctypes.Structure):
    _fields_ = [('vt', ctypes.c_ushort), ('pad', ctypes.c_ushort * 3), ('text', ctypes.c_wchar_p), ('pad2', ctypes.c_void_p)]


def set_app_id(hwnd):
    """The window's own app ID, as other programs can read it (one set for the whole process stays private to it)."""
    def guid(text):
        g = (ctypes.c_byte * 16)()
        ctypes.windll.ole32.CLSIDFromString(text, g)
        return g
    store = ctypes.c_void_p()
    ctypes.windll.shell32.SHGetPropertyStoreForWindow(ctypes.c_void_p(hwnd), guid('{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}'),
                                                      ctypes.byref(store))
    table = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    key = PropertyKey(guid('{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}'), 5)      # PKEY_AppUserModel_ID
    set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(table[6])
    set_value(store, ctypes.byref(key), ctypes.byref(PropVariant(31, text=app_id)))                # VT_LPWSTR


ctypes.windll.ole32.CoInitialize(None)
root = tk.Tk()
root.withdraw()
handles = []
for i in range(count):
    win = tk.Toplevel(root)
    win.title(title if count == 1 else '%s %d' % (title, i + 1))
    win.geometry('%dx%d+%d+%d' % (w, h, x + 70 * i, y + 70 * i))
    win.configure(bg='#26344d')
    tk.Label(win, text='%s\n\nGlassDock is testing itself.\nThis window closes by itself.' % win.title(),
             fg='white', bg='#26344d', font=('Segoe UI', 13)).pack(expand=True)
    win.protocol('WM_DELETE_WINDOW', win.withdraw)
    win.update()
    handles.append(int(win.wm_frame(), 16))
    set_app_id(handles[-1])
print(*handles, flush=True)


def wait_for_end():
    sys.stdin.read()
    os._exit(0)


threading.Thread(target=wait_for_end, daemon=True).start()
root.mainloop()
