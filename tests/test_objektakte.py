"""werkzeuge/objektakte.py (W111, Paket O-Daten): Geometrie, Zuordnung ALKIS ↔ Haus der App, Eingangsklassen, Einrichtungen
(Datenschutzregeln), Photovoltaik-Filter, Feuerwehrbezug und das Schreiben der Datei samt Prüfung durch pruefen.py.
Erfundene Beispiele, ohne Netz, ohne Rohdaten und ohne pyosmium.

    python3 -m unittest discover -s tests
"""

import gzip
import json
import math
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
import objektakte as oa  # noqa: E402
import objektakte_geo as geo  # noqa: E402
import objektakte_osm as osm  # noqa: E402
import objektakte_quellen as quellen  # noqa: E402
import objektakte_schlank as schlank  # noqa: E402
import pruefen  # noqa: E402

# Ein erfundener Block um (13,40; 52,50): Häuser als Rechtecke in Metern von diesem Punkt
LON, LAT = 13.40, 52.50


def rechteck(w, s, o, n):
    return [[(w, s), (o, s), (o, n), (w, n), (w, s)]]


def ort(dx, dy):
    """Punkt dx Meter östlich, dy Meter nördlich von (LON, LAT)."""
    return LON + dx / (111320 * math.cos(math.radians(LAT))), LAT + dy / 111320


def feld(polygon):
    return osm.packen(polygon)


def alkis_haus(uuid, polygon, gfk=1010, og=3, ug=None, lage="Beispielstraße 12", hnr="12", name=None, bauweise=None):
    polygone = [feld(polygon)]
    w, s, o, n = oa.rahmen_von(polygone)
    return {"uuid": uuid, "polygone": polygone, "west": w, "sued": s, "ost": o, "nord": n, "og": og, "ug": ug,
            "flaeche": oa.flaeche_von(polygone), "gfk": gfk, "name": name, "baw": bauweise, "ofl": None, "lage": lage, "hnr": hnr,
            "innen": oa.innen_von(polygone)}


def osm_haus(kennung, polygon, bauart=None):
    polygone = [feld(polygon)]
    w, s, o, n = oa.rahmen_von(polygone)
    return {"id": kennung, "osm": kennung // 4, "relation": bool(kennung & 1), "bauart": bauart, "polygone": polygone,
            "west": w, "sued": s, "ost": o, "nord": n, "innen": oa.innen_von(polygone), "teil": False,
            "flaeche": oa.flaeche_von(polygone)}


class Geometrie(unittest.TestCase):
    def test_innenpunkt_der_l_form_liegt_drin(self):
        l_form = [[(0.0, 0.0), (3.0, 0.0), (3.0, 1.0), (1.0, 1.0), (1.0, 3.0), (0.0, 3.0), (0.0, 0.0)]]
        p = geo.innenpunkt(l_form)
        self.assertTrue(geo.im_polygon(p, l_form))

    def test_innenpunkt_u_form_mit_schwerpunkt_ausserhalb(self):
        u_form = [[(0.0, 0.0), (5.0, 0.0), (5.0, 5.0), (4.0, 5.0), (4.0, 1.0), (1.0, 1.0), (1.0, 5.0), (0.0, 5.0), (0.0, 0.0)]]
        p = geo.innenpunkt(u_form)
        self.assertTrue(geo.im_polygon(p, u_form))

    def test_hof_zaehlt_nicht(self):
        mit_hof = [[(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0), (0.0, 0.0)], [(1.0, 1.0), (3.0, 1.0), (3.0, 3.0), (1.0, 3.0), (1.0, 1.0)]]
        gepackt = osm.packen(mit_hof)
        self.assertFalse(geo.im_polygon_flach((2.0, 2.0), gepackt))
        self.assertTrue(geo.im_polygon_flach((0.5, 0.5), gepackt))
        self.assertTrue(geo.im_polygon_flach((0.5, 0.5), gepackt) == geo.im_polygon((0.5, 0.5), mit_hof))

    def test_abstand_und_peilung(self):
        a, b = (LON, LAT), (LON, LAT + 0.001)
        self.assertAlmostEqual(geo.abstand_m(a, b), 111.3, delta=0.5)
        self.assertAlmostEqual(geo.peilung(a, b), 0.0, delta=0.5)
        self.assertAlmostEqual(geo.peilung(a, (LON + 0.001, LAT)), 90.0, delta=0.5)

    def test_abstand_zum_umriss(self):
        quadrat = rechteck(LON, LAT, LON + 0.0001, LAT + 0.0001)
        d, _p = geo.abstand_kante_m((LON + 0.0001 + 0.0001, LAT + 0.00005), quadrat)
        self.assertAlmostEqual(d, 0.0001 * 111320 * 0.6129, delta=0.3)  # 0,0001° Länge bei 52,5° ≈ 6,8 m

    def test_gitter_hin_und_zurueck(self):
        e, n = geo.laea_vor(13.3777, 52.5163)
        self.assertTrue(4_549_000 < e < 4_551_000 and 3_272_000 < n < 3_274_000)
        lon, lat = geo.laea_rueck(e, n)
        self.assertAlmostEqual(lon, 13.3777, places=6)
        self.assertAlmostEqual(lat, 52.5163, places=6)

    def test_raster_findet_nur_nahe(self):
        r = geo.Raster(0.001)
        r.einfuegen(1, 13.400, 52.500, 13.401, 52.501)
        r.einfuegen(2, 13.500, 52.500, 13.501, 52.501)
        self.assertEqual(r.suche((13.4005, 52.5005)), [1])
        self.assertEqual(r.suche((13.45, 52.5)), [])
        self.assertEqual(r.umkreis((13.4012, 52.5005), 50), [1])

    def test_zelle_wie_eingaenge(self):
        self.assertEqual(geo.zelle(52.5184592, 13.4063145), 1050302681)


