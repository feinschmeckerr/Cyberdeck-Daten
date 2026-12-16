"""Objektakte Berlin (W111, Paket O-Daten): objektakte.sqlite – öffentliche Gebäude- und Umfelddaten je Haus für die App.

    python3 werkzeuge/objektakte.py <rohdaten.osm.pbf> <objektakte.sqlite> --zwischen <ordner> [--bericht <datei.md>]
                                    [--gebaeude <gebaeude.mbtiles>]
                                    [--ausschnitt west,sued,ost,nord] [--ohne-netz] [--voll]

Nur für Berlin (die Quellen gibt es nur dort). Standard ist die schlanke Datei (objektakte_schlank.py, ~81 statt ~180 MB, gleicher
Inhalt für die App; --voll schreibt die volle). Aus
  ALKIS Berlin Gebäude (Funktion, Geschosse, Name, Bauweise, Adresse), Solarpotenzialanalyse (Hochhaus, Denkmal, Geschosse),
  Gebäudehöhen 2022 (Höhe, Geschosse), Denkmalliste (Kennzeichen), Adressen Berlin, Einrichtungen (Schulen, Kitas, Krankenhäuser,
  Pflege, Unterkünfte – nur Straße –, Feuerwehr, Apotheken, BImSchG-Anlagen), Photovoltaik (öffentlich/Gewerbe ab 30 kW),
  Zensus 2022 (Gitter 100 m) und OSM (Gebäudeumrisse mit der Feature-ID der App, Eingänge, Hydranten, Zufahrten, …).

Die Verknüpfung mit den Häusern der App (gebaeude.mbtiles) läuft über die Geometrie:
  1. Jedes ALKIS-Hauptgebäude (AX_Gebaeude) bekommt einen Punkt, der sicher in seinem Umriss liegt („Innenpunkt“).
  2. Jedes OSM-Gebäude (building=*, kein reiner building:part; Feature-ID = OSM-Kennung × 4 + 1 bei Relation) ebenso.
  3. Paar (ALKIS, OSM), wenn der Innenpunkt des einen im Umriss des anderen liegt. guete 2: gegenseitig (gleiches Haus);
     guete 1: nur einseitig (ein Haus ist im anderen enthalten – Block gegen Einzelhaus, Anbau). Alle Paare stehen in
     `zuordnung`; `kataster.gid` ist das beste Paar. Bauteile (AX_Bauteil) gehören dem ALKIS-Gebäude, in dessen Umriss ihr
     Innenpunkt liegt. Solar, Gebäudehöhen (gleiche Kennung wie ALKIS), Denkmale und Adressen hängen am ALKIS-Gebäude;
     Einrichtungen und Photovoltaik per Punkt im Umriss, sonst Adresse, sonst nächstes Gebäude bis 25 m (`zuordnung`).
Widersprüche bleiben als getrennte Werte mit Quelle erhalten (og/ug aus ALKIS, sol_og/sol_ug aus der Solarpotenzialanalyse,
hoehe_geschosse aus den Gebäudehöhen; die App hat dazu die OSM-Werte aus gebaeude.mbtiles) – es wird nicht gemittelt.
Datenschutz (Entscheidungen der Nutzerin zu W111): Unterkünfte nur mit Straße und grober Lage (keine Hausnummer, kein Haus);
Photovoltaik nur öffentlich/Gewerbe/Industrie ab 30 kW ohne Betreiber; Zensus nur als 100-m-Gitter, keinem Haus zugeordnet;
keine Personennamen, Privat-Telefonnummern oder E-Mails; bei Obdachlosenheimen (ALKIS 3064) keine Hausnummer.
"""

import json
import math
import pickle
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # läuft auch mit python3 -I
import objektakte_geo as geo
import objektakte_osm as osm
from objektakte_schlank import schlank_machen
import objektakte_quellen as quellen
from objektakte_geo import Raster, abstand_m, im_polygon_flach, zelle

FASSUNG = 1
ENTFERNUNG_NAH_M = 25.0
GRAD_UNTERKUNFT = 0.002  # grobe Lage der Unterkünfte (~220 × 130 m)

# Gruppen der ALKIS-Gebäudefunktion (nur, wo die App etwas damit anfängt; Schlüssel nach AdV-Objektartenkatalog)
GRUPPEN = {3016: "botschaft", 3021: "schule", 3022: "schule", 3023: "hochschule", 3041: "religion", 3042: "religion",
           3043: "religion", 3045: "religion", 3046: "religion", 3047: "religion", 3048: "religion", 3051: "krankenhaus",
           3052: "pflege", 3064: "unterkunft", 3065: "kita", 3071: "polizei", 3072: "feuerwehr", 3073: "kaserne",
           3074: "bunker", 3075: "justizvollzug", 3091: "bahnhof", 3092: "flughafen", 3094: "bahnhof", 3095: "bahnhof",
           2460: "parken", 2461: "parken", 3012: "rathaus"}
OBDACHLOSENHEIM = 3064
EINRICHTUNG_GRUPPE = {"schule": {"schule", "hochschule"}, "kita": {"kita"}, "krankenhaus": {"krankenhaus"}, "pflege": {"pflege"},
                      "feuerwehr": {"feuerwehr"}}
PV_GEWERBE = ("Öffentliches Gebäude", "Gewerbe, Handel und Dienstleistungen", "Industrie")  # nicht: Haushalt, Sonstige, …

SCHEMA = """
CREATE TABLE info (schluessel TEXT PRIMARY KEY, wert TEXT);
CREATE TABLE quellen (kennung TEXT PRIMARY KEY, titel TEXT, dienst TEXT, lizenz TEXT, namensnennung TEXT, stand TEXT,
    anzahl INTEGER, felder TEXT);
CREATE TABLE felder (tabelle TEXT, feld TEXT, quelle TEXT, beschreibung TEXT, PRIMARY KEY (tabelle, feld));
CREATE TABLE funktionen (gfk INTEGER PRIMARY KEY, name TEXT, gruppe TEXT);
CREATE TABLE bauweisen (baw INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE kataster (
    alkis TEXT PRIMARY KEY,     -- ALKIS-Kennung (gml_id / uuid)
    gid INTEGER,                -- Feature-ID des besten OSM-Hauses in gebaeude.mbtiles (OSM-Kennung*4 + 1 bei Relation), NULL ohne Paar
    guete INTEGER,              -- 2 gegenseitig im Umriss, 1 einseitig, NULL ohne Paar
    breite REAL, laenge REAL, zelle INTEGER, flaeche_qm REAL,
    funktion INTEGER, name TEXT, bauweise INTEGER, unterirdisch INTEGER, lage TEXT,
    og INTEGER, ug INTEGER,                                   -- ALKIS: ober-/unterirdische Geschosse des Gebäudes
    teile_og INTEGER, teile_ug INTEGER, hochhausteil INTEGER, -- größter Wert / Hochhaus-Bauteil unter den ALKIS-Bauteilen
    sol_og INTEGER, sol_ug INTEGER, hochhaus INTEGER, denkmal INTEGER, denkmaltyp TEXT, sol_name TEXT, sol_funktion INTEGER,
    hoehe_m REAL, hoehe_geschosse TEXT, dachart TEXT, hoehe_stand TEXT,
    anschriften INTEGER) WITHOUT ROWID;                         -- Zahl der Adressen (Tabelle adresse); ohne rowid spart den zweiten Schlüssel
CREATE TABLE kataster_teil (teil TEXT PRIMARY KEY, alkis TEXT, art INTEGER, art_name TEXT, og INTEGER, ug INTEGER,
    hoehe_m REAL, hoehe_geschosse TEXT, breite REAL, laenge REAL, flaeche_qm REAL);
CREATE TABLE zuordnung (alkis TEXT, gid INTEGER, guete INTEGER, PRIMARY KEY (gid, alkis)) WITHOUT ROWID;
CREATE TABLE adresse (alkis TEXT, strasse TEXT, hausnr TEXT, plz TEXT, ortsteil TEXT, qualitaet TEXT);
CREATE TABLE denkmal (id TEXT PRIMARY KEY, typ TEXT);
CREATE TABLE denkmal_zu (alkis TEXT, denkmal TEXT, PRIMARY KEY (alkis, denkmal)) WITHOUT ROWID;
CREATE TABLE einrichtung (
    id INTEGER PRIMARY KEY, art TEXT, name TEXT, traeger TEXT, plaetze INTEGER, plaetze_art TEXT,
    strasse TEXT, hausnr TEXT, plz TEXT, ortsteil TEXT, bezirk TEXT, telefon TEXT, email TEXT, web TEXT,
    breite REAL, laenge REAL, zelle INTEGER, gid INTEGER, alkis TEXT, zuordnung TEXT, details TEXT, quelle TEXT);
CREATE TABLE pv (id INTEGER PRIMARY KEY, leistung_kwp REAL, jahr INTEGER, module INTEGER, ausrichtung TEXT, nutzung TEXT,
    liegenschaft TEXT, institution TEXT, strasse TEXT, plz TEXT, breite REAL, laenge REAL, zelle INTEGER, gid INTEGER,
    alkis TEXT, zuordnung TEXT, quelle TEXT);
CREATE TABLE zensus_gitter (gitter TEXT PRIMARY KEY, breite REAL, laenge REAL, zelle INTEGER, einwohner INTEGER,
    gebaeude INTEGER, bj_1859 INTEGER, bj_1860 INTEGER, bj_1919 INTEGER, bj_1949 INTEGER, bj_1958 INTEGER, bj_1969 INTEGER,
    bj_1979 INTEGER, bj_1984 INTEGER, bj_1995 INTEGER, bj_2002 INTEGER, bj_2010 INTEGER,
    heiz_gebaeude INTEGER, heiz_fern INTEGER, heiz_etage INTEGER, heiz_block INTEGER, heiz_zentral INTEGER,
    heiz_ofen INTEGER, heiz_keine INTEGER);
CREATE TABLE eingang_klasse (id INTEGER PRIMARY KEY, klasse TEXT, grund TEXT, lage TEXT, abstand_wand_m REAL, gid INTEGER,
    breite REAL, laenge REAL, name TEXT, ref TEXT);
CREATE TABLE umfeld_objekt (id INTEGER PRIMARY KEY, art TEXT, osm INTEGER, ref TEXT, name TEXT, breite REAL, laenge REAL,
    zelle INTEGER, hoehe_max REAL, breite_max REAL, sperre TEXT, details TEXT, form TEXT);
CREATE TABLE umfeld (gid INTEGER, objekt INTEGER, abstand INTEGER, richtung INTEGER, PRIMARY KEY (gid, objekt)) WITHOUT ROWID;
"""

