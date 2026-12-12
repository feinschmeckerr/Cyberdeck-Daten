"""Straßenraum für die Karte (W90 Stufe B): Übergänge (Zebrastreifen, Ampel-Querungen, markierte Übergänge) und
Verkehrsinseln als Vektorkacheln aus den OSM-Rohdaten eines Landes – Datei `strassenraum.mbtiles` im Länderpaket
(neben gebaeude.mbtiles). Die App zeichnet daraus ab Zoom 17 weiße Zebrastreifen quer über die Fahrbahn, schlichte
Linien an Ampeln und helle Inseln.

    python3 werkzeuge/strassenraum.py <rohdaten.osm.pbf> <strassenraum.mbtiles>

Ebenen (Zoom 16 und 17, MapLibre zeichnet darüber (bis 19) mit der Zoom-17-Kachel weiter):
  uebergaenge  Linien quer über die Fahrbahn
      kind  „zebra“ (crossing:markings=zebra/ladder oder crossing=zebra), „ampel“ (crossing=traffic_signals),
            „markiert“ (sonstige Markierung: marked, dashes, lines, surface …); unmarkierte Übergänge fehlen
      syn   1, wenn die Linie aus einem Punkt (highway=crossing auf der Fahrbahn) errechnet ist: quer zur Fahrbahn,
            so lang wie die Fahrbahn nach Straßenklasse oder width= breit. Ohne syn: der Weg footway=crossing wie
            in OSM gezeichnet.
  inseln       Flächen area:highway=traffic_island und traffic_calming=island (geschlossene Wege, bis 5 000 m²);
      kind  „insel“
Weggelassen mit Grund: Haltelinien (in Berlin nur 86), Gleise (die Grundkarte hat Tram und Bahn schon vollständig),
Multipolygon-Relationen (rund 6 % der Inseln), Übergänge in Tunneln und auf Brücken.

metadata: fassung 1, kennung, json (vector_layers), Zähler. Quelle: OpenStreetMap (ODbL). Nur pyosmium (osmium ≥ 4), keine
weiteren Programme. Ältere Apps übergehen die Datei.
"""

import gzip
import json
import math
import sqlite3
import struct
import sys
import time
from pathlib import Path

FASSUNG = 1
ZOOMS = (16, 17)
EXTENT = 4096
PUFFER = 48                 # Einheiten Rand, die ein Objekt über die Kachelkante hinaus mitgenommen wird
INSEL_MAX_QM = 5000
# Fahrbahnbreite in Metern nach Straßenklasse – dieselben Maße wie die Straßen im Stil (kartenstil-probe.mjs, FAHRBAHN_M)
KLASSE_M = {"motorway": 10, "trunk": 10, "primary": 10, "secondary": 8.5, "tertiary": 7.5, "unclassified": 6,
            "residential": 6, "living_street": 6, "service": 3.5, "motorway_link": 7.5, "trunk_link": 7.5,
            "primary_link": 7.5, "secondary_link": 7.5, "tertiary_link": 7.5}
RANG = {"zebra": 3, "ampel": 2, "markiert": 1}


# ---------- Art des Übergangs aus den OSM-Tags ----------

def art(tags):
    """„zebra“ / „ampel“ / „markiert“ oder None (unmarkiert, informell, kein Übergang). `tags`: dict-artig mit .get."""
    markierung = (tags.get("crossing:markings") or "").lower()
    teile = {t.strip() for t in markierung.replace(",", ";").split(";") if t.strip()}
    typ = (tags.get("crossing") or "").lower()
    if teile & {"zebra", "ladder"} or typ == "zebra":
        return "zebra"
    if typ in ("traffic_signals", "light_controlled") or tags.get("crossing:signals") == "yes":
        return "ampel"
    if typ == "marked" or (teile - {"no", "none"} and typ not in ("unmarked", "informal", "no")):
        return "markiert"
    return None


def staerker(a, b):
    return a if RANG.get(a, 0) >= RANG.get(b, 0) else b


def breite_m(tags):
    """Fahrbahnbreite für eine errechnete Querung: width= (2 … 25 m), sonst nach Klasse; None = keine Autostraße."""
    klasse = KLASSE_M.get(tags.get("highway"))
    if klasse is None:
        return None
    try:
        w = float(str(tags.get("width", "")).replace(",", ".").split()[0])
        if 2 <= w <= 25:
            return w
    except (ValueError, IndexError):
        pass
    return klasse


