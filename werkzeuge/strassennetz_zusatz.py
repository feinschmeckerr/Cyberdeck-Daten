"""Zusatz zum Straßennetz für die Navigation (Paket N, 15.12.2026): ergänzt ein fertiges Netz von
strassennetz-erzeugen.py (Cyberdeck, tools/erzeugen) um Angaben aus denselben OSM-Rohdaten – Durchfahrtshöhe (W112),
Notfall-Zufahrten, Poller und Schranken (W114), Tempolimit nach Uhrzeit (W116) und Beleuchtung (W118). Läuft im
Datenlauf direkt nach dem Straßennetz (daten-lauf.sh), wie bahnhof.py nach den Merkmalen.

    python3 werkzeuge/strassennetz_zusatz.py <rohdaten.osm.pbf> <ordner strassennetz>

Neue Dateien (je Kante eine Zahl wie die übrigen kanten_*; ältere Apps übergehen sie, die App erkennt ihr Fehlen):
    kanten_hoehe.u2         Durchfahrtshöhe in cm (maxheight, maxheight:physical, am Weg oder an einem Punkt der Kante;
                            die kleinere gilt). 0 = keine Angabe (auch „default“, „none“), HOEHE_UNTER_UEBLICH =
                            „below_default“ (niedriger als üblich, Wert unbekannt – die App rät nicht).
    kanten_licht.u1         0 keine Angabe, 1 beleuchtet (lit=yes, 24/7, automatic …), 2 unbeleuchtet (lit=no, disused)
    kanten_notfall.u1       Bits: NOTFALL_FREI Weg für Einsatzfahrzeuge frei (emergency=yes/designated/…,
                            access/motor_vehicle=emergency, service=emergency_access), NOTFALL_ZUFAHRT Feuerwehrzufahrt
                            (service=emergency_access), NOTFALL_SPERRE Sperre auf der Kante mit Notfall-Freigabe
    kanten_limit_bedingt.u2 Nummer der Bedingung in limit_bedingt.json (1 = erste), 0 = keine (maxspeed:conditional,
                            z. B. „30 @ (22:00-06:00)“ – ausgewertet in der App zur Uhrzeit)
    limit_bedingt.json      die Texte der Bedingungen, wie in OSM (ohne Änderung)
    sperren.i4              je Zeile Breite, Länge (Grad × 1e7) und Art (Bits SPERRE_*) – Poller und Schranken auf Wegen
                            des Netzes, für die Karte im Dienst

Geändert werden (abwärtsverträglich, ältere Apps lesen dasselbe Format):
    kanten_flags.u1         Fahrbahnen mit Notfall-Freigabe, die für Autos zu sind, bekommen EINSATZ_VOR|EINSATZ_RUECK
                            (wie Busstraßen und emergency=yes im Erzeuger; dort fehlten service=emergency_access und
                            access=emergency)
    kanten_tempo.u1         für diese Kanten das Tempo des Einsatzes (Klasse, höchstens EINSATZ_KMH), wenn es 0 war
    kanten_sperre.u1        Poller mit Notfall-Freigabe (access=emergency) wie eine Schranke (1)
    info.json               Feld „zusatz“ (Fassung und Zahlen)

Zuordnung: Die Kanten liegen als Stücke der OSM-Wege im Netz (ref_lat/ref_lon in Wegrichtung). Ein Weg trifft eine
Kante über ihr erstes Teilstück (zwei aufeinanderfolgende Wegpunkte, gleiche Koordinate) – derselbe Rohdatenstand wie
beim Erzeugen vorausgesetzt. Punkte (Sperren, maxheight am Knoten) treffen eine Kante, wenn sie auf einem ihrer
Zwischenpunkte liegen, an einem Knoten des Netzes nur, wenn dort genau zwei Kanten hängen (wie kanten_sperre).
Ein zweiter Lauf auf demselben Netz ändert nichts mehr.
"""

import json
import re
import sys
import time
from pathlib import Path

import numpy as np

FASSUNG = 1
# kanten_flags (wie strassennetz-erzeugen.py)
AUTO_VOR, AUTO_RUECK, EINSATZ_VOR, EINSATZ_RUECK = 1, 2, 32, 64
EINSATZ_KMH = 30
# Klassen mit Fahrbahn (motorway … road, busway) – nur dort gilt eine Notfall-Freigabe fürs Routing
KLASSEN_TEMPO = {0: 115, 1: 60, 2: 90, 3: 50, 4: 55, 5: 40, 6: 50, 7: 40, 8: 45, 9: 35, 10: 40, 11: 30, 12: 7, 13: 15,
                 14: 30, 22: 30}
