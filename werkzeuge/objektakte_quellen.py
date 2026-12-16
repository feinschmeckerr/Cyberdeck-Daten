"""Abruf der öffentlichen Quellen für die Objektakte Berlin (W111, Paket O-Daten): WFS-Dienste des Geoportals Berlin
(gdi.berlin.de, GeoServer) und Zensus 2022 (Statistisches Bundesamt). Jede Quelle wird einmal geholt und im Zwischenspeicher
abgelegt (Seiten als gzip-JSON); ein späterer Lauf nimmt sie wieder, solange sie nicht älter als `max_alter_tage` ist.

    python3 werkzeuge/objektakte_quellen.py <zwischenspeicher> [quelle …]    holt die genannten (sonst alle)

Höfliches Tempo: ein Abruf nach dem anderen, `PAUSE_S` Sekunden dazwischen, 5 000 Objekte je Seite, Neuversuche mit
wachsender Pause. Kein Umgehen von Sperren (daten.berlin.de blockt Bots – dort wird nichts abgerufen; alle Quellen hier
liegen auf gdi.berlin.de bzw. destatis.de).
"""

import gzip
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WFS = "https://gdi.berlin.de/services/wfs/"
SEITE = 5000
PAUSE_S = 1.0
KENNUNG = "Cyberdeck-Daten/objektakte (Datenaufbereitung offener Daten)"