def unterirdisch(tags):
    """Tunnel und Brücken: der Übergang liegt nicht auf der Straßenebene, die der Stil zeichnet."""
    return tags.get("tunnel") not in (None, "no") or tags.get("bridge") not in (None, "no") or tags.get("covered") == "yes"


# ---------- Geometrie ----------

def meter_je_grad(breite):
    return 111320.0, 111320.0 * math.cos(math.radians(breite))


def quer_linie(lon, lat, peilung, laenge):
    """Linie der Länge `laenge` (m) durch (lon, lat), senkrecht zu `peilung` (Vektor ostwärts/nordwärts in Metern)."""
    nx, ny = -peilung[1], peilung[0]
    n = math.hypot(nx, ny) or 1.0
    nx, ny = nx / n, ny / n
    my, mx = meter_je_grad(lat)
    dx, dy = nx * laenge / 2 / mx, ny * laenge / 2 / my
    return [(lon - dx, lat - dy), (lon + dx, lat + dy)]


def richtung(vorher, jetzt, nachher):
    """Fahrbahnrichtung (Meter) an einem Stützpunkt: Mittel aus beiden Teilstücken, am Ende das eine."""
    my, mx = meter_je_grad(jetzt[1])
    vektoren = []
    for a, b in ((vorher, jetzt), (jetzt, nachher)):
        if a is not None and b is not None:
            dx, dy = (b[0] - a[0]) * mx, (b[1] - a[1]) * my
            n = math.hypot(dx, dy)
            if n > 0.01:
                vektoren.append((dx / n, dy / n))
    if not vektoren:
        return None
    sx, sy = sum(v[0] for v in vektoren), sum(v[1] for v in vektoren)
    if math.hypot(sx, sy) < 0.3:       # Knick fast 180° – Mittelung unbrauchbar
        return vektoren[0]
    return sx, sy


def flaeche_qm(ring):
    if not ring:
        return 0.0
    my, mx = meter_je_grad(ring[0][1])
    s = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        s += (x1 * mx) * (y2 * my) - (x2 * mx) * (y1 * my)
    return abs(s) / 2


# ---------- Lesen ----------

def lesen(pfad):
    """OSM → (linien, flaechen, zaehler). linien: [(kind, syn, [(lon, lat), …])], flaechen: [[(lon, lat), …]]."""
    import osmium

    knoten = {}        # id → (lon, lat, art) der Übergangspunkte
    weg_knoten = set() # Knoten, die auf einem Übergangsweg liegen (dort braucht es keine errechnete Linie)
    strassen = {}      # Knoten-id → [(klasse-breite, vorher, jetzt, nachher)] der Autostraßen, die ihn tragen
    linien, flaechen = [], []
    z = {"knoten": 0, "wege": 0, "errechnet": 0, "inseln": 0, "inseln_zu_gross": 0, "ohne_art": 0}

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            if n.tags.get("highway") == "crossing" and n.location.valid():
                a = art(n.tags)
                if a:
                    knoten[n.id] = (n.location.lon, n.location.lat, a)
                    z["knoten"] += 1

        def way(self, w):
            t = w.tags
            if t.get("footway") == "crossing" or (t.get("highway") == "footway" and t.get("footway") == "crossing"):
                if unterirdisch(t):
                    return
                punkte = [(p.lon, p.lat) for p in w.nodes if p.location.valid()]
                if len(punkte) < 2:
                    return
                kennungen = [p.ref for p in w.nodes]
                a = art(t)
                for k in kennungen:
                    if k in knoten:
                        a = staerker(a, knoten[k][2])
                weg_knoten.update(kennungen)
                if a:
                    linien.append((a, 0, punkte))
                    z["wege"] += 1
                else:
                    z["ohne_art"] += 1
                return
            if t.get("area:highway") == "traffic_island" or t.get("traffic_calming") == "island":
                if w.is_closed() and len(w.nodes) >= 4:
                    ring = [(p.lon, p.lat) for p in w.nodes if p.location.valid()][:-1]
                    if len(ring) >= 3:
                        if flaeche_qm(ring) <= INSEL_MAX_QM:
                            flaechen.append(ring)
                            z["inseln"] += 1
                        else:
                            z["inseln_zu_gross"] += 1
                return
            if t.get("highway") in KLASSE_M and not unterirdisch(t) and knoten:
                breite = breite_m(t)
                lage = [(p.ref, (p.lon, p.lat) if p.location.valid() else None) for p in w.nodes]
                for i, (ref, ort) in enumerate(lage):
                    if ref in knoten and ort is not None:
                        vor = lage[i - 1][1] if i > 0 else None
                        nach = lage[i + 1][1] if i + 1 < len(lage) else None
                        strassen.setdefault(ref, []).append((breite, vor, ort, nach))

    Leser().apply_file(str(pfad), locations=True, filters=[osmium.filter.KeyFilter(
        "highway", "footway", "area:highway", "traffic_calming")])

    # Punkte ohne Übergangsweg, die auf genau einer Autostraße liegen: Linie quer zur Fahrbahn
    for kennung, (lon, lat, a) in knoten.items():
        if kennung in weg_knoten or len(strassen.get(kennung, ())) != 1:
            continue
        breite, vor, ort, nach = strassen[kennung][0]
        r = richtung(vor, ort, nach)
        if r is None:
            continue
        linien.append((a, 1, quer_linie(ort[0], ort[1], r, breite)))
        z["errechnet"] += 1
    return linien, flaechen, z


