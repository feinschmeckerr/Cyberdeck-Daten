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

FASSUNG = 2                 # 2: nur Zoom 16, Ebenen markierungen und strassen (W90 Stufe C)
# Nur Zoom 16 (0,15 m je Einheit reichen bis Zoom 20; darüber dehnt MapLibre die Kachel) – mit 16 und 17 war Berlin
# samt Markierungen und Kurven 74 MB groß (14.12.)
ZOOMS = (16,)
EXTENT = 4096
PUFFER = 64                 # Einheiten Rand, die ein Objekt über die Kachelkante hinaus mitgenommen wird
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


# ---------- Stufe C: Fahrbahnmarkierungen (Entwurf 14.12.2026) ----------
# Aus den Spurangaben der Straßen (lanes, lanes:forward/backward, turn:lanes, cycleway=lane) und den Ampeln:
#   fahrbahn   die Fahrbahn in echter Breite (Fahrstreifen × 3,25 m, mindestens die Klassenbreite des Stils), Feld „b“ (m)
#   leit       Leitlinie zwischen Fahrstreifen derselben Richtung (gestrichelt)
#   mitte      Linie zwischen den Richtungen (gestrichelt; ab 4 Fahrstreifen durchgezogen: „mitte-voll“)
#   rad        Radfahrstreifen am Rand (durchgezogen)
#   halt       Haltelinie vor einer Ampel-Querung bzw. an einer Ampel mit Richtung
#   pfeil      Richtungspfeile aus turn:lanes vor dem Ende des Wegs (als Linien gezeichnet, keine Symbole nötig)
# Linien enden vor Kreuzungen (Knoten, an denen sich zwei Autostraßen treffen), wie bei Apple.
SPUR_M = 3.25
MARKIERT = {"primary", "secondary", "tertiary", "trunk", "motorway", "primary_link", "secondary_link", "tertiary_link",
            "trunk_link", "motorway_link"}


def _zahl(wert, lo=1, hi=8):
    try:
        n = int(str(wert).split(";")[0].strip())
        return n if lo <= n <= hi else None
    except (ValueError, TypeError):
        return None


def einbahn(tags):
    return tags.get("oneway") in ("yes", "1", "true", "-1") or tags.get("junction") in ("roundabout", "circular") \
        or tags.get("highway") in ("motorway", "motorway_link")