JA = {"yes", "designated", "permissive", "official"}
NOTFALL_FREI, NOTFALL_ZUFAHRT, NOTFALL_SPERRE = 1, 2, 4
HOEHE_UNTER_UEBLICH = 65535
LICHT_JA, LICHT_NEIN = 1, 2
LICHT_JA_WERTE = {"yes", "24/7", "automatic", "limited", "interval", "dusk-dawn", "sunset-sunrise", "1", "partially"}
LICHT_NEIN_WERTE = {"no", "disused", "broken"}
# sperren.i4, Spalte Art
SPERRE_POLLER, SPERRE_SCHRANKE, SPERRE_NOTFALL_FREI, SPERRE_BEWEGLICH = 1, 2, 4, 8
SCHRANKEN = {"lift_gate", "gate", "swing_gate", "sliding_gate", "chain", "bus_trap", "barrier_board", "rope"}
POLLER = {"bollard", "block", "jersey_barrier", "planter", "log", "cycle_barrier", "motorcycle_barrier", "kerb_barrier"}
BEWEGLICH = {"removable", "foldable", "rising", "rising_bollard", "flexible"}
# kanten_sperre.u1
KANTE_SCHRANKE, KANTE_POLLER = 1, 2


def hoehe_cm(text):
    """maxheight → cm; 0 = keine Angabe (auch „default“/„none“), HOEHE_UNTER_UEBLICH für „below_default“.
    Versteht „3.5“, „3,5 m“, „3.5m“, „11'6\"“; Unlesbares ist 0 (nicht raten)."""
    if not text:
        return 0
    t = text.strip().lower()
    if t == "below_default":
        return HOEHE_UNTER_UEBLICH
    fuss = re.fullmatch(r"(\d+)\s*'\s*(?:(\d+(?:\.\d+)?)\s*\")?", t)
    if fuss:
        meter = int(fuss.group(1)) * 0.3048 + float(fuss.group(2) or 0) * 0.0254
    else:
        zahl = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(m)?", t)
        if not zahl:
            return 0
        meter = float(zahl.group(1).replace(",", "."))
    cm = int(meter * 100 + 1e-6)  # abrunden: 2,05 m bleiben 205 cm, nie mehr
    return cm if 50 <= cm < HOEHE_UNTER_UEBLICH else 0


def hoehe_aus_tags(tags):
    """kleinere von maxheight und maxheight:physical (cm), 0 ohne lesbare Angabe"""
    werte = [hoehe_cm(tags.get(k)) for k in ("maxheight", "maxheight:physical")]
    echte = [w for w in werte if 0 < w < HOEHE_UNTER_UEBLICH]
    if echte:
        return min(echte)
    return HOEHE_UNTER_UEBLICH if HOEHE_UNTER_UEBLICH in werte else 0


def licht(tags):
    wert = (tags.get("lit") or "").strip().lower()
    return LICHT_JA if wert in LICHT_JA_WERTE else LICHT_NEIN if wert in LICHT_NEIN_WERTE else 0


def notfall_weg(tags):
    """Bits NOTFALL_FREI/NOTFALL_ZUFAHRT eines Wegs"""
    bits = 0
    zufahrt = tags.get("service") == "emergency_access"
    if zufahrt:
        bits |= NOTFALL_ZUFAHRT | NOTFALL_FREI
    if tags.get("emergency", "") in JA or "emergency" in (tags.get("access"), tags.get("motor_vehicle"),
                                                           tags.get("vehicle"), tags.get("motorcar")):
        bits |= NOTFALL_FREI
    if tags.get("emergency", "") == "no":
        bits &= ~NOTFALL_FREI
    return bits


def sperre_punkt(tags):
    """Art (Bits SPERRE_*) eines Knotens mit barrier=* oder 0 – nur Poller und Schranken, für Kfz frei ist keine Sperre"""
    art = tags.get("barrier", "")
    if art in POLLER:
        wert = SPERRE_POLLER
    elif art in SCHRANKEN:
        wert = SPERRE_SCHRANKE
    else:
        return 0
    kfz = tags.get("motor_vehicle") or tags.get("motorcar") or tags.get("vehicle") or tags.get("access") or ""
    if kfz in JA:
        return 0
    if tags.get("emergency", "") in JA or "emergency" in (tags.get("access"), tags.get("motor_vehicle")):
        wert |= SPERRE_NOTFALL_FREI
    if tags.get("bollard", "") in BEWEGLICH:
        wert |= SPERRE_BEWEGLICH
    return wert


