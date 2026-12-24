"""Draws GlassDock.exe's icon, ..\\icon.ico: a glass dock with three apps on it. Needs Pillow. Run it again only to change
the icon: python make_icon.py [preview.png]"""
import os
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 1024                                   # drawn at this size, then scaled down
HERE = os.path.dirname(os.path.abspath(__file__))


def gradient(size, stops, angle=(0.35, 1.0)):
    """A straight gradient between (position, colour) stops, running along `angle`."""
    small = 128
    im = Image.new('RGB', (small, small))
    ax, ay = angle
    for y in range(small):
        for x in range(small):
            t = (x * ax + y * ay) / ((small - 1) * (ax + ay))
            for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
                if p0 <= t <= p1:
                    k = (t - p0) / (p1 - p0)
                    im.putpixel((x, y), tuple(round(a + (b - a) * k) for a, b in zip(c0, c1)))
                    break
    return im.resize((size, size), Image.BICUBIC)


def rounded(box, r):
    m = Image.new('L', (S, S), 0)
    ImageDraw.Draw(m).rounded_rectangle(box, r, fill=255)
    return m


def layer(color, mask):
    im = Image.new('RGBA', (S, S), color + (0,) if len(color) == 3 else color)
    im.putalpha(mask)
    return im


def scaled(mask, k):
    return mask.point(lambda v: round(v * k))


def draw(simple):
    """The icon; `simple` is for 32 pixels and less: a bigger dock and thicker lines."""
    inset, radius = (24, 236) if simple else (48, 226)
    plate = rounded((inset, inset, S - inset, S - inset), radius)
    back = gradient(S, [(0, (24, 32, 92)), (0.45, (52, 92, 224)), (0.8, (104, 172, 255)), (1, (164, 214, 255))]).convert('RGBA')
    # a soft light behind the dock, so the glass has something to blur
    glow = Image.new('L', (S, S), 0)
    ImageDraw.Draw(glow).ellipse((430, 470, 1130, 1170), fill=190)
    back.alpha_composite(layer((196, 120, 255), scaled(glow.filter(ImageFilter.GaussianBlur(130)), 0.85)))

    # the dock
    box = (92, 470, S - 92, 800) if simple else (142, 540, S - 142, 800)
    r = 120 if simple else 96
    bar = rounded(box, r)
    shadow = Image.new('L', (S, S), 0)
    shadow.paste(bar, (0, 26))
    back.alpha_composite(layer((8, 12, 48), scaled(shadow.filter(ImageFilter.GaussianBlur(34)), 0.55)))
    blurred = back.filter(ImageFilter.GaussianBlur(40))
    back.paste(blurred, (0, 0), bar)
    back.alpha_composite(layer((255, 255, 255), scaled(bar, 0.34 if simple else 0.26)))
    x0, y0, x1, y1 = box
    top = ImageChops.multiply(bar, rounded((x0, y0, x1, (y0 + y1) // 2), 30))
    back.alpha_composite(layer((255, 255, 255), scaled(top, 0.12)))
    w = 16 if simple else 9
    rim = ImageChops.subtract(bar, rounded((x0 + w, y0 + w, x1 - w, y1 - w), r - w))
    fade = Image.linear_gradient('L').resize((S, S)).transpose(Image.FLIP_TOP_BOTTOM)
    back.alpha_composite(layer((255, 255, 255), scaled(ImageChops.multiply(rim, fade.point(lambda v: min(255, v + 90))), 0.9)))

    # three apps on it
    size, gap = (188, 62) if simple else (150, 62)
    left = (S - 3 * size - 2 * gap) // 2
    ty = (y0 + y1 - size) // 2
    for i, (a, b) in enumerate((((255, 255, 255), (214, 228, 255)), ((255, 190, 92), (255, 118, 74)), ((116, 240, 190), (32, 190, 150)))):
        x = left + i * (size + gap)
        tile = rounded((x, ty, x + size, ty + size), 52 if simple else 44)
        if not simple:
            sh = Image.new('L', (S, S), 0)
            sh.paste(tile, (0, 12))
            back.alpha_composite(layer((10, 16, 60), scaled(sh.filter(ImageFilter.GaussianBlur(14)), 0.35)))
        face = gradient(S, [(0, a), (1, b)], (0.0, 1.0)).crop((0, 0, S, S)).resize((size, size)).convert('RGBA')
        im = Image.new('RGBA', (S, S))
        im.paste(face, (x, ty))
        im.putalpha(tile)
        back.alpha_composite(im)

    # the plate's edge catches the light too
    edge = ImageChops.subtract(plate, rounded((inset + 8, inset + 8, S - inset - 8, S - inset - 8), radius - 8))
    back.alpha_composite(layer((255, 255, 255), scaled(ImageChops.multiply(edge, fade), 0.45)))
    back.putalpha(plate)
    return back


big, small = draw(False), draw(True)
sizes = [256, 128, 64, 48, 40, 32, 24, 20, 16]
images = [(small if n <= 32 else big).resize((n, n), Image.LANCZOS) for n in sizes]
images[0].save(os.path.join(HERE, '..', 'icon.ico'), sizes=[(n, n) for n in sizes], append_images=images[1:])
if len(sys.argv) > 1:
    sheet = Image.new('RGBA', (1000, 560), (32, 32, 36, 255))
    ImageDraw.Draw(sheet).rectangle((0, 280, 1000, 560), fill=(240, 240, 243, 255))
    for row in (0, 280):
        x = 16
        for im in images:
            sheet.alpha_composite(im, (x, row + 12))
            x += im.width + 16
    sheet.save(sys.argv[1])
