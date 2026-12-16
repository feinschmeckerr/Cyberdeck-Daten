"""Tafeln: dunkel, Farben des Stils; Zellen (Ordner, lat, lon, halbe Breite m, Beschriftung) in Zeilen → PNG.
Aufruf als Modul: tafel.tafel(zeilen, aus_png, titel). Zeile = Liste von Zellen (vorher | nachher | …)."""
import sys, math, sqlite3, subprocess, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mvt, base64
# Grundkarte (Geofabrik-Shortbread, Ebene buildings) für die Gebäude; ohne Angabe (Umgebungsvariable NAVOQ_GRUNDKARTE = Pfad der .mbtiles) keine Gebäude
GK = os.environ.get('NAVOQ_GRUNDKARTE', '')
MARK, ASPH, RAND_ = '#D5D9DE', '#4C525A', '#14171B'
KLW = {'motorway': 10, 'trunk': 10, 'primary': 10, 'secondary': 8.5, 'tertiary': 7.5, 'residential': 6, 'unclassified': 6,
       'living_street': 6, 'service': 2.6}
_db = {}


def _kachel(pfad_, z, x, y):
    if pfad_ not in _db:
        _db[pfad_] = sqlite3.connect(f'file:{pfad_}?mode=ro', uri=True)
    r = _db[pfad_].execute('select tile_data from tiles where zoom_level=? and tile_column=? and tile_row=?', (z, x, (1 << z) - 1 - y)).fetchone()
    return mvt.dekodieren(r[0]) if r else {}


def bild_szene(pfad_bild, lat, lon, halb, PX):
    """Luftbild (achsgleich geholt, gleiche Abdeckung) mit Kreis am Knoten und 10-m-Balken."""
    b64 = base64.b64encode(open(pfad_bild, 'rb').read()).decode()
    pxm = PX / (2 * halb)
    return (f'<image href="data:image/jpeg;base64,{b64}" x="0" y="0" width="{PX}" height="{PX}" preserveAspectRatio="none"/>'
            f'<circle cx="{PX/2}" cy="{PX/2}" r="{max(10, 3*pxm):.0f}" fill="none" stroke="#00E5FF" stroke-width="2" stroke-opacity="0.8"/>'
            f'<rect x="6" y="{PX-34}" width="{10*pxm+16:.0f}" height="28" fill="#000" fill-opacity="0.45"/>'
            f'<line x1="10" y1="{PX-14}" x2="{10+10*pxm:.0f}" y2="{PX-14}" stroke="#fff" stroke-width="2"/><text x="14" y="{PX-20}" fill="#fff" font-size="12" font-family="Helvetica">10 m</text>')


