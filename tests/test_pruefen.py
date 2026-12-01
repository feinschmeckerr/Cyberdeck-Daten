"""werkzeuge/pruefen.py: Straßennetz-Spalten (gleich lang, kanten_sperre.u1 nur 0–2). Nur Standardbibliothek.

    python3 -m unittest discover -s tests
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "werkzeuge"))
import pruefen  # noqa: E402


class Strassennetz(unittest.TestCase):
    def ordner(self, sperre):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "info.json").write_text("{}")
        (tmp / "kanten_klasse.u1").write_bytes(bytes(3))
        (tmp / "kanten_sperre.u1").write_bytes(bytes(sperre))
        return tmp

    def test_sperre_gueltig(self):
        fehler = []
        pruefen.strassennetz(self.ordner([0, 1, 2]), fehler)
        self.assertEqual(fehler, [])

    def test_sperre_unbekannter_wert(self):
        fehler = []
        pruefen.strassennetz(self.ordner([0, 3, 0]), fehler)
        self.assertEqual(len(fehler), 1)
        self.assertIn("kanten_sperre.u1", fehler[0])

    def test_sperre_falsche_laenge(self):
        fehler = []
        pruefen.strassennetz(self.ordner([0, 1]), fehler)
        self.assertIn("verschieden lang", fehler[0])


if __name__ == "__main__":
    unittest.main()