def schluessel(lat_a, lon_a, lat_b, lon_b):
    """64-Bit-Schlüssel eines Teilstücks (numpy, int64) – Gleichheit wird danach genau geprüft"""
    a = np.asarray(lat_a, np.int64) * 0x9E3779B1 + np.asarray(lon_a, np.int64)
    b = np.asarray(lat_b, np.int64) * 0x85EBCA77 + np.asarray(lon_b, np.int64)
    return a * 0x27D4EB2F ^ b


class Netz:
    """Die Spalten, die der Zusatz braucht, und die Zuordnung Teilstück → Kante bzw. Punkt → Kanten."""

    def __init__(self, ordner):
        self.ordner = Path(ordner)
        lies = lambda name, typ: np.fromfile(self.ordner / name, dtype=typ)  # noqa: E731
        self.ref_lat, self.ref_lon = lies("ref_lat.i4", np.int32), lies("ref_lon.i4", np.int32)
        self.ref_i, self.ref_j = lies("kanten_ref_i.i4", np.int32), lies("kanten_ref_j.i4", np.int32)
        self.von, self.nach = lies("kanten_von.i4", np.int32), lies("kanten_nach.i4", np.int32)
        self.klasse = lies("kanten_klasse.u1", np.uint8)
        self.flags = lies("kanten_flags.u1", np.uint8)
        self.tempo = lies("kanten_tempo.u1", np.uint8)
        sperre = self.ordner / "kanten_sperre.u1"
        self.sperre = lies("kanten_sperre.u1", np.uint8) if sperre.is_file() else None
        self.kanten = len(self.ref_i)
        knoten = int(max(self.von.max(initial=-1), self.nach.max(initial=-1))) + 1
        self.grad = np.bincount(self.von, minlength=knoten) + np.bincount(self.nach, minlength=knoten)
        i = self.ref_i.astype(np.int64)
        s = schluessel(self.ref_lat[i], self.ref_lon[i], self.ref_lat[i + 1], self.ref_lon[i + 1])
        self.reihe = np.argsort(s, kind="stable")
        self.sortiert = s[self.reihe]
        # Punkte: Schlüssel je Wegpunkt mit seiner Kante (Zwischenpunkte) bzw. Kanten (Enden an Knoten mit Grad 2)
        punkt_kante, punkt_ref = [], []
        laenge = (self.ref_j - self.ref_i).astype(np.int64)
        zwischen = np.repeat(np.arange(self.kanten), np.maximum(laenge - 1, 0))
        if len(zwischen):
            versatz = np.arange(len(zwischen)) - np.repeat(np.cumsum(np.maximum(laenge - 1, 0)) - np.maximum(laenge - 1, 0),
                                                           np.maximum(laenge - 1, 0))
            punkt_ref.append(self.ref_i[zwischen].astype(np.int64) + 1 + versatz)
            punkt_kante.append(zwischen)
        for ende, knoten_der in ((self.ref_i, self.von), (self.ref_j, self.nach)):
            zwei = np.nonzero(self.grad[knoten_der] == 2)[0]
            punkt_ref.append(ende[zwei].astype(np.int64))
            punkt_kante.append(zwei)
        r = np.concatenate(punkt_ref) if punkt_ref else np.zeros(0, np.int64)
        k = np.concatenate(punkt_kante) if punkt_kante else np.zeros(0, np.int64)
        ps = self.ref_lat[r].astype(np.int64) << 32 | (self.ref_lon[r].astype(np.int64) & 0xFFFFFFFF)
        ordnung = np.argsort(ps, kind="stable")
        self.punkt_schl, self.punkt_kante = ps[ordnung], k[ordnung]

    def kanten_der_stuecke(self, lat_a, lon_a, lat_b, lon_b):
        """Kante je Teilstück (−1: keine) – in Wegrichtung oder umgekehrt"""
        ergebnis = np.full(len(lat_a), -1, np.int64)
        for a, b, c, d in ((lat_a, lon_a, lat_b, lon_b), (lat_b, lon_b, lat_a, lon_a)):
            s = schluessel(a, b, c, d)
            pos = np.searchsorted(self.sortiert, s)
            pos = np.minimum(pos, max(len(self.sortiert) - 1, 0))
            if not len(self.sortiert):
                return ergebnis
            k = self.reihe[pos]
            i = self.ref_i[k].astype(np.int64)
            gleich = (self.sortiert[pos] == s) & (self.ref_lat[i] == a) & (self.ref_lon[i] == b) \
                & (self.ref_lat[i + 1] == c) & (self.ref_lon[i + 1] == d) & (ergebnis < 0)
            ergebnis[gleich] = k[gleich]
        return ergebnis

    def kanten_am_punkt(self, lat, lon):
        """alle Kanten, auf denen der Punkt liegt (Zwischenpunkt; Knoten nur mit Grad 2)"""
        s = (int(lat) << 32) | (int(lon) & 0xFFFFFFFF)
        a = np.searchsorted(self.punkt_schl, s, side="left")
        b = np.searchsorted(self.punkt_schl, s, side="right")
        return self.punkt_kante[a:b]


