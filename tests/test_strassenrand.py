"""werkzeuge/strassenrand.py (W12) und werkzeuge/baeume.py (W58): Regeln je Straßenseite, Verkehrszeichen, Kronen,
Kachelkodierung und Schreiben der mbtiles mit Prüfung durch pruefen.py. Erfundene Beispiele, ohne Rohdaten und ohne
pyosmium.

    python3 -m unittest discover -s tests
"""

import gzip
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import baeume as bm  # noqa: E402
import pruefen  # noqa: E402
import strassenrand as rd  # noqa: E402
from test_strassenraum import felder, lesen_varint  # noqa: E402


def objekte(daten):
    """Kachel → {ebene: [(typ, {merkmale})]} – unabhängig vom Schreiber gebaut."""
    ergebnis = {}
    for nr, schicht in felder(daten):
        assert nr == 3
        teile = felder(schicht)
        name = next(w for n, w in teile if n == 1).decode()
        schluessel = [w.decode() for n, w in teile if n == 3]
        werte = []
        for n, w in teile:
            if n == 4:
                f = felder(w)[0]
                werte.append(f[1].decode() if f[0] == 1 else f[1])
        liste = []
        for n, w in teile:
            if n != 2:
                continue
            f = dict(felder(w))
            zuordnung, i, vals = f.get(2, b""), 0, []
            while i < len(zuordnung):
                v, i = lesen_varint(zuordnung, i)
                vals.append(v)
            liste.append((f[3], {schluessel[k]: werte[v] for k, v in zip(vals[::2], vals[1::2])}))
        ergebnis[name] = liste
    return ergebnis


class Regeln(unittest.TestCase):
    def test_dauerhaft(self):
        self.assertEqual(rd.regel({"parking:right:restriction": "no_stopping"}, "right"), {"kind": "halten"})
        self.assertEqual(rd.regel({"parking:both:restriction": "no_parking"}, "left"), {"kind": "parken"})
        self.assertEqual(rd.regel({"parking:left:restriction": "loading_only"}, "left")["kind"], "laden")
        self.assertIsNone(rd.regel({"parking:right:restriction": "no_stopping"}, "left"))
        self.assertIsNone(rd.regel({"parking:both": "lane"}, "left"))

    def test_altes_schema(self):
        self.assertEqual(rd.regel({"parking:lane:right": "no_stopping"}, "right")["kind"], "halten")
        self.assertEqual(rd.regel({"parking:condition:both": "no_parking"}, "left")["kind"], "parken")

    def test_zeitweise(self):
        r = rd.regel({"parking:right:restriction:conditional": "no_stopping @ (Mo-Fr 07:00-17:00, Sa 08:00-12:00)"}, "right")
        self.assertEqual(r, {"kind": "halten", "zeit": 1, "z": "Mo-Fr 07:00-17:00; Sa 08:00-12:00"})

    def test_zeitweise_mit_ersatz_bleibt_die_linie(self):
        # die zeitweise Regel ist die Linie (rot gestrichelt), die Ladezone gilt sonst
        r = rd.regel({"parking:right:restriction:conditional": "no_stopping @ (Mo-Fr 07:00-09:00); loading_only"}, "right")
        self.assertEqual((r["kind"], r["zeit"], r["z"], r["sonst"]), ("halten", 1, "Mo-Fr 07:00-09:00", "laden"))

    def test_dauerhaft_mit_weiterer_zeitweiser_regel(self):
        r = rd.regel({"parking:left:restriction": "no_parking",
                      "parking:left:restriction:conditional": "no_stopping @ (Mo-Fr 06:00-09:00)"}, "left")
        self.assertEqual((r["kind"], r.get("zeit"), r["mehr"]), ("parken", None, "halten@Mo-Fr 06:00-09:00"))

    def test_bewohnerparken_bleibt_weg(self):
        tags = {"parking:both:restriction:conditional": "no_parking @ (Mo-Fr 09:00-20:00); none @ residents"}
        self.assertIsNone(rd.regel(tags, "right"))

    def test_grund_und_ausnahmen(self):
        r = rd.regel({"parking:right:restriction": "no_stopping", "parking:right:restriction:reason": "bus_stop",
                      "parking:right:restriction:bus": "none", "parking:right:restriction:taxi": "none"}, "right")
        self.assertEqual((r["grund"], r["frei"]), ("bus_stop", "Bus, Taxi"))

    def test_zeiten_normal(self):
        self.assertEqual(rd.zeiten_normal("(Mo-Fr 07:00-17:00; PH off)"), "Mo-Fr 07:00-17:00")
        self.assertEqual(rd.zeiten_normal("Mo-Fr 07:00-17:00, Sa 08:00-12:00"), "Mo-Fr 07:00-17:00; Sa 08:00-12:00")

    def test_teile_bedingt_trennt_nur_ausserhalb_von_klammern(self):
        self.assertEqual(rd.teile_bedingt("no_stopping @ (Mo-Fr 07:00-09:00; Sa 08:00-10:00); none"),
                         [("no_stopping", "(Mo-Fr 07:00-09:00; Sa 08:00-10:00)"), ("none", None)])


