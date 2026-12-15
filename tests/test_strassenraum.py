"""werkzeuge/strassenraum.py: Art des Übergangs, errechnete Querlinie, Kachelkodierung (mit einem eigenen kleinen
Entschlüssler), Schreiben der mbtiles und Prüfung durch pruefen.py. Erfundene Beispiele, ohne Rohdaten und ohne pyosmium.

    python3 -m unittest discover -s tests
"""

import gzip
import json
import math
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
import pruefen  # noqa: E402
import strassenraum as sr  # noqa: E402


def lesen_varint(daten, i):
    n = schritt = 0
    while True:
        b = daten[i]
        i += 1
        n |= (b & 0x7F) << schritt
        schritt += 7
        if b < 0x80:
            return n, i


def felder(daten):
    i, aus = 0, []
    while i < len(daten):
        kopf, i = lesen_varint(daten, i)
        nr, typ = kopf >> 3, kopf & 7
        if typ == 0:
            w, i = lesen_varint(daten, i)
        elif typ == 2:
            n, i = lesen_varint(daten, i)
            w, i = daten[i:i + n], i + n
        else:
            raise AssertionError(f"Wire-Typ {typ}")
        aus.append((nr, w))
    return aus


def entschluesseln(daten):
    """Kachel → {ebene: [(typ, kind, syn, [[(x, y) …] …])]} – unabhängig vom Schreiber gebaut."""
    ergebnis = {}
    for nr, ebene in felder(daten):
        assert nr == 3
        teile = felder(ebene)
        name = next(w for n, w in teile if n == 1).decode()
        schluessel = [w.decode() for n, w in teile if n == 3]
        werte = []
        for n, w in teile:
            if n == 4:
                f = felder(w)[0]
                werte.append(f[1].decode() if f[0] == 1 else f[1])
        assert next(w for n, w in teile if n == 5) == sr.EXTENT
        liste = []
        for n, w in teile:
            if n != 2:
                continue
            f = dict(felder(w))
            zuordnung, i, tags = f[2], 0, {}
            vals = []
            while i < len(zuordnung):
                v, i = lesen_varint(zuordnung, i)
                vals.append(v)
            for k, v in zip(vals[::2], vals[1::2]):
                tags[schluessel[k]] = werte[v]
            geo, i, x, y, teile_g, aktuell = f[4], 0, 0, 0, [], None
            while i < len(geo):
                befehl, i = lesen_varint(geo, i)
                art, zahl = befehl & 7, befehl >> 3
                if art == 7:
                    continue
                for _ in range(zahl):
                    dx, i = lesen_varint(geo, i)
                    dy, i = lesen_varint(geo, i)
                    x += (dx >> 1) ^ -(dx & 1)
                    y += (dy >> 1) ^ -(dy & 1)
                    if art == 1:
                        aktuell = [(x, y)]
                        teile_g.append(aktuell)
                    else:
                        aktuell.append((x, y))
            liste.append((f[3], tags.get("kind"), tags.get("syn"), teile_g))
        ergebnis[name] = liste
    return ergebnis


class Art(unittest.TestCase):
    def test_zebra(self):
        self.assertEqual(sr.art({"crossing:markings": "zebra"}), "zebra")
        self.assertEqual(sr.art({"crossing": "zebra"}), "zebra")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:markings": "zebra;lines"}), "zebra")

    def test_ampel(self):
        self.assertEqual(sr.art({"crossing": "traffic_signals", "crossing:markings": "dashes"}), "ampel")
        self.assertEqual(sr.art({"crossing": "traffic_signals"}), "ampel")

    def test_markiert(self):
        self.assertEqual(sr.art({"crossing": "marked"}), "markiert")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:markings": "dashes"}), "markiert")

    def test_crossing_ref_zebra_wird_zebra(self):
        self.assertEqual(sr.art({"highway": "crossing", "crossing_ref": "zebra"}), "zebra")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing_ref": "zebra"}), "zebra")
        self.assertEqual(sr.art({"crossing": "marked", "crossing_ref": "Zebra"}), "zebra")
        # ausdrücklich unmarkiert oder mit Ampel: crossing_ref ändert nichts
        self.assertIsNone(sr.art({"crossing": "unmarked", "crossing_ref": "zebra"}))
        self.assertEqual(sr.art({"crossing": "traffic_signals", "crossing_ref": "zebra"}), "ampel")

    def test_uncontrolled_ohne_angabe_ist_markiert_nie_zebra(self):
        self.assertEqual(sr.art({"highway": "crossing", "crossing": "uncontrolled"}), "markiert")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:island": "no"}), "markiert")
        self.assertIsNone(sr.art({"crossing": "uncontrolled", "crossing:markings": "no"}))

    def test_uncontrolled_ohne_angabe_wird_als_uebergang_gezeichnet(self):
        tags = {"highway": "residential"}
        r = roh(strassen=[weg(tags, [(1, -50, 0), (2, 0, 0), (3, 50, 0)])],
                knoten={2: (0, 0, {"highway": "crossing", "crossing": "uncontrolled"})})
        linien, _f, z, _furten = sr.uebergaenge_bauen(r)
        self.assertEqual([k for k, _s, _p in linien], ["markiert"])
        self.assertEqual(z["knoten"], 1)

    def test_unmarkiert_faellt_weg(self):
        self.assertIsNone(sr.art({"crossing": "unmarked", "crossing:markings": "no"}))
        self.assertIsNone(sr.art({"crossing": "informal"}))
        self.assertIsNone(sr.art({}))

    def test_staerker(self):
        self.assertEqual(sr.staerker("markiert", "zebra"), "zebra")
        self.assertEqual(sr.staerker(None, "ampel"), "ampel")


class Geometrie(unittest.TestCase):
    def test_querlinie_steht_senkrecht_und_ist_so_lang_wie_angegeben(self):
        lon, lat = 13.4, 52.5
        a, b = sr.quer_linie(lon, lat, (1.0, 0.0), 8.0)       # Fahrbahn nach Osten → Linie nach Norden
        my, mx = sr.meter_je_grad(lat)
        self.assertAlmostEqual(a[0], b[0], places=9)
        self.assertAlmostEqual(math.hypot((b[0] - a[0]) * mx, (b[1] - a[1]) * my), 8.0, places=3)
        self.assertAlmostEqual((a[1] + b[1]) / 2, lat, places=9)

    def test_richtung_am_knick_und_am_ende(self):
        r = sr.richtung((13.0, 52.0), (13.001, 52.0), (13.002, 52.0))
        self.assertAlmostEqual(r[1], 0, places=6)
        self.assertIsNotNone(sr.richtung(None, (13.0, 52.0), (13.001, 52.0)))
        self.assertIsNone(sr.richtung(None, (13.0, 52.0), None))

    def test_breite(self):
        self.assertEqual(sr.breite_m({"highway": "residential"}), 6)
        self.assertEqual(sr.breite_m({"highway": "primary", "width": "14"}), 14)
        self.assertEqual(sr.breite_m({"highway": "primary", "width": "300"}), 10)
        self.assertIsNone(sr.breite_m({"highway": "footway"}))

    def test_flaeche(self):
        lat = 52.5
        my, mx = sr.meter_je_grad(lat)
        ring = [(13.0, lat), (13.0 + 10 / mx, lat), (13.0 + 10 / mx, lat + 5 / my), (13.0, lat + 5 / my)]
        self.assertAlmostEqual(sr.flaeche_qm(ring), 50, delta=0.1)

    def test_unterirdisch(self):
        self.assertTrue(sr.unterirdisch({"tunnel": "yes"}))
        self.assertTrue(sr.unterirdisch({"bridge": "viaduct"}))
        self.assertFalse(sr.unterirdisch({"tunnel": "no"}))
        self.assertFalse(sr.unterirdisch({}))