# ---------- Vektorkacheln ----------

def kachel_xy(lon, lat, zoom):
    n = 1 << zoom
    x = (lon + 180.0) / 360.0 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def varint(n):
    aus = bytearray()
    while n > 0x7F:
        aus.append(n & 0x7F | 0x80)
        n >>= 7
    aus.append(n)
    return bytes(aus)


def zickzack(n):
    return (n << 1) ^ (n >> 63)


def feld(nr, daten):
    return varint(nr << 3 | 2) + varint(len(daten)) + daten


def px(punkte, zoom, tx, ty):
    ergebnis = []
    for lon, lat in punkte:
        x, y = kachel_xy(lon, lat, zoom)
        ergebnis.append((round((x - tx) * EXTENT), round((y - ty) * EXTENT)))
    return ergebnis


def ohne_doppelte(punkte):
    aus = []
    for p in punkte:
        if not aus or aus[-1] != p:
            aus.append(p)
    return aus


def linie_befehle(punkte):
    punkte = ohne_doppelte(punkte)
    if len(punkte) < 2:
        return b""
    aus = [varint(9), varint(zickzack(punkte[0][0])), varint(zickzack(punkte[0][1])),
           varint(2 | (len(punkte) - 1) << 3)]
    for a, b in zip(punkte, punkte[1:]):
        aus += [varint(zickzack(b[0] - a[0])), varint(zickzack(b[1] - a[1]))]
    return b"".join(aus)


def ring_befehle(ring):
    ring = ohne_doppelte(ring)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3:
        return b""
    # Außenring im Uhrzeigersinn (Kachelkoordinaten, y nach unten → positive Fläche)
    flaeche = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
    if flaeche < 0:
        ring = ring[::-1]
    if flaeche == 0:
        return b""
    aus = [varint(9), varint(zickzack(ring[0][0])), varint(zickzack(ring[0][1])), varint(2 | (len(ring) - 1) << 3)]
    for a, b in zip(ring, ring[1:]):
        aus += [varint(zickzack(b[0] - a[0])), varint(zickzack(b[1] - a[1]))]
    aus.append(varint(7))
    return b"".join(aus)


def ebene(name, objekte):
    """objekte: [(geometrie-typ 2|3, befehle, {schlüssel: wert})] → Ebene als Bytes (Teil 3 der Kachel)."""
    schluessel, werte, aus = {}, {}, []
    for typ, befehle, tags in objekte:
        zuordnung = []
        for k, v in tags.items():
            ki = schluessel.setdefault(k, len(schluessel))
            wi = werte.setdefault(v, len(werte))
            zuordnung += [ki, wi]
        aus.append(feld(2, feld(2, b"".join(varint(x) for x in zuordnung)) + varint(3 << 3) + varint(typ) + feld(4, befehle)))
    daten = varint(15 << 3) + varint(2) + feld(1, name.encode())
    daten += b"".join(aus)
    daten += b"".join(feld(3, k.encode()) for k in schluessel)
    for v in werte:
        if isinstance(v, int):
            daten += feld(4, varint(5 << 3) + varint(v))      # uint_value
        else:
            daten += feld(4, feld(1, str(v).encode()))
    daten += varint(5 << 3) + varint(EXTENT)
    return feld(3, daten)


