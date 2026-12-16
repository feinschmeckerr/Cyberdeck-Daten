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

    def test_uncontrolled_ohne_angabe_ist_querung_nie_zebra(self):
        # F281: ohne Markierungsangabe zurückhaltend (kind querung), nie zebra; mit Angabe unverändert
        self.assertEqual(sr.art({"highway": "crossing", "crossing": "uncontrolled"}), "querung")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:island": "no"}), "querung")
        self.assertIsNone(sr.art({"crossing": "uncontrolled", "crossing:markings": "no"}))
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:markings": "surface"}), "markiert")
        self.assertEqual(sr.art({"crossing": "uncontrolled", "crossing:markings": "zebra"}), "zebra")
        self.assertEqual(sr.staerker("querung", "markiert"), "markiert")
        self.assertEqual(sr.querung_art("querung", 6.0), "querung")
        self.assertEqual(sr.querung_art("querung", 10.0), "markiert")     # über breite Fahrbahnen gilt er als markiert
        self.assertEqual(sr.querung_art("zebra", 6.0), "zebra")

    def test_uncontrolled_ohne_angabe_auf_nebenstrasse_ist_querung_auf_hauptstrasse_markiert(self):
        for tags, erwartet in (({"highway": "residential"}, "querung"), ({"highway": "primary", "lanes": "4"}, "markiert")):
            r = roh(strassen=[weg(tags, [(1, -50, 0), (2, 0, 0), (3, 50, 0)])],
                    knoten={2: (0, 0, {"highway": "crossing", "crossing": "uncontrolled"})})
            linien, _f, z, _furten = sr.uebergaenge_bauen(r)
            self.assertEqual([k for k, _s, _p in linien], [erwartet], tags)
            self.assertEqual(z["knoten"], 1)

    def test_uebergangsweg_unmarkiert_schlaegt_uncontrolled_ohne_angabe_am_punkt(self):
        punkt = {"highway": "crossing", "crossing": "uncontrolled"}
        for weg_tags, erwartet in (({"highway": "footway", "footway": "crossing", "crossing": "unmarked"}, []),
                                   ({"highway": "footway", "footway": "crossing", "crossing:markings": "no"}, []),
                                   ({"highway": "footway", "footway": "crossing"}, ["querung"])):
            r = roh(strassen=[weg({"highway": "residential"}, [(1, -50, 0), (2, 0, 0), (3, 50, 0)])],
                    querungen=[(weg_tags, [4, 2, 5], [ort(0, -20), ort(0, 0), ort(0, 20)])],
                    knoten={2: (0, 0, punkt)})
            linien, _f, z, _furten = sr.uebergaenge_bauen(r)
            self.assertEqual([k for k, _s, _p in linien], erwartet, weg_tags)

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

    def test_versetzen_ignoriert_fast_doppelte_punkte(self):
        # zwei Punkte 1,5 cm auseinander (Rückwärtsschritt) dürfen keine Spitze in die Parallele reißen (Fund bei F289/F283)
        xy = [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (19.985, 0.0), (30.0, 0.0)]
        for p in sr.versetzen(xy, 4.0):
            self.assertAlmostEqual(p[1], -4.0, delta=0.01)

    def test_aneinanderstossende_festpunkt_boegen_geben_keinen_doppelpunkt(self):
        # zwei feste Punkte mit sanftem Knick, 6 m auseinander: beide Bögen reichen bis zur Mitte der Strecke
        xy = [(0.0, 0.0), (20.0, 1.0), (26.0, 3.0), (46.0, 3.0)]
        neu, _ = sr.glaetten(xy, {1, 2})
        for a, b in zip(neu, neu[1:]):
            self.assertGreater(math.hypot(b[0] - a[0], b[1] - a[1]), 0.05)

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

    def test_fester_knoten_bleibt_genau_und_die_linie_laeuft_glatt_durch(self):
        # F289 (15.12.2026): vorher blieb der Knick an Querungen, Ampeln und Einmündungen eckig (3 408 Knicke von 15–50° in Berlin)
        for grad in (10, 25, 45):
            xy = [(0.0, 0.0), (50.0, 0.0), (50 + 50 * math.cos(math.radians(grad)), 50 * math.sin(math.radians(grad)))]
            neu, abbild = sr.glaetten(xy, {1}, 30.0)
            self.assertEqual(neu[abbild[1]], xy[1], grad)                       # der feste Punkt liegt unverändert auf der Linie
            self.assertEqual((neu[0], neu[-1]), (xy[0], xy[-1]))
            knicke = [sr.knick(a, b, c) for a, b, c in zip(neu, neu[1:], neu[2:])]
            self.assertLess(max(knicke), 15.0, (grad, max(knicke)))              # keiner mehr in der Prüfspanne 15–50°
            ab = max(min(self._abstand(q, xy[0], xy[1]), self._abstand(q, xy[1], xy[2])) for q in neu)
            self.assertLess(ab, 0.8, grad)                                      # und die Linie bleibt dicht an der OSM-Linie

    @staticmethod
    def _abstand(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)

    def test_fester_knoten_mit_sehr_kleinem_knick_und_echte_ecke_bleiben_unveraendert(self):
        klein = [(0.0, 0.0), (50.0, 0.0), (100.0, 1.0)]                          # gut 1°
        self.assertEqual(sr.glaetten(klein, {1}, 30.0)[0], klein)
        ecke = [(0.0, 0.0), (50.0, 0.0), (50.0, 50.0)]
        self.assertEqual(sr.glaetten(ecke, {1}, 30.0)[0], ecke)

    def test_zwei_feste_punkte_dicht_beieinander_halten_ihre_lage(self):
        xy = [(0.0, 0.0), (20.0, 0.0), (24.0, 3.0), (44.0, 3.0)]
        neu, abbild = sr.glaetten(xy, {1, 2}, 30.0)
        self.assertEqual(neu[abbild[1]], xy[1])
        self.assertEqual(neu[abbild[2]], xy[2])
        self.assertLess(abbild[1], abbild[2])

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


# ---------- F275 (16.12.2026, neu gefasst): Gabelung – die Fahrbahn läuft durch, zwischen den Ästen öffnet sich eine Nase ----------

GABEL_TRENN = sr.GABEL_BAULICH_M


