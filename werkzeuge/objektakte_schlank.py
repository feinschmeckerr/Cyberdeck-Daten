"""Schlanke Variante von objektakte.sqlite (W111, Paket O-Daten): gleicher Inhalt für die Akte, deutlich kleiner.

    python3 -I objektakte_schlank.py <voll.sqlite> <schlank.sqlite> [--seite 4096]

Die schlanke Datei trägt dieselben Namen und Spalten wie die volle – als Ansichten (VIEW) über kompakt gespeicherten
Tabellen. Abfragen der App bleiben also gleich. Was sich ändert:

- kataster: nur Häuser mit einem Haus der App (gid); Kennung `k` (ganze Zahl) statt `alkis` als Schlüssel der Nebentabellen;
  Koordinaten als ganze Zahlen (1e-7°), Fläche und Höhe in Zehnteln, Datum als Tage, Wahrheitswerte zu einem Feld gebündelt,
  Texte (Dachart, Straße, Ortsteil …) über die Wortliste `wort`, seltene Felder (Name, Denkmaltyp, Teile) in `kataster_z`.
- adresse: ohne die Anschrift, die schon in kataster.lage steht (Häuser mit genau einer Adresse); sonst über k und Wortliste.
- zuordnung: nur die Paare, die nicht schon kataster.gid sind; die Ansicht ergänzt sie.
- kataster_teil, denkmal_zu, eingang_klasse, zensus_gitter: ganze Zahlen und Wortliste statt Texte.
Alle Werte bleiben unverändert (Rundreise geprüft, `vergleichen`)."""

import datetime
import os
import sqlite3
import sys
import time
from pathlib import Path

if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Bits von kataster_s.flags: je zwei Bit für unterirdisch (0), hochhausteil (2), hochhaus (4), denkmal (6): 0 = NULL, 1 = 0, 2 = 1;
# Bit 8: die einzige Adresse des Hauses ist die in lage (Zeile der Ansicht adresse wird aus kataster_s gebildet).
BIT_ADRESSE = 256

SCHEMA = """
CREATE TABLE wort (id INTEGER PRIMARY KEY, text TEXT);
CREATE TABLE kataster_s (
    k INTEGER PRIMARY KEY,           -- laufende Nummer (nach zelle sortiert)
    alkis TEXT, gid INTEGER, guete INTEGER,
    b7 INTEGER, l7 INTEGER,          -- Breite/Länge in 1e-7 Grad
    zelle INTEGER, fl10 INTEGER,     -- Grundfläche in 0,1 m²
    funktion INTEGER, bauweise INTEGER, flags INTEGER,
    lage_str INTEGER, lage_nr TEXT,  -- lage = Straße (Wortliste) + ' ' + Rest; ohne Straße steht der ganze Text in lage_nr
    og INTEGER, ug INTEGER, sol_og INTEGER, sol_ug INTEGER, sol_fkt INTEGER,
    h10 INTEGER, hg INTEGER, dach INTEGER, stand INTEGER,   -- Höhe in 0,1 m, Geschosse, Dachart (Wortliste), Datum in Tagen seit 1970
    anschriften INTEGER, a_plz INTEGER, a_ot INTEGER, a_q INTEGER);
CREATE TABLE kataster_z (k INTEGER PRIMARY KEY, name TEXT, sol_name TEXT, denkmaltyp INTEGER, teile_og INTEGER, teile_ug INTEGER);
CREATE TABLE kataster_teil_s (teil TEXT PRIMARY KEY, k INTEGER, art INTEGER, art_name INTEGER, og INTEGER, ug INTEGER,
    h10 INTEGER, hg INTEGER, b7 INTEGER, l7 INTEGER, fl10 INTEGER);
CREATE TABLE zuordnung_s (gid INTEGER, k INTEGER, guete INTEGER, PRIMARY KEY (gid, k)) WITHOUT ROWID;
CREATE TABLE adresse_s (k INTEGER, n INTEGER, strasse INTEGER, hausnr TEXT, plz INTEGER, ot INTEGER, q INTEGER,
    PRIMARY KEY (k, n)) WITHOUT ROWID;
CREATE TABLE denkmal_zu_s (k INTEGER, denkmal INTEGER, PRIMARY KEY (k, denkmal)) WITHOUT ROWID;
CREATE TABLE eingang_klasse_s (id INTEGER PRIMARY KEY, klasse INTEGER, grund INTEGER, lage INTEGER, abstand10 INTEGER, gid INTEGER,
    b7 INTEGER, l7 INTEGER, name TEXT, ref TEXT);
CREATE TABLE zensus_gitter_s (id INTEGER PRIMARY KEY, b7 INTEGER, l7 INTEGER, zelle INTEGER, einwohner INTEGER,
    gebaeude INTEGER, bj_1859 INTEGER, bj_1860 INTEGER, bj_1919 INTEGER, bj_1949 INTEGER, bj_1958 INTEGER, bj_1969 INTEGER,
    bj_1979 INTEGER, bj_1984 INTEGER, bj_1995 INTEGER, bj_2002 INTEGER, bj_2010 INTEGER,
    heiz_gebaeude INTEGER, heiz_fern INTEGER, heiz_etage INTEGER, heiz_block INTEGER, heiz_zentral INTEGER,
    heiz_ofen INTEGER, heiz_keine INTEGER);
"""