class Anschriften(unittest.TestCase):
    def test_teilen(self):
        self.assertEqual(oa.anschrift_teilen("Neumannstraße 65 "), ("Neumannstraße", "65"))
        self.assertEqual(oa.anschrift_teilen("Rathausstraße 15 A"), ("Rathausstraße", "15 A"))
        self.assertEqual(oa.anschrift_teilen("Alt-Moabit"), ("Alt-Moabit", ""))
        self.assertEqual(oa.anschrift_teilen("Sudermannstraße 120D"), ("Sudermannstraße", "120D"))

    def test_normalisieren(self):
        self.assertEqual(oa.norm_strasse("Albrechtstr."), oa.norm_strasse("Albrechtstraße"))
        self.assertEqual(oa.norm_hnr("12 a"), oa.norm_hnr("12A"))

    def test_obdachlosenheim_nur_strasse(self):
        self.assertEqual(oa.adresse_ohne_nummer(3064, "Beispielstraße 12"), "Beispielstraße")
        self.assertEqual(oa.adresse_ohne_nummer(1010, "Beispielstraße 12"), "Beispielstraße 12")


class Zuordnung(unittest.TestCase):
    def aufbau(self):
        # ALKIS: A = Haus, B = Block aus zwei Häusern (in OSM zwei Einzelhäuser), C = ohne OSM-Gegenstück
        a = alkis_haus("A", rechteck(*ort(0, 0), *ort(10, 10)))
        b = alkis_haus("B", rechteck(*ort(20, 0), *ort(60, 10)))
        c = alkis_haus("C", rechteck(*ort(65, 0), *ort(75, 10)))
        haupt = [a, b, c]
        osm_a = osm_haus(4001, rechteck(*ort(0, 0), *ort(10, 10)))
        osm_b1 = osm_haus(4005, rechteck(*ort(20, 0), *ort(30, 10)))
        osm_b2 = osm_haus(4009, rechteck(*ort(30, 0), *ort(38, 10)))
        bauten = [osm_a, osm_b1, osm_b2]
        return haupt, oa.raster_bauen(haupt), bauten, oa.raster_bauen(bauten)

    def test_paare_und_guete(self):
        haupt, rh, bauten, rb = self.aufbau()
        paare = oa.paare_bilden(haupt, rh, bauten, rb)
        self.assertEqual(paare[(0, 0)], 2)                 # gleiches Haus: gegenseitig
        self.assertEqual(paare[(1, 1)], 1)                 # Block ↔ Einzelhaus: einseitig
        self.assertEqual(paare[(1, 2)], 1)
        self.assertFalse(any(i == 2 for i, _j in paare))   # C hat kein Haus der App
        beste = oa.bestes_paar(paare, haupt, bauten)
        self.assertEqual(beste[0], (0, 2))
        self.assertNotIn(2, beste)

    def test_bauteil_gehoert_zum_haus_darum(self):
        haupt, rh, _b, _rb = self.aufbau()
        teil = {"innen": ort(5, 5), "uuid": "T"}
        oa.teile_zuordnen(haupt, [teil], rh)
        self.assertEqual(teil["haupt"], 0)
        draussen = {"innen": ort(500, 500), "uuid": "U"}
        oa.teile_zuordnen(haupt, [draussen], rh)
        self.assertIsNone(draussen["haupt"])

    def test_haus_finden_punkt_adresse_nah(self):
        haupt, rh, _b, _rb = self.aufbau()
        i, art = oa.haus_finden(ort(5, 5), None, None, haupt, rh)
        self.assertEqual((i, art), (0, "punkt"))
        # Punkt 30 m vor dem Haus (mehr als 25 m), Anschrift stimmt (Beispielstraße 12 → Haus A)
        i, art = oa.haus_finden(ort(5, -30), "Beispielstr.", "12", haupt, rh)
        self.assertEqual((i, art), (0, "adresse"))
        # ohne Anschrift: nächstes Haus bis 25 m (3 m daneben)
        i, art = oa.haus_finden(ort(-3, 5), None, None, haupt, rh)
        self.assertEqual((i, art), (0, "nah"))
        i, art = oa.haus_finden(ort(-300, 5), None, None, haupt, rh)
        self.assertEqual((i, art), (None, "keine"))


