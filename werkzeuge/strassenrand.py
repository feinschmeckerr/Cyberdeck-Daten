"""Straßenrand für die Karte (W12 „Verkehrszeichen“): Halte- und Parkverbote und Ladezonen je Straßenseite aus den
OSM-Angaben `parking:*`, dazu eingetragene Verkehrszeichen, Stopp- und Vorfahrtstellen und Zebrastreifen als Punkte –
Datei `strassenrand.mbtiles` im Länderpaket (neben gebaeude.mbtiles und strassenraum.mbtiles). Die App zeichnet daraus
ab Zoom 16 farbige Linien am Bordstein (rot Halten verboten, orange Parken verboten, blau Ladezone, gestrichelt
zeitweise) und die Schilder als Symbole; Antippen zeigt Regel und Zeiten.

    python3 werkzeuge/strassenrand.py <rohdaten.osm.pbf> <strassenrand.mbtiles>

Ebenen (nur Zoom 16; MapLibre dehnt die Kachel bis Zoom 22, 0,15 m je Einheit):
  rand     Linien parallel zur Straße, um die halbe Fahrbahnbreite (wie das Fahrbahnband der Stufe C: Fahrstreifen ×
           3,25 m, sonst die Klassenbreite, dazu 1,85 m je Radfahrstreifen) plus RAND_AUSSEN_M zur Seite versetzt; vor Kreuzungen gekürzt (halbe Breite
           der querenden Fahrbahn plus ECKE_M, mindestens RAND_KREUZUNG_MIN_M), in Kurven so geglättet wie die Straßen der
           Stufe C (deckungsgleich)
      kind   „halten“ (no_stopping, Zeichen 283), „parken“ (no_parking, 286), „laden“ (loading_only, Ladezone)
      zeit   1: gilt nur zu den Zeiten in `z` (gestrichelt); fehlt: immer
      z      Zeiten im Format von opening_hours („Mo-Fr 07:00-17:00“), nur mit zeit
      sonst  Art zu den übrigen Zeiten (z. B. „laden“ bei „no_stopping @ (…); loading_only“)
      mehr   weitere zeitweise Regeln derselben Seite, „kind@zeiten|kind@zeiten“
      grund  parking:<Seite>:restriction:reason (bus_stop, junction, narrow …)
      frei   ausgenommene Fahrzeuge (parking:<Seite>:restriction:<Fahrzeug>=none), mit Komma
      seite  „links“/„rechts“ in Richtung des OSM-Wegs; name: Straßenname; osm: Weg-Kennung
  zeichen  Punkte
      z      Zeichennummer der StVO: 283, 286, 290.1, 290.2, 206 (Stopp), 205 (Vorfahrt gewähren), 350 (Zebrastreifen),
             220, 267, 250, 260, 237, 239, 240, 241, 244.1, 325.1, 314, 315
      zs     Zusatzzeichen bzw. Lage („10“ Anfang, „20“ Ende, „30“ Mitte, „1020-30“ …), mit Komma
      herkunft  „schild“ (traffic_sign), „stopp“/„vorfahrt“ (highway=stop/give_way), „zebra“ (crossing=zebra)
      Stopp, Vorfahrt und Zebrastreifen liegen in OSM auf der Fahrbahnmitte: sie stehen hier am rechten Fahrbahnrand
      (in Fahrtrichtung, wo `direction` sie nennt oder der Knoten ein Wegende ist), sonst auf dem Knoten.

Nicht gezeigt (Befund der Vorschau 10.12.2026): Bewohnerparken (`no_parking @ …; none @ residents`) – sonst wäre fast
jede Straße im Kiez orange gestrichelt; Gebühren, Höchstparkdauer und Parkzonen; Wege in Tunneln.

metadata: fassung 1, json (vector_layers), Zähler. Quelle: OpenStreetMap (ODbL). Nur pyosmium (osmium ≥ 4). Ältere Apps
übergehen die Datei.
"""

import gzip
import json
import math
import re
import sqlite3
import sys
import time
from pathlib import Path