# Tabellen, die unverändert aus der vollen Datei kommen
UNVERAENDERT = ("info", "quellen", "felder", "funktionen", "bauweisen", "denkmal", "umfeld_objekt", "umfeld", "pv")

ANSICHTEN = """
CREATE VIEW kataster AS
  SELECT s.alkis AS alkis, s.gid AS gid, s.guete AS guete, s.b7 / 1e7 AS breite, s.l7 / 1e7 AS laenge, s.zelle AS zelle,
         s.fl10 / 10.0 AS flaeche_qm, s.funktion AS funktion, z.name AS name, s.bauweise AS bauweise,
         CASE (s.flags >> 0) & 3 WHEN 0 THEN NULL WHEN 1 THEN 0 ELSE 1 END AS unterirdisch,
         CASE WHEN s.lage_str IS NULL THEN s.lage_nr
              WHEN s.lage_nr = '' THEN (SELECT text FROM wort WHERE id = s.lage_str)
              ELSE (SELECT text FROM wort WHERE id = s.lage_str) || ' ' || s.lage_nr END AS lage,
         s.og AS og, s.ug AS ug, z.teile_og AS teile_og, z.teile_ug AS teile_ug,
         CASE (s.flags >> 2) & 3 WHEN 0 THEN NULL WHEN 1 THEN 0 ELSE 1 END AS hochhausteil,
         s.sol_og AS sol_og, s.sol_ug AS sol_ug,
         CASE (s.flags >> 4) & 3 WHEN 0 THEN NULL WHEN 1 THEN 0 ELSE 1 END AS hochhaus,
         CASE (s.flags >> 6) & 3 WHEN 0 THEN NULL WHEN 1 THEN 0 ELSE 1 END AS denkmal,
         (SELECT text FROM wort WHERE id = z.denkmaltyp) AS denkmaltyp, z.sol_name AS sol_name, s.sol_fkt AS sol_funktion,
         s.h10 / 10.0 AS hoehe_m, CAST(s.hg AS TEXT) AS hoehe_geschosse, (SELECT text FROM wort WHERE id = s.dach) AS dachart,
         date(s.stand * 86400, 'unixepoch') AS hoehe_stand, s.anschriften AS anschriften
  FROM kataster_s s LEFT JOIN kataster_z z ON z.k = s.k;
CREATE VIEW kataster_teil AS
  SELECT t.teil AS teil, s.alkis AS alkis, t.art AS art, (SELECT text FROM wort WHERE id = t.art_name) AS art_name, t.og AS og,
         t.ug AS ug, t.h10 / 10.0 AS hoehe_m, CAST(t.hg AS TEXT) AS hoehe_geschosse, t.b7 / 1e7 AS breite, t.l7 / 1e7 AS laenge,
         t.fl10 / 10.0 AS flaeche_qm
  FROM kataster_teil_s t JOIN kataster_s s ON s.k = t.k;
CREATE VIEW zuordnung AS
  SELECT alkis AS alkis, gid AS gid, guete AS guete FROM kataster_s WHERE gid IS NOT NULL
  UNION ALL
  SELECT s.alkis, z.gid, z.guete FROM zuordnung_s z JOIN kataster_s s ON s.k = z.k;
CREATE VIEW adresse AS
  SELECT s.alkis AS alkis, (SELECT text FROM wort WHERE id = s.lage_str) AS strasse, s.lage_nr AS hausnr,
         CAST(s.a_plz AS TEXT) AS plz, (SELECT text FROM wort WHERE id = s.a_ot) AS ortsteil,
         (SELECT text FROM wort WHERE id = s.a_q) AS qualitaet
  FROM kataster_s s WHERE s.flags & 256
  UNION ALL
  SELECT s.alkis, (SELECT text FROM wort WHERE id = a.strasse), a.hausnr, CAST(a.plz AS TEXT),
         (SELECT text FROM wort WHERE id = a.ot), (SELECT text FROM wort WHERE id = a.q)
  FROM adresse_s a JOIN kataster_s s ON s.k = a.k;
CREATE VIEW denkmal_zu AS
  SELECT s.alkis AS alkis, printf('%08d', d.denkmal) AS denkmal FROM denkmal_zu_s d JOIN kataster_s s ON s.k = d.k;
CREATE VIEW eingang_klasse AS
  SELECT id AS id, (SELECT text FROM wort WHERE id = klasse) AS klasse, (SELECT text FROM wort WHERE id = grund) AS grund,
         (SELECT text FROM wort WHERE id = lage) AS lage, abstand10 / 10.0 AS abstand_wand_m, gid AS gid,
         b7 / 1e7 AS breite, l7 / 1e7 AS laenge, name AS name, ref AS ref
  FROM eingang_klasse_s;
CREATE VIEW zensus_gitter AS
  SELECT 'CRS3035RES100mN' || ((id >> 16) * 100) || 'E' || ((id & 65535) * 100) AS gitter, b7 / 1e7 AS breite, l7 / 1e7 AS laenge,
         zelle AS zelle, einwohner AS einwohner, gebaeude AS gebaeude, bj_1859 AS bj_1859, bj_1860 AS bj_1860, bj_1919 AS bj_1919,
         bj_1949 AS bj_1949, bj_1958 AS bj_1958, bj_1969 AS bj_1969, bj_1979 AS bj_1979, bj_1984 AS bj_1984, bj_1995 AS bj_1995,
         bj_2002 AS bj_2002, bj_2010 AS bj_2010, heiz_gebaeude AS heiz_gebaeude, heiz_fern AS heiz_fern, heiz_etage AS heiz_etage,
         heiz_block AS heiz_block, heiz_zentral AS heiz_zentral, heiz_ofen AS heiz_ofen, heiz_keine AS heiz_keine
  FROM zensus_gitter_s;
"""

