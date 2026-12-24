r"""Measures both versions of the dock the same way: how fast they start, the memory they use, and the processor time they
take while you work. Leave the PC alone meanwhile (about a minute and a half each); it leaves the version running that you name last.

    python -u dev\measure.py [python rust]
"""
import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import versions_test as v

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
FILES = {'rust': os.path.join(ROOT, 'GlassDock.exe'), 'python': os.path.join(ROOT, 'Start GlassDock.pyw')}
k, ps = ctypes.WinDLL('kernel32'), ctypes.WinDLL('psapi')
k.OpenProcess.restype = wt.HANDLE
k.QueryProcessCycleTime.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_ulonglong)]
k.GetCurrentProcess.restype = wt.HANDLE


class Memory(ctypes.Structure):
    _fields_ = [('cb', wt.DWORD), ('faults', wt.DWORD)] + [(n, ctypes.c_size_t) for n in (
        'peak_ws', 'ws', 'a', 'b', 'c', 'd', 'pagefile', 'peak_pagefile', 'private', 'private_ws')] + [('shared', ctypes.c_ulonglong)]


ps.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]


def cycles(h):
    c = ctypes.c_ulonglong()
    k.QueryProcessCycleTime(h, ctypes.byref(c))
    return c.value


def cycles_per_ms():
    me, t = k.GetCurrentProcess(), time.perf_counter()
    c = cycles(me)
    while time.perf_counter() - t < 0.4:
        pass
    return (cycles(me) - c) / ((time.perf_counter() - t) * 1000)


def docks():
    out = []
    for h in v.all_windows('GlassDockMain'):
        p = wt.DWORD()
        v.u.GetWindowThreadProcessId(wt.HWND(h), ctypes.byref(p))
        out.append((h, p.value))
    return out


def stop():
    subprocess.run([FILES['rust'], '--quit'], stdout=subprocess.DEVNULL)
    v.wait_for(lambda: not docks(), 8)
    time.sleep(1)


def measure(name, hz):
    os.environ.pop('PYTHONDONTWRITEBYTECODE', None)          # Python may keep its compiled copy, as in daily use
    starts = []
    for _ in range(3):
        stop()
        t = time.perf_counter()
        os.startfile(FILES[name])
        while not any(v.u.IsWindowVisible(h) for h, _ in docks()):
            time.sleep(0.002)
        starts.append((time.perf_counter() - t) * 1000)
        time.sleep(1)
    began = time.time()
    h = k.OpenProcess(0x1400, False, docks()[0][1])

    def cpu(seconds):
        a, t = cycles(h), time.perf_counter()
        time.sleep(seconds)
        return (cycles(h) - a) / hz / (time.perf_counter() - t)
    v.rest()
    time.sleep(38 - (time.time() - began))                   # reading Windows' data usage history is done by then
    m0 = Memory(ctypes.sizeof(Memory))
    ps.GetProcessMemoryInfo(h, ctypes.byref(m0), m0.cb)
    away = cpu(20)
    s = v.State()
    v.raise_dock(s.x - 40)                                   # beside the dock's buttons: it stays up, nothing is hovered
    time.sleep(1.5)
    up = cpu(12)
    v.rest()
    mb = 1048576.0
    print('%-7s starts in %4.0f ms | memory in Task Manager %5.1f MB, private %5.1f MB | processor: %5.2f ms a second out of '
          'sight, %5.2f ms on screen' % (name, sorted(starts)[1], m0.private_ws / mb, m0.private / mb, away, up), flush=True)


if __name__ == '__main__':
    v.wait_until_idle()
    rate = cycles_per_ms()
    names = sys.argv[1:] or ['python', 'rust']
    try:
        for which in names:
            for attempt in range(3):
                v._mouse = None
                try:
                    measure(which, rate)
                    break
                except v.UserIsHere:
                    print('(you used the mouse: measuring that again)', flush=True)
                    v.wait_until_idle()
    finally:
        if not docks():
            os.startfile(FILES[names[-1]])