def szene(D, lat, lon, halb, PX=450, titel='', mit_rand=True, nummer=False):
    if D.startswith('bild:'):
        return bild_szene(D[5:], lat, lon, halb, PX)
    fx, fy = mvt.kachel_xy(lon, lat, 16)
    E = 1 / (40075016.686 * math.cos(math.radians(lat)) / 65536 / 4096)
    s = PX / (2 * halb * E)
    pxm = s * E
    mx, my = fx * 4096, fy * 4096

    def P(tx, ty, p, ext=4096, z=16):
        f = 4096 / ext * (1 << (16 - z))
        return ((tx * 4096 * (1 << (16 - z)) + p[0] * f - mx) * s + PX / 2, (ty * 4096 * (1 << (16 - z)) + p[1] * f - my) * s + PX / 2)

    def pfad(pts, tx, ty, ext=4096, z=16, zu=False):
        q = [P(tx, ty, p, ext, z) for p in pts]
        if max(a for a, b in q) < -20 or min(a for a, b in q) > PX + 20 or max(b for a, b in q) < -20 or min(b for a, b in q) > PX + 20:
            return 'M0,0'
        return ' '.join(('M' if i == 0 else 'L') + f'{a:.1f},{b:.1f}' for i, (a, b) in enumerate(q)) + (' Z' if zu else '')

    n = int(halb * E / 4096) + 1
    kach = [(x, y) for x in range(int(fx) - n, int(fx) + n + 1) for y in range(int(fy) - n, int(fy) + n + 1)]
    L = {k: [] for k in range(20)}
    for ex, ey in ({(x >> 2, y >> 2) for x, y in kach} if GK and os.path.exists(GK) else ()):
        e = _kachel(GK, 14, ex, ey).get('buildings')
        if e:
            for m in e['merkmale']:
                for ring in m['geo']:
                    L[1].append(f'<path d="{pfad(ring, ex, ey, e["extent"], 14, True)}" fill="#2C3540" stroke="#3E4856" stroke-width="0.6"/>')
    for x, y in kach:
        t = _kachel(D + '/strassenraum.mbtiles', 16, x, y)
        for m in t.get('strassen', {}).get('merkmale', []):
            k = m['props'].get('kind'); br = m['props'].get('bridge'); tu = m['props'].get('tunnel')
            for teil in m['geo']:
                d = pfad(teil, x, y)
                if k in ('footway', 'path', 'cycleway', 'steps', 'pedestrian', 'track', 'bridleway'):
                    L[3 if not br else 7].append(f'<path d="{d}" stroke="#2E3237" stroke-width="{2*pxm:.1f}" fill="none"/>')
                elif k in KLW and not tu and k == 'service':       # Autostraßen: das Band zeichnet die Markierungsebene
                    w = KLW[k] * pxm
                    lay = 7 if br else 4
                    L[lay].append(f'<path d="{d}" stroke="{RAND_}" stroke-width="{w+2:.1f}" fill="none" stroke-linecap="round"/>')
                    L[lay + 1].append(f'<path d="{d}" stroke="{"#2C3137" if k=="service" else ASPH}" stroke-width="{w:.1f}" fill="none" stroke-linecap="round"/>')
                elif k == 'tram':
                    L[16].append(f'<path d="{d}" stroke="#6E6474" stroke-width="1.2" fill="none"/>')
        for m in t.get('markierungen', {}).get('merkmale', []):
            k = m['props'].get('kind')
            bau = m['props'].get('bau')
            for teil in m['geo']:
                if k == 'fahrbahn':
                    b = float(m['props'].get('b', 6)); d = pfad(teil, x, y)
                    L[9].append(f'<path d="{d}" stroke="{RAND_}" stroke-width="{b*pxm+2:.1f}" fill="none"/>')
                    L[11].append(f'<path d="{d}" stroke="{ASPH}" stroke-width="{b*pxm:.1f}" fill="none"/>')
                elif k == 'platz':
                    L[10].append(f'<path d="{pfad(teil, x, y, zu=True)}" fill="{ASPH}"/>')
                elif k == 'radstreifen':
                    L[12].append(f'<path d="{pfad(teil, x, y, zu=True)}" fill="#2F6B45" fill-opacity="0.75"/>')
                elif k == 'pfeil-flaeche':
                    L[13].append(f'<path d="{pfad(teil, x, y, zu=True)}" fill="{MARK}" fill-opacity="0.85"/>')
                elif k == 'pfeil' and m['props'].get('fl'):
                    pass                                   # neuer Stil: die Fläche zeichnet den Pfeil
                elif k == 'sperr':                         # Sperrfläche (Z 298): Rand 0,12 m
                    L[13].append(f'<path d="{pfad(teil, x, y, zu=True)}" stroke="{MARK}" stroke-opacity="0.85" stroke-width="{max(1, 0.12 * pxm):.1f}" fill="none"/>')
                elif k == 'sperr-strich':                  # Schrägstriche 0,5 m
                    L[13].append(f'<path d="{pfad(teil, x, y)}" stroke="{MARK}" stroke-opacity="0.85" stroke-width="{max(1, 0.5 * pxm):.1f}" fill="none"/>')
                else:
                    w = {'halt': 0.5, 'rad': 0.25, 'pfeil': 0.3}.get(k, 0.15) * pxm
                    da = f' stroke-dasharray="{3*pxm:.1f},{6*pxm:.1f}"' if k in ('leit', 'mitte') else ''
                    if k == 'rad' and m['props'].get('unterbr'):          # G10: Breitstrich unterbrochen 0,5 m / 0,5 m
                        da = f' stroke-dasharray="{0.5*pxm:.1f},{0.5*pxm:.1f}"'
                    L[13].append(f'<path d="{pfad(teil, x, y)}" stroke="{MARK}" stroke-opacity="0.85" stroke-width="{max(1, w):.1f}" fill="none"{da}/>')
        for m in t.get('inseln', {}).get('merkmale', []):
            for ring in m['geo']:
                L[12].append(f'<path d="{pfad(ring, x, y, zu=True)}" fill="#262A30" stroke="#3a3f47" stroke-width="1"/>')
        for m in t.get('uebergaenge', {}).get('merkmale', []):
            k = m['props'].get('kind')
            for teil in m['geo']:
                d = pfad(teil, x, y)
                if k == 'zebra':
                    L[14].append(f'<path d="{d}" stroke="{MARK}" stroke-width="{4*pxm:.1f}" stroke-dasharray="{0.5*pxm:.1f},{0.5*pxm:.1f}" fill="none"/>')
                elif k == 'querung':
                    L[14].append(f'<path d="{d}" stroke="{MARK}" stroke-width="{4*pxm:.1f}" stroke-opacity="0.08" fill="none"/>')
                else:
                    L[14].append(f'<path d="{d}" stroke="{MARK}" stroke-width="{4*pxm:.1f}" stroke-opacity="0.25" fill="none"/>')
        if mit_rand and os.path.exists(D + '/strassenrand.mbtiles'):
            for m in _kachel(D + '/strassenrand.mbtiles', 16, x, y).get('rand', {}).get('merkmale', []):
                c = {'halten': '#F05252', 'parken': '#F98A3C', 'laden': '#7090FF'}.get(m['props'].get('kind'), '#F05252')
                for teil in m['geo']:
                    L[15].append(f'<path d="{pfad(teil, x, y)}" stroke="{c}" stroke-width="3" fill="none"/>')
    L[19].append(f'<circle cx="{PX/2}" cy="{PX/2}" r="{max(10, 3*pxm):.0f}" fill="none" stroke="#00E5FF" stroke-width="2" stroke-opacity="0.7"/>')
    L[19].append(f'<line x1="10" y1="{PX-14}" x2="{10+10*pxm:.0f}" y2="{PX-14}" stroke="#fff" stroke-width="2"/><text x="14" y="{PX-20}" fill="#fff" font-size="12" font-family="Helvetica">10 m</text>')
    inner = f'<rect width="{PX}" height="{PX}" fill="#171B21"/>' + ''.join(''.join(L[k]) for k in sorted(L))
    return inner