def kacheln_bauen(linien, flaechen, zoom):
    """→ {(x, y): Kachelbytes} (unkomprimiert) für diesen Zoom."""
    sammlung = {}

    def kacheln_von(punkte):
        xs, ys = zip(*(kachel_xy(lon, lat, zoom) for lon, lat in punkte))
        rand = PUFFER / EXTENT
        return [(x, y) for x in range(math.floor(min(xs) - rand), math.floor(max(xs) + rand) + 1)
                for y in range(math.floor(min(ys) - rand), math.floor(max(ys) + rand) + 1)]

    for kind, syn, punkte in linien:
        for x, y in kacheln_von(punkte):
            befehle = linie_befehle(px(punkte, zoom, x, y))
            if befehle:
                tags = {"kind": kind}
                if syn:
                    tags["syn"] = 1
                sammlung.setdefault((x, y), {"u": [], "i": []})["u"].append((2, befehle, tags))
    for ring in flaechen:
        for x, y in kacheln_von(ring):
            befehle = ring_befehle(px(ring, zoom, x, y))
            if befehle:
                sammlung.setdefault((x, y), {"u": [], "i": []})["i"].append((3, befehle, {"kind": "insel"}))
    ergebnis = {}
    for ort, inhalt in sammlung.items():
        daten = b""
        if inhalt["u"]:
            daten += ebene("uebergaenge", inhalt["u"])
        if inhalt["i"]:
            daten += ebene("inseln", inhalt["i"])
        ergebnis[ort] = daten
    return ergebnis


def schreiben(ziel, linien, flaechen, zaehler, quelle):
    ziel = Path(ziel)
    if ziel.exists():
        ziel.unlink()
    db = sqlite3.connect(ziel)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    anzahl = 0
    for zoom in ZOOMS:
        for (x, y), daten in sorted(kacheln_bauen(linien, flaechen, zoom).items()):
            db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)",
                       (zoom, x, (1 << zoom) - 1 - y, gzip.compress(daten, 9, mtime=0)))
            anzahl += 1
    alle = [p for _k, _s, pts in linien for p in pts] + [p for ring in flaechen for p in ring]
    if alle:
        west, ost = min(p[0] for p in alle) - 0.002, max(p[0] for p in alle) + 0.002
        sued, nord = min(p[1] for p in alle) - 0.002, max(p[1] for p in alle) + 0.002
    else:
        west, sued, ost, nord = 0, 0, 0, 0
    vektor = {"vector_layers": [
        {"id": "uebergaenge", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String", "syn": "Number"}},
        {"id": "inseln", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String"}}]}
    je_art = {a: sum(1 for k, _s, _p in linien if k == a) for a in RANG}
    meta = {"name": "Navoq Straßenraum", "format": "pbf", "minzoom": str(ZOOMS[0]), "maxzoom": str(ZOOMS[-1]),
            "bounds": f"{west:.5f},{sued:.5f},{ost:.5f},{nord:.5f}", "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
            "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "quelle": Path(quelle).name, "fassung": str(FASSUNG),
            "kennung": "uebergaenge: kind zebra|ampel|markiert, syn 1 = quer zur Fahrbahn errechnet; inseln: kind insel",
            "uebergaenge": str(len(linien)), "zebra": str(je_art["zebra"]), "ampel": str(je_art["ampel"]),
            "markiert": str(je_art["markiert"]), "errechnet": str(sum(1 for _k, s, _p in linien if s)),
            "inseln": str(len(flaechen)), "kacheln": str(anzahl), "json": json.dumps(vektor), **{f"z_{k}": str(v) for k, v in zaehler.items()}}
    db.executemany("INSERT INTO metadata VALUES (?, ?)", meta.items())
    db.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")
    db.commit()
    db.execute("VACUUM")
    db.close()
    return meta


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    anfang = time.time()
    linien, flaechen, zaehler = lesen(sys.argv[1])
    meta = schreiben(sys.argv[2], linien, flaechen, zaehler, sys.argv[1])
    groesse = Path(sys.argv[2]).stat().st_size
    print(f"  Straßenraum: {meta['uebergaenge']} Übergänge (zebra {meta['zebra']}, ampel {meta['ampel']}, markiert "
          f"{meta['markiert']}, davon aus Punkten errechnet {meta['errechnet']}), {meta['inseln']} Inseln, "
          f"{meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, {time.time() - anfang:.0f} s")


if __name__ == "__main__":
    main()