def spuren(tags):
    """→ (vorwärts, rückwärts) oder None (keine Markierung)."""
    hw = tags.get("highway")
    n = _zahl(tags.get("lanes"))
    eins = einbahn(tags)
    if n is None:
        # Nur schätzen, wo es sicher ist: Bundes- und Landesstraßen (primary/secondary/trunk) haben in Deutschland
        # zwei Fahrstreifen mit Leitlinie. Kreisstraßen (tertiary) sind oft schmal und unmarkiert – dort nur mit Angabe.
        if hw in ("primary", "secondary", "trunk") and not eins:
            n = 2
        else:
            return None
    if eins:
        return (n, 0)
    if n < 2:
        return None
    v, r = _zahl(tags.get("lanes:forward")), _zahl(tags.get("lanes:backward"))
    if v and r and v + r <= n + 1:
        return (v, r)
    if v:
        return (v, max(1, n - v))
    if r:
        return (max(1, n - r), r)
    return (n - n // 2, n // 2)


def lokal(punkte):
    my, mx = meter_je_grad(punkte[0][1])
    x0, y0 = punkte[0]
    return [((lon - x0) * mx, (lat - y0) * my) for lon, lat in punkte], (x0, y0, mx, my)


def global_(xy, bezug):
    x0, y0, mx, my = bezug
    return [(x0 + x / mx, y0 + y / my) for x, y in xy]


def laengen(xy):
    s = [0.0]
    for a, b in zip(xy, xy[1:]):
        s.append(s[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    return s


def stueck(xy, s, von, bis):
    """Teil der Linie zwischen den Längen von … bis."""
    if bis - von < 0.5:
        return []
    aus = []
    for i in range(len(xy) - 1):
        a, b, sa, sb = xy[i], xy[i + 1], s[i], s[i + 1]
        if sb < von or sa > bis or sb - sa < 1e-6:
            continue
        t0, t1 = max(0.0, (von - sa) / (sb - sa)), min(1.0, (bis - sa) / (sb - sa))
        p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
        p1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
        if not aus:
            aus.append(p0)
        aus.append(p1)
    return aus


def versetzen(xy, d):
    """Parallele im Abstand d (m, positiv = rechts der Laufrichtung)."""
    if abs(d) < 1e-6 or len(xy) < 2:
        return list(xy)
    normale = []
    for a, b in zip(xy, xy[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy) or 1.0
        normale.append((dy / n, -dx / n))
    aus = []
    for i, p in enumerate(xy):
        if i == 0:
            nx, ny = normale[0]
        elif i == len(xy) - 1:
            nx, ny = normale[-1]
        else:
            ax, ay = normale[i - 1]
            bx, by = normale[i]
            sx, sy = ax + bx, ay + by
            ls = math.hypot(sx, sy)
            if ls < 0.2:
                nx, ny = bx, by
            else:
                sx, sy = sx / ls, sy / ls
                cos = sx * ax + sy * ay
                f = 1 / max(cos, 0.5)
                nx, ny = sx * f, sy * f
        aus.append((p[0] + nx * d, p[1] + ny * d))
    return aus


def punkt_bei(xy, s, wo):
    """(Punkt, Richtung) bei Länge wo."""
    for i in range(len(xy) - 1):
        if s[i] <= wo <= s[i + 1] and s[i + 1] - s[i] > 1e-6:
            t = (wo - s[i]) / (s[i + 1] - s[i])
            a, b = xy[i], xy[i + 1]
            n = s[i + 1] - s[i]
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t), ((b[0] - a[0]) / n, (b[1] - a[1]) / n)
    return None


def pfeil(spitze, u, art):
    """Richtungspfeil als Linien (lokale Meter); Spitze bei `spitze`, Laufrichtung u. art: left, through, right, …"""
    ux, uy = u
    lx, ly = -uy, ux                     # links
    fuss = (spitze[0] - ux * 5.0, spitze[1] - uy * 5.0)
    linien = []
    teile = [t.strip() for t in art.split(";") if t.strip() and t.strip() != "none"]
    if not teile:
        return []

    def kopf(tip, rx, ry):
        return [[(tip[0] - rx * 1.2 + ry * 0.7, tip[1] - ry * 1.2 - rx * 0.7), tip,
                 (tip[0] - rx * 1.2 - ry * 0.7, tip[1] - ry * 1.2 + rx * 0.7)]]
    gerade = any(t in ("through", "merge_to_left", "merge_to_right") for t in teile)
    schaft_ende = spitze if gerade else (fuss[0] + ux * 3.0, fuss[1] + uy * 3.0)
    linien.append([fuss, schaft_ende])
    if gerade:
        linien += kopf(spitze, ux, uy)
    for t in teile:
        seite = 1 if "left" in t else -1 if "right" in t else 0
        if not seite or t.startswith("merge"):
            continue
        schraeg = t.startswith("slight")
        a = (fuss[0] + ux * (2.6 if schraeg else 2.2), fuss[1] + uy * (2.6 if schraeg else 2.2))
        q = 0.8 if schraeg else 1.5
        rx, ry = ux * (1.2 if schraeg else 0.5) + lx * seite * q, uy * (1.2 if schraeg else 0.5) + ly * seite * q
        n = math.hypot(rx, ry)
        rx, ry = rx / n, ry / n
        tip = (a[0] + rx * 1.9, a[1] + ry * 1.9)
        linien.append([a, tip])
        linien += kopf(tip, rx, ry)
    return linien


def markierungen_lesen(pfad, geteilt=None):
    """OSM → [(kind, [(lon, lat), …], extra)] der Stufe C (zwei Durchgänge: Kreuzungsknoten, dann Markierungen)."""
    import osmium

    autostrassen = set(KLASSE_M) | {"living_street"}
    nutzung, breit, breit_klasse, enden, grad = {}, {}, {}, {}, {}

    class Zaehler(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get("highway")
            if hw in autostrassen:
                sp = spuren(w.tags)
                b = max(KLASSE_M.get(hw, 5.0), sum(sp) * SPUR_M if sp else 0.0)
                for k in {n.ref for n in w.nodes}:
                    nutzung[k] = nutzung.get(k, 0) + 1
                    if b > breit.get(k, 0.0):
                        breit[k] = b
                        breit_klasse[k] = hw
                if hw != "service" and len(w.nodes) >= 2:
                    # Grad im Netz ohne Zufahrten: Endpunkt zählt 1, Punkt mittendrin 2
                    for i, n in enumerate(w.nodes):
                        grad[n.ref] = grad.get(n.ref, 0) + (1 if i in (0, len(w.nodes) - 1) else 2)
                if len(w.nodes) >= 2 and hw in KLASSE_M and not unterirdisch(w.tags) and w.tags.get("area") != "yes":
                    for k in (w.nodes[0].ref, w.nodes[-1].ref):
                        enden.setdefault(k, []).append(b)

    Zaehler().apply_file(str(pfad), filters=[osmium.filter.KeyFilter("highway")])
    kreuzung = {k for k, v in nutzung.items() if v >= 2}
    # Breite des anderen Wegs an einem reinen Übergang (genau zwei Wege, beide enden dort): dorthin läuft das Band aus
    uebergang = {k: e for k, e in enden.items() if len(e) == 2 and nutzung.get(k) == 2}
    # Kreuzungsflächen (Durchsicht der Nutzerin 14.12.: Flecken zwischen den Straßenteilen der Kreuzung) – runde Fläche
    # in der Breite der breitesten Fahrbahn, füllt die Zwickel zwischen den geraden Bandenden
    # – nur an echten Kreuzungen (Grad ≥ 3 ohne Zufahrten), nicht an Stoßstellen zweier Wegstücke (vorher 205 000 Flächen)
    platz_knoten = {k for k in kreuzung if k in breit_klasse and breit_klasse[k] in KLASSE_M and grad.get(k, 0) >= 3}
    platz_breite = {k: breit[k] for k in platz_knoten}
    # Abstand, um den Markierungen vor einer Kreuzung enden: halbe Breite der breitesten Fahrbahn dort plus 2,5 m,
    # mindestens 7 m (Durchsicht 14.12.: an der Frankfurter Allee liefen Leitlinien bis in die Kreuzung)
    vorlauf = {k: max(7.0, breit[k] / 2 + 2.5) for k in kreuzung}
    del nutzung, breit, enden
    halt_zellen, platz_gesehen = set(), set()

    if geteilt is None:
        geteilt = geteilte_knoten(pfad)
    ampel_querung, ampel_richtung = set(), {}
    aus = []
    z = {"fahrbahnen": 0, "leit": 0, "mitte": 0, "rad": 0, "halt": 0, "pfeile": 0}

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            t = n.tags
            if t.get("highway") == "crossing" and art(t) == "ampel":
                ampel_querung.add(n.id)
            elif t.get("highway") in ("traffic_signals", "stop"):
                r = t.get("traffic_signals:direction") or t.get("direction")
                if r in ("forward", "backward"):
                    ampel_richtung[n.id] = r

        def way(self, w):
            t = w.tags
            hw = t.get("highway")
            # Zufahrten (service) ohne eigenes Band: die Straßenlinie reicht, und es sind die meisten Wege (Größe)
            if hw not in KLASSE_M or hw == "service" or unterirdisch(t) or t.get("area") == "yes":
                return
            lage = [(p.ref, (p.lon, p.lat)) for p in w.nodes if p.location.valid()]
            if len(lage) < 2:
                return
            sp = spuren(t)
            rad = {s for s in ("left", "right") if t.get(f"cycleway:{s}") == "lane" or t.get("cycleway:both") == "lane"
                   or (t.get("cycleway") == "lane" and (s == "right" or not einbahn(t)))}
            hat_ampel = any(r in ampel_querung or r in ampel_richtung for r, _ in lage)
            # Band für jede Autostraße (Durchsicht 14.12.: ohne Spurangaben fehlte es, die Straße wurde plötzlich
            # schmaler); Markierungen weiter nur mit echten Angaben
            xy, bezug = lokal([o for _, o in lage])
            # runde Kurven wie die Ebene „strassen“ (deckungsgleich): feste Punkte bleiben, die anderen fallen weg
            fest = {i for i, (r, _) in enumerate(lage) if r in geteilt or r in ampel_querung or r in ampel_richtung}
            xy, abbild = glaetten(xy, fest, BOGEN_MAX_M["strasse"])
            refs = [None] * len(xy)
            for alt_i, neu_i in abbild.items():
                refs[neu_i] = lage[alt_i][0]
            lage = list(zip(refs, global_(xy, bezug)))
            s = laengen(xy)
            if s[-1] < 3:
                return
            vor, rueck = sp if sp else ((1, 0) if einbahn(t) else (1, 1))
            n = vor + rueck
            breite = max(KLASSE_M[hw], n * SPUR_M) if sp else KLASSE_M[hw]
            if t.get("oneway") == "-1":
                xy, lage = xy[::-1], lage[::-1]
                s = laengen(xy)
            # Kreuzungen: Markierungen enden davor
            frei, alt = [], 0.0
            for i, (ref, _) in enumerate(lage):
                if ref in kreuzung:
                    r = vorlauf[ref]
                    if s[i] - r > alt:
                        frei.append((alt, s[i] - r))
                    alt = s[i] + r
            if s[-1] > alt:
                frei.append((alt, s[-1]))

            # kurze Wege zwischen zwei Kreuzungen liegen meist in der Kreuzung (Verbindung der Richtungsfahrbahnen):
            # dort keine Linien und Pfeile
            innen = lage[0][0] in kreuzung and lage[-1][0] in kreuzung and s[-1] < 30

            def linie(kind, d):
                if innen:
                    return
                for von, bis in frei:
                    teil = stueck(xy, s, von, bis)
                    if len(teil) >= 2:
                        aus.append((kind, global_(versetzen(teil, d), bezug), None))
                        z[kind.split("-")[0]] = z.get(kind.split("-")[0], 0) + 1

            # Kreuzungsflächen an den Knoten dieses Wegs (je Knoten einmal)
            for ref, (lon, lat) in lage:
                if ref in platz_knoten and ref not in platz_gesehen:
                    platz_gesehen.add(ref)
                    r_m = platz_breite[ref] / 2 + 0.2
                    my_, mx_ = meter_je_grad(lat)
                    ring = [(lon + r_m * math.cos(2 * math.pi * j / 20) / mx_, lat + r_m * math.sin(2 * math.pi * j / 20) / my_)
                            for j in range(20)]
                    aus.append(("platz", ring, (round(platz_breite[ref], 1), breit_klasse[ref])))
                    z["plaetze"] = z.get("plaetze", 0) + 1
            # Band, an reinen Übergängen auf die Mitte zur Nachbarbreite auslaufend (höchstens 15 m, 4 Stufen)
            ziel_a = ziel_e = None
            for idx_, ref in ((0, lage[0][0]), (-1, lage[-1][0])):
                e = uebergang.get(ref)
                if e and abs(e[0] - e[1]) > 0.4:
                    ander = e[1] if abs(e[0] - breite) < abs(e[1] - breite) else e[0]
                    if idx_ == 0:
                        ziel_a = (breite + ander) / 2
                    else:
                        ziel_e = (breite + ander) / 2
            lauf = min(15.0, s[-1] / 3)
            stufen = 4
            von, bis = (lauf if ziel_a is not None else 0.0), (s[-1] - lauf if ziel_e is not None else s[-1])
            teil = stueck(xy, s, von, bis)
            if len(teil) >= 2:
                aus.append(("fahrbahn", global_(teil, bezug), (round(breite, 1), hw)))
            for ziel, anfang in ((ziel_a, True), (ziel_e, False)):
                if ziel is None:
                    continue
                for j in range(stufen):
                    a0, a1 = (j * lauf / stufen, (j + 1) * lauf / stufen) if anfang else (s[-1] - (j + 1) * lauf / stufen, s[-1] - j * lauf / stufen)
                    # Breite dieser Stufe: am Wegende die Zielbreite, zur Wegmitte hin die eigene
                    w_ = ziel + (breite - ziel) * ((j + 0.5) / stufen)
                    st = stueck(xy, s, a0, a1)
                    if len(st) >= 2:
                        aus.append(("fahrbahn", global_(st, bezug), (round(w_, 1), hw)))
            z["fahrbahnen"] += 1
            if sp:
                spur = breite / n
                for k in range(1, n):
                    d = -breite / 2 + k * spur
                    if k == rueck:
                        linie("mitte-voll" if n >= 4 else "mitte", d)
                    else:
                        linie("leit", d)
                # Pfeile: vorwärts vor dem Ende, rückwärts vor dem Anfang
                for richtung, tag, ende in (("vor", "turn:lanes" if not rueck else "turn:lanes:forward", True),
                                            ("rueck", "turn:lanes:backward", False)):
                    wert = t.get(tag) or (t.get("turn:lanes") if richtung == "vor" and not rueck else None)
                    if not wert or s[-1] < 25 or innen:
                        continue
                    arten = wert.split("|")
                    zahl = vor if richtung == "vor" else rueck
                    if len(arten) != zahl:
                        continue
                    abstand = (vorlauf.get(lage[-1 if ende else 0][0], 0.0)) + 9.0
                    wo = s[-1] - abstand if ende else abstand
                    # Pfeile stehen vor der Haltelinie (Durchsicht 14.12.: an der Möllendorffstraße lagen sie dahinter):
                    # gibt es nahe dem Ende eine Ampel, 8 m vor deren Haltelinie
                    ampeln = [s[i] for i, (r, _) in enumerate(lage)
                              if (r in ampel_querung and r not in kreuzung) or r in ampel_richtung]
                    if ende:
                        nah = [x for x in ampeln if x >= s[-1] - 45]
                        if nah:
                            wo = min(wo, min(nah) - 3.5 - 8.0)
                    else:
                        nah = [x for x in ampeln if x <= 45]
                        if nah:
                            wo = max(wo, max(nah) + 3.5 + 8.0)
                    if wo < 4 or wo > s[-1] - 4:
                        continue
                    pb = punkt_bei(xy, s, min(max(wo, 0), s[-1]))
                    if pb is None:
                        continue
                    (px_, py_), (ux, uy) = pb
                    if not ende:
                        ux, uy = -ux, -uy
                    for i, a in enumerate(arten):
                        if richtung == "vor":
                            d = -breite / 2 + (rueck + i + 0.5) * spur
                        else:
                            d = -breite / 2 + (rueck - i - 0.5) * spur
                        mitte = (px_ - uy * d * (1 if ende else -1) * -1, py_ + ux * d * (1 if ende else -1) * -1)
                        # rechts der Laufrichtung des Wegs: (uy_w, -ux_w); bei rückwärts ist u gedreht
                        if ende:
                            mitte = (px_ + uy * d, py_ - ux * d)
                        else:
                            mitte = (px_ - uy * d, py_ + ux * d)
                        for strich in pfeil(mitte, (ux, uy), a):
                            aus.append(("pfeil", global_(strich, bezug), None))
                        z["pfeile"] += 1
            for seite in rad:
                d = (breite / 2 - 1.6) * (1 if seite == "right" else -1)
                linie("rad", d)
            # Haltelinien
            for i, (ref, _) in enumerate(lage):
                if ref in ampel_querung or ref in ampel_richtung:
                    if ref in kreuzung and ref not in ampel_richtung:
                        continue
                    seiten = []
                    if ref in ampel_richtung:
                        seiten = [(ampel_richtung[ref] == "forward", 0.0)]
                    else:
                        seiten = [(True, 3.5)] + ([] if not rueck and sp else [(False, 3.5)])
                        if not sp and einbahn(t):
                            seiten = [(True, 3.5)]
                    for vorwaerts, zurueck in seiten:
                        wo = s[i] - zurueck if vorwaerts else s[i] + zurueck
                        pb = punkt_bei(xy, s, min(max(wo, 0), s[-1]))
                        if pb is None:
                            continue
                        (px_, py_), (ux, uy) = pb
                        rx, ry = uy, -ux
                        if einbahn(t) or (sp and not rueck):
                            a, b = -breite / 2, breite / 2
                        elif vorwaerts:
                            a, b = -breite / 2 + rueck * (breite / n), breite / 2
                        else:
                            a, b = -breite / 2, -breite / 2 + rueck * (breite / n)
                        strich = [(px_ + rx * a, py_ + ry * a), (px_ + rx * b, py_ + ry * b)]
                        g = global_(strich, bezug)
                        # doppelte Haltelinien (Ampel und Querung wenige Meter auseinander, Durchsicht 14.12. Köpenick):
                        # je Fahrtrichtung nur eine im Umkreis von etwa 12 m
                        mx, my = (g[0][0] + g[1][0]) / 2, (g[0][1] + g[1][1]) / 2
                        zelle = (round(mx * 16000), round(my * 24000), round(math.degrees(math.atan2(uy, ux) if vorwaerts else math.atan2(-uy, -ux)) / 45) % 8)
                        if any((zelle[0] + i, zelle[1] + j, zelle[2]) in halt_zellen for i in (-1, 0, 1) for j in (-1, 0, 1)):
                            continue
                        halt_zellen.add(zelle)
                        aus.append(("halt", g, None))
                        z["halt"] += 1

    Leser().apply_file(str(pfad), locations=True, filters=[osmium.filter.KeyFilter("highway")])
    return aus, z


# ---------- Runde Kurven (W90, 14.12.2026) ----------
# Die Grundkarte (Geofabrik-Shortbread) reicht bis Zoom 14 und wird darüber nur vergrößert: Kurven aus wenigen
# OSM-Punkten wirken eckig. Hier werden sanfte Knicke zu Bögen (quadratische Bézierkurve am Knick, tangential an beide
# Nachbarstrecken); echte Ecken bleiben: Knoten, die sich Wege teilen (Kreuzungen, Abzweige), Ampeln/Querungen und
# Knicke über KNICK_ECKE Grad.

KNICK_ECKE = 50.0
BOGEN_MAX_M = {"strasse": 30.0, "gleis": 60.0}


def knick(a, b, c):
    """Richtungsänderung am Punkt b in Grad (0 = gerade)."""
    w1 = math.atan2(b[1] - a[1], b[0] - a[0])
    w2 = math.atan2(c[1] - b[1], c[0] - b[0])
    d = abs(math.degrees(w2 - w1)) % 360
    return 360 - d if d > 180 else d


def glaetten(xy, fest, bogen_max=30.0):
    """Lokale Linie (m) → (neue Linie, Indexabbildung alt→neu für feste Punkte). fest: Indizes, die bleiben."""
    n = len(xy)
    if n < 3:
        return list(xy), {i: i for i in range(n)}
    seg = [math.hypot(xy[i + 1][0] - xy[i][0], xy[i + 1][1] - xy[i][1]) for i in range(n - 1)]
    aus, abbild = [xy[0]], {0: 0}
    for i in range(1, n - 1):
        a, b, c = xy[i - 1], xy[i], xy[i + 1]
        w = knick(a, b, c)
        if i in fest or w >= KNICK_ECKE or w < 2.0 or seg[i - 1] < 0.3 or seg[i] < 0.3:
            if i in fest:
                abbild[i] = len(aus)
            aus.append(b)
            continue
        # Bogen bis höchstens zur Mitte der Nachbarstrecken (dort beginnt ggf. der nächste Bogen)
        d = min(seg[i - 1] * 0.5, seg[i] * 0.5, bogen_max)
        p0 = (b[0] + (a[0] - b[0]) * d / seg[i - 1], b[1] + (a[1] - b[1]) * d / seg[i - 1])
        p2 = (b[0] + (c[0] - b[0]) * d / seg[i], b[1] + (c[1] - b[1]) * d / seg[i])
        k = max(2, int(math.ceil(w / 6.0)))
        for j in range(k + 1):
            u = j / k
            aus.append(((1 - u) ** 2 * p0[0] + 2 * (1 - u) * u * b[0] + u * u * p2[0],
                        (1 - u) ** 2 * p0[1] + 2 * (1 - u) * u * b[1] + u * u * p2[1]))
    abbild[n - 1] = len(aus)
    aus.append(xy[-1])
    return aus, abbild


STRASSEN_ARTEN = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                  "secondary_link", "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "service",
                  "pedestrian", "track", "footway", "steps", "path", "cycleway", "bridleway"}
GLEIS_ARTEN = {"rail", "light_rail", "subway", "tram", "narrow_gauge", "funicular", "monorail"}


def strassen_lesen(pfad, geteilt=None):
    """OSM → [(merkmale, [(lon, lat), …])] geglättet, Merkmale wie Shortbread „streets“ (kind, tunnel, bridge, service)."""
    import osmium

    if geteilt is None:
        geteilt = geteilte_knoten(pfad)
    aus, punkte_fest = [], set()

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            # Ampeln und Querungen bleiben fest wie in den Markierungen (Band und Linie deckungsgleich)
            if n.tags.get("highway") in ("crossing", "traffic_signals", "stop"):
                punkte_fest.add(n.id)

        def way(self, w):
            t = w.tags
            hw, rw = t.get("highway"), t.get("railway")
            if hw in STRASSEN_ARTEN and t.get("area") != "yes":
                kind, familie = hw, "strasse"
            elif rw in GLEIS_ARTEN:
                kind, familie = rw, "gleis"
            else:
                return
            lage = [(p.ref, (p.lon, p.lat)) for p in w.nodes if p.location.valid()]
            if len(lage) < 2:
                return
            xy, bezug = lokal([o for _, o in lage])
            fest = {i for i, (r, _) in enumerate(lage) if r in geteilt or r in punkte_fest}
            neu, _ = glaetten(xy, fest, BOGEN_MAX_M[familie])
            m = {"kind": kind}
            if t.get("tunnel") in ("yes", "building_passage", "culvert") or t.get("covered") == "yes" and familie == "gleis":
                m["tunnel"] = True
            if t.get("bridge") not in (None, "no"):
                m["bridge"] = True
            if t.get("service"):
                m["service"] = t["service"]
            aus.append((m, global_(neu, bezug)))

    Leser().apply_file(str(pfad), locations=True, filters=[osmium.filter.KeyFilter("highway", "railway")])
    return aus


def geteilte_knoten(pfad):
    """Knoten, die mindestens zwei Straßen- oder Gleiswege gemeinsam haben (dort keine Glättung)."""
    import osmium

    nutzung = {}

    class Zaehler(osmium.SimpleHandler):
        def way(self, w):
            if w.tags.get("highway") in STRASSEN_ARTEN or w.tags.get("railway") in GLEIS_ARTEN:
                for k in {n.ref for n in w.nodes}:
                    nutzung[k] = nutzung.get(k, 0) + 1

    Zaehler().apply_file(str(pfad), filters=[osmium.filter.KeyFilter("highway", "railway")])
    return {k for k, v in nutzung.items() if v >= 2}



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
            wi = werte.setdefault((type(v).__name__, v), len(werte))
            zuordnung += [ki, wi]
        aus.append(feld(2, feld(2, b"".join(varint(x) for x in zuordnung)) + varint(3 << 3) + varint(typ) + feld(4, befehle)))
    daten = varint(15 << 3) + varint(2) + feld(1, name.encode())
    daten += b"".join(aus)
    daten += b"".join(feld(3, k.encode()) for k in schluessel)
    for _typ, v in werte:
        if isinstance(v, bool):
            daten += feld(4, varint(7 << 3) + varint(1 if v else 0))  # bool_value
        elif isinstance(v, int):
            daten += feld(4, varint(5 << 3) + varint(v))      # uint_value
        else:
            daten += feld(4, feld(1, str(v).encode()))
    daten += varint(5 << 3) + varint(EXTENT)
    return feld(3, daten)


def zuschneiden(punkte, rand):
    """Linie in Kachelkoordinaten auf [-rand, EXTENT+rand]² zuschneiden → Liste von Teillinien (Liang-Barsky je Strecke)."""
    lo, hi = -rand, EXTENT + rand
    teile, aktuell = [], []
    for (x0, y0), (x1, y1) in zip(punkte, punkte[1:]):
        dx, dy, u0, u1 = x1 - x0, y1 - y0, 0.0, 1.0
        ok = True
        for p_, q_ in ((-dx, x0 - lo), (dx, hi - x0), (-dy, y0 - lo), (dy, hi - y0)):
            if p_ == 0:
                if q_ < 0:
                    ok = False
                    break
            else:
                r = q_ / p_
                if p_ < 0:
                    u0 = max(u0, r)
                else:
                    u1 = min(u1, r)
        if not ok or u0 > u1:
            if len(aktuell) >= 2:
                teile.append(aktuell)
            aktuell = []
            continue
        a_ = (round(x0 + u0 * dx), round(y0 + u0 * dy))
        b_ = (round(x0 + u1 * dx), round(y0 + u1 * dy))
        if aktuell and aktuell[-1] == a_:
            aktuell.append(b_)
        else:
            if len(aktuell) >= 2:
                teile.append(aktuell)
            aktuell = [a_, b_]
        if u1 < 1.0:
            teile.append(aktuell)
            aktuell = []
    if len(aktuell) >= 2:
        teile.append(aktuell)
    return teile


def kacheln_bauen(linien, flaechen, zoom, markierungen=(), strassen=()):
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
    for kind, punkte, extra in markierungen:
        flaeche = kind == "platz"
        for x, y in kacheln_von(punkte):
            befehle = ring_befehle(px(punkte, zoom, x, y)) if flaeche else linie_befehle(px(punkte, zoom, x, y))
            if befehle:
                tags = {"kind": kind}
                if extra is not None:
                    tags["b"] = str(extra[0])
                    tags["klasse"] = extra[1]
                sammlung.setdefault((x, y), {"u": [], "i": []}).setdefault("m", []).append((3 if flaeche else 2, befehle, tags))
    for merkmale, punkte in strassen:
        kxy = [kachel_xy(lon, lat, zoom) for lon, lat in punkte]
        for x, y in kacheln_von(punkte):
            for teil in zuschneiden([((kx - x) * EXTENT, (ky - y) * EXTENT) for kx, ky in kxy], PUFFER):
                befehle = linie_befehle(teil)
                if befehle:
                    sammlung.setdefault((x, y), {"u": [], "i": []}).setdefault("s", []).append((2, befehle, merkmale))
    ergebnis = {}
    for ort, inhalt in sammlung.items():
        daten = b""
        if inhalt["u"]:
            daten += ebene("uebergaenge", inhalt["u"])
        if inhalt["i"]:
            daten += ebene("inseln", inhalt["i"])
        if inhalt.get("m"):
            daten += ebene("markierungen", inhalt["m"])
        if inhalt.get("s"):
            daten += ebene("strassen", inhalt["s"])
        ergebnis[ort] = daten
    return ergebnis


def schreiben(ziel, linien, flaechen, zaehler, quelle, markierungen=(), strassen=()):
    ziel = Path(ziel)
    if ziel.exists():
        ziel.unlink()
    db = sqlite3.connect(ziel)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    anzahl = 0
    for zoom in ZOOMS:
        for (x, y), daten in sorted(kacheln_bauen(linien, flaechen, zoom, markierungen, strassen).items()):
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
        {"id": "inseln", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String"}},
        {"id": "markierungen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String", "b": "String", "klasse": "String"}},
        {"id": "strassen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1],
         "fields": {"kind": "String", "tunnel": "Boolean", "bridge": "Boolean", "service": "String"}}]}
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
    argumente = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(argumente) != 2:
        sys.exit(__doc__)
    anfang = time.time()
    linien, flaechen, zaehler = lesen(argumente[0])
    markierungen, strassen, geteilt = [], [], None
    if "--markierungen" in sys.argv or "--kurven" in sys.argv:
        geteilt = geteilte_knoten(argumente[0])
    if "--kurven" in sys.argv:
        strassen = strassen_lesen(argumente[0], geteilt)
        zaehler["strassen"] = len(strassen)
        print(f"  Straßen und Gleise geglättet (Kurven): {len(strassen)}")
    if "--markierungen" in sys.argv:
        markierungen, zm = markierungen_lesen(argumente[0], geteilt)
        zaehler.update({f"m_{k}": v for k, v in zm.items()})
        print(f"  Markierungen (Stufe C, Entwurf): {zm}")
    meta = schreiben(argumente[1], linien, flaechen, zaehler, argumente[0], markierungen, strassen)
    groesse = Path(argumente[1]).stat().st_size
    print(f"  Straßenraum: {meta['uebergaenge']} Übergänge (zebra {meta['zebra']}, ampel {meta['ampel']}, markiert "
          f"{meta['markiert']}, davon aus Punkten errechnet {meta['errechnet']}), {meta['inseln']} Inseln, "
          f"{meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, {time.time() - anfang:.0f} s")


if __name__ == "__main__":
    main()