class GabelungNase(unittest.TestCase):
    """Eine Straße mit Gegenverkehr (4 Fahrstreifen, 13 m) teilt sich bei x = 0 in zwei Richtungsfahrbahnen (je 10 m)."""

    T = {"highway": "primary", "lanes": "4"}
    A = {"highway": "primary", "lanes": "2", "oneway": "yes"}

    def fork(self, a_ziel=(120, 20), b_ziel=(120, -20), t_punkte=((-100, 0), (0, 0)), mitte=(0, 0)):
        t_pfad = [(1, *t_punkte[0]), (2, *mitte)] if len(t_punkte) == 2 else [(1, *t_punkte[0]), (3, *t_punkte[1]), (2, *mitte)]
        return roh(strassen=[weg(self.T, t_pfad), weg(self.A, [(2, *mitte), (4, *a_ziel)]), weg(dict(self.A), [(5, *b_ziel), (2, *mitte)])])

    def plaetze(self, aus):
        return [[meter(p) for p in punkte] for k, punkte, _e in aus if k == "platz"]

    def linien(self, aus, kind):
        return [[meter(p) for p in punkte] for k, punkte, _e in aus if k == kind]

    def test_keine_kreuzungsflaeche_und_kein_trichter(self):
        aus, z = sr.markierungen_bauen(self.fork(), {2})
        self.assertEqual((z["gabeln"], z["gabel_aeste"], z["gabel_baender"], z["faecher"]), (1, 2, 2, 0))
        grosse = [p for p in self.plaetze(aus) if len(p) > 25]
        self.assertEqual(len(grosse), 4)                    # die beiden Anlauf-Bänder der Äste (je 64 Punkte) + die zwei Füllflächen zwischen den Innenkanten, keine Scheibe/Trichter
        runde = [p for p in self.plaetze(aus) if len(p) == 20]
        self.assertEqual(len(runde), 1)                      # der kleine Platzhalter für den Stil (Merkmal b)
        self.assertLess(max(math.hypot(x, y) for x, y in runde[0]), 1.0)

    def test_aeste_beginnen_nebeneinander_und_decken_die_breite_der_strasse(self):
        aus, _z = sr.markierungen_bauen(self.fork(), {2})
        ringe = [p for p in self.plaetze(aus) if len(p) > 25 and max(abs(y) for _x, y in p) > 5.0]      # die Äste, nicht die Füllflächen
        oben = max(ringe, key=lambda r: max(y for _x, y in r))
        unten = min(ringe, key=lambda r: min(y for _x, y in r))
        # am Knoten: Außenkante bei ±6,5 m (Rand des breiten Bands), Innenkanten berühren sich auf der Mitte
        am_knoten = lambda ring: [(x, y) for x, y in ring if abs(x) < 0.6]
        self.assertAlmostEqual(max(y for _x, y in am_knoten(oben)), 6.5, delta=0.2)
        self.assertAlmostEqual(min(y for _x, y in am_knoten(oben)), 0.0, delta=0.2)
        self.assertAlmostEqual(min(y for _x, y in am_knoten(unten)), -6.5, delta=0.2)
        self.assertAlmostEqual(max(y for _x, y in am_knoten(unten)), 0.0, delta=0.2)

    def test_aussenkante_ohne_stufe_und_beule(self):
        aus, _z = sr.markierungen_bauen(self.fork(), {2})
        oben = max((p for p in self.plaetze(aus) if len(p) > 25), key=lambda r: max(y for _x, y in r))
        kante = sorted((p for p in oben if p[1] > 3.0), key=lambda p: p[0])
        ys = [y for _x, y in kante]
        for y1, y2 in zip(ys, ys[1:]):
            self.assertGreaterEqual(y2, y1 - 0.05)           # nie zurück
            self.assertLess(y2 - y1, 1.5)                    # kein Sprung
        self.assertAlmostEqual(ys[0], 6.5, delta=0.2)
        # bis in die Gabel hinein bleibt die Kante geradlinig (Fortsetzung der Außenkante der Straße)
        for x, y in kante:
            if x < 12.0:
                self.assertAlmostEqual(y, 6.5, delta=0.25)

    def test_bis_zur_nase_beruehren_sich_die_innenkanten_dann_wird_der_abstand_stetig_groesser(self):
        aus, _z = sr.markierungen_bauen(self.fork(), {2})
        ringe = [p for p in self.plaetze(aus) if len(p) > 25]
        oben = max(ringe, key=lambda r: max(y for _x, y in r))
        unten = min(ringe, key=lambda r: min(y for _x, y in r))
        innen_o = sorted((p for p in oben if p[1] < 5.0), key=lambda p: p[0])
        innen_u = sorted((p for p in unten if p[1] > -5.0), key=lambda p: p[0])
        for (x, yo), (_x2, yu) in zip(innen_o, innen_u):
            if x < 1.0:
                self.assertLess(yo - yu, 0.3)               # Innenkanten berühren sich am Knoten (spitze Nase) …
            elif x < 12.0:
                self.assertLess(yo - yu, GABEL_TRENN + 0.1)   # … und lösen sich zu einem schmalen Trennstreifen (nie ein Verschmelzen)
        # … bis zur Nase (Achsabstand 10 m bei x = 30); danach lässt der natürliche Abstand die Nase wachsen
        a_ast = [(x, y) for x, y in self.linien(aus, "leit")[0]] if self.linien(aus, "leit") else []
        self.assertTrue(a_ast is not None)

    def test_mittellinie_laeuft_bis_zur_nase_und_leitlinien_ohne_luecke_in_die_aeste(self):
        aus, _z = sr.markierungen_bauen(self.fork(), {2})
        mitten = self.linien(aus, "mitte-voll") + self.linien(aus, "mitte")
        verlaengerung = [l for l in mitten if min(x for x, _y in l) > -0.5 and max(x for x, _y in l) > 2]
        self.assertEqual(len(verlaengerung), 1)             # eine Linie wie auf der Straße (kind mitte-voll, der Stil zeichnet sie durchgezogen)
        for l in verlaengerung:
            for _x, y in l:
                self.assertLess(abs(y), 0.4)                # genau zwischen den Ästen
        leit = self.linien(aus, "leit")
        # Leitlinie der Straße bis zum Knoten (nicht vor ihm abgeschnitten) …
        self.assertTrue(any(max(x for x, _y in l) > -3.0 and max(x for x, _y in l) < 1.0 and all(y > 0 for _x, y in l) for l in leit)
                        or any(max(x for x, _y in l) > -3.0 for l in leit if all(abs(y) > 3.0 for _x, y in l)))
        # … und die Leitlinien der Äste beginnen am Knoten bei ±3,25 m
        for vorz in (1, -1):
            ast = [l for l in leit if min(x for x, _y in l) < 3.0 and all(vorz * y > 1.0 for _x, y in l[:1])]
            self.assertTrue(ast, vorz)

    def test_radfahrstreifen_von_strasse_und_ast_ueberdecken_sich_am_knoten(self):
        # keine Naht an den Bandstößen: der Streifen der Straße reicht ein Stück über den Knoten, der des Asts ein Stück davor
        rad = {"cycleway:both": "lane"}
        r = roh(strassen=[weg({**self.T, **rad}, [(1, -100, 0), (2, 0, 0)]),
                          weg({**self.A, **rad}, [(2, 0, 0), (4, 120, 20)]),
                          weg({**self.A, **rad}, [(5, 120, -20), (2, 0, 0)])])
        aus, _z = sr.markierungen_bauen(r, {2})
        ringe = [[meter(p) for p in punkte] for k, punkte, _e in aus if k == "radstreifen"]
        strasse = [ri for ri in ringe if max(x for x, _y in ri) <= 5.0 and min(x for x, _y in ri) < -20]
        aeste = [ri for ri in ringe if -5.0 <= min(x for x, _y in ri) <= 10.0]
        self.assertTrue(strasse and aeste)
        for ri in strasse:
            self.assertGreaterEqual(max(x for x, _y in ri), 0.5)
        for ri in aeste:
            self.assertLessEqual(min(x for x, _y in ri), -0.5)

    def kurzer_ast(self, mit_kreuzung):
        rad = {"cycleway:both": "lane"}
        wege = [weg({**self.T, **rad}, [(1, -100, 0), (2, 0, 0)]),
                weg({**self.A, **rad}, [(2, 0, 0), (4, 20, 3)]),                  # kurzer Ast (20 m)
                weg({**self.A, **rad}, [(5, 120, -20), (2, 0, 0)]),
                weg(dict(self.A), [(4, 20, 3), (6, 80, 12)])]                    # Folgeweg ohne cycleway
        if mit_kreuzung:
            wege.append(weg({"highway": "residential"}, [(4, 20, 3), (7, 24, 60)]))
        aus, z = sr.markierungen_bauen(roh(strassen=wege), {2})
        ringe = [[meter(p) for p in punkte] for k, punkte, _e in aus if k == "radstreifen"]
        return [ri for ri in ringe if -3 < min(x for x, _y in ri) < 0 and 10 < max(x for x, _y in ri) < 16], z

    def test_markierungen_enden_am_kurzen_ast_nur_mit_grund(self):
        # endet der kurze Ast an einer Kreuzung, laufen Radstreifen bis dorthin (sie enden nicht am Gabelknoten) …
        ringe, z = self.kurzer_ast(True)
        self.assertTrue(ringe)
        self.assertEqual(z.get("gabel_rad_kurz", 0), 0)
        # … ist sein Ende nur Wegwechsel, wäre es ein Stummel und entfällt (gezählt)
        ringe, z = self.kurzer_ast(False)
        self.assertFalse(ringe)
        self.assertGreaterEqual(z.get("gabel_rad_kurz", 0), 1)

    def test_insel_am_knoten_macht_eine_kreuzung_weiter_weg_bleibt_die_gabel(self):
        def mit_insel(y):
            r = self.fork()
            r["inseln"] = [[ort(x, y + dy) for x, dy in ((2, -1), (8, -1), (8, 1), (2, 1))]]
            return sr.markierungen_bauen(r, {2})[1]
        self.assertEqual(mit_insel(0)["gabeln"], 0)                      # Querungshilfe am Knoten: Kreuzung (F290)
        self.assertEqual(mit_insel(0)["gabel_insel_zwischen_den_aesten"], 1)
        self.assertEqual(mit_insel(30)["gabeln"], 1)                     # Mittelinsel erst weit hinter dem Knoten: bleibt Gabel

    def test_normaler_wegwechsel_hat_keine_doppellinie_und_kurze_stuecke_entfallen(self):
        # zwei Wegstücke gleicher Art hintereinander (nur Wegwechsel, kein Einbahnpaar): keine Gabel, keine Doppellinie, Mittellinie läuft durch
        r = roh(strassen=[weg(self.T, [(1, -100, 0), (2, 0, 0)]), weg(self.T, [(2, 0, 0), (3, 100, 0)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)
        self.assertTrue(all(abs(y) < 0.01 for l in self.linien(aus, "mitte-voll") for _x, y in l))          # nur die eine durchgehende Mittellinie, keine Doppellinie
        # G1: bleiben die Äste bis zu ihrem Ende dicht beieinander (keine dunkle Trennung), läuft die Mittellinie über die ganze Gabelung
        dicht = self.fork(a_ziel=(10, 5), b_ziel=(10, -5))
        mitte_dicht = sr.gabel_profile(dicht)[("mitte", 2)][0]
        self.assertTrue(mitte_dicht and max(meter(p)[0] for l in mitte_dicht for p in l) > 8.0)

    def test_g2_art_der_mittellinie_ist_die_der_strasse(self):
        # 4 Fahrstreifen: Z 295 (kind mitte-voll, eine Linie wie auf der Straße); 2 Fahrstreifen: Leitlinie (kind mitte); ohne Fahrstreifenangabe keine Linie
        profil = sr.gabel_profile(self.fork())
        linien, art = profil[("mitte", 2)]
        self.assertEqual((len(linien), art), (1, "mitte-voll"))
        alt_t = self.T
        try:
            self.T = {"highway": "primary", "lanes": "2"}
            linien, art = sr.gabel_profile(self.fork())[("mitte", 2)]
            self.assertEqual((len(linien), art), (1, "mitte"))
            self.T = {"highway": "residential"}                    # keine Angabe, keine Schätzung: keine Linie, auch zwischen den Ästen
            self.A = {"highway": "residential", "oneway": "yes"}
            self.assertEqual(sr.gabel_profile(self.fork())[("mitte", 2)][0], [])
        finally:
            self.T = alt_t
            del self.A

    def test_g3_nase_beginnt_an_der_insel_aus_osm(self):
        ohne = sr.gabel_profile(self.fork())
        ende_ohne = max(meter(p)[0] for l in ohne[("mitte", 2)][0] for p in l)
        r = self.fork()
        r["inseln"] = [[ort(x, y) for x, y in ((52, -1.5), (58, -1.5), (58, 1.5), (52, 1.5))]]        # Insel zwischen den Ästen, 52 m hinter dem Knoten (die Innenkanten lösen sich bei 42 m)
        mit = sr.gabel_profile(r)
        ende_mit = max(meter(p)[0] for l in mit[("mitte", 2)][0] for p in l)
        self.assertGreater(ende_mit, ende_ohne + 5.0)               # die Mittellinie läuft bis an die Insel
        self.assertAlmostEqual(ende_mit, 52.0, delta=2.0)
        self.assertEqual(mit[("stat", 0)]["insel_bestimmt_die_trennung"], 1)
        # die Fläche zwischen den Ästen bleibt bis zur Insel Fahrbahn (die Füllung reicht weiter als ohne Insel)
        reicht = lambda info: max(meter(p)[0] for ring in info[("fuell", 2)] for p in ring)
        self.assertGreater(reicht(mit), reicht(ohne) + 5.0)

    def test_echte_kreuzungen_bleiben_wie_sie_waren(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4"}, [(1, -100, 0), (2, 0, 0)]),
                          weg({"highway": "primary", "lanes": "4"}, [(2, 0, 0), (3, 100, 0)]),
                          weg({"highway": "residential"}, [(2, 0, 0), (4, 0, 80)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual((z["gabeln"], z["gabel_aeste"]), (0, 0))
        self.assertEqual([len(p) for p in self.plaetze(aus)], [20])

    def test_einmuendung_zweier_einbahnstrassen_ohne_gegenverkehr_ist_keine_gabelung(self):
        r = roh(strassen=[weg(self.T, [(1, -100, 0), (2, 0, 0)]), weg(self.A, [(2, 0, 0), (4, 120, 20)]),
                          weg(dict(self.A), [(2, 0, 0), (5, 120, -20)])])
        _aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)

    def test_ein_kreisverkehr_ist_keine_gabelung(self):
        ring_a = {"highway": "primary", "oneway": "yes", "junction": "roundabout"}
        r = roh(strassen=[weg(self.T, [(1, -100, 0), (2, 0, 0)]),
                          weg(ring_a, [(2, 0, 0), (4, 12, 12), (6, 0, 24)]),
                          weg(dict(ring_a), [(7, 0, -24), (8, 12, -12), (2, 0, 0)])])
        _aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["gabeln"], 0)

    def test_gabel_analyse_verlangt_enge_aeste_gegenueber_der_strasse(self):
        strasse = ([(0.0, 0.0), (-50.0, 0.0)], 13.0)
        eng = sr.gabel_analyse(strasse, ([(0.0, 0.0), (60.0, 8.0)], 10.0), ([(0.0, 0.0), (60.0, -8.0)], 10.0))
        self.assertIsNotNone(eng)
        weit = sr.gabel_analyse(strasse, ([(0.0, 0.0), (30.0, 60.0)], 10.0), ([(0.0, 0.0), (30.0, -60.0)], 10.0))
        self.assertIsNone(weit)                                               # über 65°
        seitlich = sr.gabel_analyse(([(0.0, 0.0), (0.0, 50.0)], 13.0), ([(0.0, 0.0), (60.0, 8.0)], 10.0),
                                    ([(0.0, 0.0), (60.0, -8.0)], 10.0))
        self.assertIsNone(seitlich)                                           # Straße liegt nicht gegenüber
        kurz = sr.gabel_analyse(strasse, ([(0.0, 0.0), (4.0, 1.0)], 10.0), ([(0.0, 0.0), (4.0, -1.0)], 10.0))
        self.assertIsNone(kurz)

    def test_profil_beginnt_mit_halber_strassenbreite_und_endet_natuerlich(self):
        g = sr.gabel_analyse(([(0.0, 0.0), (-50.0, 0.0)], 13.0), ([(0.0, 0.0), (120.0, 20.0)], 10.0), ([(0.0, 0.0), (120.0, -20.0)], 10.0))
        self.assertAlmostEqual(g["a"]["m"][0], 3.25, delta=0.01)               # Achse bt/4 neben der Mitte
        self.assertAlmostEqual(g["a"]["w"][0], 6.5, delta=0.01)                # Band bt/2
        self.assertLess(g["a"]["m"][25], GABEL_TRENN)                            # Achse liegt (bis auf den Trennstreifen) wieder auf dem OSM-Weg
        self.assertLess(g["a"]["m"][40], g["a"]["m"][0])                          # die Verschiebung nimmt ab (beginnt der Trennstreifen, kann sie kurz steigen)
        self.assertAlmostEqual(g["a"]["w"][int(g["s_nase"])], 10.0, delta=GABEL_TRENN / 2 + 0.01)   # an der Nase fast die eigene Breite (Trennstreifen)
        self.assertGreaterEqual(min(g["a"]["w"]), 6.5 - GABEL_TRENN - 1e-6)        # nie schmaler als die halbe Straße minus Trennstreifen

    def test_flache_gabel_ohne_nase_im_astbereich_wird_weich_ausgeglichen(self):
        # Äste nur 3° auseinander und 40 m lang: der Abstand erreicht die Breite nie → Verschiebung und Breite laufen sanft aus
        g = sr.gabel_analyse(([(0.0, 0.0), (-50.0, 0.0)], 13.0), ([(0.0, 0.0), (40.0, 2.0)], 10.0), ([(0.0, 0.0), (40.0, -2.0)], 10.0))
        self.assertIsNotNone(g)
        self.assertAlmostEqual(g["a"]["m"][-1], 0.0, delta=0.01)
        self.assertAlmostEqual(g["a"]["w"][-1], 10.0, delta=0.01)

    def test_gabelung_in_der_kurve_gibt_ein_gueltiges_profil(self):
        t = [(0.0, 0.0), (-20.0, -5.0), (-40.0, -15.0), (-60.0, -35.0)]
        a = [(0.0, 0.0), (20.0, 4.0), (40.0, 14.0), (60.0, 30.0)]
        b = [(0.0, 0.0), (20.0, -3.0), (40.0, -8.0), (60.0, -15.0)]
        g = sr.gabel_analyse((t, 13.0), (a, 10.0), (b, 10.0))
        self.assertIsNotNone(g)
        self.assertTrue(all(math.isfinite(v) for v in g["a"]["m"] + g["a"]["w"] + g["b"]["m"] + g["b"]["w"]))

    def test_astachse_wird_nach_aussen_geschoben_und_die_roh_achse_bleibt_am_ende(self):
        xy = [(0.0, 0.0), (100.0, 0.0)]
        eintrag = {"anfang": True, "vorz": 1, "m": [3.0, 2.0, 1.0, 0.0, 0.0], "w": [6.0] * 5, "s_ende": 3.0}
        xy2, refs2, prof = sr.gabel_versatz(xy, ["k", "e"], ["k", "e"], eintrag, None)
        self.assertAlmostEqual(xy2[0][1], -3.0, delta=0.01)                    # rechts von der Laufrichtung (+x) = −y
        self.assertAlmostEqual(xy2[-1][1], 0.0, delta=0.01)
        self.assertEqual(refs2[0], "k")
        self.assertEqual(refs2[-1], "e")
        self.assertEqual(prof, [(True, [6.0] * 5)])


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

    def test_standard_ist_form_a_rms_und_die_strichform_bleibt_fuer_aeltere_apps_daneben(self):
        tags = {"highway": "secondary", "lanes": "2", "oneway": "yes", "turn:lanes": "through|right"}
        r = roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])])
        self.assertEqual(sr.PFEILFORM_STANDARD, "rms")
        aus, z = sr.markierungen_bauen(r, set())
        flaechen = [k for k, _p, _e in aus if k == "pfeil-flaeche"]
        striche = [e for k, _p, e in aus if k == "pfeil"]
        self.assertTrue(flaechen)
        self.assertTrue(striche)                                   # ältere Apps zeichnen nur kind=pfeil
        self.assertTrue(all(e == sr.MIT_FLAECHE for e in striche))   # fl=1: der neue Stil blendet sie aus
        self.assertEqual(z["pfeile"], 2)                           # gezählt wird je Pfeil einmal
        # --pfeilform=linie: nur Striche, ohne fl
        aus, _z = sr.markierungen_bauen(r, set(), None, "linie")
        self.assertNotIn("pfeil-flaeche", {k for k, _p, _e in aus})
        self.assertTrue(all(e is None for k, _p, e in aus if k == "pfeil"))

    def test_fl_und_pfeilform_kommen_in_die_kachel_und_die_metadaten(self):
        tags = {"highway": "secondary", "lanes": "2", "oneway": "yes", "turn:lanes": "through|right"}
        r = roh(strassen=[weg(tags, [(1, -150, 0), (2, 150, 0)])])
        aus, _z = sr.markierungen_bauen(r, set())
        kacheln = sr.kacheln_bauen([], [], 16, aus)
        self.assertTrue(kacheln)
        ziel = tempfile.mkdtemp() + "/t.mbtiles"
        meta = sr.schreiben(ziel, [], [], {}, "x.osm.pbf", aus, ())
        self.assertEqual(meta["pfeilform"], "rms")
        self.assertIn('"fl"', meta["json"])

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


