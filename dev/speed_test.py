"""Internet speed readout on the dock: it reports a speed, keeps the dock's width steady while the numbers change,
opens the quick settings panel when clicked (like the other status icons), and turns off and on from the settings
file. Uses the mouse for a moment and edits config.json (restored at the end). About 25 seconds.

    python -u dev\\speed_test.py
"""
import json, os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regression_test as rt   # noqa: E402  (its helpers; importing runs nothing)

u = rt.u
CONFIG = os.path.join(rt.APPDIR, 'config.json')


def dock():
    """(speed values or None, dock body width) from --state."""
    out = subprocess.run([sys.executable, rt.DOCK, '--state'], capture_output=True, text=True).stdout
    m = re.search(r'speed: down=(\d+) up=(\d+) bytes/s, shown as "([^"]*)" / "([^"]*)"', out)
    w = re.search(r'dock (\d+)x\d+ at', out)
    return (m.groups() if m else None), int(w.group(1))


def set_option(key, value):
    with open(CONFIG, encoding='utf-8') as f:
        cfg = json.load(f)
    cfg[key] = value
    with open(CONFIG + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2)
    os.replace(CONFIG + '.tmp', CONFIG)


def main():
    with open(CONFIG, encoding='utf-8') as f:
        original = json.load(f).get('show_speed', True)
    try:
        if not original:
            set_option('show_speed', True)
            time.sleep(2.5)
        s, w0 = dock()
        rt.check('the dock reports the speed', s and s[2] and s[3], str(s))
        widths, shown = {w0}, set()
        for _ in range(5):
            time.sleep(1.1)
            s, w = dock()
            widths.add(w)
            shown.add(s[2] if s else None)
        rt.check('its width stays the same while the numbers change', len(widths) == 1,
                 'widths %s over values %s' % (sorted(widths), sorted(x for x in shown if x)))

        panel = u.FindWindowW('GlassDockPanel', None)
        rt.click_dock('speed')
        opened = rt.wait_for(lambda: u.IsWindowVisible(panel), 1.5)
        time.sleep(0.3)
        rt.mouse(rt.x_of('sep1'), 1742)              # a divider: closes the panel, does nothing itself
        closed = rt.wait_for(lambda: not u.IsWindowVisible(panel), 1.0)
        rt.check('clicking the speed opens quick settings (and a click outside closes it)', opened and closed,
                 'opened=%s closed=%s' % (bool(opened), bool(closed)))
        u.SetCursorPos(1440, 700)

        set_option('show_speed', False)
        off = rt.wait_for(lambda: dock()[1] < w0, 4, 0.3)
        s_off, w_off = dock()
        rt.check('turned off in the settings: the readout goes and the dock narrows', off and not (s_off and s_off[2]),
                 'width %d -> %d, shown %r' % (w0, w_off, s_off[2] if s_off else None))
        set_option('show_speed', True)
        # (a few px of slack: the clock's text width changes when the minute ticks over)
        on = rt.wait_for(lambda: abs(dock()[1] - w0) <= 8, 4, 0.3)
        rt.check('turned back on: same width as before', on, 'width %d -> %d' % (w0, dock()[1]))
    finally:
        set_option('show_speed', original)
        u.SetCursorPos(1440, 700)
    print('\n%d of %d checks passed' % (sum(ok for _, ok in rt.results), len(rt.results)))


if __name__ == '__main__':
    main()