from strassenraum import (gabel_profile, gabel_versatz, sammeln, placement_lage, placement_versetzen, PlacementPlan, BOGEN_MAX_M, EXTENT, KLASSE_M, PUFFER, band_m, ebene, global_, glaetten, kachel_xy,
                          laengen, linie_befehle, lokal, meter_je_grad, stueck, versetzen, varint, zickzack, zuschneiden)

FASSUNG = 1
ZOOM = 16
RAND_AUSSEN_M = 0.6          # Linie knapp neben dem Fahrbahnband (Bordstein), nicht auf ihm
ECKE_M = 3.0                 # Eckausrundung: so weit über den Rand der querenden Fahrbahn hinaus endet die Linie
RAND_KREUZUNG_MIN_M = 5.0    # § 12 StVO: 5 m vor und hinter Kreuzungen ohnehin kein Parken
RAND_MIN_M = 2.0             # kürzere Reste fallen weg
RAND_IM_BAND_M = 0.5         # D1c (F295): so tief im Band einer anderen Fahrbahn gilt der Rand als „in der Einmündung“
RAND_PROBE_M = 1.0           # Abstand der Proben entlang der Randlinie
RAND_REST_M = 6.0            # kürzere Reste einer gekappten Randlinie fallen weg (Stummel zwischen Einmündung und Knoten)
SCHILD_AUSSEN_M = 1.8        # Abstand der Schilder vom Fahrbahnrand
AUTOSTRASSEN = set(KLASSE_M) - {"service"}
ARTEN = {"no_stopping": "halten", "no_parking": "parken", "loading_only": "laden",
         # altes Schema parking:lane:<Seite> / parking:condition:<Seite>
         "no_standing": "halten", "fire_lane": "halten", "loading": "laden"}
RANG = {"halten": 3, "parken": 2, "laden": 1}
BEWOHNER = re.compile(r"resident|permit|anwohner|bewohner", re.I)
TAGE = r"(?:Mo|Tu|We|Th|Fr|Sa|Su|PH|SH)"
FAHRZEUGE = {"bus": "Bus", "taxi": "Taxi", "hgv": "Lkw", "motorcar": "Pkw", "emergency": "Einsatzfahrzeuge",
             "tourist_bus": "Reisebus", "motorcycle": "Krad", "disabled": "Schwerbehinderte"}
# Verkehrszeichen, die die Karte zeigt (die App hat für jedes ein Bild); alles andere bleibt draußen
ZEICHEN = ["283", "286", "290.1", "290.2", "206", "205", "350", "220", "267", "250", "260", "237", "239", "240", "241",
           "244.1", "325.1", "314", "315"]
STVO_RANG = {"206": 9, "205": 8, "283": 7, "286": 6, "290.1": 5, "290.2": 5, "350": 4}


# ---------- Regeln einer Straßenseite ----------

def zeiten_normal(text):
    """„(Mo-Fr 09:00-20:00, Sa 09:00-18:00)“ → „Mo-Fr 09:00-20:00; Sa 09:00-18:00“ (opening_hours, ohne Klammern)."""
    t = text.strip()
    if t.startswith("(") and t.endswith(")"):
        t = t[1:-1].strip()
    t = re.sub(r",\s*(?=" + TAGE + r"\b)", "; ", t)
    t = re.sub(r";\s*PH\s+off\s*$", "", t)
    return re.sub(r"\s+", " ", t).strip(" ;")


def teile_bedingt(wert):
    """„no_stopping @ (Mo-Fr 07:00-09:00); loading_only @ (…); none“ → [(wert, bedingung oder None)] (Teile mit ;
    außerhalb von Klammern)."""
    teile, tiefe, aktuell = [], 0, ""
    for zeichen in wert:
        if zeichen == "(":
            tiefe += 1
        elif zeichen == ")":
            tiefe = max(0, tiefe - 1)
        if zeichen == ";" and tiefe == 0:
            teile.append(aktuell)
            aktuell = ""
        else:
            aktuell += zeichen
    teile.append(aktuell)
    aus = []
    for teil in teile:
        teil = teil.strip()
        if not teil:
            continue
        if "@" in teil:
            w, b = teil.split("@", 1)
            aus.append((w.strip(), b.strip()))
        else:
            aus.append((teil, None))
    return aus


