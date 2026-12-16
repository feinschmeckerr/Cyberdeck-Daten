"""werkzeuge/abdeckung.py: Proben entlang eines Wegs, Zählen der Wege ohne Band (Baustellen, Brücken, Zufahrten) und die
Warnung über der Schwelle. Erfundene Beispiele: kleine OSM-Datei und ein selbst geschriebenes strassenraum.mbtiles.

    python3 -m unittest discover -s tests
"""

import math
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
import abdeckung as ab  # noqa: E402
import strassenraum as sr  # noqa: E402

LON0, LAT0 = 13.4, 52.5
MY, MX = sr.meter_je_grad(LAT0)


def ort(x, y):
    return (LON0 + x / MX, LAT0 + y / MY)


def osm_datei(wege):
    """wege: [(id, [(x, y)…], {tags})] – Knoten mit eigenen Nummern je Weg."""
    teile, nr = [], 1
    for wid, punkte, tags in wege:
        refs = []
        for x, y in punkte:
            lon, lat = ort(x, y)
            teile.append(f'<node id="{nr}" lat="{lat:.7f}" lon="{lon:.7f}" version="1"/>')
            refs.append(nr)
            nr += 1
        teile.append(f'<way id="{wid}" version="1">' + "".join(f'<nd ref="{r}"/>' for r in refs)
                     + "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()) + "</way>")
    d = tempfile.mkdtemp()
    p = Path(d) / "probe.osm"
    p.write_text('<?xml version="1.0"?><osm version="0.6">' + "".join(teile) + "</osm>")
    return p


def kacheln_datei(baender=(), linien=()):
    """baender: [[(x, y)…]] Achsen von Fahrbahnbändern, linien: [(kind, [(x, y)…])] der Ebene strassen."""
    d = tempfile.mkdtemp()
    ziel = Path(d) / "strassenraum.mbtiles"
    mark = [("fahrbahn", [ort(x, y) for x, y in b], (8.5, "secondary")) for b in baender]
    strassen = [({"kind": k}, [ort(x, y) for x, y in l]) for k, l in linien]
    sr.schreiben(ziel, [], [], {}, "probe.osm", mark, strassen)
    return ziel


class Proben(unittest.TestCase):
    def test_mindestens_die_mitte_und_alle_30_m(self):
        lang, ps = ab.proben([ort(0, 0), ort(10, 0)])
        self.assertAlmostEqual(lang, 10.0, delta=0.05)
        self.assertEqual(len(ps), 1)
        self.assertAlmostEqual((ps[0][0] - LON0) * MX, 5.0, delta=0.05)
        lang, ps = ab.proben([ort(0, 0), ort(300, 0)])
        self.assertEqual(len(ps), 10)
        self.assertAlmostEqual((ps[0][0] - LON0) * MX, 15.0, delta=0.1)
        lang, ps = ab.proben([ort(0, 0), ort(0, 300), ort(300, 300)])        # um die Ecke
        self.assertEqual(len(ps), 20)

    def test_lange_wege_haben_hoechstens_max_proben(self):
        _l, ps = ab.proben([ort(0, 0), ort(5000, 0)])
        self.assertEqual(len(ps), ab.MAX_PROBEN)


class Zaehlen(unittest.TestCase):
    def test_baustelle_ohne_band_wird_gezaehlt_mit_band_nicht(self):
        wege = [(1, [(0, 0), (200, 0)], {"highway": "secondary"}),
                (2, [(0, 50), (200, 50)], {"highway": "construction", "construction": "secondary"}),
                (3, [(0, 100), (200, 100)], {"highway": "footway"})]
        osm = osm_datei(wege)
        ohne_bau = kacheln_datei(baender=[[(0, 0), (200, 0)]])
        z, ohne = ab.pruefen(osm, ohne_bau)
        self.assertEqual((z["wege"], z["bau_wege"], z["ohne_band"], z["bau_ohne_band"]), (2, 1, 1, 1))
        self.assertEqual(ohne[0][0], 2)
        self.assertAlmostEqual(z["km_ohne_band"], 0.2, delta=0.005)
        mit_bau = kacheln_datei(baender=[[(0, 0), (200, 0)], [(0, 50), (200, 50)]])
        z, ohne = ab.pruefen(osm, mit_bau)
        self.assertEqual((z["ohne_band"], z["anteil_wege"]), (0, 0.0))

    def test_band_daneben_deckt_nicht(self):
        osm = osm_datei([(1, [(0, 0), (200, 0)], {"highway": "primary"})])
        z, _o = ab.pruefen(osm, kacheln_datei(baender=[[(0, 6), (200, 6)]]))      # 6 m neben der Achse
        self.assertEqual(z["ohne_band"], 1)
        z, _o = ab.pruefen(osm, kacheln_datei(baender=[[(0, 1), (200, 1)]]))      # 1 m: noch gedeckt (Glättung)
        self.assertEqual(z["ohne_band"], 0)

    def test_bruecken_tunnel_flaechen_und_kurzes_zaehlen_nicht(self):
        wege = [(1, [(0, 0), (200, 0)], {"highway": "primary", "bridge": "yes"}),
                (2, [(0, 30), (200, 30)], {"highway": "primary", "tunnel": "yes"}),
                (3, [(0, 60), (2, 60)], {"highway": "primary"}),
                (4, [(0, 90), (50, 90), (50, 140), (0, 140)], {"highway": "primary", "area": "yes"})]
        z, _o = ab.pruefen(osm_datei(wege), kacheln_datei(baender=[[(0, 500), (10, 500)]]))
        self.assertEqual((z["wege"], z["ohne_band"], z["ausgenommen"], z["kurz"]), (0, 0, 2, 1))

    def test_zufahrt_braucht_nur_die_linie(self):
        wege = [(1, [(0, 0), (60, 0)], {"highway": "service"}), (2, [(0, 40), (60, 40)], {"highway": "service"})]
        z, _o = ab.pruefen(osm_datei(wege), kacheln_datei(linien=[("service", [(0, 0), (60, 0)])]))
        self.assertEqual((z["zufahrten"], z["ohne_linie"], z["wege"]), (2, 1, 0))

    def test_teilweise_gedeckter_weg_zaehlt_nach_der_haelfte_der_proben(self):
        osm = osm_datei([(1, [(0, 0), (300, 0)], {"highway": "secondary"})])
        z, _o = ab.pruefen(osm, kacheln_datei(baender=[[(0, 0), (200, 0)]]))      # zwei Drittel gedeckt
        self.assertEqual(z["ohne_band"], 0)
        z, _o = ab.pruefen(osm, kacheln_datei(baender=[[(0, 0), (100, 0)]]))      # ein Drittel
        self.assertEqual(z["ohne_band"], 1)


class Bericht(unittest.TestCase):
    def werte(self, ohne_band, wege, km_ohne, km):
        return {"wege": wege, "km": km, "ohne_band": ohne_band, "km_ohne_band": km_ohne, "bau_wege": 3, "bau_ohne_band": 1,
                "zufahrten": 10, "ohne_linie": 0, "ausgenommen": 5, "km_ausgenommen": 1.0, "kurz": 2,
                "anteil_wege": 100.0 * ohne_band / wege, "anteil_km": 100.0 * km_ohne / km}

    def test_unter_der_schwelle_keine_warnung(self):
        text, warnungen = ab.bericht(self.werte(3, 1000, 0.1, 100.0), [], 0.5)
        self.assertEqual(warnungen, [])
        self.assertIn("ohne Band", text)

    def test_ueber_der_schwelle_warnt_und_nennt_beispiele(self):
        text, warnungen = ab.bericht(self.werte(30, 1000, 0.1, 100.0), [(7, "primary", True, 120)], 0.5)
        self.assertEqual(len(warnungen), 1)
        self.assertIn("WARNUNG", text)
        self.assertIn("7 primary (Baustelle) 120", text)
        _t, w2 = ab.bericht(self.werte(1, 1000, 1.0, 100.0), [], 0.5)         # nur die km über der Schwelle
        self.assertEqual(len(w2), 1)


class KachelLesen(unittest.TestCase):
    def test_band_und_linien_werden_gelesen(self):
        ziel = kacheln_datei(baender=[[(0, 0), (50, 0)]], linien=[("secondary", [(0, 0), (50, 0)]), ("footway", [(0, 5), (50, 5)])])
        k = ab.Kacheln(ziel)
        self.assertTrue(k.gedeckt(*ort(25, 0)))
        self.assertFalse(k.gedeckt(*ort(25, 20)))
        self.assertTrue(k.gedeckt(*ort(25, 0), mit_band=False))
        self.assertFalse(k.gedeckt(*ort(25, 5), mit_band=False))             # Fußweg zählt nicht als Autostraße


if __name__ == "__main__":
    unittest.main()