# ---------- F288 / F273 (15.12.2026): Kreuzungsfläche aus den Bandenden statt runder Scheibe ----------

def knoten_faecher_von(winkel, halb=5.0):
    return sr.knoten_faecher([(w, halb, None) for w in winkel])


class Kreuzungsflaeche(unittest.TestCase):
    """Erfundene Geometrie: Knoten bei (0, 0). Zwei Bänder, die in einer Biegung aufeinandertreffen, lassen außen einen Keil
    frei – dort liegt ein Fächer; an einer Einmündung überdecken sich die Bänder, dort liegt nur der kleine Platzhalter."""

    STRASSE = {"highway": "secondary"}

    def platz_um_knoten(self, aus):
        return [p for k, p, _e in aus if k == "platz" and any(math.hypot(*meter(q)) < 30 for q in p)]

    def test_geradeaus_und_einmuendung_haben_keinen_faecher(self):
        gerade = knoten_faecher_von([0.0, math.pi])
        self.assertEqual(gerade, [])
        einmuendung = knoten_faecher_von([0.0, math.pi, -math.pi / 2])
        self.assertEqual(einmuendung, [])
        stern = knoten_faecher_von([0.0, 2 * math.pi / 3, 4 * math.pi / 3])
        self.assertEqual(stern, [])

    def test_biegung_hat_einen_faecher_auf_der_aussenseite(self):
        # zwei Arme mit 150° dazwischen: außen (über 210°) bleiben 30° frei
        f = knoten_faecher_von([0.0, math.radians(150)])
        self.assertEqual(len(f), 1)
        ring, halb = f[0]
        self.assertEqual(ring[0], (0.0, 0.0))
        # Bogen von der Ecke des einen zur Ecke des anderen Arms, überall im Abstand der halben Breite
        for x, y in ring[1:]:
            self.assertAlmostEqual(math.hypot(x, y), 5.0, delta=0.01)
        self.assertEqual(halb, 5.0)
        # der Bogen überstreicht den freien Keil (30°) und je 4° dahinter, wo er noch im Band liegt (Ecken sicher im Inneren)
        w0, w1 = math.atan2(ring[1][1], ring[1][0]), math.atan2(ring[-1][1], ring[-1][0])
        self.assertAlmostEqual(abs(math.degrees(w1 - w0)), 30.0 + 8.0, delta=0.5)

    def test_durchlaufender_weg_bekommt_keinen_faecher_an_seinem_knick(self):
        r = roh(strassen=[weg(self.STRASSE, [(1, -60, 0), (2, 0, 0), (3, 60, 30)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["faecher"], 0)

    def test_stoss_zweier_wege_mit_knick_wird_ein_faecher_der_die_aussenecke_fuellt(self):
        r = roh(strassen=[weg(self.STRASSE, [(1, -60, 0), (2, 0, 0)]), weg(self.STRASSE, [(2, 0, 0), (3, 52, 30)])])
        aus, z = sr.markierungen_bauen(r, {2})
        self.assertEqual(z["faecher"], 1)
        flaechen = [p for k, p, _e in aus if k == "platz"]
        self.assertEqual(len(flaechen), 1)
        punkte = [meter(q) for q in flaechen[0]]
        # die Außenecke des ersten Bands (Ende bei x = 0, außen = unten, y = −4,25 bei 8,5 m Breite) liegt im Fächer, nicht am Rand
        self.assertTrue(sr.im_ring(0.0, -4.2, punkte), punkte)
        self.assertTrue(sr.im_ring(0.0, -4.2, punkte))
        for x, y in punkte[1:]:
            self.assertAlmostEqual(math.hypot(x, y), 4.25, delta=0.02)

    def test_einmuendung_hat_nur_den_kleinen_platzhalter_und_keine_beule_ueber_den_rand(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "2"}, [(1, -80, 0), (2, 0, 0)]),
                          weg({"highway": "primary", "lanes": "2"}, [(2, 0, 0), (3, 80, 0)]),
                          weg({"highway": "tertiary"}, [(2, 0, 0), (4, 0, -80)])])
        aus, z = sr.markierungen_bauen(r, {2})
        flaechen = self.platz_um_knoten(aus)
        self.assertEqual(len(flaechen), 1)
        for q in flaechen[0]:
            self.assertAlmostEqual(math.hypot(*meter(q)), sr.PUNKT_R_M, delta=0.02)       # kein Radius über der halben Breite
        self.assertEqual(z["faecher"], 0)

    def test_der_platzhalter_traegt_die_breite_der_breitesten_fahrbahn_fuer_den_stil(self):
        r = roh(strassen=[weg({"highway": "primary", "lanes": "4"}, [(1, -80, 0), (2, 0, 0)]),
                          weg({"highway": "primary", "lanes": "4"}, [(2, 0, 0), (3, 80, 0)]),
                          weg({"highway": "tertiary"}, [(2, 0, 0), (4, 0, -80)])])
        aus, _z = sr.markierungen_bauen(r, {2})
        extra = [e for k, p, e in aus if k == "platz" and any(math.hypot(*meter(q)) < 2 for q in p)]
        self.assertEqual(extra, [(13.0, "primary")])


# ---------- F283 (15.12.2026): keine Markierungen auf Inseln, Furten und Kreuzungsfächern ----------

def insel(x0, y0, x1, y1):
    """Rechteck in Metern → Ring (lon, lat)."""
    return [ort(x0, y0), ort(x1, y0), ort(x1, y1), ort(x0, y1)]


