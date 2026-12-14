"""werkzeuge/strassenraum.py: Art des Übergangs, errechnete Querlinie, Kachelkodierung (mit einem eigenen kleinen
Entschlüssler), Schreiben der mbtiles und Prüfung durch pruefen.py. Erfundene Beispiele, ohne Rohdaten und ohne pyosmium.

    python3 -m unittest discover -s tests
"""

import gzip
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
            zoom, spalte, zeile, daten = db.execute("SELECT * FROM tiles WHERE zoom_level = 17 LIMIT 1").fetchone()
            x, y = (math.floor(v) for v in sr.kachel_xy(13.4, 52.5, 17))
            if spalte == x:
                self.assertEqual(zeile, (1 << 17) - 1 - y)      # TMS: Zeile von unten
            self.assertTrue(entschluesseln(gzip.decompress(daten)))
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE name = 'fassung'").fetchone()[0], "1")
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