class Zeichen(unittest.TestCase):
    def test_zeichen_mit_lage_und_zusatz(self):
        self.assertEqual(rd.zeichen_lesen("DE:283-10,1020-30;DE:286"), [("283", ["10", "1020-30"]), ("286", [])])

    def test_unbekannte_zeichen_fallen_weg(self):
        self.assertEqual(rd.zeichen_lesen("DE:274[30]"), [])
        self.assertEqual(rd.zeichen_lesen("city_limit"), [])
        self.assertEqual(rd.zeichen_lesen(""), [])


class Bruecke(unittest.TestCase):
    def test_bruecken_werden_markiert_nicht_geloescht(self):
        self.assertTrue(rd.auf_bruecke({"highway": "residential", "bridge": "yes"}))
        self.assertFalse(rd.auf_bruecke({"highway": "residential", "bridge": "no"}))
        self.assertFalse(rd.auf_bruecke({"highway": "residential"}))
        self.assertFalse(rd.auf_bruecke({"highway": "primary", "tunnel": "yes", "bridge": "yes"}))      # Tunnel bleibt ausgenommen


class Kacheln(unittest.TestCase):
    def test_rand_und_zeichen_in_der_kachel(self):
        rand = [({"kind": "halten", "zeit": 1, "z": "Mo-Fr 07:00-17:00", "seite": "rechts"},
                 [(13.4, 52.5), (13.4003, 52.5)])]
        punkte = [({"z": "350", "herkunft": "zebra"}, (13.4001, 52.5001)), ({"z": "206", "herkunft": "stopp"}, (13.4002, 52.5001))]
        kacheln = rd.kacheln_bauen(rand, punkte)
        x, y = (int(v) for v in rd.kachel_xy(13.4001, 52.5, rd.ZOOM))
        inhalt = objekte(kacheln[(x, y)])
        typ, m = inhalt["rand"][0]
        self.assertEqual((typ, m["kind"], m["zeit"], m["seite"]), (2, "halten", 1, "rechts"))
        # Stopp vor Zebrastreifen (Rang der StVO)
        self.assertEqual([m["z"] for _t, m in inhalt["zeichen"]], ["206", "350"])

    def test_schreiben_und_pruefen(self):
        with tempfile.TemporaryDirectory() as tmp:
            ziel = Path(tmp) / "strassenrand.mbtiles"
            meta = rd.schreiben(ziel, [({"kind": "parken", "seite": "links"}, [(13.4, 52.5), (13.4003, 52.5)])],
                                [({"z": "205", "herkunft": "vorfahrt"}, (13.41, 52.51))], {"wege": 1}, "berlin-latest.osm.pbf")
            self.assertEqual((meta["parken"], meta["zeichen"], meta["fassung"]), ("1", "1", "1"))
            db = sqlite3.connect(ziel)
            self.assertEqual({z for (z,) in db.execute("SELECT DISTINCT zoom_level FROM tiles")}, {16})
            _z, _s, _r, daten = db.execute("SELECT * FROM tiles LIMIT 1").fetchone()
            self.assertTrue(objekte(gzip.decompress(daten)))
            db.close()
            fehler, hinweise = [], []
            pruefen.datenbank(ziel, fehler, hinweise)
            self.assertEqual((fehler, hinweise), ([], []))