class Kacheln(unittest.TestCase):
    LON, LAT = 13.4, 52.5

    def linie(self, kind="zebra", syn=0):
        return (kind, syn, [(self.LON, self.LAT), (self.LON + 0.00005, self.LAT)])

    def test_linie_hin_und_zurueck(self):
        kacheln = sr.kacheln_bauen([self.linie(syn=1)], [], 17)
        self.assertGreaterEqual(len(kacheln), 1)
        x, y = (math.floor(v) for v in sr.kachel_xy(self.LON, self.LAT, 17))
        inhalt = entschluesseln(kacheln[(x, y)])
        typ, kind, syn, geo = inhalt["uebergaenge"][0]
        self.assertEqual((typ, kind, syn), (2, "zebra", 1))
        (anfang, ende), = geo
        px, py = sr.kachel_xy(self.LON, self.LAT, 17)
        self.assertAlmostEqual(anfang[0] / sr.EXTENT, px - x, delta=0.0005)
        self.assertAlmostEqual(anfang[1] / sr.EXTENT, py - y, delta=0.0005)
        self.assertGreater(ende[0], anfang[0])

    def test_insel_ist_aussenring_im_uhrzeigersinn(self):
        lon, lat, d = self.LON, self.LAT, 0.00008
        ring = [(lon, lat), (lon, lat + d), (lon + d, lat + d), (lon + d, lat)]    # gegen den Uhrzeigersinn (Norden oben)
        kacheln = sr.kacheln_bauen([], [ring], 17)
        x, y = (math.floor(v) for v in sr.kachel_xy(lon, lat, 17))
        typ, kind, _, geo = entschluesseln(kacheln[(x, y)])["inseln"][0]
        self.assertEqual((typ, kind), (3, "insel"))
        punkte = geo[0]
        flaeche = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(punkte, punkte[1:] + punkte[:1]))
        self.assertGreater(flaeche, 0)

    def test_objekt_an_der_kachelkante_kommt_in_beide_kacheln(self):
        n = 1 << 17
        lon = (70000 / n) * 360 - 180             # genau auf der Kante zwischen Kachel 69999 und 70000
        kacheln = sr.kacheln_bauen([("ampel", 0, [(lon - 0.00001, self.LAT), (lon + 0.00001, self.LAT)])], [], 17)
        xs = {x for x, _y in kacheln}
        self.assertEqual(xs, {69999, 70000})


class Datei(unittest.TestCase):
    def test_schreiben_und_pruefen(self):
        with tempfile.TemporaryDirectory() as tmp:
            ziel = Path(tmp) / "strassenraum.mbtiles"
            linien = [("zebra", 0, [(13.4, 52.5), (13.40005, 52.5)]), ("ampel", 1, [(13.41, 52.51), (13.41005, 52.51)])]
            ring = [(13.4, 52.5), (13.4, 52.5001), (13.4001, 52.5001), (13.4001, 52.5)]
            meta = sr.schreiben(ziel, linien, [ring], {"knoten": 2}, "berlin-latest.osm.pbf")
            self.assertEqual(meta["zebra"], "1")
            self.assertEqual(meta["inseln"], "1")
            db = sqlite3.connect(ziel)
            zoom, spalte, zeile, daten = db.execute("SELECT * FROM tiles WHERE zoom_level = 16 LIMIT 1").fetchone()
            x, y = (math.floor(v) for v in sr.kachel_xy(13.4, 52.5, 16))
            if spalte == x:
                self.assertEqual(zeile, (1 << 16) - 1 - y)      # TMS: Zeile von unten
            self.assertTrue(entschluesseln(gzip.decompress(daten)))
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE name = 'fassung'").fetchone()[0], "2")
            db.close()
            fehler, hinweise = [], []
            pruefen.datenbank(ziel, fehler, hinweise)
            self.assertEqual((fehler, hinweise), ([], []))

    def test_pruefen_meldet_fehlende_ebenen(self):
        with tempfile.TemporaryDirectory() as tmp:
            ziel = Path(tmp) / "strassenraum.mbtiles"
            db = sqlite3.connect(ziel)
            db.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
            db.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
            db.execute("INSERT INTO tiles VALUES (17, 1, 1, x'00')")
            db.execute("INSERT INTO metadata VALUES ('fassung', '1')")
            db.commit()
            db.close()
            fehler, hinweise = [], []
            pruefen.datenbank(ziel, fehler, hinweise)
            self.assertEqual(len(fehler), 1)
            self.assertIn("Ebenen", fehler[0])


if __name__ == "__main__":
    unittest.main()


class KurvenTest(unittest.TestCase):
    """W90 (14.12.2026): runde Kurven – sanfte Knicke werden Bögen, Ecken und feste Knoten bleiben."""

    def test_sanfter_knick_wird_bogen(self):
        xy = [(0.0, 0.0), (50.0, 0.0), (90.0, 20.0)]
        neu, abbild = sr.glaetten(xy, set(), 30.0)
        self.assertGreater(len(neu), 3)
        self.assertEqual(neu[0], xy[0])
        self.assertEqual(neu[-1], xy[-1])
        self.assertNotIn(xy[1], neu)

    def test_ecke_bleibt(self):
        xy = [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)]
        neu, _ = sr.glaetten(xy, set(), 30.0)
        self.assertEqual(neu, xy)

    def test_fester_knoten_bleibt(self):
        xy = [(0.0, 0.0), (50.0, 0.0), (90.0, 20.0)]
        neu, abbild = sr.glaetten(xy, {1}, 30.0)
        self.assertEqual(neu, xy)
        self.assertEqual(abbild[1], 1)

    def test_bogen_bleibt_nah_an_der_linie(self):
        xy = [(0.0, 0.0), (50.0, 0.0), (90.0, 20.0)]
        neu, _ = sr.glaetten(xy, set(), 30.0)
        # höchster Abstand zum Knick: Bogen geht nicht weiter weg als die halbe Strecke
        self.assertTrue(all(math.hypot(x - 50.0, y) <= 26.0 for x, y in neu[1:-1]))

    def test_zuschneiden(self):
        teile = sr.zuschneiden([(-1000, 100), (5000, 100)], 48)
        self.assertEqual(teile, [[(-48, 100), (4144, 100)]])

    def test_bool_in_ebene(self):
        daten = sr.ebene("strassen", [(2, sr.linie_befehle([(0, 0), (10, 10)]), {"kind": "rail", "tunnel": True})])
        self.assertIn(bytes([7 << 3 | 0, 1]), daten)


