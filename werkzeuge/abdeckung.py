"""Abdeckung des Straßenraums (F272, 15.12.2026): legt jede OSM-Autostraße – auch Baustellen (highway=construction mit
construction=<Autostraße>) – gegen das fertige `strassenraum.mbtiles` und zählt, wo kein Fahrbahnband liegt.

    python3 werkzeuge/abdeckung.py <rohdaten.osm.pbf> <strassenraum.mbtiles> [--schwelle <Prozent>]

Wie gezählt wird: Entlang jedes Wegs liegt alle PROBE_M Meter eine Probe auf der Achse (mindestens die Mitte). Sie ist
gedeckt, wenn die Ebene `markierungen` (kind fahrbahn, das Band) höchstens TOLERANZ_M von ihr entfernt verläuft. Ein
Weg zählt als „ohne Band“, wenn mehr als die Hälfte seiner Proben ungedeckt ist. Zufahrten (highway=service) haben von
vornherein kein Band (der Stil zeichnet sie aus der Ebene `strassen`) und werden nur gegen diese Linien geprüft.
Absichtlich ausgenommen: Brücken und Tunnel (dort fehlt das Band mit Grund, die Linie bleibt sichtbar), Flächen
(area=yes) und Wege unter 3 m.

Ausgabe: Markdown für den Bericht des Laufs (berichte/<land>.md). Steigt der Anteil der Wege oder Kilometer ohne Band über
die Schwelle (Standard SCHWELLE_PROZENT), steht eine Zeile „WARNUNG“ darin und auf der Standardfehlerausgabe – der Lauf
bricht aber nicht ab (Ausgang 0): Eine Lücke ist besser sichtbar als ein ausgefallenes Paket.
"""

import gzip
import json
import math
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from strassenraum import KLASSE_M, kachel_xy, unterirdisch  # noqa: E402

PROBE_M = 30.0                 # Abstand der Proben entlang eines Wegs
MAX_PROBEN = 25                # je Weg höchstens so viele (lange Wege gröber)
TOLERANZ_M = 2.0               # so nah muss das Band an der Achse liegen
SCHWELLE_PROZENT = 0.5         # darüber warnt der Lauf (Berlin 17.11. mit Baustellen: unter 0,1 %)
MIN_LAENGE_M = 3.0             # kürzere Wege bekommen kein Band
ZELLE = 128                    # Zellgröße des Suchgitters je Kachel (Kacheleinheiten, rund 19 m)


# ---------- Kacheln lesen ----------

def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def _felder(b):
    i, n = 0, len(b)
    while i < n:
        k, i = _varint(b, i)
        nr, typ = k >> 3, k & 7
        if typ == 0:
            v, i = _varint(b, i)
        elif typ == 2:
            laenge, i = _varint(b, i)
            v, i = b[i:i + laenge], i + laenge
        elif typ == 5:
            v, i = b[i:i + 4], i + 4
        elif typ == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError(f"Wire-Typ {typ}")
        yield nr, v


def _zz(n):
    return (n >> 1) ^ -(n & 1)


def _linien(befehle):
    """Geometriebefehle (nur Linien) → [[(x, y), …], …]."""
    x = y = i = 0
    aus, akt = [], None
    while i < len(befehle):
        c = befehle[i]
        i += 1
        art, anz = c & 7, c >> 3
        for _ in range(anz):
            if art in (1, 2):
                x += _zz(befehle[i])
                y += _zz(befehle[i + 1])
                i += 2
                if art == 1:
                    akt = [(x, y)]
                    aus.append(akt)
                else:
                    akt.append((x, y))
    return aus