class Baeume(unittest.TestCase):
    def test_krone(self):
        self.assertEqual(bm.krone_m({"diameter_crown": "8"}), 8)
        self.assertEqual(bm.krone_m({"height": "20 m"}), 12)
        self.assertEqual(bm.krone_m({"height": "40"}), 16)
        self.assertAlmostEqual(bm.krone_m({"circumference": "1,0"}), 8.5)
        self.assertIsNone(bm.krone_m({"diameter_crown": "300"}))
        self.assertIsNone(bm.krone_m({}))

    def test_merkmale(self):
        self.assertEqual(bm.merkmale({"leaf_type": "needleleaved", "diameter_crown": "5"}, kennung=7),
                         {"v": 1, "k": 50, "laub": "n"})
        self.assertEqual(bm.merkmale({}, reihe=True, kennung=3), {"v": 0, "reihe": 1})

    def test_zoom_15_ist_duenner(self):
        baeume = [({"v": 0}, (13.4, 52.5)), ({"v": 1}, (13.40001, 52.5)), ({"v": 2}, (13.401, 52.5))]
        z16 = sum(len(objekte(d)["baeume"]) for d in bm.kacheln_bauen(baeume, 16).values())
        z15 = sum(len(objekte(d)["baeume"]) for d in bm.kacheln_bauen(baeume, 15).values())
        self.assertEqual((z16, z15), (3, 2))

    def test_schreiben_und_pruefen(self):
        with tempfile.TemporaryDirectory() as tmp:
            ziel = Path(tmp) / "baeume.mbtiles"
            meta = bm.schreiben(ziel, [({"v": 0, "k": 60}, (13.4, 52.5))], {"baeume": 1}, "berlin-latest.osm.pbf")
            self.assertEqual((meta["baeume"], meta["fassung"]), ("1", "1"))
            db = sqlite3.connect(ziel)
            self.assertEqual({z for (z,) in db.execute("SELECT DISTINCT zoom_level FROM tiles")}, {15, 16})
            db.close()
            fehler, hinweise = [], []
            pruefen.datenbank(ziel, fehler, hinweise)
            self.assertEqual((fehler, hinweise), ([], []))



class RandEndetImFremdenBand(unittest.TestCase):
    """D1c (F295-5): eine Randlinie läuft nicht schräg über eine Einmündung – sie endet, wo sie im Band einer anderen Fahrbahn liegt."""

    MY, MX = rd.meter_je_grad(52.5)

    def ort(self, x, y):
        return (13.0 + x / self.MX, 52.5 + y / self.MY)

    def weg(self, tags, punkte):
        return (tags, [k for k, _x, _y in punkte], [self.ort(x, y) for _k, x, y in punkte])

    def baender(self, *wege):
        return rd.Baender(list(wege))

    def test_schraeg_einmuendende_strasse_kappt_den_rand(self):
        haupt = self.weg({"highway": "secondary", "lanes": "2"}, [(1, -100, 0), (2, 0, 0), (3, 100, 0)])
        neben = self.weg({"highway": "residential"}, [(2, 0, 0), (4, -30, 30)])            # mündet unter 45° ein
        b = self.baender(haupt, neben)
        rand = [self.ort(-60, 4.6), self.ort(-12, 4.6)]                                    # Nordrand, endet 12 m vor dem Knoten
        st = b.frei(rand, (1, 3, 3))
        self.assertEqual(len(st), 1)
        ende_x = (st[0][-1][0] - 13.0) * self.MX
        self.assertLess(ende_x, -7.0)                                                      # vorher bis −12 m: quer über die Einmündung
        self.assertGreater(ende_x, -20.0)

    def test_gleichlaufende_fahrbahn_und_eigener_weg_kappen_nicht(self):
        a = self.weg({"highway": "primary", "lanes": "2", "oneway": "yes"}, [(1, -100, 0), (2, 100, 0)])
        g = self.weg({"highway": "primary", "lanes": "2", "oneway": "yes"}, [(3, 100, 5), (4, -100, 5)])     # Gegenrichtung, 5 m daneben
        b = self.baender(a, g)
        rand = [self.ort(-60, 3.85), self.ort(60, 3.85)]
        self.assertIs(b.frei(rand, (1, 2, 2))[0], rand)


if __name__ == "__main__":
    unittest.main()


class GemeinsameBreite(unittest.TestCase):
    """A20 (15.12.2026): Der Straßenrand rechnet die Bandbreite mit derselben Funktion wie das Fahrbahnband."""

    def test_band_m_kommt_aus_strassenraum(self):
        import strassenraum as sr
        self.assertIs(rd.band_m, sr.band_m)
        self.assertFalse(hasattr(rd, "SPUR_M"))             # keine eigene Breitenrechnung mehr

    def test_rand_liegt_am_band_mit_radfahrstreifen_auf_beiden_seiten(self):
        import strassenraum as sr
        tags = {"highway": "secondary", "lanes": "2", "cycleway:both": "lane"}
        self.assertEqual(sr.band_m(tags), 8.5 + 2 * sr.RAD_M)
        self.assertEqual(sr.band_m({**tags, "cycleway:both:lane": "advisory"}), 8.5 + 2 * sr.RAD_M)
