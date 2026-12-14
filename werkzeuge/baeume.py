"""Bäume für die Karte (W58): einzelne Bäume (`natural=tree`, Berlin rund 291 000) und Baumreihen (`natural=tree_row`,
in Abständen zu Bäumen aufgeteilt) als Punkte – Datei `baeume.mbtiles` im Länderpaket. Die App zeichnet daraus ab
Zoom 15 dezente Kronen unter Gebäuden, Straßen und Schrift (Kartenstil, skripte/kartenstil-strassenrand.mjs).

    python3 werkzeuge/baeume.py <rohdaten.osm.pbf> <baeume.mbtiles>

Ebene `baeume` (Zoom 15 und 16; MapLibre dehnt die 16er Kachel bis Zoom 22), je Baum:
  k     Kronendurchmesser in Dezimetern: diameter_crown, sonst aus der Höhe geschätzt (0,6 × height, 3–16 m), sonst
        aus dem Stammumfang (circumference, 0,2 m → 4 m … 2 m → 14 m); fehlt alles: nicht gesetzt (die App nimmt 6 m)
  laub  „n“ für Nadelbäume (leaf_type=needleleaved), sonst nicht gesetzt (Laubbaum oder unbekannt)
  reihe 1: aus einer Baumreihe errechnet (dort fehlen einzelne Bäume)
  v     0, 1 oder 2 aus der OSM-Kennung: einer von drei Kronentönen (die Kacheln tragen keine Kennungen)
Aus Baumreihen entsteht alle REIHE_ABSTAND_M ein Baum, außer wo schon ein einzelner Baum steht (näher als
REIHE_NAH_M). Zoom 15 trägt nur jeden zweiten Baum der Reihen und keinen Baum näher als 4 m am vorigen (Größe).

metadata: fassung 1, json (vector_layers), Zähler. Quelle: OpenStreetMap (ODbL). Nur pyosmium.
"""

import gzip
import json
import math
import sqlite3
import sys
import time
from pathlib import Path

from strassenraum import EXTENT, ebene, kachel_xy, lokal, global_, laengen, meter_je_grad, varint, zickzack

FASSUNG = 1
ZOOMS = (15, 16)
REIHE_ABSTAND_M = 9.0
REIHE_NAH_M = 4.0


def zahl(wert):
    try:
        return float(str(wert).replace(",", ".").split()[0].rstrip("m"))
    except (ValueError, IndexError, TypeError):
        return None


def krone_m(tags):
    """Kronendurchmesser in Metern oder None."""
    d = zahl(tags.get("diameter_crown"))
    if d and 1 <= d <= 30:
        return d
    h = zahl(tags.get("height"))
    if h and 2 <= h <= 50:
        return max(3.0, min(16.0, h * 0.6))
    u = zahl(tags.get("circumference"))
    if u and 0.05 <= u <= 8:
        return max(3.0, min(16.0, 3.0 + u * 5.5))
    return None


def merkmale(tags, reihe=False, kennung=0):
    m = {"v": kennung % 3}
    k = krone_m(tags)
    if k:
        m["k"] = int(round(k * 10))
    if tags.get("leaf_type") == "needleleaved":
        m["laub"] = "n"
    if reihe:
        m["reihe"] = 1
    return m