INDIZES = """
CREATE INDEX kataster_gid ON kataster (gid);
CREATE INDEX kataster_zelle ON kataster (zelle);
CREATE INDEX kataster_teil_alkis ON kataster_teil (alkis);
CREATE INDEX adresse_alkis ON adresse (alkis);
CREATE INDEX einrichtung_gid ON einrichtung (gid);
CREATE INDEX einrichtung_zelle ON einrichtung (zelle);
CREATE INDEX einrichtung_art ON einrichtung (art);
CREATE INDEX pv_gid ON pv (gid);
CREATE INDEX pv_zelle ON pv (zelle);
CREATE INDEX zensus_zelle ON zensus_gitter (zelle);
CREATE INDEX eingang_klasse_gid ON eingang_klasse (gid);
CREATE INDEX umfeld_objekt_zelle ON umfeld_objekt (zelle);
CREATE INDEX umfeld_objekt_art ON umfeld_objekt (art);
"""

FELDER = [
    ("kataster", "funktion", "alkis", "Gebäudefunktion (gfk, Schlüssel; Klartext in funktionen)"),
    ("kataster", "name", "alkis", "Name des Gebäudes (nam)"),
    ("kataster", "bauweise", "alkis", "Bauweise (baw, Schlüssel; Klartext in bauweisen)"),
    ("kataster", "unterirdisch", "alkis", "1 = Gebäude liegt unter der Erdoberfläche (ofl 1200)"),
    ("kataster", "lage", "alkis", "Anschrift laut Kataster (Straße und Hausnummer; bei Obdachlosenheimen nur Straße)"),
    ("kataster", "og", "alkis", "oberirdische Geschosse laut Kataster (aog)"),
    ("kataster", "ug", "alkis", "unterirdische Geschosse laut Kataster (aug)"),
    ("kataster", "teile_og", "alkis", "größte Geschosszahl der ALKIS-Bauteile im Gebäude (z. B. Turm)"),
    ("kataster", "teile_ug", "alkis", "größte Zahl unterirdischer Geschosse der ALKIS-Bauteile"),
    ("kataster", "hochhausteil", "alkis", "1 = ein Bauteil ist ein Hochhausgebäudeteil (bat 1300)"),
    ("kataster", "sol_og", "solar", "oberirdische Geschosse laut Solarpotenzialanalyse (kann vom Kataster abweichen)"),
    ("kataster", "sol_ug", "solar", "unterirdische Geschosse laut Solarpotenzialanalyse"),
    ("kataster", "hochhaus", "solar", "1 = Hochhaus (ist_hochhaus)"),
    ("kataster", "denkmal", "solar", "1 = Denkmal (ist_denkmal); die Kennungen aus der Denkmalliste stehen in denkmal_zu"),
    ("kataster", "denkmaltyp", "solar", "Denkmaltyp (Baudenkmal, …)"),
    ("kataster", "sol_name", "solar", "Gebäudebezeichnung (z. B. „Berliner Rathaus“)"),
    ("kataster", "sol_funktion", "solar", "Gebäudefunktion der Solarpotenzialanalyse (gleiche Schlüssel wie ALKIS)"),
    ("kataster", "hoehe_m", "hoehen", "Gebäudehöhe in m (Laserscan 2022)"),
    ("kataster", "hoehe_geschosse", "hoehen", "Geschosse laut Gebäudehöhen-Datensatz (Text, kann ein Bereich sein)"),
    ("kataster", "dachart", "hoehen", "Dachform (Klartext)"),
    ("kataster", "hoehe_stand", "hoehen", "Aktualität des Grundrisses im Höhen-Datensatz"),
    ("kataster", "gid", "osm+geometrie", "Haus der App (gebaeude.mbtiles) über Innenpunkt im Umriss"),
    ("kataster_teil", "*", "alkis", "ALKIS-Bauteile, die höher oder tiefer sind als das Gebäude (mit Höhe aus den Gebäudehöhen)"),
    ("adresse", "*", "adressen", "amtliche Adressen (Hauskoordinaten) im Umriss des Gebäudes; bei Obdachlosenheimen keine"),
    ("denkmal", "*", "denkmale", "Kennung und Typ aus der Denkmalliste (Link: https://denkmaldatenbank.berlin.de/daobj.php?obj_dok_nr=<id>)"),
    ("einrichtung", "*", "je art", "Einrichtungen: schule, kita, krankenhaus, pflege, unterkunft, feuerwehr, apotheke, bimschg"),
    ("pv", "*", "pv_oeh/pv_gross", "Photovoltaik öffentlich/Gewerbe ab 30 kW, ohne Betreiber"),
    ("zensus_gitter", "*", "zensus", "Zensus 2022 je 100-m-Gitterzelle (nie einem Haus zugeordnet)"),
    ("eingang_klasse", "*", "osm", "Klasse der OSM-Eingangsknoten (auch reine U-Bahn-Zugänge) mit Lage: tuer, u_bahn, ausgang, notausgang, adresspunkt, innen, ohne_haus"),
    ("umfeld_objekt", "*", "osm", "Hydranten, Löschwasser, Einspeisungen, Zufahrten, Aufstellflächen mit Lage"),
    ("umfeld", "*", "osm+geometrie", "vorgerechnete Abstände (Umriss → Objekt, Meter) und Richtung (Grad) je Haus"),
]


# ---------- Hilfen ----------

def zahl(text):
    try:
        return int(str(text).strip())
    except (ValueError, TypeError):
        return None


def kommazahl(text):
    try:
        return float(str(text).replace(",", ".").strip())
    except (ValueError, TypeError):
        return None


def text(wert, n=200):
    wert = (wert or "").strip() if isinstance(wert, str) else wert
    return (str(wert)[:n] if wert not in (None, "") else None)


def norm_strasse(s):
    s = (s or "").lower().replace("ß", "ss").replace("str.", "strasse").replace("-", "").replace(" ", "")
    return s.replace("strasse", "str")


def norm_hnr(h):
    return re.sub(r"[\s.]", "", (h or "").lower())


def anschrift_teilen(text_):
    """„Neumannstraße 65 “ / „Rathausstraße 15 A“ → („Neumannstraße“, „65“)."""
    m = re.match(r"^\s*(.*?)\s+(\d+\s*[a-zA-Z]?(?:\s*[-–/]\s*\d+\s*[a-zA-Z]?)?)\s*$", text_ or "")
    return (m.group(1), m.group(2).strip()) if m else ((text_ or "").strip(), "")


def punkt_aus(geom):
    """GeoJSON-Geometrie (Point/MultiPoint) → (lon, lat) oder None."""
    if not geom:
        return None
    if geom["type"] == "Point":
        return tuple(geom["coordinates"][:2])
    if geom["type"] == "MultiPoint" and geom["coordinates"]:
        return tuple(geom["coordinates"][0][:2])
    return None


def polygone_aus(geom):
    """GeoJSON (Multi)Polygon → Liste von Polygonen (Liste flacher Ringe)."""
    if not geom:
        return []
    teile = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]] if geom["type"] == "Polygon" else []
    ergebnis = []
    for poly in teile:
        ringe = [[(p[0], p[1]) for p in ring] for ring in poly]
        if ringe and len(ringe[0]) >= 4:
            ergebnis.append(osm.packen(ringe))
    return ergebnis


def rahmen_von(polygone):
    w = s = 1e9
    o = n = -1e9
    for pg in polygone:
        a = pg[0]
        xs, ys = a[0::2], a[1::2]
        w, o, s, n = min(w, min(xs)), max(o, max(xs)), min(s, min(ys)), max(n, max(ys))
    return w, s, o, n


def innen_von(polygone):
    gross = max(polygone, key=lambda pg: len(pg[0]))
    return geo.innenpunkt(osm.entpacken(gross))


def flaeche_von(polygone):
    return sum(geo.flaeche_qm(osm.entpacken(pg)) for pg in polygone)


def enthaelt(objekt, punkt):
    return any(im_polygon_flach(punkt, pg) for pg in objekt["polygone"])


def treffer_punkt(punkt, raster, liste):
    """Indizes der Objekte aus liste, in deren Umriss der Punkt liegt."""
    return [i for i in raster.suche(punkt) if enthaelt(liste[i], punkt)]


