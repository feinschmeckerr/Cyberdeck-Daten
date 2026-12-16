"""Kleiner MVT-Decoder (nur lesen) und Hilfen für MBTiles."""
import gzip, math, sqlite3


def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]; i += 1
        r |= (c & 0x7F) << s; s += 7
        if c < 0x80:
            return r, i


def _felder(b):
    i, n = 0, len(b)
    while i < n:
        k, i = _varint(b, i)
        nr, wt = k >> 3, k & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            l, i = _varint(b, i); v = b[i:i + l]; i += l
        elif wt == 5:
            v = b[i:i + 4]; i += 4
        elif wt == 1:
            v = b[i:i + 8]; i += 8
        else:
            raise ValueError(wt)
        yield nr, wt, v


def _packed(b):
    aus, i = [], 0
    while i < len(b):
        v, i = _varint(b, i); aus.append(v)
    return aus


def _zz(n):
    return (n >> 1) ^ -(n & 1)


def _wert(b):
    import struct
    for nr, wt, v in _felder(b):
        if nr == 1: return v.decode()
        if nr == 2: return struct.unpack('<f', v)[0]
        if nr == 3: return struct.unpack('<d', v)[0]
        if nr in (4, 5): return v
        if nr == 6: return _zz(v)
        if nr == 7: return bool(v)


def _geom(befehle, typ):
    x = y = 0; teile = []; akt = []; i = 0
    while i < len(befehle):
        c = befehle[i]; i += 1
        cmd, anz = c & 7, c >> 3
        if cmd == 1:
            for _ in range(anz):
                if akt: teile.append(akt)
                x += _zz(befehle[i]); y += _zz(befehle[i + 1]); i += 2
                akt = [(x, y)]
        elif cmd == 2:
            for _ in range(anz):
                x += _zz(befehle[i]); y += _zz(befehle[i + 1]); i += 2
                akt.append((x, y))
        elif cmd == 7:
            if akt: akt.append(akt[0])
    if akt: teile.append(akt)
    return teile


def dekodieren(daten):
    if daten[:2] == b'\x1f\x8b':
        daten = gzip.decompress(daten)
    ebenen = {}
    for nr, wt, v in _felder(daten):
        if nr != 3: continue
        name = None; schl = []; werte = []; obj = []; extent = 4096
        for n2, w2, v2 in _felder(v):
            if n2 == 1: name = v2.decode()
            elif n2 == 3: schl.append(v2.decode())
            elif n2 == 4: werte.append(_wert(v2))
            elif n2 == 5: extent = v2
            elif n2 == 2: obj.append(v2)
        merk = []
        for o in obj:
            tags = []; typ = 0; geo = []
            for n3, w3, v3 in _felder(o):
                if n3 == 2: tags = _packed(v3)
                elif n3 == 3: typ = v3
                elif n3 == 4: geo = _packed(v3)
            props = {schl[tags[k]]: werte[tags[k + 1]] for k in range(0, len(tags), 2)}
            merk.append({'typ': typ, 'props': props, 'geo': _geom(geo, typ)})
        ebenen[name] = {'extent': extent, 'merkmale': merk}
    return ebenen


def kachel_xy(lon, lat, z):
    n = 1 << z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def kachel_lonlat(x, y, z):
    n = 1 << z
    lon = x / n * 360 - 180
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


def lesen(pfad, z, x, y):
    db = sqlite3.connect(f'file:{pfad}?mode=ro', uri=True)
    r = db.execute('select tile_data from tiles where zoom_level=? and tile_column=? and tile_row=?',
                   (z, x, (1 << z) - 1 - y)).fetchone()
    db.close()
    return dekodieren(r[0]) if r else None


def nach_lonlat(px, py, z, tx, ty, extent=4096):
    return kachel_lonlat(tx + px / extent, ty + py / extent, z)
