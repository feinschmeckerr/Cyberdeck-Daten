"""Prüft die fertigen Dateien eines Landes vor dem Packen (daten-lauf.sh): jede SQLite/MBTiles-Datei lesbar und heil
(PRAGMA quick_check), nicht leer, die Fassungen wie erwartet (merkmale 2 mit Bahnhof-Angaben, gebaeude 4 mit
Gebäudeteilen, strassenraum 2 mit Übergängen, objektakte 1 nur in Berlin), das Straßennetz vollständig (info.json und gleich lange Kantenspalten).

    python3 werkzeuge/pruefen.py <ordner mit den Ergebnissen eines Landes>

Ausgang 1 bei einem Fehler; Abweichungen ohne Folgen für die App (z. B. ältere Fassung) nur als Hinweis.
"""

import json
import sqlite3
import sys
from pathlib import Path

SPERRE_HOECHST = 2  # kanten_sperre.u1: Poller
PFLICHT = ("suchindex.sqlite", "suchwoerter.sqlite", "merkmale.sqlite", "gebaeude.mbtiles", "strassennetz")
FASSUNG = {"merkmale.sqlite": 2, "gebaeude.mbtiles": 4, "strassenraum.mbtiles": 2, "strassenrand.mbtiles": 1,
           "baeume.mbtiles": 1, "objektakte.sqlite": 1}
# Tabellen von objektakte.sqlite (nur Berlin), die nicht leer sein dürfen
OBJEKTAKTE_TABELLEN = ("kataster", "einrichtung", "quellen", "funktionen", "eingang_klasse", "umfeld_objekt")
# Zusätze mit Kacheln und ihren Ebenen (W12 Straßenrand, W58 Bäume)
ZUSATZ_EBENEN = {"strassenrand.mbtiles": {"rand", "zeichen"}, "baeume.mbtiles": {"baeume"}}


def fassung(db):
    for abfrage in ("SELECT wert FROM info WHERE schluessel = 'fassung'", "SELECT value FROM metadata WHERE name = 'fassung'"):
        try:
            zeile = db.execute(abfrage).fetchone()
        except sqlite3.Error:
            continue
        if zeile and str(zeile[0]).isdigit():
            return int(zeile[0])
    return None


def datenbank(pfad, fehler, hinweise):
    try:
        db = sqlite3.connect(f"file:{pfad}?mode=ro", uri=True)
        ergebnis = db.execute("PRAGMA quick_check").fetchone()[0]
        if ergebnis != "ok":
            fehler.append(f"{pfad.name}: quick_check {ergebnis}")
        tabellen = [t for (t,) in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")]
        if not tabellen:
            fehler.append(f"{pfad.name}: keine Tabellen")
        soll = FASSUNG.get(pfad.name)
        if soll is not None and fassung(db) != soll:
            hinweise.append(f"{pfad.name}: Fassung {fassung(db)} statt {soll}")
        if pfad.name == "gebaeude.mbtiles" and not db.execute("SELECT 1 FROM tiles LIMIT 1").fetchone():
            fehler.append("gebaeude.mbtiles: keine Kacheln")
        if pfad.name == "strassenraum.mbtiles":
            if not db.execute("SELECT 1 FROM tiles LIMIT 1").fetchone():
                fehler.append("strassenraum.mbtiles: keine Kacheln")
            try:
                ebenen = {e["id"] for e in json.loads(db.execute("SELECT value FROM metadata WHERE name = 'json'")
                                                      .fetchone()[0])["vector_layers"]}
            except (TypeError, ValueError, KeyError):
                ebenen = set()
            if not {"uebergaenge", "inseln"} <= ebenen:
                fehler.append(f"strassenraum.mbtiles: Ebenen {sorted(ebenen)} statt uebergaenge, inseln")
        if pfad.name in ZUSATZ_EBENEN:
            # leer ist kein Fehler (ein Land ohne eingetragene Halteverbote) – nur ein Hinweis
            if not db.execute("SELECT 1 FROM tiles LIMIT 1").fetchone():
                hinweise.append(f"{pfad.name}: keine Kacheln")
            try:
                ebenen = {e["id"] for e in json.loads(db.execute("SELECT value FROM metadata WHERE name = 'json'")
                                                      .fetchone()[0])["vector_layers"]}
            except (TypeError, ValueError, KeyError):
                ebenen = set()
            if not ZUSATZ_EBENEN[pfad.name] <= ebenen:
                fehler.append(f"{pfad.name}: Ebenen {sorted(ebenen)} statt {', '.join(sorted(ZUSATZ_EBENEN[pfad.name]))}")
        if pfad.name == "objektakte.sqlite":
            for tabelle in OBJEKTAKTE_TABELLEN:
                try:
                    if not db.execute(f"SELECT 1 FROM {tabelle} LIMIT 1").fetchone():
                        fehler.append(f"objektakte.sqlite: Tabelle {tabelle} ist leer")
                except sqlite3.Error:
                    fehler.append(f"objektakte.sqlite: Tabelle {tabelle} fehlt")
        if pfad.name == "merkmale.sqlite" and not db.execute("SELECT 1 FROM merkmale LIMIT 1").fetchone():
            fehler.append("merkmale.sqlite: keine Merkmale")
        db.close()
    except sqlite3.Error as e:
        fehler.append(f"{pfad.name}: {e}")


def strassennetz(ordner, fehler):
    info = ordner / "info.json"
    try:
        json.loads(info.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        fehler.append(f"strassennetz/info.json: {e}")
    # Kantenspalten (kanten_*.<typ><bytes>) müssen gleich viele Einträge haben
    laengen = {}
    for datei in ordner.glob("kanten_*.*"):
        endung = datei.suffix[1:]
        if len(endung) == 2 and endung[0] in "iuf" and endung[1].isdigit():
            laengen[datei.name] = datei.stat().st_size // int(endung[1])
    if len(set(laengen.values())) > 1:
        fehler.append("strassennetz: Kantenspalten verschieden lang: "
                      + ", ".join(f"{k} {v}" for k, v in sorted(laengen.items())))
    # kanten_sperre.u1 (seit 12/2026): 0 keine, 1 Schranke/Tor, 2 Poller – andere Werte kennt die App nicht
    sperre = ordner / "kanten_sperre.u1"
    if sperre.is_file() and sperre.stat().st_size and max(sperre.read_bytes()) > SPERRE_HOECHST:
        fehler.append(f"strassennetz/kanten_sperre.u1: Werte über {SPERRE_HOECHST}")


def pruefen(ordner):
    fehler, hinweise = [], []
    for name in PFLICHT:
        if not (ordner / name).exists():
            fehler.append(f"{name} fehlt")
    for pfad in sorted(ordner.rglob("*")):
        if pfad.is_file() and pfad.stat().st_size == 0:
            fehler.append(f"{pfad.relative_to(ordner)} ist leer")
        if pfad.suffix in (".sqlite", ".mbtiles"):
            datenbank(pfad, fehler, hinweise)
    if (ordner / "strassennetz").is_dir():
        strassennetz(ordner / "strassennetz", fehler)
    return fehler, hinweise


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    fehler, hinweise = pruefen(Path(sys.argv[1]))
    for h in hinweise:
        print(f"  Hinweis: {h}")
    for f in fehler:
        print(f"  FEHLER: {f}")
    if fehler:
        sys.exit(1)
    print("  Prüfung ok")


if __name__ == "__main__":
    main()