class BandTest(unittest.TestCase):
    """W90 (14.12.2026, Nutzerin): Band auch ohne Spurangaben, Auslauf bei Breitenwechsel, Kreuzungsflächen."""

    def _osm(self, inhalt):
        d = tempfile.mkdtemp()
        p = Path(d) / "probe.osm"
        p.write_text('<?xml version="1.0"?><osm version="0.6">' + inhalt + "</osm>")
        return p

    def test_band_ohne_spuren_und_platz(self):
        knoten = "".join(f'<node id="{i}" lat="52.5" lon="{13.40 + i * 0.0005:.4f}" version="1"/>' for i in range(1, 6))
        knoten += '<node id="9" lat="52.5005" lon="13.4015" version="1"/>'
        wege = ('<way id="1" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><tag k="highway" v="residential"/></way>'
                '<way id="2" version="1"><nd ref="3"/><nd ref="4"/><nd ref="5"/><tag k="highway" v="primary"/><tag k="lanes" v="4"/></way>'
                '<way id="3" version="1"><nd ref="3"/><nd ref="9"/><tag k="highway" v="residential"/></way>')
        aus, z = sr.markierungen_lesen(self._osm(knoten + wege))
        arten = [k for k, _p, _e in aus]
        self.assertIn("fahrbahn", arten)
        self.assertEqual(arten.count("platz"), 1)
        breiten = sorted({e[0] for k, _p, e in aus if k == "fahrbahn"})
        self.assertIn(6.0, breiten)
        self.assertIn(13.0, breiten)

    def test_auslauf_bei_breitenwechsel(self):
        knoten = "".join(f'<node id="{i}" lat="52.5" lon="{13.40 + i * 0.001:.4f}" version="1"/>' for i in range(1, 4))
        wege = ('<way id="1" version="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="secondary"/><tag k="lanes" v="2"/></way>'
                '<way id="2" version="1"><nd ref="2"/><nd ref="3"/><tag k="highway" v="secondary"/><tag k="lanes" v="4"/></way>')
        aus, _z = sr.markierungen_lesen(self._osm(knoten + wege))
        breiten = sorted({e[0] for k, _p, e in aus if k == "fahrbahn"})
        self.assertGreater(len(breiten), 2)
        self.assertTrue(any(8.5 < b < 13.0 for b in breiten))


# ---------- Markierungen wie in Wirklichkeit (15.12.2026): Übergänge am Fahrbahnrand, Haltelinien, Linienenden ----------

LAT0, LON0 = 52.5, 13.4
MY, MX = sr.meter_je_grad(LAT0)


def ort(x, y):
    """Meter (ostwärts, nordwärts) um den Bezugspunkt → (lon, lat)."""
    return (LON0 + x / MX, LAT0 + y / MY)


def meter(p):
    return ((p[0] - LON0) * MX, (p[1] - LAT0) * MY)


def weg(tags, punkte):
    """punkte: [(Knoten-id, x, y)] → Eintrag wie in sammeln()."""
    return (tags, [k for k, _x, _y in punkte], [ort(x, y) for _k, x, y in punkte])


def roh(strassen=(), querungen=(), knoten=None, zufahrten=()):
    return {"knoten": {k: (*ort(x, y), t) for k, (x, y, t) in (knoten or {}).items()}, "strassen": list(strassen),
            "zufahrten": list(zufahrten), "querungen": list(querungen), "inseln": [], "inseln_zu_gross": 0}


AMPEL = {"highway": "crossing", "crossing": "traffic_signals"}
ZEBRA = {"highway": "crossing", "crossing": "zebra"}


class UebergangAmFahrbahnrand(unittest.TestCase):
    def test_querung_fast_rechtwinklig_wird_rechtwinklig_und_endet_am_rand(self):
        lauf = (math.sin(math.radians(15)), math.cos(math.radians(15)))        # 15° neben dem rechten Winkel
        linie, richtung, schief = sr.querung_linie(ort(0, 0), (1.0, 0.0), 10.0, lauf)
        a, b = meter(linie[0]), meter(linie[1])
        self.assertFalse(schief)
        self.assertAlmostEqual(a[0], b[0], delta=0.05)                         # rechtwinklig zur Fahrbahn (ostwärts)
        self.assertAlmostEqual(abs(a[1]), 5.0, delta=0.05)                     # von Bord zu Bord, nicht darüber hinaus
        self.assertAlmostEqual(abs(b[1]), 5.0, delta=0.05)
        self.assertAlmostEqual(abs(richtung[1]), 1.0, delta=0.01)

    def test_schiefe_querung_behaelt_die_richtung_und_endet_am_rand(self):
        lauf = (math.sin(math.radians(40)), math.cos(math.radians(40)))
        linie, _richtung, schief = sr.querung_linie(ort(0, 0), (1.0, 0.0), 10.0, lauf)
        a, b = meter(linie[0]), meter(linie[1])
        self.assertTrue(schief)
        self.assertAlmostEqual(abs(a[1]), 5.0, delta=0.05)
        self.assertAlmostEqual(abs(b[1]), 5.0, delta=0.05)
        self.assertAlmostEqual(math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 180, 40.0, delta=0.5)

    def test_querung_laengs_der_fahrbahn_faellt_weg(self):
        lauf = (math.sin(math.radians(75)), math.cos(math.radians(75)))
        self.assertIsNone(sr.querung_linie(ort(0, 0), (1.0, 0.0), 10.0, lauf))

    def test_fahrbahn_an_stossstelle_und_einmuendung(self):
        durch = [(8.5, ort(-10, 0), ort(0, 0), ort(10, 0))]
        achse, breite = sr.fahrbahn_an(durch)
        self.assertAlmostEqual(abs(achse[0]), 1.0, delta=0.01)
        self.assertEqual(breite, 8.5)
        stoss = [(8.5, ort(-10, 0), ort(0, 0), None), (13.0, None, ort(0, 0), ort(10, 1))]
        achse, breite = sr.fahrbahn_an(stoss)
        self.assertGreater(abs(achse[0]), 0.99)
        self.assertAlmostEqual(breite, 10.75)
        ecke = [(8.5, ort(-10, 0), ort(0, 0), None), (8.5, None, ort(0, 0), ort(0, 10))]
        self.assertIsNone(sr.fahrbahn_an(ecke))
        self.assertIsNone(sr.fahrbahn_an(durch + [(6, None, ort(0, 0), ort(0, 10))]))

    def test_weg_ueber_zwei_fahrbahnen_und_insel_gibt_zwei_stuecke(self):
        # zwei Richtungsfahrbahnen (je 2 Fahrstreifen, Einbahn) 14 m auseinander, der Übergangsweg läuft von Gehweg zu
        # Gehweg (y −12 … +26) über die Mittelinsel
        ein = {"highway": "primary", "lanes": "2", "oneway": "yes"}
        r = roh(strassen=[weg(ein, [(1, -100, 0), (2, 0, 0), (3, 100, 0)]), weg(ein, [(4, 100, 14), (5, 0, 14), (6, -100, 14)])],
                querungen=[weg({"footway": "crossing", "crossing": "traffic_signals"},
                               [(10, 1, -12), (2, 0, 0), (11, 0, 7), (5, 0, 14), (12, -1, 26)])])
        linien, _f, z, furten = sr.uebergaenge_bauen(r)
        self.assertEqual(len(linien), 2)
        self.assertEqual(set(furten), {2, 5})
        for kind, _syn, punkte in linien:
            self.assertEqual(kind, "ampel")
            a, b = meter(punkte[0]), meter(punkte[1])
            self.assertAlmostEqual(math.hypot(b[0] - a[0], b[1] - a[1]), 10.0, delta=0.1)      # Band primary: 10 m
            self.assertAlmostEqual(a[0], b[0], delta=0.05)
        ys = sorted(round(meter(p)[1]) for _k, _s, punkte in linien for p in punkte)
        self.assertEqual(ys, [-5, 5, 9, 19])                                    # nichts auf Gehweg (−12, 26) und Insel (7)

    def test_punkt_neben_einem_weg_uebergang_gibt_keine_zweite_linie(self):
        zwei = {"highway": "secondary", "lanes": "2"}
        r = roh(strassen=[weg(zwei, [(1, -50, 0), (2, 0, 0), (7, 4, 0), (3, 50, 0)])],
                querungen=[weg({"footway": "crossing"}, [(10, 0, -8), (2, 0, 0), (11, 0, 8)])],
                knoten={2: (0, 0, AMPEL), 7: (4, 0, AMPEL)})
        linien, _f, z, _furten = sr.uebergaenge_bauen(r)
        self.assertEqual(len(linien), 1)
        self.assertEqual(z["doppelt"], 1)