def regel(tags, seite):
    """Regel einer Straßenseite („left“/„right“) → dict oder None. tags: dict-artig mit .get."""
    def wert(*endungen):
        for s in (seite, "both"):
            for e in endungen:
                v = tags.get(f"parking:{s}{e}")
                if v:
                    return v.strip()
        return None

    dauer = ARTEN.get(wert(":restriction") or "")
    if dauer is None:
        # altes Schema
        dauer = ARTEN.get(wert(":condition") or "") or ARTEN.get(tags.get(f"parking:lane:{seite}") or "") \
            or ARTEN.get(tags.get("parking:lane:both") or "") or ARTEN.get(tags.get(f"parking:condition:{seite}") or "") \
            or ARTEN.get(tags.get("parking:condition:both") or "")
    bedingt, sonst = [], None
    roh = wert(":restriction:conditional")
    if roh:
        teile = teile_bedingt(roh)
        # Bewohnerparken: „no_parking @ (…); none @ residents“ – die Zeiten gelten nur für Fremde, nicht zeigen
        bewohner = any(w in ("none", "no") and b and BEWOHNER.search(b) for w, b in teile)
        for w, b in teile:
            art = ARTEN.get(w)
            if art is None or bewohner:
                continue
            if b is None:
                sonst = art
                continue
            if BEWOHNER.search(b):
                continue
            z = zeiten_normal(b)
            if z and re.search(r"\d", z):
                bedingt.append((art, z))
    # „no_stopping @ (Mo-Fr 07:00-17:00); loading_only“: die zeitweise Regel ist die Linie (rot gestrichelt), die Ladezone
    # gilt sonst; ohne zeitweise Regel gilt das Unbedingte immer
    if dauer is None and sonst is not None and not bedingt:
        dauer, sonst = sonst, None
    if dauer is None and not bedingt:
        return None
    if dauer is not None:
        kind, zeit, z = dauer, False, None
        mehr = bedingt
    else:
        bedingt.sort(key=lambda r: -RANG[r[0]])
        kind, z = bedingt[0]
        zeit, mehr = True, bedingt[1:]
    aus = {"kind": kind}
    if zeit:
        aus["zeit"] = 1
        aus["z"] = z
    if sonst and sonst != kind:
        aus["sonst"] = sonst
    if mehr:
        aus["mehr"] = "|".join(f"{a}@{b}" for a, b in mehr)[:300]
    grund = wert(":restriction:reason")
    if grund:
        aus["grund"] = grund[:40]
    frei = [FAHRZEUGE[f] for f in FAHRZEUGE if wert(f":restriction:{f}") == "none"]
    if frei:
        aus["frei"] = ", ".join(frei)
    return aus


# ---------- Verkehrszeichen ----------

def zeichen_lesen(wert):
    """„DE:283-10,1020-30;DE:286“ → [(„283“, [„10“, „1020-30“]), („286“, [])] – nur Zeichen aus ZEICHEN."""
    aus = []
    for gruppe in re.split(r";", wert or ""):
        gruppe = gruppe.strip()
        if not gruppe:
            continue
        gruppe = re.sub(r"^DE:", "", gruppe)
        stuecke = [s.strip().replace("DE:", "") for s in gruppe.split(",") if s.strip()]
        if not stuecke:
            continue
        haupt, zusatz = stuecke[0], stuecke[1:]
        m = re.match(r"^(\d{3}(?:\.\d)?)(?:-(\d{2}))?$", haupt)
        if not m or m.group(1) not in ZEICHEN:
            continue
        lage = [m.group(2)] if m.group(2) else []
        aus.append((m.group(1), lage + [z for z in zusatz if re.match(r"^\d{4}(-\d{2})?$", z)]))
    return aus


# ---------- Lesen ----------