def kachel_linien(daten):
    """Kachel (gzip oder roh) → {ebene: [(Merkmale, [[(x, y), …], …])]} der Ebenen markierungen und strassen."""
    if daten[:2] == b"\x1f\x8b":
        daten = gzip.decompress(daten)
    aus = {}
    for nr, ebene in _felder(daten):
        if nr != 3:
            continue
        name, schluessel, werte, objekte = None, [], [], []
        for n, v in _felder(ebene):
            if n == 1:
                name = v.decode()
            elif n == 3:
                schluessel.append(v.decode())
            elif n == 4:
                w = next(iter(_felder(v)), None)
                werte.append(w[1].decode() if w and w[0] == 1 else (w[1] if w else None))
            elif n == 2:
                objekte.append(v)
        if name not in ("markierungen", "strassen"):
            continue
        for o in objekte:
            tags, typ, geo = [], 0, b""
            for n, v in _felder(o):
                if n == 2:
                    i = 0
                    while i < len(v):
                        t, i = _varint(v, i)
                        tags.append(t)
                elif n == 3:
                    typ = v
                elif n == 4:
                    geo = v
            if typ not in (2, 3):
                continue
            befehle, i = [], 0
            while i < len(geo):
                t, i = _varint(geo, i)
                befehle.append(t)
            merkmale = {schluessel[a]: werte[b] for a, b in zip(tags[0::2], tags[1::2])}
            if typ == 3:                      # Flächen: nur die Füllflächen der Gabelungen (kind platz) – sie decken kurze Äste ohne Linienband
                if name == "markierungen" and merkmale.get("kind") == "platz":
                    aus.setdefault("platz_flaechen", []).append((merkmale, _linien(befehle)))
                continue
            aus.setdefault(name, []).append((merkmale, _linien(befehle)))
    return aus