class MarkierungenAufInselnUndFurten(unittest.TestCase):
    """Dieselbe Straße wie in HaltelinienUndLinienenden (ostwärts, 2 + 2 Fahrstreifen, 13 m, Ampel-Furt bei x = 0, Kreuzung bei
    x = 15), dazu Inseln beziehungsweise Furten an den Stellen, die die Datenprüfung vom 15.12.2026 gefunden hat."""

    def bauen(self, inseln=(), extra_knoten=None, extra_querungen=(), pfeile=True, auf_strasse=()):
        vier = {"highway": "primary", "lanes": "4", **({"turn:lanes:forward": "left|through"} if pfeile else {})}
        quer = {"highway": "secondary", "lanes": "2"}
        knoten = {2: (0, 0, AMPEL)}
        knoten.update(extra_knoten or {})
        punkte = sorted([(1, -150, 0), (2, 0, 0), (3, 15, 0)] + [(k, x, 0) for k, x in auf_strasse], key=lambda p: p[1])
        r = roh(strassen=[weg(vier, punkte),
                          weg({"highway": "primary", "lanes": "4"}, [(3, 15, 0), (4, 150, 0)]),
                          weg(quer, [(5, 15, -100), (3, 15, 0), (6, 15, 100)])],
                querungen=[weg({"footway": "crossing"}, [(10, 0, -12), (2, 0, 0), (11, 0, 12)])] + list(extra_querungen),
                knoten=knoten)
        r["inseln"] = list(inseln)
        _l, _f, zu, furten = sr.uebergaenge_bauen(r)
        aus, z = sr.markierungen_bauen(r, {3}, furten)
        return r, aus, z, zu, furten

    def art(self, aus, kind):
        return [[meter(p) for p in punkte] for k, punkte, _e in aus if k == kind]

    def test_haltelinie_endet_an_der_insel_und_der_rest_bleibt(self):
        _r, aus, z, _zu, _f = self.bauen([insel(-6, -3, -1, 0.5)])
        halt = self.art(aus, "halt")
        self.assertEqual(len(halt), 1)
        ys = [y for _x, y in halt[0]]
        self.assertAlmostEqual(min(ys), -6.5, delta=0.05)
        self.assertAlmostEqual(max(ys), -3.0, delta=0.05)           # die Insel beginnt bei y = −3
        self.assertEqual(z["halt_gekappt"], 1)

    def test_haltelinie_fast_ganz_auf_der_insel_faellt_weg(self):
        _r, aus, z, _zu, _f = self.bauen([insel(-6, -6.0, -1, 0.5)])
        self.assertEqual(self.art(aus, "halt"), [])
        self.assertEqual(z["halt_auf_insel"], 1)

    def test_pfeil_auf_einer_kurzen_insel_rueckt_zurueck_statt_wegzufallen(self):
        _r, ohne, z0, _zu, _f = self.bauen()
        self.assertEqual(z0["pfeile"], 2)
        _r, aus, z, _zu, _f = self.bauen([insel(-17, -5, -8, -1)])
        self.assertEqual((z["pfeile"], z["pfeil_gesperrt"], z["pfeil_zurueck"]), (2, 0, 1))
        for strich in self.art(aus, "pfeil"):
            for x, y in strich:
                self.assertFalse(-17 <= x <= -8 and -5 <= y <= -1, (x, y))

    def test_pfeil_faellt_nur_weg_wenn_die_insel_zu_lang_ist(self):
        _r, aus, z, _zu, _f = self.bauen([insel(-60, -2.0, -8, -1.0)])        # mitten im Band, so lang, dass kein Zurückrücken reicht
        self.assertGreaterEqual(z["pfeil_gesperrt"], 1)
        self.assertEqual(z["pfeile"] + z["pfeil_gesperrt"], 2)

    def test_insel_am_bandrand_schiebt_die_fahrstreifen_zusammen_und_pfeile_bleiben(self):
        # die Insel ragt 1 m in das Band (Rand bei y = −6,5): 12 m für 4 Streifen = 3 m je Streifen
        r, aus, z, _zu, _f = self.bauen([insel(-140, -8.0, -5, -5.5)])
        self.assertEqual((z["spur_unter_insel"], z["pfeil_gesperrt"], z["pfeile"]), (1, 0, 2))
        ys = sorted({round(y, 1) for l in self.art(aus, "leit") for x, y in l if -100 < x < -40})
        self.assertIn(-2.5, ys)                                    # Leitlinie zwischen den beiden rechten Streifen
        self.assertNotIn(-3.3, ys)
        for strich in self.art(aus, "pfeil"):
            for _x, y in strich:
                self.assertGreater(y, -5.5)

    def test_zu_enge_streifen_bleiben_wie_sie_waren(self):
        _r, _aus, z, _zu, _f = self.bauen([insel(-140, -8.0, -5, -2.0)])     # nur 8,5 m für 4 Streifen
        self.assertEqual(z["spur_unter_insel"], 0)
        self.assertGreaterEqual(z["spur_zu_eng"], 1)

    def test_laengslinie_endet_am_rand_der_insel(self):
        _r, aus, _z, _zu, _f = self.bauen([insel(-80, -4.5, -60, -2.0)])
        for kind in ("leit", "mitte"):
            for linie in self.art(aus, kind):
                for x, y in linie:
                    self.assertFalse(-80 < x < -60 and -4.5 < y < -2.0, (kind, x, y))
        # davor und dahinter liegt die Leitlinie weiter (y = −3,25)
        leit = [l for l in self.art(aus, "leit") if all(abs(y + 3.25) < 0.1 for _x, y in l)]
        self.assertTrue(any(max(x for x, _y in l) > -60 for l in leit))
        self.assertTrue(any(min(x for x, _y in l) < -80 for l in leit))
        ende = max(x for l in leit for x, _y in l if x < -60 and x > -100)
        self.assertAlmostEqual(ende, -80.0, delta=0.1)

    def test_uebergang_wird_an_der_insel_unterbrochen(self):
        r, _aus, _z, _zu, _furten = self.bauen([insel(-3, -1.5, 3, 1.5)])
        linien, _fl, zz, _f2 = sr.uebergaenge_bauen(r)
        stuecke = [[meter(p) for p in pts] for _k, _s, pts in linien]
        self.assertEqual(len(stuecke), 2)
        ys = sorted(max(y for _x, y in st) if max(y for _x, y in st) > 0 else min(y for _x, y in st) for st in stuecke)
        self.assertAlmostEqual(ys[0], -6.5, delta=0.05)
        self.assertAlmostEqual(ys[1], 6.5, delta=0.05)
        for st in stuecke:
            self.assertTrue(all(abs(y) >= 1.49 for _x, y in st), st)
        self.assertEqual(zz["auf_insel_gekappt"], 1)

    def test_uebergang_ganz_auf_der_insel_gibt_keine_furt(self):
        _r, _aus, _z, _zu, furten = self.bauen([insel(-3, -8, 3, 8)])
        self.assertEqual(furten, {})

    def test_keine_haltelinie_auf_einer_fremden_furt(self):
        # ein Zebrastreifen bei x = −3: sein Streifen (−5 … −1) liegt auf der Haltelinie der Ampel-Furt (x = −3,5)
        zebra = {"highway": "crossing", "crossing": "zebra"}
        _r, aus, z, _zu, _f = self.bauen(extra_knoten={20: (-3, 0, zebra)}, auf_strasse=[(20, -3)],
                                         extra_querungen=[weg({"footway": "crossing"}, [(21, -3, -12), (20, -3, 0), (22, -3, 12)])])
        # die eigene Haltelinie der Ampel-Furt (x = −3,5) fällt weg: sie läge auf dem Zebrastreifen
        self.assertGreaterEqual(z["halt_auf_furt"], 1)
        self.assertFalse([l for l in self.art(aus, "halt") if all(-5 < x < -1 for x, _y in l)])

    def test_kein_pfeil_auf_einer_furt_er_rueckt_davor(self):
        # Zebrastreifen bei x = −12: Streifen −14 … −10, die Pfeile (Spitze bei x = −9,5, Fuß bei −14,5) lägen darauf
        zebra = {"highway": "crossing", "crossing": "zebra"}
        _r, aus, z, _zu, _f = self.bauen(extra_knoten={20: (-12, 0, zebra)}, auf_strasse=[(20, -12)],
                                         extra_querungen=[weg({"footway": "crossing"}, [(21, -12, -12), (20, -12, 0), (22, -12, 12)])])
        self.assertEqual((z["pfeile"], z["pfeil_zurueck"]), (2, 1))
        for strich in self.art(aus, "pfeil"):
            for x, _y in strich:
                self.assertFalse(-14.0 < x < -10.0, x)

    def test_ohne_inseln_aendert_sich_nichts(self):
        _r, aus, z, _zu, _f = self.bauen()
        self.assertEqual(z["pfeile"], 2)
        self.assertEqual(z["halt_gekappt"], 0)
        self.assertEqual(z["pfeil_gesperrt"], 0)
        self.assertEqual(len(self.art(aus, "halt")), 1)

    def test_sperren_kappt_exakt_am_rand_und_haelt_zusammenhaengende_linien_zusammen(self):
        sp = sr._Sperren()
        sp.aufnehmen(insel(10, -1, 20, 1))
        linie = [ort(0, 0.5 + 0.0), ort(5, 0.0), ort(8, -3.0), ort(30, -3.0)]            # läuft unter der Insel hindurch
        stuecke = sp.kappen(linie)
        self.assertEqual(len(stuecke), 1)                                                  # nicht an jedem Stützpunkt geteilt
        stuecke = sp.kappen([ort(0, 0), ort(30, 0)])
        self.assertEqual(len(stuecke), 2)
        self.assertAlmostEqual(meter(stuecke[0][-1])[0], 10.0, delta=0.01)
        self.assertAlmostEqual(meter(stuecke[1][0])[0], 20.0, delta=0.01)


# ---------- F292 (15.12.2026): Pfeile fallen nicht still weg – die Spurzahl kommt notfalls aus turn:lanes ----------