# Name → Dienst, Typ, Sortierung (für stabiges Blättern), Eigenschaften (None = alle), Geometrie ja/nein, Lizenz, Alter.
# Lizenz: dl-de/zero-2.0 (https://www.govdata.de/dl-de/zero-2-0) – im Dienst vermerkt; keine Namensnennung nötig, aber
# freiwillig „Geoportal Berlin / <Datensatz>“ (Quellenliste im Paket).
QUELLEN = {
    "alkis": {"dienst": "alkis_gebaeude", "typ": "alkis_gebaeude:gebaeude", "sort": "uuid", "geom": True, "alter": 28,
              "titel": "ALKIS Berlin – Gebäude", "lizenz": "dl-de/zero-2.0"},
    "solar": {"dienst": "ua_solarpotenzial_solarrechner", "typ": "ua_solarpotenzial_solarrechner:c_gebaeude", "sort": "id",
              "geom": False, "alter": 28, "titel": "Solarpotenzialanalyse Berlin – Gebäude (Umweltatlas)",
              "lizenz": "dl-de/zero-2.0",
              "eigenschaften": "id,gebaeudefunktion,gebaeudefunktion_schluessel,lage,hausnummer,bauweise,bauweise_schluessel,"
                               "ist_denkmal,denkmaltyp,gebaeudebezeichnung,anzahl_untergeschosse,anzahl_obergeschosse,"
                               "ist_hochhaus,gebaeudepunkt_lon,gebaeudepunkt_lat"},
    "hoehen": {"dienst": "ua_gebaeudehoehen", "typ": "ua_gebaeudehoehen:gebaeudehoehen", "sort": "gisid", "geom": False,
               "alter": 28, "titel": "Gebäudehöhen Berlin 2022 (Umweltatlas)", "lizenz": "dl-de/zero-2.0",
               "eigenschaften": "gisid,gml_id,hoehe,geschosse,dachart,dachart_txt,funktion_txt,grundrissaktualitaet,"
                                "quelledachhoehe_txt"},
    "denkmale": {"dienst": "denkmale", "typ": "denkmale:denkmale", "sort": "gisid", "geom": True, "alter": 28,
                 "titel": "Denkmale Berlin (Kennzeichen und Link)", "lizenz": "dl-de/zero-2.0"},
    "schulen": {"dienst": "schulen", "typ": "schulen:schulen", "sort": "bsn", "geom": True, "alter": 7,
                "titel": "Schulen Berlin", "lizenz": "dl-de/zero-2.0"},
    "kitas": {"dienst": "kita", "typ": "kita:kita", "sort": "e_nr", "geom": True, "alter": 7,
              "titel": "Kindertagesstätten Berlin", "lizenz": "dl-de/zero-2.0"},
    "krankenhaus_plan": {"dienst": "krankenhaeuser", "typ": "krankenhaeuser:plankrankenhaeuser", "sort": "gisid",
                         "geom": True, "alter": 7, "titel": "Plankrankenhäuser Berlin", "lizenz": "dl-de/zero-2.0"},
    "krankenhaus_weitere": {"dienst": "krankenhaeuser", "typ": "krankenhaeuser:weitere_krankenhaeuser", "sort": "gisid",
                            "geom": True, "alter": 7, "titel": "Weitere Krankenhäuser Berlin", "lizenz": "dl-de/zero-2.0"},
    "pflege_voll": {"dienst": "pflegeeinrichtungen", "typ": "pflegeeinrichtungen:a_pflegeeinrichtungen_voll",
                    "sort": "ik_nummer", "geom": True, "alter": 7, "titel": "Pflegeeinrichtungen Berlin – vollstationär",
                    "lizenz": "dl-de/zero-2.0"},
    "pflege_tages": {"dienst": "pflegeeinrichtungen", "typ": "pflegeeinrichtungen:b_pflegeeinrichtungen_tages",
                     "sort": "ik_nummer", "geom": True, "alter": 7, "titel": "Pflegeeinrichtungen Berlin – Tagespflege",
                     "lizenz": "dl-de/zero-2.0"},
    "pflege_kurz": {"dienst": "pflegeeinrichtungen", "typ": "pflegeeinrichtungen:c_pflegeeinrichtungen_kurz",
                    "sort": "ik_nummer", "geom": True, "alter": 7, "titel": "Pflegeeinrichtungen Berlin – Kurzzeitpflege",
                    "lizenz": "dl-de/zero-2.0"},
    "pflege_hospiz": {"dienst": "pflegeeinrichtungen", "typ": "pflegeeinrichtungen:e_pflegeeinrichtungen_hospiz",
                      "sort": "ik_nummer", "geom": True, "alter": 7, "titel": "Pflegeeinrichtungen Berlin – Hospize",
                      "lizenz": "dl-de/zero-2.0"},
    "unterkuenfte": {"dienst": "gefluechtetenunterkuenfte", "typ": "gefluechtetenunterkuenfte:gefluechtetenunterkuenfte",
                     "sort": "id", "geom": True, "alter": 7, "titel": "Unterkünfte für Geflüchtete Berlin (LAF)",
                     "lizenz": "dl-de/zero-2.0"},
    "feuerwehr": {"dienst": "feuerwehr", "typ": "feuerwehr:a_feuerwehr_standorte", "sort": "wach_nr", "geom": True,
                  "alter": 7, "titel": "Feuerwehr Berlin – Standorte", "lizenz": "dl-de/zero-2.0"},
    "apotheken": {"dienst": "apotheken", "typ": "apotheken:apotheken", "sort": "gc_id", "geom": True, "alter": 7,
                  "titel": "Apotheken Berlin", "lizenz": "dl-de/zero-2.0"},
    "bimschg": {"dienst": "bimschg", "typ": "bimschg:bimschg", "sort": "an_local_id", "geom": True, "alter": 7,
                "titel": "Anlagen nach BImSchG Berlin", "lizenz": "dl-de/zero-2.0"},
    "adressen": {"dienst": "adressen_berlin", "typ": "adressen_berlin:adressen_berlin", "sort": "adressid", "geom": True,
                 "alter": 28, "titel": "Adressen Berlin (Hauskoordinaten)", "lizenz": "dl-de/zero-2.0",
                 "eigenschaften": "adressid,hnr,hnr_zusatz,str_name,plz,ort_name,qualitaet,hko_id"},
    "pv_oeh": {"dienst": "ua_solaranlagen_pv", "typ": "ua_solaranlagen_pv:c_sp08_09_1pvstand_oeh", "sort": "importid",
               "geom": True, "alter": 28, "titel": "Photovoltaik Berlin – Anlagen der öffentlichen Hand",
               "lizenz": "dl-de/zero-2.0",
               # anlagenbetreiber (Firmen- und stellenweise Personennamen) wird gar nicht erst abgerufen
               "eigenschaften": "importid,plz,strasse_flur_lang,inst_leistung,inbetriebnahme,name_liegenschaft,"
                                "nutzung_liegenschaft,institution,hauptausrichtung,anzahl_der_module,betriebsstatus"},
    "pv_gross": {"dienst": "ua_solaranlagen_pv", "typ": "ua_solaranlagen_pv:a_sp08_09_1pvstandgr30kw", "sort": "importid",
                 "geom": True, "alter": 28, "titel": "Photovoltaik Berlin – Anlagen ab 30 kW", "lizenz": "dl-de/zero-2.0",
                 "eigenschaften": "importid,plz,bezirk,strasse_flur_lang,inst_leistung,enh_anzahlmodule,"
                                  "enh_hauptausrichtung,enh_nutzungsbereich,jahr_inbetriebnahme"},
}

