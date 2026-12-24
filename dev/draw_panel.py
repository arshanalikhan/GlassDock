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
sys.argv = ['x']
import glassdock as g
from PIL import Image, ImageDraw

SCALE = 1.75


class Dock:
    scale, keep_awake = SCALE, False


def headphones(connected):
    b = g.BtDevice(b'1' * 16, True)
    b.name, b.cls, b.connected, b.battery = 'x', 0x240404, connected, 85
    return b


def phone():
    b = g.BtDevice(b'2' * 16, False)
    b.name, b.cls = 'x', 0x5a020c
    return b


def draw(theme, which, name, hover=None, typed=None):
    d = Dock()
    d.theme, d.sys, d.usage = g.Theme({'theme': theme}), g.SysInfo(), g.DataUsage()
    d.sys.poll_all()
    d.sys.net, d.sys.ssid, d.sys.mic, d.sys.volume, d.sys.muted, d.sys.battery = 'wifi', d.sys.ssid or 'x', True, 0.56, False, (82, False, False)
    p = object.__new__(g.QuickPanel)
    p.d, p.hwnd, p.surface, p.hover, p.dark, p.bright = d, 0, None, hover, theme == 'dark', None
    p.radio, p.bt_name = {'wifi': True, 'bt': which == 'bt'}, 'Headphones'
    p.x = p.y = 0
    p.w, p.h = int(352 * SCALE), int(486 * SCALE)
    p.brightness = lambda: 70
    p.list = q = g.QuickList(p)
    p.layout()
    if which:
        nets = [g.Nearby((d.sys.ssid if i == 0 else 'net %d' % i).encode(), s, lock, 7, 'saved' if i < 2 else '', i == 0)
                for i, (s, lock) in enumerate(((92, 'password'), (74, 'password'), (66, 'password'), (48, 'open'), (30, 'password')))]
        q.which, q.data = which, dict(q.empty(), on=True, read=True, nets=nets, devices=[headphones(True), phone()])
        q.height = 1000.0
        if typed is not None:
            q.entry, q.caret = {'net': nets[2], 'text': typed, 'visible': False}, True
    p.render()
    w, h, s = p.w, p.h, p.surface
    im = Image.frombuffer('RGBa', (w, h), ctypes.string_at(s.bits, w * h * 4), 'raw', 'BGRa', 0, 1).convert('RGBA')
    # behind the glass: a calm gradient, as dev\backdrop.py shows
    top, end = ((30, 60, 114), (42, 157, 143)) if theme == 'dark' else ((206, 222, 245), (214, 240, 234))
    back = Image.new('RGBA', (w, h))
    for y in range(h):
        k = 0.35 + 0.5 * y / h
        ImageDraw.Draw(back).line((0, y, w, y), tuple(int((a + (b - a) * k) * (0.42 if theme == 'dark' else 1)) for a, b in zip(top, end)) + (255,))
    back.alpha_composite(im)
    mask = Image.new('L', (w * 4, h * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), int(18 * SCALE * 4), fill=255)
    back.putalpha(mask.resize((w, h), Image.LANCZOS))
    back.save(os.path.join(OUT, name))


if __name__ == '__main__':
    g.CoInitializeEx(None, 2)
    g.gdip_start()
    draw('dark', 'wifi', 'wifi_list.png', typed='made up pw')
    draw('dark', 'bt', 'bluetooth_list.png')
    if OUT != os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'docs'):
        draw('light', 'wifi', 'light_wifi.png', hover='list:row:1')
        draw('light', 'bt', 'light_bluetooth.png', hover='list:off:0')
