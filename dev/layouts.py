"""Decode the desktop's saved icon layouts (HKCU\\...\\Shell\\Bags\\1\\Desktop\\IconLayouts)."""
import json, re, struct, sys, winreg

HDR = bytes.fromhex('020001000000000000000000')


def load(blob=None):
    if blob is None:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\Shell\Bags\1\Desktop')
        blob = winreg.QueryValueEx(k, 'IconLayouts')[0]
    count = struct.unpack_from('<I', blob, 24)[0]
    # item names, in index order: each entry is a UTF-16 string
    names = []
    o = 32
    for _ in range(count):
        nchars = struct.unpack_from('<H', blob, o)[0]
        raw = blob[o + 8:o + 8 + nchars * 2]
        names.append(raw.decode('utf-16-le', 'ignore').split('\x00')[0])
        o += 8 + nchars * 2
    blocks = []
    p = 0
    while True:
        p = blob.find(HDR, p)
        if p < 0:
            break
        cols, rows, flag, n = struct.unpack_from('<IIII', blob, p + 12)
        recs = []
        q = p + 32
        for _ in range(n if n < 1000 else 0):
            x, y, idx = struct.unpack_from('<ffH', blob, q)
            recs.append((idx, x, y))
            q += 10
        blocks.append({'cols': cols, 'rows': rows, 'n': n, 'recs': recs})
        p += 12
    return names, blocks


SPECIAL = {'::{645FF040-5081-101B-9F08-00AA002F954E}': 'Recycle Bin',
           '::{5399E694-6CE5-4D6C-8FCE-1D8870FDCBA0}': 'Control Panel'}


def display_name(stored):
    n = stored.split('>')[0].strip()
    n = SPECIAL.get(n, n)
    return n[:-4] if n.lower().endswith('.lnk') else n


def grid_table(names, block):
    """{display name: (col, row)} for one stored layout."""
    return {display_name(names[i]): (int(x), int(y)) for i, x, y in block['recs'] if i < len(names)}


if __name__ == '__main__':
    names, blocks = load()
    print('%d items' % len(names))
    live = {d['name']: (d['x'], d['y']) for d in json.load(open(sys.argv[1], encoding='utf-8'))}
    for b in blocks:
        if not b['recs']:
            continue
        tab = grid_table(names, b)
        hits = sum(1 for n, (c, r) in tab.items() if live.get(n) == (26 + 136 * c, 2 + 182 * r))
        known = sum(1 for n in tab if n in live)
        print('layout %dx%d: names found %d/%d, same position as now: %d' % (b['cols'], b['rows'], known, len(tab), hits))