class Eingaenge(unittest.TestCase):
    def test_klassen(self):
        k = oa.eingang_klasse
        self.assertEqual(k({"entrance": "yes", "railway": "subway_entrance", "ref": "A", "name": "Rotes Rathaus"}, "fern")[0], "u_bahn")
        self.assertEqual(k({"railway": "train_station_entrance"}, "an_wand")[0], "u_bahn")
        self.assertEqual(k({"entrance": "yes", "subway": "yes"}, "an_wand")[0], "u_bahn")
        self.assertEqual(k({"entrance": "emergency", "door": "trapdoor", "access": "no"}, "fern")[0], "notausgang")
        self.assertEqual(k({"entrance": "exit"}, "an_wand")[0], "ausgang")
        self.assertEqual(k({"entrance": "yes", "addr:housenumber": "24"}, "innen")[0], "adresspunkt")
        self.assertEqual(k({"entrance": "room"}, "innen")[0], "innen")
        self.assertEqual(k({"entrance": "yes"}, "fern")[0], "ohne_haus")
        self.assertEqual(k({"entrance": "main"}, "an_wand")[0], "tuer")
        self.assertEqual(k({"entrance": "yes"}, "frei")[0], "tuer")

    def test_lage_am_haus(self):
        bauten = [osm_haus(4001, rechteck(*ort(0, 0), *ort(100, 100)))]
        rb = oa.raster_bauen(bauten)
        eingaenge = [
            {"osm": 1, "lon": ort(0, 50)[0], "lat": ort(0, 50)[1], "tags": {"entrance": "main"}},                 # an der Wand
            {"osm": 2, "lon": ort(50, 50)[0], "lat": ort(50, 50)[1], "tags": {"entrance": "yes", "addr:housenumber": "5"}},  # mitten im Haus
            {"osm": 3, "lon": ort(-3, 50)[0], "lat": ort(-3, 50)[1], "tags": {"entrance": "yes"}},                # 3 m vor der Wand → frei
            {"osm": 4, "lon": ort(-300, 50)[0], "lat": ort(-300, 50)[1], "tags": {"entrance": "yes"}},            # weit weg
            {"osm": 5, "lon": ort(0, 50)[0], "lat": ort(0, 50)[1], "tags": {"railway": "subway_entrance"}},
        ]
        zeilen = {z[0]: z for z in oa.eingaenge_klassifizieren(eingaenge, bauten, rb)}
        self.assertEqual(zeilen[1][1:4], ("tuer", "entrance=main", "an_wand"))
        self.assertEqual(zeilen[1][5], 4001)
        self.assertEqual(zeilen[2][1], "adresspunkt")
        self.assertEqual(zeilen[3][1:4:2], ("tuer", "frei"))
        self.assertEqual(zeilen[4][1], "ohne_haus")
        self.assertIsNone(zeilen[4][5])
        self.assertEqual(zeilen[5][1], "u_bahn")
        self.assertEqual(zeilen[5][6:8], (round(ort(0, 50)[1], 7), round(ort(0, 50)[0], 7)))   # Lage steht in der Zeile