class HaltelinienUndLinienenden(unittest.TestCase):
    """Eine Straße ostwärts (zwei Fahrstreifen je Richtung, 13 m) mit Ampel-Furt bei x = 0 und Kreuzung bei x = 15."""

    def setUp(self):
        vier = {"highway": "primary", "lanes": "4", "turn:lanes:forward": "left|through"}
        quer = {"highway": "secondary", "lanes": "2"}
        self.roh = roh(
            strassen=[weg(vier, [(1, -150, 0), (2, 0, 0), (3, 15, 0)]),
                      weg({"highway": "primary", "lanes": "4"}, [(3, 15, 0), (4, 150, 0)]),
                      weg(quer, [(5, 15, -100), (3, 15, 0), (6, 15, 100)])],
            querungen=[weg({"footway": "crossing"}, [(10, 0, -12), (2, 0, 0), (11, 0, 12)])],
            knoten={2: (0, 0, AMPEL)})
        _l, _f, _z, self.furten = sr.uebergaenge_bauen(self.roh)
        self.aus, self.z = sr.markierungen_bauen(self.roh, {3}, self.furten)

    def art(self, kind):
        return [[meter(p) for p in punkte] for k, punkte, _e in self.aus if k.startswith(kind)]

    def test_eine_haltelinie_rechtwinklig_ueber_die_eigene_richtung_vor_der_furt(self):
        halt = self.art("halt")
        self.assertEqual(len(halt), 1)                           # nicht auf der Ausfahrtseite zwischen Furt und Kreuzung
        (ax, ay), (bx, by) = halt[0]
        self.assertAlmostEqual(ax, bx, delta=0.05)               # rechtwinklig zur Fahrstreifenachse
        self.assertAlmostEqual(ax, -sr.HALT_VOR_M, delta=0.05)   # Furt: Linien bei ±1,8 m → über 1 m Abstand
        self.assertLess(ax + 0.25, -1.8 - 1.0)
        self.assertAlmostEqual(min(ay, by), -6.5, delta=0.05)    # vom rechten Rand …
        self.assertAlmostEqual(max(ay, by), 0.0, delta=0.05)     # … bis zur Mittellinie, nicht über die Gegenrichtung

    def test_laengslinien_enden_an_der_haltelinie_und_fehlen_bis_hinter_die_kreuzung(self):
        linien = [l for l in self.art("leit") + self.art("mitte") if all(abs(y) < 7 for _x, y in l)]   # ohne Querstraße
        self.assertTrue(linien)
        for linie in linien:
            for x, _y in linie:
                self.assertFalse(-sr.HALT_VOR_M + 0.01 < x < 15 + 4.25 + 2.4, x)
        # die Leitlinie der Zufahrt beginnt an der Haltelinie (Strichelung von dort aus)
        zufahrt = [l for l in self.art("leit") if l[0][1] < -1 and l[-1][0] < 0]
        self.assertTrue(zufahrt)
        self.assertAlmostEqual(zufahrt[0][0][0], -sr.HALT_VOR_M - 0.3, delta=0.05)     # Kante der 0,5 m breiten Linie

    def test_pfeile_stehen_vor_der_haltelinie_im_eigenen_fahrstreifen(self):
        pfeile = self.art("pfeil")
        self.assertEqual(self.z["pfeile"], 2)
        for strich in pfeile:
            for x, y in strich:
                self.assertLess(x, -sr.HALT_VOR_M - 0.5)
                self.assertTrue(-6.5 < y < 0.0)

    def test_schiefe_furt_haltelinie_laeuft_mit(self):
        linie = sr.haltelinie((0.0, 0.0), (1.0, 0.0), -3.0, 3.0, (math.sin(math.radians(30)), math.cos(math.radians(30))))
        (ax, ay), (bx, by) = linie
        self.assertAlmostEqual(abs(ay), 3.0, delta=0.01)
        self.assertAlmostEqual(abs(by), 3.0, delta=0.01)
        self.assertAlmostEqual(math.degrees(math.atan2(abs(bx - ax), abs(by - ay))), 30.0, delta=0.1)

    def test_zufahrt_achse_verlaengert_ueber_das_wegende(self):
        xy = [(0.0, 0.0), (20.0, 0.0), (22.0, 1.0)]              # kurzer Knick am Ende
        s = sr.laengen(xy)
        punkt, u = sr.zufahrt_achse([(0.0, 0.0), (20.0, 0.0)], [0.0, 20.0], 22.0, True)
        self.assertAlmostEqual(punkt[0], 22.0)
        self.assertAlmostEqual(u[0], 1.0)
        _punkt, u = sr.zufahrt_achse(xy, s, s[-1], True)
        self.assertGreater(u[0], 0.97)                           # Sehne über 6 m, nicht das schräge Endstück (0,89)
        self.assertIsNone(sr.zufahrt_achse(xy, s, 40.0, True))


class Gabelung(unittest.TestCase):
    def test_keine_linien_wo_sich_zwei_fahrbahnen_decken(self):
        # eine Fahrbahn teilt sich bei x = 0 in zwei Einbahn-Äste, die langsam auseinanderlaufen (F254)
        ast = {"highway": "primary", "lanes": "3", "oneway": "yes"}
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4", "oneway": "yes"}, [(1, -120, 0), (2, 0, 0)]),
                          weg(ast, [(2, 0, 0), (3, 120, 20)]), weg(dict(ast), [(2, 0, 0), (4, 120, -20)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertGreater(z["verdeckt"], 0)
        for kind, punkte, _e in aus:
            if kind != "leit":
                continue
            for p in punkte:
                x, y = meter(p)
                if x <= 0.5:
                    continue
                # jede Linie liegt im Band ihres Asts (10 m breit) – aber nie zugleich im Band des anderen
                abstaende = [abs(y - steigung * x) / math.hypot(1, steigung) for steigung in (20 / 120, -20 / 120)]
                self.assertGreaterEqual(max(abstaende), 5.0 - 0.35, (x, y))

    def test_einmuendung_einer_wohnstrasse_unterbricht_nur_kurz(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4", "oneway": "yes"}, [(1, -100, 0), (2, 0, 0), (3, 100, 0)]),
                          weg({"highway": "residential"}, [(2, 0, 0), (5, 0, 80)])])
        aus, _z = sr.markierungen_bauen(r, {2})
        xs = sorted(meter(p)[0] for k, punkte, _e in aus if k == "leit" for p in punkte)
        luecke = min(x for x in xs if x > 0) - max(x for x in xs if x < 0)
        self.assertAlmostEqual(luecke, 2 * (6 / 2 + 2.5), delta=0.5)      # vorher 2 × 9 m (eigene Breite statt der Wohnstraße)


class BandInDerNachbarkachel(unittest.TestCase):
    def test_breites_band_neben_der_kachelkante_kommt_in_beide_kacheln(self):
        # Band 26 m breit, Achse 9 m neben der Kachelkante (weiter als der feste Rand von 6 m): F254
        zoom = 16
        x, y = sr.kachel_xy(LON0, LAT0, zoom)
        kante_lon = math.floor(x) / (1 << zoom) * 360 - 180
        einheit = 40075016.686 * math.cos(math.radians(LAT0)) / (1 << zoom) / sr.EXTENT
        lon = kante_lon + 9.0 / einheit / sr.EXTENT / (1 << zoom) * 360
        band = ("fahrbahn", [(lon, LAT0 - 0.0002), (lon, LAT0 + 0.0002)], (26.0, "primary"))
        kacheln = sr.kacheln_bauen([], [], zoom, [band])
        self.assertIn((math.floor(x), math.floor(y)), kacheln)
        self.assertIn((math.floor(x) - 1, math.floor(y)), kacheln)

    def test_lange_linie_wird_im_takt_der_striche_geteilt(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "2", "oneway": "yes"}, [(1, 0, 0), (2, 1000, 0)])])
        aus, _z = sr.markierungen_bauen(r, set())
        leit = [[meter(p) for p in punkte] for k, punkte, _e in aus if k == "leit"]
        self.assertGreater(len(leit), 3)
        for linie in leit:
            lang = abs(linie[-1][0] - linie[0][0])
            self.assertLessEqual(lang, sr.STUECK_MAX_M + 0.5)
        ganze = [abs(l[-1][0] - l[0][0]) for l in leit if abs(l[-1][0] - l[0][0]) > sr.STUECK_MAX_M - 1]
        for lang in ganze:
            rest = lang % sr.STRICH_M
            self.assertLess(min(rest, sr.STRICH_M - rest), 0.3)

    def test_frei_stuecke(self):
        self.assertEqual(sr.frei_stuecke(100.0, [(40, 60), (-5, 10), (55, 70)]), [(10, 40), (70, 100.0)])
        self.assertEqual(sr.frei_stuecke(50.0, [(0, 60)]), [])


