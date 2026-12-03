"""Admin-window checks with Task Manager (it runs as admin). Windows drops script input while an admin window is in
front (UIPI), so this only clicks the dock while a normal window is in front; Task Manager is minimized by posting
SC_MINIMIZE, the same message the dock uses.

    python -u dev\\admin_app_test.py

Restores from the dock, closes from the preview's x, and checks that the dock's own messages get through.
"""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regression_test as rt   # noqa: E402  (reuses its helpers; importing runs nothing when __name__ differs)

u = rt.u


def tm_window():
    return u.FindWindowW('TaskManagerWindow', None)


subprocess.Popen(['cmd', '/c', 'start', '', 'taskmgr.exe'])
tm = rt.wait_for(tm_window, 8)
time.sleep(2.0)
rt.check('Task Manager opened', tm, rt.desc(tm) if tm else '')
if not tm:
    sys.exit(1)

u.PostMessageW(tm, 0x112, 0xF020, 0)          # SC_MINIMIZE, as the dock sends it
rt.check('SC_MINIMIZE reaches the admin window', rt.wait_for(lambda: u.IsIconic(tm), 2))
time.sleep(0.5)
before = rt.fg()
print('in front now:', rt.desc(before))
_, apps, _ = rt.state()
name = next((k for k, v in apps.items() if tm in v['wins']), None)
rt.check('Task Manager is on the dock', name, str(name))
rt.click_dock(name)
rt.check('click it: Task Manager comes back in front', rt.wait_for(lambda: rt.fg() == tm and not u.IsIconic(tm), 2),
         rt.desc(rt.fg()))
time.sleep(0.5)
u.PostMessageW(tm, 0x112, 0xF020, 0)
rt.wait_for(lambda: u.IsIconic(tm), 2)
time.sleep(0.6)
x = rt.x_of(name)
rt.reveal(x)
u.SetCursorPos(x, 1742); time.sleep(0.1); u.SetCursorPos(x + 1, 1742)
pv = u.FindWindowW('GlassDockPreview', None)
if rt.wait_for(lambda: u.IsWindowVisible(pv), 2):
    l, t, r, b = rt.rect(pv)
    s = 1.75
    rt.mouse(l + 8 * s + 226 * s - 30 * s + 13 * s, t + 8 * s + 3 * s + 12 * s)   # the card's x button
    rt.check('preview x: Task Manager closes', rt.wait_for(lambda: not u.IsWindow(tm), 3))
else:
    rt.check('preview shows on hover', False)
print('\n%d of %d checks passed' % (sum(ok for _, ok in rt.results), len(rt.results)))