class Quellen(unittest.TestCase):
    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.ordner)

    def seite(self, name, features):
        (self.ordner / name).mkdir(exist_ok=True)
        (self.ordner / name / "00000000.json.gz").write_bytes(gzip.compress(json.dumps(features).encode()))

    def punkt(self, lon, lat, **eigenschaften):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": eigenschaften}

    def test_unterkunft_nur_strasse_und_grobe_lage(self):
        self.seite("unterkuenfte", [self.punkt(13.33588376, 52.4727108, strasse="Beispielstraße", plaetze=309, betriebsart="GU",
                                               bezirk="Mitte", ortsteil="Mitte", gebaeudetyp="Bestandsgebäude")])
        liste = oa.einrichtungen_sammeln(self.ordner)
        self.assertEqual(len(liste), 1)
        u = liste[0]
        self.assertEqual((u["art"], u["strasse"], u["hausnr"], u["plaetze"]), ("unterkunft", "Beispielstraße", None, 309))
        self.assertGreater(geo.abstand_m(u["punkt"], (13.33588376, 52.4727108)), 0.5)   # nicht die genaue Lage
        self.assertLess(geo.abstand_m(u["punkt"], (13.33588376, 52.4727108)), 200)
        self.assertTrue(u["grob"])

    def test_kontakt_nur_von_einrichtungen(self):
        self.seite("schulen", [self.punkt(13.4, 52.5, schulname="Beispielschule", traeger="oeffentlich", strasse="Musterweg",
                                          hausnr="3", plz="12345", telefon="+49 30 1", email="info@beispielschule.example",
                                          internet="https://beispielschule.example", schulart="Grundschule")])
        s = oa.einrichtungen_sammeln(self.ordner)[0]
        self.assertEqual((s["art"], s["telefon"], s["email"]), ("schule", "+49 30 1", "info@beispielschule.example"))

    def test_krankenhaus_betten_und_pflege_plaetze(self):
        self.seite("krankenhaus_plan", [self.punkt(13.4, 52.5, kkh_standort="Beispielklinik", kkh="Träger", gc_strasse="Musterweg",
                                                   gc_haus="5 - 11", gc_plz="12345", betten_insgesamt="415")])
        self.seite("pflege_voll", [self.punkt(13.41, 52.5, einrichtung_name="Haus Beispiel", gc_strasse="Sudermannstraße 120D",
                                              platzzahl=52, traegername="Träger", gc_plz="12345")])
        liste = {e["art"]: e for e in oa.einrichtungen_sammeln(self.ordner)}
        self.assertEqual((liste["krankenhaus"]["plaetze"], liste["krankenhaus"]["plaetze_art"]), (415, "Betten"))
        self.assertEqual((liste["pflege"]["plaetze"], liste["pflege"]["strasse"], liste["pflege"]["hausnr"]),
                         (52, "Sudermannstraße", "120D"))

    def test_pv_regel(self):
        def pv(art, **p):
            return {"type": "Feature", "geometry": {"type": "MultiPoint", "coordinates": [[13.4, 52.5]]}, "properties": p}
        self.seite("pv_oeh", [pv("oeh", strasse_flur_lang="Neumannstraße 65 ", inst_leistung=32.4, inbetriebnahme=2009,
                                 name_liegenschaft="Grundschule Beispiel", nutzung_liegenschaft="Schule", institution="Bezirksamt",
                                 anzahl_der_module=144, betriebsstatus="In Betrieb", plz=13189)])
        self.seite("pv_gross", [
            pv("g", strasse_flur_lang="Neumannstraße 65", inst_leistung=32.4, enh_nutzungsbereich="Öffentliches Gebäude"),   # doppelt
            pv("g", strasse_flur_lang="Gewerbering 1", inst_leistung=120.0, enh_nutzungsbereich="Gewerbe, Handel und Dienstleistungen"),
            pv("g", strasse_flur_lang="Wohnweg 7", inst_leistung=40.0, enh_nutzungsbereich="Haushalt"),                      # privat
            pv("g", strasse_flur_lang="Feldweg 2", inst_leistung=60.0, enh_nutzungsbereich="Landwirtschaft"),
            pv("g", strasse_flur_lang="Irgendwo 3", inst_leistung=60.0, enh_nutzungsbereich=None)])
        liste = oa.pv_sammeln(self.ordner)
        self.assertEqual(sorted(p["strasse"] for p in liste), ["Gewerbering 1", "Neumannstraße 65"])
        for p in liste:
            self.assertNotIn("betreiber", " ".join(map(str, p.keys())).lower())

    def test_pv_betreiber_wird_nicht_abgerufen(self):
        for name in ("pv_oeh", "pv_gross"):
            self.assertNotIn("betreiber", quellen.QUELLEN[name]["eigenschaften"])
        url = quellen.url_seite(quellen.QUELLEN["pv_oeh"], 0)
        self.assertNotIn("betreiber", url)

    def test_zensus_zeilen_und_wert_null(self):
        import zipfile
        (self.ordner / "zensus").mkdir()
        z = quellen.ZENSUS["einwohner"]
        with zipfile.ZipFile(self.ordner / "zensus" / z["zip"], "w") as zf:
            zf.writestr(z["csv"], "GITTER_ID_100m;x_mp_100m;y_mp_100m;Einwohner\nCRS3035RES100mN3272700E4550200;4550250;3272750;12\n")
        zeilen = list(quellen.zensus_zeilen(self.ordner, "einwohner"))
        self.assertEqual(zeilen[0][3], "Einwohner")
        self.assertEqual(zeilen[1][3], "12")


