"""Straßenraum für die Karte (W90 Stufe B): Übergänge (Zebrastreifen, Ampel-Querungen, markierte Übergänge) und
Verkehrsinseln als Vektorkacheln aus den OSM-Rohdaten eines Landes – Datei `strassenraum.mbtiles` im Länderpaket
(neben gebaeude.mbtiles). Die App zeichnet daraus ab Zoom 17 weiße Zebrastreifen quer über die Fahrbahn, Furten
an Ampeln und helle Inseln, mit --markierungen dazu Fahrbahn, Leit- und Haltelinien und Pfeile, mit --kurven runde Kurven.

    python3 werkzeuge/strassenraum.py [--markierungen] [--kurven] [--pfeilform=linie|rms|apple] <rohdaten.osm.pbf> <strassenraum.mbtiles>

Ebenen (nur Zoom 16; MapLibre zeichnet darüber mit dieser Kachel weiter):
  uebergaenge  Linien quer über die Fahrbahn, von Bord zu Bord – je gequerter Fahrbahn ein Stück, nichts auf Gehweg,
               Mittelinsel und Gleisen (15.12.2026: vorher der ganze Weg footway=crossing von Gehweg zu Gehweg)
      kind  „zebra“ (crossing:markings=zebra/ladder, crossing=zebra oder crossing_ref=zebra), „ampel“ (crossing=traffic_signals),
            „markiert“ (sonstige Markierung: marked, dashes, lines, surface …, auch crossing=uncontrolled ohne Angabe);
            unmarkierte Übergänge fehlen
      syn   1, wenn die Linie aus einem Punkt (highway=crossing auf der Fahrbahn) errechnet ist: rechtwinklig zur
            Fahrbahn. Ohne syn: aus einem Weg footway=crossing – rechtwinklig, wenn er höchstens 25° davon abweicht,
            sonst in seiner Richtung (schiefe Kreuzung). Länge immer die Breite des Fahrbahnbands (band_m).
  inseln       Flächen area:highway=traffic_island und traffic_calming=island (geschlossene Wege, bis 5 000 m²);
      kind  „insel“
  markierungen, strassen   Stufe C, siehe unten (--markierungen, --kurven)
      bau   1 in markierungen (fahrbahn, platz) und strassen: Baustelle (highway=construction mit construction=<Autostraße>,
            seit 15.12.2026, F272). Band in der Breite der Straßenart, Linie in der Ebene strassen (kind = die Straßenart),
            keine Leit-, Rad-, Halte- und Pfeilmarkierungen. Ältere Apps kennen bau nicht und zeichnen eine normale Fahrbahn.
Weggelassen mit Grund: Gleise in den Übergängen (die Grundkarte hat Tram und Bahn schon vollständig),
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
    ref = (tags.get("crossing_ref") or "").lower()
    if teile & {"zebra", "ladder"} or typ == "zebra" or (ref == "zebra" and typ not in ("unmarked", "informal", "no", "traffic_signals")
                                                          and not teile & {"no", "none"}):
        return "zebra"
    if typ in ("traffic_signals", "light_controlled") or tags.get("crossing:signals") == "yes":
        return "ampel"
    if typ == "marked" or (teile - {"no", "none"} and typ not in ("unmarked", "informal", "no")):
        return "markiert"
    # crossing=uncontrolled: nach dem OSM-Wiki ein Übergang ohne Ampel, in Deutschland fast immer mit Markierung (in Berlin
    # tragen knapp die Hälfte dieser Punkte ausdrücklich Zebra/Streifen); ohne Angabe darum „markiert“, nie „zebra“ (A1, 15.12.2026)
    if typ == "uncontrolled" and not teile & {"no", "none"}:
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

_WEG_SCHLUESSEL = ("highway", "lanes", "lanes:forward", "lanes:backward", "oneway", "junction", "turn:lanes",
                   "turn:lanes:forward", "turn:lanes:backward", "cycleway", "cycleway:left", "cycleway:right",
                   "cycleway:both", "cycleway:left:lane", "cycleway:right:lane", "cycleway:both:lane", "cycleway:lane", "width", "tunnel", "bridge", "covered", "area", "footway", "crossing",
                   "crossing:markings", "crossing:signals", "crossing_ref")
_KNOTEN_SCHLUESSEL = ("highway", "crossing", "crossing:markings", "crossing:signals", "crossing_ref", "traffic_signals:direction",
                      "direction")


def sammeln(pfad):
    """Ein Durchgang durch die OSM-Rohdaten → alles, was Übergänge und Markierungen brauchen (ohne Geometrie-Regeln):
    knoten     {id: (lon, lat, tags)} der Punkte highway=crossing / traffic_signals / stop
    strassen   [(tags, [id …], [(lon, lat) …])] der Autostraßen ohne Zufahrten
    zufahrten  dasselbe für highway=service, nur wenn ein Übergangspunkt darauf liegt
    querungen  dasselbe für Wege footway=crossing
    inseln     [[(lon, lat) …]] Ringe
    Wege stehen in der Datei nach den Punkten, darum reicht ein Durchgang."""
    import osmium

    roh = {"knoten": {}, "strassen": [], "zufahrten": [], "querungen": [], "inseln": [], "inseln_zu_gross": 0}
    knoten = roh["knoten"]

    def auswahl(tags, schluessel):
        aus = {}
        for k in schluessel:
            v = tags.get(k)
            if v is not None:
                aus[k] = v
        return aus

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            if n.tags.get("highway") in ("crossing", "traffic_signals", "stop") and n.location.valid():
                knoten[n.id] = (n.location.lon, n.location.lat, auswahl(n.tags, _KNOTEN_SCHLUESSEL))

        def way(self, w):
            t = w.tags
            hw = t.get("highway")
            if t.get("footway") == "crossing":
                if unterirdisch(t):
                    return
                lage = [(p.ref, (p.lon, p.lat)) for p in w.nodes if p.location.valid()]
                if len(lage) >= 2:
                    roh["querungen"].append((auswahl(t, _WEG_SCHLUESSEL), [r for r, _ in lage], [o for _, o in lage]))
                return
            if t.get("area:highway") == "traffic_island" or t.get("traffic_calming") == "island":
                if w.is_closed() and len(w.nodes) >= 4:
                    ring = [(p.lon, p.lat) for p in w.nodes if p.location.valid()][:-1]
                    if len(ring) >= 3:
                        if flaeche_qm(ring) <= INSEL_MAX_QM:
                            roh["inseln"].append(ring)
                        else:
                            roh["inseln_zu_gross"] += 1
                return
            # F272 (15.12.2026): Baustellen – highway=construction + construction=<Straßenart> – gelten als Straße dieser Art,
            # gekennzeichnet mit bau=1 (Band und Linie, aber keine Markierungen)
            bau = bau_art(t) is not None and t.get("area") != "yes"
            if bau:
                hw = bau_art(t)
            if hw in KLASSE_M:
                if hw == "service" and not any(p.ref in knoten for p in w.nodes):
                    return
                lage = [(p.ref, (p.lon, p.lat)) for p in w.nodes if p.location.valid()]
                if len(lage) >= 2:
                    merk = auswahl(t, _WEG_SCHLUESSEL)
                    if bau:
                        merk["highway"], merk["bau"] = hw, 1
                    roh["zufahrten" if hw == "service" else "strassen"].append(
                        (merk, [r for r, _ in lage], [o for _, o in lage]))

    Leser().apply_file(str(pfad), locations=True, filters=[osmium.filter.KeyFilter(
        "highway", "footway", "area:highway", "traffic_calming")])
    return roh


# F274 (15.12.2026): Radfahrstreifen (cycleway[:left|:right|:both]=lane, auch advisory: OSM zählt Radstreifen nicht zu lanes)
# liegen neben den Fahrstreifen und machen das Band um je RAD_M breiter (1,6 m Streifen plus 0,25 m Breitstrich).
RAD_M = 1.85
RAD_LINIE_M = 0.25
RAD_STUECK_M = 100.0            # Radfahrstreifen-Flächen werden in Stücken dieser Länge geschrieben
STRICH_HALB_M = 0.15            # halbe Strichbreite der Pfeile (0,3 m)
PFEIL_RAND_M = 0.5              # so weit bleibt ein Pfeil von den Linien seines Fahrstreifens


def pfeil_versatz(links, rechts, lo, hi):
    """Seitlicher Versatz (m, positiv = rechts der Fahrtrichtung), der einen Pfeil mit der Ausdehnung [links, rechts] (zur
    Pfeilachse) in den erlaubten Bereich [lo, hi] schiebt; passt er nicht hinein, steht er mittig im Bereich."""
    if rechts - links > hi - lo:
        return (lo + hi) / 2 - (links + rechts) / 2
    if rechts > hi:
        return hi - rechts
    if links < lo:
        return lo - links
    return 0.0


SCHUTZ = ("schutz",)            # Zusatz an rad und radstreifen: Schutzstreifen (gestrichelt, Teil der Fahrbahn, Z. 340)


def rad_seiten(tags):
    """{Seite: „lane“ | „advisory“} in Richtung des OSM-Wegs: Seiten mit Radfahrstreifen („lane“, durchgezogen, auch
    exclusive und ohne Angabe) und Schutzstreifen („advisory“, gestrichelt)."""
    eins = einbahn(tags)
    aus = {}
    for seite in ("left", "right"):
        if tags.get(f"cycleway:{seite}") == "lane" or tags.get("cycleway:both") == "lane" \
                or (tags.get("cycleway") == "lane" and (seite == "right" or not eins)):
            art_ = tags.get(f"cycleway:{seite}:lane") or tags.get("cycleway:both:lane") or tags.get("cycleway:lane")
            aus[seite] = "advisory" if art_ == "advisory" else "lane"
    return aus


def band_m(tags):
    """Breite des Fahrbahnbands, wie es die Karte zeichnet: Fahrstreifen × 3,25 m, mindestens die Klassenbreite; None =
    keine Autostraße. Übergänge und Haltelinien richten sich danach – sie enden am Rand des gezeichneten Bands."""
    klasse = KLASSE_M.get(tags.get("highway"))
    if klasse is None:
        return None
    if tags.get("bau"):               # Baustelle: die Spurangaben gelten erst nach der Bauzeit – Breite der Straßenart
        return klasse
    sp = spuren(tags)
    return (max(klasse, sum(sp) * SPUR_M) if sp else klasse) + RAD_M * len(rad_seiten(tags))


# Übergänge enden am Fahrbahnrand (Nutzerin 14.12.2026: „stehen über die Straße hinaus oder sind schräg“). Ein Weg
# footway=crossing läuft in OSM von Gehweg zu Gehweg, oft über Mittelinseln und Gleise hinweg – gezeichnet wird je
# gequerter Fahrbahn ein eigenes Stück von Bord zu Bord. Weicht der Weg höchstens QUER_GRAD vom rechten Winkel ab, liegt
# das Stück rechtwinklig zur Fahrbahn (Zeichenungenauigkeit); bei schiefen Kreuzungen bleibt die Richtung des Wegs.
QUER_GRAD = 25.0
SCHIEF_GRAD = 60.0          # schiefer als das: kein Übergang (der Weg läuft fast längs der Fahrbahn)


def _einheit(a, b, my, mx):
    dx, dy = (b[0] - a[0]) * mx, (b[1] - a[1]) * my
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 0.01 else None


def fahrbahn_an(eintraege):
    """Achse (Einheitsvektor, Meter) und Bandbreite der Fahrbahn an einem Punkt aus den Wegen, die ihn tragen:
    eintraege [(breite, vorher, ort, nachher)]. Ein durchlaufender Weg oder zwei Wege, die dort aneinanderstoßen und
    geradeaus weiterlaufen; an Einmündungen und Kreuzungen None."""
    if len(eintraege) == 1:
        breite, vor, ort, nach = eintraege[0]
        r = richtung(vor, ort, nach)
        if r is None:
            return None
        n = math.hypot(*r)
        return (r[0] / n, r[1] / n), breite
    if len(eintraege) == 2 and all((e[1] is None) != (e[3] is None) for e in eintraege):
        ort = eintraege[0][2]
        my, mx = meter_je_grad(ort[1])
        weg = [_einheit(ort, e[1] if e[1] is not None else e[3], my, mx) for e in eintraege]
        if None in weg:
            return None
        if weg[0][0] * weg[1][0] + weg[0][1] * weg[1][1] > -0.77:      # Knick über 40°: keine durchgehende Fahrbahn
            return None
        ax, ay = weg[1][0] - weg[0][0], weg[1][1] - weg[0][1]
        n = math.hypot(ax, ay)
        return (ax / n, ay / n), (eintraege[0][0] + eintraege[1][0]) / 2
    return None


def querung_linie(ort, achse, breite, lauf):
    """Übergang über eine Fahrbahn: (Linie [(lon, lat), (lon, lat)], Richtung, schief) oder None. achse: Einheitsvektor
    der Fahrbahn, breite: Bandbreite (m), lauf: Einheitsvektor des Übergangswegs oder None (dann rechtwinklig)."""
    nx, ny = -achse[1], achse[0]
    if lauf is None:
        return quer_linie(ort[0], ort[1], achse, breite), (nx, ny), False
    cos = lauf[0] * nx + lauf[1] * ny
    if cos < 0:
        lauf, cos = (-lauf[0], -lauf[1]), -cos
    if cos >= math.cos(math.radians(QUER_GRAD)):
        return quer_linie(ort[0], ort[1], achse, breite), (nx, ny), False
    if cos < math.cos(math.radians(SCHIEF_GRAD)):
        return None
    my, mx = meter_je_grad(ort[1])
    halb = breite / 2 / cos
    dx, dy = lauf[0] * halb / mx, lauf[1] * halb / my
    return [(ort[0] - dx, ort[1] - dy), (ort[0] + dx, ort[1] + dy)], lauf, True


def uebergaenge_bauen(roh):
    """→ (linien, flaechen, zaehler, furten). linien: [(kind, syn, [(lon, lat), …])]; furten: {Knoten: (kind, Richtung,
    schief)} der gezeichneten Übergänge – danach richten sich die Haltelinien."""
    knoten = roh["knoten"]
    z = {"knoten": 0, "wege": 0, "errechnet": 0, "inseln": len(roh["inseln"]), "inseln_zu_gross": roh["inseln_zu_gross"],
         "ohne_art": 0, "ohne_fahrbahn": 0, "zu_schief": 0, "doppelt": 0}
    punkt_art = {}
    for k, (_lon, _lat, t) in knoten.items():
        if t.get("highway") == "crossing":
            a = art(t)
            if a:
                punkt_art[k] = a
                z["knoten"] += 1
    wichtig = set(punkt_art)
    for _t, refs, _p in roh["querungen"]:
        wichtig.update(refs)
    trage = {}         # Knoten → [(breite, vorher, ort, nachher)] der Fahrbahnen, die ihn tragen
    for t, refs, punkte in roh["strassen"] + roh["zufahrten"]:
        if unterirdisch(t) or t.get("area") == "yes":
            continue
        breite = band_m(t)
        for i, ref in enumerate(refs):
            if ref in wichtig:
                trage.setdefault(ref, []).append((breite, punkte[i - 1] if i > 0 else None, punkte[i],
                                                  punkte[i + 1] if i + 1 < len(punkte) else None))
    # Wege: je gequerter Fahrbahn ein Stück; die Art kommt vom Weg oder von seinen Punkten
    weg_knoten, stelle = set(), {}      # stelle: Knoten → [Art, [Nachbarpunkte auf Übergangswegen]]
    for t, refs, punkte in roh["querungen"]:
        a = art(t)
        for k in refs:
            if k in punkt_art:
                a = staerker(a, punkt_art[k])
        weg_knoten.update(refs)
        if not a:
            z["ohne_art"] += 1
            continue
        z["wege"] += 1
        getroffen = False
        for i, k in enumerate(refs):
            if k not in trage:
                continue
            getroffen = True
            e = stelle.setdefault(k, [a, []])
            e[0] = staerker(e[0], a)
            e[1] += [p for p in (punkte[i - 1] if i > 0 else None, punkte[i + 1] if i + 1 < len(punkte) else None)
                     if p is not None]
        if not getroffen:
            z["ohne_fahrbahn"] += 1
    linien, furten = [], {}
    for k, (a, nachbarn) in stelle.items():
        fb = fahrbahn_an(trage[k])
        if fb is None:
            z["ohne_fahrbahn"] += 1
            continue
        ort = trage[k][0][2]
        my, mx = meter_je_grad(ort[1])
        lauf = _einheit(nachbarn[0], nachbarn[1], my, mx) if len(nachbarn) >= 2 else _einheit(ort, nachbarn[0], my, mx)
        q = querung_linie(ort, fb[0], fb[1], lauf)
        if q is None:
            z["zu_schief"] += 1
            continue
        linien.append((a, 0, q[0]))
        furten[k] = (a, q[1], q[2])
    # Punkte ohne Übergangsweg auf einer durchgehenden Fahrbahn: Linie quer zur Fahrbahn – außer dicht neben einem
    # Übergang aus einem Weg (Radfurt neben der Fußgängerfurt: die rechtwinklige Linie kreuzte sonst die schiefe Furt)
    belegt = {}
    for k in furten:
        ort = trage[k][0][2]
        my, mx = meter_je_grad(ort[1])
        belegt.setdefault((int(ort[0] * mx // 20), int(ort[1] * my // 20)), []).append(ort)
    for k, a in punkt_art.items():
        if k in weg_knoten or k not in trage:
            continue
        fb = fahrbahn_an(trage[k])
        if fb is None:
            continue
        ort = trage[k][0][2]
        my, mx = meter_je_grad(ort[1])
        cx, cy = int(ort[0] * mx // 20), int(ort[1] * my // 20)
        if any(math.hypot((o[0] - ort[0]) * mx, (o[1] - ort[1]) * my) < 8.0
               for i in (-1, 0, 1) for j in (-1, 0, 1) for o in belegt.get((cx + i, cy + j), ())):
            z["doppelt"] += 1
            continue
        q = querung_linie(ort, fb[0], fb[1], None)
        linien.append((a, 1, q[0]))
        furten[k] = (a, q[1], False)
        z["errechnet"] += 1
    return linien, list(roh["inseln"]), z, furten


def lesen(pfad, roh=None):
    """OSM → (linien, flaechen, zaehler). linien: [(kind, syn, [(lon, lat), …])], flaechen: [[(lon, lat), …]]."""
    linien, flaechen, z, _furten = uebergaenge_bauen(roh if roh is not None else sammeln(pfad))
    return linien, flaechen, z


# ---------- Stufe C: Fahrbahnmarkierungen ----------
# Aus den Spurangaben der Straßen (lanes, lanes:forward/backward, turn:lanes, cycleway=lane) und den Ampeln:
#   fahrbahn   die Fahrbahn in echter Breite (Fahrstreifen × 3,25 m, mindestens die Klassenbreite des Stils, dazu 1,85 m je
#              Radfahrstreifen), Feld „b“ (m)
#   platz      Flächen: runde Kreuzungsfläche und der Auslauf, wo die Fahrbahn breiter oder schmaler wird; an Gabelungen (eine Straße mit
#              Gegenverkehr geht in zwei Richtungsfahrbahnen über, F275) ein geglätteter Trichter statt der runden Fläche
#   leit       Leitlinie zwischen Fahrstreifen derselben Richtung (gestrichelt)
#   mitte      Linie zwischen den Richtungen (gestrichelt; ab 4 Fahrstreifen durchgezogen: „mitte-voll“)
#   rad        Radfahrstreifen am Rand (durchgezogen): Linie an der Grenze zwischen Autoteil und Radfahrstreifen (F274);
#              schutz=1: Schutzstreifen (cycleway:…:lane=advisory), in echt gestrichelt – der Stil strichelt die Linie (A6)
#   pfeil-flaeche  Pfeile als gefüllte Flächen statt Strichen, nur mit --pfeilform=rms|apple (Vorschau F279, nicht im Standard)
#   radstreifen  Fläche des Radfahrstreifens (1,85 m breit, neben dem Autoteil; das Band ist um ihn breiter), damit der Stil sie färben kann
#   halt       Haltelinie vor einer Ampel-Querung bzw. an einer Ampel mit Richtung
#   pfeil      Richtungspfeile aus turn:lanes vor der Haltelinie (als Linien gezeichnet, keine Symbole nötig)
# Maßstab ist die Wirklichkeit (Abgleich mit Verkehrszeichenplänen, 15.12.2026): Die Haltelinie liegt rechtwinklig zur
# Fahrstreifenachse, nur über die Fahrstreifen der eigenen Richtung und vor der Fußgängerfurt; Leit- und Mittellinien
# enden an der Haltelinie und laufen nicht über Furten, Zebrastreifen und Kreuzungsflächen; Pfeile stehen vor der
# Haltelinie; wo sich zwei Fahrbahnen überdecken (Gabelung, Einmündung), gibt es keine Linien.
SPUR_M = 3.25
MARKIERT = {"primary", "secondary", "tertiary", "trunk", "motorway", "primary_link", "secondary_link", "tertiary_link",
            "trunk_link", "motorway_link"}
HALT_VOR_M = 3.5            # Mitte der Haltelinie vor der Mitte der Furt: halbe Furt 2 m, Abstand ≥ 1 m, halbe Linie
ZEBRA_FREI_M = 2.5          # so weit vor und hinter der Mitte eines Zebrastreifens keine Längslinien
NAH_M = 30.0                # Furt und Kreuzung, die höchstens so weit auseinander liegen, gehören zusammen
PFEIL_VOR_M = 6.0           # Pfeilspitze vor der Haltelinie
STRICH_M = 9.0              # Leitlinie innerorts: 3 m Strich, 6 m Lücke
STUECK_MAX_M = 33 * STRICH_M  # längere Linien werden geteilt (Kachelkoordinaten laufen sonst über, 15.12.2026)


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


def zufahrt_achse(xy, s, wo, vorwaerts, lang=6.0):
    """(Punkt, Fahrtrichtung) an der Stelle wo für den Verkehr, der dort ankommt: die Richtung ist die Sehne über die
    letzten `lang` Meter der Zufahrt – nicht das kurze Wegstück an der Stelle, das an Furten und Knicken oft schräg zur
    Fahrstreifenachse liegt (Haltelinien standen sonst schief). Liegt wo bis 8 m vor dem Anfang oder hinter dem Ende des
    Wegs (der Weg ist an der Furt geteilt), wird gerade verlängert."""
    ende = s[-1]
    if wo < -8.0 or wo > ende + 8.0 or ende < 1.0:
        return None
    vz = 1.0 if vorwaerts else -1.0
    innen = min(max(wo, 0.0), ende)
    hinten = min(max(innen - vz * lang, 0.0), ende)
    if abs(hinten - innen) >= 1.0:
        a, b = punkt_bei(xy, s, hinten), punkt_bei(xy, s, innen)
    else:                                            # am Wegrand: die Sehne nach vorn nehmen
        a, b = punkt_bei(xy, s, innen), punkt_bei(xy, s, min(max(innen + vz * lang, 0.0), ende))
    ort = punkt_bei(xy, s, innen)
    if a is None or b is None or ort is None:
        return None
    ux, uy = b[0][0] - a[0][0], b[0][1] - a[0][1]
    n = math.hypot(ux, uy)
    if n < 0.5:
        return None
    ux, uy = ux / n, uy / n
    ueber = (wo - innen) * vz                        # in Fahrtrichtung über das Wegende hinaus (oder davor)
    return (ort[0][0] + ux * ueber, ort[0][1] + uy * ueber), (ux, uy)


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
        # der Abbiegeast bleibt im 3,25 m breiten Fahrstreifen (mit 1,9 m ragte er 0,2 m über die Linie)
        lang = 1.9 if schraeg else 1.45
        tip = (a[0] + rx * lang, a[1] + ry * lang)
        linien.append([a, tip])
        linien += kopf(tip, rx, ry)
    return linien


# ---------- F279 (15.12.2026): Pfeile als gefüllte Flächen – Vorschau, Standard bleibt die Linienform ----------
# Drei Formen (Schalter --pfeilform=linie|rms|apple, Standard linie = die heutigen Strichfiguren):
#   rms    nach den Richtlinien für Markierungen (RMS, Zeichen 297): schlanker Schaft, gefüllte Spitze, geschwungener
#          Abbiegeast. Länge 5 m (innerorts; so auch in Herstellerkatalogen, z. B. Ziegler 5000 mm). Die übrigen Maße
#          (Schaft 0,25 m, Spitze 1,1 m breit und 1,3 m lang, Abbiegewinkel 38°/20°) sind eine SCHÄTZUNG: der Text der RMS
#          ließ sich nicht abrufen; vor der Übernahme mit dem Maßblatt der RMS (FGSV, Teil 1, Pfeile) abgleichen.
#   apple  kürzer und kräftiger wie in Apple Karten: Länge 3,4 m, Schaft 0,5 m, Spitze 1,4 m breit und 1,1 m lang (Schätzung
#          nach dem Bildeindruck, keine Messung).
# Die Flächen kommen als kind „pfeil-flaeche“ (ein Ring je Teil des Pfeils) in die Ebene markierungen; ein älterer Stil
# kennt die Art nicht und zeichnet nichts – darum bleibt der Standard bis zur Wahl die Linienform.
PFEIL_FORMEN = {
    "rms": {"laenge": 5.0, "schaft": 0.25, "spitze_b": 1.1, "spitze_l": 1.3, "wurzel": 3.0,
            "ast": {"links": 38.0, "schraeg": 20.0}, "basis": {"links": (1.2, 0.55), "schraeg": (1.4, 0.30)}},
    "apple": {"laenge": 3.4, "schaft": 0.5, "spitze_b": 1.4, "spitze_l": 1.1, "wurzel": 2.0,
              "ast": {"links": 40.0, "schraeg": 22.0}, "basis": {"links": (0.9, 0.5), "schraeg": (1.2, 0.3)}},
}


def _bezier(p0, p1, p2, p3, n=12):
    return [tuple((1 - u) ** 3 * a + 3 * (1 - u) ** 2 * u * b + 3 * (1 - u) * u * u * c + u ** 3 * d
                  for a, b, c, d in zip(p0, p1, p2, p3)) for u in (j / n for j in range(n + 1))]


def _pfeil_ring(pfad, breite, spitze_b, spitze_l):
    """Pfeil aus einer Mittellinie (f, q) mit Schaftbreite und gefüllter Spitze am Ende → ein Ring (f, q)."""
    a, b = pfad[-2], pfad[-1]
    n = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    d = ((b[0] - a[0]) / n, (b[1] - a[1]) / n)
    senkrecht = (-d[1], d[0])
    spitze = (b[0] + d[0] * spitze_l, b[1] + d[1] * spitze_l)
    seite_a, seite_b = versetzen(pfad, -breite / 2), versetzen(pfad, breite / 2)      # versetzen: positiv = rechts; hier (f, q) mit q nach links
    ecke_a = (b[0] + senkrecht[0] * spitze_b / 2, b[1] + senkrecht[1] * spitze_b / 2)
    ecke_b = (b[0] - senkrecht[0] * spitze_b / 2, b[1] - senkrecht[1] * spitze_b / 2)
    return seite_a + [ecke_a, spitze, ecke_b] + seite_b[::-1]


def pfeil_flaechen(spitze, u, art, form):
    """Richtungspfeil als gefüllte Flächen (lokale Meter): Liste von Ringen. Spitze bei `spitze`, Laufrichtung u, form
    „rms“ oder „apple“, art wie bei pfeil() (left, through, right, slight_left, through;right …)."""
    m = PFEIL_FORMEN[form]
    ux, uy = u
    rx, ry = uy, -ux                          # rechts der Fahrtrichtung

    def ab(punkte):
        return [(spitze[0] + ux * f + rx * q, spitze[1] + uy * f + ry * q) for f, q in punkte]

    teile = [t.strip() for t in art.split(";") if t.strip() and t.strip() != "none"]
    gerade = any(t in ("through", "merge_to_left", "merge_to_right") for t in teile)
    aeste = [(-1 if "left" in t else 1, t.startswith("slight")) for t in teile
             if ("left" in t or "right" in t) and not t.startswith("merge")]
    if not gerade and not aeste:
        return []
    laenge, schaft = m["laenge"], m["schaft"]
    ringe = []
    if gerade:
        ringe.append(_pfeil_ring([(-laenge, 0.0), (-m["spitze_l"], 0.0)], schaft, m["spitze_b"], m["spitze_l"]))
    wurzel = -m["wurzel"]                                     # hier geht der Abbiegeast vom Schaft ab
    for seite, schraeg in aeste:
        if gerade:                                            # neben dem Geradeauspfeil: Spitze etwas dahinter und daneben
            winkel = math.radians(m["ast"]["schraeg"])
            ende = (-(m["spitze_l"] + 0.9), seite * (m["spitze_b"] / 2 + 0.45))
        else:
            winkel = math.radians(m["ast"]["schraeg" if schraeg else "links"])
            bf, bq = m["basis"]["schraeg" if schraeg else "links"]
            ende = (-bf, seite * bq)                          # Fuß der Spitze
        richtung = (math.cos(winkel), seite * math.sin(winkel))
        ab_f = max(ende[0] - 1.8, -laenge + 0.6) if gerade else wurzel                # Abzweig weit genug hinter dem Fuß der Spitze
        kurve = _bezier((ab_f, 0.0), (ab_f + 1.0, 0.0), (ende[0] - richtung[0], ende[1] - richtung[1]), ende)
        # ohne Geradeauspfeil läuft der Schaft in demselben Ring bis zur Wurzel (keine Überlappung zweier Flächen)
        pfad = [(-laenge, 0.0)] + kurve if not gerade and len(aeste) == 1 else kurve
        ringe.append(_pfeil_ring(pfad, schaft, m["spitze_b"], m["spitze_l"]))
    if len(aeste) == 2 and not gerade:                        # links und rechts: der Schaft kommt einmal für beide
        ringe.insert(0, [(-laenge, -schaft / 2), (wurzel + 0.1, -schaft / 2), (wurzel + 0.1, schaft / 2), (-laenge, schaft / 2)])
    return [ab(ring) for ring in ringe]


def frei_stuecke(ende, sperren):
    """[0, ende] ohne die gesperrten Abschnitte → [(von, bis)]."""
    frei, alt = [], 0.0
    for a, b in sorted(sperren):
        if a > alt:
            frei.append((alt, min(a, ende)))
        alt = max(alt, b)
        if alt >= ende:
            break
    if alt < ende:
        frei.append((alt, ende))
    return [(a, b) for a, b in frei if b - a >= 0.5]


def haltelinie(mitte, u, von, bis, furt=None):
    """Haltelinie in lokalen Metern: `mitte` auf der Wegachse, u Fahrtrichtung, von … bis seitlicher Bereich (m, positiv =
    rechts der Fahrtrichtung). Rechtwinklig zur Fahrtrichtung; an einer schiefen Furt (Richtung `furt`) gleichlaufend
    mit ihr, wie auf schiefen Kreuzungen markiert."""
    rx, ry = u[1], -u[0]
    if furt is not None:
        cos = furt[0] * rx + furt[1] * ry
        if cos < 0:
            furt, cos = (-furt[0], -furt[1]), -cos
        return [(mitte[0] + furt[0] * von / cos, mitte[1] + furt[1] * von / cos),
                (mitte[0] + furt[0] * bis / cos, mitte[1] + furt[1] * bis / cos)]
    return [(mitte[0] + rx * von, mitte[1] + ry * von), (mitte[0] + rx * bis, mitte[1] + ry * bis)]


# ---------- F275 (15.12.2026): Gabelung – ein breites Band geht in zwei Richtungsfahrbahnen über ----------
# Wo eine Straße mit Gegenverkehr in zwei Einbahn-Äste (Richtungsfahrbahnen) übergeht oder aus ihnen wieder zusammenläuft,
# gilt der Knoten mit drei Wegenden als Kreuzung und bekam eine runde Fläche auf einer stumpfen Kante, daneben die
# schmaleren Äste – „klobig“. Hier läuft stattdessen ein geglätteter Trichter vom breiten Band zu den Außenkanten der Äste.
GABEL_WINKEL = 65.0          # so weit dürfen die beiden Äste auseinanderlaufen (Grad; Kreisverkehre liegen darüber)
GABEL_GEGENUEBER = 55.0      # so weit darf die Straße von der genauen Gegenrichtung der Äste abweichen (Grad)
GABEL_MAX_M = 40.0           # der Trichter reicht höchstens so weit (bis die Bänder der Äste sich trennen)
GABEL_MIN_M = 6.0            # kürzere Äste: kein Trichter


def _unit(v):
    n = math.hypot(*v)
    return (v[0] / n, v[1] / n) if n > 1e-9 else None


def _ohne_doppelte_xy(xy):
    aus = []
    for p in xy:
        if not aus or math.hypot(p[0] - aus[-1][0], p[1] - aus[-1][1]) > 1e-6:
            aus.append(p)
    return aus


def gabel_trichter(strasse, ast_a, ast_b):
    """Trichter (Ring in lokalen Metern, Knoten bei (0, 0)) zwischen einer Straße mit Gegenverkehr und ihren zwei
    Richtungsfahrbahnen. Jeder Arm: (Linie vom Knoten weg [(x, y), …], Bandbreite). None, wenn es keine Gabelung ist:
    die Äste müssen weniger als GABEL_WINKEL auseinanderlaufen und die Straße ihnen (bis auf GABEL_GEGENUEBER) gegenüberliegen."""
    (pt, bt), (pa, ba), (pb, bb) = strasse, ast_a, ast_b
    pa, pb, pt = _ohne_doppelte_xy(pa), _ohne_doppelte_xy(pb), _ohne_doppelte_xy(pt)
    la, lb, lt = laengen(pa), laengen(pb), laengen(pt)
    if len(pa) < 2 or len(pb) < 2 or len(pt) < 2 or min(la[-1], lb[-1]) < GABEL_MIN_M or lt[-1] < 1.0:
        return None

    def bei(pfad, s, wo):
        return punkt_bei(pfad, s, min(max(wo, 0.0), s[-1] - 1e-7))

    def richtung_bei(pfad, s, wo, halb=1.5):
        a, b = bei(pfad, s, wo - halb), bei(pfad, s, wo + halb)
        return _unit((b[0][0] - a[0][0], b[0][1] - a[0][1])) if a and b else None

    da, db = richtung_bei(pa, la, 4.0, 4.0), richtung_bei(pb, lb, 4.0, 4.0)       # Sehne über die ersten 8 m
    d_t = richtung_bei(pt, lt, 0.0, 6.0)
    if da is None or db is None or d_t is None:
        return None
    if math.degrees(math.acos(max(-1.0, min(1.0, da[0] * db[0] + da[1] * db[1])))) >= GABEL_WINKEL:
        return None
    mitte = _unit((da[0] + db[0], da[1] + db[1]))
    if mitte is None or d_t[0] * mitte[0] + d_t[1] * mitte[1] > -math.cos(math.radians(GABEL_GEGENUEBER)):
        return None
    # Stelle, an der sich die Bänder der Äste trennen (Achsabstand ≥ halbe Breitensumme), höchstens GABEL_MAX_M
    grenze = min(GABEL_MAX_M, la[-1], lb[-1])
    ziel = (ba + bb) / 2
    s_trenn, wo = grenze, 2.0
    while wo <= grenze:
        x, y = bei(pa, la, wo)[0], bei(pb, lb, wo)[0]
        if math.hypot(x[0] - y[0], x[1] - y[1]) >= ziel:
            s_trenn = wo
            break
        wo += 1.0
    ka, kb = bei(pa, la, s_trenn), bei(pb, lb, s_trenn)
    ta, tb = richtung_bei(pa, la, s_trenn), richtung_bei(pb, lb, s_trenn)
    if ka is None or kb is None or ta is None or tb is None:
        return None
    # links/rechts in Fahrtrichtung der Straße in die Äste hinein (mitte)
    links = (-mitte[1], mitte[0])
    if (ka[0][0] - kb[0][0]) * links[0] + (ka[0][1] - kb[0][1]) * links[1] < 0:
        ast_l, ast_r = (pb, lb, bb), (pa, la, ba)
    else:
        ast_l, ast_r = (pa, la, ba), (pb, lb, bb)
    # Rand der Straße am Knoten: quer zu ihrer letzten Strecke (so endet ihr Band)
    quer = (-d_t[1], d_t[0])
    if quer[0] * links[0] + quer[1] * links[1] < 0:
        quer = (-quer[0], -quer[1])
    weiter = (-d_t[0], -d_t[1])                                     # die Straße läuft in die Gabel hinein weiter

    def aussen(ast, seite, wo):
        """Außenkante des Asts bei Länge wo (seite +1 links, −1 rechts)."""
        pfad, ls, b = ast
        pkt, t = bei(pfad, ls, wo), richtung_bei(pfad, ls, wo)
        return (pkt[0][0] - seite * t[1] * b / 2, pkt[0][1] + seite * t[0] * b / 2), pkt[0], t

    n = max(3, int(math.ceil(s_trenn / 1.5)))
    kante_l, kante_r, innen = [], [], None
    for j in range(n + 1):
        wo = s_trenn * j / n
        u = j / n
        w = u * u * (3 - 2 * u)                                    # sanfter Übergang: Tangente der Straße → Tangente der Äste
        for seite, ast, vorn, ziel in ((1, ast_l, (quer[0] * bt / 2, quer[1] * bt / 2), kante_l),
                                       (-1, ast_r, (-quer[0] * bt / 2, -quer[1] * bt / 2), kante_r)):
            e_ast, _p, _t = aussen(ast, seite, wo)
            e_str = (vorn[0] + weiter[0] * wo, vorn[1] + weiter[1] * wo)
            ziel.append(((1 - w) * e_str[0] + w * e_ast[0], (1 - w) * e_str[1] + w * e_ast[1]))
    # Innenpunkt: wo sich die inneren Kanten der Äste bei s_trenn berühren
    (el, pl_, tl_), (er, pr_, tr_) = aussen(ast_l, -1, s_trenn), aussen(ast_r, 1, s_trenn)
    innen = ((el[0] + er[0]) / 2, (el[1] + er[1]) / 2)
    return kante_l + [innen] + kante_r[::-1]


class _Gitter:
    """Wegstücke aller Fahrbahnen nach Zellen (etwa 55 m): „liegt dieser Punkt im Band einer anderen Fahrbahn?“"""
    ZB, ZL, RAND_B, RAND_L = 0.0005, 0.0008, 0.00015, 0.00024

    def __init__(self):
        self.zellen = {}

    def aufnehmen(self, weg, linie):
        for k in range(len(linie) - 1):
            (x0, y0), (x1, y1) = linie[k], linie[k + 1]
            for cx in range(int(math.floor((min(x0, x1) - self.RAND_L) / self.ZL)), int(math.floor((max(x0, x1) + self.RAND_L) / self.ZL)) + 1):
                for cy in range(int(math.floor((min(y0, y1) - self.RAND_B) / self.ZB)), int(math.floor((max(y0, y1) + self.RAND_B) / self.ZB)) + 1):
                    self.zellen.setdefault((cx, cy), []).append((weg, x0, y0, x1, y1))

    def bei(self, lon, lat):
        return self.zellen.get((int(math.floor(lon / self.ZL)), int(math.floor(lat / self.ZB))), ())


def markierungen_bauen(roh, geteilt, furten=None, pfeilform="linie"):
    """Gesammelte Rohdaten → ([(kind, [(lon, lat), …], extra)], zaehler). geteilt: Knoten, an denen nicht geglättet wird
    (wie in der Ebene „strassen“); furten: {Knoten: (kind, Richtung, schief)} aus uebergaenge_bauen."""
    knoten = roh["knoten"]
    furten = furten or {}
    aus = []
    z = {"fahrbahnen": 0, "leit": 0, "mitte": 0, "rad": 0, "halt": 0, "pfeile": 0, "plaetze": 0, "verdeckt": 0, "bau": 0, "gabeln": 0,
         "radstreifen": 0}

    # Punkte: Ampel-Furten, Zebrastreifen, Ampeln und Stoppschilder
    # nur gezeichnete Furten (ohne Angabe der Übergänge: alle Ampel-Übergangspunkte)
    if furten:
        ampel_querung = {k for k, f in furten.items() if f[0] == "ampel"}
    else:
        ampel_querung = {k for k, (_x, _y, t) in knoten.items() if t.get("highway") == "crossing" and art(t) == "ampel"}
    zebra = {k for k, f in furten.items() if f[0] == "zebra"}
    ampel_richtung, ampel_punkt = {}, set()
    for k, (_x, _y, t) in knoten.items():
        if t.get("highway") in ("traffic_signals", "stop"):
            r = t.get("traffic_signals:direction") or t.get("direction")
            if r in ("forward", "backward"):
                ampel_richtung[k] = r
            elif t.get("highway") == "traffic_signals":
                ampel_punkt.add(k)

    # Netz: Grad ohne Zufahrten (Endpunkt 1, mittendrin 2), breiteste Fahrbahn je Knoten, Wegenden
    grad, breit, breit_klasse, enden = {}, {}, {}, {}
    nur_bau = {}                                     # Knoten → alle Wege dort sind Baustellen?
    for t, refs, _p in roh["strassen"]:
        hw = t["highway"]
        b = band_m(t)
        for i, k in enumerate(refs):
            nur_bau[k] = nur_bau.get(k, True) and bool(t.get("bau"))
            grad[k] = grad.get(k, 0) + (1 if i in (0, len(refs) - 1) else 2)
            if b > breit.get(k, 0.0):
                breit[k] = b
                breit_klasse[k] = hw
        if not unterirdisch(t) and t.get("area") != "yes":
            for k in (refs[0], refs[-1]):
                enden.setdefault(k, []).append(b)
    # echte Kreuzungen und Einmündungen; wo nur zwei Wegstücke aneinanderstoßen, laufen die Linien durch
    echt = {k for k, g in grad.items() if g >= 3}
    # Breite des anderen Wegs an einem reinen Übergang (genau zwei Wege, beide enden dort): dorthin läuft das Band aus
    uebergang = {k: e for k, e in enden.items() if len(e) == 2 and grad.get(k) == 2}

    # 1. Durchgang: Wege vorbereiten (geglättet wie die Ebene „strassen“, Längen, Spuren) und ins Gitter legen
    wege, gitter, an_knoten = [], _Gitter(), {}
    for t, refs0, punkte in roh["strassen"]:
        hw = t["highway"]
        if unterirdisch(t) or t.get("area") == "yes":
            continue
        xy, bezug = lokal(punkte)
        # runde Kurven wie die Ebene „strassen“ (deckungsgleich): feste Punkte bleiben, die anderen fallen weg
        fest = {i for i, r in enumerate(refs0) if r in geteilt or r in knoten}
        xy, abbild = glaetten(xy, fest, BOGEN_MAX_M["strasse"])
        refs = [None] * len(xy)
        for alt_i, neu_i in abbild.items():
            refs[neu_i] = refs0[alt_i]
        if t.get("oneway") == "-1":
            xy, refs = xy[::-1], refs[::-1]
        s = laengen(xy)
        if s[-1] < 3:
            continue
        sp = None if t.get("bau") else spuren(t)       # Baustelle: keine Markierungen
        vor, rueck = sp if sp else ((1, 0) if einbahn(t) else (1, 1))
        breite = band_m(t)
        # Radfahrstreifen liegen außen neben dem Autoteil (F274); Seiten in Richtung des Wegs nach dem Wenden bei oneway=-1
        ex = {} if t.get("bau") else rad_seiten(t)
        if t.get("oneway") == "-1":
            ex = {("left" if x == "right" else "right"): v for x, v in ex.items()}
        auto_l = -breite / 2 + (RAD_M if "left" in ex else 0.0)
        auto_r = breite / 2 - (RAD_M if "right" in ex else 0.0)
        w = {"t": t, "hw": hw, "sp": sp, "vor": vor, "rueck": rueck, "n": vor + rueck, "breite": breite, "xy": xy,
             "bezug": bezug, "refs": refs, "s": s, "g": global_(xy, bezug), "nr": len(wege), "ex": ex,
             "auto_l": auto_l, "auto_r": auto_r, "spur": (auto_r - auto_l) / (vor + rueck)}
        gitter.aufnehmen(w, w["g"])
        for r in refs:
            if r is not None:
                an_knoten.setdefault(r, set()).add(w["nr"])
        wege.append(w)
    gabeln = {}                  # Knoten → Trichter (Ring in Längen-/Breitengrad) statt runder Kreuzungsfläche (F275)
    for ref, nummern in an_knoten.items():
        if ref not in echt or grad.get(ref) != 3 or len(nummern) != 3:
            continue
        arme_ = []                                   # (Weg, Linie vom Knoten weg in Metern, Bandbreite, fließt vom Knoten weg?)
        for nr in nummern:
            w = wege[nr]
            if w["refs"][0] == ref:
                pfad, weg_ = w["g"], True
            elif w["refs"][-1] == ref:
                pfad, weg_ = w["g"][::-1], False
            else:
                break
            my_, mx_ = meter_je_grad(pfad[0][1])
            arme_.append((w, [((lon - pfad[0][0]) * mx_, (lat - pfad[0][1]) * my_) for lon, lat in pfad], w["breite"], weg_, (pfad[0], mx_, my_)))
        else:
            zwei = [a for a in arme_ if not einbahn(a[0]["t"])]
            ein = [a for a in arme_ if einbahn(a[0]["t"])]
            if len(zwei) != 1 or len(ein) != 2 or ein[0][3] == ein[1][3]:
                continue
            klassen = {a[0]["hw"] for a in arme_}
            namen = {a[0]["t"].get("name") for a in arme_}
            if len(klassen) != 1 and (len(namen) != 1 or None in namen):
                continue
            ring = gabel_trichter((zwei[0][1], zwei[0][2]), (ein[0][1], ein[0][2]), (ein[1][1], ein[1][2]))
            if ring:
                (lon0, lat0), mx_, my_ = zwei[0][4]
                gabeln[ref] = [(lon0 + x / mx_, lat0 + y / my_) for x, y in ring]
    verbunden = [set() for _ in wege]
    for nummern in an_knoten.values():
        if len(nummern) > 1:
            for a in nummern:
                verbunden[a] |= nummern
    quer_knoten = ampel_querung | zebra
    # Wegenden: wie weit ist es von dort auf diesem Weg bis zur nächsten Kreuzung bzw. Furt? (über die Stoßstelle hinweg)
    ende_kreuzung, ende_querung = {}, {}
    for w in wege:
        refs, s = w["refs"], w["s"]
        for ziel, menge in ((ende_kreuzung, echt), (ende_querung, quer_knoten)):
            stellen = [s[i] for i, r in enumerate(refs) if r in menge]
            if stellen:
                for e, wo in ((refs[0], 0.0), (refs[-1], s[-1])):
                    if grad.get(e) == 2:
                        d = min(abs(x - wo) for x in stellen)
                        if d <= NAH_M:
                            ziel.setdefault(e, []).append((w["nr"], d))

    def arme(w, ref):
        """Richtungen (Einheitsvektoren, vom Knoten weg) des Wegs an einem seiner festen Knoten."""
        aus_, xy = [], w["xy"]
        for i, r in enumerate(w["refs"]):
            if r != ref:
                continue
            for j in (i - 1, i + 1):
                if 0 <= j < len(xy):
                    dx, dy = xy[j][0] - xy[i][0], xy[j][1] - xy[i][1]
                    l = math.hypot(dx, dy)
                    if l > 0.01:
                        aus_.append((dx / l, dy / l))
        return aus_

    vorlauf_merker = {}

    def quer_vorlauf(w, ref):
        """Abstand, um den die Längslinien dieses Wegs vor und hinter einer Kreuzung enden: halbe Breite der breitesten
        Fahrbahn, die dort quert oder einmündet, plus 2,5 m (mindestens 5 m). None: dort stößt nur die eigene Straße
        an (Fortsetzung, Gabelung) – die Linien laufen durch; wo sich die Bänder decken, fallen sie ohnehin weg.
        (Vorher zählte die breiteste Fahrbahn am Knoten, auch die eigene: an jeder Einmündung einer Wohnstraße fehlten
        auf einer vierstreifigen Fahrbahn 18 m Leitlinie.)"""
        schluessel = (w["nr"], ref)
        if schluessel in vorlauf_merker:
            return vorlauf_merker[schluessel]
        eigene = arme(w, ref)
        groesste = None
        for j in an_knoten.get(ref, ()):
            if j == w["nr"]:
                continue
            for ax, ay in arme(wege[j], ref):
                if all(abs(ax * ex + ay * ey) > 0.87 for ex, ey in eigene):
                    continue
                if groesste is None or wege[j]["breite"] > groesste:
                    groesste = wege[j]["breite"]
        v = None if groesste is None else max(5.0, groesste / 2 + 2.5)
        vorlauf_merker[schluessel] = v
        return v

    def jenseits(tabelle, e, nr):
        werte = [d for j, d in tabelle.get(e, ()) if j != nr]
        return min(werte) if werte else None

    def fremd(lon, lat, u, nr, rand=0.3):
        """Liegt der Punkt im Band einer anderen Fahrbahn, die mit dieser verbunden ist oder sie kreuzt? u: eigene
        Richtung (Meter). Gleichlaufende, getrennte Richtungsfahrbahnen zählen nicht (ihre Bänder dürfen sich berühren)."""
        my, mx = meter_je_grad(lat)
        for w2, x0, y0, x1, y1 in gitter.bei(lon, lat):
            if w2["nr"] == nr:
                continue
            ax, ay = (x0 - lon) * mx, (y0 - lat) * my
            dx, dy = (x1 - x0) * mx, (y1 - y0) * my
            l2 = dx * dx + dy * dy
            if l2 < 1e-4:
                continue
            tt = -(ax * dx + ay * dy) / l2
            if tt <= 0.0 or tt >= 1.0:
                continue
            ln = math.sqrt(l2)
            if abs(ax * dy - ay * dx) / ln >= w2["breite"] / 2 - rand:
                continue
            if w2["nr"] in verbunden[nr] or abs(u[0] * dx + u[1] * dy) / ln < 0.87:
                return True
        return False

    def sichtbare(teil, bezug, nr):
        """Linie (lokale Meter) → Stücke ohne die Teile, die im Band einer anderen Fahrbahn liegen (Probe alle 2,5 m)."""
        x0, y0, mx, my = bezug
        proben = []                                  # (Punkt, Eckpunkt der Linie?, frei?)
        for a, b in zip(teil, teil[1:]):
            lang = math.hypot(b[0] - a[0], b[1] - a[1])
            if lang < 1e-6:
                continue
            u = ((b[0] - a[0]) / lang, (b[1] - a[1]) / lang)
            n = max(1, int(math.ceil(lang / 2.5)))
            for j in range(1 if proben else 0, n + 1):
                p = (a[0] + (b[0] - a[0]) * j / n, a[1] + (b[1] - a[1]) * j / n)
                proben.append((p, j in (0, n), not fremd(x0 + p[0] / mx, y0 + p[1] / my, u, nr)))
        if all(ok for _p, _e, ok in proben):
            return [teil] if len(teil) >= 2 else []
        laeufe, lauf, vorher = [], [], None
        for p, ecke, ok in proben:
            if ok:
                if not lauf:
                    lauf = [p]
                elif ecke:
                    lauf.append(p)
                vorher = p
            elif lauf:
                if lauf[-1] != vorher:
                    lauf.append(vorher)
                laeufe.append(lauf)
                lauf = []
        if lauf:
            laeufe.append(lauf)
        z["verdeckt"] += 1
        return [l for l in laeufe if len(l) >= 2 and laengen(l)[-1] >= 2.0]

    halt_orte = {}       # Zelle → [(x, y, ux, uy)] schon gesetzter Haltelinien (Mitte, Fahrtrichtung)
    platz_gesehen = set()

    def halt_neu(lon, lat, u):
        """Doppelte Haltelinien (Ampel und Furt wenige Meter auseinander, an der Furt geteilte Wege): je Fahrtrichtung
        nur eine im Umkreis – höchstens 9 m längs und 3 m seitlich versetzt."""
        my, mx = meter_je_grad(lat)
        cx, cy = int(math.floor(lon * mx / 12.0)), int(math.floor(lat * my / 12.0))
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                for ox, oy, ou in halt_orte.get((cx + i, cy + j), ()):
                    dx, dy = (lon - ox) * mx, (lat - oy) * my
                    if ou[0] * u[0] + ou[1] * u[1] > 0.7 and abs(dx * u[0] + dy * u[1]) < 9.0 and abs(dx * u[1] - dy * u[0]) < 3.0:
                        return False
        halt_orte.setdefault((cx, cy), []).append((lon, lat, u))
        return True

    def haltelinien(w, furt_runde):
        """Haltelinien eines Wegs: vor jeder Ampel-Furt je Fahrtrichtung (erste Runde – ihre Lage richtet sich nach der
        Furt), dann an Ampeln und Stoppschildern mit Richtung und an Ampeln auf Einbahn-Fahrbahnen (zweite Runde; liegt
        dort schon eine, bleibt es bei der an der Furt)."""
        t, breite, rueck = w["t"], w["breite"], w["rueck"]
        if t.get("bau"):
            return
        xy, bezug, refs, s, nr = w["xy"], w["bezug"], w["refs"], w["s"], w["nr"]
        ende, spur, auto_l, auto_r = s[-1], w["spur"], w["auto_l"], w["auto_r"]
        pos_echt = [(s[i], r) for i, r in enumerate(refs) if r in echt]
        enden_hier = ((0.0, refs[0]), (ende, refs[-1]))

        def ausfahrt(wo, vorwaerts):
            """Kommt der Verkehr an dieser Stelle gerade aus einer Kreuzung (näher als die nächste voraus)? Dann ist es
            die Ausfahrt: dort steht keine Haltelinie (sie lag sonst zwischen Furt und Kreuzung, in der Kreuzung)."""
            hinter, voraus = [], []
            for wj, _r in pos_echt:
                d = (wo - wj) if vorwaerts else (wj - wo)
                (hinter if d >= 0 else voraus).append(abs(d))
            for (we, e), ist_hinten in ((enden_hier[0], vorwaerts), (enden_hier[1], not vorwaerts)):
                d = jenseits(ende_kreuzung, e, nr)
                if d is not None:
                    (hinter if ist_hinten else voraus).append(abs(wo - we) + d)
            return bool(hinter) and min(hinter) <= NAH_M and (not voraus or min(hinter) < min(voraus))

        halte = halte_je_weg[nr]                     # (Stelle, vorwärts, Neigung) der Haltelinien dieses Wegs
        mitten_drin = ende < NAH_M and refs[0] in echt and refs[-1] in echt
        for i, ref in enumerate(refs):
            if ref is None or ref in echt or mitten_drin:
                continue
            seiten = []                              # (vorwärts, Abstand vor dem Punkt, Richtung einer schiefen Furt)
            if furt_runde:
                if ref in ampel_querung:
                    f = furten.get(ref)
                    schief = f[1] if f is not None and f[2] else None
                    seiten = [(True, HALT_VOR_M, schief)] + ([(False, HALT_VOR_M, schief)] if rueck else [])
            elif ref in ampel_querung:
                pass
            elif ref in ampel_richtung:
                if ampel_richtung[ref] == "forward" or rueck:
                    seiten = [(ampel_richtung[ref] == "forward", 0.0, None)]
            elif ref in ampel_punkt and einbahn(t):
                seiten = [(True, 0.0, None)]
            for vorwaerts, zurueck, schief in seiten:
                if vorwaerts:
                    a, b = (auto_l + rueck * spur, auto_r)
                else:
                    a, b = (auto_l, auto_l + rueck * spur)
                if not vorwaerts:
                    a, b = -b, -a                    # seitlich von der Fahrtrichtung aus gesehen
                wo = s[i] - zurueck if vorwaerts else s[i] + zurueck
                if zurueck and ausfahrt(wo, vorwaerts):
                    continue
                za = zufahrt_achse(xy, s, wo, vorwaerts)
                if za is None:
                    continue
                furt_richtung = None
                if schief is not None:
                    u = za[1]
                    cos = abs(schief[0] * u[1] - schief[1] * u[0])
                    if cos >= 0.707:
                        # schiefe Furt bis 45°: Haltelinie gleichlaufend mit der Furt, der Abstand zählt rechtwinklig zu ihr
                        furt_richtung = schief
                        mehr = zurueck / cos
                    else:
                        # noch schiefer: rechtwinklig bleiben und so weit zurück, dass die Linie vor der Furt endet
                        mehr = min(18.0, zurueck / max(cos, 0.3) + max(abs(a), abs(b)) * math.sqrt(1 - cos * cos) / max(cos, 0.3))
                    wo = s[i] - mehr if vorwaerts else s[i] + mehr
                    za = zufahrt_achse(xy, s, wo, vorwaerts)
                    if za is None:
                        continue
                mitte, u = za
                strich = haltelinie(mitte, u, a, b, furt_richtung)
                # Neigung einer schiefen Haltelinie: Meter in Fahrtrichtung je Meter nach rechts
                neigung = 0.0
                if furt_richtung is not None:
                    qr = furt_richtung[0] * u[1] - furt_richtung[1] * u[0]
                    neigung = (furt_richtung[0] * u[0] + furt_richtung[1] * u[1]) / qr
                g = global_(strich, bezug)
                gm = global_([mitte, ((strich[0][0] + strich[1][0]) / 2, (strich[0][1] + strich[1][1]) / 2)], bezug)
                if fremd(gm[1][0], gm[1][1], u, nr) or fremd(gm[0][0], gm[0][1], u, nr):
                    z["verdeckt"] += 1
                    continue
                if not halt_neu(gm[1][0], gm[1][1], u):
                    continue
                halte.append((wo, vorwaerts, neigung))
                aus.append(("halt", g, None))
                z["halt"] += 1

    halte_je_weg = [[] for _ in wege]
    for runde in (True, False):
        for w in wege:
            haltelinien(w, runde)

    for w in wege:
        t, hw, sp, vor, rueck, n, breite = w["t"], w["hw"], w["sp"], w["vor"], w["rueck"], w["n"], w["breite"]
        xy, bezug, refs, s, nr = w["xy"], w["bezug"], w["refs"], w["s"], w["nr"]
        ende = s[-1]
        eins = einbahn(t)
        spur, auto_l, auto_r, ex = w["spur"], w["auto_l"], w["auto_r"], w["ex"]
        bau = bool(t.get("bau"))
        pos_echt = [(s[i], r) for i, r in enumerate(refs) if r in echt]
        pos_quer = [(s[i], r) for i, r in enumerate(refs) if r in quer_knoten]
        enden_hier = ((0.0, refs[0]), (ende, refs[-1]))

        # Kreuzungsflächen an den Knoten dieses Wegs (je Knoten einmal): rund, in der Breite der breitesten Fahrbahn –
        # füllt die Zwickel zwischen den geraden Bandenden (Durchsicht der Nutzerin 14.12.)
        for (lon, lat), ref in zip(w["g"], refs):
            if ref in gabeln and ref not in platz_gesehen:
                platz_gesehen.add(ref)
                aus.append(("platz", gabeln[ref], (round(breit[ref], 1), breit_klasse[ref], 1) if nur_bau.get(ref) else
                            (round(breit[ref], 1), breit_klasse[ref])))
                z["gabeln"] += 1
                z["plaetze"] += 1
            elif ref in echt and ref not in platz_gesehen:
                platz_gesehen.add(ref)
                r_m = breit[ref] / 2 + 0.2
                my_, mx_ = meter_je_grad(lat)
                ring = [(lon + r_m * math.cos(2 * math.pi * j / 20) / mx_, lat + r_m * math.sin(2 * math.pi * j / 20) / my_)
                        for j in range(20)]
                aus.append(("platz", ring, (round(breit[ref], 1), breit_klasse[ref], 1) if nur_bau.get(ref) else
                            (round(breit[ref], 1), breit_klasse[ref])))
                z["plaetze"] += 1

        # Band; an reinen Übergängen läuft es auf die Mitte zur Nachbarbreite aus (höchstens 15 m). Der Auslauf ist eine
        # Fläche mit geraden Kanten – als Stufen sprang das Band in der Breite (F254, Nutzerin 14.12.2026).
        ziel_a = ziel_e = None
        for vorn, ref in ((True, refs[0]), (False, refs[-1])):
            e = uebergang.get(ref)
            if e and abs(e[0] - e[1]) > 0.4:
                ander = e[1] if abs(e[0] - breite) < abs(e[1] - breite) else e[0]
                if vorn:
                    ziel_a = (breite + ander) / 2
                else:
                    ziel_e = (breite + ander) / 2
        lauf = min(15.0, ende / 3)
        von, bis = (lauf if ziel_a is not None else 0.0), (ende - lauf if ziel_e is not None else ende)
        teil = stueck(xy, s, von, bis)
        extra = (round(breite, 2), hw, 1) if bau else (round(breite, 2), hw)
        if len(teil) >= 2:
            aus.append(("fahrbahn", global_(teil, bezug), extra))
        for ziel, a0, a1, am_anfang in ((ziel_a, 0.0, lauf, True), (ziel_e, ende - lauf, ende, False)):
            if ziel is None:
                continue
            st = stueck(xy, s, a0, a1)
            if len(st) < 2:
                continue
            aus.append(("fahrbahn", global_(st, bezug), (round(min(ziel, breite), 2), hw) + ((1,) if bau else ())))
            ls = laengen(st)
            links, rechts = versetzen(st, -1.0), versetzen(st, 1.0)
            ring_l, ring_r = [], []
            for p, pl, pr, wo in zip(st, links, rechts, ls):
                anteil = wo / ls[-1] if am_anfang else 1 - wo / ls[-1]       # 0 am Wegende, 1 zur Wegmitte
                halb = (ziel + (breite - ziel) * anteil) / 2
                ring_l.append((p[0] + (pl[0] - p[0]) * halb, p[1] + (pl[1] - p[1]) * halb))
                ring_r.append((p[0] + (pr[0] - p[0]) * halb, p[1] + (pr[1] - p[1]) * halb))
            aus.append(("platz", global_(ring_l + ring_r[::-1], bezug), (round(max(ziel, breite), 2), hw) + ((1,) if bau else ())))
        z["fahrbahnen"] += 1
        z["bau"] += bau

        # kurze Wege zwischen zwei Kreuzungen oder Furten liegen in der Kreuzung (Verbindung der Richtungsfahrbahnen,
        # Stück zwischen Furt und Kreuzung): dort keine Linien, Pfeile und Haltelinien
        innen = ende < NAH_M and all(r in echt or r in quer_knoten for r in (refs[0], refs[-1]))

        halte = halte_je_weg[nr]

        # Abschnitte ohne Längslinien: Kreuzungen, Furten und Zebrastreifen (von der Haltelinie an), das Stück zwischen
        # Furt und Kreuzung – auch wenn der Weg dazwischen geteilt ist. An einer schiefen Haltelinie endet jede Linie
        # dort, wo die Haltelinie sie trifft (darum je seitlichem Abstand d eigens gerechnet).
        def halt_bei(h, d):
            wo, vorwaerts, neigung = h
            return wo + neigung * d if vorwaerts else wo - neigung * (-d)

        frei_merker = {}

        def frei_fuer(d):
            d = round(d, 2)
            if d in frei_merker:
                return frei_merker[d]
            if innen:
                frei_merker[d] = []
                return []
            sperren = []
            for wo, r in pos_echt:
                v = quer_vorlauf(w, r)
                if v is not None:
                    sperren.append((wo - v, wo + v))
            for wo, r in pos_quer:
                h = HALT_VOR_M if r in ampel_querung else ZEBRA_FREI_M
                nah = [halt_bei(x, d) for x in halte if abs(x[0] - wo) < 20.0]
                a, b = min([wo - h] + nah), max([wo + h] + nah)
                sperren.append((a, b))
                for wj, _r in pos_echt:
                    if abs(wj - wo) <= NAH_M:
                        sperren.append((min(a, wj), max(b, wj)))
                for we, e in enden_hier:
                    dk = jenseits(ende_kreuzung, e, nr)
                    if dk is not None and abs(wo - we) + dk <= NAH_M:
                        sperren.append((min(a, we), max(b, we)))
            for wj, _r in pos_echt:
                for we, e in enden_hier:
                    dq = jenseits(ende_querung, e, nr)
                    if dq is not None and abs(wj - we) + dq <= NAH_M:
                        sperren.append((min(wj, we), max(wj, we)))
            for x in halte:                           # Ampel ohne Furt: Linien enden an der Haltelinie
                sperren.append((halt_bei(x, d) - 0.3, halt_bei(x, d) + 0.3))
            frei_merker[d] = frei_stuecke(ende, sperren)
            return frei_merker[d]

        def linie(kind, d, gegen=False, extra=None):
            """Längslinie im seitlichen Abstand d über die freien Abschnitte. gegen: Die Linie läuft gegen die
            Wegrichtung – so beginnt die Strichelung zwischen Fahrstreifen der Vorwärtsrichtung an der Haltelinie mit
            einem ganzen Strich, wie auf der Straße (sonst endete sie davor mit einer Lücke von bis zu 6 m)."""
            for von_, bis_ in frei_fuer(d):
                # lange Linien teilen, im Takt der Striche (die Strichelung läuft über die Teilung weiter)
                grenzen = [von_]
                if gegen:
                    grenzen = [bis_]
                    while grenzen[-1] - STUECK_MAX_M > von_ + 0.5:
                        grenzen.append(grenzen[-1] - STUECK_MAX_M)
                    grenzen.append(von_)
                    grenzen.reverse()
                else:
                    while grenzen[-1] + STUECK_MAX_M < bis_ - 0.5:
                        grenzen.append(grenzen[-1] + STUECK_MAX_M)
                    grenzen.append(bis_)
                for g0, g1 in zip(grenzen, grenzen[1:]):
                    teil_ = stueck(xy, s, g0, g1)
                    if len(teil_) < 2:
                        continue
                    for sicht in sichtbare(versetzen(teil_, d), bezug, nr):
                        aus.append((kind, global_(sicht[::-1] if gegen else sicht, bezug), extra))
                        name = kind.split("-")[0]
                        z[name] = z.get(name, 0) + 1

        def streifen(d, extra=None):
            """Radfahrstreifen als Fläche um die Linie im Abstand d (Breite RAD_M) über die freien Abschnitte, in Stücken von
            höchstens RAD_STUECK_M (jede Fläche liegt in allen Kacheln ihres Umrisses)."""
            for von_, bis_ in frei_fuer(d):
                g0 = von_
                while g0 < bis_ - 0.5:
                    g1 = min(bis_, g0 + RAD_STUECK_M)
                    teil_ = stueck(xy, s, g0, g1)
                    g0 = g1
                    if len(teil_) < 2:
                        continue
                    for sicht in sichtbare(versetzen(teil_, d), bezug, nr):
                        ring = versetzen(sicht, RAD_M / 2) + versetzen(sicht, -RAD_M / 2)[::-1]
                        aus.append(("radstreifen", global_(ring, bezug), extra))
                        z["radstreifen"] += 1

        if sp:
            for k in range(1, n):
                d = auto_l + k * spur
                if k == rueck:
                    linie("mitte-voll" if n >= 4 else "mitte", d)
                else:
                    linie("leit", d, gegen=k > rueck)
            # Pfeile: vorwärts vor dem Ende, rückwärts vor dem Anfang – vor der Haltelinie, sonst vor der Kreuzung
            for vorwaerts, tag in ((True, "turn:lanes" if not rueck else "turn:lanes:forward"), (False, "turn:lanes:backward")):
                wert = t.get(tag) or (t.get("turn:lanes") if vorwaerts and not rueck else None)
                if not wert or ende < 25 or innen:
                    continue
                arten = wert.split("|")
                if len(arten) != (vor if vorwaerts else rueck):
                    continue
                we, e = enden_hier[1] if vorwaerts else enden_hier[0]
                eigene = [h for h in halte if h[1] == vorwaerts and abs(h[0] - we) <= 70.0]
                halt = (max(eigene) if vorwaerts else min(eigene)) if eigene else None
                if halt:
                    wo = (halt[0] - PFEIL_VOR_M) if vorwaerts else (halt[0] + PFEIL_VOR_M)
                else:
                    abstand = ((quer_vorlauf(w, e) or 3.0) + PFEIL_VOR_M) if e in echt else 9.0
                    wo = we - abstand if vorwaerts else we + abstand
                if wo < 6 or wo > ende - 6:
                    continue
                za = zufahrt_achse(xy, s, wo, vorwaerts)
                if za is None:
                    continue
                (px_, py_), (ux, uy) = za
                for i, a in enumerate(arten):
                    # Fahrstreifen von links nach rechts, seitlich von der Fahrtrichtung aus (positiv = rechts); die Streifen
                    # verteilen sich nur über den Autoteil (ohne Radfahrstreifen)
                    if vorwaerts:
                        d = auto_l + (rueck + i + 0.5) * spur
                    else:
                        d = -auto_l - (rueck - i - 0.5) * spur
                    mitte = (px_ + uy * d, py_ - ux * d)
                    if halt and halt[2]:                # schiefe Haltelinie: jeder Pfeil gleich weit vor ihr
                        mitte = (mitte[0] + ux * halt[2] * d, mitte[1] + uy * halt[2] * d)
                    gm = global_([mitte, (mitte[0] - ux * 5.0, mitte[1] - uy * 5.0)], bezug)
                    if fremd(gm[0][0], gm[0][1], (ux, uy), nr) or fremd(gm[1][0], gm[1][1], (ux, uy), nr):
                        z["verdeckt"] += 1
                        continue
                    # Abstand zu den Linien des Streifens: Leit-/Mittellinie in halber Streifenbreite, die Linie zum
                    # Radfahrstreifen liegt noch ihre halbe Breite weiter draußen
                    links_ab = rechts_ab = spur / 2
                    if vorwaerts and i == 0 and not rueck and "left" in ex:
                        links_ab += RAD_LINIE_M / 2
                    if i == len(arten) - 1 and ("right" if vorwaerts else "left") in ex:
                        rechts_ab += RAD_LINIE_M / 2
                    flaechig = pfeilform in PFEIL_FORMEN
                    zeichnen = (lambda m_: pfeil_flaechen(m_, (ux, uy), a, pfeilform)) if flaechig \
                        else (lambda m_: pfeil(m_, (ux, uy), a))
                    striche = zeichnen(mitte)
                    quer = [(q[0] - mitte[0]) * uy - (q[1] - mitte[1]) * ux for strich in striche for q in strich]
                    randbreite = 0.0 if flaechig else STRICH_HALB_M
                    versatz = pfeil_versatz(min(quer) - randbreite, max(quer) + randbreite,
                                            -(links_ab - PFEIL_RAND_M), rechts_ab - PFEIL_RAND_M) if quer else 0.0
                    if versatz:
                        mitte = (mitte[0] + uy * versatz, mitte[1] - ux * versatz)
                        striche = zeichnen(mitte)
                    for strich in striche:
                        aus.append(("pfeil-flaeche" if flaechig else "pfeil", global_(strich, bezug), None))
                    z["pfeile"] += 1
        # Radfahrstreifen: Linie an der Grenze zwischen Autoteil und Streifen, dazu der Streifen als Fläche (F274)
        for seite in sorted(ex):
            vz = 1 if seite == "right" else -1
            kante = auto_r if seite == "right" else auto_l
            zusatz = SCHUTZ if ex[seite] == "advisory" else None
            linie("rad", kante + vz * RAD_LINIE_M / 2, extra=zusatz)
            streifen(kante + vz * RAD_M / 2, zusatz)
    return aus, z


def markierungen_lesen(pfad, geteilt=None, roh=None, furten=None, pfeilform="linie"):
    """OSM → [(kind, [(lon, lat), …], extra)] der Stufe C."""
    if roh is None:
        roh = sammeln(pfad)
    if geteilt is None:
        geteilt = geteilte_knoten(pfad)
    if furten is None:
        furten = uebergaenge_bauen(roh)[3]
    return markierungen_bauen(roh, geteilt, furten, pfeilform)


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


FLAECHEN = {"platz", "radstreifen", "pfeil-flaeche"}      # Arten in der Ebene markierungen, die als Fläche (Polygon) kommen

STRASSEN_ARTEN = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                  "secondary_link", "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "service",
                  "pedestrian", "track", "footway", "steps", "path", "cycleway", "bridleway"}
GLEIS_ARTEN = {"rail", "light_rail", "subway", "tram", "narrow_gauge", "funicular", "monorail"}


def bau_art(tags):
    """F272: Straßenart einer Baustelle (highway=construction + construction=<Autostraße>), sonst None."""
    if tags.get("highway") == "construction" and tags.get("construction") in KLASSE_M:
        return tags.get("construction")
    return None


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
            bau = bau_art(t)
            if bau and t.get("area") != "yes":
                kind, familie = bau, "strasse"
            elif hw in STRASSEN_ARTEN and t.get("area") != "yes":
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
            if bau and familie == "strasse":
                m["bau"] = 1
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
            if w.tags.get("highway") in STRASSEN_ARTEN or w.tags.get("railway") in GLEIS_ARTEN or bau_art(w.tags):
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

    def kacheln_von(punkte, einheiten=PUFFER):
        xs, ys = zip(*(kachel_xy(lon, lat, zoom) for lon, lat in punkte))
        rand = einheiten / EXTENT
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
        flaeche = kind in FLAECHEN
        tags = {"kind": kind}
        if extra == SCHUTZ:
            tags["schutz"] = 1
        elif extra is not None:
            tags["b"] = str(extra[0])
            tags["klasse"] = extra[1]
            if len(extra) > 2 and extra[2]:
                tags["bau"] = 1
        if kind == "fahrbahn":
            # Das Band ist bis 26 m breit: Es gehört in jede Kachel, in die seine halbe Breite reicht (mit dem festen
            # Rand von 6 m fehlte es in der Nachbarkachel – das Band war an der Kachelkante abgeschnitten, die Linien
            # daneben lagen frei: F254), und wird auf diesen Rand zugeschnitten (lange Wege liefen sonst aus dem
            # Zahlenbereich der Kachel)
            einheit = 40075016.686 * math.cos(math.radians(punkte[0][1])) / (1 << zoom) / EXTENT
            rand = max(PUFFER, int((float(extra[0]) / 2 + 1.5) / einheit) + 4)
            kxy = [kachel_xy(lon, lat, zoom) for lon, lat in punkte]
            for x, y in kacheln_von(punkte, rand):
                for teil in zuschneiden([((kx - x) * EXTENT, (ky - y) * EXTENT) for kx, ky in kxy], rand):
                    befehle = linie_befehle(teil)
                    if befehle:
                        sammlung.setdefault((x, y), {"u": [], "i": []}).setdefault("m", []).append((2, befehle, tags))
            continue
        for x, y in kacheln_von(punkte):
            befehle = ring_befehle(px(punkte, zoom, x, y)) if flaeche else linie_befehle(px(punkte, zoom, x, y))
            if befehle:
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
        {"id": "markierungen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String", "b": "String", "klasse": "String", "bau": "Number", "schutz": "Number"}},
        {"id": "strassen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1],
         "fields": {"kind": "String", "tunnel": "Boolean", "bridge": "Boolean", "service": "String", "bau": "Number"}}]}
    je_art = {a: sum(1 for k, _s, _p in linien if k == a) for a in RANG}
    meta = {"name": "Navoq Straßenraum", "format": "pbf", "minzoom": str(ZOOMS[0]), "maxzoom": str(ZOOMS[-1]),
            "bounds": f"{west:.5f},{sued:.5f},{ost:.5f},{nord:.5f}", "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
            "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "quelle": Path(quelle).name, "fassung": str(FASSUNG),
            "kennung": "uebergaenge: kind zebra|ampel|markiert, syn 1 = quer zur Fahrbahn errechnet; inseln: kind insel; "
                       "markierungen/strassen: bau 1 = Baustelle; markierungen: schutz 1 = Schutzstreifen (rad, radstreifen)",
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
    roh = sammeln(argumente[0])
    linien, flaechen, zaehler, furten = uebergaenge_bauen(roh)
    markierungen, strassen, geteilt = [], [], None
    if "--markierungen" in sys.argv or "--kurven" in sys.argv:
        geteilt = geteilte_knoten(argumente[0])
    if "--kurven" in sys.argv:
        strassen = strassen_lesen(argumente[0], geteilt)
        zaehler["strassen"] = len(strassen)
        print(f"  Straßen und Gleise geglättet (Kurven): {len(strassen)}")
    if "--markierungen" in sys.argv:
        form = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--pfeilform=")), "linie")
        if form not in ("linie", *PFEIL_FORMEN):
            sys.exit(f"--pfeilform={form}: erlaubt sind linie, " + ", ".join(PFEIL_FORMEN))
        markierungen, zm = markierungen_bauen(roh, geteilt, furten, form)
        zaehler.update({f"m_{k}": v for k, v in zm.items()})
        print(f"  Markierungen (Stufe C): {zm}")
    meta = schreiben(argumente[1], linien, flaechen, zaehler, argumente[0], markierungen, strassen)
    groesse = Path(argumente[1]).stat().st_size
    print(f"  Straßenraum: {meta['uebergaenge']} Übergänge (zebra {meta['zebra']}, ampel {meta['ampel']}, markiert "
          f"{meta['markiert']}, davon aus Punkten errechnet {meta['errechnet']}), {meta['inseln']} Inseln, "
          f"{meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, {time.time() - anfang:.0f} s")


if __name__ == "__main__":
    main()