# ---------- F272 (15.12.2026): Baustellen als Straße ----------

class Baustelle(unittest.TestCase):
    """highway=construction + construction=<Straßenart>: Band und Linie mit bau=1, keine Markierungen."""

    def _osm(self, inhalt):
        d = tempfile.mkdtemp()
        p = Path(d) / "probe.osm"
        p.write_text('<?xml version="1.0"?><osm version="0.6">' + inhalt + "</osm>")
        return p

    KNOTEN = "".join(f'<node id="{i}" lat="52.5" lon="{13.40 + i * 0.001:.4f}" version="1"/>' for i in range(1, 5))

    def test_sammeln_macht_aus_der_baustelle_eine_strasse_mit_bau(self):
        wege = ('<way id="1" version="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="construction"/>'
                '<tag k="construction" v="primary"/><tag k="lanes" v="4"/></way>'
                '<way id="2" version="1"><nd ref="2"/><nd ref="3"/><tag k="highway" v="construction"/>'
                '<tag k="construction" v="footway"/></way>'
                '<way id="3" version="1"><nd ref="3"/><nd ref="4"/><tag k="highway" v="construction"/></way>'
                '<way id="4" version="1"><nd ref="1"/><nd ref="4"/><tag k="highway" v="secondary"/></way>')
        roh_ = sr.sammeln(self._osm(self.KNOTEN + wege))
        arten = [(t["highway"], t.get("bau")) for t, _r, _p in roh_["strassen"]]
        self.assertEqual(sorted(arten, key=str), [("primary", 1), ("secondary", None)])      # Fußweg und „nackte“ Baustelle nicht

    def test_baustelle_hat_band_in_der_breite_der_strassenart_aber_keine_markierungen(self):
        bau = {"highway": "primary", "bau": 1, "lanes": "4", "turn:lanes": "left|through|through|right",
               "cycleway:both": "lane", "oneway": "yes"}
        r = roh(strassen=[weg(bau, [(1, -100, 0), (2, 0, 0), (3, 100, 0)])],
                knoten={2: (0, 0, {"highway": "traffic_signals", "traffic_signals:direction": "forward"})})
        aus, z = sr.markierungen_bauen(r, set())
        baender = [(p, e) for k, p, e in aus if k == "fahrbahn"]
        self.assertTrue(baender)
        for _p, e in baender:
            self.assertEqual(e[0], 10.0)                      # Klasse primary, nicht 4 × 3,25 m
            self.assertEqual(e[2], 1)                         # bau-Kennzeichen
        for kind in ("leit", "mitte", "mitte-voll", "rad", "halt", "pfeil", "radstreifen"):
            self.assertFalse([1 for k, _p, _e in aus if k.startswith(kind)], kind)
        self.assertEqual(z["bau"], 1)
        self.assertEqual(sr.band_m(bau), 10.0)

    def test_normale_strasse_hat_kein_bau_merkmal(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4", "oneway": "yes"}, [(1, -100, 0), (2, 100, 0)])])
        aus, z = sr.markierungen_bauen(r, set())
        self.assertTrue(all(len(e) == 2 for k, _p, e in aus if k == "fahrbahn"))
        self.assertEqual(z["bau"], 0)

    def test_querstrasse_mit_baustellenstueck_ist_durchgehend(self):
        r = roh(strassen=[weg({"highway": "residential"}, [(1, -100, 0), (2, 0, 0)]),
                          weg({"highway": "residential", "bau": 1}, [(2, 0, 0), (3, 100, 0)])])
        aus, _z = sr.markierungen_bauen(r, {2})
        xs = sorted((min(meter(q)[0] for q in p), max(meter(q)[0] for q in p), len(e) > 2) for k, p, e in aus if k == "fahrbahn")
        self.assertEqual(len(xs), 2)
        self.assertAlmostEqual(xs[0][0], -100, delta=0.5)
        self.assertAlmostEqual(xs[0][1], xs[1][0], delta=0.5)         # keine Lücke am Stoß
        self.assertAlmostEqual(xs[1][1], 100, delta=0.5)
        self.assertEqual([x[2] for x in xs], [False, True])

    def test_kreuzungsflaeche_ist_nur_dann_baustelle_wenn_alle_wege_baustelle_sind(self):
        def platz(bau_a, bau_b, bau_c):
            tags = lambda b: {"highway": "residential", **({"bau": 1} if b else {})}
            r = roh(strassen=[weg(tags(bau_a), [(1, -80, 0), (2, 0, 0)]), weg(tags(bau_b), [(2, 0, 0), (3, 80, 0)]),
                              weg(tags(bau_c), [(4, 0, -80), (2, 0, 0)])])
            aus, _z = sr.markierungen_bauen(r, {2})
            return [e for k, p, e in aus if k == "platz" and abs(meter(p[0])[0]) < 8 and abs(meter(p[0])[1]) < 8]
        self.assertTrue(all(len(e) == 3 for e in platz(True, True, True)))
        self.assertTrue(all(len(e) == 2 for e in platz(True, False, False)))

    def test_kacheln_tragen_bau_und_die_ebenen_kennen_das_feld(self):
        band = ("fahrbahn", [(LON0, LAT0), (LON0 + 0.0003, LAT0)], (10.0, "primary", 1))
        normal = ("fahrbahn", [(LON0, LAT0 + 0.0001), (LON0 + 0.0003, LAT0 + 0.0001)], (10.0, "primary"))
        kacheln = sr.kacheln_bauen([], [], 16, [band, normal])
        inhalt = entschluesseln(next(iter(kacheln.values())))["markierungen"]
        self.assertEqual(len(inhalt), 2)
        with tempfile.TemporaryDirectory() as tmp:
            ziel = Path(tmp) / "strassenraum.mbtiles"
            meta = sr.schreiben(ziel, [], [], {}, "x.osm.pbf", [band, normal], [({"kind": "primary", "bau": 1}, [(LON0, LAT0), (LON0 + 0.0003, LAT0)])])
            vektor = json.loads(meta["json"])["vector_layers"]
            felder_ = {e["id"]: e["fields"] for e in vektor}
            self.assertIn("bau", felder_["markierungen"])
            self.assertIn("bau", felder_["strassen"])

    def test_strassen_lesen_fuehrt_die_baustelle_als_linie_mit_bau(self):
        wege = ('<way id="1" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><tag k="highway" v="construction"/>'
                '<tag k="construction" v="residential"/></way>'
                '<way id="2" version="1"><nd ref="3"/><nd ref="4"/><tag k="highway" v="residential"/></way>')
        pfad = self._osm(self.KNOTEN + wege)
        linien = sr.strassen_lesen(pfad)
        arten = sorted(((m["kind"], m.get("bau")) for m, _p in linien), key=str)
        self.assertEqual(arten, [("residential", 1), ("residential", None)])
        self.assertEqual(sr.geteilte_knoten(pfad), {3})                # die Baustelle zählt mit: Knoten 3 teilen sich zwei Wege


# ---------- F275 (15.12.2026): Gabelung – Trichter statt runder Kreuzungsfläche ----------

class GabelungTrichter(unittest.TestCase):
    """Eine Straße mit Gegenverkehr (4 Fahrstreifen, 13 m) teilt sich bei x = 0 in zwei Richtungsfahrbahnen (je 10 m)."""

    T = {"highway": "primary", "lanes": "4"}
    A = {"highway": "primary", "lanes": "2", "oneway": "yes"}

    def fork(self, a_ziel=(120, 20), b_ziel=(120, -20), t_punkte=((-100, 0), (0, 0)), mitte=(0, 0)):
        t_pfad = [(1, *t_punkte[0]), (2, *mitte)] if len(t_punkte) == 2 else [(1, *t_punkte[0]), (3, *t_punkte[1]), (2, *mitte)]
        return roh(strassen=[weg(self.T, t_pfad), weg(self.A, [(2, *mitte), (4, *a_ziel)]), weg(dict(self.A), [(5, *b_ziel), (2, *mitte)])])

    def plaetze(self, aus):
        return [[meter(p) for p in punkte] for k, punkte, _e in aus if k == "platz"]

    def test_gabelung_wird_ein_trichter_statt_einer_runden_flaeche(self):
        aus, z = sr.markierungen_bauen(self.fork(), {2})
        self.assertEqual(z["gabeln"], 1)
        plaetze = self.plaetze(aus)
        self.assertEqual(len(plaetze), 1)
        ring = plaetze[0]
        self.assertGreater(len(ring), 25)                                    # kein 20-Eck
        # beginnt an den Rändern des breiten Bands am Knoten (±6,5 m quer zur Straße)
        self.assertTrue(any(abs(x) < 0.1 and abs(abs(y) - 6.5) < 0.1 for x, y in ring))
        # reicht bis zu den Außenkanten der Äste (Achsen ±20/120 · x, Band 10 m → 5 m / cos)
        aussen_y = max(y for _x, y in ring)
        x_aussen = max(ring, key=lambda p: p[1])[0]
        self.assertAlmostEqual(aussen_y, x_aussen * 20 / 120 + 5 * math.hypot(1, 20 / 120), delta=0.3)

    def test_aussenkante_waechst_glatt_ohne_knick_und_ueber_den_ast_hinaus(self):
        aus, _z = sr.markierungen_bauen(self.fork(), {2})
        ring = self.plaetze(aus)[0]
        links = [p for p in ring if p[1] > 3.0]
        links.sort(key=lambda p: p[0])
        ys = [p[1] for p in links]
        for y1, y2 in zip(ys, ys[1:]):                                        # wächst vom Knoten zum Ast (höchstens 15 cm Taille)
            self.assertGreaterEqual(y2, y1 - 0.15)
        self.assertGreater(ys[-1], ys[0] + 3.0)
        # kein Knick: Richtungsänderung zwischen aufeinanderfolgenden Strecken höchstens 20°
        for a, b, c in zip(links, links[1:], links[2:]):
            self.assertLess(sr.knick(a, b, c), 20.0)
        # und die Kante liegt nirgends weiter draußen als die Verbindung vom Rand des breiten Bands zur Außenkante des Asts
        x_end, y_end = links[-1]
        for x, y in links:
            self.assertLessEqual(y, 6.5 + (y_end - 6.5) * (x / x_end) + 1.5)

    def test_echte_kreuzungen_bleiben_rund(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4"}, [(1, -100, 0), (2, 0, 0)]),
                          weg({"highway": "primary", "lanes": "4"}, [(2, 0, 0), (3, 100, 0)]),
                          weg({"highway": "residential"}, [(2, 0, 0), (4, 0, 80)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)
        self.assertEqual([len(p) for p in self.plaetze(aus)], [20])

    def test_einmuendung_zweier_einbahnstrassen_ohne_gegenverkehr_ist_keine_gabelung(self):
        # beide Äste laufen vom Knoten weg (keine Richtungsfahrbahnen eines Paars) → Kreuzung wie bisher
        r = roh(strassen=[weg(self.T, [(1, -100, 0), (2, 0, 0)]), weg(self.A, [(2, 0, 0), (4, 120, 20)]),
                          weg(dict(self.A), [(2, 0, 0), (5, 120, -20)])])
        _aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)

    def test_ein_kreisverkehr_ist_keine_gabelung(self):
        # Zufahrt trifft auf einen Kreis: die beiden Ringwege laufen in entgegengesetzte Richtungen vom Knoten weg
        ring_a = {"highway": "primary", "oneway": "yes", "junction": "roundabout"}
        r = roh(strassen=[weg(self.T, [(1, -100, 0), (2, 0, 0)]),
                          weg(ring_a, [(2, 0, 0), (4, 12, 12), (6, 0, 24)]),
                          weg(dict(ring_a), [(7, 0, -24), (8, 12, -12), (2, 0, 0)])])
        _aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)

    def test_gabel_trichter_verlangt_enge_aeste_gegenueber_der_strasse(self):
        strasse = ([(0.0, 0.0), (-50.0, 0.0)], 13.0)
        eng = sr.gabel_trichter(strasse, ([(0.0, 0.0), (60.0, 8.0)], 10.0), ([(0.0, 0.0), (60.0, -8.0)], 10.0))
        self.assertIsNotNone(eng)
        weit = sr.gabel_trichter(strasse, ([(0.0, 0.0), (30.0, 60.0)], 10.0), ([(0.0, 0.0), (30.0, -60.0)], 10.0))
        self.assertIsNone(weit)                                               # über 65°
        seitlich = sr.gabel_trichter(([(0.0, 0.0), (0.0, 50.0)], 13.0), ([(0.0, 0.0), (60.0, 8.0)], 10.0),
                                     ([(0.0, 0.0), (60.0, -8.0)], 10.0))
        self.assertIsNone(seitlich)                                           # Straße liegt nicht gegenüber
        kurz = sr.gabel_trichter(strasse, ([(0.0, 0.0), (4.0, 1.0)], 10.0), ([(0.0, 0.0), (4.0, -1.0)], 10.0))
        self.assertIsNone(kurz)

    def test_gabelung_in_der_kurve_gibt_einen_gueltigen_trichter(self):
        # Straße und Äste biegen sanft ab (Bogen aus mehreren Punkten)
        t = [(-60.0, -35.0), (-40.0, -15.0), (-20.0, -5.0), (0.0, 0.0)]
        a = [(0.0, 0.0), (20.0, 4.0), (40.0, 14.0), (60.0, 30.0)]
        b = [(0.0, 0.0), (20.0, -3.0), (40.0, -8.0), (60.0, -15.0)]
        ring = sr.gabel_trichter((t[::-1], 13.0), (a, 10.0), (b, 10.0))
        self.assertIsNotNone(ring)
        flaeche = abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(ring, ring[1:] + ring[:1])) / 2)
        self.assertGreater(flaeche, 40.0)
        self.assertTrue(all(math.isfinite(x) and math.isfinite(y) for x, y in ring))