class Feuerwehrbezug(unittest.TestCase):
    def test_abstaende_richtung_hoehe(self):
        haus = osm_haus(4001, rechteck(*ort(0, 0), *ort(100, 100)))
        bauten = [haus]
        rb = oa.raster_bauen(bauten)
        hydrant_ost = ort(110.5, 50)               # 10,5 m östlich der Ostwand
        u = {"hydranten": [{"osm": 11, "art": "hydrant", "lon": hydrant_ost[0], "lat": hydrant_ost[1],
                            "tags": {"fire_hydrant:type": "underground", "ref": "H1"}},
                           {"osm": 12, "art": "hydrant", "lon": ort(0, 9000)[0], "lat": ort(0, 9000)[1], "tags": {}}],   # weit weg
             "einspeisung": [{"osm": 13, "lon": ort(50, -15)[0], "lat": ort(50, -15)[1], "tags": {"couplings": "storz"}}],
             "aufstell": [],
             "zufahrten": [{"osm": 14, "linie": [ort(-40, -5), ort(-40, 150)], "tags": {"service": "emergency_access"},
                            "hoehe_max": 3.5, "breite_max": None}],
             "sperren": [(ort(-40, 50)[0], ort(-40, 50)[1], "bollard")], "eingaenge": []}
        objekte, abstaende, z = oa.umfeld_bauen(bauten, rb, u, lambda *_a: None)
        je = {o["art"]: o for o in objekte}
        self.assertEqual(set(je), {"hydrant", "einspeisung", "zufahrt"})
        self.assertEqual(je["zufahrt"]["hoehe_max"], 3.5)
        self.assertEqual(je["zufahrt"]["sperre"], "bollard")
        zeilen = {objekte[o - 1]["art"]: (a, r) for g, o, a, r in abstaende}
        self.assertAlmostEqual(zeilen["hydrant"][0], 10.5, delta=1.5)
        self.assertAlmostEqual(zeilen["hydrant"][1], 90, delta=8)           # Osten
        self.assertEqual(len([1 for g, o, a, r in abstaende if objekte[o - 1]["art"] == "hydrant"]), 1)   # der ferne zählt nicht
        self.assertAlmostEqual(zeilen["zufahrt"][1], 270, delta=10)          # Westen
        self.assertEqual(z["haeuser"], 1)

    def test_kleinbauten_ohne_abstaende(self):
        schuppen = osm_haus(4005, rechteck(*ort(0, 0), *ort(10, 10)), bauart="shed")
        self.assertFalse(oa.haus_relevant(schuppen))
        winzig = osm_haus(4009, rechteck(*ort(0, 0), *ort(5, 5)))
        self.assertFalse(oa.haus_relevant(winzig))
        self.assertTrue(oa.haus_relevant(osm_haus(4013, rechteck(*ort(0, 0), *ort(10, 10)))))