def auf_bruecke(tags):
    """F295: Auf Brücken zeichnet der Straßenraum kein Fahrbahnband (strassenraum.unterirdisch) – der Halteverbotsrand dort bekommt das
    Merkmal `bruecke`=1 (er wird nicht gelöscht: das Halteverbot gilt). Ohne Band darunter gibt es nichts, woran sich der Rand messen
    ließe: die Prüfung nimmt `bruecke`-Ränder aus („ohne Band“ und „neben der Fahrbahn“ waren zu einem Drittel Brücken)."""
    return tags.get("bridge") not in (None, "no") and tags.get("tunnel") in (None, "no")


class Baender:
    """D1c (F295): die Bänder aller Fahrbahnen als Gitter. Eine Randlinie endet, wo sie im Band einer anderen Fahrbahn liegt – an
    Einmündungen mit weitem Bogen und an spitz einmündenden Straßen lief sie sonst schräg über die Einmündung (der feste Abstand vom
    Knoten reicht dort nicht). Wege mit placement und Gabeläste fehlen im Gitter: ihr Band liegt nicht auf dem Weg."""
    ZELLE_M = 40.0

    def __init__(self, wege, ausser=()):
        self.zellen = {}
        self.my = self.mx = None
        for nr, (tags, refs, orte) in enumerate(wege):
            if tags.get("highway") not in AUTOSTRASSEN or placement_lage(tags) is not None or len(refs) < 2:
                continue
            if (refs[0], refs[1]) in ausser or (refs[-1], refs[-2]) in ausser:
                continue
            if self.mx is None:
                self.my, self.mx = meter_je_grad(orte[0][1])
            halb = band_m(tags) / 2
            schluessel = (refs[0], refs[-1], len(refs))
            for (lo0, la0), (lo1, la1) in zip(orte, orte[1:]):
                x0, y0, x1, y1 = lo0 * self.mx, la0 * self.my, lo1 * self.mx, la1 * self.my
                rand = halb + 1.0
                for cx in range(int(math.floor((min(x0, x1) - rand) / self.ZELLE_M)), int(math.floor((max(x0, x1) + rand) / self.ZELLE_M)) + 1):
                    for cy in range(int(math.floor((min(y0, y1) - rand) / self.ZELLE_M)), int(math.floor((max(y0, y1) + rand) / self.ZELLE_M)) + 1):
                        self.zellen.setdefault((cx, cy), []).append((x0, y0, x1, y1, halb, schluessel))

    def fremd(self, lon, lat, eigen, u):
        """Liegt der Punkt mindestens RAND_IM_BAND_M tief im Band einer Fahrbahn, die nicht der Weg `eigen` ist und mehr als 30° schräg zur
        Richtung u der Randlinie läuft? Gleichlaufende Fahrbahnen (getrennte Richtungen dicht nebeneinander) zählen nicht."""
        if self.mx is None:
            return False
        x, y = lon * self.mx, lat * self.my
        for x0, y0, x1, y1, halb, schluessel in self.zellen.get((int(math.floor(x / self.ZELLE_M)), int(math.floor(y / self.ZELLE_M))), ()):
            if schluessel == eigen:
                continue
            dx, dy = x1 - x0, y1 - y0
            l2 = dx * dx + dy * dy
            if l2 < 1e-4:
                continue
            t = ((x - x0) * dx + (y - y0) * dy) / l2
            ln = math.sqrt(l2)
            if 0.0 <= t <= 1.0 and abs((x - x0) * dy - (y - y0) * dx) / ln < halb - RAND_IM_BAND_M and abs(u[0] * dx + u[1] * dy) / ln < 0.87:
                return True
        return False

    def frei(self, linie, eigen):
        """Linie (Längen-/Breitengrad) → Stücke außerhalb fremder Bänder, Proben alle RAND_PROBE_M."""
        if self.mx is None or len(linie) < 2:
            return [linie]
        proben = []
        for (lo0, la0), (lo1, la1) in zip(linie, linie[1:]):
            lang = math.hypot((lo1 - lo0) * self.mx, (la1 - la0) * self.my)
            if lang < 1e-6:
                continue
            u = ((lo1 - lo0) * self.mx / lang, (la1 - la0) * self.my / lang)
            n = max(1, int(math.ceil(lang / RAND_PROBE_M)))
            for j in range(0 if not proben else 1, n + 1):
                proben.append((lo0 + (lo1 - lo0) * j / n, la0 + (la1 - la0) * j / n, u))
        stuecke, lauf = [], []
        gekappt = False
        for lo, la, u in proben:
            if self.fremd(lo, la, eigen, u):
                gekappt = True
                if len(lauf) >= 2:
                    stuecke.append(lauf)
                lauf = []
            else:
                lauf.append((lo, la))
        if len(lauf) >= 2:
            stuecke.append(lauf)
        if not gekappt:
            return [linie]                           # nichts gekappt: die Linie bleibt, wie sie war
        return stuecke