def raster_bauen(liste, grad=0.001):
    r = Raster(grad)
    for i, o in enumerate(liste):
        r.einfuegen(i, o["west"], o["sued"], o["ost"], o["nord"])
    return r


def abstand_haus_m(punkt, objekt):
    """Abstand eines Punkts zum Umriss eines Gebäudes (0 = darin) → (m, nächster Punkt auf der Kante)."""
    if enthaelt(objekt, punkt):
        return 0.0, punkt
    best = (float("inf"), None)
    for pg in objekt["polygone"]:
        d = geo.abstand_kante_m(punkt, osm.entpacken(pg))
        if d[0] < best[0]:
            best = d
    return best


# ---------- ALKIS ----------

def alkis_lesen(zwischen, log, ausschnitt=None):
    """→ (hauptgebaeude, bauteile, funktionen, bauweisen). Hauptgebäude = AX_Gebaeude, Bauteile = AX_Bauteil."""
    haupt, teile, funktionen, bauweisen = [], [], {}, {}
    for f in quellen.lesen(zwischen, "alkis"):
        p = f["properties"]
        polygone = polygone_aus(f["geometry"])
        if not polygone or not p.get("uuid"):
            continue
        w, s, o, n = rahmen_von(polygone)
        if ausschnitt and not (o >= ausschnitt[0] and w <= ausschnitt[2] and n >= ausschnitt[1] and s <= ausschnitt[3]):
            continue
        eintrag = {"uuid": p["uuid"], "polygone": polygone, "west": w, "sued": s, "ost": o, "nord": n,
                   "og": zahl(p.get("aog")), "ug": zahl(p.get("aug")), "flaeche": p.get("shape_area")}
        if p.get("bezeich") == "AX_Bauteil":
            eintrag.update(bat=zahl(p.get("bat")), bat_name=text(p.get("bezbat"), 80), innen=innen_von(polygone))
            teile.append(eintrag)
            continue
        eintrag.update(gfk=zahl(p.get("gfk")), name=text(p.get("nam"), 120), baw=zahl(p.get("baw")), ofl=zahl(p.get("ofl")),
                       lage=text(p.get("namlag"), 120), hnr=text(p.get("hnr"), 20), innen=innen_von(polygone))
        haupt.append(eintrag)
        if eintrag["gfk"] is not None and p.get("bezgfk"):
            funktionen[eintrag["gfk"]] = p["bezgfk"]
        if eintrag["baw"] is not None and p.get("bezbaw"):
            bauweisen[eintrag["baw"]] = p["bezbaw"]
    log(f"  ALKIS: {len(haupt)} Gebäude, {len(teile)} Bauteile")
    return haupt, teile, funktionen, bauweisen


def teile_zuordnen(haupt, teile, raster):
    """Bauteil → Index des Hauptgebäudes, in dessen Umriss sein Innenpunkt liegt (kleinste Fläche)."""
    for t in teile:
        kandidaten = treffer_punkt(t["innen"], raster, haupt)
        t["haupt"] = min(kandidaten, key=lambda i: haupt[i]["flaeche"] or 1e12) if kandidaten else None


def paare_bilden(haupt, rh, bauten, rb):
    """Paare (ALKIS-Index, OSM-Index) → Güte (2 gegenseitig, 1 einseitig)."""
    paare = {}
    for i, h in enumerate(haupt):
        for j in treffer_punkt(h["innen"], rb, bauten):
            paare[(i, j)] = 2 if enthaelt(h, bauten[j]["innen"]) else 1
    for j, b in enumerate(bauten):
        for i in treffer_punkt(b["innen"], rh, haupt):
            paare.setdefault((i, j), 1)
    return paare


def bestes_paar(paare, haupt, bauten):
    """ALKIS-Index → (OSM-Index, Güte): höchste Güte, dann die kleinste Flächendifferenz."""
    bester = {}
    for (i, j), guete in paare.items():
        diff = abs((haupt[i]["flaeche"] or 0) - bauten[j]["flaeche"])
        schluessel = (-guete, diff)
        if i not in bester or schluessel < bester[i][0]:
            bester[i] = (schluessel, j, guete)
    return {i: (j, g) for i, (_k, j, g) in bester.items()}


def adresse_ohne_nummer(gfk, lage):
    """Obdachlosenheime (3064): nur die Straße, nie die Hausnummer."""
    if gfk == OBDACHLOSENHEIM and lage:
        return anschrift_teilen(lage)[0] or None
    return lage


# ---------- Einrichtungen ----------

def einrichtungen_sammeln(zwischen):
    """→ Liste von Einrichtungen (dict mit art, name, …, punkt) aus den WFS-Quellen, nach den Regeln der Nutzerin."""
    liste = []

    def neu(art, f, **w):
        punkt = punkt_aus(f.get("geometry"))
        if not punkt:
            return
        w.update(art=art, punkt=punkt)
        liste.append(w)

    for f in quellen.lesen(zwischen, "schulen"):
        p = f["properties"]
        neu("schule", f, name=text(p.get("schulname")), traeger=text(p.get("traeger")), strasse=text(p.get("strasse")),
            hausnr=text(p.get("hausnr"), 20), plz=text(p.get("plz"), 10), ortsteil=text(p.get("ortsteil")), bezirk=text(p.get("bezirk")),
            telefon=text(p.get("telefon"), 40), email=text(p.get("email"), 100), web=text(p.get("internet"), 150),
            details={"schulart": text(p.get("schulart")), "schultyp": text(p.get("schultyp")), "bsn": text(p.get("bsn"), 10),
                     "schuljahr": text(p.get("schuljahr"), 10)}, quelle="schulen")
    for f in quellen.lesen(zwischen, "kitas"):
        p = f["properties"]
        neu("kita", f, name=text(p.get("e_name")), traeger=text(p.get("t_name")), plaetze=zahl(p.get("e_platz")),
            plaetze_art="Plätze", strasse=text(p.get("e_strasse")), hausnr=text((p.get("e_hnr") or "") + (p.get("e_zusatz") or ""), 20),
            plz=text(p.get("e_plz"), 10), bezirk=text(p.get("e_bez")), telefon=text(p.get("e_tel"), 40), web=text(p.get("e_web"), 150),
            details={"kita_art": text(p.get("e_art")), "traeger_art": text(p.get("t_art")), "nummer": text(p.get("e_nr"), 12)},
            quelle="kitas")
    for f in quellen.lesen(zwischen, "krankenhaus_plan"):
        p = f["properties"]
        neu("krankenhaus", f, name=text(p.get("kkh_standort")), traeger=text(p.get("kkh")), plaetze=zahl(p.get("betten_insgesamt")),
            plaetze_art="Betten", strasse=text(p.get("gc_strasse")), hausnr=text(p.get("gc_haus"), 20), plz=text(p.get("gc_plz"), 10),
            ortsteil=text(p.get("gc_ortsteil")), details={"plankrankenhaus": True}, quelle="krankenhaus_plan")
    for f in quellen.lesen(zwischen, "krankenhaus_weitere"):
        p = f["properties"]
        neu("krankenhaus", f, name=text(p.get("name")), plaetze=zahl(p.get("betten")), plaetze_art="Betten",
            strasse=text(p.get("gc_strasse")), hausnr=text(p.get("gc_haus"), 20), plz=text(p.get("gc_plz"), 10),
            ortsteil=text(p.get("gc_ortsteil")), details={"plankrankenhaus": False, "fachabteilungen": text(p.get("fachabteilungen"), 300)},
            quelle="krankenhaus_weitere")
    for name, typ in (("pflege_voll", "vollstationaer"), ("pflege_tages", "tagespflege"), ("pflege_kurz", "kurzzeitpflege"),
                      ("pflege_hospiz", "hospiz")):
        for f in quellen.lesen(zwischen, name):
            p = f["properties"]
            strasse, hnr = anschrift_teilen(p.get("gc_strasse") or "")
            neu("pflege", f, name=text(p.get("einrichtung_name")), traeger=text(p.get("traegername")), plaetze=zahl(p.get("platzzahl")),
                plaetze_art="Plätze", strasse=strasse or None, hausnr=hnr or None, plz=text(p.get("gc_plz"), 10),
                details={"typ": typ, "ik": text(p.get("ik_nummer"), 12)}, quelle=name)
    for f in quellen.lesen(zwischen, "unterkuenfte"):
        # nur Straße und grobe Lage, nie Haus und Hausnummer (Entscheidung der Nutzerin zu W111)
        p = f["properties"]
        punkt = punkt_aus(f.get("geometry"))
        if not punkt:
            continue
        g = GRAD_UNTERKUNFT
        grob = ((math.floor(punkt[0] / g) + 0.5) * g, (math.floor(punkt[1] / g) + 0.5) * g)
        liste.append({"art": "unterkunft", "punkt": grob, "name": None, "strasse": text(p.get("strasse")), "hausnr": None,
                      "ortsteil": text(p.get("ortsteil")), "bezirk": text(p.get("bezirk")), "plaetze": zahl(p.get("plaetze")),
                      "plaetze_art": "Plätze (Maximalbelegung)", "details": {"betriebsart": text(p.get("betriebsart")),
                                                                            "gebaeudetyp": text(p.get("gebaeudetyp"))},
                      "quelle": "unterkuenfte", "grob": True})
    for f in quellen.lesen(zwischen, "feuerwehr"):
        p = f["properties"]
        strasse, hnr = anschrift_teilen(p.get("adresse") or "")
        neu("feuerwehr", f, name=text(p.get("wach_name")), strasse=strasse or None, hausnr=hnr or None, plz=text(p.get("plz"), 10),
            ortsteil=text(p.get("ortsteil")), bezirk=text(p.get("bezirk")), telefon=text(p.get("telefon_bf"), 40),
            details={"wache": text(p.get("wach_nr"), 10), "typ": text(p.get("wach_typ"), 30), "stand": text(p.get("stand"), 12)},
            quelle="feuerwehr")
    for f in quellen.lesen(zwischen, "apotheken"):
        p = f["properties"]
        neu("apotheke", f, name=text(p.get("aponame")), strasse=text(p.get("gc_strasse")), hausnr=text(p.get("gc_haus"), 20),
            plz=text(p.get("gc_plz"), 10), ortsteil=text(p.get("gc_ortsteil")), quelle="apotheken")
    for f in quellen.lesen(zwischen, "bimschg"):
        p = f["properties"]
        neu("bimschg", f, name=text(p.get("as_name")), strasse=text(p.get("as_str")), hausnr=text(p.get("as_hausnr"), 20),
            plz=text(p.get("as_plz"), 10), details={"anlage": text(p.get("an_bez")), "nr_4_bimschv": text(p.get("nr_4_bimschv"), 20),
                                                    "in_betrieb_seit": text(p.get("an_inbetr_dat"), 10),
                                                    "erfasst": text(p.get("an_erf_dat"), 10)}, quelle="bimschg")
    return liste