INDIZES = """
CREATE INDEX kataster_s_gid ON kataster_s (gid);
CREATE INDEX kataster_s_zelle ON kataster_s (zelle);
CREATE INDEX kataster_teil_s_k ON kataster_teil_s (k);
CREATE INDEX einrichtung_gid ON einrichtung (gid);
CREATE INDEX einrichtung_zelle ON einrichtung (zelle);
CREATE INDEX einrichtung_art ON einrichtung (art);
CREATE INDEX pv_gid ON pv (gid);
CREATE INDEX pv_zelle ON pv (zelle);
CREATE INDEX zensus_gitter_s_zelle ON zensus_gitter_s (zelle);
CREATE INDEX eingang_klasse_s_gid ON eingang_klasse_s (gid);
CREATE INDEX umfeld_objekt_zelle ON umfeld_objekt (zelle);
CREATE INDEX umfeld_objekt_art ON umfeld_objekt (art);
"""

# Namen der Tabellen/Ansichten der vollen Variante, die die App abfragt (für den Vergleich)
ANSICHT_NAMEN = ("kataster", "kataster_teil", "zuordnung", "adresse", "denkmal", "denkmal_zu", "einrichtung", "pv",
                 "zensus_gitter", "eingang_klasse", "umfeld_objekt", "umfeld", "funktionen", "bauweisen", "quellen", "felder", "info")


def _bit2(wert):
    return 0 if wert is None else (2 if wert else 1)