def tafel(zeilen, aus_png, titel='', PX=450):
    """zeilen: [[(ordner, lat, lon, halb_m, beschriftung), …], …]"""
    spalten = max(len(z) for z in zeilen)
    kopf = 34 if titel else 0
    br, ho = spalten * (PX + 6), len(zeilen) * (PX + 28) + kopf
    
    br0, ho0 = br, ho
    N = max(br, ho)
    ox, oy = (N - br0) / 2, (N - ho0) / 2
    teile = [f'<rect width="{N}" height="{N}" fill="#0C0E11"/>', f'<g transform="translate({ox},{oy})">']
    if titel:
        teile.append(f'<text x="8" y="22" fill="#fff" font-family="Helvetica" font-size="18">{titel}</text>')
    for j, zeile in enumerate(zeilen):
        for i, (D, lat, lon, halb, text) in enumerate(zeile):
            x0, y0 = i * (PX + 6), kopf + j * (PX + 28)
            teile.append(f'<text x="{x0+6}" y="{y0+18}" fill="#cfd6df" font-family="Helvetica" font-size="15">{text}</text>')
            teile.append(f'<g transform="translate({x0},{y0+24})"><svg width="{PX}" height="{PX}" viewBox="0 0 {PX} {PX}">'
                         f'{szene(D, lat, lon, halb, PX)}</svg></g>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{N}" height="{N}" viewBox="0 0 {N} {N}">' + ''.join(teile) + '</g></svg>'
    pfad_svg = aus_png[:-4] + '.svg'
    open(pfad_svg, 'w').write(svg)
    ordner = os.path.dirname(os.path.abspath(aus_png))
    subprocess.run(['qlmanage', '-t', '-s', str(N), '-o', ordner, pfad_svg], capture_output=True)
    os.replace(pfad_svg + '.png', aus_png)
    subprocess.run(['sips', '--cropToHeightWidth', str(ho0), str(br0), aus_png], capture_output=True)
    os.remove(pfad_svg)
    return aus_png