# Zensus 2022, Gitterzellen 100 m (Statistisches Bundesamt): Deutschland-ZIP je Merkmal (10 km, 1 km, 100 m), Berlin wird
# beim Lesen gefiltert. Lizenz laut Datensatzbeschreibung: Datenlizenz Deutschland – Namensnennung – 2.0 (dl-de/by-2-0),
# Quellenvermerk „© Statistische Ämter des Bundes und der Länder, <Jahr>“. Die Statistik ist mit der Cell-Key-Methode
# verändert („–“ = genau null oder auf null geändert), Zellen ohne Wohnungen fehlen.
ZENSUS_URL = "https://www.destatis.de/static/DE/zensus/gitterdaten/"
ZENSUS = {
    "einwohner": {"zip": "Zensus2022_Bevoelkerungszahl.zip", "csv": "Zensus2022_Bevoelkerungszahl_100m-Gitter.csv",
                  "jahr": "2024", "titel": "Zensus 2022 – Bevölkerungszahl in Gitterzellen"},
    "baujahr": {"zip": "Gebaeude_nach_Baujahresklassen_in_Gitterzellen.zip", "csv": "Zensus2022_Baujahresklassen_100m-Gitter.csv",
                "jahr": "2025", "titel": "Zensus 2022 – Gebäude nach Baujahresklassen in Gitterzellen"},
    "heizung": {"zip": "Gebaeude_mit_Wohnraum_nach_ueberwiegender_Heizungsart.zip",
                "csv": "Gebaeude_mit_Wohnraum_nach_ueberwiegender_Heizungsart/Zensus2022_Gebaeude_nach_ueberwiegender_Heizungsart_100m-Gitter.csv",
                "jahr": "2024", "titel": "Zensus 2022 – Gebäude mit Wohnraum nach überwiegender Heizungsart in Gitterzellen"},
}
ZENSUS_ALTER_TAGE = 365


def _abruf(url, versuche=5, zeit=180):
    letzter = None
    for versuch in range(versuche):
        try:
            anfrage = urllib.request.Request(url, headers={"User-Agent": KENNUNG})
            with urllib.request.urlopen(anfrage, timeout=zeit) as antwort:
                return antwort.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as fehler:
            letzter = fehler
            if isinstance(fehler, urllib.error.HTTPError) and fehler.code in (400, 403, 404):
                break
            time.sleep(5 * (versuch + 1))
    raise RuntimeError(f"Abruf gescheitert: {url[:200]} ({letzter})")


def url_seite(q, start, anzahl=SEITE):
    parameter = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": q["typ"],
                 "outputFormat": "application/json", "srsName": "EPSG:4326", "count": anzahl, "startIndex": start}
    if q.get("sort"):
        parameter["sortBy"] = q["sort"]
    if q.get("eigenschaften"):
        # Geometrie nur mit angeben, wenn gewünscht (sonst liefert GeoServer sie nicht mit)
        parameter["propertyName"] = q["eigenschaften"] + (",geom" if q["geom"] else "")
    return WFS + q["dienst"] + "?" + urllib.parse.urlencode(parameter)


def frisch(ordner, name, alter_tage):
    marke = ordner / name / "fertig.json"
    if not marke.is_file():
        return False
    try:
        stand = json.loads(marke.read_text(encoding="utf-8"))["abgerufen_epoch"]
    except (ValueError, KeyError, OSError):
        return False
    return time.time() - stand < alter_tage * 86400


