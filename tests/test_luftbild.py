"""Luftbild-Werkzeug (werkzeuge/luftbild): Abruf-Adresse und Zwischenspeicher, ohne Netz."""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "werkzeuge", "luftbild"))
import luftbild


class Antwort:
    headers = {"Content-Type": "image/jpeg"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"\xff\xd8" + b"x" * 2000


class LuftbildAbruf(unittest.TestCase):
    def test_bbox_ist_um_die_mitte_und_in_bodenmetern_und_zweiter_abruf_kommt_aus_dem_zwischenspeicher(self):
        with tempfile.TemporaryDirectory() as ordner, mock.patch("urllib.request.urlopen", return_value=Antwort()) as auf:
            ziel = os.path.join(ordner, "a.jpg")
            luftbild.holen(52.5, 13.4, 32.0, 640, ziel)
            luftbild.holen(52.5, 13.4, 32.0, 640, ziel)
            self.assertEqual(auf.call_count, 1)                                     # ein Abruf je Ort
            anfrage = auf.call_args[0][0]
            self.assertIn("gdi.berlin.de/services/wms/truedop_2026", anfrage.full_url)
            self.assertIn("LAYERS=truedop_2026", anfrage.full_url)
            self.assertIn("Navoq-Kartenpruefung", anfrage.headers["User-agent"])      # eigene Kennung, keine fremde
            x0, y0, x1, y1 = [float(v) for v in anfrage.full_url.split("BBOX=")[1].split("&")[0].replace("%2C", ",").split(",")]
            self.assertAlmostEqual(x1 - x0, 2 * 32.0 / 0.6088, delta=0.5)             # Mercator-Meter = Bodenmeter / cos(Breite), cos 52,5° = 0,6088
            self.assertAlmostEqual(x1 - x0, y1 - y0, delta=0.01)
            self.assertTrue(os.path.getsize(ziel) > 1000)

    def test_dienst_und_ebene_getrennt_angebbar(self):
        with tempfile.TemporaryDirectory() as ordner, mock.patch("urllib.request.urlopen", return_value=Antwort()) as auf:
            luftbild.holen(52.5, 13.4, 30.0, 600, os.path.join(ordner, "b.jpg"), "dop_2025_fruehjahr:dop_2025")
            url = auf.call_args[0][0].full_url
            self.assertIn("services/wms/dop_2025_fruehjahr", url)
            self.assertIn("LAYERS=dop_2025", url)


if __name__ == "__main__":
    unittest.main()