# ---------- F274 (15.12.2026): Radfahrstreifen machen das Band breiter, Fahrstreifen und Pfeile nur im Autoteil ----------

class Radfahrstreifen(unittest.TestCase):
    """Zweibahnige Straße nach Osten, 4 Fahrstreifen (13 m) plus je ein Radfahrstreifen: Band 13 + 2 × 1,85 = 16,7 m."""

    TAGS = {"highway": "secondary", "lanes": "4", "lanes:forward": "2", "lanes:backward": "2", "cycleway:both": "lane",
            "cycleway:both:lane": "exclusive", "turn:lanes:forward": "through|right", "turn:lanes:backward": "through|right"}

    def bauen(self, **zusatz):
        tags = {**self.TAGS, **zusatz}
        tags = {k: v for k, v in tags.items() if v is not None}
        return sr.markierungen_bauen(roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])]), set())

    def linien(self, aus, kind):
        return [[meter(p) for p in punkte] for k, punkte, _e in aus if k == kind]

    def test_band_ist_um_den_radfahrstreifen_breiter(self):
        aus, _z = self.bauen()
        self.assertEqual({e[0] for k, _p, e in aus if k == "fahrbahn"}, {16.7})
        self.assertEqual(sr.band_m(self.TAGS), 16.7)
        self.assertEqual(sr.band_m({**self.TAGS, "cycleway:both": None}), 13.0)
        self.assertEqual(sr.band_m({**self.TAGS, "cycleway:both": "no", "cycleway:right": "lane"}), 14.85)

    def test_fahrstreifen_verteilen_sich_nur_ueber_den_autoteil(self):
        aus, _z = self.bauen()
        mitte = {round(y, 2) for l in self.linien(aus, "mitte-voll") for _x, y in l}
        leit = {round(abs(y), 2) for l in self.linien(aus, "leit") for _x, y in l}
        self.assertEqual(mitte, {0.0})                                      # Mitte des Autoteils = Mitte des Bands
        self.assertEqual(leit, {3.25})                                      # nicht 4,175 (= 16,7 / 4)

    def test_radlinie_liegt_an_der_grenze_zwischen_autoteil_und_streifen(self):
        aus, _z = self.bauen()
        ys = {round(y, 3) for l in self.linien(aus, "rad") for _x, y in l}
        self.assertEqual(ys, {-6.625, 6.625})                              # Kante des Autoteils (6,5 m) plus halbe Linienbreite

    def test_radstreifen_ist_eine_flaeche_zwischen_autoteil_und_bandrand(self):
        aus, z = self.bauen()
        flaechen = self.linien(aus, "radstreifen")
        self.assertGreaterEqual(len(flaechen), 2)
        self.assertEqual(z["radstreifen"], len(flaechen))
        for ring in flaechen:
            ys = [abs(y) for _x, y in ring]
            self.assertAlmostEqual(min(ys), 6.5, delta=0.01)
            self.assertAlmostEqual(max(ys), 8.35, delta=0.01)
            self.assertLessEqual(max(x for x, _y in ring) - min(x for x, _y in ring), sr.RAD_STUECK_M + 0.5)
        self.assertTrue(any(y > 0 for ring in flaechen for _x, y in ring) and any(y < 0 for ring in flaechen for _x, y in ring))

    def test_aeusserer_pfeil_liegt_mindestens_einen_halben_meter_innerhalb_der_radlinie(self):
        aus, z = self.bauen()
        pfeile = self.linien(aus, "pfeil")
        self.assertEqual(z["pfeile"], 4)
        for strich in pfeile:
            for _x, y in strich:
                self.assertLessEqual(abs(y), 6.625 - 0.5 - 1e-6, y)         # Radlinie bei ±6,625 m
                for linie_y in (3.25, -3.25, 0.0):                          # und 0,5 m weg von den übrigen Linien
                    self.assertGreaterEqual(abs(y - linie_y), 0.5 - 1e-6, (y, linie_y))

    def test_pfeile_sind_ohne_radstreifen_unveraendert_mittig_im_streifen(self):
        aus, _z = self.bauen(**{"cycleway:both": None, "cycleway:both:lane": None})
        ys = sorted(round(y, 2) for l in self.linien(aus, "pfeil") for _x, y in l)
        self.assertLess(ys[0], -4.5)                                        # Abbiegeast im äußeren Streifen (Mitte bei −4,875)
        self.assertEqual(sr.band_m({**self.TAGS, "cycleway:both": None}), 13.0)

    def test_auch_ein_schutzstreifen_liegt_neben_den_fahrstreifen(self):
        # OSM zählt Radstreifen nicht zu lanes (auch advisory nicht): das Band wird ebenso breiter
        aus, z = self.bauen(**{"cycleway:both:lane": "advisory"})
        self.assertEqual({e[0] for k, _p, e in aus if k == "fahrbahn"}, {16.7})
        self.assertGreater(z["radstreifen"], 0)

    def test_einseitiger_radfahrstreifen_verschiebt_den_autoteil(self):
        aus, _z = self.bauen(**{"cycleway:both": None, "cycleway:both:lane": None, "cycleway:right": "lane"})
        self.assertEqual({e[0] for k, _p, e in aus if k == "fahrbahn"}, {14.85})
        mitte = [y for l in self.linien(aus, "mitte-voll") for _x, y in l]
        for y in mitte:                                                     # Autoteil y −5,575 … 7,425 (Süden ist rechts: +y = links)
            self.assertAlmostEqual(y, 0.925, delta=0.01)

    def test_gewendeter_weg_vertauscht_die_seiten(self):
        # oneway=-1: der Weg wird intern gewendet; cycleway:right meint die rechte Seite des Wegs in seiner gezeichneten
        # Richtung (nach Osten: Süden) – nicht die rechte Seite des Verkehrs
        r = roh(strassen=[weg({"highway": "secondary", "lanes": "2", "oneway": "-1", "cycleway:right": "lane"},
                              [(1, -100, 0), (2, 100, 0)])])
        aus, _z = sr.markierungen_bauen(r, set())
        ys = {round(meter(p)[1], 2) for k, punkte, _e in aus if k == "rad" for p in punkte}
        self.assertEqual(len(ys), 1)
        self.assertLess(next(iter(ys)), 0)                                 # Süden

    def test_haltelinie_endet_am_autoteil(self):
        r = roh(strassen=[weg(self.TAGS, [(1, -150, 0), (2, 0, 0), (3, 15, 0)]), weg(dict(self.TAGS), [(3, 15, 0), (4, 150, 0)])],
                querungen=[weg({"footway": "crossing"}, [(10, 0, -15), (2, 0, 0), (11, 0, 15)])],
                knoten={2: (0, 0, AMPEL)})
        _l, _f, _z, furten = sr.uebergaenge_bauen(r)
        aus, _z = sr.markierungen_bauen(r, {3}, furten)
        halt = self.linien(aus, "halt")
        self.assertTrue(halt)
        for (ax, ay), (bx, by) in halt:
            self.assertLessEqual(max(abs(ay), abs(by)), 6.5 + 0.01)       # nicht über den Radfahrstreifen (bis 8,35 m)


