r"""Starting, taking over, quitting, being killed, crashing: does the Windows taskbar always come back, and is there only
ever one dock? No mouse needed; about a minute.

    python -u dev\lifecycle_test.py [GlassDock.exe]

It leaves the Rust dock running. The docks are started through Explorer, so they outlive this script.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import versions_test as v

k = ctypes.WinDLL('kernel32', use_last_error=True)
k.OpenProcess.restype = wt.HANDLE
k.CreateRemoteThread.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.c_void_p]
k.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
RUST = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'GlassDock.exe'))
PYTHON = os.path.abspath(os.path.join(ROOT, 'Start GlassDock.pyw'))
done = []


class AppBarData(ctypes.Structure):
    _fields_ = [('cbSize', wt.DWORD), ('hWnd', wt.HWND), ('msg', wt.UINT), ('edge', wt.UINT), ('rc', wt.RECT), ('lParam', wt.LPARAM)]


def autohide_state():
    d = AppBarData(ctypes.sizeof(AppBarData))
    ctypes.windll.shell32.SHAppBarMessage.restype = ctypes.c_size_t
    return ctypes.windll.shell32.SHAppBarMessage(4, ctypes.byref(d))


def taskbar():
    return bool(v.u.IsWindowVisible(v.u.FindWindowW('Shell_TrayWnd', None)))


def pid_of(h):
    p = wt.DWORD()
    v.u.GetWindowThreadProcessId(wt.HWND(h), ctypes.byref(p))
    return p.value


def docks():
    return [(h, pid_of(h)) for h in v.all_windows('GlassDockMain')]


def version():
    return 'Rust' if 'Rust' in v.State().text.splitlines()[0] else 'Python'


def start(path):
    """Start it the way a double-click does, and wait for it; returns how long the Windows taskbar was seen meanwhile."""
    old, seen = {p for _, p in docks()}, 0
    os.startfile(path)
    end = time.time() + 12
    while time.time() < end:
        seen += taskbar()
        now = docks()
        if len(now) == 1 and now[0][1] not in old and v.u.IsWindowVisible(now[0][0]):
            break
        time.sleep(0.01)
    time.sleep(1.2)
    return seen


def check(name, ok, detail=''):
    done.append(bool(ok))
    print('%s %-72s %s' % ('PASS' if ok else 'FAIL', name, '' if ok else detail), flush=True)


def gone():
    return v.wait_for(lambda: not docks() and not v.all_windows('GlassDockBody') and not v.all_windows('GlassDockPanel'), 7)


def original():
    """The taskbar's own auto-hide setting from before the dock hid it."""
    with open(os.path.join(v.APPDIR, 'config.json'), encoding='utf-8') as f:
        return json.load(f).get('_orig_taskbar_state')


want = original()
print('the Windows taskbar\'s own setting: %s' % want)
start(RUST)
check('the Rust dock starts', len(docks()) == 1 and version() == 'Rust', str(docks()))
seen = start(RUST)
check('starting it again: one dock, the taskbar never shows', len(docks()) == 1 and not seen and not taskbar(), '%s, seen %d' % (docks(), seen))
seen = start(PYTHON)
check('the Python dock takes over from it, the taskbar never shows', len(docks()) == 1 and version() == 'Python' and not seen,
      '%s, seen %d' % (docks(), seen))
seen = start(RUST)
check('the Rust dock takes over from Python, the taskbar never shows', len(docks()) == 1 and version() == 'Rust' and not seen,
      '%s, seen %d' % (docks(), seen))
check('  ...the taskbar\'s own setting is still remembered', original() == want, str(original()))

subprocess.run([RUST, '--quit'])
check('--quit: the dock is gone, all its windows too', gone(), str(docks()))
check('  ...the Windows taskbar is back, with its own setting', v.wait_for(taskbar, 2) and autohide_state() == want,
      'visible %s, state %s' % (taskbar(), autohide_state()))
check('  ...nothing left to put back in the settings', original() is None, str(original()))
out = subprocess.run([RUST, '--quit'], capture_output=True, text=True).stdout.strip()
check('--quit without a dock says so', 'not running' in out, out)

start(RUST)
check('start again: the taskbar hides', not taskbar() and version() == 'Rust')
h = k.OpenProcess(0x1F0FFF, False, docks()[0][1])
k.TerminateProcess(wt.HANDLE(h), 1)
gone()
time.sleep(0.3)
print('     (killed: taskbar visible %s, state %s)' % (taskbar(), autohide_state()))
subprocess.run([RUST, '--restore'])
check('killed from outside, then --restore: the taskbar is back', taskbar() and autohide_state() == want,
      'visible %s, state %s' % (taskbar(), autohide_state()))

# a crash inside Windows' code: a thread that runs at address 16 of the dock's own process
start(RUST)
old = docks()[0][1]
size = os.path.getsize(v.LOG)
h = k.OpenProcess(0x1F0FFF, False, old)
k.CreateRemoteThread(wt.HANDLE(h), None, 0, ctypes.c_void_p(16), None, 0, None)
gone()
time.sleep(0.5)
with open(v.LOG, encoding='utf-8') as f:
    f.seek(size)
    new = f.read()
check('a crash soon after the start: noted in the log', 'crashed: 0xc0000005' in new, new)
check('  ...the taskbar is back, no endless restarting', taskbar() and autohide_state() == want and not docks(),
      'visible %s, state %s, %s' % (taskbar(), autohide_state(), docks()))
start(RUST)
check('and it starts normally again', len(docks()) == 1 and not taskbar() and version() == 'Rust')
print('\n%d of %d checks passed' % (sum(done), len(done)))