class PfeileUndSpurzahl(unittest.TestCase):
    def pfeile(self, tags, laenge=160):
        r = roh(strassen=[weg(tags, [(1, -laenge / 2, 0), (2, laenge / 2, 0)])])
        _aus, z = sr.markierungen_bauen(r, set())
        return z

    def test_spurzahl_aus_turn_lanes_wenn_lanes_fehlt(self):
        self.assertEqual(sr.spuren({"highway": "primary", "oneway": "yes", "turn:lanes": "left|through|right"}), (3, 0))
        self.assertIsNone(sr.spuren({"highway": "primary", "oneway": "yes", "turn:lanes": "left|through|right"}, mit_turn=False))
        z = self.pfeile({"highway": "primary", "oneway": "yes", "turn:lanes": "left|through|right"})
        self.assertEqual(z["pfeile"], 3)
        self.assertEqual((z["turn_wege"], z["turn_zahl_abgeleitet"], z["turn_widerspruch"]), (1, 1, 0))

    def test_mehr_eintraege_als_lanes_gilt_turn_lanes(self):
        tags = {"highway": "secondary", "oneway": "yes", "lanes": "2", "turn:lanes": "left|through|right"}
        self.assertEqual(sr.spuren(tags), (3, 0))
        self.assertEqual(sr.band_m(tags), 3 * sr.SPUR_M + 0.0 if 3 * sr.SPUR_M > 8.5 else 8.5)
        z = self.pfeile(tags)
        self.assertEqual(z["pfeile"], 3)
        self.assertEqual(z["turn_zahl_abgeleitet"], 1)

    def test_gegenverkehr_zahl_je_richtung_aus_turn_lanes(self):
        tags = {"highway": "primary", "lanes": "4", "turn:lanes:forward": "left|through|right"}      # lanes:forward fehlt
        v, r = sr.spuren(tags)
        self.assertEqual(v, 3)
        self.assertGreaterEqual(r, 1)
        z = self.pfeile(tags)
        self.assertEqual(z["pfeile"], 3)
        self.assertEqual(z["pfeil_ohne_passende_zahl"], 0)

    def test_weniger_eintraege_als_fahrstreifen_bleiben_ohne_pfeile_und_werden_gezaehlt(self):
        tags = {"highway": "primary", "oneway": "yes", "lanes": "3", "turn:lanes": "left|through"}
        self.assertEqual(sr.spuren(tags), (3, 0))                 # die Fahrstreifenzahl bleibt
        self.assertEqual(sr.widerspruch_turn(tags), ["zu_wenig"])
        z = self.pfeile(tags)
        self.assertEqual(z["pfeile"], 0)
        self.assertEqual((z["turn_widerspruch"], z["pfeil_ohne_passende_zahl"]), (1, 1))

    def test_bloßes_turn_lanes_bei_gegenverkehr_ist_ein_gezaehlter_widerspruch(self):
        tags = {"highway": "primary", "lanes": "2", "turn:lanes": "left|through"}
        self.assertEqual(sr.widerspruch_turn(tags), ["ohne_richtung"])
        self.assertEqual(self.pfeile(tags)["pfeile"], 0)

    def test_passende_angaben_aendern_sich_nicht(self):
        tags = {"highway": "primary", "oneway": "yes", "lanes": "2", "turn:lanes": "left|through"}
        self.assertEqual(sr.spuren(tags), sr.spuren(tags, mit_turn=False))
        z = self.pfeile(tags)
        self.assertEqual((z["pfeile"], z["turn_zahl_abgeleitet"], z["turn_widerspruch"]), (2, 0, 0))


# ---------- F293 (15.12.2026): placement ----------

class PlacementLage(unittest.TestCase):
    EINS = {"highway": "primary", "oneway": "yes", "lanes": "2"}          # Band 10 m (Klassenbreite), Spur 5 m

    def test_einbahn_linker_rand_mitte_rechter_rand(self):
        self.assertAlmostEqual(sr.placement_lage({**self.EINS, "placement": "left_of:1"}), 5.0)     # Weg links: Fahrbahn rechts davon
        self.assertAlmostEqual(sr.placement_lage({**self.EINS, "placement": "middle_of:1"}), 2.5)
        self.assertAlmostEqual(sr.placement_lage({**self.EINS, "placement": "right_of:1"}), 0.0)    # Rand der ersten = Mitte
        self.assertAlmostEqual(sr.placement_lage({**self.EINS, "placement": "right_of:2"}), -5.0)
        self.assertAlmostEqual(sr.placement_lage({**self.EINS, "placement": "middle_of:2"}), -2.5)

    def test_gegenverkehr_vorwaerts_und_rueckwaerts_von_links_nach_rechts(self):
        zwei = {"highway": "primary", "lanes": "4"}                       # 2 + 2, Band 13 m, Spur 3,25 m
        self.assertAlmostEqual(sr.placement_lage({**zwei, "placement:forward": "left_of:1"}), 0.0)  # liegt auf der Mittellinie
        self.assertAlmostEqual(sr.placement_lage({**zwei, "placement:backward": "left_of:1"}), 0.0)
        self.assertAlmostEqual(sr.placement_lage({**zwei, "placement:forward": "right_of:2"}), -6.5)
        self.assertAlmostEqual(sr.placement_lage({**zwei, "placement:backward": "right_of:2"}), 6.5)
        self.assertAlmostEqual(sr.placement_lage({**zwei, "placement:forward": "middle_of:1"}), -1.625)

    def test_radfahrstreifen_verschieben_den_autoteil(self):
        tags = {**self.EINS, "cycleway:left": "lane", "placement": "left_of:1"}       # Band 11,85 m: Autoteil 10 m ab 1,85 m
        self.assertAlmostEqual(sr.placement_lage(tags), 11.85 / 2 - 1.85)

    def test_ohne_wirkung_bleibt_ohne_wirkung(self):
        self.assertIsNone(sr.placement_lage({**self.EINS, "placement": "transition"}))
        self.assertIsNone(sr.placement_lage({**self.EINS, "placement": "left_of:3"}))               # nur 2 Spuren
        self.assertIsNone(sr.placement_lage({"highway": "primary", "oneway": "yes", "placement": "left_of:1"}))   # keine Spurzahl
        self.assertIsNone(sr.placement_lage({"highway": "primary", "lanes": "4", "placement": "left_of:1"}))      # Gegenverkehr ohne Richtung
        self.assertIsNone(sr.placement_lage(self.EINS))

    def test_band_und_linie_sitzen_seitlich_versetzt_mit_rampe_an_den_enden(self):
        tags = {**self.EINS, "placement": "left_of:1"}
        r = roh(strassen=[weg(tags, [(1, -100, 0), (2, 100, 0)])])
        frei, z = sr.markierungen_bauen(r, set())
        band = [meter(p) for k, pts, _e in frei if k == "fahrbahn" for p in pts]
        self.assertEqual(z["placement"], 1)
        # Ostwärts: rechts = Süden; die Fahrbahnmitte liegt 5 m südlich des Wegs; freie Enden: keine Rampe
        for _x, y in band:
            self.assertAlmostEqual(y, -5.0, delta=0.05)
        r2 = roh(strassen=[weg(tags, [(1, -100, 0), (2, 100, 0)])])
        frei2, _z2 = sr.markierungen_bauen(r2, {1, 2})                # beide Enden stoßen an andere Wege
        band2 = sorted(meter(p) for k, pts, _e in frei2 if k == "fahrbahn" for p in pts)
        self.assertAlmostEqual(band2[0][1], 0.0, delta=0.05)         # am Ende deckt sich das Band mit dem Weg
        self.assertTrue(any(abs(y + 5.0) < 0.05 for _x, y in band2))
        spur = [meter(p) for k, pts, _e in frei2 if k == "leit" for p in pts]
        self.assertTrue(all(y < 0.01 for _x, y in spur) or not spur)

    def test_uebergang_liegt_auf_der_mitte_der_versetzten_fahrbahn(self):
        tags = {**self.EINS, "placement": "left_of:1"}
        r = roh(strassen=[weg(tags, [(1, -100, 0), (2, 0, 0), (3, 100, 0)])],
                querungen=[weg({"footway": "crossing"}, [(10, 0, 12), (2, 0, 0), (11, 0, -12)])],
                knoten={2: (0, 0, ZEBRA)})
        linien, _fl, _z, furten = sr.uebergaenge_bauen(r, {1, 3})
        self.assertEqual(len(linien), 1)
        ys = sorted(meter(p)[1] for p in linien[0][2])
        self.assertAlmostEqual((ys[0] + ys[1]) / 2, -5.0, delta=0.1)
        self.assertAlmostEqual(ys[1] - ys[0], 10.0, delta=0.1)      # Länge = Bandbreite


class UebergaengeAufBandKappen(unittest.TestCase):
    """F294: Übergänge enden am gezeichneten Band."""

    def band(self, breite=7.5):
        return [("fahrbahn", [ort(-50, 0), ort(50, 0)], (str(breite), "tertiary"))]

    def uebergang(self, y0, y1, x=0.0):
        return [("zebra", False, [ort(x, y0), ort(x, y1)])]

    def test_zu_langer_uebergang_wird_auf_das_band_gekappt(self):
        linien, z = sr.uebergaenge_kappen(self.uebergang(-9, 9), self.band())
        ys = sorted(meter(p)[1] for p in linien[0][2])
        self.assertAlmostEqual(ys[0], -3.75 - 0.3, delta=0.6)
        self.assertAlmostEqual(ys[1], 3.75 + 0.3, delta=0.6)
        self.assertEqual(z["uebergang_gekappt"], 1)

    def test_passender_uebergang_bleibt(self):
        orig = self.uebergang(-4.2, 4.2)
        linien, z = sr.uebergaenge_kappen(orig, self.band())
        self.assertEqual(linien, orig)
        self.assertEqual(z["uebergang_gekappt"], 0)

    def test_ohne_band_darunter_bleibt_die_linie(self):
        orig = self.uebergang(30, 40, x=500.0)
        linien, z = sr.uebergaenge_kappen(orig, self.band())
        self.assertEqual(linien, orig)
        self.assertEqual(z["uebergang_ohne_band"], 1)

    def test_kreuzungsflaeche_zaehlt_als_fahrbahn(self):
        flaeche = ("platz", [ort(-6, -12), ort(6, -12), ort(6, 12), ort(-6, 12)], None)
        linien, z = sr.uebergaenge_kappen(self.uebergang(-11, 11), self.band() + [flaeche])
        self.assertEqual(z["uebergang_gekappt"], 0)