def osm_lesen(pbf):
    """Wege und Punkte mit den Angaben des Zusatzes: (Wege [(lat[], lon[], hoehe, licht, notfall, bedingung)],
    Punkte [(lat, lon, hoehe, sperre)]) – Koordinaten Grad × 1e7 wie im Netz"""
    import osmium

    wege, punkte = [], []

    class Leser(osmium.SimpleHandler):
        def way(self, w):
            t = w.tags
            if not t.get("highway"):
                return
            h, li, nf = hoehe_aus_tags(t), licht(t), notfall_weg(t)
            bed = (t.get("maxspeed:conditional") or "").strip()
            if not (h or li or nf or bed):
                return
            lat, lon = [], []
            for n in w.nodes:
                if not n.location.valid():
                    return
                lat.append(n.location.y)
                lon.append(n.location.x)
            if len(lat) >= 2:
                wege.append((lat, lon, h, li, nf, bed))

        def node(self, n):
            t = n.tags
            h = hoehe_aus_tags(t) if "maxheight" in t or "maxheight:physical" in t else 0
            sp = sperre_punkt(t) if "barrier" in t else 0
            if (h or sp) and n.location.valid():
                punkte.append((n.location.y, n.location.x, h, sp))

    Leser().apply_file(str(pbf), locations=True)
    return wege, punkte


def zusatz(netz, wege, punkte):
    """Die neuen Spalten und die geänderten (flags, tempo, sperre) – ohne zu schreiben. Gibt ein dict zurück."""
    n = netz.kanten
    hoehe = np.zeros(n, np.uint16)
    lichter = np.zeros(n, np.uint8)
    notfall = np.zeros(n, np.uint8)
    bedingt = np.zeros(n, np.uint16)
    texte, nummer = [], {}
    # alle Teilstücke aller Wege auf einmal nachschlagen
    stuecke = [[], [], [], [], []]
    for w, (lat, lon, *_rest) in enumerate(wege):
        stuecke[0].append(lat[:-1])
        stuecke[1].append(lon[:-1])
        stuecke[2].append(lat[1:])
        stuecke[3].append(lon[1:])
        stuecke[4].append([w] * (len(lat) - 1))
    if wege:
        a, b, c, d, weg = (np.concatenate([np.asarray(x, np.int64) for x in s]) for s in stuecke)
        kante = netz.kanten_der_stuecke(a, b, c, d)
        treffer = kante >= 0
        for k, w in zip(kante[treffer].tolist(), weg[treffer].tolist()):
            _, _, h, li, nf, bed = wege[w]
            if h and (hoehe[k] == 0 or hoehe[k] == HOEHE_UNTER_UEBLICH or (h != HOEHE_UNTER_UEBLICH and h < hoehe[k])):
                hoehe[k] = h
            if li:
                lichter[k] = li
            notfall[k] |= nf
            if bed:
                if bed not in nummer:
                    texte.append(bed)
                    nummer[bed] = len(texte)
                bedingt[k] = nummer[bed]
    flags, tempo = netz.flags.copy(), netz.tempo.copy()
    sperre = netz.sperre.copy() if netz.sperre is not None else None
    zeilen = []
    for lat, lon, h, sp in punkte:
        kanten = netz.kanten_am_punkt(lat, lon)
        for k in kanten.tolist():
            if h and h != HOEHE_UNTER_UEBLICH and (hoehe[k] in (0, HOEHE_UNTER_UEBLICH) or h < hoehe[k]):
                hoehe[k] = h
            if sp & SPERRE_NOTFALL_FREI:
                notfall[k] |= NOTFALL_SPERRE
                if sperre is not None and sperre[k] == KANTE_POLLER:
                    sperre[k] = KANTE_SCHRANKE
        if sp and len(kanten):
            zeilen.append((lat, lon, sp))
    # Notfall-Freigabe fürs Routing: Fahrbahn, für Autos zu → Einsatz in beide Richtungen (wie der Erzeuger)
    fahrbahn = np.isin(netz.klasse, list(KLASSEN_TEMPO))
    frei = ((notfall & NOTFALL_FREI) != 0) & fahrbahn & ((flags & (AUTO_VOR | AUTO_RUECK)) == 0)
    flags[frei] |= EINSATZ_VOR | EINSATZ_RUECK
    klassen_tempo = np.array([min(KLASSEN_TEMPO.get(k, EINSATZ_KMH), EINSATZ_KMH) for k in range(256)], np.uint8)
    ohne = frei & (tempo == 0)
    tempo[ohne] = klassen_tempo[netz.klasse[ohne]]
    return {"hoehe": hoehe, "licht": lichter, "notfall": notfall, "bedingt": bedingt, "texte": texte,
            "flags": flags, "tempo": tempo, "sperre": sperre,
            "sperren": np.array(zeilen, np.int32).reshape(-1, 3), "einsatz_neu": int(np.count_nonzero(frei))}