def lesen(pfad, geteilt=None):
    """OSM → (rand, punkte, zaehler). rand: [(merkmale, [(lon, lat), …])], punkte: [(merkmale, (lon, lat))]."""
    import osmium
    from strassenraum import geteilte_knoten

    grad, breiten = {}, {}       # Knoten → Grad im Netz ohne Zufahrten; Knoten → [(Weg, Bandbreite)]
    z = {"wege": 0, "seiten": 0, "linien": 0, "zu_kurz": 0, "bewohner": 0, "zeitweise": 0, "schilder": 0,
         "stopp": 0, "vorfahrt": 0, "zebra": 0, "versetzt": 0}

    bandbreite = band_m                  # dieselbe Breite wie das Fahrbahnband (mit Radfahrstreifen, F274)
    roh_ = sammeln(pfad)
    gabel = gabel_profile(roh_)           # Gabelungen (F275 neu): die Äste liegen dort, wo das Band liegt

    class Zaehler(osmium.SimpleHandler):
        def way(self, w):
            t = w.tags
            if t.get("highway") not in AUTOSTRASSEN or t.get("area") == "yes" or len(w.nodes) < 2:
                return
            b = bandbreite(t)
            for i, n in enumerate(w.nodes):
                grad[n.ref] = grad.get(n.ref, 0) + (1 if i in (0, len(w.nodes) - 1) else 2)
                breiten.setdefault(n.ref, []).append((w.id, b))

    Zaehler().apply_file(str(pfad), filters=[osmium.filter.KeyFilter("highway")])
    kreuzung = {k for k, g in grad.items() if g >= 3}
    breiten = {k: v for k, v in breiten.items() if k in kreuzung}
    del grad
    if geteilt is None:
        geteilt = geteilte_knoten(pfad)
    plan = PlacementPlan(roh_["strassen"] + roh_["zufahrten"], geteilt)
    baender = Baender(roh_["strassen"], {k for k in (gabel or {}) if isinstance(k, tuple) and len(k) == 2 and isinstance(k[0], int)})
    del roh_

    fest_knoten = set()
    knoten_punkte = {}           # Knoten-id → [(merkmale, lon, lat, richtung)] der Stopp-/Vorfahrt-/Zebra-/Schild-Punkte
    auf_weg = {}                 # Knoten-id → (Index, Lage des Wegs, Bandbreite) der Fahrbahn, auf der der Punkt liegt
    rand, punkte = [], []

    def vorlauf(ref, weg):
        andere = [b for w, b in breiten.get(ref, ()) if w != weg]
        return max(RAND_KREUZUNG_MIN_M, (max(andere) / 2 if andere else 0) + ECKE_M)

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            t = n.tags
            if not n.location.valid():
                return
            hw = t.get("highway")
            if hw in ("crossing", "traffic_signals", "stop"):
                fest_knoten.add(n.id)
            richtung = t.get("direction") or t.get("traffic_signals:direction")
            gefunden = []
            for schluessel, ri in (("traffic_sign", richtung), ("traffic_sign:forward", "forward"),
                                   ("traffic_sign:backward", "backward")):
                for nummer, zusatz in zeichen_lesen(t.get(schluessel)):
                    gefunden.append(({"z": nummer, "zs": ",".join(zusatz), "herkunft": "schild"}, ri))
            nummern = {g[0]["z"] for g in gefunden}
            if hw == "stop" and "206" not in nummern:
                gefunden.append(({"z": "206", "zs": "", "herkunft": "stopp"}, richtung))
            if hw == "give_way" and "205" not in nummern:
                gefunden.append(({"z": "205", "zs": "", "herkunft": "vorfahrt"}, richtung))
            zebra = t.get("crossing") == "zebra" or t.get("crossing_ref") == "zebra" \
                or "zebra" in (t.get("crossing:markings") or "")
            if hw == "crossing" and zebra and "350" not in nummern:
                gefunden.append(({"z": "350", "zs": "", "herkunft": "zebra"}, "forward"))
            if gefunden:
                knoten_punkte[n.id] = [(m, n.location.lon, n.location.lat, ri) for m, ri in gefunden]

        def way(self, w):
            t = w.tags
            hw = t.get("highway")
            if hw not in KLASSE_M or t.get("area") == "yes":
                return
            lage = [(p.ref, (p.lon, p.lat)) for p in w.nodes if p.location.valid()]
            if len(lage) < 2:
                return
            # Punkte auf dieser Fahrbahn: an den Rand rücken (der erste Weg gewinnt)
            if hw != "service":
                for i, (ref, _ort) in enumerate(lage):
                    if ref in knoten_punkte and ref not in auf_weg:
                        auf_weg[ref] = (i, lage, bandbreite(t))
            regeln = {s: regel(t, s) for s in ("left", "right")}
            if not any(regeln.values()):
                if any(BEWOHNER.search(t.get(f"parking:{s}:restriction:conditional") or "") for s in ("left", "right", "both")):
                    z["bewohner"] += 1
                return
            if t.get("tunnel") not in (None, "no") or t.get("covered") == "yes":
                return
            z["wege"] += 1
            xy, bezug = lokal([o for _, o in lage])
            fest = {i for i, (r, _) in enumerate(lage) if r in geteilt or r in fest_knoten}
            xy, abbild = glaetten(xy, fest, BOGEN_MAX_M["strasse"])
            refs = [None] * len(xy)
            for alt_i, neu_i in abbild.items():
                refs[neu_i] = lage[alt_i][0]
            e_pl = plan.fuer([r for r, _ in lage])   # F293: das Band liegt nicht mittig auf dem Weg
            if e_pl is None and placement_lage(t) is not None:
                e_pl = PlacementPlan.einzeln(placement_lage(t), lage[0][0] in geteilt, lage[-1][0] in geteilt, laengen(xy)[-1])
            if e_pl is not None:
                xy, refs = placement_versetzen(xy, refs, bezug, e_pl)
            if gabel and len(lage) >= 2:          # F275 neu: Gabelast dort, wo das Band liegt
                e0, e1 = gabel.get((lage[0][0], lage[1][0])), gabel.get((lage[-1][0], lage[-2][0]))
                e0, e1 = (e0 if e0 and e0["anfang"] else None), (e1 if e1 and not e1["anfang"] else None)
                if e0 or e1:
                    xy, refs, _ = gabel_versatz(xy, refs, None, e0, e1)
            s = laengen(xy)
            if s[-1] < RAND_MIN_M:
                return
            # vor Kreuzungen kürzen
            frei, alt = [], 0.0
            for i, ref in enumerate(refs):
                if ref is not None and ref in kreuzung:
                    r = vorlauf(ref, w.id)
                    if s[i] - r > alt:
                        frei.append((alt, s[i] - r))
                    alt = max(alt, s[i] + r)
            if s[-1] > alt:
                frei.append((alt, s[-1]))
            versatz = bandbreite(t) / 2 + RAND_AUSSEN_M
            bruecke = auf_bruecke(t)
            name = t.get("name") or t.get("ref") or ""
            for seite, r in regeln.items():
                if not r:
                    continue
                z["seiten"] += 1
                if r.get("zeit"):
                    z["zeitweise"] += 1
                d = versatz if seite == "right" else -versatz
                for von, bis in frei:
                    if bis - von < RAND_MIN_M:
                        z["zu_kurz"] += 1
                        continue
                    teil = stueck(xy, s, von, bis)
                    if len(teil) < 2:
                        continue
                    m = dict(r)
                    m["seite"] = "rechts" if seite == "right" else "links"
                    if name:
                        m["name"] = name[:60]
                    m["osm"] = str(w.id)
                    if bruecke:
                        m["bruecke"] = 1
                        z["bruecke"] = z.get("bruecke", 0) + 1
                    ganz = global_(versetzen(teil, d), bezug)
                    stuecke = baender.frei(ganz, (lage[0][0], lage[-1][0], len(lage)))
                    gekappt = len(stuecke) != 1 or stuecke[0] is not ganz
                    if gekappt:
                        z["im_fremden_band_gekappt"] = z.get("im_fremden_band_gekappt", 0) + 1
                    for st in stuecke:
                        my_, mx_ = meter_je_grad(st[0][1])
                        if sum(math.hypot((q1[0] - q0[0]) * mx_, (q1[1] - q0[1]) * my_) for q0, q1 in zip(st, st[1:])) < (RAND_REST_M if gekappt else RAND_MIN_M):
                            z["zu_kurz"] += 1
                            continue
                        rand.append((dict(m), st))
                        z["linien"] += 1

    Leser().apply_file(str(pfad), locations=True,
                       filters=[osmium.filter.KeyFilter("highway", "traffic_sign", "traffic_sign:forward",
                                                        "traffic_sign:backward", "crossing")])

    # Punkte: auf einer Fahrbahn an den rechten Rand (in Fahrtrichtung), sonst wo sie stehen
    for ref, eintraege in knoten_punkte.items():
        for m, lon, lat, ri in eintraege:
            ort = (lon, lat)
            if ref in auf_weg:
                i, lage, b = auf_weg[ref]
                vor = None
                if ri in ("forward", "backward"):
                    vor = ri == "forward"
                elif i == len(lage) - 1:
                    vor = True        # Wegende: man fährt auf den Knoten zu
                elif i == 0:
                    vor = False
                if vor is not None:
                    a = lage[i - 1][1] if i > 0 else lage[i][1]
                    c = lage[i + 1][1] if i + 1 < len(lage) else lage[i][1]
                    my, mx = meter_je_grad(lat)
                    dx, dy = (c[0] - a[0]) * mx, (c[1] - a[1]) * my
                    n = math.hypot(dx, dy)
                    if n > 0.1:
                        ux, uy = dx / n, dy / n
                        if not vor:
                            ux, uy = -ux, -uy
                        # rechts der Fahrtrichtung, ein Stück vor dem Knoten (das Schild steht vor der Haltlinie)
                        weg = b / 2 + SCHILD_AUSSEN_M
                        zurueck = 0.0 if m["herkunft"] == "zebra" else 1.5
                        ort = (lon + (uy * weg - ux * zurueck) / mx, lat + (-ux * weg - uy * zurueck) / my)
                        z["versetzt"] += 1
            z[{"schild": "schilder", "stopp": "stopp", "vorfahrt": "vorfahrt", "zebra": "zebra"}[m["herkunft"]]] += 1
            punkte.append(({k: v for k, v in m.items() if v != ""}, ort))
    return rand, punkte, z