class RadfahrstreifenUndRand(unittest.TestCase):
    def test_rand_liegt_am_breiteren_band(self):
        d = tempfile.mkdtemp()
        p = Path(d) / "probe.osm"
        p.write_text('<?xml version="1.0"?><osm version="0.6"><node id="1" lat="52.5" lon="13.4" version="1"/>'
                     '<node id="2" lat="52.5" lon="13.402" version="1"/><way id="1" version="1"><nd ref="1"/><nd ref="2"/>'
                     '<tag k="highway" v="secondary"/><tag k="lanes" v="2"/><tag k="oneway" v="yes"/>'
                     '<tag k="cycleway:right" v="lane"/><tag k="parking:right:restriction" v="no_stopping"/></way></osm>')
        import strassenrand as rd
        rand, _punkte, _z = rd.lesen(p)
        self.assertEqual(len(rand), 1)
        lat = rand[0][1][0][1]
        self.assertAlmostEqual((52.5 - lat) * 111320.0, (8.5 + 1.85) / 2 + 0.6, delta=0.05)     # rechts = Süden


# ---------- F279 (15.12.2026): Pfeile als gefüllte Flächen, Vorschau hinter einem Schalter ----------

def flaeche(ring):
    """Fläche eines Rings (Schuhband), unabhängig vom Umlaufsinn."""
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))) / 2


