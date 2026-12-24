r"""Touchpad taps, holds and slides of the Rust dock, with made-up fingers instead of real ones (everything after reading the
touchpad itself is the real thing). About half a minute; no mouse needed. It starts the dock with debugging on, uses corner
actions of its own, and puts your settings back.

    python -u dev\touchpad_test.py [GlassDock.exe]
"""
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import versions_test as v

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
EXE = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'GlassDock.exe'))
CONFIG = os.path.join(v.APPDIR, 'config.json')
WM_APP_FINGER = 0x8006
done = []


def check(name, ok, detail=''):
    done.append(bool(ok))
    print('%s %-74s %s' % ('PASS' if ok else 'FAIL', name, '' if ok else detail), flush=True)


def finger(x, y, how=1):
    v.u.PostMessageW(v.dock_window(), WM_APP_FINGER, how, int(y * 30000) << 16 | int(x * 30000))


def lift():
    finger(0, 0, 0)


def tap(x, y, seconds=0.06, how=1):
    finger(x, y, how)
    time.sleep(seconds)
    finger(x, y, how)
    lift()


def slide(points, steps=40, seconds=0.5):
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        for i in range(steps + 1):
            finger(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            time.sleep(seconds / steps)


class Log:
    def __init__(self):
        self.at = os.path.getsize(v.LOG)

    def new(self):
        with open(v.LOG, encoding='utf-8') as f:
            f.seek(self.at)
            return [l.split(' ', 2)[2] for l in f.read().splitlines() if 'touchpad' in l]


def settings(**changes):
    with open(CONFIG, encoding='utf-8') as f:
        c = json.load(f)
    c.update(changes)
    with open(CONFIG, 'w', encoding='utf-8') as f:
        json.dump(c, f, indent=2)
    time.sleep(2.6)            # the dock reads it within two seconds


def muted():
    return v.State().volume[1] == 'True'


def volume():
    return float(v.State().volume[0])


def brightness():
    out = subprocess.run(['powershell', '-NoProfile', '-Command',
                          '(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness'],
                         capture_output=True, text=True).stdout.strip()
    return int(out) if out else None


backup = os.path.join(v.APPDIR, 'config.before_test.json')
shutil.copy2(CONFIG, backup)
os.environ['GLASSDOCK_DEBUG'] = '1'
subprocess.Popen([EXE], creationflags=0x00000008)
time.sleep(2.5)
vol0, mute0 = volume(), muted()
try:
    settings(touchpad_corners={'top-left': ['glassdock:mute', 'glassdock:nothing-two', 'glassdock:nothing-three'], 'top-right': 'glassdock:nothing-single'},
             touchpad_holds={'bottom-left': 'glassdock:nothing-hold'}, touchpad_double_tap=False, touchpad_edge_swipes=True,
             touchpad_slide_speed='normal', touchpad_slide_reverse=False)
    log = Log()
    before = muted()
    tap(0.05, 0.05)
    time.sleep(0.25)
    check('one tap where more are possible: waits first', muted() == before and not log.new(), str(log.new()))
    check('  ...then runs its action', v.wait_for(lambda: muted() != before, 1.5) and log.new() == ['touchpad top-left tap: mute'], str(log.new()))
    tap(0.05, 0.05)
    v.wait_for(lambda: muted() == before, 1.5)
    log = Log()
    tap(0.05, 0.05)
    time.sleep(0.12)
    tap(0.05, 0.05)
    time.sleep(0.8)
    check('two taps', 'touchpad top-left tap: nothing-two' in log.new(), str(log.new()))
    log = Log()
    for _ in range(3):
        tap(0.05, 0.05)
        time.sleep(0.12)
    check('three taps: at once', v.wait_for(lambda: 'touchpad top-left tap: nothing-three' in log.new(), 0.25), str(log.new()))
    log = Log()
    tap(0.95, 0.05)
    check('a corner with one action: at once', v.wait_for(lambda: 'touchpad top-right tap: nothing-single' in log.new(), 0.25), str(log.new()))

    log = Log()
    tap(0.5, 0.5)
    tap(0.95, 0.05, seconds=0.45)
    tap(0.95, 0.05, how=5)
    finger(0.95, 0.05)
    finger(0.95, 0.05, 3)
    lift()
    slide([(0.95, 0.05), (0.95, 0.30)], steps=6, seconds=0.1)
    lift()
    time.sleep(0.7)
    check('not taps: the middle, too long, a physical click, two fingers, a moving finger', not log.new(), str(log.new()))

    log = Log()
    finger(0.05, 0.95)
    time.sleep(0.45)
    check('press and hold: not before 0.6 s', not log.new(), str(log.new()))
    time.sleep(0.35)
    check('  ...then its action, with the finger still down', log.new() == ['touchpad bottom-left hold: nothing-hold'], str(log.new()))
    lift()
    time.sleep(0.6)
    check('  ...and lifting does nothing more', len(log.new()) == 1, str(log.new()))
    log = Log()
    finger(0.05, 0.95)
    time.sleep(0.2)
    finger(0.05, 0.86)
    time.sleep(0.6)
    lift()
    check('a finger that moves is not a hold', not log.new(), str(log.new()))

    log = Log()
    a = volume()
    slide([(0.05, 0.05), (0.40, 0.06)])
    lift()
    time.sleep(0.5)
    b = volume()
    check('slide right along the top edge: louder', b >= min(1, a + 0.25) and log.new() == ['touchpad top-edge swipe: volume'], '%s -> %s %s' % (a, b, log.new()))
    slide([(0.95, 0.05), (0.60, 0.05)])
    lift()
    time.sleep(0.5)
    check('  ...left: quieter, by as much', abs(volume() - (b - (b - a if b < 1 else 0.42))) < 0.08, '%s -> %s' % (b, volume()))
    log = Log()
    slide([(0.3, 0.05), (0.8, 0.05)], steps=20, seconds=0.2)
    lift()
    check('moving along the edge from outside a corner: nothing', not log.new(), str(log.new()))

    first = brightness()
    if first is None:
        print('     (this screen has no brightness control)')
    else:
        low = first < 50
        path = [(0.05, 0.95), (0.29, 0.95)] if low else [(0.95, 0.95), (0.71, 0.95)]
        slide(path)
        lift()
        time.sleep(1.2)
        second = brightness()
        check('slide along the bottom edge: brightness, also when the first answer comes late', abs(second - first - (30 if low else -30)) <= 4,
              '%s -> %s' % (first, second))
        slide([(1 - x, y) for x, y in path], seconds=0.8)
        lift()
        time.sleep(0.8)
        third = brightness()
        check('  ...and back', abs(third - first) <= 4, '%s -> %s, was %s' % (second, third, first))
        subprocess.run(['powershell', '-NoProfile', '-Command', 'Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | '
                        'Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{Timeout=[uint32]1; Brightness=[byte]%d} | Out-Null' % first])
finally:
    shutil.copy2(backup, CONFIG)
    os.remove(backup)
    time.sleep(2.6)
    if muted() != mute0:
        v.keys(0xAD)
    for _ in range(60):
        d = volume() - vol0
        if abs(d) < 0.011:
            break
        v.keys(0xAE if d > 0 else 0xAF)
        time.sleep(0.15)
os.environ.pop('GLASSDOCK_DEBUG')
os.startfile(EXE)              # without debugging again
time.sleep(2)
print('\n%d of %d checks passed; volume back at %s, was %s' % (sum(done), len(done), volume(), vol0))
