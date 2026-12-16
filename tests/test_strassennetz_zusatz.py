"""werkzeuge/strassennetz_zusatz.py (Paket N): Durchfahrtshöhe, Beleuchtung, Notfall-Zufahrten, Sperren und
Tempolimit nach Uhrzeit an einem erfundenen kleinen Netz – ohne Rohdaten. Der Leser der OSM-Datei läuft nur mit
pyosmium (sonst übersprungen).

    python3 -m unittest discover -s tests
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
try:
    import numpy as np
    import strassennetz_zusatz as z
except ImportError:   # ohne numpy (das Werkzeug braucht es wie strassennetz-erzeugen.py): Tests übersprungen
    raise unittest.SkipTest("ohne numpy")
import pruefen  # noqa: E402


def netz_schreiben(ordner):
    """Drei Knoten auf einer Linie, Kante 0: Wohnstraße 0→1 über einen Zwischenpunkt, Kante 1: Feuerwehrzufahrt 1→2
    (nur zu Fuß im Netz), Kante 2: Fußweg 2→0. Grad × 1e7 als ganze Zahlen."""
    o = Path(ordner)
    ref_lat = np.array([525000000, 525001000, 525002000, 525002000, 525003000, 525003000, 525000000], np.int32)
    ref_lon = np.array([134000000, 134000000, 134000000, 134000000, 134000000, 134000000, 134000000], np.int32)
    # Kante 0: Refs 0–2, Kante 1: 3–4, Kante 2: 5–6
    werte = {
        "ref_lat.i4": ref_lat, "ref_lon.i4": ref_lon,
        "kanten_ref_i.i4": np.array([0, 3, 5], np.int32), "kanten_ref_j.i4": np.array([2, 4, 6], np.int32),
        "kanten_von.i4": np.array([0, 1, 2], np.int32), "kanten_nach.i4": np.array([1, 2, 0], np.int32),
        "kanten_klasse.u1": np.array([11, 13, 18], np.uint8),
        "kanten_flags.u1": np.array([1 | 2 | 16, 16, 16], np.uint8),
        "kanten_tempo.u1": np.array([30, 0, 0], np.uint8),
        "kanten_sperre.u1": np.array([2, 0, 0], np.uint8),
        "kanten_laenge.f4": np.array([22.2, 11.1, 33.3], np.float32),
    }
    for name, feld in werte.items():
        feld.tofile(o / name)
    (o / "info.json").write_text(json.dumps({"kanten": 3}), encoding="utf-8")
    return ref_lat, ref_lon


class Werte(unittest.TestCase):
    def test_hoehe(self):
        self.assertEqual(z.hoehe_cm("3.5"), 350)
        self.assertEqual(z.hoehe_cm("3,5 m"), 350)
        self.assertEqual(z.hoehe_cm("2.05"), 205)
        self.assertEqual(z.hoehe_cm("2m"), 200)
        self.assertEqual(z.hoehe_cm("11'6\""), 350)
        self.assertEqual(z.hoehe_cm("default"), 0)
        self.assertEqual(z.hoehe_cm("none"), 0)
        self.assertEqual(z.hoehe_cm("niedrig"), 0)
        self.assertEqual(z.hoehe_cm("below_default"), z.HOEHE_UNTER_UEBLICH)
        self.assertEqual(z.hoehe_aus_tags({"maxheight": "4", "maxheight:physical": "3.8"}), 380)
        self.assertEqual(z.hoehe_aus_tags({"maxheight": "below_default"}), z.HOEHE_UNTER_UEBLICH)

    def test_licht(self):
        self.assertEqual(z.licht({"lit": "yes"}), z.LICHT_JA)
        self.assertEqual(z.licht({"lit": "24/7"}), z.LICHT_JA)
        self.assertEqual(z.licht({"lit": "no"}), z.LICHT_NEIN)
        self.assertEqual(z.licht({}), 0)
        self.assertEqual(z.licht({"lit": "asphalt"}), 0)

    def test_notfall(self):
        self.assertEqual(z.notfall_weg({"service": "emergency_access"}), z.NOTFALL_ZUFAHRT | z.NOTFALL_FREI)
        self.assertEqual(z.notfall_weg({"access": "emergency"}), z.NOTFALL_FREI)
        self.assertEqual(z.notfall_weg({"emergency": "designated"}), z.NOTFALL_FREI)
        self.assertEqual(z.notfall_weg({"service": "emergency_access", "emergency": "no"}), z.NOTFALL_ZUFAHRT)
        self.assertEqual(z.notfall_weg({"highway": "residential"}), 0)

    def test_sperre(self):
        self.assertEqual(z.sperre_punkt({"barrier": "bollard"}), z.SPERRE_POLLER)
        self.assertEqual(z.sperre_punkt({"barrier": "bollard", "bollard": "removable", "emergency": "yes"}),
                         z.SPERRE_POLLER | z.SPERRE_BEWEGLICH | z.SPERRE_NOTFALL_FREI)
        self.assertEqual(z.sperre_punkt({"barrier": "lift_gate", "access": "emergency"}),
                         z.SPERRE_SCHRANKE | z.SPERRE_NOTFALL_FREI)
        self.assertEqual(z.sperre_punkt({"barrier": "gate", "motor_vehicle": "yes"}), 0)
        self.assertEqual(z.sperre_punkt({"barrier": "kerb"}), 0)


class Zusatz(unittest.TestCase):
    def setUp(self):
        self.ordner = tempfile.TemporaryDirectory()
        self.lat, self.lon = netz_schreiben(self.ordner.name)

    def tearDown(self):
        self.ordner.cleanup()

    def wege(self):
        lat, lon = self.lat.tolist(), self.lon.tolist()
        return [
            # Wohnstraße mit Höhe, Licht und Tempo nach Uhrzeit (Wegrichtung wie die Kante)
            (lat[0:3], lon[0:3], 210, z.LICHT_JA, 0, "30 @ (22:00-06:00)"),
            # Feuerwehrzufahrt, in OSM gegen die Kante gezeichnet
            (lat[3:5][::-1], lon[3:5][::-1], 0, 0, z.NOTFALL_ZUFAHRT | z.NOTFALL_FREI, ""),
            # Fußweg unbeleuchtet
            (lat[5:7], lon[5:7], 0, z.LICHT_NEIN, 0, ""),
            # Weg, der im Netz nicht vorkommt
            ([1, 2], [3, 4], 300, z.LICHT_JA, 0, "30 @ wet"),
        ]

    def test_spalten(self):
        netz = z.Netz(self.ordner.name)
        # Poller mit Notfall-Freigabe auf dem Zwischenpunkt von Kante 0, Höhe am selben Punkt niedriger
        punkte = [(int(self.lat[1]), int(self.lon[1]), 195, z.SPERRE_POLLER | z.SPERRE_NOTFALL_FREI)]
        e = z.zusatz(netz, self.wege(), punkte)
        self.assertEqual(e["hoehe"].tolist(), [195, 0, 0])
        self.assertEqual(e["licht"].tolist(), [z.LICHT_JA, 0, z.LICHT_NEIN])
        self.assertEqual(e["bedingt"].tolist(), [1, 0, 0])
        self.assertEqual(e["texte"], ["30 @ (22:00-06:00)"])
        self.assertTrue(e["notfall"][1] & z.NOTFALL_ZUFAHRT)
        self.assertTrue(e["notfall"][0] & z.NOTFALL_SPERRE)
        # Feuerwehrzufahrt: Einsatz frei, Tempo der Klasse (service 15)
        self.assertEqual(e["flags"][1] & (z.EINSATZ_VOR | z.EINSATZ_RUECK), z.EINSATZ_VOR | z.EINSATZ_RUECK)
        self.assertEqual(e["tempo"][1], 15)
        # Fußweg bleibt, wie er war; die Wohnstraße auch (für Autos offen)
        self.assertEqual(e["flags"][2], 16)
        self.assertEqual(e["flags"][0], 1 | 2 | 16)
        # Poller mit Freigabe → wie eine Schranke
        self.assertEqual(e["sperre"].tolist(), [z.KANTE_SCHRANKE, 0, 0])
        self.assertEqual(e["sperren"].shape, (1, 3))

    def test_schreiben_zweimal_gleich_und_pruefen(self):
        netz = z.Netz(self.ordner.name)
        z.schreiben(netz, z.zusatz(netz, self.wege(), []))
        o = Path(self.ordner.name)
        erste = {p.name: p.read_bytes() for p in o.iterdir() if p.name != "info.json"}
        netz2 = z.Netz(self.ordner.name)
        werte = z.schreiben(netz2, z.zusatz(netz2, self.wege(), []))
        zweite = {p.name: p.read_bytes() for p in o.iterdir() if p.name != "info.json"}
        self.assertEqual(erste, zweite)
        self.assertEqual(werte["feuerwehrzufahrt"], 1)
        self.assertFalse((o / "sperren.i4").exists())   # ohne Sperren keine leere Datei
        fehler = []
        pruefen.strassennetz(o, fehler)
        self.assertEqual(fehler, [])
        info = json.loads((o / "info.json").read_text(encoding="utf-8"))
        self.assertEqual(info["zusatz"]["fassung"], z.FASSUNG)


@unittest.skipUnless(__import__("importlib").util.find_spec("osmium"), "ohne pyosmium")
class OsmLesen(unittest.TestCase):
    def test_xml(self):
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6">
 <node id="1" lat="52.5" lon="13.4" version="1"/>
 <node id="2" lat="52.5001" lon="13.4" version="1"><tag k="barrier" v="bollard"/><tag k="emergency" v="yes"/></node>
 <node id="3" lat="52.5002" lon="13.4" version="1"/>
 <way id="10" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
  <tag k="highway" v="service"/><tag k="service" v="emergency_access"/><tag k="maxheight" v="2.1"/>
  <tag k="maxspeed:conditional" v="30 @ (Mo-Fr 07:00-17:00)"/><tag k="lit" v="no"/></way>
 <way id="11" version="1"><nd ref="1"/><nd ref="3"/><tag k="highway" v="residential"/></way>
</osm>"""
        with tempfile.TemporaryDirectory() as d:
            pfad = Path(d) / "probe.osm"
            pfad.write_text(xml, encoding="utf-8")
            wege, punkte = z.osm_lesen(pfad)
        self.assertEqual(len(wege), 1)
        lat, lon, h, li, nf, bed = wege[0]
        self.assertEqual(lat[1], 525001000)
        self.assertEqual((h, li, bed), (210, z.LICHT_NEIN, "30 @ (Mo-Fr 07:00-17:00)"))
        self.assertTrue(nf & z.NOTFALL_ZUFAHRT)
        self.assertEqual(punkte, [(525001000, 134000000, 0, z.SPERRE_POLLER | z.SPERRE_NOTFALL_FREI)])


if __name__ == "__main__":
    unittest.main()
