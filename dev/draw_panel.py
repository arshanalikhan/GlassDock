r"""Draws Quick Settings with its Wi-Fi or Bluetooth list into picture files, without showing anything on screen: for the
README, and to check both themes. Made-up names and devices; the numbers for data used are this PC's.

    python dev\draw_panel.py [folder]        writes wifi_list.png, bluetooth_list.png and light_*.png
"""
import ctypes
import os
import sys

os.environ['GLASSDOCK_DEMO'] = '1'
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.dont_write_bytecode = True
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'docs')
import glassdock as g
from PIL import Image, ImageDraw

SCALE = 1.75


class Dock:
    keep_awake = False


def headphones(connected=True):
    b = g.BtDevice(b'1' * 16, True)
    b.name, b.cls, b.connected, b.battery = 'x', 0x240404, connected, 85
    return b


def phone():
    b = g.BtDevice(b'2' * 16, False)
    b.name, b.cls = 'x', 0x5a020c
    return b


def networks(on=0):
    """Five made-up networks; `on`: the one you're on. (Demo mode gives them their names, in this order.)"""
    seen = [g.Nearby(('net %d' % i).encode(), s, lock, 7, 'saved' if i < 2 else '', i == on)
            for i, (s, lock) in enumerate(((92, 'password'), (84, 'password'), (66, 'password'), (48, 'open'), (30, 'password')))]
    return sorted(seen, key=lambda n: (not n.connected, not n.profile))


def picture(theme='dark', which=None, nets=None, devices=None, wifi='net 0', bluetooth=False, device='', height=None,
            hover=None, typed=None, busy=None, scale=SCALE):
    """Quick Settings as an image with round, see-through corners. which: 'wifi' or 'bt', the open list; height: how far it's
    open (effective pixels, all the way if None); wifi: the network on the tile; device: the headset on the tile; busy: (row
    id, words)."""
    for n in range(5):
        g.shown_net('net %d' % n)                   # the names are handed out in the order they're asked for
    d = Dock()
    d.scale, d.theme, d.sys, d.usage = scale, g.Theme({'theme': theme}), g.SysInfo(), g.DataUsage()
    d.sys.poll_all()
    si, me = d.sys, d.sys.ssid or d.sys.net_name
    rows = d.usage.summary()                        # this PC's numbers, under the made-up name
    d.usage.summary = lambda: [(wifi if r[0] == me else r[0],) + tuple(r[1:]) for r in rows]
    si.net, si.ssid, si.mic, si.volume, si.muted, si.battery = 'wifi', wifi, True, 0.56, False, (82, False, False)
    p = object.__new__(g.QuickPanel)
    p.d, p.hwnd, p.surface, p.hover, p.dark, p.bright = d, 0, None, hover, theme == 'dark', None
    p.radio, p.bt_name = {'wifi': True, 'bt': bluetooth}, device
    p.x = p.y = 0
    p.w, p.h = int(352 * scale), int(486 * scale)
    p.brightness = lambda: 70
    p.list = q = g.QuickList(p)
    p.layout()
    if which:
        q.which, q.data = which, dict(q.empty(), on=True, read=True, nets=nets or networks(), devices=devices or [headphones(), phone()], busy=busy)
        q.height = 1000.0 if height is None else height
        if typed is not None:
            q.entry, q.caret = {'net': next(n for n in q.data['nets'] if not n.profile and n.lock == 'password'), 'text': typed, 'visible': False}, True
    p.render()
    w, h, s = p.w, p.h, p.surface
    im = Image.frombuffer('RGBa', (w, h), ctypes.string_at(s.bits, w * h * 4), 'raw', 'BGRa', 0, 1).convert('RGBA')
    s.free()
    # behind the glass: a calm gradient, as dev\backdrop.py shows
    top, end = ((30, 60, 114), (42, 157, 143)) if theme == 'dark' else ((206, 222, 245), (214, 240, 234))
    back = Image.new('RGBA', (w, h))
    pen = ImageDraw.Draw(back)
    for y in range(h):
        k = 0.35 + 0.5 * y / h
        pen.line((0, y, w, y), tuple(int((a + (b - a) * k) * (0.42 if theme == 'dark' else 1)) for a, b in zip(top, end)) + (255,))
    back.alpha_composite(im)
    mask = Image.new('L', (w * 4, h * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), int(18 * scale * 4), fill=255)
    back.putalpha(mask.resize((w, h), Image.LANCZOS))
    return back


def start():
    g.CoInitializeEx(None, 2)
    g.gdip_start()


if __name__ == '__main__':
    start()
    docs = OUT == os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'docs')
    picture(which='wifi', typed='made up pw').save(os.path.join(OUT, 'wifi_list.png'))
    picture(which='bt', bluetooth=True, device='Headphones').save(os.path.join(OUT, 'bluetooth_list.png'))
    if not docs:
        picture('light', 'wifi', hover='list:row:1').save(os.path.join(OUT, 'light_wifi.png'))
        picture('light', 'bt', bluetooth=True, device='Headphones', hover='list:off:0').save(os.path.join(OUT, 'light_bluetooth.png'))