def lesen(pfad):
    """OSM → ([(merkmale, (lon, lat))], zaehler)."""
    import osmium

    baeume, reihen = [], []
    z = {"baeume": 0, "reihen": 0, "aus_reihen": 0, "reihe_besetzt": 0}

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            if n.tags.get("natural") == "tree" and n.location.valid():
                baeume.append((merkmale(n.tags, kennung=n.id), (n.location.lon, n.location.lat)))

        def way(self, w):
            if w.tags.get("natural") != "tree_row":
                return
            punkte = [(p.lon, p.lat) for p in w.nodes if p.location.valid()]
            if len(punkte) >= 2:
                reihen.append((merkmale(w.tags, reihe=True, kennung=w.id), punkte))

    Leser().apply_file(str(pfad), locations=True, filters=[osmium.filter.KeyFilter("natural")])
    z["baeume"] = len(baeume)
    z["reihen"] = len(reihen)

    # Raster der einzelnen Bäume (Zellen ~REIHE_NAH_M), damit Reihen nicht doppelt pflanzen
    zelle = REIHE_NAH_M / 111320.0
    raster = set()
    for _m, (lon, lat) in baeume:
        raster.add((int(lon / (zelle * 1.6)), int(lat / zelle)))

    def besetzt(lon, lat):
        cx, cy = int(lon / (zelle * 1.6)), int(lat / zelle)
        return any((cx + a, cy + b) in raster for a in (-1, 0, 1) for b in (-1, 0, 1))

    aus = list(baeume)
    for m, punkte in reihen:
        xy, bezug = lokal(punkte)
        s = laengen(xy)
        anzahl = max(1, int(s[-1] // REIHE_ABSTAND_M))
        schritt = s[-1] / anzahl
        for j in range(anzahl + 1):
            wo = j * schritt
            for i in range(len(xy) - 1):
                if s[i] <= wo <= s[i + 1] + 1e-6:
                    t = 0.0 if s[i + 1] - s[i] < 1e-6 else (wo - s[i]) / (s[i + 1] - s[i])
                    p = (xy[i][0] + (xy[i + 1][0] - xy[i][0]) * t, xy[i][1] + (xy[i + 1][1] - xy[i][1]) * t)
                    lon, lat = global_([p], bezug)[0]
                    if besetzt(lon, lat):
                        z["reihe_besetzt"] += 1
                    else:
                        mm = dict(m)
                        mm["_j"] = j
                        mm["v"] = (m["v"] + j) % 3
                        aus.append((mm, (lon, lat)))
                        z["aus_reihen"] += 1
                    break
    return aus, z


def kacheln_bauen(baeume, zoom):
    """→ {(x, y): Kachelbytes}. Zoom 15 dünner: jeder zweite Baum einer Reihe, keine zwei Bäume auf ~4 m."""
    sammlung = {}
    gesehen = set()
    for m, (lon, lat) in baeume:
        if zoom < 16 and m.get("_j", 0) % 2 == 1:
            continue
        kx, ky = kachel_xy(lon, lat, zoom)
        x, y = math.floor(kx), math.floor(ky)
        p = (round((kx - x) * EXTENT), round((ky - y) * EXTENT))
        if zoom < 16:
            # 4 m sind in Zoom 15 etwa 54 Einheiten (Berlin)
            schluessel = (x, y, p[0] // 48, p[1] // 48)
            if schluessel in gesehen:
                continue
            gesehen.add(schluessel)
        tags = {k: v for k, v in m.items() if not k.startswith("_")}
        befehle = varint(9) + varint(zickzack(p[0])) + varint(zickzack(p[1]))
        sammlung.setdefault((x, y), []).append((1, befehle, tags))
    return {ort: ebene("baeume", objekte) for ort, objekte in sammlung.items()}


def schreiben(ziel, baeume, zaehler, quelle):
    ziel = Path(ziel)
    if ziel.exists():
        ziel.unlink()
    db = sqlite3.connect(ziel)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    anzahl = 0
    for zoom in ZOOMS:
        for (x, y), daten in sorted(kacheln_bauen(baeume, zoom).items()):
            db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (zoom, x, (1 << zoom) - 1 - y, gzip.compress(daten, 9, mtime=0)))
            anzahl += 1
    if baeume:
        lons, lats = [p[0] for _m, p in baeume], [p[1] for _m, p in baeume]
        west, ost, sued, nord = min(lons) - 0.002, max(lons) + 0.002, min(lats) - 0.002, max(lats) + 0.002
    else:
        west, sued, ost, nord = 0, 0, 0, 0
    vektor = {"vector_layers": [{"id": "baeume", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1],
                                 "fields": {"k": "Number", "laub": "String", "reihe": "Number", "v": "Number"}}]}
    meta = {"name": "Navoq Bäume", "format": "pbf", "minzoom": str(ZOOMS[0]), "maxzoom": str(ZOOMS[-1]),
            "bounds": f"{west:.5f},{sued:.5f},{ost:.5f},{nord:.5f}", "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
            "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "quelle": Path(quelle).name, "fassung": str(FASSUNG),
            "kennung": "baeume: k Krone in dm, laub n = Nadelbaum, reihe 1 = aus Baumreihe",
            "baeume": str(len(baeume)), "kacheln": str(anzahl), "json": json.dumps(vektor),
            **{f"z_{k}": str(v) for k, v in zaehler.items()}}
    db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
    db.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
    db.commit()
    db.execute("VACUUM")
    db.close()
    return meta


def main():
    argumente = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(argumente) != 2:
        sys.exit(__doc__)
    anfang = time.time()
    baeume, zaehler = lesen(argumente[0])
    meta = schreiben(argumente[1], baeume, zaehler, argumente[0])
    groesse = Path(argumente[1]).stat().st_size
    print(f"  Bäume: {meta['baeume']} ({zaehler}), {meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, "
          f"{time.time() - anfang:.0f} s")


if __name__ == "__main__":
    main()