def pv_sammeln(zwischen):
    """Photovoltaik: Anlagen der öffentlichen Hand (alle Größen) und Anlagen ab 30 kW in öffentlichen Gebäuden, Gewerbe,
    Industrie – ohne Betreiber (wird gar nicht abgerufen) und ohne Haushalte."""
    liste, gesehen = [], set()
    for f in quellen.lesen(zwischen, "pv_oeh"):
        p = f["properties"]
        punkt = punkt_aus(f.get("geometry"))
        if not punkt or p.get("betriebsstatus") not in (None, "In Betrieb"):
            continue
        liste.append({"punkt": punkt, "leistung": kommazahl(p.get("inst_leistung")), "jahr": zahl(p.get("inbetriebnahme")),
                      "module": zahl(p.get("anzahl_der_module")), "ausrichtung": text(p.get("hauptausrichtung"), 30),
                      "nutzung": text(p.get("nutzung_liegenschaft"), 60), "liegenschaft": text(p.get("name_liegenschaft"), 100),
                      "institution": text(p.get("institution"), 100), "strasse": text(p.get("strasse_flur_lang"), 100),
                      "plz": text(p.get("plz"), 10), "quelle": "pv_oeh"})
        gesehen.add((norm_strasse((p.get("strasse_flur_lang") or "").strip()), round(kommazahl(p.get("inst_leistung")) or 0, 1)))
    for f in quellen.lesen(zwischen, "pv_gross"):
        p = f["properties"]
        punkt = punkt_aus(f.get("geometry"))
        if not punkt or p.get("enh_nutzungsbereich") not in PV_GEWERBE:
            continue
        schluessel = (norm_strasse((p.get("strasse_flur_lang") or "").strip()), round(kommazahl(p.get("inst_leistung")) or 0, 1))
        if schluessel in gesehen:
            continue
        liste.append({"punkt": punkt, "leistung": kommazahl(p.get("inst_leistung")), "jahr": zahl(p.get("jahr_inbetriebnahme")),
                      "module": zahl(p.get("enh_anzahlmodule")), "ausrichtung": text(p.get("enh_hauptausrichtung"), 30),
                      "nutzung": text(p.get("enh_nutzungsbereich"), 60), "liegenschaft": None, "institution": None,
                      "strasse": text(p.get("strasse_flur_lang"), 100), "plz": text(p.get("plz"), 10), "quelle": "pv_gross"})
    return liste


def haus_finden(punkt, strasse, hausnr, haupt, rh, bevorzugt=None):
    """(Index des ALKIS-Gebäudes, Art der Zuordnung) für einen Punkt mit Anschrift: Punkt im Umriss, sonst Anschrift in
    der Nähe (250 m), sonst nächstes Gebäude bis ENTFERNUNG_NAH_M."""
    def waehle(kandidaten):
        if bevorzugt:
            for i in kandidaten:
                if GRUPPEN.get(haupt[i]["gfk"]) in bevorzugt:
                    return i
        return min(kandidaten, key=lambda i: haupt[i]["flaeche"] or 1e12)
    innen = treffer_punkt(punkt, rh, haupt)
    if innen:
        return waehle(innen), "punkt"
    ns, nh = norm_strasse(strasse), norm_hnr(hausnr)
    if ns and nh:
        gleich = []
        for i in rh.umkreis(punkt, 250):
            lage = haupt[i]["lage"]
            if lage and norm_hnr(haupt[i]["hnr"]) == nh and norm_strasse(anschrift_teilen(lage)[0]) == ns:
                gleich.append(i)
        if gleich:
            return min(gleich, key=lambda i: abstand_m(punkt, haupt[i]["innen"])), "adresse"
    best = None
    for i in rh.umkreis(punkt, ENTFERNUNG_NAH_M):
        d = abstand_haus_m(punkt, haupt[i])[0]
        if d <= ENTFERNUNG_NAH_M and (best is None or d < best[0]):
            best = (d, i)
    return (best[1], "nah") if best else (None, "keine")


# ---------- Zensus ----------