class GanzerLauf(unittest.TestCase):
    """bauen() mit erfundenen Quellen im Zwischenspeicher und erfundenen OSM-Häusern."""

    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.ordner)
        self.zw = self.ordner / "zw"
        self.zw.mkdir()

    def quelle(self, name, features):
        (self.zw / name).mkdir(exist_ok=True)
        (self.zw / name / "00000000.json.gz").write_bytes(gzip.compress(json.dumps(features).encode()))
        info = {"name": name, "titel": name, "dienst": "https://beispiel.invalid/" + name, "typ": name, "lizenz": "dl-de/zero-2.0",
                "anzahl": len(features), "abgerufen": "2026-12-16", "abgerufen_epoch": 1.0}
        (self.zw / name / "fertig.json").write_text(json.dumps(info))

    def geom(self, polygon):
        return {"type": "MultiPolygon", "coordinates": [[[list(p) for p in ring] for ring in polygon]]}

    def daten(self, mehr=False):
        """Schreibt erfundene Quellen in den Zwischenspeicher; gibt (bauten, umfeld) zurück. mehr: Schule, Klinik, Schuppen ohne Haus der App."""
        rathaus = rechteck(*ort(0, 0), *ort(100, 100))
        turm = rechteck(*ort(40, 40), *ort(60, 60))
        heim = rechteck(*ort(300, 0), *ort(350, 50))
        schule = rechteck(*ort(400, 0), *ort(450, 50))
        klinik = rechteck(*ort(500, 0), *ort(560, 60))
        schuppen = rechteck(*ort(700, 0), *ort(705, 5))

        def alk(uuid, poly, art="AX_Gebaeude", **p):
            return {"type": "Feature", "geometry": self.geom(poly),
                    "properties": {"uuid": uuid, "bezeich": art, "shape_area": 100.0, **p}}
        alkis = [
            alk("R", rathaus, gfk=3012, bezgfk="Rathaus", aog=4, aug=None, nam="Beispielrathaus", namlag="Beispielstraße 15", hnr="15"),
            alk("RT", turm, art="AX_Bauteil", bat=1300, bezbat="Hochhausgebäudeteil", aog=18),
            alk("H", heim, gfk=3064, bezgfk="Obdachlosenheim", aog=2, namlag="Musterweg 3", hnr="3")]
        if mehr:
            alkis += [alk("S", schule, gfk=3021, bezgfk="Allgemein bildende Schule", aog=3, aug=1, namlag="Musterweg 5", hnr="5", baw=2100,
                          bezbaw="Freistehend"),
                      alk("K", klinik, gfk=3050, bezgfk="Krankenhaus", aog=6, namlag="Klinikweg 1, 2", hnr="1"),
                      alk("X", schuppen, gfk=2463, bezgfk="Garage", aog=1, namlag="Beispielstraße 99", hnr="99")]
        self.quelle("alkis", alkis)
        self.quelle("solar", [{"type": "Feature", "geometry": None, "properties": {
            "id": 1, "gebaeudepunkt_lon": str(ort(10, 10)[0]), "gebaeudepunkt_lat": str(ort(10, 10)[1]), "anzahl_obergeschosse": 4,
            "anzahl_untergeschosse": 0, "ist_hochhaus": False, "ist_denkmal": True, "denkmaltyp": "Baudenkmal",
            "gebaeudebezeichnung": "Beispielrathaus", "gebaeudefunktion_schluessel": 3012}}])
        self.quelle("hoehen", [{"type": "Feature", "geometry": None, "properties": {
            "gml_id": "R", "hoehe": 30.04, "geschosse": "4", "dachart_txt": "Flachdach", "grundrissaktualitaet": "2020-02-07"}}])
        if not mehr:
            self.quelle("denkmale", [{"type": "Feature", "geometry": self.geom(rathaus), "properties": {"id": "09011264", "typ": "Baudenkmal"}}])
        adressen = [self.punkt(ort(50, 10), hnr=15, hnr_zusatz=None, str_name="Beispielstraße", plz="12345", ort_name="Mitte",
                               qualitaet="Qualitaet A"),
                    self.punkt(ort(320, 20), hnr=3, hnr_zusatz=None, str_name="Musterweg", plz="12345", ort_name="Mitte",
                               qualitaet="Qualitaet A")]
        schulen = [self.punkt(ort(320, 20), schulname="Beispielschule", traeger="oeffentlich", strasse="Musterweg", hausnr="3",
                              telefon="+49 30 1", email="info@beispielschule.example")]
        if mehr:
            adressen += [self.punkt(ort(420, 20), hnr=5, hnr_zusatz=None, str_name="Musterweg", plz="12345", ort_name="Neustadt", qualitaet="Qualitaet A"),
                         self.punkt(ort(520, 20), hnr=1, hnr_zusatz=None, str_name="Klinikweg", plz="12346", ort_name="Neustadt", qualitaet="Qualitaet A"),
                         self.punkt(ort(540, 20), hnr=2, hnr_zusatz=None, str_name="Klinikweg", plz="12346", ort_name="Neustadt", qualitaet="Qualitaet B"),
                         self.punkt(ort(702, 2), hnr=99, hnr_zusatz=None, str_name="Beispielstraße", plz="12345", ort_name="Mitte", qualitaet="Qualitaet A")]
            schulen.append(self.punkt(ort(420, 20), schulname="Zweite Beispielschule", traeger="oeffentlich", strasse="Musterweg", hausnr="5",
                                      telefon="+49 30 2"))
            self.quelle("krankenhaus_plan", [self.punkt(ort(520, 20), kkh_standort="Beispielklinik", kkh="Beispielträger", gc_strasse="Klinikweg",
                                                        gc_haus="1", gc_plz="12346", betten_insgesamt="415")])
            self.quelle("pv_oeh", [{"type": "Feature", "geometry": {"type": "MultiPoint", "coordinates": [list(ort(10, 20))]},
                                    "properties": {"strasse_flur_lang": "Beispielstraße 15", "inst_leistung": 38.4, "inbetriebnahme": 2010,
                                                   "name_liegenschaft": "Beispielrathaus", "nutzung_liegenschaft": "Rathaus",
                                                   "institution": "Bezirksamt", "betriebsstatus": "In Betrieb", "plz": 12345}}])
            self.quelle("denkmale", [{"type": "Feature", "geometry": self.geom(rathaus), "properties": {"id": "09011264", "typ": "Baudenkmal"}},
                                     {"type": "Feature", "geometry": self.geom(schule), "properties": {"id": "09011292", "typ": "Baudenkmal"}},
                                     {"type": "Feature", "geometry": self.geom(klinik), "properties": {"id": "09011079", "typ": "Ensemble"}},
                                     {"type": "Feature", "geometry": self.geom(klinik), "properties": {"id": "09011080", "typ": "Baudenkmal"}}])
        self.quelle("adressen", adressen)
        self.quelle("schulen", schulen)
        self.quelle("unterkuenfte", [self.punkt(ort(10, 10), strasse="Beispielstraße", plaetze=50, betriebsart="GU")])
        bauten = [osm_haus(4001 * 4 + 1, rathaus), osm_haus(4005 * 4, heim)]
        if mehr:
            bauten += [osm_haus(4009 * 4, schule), osm_haus(4013 * 4, klinik)]
        umfeld = {"hydranten": [{"osm": 1, "art": "hydrant", "lon": ort(150, 50)[0], "lat": ort(150, 50)[1], "tags": {}}],
                  "einspeisung": [], "aufstell": [], "zufahrten": [], "sperren": [],
                  "eingaenge": [{"osm": 21, "lon": ort(0, 50)[0], "lat": ort(0, 50)[1], "tags": {"entrance": "main"}},
                                {"osm": 22, "lon": ort(0, 60)[0], "lat": ort(0, 60)[1], "tags": {"entrance": "yes", "railway": "subway_entrance"}}]}
        return bauten, umfeld

    def test_bauen_schreibt_gueltige_datei(self):
        bauten, umfeld = self.daten()
        pbf = self.ordner / "berlin-latest.osm.pbf"
        pbf.write_bytes(b"x")
        ziel = self.ordner / "objektakte.sqlite"
        with mock.patch.object(oa, "osm_holen", return_value=(bauten, umfeld)):
            info = oa.bauen(pbf, ziel, self.zw, netz=False, bericht=self.ordner / "bericht.md", log=lambda *_a: None, schlank=False)
        self.assertEqual(info["fassung"], "1")
        db = sqlite3.connect(ziel)
        k = db.execute("SELECT gid, guete, og, teile_og, hochhausteil, sol_og, denkmal, hoehe_m, anschriften, name FROM kataster WHERE alkis='R'").fetchone()
        self.assertEqual(k, (4001 * 4 + 1, 2, 4, 18, 1, 4, 1, 30.0, 1, "Beispielrathaus"))
        self.assertEqual(db.execute("SELECT og, art_name FROM kataster_teil WHERE alkis='R'").fetchall(), [(18, "Hochhausgebäudeteil")])
        self.assertEqual(db.execute("SELECT denkmal FROM denkmal_zu WHERE alkis='R'").fetchall(), [("09011264",)])
        # Obdachlosenheim: nur Straße, keine Adressen
        self.assertEqual(db.execute("SELECT lage, anschriften FROM kataster WHERE alkis='H'").fetchone(), ("Musterweg", None))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM adresse WHERE alkis='H'").fetchone()[0], 0)
        # Schule im Obdachlosenheim-Umriss: Zuordnung über den Punkt; Unterkunft nie einem Haus zugeordnet
        s = db.execute("SELECT zuordnung, gid, telefon FROM einrichtung WHERE art='schule'").fetchone()
        self.assertEqual(s, ("punkt", 4005 * 4, "+49 30 1"))
        u = db.execute("SELECT zuordnung, gid, alkis, hausnr FROM einrichtung WHERE art='unterkunft'").fetchone()
        self.assertEqual(u, ("strasse", None, None, None))
        # Eingänge: U-Bahn ist keine Tür
        self.assertEqual(db.execute("SELECT klasse FROM eingang_klasse WHERE id=21").fetchone()[0], "tuer")
        self.assertEqual(db.execute("SELECT klasse FROM eingang_klasse WHERE id=22").fetchone()[0], "u_bahn")
        # Feuerwehrbezug
        self.assertEqual(db.execute("SELECT COUNT(*) FROM umfeld WHERE gid=?", (4001 * 4 + 1,)).fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM zensus_gitter").fetchone()[0], 0)      # keine Zensus-Dateien
        self.assertEqual(db.execute("SELECT COUNT(*) FROM quellen WHERE lizenz='dl-de/zero-2.0'").fetchone()[0], 7)
        self.assertTrue(db.execute("SELECT COUNT(*) FROM felder").fetchone()[0] > 10)
        db.close()
        self.assertIn("Abdeckung kataster", (self.ordner / "bericht.md").read_text())
        # pruefen.py: Datei lesbar, Fassung 1
        fehler, hinweise = [], []
        pruefen.datenbank(ziel, fehler, hinweise)
        self.assertEqual(fehler, [])
        self.assertEqual(hinweise, [])

    def bauen_beide(self):
        bauten, umfeld = self.daten(mehr=True)
        pbf = self.ordner / "berlin-latest.osm.pbf"
        pbf.write_bytes(b"x")
        voll, duenn = self.ordner / "voll.sqlite", self.ordner / "schlank.sqlite"
        with mock.patch.object(oa, "osm_holen", return_value=(bauten, umfeld)):
            oa.bauen(pbf, voll, self.zw, netz=False, log=lambda *_a: None, schlank=False)
            info = oa.bauen(pbf, duenn, self.zw, netz=False, log=lambda *_a: None)   # Standard: schlank
        return voll, duenn, info

    def test_schlank_zeigt_dieselben_werte_wie_voll(self):
        """Rathaus, Schule, Klinik: die Akte liest aus beiden Varianten dasselbe (gleiche Abfragen, siehe akte_lesen)."""
        voll, duenn, info = self.bauen_beide()
        self.assertEqual(info["variante"], "schlank")
        self.assertFalse((self.ordner / "schlank.sqlite.voll").exists())
        dv, ds = sqlite3.connect(voll), sqlite3.connect(duenn)
        for alkis in ("R", "S", "K"):
            a, b = oa.akte_lesen(dv, alkis), oa.akte_lesen(ds, alkis)
            self.assertIsNotNone(a)
            self.assertEqual(a, b, alkis)
        r = oa.akte_lesen(ds, "R")
        self.assertEqual(r["kataster"]["teile_og"], 18)
        self.assertEqual(r["einrichtungen"], [])
        self.assertEqual(len(r["pv"]), 1)
        self.assertEqual([e["art"] for e in oa.akte_lesen(ds, "K")["einrichtungen"]], ["krankenhaus"])
        self.assertEqual(oa.akte_lesen(ds, "K")["einrichtungen"][0]["plaetze"], 415)
        self.assertEqual([d["id"] for d in oa.akte_lesen(ds, "K")["denkmale"]], ["09011079", "09011080"])
        self.assertEqual(oa.akte_lesen(ds, "S")["kataster"]["lage"], "Musterweg 5")
        self.assertEqual(oa.akte_lesen(ds, "K")["kataster"]["lage"], "Klinikweg 1, 2")        # nicht teilbar: ganzer Text
        self.assertEqual(len(oa.akte_lesen(ds, "K")["adressen"]), 2)
        self.assertEqual([a["strasse"] for a in oa.akte_lesen(ds, "S")["adressen"]], ["Musterweg"])  # aus lage gebildet
        dv.close(), ds.close()

    def test_schlank_alle_tabellen_gleich_nur_haeuser_ohne_haus_der_app_fehlen(self):
        voll, duenn, _info = self.bauen_beide()
        unterschiede = schlank.vergleichen(voll, duenn)
        self.assertEqual({n: u for n, u in unterschiede.items() if u != (0, 0)}, {})
        dv, ds = sqlite3.connect(voll), sqlite3.connect(duenn)
        self.assertEqual(dv.execute("SELECT gid FROM kataster WHERE alkis = 'X'").fetchone(), (None,))   # Schuppen ohne Haus der App
        self.assertIsNone(ds.execute("SELECT 1 FROM kataster WHERE alkis = 'X'").fetchone())
        self.assertEqual(ds.execute("SELECT COUNT(*) FROM adresse WHERE strasse = 'Beispielstraße'").fetchone()[0],
                         dv.execute("SELECT COUNT(*) FROM adresse a JOIN kataster k USING (alkis) WHERE k.gid IS NOT NULL "
                                    "AND strasse = 'Beispielstraße'").fetchone()[0])
        # Anschrift steckt nur einmal in der Datei: Rathaus und Schule stehen nicht in adresse_s, die Klinik (zwei Adressen) schon
        self.assertEqual(ds.execute("SELECT COUNT(*) FROM adresse_s").fetchone()[0], 2)
        self.assertEqual(ds.execute("SELECT COUNT(*) FROM zuordnung_s").fetchone()[0], 0)
        self.assertEqual(ds.execute("PRAGMA page_size").fetchone()[0], 4096)
        fehler, hinweise = [], []
        pruefen.datenbank(duenn, fehler, hinweise)
        self.assertEqual((fehler, hinweise), ([], []))
        dv.close(), ds.close()

    def test_vergleich_bemerkt_unterschiede(self):
        voll, duenn, _info = self.bauen_beide()
        ds = sqlite3.connect(duenn)
        ds.execute("UPDATE kataster_s SET og = 99 WHERE alkis = 'R'")
        ds.execute("UPDATE adresse_s SET hausnr = '7' WHERE k = (SELECT k FROM kataster_s WHERE alkis = 'K') AND n = 0")
        ds.commit()
        ds.close()
        u = schlank.vergleichen(voll, duenn)
        self.assertEqual(u["kataster"], (1, 1))
        self.assertEqual(u["adresse"], (1, 1))
        self.assertEqual(u["einrichtung"], (0, 0))

    def test_standard_ist_schlank_voll_nur_auf_wunsch(self):
        import inspect
        self.assertTrue(inspect.signature(oa.bauen).parameters["schlank"].default)
        voll, duenn, info = self.bauen_beide()
        self.assertEqual(sqlite3.connect(voll).execute("SELECT wert FROM info WHERE schluessel = 'variante'").fetchone(), ("voll",))
        self.assertEqual(sqlite3.connect(duenn).execute("SELECT wert FROM info WHERE schluessel = 'variante'").fetchone(), ("schlank",))

    def test_lage_teilen(self):
        self.assertEqual(schlank._teilen("Straße des 17. Juni 114"), ("Straße des 17. Juni", "114"))
        self.assertEqual(schlank._teilen("Klinikweg 1, 2"), (None, "Klinikweg 1, 2"))
        self.assertEqual(schlank._teilen("A 1; B 2"), (None, "A 1; B 2"))
        self.assertEqual(schlank._teilen("Alt-Moabit"), (None, "Alt-Moabit"))
        self.assertEqual(schlank._teilen(None), (None, None))

    def punkt(self, lonlat, **p):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(lonlat)}, "properties": p}


if __name__ == "__main__":
    unittest.main()