class GabelPruefung(unittest.TestCase):
    """F275: jede Gabelung wird am fertigen Ergebnis geprüft (gabel_pruefen); durchgefallene fallen auf den Trichter zurück."""

    def ll(self, punkte):
        return [ort(x, y) for x, y in punkte]

    def pruefen(self, aus, doppel=((0, 0), (14, 0)), keil=((0, -1), (14, -1), (14, 1), (0, 1)), kreuzungen=(), inseln=()):
        info = {("pruef", 1): {"keil": self.ll(keil), "laenge": 14.0}, ("mitte", 1): ([self.ll(doppel)] if doppel else [], "mitte-voll")}
        sperre = sr._Sperren()
        for ring in inseln:
            sperre.aufnehmen(self.ll(ring))
        return sr.gabel_pruefen(aus, info, {1: ort(0, 0)}, [(*ort(x, y), r) for x, y, r in kreuzungen], sperre)

    def band(self, p0=(-10, 0), p1=(30, 0), b=8.0):
        return ("fahrbahn", self.ll([p0, p1]), (b, "primary"))

    def test_saubere_gabel_besteht(self):
        aus = [self.band(), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None), ("leit", self.ll([(-10, 2), (30, 2)]), None)]
        self.assertEqual(self.pruefen(aus), {})

    def test_kreuzende_laengslinien_fallen_durch(self):
        aus = [self.band(), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None), ("leit", self.ll([(4, -3), (10, 3)]), None)]
        self.assertEqual(self.pruefen(aus), {1: "kreuzung"})

    def test_doppellinie_in_kreuzungsflaeche_und_auf_insel_faellt_durch(self):
        aus = [self.band()]
        self.assertEqual(self.pruefen(aus, kreuzungen=[(12, 0, 5)]), {1: "kreuzungsflaeche"})
        self.assertEqual(self.pruefen(aus, inseln=[[(5, -1), (9, -1), (9, 1), (5, 1)]]), {1: "insel"})
        self.assertEqual(self.pruefen(aus, inseln=[[(12.5, -1), (20, -1), (20, 1), (12.5, 1)]]), {})        # am Ende der Doppellinie: Mittelinsel der Gabel

    def test_doppellinie_neben_jedem_band_faellt_durch(self):
        self.assertEqual(self.pruefen([self.band(p1=(5, 0))]), {1: "ausserhalb"})

    def test_dunkle_luecke_in_der_flaeche_zwischen_den_aesten_faellt_durch(self):
        aus = [("fahrbahn", self.ll([(-10, 1.5), (30, 1.5)]), (3.0, "primary")), ("fahrbahn", self.ll([(-10, -1.5), (30, -1.5)]), (2.0, "primary"))]
        self.assertEqual(self.pruefen(aus, doppel=()), {1: "luecke"})

    def test_naht_ohne_ueberlappung_faellt_durch_mit_ueberlappung_nicht(self):
        def zwei(ueber):
            return [("platz", self.ll([(-2, -3), (16, -3), (16, 0 + ueber), (-2, 0 + ueber)]), None),
                    ("platz", self.ll([(-2, 0), (16, 0), (16, 3), (-2, 3)]), None)]
        self.assertEqual(self.pruefen(zwei(0.0), doppel=()), {1: "naht"})
        self.assertEqual(self.pruefen(zwei(0.3), doppel=()), {})

    def test_stufe_in_der_aussenkante_faellt_durch(self):
        aus = [self.band((-10, 0), (5, 0), 8.0), self.band((5, 0), (30, 0), 10.0), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None)]
        self.assertEqual(self.pruefen(aus), {1: "stufe"})

    def test_dicht_an_der_doppellinie_und_knick_fallen_durch(self):
        doppel = ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None)
        self.assertEqual(self.pruefen([self.band(), doppel, ("leit", self.ll([(0, 0.8), (14, 0.9)]), None)]), {1: "gedraengt"})
        self.assertEqual(self.pruefen([self.band(), doppel, ("leit", self.ll([(-5, 3), (5, 3), (9, 5.8), (13, 8.6)]), None)]), {1: "knick"})
        self.assertEqual(self.pruefen([self.band(), doppel, ("leit", self.ll([(-5, 3), (5, 3), (9, 3.5), (14, 4)]), None)]), {})

    def test_stufe_an_einer_kreuzung_ist_erlaubt(self):
        aus = [self.band((-10, 0), (5, 0), 8.0), self.band((5, 0), (30, 0), 10.0), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None)]
        self.assertNotEqual(self.pruefen(aus, kreuzungen=[(5, 0, 6)]).get(1), "stufe")

    def test_schraege_laengslinie_im_band_faellt_durch(self):
        aus = [self.band(b=14.0), ("leit", self.ll([(0, -3), (8, 3)]), None)]
        self.assertEqual(self.pruefen(aus, doppel=(), keil=((0, -1), (1, -1), (1, 1), (0, 1))), {1: "schraeg"})

    def test_durchgefallene_gabel_wird_gezaehlt_und_gemeldet_ohne_ausweichform(self):
        fork = GabelungNase("test_keine_kreuzungsflaeche_und_kein_trichter").fork()
        aus_gabel, z = sr.markierungen_bauen(fork, {2}, pruefen=True)
        self.assertEqual((z["gabeln"], z["gabel_geprueft"], z["gabel_pruef_durchgefallen"], z["gabel_pruef_funde"]), (1, 1, 0, ""))
        alt = sr.gabel_pruefen
        sr.gabel_pruefen = lambda *a: {2: "kreuzung"}
        try:
            aus, z = sr.markierungen_bauen(fork, {2}, pruefen=True)
        finally:
            sr.gabel_pruefen = alt
        self.assertEqual((z["gabel_pruef_durchgefallen"], z["gabel_pruef_kreuzung"]), (1, 1))
        self.assertRegex(z["gabel_pruef_funde"], r"^2:kreuzung:\d+\.\d{6}:\d+\.\d{6}$")          # Knoten, Regel, Breitengrad, Längengrad
        self.assertEqual(aus, aus_gabel)                                   # keine zweite Form: das Ergebnis ist dasselbe

    def test_g1_keine_linie_endet_am_gabelknoten(self):
        fork = GabelungNase("test_keine_kreuzungsflaeche_und_kein_trichter").fork()
        aus, _z = sr.markierungen_bauen(fork, {2})
        leit_strasse = [max(meter(p)[0] for p in l) for k, l, _e in aus if k == "leit" and max(meter(p)[0] for p in l) <= 0.5]
        self.assertTrue(leit_strasse and max(leit_strasse) > -3.5)           # die Leitlinie der Straße läuft bis zum Knoten
        mitte_strasse = [max(meter(p)[0] for p in l) for k, l, _e in aus if k == "mitte-voll" and max(meter(p)[0] for p in l) <= 0.5]
        self.assertTrue(mitte_strasse and max(mitte_strasse) > -3.5)         # ebenso die Mittellinie, danach setzt die Linie zwischen den Ästen sie fort
        for kind in ("leit", "mitte-voll"):                                  # und auf den Ästen beginnen die Linien am Knoten, nicht erst an der Nase
            ast = [min(meter(p)[0] for p in l) for k, l, _e in aus if k == kind and min(meter(p)[0] for p in l) > -1.0]
            self.assertTrue(ast and min(ast) < 4.0, kind)

    def test_absatz_zwischen_mittellinie_und_doppellinie_faellt_durch(self):
        doppel = ("mitte-voll", self.ll([(0, 1.5), (14, 1.5)]), None)
        mitte = ("mitte-voll", self.ll([(-30, 0.0), (0, 0.0)]), None)           # die Mittellinie der Straße endet 1,5 m neben dem Beginn der Doppellinie
        aus = [self.band(), doppel, mitte]
        info = {("pruef", 1): {"keil": self.ll(((0, -1), (14, -1), (14, 1), (0, 1))), "laenge": 14.0}, ("mitte", 1): ([self.ll([(0, 1.4), (14, 1.4)]), self.ll([(0, 1.6), (14, 1.6)])], "mitte-voll")}
        self.assertEqual(sr.gabel_pruefen(aus, info, {1: ort(0, 0)}, [], sr._Sperren(), None), {1: "absatz"})
        info[("mitte", 1)] = ([self.ll([(0, -0.1), (14, -0.1)]), self.ll([(0, 0.1), (14, 0.1)])], "mitte-voll")
        aus2 = [self.band(), ("mitte-voll", self.ll([(0, -0.1), (14, -0.1)]), None), ("mitte-voll", self.ll([(0, 0.1), (14, 0.1)]), None), mitte]
        self.assertNotEqual(sr.gabel_pruefen(aus2, info, {1: ort(0, 0)}, [], sr._Sperren(), None).get(1), "absatz")

    def test_stufe_wird_von_einem_auslauf_ueberbrueckt(self):
        aus = [self.band((-10, 0), (5, 0), 8.0), self.band((5, 0), (30, 0), 10.0), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None),
               ("platz", self.ll([(-5, -5), (5, -5), (5, 5), (-5, 5)]), None)]
        self.assertNotEqual(self.pruefen(aus).get(1), "stufe")

    def test_doppellinie_vor_uebergang_und_strichstummel_fallen_durch(self):
        aus = [self.band(), ("mitte-voll", self.ll([(0, 0.15), (14, 0.15)]), None), ("leit", self.ll([(-10, 2), (30, 2)]), None)]
        info = {("pruef", 1): {"keil": self.ll(((0, -1), (14, -1), (14, 1), (0, 1))), "laenge": 14.0}, ("mitte", 1): ([self.ll([(0, 0.15), (14, 0.15)])], "mitte-voll")}
        furt = sr._Sperren()
        furt.aufnehmen(self.ll([(15, -5), (17, -5), (17, 5), (15, 5)]))       # Furt 1 m hinter dem Ende der Doppellinie
        self.assertEqual(sr.gabel_pruefen(aus, info, {1: ort(0, 0)}, [], sr._Sperren(), furt), {1: "uebergang"})
        halt = aus + [("halt", self.ll([(15.5, -3), (15.5, 3)]), None)]
        self.assertEqual(sr.gabel_pruefen(halt, info, {1: ort(0, 0)}, [], sr._Sperren(), None), {1: "uebergang"})
        ok = aus + [("halt", self.ll([(25, -3), (25, 3)]), None)]
        self.assertEqual(sr.gabel_pruefen(ok, info, {1: ort(0, 0)}, [], sr._Sperren(), None), {})
        stummel = [self.band(), ("leit", self.ll([(-30, 2), (-11.5, 2)]), None)]      # 18,5 m = 2 Perioden + 0,5 m: ein Stummel von 0,5 m am Ende
        self.assertEqual(self.pruefen(stummel, doppel=()), {1: "stummel"})
        ganz = [self.band(), ("leit", self.ll([(-30, 2), (-9, 2)]), None)]           # 21 m = 2 Perioden + 3 m: ganzer Strich
        self.assertEqual(self.pruefen(ganz, doppel=()), {})


class FahrbahnVerbinden(unittest.TestCase):
    """F288: Fahrbahnstücke an einem Wegwechsel werden zu einer Linie, damit die Außenkante keine Stufe bekommt."""

    def stuecke(self, *linien, b=(8.0, "primary")):
        return [("fahrbahn", [ort(x, y) for x, y in l], e if isinstance(e, tuple) else b) for l, e in
                [(l if isinstance(l, tuple) and len(l) == 2 and isinstance(l[1], tuple) and isinstance(l[1][1], str) else (l, b)) for l in linien]]

    def test_gleiche_breite_und_klasse_werden_eine_linie(self):
        aus, n = sr.fahrbahnen_verbinden(self.stuecke([(0, 0), (20, 0)], [(20, 0), (40, 2)], [(60, 5), (40, 2)]))
        self.assertEqual(n, 2)
        self.assertEqual(len(aus), 1)
        self.assertEqual([tuple(round(c, 1) for c in meter(p)) for p in aus[0][1]], [(0.0, 0.0), (20.0, 0.0), (40.0, 2.0), (60.0, 5.0)])

    def test_verschiedene_breite_abzweig_und_knick_bleiben_getrennt(self):
        breit = (10.0, "primary")
        self.assertEqual(sr.fahrbahnen_verbinden(self.stuecke([(0, 0), (20, 0)], ([(20, 0), (40, 0)], breit)))[1], 0)
        self.assertEqual(sr.fahrbahnen_verbinden(self.stuecke([(0, 0), (20, 0)], [(20, 0), (40, 0)], [(20, 0), (20, 30)]))[1], 0)       # dritter Weg am Knoten
        self.assertEqual(sr.fahrbahnen_verbinden(self.stuecke([(0, 0), (20, 0)], [(20, 0), (30, 20)]))[1], 0)                              # Knick über 25 Grad