def zensus_lesen(zwischen, haupt, log):
    """Zensus-Gitter 100 m für Zellen in Berlin (Zelle oder ein Nachbar enthält ein ALKIS-Gebäude)."""
    belegt = set()
    for h in haupt:
        e, n = geo.laea_vor(*h["innen"])
        belegt.add((int(e // 100), int(n // 100)))
    nachbarn = {(x + a, y + b) for x, y in belegt for a in (-1, 0, 1) for b in (-1, 0, 1)}
    zellen = {}

    def lesen(name, spalten):
        kopf = None
        for z in quellen.zensus_zeilen(zwischen, name):
            if kopf is None:
                kopf = z
                continue
            try:
                e, n = int(z[1]), int(z[2])
            except (ValueError, IndexError):
                continue
            if (e // 100, n // 100) not in nachbarn:
                continue
            gitter = z[0]
            zelle_ = zellen.setdefault(gitter, {"e": e, "n": n})
            for ziel, spalte in spalten.items():
                wert = z[kopf.index(spalte)].strip()
                zelle_[ziel] = 0 if wert in ("–", "-") else (int(wert) if wert.isdigit() else None)

    lesen("einwohner", {"einwohner": "Einwohner"})
    lesen("baujahr", {"gebaeude": "Insgesamt_Gebaeude", "bj_1859": "a1859undfrueher", "bj_1860": "a1860bis1918",
                      "bj_1919": "a1919bis1948", "bj_1949": "a1949bis1957", "bj_1958": "a1958bis1968", "bj_1969": "a1969bis1978",
                      "bj_1979": "a1979bis1983", "bj_1984": "a1984bis1994", "bj_1995": "a1995bis2001", "bj_2002": "a2002bis2009",
                      "bj_2010": "a2010bis2022"})
    lesen("heizung", {"heiz_gebaeude": "Insgesamt_Heizungsart", "heiz_fern": "Fernheizung", "heiz_etage": "Etagenheizung",
                      "heiz_block": "Blockheizung", "heiz_zentral": "Zentralheizung", "heiz_ofen": "Einzel_Mehrraumoefen",
                      "heiz_keine": "keine_Heizung"})
    zeilen = []
    for gitter, z in zellen.items():
        lon, lat = geo.laea_rueck(z["e"], z["n"])  # x_mp/y_mp sind die Mittelpunkte
        zeilen.append((gitter, round(lat, 6), round(lon, 6), zelle(lat, lon), z.get("einwohner"), z.get("gebaeude"),
                       *(z.get(k) for k in ("bj_1859", "bj_1860", "bj_1919", "bj_1949", "bj_1958", "bj_1969", "bj_1979", "bj_1984",
                                            "bj_1995", "bj_2002", "bj_2010", "heiz_gebaeude", "heiz_fern", "heiz_etage",
                                            "heiz_block", "heiz_zentral", "heiz_ofen", "heiz_keine"))))
    log(f"  Zensus: {len(zeilen)} Gitterzellen (100 m)")
    return zeilen


# ---------- Eingänge ----------

def eingang_klasse(tags, lage):
    """Klasse eines OSM-Eingangsknotens → (klasse, grund). `lage`: an_wand (≤ 2,5 m vom Umriss), innen (im Haus, weiter weg),
    frei (≤ 6 m neben einem Haus) oder fern (kein Haus in 6 m).

    u_bahn      railway=subway_entrance/train_station_entrance oder subway/train=yes – Zugang zum Bahnhof, kein Hauseingang
    notausgang  entrance=emergency (Notausstieg, Luke) oder exit=emergency
    ausgang     entrance=exit (nur Ausgang)
    adresspunkt Knoten im Haus ohne Wand, mit Hausnummer (reiner Adresspunkt, keine Tür)
    innen       Knoten im Haus ohne Wand (Raumtür, Tür im Haus)
    ohne_haus   weiter als 6 m von jedem Haus (Hoftor, Zaun, Fehler) – kein Hauseingang
    tuer        sonst: Tür am Haus (an der Wand oder bis 6 m daneben)
    """
    if tags.get("railway") in ("subway_entrance", "train_station_entrance"):
        return "u_bahn", f"railway={tags['railway']}"
    if tags.get("subway") == "yes" or tags.get("train") == "yes":
        return "u_bahn", "subway/train=yes"
    wert = tags.get("entrance")
    if wert == "emergency" or tags.get("exit") == "emergency":
        return "notausgang", "entrance=emergency"
    if wert == "exit":
        return "ausgang", "entrance=exit"
    if lage == "innen":
        return ("adresspunkt", "im Haus, Hausnummer") if tags.get("addr:housenumber") else ("innen", "im Haus, nicht an der Wand")
    if lage == "fern":
        return "ohne_haus", "weiter als 6 m von jedem Haus"
    return "tuer", f"entrance={wert}" if wert else "Tür"


def eingaenge_klassifizieren(eingaenge, bauten, rb):
    zeilen = []
    for e in eingaenge:
        punkt = (e["lon"], e["lat"])
        best = (1e9, None, False)
        for j in rb.umkreis(punkt, 6.0):
            for pg in bauten[j]["polygone"]:
                poly = osm.entpacken(pg)
                d = geo.abstand_kante_m(punkt, poly)[0]
                if d < best[0]:
                    best = (d, j, geo.im_polygon(punkt, poly))
        d, j, drin = best
        if j is None or d > 6.0 and not drin:
            lage, gid, d = "fern", None, None
        elif drin and d > 2.5:
            lage, gid = "innen", bauten[j]["id"]
        else:
            lage, gid = ("an_wand" if d <= 2.5 else "frei"), bauten[j]["id"]
        klasse, grund = eingang_klasse(e["tags"], lage)
        zeilen.append((e["osm"], klasse, grund, lage, None if d is None else round(d, 1), gid, round(e["lat"], 7), round(e["lon"], 7),
                       text(e["tags"].get("name") or e["tags"].get("name:de"), 80), text(e["tags"].get("ref"), 20)))
    return zeilen


# ---------- Feuerwehrbezug ----------

def abstand_haus_linie(b, linie):
    """Kleinster Abstand zwischen Hausumriss und Linie in m → (m, Punkt der Linie, der dem Haus am nächsten liegt)."""
    kuerzer = linie[:: max(1, len(linie) // 40)] + [linie[-1]]
    best = (float("inf"), kuerzer[0])
    for p in kuerzer:
        d = abstand_haus_m(p, b)[0]
        if d < best[0]:
            best = (d, p)
    for pg in b["polygone"]:
        for ring in osm.entpacken(pg):
            for q in ring[:: max(1, len(ring) // 30)]:
                d, nah = geo.abstand_linie_m(q, linie)
                if d < best[0]:
                    best = (d, nah)
    return best


def haus_relevant(b):
    return b["flaeche"] >= 40 and b["bauart"] not in osm.BAUTEN_KLEIN


def umfeld_bauen(bauten, rb, u, log):
    """Objekte (Hydranten, Einspeisungen, Zufahrten, Aufstellflächen) und vorgerechnete Abstände je Haus."""
    objekte, tabelle = [], {}

    def neu(art, o, **w):
        nummer = len(objekte) + 1
        zeile = {"id": nummer, "art": art, "osm": o["osm"], "ref": None, "name": None, "hoehe_max": None, "breite_max": None,
                 "sperre": None, "details": None, "form": None}
        zeile.update(w)
        objekte.append(zeile)
        return nummer

    punkte = {"hydrant": [], "loeschwasser": [], "einspeisung": [], "aufstellflaeche": []}
    zufahrten = []
    for h in u["hydranten"]:
        t = h["tags"]
        art = "hydrant" if h["art"] == "hydrant" else "loeschwasser"
        details = {k: t[k] for k in ("fire_hydrant:type", "fire_hydrant:diameter", "fire_hydrant:position", "fire_hydrant:pressure",
                                      "flow_rate", "water_volume", "operator", "colour") if k in t}
        if art == "loeschwasser":
            details["art"] = h["art"]
        nr = neu(art, h, ref=text(t.get("ref"), 30), name=text(t.get("name"), 60), breite=round(h["lat"], 7), laenge=round(h["lon"], 7),
                 details=json.dumps(details, ensure_ascii=False) if details else None)
        punkte[art].append((nr, (h["lon"], h["lat"])))
    for h in u["einspeisung"]:
        t = h["tags"]
        details = {k: t[k] for k in ("fire_service_inlet:type", "couplings", "fire_service_inlet:diameter", "operator") if k in t}
        nr = neu("einspeisung", h, ref=text(t.get("ref"), 30), name=text(t.get("name"), 60), breite=round(h["lat"], 7),
                 laenge=round(h["lon"], 7), details=json.dumps(details, ensure_ascii=False) if details else None)
        punkte["einspeisung"].append((nr, (h["lon"], h["lat"])))
    for h in u["aufstell"]:
        t = h["tags"]
        nr = neu("aufstellflaeche", h, ref=text(t.get("ref"), 30), name=text(t.get("name"), 60), breite=round(h["lat"], 7),
                 laenge=round(h["lon"], 7))
        punkte["aufstellflaeche"].append((nr, (h["lon"], h["lat"])))
    for z in u["zufahrten"]:
        linie = z["linie"]
        sperre = osm.sperre_an(linie, u["sperren"]) or (z["tags"].get("barrier") if z["tags"].get("barrier") in osm.SPERREN else None)
        mitte = linie[len(linie) // 2]
        nr = neu("zufahrt", z, ref=text(z["tags"].get("ref"), 30), name=text(z["tags"].get("name"), 60), breite=round(mitte[1], 7),
                 laenge=round(mitte[0], 7), hoehe_max=z["hoehe_max"], breite_max=z["breite_max"], sperre=sperre,
                 form=json.dumps([[round(p[0], 6), round(p[1], 6)] for p in linie[:200]]))
        zufahrten.append((nr, linie))
    for o in objekte:
        o["zelle"] = zelle(o["breite"], o["laenge"])

    # Raster der Punkte je Art; Zufahrten als Linien-Rahmen
    raster = {}
    for art, liste in punkte.items():
        r = Raster(0.002)
        for nr, p in liste:
            r.einfuegen(nr, p[0], p[1], p[0], p[1])
        raster[art] = (r, dict(liste))
    rz = Raster(0.002)
    zdict = dict(zufahrten)
    for nr, linie in zufahrten:
        w, s, o_, n = geo.rahmen(linie)
        rz.einfuegen(nr, w, s, o_, n)

    # Reichweite in Metern und Zahl je Art
    regeln = [("hydrant", 200.0, 3), ("loeschwasser", 400.0, 1), ("einspeisung", 80.0, 2), ("aufstellflaeche", 200.0, 1)]
    paare = []
    zaehler = Counter()
    for b in bauten:
        if not haus_relevant(b):
            continue
        zaehler["haeuser"] += 1
        mitte = b["innen"]
        gefunden = []
        for art, reichweite, anzahl in regeln:
            r, ort = raster[art]
            kand = []
            for nr in r.umkreis(mitte, reichweite + 80):
                d, nah = abstand_haus_m(ort[nr], b)
                if d <= reichweite:
                    kand.append((d, nr, nah))
            for d, nr, nah in sorted(kand)[:anzahl]:
                gefunden.append((d, nr, ort[nr]))
        kand = []
        for nr in rz.umkreis(mitte, 180):
            da, _nah = abstand_haus_linie(b, zdict[nr])
            if da <= 100.0:
                # Richtung zur Stelle der Zufahrt, die der Hausmitte am nächsten liegt
                kand.append((da, nr, geo.abstand_linie_m(mitte, zdict[nr])[1]))
        for d, nr, nahp in sorted(kand)[:2]:
            gefunden.append((d, nr, nahp))
        for d, nr, p in gefunden:
            paare.append((b["id"], nr, int(round(d)), int(round(geo.peilung(mitte, p)))))
        zaehler["mit_objekt"] += bool(gefunden)
    log(f"  Feuerwehrbezug: {len(objekte)} Objekte, {len(paare)} Abstände für {zaehler['haeuser']} Häuser "
        f"({zaehler['mit_objekt']} mit Objekt in Reichweite)")
    return objekte, paare, dict(zaehler)


# ---------- Probe gegen gebaeude.mbtiles ----------

def _varint(b, i):
    v = verschiebung = 0
    while True:
        x = b[i]
        i += 1
        v |= (x & 0x7F) << verschiebung
        verschiebung += 7
        if x < 0x80:
            return v, i


def _felder(b):
    i = 0
    while i < len(b):
        kopf, i = _varint(b, i)
        nr, art = kopf >> 3, kopf & 7
        if art == 0:
            v, i = _varint(b, i)
        elif art == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        elif art == 1:
            v, i = b[i:i + 8], i + 8
        elif art == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"Drahttyp {art}")
        yield nr, art, v


def kachel_ids(pfad):
    """(Feature-IDs, eltern-IDs) aus den Zoom-15-Kacheln von gebaeude.mbtiles (Mapbox Vector Tile, Ebene gebaeude)."""
    import gzip
    ids, eltern = set(), set()
    db = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
    for (daten,) in db.execute("SELECT tile_data FROM tiles WHERE zoom_level = 15"):
        for nr, _a, ebene in _felder(gzip.decompress(daten)):
            if nr != 3:
                continue
            schluessel, werte, objekte = [], [], []
            for n2, _a2, v2 in _felder(ebene):
                if n2 == 3:
                    schluessel.append(v2.decode())
                elif n2 == 4:
                    werte.append(next((v3 for n3, _a3, v3 in _felder(v2)), None))
                elif n2 == 2:
                    objekte.append(v2)
            for o in objekte:
                kennung, tags = None, []
                for n3, _a3, v3 in _felder(o):
                    if n3 == 1:
                        kennung = v3
                    elif n3 == 2:
                        i = 0
                        while i < len(v3):
                            wert, i = _varint(v3, i)
                            tags.append(wert)
                ids.add(kennung)
                for k, v in zip(tags[0::2], tags[1::2]):
                    if schluessel[k] == "eltern":
                        eltern.add(werte[v])
    db.close()
    return ids, eltern


def kachel_probe(db, gebaeude_mbtiles):
    """Wie viele der zugeordneten Häuser kennt die App (direkt als Feature-ID oder als eltern eines Gebäudeteils)?"""
    ids, eltern = kachel_ids(gebaeude_mbtiles)
    gids = {r[0] for r in db.execute("SELECT DISTINCT gid FROM zuordnung")}
    direkt, ueber = len(gids & ids), len((gids - ids) & eltern)
    return {"zugeordnete_haeuser": len(gids), "in_kacheln": direkt, "als_eltern": ueber, "unbekannt": len(gids) - direkt - ueber,
            "anteil_bekannt_prozent": round(100 * (direkt + ueber) / max(1, len(gids)), 1)}


# ---------- Bauen ----------

def osm_holen(pbf, zwischen, log):
    """OSM-Daten lesen oder aus dem Zwischenspeicher nehmen (gleiche Datei: Größe und Änderungszeit)."""
    pbf = Path(pbf)
    schluessel = f"{pbf.name}-{pbf.stat().st_size}-{int(pbf.stat().st_mtime)}"
    ablage = Path(zwischen) / "osm.pkl"
    if ablage.is_file():
        try:
            with open(ablage, "rb") as f:
                gespeichert = pickle.load(f)
            if gespeichert["schluessel"] == schluessel:
                log("  OSM aus dem Zwischenspeicher")
                return gespeichert["bauten"], gespeichert["umfeld"]
        except (OSError, pickle.PickleError, KeyError, EOFError):
            pass
    anfang = time.time()
    bauten = osm.gebaeude_lesen(pbf)
    log(f"  OSM-Gebäude: {len(bauten)} ({time.time() - anfang:.0f} s)")
    anfang = time.time()
    umfeld = osm.umfeld_lesen(pbf)
    log(f"  OSM-Umfeld: {({k: len(v) for k, v in umfeld.items()})} ({time.time() - anfang:.0f} s)")
    with open(ablage, "wb") as f:
        pickle.dump({"schluessel": schluessel, "bauten": bauten, "umfeld": umfeld}, f, protocol=pickle.HIGHEST_PROTOCOL)
    return bauten, umfeld


def bauen(pbf, ziel, zwischen, ausschnitt=None, bericht=None, netz=True, gebaeude=None, log=print, schlank=True):
    start = time.time()
    zwischen = Path(zwischen)
    zwischen.mkdir(parents=True, exist_ok=True)
    if netz:
        for name in quellen.QUELLEN:
            quellen.holen(zwischen, name, log=log)
        zensus_stand = quellen.zensus_holen(zwischen, log=log)
    else:
        zensus_stand = quellen.zensus_holen(zwischen, log=log) if all((zwischen / "zensus" / z["zip"]).is_file() for z in quellen.ZENSUS.values()) else {}
    zeiten = {}

    def schritt(name, anfang):
        zeiten[name] = round(time.time() - anfang, 1)

    t = time.time()
    haupt, teile, funktionen, bauweisen = alkis_lesen(zwischen, log, ausschnitt)
    rh = raster_bauen(haupt)
    teile_zuordnen(haupt, teile, rh)
    schritt("alkis", t)

    t = time.time()
    bauten, umfeld = osm_holen(pbf, zwischen, log)
    if ausschnitt:
        bauten = [b for b in bauten if b["ost"] >= ausschnitt[0] and b["west"] <= ausschnitt[2] and b["nord"] >= ausschnitt[1] and b["sued"] <= ausschnitt[3]]
        umfeld = {k: ([o for o in v if ausschnitt[0] <= (o["lon"] if "lon" in o else o["linie"][0][0]) <= ausschnitt[2]
                       and ausschnitt[1] <= (o["lat"] if "lat" in o else o["linie"][0][1]) <= ausschnitt[3]] if k != "sperren" else v)
                  for k, v in umfeld.items()}
    for b in bauten:
        b["flaeche"] = flaeche_von(b["polygone"])
    haupt_bauten = bauten
    rb = raster_bauen(haupt_bauten)
    schritt("osm", t)

    t = time.time()
    paare = paare_bilden(haupt, rh, haupt_bauten, rb)
    beste = bestes_paar(paare, haupt, haupt_bauten)
    log(f"  Zuordnung ALKIS ↔ OSM: {len(paare)} Paare, {sum(1 for _i, (_j, g) in beste.items() if g == 2)} gegenseitig, "
        f"{len(beste)} von {len(haupt)} ALKIS-Gebäuden mit Haus der App")
    schritt("zuordnung", t)

    # Solarpotenzial → Gebäude (Punkt im Umriss)
    t = time.time()
    solar = {}
    ohne_solar = 0
    for f in quellen.lesen(zwischen, "solar"):
        p = f["properties"]
        try:
            punkt = (float(p["gebaeudepunkt_lon"]), float(p["gebaeudepunkt_lat"]))
        except (TypeError, ValueError, KeyError):
            continue
        if ausschnitt and not (ausschnitt[0] <= punkt[0] <= ausschnitt[2] and ausschnitt[1] <= punkt[1] <= ausschnitt[3]):
            continue
        treffer = treffer_punkt(punkt, rh, haupt)
        if not treffer:
            ohne_solar += 1
            continue
        i = min(treffer, key=lambda k: haupt[k]["flaeche"] or 1e12)
        if i not in solar or (p.get("anzahl_obergeschosse") or 0) > (solar[i].get("anzahl_obergeschosse") or 0):
            solar[i] = p
    log(f"  Solarpotenzial: {len(solar)} Gebäude zugeordnet, {ohne_solar} ohne Gebäude")
    schritt("solar", t)

    # Gebäudehöhen (Kennung = ALKIS-Kennung)
    t = time.time()
    index_haupt = {h["uuid"]: i for i, h in enumerate(haupt)}
    index_teil = {tt["uuid"]: tt for tt in teile}
    hoehen, hoehen_teile = {}, {}
    for f in quellen.lesen(zwischen, "hoehen"):
        p = f["properties"]
        kennung = p.get("gml_id")
        if kennung in index_haupt:
            hoehen[index_haupt[kennung]] = p
        elif kennung in index_teil:
            hoehen_teile[kennung] = p
    log(f"  Gebäudehöhen: {len(hoehen)} Gebäude, {len(hoehen_teile)} Bauteile")
    schritt("hoehen", t)

    # Denkmale (Polygon enthält den Innenpunkt des Gebäudes)
    t = time.time()
    denkmale = []
    for f in quellen.lesen(zwischen, "denkmale"):
        polygone = polygone_aus(f["geometry"])
        if not polygone:
            continue
        w, s, o, n = rahmen_von(polygone)
        if ausschnitt and not (o >= ausschnitt[0] and w <= ausschnitt[2] and n >= ausschnitt[1] and s <= ausschnitt[3]):
            continue
        denkmale.append({"id": f["properties"].get("id"), "typ": text(f["properties"].get("typ"), 40), "polygone": polygone,
                         "west": w, "sued": s, "ost": o, "nord": n})
    rd = raster_bauen(denkmale, 0.005)
    denkmal_zu = set()
    for i, h in enumerate(haupt):
        for d in treffer_punkt(h["innen"], rd, denkmale):
            denkmal_zu.add((h["uuid"], denkmale[d]["id"]))
    log(f"  Denkmale: {len(denkmale)} Flächen, {len(denkmal_zu)} Gebäude-Zuordnungen")
    schritt("denkmale", t)

    # Adressen
    t = time.time()
    adressen = defaultdict(list)
    ohne_adresse = 0
    for f in quellen.lesen(zwischen, "adressen"):
        p = f["properties"]
        punkt = punkt_aus(f["geometry"])
        if not punkt:
            continue
        if ausschnitt and not (ausschnitt[0] <= punkt[0] <= ausschnitt[2] and ausschnitt[1] <= punkt[1] <= ausschnitt[3]):
            continue
        treffer = treffer_punkt(punkt, rh, haupt)
        if not treffer:
            ohne_adresse += 1
            continue
        i = min(treffer, key=lambda k: haupt[k]["flaeche"] or 1e12)
        if haupt[i]["gfk"] == OBDACHLOSENHEIM:
            continue
        adressen[i].append((text(p.get("str_name"), 80), f"{p.get('hnr') or ''}{p.get('hnr_zusatz') or ''}".strip() or None,
                            text(p.get("plz"), 10), text(p.get("ort_name"), 60), text(p.get("qualitaet"), 20)))
    log(f"  Adressen: {sum(len(v) for v in adressen.values())} Punkte in {len(adressen)} Gebäuden, {ohne_adresse} außerhalb von Gebäuden")
    schritt("adressen", t)

    # Einrichtungen und Photovoltaik
    t = time.time()
    einrichtungen = einrichtungen_sammeln(zwischen)
    if ausschnitt:
        einrichtungen = [e for e in einrichtungen if ausschnitt[0] <= e["punkt"][0] <= ausschnitt[2] and ausschnitt[1] <= e["punkt"][1] <= ausschnitt[3]]
    zuordnungsarten = Counter()
    for e in einrichtungen:
        if e.get("grob"):
            e["alkis_index"], e["zuordnung"] = None, "strasse"
        else:
            e["alkis_index"], e["zuordnung"] = haus_finden(e["punkt"], e.get("strasse"), e.get("hausnr"), haupt, rh,
                                                            EINRICHTUNG_GRUPPE.get(e["art"]))
        zuordnungsarten[(e["art"], e["zuordnung"])] += 1
    pvs = pv_sammeln(zwischen)
    if ausschnitt:
        pvs = [p for p in pvs if ausschnitt[0] <= p["punkt"][0] <= ausschnitt[2] and ausschnitt[1] <= p["punkt"][1] <= ausschnitt[3]]
    for p in pvs:
        strasse, hnr = anschrift_teilen(p["strasse"] or "")
        p["alkis_index"], p["zuordnung"] = haus_finden(p["punkt"], strasse, hnr, haupt, rh)
    log(f"  Einrichtungen: {len(einrichtungen)}, PV: {len(pvs)}")
    schritt("einrichtungen", t)

    # Zensus
    t = time.time()
    zensus = zensus_lesen(zwischen, haupt, log) if zensus_stand else []
    schritt("zensus", t)

    # Eingänge
    t = time.time()
    eingaenge = umfeld["eingaenge"]
    klassen = eingaenge_klassifizieren(eingaenge, haupt_bauten, rb)
    log(f"  Eingänge: {len(klassen)} Knoten klassifiziert: {dict(Counter(k[1] for k in klassen))}")
    schritt("eingaenge", t)

    # Feuerwehrbezug
    t = time.time()
    objekte, abstaende, umfeld_zaehler = umfeld_bauen(haupt_bauten, rb, umfeld, log)
    schritt("umfeld", t)

    # ---------- schreiben ----------
    t = time.time()
    endgueltig = Path(ziel)
    ziel = endgueltig.with_name(endgueltig.name + ".neu")  # erst am Ende umbenennen: nie eine halbe Datei
    if ziel.exists():
        ziel.unlink()
    db = sqlite3.connect(ziel)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO funktionen VALUES (?, ?, ?)", [(g, n, GRUPPEN.get(g)) for g, n in sorted(funktionen.items())])
    db.executemany("INSERT INTO bauweisen VALUES (?, ?)", sorted(bauweisen.items()))
    teile_je = defaultdict(list)
    for tt in teile:
        if tt["haupt"] is not None:
            teile_je[tt["haupt"]].append(tt)
    kataster, teil_zeilen = [], []
    for i, h in enumerate(haupt):
        j, guete = beste.get(i, (None, None))
        sol = solar.get(i, {})
        hoehe = hoehen.get(i, {})
        ts = teile_je.get(i, [])
        t_og = max((tt["og"] for tt in ts if tt["og"] is not None), default=None)
        t_ug = max((tt["ug"] for tt in ts if tt["ug"] is not None), default=None)
        for tt in ts:
            hohe = (h["og"] or 0) < (tt["og"] or 0) or (h["ug"] or 0) < (tt["ug"] or 0)
            if hohe:
                ht = hoehen_teile.get(tt["uuid"], {})
                teil_zeilen.append((tt["uuid"], h["uuid"], tt["bat"], tt["bat_name"], tt["og"], tt["ug"], ht.get("hoehe") and round(ht["hoehe"], 1),
                                    text(ht.get("geschosse"), 20), round(tt["innen"][1], 7), round(tt["innen"][0], 7),
                                    round(tt["flaeche"] or 0, 1) or None))
        lage = adresse_ohne_nummer(h["gfk"], h["lage"])
        kataster.append((h["uuid"], haupt_bauten[j]["id"] if j is not None else None, guete, round(h["innen"][1], 7), round(h["innen"][0], 7),
                         zelle(h["innen"][1], h["innen"][0]), round(h["flaeche"] or 0, 1) or None, h["gfk"], h["name"], h["baw"],
                         1 if h["ofl"] == 1200 else None, lage, h["og"], h["ug"], t_og, t_ug,
                         1 if any(tt["bat"] == 1300 for tt in ts) else None,
                         sol.get("anzahl_obergeschosse"), sol.get("anzahl_untergeschosse"),
                         None if not sol else int(bool(sol.get("ist_hochhaus"))), None if not sol else int(bool(sol.get("ist_denkmal"))),
                         text(sol.get("denkmaltyp"), 40), text(sol.get("gebaeudebezeichnung"), 120), sol.get("gebaeudefunktion_schluessel"),
                         hoehe.get("hoehe") and round(hoehe["hoehe"], 1), text(hoehe.get("geschosse"), 20), text(hoehe.get("dachart_txt"), 40),
                         text(hoehe.get("grundrissaktualitaet"), 10), len(adressen.get(i, ())) or None))
    db.executemany("INSERT INTO kataster VALUES (" + ",".join("?" * 29) + ")", kataster)
    db.executemany("INSERT INTO kataster_teil VALUES (?,?,?,?,?,?,?,?,?,?,?)", teil_zeilen)
    db.executemany("INSERT INTO zuordnung VALUES (?, ?, ?)", [(haupt[i]["uuid"], haupt_bauten[j]["id"], g) for (i, j), g in paare.items()])
    db.executemany("INSERT INTO adresse VALUES (?, ?, ?, ?, ?, ?)", [(haupt[i]["uuid"], *a) for i, liste in adressen.items() for a in liste])
    db.executemany("INSERT OR IGNORE INTO denkmal VALUES (?, ?)", [(d["id"], d["typ"]) for d in denkmale])
    db.executemany("INSERT INTO denkmal_zu VALUES (?, ?)", sorted(denkmal_zu))
    zeilen = []
    for e in einrichtungen:
        i = e.get("alkis_index")
        j = beste.get(i, (None, None))[0] if i is not None else None
        zeilen.append((e["art"], e.get("name"), e.get("traeger"), e.get("plaetze"), e.get("plaetze_art"), e.get("strasse"), e.get("hausnr"),
                       e.get("plz"), e.get("ortsteil"), e.get("bezirk"), e.get("telefon"), e.get("email"), e.get("web"),
                       round(e["punkt"][1], 6 if e.get("grob") else 7), round(e["punkt"][0], 6 if e.get("grob") else 7),
                       zelle(e["punkt"][1], e["punkt"][0]), haupt_bauten[j]["id"] if j is not None else None,
                       haupt[i]["uuid"] if i is not None else None, e["zuordnung"],
                       json.dumps({k: v for k, v in (e.get("details") or {}).items() if v not in (None, "")}, ensure_ascii=False) or None,
                       e["quelle"]))
    db.executemany("INSERT INTO einrichtung (art, name, traeger, plaetze, plaetze_art, strasse, hausnr, plz, ortsteil, bezirk, telefon, email, "
                   "web, breite, laenge, zelle, gid, alkis, zuordnung, details, quelle) VALUES (" + ",".join("?" * 21) + ")", zeilen)
    zeilen = []
    for p in pvs:
        i = p.get("alkis_index")
        j = beste.get(i, (None, None))[0] if i is not None else None
        zeilen.append((p["leistung"], p["jahr"], p["module"], p["ausrichtung"], p["nutzung"], p["liegenschaft"], p["institution"], p["strasse"],
                       p["plz"], round(p["punkt"][1], 7), round(p["punkt"][0], 7), zelle(p["punkt"][1], p["punkt"][0]),
                       haupt_bauten[j]["id"] if j is not None else None, haupt[i]["uuid"] if i is not None else None, p["zuordnung"],
                       p["quelle"]))
    db.executemany("INSERT INTO pv (leistung_kwp, jahr, module, ausrichtung, nutzung, liegenschaft, institution, strasse, plz, breite, laenge, "
                   "zelle, gid, alkis, zuordnung, quelle) VALUES (" + ",".join("?" * 16) + ")", zeilen)
    db.executemany("INSERT INTO zensus_gitter VALUES (" + ",".join("?" * 24) + ")", zensus)
    db.executemany("INSERT INTO eingang_klasse VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", klassen)
    db.executemany("INSERT INTO umfeld_objekt VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [(o["id"], o["art"], o["osm"], o["ref"], o["name"], o["breite"], o["laenge"], o["zelle"], o["hoehe_max"],
                     o["breite_max"], o["sperre"], o["details"], o["form"]) for o in objekte])
    db.executemany("INSERT INTO umfeld VALUES (?, ?, ?, ?)", abstaende)
    db.executescript(INDIZES)

    # Quellen, Felder, Info
    q_rows = []
    for name, q in quellen.QUELLEN.items():
        s = quellen.stand(zwischen, name)
        if not s:
            continue
        q_rows.append((name, q["titel"], s["dienst"] + " (" + q["typ"] + ")", q["lizenz"],
                       "freiwillig: Geoportal Berlin / " + q["titel"], s["abgerufen"], s["anzahl"], None))
    for name, z in zensus_stand.items():
        q_rows.append(("zensus_" + name, z["titel"], quellen.ZENSUS_URL + z["datei"], "dl-de/by-2-0",
                       f"Pflicht: © Statistische Ämter des Bundes und der Länder, {z['jahr']}; Werte durch Geheimhaltungsverfahren verändert",
                       z["abgerufen"], None, None))
    pbf_stand = time.strftime("%Y-%m-%d", time.localtime(Path(pbf).stat().st_mtime))
    q_rows.append(("osm", "OpenStreetMap – Gebäudeumrisse, Eingänge, Hydranten, Zufahrten", Path(pbf).name, "ODbL 1.0",
                   "Pflicht: © OpenStreetMap-Mitwirkende", pbf_stand, None, None))
    db.executemany("INSERT INTO quellen VALUES (?, ?, ?, ?, ?, ?, ?, ?)", q_rows)
    db.executemany("INSERT INTO felder VALUES (?, ?, ?, ?)", FELDER)
    anzahl = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in
              ("kataster", "kataster_teil", "zuordnung", "adresse", "denkmal", "einrichtung", "pv", "zensus_gitter", "eingang_klasse",
               "umfeld_objekt", "umfeld")}
    info = {"fassung": str(FASSUNG), "variante": "voll", "erzeugt": time.strftime("%Y-%m-%d %H:%M"), "land": "berlin", "quellen": Path(pbf).name,
            "zelle_grad": str(geo.ZELLE_GRAD), "lizenz": "siehe Tabelle quellen: Geoportal Berlin dl-de/zero-2.0; Zensus dl-de/by-2.0; "
            "OSM ODbL 1.0", "ausschnitt": json.dumps(ausschnitt) if ausschnitt else "", "dauer_s": str(round(time.time() - start)),
            "zeiten_s": json.dumps(zeiten), "zuordnung_arten": json.dumps({f"{a}/{z}": n for (a, z), n in zuordnungsarten.items()}),
            "umfeld": json.dumps(umfeld_zaehler), **{f"anzahl_{k}": str(v) for k, v in anzahl.items()}}
    info["abdeckung"] = json.dumps(abdeckung(db), ensure_ascii=False)
    if gebaeude and Path(gebaeude).is_file():
        info["probe_gebaeude_mbtiles"] = json.dumps(kachel_probe(db, gebaeude))
        log(f"  Probe gegen gebaeude.mbtiles: {info['probe_gebaeude_mbtiles']}")
    db.executemany("INSERT INTO info VALUES (?, ?)", info.items())
    db.commit()
    db.execute("VACUUM")
    db.close()
    ziel.replace(endgueltig)
    ziel = endgueltig
    schritt("schreiben", t)
    if schlank:
        # Schalter: gleicher Inhalt in kompakter Form (objektakte_schlank.py); Ansichten tragen die Namen der vollen Tabellen
        voll = endgueltig.with_name(endgueltig.name + ".voll")
        endgueltig.replace(voll)
        info["groesse_voll_mb"] = round(voll.stat().st_size / 1048576, 1)
        info["schlank_zeilen"] = json.dumps(schlank_machen(voll, endgueltig, log=log))
        voll.unlink()
        info["variante"] = "schlank"
    info["dauer_s"] = str(round(time.time() - start))
    if bericht:
        Path(bericht).write_text(bericht_text(ziel, info), encoding="utf-8")
    return info


def akte_lesen(db, alkis):
    """Alles, was die Akte für ein Haus zeigt, als Wörterbuch – dieselben Abfragen für die volle und die schlanke Datei
    (die Tafel und der Vergleich beider Varianten nutzen das). Ohne den OSM-Teil der Akte (Kacheln der App)."""
    db.row_factory = sqlite3.Row
    try:
        def zeilen(sql, *par):
            return [dict(r) for r in db.execute(sql, par)]
        k = zeilen("SELECT * FROM kataster WHERE alkis = ?", alkis)
        if not k:
            return None
        k = k[0]
        gid = k["gid"]
        haus = {"kataster": k,
                "funktion": zeilen("SELECT name, gruppe FROM funktionen WHERE gfk = ?", k["funktion"]),
                "bauweise": zeilen("SELECT name FROM bauweisen WHERE baw = ?", k["bauweise"]),
                "teile": zeilen("SELECT * FROM kataster_teil WHERE alkis = ? ORDER BY teil", alkis),
                "adressen": zeilen("SELECT * FROM adresse WHERE alkis = ? ORDER BY strasse, hausnr", alkis),
                "denkmale": zeilen("SELECT d.id, d.typ FROM denkmal_zu z JOIN denkmal d ON d.id = z.denkmal WHERE z.alkis = ? ORDER BY d.id", alkis),
                "paare": zeilen("SELECT gid, guete FROM zuordnung WHERE alkis = ? ORDER BY gid", alkis),
                "einrichtungen": zeilen("SELECT * FROM einrichtung WHERE alkis = ? OR gid = ? ORDER BY id", alkis, gid),
                "pv": zeilen("SELECT * FROM pv WHERE alkis = ? OR gid = ? ORDER BY id", alkis, gid),
                "umfeld": zeilen("""SELECT o.*, u.abstand, u.richtung FROM umfeld u JOIN umfeld_objekt o ON o.id = u.objekt
                                    WHERE u.gid = ? ORDER BY o.art, u.abstand, o.id""", gid),
                "eingaenge": zeilen("SELECT * FROM eingang_klasse WHERE gid = ? ORDER BY id", gid)}
        # Gebiet: Zensus-Zelle (nie dem Haus zugeordnet) und U-Bahn-Zugänge in der Nähe
        b, l = k["breite"], k["laenge"]
        haus["zensus"] = zeilen("""SELECT * FROM zensus_gitter WHERE ABS(breite - ?) < 0.0006 AND ABS(laenge - ?) < 0.0009
                                   ORDER BY (breite - ?) * (breite - ?) + (laenge - ?) * (laenge - ?) LIMIT 1""", b, l, b, b, l, l)
        haus["u_bahn"] = zeilen("SELECT * FROM eingang_klasse WHERE klasse = 'u_bahn' AND ABS(breite - ?) < 0.0012 AND ABS(laenge - ?) < 0.002 "
                                "ORDER BY id", b, l)
        return haus
    finally:
        db.row_factory = None


def abdeckung(db):
    """Anteil gefüllter Felder je Tabelle in Prozent."""
    ergebnis = {}
    for tabelle, felder in (("kataster", None), ("einrichtung", None), ("pv", None), ("zensus_gitter", None)):
        spalten = [r[1] for r in db.execute(f"PRAGMA table_info({tabelle})")]
        n = db.execute(f"SELECT COUNT(*) FROM {tabelle}").fetchone()[0]
        if not n:
            continue
        zeile = db.execute("SELECT " + ", ".join(f"COUNT({s})" for s in spalten) + f" FROM {tabelle}").fetchone()
        ergebnis[tabelle] = {"zeilen": n, "felder": {s: round(100 * c / n, 1) for s, c in zip(spalten, zeile)}}
    return ergebnis


def bericht_text(ziel, info):
    ab = json.loads(info["abdeckung"])
    zeilen = [f"# Objektakte Berlin – {info['erzeugt']}", "",
              f"Größe: {Path(ziel).stat().st_size / 1e6:.1f} MB"
              + (f" (volle Variante {info['groesse_voll_mb']} MB)" if info.get("variante") == "schlank" else "") + f" · Laufzeit {info['dauer_s']} s · Schritte {info['zeiten_s']}", ""]
    if info.get("variante") == "schlank":
        zeilen += ["Zeilen und Abdeckung unten gelten für die volle Variante vor dem Verkleinern (in der schlanken Datei fehlen Häuser ohne "
                   "Haus der App, siehe docs/pakete-format.md).", ""]
    for k, v in info.items():
        if k.startswith("anzahl_"):
            zeilen.append(f"- {k[7:]}: {v}")
    for tabelle, d in ab.items():
        zeilen += ["", f"## Abdeckung {tabelle} ({d['zeilen']} Zeilen)", "", "| Feld | % gefüllt |", "|---|---|"]
        zeilen += [f"| {s} | {p} |" for s, p in d["felder"].items()]
    return "\n".join(zeilen) + "\n"


def main():
    argumente, optionen, i = [], {}, 1
    while i < len(sys.argv):
        a = sys.argv[i]
        if a in ("--zwischen", "--bericht", "--ausschnitt", "--gebaeude"):
            optionen[a] = sys.argv[i + 1]
            i += 2
        elif a.startswith("--"):
            optionen[a] = True
            i += 1
        else:
            argumente.append(a)
            i += 1
    if len(argumente) != 2 or "--zwischen" not in optionen:
        sys.exit(__doc__)
    ausschnitt = [float(x) for x in optionen["--ausschnitt"].split(",")] if "--ausschnitt" in optionen else None
    info = bauen(argumente[0], argumente[1], optionen["--zwischen"], ausschnitt, optionen.get("--bericht"),
                 netz="--ohne-netz" not in optionen, gebaeude=optionen.get("--gebaeude"), schlank="--voll" not in optionen)
    print(f"  Objektakte: {Path(argumente[1]).stat().st_size / 1e6:.1f} MB, {info['dauer_s']} s")


if __name__ == "__main__":
    main()