# ---------- Vektorkacheln ----------

def punkt_befehle(p):
    return varint(9) + varint(zickzack(p[0])) + varint(zickzack(p[1]))


def kacheln_bauen(rand, punkte, zoom=ZOOM):
    """→ {(x, y): Kachelbytes} (unkomprimiert)."""
    sammlung = {}
    for merkmale, linie in rand:
        kxy = [kachel_xy(lon, lat, zoom) for lon, lat in linie]
        xs, ys = [p[0] for p in kxy], [p[1] for p in kxy]
        rand_k = PUFFER / EXTENT
        for x in range(math.floor(min(xs) - rand_k), math.floor(max(xs) + rand_k) + 1):
            for y in range(math.floor(min(ys) - rand_k), math.floor(max(ys) + rand_k) + 1):
                for teil in zuschneiden([((kx - x) * EXTENT, (ky - y) * EXTENT) for kx, ky in kxy], PUFFER):
                    befehle = linie_befehle(teil)
                    if befehle:
                        sammlung.setdefault((x, y), {"r": [], "z": []})["r"].append((2, befehle, merkmale))
    for merkmale, (lon, lat) in punkte:
        kx, ky = kachel_xy(lon, lat, zoom)
        x, y = math.floor(kx), math.floor(ky)
        p = (round((kx - x) * EXTENT), round((ky - y) * EXTENT))
        sammlung.setdefault((x, y), {"r": [], "z": []})["z"].append((1, punkt_befehle(p), merkmale))
    ergebnis = {}
    for ort, inhalt in sammlung.items():
        daten = b""
        if inhalt["r"]:
            daten += ebene("rand", inhalt["r"])
        if inhalt["z"]:
            daten += ebene("zeichen", sorted(inhalt["z"], key=lambda o: -STVO_RANG.get(o[2]["z"], 0)))
        ergebnis[ort] = daten
    return ergebnis