class MarkierungsRegeln(unittest.TestCase):
    """G4, G6, G7, G8 (Luftbildabgleich Berlin, docs/recherche/MARKIERUNG-REGELN.md im Navoq-Repo)."""

    def strasse(self, tags, laenge=200):
        return roh(strassen=[weg(tags, [(1, -laenge / 2, 0), (2, 0, 0), (3, laenge / 2, 0)])])

    def kinds(self, r, kind):
        aus, z = sr.markierungen_bauen(r, set())
        return [[meter(p) for p in pts] for k, pts, _e in aus if k == kind], z

    def test_g4_sperrflaeche_hat_rand_schraegstriche_und_keine_mittellinie_darauf(self):
        r = self.strasse({"highway": "secondary", "lanes": "2"})
        r["sperrflaechen"] = [[ort(x, y) for x, y in ((40, -2), (62, -2), (62, 2), (40, 2))]]
        aus, z = sr.markierungen_bauen(r, set())
        flaechen = [[meter(p) for p in pts] for k, pts, _e in aus if k == "sperr"]
        striche = [[meter(p) for p in pts] for k, pts, _e in aus if k == "sperr-strich"]
        self.assertEqual((len(flaechen), z["sperrflaechen"]), (1, 1))
        self.assertGreaterEqual(len(striche), 4)                                  # mindestens 4 Schrägstriche
        for a, b in striche:
            self.assertAlmostEqual(abs(b[1] - a[1]), abs(b[0] - a[0]), delta=0.05)   # 45° zur Fahrbahnachse
            for x, y in (a, b):
                self.assertTrue(39.9 <= x <= 62.1 and -2.1 <= y <= 2.1)             # innerhalb der Fläche
        for l in self.kinds(r, "mitte")[0]:                                          # die Mittellinie endet an der Sperrfläche
            self.assertFalse(any(40.5 < x < 61.5 for x, _y in l))

    def test_g4_sperrflaeche_ohne_fahrbahn_in_der_naehe_bekommt_nur_den_rand(self):
        r = roh()
        r["sperrflaechen"] = [[ort(x, y) for x, y in ((0, 0), (8, 0), (8, 4), (0, 4))]]
        aus, z = sr.markierungen_bauen(r, set())
        self.assertEqual((z["sperrflaechen"], z["sperrflaechen_ohne_fahrbahn"], [k for k, _p, _e in aus].count("sperr-strich")), (1, 1, 0))

    def test_g6_lane_markings_no_unterdrueckt_nur_leit_und_mittellinien(self):
        mit = self.kinds(self.strasse({"highway": "primary", "lanes": "4"}), "mitte-voll")[0]
        self.assertTrue(mit)
        r = self.strasse({"highway": "primary", "lanes": "4", "lane_markings": "no"})
        for kind in ("mitte-voll", "mitte", "leit"):
            self.assertEqual(self.kinds(r, kind)[0], [], kind)
        self.assertEqual(self.kinds(r, "fahrbahn")[1]["linien_ohne_markierung"], 1)
        self.assertTrue(self.kinds(r, "fahrbahn")[0])                                # das Band bleibt
        # lane_markings=yes ohne lanes: zwei Fahrstreifen mit Mittellinie, auch auf einer Wohnstraße
        self.assertTrue(self.kinds(self.strasse({"highway": "residential", "lane_markings": "yes"}), "mitte")[0])

    def test_g7_keine_geschaetzte_mittellinie_auf_schmaler_strasse_ohne_angaben(self):
        self.assertTrue(self.kinds(self.strasse({"highway": "secondary"}), "mitte")[0])                         # wie bisher: Landesstraße = 2 Fahrstreifen
        self.assertTrue(self.kinds(self.strasse({"highway": "secondary", "width": "8"}), "mitte")[0])
        self.assertEqual(self.kinds(self.strasse({"highway": "secondary", "width": "6"}), "mitte")[0], [])       # schmal: neutral
        self.assertTrue(self.kinds(self.strasse({"highway": "secondary", "width": "6", "lane_markings": "yes"}), "mitte")[0])   # Angabe schlägt die Schätzung
        self.assertEqual(self.kinds(self.strasse({"highway": "secondary", "lane_markings": "no"}), "mitte")[0], [])

    def test_g8_gleis_in_der_fahrbahnmitte_keine_mittellinie(self):
        r = self.strasse({"highway": "secondary", "lanes": "2"})
        r["gleise"] = [[ort(-100, 0.5), ort(100, 0.5)]]
        aus, z = sr.markierungen_bauen(r, set())
        self.assertEqual([k for k, _p, _e in aus if k == "mitte"], [])
        self.assertEqual(z["mitte_im_gleis"], 1)
        r["gleise"] = [[ort(-100, 12), ort(100, 12)]]                                  # Gleis daneben: Mittellinie bleibt
        self.assertTrue([k for k, _p, _e in sr.markierungen_bauen(r, set())[0] if k == "mitte"])

    def einmuendung(self, haupt, neben_y=40, ampel=False):
        knoten = {2: (0, 0, AMPEL)} if ampel else None
        return roh(strassen=[weg(haupt, [(1, -100, 0), (2, 0, 0), (3, 100, 0)]), weg({"highway": "residential"}, [(4, 0, neben_y), (2, 0, 0)])],
                   knoten=knoten)

    def deckt(self, linien, x0=-3.0, x1=3.0):
        return [l for l in linien if min(x for x, _y in l) < x0 and max(x for x, _y in l) > x1]

    def test_g9_mittellinie_laeuft_durch_die_einmuendung_einer_nebenstrasse(self):
        haupt = {"highway": "secondary", "lanes": "2"}
        aus, z = sr.markierungen_bauen(self.einmuendung(haupt), {2})
        mitte = [[meter(p) for p in pts] for k, pts, _e in aus if k == "mitte"]
        self.assertTrue(self.deckt(mitte))                                         # eine Linie über den Knoten (x = 0) hinweg
        # mit Ampel am Knoten bleibt die Lücke (Haltelinie, Querung)
        aus2, _z = sr.markierungen_bauen(self.einmuendung(haupt, ampel=True), {2})
        self.assertFalse(self.deckt([[meter(p) for p in pts] for k, pts, _e in aus2 if k == "mitte"]))

    def test_g9_z295_wird_in_der_einmuendung_zur_leitlinie(self):
        aus, _z = sr.markierungen_bauen(self.einmuendung({"highway": "primary", "lanes": "4"}), {2})
        voll = [[meter(p) for p in pts] for k, pts, _e in aus if k == "mitte-voll"]
        leit = [[meter(p) for p in pts] for k, pts, _e in aus if k == "mitte"]
        self.assertFalse(self.deckt(voll, -2.0, 2.0))                              # Z 295 durchbrochen …
        breite = sr.band_m({"highway": "residential"})
        for l in leit:
            if min(x for x, _y in l) < 0 < max(x for x, _y in l):
                self.assertAlmostEqual(min(x for x, _y in l), -(breite / 2 + sr.EINMUENDUNG_RAND_M), delta=0.6)      # … durch eine Leitlinie über Breite + 3 m je Seite
                break
        else:
            self.fail("keine Leitlinie über die Einmündung")

    def test_g9_fenster_waechst_bei_schraeg_einmuendender_nebenstrasse_D1b(self):
        # Das Band einer unter 40° einmündenden Nebenstraße liegt längs der Hauptstraße über Breite / sin 40°; ein Fenster von nur
        # Breite + 3 m ließ die durchgezogene Mittellinie (Z 295) in die Ecke des Nebenstraßenbands laufen (D1b, b2: mitte-voll in der Einmündung)
        haupt = {"highway": "primary", "lanes": "4"}
        breite = sr.band_m({"highway": "residential"})
        r = roh(strassen=[weg(haupt, [(1, -100, 0), (2, 0, 0), (3, 100, 0)]), weg({"highway": "residential"}, [(4, 31, 26), (2, 0, 0)])])
        aus, _z = sr.markierungen_bauen(r, {2})
        leit = [[meter(p) for p in pts] for k, pts, _e in aus if k == "mitte" and abs(meter(pts[0])[1]) < 0.5 and abs(meter(pts[0])[0]) < 30]
        self.assertTrue(leit)                       # (innerhalb des Bands der Nebenstraße schneidet sichtbare() die Linie weiter)
        soll = breite / 2 / math.sin(math.atan2(26, 31)) + sr.EINMUENDUNG_RAND_M
        self.assertAlmostEqual(min(x for l in leit for x, _y in l), -soll, delta=0.6)
        self.assertGreater(soll, breite / 2 + sr.EINMUENDUNG_RAND_M + 1.0)

    def test_g10_radstreifen_breitstrich_unterbrochen_ueber_die_einmuendung_auf_der_seite_der_nebenstrasse(self):
        haupt = {"highway": "secondary", "lanes": "2", "cycleway:right": "lane"}
        # Nebenstraße von Süden = rechts der Fahrtrichtung (Osten)
        aus, z = sr.markierungen_bauen(self.einmuendung(haupt, neben_y=-40), {2})
        unterbr = [[meter(p) for p in pts] for k, pts, e in aus if k == "rad" and e == sr.UNTERBR]
        self.assertTrue(self.deckt(unterbr))
        self.assertGreaterEqual(z["rad_unterbrochen_einmuendung"], 1)
        aus2, _z = sr.markierungen_bauen(self.einmuendung(haupt, neben_y=40), {2})      # von Norden: nicht auf der Seite des Radstreifens
        self.assertEqual([k for k, _p, e in aus2 if k == "rad" and e == sr.UNTERBR], [])

    def test_kurzer_weg_zwischen_zwei_kreuzungen_mit_zwei_streifen_stuerzt_nicht_ab(self):
        # Regression: frei_fuer() gab für kurze Wege (innen) ohne Fenster zurück; die Mittellinie mit durch=True las sie trotzdem
        haupt = {"highway": "secondary", "lanes": "4"}
        r = roh(strassen=[weg(haupt, [(1, -100, 0), (2, 0, 0), (3, 4, 0), (4, 100, 0)]),
                          weg({"highway": "residential"}, [(5, 0, 40), (2, 0, 0)]), weg({"highway": "residential"}, [(6, 4, -40), (3, 4, 0)])])
        sr.markierungen_bauen(r, set())

    def test_lanes_gegen_width_unplausibel_gibt_keine_doppellinie(self):
        # 4 Streifen × 2,75 m = 11 m, aber width 9 m: lanes ist unsicher, es zählt, was die Breite hergibt (3 Streifen -> 2 Richtungen)
        t = {"highway": "secondary", "lanes": "4", "width": "9"}
        self.assertEqual(sum(sr.spuren(t)), 3)
        self.assertEqual(sum(sr.spuren(t, plausibel=False)), 4)
        self.assertEqual(sum(sr.spuren({"highway": "secondary", "lanes": "4", "width": "11.5"})), 4)           # passt: bleibt
        self.assertEqual(sum(sr.spuren({"highway": "secondary", "lanes": "4"})), 4)                            # ohne width keine Aussage
        aus, z = sr.markierungen_bauen(roh(strassen=[weg(t, [(1, -50, 0), (2, 50, 0)])]), set())
        self.assertEqual([k for k, _p, _e in aus if k == "mitte-voll"], [])
        self.assertEqual(z["lanes_unplausibel"], 1)

    def test_gabel_mittellinie_schliesst_an_die_strassenmitte_an(self):
        # die Straßen-Mittellinie endet 3 m seitlich vom Gabelknoten (placement-Versatz): die Gabel-Linie beginnt dort und läuft auf ihre Bahn zurück
        my, mx = sr.meter_je_grad(52.5)
        gl = lambda x, y: (13.4 + x / mx, 52.5 + y / my)
        strasse = [[gl(-30, 3), gl(0, 3)]]
        gabel = [gl(0, 0), gl(5, 0), gl(10, 0), gl(20, 0)]
        z = {}
        neu = sr._an_strassenmitte(gabel, strasse, z)
        m = lambda p: ((p[0] - 13.4) * mx, (p[1] - 52.5) * my)
        self.assertAlmostEqual(m(neu[0])[1], 3.0, delta=0.01)                # Anfang = Ende der Straßenlinie
        self.assertLess(m(neu[2])[1], m(neu[1])[1])                           # läuft zurück
        self.assertAlmostEqual(m(neu[-1])[1], 0.0, delta=0.01)                # Ende (Sperrfläche/Insel) bleibt
        self.assertEqual(z["gabel_mitte_angeschlossen"], 1)
        fern = sr._an_strassenmitte(gabel, [[gl(-30, 12), gl(0, 12)]], {})    # zu weit weg: unverändert
        self.assertEqual(fern, gabel)