def _teilen(lage):
    """lage → (Straße, Rest) oder (None, lage), wenn sich nicht verlustfrei teilen lässt (mehrere Adressen, keine Nummer)."""
    if not lage or ";" in lage or "," in lage:
        return None, lage
    kopf, sep, rest = lage.rpartition(" ")
    if sep and kopf and rest and rest[0].isdigit() and (kopf + " " + rest) == lage:
        return kopf, rest
    return None, lage


class Wortliste:
    """Häufige Wörter bekommen kleine Nummern (1 Byte bis 127, sonst 2)."""

    def __init__(self, zaehlung):
        self.nr = {}
        for i, (w, _n) in enumerate(sorted(zaehlung.items(), key=lambda x: (-x[1], x[0])), 1):
            self.nr[w] = i

    def __call__(self, text):
        return None if text is None else self.nr[text]


def schlank_machen(voll, ziel, seite=4096, log=print):
    """Liest die volle objektakte.sqlite und schreibt die schlanke Variante. Rückgabe: Zeilen je Tabelle."""
    t0 = time.time()
    ziel = Path(ziel)
    ziel_neu = ziel.with_name(ziel.name + ".neu")
    if ziel_neu.exists():
        ziel_neu.unlink()
    db = sqlite3.connect(ziel_neu)
    db.execute(f"PRAGMA page_size = {int(seite)}")
    db.execute("PRAGMA journal_mode = OFF")
    db.execute("PRAGMA synchronous = OFF")
    db.execute("ATTACH ? AS v", (str(voll),))

    # --- Wortliste: alles, was sich oft wiederholt
    zaehl = {}

    def zaehlen(sql):
        for (w,) in db.execute(sql):
            if w is not None:
                zaehl[w] = zaehl.get(w, 0) + 1

    zaehlen("SELECT dachart FROM v.kataster WHERE gid IS NOT NULL")
    zaehlen("SELECT denkmaltyp FROM v.kataster WHERE gid IS NOT NULL")
    zaehlen("SELECT ortsteil FROM v.adresse")
    zaehlen("SELECT qualitaet FROM v.adresse")
    zaehlen("SELECT art_name FROM v.kataster_teil")
    zaehlen("SELECT klasse FROM v.eingang_klasse")
    zaehlen("SELECT grund FROM v.eingang_klasse")
    zaehlen("SELECT lage FROM v.eingang_klasse")
    for (lage,) in db.execute("SELECT lage FROM v.kataster WHERE gid IS NOT NULL"):
        strasse, _rest = _teilen(lage)
        if strasse:
            zaehl[strasse] = zaehl.get(strasse, 0) + 1
    for (s,) in db.execute("SELECT strasse FROM v.adresse"):
        if s is not None:
            zaehl[s] = zaehl.get(s, 0) + 1
    wort = Wortliste(zaehl)

    db.executescript(SCHEMA)
    db.executemany("INSERT INTO wort VALUES (?, ?)", ((i, w) for w, i in wort.nr.items()))

    # --- Adressen je Haus vorab (alkis → Zeilen)
    adressen = {}
    for alkis, strasse, hausnr, plz, ortsteil, qualitaet in db.execute(
            "SELECT alkis, strasse, hausnr, plz, ortsteil, qualitaet FROM v.adresse ORDER BY alkis, strasse, hausnr"):
        adressen.setdefault(alkis, []).append((strasse, hausnr, plz, ortsteil, qualitaet))

    # --- kataster (nur mit gid), nach zelle sortiert
    knr, kgid = {}, {}
    zeilen, extra, adr_rest, dedupliziert = [], [], [], 0
    quelle = db.execute("""SELECT alkis, gid, guete, breite, laenge, zelle, flaeche_qm, funktion, name, bauweise, unterirdisch, lage,
                                  og, ug, teile_og, teile_ug, hochhausteil, sol_og, sol_ug, hochhaus, denkmal, denkmaltyp, sol_name,
                                  sol_funktion, hoehe_m, hoehe_geschosse, dachart, hoehe_stand, anschriften
                           FROM v.kataster WHERE gid IS NOT NULL ORDER BY zelle, alkis""")
    k = 0
    for r in quelle:
        (alkis, gid, guete, breite, laenge, zelle, flaeche, funktion, name, bauweise, unterirdisch, lage, og, ug, teile_og, teile_ug,
         hochhausteil, sol_og, sol_ug, hochhaus, denkmal, denkmaltyp, sol_name, sol_funktion, hoehe, hg, dachart, stand, anschr) = r
        k += 1
        knr[alkis] = k
        kgid[k] = gid
        strasse, rest = _teilen(lage)
        flags = _bit2(unterirdisch) | _bit2(hochhausteil) << 2 | _bit2(hochhaus) << 4 | _bit2(denkmal) << 6
        a_plz = a_ot = a_q = None
        liste = adressen.get(alkis, [])
        if len(liste) == 1 and strasse is not None and liste[0][0] == strasse and liste[0][1] == rest and liste[0][2] is not None:
            flags |= BIT_ADRESSE
            a_plz, a_ot, a_q = int(liste[0][2]), wort(liste[0][3]), wort(liste[0][4])
            dedupliziert += 1
        else:
            for n, (s, h, plz, ot, q) in enumerate(liste):
                adr_rest.append((k, n, wort(s), h, None if plz is None else int(plz), wort(ot), wort(q)))
        tage = None if stand is None else datetime.date.fromisoformat(stand).toordinal() - 719163   # Tage seit 1970-01-01
        zeilen.append((k, alkis, gid, guete, round(breite * 1e7), round(laenge * 1e7), zelle,
                       None if flaeche is None else round(flaeche * 10), funktion, bauweise, flags,
                       wort(strasse) if strasse else None, rest, og, ug, sol_og, sol_ug, sol_funktion,
                       None if hoehe is None else round(hoehe * 10), None if hg is None else int(hg), wort(dachart), tage,
                       anschr, a_plz, a_ot, a_q))
        if name is not None or sol_name is not None or denkmaltyp is not None or teile_og is not None or teile_ug is not None:
            extra.append((k, name, sol_name, wort(denkmaltyp), teile_og, teile_ug))
    db.executemany("INSERT INTO kataster_s VALUES (" + ",".join("?" * 26) + ")", zeilen)
    db.executemany("INSERT INTO kataster_z VALUES (?, ?, ?, ?, ?, ?)", extra)
    db.executemany("INSERT INTO adresse_s VALUES (?, ?, ?, ?, ?, ?, ?)", adr_rest)
    del zeilen, extra, adr_rest, adressen

    # --- Bauteile, zuordnung, Denkmale
    db.executemany("INSERT INTO kataster_teil_s VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
        (t, knr[a], art, wort(an), og, ug, None if h is None else round(h * 10), None if hg is None else int(hg),
         round(b * 1e7), round(l * 1e7), None if fl is None else round(fl * 10))
        for t, a, art, an, og, ug, h, hg, b, l, fl in db.execute(
            "SELECT teil, alkis, art, art_name, og, ug, hoehe_m, hoehe_geschosse, breite, laenge, flaeche_qm FROM v.kataster_teil")
        if a in knr))
    db.executemany("INSERT INTO zuordnung_s VALUES (?, ?, ?)", (
        (gid, knr[a], g) for a, gid, g in db.execute("SELECT alkis, gid, guete FROM v.zuordnung")
        if a in knr and kgid[knr[a]] != gid))
    db.executemany("INSERT INTO denkmal_zu_s VALUES (?, ?)", (
        (knr[a], int(d)) for a, d in db.execute("SELECT alkis, denkmal FROM v.denkmal_zu") if a in knr))

    # --- Eingänge, Zensus
    db.executemany("INSERT INTO eingang_klasse_s VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
        (i, wort(kl), wort(gr), wort(la), None if ab is None else round(ab * 10), gid, round(b * 1e7), round(l * 1e7), nm, rf)
        for i, kl, gr, la, ab, gid, b, l, nm, rf in db.execute(
            "SELECT id, klasse, grund, lage, abstand_wand_m, gid, breite, laenge, name, ref FROM v.eingang_klasse")))
    spalten = ("zelle, einwohner, gebaeude, bj_1859, bj_1860, bj_1919, bj_1949, bj_1958, bj_1969, bj_1979, bj_1984, bj_1995, "
               "bj_2002, bj_2010, heiz_gebaeude, heiz_fern, heiz_etage, heiz_block, heiz_zentral, heiz_ofen, heiz_keine")
    db.executemany("INSERT INTO zensus_gitter_s VALUES (" + ",".join("?" * 24) + ")", (
        (int(g[g.index("N") + 1:g.rindex("E")]) // 100 << 16 | int(g[g.rindex("E") + 1:]) // 100, round(b * 1e7), round(l * 1e7), *rest)
        for g, b, l, *rest in db.execute(f"SELECT gitter, breite, laenge, {spalten} FROM v.zensus_gitter")))

    # --- unveränderte Tabellen: Aufbau aus der vollen Datei, einrichtung/pv ohne Verweis auf entfallene Häuser
    for name in UNVERAENDERT + ("einrichtung",):
        sql = db.execute("SELECT sql FROM v.sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()[0]
        db.execute(sql)
        db.execute(f"INSERT INTO {name} SELECT * FROM v.{name}")
    for name in ("einrichtung", "pv"):
        db.execute(f"UPDATE {name} SET alkis = NULL WHERE alkis IS NOT NULL AND alkis NOT IN (SELECT alkis FROM kataster_s)")
    db.execute("INSERT OR REPLACE INTO info VALUES ('variante', 'schlank')")
    db.executescript(ANSICHTEN)
    db.executescript(INDIZES)
    db.commit()
    db.execute("DETACH v")
    n = {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
         for name in ("kataster_s", "kataster_z", "kataster_teil_s", "zuordnung_s", "adresse_s", "denkmal_zu_s", "eingang_klasse_s",
                      "zensus_gitter_s", "wort")}
    n["adressen_in_lage"] = dedupliziert
    db.execute("VACUUM")
    db.close()
    ziel_neu.replace(ziel)
    log(f"  schlank: {os.path.getsize(ziel) / 1048576:.1f} MB in {time.time() - t0:.0f} s")
    return n


def vergleichen(voll, schlank):
    """Vergleicht je Tabelle/Ansicht die Zeilen beider Dateien. Rückgabe {name: (nur_voll, nur_schlank)}; ohne Unterschied (0, 0).
    kataster, kataster_teil, adresse, denkmal_zu, zuordnung der vollen Datei nur für Häuser mit gid, einrichtung/pv ohne alkis-Verweis
    auf entfallene Häuser (dort wird der Verweis NULL)."""
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH ? AS v", (str(voll),))
    db.execute("ATTACH ? AS s", (str(schlank),))
    nur = {}
    voll_filter = {
        "kataster": "gid IS NOT NULL",
        "kataster_teil": "alkis IN (SELECT alkis FROM v.kataster WHERE gid IS NOT NULL)",
        "adresse": "alkis IN (SELECT alkis FROM v.kataster WHERE gid IS NOT NULL)",
        "denkmal_zu": "alkis IN (SELECT alkis FROM v.kataster WHERE gid IS NOT NULL)",
        "zuordnung": "alkis IN (SELECT alkis FROM v.kataster WHERE gid IS NOT NULL)",
    }
    for name in ANSICHT_NAMEN:
        if name in ("info",):
            continue
        spalten = [r[1] for r in db.execute(f"PRAGMA v.table_info({name})")]
        liste = ", ".join(spalten)
        wo = f" WHERE {voll_filter[name]}" if name in voll_filter else ""
        if name in ("einrichtung", "pv"):
            liste_voll = ", ".join(
                f"CASE WHEN alkis IN (SELECT alkis FROM v.kataster WHERE gid IS NOT NULL) THEN alkis END AS alkis" if s == "alkis" else s
                for s in spalten)
        else:
            liste_voll = liste
        a = db.execute(f"SELECT COUNT(*) FROM (SELECT {liste_voll} FROM v.{name}{wo} EXCEPT SELECT {liste} FROM s.{name})").fetchone()[0]
        b = db.execute(f"SELECT COUNT(*) FROM (SELECT {liste} FROM s.{name} EXCEPT SELECT {liste_voll} FROM v.{name}{wo})").fetchone()[0]
        nur[name] = (a, b)
    db.close()
    return nur


def main():
    argv = sys.argv[1:]
    seite = 4096
    if "--seite" in argv:
        i = argv.index("--seite")
        seite = int(argv[i + 1])
        del argv[i:i + 2]
    if len(argv) != 2:
        print(__doc__)
        sys.exit(2)
    print(schlank_machen(argv[0], argv[1], seite))


if __name__ == "__main__":
    main()
