# -*- coding: utf-8 -*-
"""
GlassDock - a small, centred, glass taskbar for Windows 11.

Everything lives in this one file. It uses only Python's standard library and
DLLs that ship with Windows (user32, gdi32, gdiplus, dwmapi, shell32, ole32,
wlanapi). Nothing is downloaded and nothing is installed.

    pythonw glassdock.py            start (or restart) the dock
    python  glassdock.py --quit     stop it and bring back the Windows taskbar
    python  glassdock.py --restore  bring the taskbar back even if the dock crashed or was killed
    python  glassdock.py --state    show what the running dock sees (apps, memory, status)
    python  glassdock.py --dump     print what the dock detects, without starting it

Settings are in %APPDATA%\\GlassDock\\config.json. Right-click an empty part of
the dock to change them.
"""

import ctypes
import ctypes.wintypes as wt
import faulthandler
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import uuid
import winreg
from ctypes import (POINTER, Structure, WINFUNCTYPE, byref, c_float, c_int, c_long,
                    c_ubyte, c_uint, c_ulong, c_ushort, c_void_p, sizeof)

APP = 'GlassDock'
VERSION = '1.0'
SCRIPT = os.path.abspath(__file__)
LAUNCHER = os.path.join(os.path.dirname(SCRIPT), 'Start GlassDock.pyw')   # starts from a compiled copy (see there)
if not os.path.exists(LAUNCHER):
    LAUNCHER = SCRIPT
APP_DIR = os.path.join(os.environ.get('APPDATA') or os.path.expanduser('~'), APP)
CONFIG_PATH = os.path.join(APP_DIR, 'config.json')
LOG_PATH = os.path.join(APP_DIR, 'glassdock.log')

# =============================================================================
#  Logging
# =============================================================================

os.makedirs(APP_DIR, exist_ok=True)
try:
    if os.path.getsize(LOG_PATH) > 512 * 1024:
        os.remove(LOG_PATH)
except OSError:
    pass


def log(*parts):
    line = time.strftime('%Y-%m-%d %H:%M:%S ') + ' '.join(str(p) for p in parts)
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


DEBUG = os.environ.get('GLASSDOCK_DEBUG') == '1'   # set it before starting the dock for focus hand-off details


def dbg(*parts):
    if DEBUG:
        log('[debug]', *parts)


def start_watchdog(dock):
    """If the dock's window thread stops responding for 20 s (once, it hung while starting and couldn't be
    reproduced), write where it is stuck to the log, so the cause can be found next time."""
    def watch():
        last, same = None, 0
        while not dock.quitting:
            time.sleep(5)
            hb = dock.heartbeat
            same = same + 1 if hb == last else 0   # counted in checks, so time asleep (laptop lid) doesn't count
            last = hb
            if same == 4:
                try:
                    with open(LOG_PATH, 'a', encoding='utf-8') as f:
                        f.write('%s not responding for 20 s; where each thread is:\n'
                                % time.strftime('%Y-%m-%d %H:%M:%S'))
                        f.flush()
                        faulthandler.dump_traceback(file=f, all_threads=True)
                except Exception:
                    pass
    threading.Thread(target=watch, name='watchdog', daemon=True).start()


# =============================================================================
#  Win32 plumbing
# =============================================================================

user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
shell32 = ctypes.WinDLL('shell32', use_last_error=True)
ole32 = ctypes.WinDLL('ole32', use_last_error=True)
dwmapi = ctypes.WinDLL('dwmapi')
gdiplus = ctypes.WinDLL('gdiplus')
try:
    shcore = ctypes.WinDLL('shcore')
except OSError:
    shcore = None
try:
    uxtheme = ctypes.WinDLL('uxtheme')
except OSError:
    uxtheme = None
try:
    wlanapi = ctypes.WinDLL('wlanapi')
except OSError:
    wlanapi = None
try:
    iphlpapi = ctypes.WinDLL('iphlpapi')
except OSError:
    iphlpapi = None

HWND = wt.HWND
UINT = wt.UINT
DWORD = wt.DWORD
BOOL = wt.BOOL
WPARAM = wt.WPARAM
LPARAM = wt.LPARAM
LRESULT = wt.LPARAM
HRESULT = c_long
HANDLE = wt.HANDLE


def fn(dll, name, restype, *argtypes):
    f = getattr(dll, name)
    f.restype = restype
    f.argtypes = argtypes
    return f


class BLENDFUNCTION(Structure):
    _fields_ = [('BlendOp', c_ubyte), ('BlendFlags', c_ubyte),
                ('SourceConstantAlpha', c_ubyte), ('AlphaFormat', c_ubyte)]


class BITMAPINFOHEADER(Structure):
    _fields_ = [('biSize', DWORD), ('biWidth', c_long), ('biHeight', c_long),
                ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', DWORD),
                ('biSizeImage', DWORD), ('biXPelsPerMeter', c_long), ('biYPelsPerMeter', c_long),
                ('biClrUsed', DWORD), ('biClrImportant', DWORD)]


class BITMAPINFO(Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', DWORD * 3)]


class BITMAP(Structure):
    _fields_ = [('bmType', c_long), ('bmWidth', c_long), ('bmHeight', c_long),
                ('bmWidthBytes', c_long), ('bmPlanes', wt.WORD), ('bmBitsPixel', wt.WORD),
                ('bmBits', c_void_p)]


class ACCENTPOLICY(Structure):
    _fields_ = [('AccentState', c_int), ('AccentFlags', c_int),
                ('GradientColor', c_uint), ('AnimationId', c_int)]


class WINCOMPATTRDATA(Structure):
    _fields_ = [('Attribute', c_int), ('Data', c_void_p), ('SizeOfData', ctypes.c_size_t)]


class APPBARDATA(Structure):
    _fields_ = [('cbSize', DWORD), ('hWnd', HWND), ('uCallbackMessage', UINT),
                ('uEdge', UINT), ('rc', wt.RECT), ('lParam', LPARAM)]


class MONITORINFO(Structure):
    _fields_ = [('cbSize', DWORD), ('rcMonitor', wt.RECT), ('rcWork', wt.RECT), ('dwFlags', DWORD)]


class TRACKMOUSEEVENT(Structure):
    _fields_ = [('cbSize', DWORD), ('dwFlags', DWORD), ('hwndTrack', HWND), ('dwHoverTime', DWORD)]


class SYSTEM_POWER_STATUS(Structure):
    _fields_ = [('ACLineStatus', c_ubyte), ('BatteryFlag', c_ubyte), ('BatteryLifePercent', c_ubyte),
                ('SystemStatusFlag', c_ubyte), ('BatteryLifeTime', DWORD), ('BatteryFullLifeTime', DWORD)]


_U64 = ctypes.c_uint64


class MIB_IF_ROW2(Structure):
    """One network interface and its traffic counters (GetIfTable2). 1352 bytes on 64-bit Windows."""
    _fields_ = [('InterfaceLuid', _U64), ('InterfaceIndex', ctypes.c_ulong), ('InterfaceGuid', c_ubyte * 16),
                ('Alias', ctypes.c_wchar * 257), ('Description', ctypes.c_wchar * 257),
                ('PhysicalAddressLength', ctypes.c_ulong), ('PhysicalAddress', c_ubyte * 32),
                ('PermanentPhysicalAddress', c_ubyte * 32), ('Mtu', ctypes.c_ulong), ('Type', ctypes.c_ulong),
                ('TunnelType', c_int), ('MediaType', c_int), ('PhysicalMediumType', c_int), ('AccessType', c_int),
                ('DirectionType', c_int),
                ('Flags', c_ubyte),   # bit 0 hardware interface, bit 1 filter interface, ...
                ('OperStatus', c_int), ('AdminStatus', c_int), ('MediaConnectState', c_int),
                ('NetworkGuid', c_ubyte * 16), ('ConnectionType', c_int),
                ('TransmitLinkSpeed', _U64), ('ReceiveLinkSpeed', _U64),
                ('InOctets', _U64), ('InUcastPkts', _U64), ('InNUcastPkts', _U64), ('InDiscards', _U64),
                ('InErrors', _U64), ('InUnknownProtos', _U64), ('InUcastOctets', _U64), ('InMulticastOctets', _U64),
                ('InBroadcastOctets', _U64), ('OutOctets', _U64), ('OutUcastPkts', _U64), ('OutNUcastPkts', _U64),
                ('OutDiscards', _U64), ('OutErrors', _U64), ('OutUcastOctets', _U64), ('OutMulticastOctets', _U64),
                ('OutBroadcastOctets', _U64), ('OutQLen', _U64)]


class PAINTSTRUCT(Structure):
    _fields_ = [('hdc', wt.HDC), ('fErase', BOOL), ('rcPaint', wt.RECT), ('fRestore', BOOL),
                ('fIncUpdate', BOOL), ('rgbReserved', c_ubyte * 32)]


class GUID(Structure):
    _fields_ = [('Data1', c_ulong), ('Data2', c_ushort), ('Data3', c_ushort), ('Data4', c_ubyte * 8)]


def guid(s):
    return GUID.from_buffer_copy(uuid.UUID(s).bytes_le)


class PROPERTYKEY(Structure):
    _fields_ = [('fmtid', GUID), ('pid', DWORD)]


class PROPVARIANT(Structure):
    # vt + 3 reserved words + 16-byte union (24 bytes on x64)
    _fields_ = [('vt', c_ushort), ('r1', c_ushort), ('r2', c_ushort), ('r3', c_ushort),
                ('p', c_void_p), ('p2', c_void_p)]


class WINDOWPLACEMENT(Structure):
    _fields_ = [('length', UINT), ('flags', UINT), ('showCmd', UINT), ('ptMinPosition', wt.POINT),
                ('ptMaxPosition', wt.POINT), ('rcNormalPosition', wt.RECT)]


class DWM_THUMBNAIL_PROPERTIES(Structure):
    _pack_ = 1
    _fields_ = [('dwFlags', DWORD), ('rcDestination', wt.RECT), ('rcSource', wt.RECT),
                ('opacity', c_ubyte), ('fVisible', BOOL), ('fSourceClientAreaOnly', BOOL)]


WNDPROC = WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)
WNDENUMPROC = WINFUNCTYPE(BOOL, HWND, LPARAM)
WINEVENTPROC = WINFUNCTYPE(None, HANDLE, DWORD, HWND, c_long, c_long, DWORD, DWORD)


class WNDCLASSEXW(Structure):
    _fields_ = [('cbSize', UINT), ('style', UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', c_int),
                ('cbWndExtra', c_int), ('hInstance', wt.HINSTANCE), ('hIcon', wt.HICON),
                ('hCursor', HANDLE), ('hbrBackground', wt.HBRUSH), ('lpszMenuName', wt.LPCWSTR),
                ('lpszClassName', wt.LPCWSTR), ('hIconSm', wt.HICON)]


# --- user32
RegisterClassExW = fn(user32, 'RegisterClassExW', wt.ATOM, POINTER(WNDCLASSEXW))
CreateWindowExW = fn(user32, 'CreateWindowExW', HWND, DWORD, wt.LPCWSTR, wt.LPCWSTR, DWORD,
                     c_int, c_int, c_int, c_int, HWND, wt.HMENU, wt.HINSTANCE, c_void_p)
DefWindowProcW = fn(user32, 'DefWindowProcW', LRESULT, HWND, UINT, WPARAM, LPARAM)
DestroyWindow = fn(user32, 'DestroyWindow', BOOL, HWND)
ShowWindow = fn(user32, 'ShowWindow', BOOL, HWND, c_int)
ShowWindowAsync = fn(user32, 'ShowWindowAsync', BOOL, HWND, c_int)
SetWindowPos = fn(user32, 'SetWindowPos', BOOL, HWND, HWND, c_int, c_int, c_int, c_int, UINT)
GetMessageW = fn(user32, 'GetMessageW', BOOL, POINTER(wt.MSG), HWND, UINT, UINT)
TranslateMessage = fn(user32, 'TranslateMessage', BOOL, POINTER(wt.MSG))
DispatchMessageW = fn(user32, 'DispatchMessageW', LRESULT, POINTER(wt.MSG))
PostMessageW = fn(user32, 'PostMessageW', BOOL, HWND, UINT, WPARAM, LPARAM)
PostQuitMessage = fn(user32, 'PostQuitMessage', None, c_int)
SendMessageTimeoutW = fn(user32, 'SendMessageTimeoutW', LRESULT, HWND, UINT, WPARAM, LPARAM, UINT, UINT,
                         POINTER(ctypes.c_size_t))
SetTimer = fn(user32, 'SetTimer', ctypes.c_size_t, HWND, ctypes.c_size_t, UINT, c_void_p)
KillTimer = fn(user32, 'KillTimer', BOOL, HWND, ctypes.c_size_t)
UpdateLayeredWindow = fn(user32, 'UpdateLayeredWindow', BOOL, HWND, wt.HDC, POINTER(wt.POINT),
                         POINTER(wt.SIZE), wt.HDC, POINTER(wt.POINT), DWORD, POINTER(BLENDFUNCTION), DWORD)
GetDC = fn(user32, 'GetDC', wt.HDC, HWND)
ReleaseDC = fn(user32, 'ReleaseDC', c_int, HWND, wt.HDC)
BeginPaint = fn(user32, 'BeginPaint', wt.HDC, HWND, POINTER(PAINTSTRUCT))
EndPaint = fn(user32, 'EndPaint', BOOL, HWND, POINTER(PAINTSTRUCT))
FillRect = fn(user32, 'FillRect', c_int, wt.HDC, POINTER(wt.RECT), wt.HBRUSH)
SetWindowRgn = fn(user32, 'SetWindowRgn', c_int, HWND, wt.HRGN, BOOL)
SetWindowCompositionAttribute = fn(user32, 'SetWindowCompositionAttribute', BOOL, HWND, POINTER(WINCOMPATTRDATA))
EnumWindows = fn(user32, 'EnumWindows', BOOL, WNDENUMPROC, LPARAM)
IsWindowVisible = fn(user32, 'IsWindowVisible', BOOL, HWND)
IsWindow = fn(user32, 'IsWindow', BOOL, HWND)
IsIconic = fn(user32, 'IsIconic', BOOL, HWND)
IsZoomed = fn(user32, 'IsZoomed', BOOL, HWND)
IsHungAppWindow = fn(user32, 'IsHungAppWindow', BOOL, HWND)
GetWindowLongPtrW = fn(user32, 'GetWindowLongPtrW', ctypes.c_ssize_t, HWND, c_int)
SetWindowLongPtrW = fn(user32, 'SetWindowLongPtrW', ctypes.c_ssize_t, HWND, c_int, ctypes.c_ssize_t)
GetClassLongPtrW = fn(user32, 'GetClassLongPtrW', ctypes.c_size_t, HWND, c_int)
GetWindow = fn(user32, 'GetWindow', HWND, HWND, UINT)
GetAncestor = fn(user32, 'GetAncestor', HWND, HWND, UINT)
GetWindowTextW = fn(user32, 'GetWindowTextW', c_int, HWND, wt.LPWSTR, c_int)
GetWindowTextLengthW = fn(user32, 'GetWindowTextLengthW', c_int, HWND)
GetClassNameW = fn(user32, 'GetClassNameW', c_int, HWND, wt.LPWSTR, c_int)
GetWindowThreadProcessId = fn(user32, 'GetWindowThreadProcessId', DWORD, HWND, POINTER(DWORD))
GetForegroundWindow = fn(user32, 'GetForegroundWindow', HWND)
SetForegroundWindow = fn(user32, 'SetForegroundWindow', BOOL, HWND)
SwitchToThisWindow = fn(user32, 'SwitchToThisWindow', None, HWND, BOOL)
AllowSetForegroundWindow = fn(user32, 'AllowSetForegroundWindow', BOOL, DWORD)
GetShellWindow = fn(user32, 'GetShellWindow', HWND)
GetWindowPlacement = fn(user32, 'GetWindowPlacement', BOOL, HWND, POINTER(WINDOWPLACEMENT))
AttachThreadInput = fn(user32, 'AttachThreadInput', BOOL, DWORD, DWORD, BOOL)
FindWindowW = fn(user32, 'FindWindowW', HWND, wt.LPCWSTR, wt.LPCWSTR)
FindWindowExW = fn(user32, 'FindWindowExW', HWND, HWND, HWND, wt.LPCWSTR, wt.LPCWSTR)
GetWindowRect = fn(user32, 'GetWindowRect', BOOL, HWND, POINTER(wt.RECT))
GetCursorPos = fn(user32, 'GetCursorPos', BOOL, POINTER(wt.POINT))
GetAsyncKeyState = fn(user32, 'GetAsyncKeyState', ctypes.c_short, c_int)


class LASTINPUTINFO(Structure):
    _fields_ = [('cbSize', UINT), ('dwTime', DWORD)]


GetLastInputInfo = fn(user32, 'GetLastInputInfo', BOOL, POINTER(LASTINPUTINFO))
GetTickCount = fn(kernel32, 'GetTickCount', DWORD)


def clipboard_text():
    """The text on the clipboard, or ''."""
    if not user32.OpenClipboard(None):
        return ''
    try:
        user32.GetClipboardData.restype = c_void_p
        kernel32.GlobalLock.restype, kernel32.GlobalLock.argtypes = c_void_p, [c_void_p]
        kernel32.GlobalUnlock.argtypes = [c_void_p]
        h = user32.GetClipboardData(13)          # CF_UNICODETEXT
        p = kernel32.GlobalLock(h) if h else None
        if not p:
            return ''
        text = ctypes.wstring_at(p)
        kernel32.GlobalUnlock(h)
        return text
    finally:
        user32.CloseClipboard()


def idle_ms():
    """Milliseconds since the last mouse, touchpad or key input."""
    i = LASTINPUTINFO(sizeof(LASTINPUTINFO), 0)
    return (GetTickCount() - i.dwTime) & 0xFFFFFFFF if GetLastInputInfo(byref(i)) else 0
SetCapture = fn(user32, 'SetCapture', HWND, HWND)
ReleaseCapture = fn(user32, 'ReleaseCapture', BOOL)
TrackMouseEvent = fn(user32, 'TrackMouseEvent', BOOL, POINTER(TRACKMOUSEEVENT))
CreatePopupMenu = fn(user32, 'CreatePopupMenu', wt.HMENU)
AppendMenuW = fn(user32, 'AppendMenuW', BOOL, wt.HMENU, UINT, ctypes.c_size_t, wt.LPCWSTR)
TrackPopupMenuEx = fn(user32, 'TrackPopupMenuEx', c_int, wt.HMENU, UINT, c_int, c_int, HWND, c_void_p)
DestroyMenu = fn(user32, 'DestroyMenu', BOOL, wt.HMENU)
MonitorFromPoint = fn(user32, 'MonitorFromPoint', wt.HMONITOR, wt.POINT, DWORD)
GetMonitorInfoW = fn(user32, 'GetMonitorInfoW', BOOL, wt.HMONITOR, POINTER(MONITORINFO))
RegisterWindowMessageW = fn(user32, 'RegisterWindowMessageW', UINT, wt.LPCWSTR)
RegisterShellHookWindow = fn(user32, 'RegisterShellHookWindow', BOOL, HWND)
DeregisterShellHookWindow = fn(user32, 'DeregisterShellHookWindow', BOOL, HWND)
keybd_event = fn(user32, 'keybd_event', None, c_ubyte, c_ubyte, DWORD, ctypes.c_size_t)
mouse_event = fn(user32, 'mouse_event', None, DWORD, DWORD, DWORD, DWORD, ctypes.c_size_t)
LoadCursorW = fn(user32, 'LoadCursorW', HANDLE, wt.HINSTANCE, c_void_p)
SetWinEventHook = fn(user32, 'SetWinEventHook', HANDLE, DWORD, DWORD, wt.HMODULE, WINEVENTPROC, DWORD, DWORD, DWORD)
UnhookWinEvent = fn(user32, 'UnhookWinEvent', BOOL, HANDLE)
MessageBoxW = fn(user32, 'MessageBoxW', c_int, HWND, wt.LPCWSTR, wt.LPCWSTR, UINT)
try:
    SetProcessDpiAwarenessContext = fn(user32, 'SetProcessDpiAwarenessContext', BOOL, c_void_p)
except AttributeError:
    SetProcessDpiAwarenessContext = None

# --- gdi32
CreateCompatibleDC = fn(gdi32, 'CreateCompatibleDC', wt.HDC, wt.HDC)
DeleteDC = fn(gdi32, 'DeleteDC', BOOL, wt.HDC)
SelectObject = fn(gdi32, 'SelectObject', wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
DeleteObject = fn(gdi32, 'DeleteObject', BOOL, wt.HGDIOBJ)
CreateDIBSection = fn(gdi32, 'CreateDIBSection', wt.HBITMAP, wt.HDC, POINTER(BITMAPINFO), UINT,
                      POINTER(c_void_p), HANDLE, DWORD)
GetDIBits = fn(gdi32, 'GetDIBits', c_int, wt.HDC, wt.HBITMAP, UINT, UINT, c_void_p, POINTER(BITMAPINFO), UINT)
GetObjectW = fn(gdi32, 'GetObjectW', c_int, HANDLE, c_int, c_void_p)
CreateRoundRectRgn = fn(gdi32, 'CreateRoundRectRgn', wt.HRGN, c_int, c_int, c_int, c_int, c_int, c_int)
GetStockObject = fn(gdi32, 'GetStockObject', wt.HGDIOBJ, c_int)
GdiFlush = fn(gdi32, 'GdiFlush', BOOL)
CreateCompatibleBitmap = fn(gdi32, 'CreateCompatibleBitmap', wt.HBITMAP, wt.HDC, c_int, c_int)
BitBlt = fn(gdi32, 'BitBlt', BOOL, wt.HDC, c_int, c_int, c_int, c_int, wt.HDC, c_int, c_int, DWORD)
DrawIconEx = fn(user32, 'DrawIconEx', BOOL, wt.HDC, c_int, c_int, wt.HICON, c_int, c_int, UINT, wt.HBRUSH, UINT)

# --- kernel32
GetModuleHandleW = fn(kernel32, 'GetModuleHandleW', wt.HMODULE, wt.LPCWSTR)
OpenProcess = fn(kernel32, 'OpenProcess', HANDLE, DWORD, BOOL, DWORD)
CloseHandle = fn(kernel32, 'CloseHandle', BOOL, HANDLE)
QueryFullProcessImageNameW = fn(kernel32, 'QueryFullProcessImageNameW', BOOL, HANDLE, DWORD, wt.LPWSTR, POINTER(DWORD))
WaitForSingleObject = fn(kernel32, 'WaitForSingleObject', DWORD, HANDLE, DWORD)
GetCurrentThreadId = fn(kernel32, 'GetCurrentThreadId', DWORD)
GetCurrentProcess = fn(kernel32, 'GetCurrentProcess', HANDLE)
advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
OpenProcessToken = fn(advapi32, 'OpenProcessToken', BOOL, HANDLE, DWORD, POINTER(HANDLE))
GetTokenInformation = fn(advapi32, 'GetTokenInformation', BOOL, HANDLE, c_int, c_void_p, DWORD, POINTER(DWORD))
GetSidSubAuthorityCount = fn(advapi32, 'GetSidSubAuthorityCount', POINTER(ctypes.c_ubyte), c_void_p)
GetSidSubAuthority = fn(advapi32, 'GetSidSubAuthority', POINTER(DWORD), c_void_p, DWORD)
GetSystemPowerStatus = fn(kernel32, 'GetSystemPowerStatus', BOOL, POINTER(SYSTEM_POWER_STATUS))
if iphlpapi:
    GetIfTable2 = fn(iphlpapi, 'GetIfTable2', DWORD, POINTER(c_void_p))
    FreeMibTable = fn(iphlpapi, 'FreeMibTable', None, c_void_p)
GetTimeFormatEx = fn(kernel32, 'GetTimeFormatEx', c_int, wt.LPCWSTR, DWORD, c_void_p, wt.LPCWSTR, wt.LPWSTR, c_int)
GetDateFormatEx = fn(kernel32, 'GetDateFormatEx', c_int, wt.LPCWSTR, DWORD, c_void_p, wt.LPCWSTR, wt.LPWSTR, c_int,
                     wt.LPCWSTR)
try:
    GetApplicationUserModelId = fn(kernel32, 'GetApplicationUserModelId', c_long, HANDLE, POINTER(c_uint), wt.LPWSTR)
except AttributeError:
    GetApplicationUserModelId = None

# --- shell32 / ole32
SHAppBarMessage = fn(shell32, 'SHAppBarMessage', ctypes.c_size_t, DWORD, POINTER(APPBARDATA))
SHCreateItemFromParsingName = fn(shell32, 'SHCreateItemFromParsingName', HRESULT, wt.LPCWSTR, c_void_p,
                                 POINTER(GUID), POINTER(c_void_p))
SHGetPropertyStoreForWindow = fn(shell32, 'SHGetPropertyStoreForWindow', HRESULT, HWND, POINTER(GUID),
                                 POINTER(c_void_p))
SHGetPropertyStoreFromParsingName = fn(shell32, 'SHGetPropertyStoreFromParsingName', HRESULT, wt.LPCWSTR,
                                       c_void_p, c_int, POINTER(GUID), POINTER(c_void_p))
SHQueryUserNotificationState = fn(shell32, 'SHQueryUserNotificationState', HRESULT, POINTER(c_int))
ShellExecuteW = fn(shell32, 'ShellExecuteW', c_void_p, HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, c_int)
CoInitializeEx = fn(ole32, 'CoInitializeEx', HRESULT, c_void_p, DWORD)
CoCreateInstance = fn(ole32, 'CoCreateInstance', HRESULT, POINTER(GUID), c_void_p, DWORD, POINTER(GUID),
                      POINTER(c_void_p))
CoTaskMemFree = fn(ole32, 'CoTaskMemFree', None, c_void_p)
PropVariantClear = fn(ole32, 'PropVariantClear', HRESULT, POINTER(PROPVARIANT))

# --- dwmapi
DwmGetWindowAttribute = fn(dwmapi, 'DwmGetWindowAttribute', HRESULT, HWND, DWORD, c_void_p, DWORD)
DwmSetWindowAttribute = fn(dwmapi, 'DwmSetWindowAttribute', HRESULT, HWND, DWORD, c_void_p, DWORD)
DwmRegisterThumbnail = fn(dwmapi, 'DwmRegisterThumbnail', HRESULT, HWND, HWND, POINTER(HANDLE))
DwmUnregisterThumbnail = fn(dwmapi, 'DwmUnregisterThumbnail', HRESULT, HANDLE)
DwmUpdateThumbnailProperties = fn(dwmapi, 'DwmUpdateThumbnailProperties', HRESULT, HANDLE,
                                  POINTER(DWM_THUMBNAIL_PROPERTIES))
DwmQueryThumbnailSourceSize = fn(dwmapi, 'DwmQueryThumbnailSourceSize', HRESULT, HANDLE, POINTER(wt.SIZE))

if shcore:
    GetDpiForMonitor = fn(shcore, 'GetDpiForMonitor', HRESULT, wt.HMONITOR, c_int, POINTER(c_uint), POINTER(c_uint))

# --- constants
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_ACTIVATE = 0x0006
WM_PAINT = 0x000F
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ERASEBKGND = 0x0014
WM_ENDSESSION = 0x0016
WM_SETTINGCHANGE = 0x001A
WM_MOUSEACTIVATE = 0x0021
WM_GETICON = 0x007F
WM_DISPLAYCHANGE = 0x007E
WM_NCHITTEST = 0x0084
WM_SYSCOMMAND = 0x0112
WM_TIMER = 0x0113
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_CAPTURECHANGED = 0x0215
WM_POINTERACTIVATE = 0x024B
WM_MOUSELEAVE = 0x02A3
WM_CHAR = 0x0102
WM_DPICHANGED = 0x02E0
WM_APP = 0x8000
WM_APPBAR = WM_APP + 1
WM_APP_RENDER = WM_APP + 2
WM_APP_HANDOVER = WM_APP + 3
WM_APP_STATE = WM_APP + 4
SC_MINIMIZE = 0xF020
SC_CLOSE = 0xF060
SC_RESTORE = 0xF120
MA_ACTIVATE = 1
MA_NOACTIVATE = 3       # also PA_NOACTIVATE for WM_POINTERACTIVATE
WA_ACTIVE = 1           # activated other than by a click (WA_CLICKACTIVE = 2)
ASFW_ANY = 0xFFFFFFFF
HTTRANSPARENT = -1

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
GW_OWNER = 4
GA_ROOTOWNER = 3
SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWNOACTIVATE = 4
SW_SHOWNA = 8
SW_RESTORE = 9
SW_SHOWMAXIMIZED = 3
WPF_RESTORETOMAXIMIZED = 0x2
SWP_NOSIZE = 0x1
SWP_NOMOVE = 0x2
SWP_NOACTIVATE = 0x10
SWP_SHOWWINDOW = 0x40
HWND_TOPMOST = HWND(-1)
HWND_NOTOPMOST = HWND(-2)
ULW_ALPHA = 2
TME_LEAVE = 2
SMTO_ABORTIFHUNG = 2

MF_STRING = 0x0
MF_GRAYED = 0x1
MF_CHECKED = 0x8
MF_POPUP = 0x10
MF_SEPARATOR = 0x800
TPM_CENTERALIGN = 0x4
TPM_BOTTOMALIGN = 0x20
TPM_RIGHTBUTTON = 0x2
TPM_RETURNCMD = 0x100
TPM_NONOTIFY = 0x80

VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
KEYEVENTF_EXTENDEDKEY = 0x1
KEYEVENTF_KEYUP = 0x2

ABM_NEW = 0
ABM_REMOVE = 1
ABM_QUERYPOS = 2
ABM_SETPOS = 3
ABM_GETSTATE = 4
ABM_SETSTATE = 10
ABN_POSCHANGED = 1
ABN_FULLSCREENAPP = 2
ABE_BOTTOM = 3
ABS_AUTOHIDE = 1

DWMWA_TRANSITIONS_FORCEDISABLED = 3
DWMWA_EXCLUDED_FROM_PEEK = 12
DWMWA_CLOAKED = 14
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
DWM_CORNER_EPX = 8          # radius Windows uses for DWMWCP_ROUND, in effective pixels (14 px at 175%)
DWMWA_BORDER_COLOR = 34
DWM_TNP_RECTDESTINATION = 0x1
DWM_TNP_OPACITY = 0x4
DWM_TNP_VISIBLE = 0x8
DWM_TNP_SOURCECLIENTAREAONLY = 0x10

HSHELL_WINDOWCREATED = 1
HSHELL_WINDOWDESTROYED = 2
HSHELL_WINDOWACTIVATED = 4
HSHELL_REDRAW = 6
HSHELL_WINDOWREPLACED = 13
HSHELL_RUDEAPPACTIVATED = 0x8004
HSHELL_FLASH = 0x8006

EVENT_OBJECT_SHOW = 0x8002
EVENT_SYSTEM_FOREGROUND = 0x0003

PIXEL_PARGB = 0x000E200B
PIXEL_ARGB = 0x0026200A
UNIT_PIXEL = 2

ICON_FONTS = ('Segoe Fluent Icons', 'Segoe MDL2 Assets')
UI_FONTS = ('Segoe UI Variable Text', 'Segoe UI')

T_ANIM, T_TICK, T_REFRESH, T_AUTOHIDE, T_PREV_SHOW, T_PREV_HIDE, T_TRAY, T_FLYOUT, T_SOON, T_PANEL = range(1, 11)
WM_APP_PANEL = 0x8000 + 5   # brightness helper has news for the quick panel
T_SWITCH = 11
T_SEARCH = 12
T_ACTIVATE = 13
T_REFOCUS = 14
T_HOTKEY = 15
T_TAPS = 16
T_EDGE = 17                 # closes the brightness helper a while after the last bottom-edge swipe
T_HOLD = 18                 # a finger held still in a touchpad corner
FLASH_PULSE = 5.0   # seconds an orange "needs attention" mark pulses before it stays steady (and stops redrawing)
WM_HOTKEY = 0x0312
HOTKEY_LAST_APP = 1


def parse_hotkey(text):
    """'ctrl+alt+shift+L' -> (modifiers, virtual key) for RegisterHotKey; None if it can't be parsed."""
    mods, vk = 0x4000, None   # MOD_NOREPEAT
    for part in (text or '').lower().replace(' ', '').split('+'):
        if part in ('ctrl', 'control'):
            mods |= 0x2
        elif part == 'alt':
            mods |= 0x1
        elif part == 'shift':
            mods |= 0x4
        elif part in ('win', 'windows'):
            mods |= 0x8
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith('f') and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x6F + int(part[1:])
        else:
            return None
    return (mods, vk) if vk else None


def lo_word_signed(v):
    return ctypes.c_short(v & 0xFFFF).value


def hi_word_signed(v):
    return ctypes.c_short((v >> 16) & 0xFFFF).value


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_text(hwnd):
    n = GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ''
    buf = ctypes.create_unicode_buffer(n + 2)
    GetWindowTextW(hwnd, buf, n + 2)
    return buf.value


def window_rect(hwnd):
    r = wt.RECT()
    GetWindowRect(hwnd, byref(r))
    return r


def cursor_pos():
    p = wt.POINT()
    GetCursorPos(byref(p))
    return p.x, p.y


def dwm_set(hwnd, attr, value):
    v = c_int(value)
    DwmSetWindowAttribute(hwnd, attr, byref(v), sizeof(v))


def is_cloaked(hwnd):
    v = DWORD()
    if DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, byref(v), sizeof(v)) == 0:
        return v.value != 0
    return False


def press_keys(*vks):
    for vk in vks:
        keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY if vk == VK_LWIN else 0, 0)
    for vk in reversed(vks):
        keybd_event(vk, 0, KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk == VK_LWIN else 0), 0)


def send_empty_input():
    """A mouse event with no movement and no buttons. Windows lets the app that sent the last input change the
    foreground window, so this gives the dock that permission without anything reaching another app."""
    mouse_event(0, 0, 0, 0, 0)


def close_window(hwnd):
    """Close a window the way its own X button does (SC_CLOSE); some apps ignore a bare WM_CLOSE from outside."""
    if not PostMessageW(hwnd, WM_SYSCOMMAND, SC_CLOSE, 0):
        PostMessageW(hwnd, WM_CLOSE, 0, 0)


VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB3
LockWorkStation = fn(user32, 'LockWorkStation', BOOL)
SetThreadExecutionState = fn(kernel32, 'SetThreadExecutionState', c_uint, c_uint)
GetSystemTimes = fn(kernel32, 'GetSystemTimes', BOOL, POINTER(ctypes.c_ulonglong), POINTER(ctypes.c_ulonglong),
                    POINTER(ctypes.c_ulonglong))
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2


class MEMORYSTATUSEX(Structure):
    _fields_ = [('dwLength', DWORD), ('dwMemoryLoad', DWORD)] + \
               [(n, ctypes.c_ulonglong) for n in ('ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile',
                                                 'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]


GlobalMemoryStatusEx = fn(kernel32, 'GlobalMemoryStatusEx', BOOL, POINTER(MEMORYSTATUSEX))

# Built-in actions a touchpad corner can run, besides opening something: (id, menu label)
CORNER_ACTIONS = (('play-pause', 'Play / pause'), ('next-track', 'Next track'), ('previous-track', 'Previous track'),
                  ('mute', 'Mute / unmute'), ('screenshot', 'Screenshot (snip)'), ('lock', 'Lock the PC'),
                  ('clipboard', 'Clipboard history'), ('task-view', 'Task View'), ('last-app', 'Jump to the last app'),
                  ('close-window', 'Close the window in front'))
ACTION_PREFIX = 'glassdock:'


def dark_mode_on():
    """Windows' app mode is dark (Settings > Personalization > Colors)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            return winreg.QueryValueEx(k, 'AppsUseLightTheme')[0] == 0
    except OSError:
        return False


def set_dark_mode(dark):
    """Switch Windows (apps and the system: taskbar, Start, the dock's 'Follow Windows' glass) to dark or light, as
    Settings does: two registry values, then the broadcast that tells open apps to repaint. The broadcast waits on
    every top-level window, so it runs on a thread."""
    v = 0 if dark else 1
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, 'AppsUseLightTheme', 0, winreg.REG_DWORD, v)
            winreg.SetValueEx(k, 'SystemUsesLightTheme', 0, winreg.REG_DWORD, v)
    except OSError as e:
        log('dark mode switch failed:', e)
        return

    def tell():
        area = ctypes.create_unicode_buffer('ImmersiveColorSet')
        res = ctypes.c_size_t()
        SendMessageTimeoutW(0xFFFF, WM_SETTINGCHANGE, 0, ctypes.addressof(area), SMTO_ABORTIFHUNG, 200, byref(res))
    threading.Thread(target=tell, daemon=True).start()


LAST_LAUNCH = [0.0]     # when shell_open last started something


def shell_open(target, args=None):
    # if the dock has focus (it takes it while you click an app), let whatever starts come to the front
    AllowSetForegroundWindow(ASFW_ANY)
    LAST_LAUNCH[0] = time.time()
    try:
        r = ShellExecuteW(None, None, target, args or None, None, SW_SHOWNORMAL)
        if (r or 0) > 32:
            return True
    except Exception:
        pass
    try:
        subprocess.Popen(['explorer.exe', target])
        return True
    except Exception as e:
        log('launch failed', target, e)
        return False


def primary_monitor():
    hmon = MonitorFromPoint(wt.POINT(0, 0), 1)
    mi = MONITORINFO()
    mi.cbSize = sizeof(MONITORINFO)
    GetMonitorInfoW(hmon, byref(mi))
    dpi = 96
    if shcore:
        dx, dy = c_uint(), c_uint()
        if GetDpiForMonitor(hmon, 0, byref(dx), byref(dy)) == 0 and dx.value:
            dpi = dx.value
    return mi.rcMonitor, dpi / 96.0


# =============================================================================
#  COM helpers (vtable calls through ctypes)
# =============================================================================

_vt_protos = {}


def vtcall(obj, index, argtypes, *args, restype=HRESULT):
    key = (restype, argtypes)
    proto = _vt_protos.get(key)
    if proto is None:
        proto = _vt_protos[key] = WINFUNCTYPE(restype, c_void_p, *argtypes)
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    return proto(vtbl[index])(obj, *args)


def com_release(obj):
    if obj:
        vtcall(obj, 2, (), restype=c_ulong)


IID_IShellItem = guid('43826d1e-e718-42ee-bc55-a1e261c37bfe')
IID_IShellItemImageFactory = guid('bcc18b79-ba16-442f-80c4-8a59c30c463b')
IID_IPropertyStore = guid('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99')
PKEY_AppUserModel_ID = PROPERTYKEY(guid('9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3'), 5)
PKEY_FileDescription = PROPERTYKEY(guid('0CEF7D53-FA64-11D1-A203-0000F81FEDEE'), 3)
PKEY_Link_TargetParsingPath = PROPERTYKEY(guid('B9B4B3FC-2B51-4A42-B5D8-324146AFCF25'), 2)
CLSID_MMDeviceEnumerator = guid('BCDE0395-E52F-467C-8E3D-C4579291692E')
IID_IMMDeviceEnumerator = guid('A95664D2-9614-4F35-A746-DE8DB63617E6')
IID_IAudioEndpointVolume = guid('5CDF2C82-841E-4546-9722-0CF74078229A')
CLSID_NetworkListManager = guid('DCB00C01-570F-4A9B-8D69-199FDBA5723B')
IID_INetworkListManager = guid('DCB00000-570F-4A9B-8D69-199FDBA5723B')
CLSCTX_ALL = 0x17


def ps_get_string(store, key):
    pv = PROPVARIANT()
    try:
        hr = vtcall(store, 5, (POINTER(PROPERTYKEY), POINTER(PROPVARIANT)), byref(key), byref(pv))
        if hr == 0 and pv.vt == 31 and pv.p:  # VT_LPWSTR
            return ctypes.wstring_at(pv.p)
        return ''
    finally:
        PropVariantClear(byref(pv))


def window_aumid(hwnd):
    store = c_void_p()
    try:
        if SHGetPropertyStoreForWindow(hwnd, byref(IID_IPropertyStore), byref(store)) != 0 or not store:
            return ''
    except OSError:
        return ''
    try:
        return ps_get_string(store, PKEY_AppUserModel_ID)
    finally:
        com_release(store)


def parsing_property(name, key):
    store = c_void_p()
    try:
        if SHGetPropertyStoreFromParsingName(name, None, 0, byref(IID_IPropertyStore), byref(store)) != 0 or not store:
            return ''
    except OSError:
        return ''
    try:
        return ps_get_string(store, key)
    finally:
        com_release(store)


def shell_item(name, iid):
    p = c_void_p()
    try:
        if SHCreateItemFromParsingName(name, None, byref(iid), byref(p)) == 0 and p:
            return p
    except OSError:
        pass
    return None


def shell_item_exists(name):
    it = shell_item(name, IID_IShellItem)
    if it:
        com_release(it)
        return True
    return False


def shell_display_name(name):
    it = shell_item(name, IID_IShellItem)
    if not it:
        return ''
    try:
        s = c_void_p()
        if vtcall(it, 5, (c_int, POINTER(c_void_p)), 0, byref(s)) == 0 and s.value:
            r = ctypes.wstring_at(s.value)
            CoTaskMemFree(s)
            return r
        return ''
    finally:
        com_release(it)


def process_path(pid):
    h = OpenProcess(0x1000, False, pid)
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = DWORD(1024)
        if QueryFullProcessImageNameW(h, 0, buf, byref(n)):
            return buf.value
        return ''
    finally:
        CloseHandle(h)


def process_aumid(pid):
    if not GetApplicationUserModelId:
        return ''
    h = OpenProcess(0x1000, False, pid)
    if not h:
        return ''
    try:
        n = c_uint(512)
        buf = ctypes.create_unicode_buffer(512)
        if GetApplicationUserModelId(h, byref(n), buf) == 0:
            return buf.value
        return ''
    finally:
        CloseHandle(h)


def window_pid(hwnd):
    pid = DWORD()
    GetWindowThreadProcessId(hwnd, byref(pid))
    return pid.value


def integrity_rid(pid=None):
    """A process's integrity level (0x2000 = normal, 0x3000 = admin), or None if Windows won't say."""
    hp = OpenProcess(0x1000, False, pid) if pid else GetCurrentProcess()
    if not hp:
        return None
    try:
        ht = HANDLE()
        if not OpenProcessToken(hp, 0x0008, byref(ht)):   # TOKEN_QUERY
            return None
        try:
            buf = ctypes.create_string_buffer(128)
            n = DWORD()
            if not GetTokenInformation(ht, 25, buf, sizeof(buf), byref(n)):   # TokenIntegrityLevel
                return None
            sid = ctypes.cast(buf, POINTER(c_void_p))[0]
            count = GetSidSubAuthorityCount(sid)[0]
            return GetSidSubAuthority(sid, count - 1)[0]
        finally:
            CloseHandle(ht)
    finally:
        if pid:
            CloseHandle(hp)


_OWN_RID = []


def set_noactivate(hwnd, on):
    ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (ex | WS_EX_NOACTIVATE) if on else (ex & ~WS_EX_NOACTIVATE))


def runs_above_us(hwnd):
    """True for an admin window such as Task Manager: Windows drops keystrokes the dock sends while it's in front."""
    if not _OWN_RID:
        _OWN_RID.append(integrity_rid() or 0x2000)
    pid = window_pid(hwnd) if hwnd else 0
    if not pid:
        return False
    rid = integrity_rid(pid)
    return rid is None or rid > _OWN_RID[0]


# =============================================================================
#  GDI+ drawing
# =============================================================================

class GdiplusStartupInput(Structure):
    _fields_ = [('GdiplusVersion', c_uint), ('DebugEventCallback', c_void_p),
                ('SuppressBackgroundThread', BOOL), ('SuppressExternalCodecs', BOOL)]


class RectF(Structure):
    _fields_ = [('X', c_float), ('Y', c_float), ('Width', c_float), ('Height', c_float)]


class PointF(Structure):
    _fields_ = [('X', c_float), ('Y', c_float)]


def _gp(name, *args):
    return fn(gdiplus, name, c_int, *args)


P = c_void_p
PP = POINTER(c_void_p)
F = c_float
GdiplusStartup = _gp('GdiplusStartup', POINTER(ctypes.c_size_t), POINTER(GdiplusStartupInput), c_void_p)
GdipCreateBitmapFromScan0 = _gp('GdipCreateBitmapFromScan0', c_int, c_int, c_int, c_int, c_void_p, PP)
GdipCloneBitmapAreaI = _gp('GdipCloneBitmapAreaI', c_int, c_int, c_int, c_int, c_int, P, PP)
GdipGetImageGraphicsContext = _gp('GdipGetImageGraphicsContext', P, PP)
GdipDeleteGraphics = _gp('GdipDeleteGraphics', P)
GdipDisposeImage = _gp('GdipDisposeImage', P)
GdipGraphicsClear = _gp('GdipGraphicsClear', P, c_uint)
GdipSetSmoothingMode = _gp('GdipSetSmoothingMode', P, c_int)
GdipSetPixelOffsetMode = _gp('GdipSetPixelOffsetMode', P, c_int)
GdipSetInterpolationMode = _gp('GdipSetInterpolationMode', P, c_int)
GdipSetTextRenderingHint = _gp('GdipSetTextRenderingHint', P, c_int)
GdipFlush = _gp('GdipFlush', P, c_int)
GdipCreateSolidFill = _gp('GdipCreateSolidFill', c_uint, PP)
GdipCreateLineBrush = _gp('GdipCreateLineBrush', POINTER(PointF), POINTER(PointF), c_uint, c_uint, c_int, PP)
GdipDeleteBrush = _gp('GdipDeleteBrush', P)
GdipCreatePen1 = _gp('GdipCreatePen1', c_uint, F, c_int, PP)
GdipCreatePen2 = _gp('GdipCreatePen2', P, F, c_int, PP)
GdipSetClipPath = _gp('GdipSetClipPath', P, P, c_int)
GdipResetClip = _gp('GdipResetClip', P)
GdipDeletePen = _gp('GdipDeletePen', P)
GdipCreatePath = _gp('GdipCreatePath', c_int, PP)
GdipDeletePath = _gp('GdipDeletePath', P)
GdipStartPathFigure = _gp('GdipStartPathFigure', P)
GdipAddPathArc = _gp('GdipAddPathArc', P, F, F, F, F, F, F)
GdipClosePathFigure = _gp('GdipClosePathFigure', P)
GdipFillPath = _gp('GdipFillPath', P, P, P)
GdipDrawPath = _gp('GdipDrawPath', P, P, P)
GdipFillEllipse = _gp('GdipFillEllipse', P, P, F, F, F, F)
GdipDrawLine = _gp('GdipDrawLine', P, P, F, F, F, F)
GdipDrawImageRect = _gp('GdipDrawImageRect', P, P, F, F, F, F)
GdipDrawImageRectRect = _gp('GdipDrawImageRectRect', P, P, F, F, F, F, F, F, F, F, c_int, P, c_void_p, c_void_p)
GdipCreateImageAttributes = _gp('GdipCreateImageAttributes', PP)
GdipSetImageAttributesColorMatrix = _gp('GdipSetImageAttributesColorMatrix', P, c_int, BOOL, c_void_p, c_void_p, c_int)
GdipDisposeImageAttributes = _gp('GdipDisposeImageAttributes', P)
GdipCreateFontFamilyFromName = _gp('GdipCreateFontFamilyFromName', wt.LPCWSTR, c_void_p, PP)
GdipCreateFont = _gp('GdipCreateFont', P, F, c_int, c_int, PP)
GdipCreateStringFormat = _gp('GdipCreateStringFormat', c_int, wt.WORD, PP)
GdipSetStringFormatAlign = _gp('GdipSetStringFormatAlign', P, c_int)
GdipSetStringFormatLineAlign = _gp('GdipSetStringFormatLineAlign', P, c_int)
GdipSetStringFormatTrimming = _gp('GdipSetStringFormatTrimming', P, c_int)
GdipDrawString = _gp('GdipDrawString', P, wt.LPCWSTR, c_int, P, POINTER(RectF), P, P)
GdipMeasureString = _gp('GdipMeasureString', P, wt.LPCWSTR, c_int, P, POINTER(RectF), P, POINTER(RectF),
                        POINTER(c_int), POINTER(c_int))

_gdip_token = ctypes.c_size_t()


def gdip_start():
    inp = GdiplusStartupInput(1, None, False, False)
    GdiplusStartup(byref(_gdip_token), byref(inp), None)


def setup_graphics(g):
    GdipSetSmoothingMode(g, 4)          # anti-alias
    GdipSetPixelOffsetMode(g, 4)        # half
    GdipSetInterpolationMode(g, 7)      # high quality bicubic
    GdipSetTextRenderingHint(g, 4)      # anti-alias (works on transparent surfaces)


_families = {}
_fonts = {}
_formats = {}


def _family(kind):
    if kind in _families:
        return _families[kind]
    names = ICON_FONTS if kind == 'icon' else UI_FONTS
    for n in names:
        f = c_void_p()
        if GdipCreateFontFamilyFromName(n, None, byref(f)) == 0 and f:
            _families[kind] = f
            return f
    raise RuntimeError('font not found: %r' % (names,))


def font(kind, px, bold=False):
    key = (kind, round(px * 2) / 2.0, bold)
    f = _fonts.get(key)
    if f is None:
        f = c_void_p()
        GdipCreateFont(_family(kind), key[1], 1 if bold else 0, UNIT_PIXEL, byref(f))
        _fonts[key] = f
    return f


def string_format(align, valign, clip=False):
    key = (align, valign, clip)
    f = _formats.get(key)
    if f is None:
        f = c_void_p()
        flags = 0x1000 | (0 if clip else 0x4000)   # no-wrap (+ no-clip)
        GdipCreateStringFormat(flags, 0, byref(f))
        GdipSetStringFormatAlign(f, align)
        GdipSetStringFormatLineAlign(f, valign)
        GdipSetStringFormatTrimming(f, 3)  # ellipsis
        _formats[key] = f
    return f


def rrect_path(x, y, w, h, r, path=None):
    if path is None:
        path = c_void_p()
        GdipCreatePath(0, byref(path))
    r = max(0.1, min(r, w / 2.0, h / 2.0))
    d = r * 2
    GdipStartPathFigure(path)
    GdipAddPathArc(path, x, y, d, d, 180, 90)
    GdipAddPathArc(path, x + w - d, y, d, d, 270, 90)
    GdipAddPathArc(path, x + w - d, y + h - d, d, d, 0, 90)
    GdipAddPathArc(path, x, y + h - d, d, d, 90, 90)
    GdipClosePathFigure(path)
    return path


class Img:
    """A GDI+ picture. buf: pixels it reads but doesn't own, kept alive as long as the picture (see pixels_to_img)."""
    __slots__ = ('bmp', 'w', 'h', 'buf')

    def __init__(self, bmp, w, h, buf=None):
        self.bmp, self.w, self.h, self.buf = bmp, w, h, buf

    def free(self):
        if self.bmp:
            GdipDisposeImage(self.bmp)
            self.bmp = None
        self.buf = None


class Canvas:
    def __init__(self, g):
        self.g = g

    def clear(self, color=0):
        GdipGraphicsClear(self.g, color)

    @staticmethod
    def _brush(color):
        b = c_void_p()
        GdipCreateSolidFill(color & 0xFFFFFFFF, byref(b))
        return b

    def fill_rrect(self, x, y, w, h, r, color):
        if w <= 0 or h <= 0 or not (color >> 24):
            return
        p = rrect_path(x, y, w, h, r)
        b = self._brush(color)
        GdipFillPath(self.g, b, p)
        GdipDeleteBrush(b)
        GdipDeletePath(p)

    def fill_rrect_gradient(self, x, y, w, h, r, c1, c2, x1=None, y1=None, x2=None, y2=None):
        if w <= 0 or h <= 0:
            return
        p = rrect_path(x, y, w, h, r)
        b = c_void_p()
        p1 = PointF(x if x1 is None else x1, (y if y1 is None else y1) - 0.5)
        p2 = PointF(x if x2 is None else x2, (y + h if y2 is None else y2) + 0.5)
        GdipCreateLineBrush(byref(p1), byref(p2), c1 & 0xFFFFFFFF, c2 & 0xFFFFFFFF, 3, byref(b))
        GdipFillPath(self.g, b, p)
        GdipDeleteBrush(b)
        GdipDeletePath(p)

    def stroke_rrect(self, x, y, w, h, r, color, width):
        if w <= 0 or h <= 0 or not (color >> 24):
            return
        p = rrect_path(x, y, w, h, r)
        pen = c_void_p()
        GdipCreatePen1(color & 0xFFFFFFFF, width, UNIT_PIXEL, byref(pen))
        GdipDrawPath(self.g, pen, p)
        GdipDeletePen(pen)
        GdipDeletePath(p)

    def stroke_rrect_gradient(self, x, y, w, h, r, c_top, c_bottom, width):
        if w <= 0 or h <= 0:
            return
        p = rrect_path(x, y, w, h, r)
        b = c_void_p()
        GdipCreateLineBrush(byref(PointF(x, y - 1)), byref(PointF(x, y + h + 1)), c_top & 0xFFFFFFFF,
                            c_bottom & 0xFFFFFFFF, 3, byref(b))
        pen = c_void_p()
        GdipCreatePen2(b, width, UNIT_PIXEL, byref(pen))
        GdipDrawPath(self.g, pen, p)
        GdipDeletePen(pen)
        GdipDeleteBrush(b)
        GdipDeletePath(p)

    def clip_rrect(self, x, y, w, h, r):
        p = rrect_path(x, y, w, h, r)
        GdipSetClipPath(self.g, p, 0)   # replace
        GdipDeletePath(p)

    def reset_clip(self):
        GdipResetClip(self.g)

    def ring_shadow(self, x, y, w, h, r, s, strength=1.0, dark=True):
        """Soft shadow around a rounded rectangle, drawn only outside it."""
        steps = 7
        for i in range(steps, 0, -1):
            spread = i * 1.6 * s
            a = int((0x10 if dark else 0x0B) * strength * (1 - (i - 1) / steps) + 2)
            p = c_void_p()
            GdipCreatePath(0, byref(p))   # alternate fill: outer minus inner
            rrect_path(x - spread, y - spread + 1.5 * s, w + 2 * spread, h + 2 * spread, r + spread, p)
            rrect_path(x, y, w, h, r, p)
            b = self._brush(a << 24)
            GdipFillPath(self.g, b, p)
            GdipDeleteBrush(b)
            GdipDeletePath(p)

    def fill_ellipse(self, x, y, w, h, color):
        b = self._brush(color)
        GdipFillEllipse(self.g, b, x, y, w, h)
        GdipDeleteBrush(b)

    def line(self, x1, y1, x2, y2, color, width):
        pen = c_void_p()
        GdipCreatePen1(color & 0xFFFFFFFF, width, UNIT_PIXEL, byref(pen))
        GdipDrawLine(self.g, pen, x1, y1, x2, y2)
        GdipDeletePen(pen)

    def text(self, s, fnt, color, x, y, w, h, align=1, valign=1, clip=False):
        if not s:
            return
        b = self._brush(color)
        rc = RectF(x, y, w, h)
        GdipDrawString(self.g, s, len(s), fnt, byref(rc), string_format(align, valign, clip), b)
        GdipDeleteBrush(b)

    def measure(self, s, fnt):
        if not s:
            return 0.0, 0.0
        layout = RectF(0, 0, 10000, 1000)
        box = RectF()
        GdipMeasureString(self.g, s, len(s), fnt, byref(layout), string_format(0, 0), byref(box), None, None)
        return box.Width, box.Height

    def image(self, img, x, y, w, h, opacity=1.0):
        if img is None or not img.bmp:
            return
        if opacity >= 0.999:
            GdipDrawImageRect(self.g, img.bmp, x, y, w, h)
            return
        m = (c_float * 25)(*[0.0] * 25)
        m[0] = m[6] = m[12] = m[24] = 1.0
        m[18] = max(0.0, opacity)
        attrs = c_void_p()
        GdipCreateImageAttributes(byref(attrs))
        GdipSetImageAttributesColorMatrix(attrs, 0, True, m, None, 0)
        GdipDrawImageRectRect(self.g, img.bmp, x, y, w, h, 0, 0, img.w, img.h, UNIT_PIXEL, attrs, None, None)
        GdipDisposeImageAttributes(attrs)


def new_bitmap(w, h):
    bmp = c_void_p()
    GdipCreateBitmapFromScan0(int(w), int(h), 0, PIXEL_PARGB, None, byref(bmp))
    g = c_void_p()
    GdipGetImageGraphicsContext(bmp, byref(g))
    setup_graphics(g)
    return bmp, g


class Surface:
    """A 32-bit premultiplied DIB that GDI+ draws into and UpdateLayeredWindow shows."""

    def __init__(self, w, h):
        self.w, self.h = max(1, int(w)), max(1, int(h))
        bmi = BITMAPINFO()
        hd = bmi.bmiHeader
        hd.biSize = sizeof(BITMAPINFOHEADER)
        hd.biWidth = self.w
        hd.biHeight = -self.h
        hd.biPlanes = 1
        hd.biBitCount = 32
        self.hdc = CreateCompatibleDC(None)
        self.bits = c_void_p()
        self.hbm = CreateDIBSection(self.hdc, byref(bmi), 0, byref(self.bits), None, 0)
        self.old = SelectObject(self.hdc, self.hbm)
        self.bmp = c_void_p()
        GdipCreateBitmapFromScan0(self.w, self.h, self.w * 4, PIXEL_PARGB, self.bits, byref(self.bmp))
        self.g = c_void_p()
        GdipGetImageGraphicsContext(self.bmp, byref(self.g))
        setup_graphics(self.g)
        self.c = Canvas(self.g)

    def present(self, hwnd, x, y):
        GdipFlush(self.g, 1)
        GdiFlush()
        blend = BLENDFUNCTION(0, 0, 255, 1)
        UpdateLayeredWindow(hwnd, None, byref(wt.POINT(int(x), int(y))), byref(wt.SIZE(self.w, self.h)),
                            self.hdc, byref(wt.POINT(0, 0)), 0, byref(blend), ULW_ALPHA)

    def free(self):
        GdipDeleteGraphics(self.g)
        GdipDisposeImage(self.bmp)
        SelectObject(self.hdc, self.old)
        DeleteObject(self.hbm)
        DeleteDC(self.hdc)


_measure_canvas = None


def measure(s, fnt):
    global _measure_canvas
    if _measure_canvas is None:
        bmp, g = new_bitmap(4, 4)
        _measure_canvas = Canvas(g)
    return _measure_canvas.measure(s, fnt)


# =============================================================================
#  Icons
# =============================================================================

def pixels_to_img(raw, w, h, premultiplied=None):
    """raw: BGRA bytes, top-down."""
    raw = bytes(raw)
    alphas = raw[3::4]
    if not alphas or max(alphas) == 0:
        ba = bytearray(raw)
        ba[3::4] = b'\xff' * (w * h)
        raw = bytes(ba)
        premultiplied = True
    elif premultiplied is None:
        premultiplied = True
        for i in range(0, len(raw), 4):
            a = raw[i + 3]
            if raw[i] > a or raw[i + 1] > a or raw[i + 2] > a:
                premultiplied = False
                break
    buf = ctypes.create_string_buffer(raw, len(raw))
    src = c_void_p()
    if GdipCreateBitmapFromScan0(w, h, w * 4, PIXEL_PARGB if premultiplied else PIXEL_ARGB, buf, byref(src)) != 0:
        return None
    dst = c_void_p()
    GdipCloneBitmapAreaI(0, 0, w, h, PIXEL_PARGB, src, byref(dst))
    GdipDisposeImage(src)
    # GDI+ copies the pixels only when it has to convert them. A picture that's premultiplied already goes on reading
    # buf, so buf must live as long as the picture: without this, drawing it reads freed memory (it crashed that way
    # on 2026-12-20, with AnyDesk's icon on the dock)
    return Img(dst, w, h, buf if premultiplied else None) if dst else None


def hbitmap_to_img(hbm):
    try:
        bm = BITMAP()
        GetObjectW(hbm, sizeof(bm), byref(bm))
        w, h = bm.bmWidth, abs(bm.bmHeight)
        if w <= 0 or h <= 0:
            return None
        bmi = BITMAPINFO()
        hd = bmi.bmiHeader
        hd.biSize = sizeof(BITMAPINFOHEADER)
        hd.biWidth, hd.biHeight, hd.biPlanes, hd.biBitCount = w, -h, 1, 32
        buf = (c_ubyte * (w * h * 4))()
        hdc = GetDC(None)
        GetDIBits(hdc, hbm, 0, h, buf, byref(bmi), 0)
        ReleaseDC(None, hdc)
        return pixels_to_img(buf, w, h)
    finally:
        DeleteObject(hbm)


def shell_image(name, size):
    fac = shell_item(name, IID_IShellItemImageFactory)
    if not fac:
        return None
    try:
        hbm = wt.HBITMAP()
        # SIIGBF_ICONONLY | SIIGBF_BIGGERSIZEOK
        if vtcall(fac, 3, (wt.SIZE, c_int, POINTER(wt.HBITMAP)), wt.SIZE(size, size), 0x5, byref(hbm)) != 0 or not hbm:
            return None
        return hbitmap_to_img(hbm)
    except OSError:
        return None
    finally:
        com_release(fac)


def hicon_to_img(hicon, size):
    bmi = BITMAPINFO()
    hd = bmi.bmiHeader
    hd.biSize = sizeof(BITMAPINFOHEADER)
    hd.biWidth, hd.biHeight, hd.biPlanes, hd.biBitCount = size, -size, 1, 32

    def draw(flags):
        dc = CreateCompatibleDC(None)
        bits = c_void_p()
        hbm = CreateDIBSection(dc, byref(bmi), 0, byref(bits), None, 0)
        old = SelectObject(dc, hbm)
        ctypes.memset(bits, 0, size * size * 4)
        DrawIconEx(dc, 0, 0, hicon, size, size, 0, None, flags)
        GdiFlush()
        data = ctypes.string_at(bits, size * size * 4)
        SelectObject(dc, old)
        DeleteObject(hbm)
        DeleteDC(dc)
        return data

    img = draw(3)  # DI_NORMAL
    if max(img[3::4]) == 0:   # icon without alpha: build alpha from its mask
        mask = draw(1)  # DI_MASK (white = transparent)
        ba = bytearray(img)
        ba[3::4] = bytes(0 if mask[i] > 127 else 255 for i in range(0, len(mask), 4))
        img = bytes(ba)
        # premultiply is a no-op for 0/255 alpha except fully transparent pixels
        ba = bytearray(img)
        for i in range(0, len(ba), 4):
            if ba[i + 3] == 0:
                ba[i] = ba[i + 1] = ba[i + 2] = 0
        img = bytes(ba)
    return pixels_to_img(img, size, size, premultiplied=True)


def window_hicon(hwnd):
    res = ctypes.c_size_t()
    for typ in (1, 2, 0):   # ICON_BIG, ICON_SMALL2, ICON_SMALL
        if SendMessageTimeoutW(hwnd, WM_GETICON, typ, 0, SMTO_ABORTIFHUNG, 80, byref(res)) and res.value:
            return res.value
    for idx in (-14, -34):  # GCLP_HICON, GCLP_HICONSM
        v = GetClassLongPtrW(hwnd, idx)
        if v:
            return v
    return None


def letter_icon(name, size):
    bmp, g = new_bitmap(size, size)
    c = Canvas(g)
    h = sum(ord(ch) for ch in (name or '?')) % 6
    pairs = [(0xFF4F8DF7, 0xFF2456C7), (0xFF39C489, 0xFF158A5A), (0xFFF2884B, 0xFFCC4F1D),
             (0xFFB473F5, 0xFF7B3FCB), (0xFFF25C7A, 0xFFC02A4B), (0xFF4CC3D9, 0xFF1F8AA5)][h]
    m = size * 0.1
    c.fill_rrect_gradient(m, m, size - 2 * m, size - 2 * m, size * 0.22, pairs[0], pairs[1])
    c.text((name or '?')[:1].upper(), font('ui', size * 0.42, True), 0xFFFFFFFF, 0, 0, size, size, 1, 1)
    GdipDeleteGraphics(g)
    return Img(bmp, size, size)


def glyph_icon(char, size, color, em=0.56):
    bmp, g = new_bitmap(size, size)
    Canvas(g).text(char, font('icon', size * em), color, 0, 0, size, size, 1, 1)
    GdipDeleteGraphics(g)
    return Img(bmp, size, size)


def start_logo(size):
    bmp, g = new_bitmap(size, size)
    c = Canvas(g)
    logo = size * 0.74
    gap = logo * 0.07
    q = (logo - gap) / 2
    o = (size - logo) / 2
    for dx in (0, 1):
        for dy in (0, 1):
            x = o + dx * (q + gap)
            y = o + dy * (q + gap)
            c.fill_rrect_gradient(x, y, q, q, q * 0.12, 0xFF64D2FF, 0xFF0A62D6, o, o, o + logo, o + logo)
    GdipDeleteGraphics(g)
    return Img(bmp, size, size)


# =============================================================================
#  Config
# =============================================================================

DEFAULTS = {
    'icon_size': 30,
    'magnify': True,
    'magnify_amount': 0.45,
    'labels': True,
    'previews': True,
    'theme': 'auto',          # auto | dark | light
    'frosted': False,         # stronger tint (more frosted, less see-through)
    'corner_radius': 18,      # in effective pixels; Mac-like. Needs live glass (otherwise Windows' 8 is used)
    'autohide': True,         # hide only while the active window needs the space
    'reserve_space': False,   # reserving space shrinks the desktop, which rearranges desktop icons
    'hide_windows_taskbar': True,
    'show_search': True,
    'show_taskview': False,
    'show_battery_percent': True,
    'show_date': True,
    'show_settings_button': True,   # a gear at the right end that opens the dock's menu
    'fix_stuck_on_top': True,   # an app's window stuck always-on-top hides apps the dock opens: turn that off
    'show_speed': True,       # internet speed (download / upload) left of the Wi-Fi icon
    'touchpad_corners': {},   # e.g. {"top-left": "shell:AppsFolder\\<app id>"}: a quick tap there opens it
    'touchpad_double_tap': False,
    'touchpad_edge_swipes': True,   # slide along the touchpad's top edge: volume; bottom edge: brightness
    'touchpad_slide_speed': 'normal',   # slow | normal | fast
    'touchpad_slide_reverse': False,    # true: sliding left turns volume and brightness up
    'touchpad_holds': {},     # e.g. {"bottom-left": "glassdock:play-pause"}: press and hold a corner
    'show_cpu_ram': True,     # CPU and memory use, left of the internet speed
    'speed_bits': False,      # false: KB/s, then MB/s from 1024 KB/s; true: Mbps
    'last_app_hotkey': 'ctrl+alt+shift+L',   # jumps straight to the last app (map a 4-finger swipe to it)
    'switch_animation': True,
    'start_with_windows': False,
    'margin': 8,
    'pins': None,
}

KNOWN_EXE = {
    'microsoft.windows.explorer': os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'explorer.exe'),
}


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update(data)
    except FileNotFoundError:
        pass
    except Exception as e:
        log('config unreadable, using defaults:', e)
    if not isinstance(cfg.get('pins'), list):
        cfg['pins'] = default_pins()
        save_config(cfg)
    return cfg


_saved_mtime = [0.0]


def save_config(cfg):
    try:
        tmp = CONFIG_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)
        _saved_mtime[0] = os.path.getmtime(CONFIG_PATH)
    except Exception as e:
        log('could not save config:', e)


def windows_taskbar_pins():
    """Pins of the real Windows taskbar, in order."""
    folder = os.path.join(os.environ.get('APPDATA', ''), r'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar')
    order = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\Taskband') as k:
            blob = winreg.QueryValueEx(k, 'Favorites')[0]
        found = []
        for start in (0, 1):
            text = blob[start:len(blob) - ((len(blob) - start) % 2)].decode('utf-16-le', 'ignore')
            for m in re.finditer(r'[\x20-\x7e]{4,}', text):
                found.append((m.start() * 2 + start, m.group()))
        found.sort()
        for _, sname in found:
            if sname.lower().endswith('.lnk') or re.match(r'^[\w.\-]+_[a-z0-9]{13}![\w.\-]+$', sname):
                if sname not in order:
                    order.append(sname)
    except OSError:
        pass
    pins = []
    lnks = []
    try:
        lnks = [f for f in os.listdir(folder) if f.lower().endswith('.lnk')]
    except OSError:
        pass
    rank = {n.lower(): i for i, n in enumerate(order)}
    lnks.sort(key=lambda n: rank.get(n.lower(), 999))
    for f in lnks:
        path = os.path.join(folder, f)
        pins.append({'name': f[:-4], 'path': path, 'aumid': parsing_property(path, PKEY_AppUserModel_ID)})
    for sname in order:
        if '!' in sname and shell_item_exists('shell:AppsFolder\\' + sname):
            pins.append({'name': shell_display_name('shell:AppsFolder\\' + sname) or sname, 'aumid': sname})
    return pins


def pin_key(p):
    return 'pin:' + (p.get('aumid') or p.get('path') or p.get('name') or '?').lower()


def default_pins():
    pins, seen = [], set()

    def add(p):
        ids = {pin_key(p)}
        if p.get('aumid'):
            ids.add('aumid:' + p['aumid'].lower())
        if ids & seen:
            return
        seen.update(ids)
        pins.append(p)

    add({'name': 'File Explorer', 'aumid': 'Microsoft.Windows.Explorer'})
    for p in windows_taskbar_pins():
        add(p)
    for name, aumid in (('Microsoft Edge', 'MSEdge'), ('Google Chrome', 'Chrome')):
        if shell_item_exists('shell:AppsFolder\\' + aumid):
            add({'name': name, 'aumid': aumid})
    return pins


APPROVED_KEY = r'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run'


def autostart_blocked():
    """True when the dock is switched off in Windows' own start-up list (Settings > Apps > Startup, or Task Manager),
    where it's listed as "Python". The Run entry stays, but Windows skips it. An odd first byte means off."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            v = winreg.QueryValueEx(k, APP)[0]
        return bool(v) and bool(v[0] & 1)
    except OSError:
        return False


def unblock_autostart():
    """Switch the dock back on in Windows' own start-up list."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, APP, 0, winreg.REG_BINARY, bytes([2]) + bytes(11))
    except OSError as e:
        log("could not switch auto-start on in Windows' start-up list:", e)


def set_autostart(enable):
    key = r'Software\Microsoft\Windows\CurrentVersion\Run'
    pyw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    if not os.path.exists(pyw):
        pyw = sys.executable
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, '"%s" "%s"' % (pyw, LAUNCHER))
            else:
                try:
                    winreg.DeleteValue(k, APP)
                except FileNotFoundError:
                    pass
    except OSError as e:
        log('autostart change failed:', e)


# =============================================================================
#  Theme
# =============================================================================

def system_light_theme():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            return winreg.QueryValueEx(k, 'SystemUsesLightTheme')[0] == 1
    except OSError:
        return False


def accent_color(light):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\Accent') as k:
            pal = winreg.QueryValueEx(k, 'AccentPalette')[0]
        i = 4 if light else 1
        r, g, b = pal[i * 4], pal[i * 4 + 1], pal[i * 4 + 2]
        return 0xFF000000 | (r << 16) | (g << 8) | b
    except (OSError, IndexError):
        return 0xFF0067C0 if light else 0xFF4CC2FF


def transparency_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            return winreg.QueryValueEx(k, 'EnableTransparency')[0] != 0
    except OSError:
        return True


class Theme:
    def __init__(self, cfg):
        mode = cfg.get('theme', 'auto')
        self.light = system_light_theme() if mode == 'auto' else (mode == 'light')
        frosted = bool(cfg.get('frosted'))
        clear = transparency_enabled()          # with transparency off, Windows shows no blur: stay readable
        self.accent = accent_color(self.light)
        self.flash = 0xFFFFB13B
        if not self.light:
            tint = 0xEE if not clear else (0x84 if frosted else 0x3C)
            self.fill = (tint << 24) | 0x16161C                   # glass tint
            self.glaze_top, self.glaze_bottom = 0x1AFFFFFF, 0x04FFFFFF   # light falling on the glass
            self.sheen_a, self.sheen_b = 0x24FFFFFF, 0x00FFFFFF          # glossy upper half
            self.rim_top, self.rim_bottom = 0xA8FFFFFF, 0x1CFFFFFF       # bright edge, strongest on top
            self.border = 0x40FFFFFF
            self.outline = 0x4D000000
            self.text, self.text2, self.dim = 0xFFFFFFFF, 0xCCFFFFFF, 0x55FFFFFF
            self.hover, self.pressed = 0x1FFFFFFF, 0x12FFFFFF
            self.sep, self.dot = 0x33FFFFFF, 0xA0FFFFFF
            self.label_bg, self.label_border, self.label_text = 0xEE2A2A2E, 0x2AFFFFFF, 0xFFFFFFFF
            self.panel_fill = 0xEE1E1E22 if not clear else 0x8A1A1A20
            self.card_hover = 0x1AFFFFFF
            self.blur_tint = 0x60202020   # AABBGGRR for acrylic (standard-blur fallback)
        else:
            tint = 0xF0 if not clear else (0x96 if frosted else 0x40)
            self.fill = (tint << 24) | 0xF7F7FA
            self.glaze_top, self.glaze_bottom = 0x4DFFFFFF, 0x12FFFFFF
            self.sheen_a, self.sheen_b = 0x4DFFFFFF, 0x00FFFFFF
            self.rim_top, self.rim_bottom = 0xF2FFFFFF, 0x5CFFFFFF
            self.border = 0x99FFFFFF
            self.outline = 0x2B000000
            self.text, self.text2, self.dim = 0xFF1B1B1F, 0xB3000000, 0x45000000
            self.hover, self.pressed = 0x18000000, 0x0E000000
            self.sep, self.dot = 0x2A000000, 0x8A000000
            self.label_bg, self.label_border, self.label_text = 0xF5FAFAFB, 0x1C000000, 0xFF1B1B1F
            self.panel_fill = 0xF0F5F5F7 if not clear else 0xA6F5F5F7
            self.card_hover = 0x14000000
            self.blur_tint = 0x60F5F5F5
        self.frosted = frosted
        # adaptive tint: clear over dark backgrounds, smokier over bright ones (dark theme), and the reverse in light
        if not self.light:
            self._tint_rgb = 0x16161C
            self._tint_range = (0xEE, 0xEE) if not clear else ((0x84, 0xB4) if frosted else (0x3C, 0xA0))
        else:
            self._tint_rgb = 0xF7F7FA
            self._tint_range = (0xF0, 0xF0) if not clear else ((0x96, 0xC4) if frosted else (0x40, 0xAC))

    def tint(self, luma):
        """Glass tint for a backdrop of average brightness `luma` (0..1, None if unknown)."""
        lo, hi = self._tint_range
        if luma is None:
            k = 0.0
        elif not self.light:
            k = min(1.0, max(0.0, (luma - 0.30) / 0.50))
        else:
            k = min(1.0, max(0.0, (0.70 - luma) / 0.50))
        return (int(lo + (hi - lo) * k) << 24) | self._tint_rgb


def sample_luma(rects):
    """Average brightness (0..1) of screen strips; used to adapt the glass tint to what's behind the dock."""
    hdc = GetDC(None)
    weighted, count = 0.0, 0
    try:
        for x, y, w, h in rects:
            w, h = int(w), int(h)
            if w <= 0 or h <= 0:
                continue
            mem = CreateCompatibleDC(hdc)
            bmp = CreateCompatibleBitmap(hdc, w, h)
            old = SelectObject(mem, bmp)
            BitBlt(mem, 0, 0, w, h, hdc, int(x), int(y), 0x00CC0020)   # SRCCOPY
            bmi = BITMAPINFO()
            hd = bmi.bmiHeader
            hd.biSize = sizeof(BITMAPINFOHEADER)
            hd.biWidth, hd.biHeight, hd.biPlanes, hd.biBitCount = w, -h, 1, 32
            buf = (c_ubyte * (w * h * 4))()
            GetDIBits(mem, bmp, 0, h, buf, byref(bmi), 0)
            SelectObject(mem, old)
            DeleteObject(bmp)
            DeleteDC(mem)
            data = bytes(buf)
            weighted += (0.0722 * sum(data[0::4]) + 0.7152 * sum(data[1::4]) + 0.2126 * sum(data[2::4])) / 255.0
            count += w * h
    finally:
        ReleaseDC(None, hdc)
    return weighted / count if count else None


def set_blur(hwnd, theme):
    """Ask DWM to blur whatever is behind the window."""
    if theme.frosted:
        accent = ACCENTPOLICY(4, 2, theme.blur_tint, 0)   # ACCENT_ENABLE_ACRYLICBLURBEHIND
    else:
        accent = ACCENTPOLICY(3, 0, 0, 0)                  # ACCENT_ENABLE_BLURBEHIND
    data = WINCOMPATTRDATA(19, ctypes.cast(byref(accent), c_void_p), sizeof(accent))
    try:
        SetWindowCompositionAttribute(hwnd, byref(data))
    except Exception as e:
        log('blur unavailable:', e)


# =============================================================================
#  Live glass: Windows.UI.Composition host backdrop, clipped to any rounded shape
#  (the DWM blur above can only be rounded by Windows itself, at a small fixed radius)
# =============================================================================

class Vector2(Structure):
    _fields_ = [('X', c_float), ('Y', c_float)]


class DispatcherQueueOptions(Structure):
    _fields_ = [('dwSize', DWORD), ('threadType', c_int), ('apartmentType', c_int)]


WS_EX_NOREDIRECTIONBITMAP = 0x00200000
DWMWA_USE_HOSTBACKDROPBRUSH = 17
# interface IDs and vtable slots come from Windows.UI.winmd (slot 6 = first method after IInspectable)
COMP_IIDS = {name: guid(g) for name, g in {
    'ICompositor': 'B403CA50-7F8C-4E83-985F-CC45060036D8',
    'ICompositor3': 'C9DD8EF0-6EB1-4E3C-A658-675D9C64D4AB',
    'ICompositor5': '48EA31AD-7FCD-4076-A79C-90CC4B852C9B',
    'ICompositor6': '7A38B2BD-CEC8-4EEB-830F-D8D07AEDEBC3',
    'ICompositorDesktopInterop': '29E691FA-4567-4DCA-B319-D0F207EB6807',
    'ICompositionTarget': 'A1BEA8BA-D726-4663-8129-6B5E7927FFA6',
    'IVisual': '117E202D-A859-4C89-873B-C2AA566788E3',
    'ICompositionBrush': 'AB0D7608-30C0-40E9-B568-B60A6BD1FB46',
    'ICompositionClip': '1CCD2A52-CFC7-4ACE-9983-146BB8EB6A3C',
    'ICompositionGeometry': 'E985217C-6A17-4207-ABD8-5FD3DD612A9D',
}.items()}


class Composition:
    """One compositor per process (it needs a DispatcherQueue on this thread, which our message loop serves)."""

    def __init__(self):
        self.ok = False
        try:
            combase = ctypes.WinDLL('combase')
            coremsg = ctypes.WinDLL('CoreMessaging')
            create_dq = fn(coremsg, 'CreateDispatcherQueueController', HRESULT, DispatcherQueueOptions,
                           POINTER(c_void_p))
            make_hstring = fn(combase, 'WindowsCreateString', HRESULT, wt.LPCWSTR, ctypes.c_uint32, POINTER(c_void_p))
            activate = fn(combase, 'RoActivateInstance', HRESULT, c_void_p, POINTER(c_void_p))
            self.dq = c_void_p()
            hr = create_dq(DispatcherQueueOptions(sizeof(DispatcherQueueOptions), 2, 0), byref(self.dq))  # this thread
            if hr != 0:
                raise OSError('DispatcherQueue %x' % (hr & 0xFFFFFFFF))
            name = 'Windows.UI.Composition.Compositor'
            hs = c_void_p()
            make_hstring(name, len(name), byref(hs))
            self.insp = c_void_p()
            hr = activate(hs, byref(self.insp))
            if hr != 0 or not self.insp:
                raise OSError('Compositor %x' % (hr & 0xFFFFFFFF))
            self.c1 = self.qi(self.insp, 'ICompositor')
            self.c3 = self.qi(self.insp, 'ICompositor3')
            self.c5 = self.qi(self.insp, 'ICompositor5')
            self.c6 = self.qi(self.insp, 'ICompositor6')
            self.interop = self.qi(self.insp, 'ICompositorDesktopInterop')
            self.ok = True
        except Exception as e:
            log('live glass unavailable, using the standard blur:', e)

    @staticmethod
    def qi(obj, name):
        out = c_void_p()
        hr = vtcall(obj, 0, (POINTER(GUID), POINTER(c_void_p)), byref(COMP_IIDS[name]), byref(out))
        if hr != 0 or not out:
            raise OSError('%s unavailable (%x)' % (name, hr & 0xFFFFFFFF))
        return out

    @staticmethod
    def call(obj, slot, types, *args):
        hr = vtcall(obj, slot, types, *args)
        if hr != 0:
            raise OSError('composition call %d failed (%x)' % (slot, hr & 0xFFFFFFFF))

    def backdrop(self, hwnd):
        if not self.ok:
            return None
        try:
            return Backdrop(self, hwnd)
        except Exception as e:
            log('live glass failed for a window:', e)
            return None


class Backdrop:
    """A window-sized sprite painted with the blurred desktop behind it, clipped to a rounded rectangle."""

    def __init__(self, comp, hwnd):
        q, call = comp.qi, comp.call
        dwm_set(hwnd, DWMWA_USE_HOSTBACKDROPBRUSH, 1)
        target = c_void_p()
        call(comp.interop, 3, (HWND, BOOL, POINTER(c_void_p)), hwnd, True, byref(target))   # CreateDesktopWindowTarget
        self.target = q(target, 'ICompositionTarget')
        sprite = c_void_p()
        call(comp.c1, 22, (POINTER(c_void_p),), byref(sprite))                  # CreateSpriteVisual
        brush = c_void_p()
        call(comp.c3, 6, (POINTER(c_void_p),), byref(brush))                    # CreateHostBackdropBrush
        call(sprite, 7, (c_void_p,), q(brush, 'ICompositionBrush'))            # ISpriteVisual.put_Brush
        self.visual = q(sprite, 'IVisual')
        self.geom = c_void_p()
        call(comp.c5, 20, (POINTER(c_void_p),), byref(self.geom))               # CreateRoundedRectangleGeometry
        clip = c_void_p()
        call(comp.c6, 7, (c_void_p, POINTER(c_void_p)), q(self.geom, 'ICompositionGeometry'), byref(clip))
        call(self.visual, 15, (c_void_p,), q(clip, 'ICompositionClip'))        # IVisual.put_Clip
        call(self.target, 7, (c_void_p,), self.visual)                          # ICompositionTarget.put_Root
        self.keep = (target, sprite, brush, clip)
        self.call = call
        self.shape = None

    def set_shape(self, w, h, r):
        if self.shape == (w, h, r):
            return
        self.shape = (w, h, r)
        self.call(self.visual, 36, (Vector2,), Vector2(w, h))                   # IVisual.put_Size
        self.call(self.geom, 11, (Vector2,), Vector2(w, h))                     # geometry put_Size
        self.call(self.geom, 7, (Vector2,), Vector2(r, r))                      # geometry put_CornerRadius


def apply_menu_theme(light):
    if not uxtheme:
        return
    try:
        set_mode = uxtheme[135]
        set_mode.restype, set_mode.argtypes = c_int, [c_int]
        set_mode(3 if light else 2)   # ForceLight / ForceDark
        flush = uxtheme[136]
        flush.restype, flush.argtypes = None, []
        flush()
    except Exception:
        pass


# =============================================================================
#  System status: network, volume, battery, clock
# =============================================================================

class DOT11_SSID(Structure):
    _fields_ = [('uSSIDLength', c_ulong), ('ucSSID', c_ubyte * 32)]


class WLAN_ASSOCIATION_ATTRIBUTES(Structure):
    _fields_ = [('dot11Ssid', DOT11_SSID), ('dot11BssType', c_int), ('dot11Bssid', c_ubyte * 6),
                ('dot11PhyType', c_int), ('uDot11PhyIndex', c_ulong), ('wlanSignalQuality', c_ulong),
                ('ulRxRate', c_ulong), ('ulTxRate', c_ulong)]


class WLAN_SECURITY_ATTRIBUTES(Structure):
    _fields_ = [('bSecurityEnabled', BOOL), ('bOneXEnabled', BOOL), ('dot11AuthAlgorithm', c_int),
                ('dot11CipherAlgorithm', c_int)]


class WLAN_CONNECTION_ATTRIBUTES(Structure):
    _fields_ = [('isState', c_int), ('wlanConnectionMode', c_int), ('strProfileName', wt.WCHAR * 256),
                ('wlanAssociationAttributes', WLAN_ASSOCIATION_ATTRIBUTES),
                ('wlanSecurityAttributes', WLAN_SECURITY_ATTRIBUTES)]


class WLAN_INTERFACE_INFO(Structure):
    _fields_ = [('InterfaceGuid', GUID), ('strInterfaceDescription', wt.WCHAR * 256), ('isState', c_int)]


class WLAN_INTERFACE_INFO_LIST(Structure):
    _fields_ = [('dwNumberOfItems', DWORD), ('dwIndex', DWORD), ('InterfaceInfo', WLAN_INTERFACE_INFO * 1)]


if wlanapi:
    WlanOpenHandle = fn(wlanapi, 'WlanOpenHandle', DWORD, DWORD, c_void_p, POINTER(DWORD), POINTER(HANDLE))
    WlanEnumInterfaces = fn(wlanapi, 'WlanEnumInterfaces', DWORD, HANDLE, c_void_p,
                            POINTER(POINTER(WLAN_INTERFACE_INFO_LIST)))
    WlanQueryInterface = fn(wlanapi, 'WlanQueryInterface', DWORD, HANDLE, POINTER(GUID), c_int, c_void_p,
                            POINTER(DWORD), POINTER(c_void_p), POINTER(c_int))
    WlanFreeMemory = fn(wlanapi, 'WlanFreeMemory', None, c_void_p)


class SysInfo:
    def __init__(self):
        self.audio = self._create(CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator)
        # net: wifi | ethernet | offline; signal: 0..100 or None if unknown; net_name: as Windows lists the network
        self._network = ('offline', '', None, False, '')
        self.net, self.ssid, self.signal, self.internet, self.net_name = self._network
        self._net_ask, self._net_first = threading.Event(), threading.Event()
        threading.Thread(target=self._watch_network, name='network', daemon=True).start()
        self.volume = None        # 0..1, None = no device
        self.muted = False
        self.battery = None       # (percent, charging, saver) or None
        self.time_s = self.date_s = self.long_date = ''
        self.speed_on, self.bits = True, False   # set from the settings by Dock.relayout
        self.down = self.up = 0.0                # bytes a second, over the last tick
        self.down_s = self.up_s = ''             # as shown on the dock
        self._if_bytes, self._if_t = None, 0.0   # each counted interface's (in, out) at the last reading
        self.mic = None                          # microphone: True on, False muted, None if there's none
        self.cpu = None                          # percent of all cores, over the last tick
        self.ram = None                          # (percent in use, bytes in use, bytes in all)
        self.cpu_s = self.ram_s = ''             # as shown on the dock
        self._cpu_t = None                       # (idle, kernel + user) time at the last reading

    @staticmethod
    def _create(clsid, iid):
        p = c_void_p()
        try:
            if CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid), byref(p)) == 0 and p:
                return p
        except OSError:
            pass
        return None

    def snapshot(self):
        return (self.net, self.ssid, self.signal, self.internet, self.volume, self.muted, self.battery,
                self.time_s, self.date_s, self.down_s, self.up_s, self.cpu_s, self.ram_s)

    def poll_load(self):
        """CPU use over the last tick (Windows' idle, kernel and user times for all cores; kernel time includes
        idle) and memory in use, as Task Manager's Performance page counts them. Two cheap calls."""
        i, k, u = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if GetSystemTimes(byref(i), byref(k), byref(u)):
            cur = (i.value, k.value + u.value)
            prev, self._cpu_t = self._cpu_t, cur
            if prev and cur[1] > prev[1]:
                total, idle = cur[1] - prev[1], cur[0] - prev[0]
                self.cpu = max(0.0, min(100.0, 100.0 * (total - idle) / total))
        ms = MEMORYSTATUSEX()
        ms.dwLength = sizeof(ms)
        if GlobalMemoryStatusEx(byref(ms)):
            self.ram = (int(ms.dwMemoryLoad), ms.ullTotalPhys - ms.ullAvailPhys, ms.ullTotalPhys)
        self.cpu_s = '%d%%' % round(self.cpu) if self.cpu is not None else '–'
        self.ram_s = '%d%%' % self.ram[0] if self.ram else '–'

    def set_speed_options(self, on, bits):
        self.speed_on, self.bits = bool(on), bool(bits)
        if not self.speed_on:
            self._if_bytes = None
        self.down_s = format_speed(self.down, self.bits) if self.speed_on else ''
        self.up_s = format_speed(self.up, self.bits) if self.speed_on else ''

    def poll_speed(self):
        """Download and upload speed over the last tick, from Windows' own traffic counters (GetIfTable2). Only
        real adapters count: hardware interfaces that are up and aren't filter layers (QoS, firewall and Wi-Fi
        filters repeat the same bytes on the same adapter). Each interface is compared with its own last reading,
        so an adapter that connects or resets doesn't show its whole history as one burst."""
        self.delta = (0, 0)
        if not iphlpapi:
            return
        now, cur = time.perf_counter(), {}
        try:
            p = c_void_p()
            if GetIfTable2(byref(p)) == 0 and p:
                try:
                    for r in (MIB_IF_ROW2 * c_ulong.from_address(p.value).value).from_address(p.value + 8):
                        if r.Flags & 1 and not r.Flags & 2 and r.OperStatus == 1 and r.Type != 24:  # 24 = loopback
                            cur[r.InterfaceLuid] = (r.InOctets, r.OutOctets)
                finally:
                    FreeMibTable(p)
        except Exception:
            # this runs inside the 1 s tick, which also keeps the Windows taskbar hidden: never let it fail that
            if not getattr(self, '_speed_err', False):
                self._speed_err = True
                log('internet speed unavailable:', traceback.format_exc())
            self.down_s = self.up_s = ''
            return
        prev, dt = self._if_bytes, now - self._if_t
        self._if_bytes, self._if_t = cur, now
        down = up = 0
        if prev is not None and dt > 0:
            for luid, (i, o) in cur.items():
                if luid in prev:
                    down += max(0, i - prev[luid][0])
                    up += max(0, o - prev[luid][1])
            self.delta = (down, up)       # bytes since the last tick (for the per-network data totals)
            down, up = down / dt, up / dt
        self.down, self.up = float(down), float(up)
        if self.speed_on:
            self.down_s, self.up_s = format_speed(self.down, self.bits), format_speed(self.up, self.bits)
        else:
            self.down_s = self.up_s = ''

    def poll_all(self):
        self.poll_clock()
        self.poll_volume()
        self._net_first.wait(0.7)      # the first answer about the network usually comes at once
        self.take_network()
        self.poll_battery()

    def poll_clock(self):
        buf = ctypes.create_unicode_buffer(80)
        GetTimeFormatEx(None, 0x2, None, None, buf, 80)       # TIME_NOSECONDS
        self.time_s = buf.value
        GetDateFormatEx(None, 0x1, None, None, buf, 80, None)  # DATE_SHORTDATE
        self.date_s = buf.value
        GetDateFormatEx(None, 0x2, None, None, buf, 80, None)  # DATE_LONGDATE
        self.long_date = buf.value

    def poll_volume(self):
        vol, muted = None, False
        if self.audio:
            dev = c_void_p()
            try:
                if vtcall(self.audio, 4, (c_int, c_int, POINTER(c_void_p)), 0, 0, byref(dev)) == 0 and dev:
                    ep = c_void_p()
                    if vtcall(dev, 3, (POINTER(GUID), DWORD, c_void_p, POINTER(c_void_p)),
                              byref(IID_IAudioEndpointVolume), CLSCTX_ALL, None, byref(ep)) == 0 and ep:
                        f, m = c_float(), BOOL()
                        vtcall(ep, 9, (POINTER(c_float),), byref(f))
                        vtcall(ep, 15, (POINTER(BOOL),), byref(m))
                        vol, muted = round(f.value, 3), bool(m.value)
                        com_release(ep)
            except OSError:
                pass
            finally:
                com_release(dev)
        self.volume, self.muted = vol, muted

    def _with_endpoint(self, action, flow=0, role=0):
        """Run action(IAudioEndpointVolume) on the default speakers (flow 0) or microphone (flow 1). Role 0 is
        the default device, 2 the default device for calls."""
        if not self.audio:
            return
        dev = c_void_p()
        try:
            if vtcall(self.audio, 4, (c_int, c_int, POINTER(c_void_p)), flow, role, byref(dev)) == 0 and dev:
                ep = c_void_p()
                if vtcall(dev, 3, (POINTER(GUID), DWORD, c_void_p, POINTER(c_void_p)),
                          byref(IID_IAudioEndpointVolume), CLSCTX_ALL, None, byref(ep)) == 0 and ep:
                    try:
                        action(ep)
                    finally:
                        com_release(ep)
        except OSError:
            pass
        finally:
            com_release(dev)

    def set_volume(self, level):
        level = max(0.0, min(1.0, level))
        self._with_endpoint(lambda ep: vtcall(ep, 7, (c_float, c_void_p), level, None))  # SetMasterVolumeLevelScalar
        if level > 0 and self.muted:
            self.set_mute(False)
        self.volume = level

    def set_mute(self, muted):
        self._with_endpoint(lambda ep: vtcall(ep, 14, (BOOL, c_void_p), bool(muted), None))   # SetMute
        self.muted = bool(muted)

    def poll_mic(self):
        got = []

        def read(ep):
            m = BOOL()
            if vtcall(ep, 15, (POINTER(BOOL),), byref(m)) == 0:                  # GetMute
                got.append(not m.value)
        self._with_endpoint(read, flow=1)
        self.mic = got[0] if got else None

    def set_mic(self, on):
        """Mute or unmute the microphone: the default one, and the default for calls if that's another one."""
        for role in (0, 2):
            self._with_endpoint(lambda ep: vtcall(ep, 14, (BOOL, c_void_p), not on, None), flow=1, role=role)
        self.poll_mic()

    def poll_battery(self):
        st = SYSTEM_POWER_STATUS()
        if not GetSystemPowerStatus(byref(st)) or st.BatteryFlag & 128 or st.BatteryFlag == 255:
            self.battery = None
            return
        pct = st.BatteryLifePercent if st.BatteryLifePercent <= 100 else 100
        charging = st.ACLineStatus == 1
        self.battery = (int(pct), charging, st.SystemStatusFlag == 1)

    def _network_name(self):
        """Name of the connected network as Windows lists it (e.g. a Wi-Fi's name), from the Network List Manager.
        Unlike the SSID from wlanapi, this needs no location permission."""
        if not self.nlm:
            return ''
        enum, net = c_void_p(), c_void_p()
        try:
            if vtcall(self.nlm, 7, (c_int, POINTER(c_void_p)), 1, byref(enum)) != 0 or not enum:  # GetNetworks(CONNECTED)
                return ''
            fetched = c_ulong()
            if vtcall(enum, 8, (c_ulong, POINTER(c_void_p), POINTER(c_ulong)), 1, byref(net), byref(fetched)) == 0 \
                    and fetched.value and net:                                               # IEnumNetworks::Next
                # the description is the Wi-Fi's own name ("HOME_WIFI"), as Windows' usage history files it; the
                # name can carry a number Windows added ("HOME_WIFI 2")
                for slot in (9, 7):                                                  # GetDescription, GetName
                    b = c_void_p()
                    if vtcall(net, slot, (POINTER(c_void_p),), byref(b)) == 0 and b:
                        name = ctypes.wstring_at(b.value)
                        ctypes.windll.oleaut32.SysFreeString(b)
                        if name:
                            return name
        except OSError:
            pass
        finally:
            com_release(net)
            com_release(enum)
        return ''

    def _watch_network(self):
        """Which network you're on, asked on a thread: Windows can take long to answer (once over 20 s, with the Wi-Fi
        driver busy), and the dock used to stand still while it waited."""
        CoInitializeEx(None, 0)
        self.wlan = None
        if wlanapi:
            h, v = HANDLE(), DWORD()
            if WlanOpenHandle(2, None, byref(v), byref(h)) == 0:
                self.wlan = h
        self.nlm = self._create(CLSID_NetworkListManager, IID_INetworkListManager)
        while True:
            try:
                self._network = self._read_network()
            except Exception:
                log('network check failed:', traceback.format_exc())
                time.sleep(60)
            self._net_first.set()
            self._net_ask.wait()
            self._net_ask.clear()

    def poll_network(self):
        """Show the latest answer about the network, and ask for a new one."""
        self._net_ask.set()
        self.take_network()

    def take_network(self):
        self.net, self.ssid, self.signal, self.internet, self.net_name = self._network

    def _read_network(self):
        internet = False
        if self.nlm:
            conn = c_int()
            try:
                if vtcall(self.nlm, 13, (POINTER(c_int),), byref(conn)) == 0:
                    internet = bool(conn.value & 0x440)   # IPv4 / IPv6 internet
                    connected = bool(conn.value & 0x660)
                else:
                    connected = False
            except OSError:
                connected = False
        else:
            connected = True
        name, wifi = self._network_name(), self._wifi()
        if wifi is not None:
            return ('wifi',) + tuple(wifi) + (internet, name)
        return 'ethernet' if internet or connected else 'offline', '', None, internet, name

    def _wifi(self):
        if not self.wlan:
            return None
        plist = POINTER(WLAN_INTERFACE_INFO_LIST)()
        if WlanEnumInterfaces(self.wlan, None, byref(plist)) != 0 or not plist:
            return None
        try:
            n = plist.contents.dwNumberOfItems
            base = ctypes.addressof(plist.contents) + WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
            for i in range(n):
                info = WLAN_INTERFACE_INFO.from_address(base + i * sizeof(WLAN_INTERFACE_INFO))
                if info.isState != 1:   # wlan_interface_state_connected
                    continue
                size, data, vt_ = DWORD(), c_void_p(), c_int()
                if WlanQueryInterface(self.wlan, byref(info.InterfaceGuid), 7, None, byref(size), byref(data),
                                      byref(vt_)) == 0 and data:
                    try:
                        ca = WLAN_CONNECTION_ATTRIBUTES.from_address(data.value)
                        aa = ca.wlanAssociationAttributes
                        ln = min(32, aa.dot11Ssid.uSSIDLength)
                        ssid = bytes(aa.dot11Ssid.ucSSID[:ln]).decode('utf-8', 'replace') or ca.strProfileName
                        return ssid, int(aa.wlanSignalQuality)
                    finally:
                        WlanFreeMemory(data)
                return '', None
            return None
        finally:
            WlanFreeMemory(plist)


def battery_glyph(pct, charging):
    lvl = max(0, min(10, int(round(pct / 10.0))))
    if charging:
        return '\uEA93' if lvl == 10 else ('\uE83E' if lvl == 9 else chr(0xE85A + lvl))
    return '\uE83F' if lvl == 10 else chr(0xE850 + lvl)


def volume_glyph(vol, muted):
    if vol is None or muted or vol <= 0.001:
        return '\uE74F'
    return '\uE993' if vol < 0.34 else ('\uE994' if vol < 0.67 else '\uE995')


def wifi_glyph(signal):
    if signal is None or signal >= 75:
        return '\uE701'
    return '\uE874' if signal >= 50 else ('\uE873' if signal >= 25 else '\uE872')


DEMO = os.environ.get('GLASSDOCK_DEMO') == '1'   # for README screenshots: generic network names
_DEMO_NAMES = ['Home Wi-Fi', 'Office Wi-Fi', 'Phone hotspot', 'Café Wi-Fi', 'Library Wi-Fi', 'Hotel Wi-Fi',
               'Airport Wi-Fi', 'Train Wi-Fi', 'Campus Wi-Fi', 'Friend’s Wi-Fi', 'Guest Wi-Fi', 'Ethernet']
_demo_map = {}


def shown_net(name):
    """The network name to show: the real one, or a generic one in demo mode."""
    if not DEMO or not name:
        return name
    if name not in _demo_map:
        _demo_map[name] = _DEMO_NAMES[len(_demo_map) % len(_DEMO_NAMES)]
    return _demo_map[name]


def format_bytes(n):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unit == 'GB':
            return ('%.0f %s' if unit == 'B' or n >= 100 else '%.1f %s') % (n, unit)
        n /= 1024.0


USAGE_PATH = os.path.join(APP_DIR, 'usage.json')


class DataUsage:
    """Data used on each network (Wi-Fi by name, or Ethernet), per day, kept in usage.json on this PC, so every
    network's totals stay visible after you disconnect (Windows only shows the network you're on)."""

    def __init__(self):
        try:
            with open(USAGE_PATH, encoding='utf-8') as f:
                self.data = json.load(f)
        except Exception:
            self.data = {}
        self.dirty, self.saved_t = False, time.time()
        self.lock = threading.RLock()   # the import runs on its own thread; add() saves while holding it

    def add(self, network, down, up):
        if not network or not (down or up):
            return
        with self.lock:
            self._add(network, down, up)

    def _add(self, network, down, up):
        day = self.data.setdefault(network, {}).setdefault(time.strftime('%Y-%m-%d'), [0, 0])
        day[0] += int(down)
        day[1] += int(up)
        self.dirty = True
        if time.time() - self.saved_t > 60:
            self.save()

    def save(self):
        if not self.dirty:
            return
        try:
            tmp = USAGE_PATH + '.tmp'
            with self.lock:
                text = json.dumps(self.data)
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(text)
            os.replace(tmp, USAGE_PATH)
            self.dirty, self.saved_t = False, time.time()
        except Exception as e:
            log('could not save data usage:', e)

    def import_windows(self):
        """Merge in Windows' own per-network history (the last 59 days, every network it remembers), read by
        dev\\import_usage.ps1 through Windows' connectivity API. Each day keeps the larger of the two counts.
        Runs on a background thread at start-up (it takes a few seconds)."""
        script = os.path.join(os.path.dirname(SCRIPT), 'dev', 'import_usage.ps1')
        if not os.path.exists(script):
            return
        try:
            out = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script],
                                 capture_output=True, text=True, timeout=120,
                                 creationflags=0x08000000).stdout   # CREATE_NO_WINDOW
            win = json.loads(out.strip() or '{}')
        except Exception as e:
            log('data usage import failed:', e)
            return
        n = 0
        with self.lock:
            for net, days in win.items():
                mine = self.data.setdefault(net, {})
                for day, (d, u) in days.items():
                    old = mine.get(day, [0, 0])
                    if d + u > old[0] + old[1]:
                        mine[day] = [int(d), int(u)]
                        n += 1
        if n:
            self.dirty = True
            self.save()
        log('data usage: merged %d days from Windows for %d networks' % (n, len(win)))

    def since(self):
        """'6 Oct': the first day on record. Windows keeps only 59 days, so totals start there, not at the PC's
        first day; from then on the dock's own count keeps them growing."""
        with self.lock:
            days = [d for v in self.data.values() for d in v]
        if not days:
            return ''
        t = time.strptime(min(days), '%Y-%m-%d')
        return '%d %s' % (t.tm_mday, time.strftime('%b', t))

    def summary(self):
        """[(network, today, this month, all time, last 30 days)] in bytes (down + up), most used this month first.
        The last 30 days are today and the 29 days before it."""
        today, month = time.strftime('%Y-%m-%d'), time.strftime('%Y-%m')
        first30 = time.strftime('%Y-%m-%d', time.localtime(time.time() - 29 * 86400))
        rows = []
        with self.lock:
            data = {k: dict(v) for k, v in self.data.items()}
        for net, days in data.items():
            tot = lambda keep: sum(d + u for k, (d, u) in days.items() if keep(k))
            rows.append((net, tot(lambda k: k == today), tot(lambda k: k.startswith(month)), tot(lambda k: True),
                         tot(lambda k: k >= first30)))
        return sorted(rows, key=lambda r: (-r[2], -r[3]))


class _OPENFILENAMEW(Structure):
    _fields_ = [('lStructSize', DWORD), ('hwndOwner', HWND), ('hInstance', c_void_p), ('lpstrFilter', c_void_p),
                ('lpstrCustomFilter', c_void_p), ('nMaxCustFilter', DWORD), ('nFilterIndex', DWORD),
                ('lpstrFile', c_void_p), ('nMaxFile', DWORD), ('lpstrFileTitle', c_void_p), ('nMaxFileTitle', DWORD),
                ('lpstrInitialDir', c_void_p), ('lpstrTitle', c_void_p), ('Flags', DWORD), ('nFileOffset', wt.WORD),
                ('nFileExtension', wt.WORD), ('lpstrDefExt', c_void_p), ('lCustData', c_void_p), ('lpfnHook', c_void_p),
                ('lpTemplateName', c_void_p), ('pvReserved', c_void_p), ('dwReserved', DWORD), ('FlagsEx', DWORD)]


def list_start_apps():
    """Every app in the Start menu's All apps list, Store apps included: [(name, app ID)] sorted by name.
    Windows PowerShell's Get-StartApps (about half a second), so call it off the UI thread."""
    try:
        out = subprocess.run(['powershell.exe', '-NoProfile', '-Command',
                              '[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress'],
                             capture_output=True, timeout=60, creationflags=0x08000000).stdout   # CREATE_NO_WINDOW
        rows = json.loads(out.decode('utf-8', 'replace').strip() or '[]')
    except Exception as e:
        log('could not list Start menu apps:', e)
        return []
    if isinstance(rows, dict):
        rows = [rows]
    seen, apps = set(), []
    for r in rows:
        name, aid = (r.get('Name') or '').strip(), (r.get('AppID') or '').strip()
        if not name or not aid or name.lower() in seen or aid.lower().startswith(('http://', 'https://')):
            continue
        if re.search(r'\buninstall', name, re.I):
            continue
        seen.add(name.lower())
        apps.append((name, aid))
    return sorted(apps, key=lambda a: a[0].casefold())


def pick_file(title, start=None):
    """Windows' standard Open dialog for one existing file; returns its path or None. A shortcut comes back as the
    .lnk itself (not what it points to), so its own settings (arguments, profile, start folder) still apply."""
    filt = ctypes.create_unicode_buffer('Programs and shortcuts\0*.lnk;*.exe;*.url;*.bat;*.cmd;*.appref-ms\0'
                                        'All files\0*.*\0\0')
    buf = ctypes.create_unicode_buffer(1024)
    t = ctypes.create_unicode_buffer(title)
    d = ctypes.create_unicode_buffer(start or os.path.join(os.environ.get('USERPROFILE', ''), 'Desktop'))
    ofn = _OPENFILENAMEW()
    ofn.lStructSize = sizeof(ofn)
    ofn.lpstrFilter = ctypes.addressof(filt)
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.addressof(buf)
    ofn.nMaxFile = len(buf)
    ofn.lpstrInitialDir = ctypes.addressof(d)
    ofn.lpstrTitle = ctypes.addressof(t)
    # OFN_EXPLORER | OFN_NODEREFERENCELINKS | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR
    ofn.Flags = 0x00080000 | 0x00100000 | 0x00001000 | 0x00000800 | 0x00000008
    comdlg = ctypes.WinDLL('comdlg32')
    comdlg.GetOpenFileNameW.argtypes = [POINTER(_OPENFILENAMEW)]

    def bring_forward():
        # The dock never takes focus, so Windows opens the dialog behind your windows, at the screen's corner.
        # Centre it and bring it to the front as soon as it exists.
        for _ in range(150):
            h = FindWindowW('#32770', title)
            if h and IsWindowVisible(h):
                break
            time.sleep(0.02)
        else:
            return
        r = wt.RECT()
        GetWindowRect(h, byref(r))
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)   # the main screen
        SetWindowPos(h, None, max(0, (sw - (r.right - r.left)) // 2), max(0, (sh - (r.bottom - r.top)) // 2 - 40),
                     0, 0, SWP_NOSIZE | 0x0004)   # SWP_NOZORDER
        send_empty_input()
        SetForegroundWindow(h)
        if GetForegroundWindow() != h:
            keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
            SetForegroundWindow(h)
            keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        if GetForegroundWindow() != h:
            SwitchToThisWindow(h, True)
    threading.Thread(target=bring_forward, daemon=True).start()
    if not comdlg.GetOpenFileNameW(byref(ofn)):
        return None
    return buf.value or None


class _BT_FIND_RADIO_PARAMS(Structure):
    _fields_ = [('dwSize', DWORD)]


_has_bluetooth = False


def bluetooth_on():
    """True if the Bluetooth radio is on, False if it's off, None if this PC has no Bluetooth. Asks Windows'
    Bluetooth API (instant): an off radio either isn't listed or doesn't accept connections."""
    global _has_bluetooth
    try:
        bt = ctypes.WinDLL('BluetoothApis')
    except OSError:
        return None
    bt.BluetoothFindFirstRadio.restype = HANDLE
    bt.BluetoothFindFirstRadio.argtypes = [c_void_p, POINTER(HANDLE)]
    bt.BluetoothIsConnectable.argtypes = [HANDLE]
    bt.BluetoothFindRadioClose.argtypes = [HANDLE]
    p = _BT_FIND_RADIO_PARAMS(sizeof(_BT_FIND_RADIO_PARAMS))
    radio = HANDLE()
    find = bt.BluetoothFindFirstRadio(byref(p), byref(radio))
    if not find:
        # no radio listed: either no Bluetooth at all, or it's switched off (then Windows' other list still has it;
        # asking that takes a second, so once is enough)
        if not _has_bluetooth:
            _has_bluetooth = radio_switch('Bluetooth', 'state') in ('on', 'off', 'disabled')
        return False if _has_bluetooth else None
    _has_bluetooth = True
    try:
        return bool(bt.BluetoothIsConnectable(radio))
    finally:
        CloseHandle(radio)
        bt.BluetoothFindRadioClose(find)


def radio_switch(kind, want):
    """Turn a radio ('Bluetooth' or 'WiFi') 'on' or 'off', or just read its 'state', with Windows' radio API, through
    dev\\bt_radio.ps1, like Windows' own tiles. Returns the state after ('on', 'off', ...), or None. Takes about a
    second, so call it off the UI thread."""
    script = os.path.join(os.path.dirname(SCRIPT), 'dev', 'bt_radio.ps1')
    try:
        out = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script, want, kind],
                             capture_output=True, text=True, timeout=30,
                             creationflags=0x08000000).stdout   # CREATE_NO_WINDOW
        return out.strip().splitlines()[-1] if out.strip() else None
    except Exception as e:
        log('%s %s failed:' % (kind, want), e)
        return None


# ---------------------------------------------------------------- Wi-Fi networks around you

class WLAN_AVAILABLE_NETWORK(Structure):
    _fields_ = [('strProfileName', wt.WCHAR * 256), ('dot11Ssid', DOT11_SSID), ('dot11BssType', c_int),
                ('uNumberOfBssids', c_ulong), ('bNetworkConnectable', BOOL), ('wlanNotConnectableReason', c_ulong),
                ('uNumberOfPhyTypes', c_ulong), ('dot11PhyTypes', c_int * 8), ('bMorePhyTypes', BOOL),
                ('wlanSignalQuality', c_ulong), ('bSecurityEnabled', BOOL), ('dot11DefaultAuthAlgorithm', c_int),
                ('dot11DefaultCipherAlgorithm', c_int), ('dwFlags', DWORD), ('dwReserved', DWORD)]


class WLAN_CONNECTION_PARAMETERS(Structure):
    _fields_ = [('wlanConnectionMode', c_int), ('strProfile', wt.LPCWSTR), ('pDot11Ssid', POINTER(DOT11_SSID)),
                ('pDesiredBssidList', c_void_p), ('dot11BssType', c_int), ('dwFlags', DWORD)]


if wlanapi:
    WlanCloseHandle = fn(wlanapi, 'WlanCloseHandle', DWORD, HANDLE, c_void_p)
    WlanScan = fn(wlanapi, 'WlanScan', DWORD, HANDLE, POINTER(GUID), c_void_p, c_void_p, c_void_p)
    WlanGetAvailableNetworkList = fn(wlanapi, 'WlanGetAvailableNetworkList', DWORD, HANDLE, POINTER(GUID), DWORD,
                                     c_void_p, POINTER(c_void_p))
    WlanConnect = fn(wlanapi, 'WlanConnect', DWORD, HANDLE, POINTER(GUID), POINTER(WLAN_CONNECTION_PARAMETERS), c_void_p)
    WlanDisconnect = fn(wlanapi, 'WlanDisconnect', DWORD, HANDLE, POINTER(GUID), c_void_p)
    WlanSetProfile = fn(wlanapi, 'WlanSetProfile', DWORD, HANDLE, POINTER(GUID), DWORD, wt.LPCWSTR, wt.LPCWSTR, BOOL,
                        c_void_p, POINTER(DWORD))
    WlanDeleteProfile = fn(wlanapi, 'WlanDeleteProfile', DWORD, HANDLE, POINTER(GUID), wt.LPCWSTR, c_void_p)


class NotAllowed(Exception):
    """Windows gives the list of networks only to apps that may know where you are."""


class Nearby:
    """A Wi-Fi network in range. lock: 'open', 'password' (WPA2 or WPA3 Personal), or 'account' (a user name, a
    certificate...: only Windows can ask for that). profile: the name Windows saved it under, or ''."""

    def __init__(self, ssid, signal, lock, auth, profile, connected):
        self.ssid, self.name = ssid, ssid.decode('utf-8', 'replace')
        self.signal, self.lock, self.auth, self.profile, self.connected = signal, lock, auth, profile, connected


class Wlan:
    """The Wi-Fi adapter: whether it's on, the networks in range, joining and leaving one. Windows can take its time to
    answer, so this is only used from threads other than the dock's own."""

    def __init__(self):
        self.h = None
        if wlanapi:
            h, v = HANDLE(), DWORD()
            if WlanOpenHandle(2, None, byref(v), byref(h)) == 0:
                self.h = h

    def close(self):
        if self.h:
            WlanCloseHandle(self.h, None)
            self.h = None

    def adapter(self):
        """(id, state) of the adapter in use: the connected one (state 1), or else the first. (None, None) without one."""
        plist = POINTER(WLAN_INTERFACE_INFO_LIST)()
        if not self.h or WlanEnumInterfaces(self.h, None, byref(plist)) != 0 or not plist:
            return None, None
        try:
            base = ctypes.addressof(plist.contents) + WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
            every = [WLAN_INTERFACE_INFO.from_buffer_copy(ctypes.string_at(base + i * sizeof(WLAN_INTERFACE_INFO),
                                                                            sizeof(WLAN_INTERFACE_INFO)))
                     for i in range(plist.contents.dwNumberOfItems)]
        finally:
            WlanFreeMemory(plist)
        it = next((i for i in every if i.isState == 1), every[0] if every else None)
        return (it.InterfaceGuid, it.isState) if it else (None, None)

    def query(self, opcode, read):
        """Ask the adapter something; `read` gets the address of the answer."""
        g, _ = self.adapter()
        size, data, vt_ = DWORD(), c_void_p(), c_int()
        if g is None or WlanQueryInterface(self.h, byref(g), opcode, None, byref(size), byref(data), byref(vt_)) != 0 \
                or not data:
            return None
        try:
            return read(data.value)
        finally:
            WlanFreeMemory(data)

    def switched_on(self):
        """Wi-Fi is switched on, or None without a Wi-Fi adapter."""
        def read(p):                          # how many radios, then (index, software switch, hardware switch) of each
            n = c_ulong.from_address(p).value
            return any(tuple((c_ulong * 3).from_address(p + 4 + 12 * i))[1:] == (1, 1) for i in range(min(n, 64)))
        return self.query(4, read)

    def scan(self):
        """Have the adapter look around. It takes about four seconds; `nearby` then knows more."""
        g, _ = self.adapter()
        if g is not None:
            WlanScan(self.h, byref(g), None, None, None)

    def nearby(self):
        """The networks in range, each once: the one you're on, then the ones you've joined before, then the rest,
        strongest first."""
        g, _ = self.adapter()
        p = c_void_p()
        r = WlanGetAvailableNetworkList(self.h, byref(g), 0, None, byref(p)) if g is not None else 1
        if r == 5:                            # access denied
            raise NotAllowed()
        if r != 0 or not p:
            return []
        out = {}
        try:
            size = sizeof(WLAN_AVAILABLE_NETWORK)
            for i in range(c_ulong.from_address(p.value).value):
                n = WLAN_AVAILABLE_NETWORK.from_buffer_copy(ctypes.string_at(p.value + 8 + i * size, size))
                ssid = bytes(n.dot11Ssid.ucSSID[:min(32, n.dot11Ssid.uSSIDLength)])
                if not ssid:
                    continue                  # it hides its name
                auth = n.dot11DefaultAuthAlgorithm
                lock = 'open' if not n.bSecurityEnabled or auth == 10 else 'password' if auth in (4, 7, 9) else 'account'
                new = Nearby(ssid, min(100, n.wlanSignalQuality), lock, auth, n.strProfileName, bool(n.dwFlags & 1))
                # Windows lists a network twice when you've saved it: once by itself, once with its profile
                old = out.setdefault(ssid, new)
                old.signal = max(old.signal, new.signal)
                old.connected = old.connected or new.connected
                old.profile = old.profile or new.profile
        finally:
            WlanFreeMemory(p)
        return sorted(out.values(), key=lambda n: (not n.connected, not n.profile, -n.signal))

    def join(self, n, password=None):
        """Start joining a network; `password` for one you haven't joined before. Returns what's wrong, or None."""
        g, _ = self.adapter()
        if g is None:
            return 'no Wi-Fi adapter'
        profile = n.profile
        if password is not None or (not profile and n.auth == 10):
            wrong = self.save(g, n, password)
            if wrong:
                return wrong
            profile = n.name
        ssid = DOT11_SSID(len(n.ssid), (c_ubyte * 32)(*n.ssid))
        # with its saved profile (0), or as an open network that isn't saved (3); 1: a normal access point
        how = WLAN_CONNECTION_PARAMETERS(0 if profile else 3, profile or None, None if profile else ctypes.pointer(ssid),
                                         None, 1, 0)
        r = WlanConnect(self.h, byref(g), byref(how), None)
        return 'Windows error %d' % r if r else None

    def joining(self, n):
        """'joined', 'failed' (off Wi-Fi, or back on another network) or 'trying'."""
        state = self.adapter()[1]
        if state == 1:
            def read(p):
                a = WLAN_CONNECTION_ATTRIBUTES.from_address(p).wlanAssociationAttributes.dot11Ssid
                return bytes(a.ucSSID[:min(32, a.uSSIDLength)])
            return 'joined' if self.query(7, read) == n.ssid else 'failed'
        return 'failed' if state == 4 else 'trying'

    def leave(self):
        g, _ = self.adapter()
        if g is not None:
            WlanDisconnect(self.h, byref(g), None)

    def save(self, g, n, password):
        """Have Windows remember a network and its password, as its own list does."""
        why = DWORD()
        r = WlanSetProfile(self.h, byref(g), 0, self.profile_xml(n, password), None, True, None, byref(why))
        return 'Windows didn\'t take the network\'s settings (error %d, reason %d)' % (r, why.value) if r else None

    def forget(self, n):
        """Forget a network we've just saved, after its password turned out wrong."""
        g, _ = self.adapter()
        if g is not None:
            WlanDeleteProfile(self.h, byref(g), n.name, None)

    @staticmethod
    def profile_xml(n, password):
        """A network's settings in the form Windows wants them."""
        def esc(s):
            return s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        key = '' if password is None else ('<sharedKey><keyType>passPhrase</keyType><protected>false</protected>'
                                           '<keyMaterial>%s</keyMaterial></sharedKey>' % esc(password))
        return ('<?xml version="1.0"?><WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">'
                '<name>%s</name><SSIDConfig><SSID><hex>%s</hex><name>%s</name></SSID></SSIDConfig>'
                '<connectionType>ESS</connectionType><connectionMode>auto</connectionMode><MSM><security><authEncryption>'
                '<authentication>%s</authentication><encryption>AES</encryption><useOneX>false</useOneX>'
                '</authEncryption>%s</security></MSM></WLANProfile>'
                % (esc(n.name), n.ssid.hex().upper(), esc(n.name),
                   {4: 'WPAPSK', 9: 'WPA3SAE', 10: 'OWE'}.get(n.auth, 'WPA2PSK'), key))


# ---------------------------------------------------------------- paired Bluetooth devices

class SP_DEVINFO_DATA(Structure):
    _fields_ = [('cbSize', DWORD), ('ClassGuid', GUID), ('DevInst', DWORD), ('Reserved', c_void_p)]


PKEY_Device_ContainerId = PROPERTYKEY(guid('8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c'), 2)
PKEY_Device_FriendlyName = PROPERTYKEY(guid('a45c254e-df1c-4efd-8020-67d146a850e0'), 14)
PKEY_Bluetooth_Class = PROPERTYKEY(guid('2bd67d8b-8beb-48d5-87e0-6cda3428040a'), 10)
PKEY_Bluetooth_Connected = PROPERTYKEY(guid('83da6326-97a6-4088-9453-a1923f573b29'), 15)
PKEY_Bluetooth_Battery = PROPERTYKEY(guid('104ea319-6ee2-4701-bd47-8ddbf425bbe5'), 2)
IID_IDeviceTopology = guid('2a07407e-6497-4a18-9787-32f79bd0d98f')
IID_IKsControl = guid('28f54685-06fd-11d2-b27a-00a0c9223196')
KSPROPSETID_BtAudio = guid('7fa06c40-b8f6-4c7e-8556-e8c33a12e54d')


class BtDevice:
    """A paired Bluetooth device. Windows gives everything that belongs to one (its phone part, its audio part...) the
    same id. cls: what it says it is (Bluetooth's "class of device"), or 0."""

    def __init__(self, id_, audio):
        self.id, self.audio = id_, audio
        self.name, self.cls, self.connected, self.battery = '', 0, False, None

    @property
    def on_demand(self):
        """Windows can connect headphones and speakers when asked. Mice, keyboards and phones connect by themselves."""
        return self.audio and (self.cls >> 8) & 0x1F not in (1, 2)

    @property
    def look(self):
        """(icon, a general name for screenshots)"""
        major, minor = (self.cls >> 8) & 0x1F, (self.cls >> 2) & 0x3F
        if major == 1:
            return chr(0xE7F8), 'Computer'
        if major == 2:
            return chr(0xE8EA), 'Phone'
        if major == 4:
            return (chr(0xE7F5), 'Speaker') if minor == 5 else (chr(0xE7F6), 'Headphones')
        if major == 5:
            return (chr(0xE92E), 'Keyboard') if minor & 0x10 else (chr(0xE962), 'Mouse') if minor & 0x20 \
                else (chr(0xE7FC), 'Controller')
        return (chr(0xE7F6), 'Headphones') if self.audio else (chr(0xE702), 'Device')

    @property
    def shown_name(self):
        return self.look[1] if DEMO else self.name


def bluetooth_devices():
    """Every paired device, connected ones first, then by name."""
    sa = ctypes.WinDLL('setupapi', use_last_error=True)
    sa.SetupDiGetClassDevsW.restype = HANDLE
    sa.SetupDiGetClassDevsW.argtypes = [c_void_p, wt.LPCWSTR, HWND, DWORD]
    sa.SetupDiEnumDeviceInfo.argtypes = [HANDLE, DWORD, POINTER(SP_DEVINFO_DATA)]
    sa.SetupDiGetDevicePropertyW.argtypes = [HANDLE, POINTER(SP_DEVINFO_DATA), POINTER(PROPERTYKEY), POINTER(c_ulong), c_void_p,
                                             DWORD, POINTER(DWORD), DWORD]
    sa.SetupDiGetDeviceInstanceIdW.argtypes = [HANDLE, POINTER(SP_DEVINFO_DATA), wt.LPWSTR, DWORD, c_void_p]
    sa.SetupDiDestroyDeviceInfoList.argtypes = [HANDLE]
    sound = {i for i, dev in bluetooth_sound_parts(ids_only=True)}
    out = {}
    for bus in ('BTHENUM', 'BTHLE'):
        ds = sa.SetupDiGetClassDevsW(None, bus, None, 4)                     # DIGCF_ALLCLASSES
        if not ds or ds == HANDLE(-1).value:
            continue
        info, i = SP_DEVINFO_DATA(sizeof(SP_DEVINFO_DATA)), 0

        def get(key):
            kind, buf, n = c_ulong(), ctypes.create_string_buffer(512), DWORD()
            ok = sa.SetupDiGetDevicePropertyW(ds, byref(info), byref(key), byref(kind), buf, 512, byref(n), 0)
            return buf.raw[:min(512, n.value)] if ok else b''
        while sa.SetupDiEnumDeviceInfo(ds, i, byref(info)):
            i += 1
            id_ = get(PKEY_Device_ContainerId)
            if len(id_) != 16:
                continue
            path = ctypes.create_unicode_buffer(260)
            sa.SetupDiGetDeviceInstanceIdW(ds, byref(info), path, 260, None)
            d = out.setdefault(id_, BtDevice(id_, id_ in sound))
            if path.value.upper().startswith(bus + '\\DEV_'):                # the device itself, not one of its services
                d.name = d.name or get(PKEY_Device_FriendlyName).decode('utf-16-le', 'replace').rstrip('\0')
                d.cls = d.cls or int.from_bytes(get(PKEY_Bluetooth_Class)[:4], 'little')
                d.connected = d.connected or any(get(PKEY_Bluetooth_Connected)[:1])
            b = get(PKEY_Bluetooth_Battery)
            if b and 1 <= b[0] <= 100:
                d.battery = b[0]
        sa.SetupDiDestroyDeviceInfoList(ds)
    return sorted((d for d in out.values() if d.name.strip()), key=lambda d: (not d.connected, not d.audio, d.name.lower()))


def bluetooth_sound_parts(ids_only=False):
    """(device id, IMMDevice) of every sound device Windows knows, also ones that aren't connected. Release the
    IMMDevices, unless ids_only."""
    e, every, n, out = c_void_p(), c_void_p(), UINT(), []
    if CoCreateInstance(byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL, byref(IID_IMMDeviceEnumerator), byref(e)) != 0:
        return out
    try:
        if vtcall(e, 3, (c_int, DWORD, POINTER(c_void_p)), 2, 0xF, byref(every)) == 0:       # all, connected or not
            vtcall(every, 3, (POINTER(UINT),), byref(n))
            for i in range(n.value):
                dev, store, v = c_void_p(), c_void_p(), PROPVARIANT()
                if vtcall(every, 4, (UINT, POINTER(c_void_p)), i, byref(dev)) != 0:
                    continue
                id_ = None
                if vtcall(dev, 4, (DWORD, POINTER(c_void_p)), 0, byref(store)) == 0:
                    if vtcall(store, 5, (POINTER(PROPERTYKEY), POINTER(PROPVARIANT)), byref(PKEY_Device_ContainerId),
                              byref(v)) == 0 and v.vt == 72 and v.p:                         # VT_CLSID
                        id_ = ctypes.string_at(v.p, 16)
                    ctypes.windll.ole32.PropVariantClear(byref(v))
                    com_release(store)
                if id_ and not ids_only:
                    out.append((id_, dev))
                else:
                    com_release(dev)
                    if id_:
                        out.append((id_, None))
    finally:
        com_release(every)
        com_release(e)
    return out


def bluetooth_connect(device, on):
    """Ask Windows to connect or disconnect headphones or a speaker, as its own sound settings do. It answers at once;
    whether it worked shows in `bluetooth_devices` some seconds later."""
    asked, answers = False, []
    for id_, dev in bluetooth_sound_parts():
        try:
            if id_ == device.id:
                r = _ask_bluetooth_driver(dev, on)
                asked = asked or r == 0
                answers.append('0x%08x' % (r & 0xFFFFFFFF))
        finally:
            com_release(dev)
    if not asked:         # (a headset has a part for music and one for calls, and often only one takes the request)
        log("Bluetooth: Windows didn't take the request:", answers)
    return asked


def _ask_bluetooth_driver(dev, on):
    """The sound device is wired to the Bluetooth driver, and that's what takes the request."""
    wire, plug, e, driver, control = c_void_p(), c_void_p(), c_void_p(), c_void_p(), c_void_p()
    other = c_void_p()
    activate = (POINTER(GUID), DWORD, c_void_p, POINTER(c_void_p))
    try:
        r = vtcall(dev, 3, activate, byref(IID_IDeviceTopology), CLSCTX_ALL, None, byref(wire)) \
            or vtcall(wire, 4, (UINT, POINTER(c_void_p)), 0, byref(plug)) \
            or vtcall(plug, 10, (POINTER(c_void_p),), byref(other)) \
            or CoCreateInstance(byref(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL, byref(IID_IMMDeviceEnumerator), byref(e)) \
            or vtcall(e, 5, (c_void_p, POINTER(c_void_p)), other, byref(driver)) \
            or vtcall(driver, 3, activate, byref(IID_IKsControl), CLSCTX_ALL, None, byref(control))
        if r:
            return r
        ask = ctypes.create_string_buffer(bytes(KSPROPSETID_BtAudio) + (0 if on else 1).to_bytes(4, 'little') + (1).to_bytes(4, 'little'))
        n = c_ulong()
        return vtcall(control, 3, (c_void_p, c_ulong, c_void_p, c_ulong, POINTER(c_ulong)), ask, 24, None, 0, byref(n))
    except OSError:
        return -1
    finally:
        if other:
            ctypes.windll.ole32.CoTaskMemFree(other)
        for p in (control, driver, e, plug, wire):
            com_release(p)


def format_speed(bytes_per_s, bits=False):
    """'0 KB/s', '4.2 KB/s', '56 KB/s', '1.2 MB/s', '24 MB/s' (or Kbps / Mbps with bits). It never shows more than
    three digits, so the text keeps about the same width as the numbers change."""
    if bits:   # always Mbps, as internet plans and speed tests quote it (Gbps from 1000)
        v, units, base = bytes_per_s * 8 / 1e6, ('Mbps', 'Gbps'), 1000.0
    else:
        v, units, base = bytes_per_s / 1024.0, ('KB/s', 'MB/s', 'GB/s'), 1024.0
    i = 0
    while v >= (base - 0.5) and i < len(units) - 1:   # 1024 KB/s -> 1 MB/s, 1024 MB/s -> 1 GB/s
        v /= base
        i += 1
    if v < 0.05:
        return '0 ' + units[i]
    return ('%.1f %s' if v < 9.95 else '%.0f %s') % (v, units[i])


# =============================================================================
#  Windows that belong on a taskbar
# =============================================================================

MY_PID = os.getpid()

SKIP_CLASSES = {
    'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'NotifyIconOverflowWindow',
    'TopLevelWindowForOverflowXamlIsland', 'Windows.UI.Core.CoreWindow', 'XamlExplorerHostIslandWindow',
    'ApplicationManager_ImmersiveShellWindow', 'Shell_InputSwitchTopLevelWindow', 'EdgeUiInputTopWndClass',
    'ForegroundStaging', 'MultitaskingViewFrame', 'Internet Explorer_Hidden',
}


def is_task_window(hwnd, own):
    if hwnd in own or not IsWindowVisible(hwnd):
        return False
    if window_pid(hwnd) == MY_PID:   # the dock's own dialogs (the Open dialog, ...) aren't apps
        return False
    ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if not ex & WS_EX_APPWINDOW:
        if ex & WS_EX_TOOLWINDOW or ex & WS_EX_NOACTIVATE or GetWindow(hwnd, GW_OWNER):
            return False
    if GetWindowTextLengthW(hwnd) <= 0 or is_cloaked(hwnd):
        return False
    return class_name(hwnd) not in SKIP_CLASSES


def task_windows(own):
    out = []

    def cb(hwnd, _):
        try:
            if is_task_window(hwnd, own):
                out.append(hwnd)
        except Exception:
            pass
        return True

    EnumWindows(WNDENUMPROC(cb), 0)
    return out


def clear_topmost_over(hwnd, own):
    """Another app's window that is stuck "always on top" hides whatever the dock brings forward: the app becomes
    active but stays behind it. Turn that flag off on any such window covering hwnd (a third of either window or
    more), put hwnd on top, and return the windows changed. GlassDock's own windows are never touched."""
    if not IsWindow(hwnd) or IsIconic(hwnd):
        return []
    t = window_rect(hwnd)
    me = window_pid(hwnd)
    fixed = []
    for h in task_windows(own):
        if h == hwnd or IsIconic(h) or not GetWindowLongPtrW(h, GWL_EXSTYLE) & WS_EX_TOPMOST:
            continue
        if window_pid(h) in (me, MY_PID):
            continue
        r = window_rect(h)
        ow = max(0, min(r.right, t.right) - max(r.left, t.left))
        oh = max(0, min(r.bottom, t.bottom) - max(r.top, t.top))
        small = min((r.right - r.left) * (r.bottom - r.top), (t.right - t.left) * (t.bottom - t.top))
        if small > 0 and ow * oh >= small / 3.0:
            SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            fixed.append(h)
    if fixed:
        SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)   # to the top, not topmost
    return fixed


class WinInfo:
    __slots__ = ('hwnd', 'pid', 'exe', 'aumid', 'cls', 'key', 'complete', 'born')

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.born = time.time()
        self.cls = class_name(hwnd)
        self.pid = window_pid(hwnd)
        self.exe = process_path(self.pid)
        self.aumid = window_aumid(hwnd)
        self.complete = bool(self.exe)
        if self.cls == 'ApplicationFrameWindow':
            child = FindWindowExW(hwnd, None, 'Windows.UI.Core.CoreWindow', None)
            if child:
                pid2 = window_pid(child)
                self.exe = process_path(pid2) or self.exe
                self.aumid = self.aumid or process_aumid(pid2)
            elif not self.aumid:
                self.complete = False
        if not self.aumid:
            self.aumid = process_aumid(self.pid)
        self.key = (self.aumid or self.exe or self.cls).lower()


class AppGroup:
    def __init__(self, key, pin=None):
        self.key = key
        self.pin = pin
        self.windows = []
        self.aumid = ''
        self.exe = ''
        self.name = ''
        self.icon = None
        self.launch_t = 0.0


def same_app_exe(pin_exe, win_exe):
    """True when a window's program is the pinned one. Also matches apps that keep a small
    launcher next to versioned folders (e.g. Gemini\\Gemini.exe -> Gemini\\app-1.2\\Gemini.exe)."""
    if not pin_exe or not win_exe:
        return False
    if pin_exe == win_exe:
        return True
    pdir, pname = os.path.split(pin_exe)
    wdir, wname = os.path.split(win_exe)
    return pname == wname and wdir.startswith(pdir + '\\')


def file_description(exe):
    d = parsing_property(exe, PKEY_FileDescription)
    return d.strip() if d else ''


# Windows processes that only show windows for something else, such as sihost.exe ("Shell Infrastructure Host"),
# which puts up system message boxes. Their name means nothing to people, so such a window is shown by its own title
# and icon, the way the Windows taskbar shows it.
HOST_EXES = {'sihost.exe', 'dllhost.exe', 'rundll32.exe'}


def is_host_exe(exe):
    return bool(exe) and os.path.basename(exe).lower() in HOST_EXES


def app_name(aumid, exe, hwnd=None):
    if is_host_exe(exe) and not aumid:
        return (window_text(hwnd) if hwnd else '') or 'Windows message'
    if aumid:
        n = shell_display_name('shell:AppsFolder\\' + aumid)
        if n and '\\' not in n and '!' not in n:
            return n
    if exe:
        d = file_description(exe)
        if d:
            return d
        return os.path.splitext(os.path.basename(exe))[0].capitalize()
    return window_text(hwnd) if hwnd else 'App'


# =============================================================================
#  Windows taskbar control (hide while the dock runs, restore afterwards)
# =============================================================================

# Desktop and Windows' own pop-ups (Start, search, quick settings, menus): never a reason to hide the dock
SHELL_SURFACES = {'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'Windows.UI.Core.CoreWindow',
                  'XamlExplorerHostIslandWindow', 'TopLevelWindowForOverflowXamlIsland', 'NotifyIconOverflowWindow',
                  'Xaml_WindowedPopupClass', '#32768', 'ControlCenterWindow'}

TRAY_CLASSES = {'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'TopLevelWindowForOverflowXamlIsland',
                'NotifyIconOverflowWindow', 'Xaml_WindowedPopupClass', '#32768'}


class TaskbarControl:
    def __init__(self, cfg):
        self.cfg = cfg
        self.active = False
        self.reveal_until = 0.0
        self._hook = None
        self._hook_pid = 0
        self._proc = WINEVENTPROC(self._on_show)

    @staticmethod
    def windows():
        out = []
        h = FindWindowW('Shell_TrayWnd', None)
        if h:
            out.append(h)
        prev = None
        while True:
            prev = FindWindowExW(None, prev, 'Shell_SecondaryTrayWnd', None)
            if not prev:
                break
            out.append(prev)
        return out

    @staticmethod
    def state():
        abd = APPBARDATA()
        abd.cbSize = sizeof(APPBARDATA)
        return int(SHAppBarMessage(ABM_GETSTATE, byref(abd)))

    @staticmethod
    def set_state(st):
        abd = APPBARDATA()
        abd.cbSize = sizeof(APPBARDATA)
        abd.hWnd = FindWindowW('Shell_TrayWnd', None)
        abd.lParam = st
        SHAppBarMessage(ABM_SETSTATE, byref(abd))

    def engage(self):
        if self.cfg.get('_orig_taskbar_state') is None:
            self.cfg['_orig_taskbar_state'] = self.state()
            save_config(self.cfg)
        st = self.state()
        if not st & ABS_AUTOHIDE:
            self.set_state(st | ABS_AUTOHIDE)
        self.active = True
        self.enforce()
        self.install_hook()

    def release(self, handover=False):
        self.active = False
        self.remove_hook()
        if handover:
            return
        for h in self.windows():
            ShowWindow(h, SW_SHOWNA)
        orig = self.cfg.pop('_orig_taskbar_state', None)
        if orig is not None and orig != self.state():
            self.set_state(orig)
        save_config(self.cfg)

    def revealing(self):
        return time.time() < self.reveal_until

    def reveal(self, seconds):
        self.reveal_until = time.time() + seconds
        for h in self.windows():
            ShowWindow(h, SW_SHOWNA)

    def enforce(self):
        """Hide the main screen's taskbar. Other screens keep theirs (the dock lives on the main one)."""
        if not self.active or self.revealing():
            return
        h = FindWindowW('Shell_TrayWnd', None)
        if h and IsWindowVisible(h):
            ShowWindow(h, SW_HIDE)

    def install_hook(self):
        tray = FindWindowW('Shell_TrayWnd', None)
        if not tray:
            return
        pid = window_pid(tray)
        if self._hook and pid == self._hook_pid:
            return
        self.remove_hook()
        self._hook = SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW, None, self._proc, pid, 0, 0)
        self._hook_pid = pid

    def remove_hook(self):
        if self._hook:
            UnhookWinEvent(self._hook)
        self._hook = None
        self._hook_pid = 0

    def _on_show(self, hook, event, hwnd, id_object, id_child, thread, ms):
        try:
            if id_object == 0 and hwnd and self.active and not self.revealing():
                if class_name(hwnd) == 'Shell_TrayWnd':
                    ShowWindow(hwnd, SW_HIDE)
        except Exception:
            pass


# =============================================================================
#  Menus
# =============================================================================

class Menu:
    def __init__(self, root=None):
        self.h = CreatePopupMenu()
        self.root = root or self
        if root is None:
            self.actions = {}
            self.next_id = 1
            self.subs = []

    def add(self, text, action, checked=False, enabled=True):
        r = self.root
        i = r.next_id
        r.next_id += 1
        r.actions[i] = action
        flags = MF_STRING | (MF_CHECKED if checked else 0) | (0 if enabled else MF_GRAYED)
        AppendMenuW(self.h, flags, i, text)

    def sep(self):
        AppendMenuW(self.h, MF_SEPARATOR, 0, None)

    def sub(self, text):
        m = Menu(self.root)
        self.root.subs.append(m)
        AppendMenuW(self.h, MF_POPUP, m.h, text)
        return m

    def run(self, owner, x, y):
        cmd = TrackPopupMenuEx(self.h, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_CENTERALIGN | TPM_NONOTIFY,
                               int(x), int(y), owner, None)
        PostMessageW(owner, WM_NULL, 0, 0)
        DestroyMenu(self.h)   # destroys sub-menus too
        return self.actions.get(cmd)


# =============================================================================
#  The dock
# =============================================================================

CLS_BODY = 'GlassDockBody'
CLS_MAIN = 'GlassDockMain'
CLS_PREVIEW = 'GlassDockPreview'
CLS_HELPER = 'GlassDockHelper'
CLS_PANEL = 'GlassDockPanel'
MAG_KINDS = ('start', 'search', 'taskview', 'app')


class Item:
    __slots__ = ('kind', 'x', 'w', 'group', 'scale', 'target')

    def __init__(self, kind, x, w, group=None):
        self.kind, self.x, self.w, self.group = kind, x, w, group
        self.scale = self.target = 1.0

    @property
    def ident(self):
        return self.group.key if self.group else self.kind


class Dock:
    def __init__(self, cfg):
        self.cfg = cfg
        self.hinst = GetModuleHandleW(None)
        self._proc = WNDPROC(self._wndproc)
        cursor = LoadCursorW(None, c_void_p(32512))
        for name in (CLS_BODY, CLS_MAIN, CLS_PREVIEW, CLS_HELPER, CLS_PANEL):
            wc = WNDCLASSEXW()
            wc.cbSize = sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._proc
            wc.hInstance = self.hinst
            wc.hCursor = cursor
            wc.lpszClassName = name
            RegisterClassExW(byref(wc))

        self.hwnd = self.body = None
        self.preview = None
        self.theme = Theme(cfg)
        self.sys = SysInfo()
        self.usage = DataUsage()
        threading.Thread(target=self.usage.import_windows, name='usage-import', daemon=True).start()
        self.start_apps, self.start_apps_t = [], 0.0   # [(name, app ID)] from the Start menu, for the corners menu
        self.keep_awake = False   # Quick Settings' Keep awake tile (not saved)
        self.refresh_start_apps()
        self.taskbar = TaskbarControl(cfg)
        self.groups, self.group_list, self.run_order = {}, [], []
        self.wininfo = {}
        self.items = []
        self.scales = {}
        self.glyphs = {}
        self.icon_px_cache = None
        self.hover = self.press = None
        self.mouse = None
        self.tracking = False
        self.pressing = self.dragging = False
        self.drag_group = None
        self.drag_x = self.drag_dx = 0.0
        self.drag_remove = False
        self.anim_on = False
        self.surface = None
        self.flashing = {}        # window -> when Windows last flashed it; orange on the dock until you switch to it
        self.hotkey_t0 = 0.0
        self.last_fg = None
        self.click_fg = None      # the window you were using when a click gave the dock focus
        self.active_group = None
        self.fs_hidden = False
        self.luma = None          # brightness behind the dock (adaptive glass tint)
        self.appbar_fs = False
        self.hide_offset = self.hide_target = 0.0
        self.shift_x = self.shift_target = 0.0   # sideways slide while Windows Search sits beside the dock
        self.hide_since = 0.0
        self.menu_open = False
        self.tick_n = 0
        self.cfg_mtime = self._cfg_mtime()
        self.pending_render = False
        self.prev_candidate = None
        self.appbar = False
        self.last_rgn_size = None
        self.win_x = self.win_y = self.win_w = self.win_h = 0
        self.status_sig = None
        self.quitting = False
        self.heartbeat = time.time()   # the 1 s tick updates it; start_watchdog reports a stall

        self.WM_SHELLHOOK = RegisterWindowMessageW('SHELLHOOK')
        self.WM_TASKBARCREATED = RegisterWindowMessageW('TaskbarCreated')

        self.comp = Composition()
        self.body, self.body_bd = self.make_body('GlassDock', None)
        # WS_EX_NOACTIVATE is switched off while the mouse is over an app icon (see set_click_focus)
        self.hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_LAYERED, CLS_MAIN,
                                    'GlassDock', WS_POPUP, 0, 0, 1, 1, self.body, None, self.hinst, None)
        self.click_focus = False
        self.helper = CreateWindowExW(WS_EX_TOOLWINDOW, CLS_HELPER, 'GlassDock menu', WS_POPUP,
                                      0, 0, 0, 0, None, None, self.hinst, None)
        dwm_set(self.hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, 1)
        dwm_set(self.hwnd, DWMWA_EXCLUDED_FROM_PEEK, 1)
        dwm_set(self.hwnd, DWMWA_BORDER_COLOR, 0xFFFFFFFE)
        dwm_set(self.hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)
        self.preview = Preview(self)
        self.panel = QuickPanel(self)
        self.own = {self.body, self.hwnd, self.helper, self.preview.body, self.preview.hwnd,
                    self.panel.body, self.panel.hwnd}
        apply_menu_theme(self.theme.light)
        log('glass:', 'live (any corner radius)' if self.body_bd else 'standard blur (Windows corner radius)')

    def make_body(self, title, owner):
        """The blurred glass layer under the dock or a preview. Live glass (Windows.UI.Composition) can take any
        corner radius. If that's unavailable, fall back to the DWM blur, which only Windows' own rounding clips."""
        ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
        for live in ((True, False) if self.comp.ok else (False,)):
            h = CreateWindowExW(ex | (WS_EX_NOREDIRECTIONBITMAP if live else 0), CLS_BODY, title, WS_POPUP,
                                0, 0, 1, 1, owner, None, self.hinst, None)
            dwm_set(h, DWMWA_TRANSITIONS_FORCEDISABLED, 1)
            dwm_set(h, DWMWA_EXCLUDED_FROM_PEEK, 1)
            dwm_set(h, DWMWA_BORDER_COLOR, 0xFFFFFFFE)
            if live:
                bd = self.comp.backdrop(h)
                if bd:
                    dwm_set(h, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)
                    return h, bd
                DestroyWindow(h)
                continue
            dwm_set(h, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND)
            set_blur(h, self.theme)
            return h, None

    def refresh_blur(self):
        """Standard-blur fallback only: re-apply the blur after a theme change."""
        if not self.body_bd:
            set_blur(self.body, self.theme)
        if self.preview and not self.preview.bd:
            set_blur(self.preview.body, self.theme)
        if getattr(self, 'panel', None) and not self.panel.bd:
            set_blur(self.panel.body, self.theme)

    # ------------------------------------------------------------- lifecycle
    def start(self):
        self.sys.poll_all()
        self.refresh_windows(layout=False)
        self.relayout()
        ShowWindow(self.body, SW_SHOWNOACTIVATE)
        ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        RegisterShellHookWindow(self.hwnd)
        self.mru = [wi.hwnd for wi in getattr(self, '_last_infos', [])]   # most recently used first (z-order)
        self.switcher = SwitchOverlay(self)
        self.taps = TouchpadTaps(self)
        self.register_hotkey()
        self.update_appbar()
        if self.cfg.get('hide_windows_taskbar', True):
            self.taskbar.engage()
        if self.cfg.get('start_with_windows'):
            set_autostart(True)
            if autostart_blocked():
                log("auto-start: the dock is switched off in Windows' start-up list (as \"Python\")")
        SetTimer(self.hwnd, T_TICK, 1000, None)
        SetTimer(self.hwnd, T_SEARCH, 60, None)
        self._came_forward_cb = WINEVENTPROC(self.came_forward)
        self.foreground_hook = SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None,
                                               self._came_forward_cb, 0, 0, 2)   # WINEVENT_SKIPOWNPROCESS
        if self.cfg.get('autohide'):
            self.start_autohide()
        log('GlassDock started; %d apps on the dock' % len(self.group_list))

    def run(self):
        start_watchdog(self)
        self.start()
        msg = wt.MSG()
        while GetMessageW(byref(msg), None, 0, 0) > 0:
            TranslateMessage(byref(msg))
            DispatchMessageW(byref(msg))

    def quit(self, handover=False):
        if self.quitting:
            return
        self.quitting = True
        try:
            self.usage.save()
            self.preview.hide()
            self.panel.hide()
            DeregisterShellHookWindow(self.hwnd)
            self.remove_appbar()
            if self.taskbar.active:
                self.taskbar.release(handover=handover)
            else:
                save_config(self.cfg)
            if not handover:
                restore_shell_panels()
        finally:
            sw = getattr(self, 'switcher', None)
            if sw:
                try:
                    sw.finish()
                except Exception:
                    pass
            for h in (self.panel.hwnd, self.panel.body, self.preview.hwnd, self.preview.body, sw and sw.hwnd,
                      self.hwnd, self.body, self.helper):
                try:
                    DestroyWindow(h)
                except Exception:
                    pass
            PostQuitMessage(0)

    def emergency_restore(self):
        try:
            if self.taskbar.active:
                self.taskbar.release()
            self.remove_appbar()
            restore_shell_panels()
        except Exception:
            pass

    # ------------------------------------------------------------- metrics & layout
    def S(self, v):
        return v * self.scale

    def update_metrics(self):
        self.mon, self.scale = primary_monitor()

    def icon_box_px(self):
        mag = self.cfg['magnify_amount'] if self.cfg.get('magnify') else 0.0
        return int(math.ceil(self.cfg['icon_size'] * self.scale * (1 + mag))) + 2

    def rebuild_glyphs(self):
        for img in self.glyphs.values():
            img.free()
        B = self.icon_box_px()
        t = self.theme
        self.glyphs = {
            'start': start_logo(B),
            'search': glyph_icon('\uE721', B, t.text, 0.5),
            'taskview': glyph_icon('\uE7C4', B, t.text, 0.5),
        }

    def speed_w(self):
        """Fixed width for the speed readout (an arrow plus the widest value it can show), so the dock doesn't
        change width as the numbers change."""
        s = self.scale
        f = font('ui', 11 * s)
        samples =('888 Mbps', '8.8 Gbps') if self.cfg.get('speed_bits') else ('1023 KB/s', '1023 MB/s')
        return measure('↓', f)[0] + 3 * s + max(measure(x, f)[0] for x in samples) + 2 * s

    def load_w(self):
        """Fixed width for the CPU and memory readout: a label column and the widest value."""
        f = font('ui', 11 * self.scale)
        return measure('RAM', f)[0] + 5 * self.scale + measure('100%', f)[0] + 2 * self.scale

    def status_parts(self):
        s, t, si = self.scale, self.theme, self.sys
        parts = [('load', self.load_w())] if self.cfg.get('show_cpu_ram', True) else []
        parts += [('speed', self.speed_w())] if self.cfg.get('show_speed', True) else []
        parts += [('net', 20 * s), ('vol', 20 * s)]
        if si.battery:
            parts.append(('bat', 20 * s))
            if self.cfg.get('show_battery_percent', True):
                w, _ = measure('%d%%' % si.battery[0], font('ui', 12 * s))
                parts.append(('pct', w + 2 * s))
        return parts

    def status_signature(self):
        """What the status and clock widths depend on: when it changes, the dock lays itself out again."""
        si, cfg = self.sys, self.cfg
        return (si.battery is not None, si.battery and si.battery[0] >= 100, si.time_s, si.date_s,
                cfg.get('show_battery_percent'), cfg.get('show_date'), cfg.get('show_speed', True),
                cfg.get('speed_bits'), cfg.get('show_cpu_ram', True))

    def status_part_at(self, it, kind):
        """(left, width) of one part of the status item, in the item's own coordinates, or None."""
        x = 10 * self.scale
        for k, w in self.status_parts():
            if k == kind:
                return x, w
            x += w + 6 * self.scale
        return None

    def hidden(self):
        """Fully out of sight: slid away (auto-hide) or hidden for a full-screen app."""
        return self.fs_hidden or (self.hide_target > 0 and self.hide_offset == self.hide_target)

    def relayout(self):
        self.update_metrics()
        s, cfg = self.scale, self.cfg
        self.sys.set_speed_options(cfg.get('show_speed', True), cfg.get('speed_bits'))
        icon = max(18, min(64, int(cfg.get('icon_size', 30))))
        cfg['icon_size'] = icon
        if self.icon_px_cache != (icon, s, cfg.get('magnify'), cfg.get('magnify_amount')):
            self.icon_px_cache = (icon, s, cfg.get('magnify'), cfg.get('magnify_amount'))
            for g in self.group_list:
                if g.icon:
                    g.icon.free()
                    g.icon = None
            self.rebuild_glyphs()
        self.icon_px = icon * s
        self.body_h = int(round((icon + 20) * s))
        self.icon_top = 8.5 * s
        cell = int(round((icon + 14) * s))
        if self.body_bd:   # live glass: any radius (Mac-like by default)
            self.radius = min(self.body_h / 2.0, max(4.0, float(cfg.get('corner_radius', 18))) * s)
        else:              # standard blur: must equal Windows' rounded corner, which clips that blur
            self.radius = DWM_CORNER_EPX * s
        pad = int(round(6 * s))
        sep = int(round(13 * s))

        old = {it.ident: (it.scale, it.target) for it in self.items}
        items = []
        x = pad

        def add(kind, w, group=None):
            nonlocal x
            it = Item(kind, x, int(round(w)), group)
            if it.ident in old:
                it.scale, it.target = old[it.ident]
            items.append(it)
            x += it.w

        add('start', cell)
        if cfg.get('show_search', True):
            add('search', cell)
        if cfg.get('show_taskview'):
            add('taskview', cell)
        if self.group_list:
            add('sep', sep)
            for g in self.group_list:
                add('app', cell, g)
        add('sep', sep)
        add('tray', 24 * s)
        status_w = sum(w for _, w in self.status_parts()) + 6 * s * (len(self.status_parts()) - 1) + 20 * s
        add('status', status_w)
        si = self.sys
        tw, _ = measure(si.time_s, font('ui', 12.5 * s))
        dw, _ = measure(si.date_s, font('ui', 11.5 * s)) if cfg.get('show_date', True) else (0, 0)
        add('clock', max(tw, dw) + 22 * s)
        if cfg.get('show_settings_button', True):
            add('settings', 26 * s)
        self.items = items
        self.body_w = x + pad
        self.status_sig = self.status_signature()
        self.side_pad = int(round(20 * s))
        mag = cfg['magnify_amount'] if cfg.get('magnify') else 0.0
        self.top_extra = int(round((icon * mag + 46) * s))
        self.margin_px = int(round(cfg.get('margin', 8) * s))
        self.place()
        self.update_appbar()
        self.sample_backdrop()
        self.render()

    def place(self):
        m = self.mon
        bw, bh = self.body_w, self.body_h
        bx = m.left + (m.right - m.left - bw) // 2 + int(round(self.shift_x))
        by = m.bottom - self.margin_px - bh + int(round(self.hide_offset))
        self.bx, self.by = bx, by
        self.win_x, self.win_y = bx - self.side_pad, by - self.top_extra
        self.win_w = bw + 2 * self.side_pad
        self.win_h = self.top_extra + bh + self.margin_px
        SetWindowPos(self.body, HWND_TOPMOST, bx, by, bw, bh, SWP_NOACTIVATE)
        if self.body_bd:
            self.body_bd.set_shape(bw, bh, self.radius)

    # ------------------------------------------------------------- appbar (reserve screen space)
    def update_appbar(self):
        if not self.appbar:
            abd = APPBARDATA()
            abd.cbSize = sizeof(APPBARDATA)
            abd.hWnd = self.hwnd
            abd.uCallbackMessage = WM_APPBAR
            if SHAppBarMessage(ABM_NEW, byref(abd)):
                self.appbar = True
                self._appbar_key = None
        if not self.appbar:
            return
        reserve = self.cfg.get('reserve_space', True) and not self.cfg.get('autohide')
        h = (self.body_h + self.margin_px + int(round(4 * self.scale))) if reserve else 0
        m = self.mon
        key = (h, m.left, m.right, m.bottom)
        if key == getattr(self, '_appbar_key', None):
            return
        self._appbar_key = key
        abd = APPBARDATA()
        abd.cbSize = sizeof(APPBARDATA)
        abd.hWnd = self.hwnd
        abd.uEdge = ABE_BOTTOM
        abd.rc = wt.RECT(m.left, m.bottom - h, m.right, m.bottom)
        SHAppBarMessage(ABM_QUERYPOS, byref(abd))
        abd.rc.top = abd.rc.bottom - h
        SHAppBarMessage(ABM_SETPOS, byref(abd))

    def remove_appbar(self):
        if self.appbar:
            abd = APPBARDATA()
            abd.cbSize = sizeof(APPBARDATA)
            abd.hWnd = self.hwnd
            SHAppBarMessage(ABM_REMOVE, byref(abd))
            self.appbar = False

    # ------------------------------------------------------------- apps & windows
    def pin_info(self, pin):
        """(aumid_lower, exe_lower) for a pin, cached on the pin dict's key."""
        cache = getattr(self, '_pin_cache', None)
        if cache is None:
            cache = self._pin_cache = {}
        k = pin_key(pin)
        if k not in cache:
            aumid = (pin.get('aumid') or '').strip()
            exe = ''
            path = pin.get('path') or ''
            if path:
                exe = parsing_property(path, PKEY_Link_TargetParsingPath) if path.lower().endswith('.lnk') else path
            if not exe and aumid:
                exe = KNOWN_EXE.get(aumid.lower()) or parsing_property('shell:AppsFolder\\' + aumid,
                                                                      PKEY_Link_TargetParsingPath)
            if exe and not exe.lower().endswith('.exe'):
                exe = ''
            cache[k] = (aumid.lower(), exe.lower())
        return cache[k]

    def refresh_windows(self, layout=True):
        hwnds = task_windows(self.own)
        alive = set(hwnds)
        for h in list(self.wininfo):
            if h not in alive:
                del self.wininfo[h]
        infos = []
        now = time.time()
        for h in hwnds:
            wi = self.wininfo.get(h)
            # re-read young windows: apps often set their identity a moment after the window appears
            if wi is None or not wi.complete or now - wi.born < 20 or self.tick_n % 30 == 29:
                born = wi.born if wi is not None else now
                try:
                    wi = WinInfo(h)
                except Exception:
                    continue
                wi.born = born
                self.wininfo[h] = wi
            infos.append(wi)
        self._last_infos = infos
        self.flashing = {h: t for h, t in self.flashing.items() if h in alive}
        top = {h for h in hwnds if GetWindowLongPtrW(h, GWL_EXSTYLE) & WS_EX_TOPMOST}
        prev_top = getattr(self, 'topmost_seen', None)
        if prev_top is not None:
            for h in top - prev_top:   # to find what sets it (apps "not opening" from the dock)
                fg = GetForegroundWindow()
                wi = self.wininfo.get(h)
                log('a window became always-on-top: %s (%s); in front: %s' % (
                    window_text(h)[:40], os.path.basename(wi.exe) if wi and wi.exe else '?',
                    window_text(fg)[:40] if fg else None))
        self.topmost_seen = top
        self.build_groups(infos, layout)

    def build_groups(self, infos, layout=True):
        old_keys = [g.key for g in self.group_list]
        pin_groups = []
        for p in self.cfg['pins']:
            k = pin_key(p)
            g = self.groups.get(k) or AppGroup(k, p)
            g.pin = p
            g.windows = []
            g.aumid_l, g.exe_l = self.pin_info(p)
            g.aumid = p.get('aumid') or ''
            g.name = p.get('name') or g.name
            pin_groups.append(g)
        unpinned = {}
        for wi in infos:
            g = None
            el = wi.exe.lower()
            if wi.aumid:
                al = wi.aumid.lower()
                g = next((pg for pg in pin_groups if pg.aumid_l and pg.aumid_l == al), None)
                if g is None and '_crx_' not in al:
                    # browser profiles use IDs like "Chrome.UserData.Profile2"; web apps (_crx_) stay separate
                    g = next((pg for pg in pin_groups if pg.aumid_l and al.startswith(pg.aumid_l + '.')
                              and (not pg.exe_l or same_app_exe(pg.exe_l, el))), None)
                if g is None:
                    g = next((pg for pg in pin_groups if not pg.aumid_l and same_app_exe(pg.exe_l, el)), None)
            else:
                g = next((pg for pg in pin_groups if same_app_exe(pg.exe_l, el)), None)
            if g is None:
                k = 'run:' + wi.key
                g = unpinned.get(k)
                if g is None:
                    g = self.groups.get(k) or AppGroup(k)
                    g.pin = None
                    g.windows = []
                    g.aumid, g.exe = wi.aumid, wi.exe
                    unpinned[k] = g
            g.windows.append(wi.hwnd)
            if not g.exe:
                g.exe = wi.exe
        for k in unpinned:
            if k not in self.run_order:
                self.run_order.append(k)
        self.run_order = [k for k in self.run_order if k in unpinned]
        groups = pin_groups + [unpinned[k] for k in self.run_order]
        for g in groups:
            if not g.name:
                g.name = app_name(g.aumid, g.exe, g.windows[0] if g.windows else None)
            if g.launch_t and (g.windows or time.time() - g.launch_t > 8):
                g.launch_t = 0.0
        dropped = set(self.groups) - {g.key for g in groups}
        for k in dropped:
            g = self.groups[k]
            if g.icon:
                g.icon.free()
        self.groups = {g.key: g for g in groups}
        self.group_list = groups
        self.update_active(render=False)
        if self.hover and self.hover.group and self.hover.group.key not in self.groups:
            self.hover = None
            self.set_click_focus(False)
        if layout:
            if [g.key for g in groups] != old_keys:
                self.relayout()
            else:
                self.request_render()

    def update_active(self, render=True):
        fg = GetForegroundWindow()
        if fg and fg not in self.own:
            self.last_fg = GetAncestor(fg, GA_ROOTOWNER) or fg
            self.note_used(self.last_fg)
        a = None
        if self.last_fg:
            for g in self.group_list:
                if self.last_fg in g.windows:
                    a = g
                    break
        changed = a is not self.active_group
        self.active_group = a
        if changed and render:
            self.request_render()
        if self.hover is not None and not self.pressing and self.hwnd:
            self.set_click_focus(self.click_takes_focus(self.hover))   # it depends on which window is in front

    def group_icon(self, g):
        if g.icon is not None:
            return g.icon
        B = self.icon_box_px()
        sources = []
        if g.pin:
            if g.pin.get('icon'):
                sources.append(g.pin['icon'])
            if g.pin.get('aumid'):
                sources.append('shell:AppsFolder\\' + g.pin['aumid'])
            if g.pin.get('path'):
                sources.append(g.pin['path'])
        if g.aumid:
            sources.append('shell:AppsFolder\\' + g.aumid)
        if g.exe and '\\windowsapps\\' not in g.exe.lower() and not (is_host_exe(g.exe) and not g.pin):
            sources.append(g.exe)
        img = None
        for src in sources:
            img = shell_image(src, B)
            if img:
                break
        if img is None:
            for h in g.windows:
                hi = window_hicon(h)
                if hi:
                    img = hicon_to_img(hi, B)
                    if img:
                        break
        if img is None:
            img = letter_icon(g.name, B)
        g.icon = img
        return img

    # ------------------------------------------------------------- actions
    def launch(self, g):
        p = g.pin or {}
        ok = False
        if p.get('path'):
            ok = shell_open(p['path'], p.get('args'))
        elif p.get('aumid') or g.aumid:
            ok = shell_open('shell:AppsFolder\\' + (p.get('aumid') or g.aumid))
        elif g.exe:
            ok = shell_open(g.exe)
        if ok:
            g.launch_t = time.time()
            self.start_anim()
        # the dock keeps focus until the new window takes it, as the Windows taskbar does; if nothing shows up,
        # hand it back after a while
        SetTimer(self.hwnd, T_REFOCUS, 10000 if ok else 100, None)

    # ------------------------------------------------------------- focus
    def click_takes_focus(self, it):
        """Whether a click on this item makes the dock the active window for a moment. Windows only lets the
        active app bring another window to the front, so clicks on app icons do, as on the Windows taskbar: the
        app you click then comes forward even over admin windows (Task Manager) and Windows' own panels, where
        the old trick of holding Alt can't help. The exception is the single window of the app you're in, which
        the click minimizes; Windows then activates the next window by itself. Other buttons leave your window
        active, so Start, the clock and the rest keep toggling normally. While an admin window is in front,
        though, Windows drops the keystrokes those buttons send, so then they take focus too."""
        if it is None:
            return False
        fg = GetForegroundWindow()
        root = (GetAncestor(fg, GA_ROOTOWNER) or fg) if fg and fg not in self.own else None
        if it.kind == 'app':
            wins = [h for h in it.group.windows if IsWindow(h)]
            return not (len(wins) == 1 and root in wins and not IsIconic(root))
        return (it.kind in ('start', 'search', 'taskview', 'clock', 'tray') and root is not None
                and class_name(root) not in SHELL_SURFACES and runs_above_us(root))

    def set_click_focus(self, take):
        """Windows decides whether a click activates a window from the window's style, before the window hears
        of the click. Without WS_EX_NOACTIVATE every click on the dock would take focus from your window, even
        one the dock then declines, leaving no window active. So it's off only over items that take focus."""
        if take == self.click_focus:
            return
        set_noactivate(self.hwnd, not take)
        self.click_focus = take

    def on_mouse_activate(self):
        """A click the dock takes focus for (see set_click_focus). Note which window you were in."""
        fg = GetForegroundWindow()   # usually none by now: Windows has already taken focus off your window
        if fg and fg not in self.own:
            self.click_fg = GetAncestor(fg, GA_ROOTOWNER) or fg
        elif not fg:
            self.click_fg = self.last_fg
        dbg('click on the dock: %s; you were in %s' % ('taking focus' if self.click_focus else 'leaving focus',
                                                      window_text(self.click_fg)[:30] if self.click_fg else None))
        return MA_ACTIVATE if self.click_focus else MA_NOACTIVATE

    def give_back_focus(self, skip=None):
        """If the dock still holds focus (after a drag, a cancelled click, a launch that never opened a window,
        or a Windows panel that closed and handed focus back to the dock), pass it to the window you were using,
        or the next one along, or else the desktop."""
        fg = GetForegroundWindow()
        if (fg and fg not in self.own) or self.menu_open or self.pressing or getattr(self, '_pending_activate', None):
            return
        task = {h for g in self.group_list for h in g.windows}
        for h in [self.click_fg] + list(getattr(self, 'mru', [])):
            if h and h != skip and h in task and IsWindow(h) and IsWindowVisible(h) and not IsIconic(h) \
                    and not is_cloaked(h):
                ok = SetForegroundWindow(h)
                dbg('focus handed back to %x (%s): %s' % (h, window_text(h)[:30], bool(ok)))
                return
        desk = GetShellWindow()
        if desk:
            ok = SetForegroundWindow(desk)
            dbg('focus handed back to the desktop: %s' % bool(ok))

    def activate(self, hwnd):
        """Bring a window to the front. A minimized window comes back the way it was: maximized if it was
        maximized, otherwise at its normal size."""
        fg0 = GetForegroundWindow()
        if fg0 and class_name(fg0) == 'Windows.UI.Core.CoreWindow' and getattr(self, '_dismissing', None) != hwnd:
            # Start or Search is open: Windows lets nothing come forward over it. Close it, then switch.
            self._dismissing = hwnd
            press_keys(0x1B)   # Escape
            self._pending_activate = hwnd
            self._pending_t0 = time.time()
            SetTimer(self.hwnd, T_ACTIVATE, 40, None)
            return
        self._dismissing = None
        try:
            AllowSetForegroundWindow(window_pid(hwnd))
        except OSError:
            pass
        was_minimized = bool(IsIconic(hwnd))
        if was_minimized:
            wp = WINDOWPLACEMENT()
            wp.length = sizeof(wp)
            to_max = GetWindowPlacement(hwnd, byref(wp)) and (wp.flags & WPF_RESTORETOMAXIMIZED)
            # SW_SHOWMAXIMIZED can't be undone by a second restore (SW_RESTORE on a maximized window shrinks it)
            if not ShowWindowAsync(hwnd, SW_SHOWMAXIMIZED if to_max else SW_RESTORE):
                # some windows (e.g. Task Manager) refuse ShowWindow from other apps but accept the same
                # restore request their own title bar sends; it restores to how it was, maximized or not
                PostMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE, 0)
        if not SetForegroundWindow(hwnd) or GetForegroundWindow() != hwnd:
            # Windows' focus-stealing lock: only the app that sent the last input may change the foreground.
            # After a click on an app icon that's the dock, so the switch above just works. Other routes (the
            # last-app shortcut, menus) send an empty input event first, which gives that permission without
            # any key reaching your apps.
            send_empty_input()
            SetForegroundWindow(hwnd)
        if GetForegroundWindow() != hwnd:
            # Older fallback, which does send keys: hold Alt during the switch. The Alt-up lands in the new window
            # without its matching Alt-down, so no menu opens there. (It's the right Alt key, which keyboard
            # layouts with AltGr, such as English (India), turn into Ctrl+Alt.)
            dbg('activate: falling back to the Alt key for %x' % hwnd)
            keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
            SetForegroundWindow(hwnd)
            keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
        if GetForegroundWindow() != hwnd and not SetForegroundWindow(hwnd):
            fg = GetForegroundWindow()
            ft = GetWindowThreadProcessId(fg, None) if fg else 0
            me = GetCurrentThreadId()
            if ft and ft != me:
                AttachThreadInput(me, ft, True)
                SetForegroundWindow(hwnd)
                AttachThreadInput(me, ft, False)
            # last resort for windows that are already open (it would restore a minimized one at the wrong size)
            if not was_minimized and GetForegroundWindow() != hwnd:
                SwitchToThisWindow(hwnd, True)
            fg_now = GetForegroundWindow()
            if fg_now != hwnd and not was_minimized:   # a minimized one comes forward a moment later, by itself
                log('activate: %x not in front; foreground is %s' % (hwnd, class_name(fg_now) if fg_now else None))
        dbg('activate %x (%s) from %s: in front now: %s' % (hwnd, window_text(hwnd)[:30],
                                                             class_name(fg0) if fg0 else None, GetForegroundWindow() == hwnd))
        self.last_fg = hwnd
        self.flashing.pop(hwnd, None)
        self.update_active()
        if self.cfg.get('fix_stuck_on_top', True):
            # a moment later, so a minimized window has come back to its real size first
            def check(h=hwnd):
                fixed = clear_topmost_over(h, self.own)
                for f in fixed:
                    log('activate: "%s" was always-on-top over "%s"; turned that off' % (window_text(f)[:40],
                                                                                         window_text(h)[:40]))
            threading.Timer(0.35, check).start()

    def click_app(self, g):
        wins = [h for h in g.windows if IsWindow(h)]
        dbg('click on %s: windows %s, foreground %s, last %s' % (g.name, [hex(h) for h in wins],
                                                                hex(GetForegroundWindow() or 0), hex(self.last_fg or 0)))
        if not wins:
            self.launch(g)
            return
        fg = GetForegroundWindow()
        if fg in self.own or not fg:
            fg = self.last_fg
        fg = GetAncestor(fg, GA_ROOTOWNER) or fg if fg else fg
        if fg in wins and not IsIconic(fg):
            if len(wins) == 1:
                PostMessageW(fg, WM_SYSCOMMAND, SC_MINIMIZE, 0)
                self.last_fg = None
                self.active_group = None
                self.request_render()
                # normally the dock didn't take focus for this click and Windows activates the next window by itself
                self.give_back_focus(skip=fg)
            else:
                self.activate(wins[-1])   # cycle through the app's windows
        else:
            self.activate(wins[0])

    def click(self, it):
        k = it.kind
        if k == 'start':
            press_keys(VK_LWIN)
        elif k == 'search':
            press_keys(VK_LWIN, ord('S'))
        elif k == 'taskview':
            press_keys(VK_LWIN, VK_TAB)
        elif k == 'app':
            self.click_app(it.group)
        elif k == 'tray':
            self.open_tray()
        elif k == 'settings':
            self.popup(self.dock_menu())
        elif k == 'status':
            if getattr(self, 'hover_load', False):
                self.panel.hide()
                shell_open('taskmgr.exe')
            elif self.panel.visible:
                self.panel.hide()
            else:
                self.panel.show(it)
        elif k == 'clock':
            # calendar and notifications open at the right edge. Windows reuses this panel and keeps wherever
            # it was last placed, so pin it to the right every time
            self.open_flyout(it, 'N', 'Windows.UI.Core.CoreWindow', 'Notification Center', align_right=True)

    def open_flyout(self, it, key, cls, title, align_right=False):
        """Open a Windows panel (Quick Settings with Win+A, calendar and notifications with Win+N) and place it
        just above the dock: centred on the clicked item, or against the right edge of the screen."""
        self.flyout = (it, cls, title, time.time(), align_right)
        if key == 'N':
            self.preplace_notifications()
        press_keys(VK_LWIN, ord(key))
        SetTimer(self.hwnd, T_FLYOUT, 15, None)

    def preplace_notifications(self):
        """Windows opens its calendar and notifications panel wherever it was last put, at its last size. Size and
        place it for the space above the dock while it's still closed (resizing an open panel closes it), so it
        opens in the right spot with nothing cut off at the top."""
        h = FindWindowW('Windows.UI.Core.CoreWindow', 'Notification Center')
        if not h or (IsWindowVisible(h) and not is_cloaked(h)):
            return
        m, s = self.mon, self.scale
        r = window_rect(h)
        w = r.right - r.left
        bottom = int(m.bottom - self.margin_px - self.body_h - 12 * s)
        if w > 0 and (r.left, r.top, r.right, r.bottom) != (m.right - w, m.top, m.right, bottom):
            SetWindowPos(h, None, m.right - w, m.top, w, bottom - m.top, SWP_NOACTIVATE | 0x4)

    def on_flyout_timer(self):
        it, cls, title, t0, align_right = self.flyout
        fg = GetForegroundWindow()
        if fg and class_name(fg) == cls and (title is None or window_text(fg) == title):
            KillTimer(self.hwnd, T_FLYOUT)
            r, m, s = window_rect(fg), self.mon, self.scale
            w, h = r.right - r.left, r.bottom - r.top
            cx = self.win_x + self.side_pad + it.x + it.w / 2.0
            x = m.right - w if align_right else int(max(m.left, min(m.right - w, cx - w / 2.0)))
            bottom = m.bottom - self.margin_px - self.body_h - 12 * s     # the panel sits at the window's bottom
            SetWindowPos(fg, None, x, int(bottom - h), 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x4)
        elif time.time() - t0 > 1.5:
            KillTimer(self.hwnd, T_FLYOUT)

    def open_tray(self):
        """Open Windows' hidden-icons popup without ever showing the taskbar: Win+B focuses the (still hidden)
        tray, then Enter opens the popup. Enter is only sent once the tray really has focus, so it can't land in
        the app you were using."""
        self.tray_prev = self.last_fg
        self.tray_popup = None
        self.tray_step = 'focus'
        self.tray_t0 = time.time()
        press_keys(VK_LWIN, ord('B'))
        SetTimer(self.hwnd, T_TRAY, 15, None)

    def adopt_tray_popup(self, popup):
        """The hidden-icons popup is open: move it above our ^ button."""
        self.tray_popup = popup
        it = next((i for i in self.items if i.kind == 'tray'), None)
        if it is None:
            return
        r, m, s = window_rect(popup), self.mon, self.scale
        w, h = r.right - r.left, r.bottom - r.top
        cx = self.win_x + self.side_pad + it.x + it.w / 2.0
        x = int(max(m.left + 8 * s, min(m.right - w - 8 * s, cx - w / 2.0)))
        y = int(m.bottom - self.margin_px - self.body_h - 10 * s - h)
        SetWindowPos(popup, None, x, y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x4)   # 0x4 = SWP_NOZORDER

    @staticmethod
    def visible_tray_popup():
        for name in ('TopLevelWindowForOverflowXamlIsland', 'NotifyIconOverflowWindow'):
            h = FindWindowW(name, None)
            if h and IsWindowVisible(h) and not is_cloaked(h):
                return h
        return None

    def on_tray_timer(self):
        fg = GetForegroundWindow()
        cls = class_name(fg) if fg else ''
        waited = time.time() - self.tray_t0
        popup = self.visible_tray_popup()
        if self.tray_step == 'focus':
            if cls == 'Shell_TrayWnd':
                press_keys(VK_RETURN)
                self.tray_step, self.tray_t0 = 'open', time.time()
            elif waited > 0.8:
                self.tray_step = 'done'           # the tray never got focus: send nothing
        elif self.tray_step == 'open':
            if popup:
                self.adopt_tray_popup(popup)
                self.tray_step = 'shown'
                KillTimer(self.hwnd, T_TRAY)
                SetTimer(self.hwnd, T_TRAY, 200, None)
            elif waited > 1.2:
                self.tray_step = 'done'
        elif self.tray_step == 'shown':
            if popup:
                if popup != self.tray_popup:
                    self.adopt_tray_popup(popup)
                return
            if cls in TRAY_CLASSES and cls not in ('Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
                return                          # e.g. a tray icon's right-click menu is open
            self.tray_step = 'done'
        if self.tray_step == 'done':
            KillTimer(self.hwnd, T_TRAY)
            self.taskbar.enforce()
            # the hidden tray may still hold keyboard focus: hand it back to the app you were using
            if class_name(GetForegroundWindow() or 0) in ('Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
                prev = getattr(self, 'tray_prev', None)
                if prev and IsWindow(prev):
                    self.activate(prev)

    # ------------------------------------------------------------- menus
    def popup(self, menu, x=None):
        if x is None:
            x, _ = cursor_pos()
        y = self.by - 8 * self.scale
        self.menu_open = True
        self.preview.hide()
        self.hover = None
        self.set_click_focus(False)
        self.request_render()
        prev = GetForegroundWindow()
        if not prev or prev in self.own:
            prev = self.click_fg or self.last_fg   # a right-click on an app icon already took focus from it
        SetForegroundWindow(self.helper)
        try:
            action = menu.run(self.helper, x, y)
        finally:
            self.menu_open = False
        # run the choice while the menu still has focus: that's what lets a window you picked, or an app or
        # settings page it opens, come to the front
        launched = LAST_LAUNCH[0]
        if action:
            try:
                action()
            except Exception:
                log('menu action failed', traceback.format_exc())
        if GetForegroundWindow() in (self.helper, None) and prev and IsWindow(prev) and prev not in self.own:
            if LAST_LAUNCH[0] != launched:
                self.click_fg = prev   # keep focus until the new window takes it (give_back_focus after 10 s)
                SetTimer(self.hwnd, T_REFOCUS, 10000, None)
            else:
                SetForegroundWindow(prev)
        self.request_render()

    def app_menu(self, g):
        m = Menu()
        wins = [h for h in g.windows if IsWindow(h)]
        if len(wins) > 1:
            for h in wins[:15]:
                title = (window_text(h) or g.name).replace('&', '&&')
                m.add((title[:60] + '\u2026') if len(title) > 60 else title, lambda h=h: self.activate(h))
            m.sep()
        m.add('New window' if wins else 'Open', lambda: self.launch(g))
        if g.pin:
            m.add('Unpin from dock', lambda: self.unpin(g))
        else:
            m.add('Pin to dock', lambda: self.pin(g))
        if wins:
            m.sep()
            if len(wins) == 1:
                m.add('Close window', lambda: close_window(wins[0]))
            else:
                m.add('Close all windows', lambda: [close_window(h) for h in wins])
        return m

    def status_menu(self):
        m = Menu()
        m.add('Network && internet settings', lambda: shell_open('ms-settings:network'))
        m.add('Wi-Fi networks', lambda: shell_open('ms-availablenetworks:'))
        m.add('Bluetooth && devices', lambda: shell_open('ms-settings:bluetooth'))
        m.sep()
        m.add('Sound settings', lambda: shell_open('ms-settings:sound'))
        m.add('Volume mixer', lambda: shell_open('ms-settings:apps-volume'))
        m.add('Mute / unmute', lambda: press_keys(VK_VOLUME_MUTE))
        m.sep()
        m.add('Power && battery', lambda: shell_open('ms-settings:batterysaver'))
        m.add('Quick settings', lambda: press_keys(VK_LWIN, ord('A')))
        m.sep()
        du = m.sub('Data used per network')
        rows = self.usage.summary()
        if not rows:
            du.add('Nothing counted yet', None, enabled=False)
        else:
            since = self.usage.since()
            du.add('All networks:  today %s  ·  this month %s  ·  since %s: %s'
                   % (format_bytes(sum(r[1] for r in rows)), format_bytes(sum(r[2] for r in rows)), since,
                      format_bytes(sum(r[3] for r in rows))), lambda: None)
            du.add('(Windows keeps only the last 59 days; older use isn’t recorded anywhere)', None,
                   enabled=False)
            du.sep()
        for net, today, month, total, _last30 in rows:
            du.add('%s:  today %s  ·  this month %s  ·  since %s: %s'
                   % (shown_net(net), format_bytes(today), format_bytes(month), since, format_bytes(total)),
                   lambda: None)
        m.sep()
        c = self.cfg
        m.add('Show internet speed', lambda: self.toggle('show_speed'), checked=c.get('show_speed', True))
        m.add('Speed in Mbps (bits)', lambda: self.toggle('speed_bits'), checked=c.get('speed_bits'),
              enabled=c.get('show_speed', True))
        m.add('Show CPU and memory use', lambda: self.set_opt('show_cpu_ram', not c.get('show_cpu_ram', True)),
              checked=c.get('show_cpu_ram', True))
        m.add('Task Manager', lambda: shell_open('taskmgr.exe'))
        return m

    def clock_menu(self):
        m = Menu()
        m.add('Calendar && notifications', lambda: press_keys(VK_LWIN, ord('N')))
        m.add('Adjust date and time', lambda: shell_open('ms-settings:dateandtime'))
        m.add('Notification settings', lambda: shell_open('ms-settings:notifications'))
        m.sep()
        m.add('Show desktop', lambda: press_keys(VK_LWIN, ord('D')))
        return m

    SHOW_DESKTOP = 'shell:::{3080F90D-D7AD-11D9-BD98-0000947B0257}'
    EXPLORER = 'shell:AppsFolder\\Microsoft.Windows.Explorer'

    def describe_target(self, target):
        """A short name for a touchpad-corner target: the dock app it opens, 'Show desktop', a shortcut's name..."""
        if not target:
            return 'nothing'
        if target == self.SHOW_DESKTOP:
            return 'Show desktop'
        if target.startswith(ACTION_PREFIX):
            return dict(CORNER_ACTIONS).get(target[len(ACTION_PREFIX):], target[len(ACTION_PREFIX):])
        if target.lower().startswith('shell:appsfolder\\'):
            aid = target.split('\\', 1)[1].lower()
            for g in self.group_list:
                if aid in ((g.aumid or '').lower(), g.key.lower().split(':', 1)[-1]):
                    return g.name
            for name, sid in self.start_apps:
                if sid.lower() == aid:
                    return name
            return 'File Explorer' if aid == 'microsoft.windows.explorer' else aid.split('!')[0].split('_')[0]
        return os.path.splitext(os.path.basename(target))[0] or target

    def corner_actions(self, corner):
        v = (self.cfg.get('touchpad_corners') or {}).get(corner)
        return list(v) if isinstance(v, list) else ([v] if v else [])

    def set_corner(self, corner, taps, target):
        """taps: 1, 2 or 3. Stores a plain value for one action, a list [one, two, three taps] for more.
        taps 0: press and hold, kept apart in `touchpad_holds`."""
        if taps == 0:
            holds = dict(self.cfg.get('touchpad_holds') or {})
            if target:
                holds[corner] = target
            else:
                holds.pop(corner, None)
            self.set_opt('touchpad_holds', holds)
            return
        acts = self.corner_actions(corner)
        while len(acts) < taps:
            acts.append(None)
        acts[taps - 1] = target
        while acts and not acts[-1]:
            acts.pop()
        corners = dict(self.cfg.get('touchpad_corners') or {})
        if not acts:
            corners.pop(corner, None)
        else:
            corners[corner] = acts[0] if len(acts) == 1 else acts
        self.set_opt('touchpad_corners', corners)

    def front_app_target(self):
        """(name, target) for the app you were using when you opened the menu, or (None, None)."""
        h = self.click_fg or self.last_fg
        g = next((g for g in self.group_list if h in g.windows), None)
        if g is None:
            return None, None
        if g.aumid:
            return g.name, 'shell:AppsFolder\\' + g.aumid
        target = (g.pin or {}).get('path') or g.exe
        return (g.name, target) if target else (None, None)

    def corners_menu(self, m):
        self.refresh_start_apps()
        name, front = self.front_app_target()
        for corner in TOUCHPAD_CORNERS:
            acts = self.corner_actions(corner)
            cm = m.sub(corner.replace('-', ' ').capitalize())
            for taps, label in ((1, 'One tap'), (2, 'Two taps'), (3, 'Three taps'), (0, 'Press and hold')):
                if taps == 0:
                    cm.sep()
                    cur = (self.cfg.get('touchpad_holds') or {}).get(corner)
                else:
                    cur = acts[taps - 1] if len(acts) >= taps else None
                self.target_menu(cm.sub('%s: %s' % (label, self.describe_target(cur))), corner, taps, cur,
                                 name, front)
        m.sep()
        c = self.cfg
        swipes = c.get('touchpad_edge_swipes', True)
        m.add('Slide along the top edge for volume, the bottom edge for brightness',
              lambda: self.set_opt('touchpad_edge_swipes', not swipes), checked=swipes)
        sp = m.sub('Slide speed')
        for label, v in (('Slow', 'slow'), ('Normal', 'normal'), ('Fast', 'fast')):
            sp.add(label, lambda v=v: self.set_opt('touchpad_slide_speed', v),
                   checked=c.get('touchpad_slide_speed', 'normal') == v, enabled=swipes)
        m.add('Reverse slide direction (sliding left turns it up)',
              lambda: self.set_opt('touchpad_slide_reverse', not c.get('touchpad_slide_reverse')),
              checked=bool(c.get('touchpad_slide_reverse')), enabled=swipes)
        m.sep()
        m.add('Websites and other targets: edit settings file…',
              lambda: shell_open('notepad.exe', '"%s"' % CONFIG_PATH))

    def target_menu(self, tm, corner, taps, cur, name, front):
        """What one corner gesture runs: one, two or three taps (taps 1..3) or press and hold (taps 0)."""
        if front:
            tm.add('The app in front: %s' % name,
                   lambda c=corner, t=taps, f=front: self.set_corner(c, t, f), checked=cur == front)
        tm.add('Show desktop', lambda c=corner, t=taps: self.set_corner(c, t, self.SHOW_DESKTOP),
               checked=cur == self.SHOW_DESKTOP)
        tm.add('File Explorer', lambda c=corner, t=taps: self.set_corner(c, t, self.EXPLORER),
               checked=cur == self.EXPLORER)
        tm.add('Nothing', lambda c=corner, t=taps: self.set_corner(c, t, None), checked=not cur)
        tm.sep()
        if cur and cur not in (front, self.SHOW_DESKTOP, self.EXPLORER) and not cur.startswith(ACTION_PREFIX):
            tm.add(self.describe_target(cur), lambda: None, checked=True)   # set earlier: a file, an app...
        am = tm.sub('An action')
        for aid, label in CORNER_ACTIONS:
            am.add(label, lambda c=corner, t=taps, v=ACTION_PREFIX + aid: self.set_corner(c, t, v),
                   checked=cur == ACTION_PREFIX + aid)
        self.apps_menu(tm.sub('An app'), corner, taps, cur)
        tm.add('A program or shortcut file…', lambda c=corner, t=taps: self.choose_corner_file(c, t))

    def run_action(self, aid):
        """A built-in corner action (CORNER_ACTIONS)."""
        if aid == 'play-pause':
            press_keys(VK_MEDIA_PLAY_PAUSE)
        elif aid == 'next-track':
            press_keys(VK_MEDIA_NEXT_TRACK)
        elif aid == 'previous-track':
            press_keys(VK_MEDIA_PREV_TRACK)
        elif aid == 'mute':
            press_keys(VK_VOLUME_MUTE)
            SetTimer(self.hwnd, T_SOON, 150, None)
        elif aid == 'screenshot':
            press_keys(VK_LWIN, VK_SHIFT, ord('S'))
        elif aid == 'lock':
            LockWorkStation()          # (Windows ignores a sent Win+L)
        elif aid == 'clipboard':
            press_keys(VK_LWIN, ord('V'))
        elif aid == 'task-view':
            press_keys(VK_LWIN, VK_TAB)
        elif aid == 'last-app':
            self.switch_to_last()
        elif aid == 'close-window':
            fg = GetForegroundWindow()
            root = (GetAncestor(fg, GA_ROOTOWNER) or fg) if fg else None
            # never the desktop, the dock or the Windows taskbar
            if root and root not in self.own and class_name(root) not in ('Progman', 'WorkerW', 'Shell_TrayWnd',
                                                                          'Shell_SecondaryTrayWnd'):
                close_window(root)
        else:
            log('unknown corner action:', aid)

    def refresh_start_apps(self):
        """Reload the Start menu's app list in the background (at start-up, and when the corners menu opens if the
        list is over a minute old, so newly installed apps show up)."""
        if time.time() - self.start_apps_t < 60:
            return
        self.start_apps_t = time.time()

        def load():
            apps = list_start_apps()
            if apps:
                self.start_apps = apps
        threading.Thread(target=load, name='start-apps', daemon=True).start()

    def apps_menu(self, m, corner, taps, cur):
        """'An app' submenu: every Start menu app, grouped by first letter, like All apps in Start."""
        if not self.start_apps:
            m.add('Loading the app list…', lambda: None, enabled=False)
            return
        groups = {}
        for name, aid in self.start_apps:
            ch = name[0].upper()
            groups.setdefault(ch if 'A' <= ch <= 'Z' else '#', []).append((name, aid))
        for ch in sorted(groups, key=lambda k: (k != '#', k)):
            sm = m.sub(ch)
            for name, aid in groups[ch]:
                target = 'shell:AppsFolder\\' + aid
                sm.add(name.replace('&', '&&'), lambda c=corner, t=taps, v=target: self.set_corner(c, t, v),
                       checked=bool(cur) and cur.lower() == target.lower())

    def choose_corner_file(self, corner, taps):
        """Windows' Open dialog: pick any program, shortcut or file for a corner's one, two or three taps."""
        how = {0: 'press and hold', 1: 'one tap', 2: 'two taps', 3: 'three taps'}[taps]
        path = pick_file('Choose what %s, %s opens' % (corner.replace('-', ' '), how))
        if path:
            self.set_corner(corner, taps, path)
            log('touchpad %s, %s: set to %s' % (corner, how, path))

    def dock_menu(self):
        c = self.cfg
        m = Menu()
        m.add('Task Manager', lambda: shell_open('taskmgr.exe'))
        m.add('Windows Settings', lambda: shell_open('ms-settings:'))
        m.add('Show desktop', lambda: press_keys(VK_LWIN, ord('D')))
        m.add('Show hidden tray icons', self.open_tray)
        m.sep()
        size = m.sub('Icon size')
        for label, v in (('Small', 24), ('Medium', 30), ('Large', 36), ('Extra large', 44)):
            size.add(label, lambda v=v: self.set_opt('icon_size', v), checked=c['icon_size'] == v)
        look = m.sub('Appearance')
        for label, v in (('Follow Windows', 'auto'), ('Dark glass', 'dark'), ('Light glass', 'light')):
            look.add(label, lambda v=v: self.set_opt('theme', v), checked=c.get('theme') == v)
        look.sep()
        look.add('Frosted glass (less see-through)', lambda: self.toggle('frosted'), checked=c.get('frosted'))
        look.sep()
        live = self.body_bd is not None
        for label, v in (('Corners: subtle', 8), ('Corners: rounded', 13), ('Corners: Mac-like', 18),
                         ('Corners: pill', 99)):
            look.add(label, lambda v=v: self.set_opt('corner_radius', v),
                     checked=live and c.get('corner_radius', 18) == v, enabled=live)
        self.corners_menu(m.sub('Touchpad corners'))
        btn = m.sub('Buttons')
        btn.add('Search', lambda: self.toggle('show_search'), checked=c.get('show_search'))
        btn.add('Task View', lambda: self.toggle('show_taskview'), checked=c.get('show_taskview'))
        btn.add('Battery percentage', lambda: self.toggle('show_battery_percent'), checked=c.get('show_battery_percent'))
        btn.add('Internet speed', lambda: self.toggle('show_speed'), checked=c.get('show_speed', True))
        btn.add('Internet speed in Mbps (bits)', lambda: self.toggle('speed_bits'), checked=c.get('speed_bits'),
                enabled=c.get('show_speed', True))
        btn.add('CPU and memory use', lambda: self.set_opt('show_cpu_ram', not c.get('show_cpu_ram', True)),
                checked=c.get('show_cpu_ram', True))
        btn.add('Date under the time', lambda: self.toggle('show_date'), checked=c.get('show_date'))
        btn.add('Settings button (the gear)',
                lambda: self.set_opt('show_settings_button', not c.get('show_settings_button', True)),
                checked=c.get('show_settings_button', True))
        m.add('Magnify icons on hover', lambda: self.toggle('magnify'), checked=c.get('magnify'))
        m.add('Show app names on hover', lambda: self.toggle('labels'), checked=c.get('labels'))
        m.add('Window previews on hover', lambda: self.toggle('previews'), checked=c.get('previews'))
        m.add('Auto-hide when a window needs the space', lambda: self.toggle('autohide'), checked=c.get('autohide'))
        m.add('Keep windows above the dock (rearranges desktop icons)', lambda: self.toggle('reserve_space'),
              checked=c.get('reserve_space'), enabled=not c.get('autohide'))
        m.add('Hide the Windows taskbar', lambda: self.toggle('hide_windows_taskbar'),
              checked=c.get('hide_windows_taskbar'))
        auto = bool(c.get('start_with_windows')) and not autostart_blocked()   # what Windows will really do
        m.add('Start with Windows', lambda: self.set_start_with_windows(not auto), checked=auto)
        m.add('Edit settings file\u2026', lambda: shell_open('notepad.exe', '"%s"' % CONFIG_PATH))
        m.sep()
        m.add('Restart dock', self.restart)
        m.add('Quit dock (bring back the taskbar)', self.quit)
        return m

    def set_opt(self, key, value):
        self.cfg[key] = value
        self.apply_config()

    def set_keep_awake(self, on):
        """Keep the PC and the screen from going to sleep while the dock runs (like PowerToys Awake). Not saved:
        it ends when you switch it off, quit or restart the dock."""
        self.keep_awake = bool(on)
        SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0))
        log('keep awake', 'on' if on else 'off')

    def toggle(self, key):
        self.set_opt(key, not self.cfg.get(key))

    def set_start_with_windows(self, on):
        if on:
            unblock_autostart()
        self.set_opt('start_with_windows', on)

    def pin(self, g):
        p = {'name': g.name}
        if g.aumid and shell_item_exists('shell:AppsFolder\\' + g.aumid):
            p['aumid'] = g.aumid
        elif g.exe:
            p['path'] = g.exe
        else:
            return
        self.cfg['pins'].append(p)
        self.apply_config()

    def unpin(self, g):
        self.cfg['pins'] = [p for p in self.cfg['pins'] if pin_key(p) != g.key]
        self.apply_config()

    def apply_config(self):
        save_config(self.cfg)
        self.cfg_mtime = self._cfg_mtime()
        self.theme = Theme(self.cfg)
        self.refresh_blur()
        apply_menu_theme(self.theme.light)
        self.icon_px_cache = None
        self._pin_cache = {}
        if self.cfg.get('hide_windows_taskbar', True):
            if not self.taskbar.active:
                self.taskbar.engage()
        elif self.taskbar.active:
            self.taskbar.release()
            self.cfg = self.taskbar.cfg
        set_autostart(bool(self.cfg.get('start_with_windows')))
        if self.cfg.get('autohide'):
            self.start_autohide()
        else:
            KillTimer(self.hwnd, T_AUTOHIDE)
            self.hide_target = 0.0
            if self.hide_offset:
                self.start_anim()
        self.refresh_windows(layout=False)
        self.relayout()
        self.register_hotkey()   # last_app_hotkey may have changed in the settings file

    def restart(self):
        pyw = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
        subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, LAUNCHER])

    def _cfg_mtime(self):
        try:
            return os.path.getmtime(CONFIG_PATH)
        except OSError:
            return 0

    def check_config_file(self):
        mt = self._cfg_mtime()
        if mt and mt != self.cfg_mtime:
            self.cfg_mtime = mt
            if mt == _saved_mtime[0]:
                return   # our own save
            try:
                with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                cfg = dict(DEFAULTS)
                cfg.update(data)
                if not isinstance(cfg.get('pins'), list):
                    cfg['pins'] = self.cfg['pins']
                self.cfg.clear()
                self.cfg.update(cfg)
                self.apply_config()
                log('settings reloaded')
            except Exception as e:
                log('settings file has an error, ignoring:', e)

    # ------------------------------------------------------------- animation
    def start_anim(self):
        if not self.anim_on:
            self.anim_on = True
            SetTimer(self.hwnd, T_ANIM, 15, None)

    def request_render(self):
        if not self.pending_render:
            self.pending_render = True
            PostMessageW(self.hwnd, WM_APP_RENDER, 0, 0)

    def update_targets(self):
        mag = self.cfg['magnify_amount'] if self.cfg.get('magnify') else 0.0
        active = self.mouse is not None and not self.dragging and not self.menu_open and mag > 0
        mx = (self.mouse[0] - self.side_pad) if active else 0
        radius = (self.icon_px + 14 * self.scale) * 2.3
        for it in self.items:
            if active and it.kind in MAG_KINDS:
                d = abs(mx - (it.x + it.w / 2.0))
                f = 0.5 * (1 + math.cos(math.pi * min(1.0, d / radius)))
                it.target = 1.0 + mag * f
            else:
                it.target = 1.0
        self.start_anim()

    def on_anim(self):
        busy = False
        for it in self.items:
            d = it.target - it.scale
            if abs(d) > 0.002:
                it.scale += d * 0.32
                busy = True
            else:
                it.scale = it.target
        if any(g.launch_t for g in self.group_list):
            busy = True
            now = time.time()
            for g in self.group_list:
                if g.launch_t and now - g.launch_t > 8:
                    g.launch_t = 0.0
        # an orange mark pulses for FLASH_PULSE seconds, then stays steady, so the dock doesn't redraw forever
        now_t = time.time()
        if any(now_t - t < FLASH_PULSE for t in self.flashing.values()):
            busy = True
        dx = self.shift_target - self.shift_x
        if abs(dx) > 0.5:
            self.shift_x += dx * 0.24
            busy = True
            self.place()
        elif self.shift_x != self.shift_target:
            self.shift_x = self.shift_target
            self.place()
        d = self.hide_target - self.hide_offset
        if abs(d) > 0.5:
            self.hide_offset += d * 0.28
            busy = True
            self.place()
        elif self.hide_offset != self.hide_target:
            self.hide_offset = self.hide_target
            self.place()
            if self.hide_target == 0.0:
                self.sample_backdrop()      # just slid up: match the tint to what's behind it now
        self.render()
        if not busy:
            self.anim_on = False
            KillTimer(self.hwnd, T_ANIM)

    # ------------------------------------------------------------- drawing
    def render(self):
        self.pending_render = False
        if not self.hwnd or self.quitting:
            return
        s, t = self.scale, self.theme
        W, H = self.win_w, self.win_h
        if self.surface is None or (self.surface.w, self.surface.h) != (W, H):
            if self.surface:
                self.surface.free()
            self.surface = Surface(W, H)
        c = self.surface.c
        c.clear()
        bx, by, bw, bh, r = self.side_pad, self.top_extra, self.body_w, self.body_h, self.radius
        self.draw_glass(c, bx, by, bw, bh, r)
        now = time.time()
        for it in self.items:
            if self.dragging and it.group is self.drag_group:
                continue
            self.draw_item(c, it, bx, by, now)
        if self.dragging:
            self.draw_drag(c, bx, by)
        elif self.hover and self.cfg.get('labels', True) and not self.pressing and not self.menu_open \
                and not (self.preview.visible and self.hover.kind == 'app'):
            self.draw_label(c, self.hover, bx, by)
        self.surface.present(self.hwnd, self.win_x, self.win_y)

    def sample_backdrop(self):
        """Measure how bright the area around the dock is, so the glass tint keeps icons and text readable."""
        if not self.body_bd or self.fs_hidden or self.hide_offset > 2 or not self.win_w:
            return
        try:
            luma = sample_luma([(self.win_x, self.win_y - 3, self.win_w, 2),
                                (self.win_x - 3, self.by, 2, self.body_h),
                                (self.win_x + self.win_w + 1, self.by, 2, self.body_h)])
        except Exception:
            return
        if luma is not None and (self.luma is None or abs(luma - self.luma) > 0.04):
            self.luma = luma
            self.request_render()

    def draw_glass(self, c, bx, by, bw, bh, r):
        """The glass slab: soft shadow, light tint over the live blur, gloss on the upper half,
        a bright edge that catches the light from above, and a fine dark outline for definition."""
        s, t = self.scale, self.theme
        c.ring_shadow(bx, by, bw, bh, r, s, 1.25, not t.light)
        c.fill_rrect(bx, by, bw, bh, r, t.tint(self.luma) if self.body_bd else t.fill)
        c.fill_rrect_gradient(bx, by, bw, bh, r, t.glaze_top, t.glaze_bottom)
        c.clip_rrect(bx, by, bw, bh, r)
        c.fill_rrect_gradient(bx, by, bw, bh * 0.52, 0.1, t.sheen_a, t.sheen_b)
        c.reset_clip()
        rim = max(1.0, 0.8 * s)
        c.stroke_rrect_gradient(bx + rim / 2, by + rim / 2, bw - rim, bh - rim, max(0.5, r - rim / 2),
                                t.rim_top, t.rim_bottom, rim)
        c.stroke_rrect(bx - 0.5, by - 0.5, bw + 1, bh + 1, r + 0.5, t.outline, 1.0)

    def item_image(self, it):
        if it.kind == 'app':
            return self.group_icon(it.group)
        return self.glyphs.get(it.kind)

    def draw_item(self, c, it, bx, by, now):
        s, t = self.scale, self.theme
        x0 = bx + it.x
        cx = x0 + it.w / 2.0
        cy = by + self.body_h / 2.0
        k = it.kind
        hov = self.hover is it
        pressed = hov and self.pressing and self.press is it
        mag_on = self.cfg.get('magnify') and self.cfg.get('magnify_amount', 0) > 0
        if hov and (k in ('tray', 'status', 'clock') or (k in MAG_KINDS and not mag_on)):
            c.fill_rrect(x0 + 2 * s, by + 5 * s, it.w - 4 * s, self.body_h - 10 * s, 8 * s,
                         t.pressed if pressed else t.hover)
        if k == 'sep':
            c.line(cx, cy - 11 * s, cx, cy + 11 * s, t.sep, max(1.0, 0.8 * s))
        elif k in MAG_KINDS:
            size = self.icon_px * it.scale * (0.9 if pressed else 1.0)
            bottom = by + self.icon_top + self.icon_px
            lift = 0.0
            g = it.group
            if g is not None and g.launch_t:
                ph = (now - g.launch_t) / 0.55
                if ph < 4:
                    lift = abs(math.sin(ph * math.pi)) * 9 * s
            img = self.item_image(it)
            c.image(img, cx - size / 2.0, bottom - size - lift, size, size)
            if g is not None and g.windows:
                flash_t = max((self.flashing[h] for h in g.windows if h in self.flashing), default=None)
                if flash_t is not None:
                    a = 0.55 + 0.45 * math.sin(now * 6) if now - flash_t < FLASH_PULSE else 1.0
                    col = (int(0xFF * a) << 24) | (t.flash & 0xFFFFFF)
                    w = 16 * s
                elif g is self.active_group:
                    col, w = t.accent, 16 * s
                else:
                    col, w = t.dot, 6 * s
                iy = by + self.body_h - 5.5 * s
                c.fill_rrect(cx - w / 2.0, iy - 1.5 * s, w, 3 * s, 1.5 * s, col)
        elif k == 'tray':
            c.text('\uE70E', font('icon', 12 * s), t.text2, x0, cy - 12 * s, it.w, 24 * s)
        elif k == 'settings':
            c.text('\uE713', font('icon', 14 * s), t.text2, x0, cy - 12 * s, it.w, 24 * s)   # gear
        elif k == 'status':
            self.draw_status(c, it, x0, cy)
        elif k == 'clock':
            si = self.sys
            if self.cfg.get('show_date', True):
                c.text(si.time_s, font('ui', 12.5 * s), t.text, x0, cy - 18 * s, it.w, 18 * s, 1, 2)
                c.text(si.date_s, font('ui', 11.5 * s), t.text2, x0, cy + 0.5 * s, it.w, 17 * s, 1, 0)
            else:
                c.text(si.time_s, font('ui', 13.5 * s), t.text, x0, cy - 12 * s, it.w, 24 * s)

    def draw_status(self, c, it, x0, cy):
        s, t, si = self.scale, self.theme, self.sys
        x = x0 + 10 * s
        gf = font('icon', 16 * s)
        for kind, w in self.status_parts():
            if kind == 'load':
                # CPU on top, memory below, like the speed: labels on the left, values right-aligned
                f = font('ui', 11 * s)
                warn = lambda v, hi: 0xFFFF6B6B if v is not None and v >= hi else t.text
                c.text('CPU', f, t.text2, x, cy - 17 * s, w, 16.5 * s, 0, 2)
                c.text(si.cpu_s, f, warn(si.cpu, 90), x, cy - 17 * s, w, 16.5 * s, 2, 2)
                c.text('RAM', f, t.text2, x, cy + 0.5 * s, w, 16.5 * s, 0, 0)
                c.text(si.ram_s, f, warn(si.ram and si.ram[0], 90), x, cy + 0.5 * s, w, 16.5 * s, 2, 0)
            elif kind == 'speed':
                # download on top, upload below (like the clock's two lines); arrows in a column, values
                # right-aligned so their units line up next to the Wi-Fi icon
                f = font('ui', 11 * s)
                aw = measure('↓', f)[0]
                vx, vw = x + aw + 3 * s, w - aw - 3 * s
                c.text('↓', f, t.text2, x, cy - 17 * s, aw + 2 * s, 16.5 * s, 0, 2)
                c.text(si.down_s, f, t.text, vx, cy - 17 * s, vw, 16.5 * s, 2, 2)
                c.text('↑', f, t.text2, x, cy + 0.5 * s, aw + 2 * s, 16.5 * s, 0, 0)
                c.text(si.up_s, f, t.text, vx, cy + 0.5 * s, vw, 16.5 * s, 2, 0)
            elif kind == 'net':
                if si.net == 'wifi':
                    c.text('\uE701', gf, t.dim, x, cy - 12 * s, w, 24 * s)
                    c.text(wifi_glyph(si.signal), gf, t.text, x, cy - 12 * s, w, 24 * s)
                elif si.net == 'ethernet':
                    c.text('\uE839', gf, t.text, x, cy - 12 * s, w, 24 * s)
                else:
                    c.text('\uF384', gf, t.text2, x, cy - 12 * s, w, 24 * s)
            elif kind == 'vol':
                c.text(volume_glyph(si.volume, si.muted), gf, t.text, x, cy - 12 * s, w, 24 * s)
            elif kind == 'bat':
                pct, charging, _ = si.battery
                col = t.text
                if not charging and pct <= 10:
                    col = 0xFFFF6B6B
                elif not charging and pct <= 20:
                    col = 0xFFFFC83D
                c.text(battery_glyph(pct, charging), gf, col, x, cy - 12 * s, w, 24 * s)
            elif kind == 'pct':
                c.text('%d%%' % si.battery[0], font('ui', 12 * s), t.text, x, cy - 12 * s, w + 4 * s, 24 * s, 0, 1)
            x += w + 6 * s

    def tooltip(self, it):
        k, si = it.kind, self.sys
        if k == 'app':
            return it.group.name
        if k == 'start':
            return 'Start'
        if k == 'search':
            return 'Search'
        if k == 'taskview':
            return 'Task View'
        if k == 'tray':
            return 'Show hidden icons'
        if k == 'settings':
            return 'GlassDock settings'
        if k == 'clock':
            return si.long_date
        if k == 'status':
            if getattr(self, 'hover_load', False) and si.ram:
                return 'CPU %s  ·  Memory in use %.1f of %.1f GB (%d%%)  ·  Click for Task Manager' \
                       % (si.cpu_s, si.ram[1] / 2.0 ** 30, si.ram[2] / 2.0 ** 30, si.ram[0])
            parts = []
            if si.net == 'wifi':
                parts.append('Wi-Fi%s' % ((': ' + shown_net(si.ssid)) if si.ssid else ''))
            elif si.net == 'ethernet':
                parts.append('Ethernet' + ('' if si.internet else ' (no internet)'))
            else:
                parts.append('Not connected')
            if si.volume is None:
                parts.append('No audio device')
            else:
                parts.append('Muted' if si.muted else 'Volume %d%%' % round(si.volume * 100))
            if si.battery:
                pct, charging, _ = si.battery
                parts.append('Battery %d%%%s' % (pct, ' (charging)' if charging else ''))
            if self.keep_awake:
                parts.append('Keep awake on')
            rows = self.usage.summary()
            if rows:
                parts.insert(1, 'Data used today %s, since %s: %s' % (format_bytes(sum(r[1] for r in rows)),
                                                                     self.usage.since(),
                                                                     format_bytes(sum(r[3] for r in rows))))
            return '  \u00b7  '.join(parts)
        return ''

    def draw_label(self, c, it, bx, by):
        text = self.tooltip(it)
        if not text:
            return
        if len(text) > 110:
            text = text[:109] + '\u2026'
        s, t = self.scale, self.theme
        f = font('ui', 12.5 * s)
        tw, _ = measure(text, f)
        pw, ph = tw + 22 * s, 27 * s
        cx = bx + it.x + it.w / 2.0
        if it.kind in MAG_KINDS:
            top = by + self.icon_top + self.icon_px - self.icon_px * it.scale
        else:
            top = by
        y = top - 7 * s - ph
        x = max(2 * s, min(self.win_w - pw - 2 * s, cx - pw / 2.0))
        c.fill_rrect(x, y, pw, ph, 8 * s, t.label_bg)
        c.stroke_rrect(x + 0.5, y + 0.5, pw - 1, ph - 1, 8 * s, t.label_border, 1.0)
        c.text(text, f, t.label_text, x, y - 0.5 * s, pw, ph, 1, 1)

    def draw_drag(self, c, bx, by):
        s = self.scale
        g = self.drag_group
        size = self.icon_px * 1.12
        cx = self.drag_x - self.drag_dx
        y = by + self.icon_top + self.icon_px - size - 6 * s
        c.image(self.group_icon(g), cx - size / 2, y, size, size, 0.45 if self.drag_remove else 0.92)
        if self.drag_remove:
            t = self.theme
            f = font('ui', 12 * s)
            text = 'Remove from dock'
            tw, _ = measure(text, f)
            pw, ph = tw + 20 * s, 25 * s
            x = max(2 * s, min(self.win_w - pw - 2 * s, cx - pw / 2))
            c.fill_rrect(x, y - ph - 6 * s, pw, ph, 8 * s, t.label_bg)
            c.text(text, f, t.label_text, x, y - ph - 6 * s, pw, ph)

    # ------------------------------------------------------------- input
    def hit(self, x, y):
        bx = x - self.side_pad
        by = y - self.top_extra
        if by > self.body_h + 2 * self.scale:
            return None
        if by < 0:
            # only magnified icons poke above the dock
            for it in self.items:
                if it.kind in MAG_KINDS and it.x <= bx < it.x + it.w:
                    if by >= -(self.icon_px * (it.scale - 1.0)) - 2 * self.scale:
                        return it
            return None
        for it in self.items:
            if it.x <= bx < it.x + it.w:
                return None if it.kind == 'sep' else it
        return None

    def set_hover(self, it):
        if it is self.hover:
            return
        self.hover = it
        if not self.pressing:
            self.set_click_focus(self.click_takes_focus(it))
        if it is not None and it.kind == 'app' and it.group.windows and self.cfg.get('previews', True) \
                and not self.dragging and not self.menu_open:
            self.prev_candidate = it.group
            KillTimer(self.hwnd, T_PREV_HIDE)
            if self.preview.visible and self.preview.group is it.group:
                pass
            else:
                SetTimer(self.hwnd, T_PREV_SHOW, 90 if self.preview.visible else 520, None)
        else:
            KillTimer(self.hwnd, T_PREV_SHOW)
            if self.preview.visible:
                SetTimer(self.hwnd, T_PREV_HIDE, 320, None)

    def on_mouse_move(self, x, y):
        if not self.tracking:
            tme = TRACKMOUSEEVENT(sizeof(TRACKMOUSEEVENT), TME_LEAVE, self.hwnd, 0)
            TrackMouseEvent(byref(tme))
            self.tracking = True
        self.mouse = (x, y)
        if self.cfg.get('autohide'):
            self.hide_target = 0.0
        if self.pressing and self.press is not None:
            px, py = self.press_xy
            if not self.dragging and self.press.kind == 'app' and self.press.group.pin \
                    and (abs(x - px) > 7 * self.scale or abs(y - py) > 12 * self.scale):
                self.dragging = True
                self.drag_group = self.press.group
                self.drag_dx = px - (self.side_pad + self.press.x + self.press.w / 2.0)
                self.preview.hide()
            if self.dragging:
                self.drag_x = x
                self.drag_remove = y < self.top_extra - 40 * self.scale
                self.drag_reorder()
                self.render()
                return
        self.set_hover(self.hit(x, y))
        sub = self.on_load_part(x)
        if sub != getattr(self, 'hover_load', False):
            self.hover_load = sub          # the label changes between the CPU/memory part and the rest
            self.request_render()
        self.update_targets()

    def on_load_part(self, x):
        """The pointer (x in the dock window) is over the CPU and memory readout."""
        it = self.hover
        if it is None or it.kind != 'status' or not self.cfg.get('show_cpu_ram', True):
            return False
        part = self.status_part_at(it, 'load')
        rx = x - (self.side_pad + it.x)
        return bool(part) and rx < part[0] + part[1] + 3 * self.scale

    def drag_reorder(self):
        pins = self.cfg['pins']
        cur = next((i for i, p in enumerate(pins) if pin_key(p) == self.drag_group.key), None)
        if cur is None:
            return
        centre = self.drag_x - self.drag_dx - self.side_pad
        others = [it for it in self.items if it.kind == 'app' and it.group.pin and it.group is not self.drag_group]
        new = sum(1 for it in others if it.x + it.w / 2.0 < centre)
        if new != cur:
            pins.insert(new, pins.pop(cur))
            self.build_groups(getattr(self, '_last_infos', []), layout=False)
            self.relayout()

    def on_mouse_leave(self):
        self.tracking = False
        self.mouse = None
        if not self.pressing:
            self.set_hover(None)
        self.update_targets()
        self.hide_since = time.time()

    def on_lbutton_down(self, x, y):
        it = self.hit(x, y)
        dbg('press at %d,%d on %s' % (x, y, it.ident if it is not None else None))
        self.press = it
        self.press_xy = (x, y)
        self.pressing = it is not None
        if it is not None:
            SetCapture(self.hwnd)
            KillTimer(self.hwnd, T_PREV_SHOW)
            self.render()

    def on_lbutton_up(self, x, y):
        was_press, was_drag = self.press, self.dragging
        self.pressing = False
        self.dragging = False
        ReleaseCapture()
        if was_drag:
            if self.drag_remove:
                self.unpin(self.drag_group)
            else:
                save_config(self.cfg)
                self.cfg_mtime = self._cfg_mtime()
            self.drag_group = None
            self.drag_remove = False
            self.relayout()
            self.give_back_focus()
        else:
            it = self.hit(x, y)
            dbg('release at %d,%d on %s (pressed on %s)' % (x, y, it.ident if it is not None else None,
                                                           was_press.ident if was_press is not None else None))
            if it is not None and it is was_press:
                self.preview.hide()
                if it.kind != 'status':
                    self.panel.hide()
                launched = LAST_LAUNCH[0]
                self.click(it)
                if LAST_LAUNCH[0] == launched:
                    SetTimer(self.hwnd, T_REFOCUS, 1500, None)   # safety net: the dock never keeps focus
            else:
                self.give_back_focus()     # pressed, then let go somewhere else
        self.press = None
        self.on_mouse_move(x, y) if 0 <= x < self.win_w and 0 <= y < self.win_h else self.on_mouse_leave()
        self.request_render()

    def on_rbutton_up(self, x, y):
        it = self.hit(x, y)
        if it is None or it.kind == 'sep':
            self.popup(self.dock_menu())
        elif it.kind == 'app':
            self.popup(self.app_menu(it.group))
        elif it.kind == 'start':
            press_keys(VK_LWIN, ord('X'))
        elif it.kind in ('status', 'tray'):
            self.popup(self.status_menu())
        elif it.kind == 'clock':
            self.popup(self.clock_menu())
        else:
            self.popup(self.dock_menu())

    def on_mbutton_up(self, x, y):
        it = self.hit(x, y)
        if it is not None and it.kind == 'app':
            self.launch(it.group)

    def on_wheel(self, delta, sx, sy):
        x, y = sx - self.win_x, sy - self.win_y
        it = self.hit(x, y)
        if it is not None and it.kind in ('status', 'tray', 'clock'):
            press_keys(VK_VOLUME_UP if delta > 0 else VK_VOLUME_DOWN)
            SetTimer(self.hwnd, T_SOON, 60, None)

    # ------------------------------------------------------------- timers & events
    def on_tick(self):
        self.heartbeat = time.time()
        self.tick_n += 1
        before = self.sys.snapshot()
        self.sys.poll_clock()
        if not self.hidden():
            self.sys.poll_volume()
        self.sys.poll_speed()
        if self.cfg.get('show_cpu_ram', True):
            self.sys.poll_load()
        si = self.sys
        net = (si.ssid or getattr(si, 'net_name', '') or 'Wi-Fi') if si.net == 'wifi' else \
            ((getattr(si, 'net_name', '') or 'Ethernet') if si.net == 'ethernet' else '')
        self.usage.add(net, *getattr(si, 'delta', (0, 0)))
        if self.tick_n % 4 == 1:
            self.sys.poll_network()
        else:
            self.sys.take_network()
        if self.tick_n % 10 == 1:
            self.sys.poll_battery()
        if self.tick_n % 3 == 0:
            self.refresh_windows()
        if self.tick_n % 2 == 0:
            self.check_config_file()
        self.taskbar.enforce()
        if self.tick_n % 2 == 0:
            self.sample_backdrop()
        if self.tick_n % 5 == 0 and self.taskbar.active:
            self.taskbar.install_hook()
        self.check_fullscreen()
        if self.sys.snapshot() != before:
            self.status_changed()

    def status_changed(self):
        if self.status_signature() != self.status_sig:
            self.relayout()
        else:
            self.request_render()
        if self.panel.visible and not self.panel.drag:
            self.panel.render()

    def check_fullscreen(self):
        st = c_int()
        busy = False
        try:
            if SHQueryUserNotificationState(byref(st)) == 0:
                busy = st.value in (2, 3, 4)
        except OSError:
            pass
        self.set_fullscreen(busy or self.appbar_fs or self.foreground_covers_screen())

    def foreground_covers_screen(self):
        """A borderless window covering the whole screen (video, game, F11 browser) is active."""
        fg = GetForegroundWindow()
        if not fg or fg in self.own:
            return False
        if class_name(fg) in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
            return False
        r, m = window_rect(fg), self.mon
        if not (r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom):
            return False
        if IsZoomed(fg):
            return False   # an ordinary maximized window
        return (GetWindowLongPtrW(fg, GWL_STYLE) & WS_CAPTION) != WS_CAPTION

    def set_fullscreen(self, fs):
        if fs == self.fs_hidden:
            return
        self.fs_hidden = fs
        if fs:
            self.preview.hide()
            self.panel.hide()
            ShowWindow(self.hwnd, SW_HIDE)
            ShowWindow(self.body, SW_HIDE)
        else:
            self.sys.poll_volume()
            self.place()
            ShowWindow(self.body, SW_SHOWNOACTIVATE)
            ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            SetWindowPos(self.body, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self.render()

    def start_autohide(self):
        self.autohide_ms = 100
        SetTimer(self.hwnd, T_AUTOHIDE, 100, None)

    def come_up(self):
        """Slide back up. The volume isn't read while the dock is out of sight, so read it now."""
        if self.hide_target != 0.0:
            self.hide_target = 0.0
            self.sys.poll_volume()
            self.start_anim()

    def on_autohide_timer(self):
        if not self.cfg.get('autohide'):
            return
        ms = 250 if idle_ms() > 1000 else 100     # look at the mouse less often while nobody is using the PC
        if ms != self.autohide_ms:
            self.autohide_ms = ms
            SetTimer(self.hwnd, T_AUTOHIDE, ms, None)
        x, y = cursor_pos()
        m = self.mon
        s = self.scale
        hidden_h = float(self.body_h + self.margin_px + 6 * s)
        in_x = self.bx - 40 * s <= x <= self.bx + self.body_w + 40 * s
        # at the bottom edge, or (once it's up) anywhere between the dock's top and the screen's bottom
        near = in_x and (y >= m.bottom - 2 or
                         (self.hide_target == 0.0 and y >= m.bottom - self.margin_px - self.body_h - 6 * s))
        over = (self.mouse is not None or self.menu_open or self.preview.visible or self.pressing or self.panel.visible
                or self.shift_target != 0.0)
        if near or over or not self.active_window_needs_space():
            self.hide_since = time.time()
            self.come_up()
        elif time.time() - self.hide_since > 0.7 and self.hide_target != hidden_h:
            self.hide_target = hidden_h
            self.start_anim()

    def active_window_needs_space(self):
        """True when the window you're using reaches into the dock's spot (so the dock should step aside)."""
        fg = GetForegroundWindow()
        if not fg or fg in self.own or IsIconic(fg) or is_cloaked(fg):
            return False
        if class_name(fg) in SHELL_SURFACES:
            return False
        r = wt.RECT()
        if DwmGetWindowAttribute(fg, 9, byref(r), sizeof(r)) != 0:   # DWMWA_EXTENDED_FRAME_BOUNDS
            r = window_rect(fg)
        m = self.mon
        top = m.bottom - self.margin_px - self.body_h
        return r.bottom > top and r.top < m.bottom and r.right > self.bx and r.left < self.bx + self.body_w

    def came_forward(self, hook, event, hwnd, id_object, id_child, thread, ms):
        """Another window came to the front. If it's one of Windows' panels, watch it until it's gone."""
        try:
            if hwnd and class_name(hwnd) == 'Windows.UI.Core.CoreWindow':
                SetTimer(self.hwnd, T_SEARCH, 60, None)
                PostMessageW(self.hwnd, WM_TIMER, T_SEARCH, 0)
        except Exception:
            pass

    def watch_search(self):
        """When Windows Search is open, slide the dock left and sit the Search panel beside it, so Windows'
        search box (bottom-left of that panel) lines up next to the dock instead of covering it."""
        fg = GetForegroundWindow()
        panel = fg and class_name(fg) == 'Windows.UI.Core.CoreWindow'
        if not panel and self.shift_target == 0.0 and self.foreground_hook:
            KillTimer(self.hwnd, T_SEARCH)      # came_forward starts it again
            return
        # a closed Search panel can stay "foreground" while hidden, so it must also be visible and not cloaked
        search = panel and window_text(fg) == 'Search' and IsWindowVisible(fg) and not is_cloaked(fg)
        if search:
            # Windows 11's Start menu is the same SearchHost window, also titled "Search". Only real Search
            # reaches the bottom of the screen (its search box sits there). Start stays centred and the dock stays put.
            m, r = self.mon, window_rect(fg)
            if r.bottom < m.bottom - 2:
                search = False
                want = m.left + (m.right - m.left - (r.right - r.left)) // 2
                if abs(r.left - want) > 2:
                    SetWindowPos(fg, None, want, r.top, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x4)
        if search and not self.fs_hidden:
            s, m = self.scale, self.mon
            r = window_rect(fg)
            w = r.right - r.left
            gap = int(18 * s)
            total = self.body_w + gap + w
            left = m.left + max(int(8 * s), (m.right - m.left - total) // 2)
            target = left - (m.left + (m.right - m.left - self.body_w) // 2)
            if target != self.shift_target:
                log('search open: dock slides left by %d px' % -target)
                self.shift_target = float(target)
                self.come_up()
                self.preview.hide()
                self.panel.hide()
                self.start_anim()
            want_x = int(left + self.body_w + gap)
            if r.left != want_x:
                SetWindowPos(fg, None, want_x, r.top, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x4)
        elif self.shift_target != 0.0:
            if self.pressing:
                return   # a click on the dock closed Search: slide back once the button is up, so the click lands
            log('search closed: dock slides back (foreground: %s)' % (class_name(fg) if fg else None))
            self.shift_target = 0.0
            self.start_anim()

    def register_hotkey(self):
        fn(user32, 'UnregisterHotKey', BOOL, HWND, c_int)(self.hwnd, HOTKEY_LAST_APP)
        hk = parse_hotkey(self.cfg.get('last_app_hotkey'))
        if hk and not fn(user32, 'RegisterHotKey', BOOL, HWND, c_int, UINT, UINT)(self.hwnd, HOTKEY_LAST_APP, *hk):
            log('could not register the last-app shortcut %r (another app may use it)' % self.cfg.get('last_app_hotkey'))

    def note_used(self, hwnd):
        mru = getattr(self, 'mru', None)
        if mru is None or not hwnd:
            return
        if mru and mru[0] == hwnd:
            return
        if hwnd in mru:
            mru.remove(hwnd)
        mru.insert(0, hwnd)
        del mru[60:]

    def on_hotkey_timer(self):
        """The last-app shortcut: switch once its keys are up. A gesture or a person can hold Ctrl+Alt+Shift past
        the moment the shortcut fires; switching then sends their key-ups to the next app, and the app you left
        is left with Ctrl, Alt and Shift pressed but never released. (Windows corrects its own idea of which keys
        are down, but an app that follows keys through its key messages, a web page for one, doesn't.)"""
        held = any(GetAsyncKeyState(vk) & 0x8000 for vk in (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN))
        if held and time.time() - self.hotkey_t0 < 1.5:
            SetTimer(self.hwnd, T_HOTKEY, 15, None)
            return
        KillTimer(self.hwnd, T_HOTKEY)
        self.switch_to_last()

    def switch_to_last(self):
        """Mac-style: go straight to the last *app* you used (another window of the current app doesn't count)."""
        fg = GetForegroundWindow()
        cur = (GetAncestor(fg, GA_ROOTOWNER) or fg) if fg and fg not in self.own else self.last_fg
        group_of = {h: g for g in self.group_list for h in g.windows}
        cur_group = group_of.get(cur)
        zorder = [h for g in self.group_list for h in g.windows]
        for h in list(self.mru) + zorder:
            g = group_of.get(h)
            if h != cur and g is not None and g is not cur_group and IsWindow(h):
                prev = cur if cur and IsWindow(cur) and not IsIconic(cur) and IsWindowVisible(cur) else None
                if self.cfg.get('switch_animation', True) and prev:
                    self.switcher.go(prev, h)
                else:
                    self.activate(h)
                return

    def on_shell(self, code, hwnd):
        if code in (HSHELL_WINDOWACTIVATED, HSHELL_RUDEAPPACTIVATED):
            if hwnd:
                self.flashing.pop(hwnd, None)
            self.update_active()
            self.check_fullscreen()
            SetTimer(self.hwnd, T_REFRESH, 80, None)
        elif code == HSHELL_FLASH:
            if hwnd and hwnd != GetForegroundWindow():
                self.flashing[hwnd] = time.time()   # (another flash restarts the pulse)
                self.start_anim()
        elif code in (HSHELL_WINDOWCREATED, HSHELL_WINDOWDESTROYED, HSHELL_WINDOWREPLACED, HSHELL_REDRAW):
            SetTimer(self.hwnd, T_REFRESH, 120, None)

    def on_timer(self, tid):
        if tid == T_ANIM:
            self.on_anim()
        elif tid == T_TICK:
            self.on_tick()
        elif tid == T_REFRESH:
            KillTimer(self.hwnd, T_REFRESH)
            self.refresh_windows()
        elif tid == T_AUTOHIDE:
            self.on_autohide_timer()
        elif tid == T_PREV_SHOW:
            KillTimer(self.hwnd, T_PREV_SHOW)
            it = self.hover
            if it is not None and it.kind == 'app' and it.group is self.prev_candidate and it.group.windows \
                    and not self.pressing and not self.menu_open:
                self.show_preview(it)
        elif tid == T_PREV_HIDE:
            KillTimer(self.hwnd, T_PREV_HIDE)
            if not self.preview.contains_cursor():
                h = self.hover
                if not (h is not None and h.kind == 'app' and h.group is self.preview.group):
                    self.preview.hide()
                    self.request_render()
        elif tid == T_TRAY:
            self.on_tray_timer()
        elif tid == T_FLYOUT:
            self.on_flyout_timer()
        elif tid == T_PANEL:
            self.panel.watch()
        elif tid == T_SWITCH:
            self.switcher.frame()
        elif tid == T_SEARCH:
            self.watch_search()
        elif tid == T_ACTIVATE:
            fg = GetForegroundWindow()
            if fg and class_name(fg) == 'Windows.UI.Core.CoreWindow' and IsWindowVisible(fg) and not is_cloaked(fg) \
                    and time.time() - self._pending_t0 < 1.2:
                return   # Search/Start is still closing: wait for it
            KillTimer(self.hwnd, T_ACTIVATE)
            h = getattr(self, '_pending_activate', None)
            self._pending_activate = None
            if h and IsWindow(h):
                self.activate(h)
            self._dismissing = None
        elif tid == T_SOON:
            KillTimer(self.hwnd, T_SOON)
            self.sys.poll_volume()
            self.request_render()
        elif tid == T_REFOCUS:
            KillTimer(self.hwnd, T_REFOCUS)
            self.give_back_focus()
        elif tid == T_HOTKEY:
            self.on_hotkey_timer()
        elif tid == T_TAPS:
            self.taps.fire()
        elif tid == T_EDGE:
            self.taps.close_brightness()
        elif tid == T_HOLD:
            self.taps.on_hold()

    def show_preview(self, it):
        cx = self.win_x + self.side_pad + it.x + it.w / 2.0
        bottom = self.by - self.icon_px * (it.scale - 1.0) - 10 * self.scale
        self.preview.show(it.group, cx, bottom)
        self.request_render()

    def write_state(self):
        lines = ['GlassDock %s state at %s' % (VERSION, time.strftime('%H:%M:%S')),
                 'memory: working set %.1f MB, private %.1f MB' % memory_mb(),
                 'scale %.2f  dock %dx%d at (%d,%d)  hidden-for-fullscreen=%s  autohide-offset=%.0f'
                 % (self.scale, self.body_w, self.body_h, self.bx, self.by, self.fs_hidden, self.hide_offset),
                 'windows taskbar: hidden=%s revealing=%s' % (self.taskbar.active, self.taskbar.revealing()),
                 'active app: %s' % (self.active_group.name if self.active_group else '-'),
                 'animating: %s  flashing: %s' % (self.anim_on, ', '.join(sorted(
                     {g.name for g in self.group_list if any(h in self.flashing for h in g.windows)})) or '-')]
        # where each button's centre is on screen (for test scripts that click the dock)
        centre, n_sep = {}, 0
        for it in self.items:
            if it.kind == 'sep':
                n_sep += 1
            key = it.group.key if it.kind == 'app' else 'sep%d' % n_sep if it.kind == 'sep' else it.kind
            centre[key] = int(self.win_x + self.side_pad + it.x + it.w / 2.0)
            if it.kind == 'status':          # the CPU/memory and speed readouts, parts of the status item
                for part in ('load', 'speed'):
                    at = self.status_part_at(it, part)
                    if at:
                        centre[part] = int(self.win_x + self.side_pad + it.x + at[0] + at[1] / 2.0)
        lines.append('buttons: ' + '  '.join('%s@%d' % (k, v) for k, v in centre.items()
                                              if not k.startswith(('pin:', 'run:'))))
        lines.append('apps:')
        for g in self.group_list:
            lines.append('  %-28s pinned=%-5s key=%s x=%s' % (g.name[:28], bool(g.pin), g.key, centre.get(g.key, '?')))
            for h in g.windows:
                wi = self.wininfo.get(h)
                lines.append('      %-8x %s | aumid=%s exe=%s' % (h, window_text(h)[:50], wi.aumid if wi else '?',
                                                                os.path.basename(wi.exe) if wi else '?'))
        si = self.sys
        lines.append('status: net=%s signal=%s internet=%s volume=%s muted=%s battery=%s time=%s %s'
                     % (si.net, si.signal, si.internet, si.volume, si.muted, si.battery, si.time_s, si.date_s))
        lines.append('speed: down=%d up=%d bytes/s, shown as "%s" / "%s"' % (si.down, si.up, si.down_s, si.up_s))
        li = self.panel.list
        rows = li.rows if li.which else []          # asks: the rows where a click opens the password box
        lines.append('list: %s rows=%d asks=%s typed=%s radios=%s' % (
            li.open_for() or '-', len(rows), [i for i, r in enumerate(rows) if r['locked'] and r['of'].lock == 'password'],
            len(li.entry['text']) if li.entry else None, self.panel.radio))
        with open(os.path.join(APP_DIR, 'state.txt'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')

    def on_explorer_restart(self):
        log('Explorer restarted; re-applying')
        self.appbar = False
        self.update_appbar()
        if self.taskbar.active:
            self.taskbar.remove_hook()
            self.taskbar.engage()

    # ------------------------------------------------------------- window procedure
    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if hwnd == self.hwnd and self.hwnd:
                r = self.on_main(msg, wp, lp)
            elif self.preview is not None and hwnd == self.preview.hwnd and hwnd:
                r = self.preview.on_msg(msg, wp, lp)
            elif getattr(self, 'panel', None) is not None and hwnd == self.panel.hwnd and hwnd:
                r = self.panel.on_msg(msg, wp, lp)
            elif msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = BeginPaint(hwnd, byref(ps))
                FillRect(hdc, byref(ps.rcPaint), GetStockObject(4))   # black = see-through glass
                EndPaint(hwnd, byref(ps))
                r = 0
            elif msg == WM_ERASEBKGND:
                r = 1
            elif msg == WM_MOUSEACTIVATE and hwnd != self.helper:
                r = MA_NOACTIVATE
            elif msg == WM_NCHITTEST and hwnd == self.body:
                r = HTTRANSPARENT
            else:
                r = None
            if r is not None:
                return r
        except Exception:
            log('error:', traceback.format_exc())
        return DefWindowProcW(hwnd, msg, wp, lp)

    def on_main(self, msg, wp, lp):
        if msg == WM_MOUSEMOVE:
            self.on_mouse_move(lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_MOUSELEAVE:
            self.on_mouse_leave()
            return 0
        if msg == WM_LBUTTONDOWN:
            self.on_lbutton_down(lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_LBUTTONUP:
            self.on_lbutton_up(lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_RBUTTONUP:
            self.on_rbutton_up(lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_MBUTTONUP:
            self.on_mbutton_up(lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_MOUSEWHEEL:
            self.on_wheel(hi_word_signed(wp), lo_word_signed(lp), hi_word_signed(lp))
            return 0
        if msg == WM_CAPTURECHANGED:
            if (self.pressing or self.dragging) and lp != self.hwnd:
                self.pressing = self.dragging = False
                self.drag_group = None
                self.drag_remove = False
                self.press = None
                self.relayout()
            return 0
        if msg == WM_MOUSEACTIVATE or msg == WM_POINTERACTIVATE:   # (touch and pen send the second)
            return self.on_mouse_activate()
        if msg == WM_ACTIVATE:
            dbg('dock %s' % {0: 'deactivated', 1: 'activated (not by a click)', 2: 'activated by a click'}.get(wp & 0xFFFF))
            if (wp & 0xFFFF) == WA_ACTIVE and not self.pressing:
                # focus came back to the dock without a click (a Windows panel opened from the dock closed, or
                # Windows picked the dock after a window closed): pass it on
                SetTimer(self.hwnd, T_REFOCUS, 60, None)
            return None
        if msg == WM_SYSCOMMAND and (wp & 0xFFF0) == SC_CLOSE:
            return 0                  # Alt+F4 while the dock has focus for a moment must not quit it
        if msg == WM_TIMER:
            self.on_timer(wp)
            return 0
        if msg == WM_APP_RENDER:
            if self.hidden():
                self.pending_render = False   # out of sight: sliding back up draws every frame anyway
            elif self.pending_render:
                self.render()
            return 0
        if msg == self.WM_SHELLHOOK:
            self.on_shell(wp, lp)
            return 0
        if msg == WM_APPBAR:
            if wp == ABN_FULLSCREENAPP:
                self.appbar_fs = bool(lp)
                self.check_fullscreen()
            elif wp == ABN_POSCHANGED:
                self._appbar_key = None
                self.update_appbar()
            return 0
        if msg == self.WM_TASKBARCREATED:
            self.on_explorer_restart()
            return 0
        if msg == WM_SETTINGCHANGE:
            area = ctypes.wstring_at(lp) if lp else ''
            if area in ('ImmersiveColorSet', 'intl') or wp == 0x2F:
                if area == 'ImmersiveColorSet':
                    self.theme = Theme(self.cfg)
                    self.refresh_blur()
                    apply_menu_theme(self.theme.light)
                    self.icon_px_cache = None
                    if self.panel.visible:              # e.g. its own Dark mode tile was clicked
                        self.panel.dark = dark_mode_on()
                        self.panel.render()
                if area == 'intl':
                    self.sys.poll_clock()
                if wp != 0x2F:
                    self.relayout()
            return 0
        if msg in (WM_DISPLAYCHANGE, WM_DPICHANGED):
            self.icon_px_cache = None
            self.relayout()
            return 0
        if msg == WM_INPUT:
            if getattr(self, 'taps', None) is not None:
                self.taps.on_input(lp)
            return None
        if msg == WM_APP_PANEL:          # the edge-swipe brightness helper read the current brightness
            if getattr(self, 'taps', None) is not None:
                self.taps.on_brightness()
            return 0
        if msg == WM_HOTKEY:
            if wp == HOTKEY_LAST_APP:
                self.hotkey_t0 = time.time()
                self.on_hotkey_timer()
            return 0
        if msg == WM_APP_HANDOVER:
            self.quit(handover=True)
            return 0
        if msg == WM_APP_STATE:
            self.write_state()
            return 1
        if msg == WM_CLOSE:
            self.quit()
            return 0
        if msg == WM_QUERYENDSESSION:
            return 1
        if msg == WM_ENDSESSION:
            if wp:
                self.emergency_restore()
            return 0
        return None


# =============================================================================
#  Window previews (live thumbnails above an app icon)
# =============================================================================

class Preview:
    def __init__(self, dock):
        self.d = dock
        ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
        self.body, self.bd = dock.make_body('GlassDock preview', dock.hwnd)
        self.hwnd = CreateWindowExW(ex | WS_EX_LAYERED, CLS_PREVIEW, 'GlassDock preview', WS_POPUP,
                                    0, 0, 1, 1, self.body, None, dock.hinst, None)
        self.click_focus = False   # over a window card, a click takes focus for a moment, as on the dock's icons
        dwm_set(self.hwnd, DWMWA_TRANSITIONS_FORCEDISABLED, 1)
        dwm_set(self.hwnd, DWMWA_EXCLUDED_FROM_PEEK, 1)
        dwm_set(self.hwnd, DWMWA_BORDER_COLOR, 0xFFFFFFFE)
        dwm_set(self.hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)
        self.visible = False
        self.group = None
        self.cards = []      # (hwnd, x, y, w, h, thumb_rect, close_rect, minimized)
        self.thumbs = []
        self.hover = -1
        self.hover_close = False
        self.pressed = -1
        self.tracking = False
        self.surface = None
        self.x = self.y = self.w = self.h = 0

    def radius(self):
        s = self.d.scale
        return min(self.h / 2.0, 14 * s) if self.bd else DWM_CORNER_EPX * s

    def set_click_focus(self, take):
        if take != self.click_focus:
            set_noactivate(self.hwnd, not take)
            self.click_focus = take

    def contains_cursor(self):
        if not self.visible:
            return False
        x, y = cursor_pos()
        return self.x <= x < self.x + self.w and self.y <= y < self.y + self.h

    def clear_thumbs(self):
        for th in self.thumbs:
            try:
                DwmUnregisterThumbnail(th)
            except OSError:
                pass
        self.thumbs = []

    def show(self, group, cx, bottom):
        d = self.d
        s = d.scale
        wins = [h for h in group.windows if IsWindow(h)][:8]
        if not wins:
            self.hide()
            return
        self.clear_thumbs()
        self.group = group
        n = len(wins)
        pad, gap, title_h = 8 * s, 6 * s, 30 * s
        card_w, thumb_h = 226 * s, 128 * s
        m = d.mon
        avail = (m.right - m.left) - 40 * s
        total_w = n * card_w + (n - 1) * gap + 2 * pad
        if total_w > avail:
            f = avail / total_w
            card_w *= f
            thumb_h *= f
            total_w = avail
        card_h = title_h + thumb_h + 6 * s
        total_h = card_h + 2 * pad
        self.w, self.h = int(math.ceil(total_w)), int(math.ceil(total_h))
        self.x = int(max(m.left + 8 * s, min(m.right - self.w - 8 * s, cx - self.w / 2.0)))
        self.y = int(bottom - self.h)
        self.cards = []
        for i, h in enumerate(wins):
            x = pad + i * (card_w + gap)
            y = pad
            tx, ty, tw, th = x + 6 * s, y + title_h, card_w - 12 * s, thumb_h
            close = (x + card_w - 30 * s, y + 3 * s, 26 * s, 24 * s)
            minimized = bool(IsIconic(h))
            rect = None
            if not minimized:
                hth = HANDLE()
                if DwmRegisterThumbnail(self.hwnd, h, byref(hth)) == 0 and hth:
                    self.thumbs.append(hth)
                    sz = wt.SIZE()
                    DwmQueryThumbnailSourceSize(hth, byref(sz))
                    sw, sh = max(1, sz.cx), max(1, sz.cy)
                    k = min(tw / sw, th / sh)
                    dw, dh = sw * k, sh * k
                    rx, ry = tx + (tw - dw) / 2.0, ty + (th - dh) / 2.0
                    rect = (int(rx), int(ry), int(rx + dw), int(ry + dh))
                    props = DWM_THUMBNAIL_PROPERTIES()
                    props.dwFlags = DWM_TNP_RECTDESTINATION | DWM_TNP_VISIBLE | DWM_TNP_OPACITY | \
                        DWM_TNP_SOURCECLIENTAREAONLY
                    props.rcDestination = wt.RECT(*rect)
                    props.opacity = 255
                    props.fVisible = True
                    props.fSourceClientAreaOnly = False
                    DwmUpdateThumbnailProperties(hth, byref(props))
            self.cards.append((h, x, y, card_w, card_h, (tx, ty, tw, th), close, minimized or rect is None))
        self.hover = -1
        self.render()
        SetWindowPos(self.body, HWND_TOPMOST, self.x, self.y, self.w, self.h, SWP_NOACTIVATE)
        if self.bd:
            self.bd.set_shape(self.w, self.h, self.radius())
        if not self.visible:
            ShowWindow(self.body, SW_SHOWNOACTIVATE)
            ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        self.visible = True

    def hide(self):
        self.clear_thumbs()
        if self.visible:
            fg = GetForegroundWindow()
            if fg == self.hwnd or (not fg and self.click_focus):
                self.d.give_back_focus()   # a press on a card that ended elsewhere: don't leave focus here
            ShowWindow(self.hwnd, SW_HIDE)
            ShowWindow(self.body, SW_HIDE)
            self.set_click_focus(False)
        self.visible = False
        self.group = None
        self.cards = []

    def render(self):
        d, s, t = self.d, self.d.scale, self.d.theme
        if self.surface is None or (self.surface.w, self.surface.h) != (self.w, self.h):
            if self.surface:
                self.surface.free()
            self.surface = Surface(self.w, self.h)
        c = self.surface.c
        c.clear()
        r = self.radius()
        c.fill_rrect(0, 0, self.w, self.h, r, t.panel_fill)
        c.fill_rrect_gradient(0, 0, self.w, self.h, r, t.glaze_top, t.glaze_bottom)
        rim = max(1.0, 0.8 * s)
        c.stroke_rrect_gradient(rim / 2, rim / 2, self.w - rim, self.h - rim, max(0.5, r - rim / 2),
                                t.rim_top, t.rim_bottom, rim)
        icon = d.group_icon(self.group) if self.group else None
        for i, (h, x, y, w, hgt, (tx, ty, tw, th), close, minimized) in enumerate(self.cards):
            if i == self.hover:
                c.fill_rrect(x, y, w, hgt, 8 * s, t.card_hover)
            c.image(icon, x + 8 * s, y + 7 * s, 16 * s, 16 * s)
            title = window_text(h) or (self.group.name if self.group else '')
            right = close[0] - 4 * s if i == self.hover else x + w - 8 * s
            c.text(title, font('ui', 12 * s), t.text, x + 30 * s, y + 3 * s, right - (x + 30 * s), 24 * s, 0, 1, clip=True)
            if i == self.hover:
                cx_, cy_, cw, ch = close
                if self.hover_close:
                    c.fill_rrect(cx_, cy_, cw, ch, 6 * s, 0xFFC42B1C)
                c.text('\uE8BB', font('icon', 10 * s), 0xFFFFFFFF if self.hover_close else t.text, cx_, cy_, cw, ch)
            if minimized:
                c.fill_rrect(tx, ty, tw, th, 6 * s, t.card_hover)
                isz = min(tw, th) * 0.42
                c.image(icon, tx + (tw - isz) / 2, ty + (th - isz) / 2 - 8 * s, isz, isz)
                c.text('Minimized', font('ui', 11 * s), t.text2, tx, ty + th - 26 * s, tw, 20 * s)
        self.surface.present(self.hwnd, self.x, self.y)

    def hit(self, x, y):
        for i, (h, cx, cy, w, hgt, _, close, _) in enumerate(self.cards):
            if cx <= x < cx + w and cy <= y < cy + hgt:
                bx, by_, bw, bh = close
                return i, (bx <= x < bx + bw and by_ <= y < by_ + bh)
        return -1, False

    def on_msg(self, msg, wp, lp):
        if msg == WM_MOUSEACTIVATE or msg == WM_POINTERACTIVATE:
            # a click on a card switches to that window, which needs focus first (see Dock.set_click_focus)
            if not self.click_focus:
                return MA_NOACTIVATE
            fg = GetForegroundWindow()
            if fg and fg not in self.d.own:
                self.d.click_fg = GetAncestor(fg, GA_ROOTOWNER) or fg
            elif not fg:
                self.d.click_fg = self.d.last_fg
            return MA_ACTIVATE
        if msg == WM_MOUSEMOVE:
            if not self.tracking:
                tme = TRACKMOUSEEVENT(sizeof(TRACKMOUSEEVENT), TME_LEAVE, self.hwnd, 0)
                TrackMouseEvent(byref(tme))
                self.tracking = True
            KillTimer(self.d.hwnd, T_PREV_HIDE)
            i, close = self.hit(lo_word_signed(lp), hi_word_signed(lp))
            if (i, close) != (self.hover, self.hover_close):
                self.hover, self.hover_close = i, close
                self.set_click_focus(i >= 0 and not close)   # the close button and middle-click only close
                self.render()
            return 0
        if msg == WM_MOUSELEAVE:
            self.tracking = False
            self.set_click_focus(False)
            self.hover, self.hover_close = -1, False
            if self.visible:
                self.render()
            SetTimer(self.d.hwnd, T_PREV_HIDE, 300, None)
            return 0
        if msg == WM_LBUTTONUP or msg == WM_MBUTTONUP:
            i, close = self.hit(lo_word_signed(lp), hi_word_signed(lp))
            if i >= 0:
                h = self.cards[i][0]
                if close or msg == WM_MBUTTONUP:
                    close_window(h)
                    g = self.group
                    self.hide()
                    SetTimer(self.d.hwnd, T_REFRESH, 250, None)
                    if g:
                        self.d.prev_candidate = g
                else:
                    self.d.activate(h)     # first, while this preview still has the click's focus
                    self.hide()
                self.d.request_render()
            elif GetForegroundWindow() == self.hwnd:
                self.d.give_back_focus()
            return 0
        return None


# =============================================================================
#  Last-app switch transition
# =============================================================================

class _RAWINPUTDEVICE(Structure):
    _fields_ = [('usUsagePage', c_ushort), ('usUsage', c_ushort), ('dwFlags', DWORD), ('hwndTarget', HWND)]


class _RAWINPUTHEADER(Structure):
    _fields_ = [('dwType', DWORD), ('dwSize', DWORD), ('hDevice', HANDLE), ('wParam', WPARAM)]


class _HIDP_CAPS(Structure):
    _fields_ = [('Usage', c_ushort), ('UsagePage', c_ushort), ('InputReportByteLength', c_ushort),
                ('OutputReportByteLength', c_ushort), ('FeatureReportByteLength', c_ushort),
                ('Reserved', c_ushort * 17), ('NumberLinkCollectionNodes', c_ushort),
                ('NumberInputButtonCaps', c_ushort), ('NumberInputValueCaps', c_ushort),
                ('NumberInputDataIndices', c_ushort), ('NumberOutputButtonCaps', c_ushort),
                ('NumberOutputValueCaps', c_ushort), ('NumberOutputDataIndices', c_ushort),
                ('NumberFeatureButtonCaps', c_ushort), ('NumberFeatureValueCaps', c_ushort),
                ('NumberFeatureDataIndices', c_ushort)]


class _HIDP_VALUE_CAPS(Structure):
    _fields_ = [('UsagePage', c_ushort), ('ReportID', c_ubyte), ('IsAlias', c_ubyte), ('BitField', c_ushort),
                ('LinkCollection', c_ushort), ('LinkUsage', c_ushort), ('LinkUsagePage', c_ushort),
                ('IsRange', c_ubyte), ('IsStringRange', c_ubyte), ('IsDesignatorRange', c_ubyte),
                ('IsAbsolute', c_ubyte), ('HasNull', c_ubyte), ('Reserved', c_ubyte), ('BitSize', c_ushort),
                ('ReportCount', c_ushort), ('Reserved2', c_ushort * 5), ('UnitsExp', c_ulong), ('Units', c_ulong),
                ('LogicalMin', c_long), ('LogicalMax', c_long), ('PhysicalMin', c_long), ('PhysicalMax', c_long),
                ('Usage', c_ushort), ('Reserved1', c_ushort), ('StringIndex', c_ushort), ('Reserved3', c_ushort),
                ('DesignatorIndex', c_ushort), ('Reserved4', c_ushort), ('DataIndex', c_ushort),
                ('Reserved5', c_ushort)]


WM_INPUT = 0x00FF
TOUCHPAD_CORNERS = ('top-left', 'top-right', 'bottom-left', 'bottom-right')


class TouchpadTaps:
    """Quick one-finger taps in a corner of the precision touchpad open an app (`touchpad_corners` in the
    settings, e.g. {"top-left": "shell:AppsFolder\\<app id>"}). Windows sends the touchpad's raw finger data
    (WM_INPUT) only while a finger is on the pad, so this costs nothing at rest. A tap: down and up within
    0.3 s, moving under 3% of the pad, starting inside the corner zone (16% of the width, 20% of the height).

    Press and hold (`touchpad_holds`, e.g. {"bottom-left": "glassdock:play-pause"}): a finger held still in a
    corner for 0.6 s runs that corner's hold action. Unlike a tap it doesn't click. A physical click (pressing the
    pad down) is neither a tap nor a hold. Built-in actions ("glassdock:<id>", CORNER_ACTIONS) work for taps too.

    Edge swipes (`touchpad_edge_swipes`): one finger that comes down in a corner and slides along the top or
    bottom edge toward the other corner works as a slider (back and forth, until it lifts). Top edge: volume (Windows' own volume keys, so its volume flyout shows),
    left to right is louder. Bottom edge: screen brightness, left to right is brighter. Sliding across most of
    the pad goes from 0 to 100%."""

    ZONE_X, ZONE_Y, MAX_T, MAX_MOVE = 0.16, 0.20, 0.30, 0.03
    # an edge swipe starts in a corner zone (like the taps), so moving the pointer near an edge doesn't count...
    EDGE_START = 0.08         # ...and becomes a swipe once the finger moved 8% of the width toward the other corner
    EDGE_DRIFT = 0.15         # while it stays within 15% of the height it started at
    VOL_STEP = 0.016          # one volume key (2%) per 1.6% of the width: the width is ~100%
    BRIGHT_GAIN = 125.0       # brightness points per pad width
    SPEEDS = {'slow': 0.6, 'normal': 1.0, 'fast': 1.6}   # `touchpad_slide_speed`
    HOLD_S, HOLD_MOVE = 0.6, 0.04   # press and hold: a still finger (under 4% of the pad) in a corner for 0.6 s

    def __init__(self, dock):
        self.d = dock
        self.devs = {}
        self.down = None          # (t, x, y) of the finger that came down, or None
        self.multi = False        # another finger joined: not a tap
        self.last_tap = None      # (t, corner) for double taps
        self.pending = None       # (corner, taps so far, time of the last, actions) while counting taps
        self.slide = None         # an edge swipe in progress: {'edge', 'x' (last applied), ...}
        self.bright = None        # BrightnessHelper while bottom-edge swipes are in use
        self.bright_val = None    # brightness we last set (0..100), or None until read
        self.bright_sent = 0.0
        self.bright_late = None
        self.button = False       # the pad is pressed down (a physical click), in the latest report
        self.clicked = False      # ...at some point during this touch
        self.hold_corner = None   # the corner whose press-and-hold timer is running
        self.held = False         # this touch ran a hold action
        self.ok = False
        try:
            self.hid = ctypes.WinDLL('hid')
            self.hid.HidP_GetUsageValue.argtypes = [c_int, c_ushort, c_ushort, c_ushort, POINTER(c_ulong),
                                                    c_void_p, c_void_p, c_ulong]
            self.hid.HidP_GetUsages.argtypes = [c_int, c_ushort, c_ushort, POINTER(c_ushort), POINTER(c_ulong),
                                                c_void_p, c_void_p, c_ulong]
            user32.GetRawInputData.argtypes = [HANDLE, c_uint, c_void_p, POINTER(c_uint), c_uint]
            user32.GetRawInputDeviceInfoW.argtypes = [HANDLE, c_uint, c_void_p, POINTER(c_uint)]
            rid = _RAWINPUTDEVICE(0x0D, 0x05, 0x100, dock.hwnd)   # touch pad, RIDEV_INPUTSINK (in the background)
            self.ok = bool(user32.RegisterRawInputDevices(byref(rid), 1, sizeof(rid)))
        except Exception:
            log('touchpad taps unavailable:', traceback.format_exc())

    def _device(self, h):
        dev = self.devs.get(h)
        if dev is None:
            n = c_uint()
            user32.GetRawInputDeviceInfoW(h, 0x20000005, None, byref(n))        # RIDI_PREPARSEDDATA
            pp = ctypes.create_string_buffer(max(1, n.value))
            user32.GetRawInputDeviceInfoW(h, 0x20000005, pp, byref(n))
            caps = _HIDP_CAPS()
            self.hid.HidP_GetCaps(pp, byref(caps))
            nv = c_ushort(caps.NumberInputValueCaps)
            vc = (_HIDP_VALUE_CAPS * max(1, nv.value))()
            self.hid.HidP_GetValueCaps(0, vc, byref(nv), pp)
            xs = {c.LinkCollection: c.LogicalMax for c in vc[:nv.value] if c.UsagePage == 1 and c.Usage == 0x30}
            ys = {c.LinkCollection: c.LogicalMax for c in vc[:nv.value] if c.UsagePage == 1 and c.Usage == 0x31}
            dev = self.devs[h] = (pp, [(l, xs[l], ys[l]) for l in xs if l in ys])
        return dev

    def on_input(self, lp):
        cfg = self.d.cfg
        corners = cfg.get('touchpad_corners') or {}
        if not corners and not cfg.get('touchpad_holds') and not cfg.get('touchpad_edge_swipes', True):
            return
        try:
            n = c_uint()
            hs = sizeof(_RAWINPUTHEADER)
            user32.GetRawInputData(lp, 0x10000003, None, byref(n), hs)               # RID_INPUT
            buf = ctypes.create_string_buffer(n.value)
            if user32.GetRawInputData(lp, 0x10000003, buf, byref(n), hs) != n.value:
                return
            hdr = _RAWINPUTHEADER.from_buffer(buf)
            if hdr.dwType != 2:                                                      # RIM_TYPEHID
                return
            size = c_ulong.from_buffer(buf, hs).value
            report = ctypes.addressof(buf) + hs + 8
            pp, slots = self._device(hdr.hDevice)
            fingers = []
            for link, xmax, ymax in slots:
                us, nu = (c_ushort * 16)(), c_ulong(16)
                self.hid.HidP_GetUsages(0, 0x0D, link, us, byref(nu), pp, report, size)
                if 0x42 in us[:nu.value]:                                            # tip switch: touching
                    x, y = c_ulong(), c_ulong()
                    self.hid.HidP_GetUsageValue(0, 1, link, 0x30, byref(x), pp, report, size)
                    self.hid.HidP_GetUsageValue(0, 1, link, 0x31, byref(y), pp, report, size)
                    fingers.append((x.value / float(max(1, xmax)), y.value / float(max(1, ymax))))
            count = c_ulong()
            if self.hid.HidP_GetUsageValue(0, 0x0D, 0, 0x54, byref(count), pp, report, size) == 0x00110000 \
                    and count.value > 1:                                             # contact count
                self.multi = True
            # the pad pressed down (a clickpad's physical click): a click, not a tap or a hold
            us, nu = (c_ushort * 8)(), c_ulong(8)
            self.button = self.hid.HidP_GetUsages(0, 0x09, 0, us, byref(nu), pp, report, size) == 0x00110000 \
                and 1 in us[:nu.value]
            self._track(fingers, corners)
        except Exception:
            if not getattr(self, '_err', False):
                self._err = True
                log('touchpad tap error:', traceback.format_exc())

    def corner_at(self, x, y):
        """'top-left' and so on, or a partial name such as '-left' when (x, y) isn't in a corner zone."""
        return ('top' if y < self.ZONE_Y else 'bottom' if y > 1 - self.ZONE_Y else '') + '-' + \
               ('left' if x < self.ZONE_X else 'right' if x > 1 - self.ZONE_X else '')

    def _track(self, fingers, corners):
        now = time.time()
        if fingers:
            if self.down is None:
                self.down, self.multi = (now, fingers[0][0], fingers[0][1]), False
                self.cur = fingers[0]
                self.slide, self.held, self.clicked = None, False, self.button
                self.arm_hold(fingers[0])
            else:
                self.cur = fingers[0]
                self.clicked = self.clicked or self.button
                if self.hold_corner and (self.multi or self.clicked or self._moved() > self.HOLD_MOVE):
                    self.disarm_hold()
                self._edge(fingers[0], now)
            return
        if self.down is None:
            return
        t0, x0, y0 = self.down
        x1, y1 = getattr(self, 'cur', (x0, y0))
        self.down = None
        self.disarm_hold()
        if self.held:                 # the hold already ran its action
            return
        if self.slide is not None:
            self.end_slide()
            return
        if not corners or self.clicked:
            return
        if self.multi or now - t0 > self.MAX_T or abs(x1 - x0) > self.MAX_MOVE or abs(y1 - y0) > self.MAX_MOVE:
            return
        corner = self.corner_at(x0, y0)
        target = corners.get(corner)
        if not target:
            return
        if isinstance(target, list):
            # several actions: [one tap, two taps, three taps, ...]. Count taps on this corner that follow within
            # 0.45 s, then run the one matching the count (at once when it's the last one there is).
            prev = self.pending
            count = prev[1] + 1 if prev and prev[0] == corner and now - prev[2] < 0.45 else 1
            self.pending = (corner, count, now, target)
            if count >= len(target):
                self.fire()
            else:
                SetTimer(self.d.hwnd, T_TAPS, 450, None)
            return
        self.open(corner, target)

    def _moved(self):
        """How far the finger has gone since it came down (the larger of across and down, in pad widths)."""
        _, x0, y0 = self.down
        x1, y1 = self.cur
        return max(abs(x1 - x0), abs(y1 - y0))

    def arm_hold(self, f):
        """A finger came down: if its corner has a press-and-hold action, start the clock."""
        corner = self.corner_at(*f)
        if (self.d.cfg.get('touchpad_holds') or {}).get(corner) and not self.button:
            self.hold_corner = corner
            SetTimer(self.d.hwnd, T_HOLD, int(self.HOLD_S * 1000), None)

    def disarm_hold(self):
        if self.hold_corner:
            KillTimer(self.d.hwnd, T_HOLD)
            self.hold_corner = None

    def on_hold(self):
        """The hold timer: the finger is still down, still and alone in the corner, so run the hold action. A held
        finger doesn't click (only quick taps do), so nothing else happens."""
        KillTimer(self.d.hwnd, T_HOLD)
        corner, self.hold_corner = self.hold_corner, None
        if not corner or self.down is None or self.multi or self.clicked or self.slide is not None \
                or self._moved() > self.HOLD_MOVE:
            return
        target = (self.d.cfg.get('touchpad_holds') or {}).get(corner)
        if target:
            self.held = True
            self.pending = None
            KillTimer(self.d.hwnd, T_TAPS)
            self.open(corner, target, how='hold')

    def _gain(self):
        """Slide speed and direction from the settings: a multiplier, negative when reversed."""
        c = self.d.cfg
        return self.SPEEDS.get(c.get('touchpad_slide_speed', 'normal'), 1.0) * \
            (-1.0 if c.get('touchpad_slide_reverse') else 1.0)

    def _edge(self, f, now):
        """A finger moving: start or continue an edge swipe."""
        if self.held:
            return
        if not self.d.cfg.get('touchpad_edge_swipes', True) or self.multi:
            if self.slide is not None:
                self.end_slide()
            return
        x, y = f
        if self.slide is None:
            t0, x0, y0 = self.down
            edge = 'top' if y0 < self.ZONE_Y else 'bottom' if y0 > 1 - self.ZONE_Y else None
            side = 1 if x0 < self.ZONE_X else -1 if x0 > 1 - self.ZONE_X else 0   # +1: started at the left
            if not edge or not side or abs(y - y0) > self.EDGE_DRIFT or (x - x0) * side < self.EDGE_START:
                return
            self.slide = {'edge': edge, 'x': x0, 'end': x}
            log('touchpad %s-edge swipe: %s' % (edge, 'volume' if edge == 'top' else 'brightness'))
            if edge == 'bottom':
                self.open_brightness()
        s = self.slide
        s['end'] = x
        if s['edge'] == 'top':
            g = self._gain()
            step = self.VOL_STEP / abs(g)
            n = int((x - s['x']) / step)
            if n:
                for _ in range(min(abs(n), 50)):
                    press_keys(VK_VOLUME_UP if n * g > 0 else VK_VOLUME_DOWN)
                s['x'] += n * step
                SetTimer(self.d.hwnd, T_SOON, 150, None)        # the dock's speaker icon catches up
        else:
            self._brighten(x, now)

    def _brighten(self, x, now, final=False):
        s = self.slide
        if s is None or self.bright_val is None:
            return            # not read yet: the whole move is applied once it is
        v = max(0.0, min(100.0, self.bright_val + (x - s['x']) * self.BRIGHT_GAIN * self._gain()))
        s['x'] = x
        if int(round(v)) != int(round(self.bright_val)) or final:
            self.bright_val = v
            if final or now - self.bright_sent > 0.06 or v in (0.0, 100.0):
                self.bright.send('set %d' % int(round(v)))
                self.bright_sent = now
                s['dirty'] = False
            else:
                s['dirty'] = True
        else:
            self.bright_val = v

    def end_slide(self):
        s = self.slide
        if s and s['edge'] == 'bottom' and self.bright is not None:
            if self.bright_val is None:
                self.bright_late = (s['end'] - s['x']) * self._gain()   # applied when the brightness is read
            elif s.get('dirty'):
                self._brighten(s['end'], time.time(), final=True)
            SetTimer(self.d.hwnd, T_EDGE, 30000, None)    # keep the helper a while for the next swipe
        self.slide = None

    def open_brightness(self):
        KillTimer(self.d.hwnd, T_EDGE)
        self.bright_late = None
        if self.bright is None or self.bright.proc is None or self.bright.proc.poll() is not None:
            self.bright, self.bright_val = BrightnessHelper(self.d.hwnd), None
        else:
            self.bright.send('get')       # it may have changed since (keys, Quick Settings)

    def on_brightness(self):
        """The helper read the current brightness."""
        v = self.bright.value if self.bright is not None else None
        if not isinstance(v, int):
            if v == 'none':
                log('touchpad bottom-edge swipe: this screen has no brightness control')
            return
        if self.slide is None or self.bright_val is None:
            self.bright_val = float(v)
        late, self.bright_late = getattr(self, 'bright_late', None), None
        if late:
            v = max(0.0, min(100.0, self.bright_val + late * self.BRIGHT_GAIN))
            self.bright_val = v
            self.bright.send('set %d' % int(round(v)))

    def close_brightness(self):
        KillTimer(self.d.hwnd, T_EDGE)
        if self.bright is not None:
            self.bright.close()
        self.bright, self.bright_val = None, None

    def fire(self):
        KillTimer(self.d.hwnd, T_TAPS)
        p, self.pending = self.pending, None
        if p:
            corner, count, _, actions = p
            action = actions[min(count, len(actions)) - 1]
            if action:
                self.open(corner, action)

    def open(self, corner, target, how='tap'):
        now = time.time()
        if how == 'tap' and self.d.cfg.get('touchpad_double_tap'):
            prev, self.last_tap = self.last_tap, (now, corner)
            if not (prev and prev[1] == corner and now - prev[0] < 0.5):
                return
            self.last_tap = None
        if target.startswith(ACTION_PREFIX):
            log('touchpad %s %s: %s' % (corner, how, target[len(ACTION_PREFIX):]))
            self.d.run_action(target[len(ACTION_PREFIX):])
            return
        # tapping again while that app is in front sends it away: back to the app before it, or the desktop
        aumid = target.split('shell:AppsFolder\\', 1)[1].lower() if target.lower().startswith('shell:appsfolder\\') \
            else None
        fg = GetForegroundWindow()
        root = (GetAncestor(fg, GA_ROOTOWNER) or fg) if fg else None
        group = next((g for g in self.d.group_list if aumid and aumid in ((g.aumid or '').lower(),
                                                                         g.key.lower().split(':', 1)[-1])), None)
        if group is not None and root in group.windows:
            log('touchpad %s %s: %s is in front, minimizing it' % (corner, how, target))
            PostMessageW(root, WM_SYSCOMMAND, SC_MINIMIZE, 0)
            return
        log('touchpad %s %s: opening %s' % (corner, how, target))
        send_empty_input()        # lets the app that opens come to the front
        shell_open(target)


class SwitchOverlay:
    """Smooth hand-off when jumping to the last app: the new app is brought to the front at once, while a live
    snapshot of the app you're leaving (a DWM thumbnail on a transparent, click-through window above everything)
    shrinks slightly and fades out over it."""

    DURATION = 0.24

    def __init__(self, dock):
        self.d = dock
        ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_NOREDIRECTIONBITMAP
        self.hwnd = CreateWindowExW(ex, CLS_BODY, 'GlassDock switch', WS_POPUP, 0, 0, 1, 1, None, None,
                                    dock.hinst, None)
        for attr, val in ((DWMWA_TRANSITIONS_FORCEDISABLED, 1), (DWMWA_EXCLUDED_FROM_PEEK, 1),
                          (DWMWA_BORDER_COLOR, 0xFFFFFFFE), (DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)):
            dwm_set(self.hwnd, attr, val)
        dock.own.add(self.hwnd)
        self.thumb = None

    def go(self, prev, target):
        self.finish()
        m = self.d.mon
        r = window_rect(prev)
        self.rect = (r.left - m.left, r.top - m.top, r.right - m.left, r.bottom - m.top)
        SetWindowPos(self.hwnd, HWND_TOPMOST, m.left, m.top, m.right - m.left, m.bottom - m.top,
                     SWP_NOACTIVATE | SWP_SHOWWINDOW)
        th = HANDLE()
        if DwmRegisterThumbnail(self.hwnd, prev, byref(th)) == 0 and th:
            self.thumb = th
            self.t0 = time.time()
            self.apply(1.0, 255)
        self.d.activate(target)
        if self.thumb:
            SetTimer(self.d.hwnd, T_SWITCH, 10, None)
        else:
            self.finish()

    def apply(self, scale, opacity):
        l, t, r, b = self.rect
        cx, cy, w, h = (l + r) / 2.0, (t + b) / 2.0, (r - l) * scale, (b - t) * scale
        props = DWM_THUMBNAIL_PROPERTIES()
        props.dwFlags = DWM_TNP_RECTDESTINATION | DWM_TNP_OPACITY | DWM_TNP_VISIBLE
        props.rcDestination = wt.RECT(int(cx - w / 2), int(cy - h / 2), int(cx + w / 2), int(cy + h / 2))
        props.opacity = max(0, min(255, int(opacity)))
        props.fVisible = True
        DwmUpdateThumbnailProperties(self.thumb, byref(props))

    def frame(self):
        if not self.thumb:
            KillTimer(self.d.hwnd, T_SWITCH)
            return
        p = min(1.0, (time.time() - self.t0) / self.DURATION)
        e = 1 - (1 - p) ** 3        # ease out
        self.apply(1.0 - 0.06 * e, 255 * (1 - e))
        if p >= 1.0:
            self.finish()

    def finish(self):
        KillTimer(self.d.hwnd, T_SWITCH)
        if self.thumb:
            try:
                DwmUnregisterThumbnail(self.thumb)
            except OSError:
                pass
            self.thumb = None
        ShowWindow(self.hwnd, SW_HIDE)


# =============================================================================
#  Quick settings panel (our own glass version of Windows' panel)
# =============================================================================

_BRIGHTNESS_SCRIPT = r'''
$ErrorActionPreference = 'SilentlyContinue'
while ($true) {
  $l = [Console]::In.ReadLine()
  if ($l -eq $null -or $l -eq 'exit') { break }
  if ($l -eq 'get') {
    $b = (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness
    if ($b -eq $null) { [Console]::Out.WriteLine('B none') } else { [Console]::Out.WriteLine("B $b") }
    [Console]::Out.Flush()
  } elseif ($l -like 'set *') {
    $v = [byte][int]$l.Substring(4)
    Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods |
      Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout = [uint32]1; Brightness = $v} | Out-Null
  }
}
'''


class BrightnessHelper:
    """Laptop screen brightness lives behind WMI. A small hidden Windows PowerShell process does the WMI calls
    while the panel is open (started on open, closed on close)."""

    def __init__(self, notify_hwnd):
        import threading
        self.value = None          # 0..100, 'none' if the screen has no brightness control
        self.notify = notify_hwnd
        self.proc = None
        try:
            self.proc = subprocess.Popen(
                ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', _BRIGHTNESS_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                creationflags=0x08000000)   # CREATE_NO_WINDOW
            threading.Thread(target=self._reader, daemon=True).start()
            self.send('get')
        except Exception as e:
            log('brightness helper failed:', e)
            self.value = 'none'

    def _reader(self):
        try:
            for line in self.proc.stdout:
                parts = line.split()
                if len(parts) == 2 and parts[0] == 'B':
                    self.value = 'none' if parts[1] == 'none' else max(0, min(100, int(parts[1])))
                    PostMessageW(self.notify, WM_APP_PANEL, 0, 0)
        except Exception:
            pass

    def send(self, cmd):
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.stdin.write(cmd + '\n')
                self.proc.stdin.flush()
        except Exception:
            pass

    def close(self):
        self.send('exit')
        self.proc = None


class QuickList:
    """The list that drops down from the Wi-Fi or Bluetooth tile in Quick Settings: networks to join, paired devices to
    connect, and a switch at the top. While it's open, a thread keeps it fresh and does what's clicked, so the dock
    never waits."""

    # sizes in effective pixels; MOST: six rows, more scroll
    X, Y, W, HEAD, ROW, FIELD, FOOT, MOST = 12, 88, 328, 44, 38, 44, 38, 228

    def __init__(self, panel):
        self.p = panel
        self.which = None           # 'wifi' or 'bt' while it's showing
        self.leaving = False        # sliding back up
        self.asks = None            # what the thread is asked to do; None in it ends the thread
        self.data = self.empty()
        self.rows, self.spots = [], []
        self.entry = None           # the password being typed: {'net', 'text', 'visible'}
        self.scroll = 0.0
        self.follow = False         # the password box has just opened: scroll it into view
        self.height = self.wanted = 0.0     # how much of the card shows, and how tall it wants to be
        self.caret, self.typed = False, 0.0

    @staticmethod
    def empty():
        """What the thread has found out, and what it's doing. busy, failed: (row id, words) or None."""
        return {'on': None, 'read': False, 'not_allowed': False, 'nets': [], 'devices': [], 'busy': None, 'failed': None}

    def open_for(self):
        return None if self.leaving else self.which

    def open(self, which):
        self.close_at_once()
        self.which, self.data, self.asks = which, self.empty(), queue.Queue()
        threading.Thread(target=self.work, args=(which, self.data, self.asks), name='list', daemon=True).start()

    def switch(self, on):
        self.data['on'] = on        # shown at once
        self.asks.put(('switch', on))

    def close(self):
        """Slide the list back up."""
        self.leaving = self.which is not None
        if self.asks:
            self.asks.put(None)
        self.asks = self.entry = None

    def close_at_once(self):
        self.close()
        self.which, self.leaving = None, False
        self.height = self.scroll = 0.0
        self.spots = []

    def openness(self):
        return max(0.0, min(1.0, self.height / max(1.0, self.wanted))) if self.which else 0.0

    def step(self):
        """One step of the slide, every 15 ms. True when the panel needs drawing again."""
        if self.which is None:
            return False
        to = 0.0 if self.leaving else self.wanted
        if abs(to - self.height) > 0.5:
            self.height += (to - self.height) * 0.32
            return True
        if self.leaving:
            self.close_at_once()
            return True
        caret = self.entry is not None and int((time.time() - self.typed) * 1.9) % 2 == 0
        changed = self.height != to or self.caret != caret
        self.height, self.caret = to, caret
        return changed

    # ---------------------------------------------------------------- what's in it
    def make_rows(self):
        """Each row as a dict: id, glyph, name, note (at the right), lit, action (what a click does, or ''), locked."""
        d, out = self.data, []
        if d['on'] is False:
            return out

        def word(id_, on, note):
            # what's happening to a row comes before what it is; only "Connected" is coloured
            for x in (d['busy'], d['failed']):
                if x and x[0] == id_:
                    return x[1], False
            return note, on
        if self.which == 'wifi':
            nets = list(d['nets'])
            if self.entry and not any(n.ssid == self.entry['net'].ssid for n in nets):
                nets.append(self.entry['net'])     # the one you're typing a password for stays, even if its signal goes
            for n in nets:
                note, lit = word(n.ssid, n.connected, 'Connected' if n.connected else 'Saved' if n.profile else '')
                out.append({'id': n.ssid, 'glyph': wifi_glyph(n.signal), 'name': shown_net(n.name), 'note': note, 'lit': lit,
                            'action': 'Disconnect' if n.connected else 'Connect', 'locked': n.lock != 'open' and not n.profile,
                            'of': n})
        else:
            for b in d['devices']:
                state = 'Connected' if b.connected else 'Not connected'
                if b.connected and b.battery:
                    state = '%d%%  ·  Connected' % b.battery
                note, lit = word(b.id, b.connected, state)
                out.append({'id': b.id, 'glyph': b.look[0], 'name': b.shown_name, 'note': note, 'lit': lit, 'locked': False,
                            'action': '' if not b.on_demand else 'Disconnect' if b.connected else 'Connect', 'of': b})
        return out

    def message(self):
        """What to say when there's nothing to list."""
        d = self.data
        if self.which == 'wifi':
            return 'Wi-Fi is off' if d['on'] is False else 'Windows shows networks only while Location is on' \
                if d['not_allowed'] else 'Looking for networks…'
        return 'Bluetooth is off' if d['on'] is False else 'No paired devices yet' if d['read'] else 'Looking for your devices…'

    # ---------------------------------------------------------------- drawing
    def draw(self, c, hover):
        """The open list, over the tiles below it. `hover`: the part the mouse is on."""
        if self.which is None:
            return
        s, t = self.p.d.scale, self.p.d.theme
        rows = self.make_rows()
        typing = next((i for i, r in enumerate(rows) if self.entry and r['id'] == self.entry['net'].ssid), None)
        content = len(rows) * self.ROW + (self.FIELD if typing is not None else 0)
        area = min(content, self.MOST) if rows else 56
        self.wanted = float(self.HEAD + area + self.FOOT)
        if self.follow and typing is not None:
            self.follow, self.scroll = False, max(self.scroll, (typing + 1) * self.ROW + self.FIELD - area)
        self.scroll = max(0.0, min(content - area, self.scroll))
        showing = min(self.height, self.wanted)
        if showing < 1:
            return
        x, y, w, h = self.X * s, self.Y * s, self.W * s, showing * s
        r = min(12 * s, h / 2)
        spots = []
        c.ring_shadow(x, y, w, h, r, s, 0.6 if t.light else 1.5, not t.light)
        c.clip_rrect(x, y, w, h, r)
        c.fill_rrect_gradient(x, y, w, h, 0.1, *((0xFFFDFDFE, 0xFFF4F4F7) if t.light else (0xFF33333A, 0xFF232329)))
        back = 0x12000000 if t.light else 0x18FFFFFF
        rule = 0x1A000000 if t.light else 0x22FFFFFF
        # the title and the switch
        c.text('Wi-Fi' if self.which == 'wifi' else 'Bluetooth', font('ui', 13.5 * s, True), t.text, x + 14 * s, y, 180 * s,
               self.HEAD * s, 0, 1)
        sx, sy, sw, sh = x + w - 54 * s, y + 12 * s, 40 * s, 20 * s
        if self.data['on'] is not False:
            c.fill_rrect(sx, sy, sw, sh, sh / 2, t.accent)
            c.fill_ellipse(sx + sw - 16 * s, sy + 4 * s, 12 * s, 12 * s, 0xFFFFFFFF if t.light else 0xFF101014)
        else:
            c.stroke_rrect(sx + 0.5, sy + 0.5, sw - 1, sh - 1, sh / 2, t.text2, 1.0 * s)
            c.fill_ellipse(sx + 4 * s, sy + 4 * s, 12 * s, 12 * s, t.text2)
        spots.append(('switch', (sx - 8 * s, y + 4 * s, sw + 18 * s, 36 * s)))
        c.line(x, y + self.HEAD * s, x + w, y + self.HEAD * s, rule, 1.0)
        # the rows, cut off at the area's edges (and at the card's, while it slides)
        top = y + self.HEAD * s
        bottom = min(top + area * s, y + h)
        if not rows:
            c.text(self.message(), font('ui', 12 * s), t.text2, x, top, w, area * s)
        elif bottom > top + 1:
            c.clip_rrect(x, top, w, bottom - top, 0.1)
            ry = top - self.scroll * s
            for i, row in enumerate(rows):
                rh = (self.ROW + (self.FIELD if typing == i else 0)) * s
                if ry + rh > top and ry < bottom:
                    off = self.draw_row(c, s, t, row, x + 6 * s, ry + 2 * s, w - 12 * s, rh - 4 * s,
                                        hover in ('row:%d' % i, 'off:%d' % i), hover == 'off:%d' % i, back)
                    if off and off[1] >= top and off[1] + off[3] <= bottom:
                        spots.append(('off:%d' % i, off))
                    if typing == i:
                        self.draw_field(c, s, t, x + 14 * s, ry + self.ROW * s, w - 28 * s, hover, spots)
                    a, b = max(ry, top), min(ry + rh, bottom)
                    spots.append(('row:%d' % i, (x, a, w, b - a)))
                ry += rh
            if content > area:
                track = area * s - 8 * s
                thumb = track * area / content
                at = self.scroll / (content - area) * (track - thumb)
                c.fill_rrect(x + w - 5 * s, top + 4 * s + at, 3 * s, thumb, 1.5 * s, t.dim)
            c.clip_rrect(x, y, w, h, r)
        # the bottom line
        fy = y + (self.HEAD + area) * s
        if fy < y + h:
            c.line(x, fy, x + w, fy, rule, 1.0)
            links = [('add', chr(0xE710), 'Pair a new device'), ('more', chr(0xE713), 'More settings')] if self.which == 'bt' \
                else [('more', chr(0xE713), 'Location settings' if self.data['not_allowed'] else 'More Wi-Fi settings')]
            small, lx = font('ui', 12 * s), x + 6 * s
            for part, glyph, text in links:
                lw = 34 * s + measure(text, small)[0]
                if hover == part:
                    c.fill_rrect(lx, fy + 4 * s, lw, (self.FOOT - 8) * s, 7 * s, back)
                color = t.text if hover == part else t.text2
                c.text(glyph, font('icon', 12 * s), color, lx + 6 * s, fy, 18 * s, self.FOOT * s)
                c.text(text, small, color, lx + 27 * s, fy, lw, self.FOOT * s, 0, 1)
                spots.append((part, (lx, fy, lw, self.FOOT * s)))
                lx += lw + 4 * s
        c.reset_clip()
        c.stroke_rrect(x + 0.5, y + 0.5, w - 1, h - 1, r, 0x30000000 if t.light else 0x38FFFFFF, 1.0)
        spots.append(('card', (x, y, w, h)))
        self.spots, self.rows = spots, rows

    def draw_row(self, c, s, t, row, x, y, w, h, pointed, on_off, back):
        """Returns where its Disconnect button is, if it shows one. (A click elsewhere on a connected row does nothing: no
        accidents.)"""
        off = None
        if pointed and (row['action'] or h > self.ROW * s):
            c.fill_rrect(x, y, w, h, 8 * s, back)
        line = (self.ROW - 4) * s
        c.text(row['glyph'], font('icon', 15 * s), t.accent if row['lit'] else t.text, x + 6 * s, y, 24 * s, line)
        small = font('ui', 11 * s)
        if pointed and row['action'] and not row['note'].endswith('…') and h < self.ROW * s:
            note, color = row['action'], t.accent
        else:
            note, color = row['note'], t.accent if row['lit'] else t.text2
        nw = measure(note, small)[0] + 6 * s if note else 0
        right = x + w - 8 * s
        if note == 'Disconnect':
            off = (right - nw - 5 * s, y + 5 * s, nw + 10 * s, line - 10 * s)
            c.fill_rrect(*off, 7 * s, t.accent if on_off else back)
            if on_off:
                color = 0xFFFFFFFF if t.light else 0xFF000000
        if off:
            c.text(note, small, color, *off)
        else:
            c.text(note, small, color, right - nw, y, nw, line, 2, 1)
        right -= nw
        if row['locked'] and not note:
            c.text(chr(0xE72E), font('icon', 11 * s), t.dim, right - 18 * s, y, 18 * s, line)
            right -= 20 * s
        left = x + 36 * s
        c.text(row['name'], font('ui', 12.5 * s), t.text, left, y, right - left - 4 * s, line, 0, 1, clip=True)
        return off

    def draw_field(self, c, s, t, x, y, w, hover, spots):
        """The password box under a network's row, with an eye to show what's typed and a Connect button."""
        text, visible = self.entry['text'], self.entry['visible']
        bw, h = 76 * s, 32 * s
        fw = w - bw - 8 * s
        c.fill_rrect(x, y, fw, h, 7 * s, 0x10000000 if t.light else 0x30000000)
        c.stroke_rrect(x + 0.5, y + 0.5, fw - 1, h - 1, 7 * s, t.accent, 1.0 * s)
        f, tx, room = font('ui', 12.5 * s), x + 10 * s, fw - 44 * s
        end = tx
        if not text:
            c.text('Password', f, t.dim, tx, y, room, h, 0, 1)
        else:
            typed = text if visible else '●' * len(text)
            while len(typed) > 1 and measure(typed, f)[0] > room:
                typed = typed[1:]               # the end is what you're typing
            c.text(typed, f, t.text, tx, y, room + 8 * s, h, 0, 1)
            end = tx + measure(typed, f)[0] - 2 * s
        if self.caret:
            c.line(end, y + 8 * s, end, y + h - 8 * s, t.text, 1.2 * s)
        eye, go = (x + fw - 32 * s, y, 30 * s, h), (x + w - bw, y, bw, h)
        c.text(chr(0xED1A if visible else 0xE7B3), font('icon', 13 * s), t.text if hover == 'eye' else t.text2, *eye)
        ready = self.ready()
        c.fill_rrect(*go, 7 * s, t.accent if ready else 0x14000000 if t.light else 0x1FFFFFFF)
        c.text('Connect', font('ui', 12 * s), (0xFFFFFFFF if t.light else 0xFF000000) if ready else t.dim, *go)
        spots += [('eye', eye), ('join', go)]

    # ---------------------------------------------------------------- mouse and keys
    # click() and key() return what the panel has to do then: None, 'keys' (take keyboard focus), 'leave' (give it back),
    # or 'open:...' (close the panel and open that)
    def hit(self, x, y):
        return next((part for part, (l, t, w, h) in self.spots if l <= x < l + w and t <= y < t + h), None)

    def wheel(self, up):
        self.scroll += -self.ROW if up else self.ROW        # (kept within its limits when drawing)

    def ready(self):
        """Wi-Fi passwords have 8 to 63 characters (or 64 as hexadecimal digits)."""
        return self.entry is not None and 8 <= len(self.entry['text']) <= 64

    def click(self, part):
        if self.open_for() is None:
            return None
        if part == 'switch':
            self.entry = None
            self.switch(self.data['on'] is False)
            return 'leave'
        if part.startswith(('row:', 'off:')):
            i = int(part[4:])
            if i < len(self.rows) and (part[:3] == 'off' or not self.rows[i]['lit']):
                return self.click_row(self.rows[i]['of'])
            return None
        if part == 'eye' and self.entry:
            self.entry['visible'] = not self.entry['visible']
        elif part == 'join':
            return self.submit()
        elif part == 'add':
            return 'open:DevicePairingWizard.exe'
        elif part == 'more':
            return 'open:' + ('ms-settings:bluetooth' if self.which == 'bt' else 'ms-settings:privacy-location'
                              if self.data['not_allowed'] else 'ms-settings:network-wifi')
        return None

    def click_row(self, of):
        if self.data['busy'] or (self.entry and self.entry['net'] is of):
            return None                                     # one thing at a time; or a click beside the password box
        self.entry = None
        if self.which == 'bt':
            if of.on_demand:
                self.asks.put(('connect', of, not of.connected))
            return 'leave'
        failed = self.data['failed'] and self.data['failed'][0] == of.ssid
        if of.connected:
            self.asks.put(('leave',))
        elif of.lock == 'password' and (not of.profile or failed):    # a new one, or its saved password didn't work
            self.entry, self.typed, self.follow = {'net': of, 'text': '', 'visible': False}, time.time(), True
            return 'keys'
        elif of.lock == 'account' and not of.profile:
            return 'open:ms-availablenetworks:'
        else:
            self.asks.put(('join', of, None))
        return 'leave'

    def key(self, ch):
        if ch == '\r':
            return self.submit()
        if ch == '\x1b':
            self.entry = None
            return 'leave'
        self.typed, self.caret = time.time(), True
        text = self.entry['text']
        if ch == '\x08':
            text = text[:-1]
        elif ch == '\x7f':                                  # Ctrl+Backspace
            text = ''
        elif ch == '\x16':                                  # Ctrl+V
            text += ''.join(k for k in clipboard_text().rstrip('\r\n') if ord(k) >= 32)
        elif ord(ch) >= 32:
            text += ch
        self.entry['text'] = text[:64]
        return None

    def submit(self):
        if not self.ready():
            return None
        e, self.entry = self.entry, None
        self.asks.put(('join', e['net'], e['text']))
        return 'leave'

    # ---------------------------------------------------------------- the thread behind it
    def work(self, which, data, asks):
        CoInitializeEx(None, 0)
        try:
            (self.work_wifi if which == 'wifi' else self.work_bluetooth)(data, asks)
        except Exception:
            log('the list stopped:', traceback.format_exc())

    def tell(self, data, **changes):
        data.update(changes)
        PostMessageW(self.p.hwnd, WM_APP_PANEL, 0, 0)

    def radio(self, data, kind, key, on, is_on):
        self.p.radio[key] = on
        self.tell(data, on=on, read=False)
        got = radio_switch(kind, 'on' if on else 'off')
        log('%s switched %s (Quick Settings)%s' % (kind.replace('WiFi', 'Wi-Fi'), 'on' if on else 'off',
                                                  '' if got == ('on' if on else 'off') else '; Windows says %s' % got))
        for _ in range(12):                                 # Windows takes a moment to notice
            time.sleep(0.25)
            if is_on() == on:
                break

    def work_wifi(self, data, asks):
        w = Wlan()
        try:
            w.scan()
            looked = time.time()
            while True:
                self.read_wifi(w, data)
                try:
                    ask = asks.get(timeout=0.6 if time.time() - looked < 6 else 1.5)     # (it's still looking around)
                except queue.Empty:
                    ask = ()
                if ask is None:
                    return
                if ask and ask[0] == 'switch':
                    self.radio(data, 'WiFi', 'wifi', ask[1], w.switched_on)
                    looked = 0
                elif ask and ask[0] == 'join':
                    self.join(w, data, *ask[1:])
                elif ask and ask[0] == 'leave':
                    w.leave()
                    time.sleep(0.5)
                if time.time() - looked > 12:
                    w.scan()
                    looked = time.time()
        finally:
            w.close()

    def read_wifi(self, w, data):
        on = self.p.radio['wifi'] = w.switched_on()
        try:
            nets, denied = w.nearby() if on else [], False
        except NotAllowed:
            nets, denied = [], True
        # signals change all the time: keep the order, or rows would jump about under the mouse
        place = {n.ssid: i for i, n in enumerate(data['nets'])}
        nets.sort(key=lambda n: (not n.connected, not n.profile, place.get(n.ssid, 999)))
        self.tell(data, on=on, read=True, not_allowed=denied, nets=nets)

    def join(self, w, data, n, password):
        self.tell(data, busy=(n.ssid, 'Connecting…'), failed=None)
        began, joined, wrong = time.time(), False, 0
        trouble = w.join(n, password)
        while not trouble and not joined and wrong < 3 and time.time() - began < 20:
            time.sleep(0.3)
            self.read_wifi(w, data)                         # (it shows that you've left the old one)
            how = w.joining(n)
            if how == 'joined':
                joined = time.time() - began > 0.5
            elif how == 'failed' and time.time() - began > 2.5:     # (before that it's still leaving the old network)
                wrong += 1
            else:
                wrong = 0
        log("Wi-Fi: joining a network " + ("didn't start: " + trouble if trouble else 'worked' if joined else "didn't work"))
        if not joined and password is not None:
            w.forget(n)                                     # or Windows would go on trying with the wrong password
        why = 'Check the password' if n.lock == 'password' else "Couldn't connect"
        self.tell(data, busy=None, failed=None if joined else (n.ssid, why))

    def work_bluetooth(self, data, asks):
        while True:
            on = self.p.radio['bt'] = bluetooth_on()
            devices = bluetooth_devices() if on else []
            self.p.bt_name = next((b.shown_name for b in devices if b.connected), '')
            self.tell(data, on=on, read=True, devices=devices)
            try:
                ask = asks.get(timeout=1.5)
            except queue.Empty:
                continue
            if ask is None:
                return
            if ask[0] == 'switch':
                self.radio(data, 'Bluetooth', 'bt', ask[1], bluetooth_on)
            elif ask[0] == 'connect':
                b, want = ask[1:]
                self.tell(data, busy=(b.id, 'Connecting…' if want else 'Disconnecting…'), failed=None)
                began, done = time.time(), False
                if bluetooth_connect(b, want):
                    while not done and time.time() - began < 12:
                        time.sleep(0.4)
                        done = any(o.id == b.id and o.connected == want for o in bluetooth_devices())
                log('Bluetooth: %s a device %s' % ('connecting' if want else 'disconnecting', 'worked' if done else "didn't work"))
                self.tell(data, busy=None, failed=None if done else (b.id, 'Not reachable' if want else 'Still connected'))


class QuickPanel:
    """Glass panel above the status icons: tiles, live volume and brightness sliders, data used, battery. Wi-Fi and
    Bluetooth drop down a list (their settings page is for a PC that has neither)."""

    TILES = (('wifi', '', 'Wi-Fi', 'ms-settings:network-wifi'),
             ('bt', '', 'Bluetooth', 'ms-settings:bluetooth'),
             ('airplane', '', 'Airplane mode', 'ms-settings:network-airplanemode'),
             ('saver', '', 'Energy saver', 'ms-settings:batterysaver'),
             ('night', '', 'Night light', 'ms-settings:nightlight'),
             ('dark', '', 'Dark mode', None),             # switches here (the panel stays open)
             ('mic', '', 'Microphone', None),             # mutes and unmutes here
             ('awake', '', 'Keep awake', None),           # switches here
             ('more', '', 'More', None))
    SWITCHES = ('dark', 'mic', 'awake')
    LISTS = ('wifi', 'bt')

    def __init__(self, dock):
        self.d = dock
        ex = WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE
        self.body, self.bd = dock.make_body('GlassDock quick settings', dock.hwnd)
        self.hwnd = CreateWindowExW(ex | WS_EX_LAYERED, CLS_PANEL, 'GlassDock quick settings', WS_POPUP,
                                    0, 0, 1, 1, self.body, None, dock.hinst, None)
        for attr, val in ((DWMWA_TRANSITIONS_FORCEDISABLED, 1), (DWMWA_EXCLUDED_FROM_PEEK, 1),
                          (DWMWA_BORDER_COLOR, 0xFFFFFFFE), (DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND)):
            dwm_set(self.hwnd, attr, val)
        self.visible = False
        self.surface = None
        self.item = None
        self.regions = {}
        self.hover = None
        self.press = None
        self.drag = None
        self.tracking = False
        self.bright = None
        self.last_bright_send = 0.0
        self.radio = {'wifi': None, 'bt': None}     # True on, False off, None this PC has none
        self.bt_name = ''           # the connected Bluetooth device
        self.list = QuickList(self)
        self.sliding = False
        self.x = self.y = self.w = self.h = 0

    # ---------------------------------------------------------------- show / hide
    def show(self, item):
        d, s, m = self.d, self.d.scale, self.d.mon
        self.item = item
        rows = (len(self.TILES) + 2) // 3
        self.w, self.h = int(352 * s), int((410 + (rows - 2) * 76) * s)
        cx = d.win_x + d.side_pad + item.x + item.w / 2.0
        self.x = int(max(m.left + 8 * s, min(m.right - self.w - 8 * s, cx - self.w / 2.0)))
        self.y = int(m.bottom - d.margin_px - d.body_h - 12 * s - self.h)
        d.sys.poll_volume()
        d.sys.poll_battery()
        d.sys.poll_network()
        d.sys.poll_mic()
        self.dark = dark_mode_on()
        if d.sys.net == 'wifi':
            self.radio['wifi'] = True
        threading.Thread(target=self.read_radios, daemon=True).start()
        if self.bright is None:
            self.bright = BrightnessHelper(self.hwnd)
        self.layout()
        self.render()
        SetWindowPos(self.body, HWND_TOPMOST, self.x, self.y, self.w, self.h, SWP_NOACTIVATE)
        if self.bd:
            self.bd.set_shape(self.w, self.h, min(self.h / 2.0, 18 * s))
        ShowWindow(self.body, SW_SHOWNOACTIVATE)
        ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        self.visible = True
        GetAsyncKeyState(0x01)                # forget the click that opened the panel (see watch)
        GetAsyncKeyState(0x02)
        SetTimer(d.hwnd, T_PANEL, 30, None)   # often enough to catch even a quick click outside

    def read_radios(self):
        """Whether Wi-Fi and Bluetooth are on, on a thread, since that can take a moment; the tiles show the last known
        state meanwhile."""
        before = (dict(self.radio), self.bt_name)
        try:
            CoInitializeEx(None, 0)
            w = Wlan()
            self.radio['wifi'] = w.switched_on()
            w.close()
            on = self.radio['bt'] = bluetooth_on()
            self.bt_name = next((b.shown_name for b in bluetooth_devices() if b.connected), '') if on else ''
        except Exception:
            log('reading the radios failed:', traceback.format_exc())
        if (self.radio, self.bt_name) != before:
            PostMessageW(self.hwnd, WM_APP_PANEL, 0, 0)

    def hide(self):
        if not self.visible:
            return
        self.visible = False
        KillTimer(self.d.hwnd, T_PANEL)
        self.take_keys(False)
        self.list.close_at_once()
        ShowWindow(self.hwnd, SW_HIDE)
        ShowWindow(self.body, SW_HIDE)
        if self.drag:
            ReleaseCapture()
            self.drag = None
        if self.bright:
            self.bright.close()
            self.bright = None

    def take_keys(self, take):
        """Keyboard focus, while a Wi-Fi password is being typed. The rest of the time the panel leaves it with your
        app."""
        if take:
            self.d.on_mouse_activate()                  # note which window you were in
            set_noactivate(self.hwnd, False)
            SetForegroundWindow(self.hwnd)
            if GetForegroundWindow() != self.hwnd:
                send_empty_input()
                SetForegroundWindow(self.hwnd)
        elif not GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE) & WS_EX_NOACTIVATE:
            set_noactivate(self.hwnd, True)
            if GetForegroundWindow() == self.hwnd:
                self.d.give_back_focus()

    def open_list(self, which):
        """A click on Wi-Fi or Bluetooth: open its list, or close it. If it was off, that switches it on too. False if this
        PC has no such thing."""
        on = self.radio[which]
        if on is None:
            return False
        if self.list.open_for() == which:
            self.close_list()
            return True
        self.take_keys(False)
        self.list.open(which)
        if not on:
            self.list.switch(True)
        self.slide_list()
        return True

    def close_list(self):
        if self.list.open_for():
            self.take_keys(False)
            self.list.close()
            self.slide_list()

    def slide_list(self):
        self.sliding = True
        SetTimer(self.d.hwnd, T_PANEL, 15, None)        # quicker while it slides
        self.render()

    def after(self, then):
        """Do what a click or a key in the list asks for."""
        if then and then.startswith('open:'):
            self.hide()
            shell_open(then[5:])
            return
        if then:
            self.take_keys(then == 'keys')
        self.render()

    def watch(self):
        """Every 30 ms: slide the open list, and close the panel on a click anywhere outside it and the dock's status
        icons."""
        if not self.visible:
            return
        if self.list.step():
            self.render()
        elif self.sliding:
            self.sliding = False
            SetTimer(self.d.hwnd, T_PANEL, 30, None)
        # 0x8000: held now; 0x0001: pressed since the last check (catches a click quicker than the poll)
        if GetAsyncKeyState(0x01) & 0x8001 or GetAsyncKeyState(0x02) & 0x8001:
            x, y = cursor_pos()
            inside = self.x <= x < self.x + self.w and self.y <= y < self.y + self.h
            d = self.d
            it = self.item
            sx = d.win_x + d.side_pad + it.x
            on_status = sx <= x < sx + it.w and d.by <= y < d.by + d.body_h
            if not inside and not on_status and not self.drag:
                self.hide()

    # ---------------------------------------------------------------- layout & drawing
    def layout(self):
        s, W = self.d.scale, self.w
        pad, gap = 16 * s, 10 * s
        tw, th = (W - 2 * pad - 2 * gap) / 3.0, 66 * s
        self.regions = {}
        for i, t in enumerate(self.TILES):
            col, row = i % 3, i // 3
            self.regions['tile:' + t[0]] = (pad + col * (tw + gap), pad + row * (th + gap), tw, th)
        rows = (len(self.TILES) + 2) // 3
        ys = pad + rows * th + (rows - 1) * gap + 18 * s
        for name, y in (('bri', ys), ('vol', ys + 46 * s)):
            self.regions['icon:' + name] = (pad, y, 32 * s, 36 * s)
            self.regions['track:' + name] = (pad + 42 * s, y, W - 2 * pad - 42 * s - 50 * s, 36 * s)
        self.data_y = ys + 46 * s + 36 * s + 12 * s
        self.footer_y = self.data_y + 80 * s     # the data table: headings, all networks, the network you're on
        self.regions['gear'] = (W - pad - 36 * s, self.footer_y + 8 * s, 36 * s, 32 * s)

    def hit(self, x, y):
        part = self.list.hit(x, y)
        if part:
            return 'list:' + part
        for name, (rx, ry, rw, rh) in self.regions.items():
            if name.startswith('track:'):
                rx, rw = rx - 10 * self.d.scale, rw + 20 * self.d.scale
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return name
        return None

    def brightness(self):
        b = self.bright.value if self.bright else None
        return b

    def render(self):
        if not self.w:
            return
        d, s, t, si = self.d, self.d.scale, self.d.theme, self.d.sys
        if self.surface is None or (self.surface.w, self.surface.h) != (self.w, self.h):
            if self.surface:
                self.surface.free()
            self.surface = Surface(self.w, self.h)
        c = self.surface.c
        c.clear()
        r = min(self.h / 2.0, 18 * s)
        c.fill_rrect(0, 0, self.w, self.h, r, t.panel_fill)
        c.fill_rrect_gradient(0, 0, self.w, self.h, r, t.glaze_top, t.glaze_bottom)
        rim = max(1.0, 0.8 * s)
        c.stroke_rrect_gradient(rim / 2, rim / 2, self.w - rim, self.h - rim, max(0.5, r - rim / 2),
                                t.rim_top, t.rim_bottom, rim)
        tile_hover = 0x30FFFFFF if not t.light else 0x22000000
        self.draw_tiles(c, [k[0] for k in self.TILES])
        b = self.brightness()
        rows = (('bri', '', None if b in (None, 'none') else b / 100.0, b == 'none'),
                ('vol', volume_glyph(si.volume, si.muted), None if si.volume is None else (0.0 if si.muted else si.volume),
                 si.volume is None))
        for name, glyph, val, missing in rows:
            ix, iy, iw, ih = self.regions['icon:' + name]
            if self.hover == 'icon:' + name and name == 'vol':
                c.fill_rrect(ix, iy, iw, ih, 8 * s, tile_hover)
            c.text(glyph, font('icon', 16 * s), t.text if not missing else t.dim, ix, iy, iw, ih)
            tx, ty, tw, th = self.regions['track:' + name]
            cy = ty + th / 2.0
            c.fill_rrect(tx, cy - 2 * s, tw, 4 * s, 2 * s, 0x40FFFFFF if not t.light else 0x30000000)
            if missing:
                c.text('Not available' if name == 'bri' else 'No audio device', font('ui', 11 * s), t.dim,
                       tx, ty, tw, th, 1, 1)
                continue
            if val is None:
                continue
            kx = tx + tw * val
            c.fill_rrect(tx, cy - 2 * s, max(4 * s, kx - tx), 4 * s, 2 * s, t.accent)
            c.fill_ellipse(kx - 9 * s, cy - 9 * s, 18 * s, 18 * s, 0xFFFFFFFF if not t.light else 0xFFFAFAFA)
            c.fill_ellipse(kx - 5 * s, cy - 5 * s, 10 * s, 10 * s, t.accent)
            c.text('%d' % round(val * 100), font('ui', 12.5 * s), t.text, tx + tw + 8 * s, ty, 44 * s, th, 2, 1)
        # data used: all networks today, this month and the last 30 days, then the network you're on
        dy = self.data_y
        c.line(0, dy - 4 * s, self.w, dy - 4 * s, 0x26FFFFFF if not t.light else 0x1A000000, 1.0)
        c.text('', font('icon', 16 * s), t.text, 16 * s, dy + 21 * s, 28 * s, 26 * s)    # globe
        rows_u = d.usage.summary()
        if rows_u:
            # a small table, so every number fits: Today | This month | Last 30 days
            x0, right = 48 * s, self.w - 16 * s
            label_w = 88 * s
            col_w = (right - x0 - label_w) / 3.0
            cols = [x0 + label_w + i * col_w for i in range(3)]
            for cx, head in zip(cols, ('Today', 'This month', 'Last 30 days')):
                c.text(head, font('ui', 10 * s), t.dim, cx - 8 * s, dy + 2 * s, col_w + 8 * s, 18 * s, 2, 1)
            net = si.ssid or getattr(si, 'net_name', '')
            cur = next((r for r in rows_u if r[0] == net), None)
            lines = [('All networks', [sum(r[i] for r in rows_u) for i in (1, 2, 4)], font('ui', 12.5 * s), t.text)]
            if cur:
                lines.append((shown_net(net), [cur[1], cur[2], cur[4]], font('ui', 11.5 * s), t.text2))
            for k, (label, vals, f, col) in enumerate(lines):
                ry = dy + 22 * s + k * 26 * s
                c.text(label, f, col, x0, ry, label_w - 6 * s, 24 * s, 0, 1, clip=True)
                for cx, v in zip(cols, vals):
                    c.text(format_bytes(v), f, col, cx, ry, col_w, 24 * s, 2, 1)
        else:
            c.text('Data used: nothing counted yet', font('ui', 12.5 * s), t.text2, 48 * s, dy + 4 * s,
                   self.w - 60 * s, 26 * s, 0, 1)
        fy = self.footer_y
        c.line(0, fy, self.w, fy, 0x26FFFFFF if not t.light else 0x1A000000, 1.0)
        if si.battery:
            pct, charging, _ = si.battery
            c.text(battery_glyph(pct, charging), font('icon', 16 * s), t.text, 16 * s, fy + 8 * s, 28 * s, 32 * s)
            c.text('%d%%%s' % (pct, '  ·  Charging' if charging else ''), font('ui', 12.5 * s), t.text,
                   48 * s, fy + 8 * s, 200 * s, 32 * s, 0, 1)
        gx, gy, gw, gh = self.regions['gear']
        if self.hover == 'gear':
            c.fill_rrect(gx, gy, gw, gh, 8 * s, tile_hover)
        c.text('', font('icon', 15 * s), t.text, gx, gy, gw, gh)
        if self.list.open_for():
            # the rest steps back, except the tile the list hangs from
            dim = int((80 if t.light else 105) * self.list.openness())
            c.fill_rrect(0, 0, self.w, self.h, r, dim << 24 | (0xFFFFFF if t.light else 0))
            self.draw_tiles(c, [self.list.which])
        self.list.draw(c, self.hover[5:] if (self.hover or '').startswith('list:') else None)
        self.surface.present(self.hwnd, self.x, self.y)

    def draw_tiles(self, c, which):
        d, s, t, si = self.d, self.d.scale, self.d.theme, self.d.sys
        tile_bg = 0x1FFFFFFF if not t.light else 0x14000000
        tile_hover = 0x30FFFFFF if not t.light else 0x22000000
        for key, glyph, label, _ in self.TILES:
            if key not in which:
                continue
            x, y, w, h = self.regions['tile:' + key]
            on = (self.radio.get(key) or (key == 'saver' and si.battery and si.battery[2]) or (key == 'dark' and getattr(self, 'dark', False))
                  or (key == 'mic' and si.mic is True) or (key == 'awake' and d.keep_awake))
            if key == 'wifi':
                label = shown_net(si.ssid) if si.net == 'wifi' and si.ssid else 'Not connected' if on and si.net != 'wifi' \
                    else 'Ethernet' if si.net == 'ethernet' else 'Wi-Fi'
            elif key == 'bt' and on and self.bt_name:
                label = self.bt_name
            elif key == 'mic':
                label = 'Microphone' if si.mic else ('Mic muted' if si.mic is False else 'No microphone')
                if si.mic is False:
                    glyph = ''          # a microphone crossed out
            bg = t.accent if on else (tile_hover if self.hover == 'tile:' + key else tile_bg)
            c.fill_rrect(x, y, w, h, 12 * s, bg)
            fg = 0xFF000000 if (on and not t.light) else (0xFFFFFFFF if on else t.text)
            c.text(glyph, font('icon', 17 * s), fg, x, y + 9 * s, w, 24 * s)
            c.text(label, font('ui', 11.5 * s), fg, x + 6 * s, y + 37 * s, w - 12 * s, 20 * s, 1, 1, clip=True)
            if key in self.LISTS:
                c.text(chr(0xE70E if self.list.open_for() == key else 0xE70D), font('icon', 9 * s), fg, x + w - 24 * s, y + 6 * s,
                       18 * s, 16 * s)

    # ---------------------------------------------------------------- input
    def set_from_x(self, name, x):
        tx, _, tw, _ = self.regions['track:' + name]
        v = max(0.0, min(1.0, (x - tx) / tw))
        if name == 'vol':
            self.d.sys.set_volume(round(v, 2))
            self.d.request_render()
        elif self.bright and self.bright.value not in (None, 'none'):
            self.bright.value = int(round(v * 100))
            now = time.time()
            if now - self.last_bright_send > 0.08:
                self.last_bright_send = now
                self.bright.send('set %d' % self.bright.value)
        self.render()

    def activate(self, name):
        si = self.d.sys
        if name == 'icon:vol':
            si.set_mute(not si.muted)
            self.d.request_render()
            self.render()
        elif name == 'gear':
            self.hide()
            shell_open('ms-settings:')
        elif name.startswith('list:'):
            self.after(self.list.click(name[5:]))
        elif name[:5] == 'tile:' and name[5:] in self.LISTS and self.open_list(name[5:]):
            pass
        elif name and name.startswith('tile:') and name[5:] in self.SWITCHES:
            key = name[5:]
            if key == 'mic':
                if si.mic is not None:
                    si.set_mic(not si.mic)
                    log('microphone %s (Quick Settings)' % ('on' if si.mic else 'muted'))
            elif key == 'dark':
                self.dark = not getattr(self, 'dark', False)
                set_dark_mode(self.dark)
                log('dark mode %s (Quick Settings)' % ('on' if self.dark else 'off'))
            elif key == 'awake':
                self.d.set_keep_awake(not self.d.keep_awake)
            self.d.request_render()
            self.render()
        elif name and name.startswith('tile:'):
            key = name[5:]
            target = next(t[3] for t in self.TILES if t[0] == key)
            it = self.item
            self.hide()
            if target:
                shell_open(target)
            else:
                self.d.open_flyout(it, 'A', 'ControlCenterWindow', None)   # Windows' full panel

    def on_msg(self, msg, wp, lp):
        if msg == WM_MOUSEACTIVATE:
            return MA_ACTIVATE if self.list.entry else MA_NOACTIVATE
        if msg == WM_CHAR and self.list.entry:
            self.after(self.list.key(chr(wp)))
            return 0
        if msg == WM_APP_PANEL:
            if self.visible:
                self.render()
            return 0
        if msg == WM_MOUSEMOVE:
            x, y = lo_word_signed(lp), hi_word_signed(lp)
            if not self.tracking:
                tme = TRACKMOUSEEVENT(sizeof(TRACKMOUSEEVENT), TME_LEAVE, self.hwnd, 0)
                TrackMouseEvent(byref(tme))
                self.tracking = True
            if self.drag:
                self.set_from_x(self.drag, x)
                return 0
            h = self.hit(x, y)
            if h != self.hover:
                self.hover = h
                self.render()
            return 0
        if msg == WM_MOUSELEAVE:
            self.tracking = False
            if self.hover is not None:
                self.hover = None
                self.render()
            return 0
        if msg == WM_LBUTTONDOWN:
            x, y = lo_word_signed(lp), hi_word_signed(lp)
            h = self.hit(x, y)
            # a click anywhere else closes the open list (a click on the tiles that have one does that itself)
            if not h or not h.startswith('list:') and h not in ('tile:wifi', 'tile:bt'):
                self.close_list()
            if h and h.startswith('track:'):
                self.drag = h[6:]
                SetCapture(self.hwnd)
                self.set_from_x(self.drag, x)
            else:
                self.press = h
            return 0
        if msg == WM_LBUTTONUP:
            x, y = lo_word_signed(lp), hi_word_signed(lp)
            if self.drag:
                name, self.drag = self.drag, None
                ReleaseCapture()
                if name == 'bri' and self.bright and self.bright.value not in (None, 'none'):
                    self.bright.send('set %d' % self.bright.value)
                return 0
            h = self.hit(x, y)
            if h and h == self.press:
                self.activate(h)
            self.press = None
            return 0
        if msg == WM_MOUSEWHEEL and (self.hover or '').startswith('list:'):
            self.list.wheel(hi_word_signed(wp) > 0)
            self.render()
            return 0
        if msg == WM_MOUSEWHEEL:
            si = self.d.sys
            if si.volume is not None:
                si.set_volume(round(si.volume + (0.02 if hi_word_signed(wp) > 0 else -0.02), 2))
                self.d.request_render()
                self.render()
            return 0
        return None


# =============================================================================
#  Entry points
# =============================================================================

class PROCESS_MEMORY_COUNTERS(Structure):
    _fields_ = [('cb', DWORD), ('PageFaultCount', DWORD), ('PeakWorkingSetSize', ctypes.c_size_t),
                ('WorkingSetSize', ctypes.c_size_t), ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPagedPoolUsage', ctypes.c_size_t), ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                ('QuotaNonPagedPoolUsage', ctypes.c_size_t), ('PagefileUsage', ctypes.c_size_t),
                ('PeakPagefileUsage', ctypes.c_size_t)]


def memory_mb():
    pmc = PROCESS_MEMORY_COUNTERS()
    pmc.cb = sizeof(pmc)
    f = fn(kernel32, 'K32GetProcessMemoryInfo', BOOL, HANDLE, POINTER(PROCESS_MEMORY_COUNTERS), DWORD)
    f(fn(kernel32, 'GetCurrentProcess', HANDLE)(), byref(pmc), sizeof(pmc))
    return pmc.WorkingSetSize / 1048576.0, pmc.PagefileUsage / 1048576.0


def print_state():
    h = FindWindowW(CLS_MAIN, None)
    if not h:
        print('GlassDock is not running.')
        return
    res = ctypes.c_size_t()
    SendMessageTimeoutW(h, WM_APP_STATE, 0, 0, SMTO_ABORTIFHUNG, 3000, byref(res))
    with open(os.path.join(APP_DIR, 'state.txt'), encoding='utf-8') as f:
        print(f.read())


def restore_shell_panels():
    """Put Windows' calendar and notifications panel back where Windows keeps it: against the right edge, just
    above the taskbar. Windows doesn't place that panel itself when it opens; it reuses wherever the panel was last
    moved, and the dock moves it above itself. Without this it would open too low (over the taskbar) and cut off
    at the top. Start, Search and Quick Settings are placed afresh by Windows each time, so they need nothing."""
    h = FindWindowW('Windows.UI.Core.CoreWindow', 'Notification Center')
    if not h or (IsWindowVisible(h) and not is_cloaked(h)):
        return   # missing, or open right now (moving it then would close it)
    mon, _ = primary_monitor()
    tb = FindWindowW('Shell_TrayWnd', None)
    tb_h = 0
    if tb:
        r = window_rect(tb)
        tb_h = max(0, min(r.bottom - r.top, (mon.bottom - mon.top) // 4))
    r = window_rect(h)
    w = r.right - r.left
    if w <= 0:
        return
    want = (mon.right - w, mon.top, mon.right, mon.bottom - tb_h)
    if (r.left, r.top, r.right, r.bottom) != want:
        SetWindowPos(h, None, want[0], want[1], w, want[3] - want[1], SWP_NOACTIVATE | 0x4)   # 0x4 = SWP_NOZORDER
        log('notifications panel moved back to', want)


def restore_taskbar():
    """Bring the Windows taskbar back, even if the dock was force-closed."""
    for h in TaskbarControl.windows():
        ShowWindow(h, SW_SHOWNA)
    try:
        restore_shell_panels()
    except Exception:
        pass
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            cfg = json.load(f)
    except Exception:
        cfg = None
    if isinstance(cfg, dict):
        orig = cfg.pop('_orig_taskbar_state', None)
        if orig is not None:
            TaskbarControl.set_state(orig)
            save_config(cfg)
    print('Windows taskbar restored.')


def stop_running(handover):
    h = FindWindowW(CLS_MAIN, None)
    if not h:
        return False
    pid = window_pid(h)
    # wait for the process itself, not just its window: a dock inside a dialog's own message loop (the Open dialog)
    # can lose its window and still run, keeping its other windows on screen
    hp = OpenProcess(0x00100000 | 0x0001, False, pid) if pid and pid != MY_PID else None   # SYNCHRONIZE|TERMINATE
    PostMessageW(h, WM_APP_HANDOVER if handover else WM_CLOSE, 0, 0)
    if hp:
        if WaitForSingleObject(hp, 5000) != 0:   # not WAIT_OBJECT_0: still running after 5 s
            kernel32.TerminateProcess(HANDLE(hp), 1)
            WaitForSingleObject(hp, 2000)
            log('the running dock (pid %d) did not quit in 5 s; ended it' % pid)
        CloseHandle(hp)
        return True
    for _ in range(100):
        time.sleep(0.05)
        if not FindWindowW(CLS_MAIN, None):
            break
    return True


def dump():
    mon, scale = primary_monitor()
    print('GlassDock', VERSION, '| python', sys.version.split()[0])
    print('monitor', (mon.left, mon.top, mon.right, mon.bottom), 'scale', scale)
    print('taskbar autohide state', TaskbarControl.state())
    cfg = load_config()
    print('\npins:')
    dock_like = type('X', (), {})()
    for p in cfg['pins']:
        aumid = p.get('aumid') or ''
        exe = KNOWN_EXE.get(aumid.lower()) or (parsing_property('shell:AppsFolder\\' + aumid, PKEY_Link_TargetParsingPath)
                                               if aumid else '')
        icon = shell_image('shell:AppsFolder\\' + aumid, 64) if aumid else shell_image(p.get('path', ''), 64)
        print('  %-22s aumid=%-45s exe=%s icon=%s' % (p.get('name'), aumid, exe, (icon.w, icon.h) if icon else None))
    print('\ntask windows:')
    for h in task_windows(set()):
        wi = WinInfo(h)
        print('  %-8x %-26s aumid=%-42s exe=%s | %s' % (h, wi.cls[:26], wi.aumid[:42], os.path.basename(wi.exe),
                                                        window_text(h)[:40]))
    si = SysInfo()
    si.poll_all()
    print('\nnetwork', si.net, repr(si.ssid), 'signal', si.signal, 'internet', si.internet)
    print('volume', si.volume, 'muted', si.muted)
    print('battery', si.battery)
    print('clock', si.time_s, '|', si.date_s, '|', si.long_date)
    print('windows taskbar pins', [p.get('name') for p in windows_taskbar_pins()])


def main():
    args = sys.argv[1:]
    if SetProcessDpiAwarenessContext:
        SetProcessDpiAwarenessContext(c_void_p(-4))   # per-monitor v2
    CoInitializeEx(None, 2)
    gdip_start()
    if '--dump' in args:
        dump()
        return
    if '--state' in args:
        print_state()
        return
    if '--quit' in args:
        if not stop_running(handover=False):
            print('GlassDock is not running.')
        return
    if '--restore' in args:
        stop_running(handover=False)
        restore_taskbar()
        return
    stop_running(handover=True)
    cfg = load_config()
    dock = None
    try:
        dock = Dock(cfg)
        dock.run()
    except Exception:
        log('fatal:', traceback.format_exc())
        if dock:
            dock.emergency_restore()
        else:
            for h in TaskbarControl.windows():
                ShowWindow(h, SW_SHOWNA)
        MessageBoxW(None, 'GlassDock stopped because of an error. Your Windows taskbar is back.\n\nDetails: '
                    + LOG_PATH, 'GlassDock', 0x10)


if __name__ == '__main__':
    main()