class PfeilFlaechen(unittest.TestCase):
    ARTEN = ("through", "left", "right", "through;right", "slight_left", "left;right", "through;left;right")

    def test_alle_arten_geben_geschlossene_ringe_ohne_doppelte_punkte(self):
        for form in sr.PFEIL_FORMEN:
            for art in self.ARTEN:
                ringe = sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), art, form)
                self.assertTrue(ringe, (form, art))
                for ring in ringe:
                    self.assertGreaterEqual(len(ring), 4)
                    self.assertGreater(flaeche(ring), 0.3, (form, art))

    def test_kein_teil_ragt_ueber_die_pfeillaenge_hinaus(self):
        for form, m in sr.PFEIL_FORMEN.items():
            for art in self.ARTEN:
                for ring in sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), art, form):
                    self.assertGreaterEqual(min(x for x, _y in ring), -m["laenge"] - 1e-6, (form, art))
                    self.assertLessEqual(max(x for x, _y in ring), 1e-6, (form, art))

    def test_spitze_liegt_bei_der_vorgabe_und_laenge_stimmt(self):
        for form, m in sr.PFEIL_FORMEN.items():
            ring = sr.pfeil_flaechen((10.0, 5.0), (1.0, 0.0), "through", form)[0]
            self.assertAlmostEqual(max(x for x, _y in ring), 10.0, places=6)
            self.assertAlmostEqual(min(x for x, _y in ring), 10.0 - m["laenge"], places=6)

    def test_rms_ist_laenger_und_schlanker_als_apple(self):
        rms, apple = sr.PFEIL_FORMEN["rms"], sr.PFEIL_FORMEN["apple"]
        self.assertGreater(rms["laenge"], apple["laenge"])
        self.assertLess(rms["schaft"], apple["schaft"])
        fl = {f: flaeche(sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), "through", f)[0]) for f in sr.PFEIL_FORMEN}
        self.assertLess(fl["rms"] / sr.PFEIL_FORMEN["rms"]["laenge"], fl["apple"] / sr.PFEIL_FORMEN["apple"]["laenge"])

    def test_abbiegeast_zeigt_zur_richtigen_seite(self):
        # u = nach Osten (1, 0): rechts der Fahrtrichtung ist Süden (−y)
        for form in sr.PFEIL_FORMEN:
            rechts = sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), "right", form)
            links = sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), "left", form)
            self.assertLess(min(y for ring in rechts for _x, y in ring), -0.5)
            self.assertGreater(max(y for ring in links for _x, y in ring), 0.5)

    def test_ohne_richtung_kein_pfeil(self):
        self.assertEqual(sr.pfeil_flaechen((0.0, 0.0), (1.0, 0.0), "none", "rms"), [])

    def test_schalter_standard_bleibt_die_linienform(self):
        tags = {"highway": "secondary", "lanes": "2", "oneway": "yes", "turn:lanes": "through|right"}
        r = roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])])
        aus, _z = sr.markierungen_bauen(r, set())
        arten = {k for k, _p, _e in aus}
        self.assertIn("pfeil", arten)
        self.assertNotIn("pfeil-flaeche", arten)
        aus, _z = sr.markierungen_bauen(r, set(), None, "rms")
        arten = {k for k, _p, _e in aus}
        self.assertIn("pfeil-flaeche", arten)
        self.assertNotIn("pfeil", arten)

    def test_flaechenpfeile_halten_den_abstand_zur_radlinie(self):
        tags = {**Radfahrstreifen.TAGS}
        r = roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])])
        for form in sr.PFEIL_FORMEN:
            aus, _z = sr.markierungen_bauen(r, set(), None, form)
            for k, punkte, _e in aus:
                if k == "pfeil-flaeche":
                    for p in punkte:
                        self.assertLessEqual(abs(meter(p)[1]), 6.625 - 0.5 + 0.01, (form, meter(p)))

    def test_flaechenpfeil_wird_als_polygon_in_die_kachel_geschrieben(self):
        ring = [(13.4, 52.5), (13.4001, 52.5), (13.4001, 52.5001), (13.4, 52.5001)]
        kacheln = sr.kacheln_bauen([], [], 16, [("pfeil-flaeche", ring, None)], ())
        self.assertTrue(kacheln)
        daten = next(iter(kacheln.values()))
        self.assertIn(b"pfeil-flaeche", daten if isinstance(daten, bytes) else gzip.decompress(daten))


# ---------- A6 (15.12.2026): Schutzstreifen tragen schutz=1 ----------

class Schutzstreifen(unittest.TestCase):
    def bauen(self, lane):
        tags = {**Radfahrstreifen.TAGS, "cycleway:both:lane": lane}
        return sr.markierungen_bauen(roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])]), set())[0]

    def test_rad_seiten_unterscheidet_radfahrstreifen_und_schutzstreifen(self):
        self.assertEqual(sr.rad_seiten({"cycleway:both": "lane", "cycleway:both:lane": "advisory"}),
                         {"left": "advisory", "right": "advisory"})
        self.assertEqual(sr.rad_seiten({"cycleway:right": "lane", "cycleway:right:lane": "exclusive"}), {"right": "lane"})
        self.assertEqual(sr.rad_seiten({"cycleway:right": "lane"}), {"right": "lane"})
        self.assertEqual(sr.rad_seiten({"cycleway:left": "lane", "cycleway:right": "lane", "cycleway:right:lane": "advisory"}),
                         {"left": "lane", "right": "advisory"})
        self.assertEqual(sr.rad_seiten({"cycleway": "track"}), {})

    def test_schutzstreifen_liefert_schutz_an_linie_und_flaeche(self):
        aus = self.bauen("advisory")
        for kind in ("rad", "radstreifen"):
            teile = [e for k, _p, e in aus if k == kind]
            self.assertTrue(teile, kind)
            self.assertTrue(all(e == sr.SCHUTZ for e in teile), kind)

    def test_radfahrstreifen_traegt_kein_schutz(self):
        aus = self.bauen("exclusive")
        self.assertTrue(all(e is None for k, _p, e in aus if k in ("rad", "radstreifen")))

    def test_schutz_kommt_als_merkmal_in_die_kachel(self):
        ring = [(13.4, 52.5), (13.4001, 52.5), (13.4001, 52.5001), (13.4, 52.5001)]
        kacheln = sr.kacheln_bauen([], [], 16, [("radstreifen", ring, sr.SCHUTZ), ("rad", ring[:2], None)], ())
        daten = next(iter(kacheln.values()))
        self.assertIn(b"schutz", daten)
        self.assertEqual(daten.count(b"schutz"), 1)          # Schlüssel einmal, nur am Schutzstreifen
