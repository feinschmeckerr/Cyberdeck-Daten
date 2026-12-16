"""Luftbild-Ausschnitt aus dem TrueDOP Berlin (Geoportal Berlin, WMS, dl-de/zero-2.0), achsgleich zu den Tafeln
(Web-Mercator, Mitte lat/lon, halbe Breite in Bodenmetern).
python3 -I luftbild.py <lat> <lon> <halb_m> <px> <aus.jpg> [ebene]   (ebene: truedop_2026 Standard; andere als dienst:ebene, z. B. dop_2025_fruehjahr:dop_2025)
Höflich: ein Abruf je Ort, Zwischenspeicher im Ausgabeordner (gleiches Ziel = kein neuer Abruf)."""
import sys, math, os, urllib.request, urllib.parse

DIENST = 'https://gdi.berlin.de/services/wms/{e}'
R = 6378137.0


def merc(lat, lon):
    return R * math.radians(lon), R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def holen(lat, lon, halb, px, aus, ebene='truedop_2026'):
    if os.path.exists(aus) and os.path.getsize(aus) > 1000:
        return aus
    x, y = merc(lat, lon)
    h = halb / math.cos(math.radians(lat))          # Bodenmeter -> Mercator-Meter
    dienst, _, schicht = ebene.partition(':')          # "dienst:ebene", z. B. dop_2025_fruehjahr:dop_2025; ohne ":" gleich
    schicht = schicht or dienst
    q = {'SERVICE': 'WMS', 'VERSION': '1.3.0', 'REQUEST': 'GetMap', 'LAYERS': schicht, 'STYLES': '',
         'CRS': 'EPSG:3857', 'BBOX': f'{x-h:.2f},{y-h:.2f},{x+h:.2f},{y+h:.2f}', 'WIDTH': px, 'HEIGHT': px,
         'FORMAT': 'image/jpeg'}
    url = DIENST.format(e=dienst) + '?' + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={'User-Agent': 'Navoq-Kartenpruefung/1.0 (Einzelabrufe)'})
    with urllib.request.urlopen(req, timeout=60) as r:
        daten = r.read()
        if not r.headers.get('Content-Type', '').startswith('image/'):
            raise RuntimeError('kein Bild: ' + daten[:300].decode('utf-8', 'replace'))
    os.makedirs(os.path.dirname(os.path.abspath(aus)), exist_ok=True)
    open(aus, 'wb').write(daten)
    return aus


if __name__ == '__main__':
    a = sys.argv
    holen(float(a[1]), float(a[2]), float(a[3]), int(a[4]), a[5], a[6] if len(a) > 6 else 'truedop_2026')
    print(a[5])