def schreiben(ziel, rand, punkte, zaehler, quelle):
    ziel = Path(ziel)
    if ziel.exists():
        ziel.unlink()
    db = sqlite3.connect(ziel)
    db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    anzahl = 0
    for (x, y), daten in sorted(kacheln_bauen(rand, punkte).items()):
        db.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (ZOOM, x, (1 << ZOOM) - 1 - y, gzip.compress(daten, 9, mtime=0)))
        anzahl += 1
    alle = [p for _m, linie in rand for p in linie] + [p for _m, p in punkte]
    if alle:
        west, ost = min(p[0] for p in alle) - 0.002, max(p[0] for p in alle) + 0.002
        sued, nord = min(p[1] for p in alle) - 0.002, max(p[1] for p in alle) + 0.002
    else:
        west, sued, ost, nord = 0, 0, 0, 0
    vektor = {"vector_layers": [
        {"id": "rand", "minzoom": ZOOM, "maxzoom": ZOOM, "fields": {
            "kind": "String", "zeit": "Number", "z": "String", "sonst": "String", "mehr": "String", "grund": "String",
            "frei": "String", "seite": "String", "name": "String", "osm": "String", "bruecke": "Number"}},
        {"id": "zeichen", "minzoom": ZOOM, "maxzoom": ZOOM, "fields": {"z": "String", "zs": "String", "herkunft": "String"}}]}
    je_art = {k: sum(1 for m, _l in rand if m["kind"] == k) for k in RANG}
    meta = {"name": "Navoq Straßenrand", "format": "pbf", "minzoom": str(ZOOM), "maxzoom": str(ZOOM),
            "bounds": f"{west:.5f},{sued:.5f},{ost:.5f},{nord:.5f}", "attribution": "© OpenStreetMap-Mitwirkende (ODbL)",
            "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "quelle": Path(quelle).name, "fassung": str(FASSUNG),
            "kennung": "rand: kind halten|parken|laden, zeit 1 = zeitweise (z); zeichen: z = Nummer der StVO",
            "rand": str(len(rand)), "halten": str(je_art["halten"]), "parken": str(je_art["parken"]),
            "laden": str(je_art["laden"]), "zeichen": str(len(punkte)), "kacheln": str(anzahl), "json": json.dumps(vektor),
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
    rand, punkte, zaehler = lesen(argumente[0])
    meta = schreiben(argumente[1], rand, punkte, zaehler, argumente[0])
    groesse = Path(argumente[1]).stat().st_size
    print(f"  Straßenrand: {meta['rand']} Linien (halten {meta['halten']}, parken {meta['parken']}, laden {meta['laden']}), "
          f"{meta['zeichen']} Zeichen, {meta['kacheln']} Kacheln, {groesse / 1e6:.1f} MB, {time.time() - anfang:.0f} s")
    print(f"  Zähler: {zaehler}")


if __name__ == "__main__":
    main()
