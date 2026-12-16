"""Straßenraum für die Karte (W90 Stufe B): Übergänge (Zebrastreifen, Ampel-Querungen, markierte Übergänge) und
Verkehrsinseln als Vektorkacheln aus den OSM-Rohdaten eines Landes – Datei `strassenraum.mbtiles` im Länderpaket
(neben gebaeude.mbtiles). Die App zeichnet daraus ab Zoom 17 weiße Zebrastreifen quer über die Fahrbahn, Furten
an Ampeln und helle Inseln, mit --markierungen dazu Fahrbahn, Leit- und Haltelinien und Pfeile, mit --kurven runde Kurven.

    python3 werkzeuge/strassenraum.py [--markierungen] [--kurven] [--pfeilform=rms|apple|linie] <rohdaten.osm.pbf> <strassenraum.mbtiles>

Ebenen (nur Zoom 16; MapLibre zeichnet darüber mit dieser Kachel weiter):
  uebergaenge  Linien quer über die Fahrbahn, von Bord zu Bord – je gequerter Fahrbahn ein Stück, nichts auf Gehweg,
               Mittelinsel und Gleisen (15.12.2026: vorher der ganze Weg footway=crossing von Gehweg zu Gehweg)
      kind  „zebra“ (crossing:markings=zebra/ladder, crossing=zebra oder crossing_ref=zebra), „ampel“ (crossing=traffic_signals),
            „markiert“ (sonstige Markierung: marked, dashes, lines, surface …; crossing=uncontrolled ohne Angabe nur über Fahrbahnen ab 8,5 m);
            „querung“ (F281: crossing=uncontrolled ohne Markierungsangabe auf Nebenstraßen – zurückhaltend, ältere Apps zeichnen nichts);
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
import bisect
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
RANG = {"zebra": 3, "ampel": 2, "markiert": 1, "querung": 0.5}
QUERUNG_MARKIERT_AB_M = 8.5      # F281: über eine Fahrbahn ab dieser Bandbreite (Sammel- und Hauptstraßen) gilt crossing=uncontrolled ohne Angabe als markiert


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
        return "querung"
    return None


def querung_art(a, breite):
    """F281: crossing=uncontrolled ohne Markierungsangabe („querung“) bleibt auf Nebenstraßen unmarkiert-zurückhaltend (kind querung,
    der Stil zeichnet nichts oder eine zarte Linie), über breite Fahrbahnen (ab QUERUNG_MARKIERT_AB_M) gilt er als „markiert“."""
    return "markiert" if a == "querung" and breite is not None and breite >= QUERUNG_MARKIERT_AB_M else a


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
                   "crossing:markings", "crossing:signals", "crossing_ref", "placement", "placement:forward", "placement:backward", "lane_markings")
_KNOTEN_SCHLUESSEL = ("highway", "crossing", "crossing:markings", "crossing:signals", "crossing_ref", "traffic_signals:direction",
                      "direction")


def sammeln(pfad):
    """Ein Durchgang durch die OSM-Rohdaten → alles, was Übergänge und Markierungen brauchen (ohne Geometrie-Regeln):
    knoten     {id: (lon, lat, tags)} der Punkte highway=crossing / traffic_signals / stop
    strassen   [(tags, [id …], [(lon, lat) …])] der Autostraßen ohne Zufahrten
    zufahrten  dasselbe für highway=service, nur wenn ein Übergangspunkt darauf liegt
    querungen  dasselbe für Wege footway=crossing
    inseln     [[(lon, lat) …]] Ringe
    sperrflaechen [[(lon, lat) …]] Ringe der Sperrflächen (area:highway=prohibited, Z 298; G4)
    gleise     [[(lon, lat) …]] Linien railway=tram (G8: auf Gleisen in der Fahrbahnmitte keine Mittellinie)
    Wege stehen in der Datei nach den Punkten, darum reicht ein Durchgang."""
    import osmium

    roh = {"knoten": {}, "strassen": [], "zufahrten": [], "querungen": [], "inseln": [], "inseln_zu_gross": 0, "sperrflaechen": [], "gleise": []}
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
            if t.get("railway") == "tram":
                if not unterirdisch(t):
                    linie_ = [(p.lon, p.lat) for p in w.nodes if p.location.valid()]
                    if len(linie_) >= 2:
                        roh["gleise"].append(linie_)
                return
            if t.get("area:highway") == "prohibited":
                if w.is_closed() and len(w.nodes) >= 4:
                    ring = [(p.lon, p.lat) for p in w.nodes if p.location.valid()][:-1]
                    if len(ring) >= 3 and flaeche_qm(ring) <= INSEL_MAX_QM:
                        roh["sperrflaechen"].append(ring)
                return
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
        "highway", "footway", "area:highway", "traffic_calming", "railway")])
    return roh


# F274 (15.12.2026): Radfahrstreifen (cycleway[:left|:right|:both]=lane, auch advisory: OSM zählt Radstreifen nicht zu lanes)
# liegen neben den Fahrstreifen und machen das Band um je RAD_M breiter (1,6 m Streifen plus 0,25 m Breitstrich).
RAD_M = 1.85
RAD_LINIE_M = 0.25
RAD_STUECK_M = 100.0            # Radfahrstreifen-Flächen werden in Stücken dieser Länge geschrieben
STRICH_HALB_M = 0.15            # halbe Strichbreite der Pfeile (0,3 m)
PFEIL_RAND_M = 0.5              # so weit bleibt ein Pfeil von den Linien seines Fahrstreifens


PFEIL_STAUCH_MIN = 0.55          # so schmal darf ein Pfeil höchstens gestaucht werden, damit er in den Fahrstreifen passt


def quer_gestaucht(striche, mitte, u, faktor):
    """Pfeilteile (lokale Meter) quer zur Fahrtrichtung um `faktor` um die Pfeilachse durch `mitte` stauchen (Länge bleibt)."""
    ux, uy = u
    aus = []
    for strich in striche:
        neu = []
        for q in strich:
            dx, dy = q[0] - mitte[0], q[1] - mitte[1]
            l_, b_ = dx * ux + dy * uy, dx * uy - dy * ux                   # längs / quer (positiv = rechts der Fahrtrichtung)
            b_ *= faktor
            neu.append((mitte[0] + ux * l_ + uy * b_, mitte[1] + uy * l_ - ux * b_))
        aus.append(neu)
    return aus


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


MIT_FLAECHE = ("fl",)           # Zusatz am Strich-Pfeil (kind pfeil): es gibt zu ihm eine Fläche (pfeil-flaeche), der neue Stil blendet den Strich aus
PFEILFORM_STANDARD = "rms"      # F279 (Nutzerin 16.12.): Form A, Pfeile als Flächen nach RMS; die Strichform bleibt für ältere App-Versionen daneben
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


# ---------- F293 (15.12.2026): placement – wo der OSM-Weg auf der Fahrbahn liegt ----------
# Der Weg liegt nicht immer in der Mitte der Fahrbahn: bei Richtungsfahrbahnen oft am inneren Rand, bei Spuraufweitungen an der Kante
# einer Spur. `placement=<left_of|middle_of|right_of>:<N>` (Wiki: Proposed features/placement) sagt es: die Spuren eines Wegs werden
# in Wegrichtung von links nach rechts gezählt, left_of/right_of heißt der linke/rechte Rand der Spur N, middle_of ihre Mitte; bei
# Gegenverkehr gilt placement:forward / placement:backward (für die jeweilige Richtung, dort ebenso von links nach rechts gezählt).
# Band, Linien und Pfeile werden um die Abweichung seitlich verschoben; an Wegenden, die an andere Wege stoßen, läuft die Verschiebung
# auf null aus (PLACEMENT_RAMPE_M), damit das Band dort an die Nachbarn anschließt. `transition` und unlesbare Angaben bleiben ohne Wirkung.
PLACEMENT_RAMPE_M = 20.0


def placement_lage(tags):
    """→ Abstand (m) der Fahrbahnmitte rechts vom OSM-Weg (negativ: links) oder None (keine/unlesbare Angabe, keine Spurzahl)."""
    seite_, nummer = None, None
    eins = einbahn(tags)
    kandidaten = [("placement", False), ("placement:forward", False), ("placement:backward", True)] if eins else \
        [("placement:forward", False), ("placement:backward", True)]
    wert, rueckwaerts = None, False
    for schluessel, rw in kandidaten:
        if tags.get(schluessel):
            wert, rueckwaerts = tags.get(schluessel), rw
            break
    if not wert or ":" not in wert:
        return None
    seite_, _, n_ = wert.partition(":")
    try:
        nummer = int(n_.split(";")[0])
    except ValueError:
        return None
    if seite_ not in ("left_of", "middle_of", "right_of") or nummer < 1:
        return None
    sp = spuren(tags)
    if not sp:
        return None
    vor, rueck = sp
    anzahl = rueck if rueckwaerts else vor
    if nummer > anzahl:
        return None
    ex = rad_seiten(tags)
    links_rad = RAD_M if "left" in ex else 0.0
    rechts_rad = RAD_M if "right" in ex else 0.0
    breite = band_m(tags)
    spur = (breite - links_rad - rechts_rad) / (vor + rueck)
    anteil = {"left_of": 0.0, "middle_of": 0.5, "right_of": 1.0}[seite_]
    if not rueckwaerts:
        u = links_rad + (rueck + nummer - 1 + anteil) * spur                  # vom linken Rand des Bands, in Wegrichtung
    else:
        # in Gegenrichtung von links nach rechts gezählt: linker Rand der Spur = rechter Rand in Wegrichtung
        u = links_rad + (rueck - nummer + (1.0 - anteil)) * spur
    return breite / 2 - u


PLACEMENT_SCHRITT_M = 3.0


def versatz_profil(xy, refs, d_funk, bereiche):
    """Linie seitlich um d_funk(s) verschieben (positiv = rechts der Laufrichtung, s = Länge ab Anfang). In den `bereiche`
    [(von, bis)] kommen Stützpunkte im Abstand von höchstens PLACEMENT_SCHRITT_M dazu (refs: None dort), damit lange Strecken nicht quer
    abschneiden. → (xy, refs)."""
    if len(xy) < 2:
        return list(xy), list(refs)
    s = laengen(xy)
    wo_ = set(round(w, 6) for w in s)
    for von, bis in bereiche:
        von, bis = max(0.0, von), min(s[-1], bis)
        if bis - von < 1e-6:
            continue
        n = max(1, int(math.ceil((bis - von) / PLACEMENT_SCHRITT_M)))
        wo_.update(round(von + (bis - von) * k / n, 6) for k in range(n + 1))
    wo_ = sorted(wo_)
    index_von = {round(w, 6): i for i, w in enumerate(s)}
    punkte, bezug, j = [], [], 0
    for w in wo_:
        while j + 1 < len(s) - 1 and s[j + 1] < w - 1e-9:
            j += 1
        seg = (s[j + 1] - s[j]) or 1.0
        t_ = min(1.0, max(0.0, (w - s[j]) / seg))
        punkte.append((xy[j][0] + (xy[j + 1][0] - xy[j][0]) * t_, xy[j][1] + (xy[j + 1][1] - xy[j][1]) * t_))
        i = index_von.get(w)
        bezug.append(refs[i] if i is not None else None)
    eins = versetzen(punkte, 1.0)
    aus = []
    for p, q, w in zip(punkte, eins, wo_):
        d = d_funk(w)
        aus.append((p[0] + (q[0] - p[0]) * d, p[1] + (q[1] - p[1]) * d))
    return aus, bezug


PLACEMENT_GERADE_COS = -0.87      # zwei Wegenden an einem Knoten setzen einander fort, wenn sie höchstens 30° von der Geraden abweichen


def _weg_schluessel(refs):
    return (refs[0], refs[1], refs[-2], refs[-1], len(refs))


class PlacementPlan:
    """Placement (F293) über Weggrenzen hinweg (D1c, 16.12.2026). Vorher lief die Verschiebung an jedem Wegende, das an andere Wege stößt, auf
    null aus – auf halber Weglänge, wenn der Weg kürzer als zwei Rampen war. In OSM sind Straßen an jedem Wechsel der Spurzahl geteilt; bei
    kurzen Stücken sprang das Band so in wenigen Metern um eine Fahrstreifenbreite hin und zurück (Zickzack, Linien quer im Band, Pfeile
    schräg zur Fahrbahn). Jetzt:
    - Setzt ein Weg den anderen am Knoten gerade fort (beide Enden sind füreinander die einzige Fortsetzung, höchstens 30° Knick), behält jeder
      seine Lage: der OSM-Weg ist die gemeinsame Bezugslinie (z. B. die Mittellinie bei placement:forward=left_of:1), die Linien schließen an.
      Die Bandkanten gleicht der Auslauf an reinen Übergängen aus (je Kante auf die Mitte zwischen beiden Wegen).
    - Nur wo ein Weg ohne Fortsetzung an andere stößt (Einmündung, Kreuzung, Gabel), läuft die Verschiebung über PLACEMENT_RAMPE_M auf null
      aus; ist der Weg kürzer, läuft die Rampe mit gleicher Steigung im fortsetzenden Weg weiter (kein Sprung an der Stoßstelle).
    wege: [(tags, refs, punkte)] wie roh["strassen"]; geteilt: Knoten, die mehrere Wege teilen."""

    def __init__(self, wege, geteilt):
        self.eintraege = {}
        liste, enden = [], {}
        for t, refs, punkte in wege:
            if unterirdisch(t) or t.get("area") == "yes" or len(refs) < 2:
                continue
            d = None if t.get("bau") else placement_lage(t)
            xy, _b = lokal(punkte)
            lang = laengen(xy)[-1]
            if lang < 0.01:
                continue
            e = {"d": d or 0.0, "lang": lang, "breite": band_m(t), "rampe": [None, None], "ursprung": [False, False], "geist": [None, None],
                 "paar": [None, None], "nachbar": [None, None], "punkte": punkte}
            self.eintraege.setdefault(_weg_schluessel(refs), e)
            for am_ende, folge in ((0, xy), (1, xy[::-1])):
                u = None
                for q in folge[1:]:
                    u = _einheit_xy(q[0] - folge[0][0], q[1] - folge[0][1])
                    if math.hypot(q[0] - folge[0][0], q[1] - folge[0][1]) >= 3.0:
                        break
                if u is not None:
                    enden.setdefault(refs[-1] if am_ende else refs[0], []).append((len(liste), am_ende, u))
            liste.append((e, refs))
        # Paare: füreinander die einzige gerade Fortsetzung
        for k, es in enden.items():
            if len(es) < 2:
                continue
            gegen = {}
            for a in range(len(es)):
                gegen[a] = [b for b in range(len(es)) if b != a and es[a][0] != es[b][0]
                            and es[a][2][0] * es[b][2][0] + es[a][2][1] * es[b][2][1] <= PLACEMENT_GERADE_COS]
            for a, bs in gegen.items():
                if len(bs) == 1 and gegen[bs[0]] == [a] and a < bs[0]:
                    (i, ei, _u), (j, ej, _v) = es[a], es[bs[0]]
                    liste[i][0]["paar"][ei] = (j, ej)
                    liste[j][0]["paar"][ej] = (i, ei)
        # Rampen: Ursprung an Enden ohne Fortsetzung, die an andere Wege stoßen; der Rest läuft in den fortsetzenden Weg weiter
        offen = []
        for i, (e, refs) in enumerate(liste):
            for am_ende in (0, 1):
                if e["paar"][am_ende] is None and (refs[-1] if am_ende else refs[0]) in geteilt and abs(e["d"]) >= 0.05:
                    e["rampe"][am_ende] = (-e["d"], PLACEMENT_RAMPE_M)
                    e["ursprung"][am_ende] = True
                    offen.append((i, am_ende))
        while offen:
            i, am_ende = offen.pop()
            e = liste[i][0]
            delta, rest = e["rampe"][am_ende]
            if rest <= e["lang"] + 0.01:
                continue
            ziel = e["paar"][1 - am_ende]
            if ziel is None:
                continue
            j, ej = ziel
            vz = 1.0 if ej != 1 - am_ende else -1.0            # gleiche Laufrichtung: das Ende des einen ist der Anfang des anderen
            liste[j][0]["rampe"][ej] = (vz * delta * (1 - e["lang"] / rest), rest - e["lang"])
            offen.append((j, ej))
        for i, (e, refs) in enumerate(liste):
            for am_ende in (0, 1):
                if e["paar"][am_ende] is None:
                    continue
                j, ej = e["paar"][am_ende]
                f = liste[j][0]
                vz = 1.0 if ej != am_ende else -1.0
                eigen = self.versatz(e, e["lang"] if am_ende else 0.0, e["lang"])
                fremd = self.versatz(f, f["lang"] if ej else 0.0, f["lang"])
                e["nachbar"][am_ende] = (vz * fremd - eigen, f["breite"])
                e["geist"][am_ende] = f["punkte"][-2] if ej else f["punkte"][1]
        for e, _refs in liste:
            del e["punkte"]

    @staticmethod
    def einzeln(d, rampe_anfang, rampe_ende, lang):
        """Eintrag für einen Weg, den der Plan nicht kennt (Zufahrten): Rampe an beiden Enden, die an andere Wege stoßen."""
        return {"d": d, "lang": lang, "breite": None, "rampe": [(-d, PLACEMENT_RAMPE_M) if rampe_anfang else None, (-d, PLACEMENT_RAMPE_M) if rampe_ende else None],
                "ursprung": [rampe_anfang, rampe_ende], "geist": [None, None], "paar": [None, None], "nachbar": [None, None]}

    def fuer(self, refs):
        return self.eintraege.get(_weg_schluessel(refs)) if len(refs) >= 2 else None

    @staticmethod
    def versatz(e, wo, ende):
        """Abstand der Fahrbahnmitte rechts vom Weg an der Stelle wo (ende: Länge des Wegs in derselben Zählung)."""
        w = wo * e["lang"] / ende if ende > 0 else 0.0
        teile = []
        for am_ende, rampe in enumerate(e["rampe"]):
            if rampe is None:
                teile.append(0.0)
                continue
            delta, rest = rampe
            ab = (e["lang"] - w) if am_ende else w
            teile.append(delta * max(0.0, 1.0 - ab / rest))
        if e["ursprung"][0] and e["ursprung"][1]:
            # beide Enden ohne Fortsetzung und der Weg kürzer als zwei Rampen: die Rampen überlagern sich nicht über null hinaus
            anteil = min(1.0, (teile[0] + teile[1]) / -e["d"]) if abs(e["d"]) > 1e-9 else 0.0
            return e["d"] * (1.0 - anteil)
        return e["d"] + teile[0] + teile[1]

    @staticmethod
    def bewegt(e):
        return e is not None and (abs(e["d"]) >= 0.05 or any(r is not None and abs(r[0]) >= 0.05 for r in e["rampe"]))


def _einheit_xy(x, y):
    n = math.hypot(x, y)
    return (x / n, y / n) if n > 1e-9 else None


def placement_versetzen(xy, refs, bezug, e):
    """Weg (lokale Meter) nach dem Eintrag e des PlacementPlan verschieben → (xy, refs). An einem Ende mit Fortsetzung zählt die Richtung
    des Nachbarwegs mit (Winkelhalbierende), damit beide Wege am Knoten im selben Punkt enden."""
    if not PlacementPlan.bewegt(e) or len(xy) < 2:
        return list(xy), list(refs)
    ende = laengen(xy)[-1]
    x0, y0, mx, my = bezug
    pts, rf, vor, hinten = list(xy), list(refs), 0.0, False
    for am_ende in (0, 1):
        g = e["geist"][am_ende]
        if g is None:
            continue
        q = ((g[0] - x0) * mx, (g[1] - y0) * my)
        ab = math.hypot(q[0] - xy[-1 if am_ende else 0][0], q[1] - xy[-1 if am_ende else 0][1])
        if ab < 0.5:
            continue
        if am_ende:
            pts.append(q)
            rf.append(None)
            hinten = True
        else:
            pts.insert(0, q)
            rf.insert(0, None)
            vor = ab
    bereiche = []
    for am_ende, rampe in enumerate(e["rampe"]):
        if rampe is not None:
            lauf = min(ende, rampe[1] * ende / e["lang"])
            bereiche.append((vor + ende - lauf, vor + ende) if am_ende else (vor, vor + lauf))
    neu, rf2 = versatz_profil(pts, rf, lambda w: PlacementPlan.versatz(e, min(max(w - vor, 0.0), ende), ende), bereiche)
    if vor:
        neu, rf2 = neu[1:], rf2[1:]
    if hinten:
        neu, rf2 = neu[:-1], rf2[:-1]
    return neu, rf2


# Übergänge enden am Fahrbahnrand (Nutzerin 14.12.2026: „stehen über die Straße hinaus oder sind schräg“). Ein Weg
# footway=crossing läuft in OSM von Gehweg zu Gehweg, oft über Mittelinseln und Gleise hinweg – gezeichnet wird je
# gequerter Fahrbahn ein eigenes Stück von Bord zu Bord. Weicht der Weg höchstens QUER_GRAD vom rechten Winkel ab, liegt
# das Stück rechtwinklig zur Fahrbahn (Zeichenungenauigkeit); bei schiefen Kreuzungen bleibt die Richtung des Wegs.
FURT_HALB_M = 2.0           # halbe Breite einer Furt (der Stil zeichnet sie 4 m breit)
HALT_MIN_M = 1.0            # Reste einer Haltelinie, die eine Insel übrig lässt, sind mindestens so lang
UEBERGANG_MIN_M = 1.5       # Reste eines Übergangs, die eine Insel übrig lässt, sind mindestens so lang (sonst fallen sie weg)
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


def uebergaenge_bauen(roh, geteilt=None):
    """→ (linien, flaechen, zaehler, furten). linien: [(kind, syn, [(lon, lat), …])]; furten: {Knoten: (kind, Richtung,
    schief)} der gezeichneten Übergänge – danach richten sich die Haltelinien."""
    knoten = roh["knoten"]
    z = {"knoten": 0, "wege": 0, "errechnet": 0, "inseln": len(roh["inseln"]), "inseln_zu_gross": roh["inseln_zu_gross"],
         "ohne_art": 0, "ohne_fahrbahn": 0, "zu_schief": 0, "doppelt": 0, "auf_insel_gekappt": 0, "auf_insel_weg": 0}
    inseln = _Sperren()               # F283: Furten laufen nicht über Inseln
    for ring in roh["inseln"]:
        inseln.aufnehmen(ring)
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
    if geteilt is None:                # Knoten, die sich mindestens zwei Wege teilen (wie geteilte_knoten, aus den gesammelten Wegen)
        nutzung = {}
        for _t, refs, _p in roh["strassen"] + roh["zufahrten"]:
            for k in set(refs):
                nutzung[k] = nutzung.get(k, 0) + 1
        geteilt = {k for k, v in nutzung.items() if v >= 2}
    plan = PlacementPlan(roh["strassen"] + roh["zufahrten"], geteilt)
    trage = {}         # Knoten → [(breite, vorher, ort, nachher)] der Fahrbahnen, die ihn tragen
    for t, refs, punkte in roh["strassen"] + roh["zufahrten"]:
        if unterirdisch(t) or t.get("area") == "yes":
            continue
        breite = band_m(t)
        e_pl = None if t.get("bau") else plan.fuer(refs)
        if not PlacementPlan.bewegt(e_pl):
            e_pl = None
        if e_pl is not None:
            weg_s = laengen(lokal(punkte)[0])
        for i, ref in enumerate(refs):
            if ref in wichtig:
                vor_, ort_, nach_ = punkte[i - 1] if i > 0 else None, punkte[i], punkte[i + 1] if i + 1 < len(punkte) else None
                if e_pl is not None:
                    # F293: die Fahrbahnmitte liegt seitlich vom Weg; der Übergang quert die ganze Fahrbahn und ist auf ihre Mitte gelegt
                    d_pl, f = PlacementPlan.versatz(e_pl, weg_s[i], weg_s[-1]), 1.0
                    r_ = richtung(vor_, ort_, nach_)
                    if r_ is not None and abs(d_pl) > 1e-6:
                        my_, mx_ = meter_je_grad(ort_[1])
                        n_ = math.hypot(*r_)
                        vx, vy = r_[1] / n_ * d_pl * f / mx_, -r_[0] / n_ * d_pl * f / my_      # rechts der Laufrichtung
                        vor_ = (vor_[0] + vx, vor_[1] + vy) if vor_ else None
                        ort_ = (ort_[0] + vx, ort_[1] + vy)
                        nach_ = (nach_[0] + vx, nach_[1] + vy) if nach_ else None
                trage.setdefault(ref, []).append((breite, vor_, ort_, nach_))
    # Wege: je gequerter Fahrbahn ein Stück; die Art kommt vom Weg oder von seinen Punkten
    weg_knoten, stelle = set(), {}      # stelle: Knoten → [Art, [Nachbarpunkte auf Übergangswegen]]
    for t, refs, punkte in roh["querungen"]:
        a = art(t)
        # F281: sagt der Übergangsweg ausdrücklich „unmarkiert“ (crossing=unmarked/informal oder Markierung no), gilt ein Knotenpunkt mit
        # crossing=uncontrolled ohne Angabe („querung“) nicht dagegen; Zebra, Ampel und ausdrückliche Markierung am Punkt bleiben
        weg_unmarkiert = a is None and ((t.get("crossing") or "").lower() in ("unmarked", "informal") or
                                        (t.get("crossing:markings") or "").lower() in ("no", "none"))
        for k in refs:
            if k not in punkt_art:
                continue
            if weg_unmarkiert and punkt_art[k] == "querung":
                z["querung_gegen_weg"] = z.get("querung_gegen_weg", 0) + 1
                continue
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

    def auf_insel_kappen(linie):
        """Übergang ohne die Teile auf Inseln (F283): Reste unter 1,5 m fallen weg, nichts Übriges → leere Liste."""
        stuecke = inseln.kappen(linie)
        if len(stuecke) == 1 and len(stuecke[0]) == len(linie) and all(
                a == b for a, b in zip(stuecke[0], linie)):
            return [linie]
        z["auf_insel_gekappt"] += 1
        my_, mx_ = meter_je_grad(linie[0][1])
        rest = [st for st in stuecke if math.hypot((st[-1][0] - st[0][0]) * mx_, (st[-1][1] - st[0][1]) * my_) >= UEBERGANG_MIN_M]
        if not rest:
            z["auf_insel_weg"] += 1
        return rest

    for k, (a, nachbarn) in stelle.items():
        fb = fahrbahn_an(trage[k])
        if fb is None:
            z["ohne_fahrbahn"] += 1
            continue
        ort = trage[k][0][2]
        my, mx = meter_je_grad(ort[1])
        lauf = _einheit(nachbarn[0], nachbarn[1], my, mx) if len(nachbarn) >= 2 else _einheit(ort, nachbarn[0], my, mx)
        a = querung_art(a, fb[1])
        q = querung_linie(ort, fb[0], fb[1], lauf)
        if q is None:
            z["zu_schief"] += 1
            continue
        stuecke = auf_insel_kappen(q[0])
        if not stuecke:
            continue
        for st in stuecke:
            linien.append((a, 0, st))
        furten[k] = (a, q[1], q[2], stuecke)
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
        a = querung_art(a, fb[1])
        q = querung_linie(ort, fb[0], fb[1], None)
        stuecke = auf_insel_kappen(q[0])
        if not stuecke:
            continue
        for st in stuecke:
            linien.append((a, 1, st))
        furten[k] = (a, q[1], False, stuecke)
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
SCHMAL_M = 7.0                 # G7: schmaler als das ohne lanes/lane_markings: keine geschätzte Mittellinie (Quelle: Luftbildabgleich, MARKIERUNG-REGELN.md; Annahme der Grenze)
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


def turn_zahlen(tags):
    """Zahl der Einträge von turn:lanes je Richtung → (vorwärts, rückwärts), None = keine Angabe. Auf Einbahnstraßen gilt turn:lanes
    (oder …:forward) für die einzige Richtung; auf Straßen mit Gegenverkehr nur die Angaben …:forward und …:backward – ein bloßes
    turn:lanes ist dort nicht eindeutig (zählt als Widerspruch, siehe widerspruch_turn)."""
    def zahl(wert):
        return len(wert.split("|")) if wert else None
    if einbahn(tags):
        return zahl(tags.get("turn:lanes") or tags.get("turn:lanes:forward")), None
    return zahl(tags.get("turn:lanes:forward")), zahl(tags.get("turn:lanes:backward"))


def widerspruch_turn(tags):
    """Gründe, aus denen die Pfeile eines Wegs fehlen müssen, obwohl turn:lanes dasteht (für die Zählung im Datenlauf):
    „ohne_richtung“ (bloßes turn:lanes bei Gegenverkehr), „zu_wenig“ (weniger Einträge als Fahrstreifen), „unlesbar“ (mehr als 8
    oder leere Einträge)."""
    gruende = []
    eins = einbahn(tags)
    if not eins and tags.get("turn:lanes") and not (tags.get("turn:lanes:forward") or tags.get("turn:lanes:backward")):
        gruende.append("ohne_richtung")
    sp = spuren(tags)
    for ist, soll in zip(turn_zahlen(tags), sp or (None, None)):
        if ist is None:
            continue
        if ist > 8:
            gruende.append("unlesbar")
        elif soll and ist < soll:
            gruende.append("zu_wenig")
    return gruende


SPUR_PLAUSIBEL_M = 2.75            # schmalster Fahrstreifen (RASt 06 innerorts: 2,75 m); eine Angabe lanes, die mehr verlangt als width hergibt, ist unsicher (F275, Rückmeldung 16.12.: lanes=4 bei 9 m)


def _breite_tag(tags):
    try:
        return float(str(tags.get("width")).replace(",", ".").split()[0])
    except (ValueError, IndexError):
        return None


def _schmal(tags):
    """G7: Angabe width unter SCHMAL_M (m); ohne lesbare Angabe nicht schmal."""
    try:
        return float(str(tags.get("width")).replace(",", ".").split()[0]) < SCHMAL_M
    except (ValueError, IndexError):
        return False


def linien_erlaubt(tags):
    """G6: lane_markings=no heißt, es gibt keine Leit- und Mittellinien (Pfeile, Halte- und Radlinien bleiben)."""
    return tags.get("lane_markings") != "no"


def spuren(tags, mit_turn=True, plausibel=True):
    """→ (vorwärts, rückwärts) oder None (keine Markierung); mit_turn=False: wie vor F292, ohne die Zahlen aus turn:lanes. Steht turn:lanes für eine Richtung mit mehr Einträgen, als lanes (bzw.
    lanes:forward/backward) angibt oder fehlt die Zahl ganz, gilt die Zahl der Einträge (F292, 15.12.2026): turn:lanes beschreibt
    die Fahrstreifen genauer als eine über die ganze Länge gemittelte Angabe. Weniger Einträge als Fahrstreifen: die Angabe ist
    unvollständig, die Fahrstreifenzahl bleibt, die Pfeile fehlen (widerspruch_turn)."""
    hw = tags.get("highway")
    n = _zahl(tags.get("lanes"))
    eins = einbahn(tags)
    t_vor, t_rueck = turn_zahlen(tags) if mit_turn else (None, None)
    t_vor = t_vor if t_vor and t_vor <= 8 else None
    t_rueck = t_rueck if t_rueck and t_rueck <= 8 else None
    # D1c: lanes zählt nur Fahrstreifen für Kraftfahrzeuge, die Schlüssel …:lanes zählen den Radfahrstreifen mit (OSM-Wiki „Lanes“, Beispiel
    # lanes=3 mit turn:lanes=left|through|through|right und cycleway:lanes=no|no|lane|no; gelesen 16.12.2026). Hat turn:lanes genau so viele
    # Einträge mehr, wie der Weg Radfahrstreifen hat, ist der Überschuss der Radfahrstreifen – die Zahl aus lanes bleibt. Welcher Eintrag der
    # Radfahrstreifen ist, steht nur in bicycle:lanes/cycleway:lanes; ohne sie bleiben die Pfeile dieses Wegs weg (gezählt), statt zu raten.
    rad_ = rad_seiten(tags)
    if eins:
        if t_vor and n is not None and rad_ and t_vor - n == len(rad_):
            t_vor = None
    else:
        v_, r_ = _zahl(tags.get("lanes:forward")), _zahl(tags.get("lanes:backward"))
        if t_vor and v_ is not None and "right" in rad_ and t_vor - v_ == 1:
            t_vor = None
        if t_rueck and r_ is not None and "left" in rad_ and t_rueck - r_ == 1:
            t_rueck = None
    if eins:
        if t_vor and (n is None or t_vor > n):
            n = t_vor
    elif n is None and (t_vor or t_rueck):
        n = (t_vor or 1) + (t_rueck or 1)
    if n is None:
        # Nur schätzen, wo es sicher ist: Bundes- und Landesstraßen (primary/secondary/trunk) haben in Deutschland
        # zwei Fahrstreifen mit Leitlinie. Kreisstraßen (tertiary) sind oft schmal und unmarkiert – dort nur mit Angabe.
        # G7 (Luftbild Berlin, MARKIERUNG-REGELN.md): ohne lanes und lane_markings und mit einer Breite unter 7 m (Angabe width) keine Schätzung –
        # eine so schmale Straße hat keine Mittellinie. G6: lane_markings=yes ohne lanes heißt zwei Fahrstreifen mit Mittellinie.
        if tags.get("lane_markings") == "yes" and not eins:
            n = 2
        elif hw in ("primary", "secondary", "trunk") and not eins and tags.get("lane_markings") is None and not _schmal(tags):
            n = 2
        else:
            return None
    br_ = _breite_tag(tags) if plausibel else None
    if br_ and n * SPUR_PLAUSIBEL_M > br_ + 1.0:
        # lanes passt nicht zur Breite: die Zahl ist unsicher, es zählt, was die Breite hergibt (ein Streifen je Richtung mindestens) –
        # so wird aus lanes=4 bei 9 m kein Z 295 mit Doppellinie, sondern höchstens eine Leitlinie je Richtung
        n = max(1 if eins else 2, int((br_ + 1.0) // SPUR_PLAUSIBEL_M))
    if eins:
        return (n, 0)
    if n < 2:
        return None
    v, r = _zahl(tags.get("lanes:forward")), _zahl(tags.get("lanes:backward"))
    abgeleitet = False
    if t_vor and (v is None or t_vor > v):
        v, abgeleitet = t_vor, True
    if t_rueck and (r is None or t_rueck > r):
        r, abgeleitet = t_rueck, True
    if abgeleitet:
        if v and r:
            return (v, r)
        if v:
            return (v, max(1, n - v))
        return (max(1, n - r), r)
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
        n = math.hypot(dx, dy)
        normale.append((dy / n, -dx / n) if n > 0.05 else None)
    # Nullstrecken (doppelte Punkte) übernehmen die Richtung der Nachbarstrecke – sonst bliebe der Punkt unversetzt (Spitze, F289-Fund)
    for i in range(len(normale)):
        if normale[i] is None:
            normale[i] = next((normale[j] for j in range(i + 1, len(normale)) if normale[j] is not None), None) or \
                next((normale[j] for j in range(i - 1, -1, -1) if normale[j] is not None), (0.0, 0.0))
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
#          Abbiegeast. Länge 5,0 m auf Straßen außer Autobahnen (7,5 m, 50 % länger und 20 % breiter) und 3,0 m auf Radfahrstreifen: DVR/DSGS-
#          Leitfaden Fahrbahnmarkierungen 2014, Anhang A2 „Wichtige Abmessungen aus den RMS (Teil 1)“, Zeichen 297 (BELEGT; Radfahrstreifen-Pfeile
#          bauen wir nicht). Spitzenlänge, Spitzenbreite und Schaftbreite: GEMESSEN am Luftbild (TrueDOP Berlin 2026, 0,2 m je Bildpunkt,
#          D1b 16.12.2026, unabhängig von unserer Platzierung): 67 gerade Pfeile an 38 Kreuzungen in Mitte, Friedrichshain und Lichtenberg
#          (Bild entzerrt, Äquivalentbreite je Zeile, Profil Schaft + dreieckige Spitze mit Unschärfe angepasst; die Unschärfe an den
#          Leitlinien-Strichen derselben Aufnahmen geeicht, 48 Pfeile; Vorwärtssimulation für den Messfehler). Länge 5,2 ± 0,4 m (bestätigt die
#          5,0 m), Spitzenlänge 2,2 ± 0,3 m (Messfehler +0,1 m → 2,0 m; die frühere Annahme 1,3 m war zu kurz), Schaftbreite roh 0,27 m,
#          geeicht 0,15 bis 0,18 ± 0,05 m (je nach angenommener Leitlinienbreite 0,12/0,15 m) → 0,2 m, Spitzenbreite (Grundlinie des Dreiecks)
#          roh 0,63 ± 0,08 m, geeicht 0,34 bis 0,43 ± 0,1 m → 0,5 m (die frühere Annahme 1,1 m war doppelt so breit). Breiten sind bei 0,2 m je
#          Bildpunkt nur mit dieser Unsicherheit messbar (Unschärfe und Rauschen vergrößern sie, die Eichung verkleinert sie), Länge und
#          Spitzenlänge sind sicher. Der Abbiegewinkel 38°/20° und die Form des Abbiegeasts bleiben ANNAHME (gebogene Pfeile lassen sich mit diesem
#          Verfahren nicht anpassen). Der Rand des Abbiegeasts ist am Kachelraster (0,09 m bei Zoom 16) etwas gestuft.
#          Stand D1c (16.12.2026): Spitzenbreite, Spitzenlänge und Schaftbreite sind GEMESSEN, ±0,1 m, NICHT BELEGT. Der Leitfaden zeigt in
#          Anhang A2 (S. 31) eine Zeichnung der Pfeile, bemaßt ist dort nur die Länge 5,0 m. Aus der Zeichnung abgelesen (Annahme: maßstäblich,
#          geeicht an den 5,0 m): Spitze 0,50 m breit und 1,96 m lang, Schaft 0,15 m unter der Spitze bis 0,27 m am Fuß – das deckt sich mit
#          der Luftbildmessung, ist aber keine Maßzahl. Die RMS-1 selbst (FGSV 330/1, kostenpflichtig) liegt nicht vor.
#   apple  kürzer und kräftiger wie in Apple Karten: Länge 3,4 m, Schaft 0,5 m, Spitze 1,4 m breit und 1,1 m lang (Schätzung
#          nach dem Bildeindruck, keine Messung).
# Die Flächen kommen als kind „pfeil-flaeche“ (ein Ring je Teil des Pfeils) in die Ebene markierungen; ein älterer Stil
# kennt die Art nicht und zeichnet nichts – darum bleibt der Standard bis zur Wahl die Linienform.
PFEIL_FORMEN = {
    "rms": {"laenge": 5.0, "schaft": 0.2, "spitze_b": 0.5, "spitze_l": 2.0, "wurzel": 3.0,
            "ast": {"links": 38.0, "schraeg": 20.0}, "basis": {"links": (1.2, 0.55), "schraeg": (1.4, 0.30)}},
    "apple": {"laenge": 3.4, "schaft": 0.5, "spitze_b": 1.4, "spitze_l": 1.1, "wurzel": 2.0,
              "ast": {"links": 40.0, "schraeg": 22.0}, "basis": {"links": (0.9, 0.5), "schraeg": (1.2, 0.3)}},
}


def _versetzen_glatt(pfad, d):
    """Pfad um d nach rechts versetzen, mit der Normalen aus den Nachbarpunkten (kein Eckenversatz wie bei versetzen(): die Kurve des
    Abbiegeasts bleibt glatt und der Rand wellt nicht, F279-Rückmeldung 16.12.); die Länge am Anfang und Ende bleibt erhalten."""
    aus = []
    for i, q in enumerate(pfad):
        a_ = pfad[max(i - 1, 0)]
        b_ = pfad[min(i + 1, len(pfad) - 1)]
        n = math.hypot(b_[0] - a_[0], b_[1] - a_[1]) or 1.0
        aus.append((q[0] + d * (b_[1] - a_[1]) / n, q[1] - d * (b_[0] - a_[0]) / n))
    return aus


def _bezier(p0, p1, p2, p3, n=24):
    return [tuple((1 - u) ** 3 * a + 3 * (1 - u) ** 2 * u * b + 3 * (1 - u) * u * u * c + u ** 3 * d
                  for a, b, c, d in zip(p0, p1, p2, p3)) for u in (j / n for j in range(n + 1))]


def _pfeil_ring(pfad, breite, spitze_b, spitze_l):
    """Pfeil aus einer Mittellinie (f, q) mit Schaftbreite und gefüllter Spitze am Ende → ein Ring (f, q)."""
    a, b = pfad[-2], pfad[-1]
    n = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    d = ((b[0] - a[0]) / n, (b[1] - a[1]) / n)
    senkrecht = (-d[1], d[0])
    spitze = (b[0] + d[0] * spitze_l, b[1] + d[1] * spitze_l)
    seite_a, seite_b = _versetzen_glatt(pfad, -breite / 2), _versetzen_glatt(pfad, breite / 2)      # positiv = rechts; hier (f, q) mit q nach links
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
            bf = max(bf, m["spitze_l"] * math.cos(winkel) + 0.15)   # die Spitze des Asts endet vor der Pfeilspitze (bei langer Spitze weiter hinten)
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


def verlaengert(punkte, vorn, hinten, m):
    """Linie (lokale Meter) am Anfang (vorn) und/oder Ende (hinten) um m geradeaus verlängern (Gabelknoten: die Streifen von Straße und
    Ast überdecken sich dort ein Stück, keine Naht an den Bandstößen)."""
    if len(punkte) < 2 or not (vorn or hinten):
        return punkte
    aus = list(punkte)
    if vorn:
        a, b = aus[0], aus[1]
        n = math.hypot(b[0] - a[0], b[1] - a[1])
        if n > 1e-6:
            aus.insert(0, (a[0] - (b[0] - a[0]) / n * m, a[1] - (b[1] - a[1]) / n * m))
    if hinten:
        a, b = aus[-2], aus[-1]
        n = math.hypot(b[0] - a[0], b[1] - a[1])
        if n > 1e-6:
            aus.append((b[0] + (b[0] - a[0]) / n * m, b[1] + (b[1] - a[1]) / n * m))
    return aus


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


def spurlage(xy, s, bezug, auto_l, auto_r, n, insel_sperre, z):
    """Verteilung der Fahrstreifen auf die von Inseln freie Breite des Bands: → (Längen, [(links, rechts)]) im Abstand LAGE_SCHRITT_M
    oder (None, None), wenn keine Insel in das Band ragt. Nur eine Insel, die von einer Seite her hineinragt, schiebt die Streifen
    zusammen (Insel in der Mitte, zu enge Streifen: unverändert)."""
    ende = s[-1]
    ss = [min(ende, k * LAGE_SCHRITT_M) for k in range(int(ende / LAGE_SCHRITT_M) + 1)]
    if ende - ss[-1] > 1e-6:
        ss.append(ende)
    x0, y0, mx, my = bezug
    achsen = []
    for wo in ss:
        za = zufahrt_achse(xy, s, wo, True, lang=2.0)
        achsen.append(za)
    if any(za is None for za in achsen):
        return None, None

    def drin(za, d):
        (px, py), (ux, uy) = za
        return insel_sperre.drin(x0 + (px + uy * d) / mx, y0 + (py - ux * d) / my)

    # erst nur die Ränder prüfen (billig); ragt dort nirgends eine Insel hinein, bleibt alles, wie es war
    if not any(drin(za, auto_l + 0.3) or drin(za, auto_r - 0.3) for za in achsen):
        return None, None
    schritte = max(2, int(round((auto_r - auto_l) / LAGE_PROBE_M)))
    ab, geaendert = [], False
    for za in achsen:
        treffer = [drin(za, auto_l + (auto_r - auto_l) * k / schritte) for k in range(schritte + 1)]
        if not any(treffer):
            ab.append((auto_l, auto_r))
            continue
        links = 0
        while links <= schritte and treffer[links]:
            links += 1
        rechts = 0
        while rechts <= schritte and treffer[schritte - rechts]:
            rechts += 1
        if links > schritte or any(treffer[links:schritte + 1 - rechts]):
            ab.append((auto_l, auto_r))          # Insel mitten im Band oder ganz darüber: nichts zu verteilen
            continue
        a_, b_ = auto_l + (auto_r - auto_l) * links / schritte, auto_r - (auto_r - auto_l) * rechts / schritte
        if b_ - a_ < n * SPUR_MIN_M:
            z["spur_zu_eng"] += 1
            ab.append((auto_l, auto_r))
            continue
        ab.append((a_, b_))
        geaendert = True
    if not geaendert:
        return None, None
    z["spur_unter_insel"] += 1
    return ss, ab


AUSLAUF_M = 15.0            # so weit (höchstens ein Drittel des Wegs) läuft das Band an reinen Übergängen auf die Nachbarbreite aus


def band_halb_bei(w, wo):
    """Halbe Breite des gezeichneten Bands (Fahrstreifen plus Radstreifen) an der Stelle wo – mit dem Auslauf an reinen Übergängen."""
    breite, ende = w["breite"], w["s"][-1]
    halb = breite / 2
    lauf = min(AUSLAUF_M, ende / 3)
    for ziel, abstand in ((w["ziel_a"], wo), (w["ziel_e"], ende - wo)):
        if ziel is not None and 0.0 <= abstand < lauf:
            halb = min(halb, (ziel + (breite - ziel) * abstand / lauf) / 2)
    return halb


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


# ---------- F288 / F273 (15.12.2026): Kreuzungsfläche aus den Bandenden statt runder Scheibe ----------
# Die Bänder enden stumpf am Knoten, jedes rechtwinklig zu seiner Achse. Zwei Bänder, die sich dort treffen, lassen auf der
# Außenseite einer Biegung einen Keil frei und ihre Ecken ragen über den Rand des anderen Bands. Die runde Scheibe, die bisher
# an jedem Knoten lag (Radius halbe Breite der breitesten Fahrbahn plus 0,2 m), füllte den Keil, stand aber an jeder Einmündung
# als kleine Beule über dem Straßenrand. Jetzt füllt ein Fächer genau den Keil: von der Ecke des einen Bands in einem Bogen um den
# Knoten zur Ecke des anderen (wie die runde Verbindung einer Linie), nur dort, wo zwischen zwei benachbarten Armen mehr als
# 180° frei sind. Wo die Arme eine Kreuzung oder Einmündung bilden, überdecken sich die Bänder; dort braucht es keine Fläche.
PUNKT_R_M = 0.8             # kleiner Platzhalter am Knoten (Mitte der Kreuzung, Merkmal b): der Stil setzt dort keine Einbahn-Pfeile
FAECHER_MIN_GRAD = 1.0      # kleinere Keile bleiben ohne Fläche
FAECHER_UEBER = math.radians(4.0)


def knoten_faecher(arme_):
    """Fächer an einem Knoten: arme_ [(Winkel in Bogenmaß, halbe Breite m, Kennung des durchlaufenden Wegs oder None)], Winkel
    gegen den Uhrzeigersinn von Osten, Richtung vom Knoten weg. → [(Ring in lokalen Metern um den Knoten, halbe Breite)]. Ein Fächer
    liegt zwischen zwei benachbarten Armen, die mehr als 180° (plus FAECHER_MIN_GRAD) auseinander liegen; die beiden Arme eines
    durchlaufenden Wegs bekommen keinen (der Linienzug in der Karte rundet die Biegung selbst)."""
    aus = []
    ordnung = sorted(arme_, key=lambda a: a[0])
    n = len(ordnung)
    if n < 2:
        return aus
    for k in range(n):
        a, b = ordnung[k], ordnung[(k + 1) % n]
        luecke = (b[0] - a[0]) % (2 * math.pi)
        if luecke <= math.pi + math.radians(FAECHER_MIN_GRAD):
            continue
        if a[2] is not None and a[2] == b[2]:
            continue
        # Bogen von der linken Ecke des Arms a (90° gegen den Uhrzeigersinn) zur rechten Ecke von b (90° im Uhrzeigersinn)
        # ein paar Grad weiter zu den Armen hin (dort liegt der Fächer noch im Band): die Ecken liegen sicher im Inneren, kein Spalt am Rand
        von, bis = a[0] + math.pi / 2 - FAECHER_UEBER, a[0] + luecke - math.pi / 2 + FAECHER_UEBER
        schritte = max(2, int(math.ceil((bis - von) / math.radians(10.0))))
        ring = [(0.0, 0.0)]
        for j in range(schritte + 1):
            u = j / schritte
            w = von + (bis - von) * u
            r = a[1] + (b[1] - a[1]) * u
            ring.append((r * math.cos(w), r * math.sin(w)))
        aus.append((ring, max(a[1], b[1])))
    return aus


# ---------- F275 (16.12.2026, neu gefasst): Gabelung – die Fahrbahn läuft durch, zwischen den Richtungsfahrbahnen öffnet sich eine Nase ----------
# Wo eine Straße mit Gegenverkehr (ungeteilt, Band bt) in zwei Einbahn-Äste (Richtungsfahrbahnen) übergeht, gibt es keine
# Kreuzungsfläche und keinen Trichter. Die beiden Äste beginnen am Knoten Seite an Seite, jeder halb so breit wie die Straße
# (Achse bt/4 neben der Mitte, Band bt/2, Außenkante = Außenkante der Straße, Innenkanten berühren sich in der Mitte). Beim
# Auseinanderlaufen bleibt das so, bis die Achsen ihren natürlichen Abstand erreicht haben (Achsabstand / 2 ≥ bt/4: Achse liegt
# dann wieder auf dem OSM-Weg); das Band wächst dabei stetig auf seine Breite (Außenkante = 2 × Abstand von der Mitte), bis sich
# die Innenkanten lösen: dort beginnt die Nase (Mittelstreifen), spitz, und weitet sich auf den echten Abstand der beiden Wege.
# Leit- und Randlinien folgen den Achsen und Bändern der Äste; die Mittellinie der Straße läuft bis zur Nase weiter.
GABEL_WINKEL = 65.0          # so weit dürfen die beiden Äste auseinanderlaufen (Grad; Kreisverkehre liegen darüber)
GABEL_GEGENUEBER = 55.0      # so weit darf die Straße von der genauen Gegenrichtung der Äste abweichen (Grad)
GABEL_MAX_M = 60.0           # bis dahin muss die Nase beginnen (die Äste laufen weit genug auseinander)
GABEL_MIN_M = 6.0            # kürzere Äste: keine Gabelung
GABEL_SCHRITT_M = 1.0
GABEL_INSEL_M = 6.0          # Länge des Achsenstücks ab dem Gabelknoten, das auf Inseln geprüft wird
GABEL_INSEL_ABST_M = 4.0     # eine Insel näher als das an dieser Achse (Querungshilfe am Knoten): Kreuzung, keine Gabel. Weiter weg: Mittelinsel der Gabel, bleibt Gabel
GABEL_BAULICH_M = 2.0        # ab so viel Abstand der Innenkanten ist die Trennung baulich (dunkler Mittelstreifen); darunter Doppellinie auf Fahrbahn
GABEL_RAD_MIN_M = 30.0       # Radfahrstreifen auf Gabelästen unter 30 m, deren Ende nur Wegwechsel ist, werden nicht gezeichnet
GABEL_SPITZE_M = 10.0        # so lang läuft die Spitze des dunklen Mittelstreifens aus
GLEIS_ACHSE_M = 1.5          # G8: ein Gleis höchstens so weit von der Achse liegt „in der Fahrbahnmitte“; ab 50 % der Strecke entfällt die Mittellinie
SPERR_ABSTAND_M = 1.0        # G4: Abstand der Schrägstriche einer Sperrfläche [Wissen, nicht belegt; VLB-Regelplan RP 200 nennt Neigung 1:1 und mindestens 4 Striche]
SPERR_STRICHE_MIN = 4        # G4: mindestens so viele Schrägstriche (VLB RP 200, sekundär)
SPERR_STRICH_MIN_M = 0.8     # G4: kürzere Strichstücke am Rand entfallen
EINMUENDUNG_RAND_M = 3.0     # G9: die Mittellinie läuft durch die Einmündung; über deren Breite plus so viel (je Seite) wird Z 295 zur Leitlinie (RMS-1: Leitlinie im Knotenbereich 3 m/3 m, DVR-Leitfaden 2014, Anhang A2)
#                              Luftbildabgleich D1c (16.12.2026, TrueDOP 2026): von 10 zufälligen Einmündungen ohne Schatten läuft die Leitlinie an 7
#                              gestrichelt durch, an 1 ist sie unterbrochen, 2 Straßen haben gar keine Mittelmarkierung, durchgezogen ist keine.
UNTERBR = ("unterbr",)       # Zusatz an rad: Breitstrich unterbrochen 0,5 m/0,5 m über eine Einmündung (G10, RMS-1 nach DVR-Leitfaden; der Stil strichelt)
GABEL_STRICH_MIN_M = 1.5        # kürzere Strichstücke einer gestrichelten Linie am Knoten gelten als Fehler (Regel stummel)
GABEL_INSEL_SUCHE_M = 60.0    # G3: eine Insel (OSM) zwischen den Ästen bis zu so weit vom Knoten bestimmt, wo die dunkle Trennung beginnt
GABEL_FUELL_UEBER_M = 0.3    # die Füllung zwischen den Ästen reicht so weit in deren Band hinein (sonst zeigt sich an der Naht ein dunkler Strich)
GABEL_DOPPEL_M = 0.12        # Abstand jeder Linie der Doppellinie (Z 295, ab 2 Fahrstreifen je Richtung) von der Mitte: Strich 0,12 m, lichter Abstand 0,12 m [RMS-1 über DVR-Leitfaden 2014, Anhang A2]
_GRUND = []                  # Zähler-Hilfe: Gründe, aus denen gabel_analyse keine Gabelung erkennt (wird in gabel_profile geleert)


def _nein(grund):
    _GRUND.append(grund)
    return None
GABEL_RUNDUNG_M = 1.2        # Rundung der Übergänge im Verlauf von Verschiebung und Bandbreite (m)
GABEL_UEBERLAPP_M = 1.0     # Radfahrstreifen von Straße und Ast überdecken sich am Gabelknoten um so viel
GABEL_NAHT_M = 3.0          # Längslinien und Radfahrstreifen reichen bis an den Gabelknoten, wenn sie näher als so weit davor enden


def _unit(v):
    n = math.hypot(*v)
    return (v[0] / n, v[1] / n) if n > 1e-9 else None


def _ohne_doppelte_xy(xy):
    aus = []
    for p in xy:
        if not aus or math.hypot(p[0] - aus[-1][0], p[1] - aus[-1][1]) > 1e-6:
            aus.append(p)
    return aus


def _profil_glatt(werte, runden=3):
    """Mittelt jeden Wert mit seinen Nachbarn (Anfang und Ende bleiben): nimmt die Welligkeit aus Profilen, die aus Kurven stammen."""
    w = list(werte)
    for _ in range(runden):
        w = [w[0]] + [(w[i - 1] + 2 * w[i] + w[i + 1]) / 4 for i in range(1, len(w) - 1)] + [w[-1]] if len(w) > 2 else w
    return w


def _konvexe_huelle(punkte):
    """Konvexe Hülle (Andrew) einer Punktmenge, gegen den Uhrzeigersinn."""
    pts = sorted(set((round(x, 6), round(y, 6)) for x, y in punkte))
    if len(pts) < 3:
        return pts

    def halb(liste):
        h = []
        for p in liste:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h
    unten, oben = halb(pts), halb(pts[::-1])
    return unten[:-1] + oben[:-1]


def gabel_analyse(strasse, ast_a, ast_b, inseln=()):
    """Gabelung am Knoten (0, 0): `strasse` = (Linie vom Knoten weg [(x, y), …] in lokalen Metern, Bandbreite bt), `ast_a`, `ast_b` ebenso.
    → None (keine Gabelung: Äste weniger als GABEL_WINKEL auseinander, Straße ihnen bis auf GABEL_GEGENUEBER gegenüber, beide Äste
    länger als GABEL_MIN_M, Nase innerhalb von GABEL_MAX_M) oder {"h0", "aussen": (Einheitsvektor links, rechts), "a"/"b": {"m": [...],
    "w": [...]}, "s_nase", "mitte": [(x, y), …]}. m[k] ist die Verschiebung der Achse nach außen, w[k] die Bandbreite des Asts bei Länge
    k·GABEL_SCHRITT_M ab dem Knoten. `inseln`: Ringe (lokale Meter) der OSM-Inseln in der Nähe; die dunkle Trennung beginnt dort, wo die Achse
    zwischen den Ästen in eine Insel läuft (G3), ohne Insel erst, wo die Innenkanten GABEL_BAULICH_M auseinanderliegen."""
    (pt, bt), (pa, ba), (pb, bb) = strasse, ast_a, ast_b
    pa, pb, pt = _ohne_doppelte_xy(pa), _ohne_doppelte_xy(pb), _ohne_doppelte_xy(pt)
    la, lb, lt = laengen(pa), laengen(pb), laengen(pt)
    if len(pa) < 2 or len(pb) < 2 or len(pt) < 2 or min(la[-1], lb[-1]) < GABEL_MIN_M or lt[-1] < 1.0:
        return _nein("aeste_zu_kurz")

    def bei(pfad, s, wo):
        return punkt_bei(pfad, s, min(max(wo, 0.0), s[-1] - 1e-7))

    def richtung_bei(pfad, s, wo, halb=1.5):
        a, b = bei(pfad, s, wo - halb), bei(pfad, s, wo + halb)
        return _unit((b[0][0] - a[0][0], b[0][1] - a[0][1])) if a and b else None

    da, db = richtung_bei(pa, la, 4.0, 4.0), richtung_bei(pb, lb, 4.0, 4.0)       # Sehne über die ersten 8 m
    d_t = richtung_bei(pt, lt, 0.0, 6.0)
    if da is None or db is None or d_t is None:
        return _nein("aeste_zu_kurz")
    if math.degrees(math.acos(max(-1.0, min(1.0, da[0] * db[0] + da[1] * db[1])))) >= GABEL_WINKEL:
        return _nein("winkel_zu_gross")
    mitte = _unit((da[0] + db[0], da[1] + db[1]))
    if mitte is None or d_t[0] * mitte[0] + d_t[1] * mitte[1] > -math.cos(math.radians(GABEL_GEGENUEBER)):
        return _nein("strasse_nicht_gegenueber")
    h0 = bt / 4.0
    grenze = min(GABEL_MAX_M, la[-1], lb[-1])
    n = int(grenze / GABEL_SCHRITT_M)
    halbe_abstaende = []
    for k in range(n + 1):
        x, y = bei(pa, la, k * GABEL_SCHRITT_M)[0], bei(pb, lb, k * GABEL_SCHRITT_M)[0]
        halbe_abstaende.append(math.hypot(x[0] - y[0], x[1] - y[1]) / 2)
    # Nase: wo die Bänder (Breite 2 × Abstand, höchstens die eigene) sich lösen = Abstand/2 ≥ halbe eigene Breite;
    # Verschiebung endet, wo der Abstand/2 ≥ h0 ist
    def erster(bed):
        for k, h in enumerate(halbe_abstaende):
            if bed(h):
                return k
        return None

    k_a, k_b = erster(lambda h: h >= ba / 2), erster(lambda h: h >= bb / 2)
    k_m = erster(lambda h: h >= h0)
    # Läuft die Gabel innerhalb der kürzeren Ast-Länge (höchstens GABEL_MAX_M) nicht weit genug auseinander, gleicht ein sanfter
    # Übergang am Ende die Verschiebung und die Breite an: die Bänder überdecken sich dort noch (die Nase beginnt später)
    unfertig = k_a is None or k_b is None or k_m is None
    if unfertig:
        k_a, k_b, k_m = (n if k is None else k for k in (k_a, k_b, k_m))
    k_nase = max(k_a, k_b)
    # links/rechts in Richtung der Straße in die Gabel hinein
    links = (-mitte[1], mitte[0])
    ka, kb = bei(pa, la, grenze), bei(pb, lb, grenze)
    if (ka[0][0] - kb[0][0]) * links[0] + (ka[0][1] - kb[0][1]) * links[1] < 0:
        aussen_a, aussen_b = (-links[0], -links[1]), links        # Ast a liegt rechts
    else:
        aussen_a, aussen_b = links, (-links[0], -links[1])
    def aussen_normale(pfad_, s_, wo, aussen):
        d_ = richtung_bei(pfad_, s_, wo)
        if d_ is None:
            return None
        nl = (-d_[1], d_[0])
        return nl if nl[0] * aussen[0] + nl[1] * aussen[1] > 0 else (-nl[0], -nl[1])

    tab = {}
    e_ = GABEL_RUNDUNG_M

    def pos(x_):
        """max(x, 0), im Bereich ±e_ um den Knick durch eine Parabel ersetzt (stetig differenzierbar, sonst exakt)."""
        return x_ if x_ >= e_ else 0.0 if x_ <= -e_ else (x_ + e_) ** 2 / (4 * e_)

    def smax(a_, b_):
        return b_ + pos(a_ - b_)

    def smin(a_, b_):
        return a_ - pos(a_ - b_)

    def weich(k):
        u = k / max(1, n)
        return u * u * (3 - 2 * u)
    for name, b_ast, k_ast in (("a", ba, k_a), ("b", bb, k_b)):
        # weiche Übergänge statt Knicken (max/min mit Rundung GABEL_RUNDUNG_M): sonst zeigt die Außenkante dort, wo die Verschiebung
        # endet und das Band seine volle Breite erreicht, einen sichtbaren Knick – in Kurven besonders
        m = [smax(h0 - halbe_abstaende[k], 0.0) for k in range(n + 1)]
        w = [smin(b_ast, 2 * smax(halbe_abstaende[k], h0)) if k < k_ast else b_ast for k in range(n + 1)]
        if unfertig:
            m = [m[k] * (1 - weich(k)) for k in range(n + 1)]
            w = [w[k] + (b_ast - w[k]) * weich(k) for k in range(n + 1)]
        m, w = _profil_glatt(m), _profil_glatt(w)
        tab[name] = {"m": m, "w": w}
    # Innenkanten der beiden Äste (lokale Meter) und ihre Mitte: wo sie näher als GABEL_BAULICH_M beieinander liegen, bleibt die
    # Fläche durchgehend Fahrbahn und die Richtungen trennt eine Doppellinie; erst ab GABEL_BAULICH_M öffnet sich ein dunkler
    # Mittelstreifen, spitz (die Auffüllung schrumpft auf GABEL_SPITZE_M Länge). Die Auffüllung deckt die Lücke zwischen den Innenkanten.
    innen_a, innen_b = [], []
    for k in range(n + 1):
        wo = k * GABEL_SCHRITT_M
        ps = []
        for pfad_, s_, aussen, name in ((pa, la, aussen_a, "a"), (pb, lb, aussen_b, "b")):
            pk = bei(pfad_, s_, wo)[0]
            nk = aussen_normale(pfad_, s_, wo, aussen) or aussen
            d_in = tab[name]["m"][k] - tab[name]["w"][k] / 2
            ps.append((pk[0] + nk[0] * d_in, pk[1] + nk[1] * d_in))
        innen_a.append(ps[0])
        innen_b.append(ps[1])
    mitte_k = [((x[0] + y[0]) / 2, (x[1] + y[1]) / 2) for x, y in zip(innen_a, innen_b)]
    lueck = [math.hypot(x[0] - y[0], x[1] - y[1]) for x, y in zip(innen_a, innen_b)]
    k2 = next((k for k, g_ in enumerate(lueck) if g_ >= GABEL_BAULICH_M), None)
    # G3 (Nase nur mit Beleg): liegt eine OSM-Insel zwischen den Ästen auf der Achse, ist die Fläche bis zu ihr Fahrbahn und die Mittellinie
    # läuft bis zu ihr; dort beginnt die Trennung (die Insel selbst zeichnet die Ebene inseln)
    k_insel = next((k for k, q_ in enumerate(mitte_k) if k >= 1 and any(im_ring(q_[0], q_[1], r_) for r_ in inseln)), None)
    k_f = k2 if k_insel is None or k2 is None else max(k2, k_insel)     # hier endet die durchgehende Fläche, ab hier läuft die Spitze aus
    k_ende = n if k2 is None else min(n, k_f + int(GABEL_SPITZE_M / GABEL_SCHRITT_M))
    fuell_a, fuell_b = [], []
    for k in range(k_ende + 1):
        g_ = lueck[k]
        if k2 is None or k <= k_f or g_ < 1e-6:
            f = 0.0                                              # durchgehend Fahrbahn bis zur Mitte
        else:
            fade = max(0.0, 1.0 - (k - k_f) / max(1.0, GABEL_SPITZE_M / GABEL_SCHRITT_M))
            f = 1.0 - min(g_ / 2, 1.0 * fade) / (g_ / 2)         # Anteil der Lücke, der dunkel bleibt
        fuell_a.append((mitte_k[k], innen_a[k], f))
        fuell_b.append((mitte_k[k], innen_b[k], f))

    def ring(liste):
        aussen_ = []
        for m_, i, _f in liste:                                  # Außenkante der Füllung ein Stück in das Band der Äste hinein: keine Naht
            d_ = math.hypot(i[0] - m_[0], i[1] - m_[1])
            e_ = GABEL_FUELL_UEBER_M / d_ if d_ > 1e-6 else 0.0
            aussen_.append((i[0] + (i[0] - m_[0]) * e_, i[1] + (i[1] - m_[1]) * e_))
        innen_ = []
        for m_, i, f in liste:                                   # die beiden Hälften überlappen sich an der Mitte (sonst bleibt dort eine Haarlinie)
            d_ = math.hypot(i[0] - m_[0], i[1] - m_[1])
            e_ = (1.0 - f) * GABEL_FUELL_UEBER_M / d_ if d_ > 1e-6 else 0.0
            innen_.append((m_[0] + (i[0] - m_[0]) * (f - e_), m_[1] + (i[1] - m_[1]) * (f - e_)))
        return aussen_ + innen_[::-1]
    # G1/G2: die Mittellinie der Straße läuft zwischen den Ästen weiter, bis ein echtes Ende kommt: die Insel (G3) oder der Beginn der
    # dunklen Trennung; bleiben die Äste bis zu ihrem Ende dicht beieinander, läuft sie über die ganze Gabelung
    k_lin = k_insel if k_insel is not None else (k2 if k2 is not None else n)
    pfad = mitte_k[:k_lin + 1] if k_lin >= 1 else []
    if len(pfad) > 4:      # Wellen aus den Innenkanten der Äste herausmitteln (Anfang und Ende bleiben)
        for _ in range(3):
            pfad = [pfad[0]] + [((pfad[i - 1][0] + 2 * pfad[i][0] + pfad[i + 1][0]) / 4, (pfad[i - 1][1] + 2 * pfad[i][1] + pfad[i + 1][1]) / 4)
                                for i in range(1, len(pfad) - 1)] + [pfad[-1]]
    # Einheitsvektoren nach außen: senkrecht zur Achse am Knoten, auf die Außenseite der Gabel
    def normale_aussen(d, aussen):
        nl = (-d[1], d[0])
        return nl if nl[0] * aussen[0] + nl[1] * aussen[1] > 0 else (-nl[0], -nl[1])
    k_keil = k_f if k2 is not None else n                   # bis hierhin ist die Fläche zwischen den Innenkanten durchgehend Fahrbahn
    keil = innen_a[:k_keil + 1] + innen_b[:k_keil + 1][::-1]
    return {"h0": h0, "aussen": (aussen_a, aussen_b), "a": tab["a"], "b": tab["b"], "s_nase": k_nase * GABEL_SCHRITT_M, "keil": keil, "trennung": k2 is not None,
            "s_ende": max(k_nase, k_m) * GABEL_SCHRITT_M, "mitte": pfad, "achse": mitte_k, "fuell": [ring(fuell_a), ring(fuell_b)],
            "richtung_a": da, "richtung_b": db, "unfertig": unfertig}


def gabel_profile(roh):
    """Alle Gabelungen aus den gesammelten Wegen: {(Knoten, Nachbarknoten des Wegs): Eintrag}. Eintrag: {"anfang": Weg beginnt am Knoten,
    "vorz": +1/−1 (Außenseite rechts/links der Wegrichtung), "m": [...], "w": [...], "s_nase": …, "s_ende": …, "h0": …, "knoten": …}.
    Dazu je Knoten ("mitte", Knoten) → (Linie in Längen-/Breitengrad, Art der Mittellinie)."""
    enden, mitten = {}, set()
    for i, (t, refs, punkte) in enumerate(roh["strassen"]):
        if unterirdisch(t) or t.get("area") == "yes" or len(refs) < 2:
            continue
        for k in range(1, len(refs) - 1):
            mitten.add(refs[k])
        enden.setdefault(refs[0], []).append((i, True))
        enden.setdefault(refs[-1], []).append((i, False))
    aus, stat = {}, {}
    gleise = _Gleise(roh.get("gleise", ()))

    def zaehle(grund):
        stat[grund] = stat.get(grund, 0) + 1

    for knoten, liste in enden.items():
        if len(liste) != 3 or knoten in mitten:
            continue
        zaehle("knoten_mit_3_wegen")
        arme = []
        for i, anfang in liste:
            t, refs, punkte = roh["strassen"][i]
            pfad_ll = punkte if anfang else punkte[::-1]
            my_, mx_ = meter_je_grad(pfad_ll[0][1])
            pfad = [((lon - pfad_ll[0][0]) * mx_, (lat - pfad_ll[0][1]) * my_) for lon, lat in pfad_ll]
            fliesst_weg = anfang != (t.get("oneway") == "-1")
            arme.append((i, anfang, t, pfad, band_m(t), fliesst_weg, (pfad_ll[0], mx_, my_)))
        zwei = [a for a in arme if not einbahn(a[2])]
        ein = [a for a in arme if einbahn(a[2])]
        if len(zwei) != 1 or len(ein) != 2 or ein[0][5] == ein[1][5]:
            zaehle("nicht_ein_zweirichtungsweg_und_zwei_gegenlaeufige_einbahnaeste")
            continue
        klassen = {a[2].get("highway") for a in arme}
        namen = {a[2].get("name") for a in arme}
        if len(klassen) != 1 and (len(namen) != 1 or None in namen):
            zaehle("klasse_und_name_verschieden")
            continue
        if any(a[2].get("bau") for a in arme):
            zaehle("baustelle")
            continue
        del _GRUND[:]
        (lon0, lat0), mx_, my_ = zwei[0][6]
        # OSM-Inseln in der Nähe (lokale Meter) für G3: wo sie auf der Achse zwischen den Ästen beginnen, beginnt die dunkle Trennung
        # G1: auch eine Sperrfläche beendet die Mittellinie (Z 298 darf nicht befahren werden)
        inseln_lok = [[((lo - lon0) * mx_, (la_ - lat0) * my_) for lo, la_ in ring] for ring in list(roh["inseln"]) + list(roh.get("sperrflaechen", ()))
                      if min(abs(ring[0][0] - lon0) * mx_, abs(ring[0][1] - lat0) * my_) < GABEL_INSEL_SUCHE_M + 40.0]
        erg = gabel_analyse((zwei[0][3], zwei[0][4]), (ein[0][3], ein[0][4]), (ein[1][3], ein[1][4]), inseln_lok)
        if erg is None:
            zaehle(_GRUND[-1] if _GRUND else "sonstiges")
            continue
        # eine Insel (Querungshilfe) zwischen den Ästen: die Fahrbahn weitet sich um die Insel, das ist keine Gabel (F290, Kreuzung)
        (lon0_, lat0_), mx0_, my0_ = zwei[0][6]
        if any(min(math.hypot((lo - lon0_) * mx0_ - mx, (la_ - lat0_) * my0_ - my) for mx, my in erg["achse"][:int(GABEL_INSEL_M / GABEL_SCHRITT_M) + 1]) < GABEL_INSEL_ABST_M
               for ring in roh["inseln"] for lo, la_ in ring):
            zaehle("insel_zwischen_den_aesten")
            continue
        zaehle("gabel_weich_ausgeglichen" if erg["unfertig"] else "gabel")
        if not erg["trennung"]:
            zaehle("ohne_trennung")                                 # die Äste bleiben bis zu ihrem Ende dicht beieinander: keine dunkle Trennung
        if erg["s_ende"] > 0 and erg["achse"] and any(im_ring(q[0], q[1], r) for q in erg["achse"][1:] for r in inseln_lok):
            zaehle("insel_bestimmt_die_trennung")
        for (i, anfang, t, pfad, b_, _f, _bz), name, aussen in ((ein[0], "a", erg["aussen"][0]), (ein[1], "b", erg["aussen"][1])):
            refs = roh["strassen"][i][1]
            nachbar = refs[1] if anfang else refs[-2]
            d = _unit((pfad[1][0] - pfad[0][0], pfad[1][1] - pfad[0][1]))
            if d is None:
                continue
            richtung = d if anfang else (-d[0], -d[1])               # Wegrichtung am Knoten
            rechts = (richtung[1], -richtung[0])
            vorz = 1 if rechts[0] * aussen[0] + rechts[1] * aussen[1] > 0 else -1
            aus[(knoten, nachbar)] = {"anfang": anfang, "vorz": vorz, "m": erg[name]["m"], "w": erg[name]["w"], "s_nase": erg["s_nase"],
                                      "s_ende": erg["s_ende"], "h0": erg["h0"], "knoten": knoten, "bt": zwei[0][4]}
        # G1/G2: Art der Mittellinie = die der Straße (spuren, wie in _markierungen_bauen): bis 3 Fahrstreifen eine Leitlinie (kind mitte), ab 4
        # (zwei je Richtung) Z 295 als Doppellinie (kind mitte-voll, Linienmitten ±GABEL_DOPPEL_M); ohne Fahrstreifen (keine Linien) keine
        sp_ = spuren(zwei[0][2]) if linien_erlaubt(zwei[0][2]) else None
        if sp_ is not None and gleise.anteil([(lon0 + x / mx_, lat0 + y / my_) for x, y in erg["achse"]]) >= 0.5:
            sp_ = None                                              # G8: Gleis zwischen den Ästen – keine Mittellinie
        if sp_ is None or len(erg["mitte"]) < 2:
            lin_, art_ = [], "mitte"
        elif sum(sp_) >= 4:
            lin_, art_ = [erg["mitte"]], "mitte-voll"           # wie die Straße: eine Linie (kind mitte-voll); der Stil zeichnet sie durchgezogen
        else:
            lin_, art_ = [erg["mitte"]], "mitte"
        aus[("mitte", knoten)] = ([[(lon0 + x / mx_, lat0 + y / my_) for x, y in l_] for l_ in lin_], art_)
        aus[("fuell", knoten)] = [[(lon0 + x / mx_, lat0 + y / my_) for x, y in ring_] for ring_ in erg["fuell"]]
        aus[("pruef", knoten)] = {"keil": [(lon0 + x / mx_, lat0 + y / my_) for x, y in erg["keil"]], "laenge": erg["s_ende"]}
    aus[("stat", 0)] = stat
    return aus


def gabel_versatz(xy, refs, refs0, eintrag_start, eintrag_ende):
    """Verschiebt die Achse eines Asts am Gabelknoten nach außen (Profil m[k]); → (xy, refs, Bandprofil oder None). Bandprofil =
    (am_anfang, [Breite je GABEL_SCHRITT_M]) für den Weganfang, falls der Ast dort beginnt, sonst für das Ende (am_anfang False)."""
    s = laengen(xy)
    ende = s[-1]
    eintraege = [(e, True) for e in (eintrag_start,) if e] + [(e, False) for e in (eintrag_ende,) if e]
    if not eintraege or ende < 1.0:
        return xy, refs, []

    def d_funk(wo):
        d = 0.0
        for e, am_anfang in eintraege:
            ab = wo if am_anfang else ende - wo
            k = ab / GABEL_SCHRITT_M
            i = int(k)
            if i < len(e["m"]) - 1:
                f = k - i
                d += e["vorz"] * (e["m"][i] * (1 - f) + e["m"][i + 1] * f)
        return d

    bereiche = [(0.0, e["s_ende"]) if am_anfang else (ende - e["s_ende"], ende) for e, am_anfang in eintraege]
    xy2, refs2 = versatz_profil(xy, refs, d_funk, bereiche)
    return xy2, refs2, [(am_anfang, e["w"]) for e, am_anfang in eintraege]


def im_ring(lon, lat, ring):
    """Liegt der Punkt im Ring (Längen-/Breitengrad, Ring nicht geschlossen oder geschlossen)? Strahlverfahren."""
    drin, j = False, len(ring) - 1
    for i, (xi, yi) in enumerate(ring):
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            drin = not drin
        j = i
    return drin


# ---------- F283 (16.12.2026): Fahrstreifen weichen einer Insel aus ----------
# Ragt eine Insel von der Seite in das Band (die Lage des OSM-Wegs und die der Insel passen nicht ganz zusammen), liegt der
# äußere Fahrstreifen halb auf der Insel. Die Fahrstreifen werden dann auf die freie Breite verteilt (Leitlinien und Pfeile
# gleichermaßen), statt dort einen Pfeil wegzulassen. Zu eng (unter SPUR_MIN_M je Streifen), liegt die Insel mitten im Band
# oder fehlt jede Angabe: alles bleibt, wie es war (Zähler spur_zu_eng, Pfeile siehe pfeil_gesperrt).
SPUR_MIN_M = 2.5
LAGE_SCHRITT_M = 3.0
LAGE_PROBE_M = 0.25


def verdichten(punkte, s0, schritt):
    """Linie mit Stützpunkten im Abstand höchstens `schritt` und den Längen dazu (ab s0)."""
    aus, ss, lauf = [punkte[0]], [s0], s0
    for a, b in zip(punkte, punkte[1:]):
        l_ = math.hypot(b[0] - a[0], b[1] - a[1])
        n_ = max(1, int(math.ceil(l_ / schritt)))
        for k in range(1, n_ + 1):
            aus.append((a[0] + (b[0] - a[0]) * k / n_, a[1] + (b[1] - a[1]) * k / n_))
            ss.append(lauf + l_ * k / n_)
        lauf += l_
    return aus, ss


class _Sperren:
    """Flächen (Inseln, Kreuzungsfächer, Furten …) in einem Gitter: „liegt dieser Punkt auf einer Fläche?“ und „diese Linie ohne die
    Flächen“. Alles in Längen-/Breitengrad; Schnittparameter längs einer Strecke bleiben dabei richtig (nur die Achsen sind
    verschieden gestreckt)."""
    ZX, ZY = 0.0004, 0.00027

    def __init__(self):
        self.zellen, self.ringe = {}, []

    def aufnehmen(self, ring):
        if len(ring) < 3:
            return
        i = len(self.ringe)
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        self.ringe.append(ring)
        for cx in range(int(math.floor(min(xs) / self.ZX)), int(math.floor(max(xs) / self.ZX)) + 1):
            for cy in range(int(math.floor(min(ys) / self.ZY)), int(math.floor(max(ys) / self.ZY)) + 1):
                self.zellen.setdefault((cx, cy), []).append(i)

    def _kandidaten(self, x0, y0, x1, y1):
        aus = set()
        for cx in range(int(math.floor(min(x0, x1) / self.ZX)), int(math.floor(max(x0, x1) / self.ZX)) + 1):
            for cy in range(int(math.floor(min(y0, y1) / self.ZY)), int(math.floor(max(y0, y1) / self.ZY)) + 1):
                aus.update(self.zellen.get((cx, cy), ()))
        return aus

    def drin(self, lon, lat):
        return any(im_ring(lon, lat, self.ringe[i]) for i in self._kandidaten(lon, lat, lon, lat))

    def kappen(self, punkte):
        """Linie [(lon, lat), …] → Teillinien außerhalb aller Flächen (Schnitt mit den Rändern, nicht nur an den Stützpunkten)."""
        aus, lauf = [], []
        for (x0, y0), (x1, y1) in zip(punkte, punkte[1:]):
            ts = [0.0, 1.0]
            for i in self._kandidaten(x0, y0, x1, y1):
                ring = self.ringe[i]
                for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
                    dx, dy, ex, ey = x1 - x0, y1 - y0, bx - ax, by - ay
                    nenner = dx * ey - dy * ex
                    if abs(nenner) < 1e-18:
                        continue
                    t = ((ax - x0) * ey - (ay - y0) * ex) / nenner
                    u = ((ax - x0) * dy - (ay - y0) * dx) / nenner
                    if 0.0 < t < 1.0 and 0.0 <= u <= 1.0:
                        ts.append(t)
            ts = sorted(set(ts))
            for t0, t1 in zip(ts, ts[1:]):
                tm = (t0 + t1) / 2
                a_ = (x0, y0) if t0 == 0.0 else (x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0)
                b_ = (x1, y1) if t1 == 1.0 else (x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1)
                if self.drin(x0 + (x1 - x0) * tm, y0 + (y1 - y0) * tm):
                    if len(lauf) >= 2:
                        aus.append(lauf)
                    lauf = []
                elif lauf and abs(lauf[-1][0] - a_[0]) < 1e-11 and abs(lauf[-1][1] - a_[1]) < 1e-11:
                    lauf.append(b_)
                else:
                    if len(lauf) >= 2:
                        aus.append(lauf)
                    lauf = [a_, b_]
        if len(lauf) >= 2:
            aus.append(lauf)
        return aus


def _entlang(linie, schritt_m=1.0):
    """Punkte [(lon, lat)] entlang einer Linie im Abstand von höchstens `schritt_m` (m), mit den Enden."""
    aus = [linie[0]]
    for (x0, y0), (x1, y1) in zip(linie, linie[1:]):
        my, mx = meter_je_grad(y0)
        n = max(1, int(math.ceil(math.hypot((x1 - x0) * mx, (y1 - y0) * my) / schritt_m)))
        aus += [(x0 + (x1 - x0) * j / n, y0 + (y1 - y0) * j / n) for j in range(1, n + 1)]
    return aus


def streifen_ring(linie, halb_m):
    """Rechteck um eine gerade Linie [(lon, lat), (lon, lat)] mit der halben Breite `halb_m` (m) → Ring (Längen-/Breitengrad)."""
    (x0, y0), (x1, y1) = linie[0], linie[-1]
    my, mx = meter_je_grad((y0 + y1) / 2)
    dx, dy = (x1 - x0) * mx, (y1 - y0) * my
    n = math.hypot(dx, dy)
    if n < 1e-6:
        return []
    qx, qy = -dy / n * halb_m / mx, dx / n * halb_m / my
    return [(x0 + qx, y0 + qy), (x1 + qx, y1 + qy), (x1 - qx, y1 - qy), (x0 - qx, y0 - qy)]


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


GABEL_ANSCHLUSS_M = 6.0       # so weit darf das Ende der Straßen-Mittellinie vom Anfang der Gabel-Mittellinie entfernt sein, damit beide verbunden werden
GABEL_ANSCHLUSS_RAMPE_M = 15.0


def _an_strassenmitte(linie, strassen, z):
    """G1 (nahtlos): die Mittellinie zwischen den Ästen beginnt dort, wo die der Straße endet. Liegt der Anfang seitlich versetzt (die Straße
    ist um placement verschoben, die Gabel rechnet vom Knoten), wird die Gabel-Linie über die ersten GABEL_ANSCHLUSS_RAMPE_M zurückgeführt
    (am Ende bleibt sie unverändert: Sperrfläche/Insel). Linien und Enden in Längen-/Breitengrad."""
    if len(linie) < 2:
        return linie
    my, mx = meter_je_grad(linie[0][1])
    bestes = None
    for sl in strassen:
        for e in (sl[0], sl[-1]):
            d = math.hypot((e[0] - linie[0][0]) * mx, (e[1] - linie[0][1]) * my)
            if 0.2 < d <= GABEL_ANSCHLUSS_M and (bestes is None or d < bestes[0]):
                bestes = (d, e)
    if bestes is None:
        return linie
    dx, dy = bestes[1][0] - linie[0][0], bestes[1][1] - linie[0][1]
    laenge = [0.0]
    for a_, b_ in zip(linie, linie[1:]):
        laenge.append(laenge[-1] + math.hypot((b_[0] - a_[0]) * mx, (b_[1] - a_[1]) * my))
    rampe = min(GABEL_ANSCHLUSS_RAMPE_M, laenge[-1])
    z["gabel_mitte_angeschlossen"] = z.get("gabel_mitte_angeschlossen", 0) + 1
    return [(p[0] + dx * max(0.0, 1.0 - l / rampe), p[1] + dy * max(0.0, 1.0 - l / rampe)) for p, l in zip(linie, laenge)]


GABEL_MITTE_MIN_M = 3.0        # kürzer bleibt von einer an der Kreuzung gekappten Gabel-Mittellinie nichts übrig


def _bis_zur_sperre(linie, sperre, z):
    """G1: die Mittellinie zwischen den Ästen (ab dem Gabelknoten, Längen-/Breitengrad) endet an der ersten Kreuzungsfläche oder Furt (`sperre`,
    _Sperren). → die Linie bis dorthin; leer, wenn sie schon am Anfang darin liegt oder kürzer als GABEL_MITTE_MIN_M bliebe."""
    if len(linie) < 2:
        return linie
    teile = sperre.kappen(linie)
    if len(teile) == 1 and teile[0][0] == linie[0] and teile[0][-1] == linie[-1]:
        return linie
    z["gabel_mitte_an_kreuzung_gekappt"] = z.get("gabel_mitte_an_kreuzung_gekappt", 0) + 1
    if not teile or teile[0][0] != linie[0]:
        return []
    my, mx = meter_je_grad(linie[0][1])
    if sum(math.hypot((b[0] - a[0]) * mx, (b[1] - a[1]) * my) for a, b in zip(teile[0], teile[0][1:])) < GABEL_MITTE_MIN_M:
        return []
    return teile[0]


def _ohne(frei, fenster):
    """Abschnitte [(von, bis)] ohne die Fenster."""
    aus = list(frei)
    for a, b, *_seite in fenster:
        neu = []
        for v, w in aus:
            if w <= a or v >= b:
                neu.append((v, w))
                continue
            if v < a:
                neu.append((v, a))
            if w > b:
                neu.append((b, w))
        aus = neu
    return [(v, w) for v, w in aus if w - v >= 0.5]


def _schnitt(frei, fenster):
    """Abschnitte [(von, bis)] nur innerhalb der Fenster."""
    return [(max(v, a), min(w, b)) for v, w in frei for a, b, *_seite in fenster if min(w, b) - max(v, a) >= 0.5]


class _Gleise:
    """G8: Straßenbahngleise (railway=tram) nach Zellen: „liegt dieser Punkt höchstens r m von einem Gleis?“"""
    Z = 0.0005

    def __init__(self, linien):
        self.zellen = {}
        for linie in linien:
            for (x0, y0), (x1, y1) in zip(linie, linie[1:]):
                for cx in range(int(math.floor(min(x0, x1) / self.Z)) - 1, int(math.floor(max(x0, x1) / self.Z)) + 2):
                    for cy in range(int(math.floor(min(y0, y1) / self.Z)) - 1, int(math.floor(max(y0, y1) / self.Z)) + 2):
                        self.zellen.setdefault((cx, cy), []).append((x0, y0, x1, y1))

    def nah(self, lon, lat, r_m=None):
        r_m = GLEIS_ACHSE_M if r_m is None else r_m
        my, mx = meter_je_grad(lat)
        for x0, y0, x1, y1 in self.zellen.get((int(math.floor(lon / self.Z)), int(math.floor(lat / self.Z))), ()):
            ax, ay, bx, by = (x0 - lon) * mx, (y0 - lat) * my, (x1 - lon) * mx, (y1 - lat) * my
            if _abstand_strecke((0.0, 0.0), (ax, ay), (bx, by)) <= r_m:
                return True
        return False

    def anteil(self, punkte, schritt_m=4.0):
        """Anteil der Punkte einer Linie [(lon, lat), …] (alle schritt_m Meter entlang), die auf einem Gleis liegen."""
        if not self.zellen or len(punkte) < 2:
            return 0.0
        my, mx = meter_je_grad(punkte[0][1])
        proben = []
        for (x0, y0), (x1, y1) in zip(punkte, punkte[1:]):
            laenge_ = math.hypot((x1 - x0) * mx, (y1 - y0) * my)
            n_ = max(1, int(laenge_ / schritt_m))
            proben += [(x0 + (x1 - x0) * i / n_, y0 + (y1 - y0) * i / n_) for i in range(n_)]
        proben.append(punkte[-1])
        return sum(1 for lo, la in proben if self.nah(lo, la)) / len(proben)


def sperr_striche(ring, richtung, abstand=None):
    """G4: Schrägstriche einer Sperrfläche (Z 298): Neigung 45° zur Achse `richtung` (Vektor ostwärts/nordwärts), Abstand `abstand` (m),
    auf die Fläche beschnitten; Stücke unter 0,8 m entfallen. Mindestens SPERR_STRICHE_MIN Striche: eine schmale Fläche bekommt einen
    engeren Abstand. → [[(lon, lat), …], …]"""
    abstand = SPERR_ABSTAND_M if abstand is None else abstand
    lon0, lat0 = ring[0]
    my, mx = meter_je_grad(lat0)
    lok = [((lo - lon0) * mx, (la - lat0) * my) for lo, la in ring]
    n_ = math.hypot(*richtung) or 1.0
    dx, dy = richtung[0] / n_, richtung[1] / n_
    c45 = math.sqrt(0.5)
    ux, uy = c45 * (dx - dy), c45 * (dx + dy)               # Strichrichtung: Achse um 45° gedreht
    nx, ny = -uy, ux
    q = [x * nx + y * ny for x, y in lok]
    t = [x * ux + y * uy for x, y in lok]
    breite = max(q) - min(q)
    if breite < 0.5:
        return []
    abstand = max(0.4, min(abstand, breite / SPERR_STRICHE_MIN))
    aus = []
    c = min(q) + abstand / 2
    while c < max(q):
        lauf = None
        tt = min(t)
        while tt <= max(t) + 0.2:
            px, py = c * nx + tt * ux, c * ny + tt * uy
            if im_ring(px, py, lok):
                lauf = [tt, tt] if lauf is None else [lauf[0], tt]
            elif lauf is not None:
                if lauf[1] - lauf[0] >= SPERR_STRICH_MIN_M:
                    aus.append((lauf[0], lauf[1], c))
                lauf = None
            tt += 0.2
        if lauf is not None and lauf[1] - lauf[0] >= SPERR_STRICH_MIN_M:
            aus.append((lauf[0], lauf[1], c))
        c += abstand
    return [[(lon0 + (c_ * nx + t0 * ux) / mx, lat0 + (c_ * ny + t0 * uy) / my), (lon0 + (c_ * nx + t1 * ux) / mx, lat0 + (c_ * ny + t1 * uy) / my)]
            for t0, t1, c_ in aus]


# ---------- F275: Prüfung jeder Gabelung am fertigen Ergebnis (16.12.2026) ----------
# Jede Gabelung wird nach dem Bau einzeln geprüft. Fällt sie bei einer Regel durch, nimmt der Lauf für genau diese Gabelung die
# Darstellung vor F275 (Trichter und Kreuzungsbehandlung, Version D0) und zählt den Rückfall je Regel (gabel_rueckfall_<regel>).
GABEL_PRUEF_R_M = 45.0       # Umkreis um den Gabelknoten, in dem geprüft wird
GABEL_ZELLE_M = 0.1          # Rasterzelle der Lückenprüfung
GABEL_LUECKE_M2 = 0.15       # so viel unbedeckte Fläche in der Fläche zwischen den Ästen gilt als dunkle Lücke
GABEL_INSEL_ENDE_PUNKTE = 3  # die letzten 3 m der Doppellinie dürfen an eine Mittelinsel stoßen (dort beginnt die bauliche Trennung)
GABEL_GEDRAENGT_M = 1.0      # andere Längslinien liegen mindestens so weit von der Doppellinie entfernt (sonst wirkt es durcheinander)
GABEL_KNICK_GRAD = 20.0      # eine Längslinie knickt im Umfeld der Gabelung nirgends stärker ab (Strecken ab 1 m; die Doppellinie ist auf 1 m verdichtet)
GABEL_KEIL_MAX_M = 3.5        # Keile am Gabelknoten bis zu diesem Abstand der Bandecken werden gefüllt
GABEL_ABSATZ_M = 0.6         # die Doppellinie beginnt höchstens so weit seitlich vom Ende der Mittellinie der Straße
GABEL_NAHT_LAENGE_M = 1.6    # so lange Naht ohne Überlappung zwischen zwei Flächen (Haarlinie in der Darstellung) im Umfeld der Gabelung
GABEL_KREUZUNG_PUFFER_M = 3.0   # die Kreuzungsfläche reicht so weit über die halbe Breite hinaus (Fächer, Keile)
GABEL_STUFE_M = 0.5          # größere Stufe in der Außenkante zwischen zwei aneinanderstoßenden Bändern
GABEL_SCHRAEG_GRAD = 20.0    # Längslinien weichen höchstens so weit von der Achse des Bands ab, in dem sie liegen
GABEL_LAENGS = ("leit", "mitte", "mitte-voll", "rad")
GABEL_REGELN = ("kreuzung", "kreuzungsflaeche", "insel", "ausserhalb", "luecke", "naht", "stufe", "schraeg", "gedraengt", "knick", "uebergang", "stummel", "absatz")


_BEFUND = {}                 # Hilfe zur Fehlersuche: Knoten → (Regel, Einzelheiten) der letzten Prüfung


def _schnitt_xy(p, q, r, s_, min_sin=0.035):
    d1, d2 = (q[0] - p[0], q[1] - p[1]), (s_[0] - r[0], s_[1] - r[1])
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-12:
        return False
    t = ((r[0] - p[0]) * d2[1] - (r[1] - p[1]) * d2[0]) / den
    u = ((r[0] - p[0]) * d1[1] - (r[1] - p[1]) * d1[0]) / den
    if not (0.02 < t < 0.98 and 0.02 < u < 0.98):
        return False
    return abs(den) / (math.hypot(*d1) * math.hypot(*d2)) > min_sin


def _malen(zeilen, ring, z, x0, y0):
    """Füllt den Ring (lokale Meter) in das Raster: zeilen[j] ist ein bytearray, Zellmitte bei (i + 0,5; j + 0,5)·z."""
    n, w, m = len(zeilen), len(zeilen[0]), len(ring)
    ys = [(q[1] - y0) / z for q in ring]
    for j in range(max(0, int(math.floor(min(ys) - 0.5))), min(n - 1, int(math.ceil(max(ys) - 0.5))) + 1):
        yc = j + 0.5
        xs = []
        for a in range(m):
            (xa, ya), (xb, yb) = ring[a], ring[(a + 1) % m]
            ya_, yb_ = (ya - y0) / z, (yb - y0) / z
            if (ya_ <= yc) != (yb_ <= yc):
                xs.append((xa + (xb - xa) * (yc - ya_) / (yb_ - ya_) - x0) / z)
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            i0, i1 = max(0, int(math.ceil(xs[k] - 0.5))), min(w - 1, int(math.floor(xs[k + 1] - 0.5)))
            if i1 >= i0:
                zeilen[j][i0:i1 + 1] = b"\x01" * (i1 - i0 + 1)


def _malen_zaehlen(zahl, besitzer, ring, pid, z, x0, y0):
    """Wie _malen, zählt aber je Zelle, wie viele Flächen sie decken (zahl, bytearray je Zeile), und merkt sich bei genau einer Fläche
    deren Nummer (besitzer, Liste je Zeile; bei mehreren −1)."""
    n, w, m = len(zahl), len(zahl[0]), len(ring)
    ys = [(q[1] - y0) / z for q in ring]
    for j in range(max(0, int(math.floor(min(ys) - 0.5))), min(n - 1, int(math.ceil(max(ys) - 0.5))) + 1):
        yc = j + 0.5
        xs = []
        for a in range(m):
            (xa, ya), (xb, yb) = ring[a], ring[(a + 1) % m]
            ya_, yb_ = (ya - y0) / z, (yb - y0) / z
            if (ya_ <= yc) != (yb_ <= yc):
                xs.append((xa + (xb - xa) * (yc - ya_) / (yb_ - ya_) - x0) / z)
        xs.sort()
        zj, bj = zahl[j], besitzer[j]
        for k in range(0, len(xs) - 1, 2):
            for i in range(max(0, int(math.ceil(xs[k] - 0.5))), min(w - 1, int(math.floor(xs[k + 1] - 0.5))) + 1):
                if zj[i] == 0:
                    bj[i] = pid
                elif bj[i] != pid:
                    bj[i] = -1
                if zj[i] < 255:
                    zj[i] += 1


def _band_ring(p, q, halb):
    d = _unit((q[0] - p[0], q[1] - p[1]))
    if d is None:
        return None
    n = (-d[1] * halb, d[0] * halb)
    return [(p[0] + n[0], p[1] + n[1]), (q[0] + n[0], q[1] + n[1]), (q[0] - n[0], q[1] - n[1]), (p[0] - n[0], p[1] - n[1])]


# ---------- F288 (16.12.2026): Fahrbahnstücke an einem Wegwechsel zu einer Linie verbinden ----------
# Wo zwei Wege gleicher Breite und Klasse an einem Knoten aneinanderstoßen, an dem sonst nichts endet (kein Abzweig, keine Kreuzung),
# endeten ihre Bänder stumpf und bildeten bei der kleinsten Richtungsänderung eine Stufe in der Außenkante (die Ecke des einen Bands
# ragt über den Rand des anderen). Eine durchgehende Linie rundet die Biegung selbst.
VERBINDEN_WINKEL = 25.0


def fahrbahnen_verbinden(aus):
    """Verbindet Fahrbahnstücke, die sich an genau einem Punkt treffen, gleiche Breite/Klasse haben und dort höchstens
    VERBINDEN_WINKEL abknicken, zu einer Linie. → (neue Liste, Zahl der Verbindungen)."""
    idx = [i for i, (k, pts, _e) in enumerate(aus) if k == "fahrbahn" and len(pts) >= 2]
    enden = {}
    for i in idx:
        pts = aus[i][1]
        for j, pt in ((0, pts[0]), (1, pts[-1])):
            enden.setdefault((round(pt[0] * 1e7), round(pt[1] * 1e7)), []).append((i, j))

    def richtung(i, j, hinein):
        """Einheitsvektor der letzten (j=1) bzw. ersten (j=0) Strecke, in Richtung auf den Endpunkt zu (hinein) oder von ihm weg."""
        pts = aus[i][1]
        a, b = (pts[-2], pts[-1]) if j == 1 else (pts[1], pts[0])
        f = math.cos(math.radians(b[1]))
        d = _unit(((b[0] - a[0]) * f, b[1] - a[1]))
        return d if hinein else (None if d is None else (-d[0], -d[1]))

    def partner(i, j):
        pt = aus[i][1][0 if j == 0 else -1]
        liste = enden[(round(pt[0] * 1e7), round(pt[1] * 1e7))]
        if len(liste) != 2:
            return None
        k, l = liste
        o = l if k == (i, j) else k
        if o[0] == i or aus[o[0]][2] != aus[i][2]:
            return None
        d1, d2 = richtung(i, j, True), richtung(o[0], o[1], False)
        if d1 is None or d2 is None or d1[0] * d2[0] + d1[1] * d2[1] < math.cos(math.radians(VERBINDEN_WINKEL)):
            return None
        return o

    benutzt, ersatz, weg, n = set(), {}, set(), 0
    for i in idx:
        if i in benutzt:
            continue
        # die Kette wird ab Stück i in beide Richtungen aufgebaut
        # vorwärts: ab Ende 1 von i
        vor, besucht = [], {i}
        cur = (i, 1)
        while True:
            o = partner(*cur)
            if o is None or o[0] in besucht:
                break
            besucht.add(o[0])
            vor.append((o[0], o[1]))                 # betreten am Ende o[1], verlassen am anderen
            cur = (o[0], 1 - o[1])
        rueck, cur = [], (i, 0)
        while True:
            o = partner(*cur)
            if o is None or o[0] in besucht:
                break
            besucht.add(o[0])
            rueck.append((o[0], o[1]))
            cur = (o[0], 1 - o[1])
        if not vor and not rueck:
            continue
        pts = []
        for st, e in [(a, 1 - b) for a, b in rueck[::-1]] + [(i, 0)] + vor:
            p_ = aus[st][1] if e == 0 else aus[st][1][::-1]
            pts += p_ if not pts else p_[1:]
        ersatz[min(besucht)] = pts
        weg |= besucht
        benutzt |= besucht
        n += len(besucht) - 1
    if not n:
        return aus, 0
    neu = []
    for i, f in enumerate(aus):
        if i in ersatz:
            neu.append((f[0], ersatz[i], f[2]))
        elif i not in weg:
            neu.append(f)
    return neu, n


def _dicht(q, schritt):
    """Linie mit Stützpunkten höchstens alle `schritt` Meter (für Prüfungen entlang der Linie)."""
    aus = [q[0]]
    for a, b in zip(q, q[1:]):
        n = max(1, int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / schritt)))
        aus += [(a[0] + (b[0] - a[0]) * j / n, a[1] + (b[1] - a[1]) * j / n) for j in range(1, n + 1)]
    return aus


def gabel_pruefen(aus, gabel_info, orte, kreuzungen, insel_sperre, furt_sperre=None):
    """Prüft jede Gabelung am fertigen Ergebnis `aus` ([(kind, [(lon, lat), …], extra)]). → {Knoten: erste durchgefallene Regel}.
    orte: Knoten → (lon, lat); kreuzungen: [(lon, lat, Radius m)] der echten Kreuzungen. Regeln (GABEL_REGELN):
    kreuzung (zwei Längslinien schneiden sich), kreuzungsflaeche (Doppellinie in einer Kreuzungsfläche), insel (Doppellinie auf einer
    Insel), ausserhalb (Doppellinie neben jedem Band), luecke (dunkle Lücke in der Fläche zwischen den Ästen), naht (Haarlinie:
    zwei Flächen stoßen ohne Überlappung aneinander), stufe (Stufe über
    GABEL_STUFE_M in der Außenkante), schraeg (Längslinie mehr als GABEL_SCHRAEG_GRAD schräg zur Achse des Bands, in dem sie liegt)."""
    zx, zy = 0.0008, 0.0005
    gitter = {}
    for i, (kind, pts, extra) in enumerate(aus):
        if kind in GABEL_LAENGS or kind in ("fahrbahn", "platz", "halt"):
            for cx in range(int(min(p[0] for p in pts) / zx), int(max(p[0] for p in pts) / zx) + 1):
                for cy in range(int(min(p[1] for p in pts) / zy), int(max(p[1] for p in pts) / zy) + 1):
                    gitter.setdefault((cx, cy), []).append(i)
    fehler = {}
    for knoten, (lon0, lat0) in orte.items():
        pr = gabel_info.get(("pruef", knoten))
        if pr is None:
            continue
        my_, mx_ = meter_je_grad(lat0)
        r_m = GABEL_PRUEF_R_M
        dlon, dlat = r_m / mx_, r_m / my_
        kand = set()
        for cx in range(int((lon0 - dlon) / zx), int((lon0 + dlon) / zx) + 1):
            for cy in range(int((lat0 - dlat) / zy), int((lat0 + dlat) / zy) + 1):
                kand.update(gitter.get((cx, cy), ()))

        def lok(pts, lon0=lon0, lat0=lat0, mx_=mx_, my_=my_):
            return [((lo - lon0) * mx_, (la - lat0) * my_) for lo, la in pts]
        lang, baender, platz, halte_ = [], [], [], []
        for i in kand:
            kind, pts, extra = aus[i]
            q = lok(pts)
            if max(a[0] for a in q) < -r_m or min(a[0] for a in q) > r_m or max(a[1] for a in q) < -r_m or min(a[1] for a in q) > r_m:
                continue
            if kind == "halt" and len(q) >= 2:
                halte_.append(q)
            elif kind in GABEL_LAENGS and len(q) >= 2:
                lang.append((kind, q))
            elif kind == "fahrbahn" and len(q) >= 2 and extra:
                baender.append((q, float(extra[0])))
            elif kind == "platz" and len(q) >= 3:
                platz.append(q)
        doppel = [_dicht(lok(l), 1.0) for l in gabel_info[("mitte", knoten)][0]]
        keil = lok(pr["keil"])
        nah_m = pr["laenge"] + 6.0
        regel = None
        # 1. keine Längslinie schneidet eine andere (auch Doppellinie gegen Leitlinie)
        for a in range(len(lang)):
            pa = lang[a][1]
            ax = (min(q[0] for q in pa), max(q[0] for q in pa), min(q[1] for q in pa), max(q[1] for q in pa))
            for b in range(a + 1, len(lang)):
                pb = lang[b][1]
                if max(q[0] for q in pb) < ax[0] or min(q[0] for q in pb) > ax[1] or max(q[1] for q in pb) < ax[2] or min(q[1] for q in pb) > ax[3]:
                    continue
                treffer = next(((u, v) for u in range(len(pa) - 1) for v in range(len(pb) - 1) if _schnitt_xy(pa[u], pa[u + 1], pb[v], pb[v + 1])), None)
                if treffer:
                    regel = "kreuzung"
                    _BEFUND[knoten] = (regel, (lang[a][0], lang[b][0], round(pa[treffer[0]][0], 1), round(pa[treffer[0]][1], 1)))
                    break
            if regel:
                break
        # 2. keine Doppellinie in einer Kreuzungsfläche, 3. nicht auf einer Insel
        if not regel and doppel:
            for lo, la, rr in kreuzungen:
                if abs(lo - lon0) > dlon or abs(la - lat0) > dlat:
                    continue
                x, y = (lo - lon0) * mx_, (la - lat0) * my_
                if any(math.hypot(q[0] - x, q[1] - y) < rr for l in doppel for q in l):
                    regel = "kreuzungsflaeche"
                    break
        if not regel and doppel and any(insel_sperre.drin(lon0 + q[0] / mx_, lat0 + q[1] / my_) for l in doppel for q in l[:-GABEL_INSEL_ENDE_PUNKTE]):
            regel = "insel"
        # 3b. die Doppellinie endet vor Übergang, Furt und Haltelinie (mindestens 3 m davor)
        if not regel and doppel and (furt_sperre is not None or halte_):
            for l in doppel:
                if len(l) < 2:
                    continue
                probe = list(l)
                for p_, q_ in ((l[0], l[1]), (l[-1], l[-2])):
                    d_ = _unit((p_[0] - q_[0], p_[1] - q_[1]))
                    if d_:
                        probe += [(p_[0] + d_[0] * m_, p_[1] + d_[1] * m_) for m_ in (1.0, 2.0, 3.0)]
                if furt_sperre is not None and any(furt_sperre.drin(lon0 + q[0] / mx_, lat0 + q[1] / my_) for q in probe):
                    regel = "uebergang"
                elif any(_abstand_strecke(q, h[u], h[u + 1]) < 3.0 for q in probe for h in halte_ for u in range(len(h) - 1)):
                    regel = "uebergang"
                if regel:
                    break
        # 3c. die Doppellinie setzt die Mittellinie der Straße ohne Absatz fort
        if not regel and len(doppel) == 2 and len(doppel[0]) >= 2 and len(doppel[1]) >= 2:
            mitte0 = ((doppel[0][0][0] + doppel[1][0][0]) / 2, (doppel[0][0][1] + doppel[1][0][1]) / 2)
            for kind, q in lang:
                if kind not in ("mitte", "mitte-voll") or any(math.hypot(q[0][0] - d_[0][0], q[0][1] - d_[0][1]) < 0.3 for d_ in doppel):
                    continue
                e_ = min((q[0], q[-1]), key=lambda p_: math.hypot(p_[0] - mitte0[0], p_[1] - mitte0[1]))
                if math.hypot(e_[0] - mitte0[0], e_[1] - mitte0[1]) < 6.0:
                    seg = [(q[u], q[u + 1]) for u in range(len(q) - 1)]
                    if min(_abstand_strecke(mitte0, a_, b_) for a_, b_ in seg) > GABEL_ABSATZ_M:
                        regel = "absatz"
                        break
        # 4. Raster: Doppellinie liegt auf dem Band; keine dunkle Lücke in der Fläche zwischen den Ästen
        if not regel and (doppel or keil):
            z = GABEL_ZELLE_M
            alle = [q for l in doppel for q in l] + keil
            xa, xb = min(q[0] for q in alle) - 1.5, max(q[0] for q in alle) + 1.5
            ya, yb = min(q[1] for q in alle) - 1.5, max(q[1] for q in alle) + 1.5
            w_, h_ = int((xb - xa) / z) + 1, int((yb - ya) / z) + 1
            if w_ * h_ <= 1500000:
                zahl = [bytearray(w_) for _ in range(h_)]
                besitzer = [[0] * w_ for _ in range(h_)]
                pid = 0
                for q, b in baender:
                    pid += 1                                     # alle Stücke und Gelenke eines Bands gehören einer Fläche
                    halb = b / 2
                    for u in range(len(q) - 1):
                        rg = _band_ring(q[u], q[u + 1], halb)
                        if rg:
                            _malen_zaehlen(zahl, besitzer, rg, pid, z, xa, ya)
                    for u in range(len(q)):                      # runde Enden und Gelenke (wie in der Darstellung): Stücke, die aneinanderstoßen, zeigen keine Naht
                        _malen_zaehlen(zahl, besitzer, [(q[u][0] + halb * math.cos(2 * math.pi * j / 12), q[u][1] + halb * math.sin(2 * math.pi * j / 12))
                                                        for j in range(12)], pid, z, xa, ya)
                for q in platz:
                    pid += 1
                    _malen_zaehlen(zahl, besitzer, q, pid, z, xa, ya)
                zone = [bytearray(w_) for _ in range(h_)]
                if len(keil) >= 3:
                    _malen(zone, keil, z, xa, ya)
                luecke = naht = 0
                for j in range(h_):
                    zj, dj, bj = zone[j], zahl[j], besitzer[j]
                    for i in range(w_):
                        if zj[i] and not dj[i]:
                            luecke += 1
                        if dj[i] == 1:
                            if i + 1 < w_ and zahl[j][i + 1] == 1 and besitzer[j][i + 1] != bj[i]:
                                naht += 1
                            elif j + 1 < h_ and zahl[j + 1][i] == 1 and besitzer[j + 1][i] != bj[i]:
                                naht += 1

                def frei(x, y):
                    i, j = int((x - xa) / z), int((y - ya) / z)
                    return not any(0 <= j + dj < h_ and 0 <= i + di < w_ and zahl[j + dj][i + di] for dj in (-1, 0, 1) for di in (-1, 0, 1))
                if any(frei(*q) for l in doppel for q in l):
                    regel = "ausserhalb"
                elif luecke * z * z >= GABEL_LUECKE_M2:
                    regel = "luecke"
                elif naht * z >= GABEL_NAHT_LAENGE_M:
                    regel = "naht"
        # 5. keine Stufe über GABEL_STUFE_M in der Außenkante: zwei Bänder stoßen in einer Flucht aneinander, ihre Breiten unterscheiden sich
        if not regel:
            enden = []
            kz = [((lo - lon0) * mx_, (la - lat0) * my_, rr) for lo, la, rr in kreuzungen if abs(lo - lon0) <= dlon and abs(la - lat0) <= dlat]
            for q, b in baender:
                for p_, d_ in ((q[0], _unit((q[0][0] - q[1][0], q[0][1] - q[1][1]))), (q[-1], _unit((q[-1][0] - q[-2][0], q[-1][1] - q[-2][1])))):
                    # nur Wegwechsel an der Gabel selbst: an einer Kreuzung dürfen die Bänder verschieden breit sein
                    if d_ is not None and math.hypot(*p_) < nah_m and not any(math.hypot(p_[0] - x, p_[1] - y) < rr for x, y, rr in kz):
                        enden.append((p_, d_, b, id(q)))
            for a in range(len(enden)):
                for b in range(a + 1, len(enden)):
                    (pa, da, ba, ia), (pb, db, bb, ib) = enden[a], enden[b]
                    if ia != ib and math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < 0.2 and da[0] * db[0] + da[1] * db[1] < -math.cos(math.radians(30.0)) \
                            and abs(ba - bb) / 2 > GABEL_STUFE_M:
                        # ein Auslauf (Fläche, die das schmalere Band zur gemeinsamen Breite weitet) überbrückt die Stufe
                        n_ = (-da[1], da[0])
                        halb_ = min(ba, bb) / 2 + 0.3
                        mid = (pa[0] - da[0] * 0.5, pa[1] - da[1] * 0.5)
                        mid2 = (pa[0] + da[0] * 0.5, pa[1] + da[1] * 0.5)
                        probes = [(m_[0] + v * n_[0] * halb_, m_[1] + v * n_[1] * halb_) for m_ in (mid, mid2) for v in (1.0, -1.0)]
                        if any(all(im_ring(*pr_, r_) for pr_ in probes[:2]) or all(im_ring(*pr_, r_) for pr_ in probes[2:]) for r_ in platz):
                            continue
                        regel = "stufe"
                        _BEFUND[knoten] = (regel, (round(pa[0], 1), round(pa[1], 1), ba, bb))
        # 6. keine Längslinie schräger als GABEL_SCHRAEG_GRAD zur Achse des Bands, in dem sie liegt (nur dort, wo ein Band sie umfasst)
        if not regel:
            for kind, q in lang:
                for u in range(len(q) - 1):
                    laenge_ = math.hypot(q[u + 1][0] - q[u][0], q[u + 1][1] - q[u][1])
                    mx0, my0 = (q[u][0] + q[u + 1][0]) / 2, (q[u][1] + q[u + 1][1]) / 2
                    if laenge_ < 2.0 or math.hypot(mx0, my0) > nah_m:
                        continue
                    d_l = _unit((q[u + 1][0] - q[u][0], q[u + 1][1] - q[u][1]))
                    umfasst, ok = False, False
                    for qb, b in baender:
                        for v in range(len(qb) - 1):
                            ex, ey = qb[v + 1][0] - qb[v][0], qb[v + 1][1] - qb[v][1]
                            ll = ex * ex + ey * ey
                            if ll < 1e-9:
                                continue
                            t = max(0.0, min(1.0, ((mx0 - qb[v][0]) * ex + (my0 - qb[v][1]) * ey) / ll))
                            if math.hypot(qb[v][0] + t * ex - mx0, qb[v][1] + t * ey - my0) <= b / 2:
                                umfasst = True
                                dc = abs(d_l[0] * ex + d_l[1] * ey) / math.sqrt(ll)
                                if dc >= math.cos(math.radians(GABEL_SCHRAEG_GRAD)):
                                    ok = True
                    if umfasst and not ok:
                        regel = "schraeg"
                        break
                if regel:
                    break
        # 7. andere Längslinien nicht dicht an der Doppellinie, 8. keine Längslinie mit Knick im Umfeld
        if not regel and doppel:
            eigene = [q for l in doppel for q in l]
            for kind, q in lang:
                if kind == "mitte-voll" or any(math.hypot(a[0] - b[0], a[1] - b[1]) < 0.4 for a in q for b in eigene[:3] + eigene[len(eigene) // 2:len(eigene) // 2 + 3]):
                    continue
                dq = _dicht(q, 0.5)
                if sum(1 for a in dq if any(math.hypot(a[0] - b[0], a[1] - b[1]) < GABEL_GEDRAENGT_M for b in eigene)) >= 2:
                    regel = "gedraengt"
                    break
        if not regel:
            for kind, q in lang:
                if math.hypot(*q[len(q) // 2]) > nah_m:
                    continue
                for u in range(1, len(q) - 1):
                    d1, d2 = _unit((q[u][0] - q[u - 1][0], q[u][1] - q[u - 1][1])), _unit((q[u + 1][0] - q[u][0], q[u + 1][1] - q[u][1]))
                    if d1 and d2 and math.hypot(q[u][0] - q[u - 1][0], q[u][1] - q[u - 1][1]) >= 1.0 and math.hypot(q[u + 1][0] - q[u][0], q[u + 1][1] - q[u][1]) >= 1.0 \
                            and d1[0] * d2[0] + d1[1] * d2[1] < math.cos(math.radians(GABEL_KNICK_GRAD)):
                        regel = "knick"
                        break
                if regel:
                    break
        # 9. Strichstummel: eine gestrichelte Linie endet in der Nähe des Knotens nach einem Strich unter GABEL_STRICH_MIN_M
        # (nicht an Kreuzungen, Furten und Haltelinien, dort endet sie planmäßig)
        if not regel:
            for kind, q in lang:
                if kind not in ("leit", "mitte") or len(q) < 2:
                    continue
                laenge_ = sum(math.hypot(q[u + 1][0] - q[u][0], q[u + 1][1] - q[u][1]) for u in range(len(q) - 1))
                rest = laenge_ % STRICH_M
                if (rest >= GABEL_STRICH_MIN_M and laenge_ >= GABEL_STRICH_MIN_M) or math.hypot(*q[-1]) > 14.0:
                    continue
                e_ = q[-1]
                if math.hypot(*e_) < 8.0:                    # G1: eine Linie, die am Gabelknoten endet, endet planmäßig (die Äste setzen sie fort)
                    continue
                if any(math.hypot(e_[0] - x, e_[1] - y) < rr + 3.0 for lo, la, rr in kreuzungen for x, y in [((lo - lon0) * mx_, (la - lat0) * my_)]):
                    continue
                if (furt_sperre is not None and furt_sperre.drin(lon0 + e_[0] / mx_, lat0 + e_[1] / my_)) or \
                        any(_abstand_strecke(e_, h[u], h[u + 1]) < 3.0 for h in halte_ for u in range(len(h) - 1)):
                    continue
                regel = "stummel"
                break
        if regel:
            fehler[knoten] = regel
    return fehler


def _abstand_strecke(p, a, b):
    """Abstand des Punkts p von der Strecke a–b (lokale Meter)."""
    ex, ey = b[0] - a[0], b[1] - a[1]
    ll = ex * ex + ey * ey
    t = 0.0 if ll < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / ll))
    return math.hypot(a[0] + t * ex - p[0], a[1] + t * ey - p[1])



def markierungen_bauen(roh, geteilt, furten=None, pfeilform=PFEILFORM_STANDARD, pruefen=False):
    """Wie _markierungen_bauen. Mit pruefen=True wird jede Gabelung (F275) am Ergebnis geprüft und das Ergebnis gezählt – es gibt keine
    Ausweichform: eine Gabelung, die eine Regel nicht besteht, bleibt wie sie ist und wird als Fund gemeldet. Zähler: gabel_geprueft,
    gabel_pruef_durchgefallen, gabel_pruef_<regel>, gabel_pruef_funde (kommagetrennt „Knoten:Regel:Breitengrad:Längengrad“)."""
    aus, z, fehler = _markierungen_bauen(roh, geteilt, furten, pfeilform, pruefen)
    if not pruefen:
        return aus, z
    z["gabel_geprueft"] = z["gabeln"]
    z["gabel_pruef_durchgefallen"] = len(fehler)
    for regel in GABEL_REGELN:
        z["gabel_pruef_" + regel] = sum(1 for r in fehler.values() if r == regel)
    orte = z.pop("gabel_orte", {})
    z["gabel_pruef_funde"] = ",".join(f"{k}:{fehler[k]}:{orte[k][1]:.6f}:{orte[k][0]:.6f}" for k in sorted(fehler) if k in orte)
    return aus, z


def _markierungen_bauen(roh, geteilt, furten, pfeilform, pruefen):
    """Gesammelte Rohdaten → ([(kind, [(lon, lat), …], extra)], zaehler). geteilt: Knoten, an denen nicht geglättet wird
    (wie in der Ebene „strassen“); furten: {Knoten: (kind, Richtung, schief)} aus uebergaenge_bauen."""
    knoten = roh["knoten"]
    furten = furten or {}
    aus = []
    z = {"fahrbahnen": 0, "leit": 0, "mitte": 0, "rad": 0, "halt": 0, "pfeile": 0, "plaetze": 0, "verdeckt": 0, "bau": 0, "gabeln": 0,
         "radstreifen": 0, "faecher": 0, "halt_auf_furt": 0, "halt_auf_insel": 0, "halt_gekappt": 0, "pfeil_gesperrt": 0,
         "gabel_aeste": 0, "gabel_baender": 0, "placement": 0, "placement_ohne_wirkung": 0, "spur_zu_eng": 0, "halt_zu_schmal": 0, "pfeil_zurueck": 0, "pfeil_gestaucht": 0, "spur_unter_insel": 0, "turn_wege": 0, "turn_zahl_abgeleitet": 0, "turn_widerspruch": 0, "pfeil_ohne_passende_zahl": 0}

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
    # Gabelungen (F275 neu): die Fahrbahn läuft durch – keine Kreuzung, keine Längslinienlücke am Knoten
    gabel_info = gabel_profile(roh)
    gabel_von = {}                           # Weg-Nummer → Knoten, wenn der Weg ein Gabelast ist (die beiden Äste dürfen sich berühren)
    gabel_knoten = {k[0] for k in gabel_info if k[0] not in ("mitte", "stat", "fuell", "pruef")}
    for grund, anzahl in gabel_info.get(("stat", 0), {}).items():
        z["gabel_" + grund] = anzahl
    echt -= gabel_knoten
    z["gabeln"] = len(gabel_knoten)
    # Breite des anderen Wegs an einem reinen Übergang (genau zwei Wege, beide enden dort): dorthin läuft das Band aus
    uebergang = {k: e for k, e in enden.items() if len(e) == 2 and grad.get(k) == 2}

    plan = PlacementPlan(roh["strassen"] + roh.get("zufahrten", []), geteilt)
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
        d_pl = None if t.get("bau") else placement_lage(t)
        e_pl = plan.fuer(refs0)
        rand_pl = [None, None]                          # je Wegende: Lage des Nachbarbands (Mitte seitlich von der eigenen, Breite) an einer Fortsetzung
        if e_pl is not None:
            rand_pl = list(e_pl["nachbar"])
            xy, refs = placement_versetzen(xy, refs, bezug, e_pl)
        if d_pl is not None:
            z["placement"] += 1
        elif t.get("placement") or t.get("placement:forward") or t.get("placement:backward"):
            z["placement_ohne_wirkung"] += 1
        e0, e1 = gabel_info.get((refs0[0], refs0[1])), gabel_info.get((refs0[-1], refs0[-2]))
        e0, e1 = (e0 if e0 and e0["anfang"] else None), (e1 if e1 and not e1["anfang"] else None)
        gabel_prof = []
        for ref_ in (refs0[0], refs0[-1]):
            if ref_ in gabel_knoten:
                gabel_von[len(wege)] = ref_              # Straße und beide Äste einer Gabelung: ihre Bänder dürfen sich überdecken
        if e0 or e1:
            xy, refs, gabel_prof = gabel_versatz(xy, refs, refs0, e0, e1)
            z["gabel_aeste"] += 1
        if t.get("oneway") == "-1":
            xy, refs = xy[::-1], refs[::-1]
            gabel_prof = [(not am, wtab) for am, wtab in gabel_prof]
            rand_pl = [None if r_ is None else (-r_[0], r_[1]) for r_ in rand_pl[::-1]]
        s = laengen(xy)
        if s[-1] < 3:
            continue
        sp = None if t.get("bau") else spuren(t)       # Baustelle: keine Markierungen
        if sp and sp != spuren(t, plausibel=False):
            z["lanes_unplausibel"] = z.get("lanes_unplausibel", 0) + 1
        if not t.get("bau") and (t.get("turn:lanes") or t.get("turn:lanes:forward") or t.get("turn:lanes:backward")):
            z["turn_wege"] += 1
            if sp != spuren(t, mit_turn=False):
                z["turn_zahl_abgeleitet"] += 1
            if widerspruch_turn(t):
                z["turn_widerspruch"] += 1
        vor, rueck = sp if sp else ((1, 0) if einbahn(t) else (1, 1))
        breite = band_m(t)
        # Radfahrstreifen liegen außen neben dem Autoteil (F274); Seiten in Richtung des Wegs nach dem Wenden bei oneway=-1
        ex = {} if t.get("bau") else rad_seiten(t)
        fern_ = refs0[-1] if e0 and not e1 else refs0[0] if e1 and not e0 else None
        if ex and fern_ is not None and s[-1] < GABEL_RAD_MIN_M and fern_ not in echt and fern_ not in ampel_querung and fern_ not in zebra \
                and not (knoten.get(fern_) and knoten[fern_][2].get("highway")):
            # ein kurzer Gabelast, dessen Ende nur Wegwechsel ist (kein Knoten mit Kreuzung, Ampel oder Querung): der Streifen
            # endet nach wenigen Metern, weil der Folgeweg kein cycleway trägt – ein Stummel, also weglassen (gezählt).
            # Endet der Ast an einer Kreuzung, endet auch der Streifen dort und bleibt
            z["gabel_rad_kurz"] = z.get("gabel_rad_kurz", 0) + 1
            breite -= RAD_M * len(ex)
            ex = {}
        if t.get("oneway") == "-1":
            ex = {("left" if x == "right" else "right"): v for x, v in ex.items()}
        auto_l = -breite / 2 + (RAD_M if "left" in ex else 0.0)
        auto_r = breite / 2 - (RAD_M if "right" in ex else 0.0)
        # an reinen Übergängen (zwei Wege, beide enden dort) läuft das Band auf die Mitte zur Nachbarbreite aus
        ziele, kanten = [], []                       # Zielbreite und (links, rechts) der Bandkanten am Wegende, seitlich von der eigenen Mitte
        for ref, nachbar_ in zip((refs[0], refs[-1]), rand_pl):
            e = uebergang.get(ref)
            if e and nachbar_ is not None and (abs(nachbar_[0]) > 0.2 or abs(nachbar_[1] - breite) > 0.4):
                # Fortsetzung mit anderer Breite oder Lage (placement): jede Kante läuft auf die Mitte zwischen beiden Bändern aus
                li = (-breite / 2 + nachbar_[0] - nachbar_[1] / 2) / 2
                re_ = (breite / 2 + nachbar_[0] + nachbar_[1] / 2) / 2
                if re_ - li > 1.0 and li < -0.5 and re_ > 0.5:
                    ziele.append(re_ - li)
                    kanten.append((li, re_))
                    continue
            if e and abs(e[0] - e[1]) > 0.4:
                ander = e[1] if abs(e[0] - breite) < abs(e[1] - breite) else e[0]
                ziele.append((breite + ander) / 2)
                kanten.append((-ziele[-1] / 2, ziele[-1] / 2))
            else:
                ziele.append(None)
                kanten.append(None)
        w = {"t": t, "hw": hw, "sp": sp, "vor": vor, "rueck": rueck, "n": vor + rueck, "breite": breite, "xy": xy,
             "bezug": bezug, "refs": refs, "s": s, "g": global_(xy, bezug), "nr": len(wege), "ex": ex,
             "auto_l": auto_l, "auto_r": auto_r, "spur": (auto_r - auto_l) / (vor + rueck),
             "ziel_a": ziele[0], "ziel_e": ziele[1], "kante_a": kanten[0], "kante_e": kanten[1], "gabel": gabel_prof}
        gitter.aufnehmen(w, w["g"])
        for r in refs:
            if r is not None:
                an_knoten.setdefault(r, set()).add(w["nr"])
        wege.append(w)
    orte, kreuzungen = {}, {}
    for w in wege:
        for r_, p_ in zip(w["refs"], w["g"]):
            if r_ in gabel_knoten:
                orte[r_] = p_
            elif r_ in echt:
                kreuzungen[r_] = (p_[0], p_[1], breit[r_] / 2 + GABEL_KREUZUNG_PUFFER_M)
    # Furten (4 m breite Streifen): weder Haltelinie noch Pfeil liegt auf einer Furt (F283)
    furt_sperre = _Sperren()
    for f in furten.values():
        for st in (f[3] if len(f) > 3 else ()):
            furt_sperre.aufnehmen(streifen_ring(st, FURT_HALB_M))
    # Keile zwischen den Bandenden (F288): Arme je Knoten aus den gezeichneten Wegen, Richtung als Sehne über bis zu 4 m
    faecher_je_knoten = {}           # Knoten → [(Ring in Längen-/Breitengrad, halbe Breite)]
    sperren = _Sperren()             # Flächen, auf denen keine Längslinie, Haltelinie und kein Pfeil liegt (F283): Inseln, Fächer, Trichter
    insel_sperre = _Sperren()        # nur die Inseln (Fahrstreifen weichen ihnen aus)
    for ring in roh["inseln"]:
        sperren.aufnehmen(ring)
        insel_sperre.aufnehmen(ring)
    for ring in roh.get("sperrflaechen", ()):          # G4: auf einer Sperrfläche (Z 298) liegen keine Längslinie, keine Haltelinie und kein Pfeil
        sperren.aufnehmen(ring)
    gleise = _Gleise(roh.get("gleise", ()))
    for ref, nummern in an_knoten.items():
        if ref in gabel_knoten:
            continue                         # F275 neu: an einer Gabelung gibt es keine Kreuzungsfläche und keine Keile
        arme_ = []
        ort_ = None
        for nr in nummern:
            w = wege[nr]
            for i, r in enumerate(w["refs"]):
                if r != ref:
                    continue
                for j in (-1, 1):
                    if not 0 <= i + j < len(w["xy"]):
                        continue
                    ende_ = i + j < i                                   # Arm entlang der Wegrichtung rückwärts?
                    wo = w["s"][i]
                    ziel_ = (w["ziel_a"] if i == 0 else w["ziel_e"] if i == len(w["xy"]) - 1 else None)
                    halb = (ziel_ if ziel_ is not None else w["breite"]) / 2
                    ort_ = w["g"][i]
                    ziel_s = max(0.0, wo - 4.0) if ende_ else min(w["s"][-1], wo + 4.0)
                    p_ = punkt_bei(w["xy"], w["s"], ziel_s)
                    if p_ is None or abs(ziel_s - wo) < 0.5:
                        continue
                    dx, dy = p_[0][0] - w["xy"][i][0], p_[0][1] - w["xy"][i][1]
                    arme_.append((math.atan2(dy, dx), halb, (nr, i) if 0 < i < len(w["xy"]) - 1 else None))
        if len(arme_) >= 2:
            f = knoten_faecher(arme_)
            if f:
                my_, mx_ = meter_je_grad(ort_[1])
                faecher_je_knoten[ref] = [([(ort_[0] + x / mx_, ort_[1] + y / my_) for x, y in ring], halb) for ring, halb in f]
                if len(arme_) > 2:                   # D1c (F294): der Keil an einem bloßen Knick (zwei Arme, dieselbe Fahrbahn läuft weiter)
                    for ring, _halb in faecher_je_knoten[ref]:      # füllt nur die Fläche – Haltelinien und Längslinien laufen darüber
                        sperren.aufnehmen(ring)
                else:
                    z["faecher_am_knick"] = z.get("faecher_am_knick", 0) + 1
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

    einmuendung_merker = {}

    def einmuendung_durch(w, ref):
        """G9: Breite der Nebenstraße, wenn an `ref` genau drei Arme zusammenstoßen, zwei davon (mindestens 150° auseinander) der Hauptstraße
        gehören, zu der dieser Weg gehört, und dort keine Ampel, kein Übergang und kein Stoppschild liegt – sonst None. Dort läuft die Mittellinie
        der Hauptstraße durch (VwV zu Z 295 Rn. 1: nur für erlaubtes Linksabbiegen wird sie zur Leitlinie unterbrochen)."""
        schluessel = (w["nr"], ref)
        if schluessel in einmuendung_merker:
            return einmuendung_merker[schluessel]
        erg = None
        if ref not in quer_knoten and ref not in knoten:
            alle = [(j, a) for j in an_knoten.get(ref, ()) for a in arme(wege[j], ref)]
            if len(alle) == 3:
                paare = [(i, k) for i in range(3) for k in range(i + 1, 3)
                         if alle[i][1][0] * alle[k][1][0] + alle[i][1][1] * alle[k][1][1] <= -0.87]
                if len(paare) == 1 and w["nr"] in (alle[paare[0][0]][0], alle[paare[0][1]][0]):
                    neben = ({0, 1, 2} - set(paare[0])).pop()
                    if alle[neben][0] != w["nr"]:
                        erg = (wege[alle[neben][0]]["breite"], alle[neben][1])
        einmuendung_merker[schluessel] = erg
        return erg

    def jenseits(tabelle, e, nr):
        werte = [d for j, d in tabelle.get(e, ()) if j != nr]
        return min(werte) if werte else None

    def fremd(lon, lat, u, nr, rand=0.3):
        """Liegt der Punkt im Band einer anderen Fahrbahn, die mit dieser verbunden ist oder sie kreuzt? u: eigene
        Richtung (Meter). Gleichlaufende, getrennte Richtungsfahrbahnen zählen nicht (ihre Bänder dürfen sich berühren)."""
        my, mx = meter_je_grad(lat)
        for w2, x0, y0, x1, y1 in gitter.bei(lon, lat):
            if w2["nr"] == nr or (nr in gabel_von and gabel_von[nr] == gabel_von.get(w2["nr"])):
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
        """Linie (lokale Meter) → Stücke ohne die Teile, die im Band einer anderen Fahrbahn, auf einer Insel oder in einem Kreuzungsfächer
        liegen (Probe alle 2,5 m, die Enden der Stücke dann auf 4 cm genau an den Rand gelegt)."""
        x0, y0, mx, my = bezug

        def frei(p, u):
            lon, lat = x0 + p[0] / mx, y0 + p[1] / my
            return not fremd(lon, lat, u, nr) and not sperren.drin(lon, lat)

        def grenze(p_frei, p_bad, u):
            for _ in range(6):
                m_ = ((p_frei[0] + p_bad[0]) / 2, (p_frei[1] + p_bad[1]) / 2)
                if frei(m_, u):
                    p_frei = m_
                else:
                    p_bad = m_
            return p_frei

        proben = []                                  # (Punkt, Eckpunkt der Linie?, frei?, Richtung)
        for a, b in zip(teil, teil[1:]):
            lang = math.hypot(b[0] - a[0], b[1] - a[1])
            if lang < 1e-6:
                continue
            u = ((b[0] - a[0]) / lang, (b[1] - a[1]) / lang)
            n = max(1, int(math.ceil(lang / 2.5)))
            for j in range(1 if proben else 0, n + 1):
                p = (a[0] + (b[0] - a[0]) * j / n, a[1] + (b[1] - a[1]) * j / n)
                proben.append((p, j in (0, n), frei(p, u), u))
        if all(ok for _p, _e, ok, _u in proben):
            return [teil] if len(teil) >= 2 else []
        laeufe, lauf, vorher = [], [], None
        for k, (p, ecke, ok, u) in enumerate(proben):
            if ok:
                if not lauf:
                    # Anfang nach einer Sperre: bis an ihren Rand zurück
                    lauf = [grenze(p, proben[k - 1][0], u)] if k and not proben[k - 1][2] else [p]
                elif ecke:
                    lauf.append(p)
                vorher = p
            elif lauf:
                if lauf[-1] != vorher:
                    lauf.append(vorher)
                lauf.append(grenze(vorher, p, u))
                laeufe.append(lauf)
                lauf = []
        if lauf:
            laeufe.append(lauf)
        z["verdeckt"] += 1
        return [l for l in laeufe if len(l) >= 2 and laengen(l)[-1] >= 2.0]

    halt_orte = {}       # Zelle → [(x, y, ux, uy)] schon gesetzter Haltelinien (Mitte, Fahrtrichtung)
    platz_gesehen, faecher_gesehen = set(), set()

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
                # F294: nicht breiter als das gezeichnete Band an dieser Stelle (Auslauf an Übergängen, F288 Fächer)
                halb_ = band_halb_bei(w, min(max(wo, 0.0), ende))
                a, b = max(a, -halb_), min(b, halb_)
                if b - a < HALT_MIN_M:
                    z["halt_zu_schmal"] += 1
                    continue
                strich = haltelinie(mitte, u, a, b, furt_richtung)
                # Neigung einer schiefen Haltelinie: Meter in Fahrtrichtung je Meter nach rechts
                neigung = 0.0
                if furt_richtung is not None:
                    qr = furt_richtung[0] * u[1] - furt_richtung[1] * u[0]
                    neigung = (furt_richtung[0] * u[0] + furt_richtung[1] * u[1]) / qr
                g = global_(strich, bezug)
                gm = global_([mitte, ((strich[0][0] + strich[1][0]) / 2, (strich[0][1] + strich[1][1]) / 2)], bezug)
                # D1c (F293): geprüft wird ein halber Meter vor der Linie (aus Sicht des ankommenden Verkehrs). Liegt sie genau am Wegende,
                # entschied sonst die Rundung, ob sie schon im Band des fortsetzenden Wegs lag – mit placement fiel sie dann weg.
                gp = global_([(q[0] - 0.5 * u[0], q[1] - 0.5 * u[1]) for q in (mitte, ((strich[0][0] + strich[1][0]) / 2, (strich[0][1] + strich[1][1]) / 2))], bezug)
                if fremd(gp[1][0], gp[1][1], u, nr) or fremd(gp[0][0], gp[0][1], u, nr):
                    z["verdeckt"] += 1
                    continue
                # F283: keine Haltelinie auf einer Furt, im Kreuzungsfächer oder auf einer Insel (dort bleibt, was daneben liegt)
                if any(furt_sperre.drin(lo, la) for lo, la in _entlang(g)):
                    z["halt_auf_furt"] += 1
                    continue
                stuecke = sperren.kappen(g)
                my_, mx_ = meter_je_grad(g[0][1])
                stuecke = [st for st in stuecke if math.hypot((st[-1][0] - st[0][0]) * mx_, (st[-1][1] - st[0][1]) * my_) >= HALT_MIN_M]
                if not stuecke:
                    z["halt_auf_insel"] += 1
                    continue
                if not halt_neu(gm[1][0], gm[1][1], u):
                    continue
                halte.append((wo, vorwaerts, neigung))
                for st in stuecke:
                    aus.append(("halt", st, None))
                if len(stuecke) != 1 or stuecke[0] != g:
                    z["halt_gekappt"] += 1
                z["halt"] += 1

    halte_je_weg = [[] for _ in wege]
    gabel_ecken = {}                          # Gabelknoten → Ecken der Bänder von Straße und Ästen am Knoten (Längen-/Breitengrad)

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

        # Kreuzungsflächen an den Knoten dieses Wegs (je Knoten einmal): Fächer in den Keilen zwischen den Bandenden und ein
        # kleiner Platzhalter in der Mitte jeder Kreuzung (F288, siehe knoten_faecher)
        for (lon, lat), ref in zip(w["g"], refs):
            if ref is None or ref in platz_gesehen:
                continue
            if ref in echt or ref in gabel_knoten:
                platz_gesehen.add(ref)
                my_, mx_ = meter_je_grad(lat)
                ring = [(lon + PUNKT_R_M * math.cos(2 * math.pi * j / 20) / mx_, lat + PUNKT_R_M * math.sin(2 * math.pi * j / 20) / my_)
                        for j in range(20)]
                aus.append(("platz", ring, (round(breit[ref], 1), breit_klasse[ref], 1) if nur_bau.get(ref) else
                            (round(breit[ref], 1), breit_klasse[ref])))
                z["plaetze"] += 1
        for (lon, lat), ref in zip(w["g"], refs):
            if ref is None or ref in faecher_gesehen:
                continue
            faecher_gesehen.add(ref)
            for ring, halb in faecher_je_knoten.get(ref, ()):
                aus.append(("platz", ring, (round(2 * halb, 1), breit_klasse.get(ref, hw)) + ((1,) if nur_bau.get(ref) else ())))
                z["plaetze"] += 1
                z["faecher"] += 1

        # Band; an reinen Übergängen läuft es auf die Mitte zur Nachbarbreite aus (höchstens 15 m). Der Auslauf ist eine
        # Fläche mit geraden Kanten – als Stufen sprang das Band in der Breite (F254, Nutzerin 14.12.2026).
        ziel_a, ziel_e = w["ziel_a"], w["ziel_e"]
        lauf = min(AUSLAUF_M, ende / 3)
        von, bis = (lauf if ziel_a is not None else 0.0), (ende - lauf if ziel_e is not None else ende)
        # Gabelast (F275 neu): am Knoten halb so breit wie die Straße, wächst stetig auf die eigene Breite (Fläche statt Linie);
        # die Linie beginnt dahinter und greift 0,5 m über, damit keine Naht bleibt
        for am_anfang, wtab in w["gabel"]:
            k_ende = max((k for k, b_ in enumerate(wtab) if b_ < breite - 0.01), default=-1) + 1
            if k_ende < 1:
                continue
            s_g = min(k_ende * GABEL_SCHRITT_M, ende)
            ls_ = [k * GABEL_SCHRITT_M for k in range(int(s_g / GABEL_SCHRITT_M) + 1)]
            if ls_[-1] < s_g - 1e-6:
                ls_.append(s_g)
            pts = [punkt_bei(xy, s, (w_ if am_anfang else ende - w_)) for w_ in ls_]
            if any(p is None for p in pts):
                continue
            achse = [p[0] for p in pts]
            hw_ = []
            for w_ in ls_:
                k = w_ / GABEL_SCHRITT_M
                i_ = min(int(k), len(wtab) - 2)
                hw_.append((wtab[i_] * (1 - (k - i_)) + wtab[i_ + 1] * (k - i_)) / 2 if k <= len(wtab) - 1 else breite / 2)
            ring_l, ring_r = [], []
            links_, rechts_ = versetzen(achse, -1.0), versetzen(achse, 1.0)
            for p_, pl_, pr_, h_ in zip(achse, links_, rechts_, hw_):
                ring_l.append((p_[0] + (pl_[0] - p_[0]) * h_, p_[1] + (pl_[1] - p_[1]) * h_))
                ring_r.append((p_[0] + (pr_[0] - p_[0]) * h_, p_[1] + (pr_[1] - p_[1]) * h_))
            aus.append(("platz", global_(ring_l + ring_r[::-1], bezug), (round(breite, 2), hw) + ((1,) if bau else ())))
            gabel_ecken.setdefault(refs[0] if am_anfang else refs[-1], {"ast": [], "strasse": []})["ast"].extend(global_([ring_l[0], ring_r[0]], bezug))
            if am_anfang:
                von = max(von, s_g - 0.5)
            else:
                bis = min(bis, ende - s_g + 0.5)
            z["gabel_baender"] += 1
        for am_anfang in (True, False):               # die Straße am Gabelknoten: Ecken ihres Bandendes
            ref_ = refs[0] if am_anfang else refs[-1]
            if ref_ in gabel_knoten and not any(am == am_anfang for am, _t in w["gabel"]) and ende > 1.0:
                p0, p1 = (punkt_bei(xy, s, 0.0), punkt_bei(xy, s, 1.0)) if am_anfang else (punkt_bei(xy, s, ende), punkt_bei(xy, s, ende - 1.0))
                if p0 and p1:
                    dv = _unit((p1[0][0] - p0[0][0], p1[0][1] - p0[0][1]))
                    if dv:
                        gabel_ecken.setdefault(ref_, {"ast": [], "strasse": []})["strasse"].extend(
                            global_([(p0[0][0] - dv[1] * breite / 2, p0[0][1] + dv[0] * breite / 2), (p0[0][0] + dv[1] * breite / 2, p0[0][1] - dv[0] * breite / 2)], bezug))
        teil = stueck(xy, s, von, bis)
        extra = (round(breite, 2), hw, 1) if bau else (round(breite, 2), hw)
        if len(teil) >= 2:
            aus.append(("fahrbahn", global_(teil, bezug), extra))
        for ziel, kante, a0, a1, am_anfang in ((ziel_a, w["kante_a"], 0.0, lauf, True), (ziel_e, w["kante_e"], ende - lauf, ende, False)):
            if ziel is None:
                continue
            st = stueck(xy, s, a0, a1)
            if len(st) < 2:
                continue
            # die Linie in der Mitte nur so breit, dass sie auf beiden Seiten in der Fläche bleibt (die Kanten laufen einzeln aus)
            aus.append(("fahrbahn", global_(st, bezug), (round(2 * min(-kante[0], kante[1], breite / 2), 2), hw) + ((1,) if bau else ())))
            ls = laengen(st)
            links, rechts = versetzen(st, -1.0), versetzen(st, 1.0)
            ring_l, ring_r = [], []
            for p, pl, pr, wo in zip(st, links, rechts, ls):
                anteil = wo / ls[-1] if am_anfang else 1 - wo / ls[-1]       # 0 am Wegende, 1 zur Wegmitte
                h_l = -(kante[0] + (-breite / 2 - kante[0]) * anteil)
                h_r = kante[1] + (breite / 2 - kante[1]) * anteil
                ring_l.append((p[0] + (pl[0] - p[0]) * h_l, p[1] + (pl[1] - p[1]) * h_l))
                ring_r.append((p[0] + (pr[0] - p[0]) * h_r, p[1] + (pr[1] - p[1]) * h_r))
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

        # F283: Fahrstreifen weichen einer Insel aus (Leitlinien und Pfeile folgen der freien Breite des Bands)
        lage_ss, lage_ab = None, None
        if sp and not innen and insel_sperre.ringe and ende >= 8.0:
            lage_ss, lage_ab = spurlage(xy, s, bezug, auto_l, auto_r, n, insel_sperre, z)

        # Gabelast (F275 neu): am Knoten ist das Band schmaler (halb so breit wie die Straße) – Linien und Streifen im gleichen Maß
        gabel_skala = [(am, [b_ / breite for b_ in wtab]) for am, wtab in w["gabel"] if breite > 0]

        def skala(wo):
            f = 1.0
            for am, tab in gabel_skala:
                k = (wo if am else ende - wo) / GABEL_SCHRITT_M
                if 0 <= k < len(tab) - 1:
                    i = int(k)
                    f *= tab[i] * (1 - (k - i)) + tab[i + 1] * (k - i)
            return f

        def lage(wo):
            """(links, rechts) der Fahrstreifen an der Stelle wo, seitlich vom Weg (positiv = rechts)."""
            if lage_ss is None:
                a_, b_ = auto_l, auto_r
            else:
                i = min(max(bisect.bisect_right(lage_ss, wo) - 1, 0), len(lage_ss) - 2)
                span = lage_ss[i + 1] - lage_ss[i]
                f = min(1.0, max(0.0, (wo - lage_ss[i]) / span)) if span > 1e-9 else 0.0
                a0, b0 = lage_ab[i]
                a1, b1 = lage_ab[i + 1]
                a_, b_ = a0 + (a1 - a0) * f, b0 + (b1 - b0) * f
            if gabel_skala:
                # Der Autoteil schrumpft mit dem Band, die Radfahrstreifen behalten ihre Breite am Außenrand
                f = skala(wo)
                rl, rr = auto_l + breite / 2, breite / 2 - auto_r
                return a_ * f + rl * (1 - f), b_ * f + rr * (1 - f)
            return a_, b_

        def abs_versetzt(teil_, s0, d, aussen=False):
            """Linie im festen seitlichen Abstand d, im Gabelast im Maß des schmaleren Bands (aussen: Radfahrstreifen – am
            Außenrand des Bands verankert, behalten ihre Breite)."""
            pts, ss_ = verdichten(teil_, s0, LAGE_SCHRITT_M)
            eins_ = versetzen(pts, 1.0)
            aus_ = []
            for p_, q_, wo_ in zip(pts, eins_, ss_):
                f = skala(wo_)
                dd = d - math.copysign(breite / 2 * (1 - f), d) if aussen else d * f
                aus_.append((p_[0] + (q_[0] - p_[0]) * dd, p_[1] + (q_[1] - p_[1]) * dd))
            return aus_

        def spur_versetzt(teil_, s0, k):
            """Linie zwischen Fahrstreifen k und k+1 (von links gezählt) entlang der Teilstrecke ab s0."""
            pts, ss_ = verdichten(teil_, s0, LAGE_SCHRITT_M)
            eins_ = versetzen(pts, 1.0)
            aus_ = []
            for p_, q_, wo_ in zip(pts, eins_, ss_):
                a_, b_ = lage(wo_)
                d_ = a_ + k * (b_ - a_) / n
                aus_.append((p_[0] + (q_[0] - p_[0]) * d_, p_[1] + (q_[1] - p_[1]) * d_))
            return aus_

        frei_merker = {}

        fenster_merker = {}

        def frei_fuer(d, durch=False):
            """Freie Abschnitte der Linie im Abstand d. durch: die Mittellinie (G9) läuft durch Einmündungen ohne Ampel/Übergang/Stopp und ohne
            Haltelinie in der Nähe; die Fenster (Breite der Einmündung + EINMUENDUNG_RAND_M je Seite) stehen in fenster_merker."""
            d = round(d, 2)
            if (d, durch) in frei_merker:
                return frei_merker[(d, durch)]
            if innen:
                frei_merker[(d, durch)] = []
                return []
            sperren, fenster = [], []
            for wo, r in pos_echt:
                v = quer_vorlauf(w, r)
                if v is not None:
                    bn = einmuendung_durch(w, r) if durch else None
                    if bn is not None and not any(abs(x[0] - wo) < 25.0 for x in halte):
                        za_ = zufahrt_achse(xy, s, min(max(wo, 1.0), ende - 1.0), True)
                        seite_ = 0 if za_ is None else (1 if bn[1][0] * za_[1][1] - bn[1][1] * za_[1][0] > 0 else -1)      # Seite der Nebenstraße (rechts = +1)
                        # D1b: schräg einmündende Nebenstraße – ihr Band liegt längs der Hauptstraße über Breite / sin(Winkel) (mindestens 30°)
                        sin_ = 1.0 if za_ is None else max(0.5, abs(bn[1][0] * za_[1][1] - bn[1][1] * za_[1][0]))
                        halb_ = bn[0] / 2 / sin_
                        fenster.append((wo - halb_ - EINMUENDUNG_RAND_M, wo + halb_ + EINMUENDUNG_RAND_M, seite_))
                        continue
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
            frei_ = frei_stuecke(ende, sperren)
            if gabel_von.get(nr) is not None or refs[0] in gabel_knoten or refs[-1] in gabel_knoten:
                # F275 neu: am Gabelknoten gehen Straße und Äste ohne Lücke ineinander über (keine Naht an den Bandstößen)
                frei_ = [(0.0 if a_ < GABEL_NAHT_M and refs[0] in gabel_knoten else a_,
                          ende if b_ > ende - GABEL_NAHT_M and refs[-1] in gabel_knoten else b_) for a_, b_ in frei_]
            frei_merker[(d, durch)] = frei_
            fenster_merker[(d, durch)] = fenster
            return frei_

        def linie(kind, d, gegen=False, extra=None, k=None, aussen=False, seite=None, durch=False, modus=None, fenster_seite=None):
            """Längslinie im seitlichen Abstand d über die freien Abschnitte. gegen: Die Linie läuft gegen die
            Wegrichtung – so beginnt die Strichelung zwischen Fahrstreifen der Vorwärtsrichtung an der Haltelinie mit
            einem ganzen Strich, wie auf der Straße (sonst endete sie davor mit einer Lücke von bis zu 6 m).
            durch: Mittellinie durch Einmündungen (G9); modus „ohne“ / „nur“: ohne bzw. nur innerhalb der Einmündungsfenster."""
            frei = frei_fuer(d, durch)
            if modus is not None:
                fen = [f_ for f_ in fenster_merker.get((round(d, 2), durch), ()) if fenster_seite is None or f_[2] == fenster_seite]
                frei = _ohne(frei, fen) if modus == "ohne" else _schnitt(frei, fen)
            for von_, bis_ in frei:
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
                    if k is not None and (lage_ss is not None or gabel_skala):
                        versetzt = spur_versetzt(teil_, g0, k)
                    elif gabel_skala:
                        versetzt = abs_versetzt(teil_, g0, d, aussen)
                    else:
                        versetzt = versetzen(teil_, d)
                    # der unterbrochene Breitstrich über einer Einmündung (G10) liegt bewusst im Band der Nebenstraße
                    for sicht in ([versetzt] if extra == UNTERBR else sichtbare(versetzt, bezug, nr)):
                        aus.append((kind, global_(sicht[::-1] if gegen else sicht, bezug), extra))
                        name = kind.split("-")[0]
                        z[name] = z.get(name, 0) + 1

        def streifen(d, extra=None, seite=None):
            """Radfahrstreifen als Fläche um die Linie im Abstand d (Breite RAD_M) über die freien Abschnitte, in Stücken von
            höchstens RAD_STUECK_M (jede Fläche liegt in allen Kacheln ihres Umrisses)."""
            for von_, bis_ in frei_fuer(d):
                g0 = von_
                while g0 < bis_ - 0.5:
                    g1 = min(bis_, g0 + RAD_STUECK_M)
                    teil_ = stueck(xy, s, g0, g1)
                    g_start = g0
                    g0 = g1
                    if len(teil_) < 2:
                        continue
                    mitte_ = abs_versetzt(teil_, g_start, d, True) if gabel_skala else versetzen(teil_, d)
                    mitte_ = verlaengert(mitte_, refs[0] in gabel_knoten and g_start < 0.01,
                                         refs[-1] in gabel_knoten and g1 > ende - 0.01, GABEL_UEBERLAPP_M)
                    for sicht in sichtbare(mitte_, bezug, nr):
                        ring = versetzen(sicht, RAD_M / 2) + versetzen(sicht, -RAD_M / 2)[::-1]
                        aus.append(("radstreifen", global_(ring, bezug), extra))
                        z["radstreifen"] += 1

        if sp:
            ohne_linien = not linien_erlaubt(t)                 # G6: lane_markings=no – keine Leit- und Mittellinien (Pfeile, Halte- und Radlinien bleiben)
            im_gleis = bool(rueck) and not ohne_linien and gleise.anteil(global_(xy, bezug)) >= 0.5   # G8: Straßenbahngleis in der Fahrbahnmitte
            if ohne_linien:
                z["linien_ohne_markierung"] = z.get("linien_ohne_markierung", 0) + 1
            elif im_gleis:
                z["mitte_im_gleis"] = z.get("mitte_im_gleis", 0) + 1
            for k in range(1, n):
                if ohne_linien:
                    break
                d = auto_l + k * spur
                if k == rueck:
                    if not im_gleis:
                        if n >= 4:                         # Z 295 (Doppellinie), in der Einmündung eine Leitlinie (G9)
                            linie("mitte-voll", d, k=k, durch=True, modus="ohne")
                            linie("mitte", d, k=k, durch=True, modus="nur")
                        else:
                            linie("mitte", d, k=k, durch=True)
                else:
                    linie("leit", d, gegen=k > rueck, k=k)
            # Pfeile: vorwärts vor dem Ende, rückwärts vor dem Anfang – vor der Haltelinie, sonst vor der Kreuzung
            for vorwaerts, tag in ((True, "turn:lanes" if not rueck else "turn:lanes:forward"), (False, "turn:lanes:backward")):
                wert = t.get(tag) or (t.get("turn:lanes") if vorwaerts and not rueck else None)
                if not wert or ende < 25 or innen:
                    continue
                arten = wert.split("|")
                if len(arten) != (vor if vorwaerts else rueck):
                    z["pfeil_ohne_passende_zahl"] += 1         # bleibt nur noch: weniger Einträge als Fahrstreifen, mehr als 8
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

                def pfeile_bei(wo_, vorwaerts=vorwaerts, arten=arten, halt=halt):
                    """Alle Pfeile der Richtung an der Stelle wo_ → (Striche je Pfeil, Zahl verdeckt, Zahl gesperrt) oder None."""
                    za = zufahrt_achse(xy, s, wo_, vorwaerts)
                    if za is None:
                        return None
                    (px_, py_), (ux0, uy0) = za
                    ux, uy = ux0, uy0
                    links_k, rechts_k = lage(wo_)
                    spur_k = (rechts_k - links_k) / n
                    liste, verdeckt, gesperrt_n = [], 0, 0
                    for i, a in enumerate(arten):
                        # Fahrstreifen von links nach rechts, seitlich von der Fahrtrichtung aus (positiv = rechts); die Streifen
                        # verteilen sich nur über den Autoteil (ohne Radfahrstreifen), bei einer Insel im Band über die freie Breite
                        if vorwaerts:
                            d = links_k + (rueck + i + 0.5) * spur_k
                        else:
                            d = -links_k - (rueck - i - 0.5) * spur_k
                        ux, uy = ux0, uy0
                        mitte = (px_ + uy * d, py_ - ux * d)
                        if lage_ss is not None or gabel_skala:
                            # D1c: wo die Fahrstreifen einer Insel ausweichen oder im Gabelast schmaler werden, liegt der Pfeil in der Achse
                            # seines Fahrstreifens – Spitze und Fuß (5 m dahinter) aus derselben Rechnung wie die Leitlinien (lage), sonst
                            # stand er gerade, während die Linien neben ihm schwenkten, und lag mit dem Fuß auf einer Linie
                            wo_f = wo_ - 5.0 if vorwaerts else wo_ + 5.0
                            pf_ = punkt_bei(xy, s, min(max(wo_f, 0.0), ende))
                            if pf_ is not None:
                                lf_, rf_ = lage(min(max(wo_f, 0.0), ende))
                                sf_ = (rf_ - lf_) / n
                                df_ = lf_ + (rueck + i + 0.5) * sf_ if vorwaerts else lf_ + (rueck - i - 0.5) * sf_      # rechts der Wegrichtung
                                dt_ = d if vorwaerts else -d
                                nx_, ny_ = (uy0, -ux0) if vorwaerts else (-uy0, ux0)                                    # rechts der Wegrichtung
                                fuss_ = (pf_[0][0] + nx_ * df_, pf_[0][1] + ny_ * df_)
                                spitze_ = (px_ + nx_ * dt_, py_ + ny_ * dt_)
                                r_ = _unit((spitze_[0] - fuss_[0], spitze_[1] - fuss_[1]))
                                if r_ and r_[0] * ux0 + r_[1] * uy0 > 0.94:               # höchstens 20° neben der Wegachse
                                    ux, uy = r_
                        if halt and halt[2]:                # schiefe Haltelinie: jeder Pfeil gleich weit vor ihr
                            mitte = (mitte[0] + ux * halt[2] * d, mitte[1] + uy * halt[2] * d)
                        gm = global_([mitte, (mitte[0] - ux * 5.0, mitte[1] - uy * 5.0)], bezug)
                        if fremd(gm[0][0], gm[0][1], (ux, uy), nr) or fremd(gm[1][0], gm[1][1], (ux, uy), nr):
                            verdeckt += 1
                            continue
                        # Abstand zu den Linien des Streifens: Leit-/Mittellinie in halber Streifenbreite, die Linie zum
                        # Radfahrstreifen liegt noch ihre halbe Breite weiter draußen
                        links_ab = rechts_ab = spur_k / 2
                        if vorwaerts and i == 0 and not rueck and "left" in ex:
                            links_ab += RAD_LINIE_M / 2
                        if i == len(arten) - 1 and ("right" if vorwaerts else "left") in ex:
                            rechts_ab += RAD_LINIE_M / 2
                        for form_ in ((pfeilform, "linie") if pfeilform in PFEIL_FORMEN else ("linie",)):
                            flaechig = form_ in PFEIL_FORMEN
                            zeichnen = (lambda m_: pfeil_flaechen(m_, (ux, uy), a, form_)) if flaechig \
                                else (lambda m_: pfeil(m_, (ux, uy), a))
                            mitte_f = mitte
                            striche = zeichnen(mitte_f)
                            quer = [(q[0] - mitte_f[0]) * uy - (q[1] - mitte_f[1]) * ux for strich in striche for q in strich]
                            randbreite = 0.0 if flaechig else STRICH_HALB_M
                            erlaubt = (links_ab - PFEIL_RAND_M) + (rechts_ab - PFEIL_RAND_M)
                            if quer and max(quer) - min(quer) + 2 * randbreite > erlaubt > 0:
                                # zu breit für den Fahrstreifen (kombinierter Pfeil): schmaler zeichnen, nicht über die Linien ragen lassen
                                faktor = max(PFEIL_STAUCH_MIN, (erlaubt - 2 * randbreite) / max(1e-6, max(quer) - min(quer)))
                                striche = quer_gestaucht(striche, mitte_f, (ux, uy), faktor)
                                quer = [(q[0] - mitte_f[0]) * uy - (q[1] - mitte_f[1]) * ux for strich in striche for q in strich]
                                if form_ == pfeilform:
                                    z["pfeil_gestaucht"] += 1
                            versatz = pfeil_versatz(min(quer) - randbreite, max(quer) + randbreite,
                                                    -(links_ab - PFEIL_RAND_M), rechts_ab - PFEIL_RAND_M) if quer else 0.0
                            if versatz:
                                striche = [[(q[0] + uy * versatz, q[1] - ux * versatz) for q in strich] for strich in striche]
                            gesperrt = [global_(strich, bezug) for strich in striche]
                            if any(furt_sperre.drin(lo, la) or sperren.drin(lo, la) for strich in gesperrt for lo, la in _entlang(strich, 1.0)):
                                if form_ == pfeilform:
                                    gesperrt_n += 1          # F283: keiner auf einer Furt, Insel oder im Kreuzungsfächer
                                    break
                                continue
                            # Strichform neben der Fläche (F279): ältere App-Versionen zeichnen nur kind=pfeil; fl=1 sagt dem neuen Stil, dass es die Fläche gibt
                            liste.append((gesperrt, flaechig, pfeilform in PFEIL_FORMEN and not flaechig))
                    return liste, verdeckt, gesperrt_n

                # Ragt vorn eine Insel oder Furt auf die Stelle, rücken alle Pfeile der Richtung zusammen zurück (bis 14 m), statt
                # einen wegzulassen; nur wenn auch das nicht reicht, fallen die betroffenen weg (und werden gezählt)
                beste = None
                for zurueck in (0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0):
                    wo_ = wo - zurueck if vorwaerts else wo + zurueck
                    if wo_ < 6 or wo_ > ende - 6:
                        break
                    erg = pfeile_bei(wo_)
                    if erg is None:
                        continue
                    if beste is None:
                        beste = erg
                    if erg[2] == 0:
                        beste = erg
                        if zurueck:
                            z["pfeil_zurueck"] += 1
                        break
                if beste is None:
                    continue
                liste, verdeckt, gesperrt_n = beste
                z["verdeckt"] += verdeckt
                z["pfeil_gesperrt"] += gesperrt_n
                for striche_g, flaechig, mit_flaeche in liste:
                    for strich in striche_g:
                        aus.append(("pfeil-flaeche" if flaechig else "pfeil", strich, MIT_FLAECHE if mit_flaeche else None))
                    if not mit_flaeche:
                        z["pfeile"] += 1
        # Radfahrstreifen: Linie an der Grenze zwischen Autoteil und Streifen, dazu der Streifen als Fläche (F274)
        for seite in sorted(ex):
            vz = 1 if seite == "right" else -1
            kante = auto_r if seite == "right" else auto_l
            zusatz = SCHUTZ if ex[seite] == "advisory" else None
            linie("rad", kante + vz * RAD_LINIE_M / 2, extra=zusatz, aussen=True, seite=vz)
            # G10: über eine Einmündung auf der Seite des Radstreifens läuft der Breitstrich unterbrochen weiter (0,5 m / 0,5 m)
            if zusatz is None:
                vor_ = len(aus)
                linie("rad", kante + vz * RAD_LINIE_M / 2, extra=UNTERBR, aussen=True, seite=vz, durch=True, modus="nur", fenster_seite=vz)
                z["rad_unterbrochen_einmuendung"] = z.get("rad_unterbrochen_einmuendung", 0) + (len(aus) - vor_)
            streifen(kante + vz * RAD_M / 2, zusatz, seite=vz)
    # F275 neu: Keile am Knoten – zwischen dem Ende des Straßenbands und dem Anfang eines Astbands bleibt an einem Knick der Außenkante ein
    # Dreieck offen (Knoten, Ecke der Straße, Ecke des Asts); es wird gefüllt, wenn die beiden Ecken höchstens GABEL_KEIL_MAX_M auseinanderliegen
    for ref_, ecken_ in gabel_ecken.items():
        if ref_ not in knoten or not ecken_["strasse"]:
            continue
        lon_c, lat_c = knoten[ref_][0], knoten[ref_][1]
        my_c, mx_c = meter_je_grad(lat_c)
        km = lambda p_: ((p_[0] - lon_c) * mx_c, (p_[1] - lat_c) * my_c)
        for ca in ecken_["ast"]:
            cs = min(ecken_["strasse"], key=lambda c_: math.hypot(km(c_)[0] - km(ca)[0], km(c_)[1] - km(ca)[1]))
            if 0.05 < math.hypot(km(cs)[0] - km(ca)[0], km(cs)[1] - km(ca)[1]) <= GABEL_KEIL_MAX_M:
                aus.append(("platz", [(lon_c, lat_c), cs, ca], None))
                z["gabel_keil"] = z.get("gabel_keil", 0) + 1
    # F275 neu: die Mittellinie der Straße läuft zwischen den Ästen bis zur Nase weiter – nach G1 nur bis zum ersten echten Ende. D1c: Sie endet
    # an der nächsten Kreuzungsfläche (Kreis um den Knoten wie in der Prüfregel „kreuzung“, Fächer) und an der nächsten Furt; vorher lief sie
    # an weiten Kreuzungen als durchgezogene Linie quer über die Kreuzung (Berlin-Lauf D1b, 2 Stellen)
    enden_ = _Sperren()
    for lon_k, lat_k, r_k in kreuzungen.values():
        my_k, mx_k = meter_je_grad(lat_k)
        enden_.aufnehmen([(lon_k + r_k * math.cos(2 * math.pi * j / 16) / mx_k, lat_k + r_k * math.sin(2 * math.pi * j / 16) / my_k) for j in range(16)])
    for ringe_ in faecher_je_knoten.values():
        for ring_, _halb in ringe_:
            enden_.aufnehmen(ring_)
    for ring_ in furt_sperre.ringe:
        enden_.aufnehmen(ring_)
    strassen_mitten = [q_[1] for q_ in aus if q_[0] in ("mitte", "mitte-voll")]
    for k, v in gabel_info.items():
        if k[0] == "mitte":
            for linie_ in v[0]:                      # Doppellinie: Fahrtrichtungstrennung zwischen den Ästen
                linie_ = _an_strassenmitte(linie_, strassen_mitten, z)
                linie_ = _bis_zur_sperre(linie_, enden_, z)
                if len(linie_) < 2:
                    continue
                aus.append((v[1], linie_, None))
                z["mitte"] += 1
        elif k[0] == "fuell":
            for ring_ in v:                          # Fahrbahn zwischen den Innenkanten (durchgehend, bis die bauliche Trennung beginnt)
                aus.append(("platz", ring_, None))
                z["gabel_fuellung"] = z.get("gabel_fuellung", 0) + 1
    # G4: Sperrflächen (area:highway=prohibited) – Rand und Schrägstriche (Neigung 45° zur Fahrbahnachse, Abstand 1 m); ohne Fahrbahn in der
    # Nähe nur der Rand
    for ring in roh.get("sperrflaechen", ()):
        lon_s, lat_s = sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)
        my_s, mx_s = meter_je_grad(lat_s)
        nah_ = None
        for w2, x0, y0, x1, y1 in gitter.bei(lon_s, lat_s):
            ax, ay = (x0 - lon_s) * mx_s, (y0 - lat_s) * my_s
            dx, dy = (x1 - x0) * mx_s, (y1 - y0) * my_s
            l2 = dx * dx + dy * dy
            if l2 < 1e-4:
                continue
            tt = max(0.0, min(1.0, -(ax * dx + ay * dy) / l2))
            d_ = math.hypot(ax + tt * dx, ay + tt * dy)
            if nah_ is None or d_ < nah_[0]:
                nah_ = (d_, (dx, dy))
        aus.append(("sperr", ring, None))
        z["sperrflaechen"] = z.get("sperrflaechen", 0) + 1
        if nah_ is None or nah_[0] > 40.0:
            z["sperrflaechen_ohne_fahrbahn"] = z.get("sperrflaechen_ohne_fahrbahn", 0) + 1
            continue
        for strich in sperr_striche(ring, nah_[1]):
            aus.append(("sperr-strich", strich, None))
            z["sperr_striche"] = z.get("sperr_striche", 0) + 1
    aus, z["fahrbahn_verbunden"] = fahrbahnen_verbinden(aus)
    fehler = gabel_pruefen(aus, gabel_info, orte, list(kreuzungen.values()), insel_sperre, furt_sperre) if pruefen and gabel_knoten else {}
    z["gabel_orte"] = {k: orte[k] for k in fehler if k in orte}
    return aus, z, fehler


def markierungen_lesen(pfad, geteilt=None, roh=None, furten=None, pfeilform=PFEILFORM_STANDARD):
    """OSM → [(kind, [(lon, lat), …], extra)] der Stufe C."""
    if roh is None:
        roh = sammeln(pfad)
    if geteilt is None:
        geteilt = geteilte_knoten(pfad)
    if furten is None:
        furten = uebergaenge_bauen(roh, geteilt)[3]
    return markierungen_bauen(roh, geteilt, furten, pfeilform)


# ---------- Runde Kurven (W90, 14.12.2026) ----------
# Die Grundkarte (Geofabrik-Shortbread) reicht bis Zoom 14 und wird darüber nur vergrößert: Kurven aus wenigen
# OSM-Punkten wirken eckig. Hier werden sanfte Knicke zu Bögen (quadratische Bézierkurve am Knick, tangential an beide
# Nachbarstrecken); echte Ecken bleiben: Knoten, die sich Wege teilen (Kreuzungen, Abzweige), Ampeln/Querungen und
# Knicke über KNICK_ECKE Grad.

KNICK_ECKE = 50.0
BOGEN_MAX_M = {"strasse": 30.0, "gleis": 60.0}


FEST_GLATT_MIN = 4.0         # feste Punkte mit einem Knick von mindestens so vielen Grad (bis KNICK_ECKE) laufen glatt durch
FEST_BOGEN_M = 10.0          # so weit vor und hinter dem festen Punkt beginnt der sanfte Übergang (höchstens die halbe Nachbarstrecke)


def _kubisch(p0, p1, p2, p3, n=6):
    """Kubische Bézierkurve → n + 1 Punkte von p0 bis p3."""
    return [tuple((1 - u) ** 3 * a + 3 * (1 - u) ** 2 * u * b + 3 * (1 - u) * u * u * c + u ** 3 * d
                  for a, b, c, d in zip(p0, p1, p2, p3)) for u in (j / n for j in range(n + 1))]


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
        if i in fest and FEST_GLATT_MIN <= w < KNICK_ECKE and seg[i - 1] >= 0.3 and seg[i] >= 0.3:
            # F289: fester Punkt (Querung, Ampel, Einmündung) mit sanftem Knick – der Punkt bleibt genau, die Linie läuft glatt durch ihn
            d = min(seg[i - 1] * 0.5, seg[i] * 0.5, FEST_BOGEN_M)
            u_in = ((b[0] - a[0]) / seg[i - 1], (b[1] - a[1]) / seg[i - 1])
            u_out = ((c[0] - b[0]) / seg[i], (c[1] - b[1]) / seg[i])
            tx, ty = u_in[0] + u_out[0], u_in[1] + u_out[1]
            tl = math.hypot(tx, ty)
            if tl > 1e-6:
                tx, ty = tx / tl, ty / tl
                p0 = (b[0] - u_in[0] * d, b[1] - u_in[1] * d)
                p3 = (b[0] + u_out[0] * d, b[1] + u_out[1] * d)
                k = d / 2.5
                vor = _kubisch(p0, (p0[0] + u_in[0] * k, p0[1] + u_in[1] * k), (b[0] - tx * k, b[1] - ty * k), b)
                nach = _kubisch(b, (b[0] + tx * k, b[1] + ty * k), (p3[0] - u_out[0] * k, p3[1] - u_out[1] * k), p3)
                aus.extend(vor[:-1] if math.hypot(vor[0][0] - aus[-1][0], vor[0][1] - aus[-1][1]) > 0.05 else vor[1:-1])
                abbild[i] = len(aus)
                aus.append(b)
                aus.extend(nach[1:])
                continue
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


FLAECHEN = {"platz", "radstreifen", "pfeil-flaeche", "sperr"}      # Arten in der Ebene markierungen, die als Fläche (Polygon) kommen

STRASSEN_ARTEN = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                  "secondary_link", "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "service",
                  "pedestrian", "track", "footway", "steps", "path", "cycleway", "bridleway"}
GLEIS_ARTEN = {"rail", "light_rail", "subway", "tram", "narrow_gauge", "funicular", "monorail"}


def bau_art(tags):
    """F272: Straßenart einer Baustelle (highway=construction + construction=<Autostraße>), sonst None."""
    if tags.get("highway") == "construction" and tags.get("construction") in KLASSE_M:
        return tags.get("construction")
    return None


def strassen_lesen(pfad, geteilt=None, gabel=None, plan=None):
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
            if familie == "strasse" and not bau and hw in KLASSE_M and not unterirdisch(t):
                e_pl = plan.fuer([r for r, _ in lage]) if plan is not None else None
                if e_pl is None and placement_lage(t) is not None:
                    e_pl = PlacementPlan.einzeln(placement_lage(t), lage[0][0] in geteilt, lage[-1][0] in geteilt, laengen(xy)[-1])
                if e_pl is not None:                 # F293: Linie dort, wo das Band liegt (deckungsgleich mit den Markierungen)
                    neu, _ = placement_versetzen(neu, [None] * len(neu), bezug, e_pl)
            if gabel and familie == "strasse" and not bau and hw in KLASSE_M and not unterirdisch(t) and len(lage) >= 2:
                e0, e1 = gabel.get((lage[0][0], lage[1][0])), gabel.get((lage[-1][0], lage[-2][0]))
                e0, e1 = (e0 if e0 and e0["anfang"] else None), (e1 if e1 and not e1["anfang"] else None)
                if e0 or e1:                         # F275 neu: Gabelast dort, wo das Band liegt (deckungsgleich mit den Markierungen)
                    neu, _, _ = gabel_versatz(neu, [None] * len(neu), None, e0, e1)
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


def uebergaenge_kappen(linien, markierungen, spielraum_m=1.0, probe_m=0.5, zelle_m=60.0):
    """F294: Übergänge (Zebra, Ampel-Furt, Querung) enden am gezeichneten Band: ragt eine Linie an einem Ende mehr als `spielraum_m`
    über Fahrbahnband (fahrbahn, Breite b) und Flächen (platz) hinaus, wird sie dort gekappt. Wo gar kein Band unter der Linie liegt
    (Zufahrten, Wege ohne Band), bleibt sie unverändert. → (linien, Zähler)."""
    if not linien or not markierungen:
        return linien, {"uebergang_gekappt": 0, "uebergang_ohne_band": 0}
    ref_lat = linien[0][2][0][1]
    my, mx = meter_je_grad(ref_lat)
    lon0, lat0 = linien[0][2][0]

    def m_(p):
        return ((p[0] - lon0) * mx, (p[1] - lat0) * my)

    gitter = {}

    def eintragen(box, was):
        for cx in range(int(box[0] // zelle_m), int(box[2] // zelle_m) + 1):
            for cy in range(int(box[1] // zelle_m), int(box[3] // zelle_m) + 1):
                gitter.setdefault((cx, cy), []).append(was)

    for kind, punkte, extra in markierungen:
        if kind == "fahrbahn" and extra and len(punkte) >= 2:
            hw = float(extra[0]) / 2 + 0.3
            pm = [m_(p) for p in punkte]
            for a, b in zip(pm, pm[1:]):
                eintragen((min(a[0], b[0]) - hw, min(a[1], b[1]) - hw, max(a[0], b[0]) + hw, max(a[1], b[1]) + hw), ("s", a, b, hw))
        elif kind == "platz" and len(punkte) >= 3:
            pm = [m_(p) for p in punkte]
            box = (min(x for x, _ in pm), min(y for _, y in pm), max(x for x, _ in pm), max(y for _, y in pm))
            eintragen(box, ("p", pm, box))

    def innen(pt):
        for was in gitter.get((int(pt[0] // zelle_m), int(pt[1] // zelle_m)), ()):
            if was[0] == "s":
                _, a, b, hw = was
                dx, dy = b[0] - a[0], b[1] - a[1]
                l2 = dx * dx + dy * dy
                t = 0.0 if l2 < 1e-9 else max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / l2))
                if math.hypot(pt[0] - a[0] - t * dx, pt[1] - a[1] - t * dy) <= hw:
                    return True
            else:
                _, ring, box = was
                if box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3]:
                    drin, j = False, len(ring) - 1
                    for i in range(len(ring)):
                        xi, yi = ring[i]
                        xj, yj = ring[j]
                        if (yi > pt[1]) != (yj > pt[1]) and pt[0] < (xj - xi) * (pt[1] - yi) / (yj - yi) + xi:
                            drin = not drin
                        j = i
                    if drin:
                        return True
        return False

    aus, gekappt, ohne = [], 0, 0
    for kind, syn, punkte in linien:
        if len(punkte) != 2:
            aus.append((kind, syn, punkte))
            continue
        a, b = m_(punkte[0]), m_(punkte[1])
        laenge = math.hypot(b[0] - a[0], b[1] - a[1])
        n = max(2, int(laenge / probe_m))
        proben = [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n + 1)]
        drin = [innen(q) for q in proben]
        if not any(drin):
            ohne += 1
            aus.append((kind, syn, punkte))
            continue
        erst = drin.index(True)
        letzt = len(drin) - 1 - drin[::-1].index(True)
        schritt = laenge / n
        # nur kappen, wenn das Ende mehr als der Spielraum draußen liegt
        i0 = erst if erst * schritt > spielraum_m else 0
        i1 = letzt if (n - letzt) * schritt > spielraum_m else n
        if (i0, i1) == (0, n) or (i1 - i0) * schritt < 2.0:
            aus.append((kind, syn, punkte))
            continue
        gekappt += 1
        aus.append((kind, syn, [punkte[0] if i0 == 0 else (lon0 + proben[i0][0] / mx, lat0 + proben[i0][1] / my),
                                punkte[1] if i1 == n else (lon0 + proben[i1][0] / mx, lat0 + proben[i1][1] / my)]))
    return aus, {"uebergang_gekappt": gekappt, "uebergang_ohne_band": ohne}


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
        elif extra == UNTERBR:
            tags["unterbr"] = 1
        elif extra == MIT_FLAECHE:
            tags["fl"] = 1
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


def schreiben(ziel, linien, flaechen, zaehler, quelle, markierungen=(), strassen=(), pfeilform=PFEILFORM_STANDARD):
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
        {"id": "markierungen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1], "fields": {"kind": "String", "b": "String", "klasse": "String", "bau": "Number", "schutz": "Number", "fl": "Number", "unterbr": "Number"}},
        {"id": "strassen", "minzoom": ZOOMS[0], "maxzoom": ZOOMS[-1],
         "fields": {"kind": "String", "tunnel": "Boolean", "bridge": "Boolean", "service": "String", "bau": "Number"}}]}
    je_art = {a: sum(1 for k, _s, _p in linien if k == a) for a in RANG}
    meta = {"name": "Navoq Straßenraum", "format": "pbf", "minzoom": str(ZOOMS[0]), "maxzoom": str(ZOOMS[-1]),
            "bounds": f"{west:.5f},{sued:.5f},{ost:.5f},{nord:.5f}", "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
            "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "quelle": Path(quelle).name, "fassung": str(FASSUNG),
            "kennung": "uebergaenge: kind zebra|ampel|markiert|querung (querung = crossing=uncontrolled ohne Markierungsangabe auf Nebenstraßen, zurückhaltend), syn 1 = quer zur Fahrbahn errechnet; inseln: kind insel; "
                       "markierungen/strassen: bau 1 = Baustelle; markierungen: schutz 1 = Schutzstreifen (rad, radstreifen); fl 1 = Strich-Pfeil, zu dem es eine Fläche (pfeil-flaeche) gibt; unterbr 1 = unterbrochener Breitstrich (rad) über eine Einmündung, 0,5 m/0,5 m (G10); sperr/sperr-strich = Sperrfläche und ihre Schrägstriche (G4)",
            "pfeilform": pfeilform, "uebergaenge": str(len(linien)), "zebra": str(je_art["zebra"]), "ampel": str(je_art["ampel"]),
            "markiert": str(je_art["markiert"]), "querung": str(je_art["querung"]), "errechnet": str(sum(1 for _k, s, _p in linien if s)),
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
    markierungen, strassen, geteilt = [], [], None
    if "--markierungen" in sys.argv or "--kurven" in sys.argv:
        geteilt = geteilte_knoten(argumente[0])
    linien, flaechen, zaehler, furten = uebergaenge_bauen(roh, geteilt)
    form = "linie"
    if "--markierungen" in sys.argv:
        form = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--pfeilform=")), PFEILFORM_STANDARD)
        if form not in ("linie", *PFEIL_FORMEN):
            sys.exit(f"--pfeilform={form}: erlaubt sind linie, " + ", ".join(PFEIL_FORMEN))
        markierungen, zm = markierungen_bauen(roh, geteilt, furten, form, pruefen=True)
        pass
        zaehler.update({f"m_{k}": v for k, v in zm.items()})
        linien, zk = uebergaenge_kappen(linien, markierungen)
        zaehler.update(zk)
        print(f"  Markierungen (Stufe C): {zm}")
    if "--kurven" in sys.argv:
        strassen = strassen_lesen(argumente[0], geteilt, gabel_profile(roh), PlacementPlan(roh["strassen"] + roh["zufahrten"], geteilt))
        zaehler["strassen"] = len(strassen)
        print(f"  Straßen und Gleise geglättet (Kurven): {len(strassen)}")
    meta = schreiben(argumente[1], linien, flaechen, zaehler, argumente[0], markierungen, strassen, form if "--markierungen" in sys.argv else "linie")
    groesse = Path(argumente[1]).stat().st_size
    print(f"  Straßenraum: {meta['uebergaenge']} Übergänge (zebra {meta['zebra']}, ampel {meta['ampel']}, markiert "
          f"{meta['markiert']}, davon aus Punkten errechnet {meta['errechnet']}), {meta['inseln']} Inseln, "
          f"{meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, {time.time() - anfang:.0f} s")


if __name__ == "__main__":
    main()