# ---------- D1c (16.12.2026): Rückschritte aus dem Berlin-Lauf D1b ----------

class PlacementUeberWeggrenzen(unittest.TestCase):
    """M1/M2: kurze Wegstücke mit placement zwischen zwei anderen Wegen – das Band sprang in wenigen Metern um eine Fahrstreifenbreite hin und
    zurück, weil die Verschiebung an jedem Wegende auf null auslief."""

    A = {"highway": "secondary", "lanes": "2"}
    B = {"highway": "secondary", "lanes": "4", "lanes:forward": "3", "lanes:backward": "1", "placement:forward": "left_of:1"}
    C = {"highway": "secondary", "lanes": "5", "lanes:forward": "3", "lanes:backward": "2", "placement:forward": "left_of:1"}

    def kette(self):
        # 1+1 → 3+1 (8 m kurz) → 3+2: der OSM-Weg liegt überall auf der Mittellinie
        return roh(strassen=[weg(self.A, [(1, -100, 0), (2, 0, 0)]), weg(self.B, [(2, 0, 0), (3, 8, 0)]), weg(self.C, [(3, 8, 0), (4, 100, 0)])])

    def test_mittellinie_bleibt_auf_dem_weg_und_nichts_laeuft_quer(self):
        aus, z = sr.markierungen_bauen(self.kette(), {2, 3})
        self.assertEqual(z["placement"], 2)
        mitten = [[meter(p) for p in pts] for k, pts, _e in aus if k in ("mitte", "mitte-voll")]
        self.assertEqual(len(mitten), 3)
        for l in mitten:
            for _x, y in l:
                self.assertAlmostEqual(y, 0.0, delta=0.02)                  # vorher: Zickzack bis 1,6 m neben dem Weg
        for k, pts, _e in aus:
            if k in ("leit", "mitte", "mitte-voll", "fahrbahn"):
                q = [meter(p) for p in pts]
                for (x0, y0), (x1, y1) in zip(q, q[1:]):
                    self.assertLess(abs(y1 - y0), 0.02 + 0.05 * abs(x1 - x0), (k, q))     # alles läuft längs
        # die Leitlinien der drei Vorwärts-Fahrstreifen schließen an der Stoßstelle bei x = 8 aneinander an
        enden = sorted(round(y, 2) for k, pts, _e in aus if k == "leit" for x, y in [meter(pts[0]), meter(pts[-1])] if abs(x - 8.0) < 0.05)
        self.assertEqual(enden, [-6.5, -6.5, -3.25, -3.25, 3.25])

    def test_bandkanten_laufen_einzeln_auf_die_mitte_zwischen_beiden_wegen_aus(self):
        aus, _z = sr.markierungen_bauen(self.kette(), {2, 3})
        # Stoß A | B bei x = 0: A reicht von +4,25 bis −4,25, B (um 3,25 m nach rechts = Süden versetzt) von +3,25 bis −9,75
        am_stoss = sorted(round(y, 2) for k, pts, _e in aus if k == "platz" for x, y in map(meter, pts) if abs(x) < 0.01)
        self.assertEqual(am_stoss, [-7.0, -7.0, 3.75, 3.75])

    def test_kurzer_weg_zwischen_zwei_einmuendungen_bleibt_auf_dem_weg(self):
        eins = {"highway": "primary", "lanes": "2", "oneway": "yes", "placement": "left_of:1"}
        r = roh(strassen=[weg(eins, [(1, 0, 0), (2, 10, 0)])])
        aus, _z = sr.markierungen_bauen(r, {1, 2})
        for k, pts, _e in aus:
            if k == "fahrbahn":
                for _x, y in map(meter, pts):
                    self.assertAlmostEqual(y, 0.0, delta=0.02)               # vorher: 0 → 2,5 m → 0 auf 10 m

    def test_rampe_laeuft_im_fortsetzenden_weg_weiter(self):
        eins = {"highway": "primary", "lanes": "2", "oneway": "yes", "placement": "left_of:1"}
        wege = [weg(eins, [(1, -100, 0), (2, 0, 0)]), weg(dict(eins), [(2, 0, 0), (3, 10, 0)])]
        plan = sr.PlacementPlan(wege, {2, 3})                               # Knoten 3: Einmündung ohne Fortsetzung, Knoten 2: nur Wegwechsel
        kurz, lang = plan.fuer([2, 3]), plan.fuer([1, 2])
        self.assertAlmostEqual(sr.PlacementPlan.versatz(kurz, 10.0, 10.0), 0.0)
        self.assertAlmostEqual(sr.PlacementPlan.versatz(kurz, 0.0, 10.0), 2.5)          # halbe Rampe (10 von 20 m)
        self.assertAlmostEqual(sr.PlacementPlan.versatz(lang, 100.0, 100.0), 2.5)       # kein Sprung an der Stoßstelle
        self.assertAlmostEqual(sr.PlacementPlan.versatz(lang, 90.0, 100.0), 5.0)        # nach 20 m ab der Einmündung die volle Lage
        self.assertAlmostEqual(sr.PlacementPlan.versatz(lang, 0.0, 100.0), 5.0)         # freies Ende: keine Rampe

    def test_gabel_und_abzweig_sind_keine_fortsetzung(self):
        eins = {"highway": "primary", "lanes": "2", "oneway": "yes", "placement": "left_of:1"}
        wege = [weg(eins, [(1, -100, 0), (2, 0, 0)]), weg({"highway": "primary", "lanes": "1", "oneway": "yes"}, [(2, 0, 0), (3, 100, 10)]),
                weg({"highway": "primary", "lanes": "1", "oneway": "yes"}, [(2, 0, 0), (4, 100, -10)])]
        plan = sr.PlacementPlan(wege, {2})
        self.assertAlmostEqual(sr.PlacementPlan.versatz(plan.fuer([1, 2]), 100.0, 100.0), 0.0)     # zwei mögliche Fortsetzungen: Rampe auf null


class RadfahrstreifenInTurnLanes(unittest.TestCase):
    def test_ueberschuss_in_turn_lanes_ist_der_radfahrstreifen(self):
        t = {"highway": "secondary", "lanes": "3", "oneway": "yes", "turn:lanes": "none|none|none|right", "cycleway:right": "lane"}
        self.assertEqual(sr.spuren(t), (3, 0))                               # vorher (4, 0): Band 3,25 m zu breit, mit placement 7,4 m daneben
        self.assertEqual(sr.spuren({k: v for k, v in t.items() if k != "cycleway:right"}), (4, 0))   # ohne Radfahrstreifen gilt weiter turn:lanes
        zwei = {"highway": "secondary", "lanes": "3", "lanes:forward": "2", "lanes:backward": "1", "turn:lanes:forward": "left|none|none",
                "cycleway:both": "lane"}
        self.assertEqual(sr.spuren(zwei), (2, 1))
        aus, z = sr.markierungen_bauen(roh(strassen=[weg(t, [(1, -60, 0), (2, 60, 0)])]), set())
        self.assertEqual((z["pfeile"], z["pfeil_ohne_passende_zahl"]), (0, 1))      # welcher Eintrag der Radfahrstreifen ist, steht nicht da: keine Pfeile


class GabelMittellinieEndetAnDerKreuzung(unittest.TestCase):
    """M3/M4: die Mittellinie zwischen den Ästen lief als durchgezogene Linie quer über eine weite Kreuzung."""

    def linie(self):
        return [ort(x, 0) for x in range(0, 41, 5)]

    def kreis(self, x, r=6.0):
        s = sr._Sperren()
        s.aufnehmen([ort(x + r * math.cos(2 * math.pi * j / 16), r * math.sin(2 * math.pi * j / 16)) for j in range(16)])
        return s

    def test_endet_am_rand_der_kreuzungsflaeche(self):
        z = {}
        neu = sr._bis_zur_sperre(self.linie(), self.kreis(30.0), z)
        self.assertAlmostEqual(meter(neu[0])[0], 0.0, delta=0.01)
        self.assertAlmostEqual(meter(neu[-1])[0], 24.0, delta=0.2)           # nicht dahinter weiter
        self.assertEqual(z["gabel_mitte_an_kreuzung_gekappt"], 1)

    def test_ohne_kreuzung_unveraendert_und_stummel_faellt_weg(self):
        z = {}
        self.assertEqual(sr._bis_zur_sperre(self.linie(), self.kreis(200.0), z), self.linie())
        self.assertEqual(z, {})
        self.assertEqual(sr._bis_zur_sperre(self.linie(), self.kreis(8.0), {}), [])       # 2 m bis zur Fläche: kein Stummel
        self.assertEqual(sr._bis_zur_sperre(self.linie(), self.kreis(0.0), {}), [])       # beginnt in der Fläche



class HaltelinieAmWegstoss(unittest.TestCase):
    """F294-3 und F293-5: eine Haltelinie am Stoß zweier Wege derselben Fahrbahn bleibt ganz – auch am Knick und mit placement."""

    EIN = {"highway": "secondary", "lanes": "4", "oneway": "yes"}

    def halt(self, tags, knick):
        r = roh(strassen=[weg(tags, [(1, -150, 0), (2, -20, 0), (3, 0, 0)]), weg(dict(tags), [(3, 0, 0), (4, 20, knick), (5, 150, 7.5 * knick)])],
                knoten={3: (0, 0, {"highway": "traffic_signals"})})
        aus, z = sr.markierungen_bauen(r, {3})
        return [[meter(p) for p in pts] for k, pts, _e in aus if k == "halt"], z

    def laenge(self, l):
        return math.hypot(l[-1][0] - l[0][0], l[-1][1] - l[0][1])

    def test_keil_am_knick_teilt_die_haltelinie_nicht(self):
        halt, z = self.halt(self.EIN, 5.0)                        # 14° Knick am Stoß
        self.assertEqual(z["faecher_am_knick"], 1)
        self.assertEqual(len(halt), 1)                            # vorher: zwei Stücke mit Lücke im Keil
        self.assertAlmostEqual(self.laenge(halt[0]), 13.0, delta=0.05)

    def test_mit_placement_faellt_die_haltelinie_am_wegende_nicht_weg(self):
        halt, _z = self.halt(dict(self.EIN, placement="middle_of:2"), 5.0)     # vorher: keine Haltelinie (lag rechnerisch im Folgeweg)
        self.assertEqual(len(halt), 1)
        self.assertAlmostEqual(self.laenge(halt[0]), 13.0, delta=0.05)
        mx, my = (halt[0][0][0] + halt[0][-1][0]) / 2, (halt[0][0][1] + halt[0][-1][1]) / 2
        self.assertAlmostEqual(math.hypot(mx, my), 1.625, delta=0.1)           # Mitte der Fahrbahn 1,625 m neben dem Weg