def schreiben(netz, ergebnis):
    o = netz.ordner
    ergebnis["hoehe"].tofile(o / "kanten_hoehe.u2")
    ergebnis["licht"].tofile(o / "kanten_licht.u1")
    ergebnis["notfall"].tofile(o / "kanten_notfall.u1")
    ergebnis["bedingt"].tofile(o / "kanten_limit_bedingt.u2")
    (o / "limit_bedingt.json").write_text(json.dumps(ergebnis["texte"], ensure_ascii=False), encoding="utf-8")
    ergebnis["flags"].tofile(o / "kanten_flags.u1")
    ergebnis["tempo"].tofile(o / "kanten_tempo.u1")
    if ergebnis["sperre"] is not None:
        ergebnis["sperre"].tofile(o / "kanten_sperre.u1")
    if len(ergebnis["sperren"]):
        ergebnis["sperren"].tofile(o / "sperren.i4")
    else:
        (o / "sperren.i4").unlink(missing_ok=True)   # leere Dateien meldet pruefen.py als Fehler
    info_pfad = o / "info.json"
    info = json.loads(info_pfad.read_text(encoding="utf-8"))
    hoehe = ergebnis["hoehe"]
    info["zusatz"] = {
        "fassung": FASSUNG,
        "hoehe": int(np.count_nonzero((hoehe > 0) & (hoehe < HOEHE_UNTER_UEBLICH))),
        "hoehe_unter_ueblich": int(np.count_nonzero(hoehe == HOEHE_UNTER_UEBLICH)),
        "licht_ja": int(np.count_nonzero(ergebnis["licht"] == LICHT_JA)),
        "licht_nein": int(np.count_nonzero(ergebnis["licht"] == LICHT_NEIN)),
        "notfall": int(np.count_nonzero(ergebnis["notfall"])),
        "feuerwehrzufahrt": int(np.count_nonzero(ergebnis["notfall"] & NOTFALL_ZUFAHRT)),
        "einsatz_frei_neu": ergebnis["einsatz_neu"],
        "bedingt": int(np.count_nonzero(ergebnis["bedingt"])),
        "bedingungen": len(ergebnis["texte"]),
        "sperren": len(ergebnis["sperren"]),
    }
    info_pfad.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info["zusatz"]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    beginn = time.time()
    netz = Netz(sys.argv[2])
    wege, punkte = osm_lesen(sys.argv[1])
    werte = schreiben(netz, zusatz(netz, wege, punkte))
    print(f"Zusatz Straßennetz: {json.dumps(werte, ensure_ascii=False)} in {time.time() - beginn:.0f} s")


if __name__ == "__main__":
    main()