class Gitter:
    """Strecken einer Kachel nach Zellen, für „liegt ein Punkt höchstens r Einheiten von einer Strecke?“"""

    def __init__(self, linien):
        self.zellen = {}
        for linie in linien:
            for a, b in zip(linie, linie[1:]):
                for cx in range(min(a[0], b[0]) // ZELLE, max(a[0], b[0]) // ZELLE + 1):
                    for cy in range(min(a[1], b[1]) // ZELLE, max(a[1], b[1]) // ZELLE + 1):
                        self.zellen.setdefault((cx, cy), []).append((a, b))

    def nah(self, p, r):
        px, py = p
        for cx in range(int((px - r) // ZELLE), int((px + r) // ZELLE) + 1):
            for cy in range(int((py - r) // ZELLE), int((py + r) // ZELLE) + 1):
                for (ax, ay), (bx, by) in self.zellen.get((cx, cy), ()):
                    dx, dy = bx - ax, by - ay
                    l2 = dx * dx + dy * dy
                    u = 0.0 if l2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
                    ex, ey = ax + u * dx - px, ay + u * dy - py
                    if ex * ex + ey * ey <= r * r:
                        return True
        return False


def _im_ring(p, ring):
    """Strahlverfahren: liegt p im Ring (Kachelkoordinaten)?"""
    drin, j = False, len(ring) - 1
    for i, (xi, yi) in enumerate(ring):
        xj, yj = ring[j]
        if (yi > p[1]) != (yj > p[1]) and p[0] < (xj - xi) * (p[1] - yi) / (yj - yi) + xi:
            drin = not drin
        j = i
    return drin


class Kacheln:
    def __init__(self, pfad):
        self.db = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
        self.zwischen = {}

    def gitter(self, x, y):
        """(Band-Gitter, Linien-Gitter) der Kachel; None, wenn es die Kachel nicht gibt."""
        if (x, y) not in self.zwischen:
            zeile = self.db.execute("SELECT tile_data FROM tiles WHERE zoom_level = 16 AND tile_column = ? AND tile_row = ?",
                                    (x, (1 << 16) - 1 - y)).fetchone()
            if zeile is None:
                self.zwischen[(x, y)] = None
            else:
                ebenen = kachel_linien(zeile[0])
                band = [t for m, teile in ebenen.get("markierungen", []) if m.get("kind") == "fahrbahn" for t in teile]
                linie = [t for m, teile in ebenen.get("strassen", []) if m.get("kind") in KLASSE_M for t in teile]
                flaechen = [t for m, teile in ebenen.get("platz_flaechen", []) for t in teile if len(t) >= 3]
                self.zwischen[(x, y)] = (Gitter(band), Gitter(linie), flaechen)
            if len(self.zwischen) > 8:             # jede Kachel wird nur einmal gebraucht (siehe pruefen)
                self.zwischen.pop(next(iter(self.zwischen)))
        return self.zwischen[(x, y)]

    def gedeckt(self, lon, lat, mit_band=True):
        fx, fy = kachel_xy(lon, lat, 16)
        x, y = math.floor(fx), math.floor(fy)
        g = self.gitter(x, y)
        if g is None:
            return False
        einheit = 40075016.686 * math.cos(math.radians(lat)) / (1 << 16) / 4096
        p = (round((fx - x) * 4096), round((fy - y) * 4096))
        if (g[0] if mit_band else g[1]).nah(p, TOLERANZ_M / einheit):
            return True
        # Gabeläste (F275) liegen auf kurzen Wegen ganz in einer Fläche (Anlauf-Band als platz), ohne Linienband
        return mit_band and any(_im_ring(p, ring) for ring in g[2])


# ---------- OSM lesen und Proben legen ----------

def art_des_wegs(tags):
    """→ (Straßenart, baustelle) oder None, wenn der Weg keine Autostraße ist."""
    hw = tags.get("highway")
    if hw == "construction":
        a = tags.get("construction")
        return (a, True) if a in KLASSE_M else None
    return (hw, False) if hw in KLASSE_M else None


def proben(punkte):
    """Punkte (lon, lat) eines Wegs → (Länge in m, [(lon, lat)] Proben alle PROBE_M Meter, mindestens die Mitte)."""
    my, mx = 111320.0, 111320.0 * math.cos(math.radians(punkte[0][1]))
    lang = [math.hypot((b[0] - a[0]) * mx, (b[1] - a[1]) * my) for a, b in zip(punkte, punkte[1:])]
    gesamt = sum(lang)
    if gesamt < 1e-6:
        return 0.0, []
    n = max(1, min(MAX_PROBEN, round(gesamt / PROBE_M)))
    ziele = [gesamt * (i + 0.5) / n for i in range(n)]
    aus, i, s0 = [], 0, 0.0
    for ziel in ziele:
        while i < len(lang) - 1 and s0 + lang[i] < ziel:
            s0 += lang[i]
            i += 1
        t = (ziel - s0) / lang[i] if lang[i] > 1e-9 else 0.0
        a, b = punkte[i], punkte[i + 1]
        aus.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return gesamt, aus


def pruefen(pfad_osm, pfad_kacheln):
    """→ Ergebnis (dict) mit Zählern und den Wegen ohne Band.

    Zwei Durchgänge: Die OSM-Wege stehen nach ihrer Nummer, nicht nach dem Ort – würde jede Probe gleich die Kachel laden,
    lüde der Lauf dieselben Kacheln tausendfach neu (für Berlin über zehn Minuten). Darum werden erst alle Proben gesammelt
    und dann Kachel für Kachel ausgewertet."""
    import osmium

    kacheln = Kacheln(pfad_kacheln)
    z = {"wege": 0, "km": 0.0, "ohne_band": 0, "km_ohne_band": 0.0, "bau_wege": 0, "bau_ohne_band": 0,
         "zufahrten": 0, "ohne_linie": 0, "ausgenommen": 0, "km_ausgenommen": 0.0, "kurz": 0}
    wege = []                    # je Weg: (id, Straßenart, Baustelle, Länge m, Zahl der Proben, mit_band)
    je_kachel = {}               # (x, y) → [(Weg-Nummer, px, py, Radius in Einheiten)]

    class Leser(osmium.SimpleHandler):
        def way(self, w):
            art = art_des_wegs(w.tags)
            if art is None or w.tags.get("area") == "yes":
                return
            punkte = [(p.lon, p.lat) for p in w.nodes if p.location.valid()]
            if len(punkte) < 2:
                return
            lang, ps = proben(punkte)
            if lang < MIN_LAENGE_M:
                z["kurz"] += 1
                return
            if unterirdisch(w.tags):
                z["ausgenommen"] += 1
                z["km_ausgenommen"] += lang / 1000
                return
            hw, bau = art
            mit_band = hw != "service"               # Zufahrten: kein Band vorgesehen, nur die Linie der Ebene strassen
            nr = len(wege)
            wege.append((w.id, hw, bau, lang, len(ps), mit_band))
            for lon, lat in ps:
                fx, fy = kachel_xy(lon, lat, 16)
                x, y = math.floor(fx), math.floor(fy)
                einheit = 40075016.686 * math.cos(math.radians(lat)) / (1 << 16) / 4096
                je_kachel.setdefault((x, y), []).append(
                    (nr, round((fx - x) * 4096), round((fy - y) * 4096), TOLERANZ_M / einheit))

    Leser().apply_file(str(pfad_osm), locations=True, filters=[osmium.filter.KeyFilter("highway")])
    gedeckt = [0] * len(wege)
    for (x, y), proben_ in sorted(je_kachel.items()):
        g = kacheln.gitter(x, y)
        if g is None:
            continue
        for nr, px, py, r in proben_:
            if (g[0] if wege[nr][5] else g[1]).nah((px, py), r) or (wege[nr][5] and any(_im_ring((px, py), ring) for ring in g[2])):
                gedeckt[nr] += 1
    kacheln.db.close()
    ohne = []
    for nr, (wid, hw, bau, lang, n, mit_band) in enumerate(wege):
        gut = gedeckt[nr] * 2 >= n
        if not mit_band:
            z["zufahrten"] += 1
            z["ohne_linie"] += 0 if gut else 1
            continue
        z["wege"] += 1
        z["km"] += lang / 1000
        z["bau_wege"] += bau
        if not gut:
            z["ohne_band"] += 1
            z["km_ohne_band"] += lang / 1000
            z["bau_ohne_band"] += bau
            ohne.append((wid, hw, bau, round(lang)))
    z["anteil_wege"] = 100.0 * z["ohne_band"] / z["wege"] if z["wege"] else 0.0
    z["anteil_km"] = 100.0 * z["km_ohne_band"] / z["km"] if z["km"] else 0.0
    return z, ohne


def bericht(z, ohne, schwelle):
    """Markdown und Warnungen (Liste) zum Ergebnis."""
    zeilen = ["## Abdeckung des Straßenraums (Autostraßen gegen das Fahrbahnband)", ""]
    zeilen.append(f"Geprüft: {z['wege']:,} Wege, {z['km']:,.0f} km (darunter {z['bau_wege']:,} Baustellen); ausgenommen "
                  f"{z['ausgenommen']:,} Brücken/Tunnel ({z['km_ausgenommen']:,.0f} km, dort fehlt das Band mit Grund), "
                  f"{z['kurz']:,} Wege unter {MIN_LAENGE_M:.0f} m.")
    zeilen.append("")
    zeilen.append("| | Wege | km | Anteil |\n|---|---|---|---|")
    zeilen.append(f"| ohne Band | {z['ohne_band']:,} | {z['km_ohne_band']:,.1f} | {z['anteil_wege']:.2f} % der Wege, "
                  f"{z['anteil_km']:.2f} % der km |")
    zeilen.append(f"| davon Baustellen | {z['bau_ohne_band']:,} | | |")
    zeilen.append(f"| Zufahrten ohne Linie (von {z['zufahrten']:,}) | {z['ohne_linie']:,} | | |")
    zeilen.append("")
    zeilen.append(f"Schwelle: {schwelle:g} % der Wege oder der km ohne Band.")
    warnungen = []
    if z["anteil_wege"] > schwelle or z["anteil_km"] > schwelle:
        warnungen.append(f"WARNUNG Abdeckung: {z['ohne_band']:,} Wege ({z['anteil_wege']:.2f} %) und {z['km_ohne_band']:,.1f} km "
                         f"({z['anteil_km']:.2f} %) ohne Fahrbahnband – über der Schwelle von {schwelle:g} %")
    if warnungen:
        zeilen += ["", *(f"**{w}**" for w in warnungen)]
    if ohne:
        zeilen += ["", "Beispiele ohne Band (OSM-Weg, Art, Baustelle, Länge in m): "
                   + "; ".join(f"{i} {h}{' (Baustelle)' if b else ''} {l}" for i, h, b, l in ohne[:15])]
    return "\n".join(zeilen), warnungen


def main():
    argumente = [a for a in sys.argv[1:] if not a.startswith("--")]
    schwelle = SCHWELLE_PROZENT
    if "--schwelle" in sys.argv:
        schwelle = float(sys.argv[sys.argv.index("--schwelle") + 1])
        argumente = [a for a in argumente if a != str(sys.argv[sys.argv.index("--schwelle") + 1])]
    if len(argumente) != 2:
        sys.exit(__doc__)
    z, ohne = pruefen(argumente[0], argumente[1])
    text, warnungen = bericht(z, ohne, schwelle)
    print(text)
    for w in warnungen:
        print(w, file=sys.stderr)
    if "--json" in sys.argv:
        print(json.dumps(z))


if __name__ == "__main__":
    main()
