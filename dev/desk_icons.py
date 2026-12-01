"""Read (or set) desktop icon positions straight from Explorer's desktop list view.

    python desk_icons.py save <file.json>      save every icon's name and position
    python desk_icons.py load <file.json>      move icons to the positions in the file
"""
import ctypes, ctypes.wintypes as wt, json, sys

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
user32.FindWindowExW.restype = wt.HWND
user32.FindWindowExW.argtypes = [wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.VirtualAllocEx.restype = ctypes.c_void_p
kernel32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD, wt.DWORD]
kernel32.VirtualFreeEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
kernel32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
kernel32.WriteProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]


def desktop_listview():
    progman = user32.FindWindowExW(None, None, 'Progman', None)
    dv = user32.FindWindowExW(progman, None, 'SHELLDLL_DefView', None)
    if not dv:
        w = None
        while True:
            w = user32.FindWindowExW(None, w, 'WorkerW', None)
            if not w:
                break
            dv = user32.FindWindowExW(w, None, 'SHELLDLL_DefView', None)
            if dv:
                break
    return user32.FindWindowExW(dv, None, 'SysListView32', None)


lv = desktop_listview()
pid = wt.DWORD()
user32.GetWindowThreadProcessId(lv, ctypes.byref(pid))
hp = kernel32.OpenProcess(0x0008 | 0x0010 | 0x0020 | 0x0400, False, pid.value)
remote = kernel32.VirtualAllocEx(hp, None, 4096, 0x1000, 0x04)


def read(addr, size):
    buf = ctypes.create_string_buffer(size)
    kernel32.ReadProcessMemory(hp, addr, buf, size, None)
    return buf.raw


def write(addr, data):
    kernel32.WriteProcessMemory(hp, addr, data, len(data), None)


def items():
    out = []
    n = user32.SendMessageW(lv, 0x1004, 0, 0)            # LVM_GETITEMCOUNT
    for i in range(n):
        user32.SendMessageW(lv, 0x1010, i, remote)       # LVM_GETITEMPOSITION
        pt = wt.POINT.from_buffer_copy(read(remote, 8))
        x, y = pt.x, pt.y
        # LVITEMW: mask, iItem, iSubItem, state, stateMask, (pad), pszText @24, cchTextMax @32
        lvi = bytearray(88)
        lvi[0:4] = (1).to_bytes(4, 'little')               # LVIF_TEXT
        lvi[4:8] = i.to_bytes(4, 'little')
        lvi[24:32] = (remote + 1024).to_bytes(8, 'little')
        lvi[32:36] = (500).to_bytes(4, 'little')
        write(remote + 256, bytes(lvi))
        user32.SendMessageW(lv, 0x1073, i, remote + 256)  # LVM_GETITEMTEXTW
        name = read(remote + 1024, 1000).decode('utf-16-le').split('\x00')[0]
        out.append({'name': name, 'x': x, 'y': y})
    return out


if __name__ == '__main__':
    cmd, path = sys.argv[1], sys.argv[2]
    if cmd == 'save':
        data = items()
        json.dump(data, open(path, 'w', encoding='utf-8'), indent=1)
        print('saved %d icon positions' % len(data))
    elif cmd == 'load':
        want = {d['name']: (d['x'], d['y']) for d in json.load(open(path, encoding='utf-8'))}
        moved = 0
        for i, it in enumerate(items()):
            if it['name'] in want and (it['x'], it['y']) != want[it['name']]:
                x, y = want[it['name']]
                user32.SendMessageW(lv, 0x100F, i, (y << 16) | (x & 0xFFFF))   # LVM_SETITEMPOSITION
                moved += 1
        print('moved %d icons' % moved)
    kernel32.VirtualFreeEx(hp, remote, 0, 0x8000)