def holen(ordner, name, erzwingen=False, log=print):
    """Holt eine WFS-Quelle in ordner/name/ (Seiten 00000.json.gz …) – fertig.json trägt Zahl, Stand, Lizenz."""
    q = QUELLEN[name]
    ziel = Path(ordner) / name
    if not erzwingen and frisch(Path(ordner), name, q["alter"]):
        return json.loads((ziel / "fertig.json").read_text(encoding="utf-8"))
    if ziel.exists():
        for alt in ziel.glob("*"):
            alt.unlink()
    ziel.mkdir(parents=True, exist_ok=True)
    anfang = time.time()
    start, gesamt, anzahl = 0, None, 0
    while gesamt is None or start < gesamt:
        daten = json.loads(_abruf(url_seite(q, start)))
        if gesamt is None:
            gesamt = daten.get("numberMatched") or daten.get("totalFeatures") or len(daten["features"])
        if not daten["features"]:
            break
        (ziel / f"{start:08d}.json.gz").write_bytes(gzip.compress(json.dumps(daten["features"], ensure_ascii=False,
                                                                          separators=(",", ":")).encode(), 6))
        anzahl += len(daten["features"])
        start += SEITE
        log(f"  {name}: {anzahl}/{gesamt}")
        time.sleep(PAUSE_S)
    if anzahl < gesamt:
        raise RuntimeError(f"{name}: nur {anzahl} von {gesamt} Objekten erhalten")
    info = {"name": name, "titel": q["titel"], "dienst": WFS + q["dienst"], "typ": q["typ"], "lizenz": q["lizenz"],
            "anzahl": anzahl, "abgerufen": time.strftime("%Y-%m-%d"), "abgerufen_epoch": time.time(),
            "dauer_s": round(time.time() - anfang)}
    (ziel / "fertig.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info


def zensus_holen(ordner, erzwingen=False, log=print):
    """Lädt die drei Zensus-ZIPs nach ordner/zensus/ (nur, wenn sie fehlen oder älter als ein Jahr sind)."""
    ziel = Path(ordner) / "zensus"
    ziel.mkdir(parents=True, exist_ok=True)
    stand = {}
    for name, z in ZENSUS.items():
        datei = ziel / z["zip"]
        if erzwingen or not datei.is_file() or time.time() - datei.stat().st_mtime > ZENSUS_ALTER_TAGE * 86400:
            log(f"  Zensus {name}: lade {z['zip']}")
            datei.write_bytes(_abruf(ZENSUS_URL + z["zip"], zeit=600))
            time.sleep(PAUSE_S)
        stand[name] = {"datei": z["zip"], "abgerufen": time.strftime("%Y-%m-%d", time.localtime(datei.stat().st_mtime)),
                       "jahr": z["jahr"], "titel": z["titel"], "lizenz": "dl-de/by-2-0"}
    return stand


def zensus_zeilen(ordner, name):
    """Zeilen (Listen von Texten ohne Kopf) der 100-m-CSV eines Zensus-Merkmals; Kopfzeile als erstes Element."""
    import io
    import zipfile
    z = ZENSUS[name]
    with zipfile.ZipFile(Path(ordner) / "zensus" / z["zip"]) as zf, zf.open(z["csv"]) as roh:
        for zeile in io.TextIOWrapper(roh, encoding="utf-8"):
            yield zeile.rstrip("\r\n").split(";")


def lesen(ordner, name):
    """Alle Objekte (GeoJSON-Features) einer geholten Quelle, Seite für Seite."""
    for seite in sorted((Path(ordner) / name).glob("*.json.gz")):
        yield from json.loads(gzip.decompress(seite.read_bytes()))


def stand(ordner, name):
    marke = Path(ordner) / name / "fertig.json"
    return json.loads(marke.read_text(encoding="utf-8")) if marke.is_file() else None


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    ordner = Path(sys.argv[1])
    namen = sys.argv[2:] or list(QUELLEN)
    for name in namen:
        info = holen(ordner, name)
        print(f"{name}: {info['anzahl']} Objekte, Stand {info['abgerufen']}")


if __name__ == "__main__":
    main()
