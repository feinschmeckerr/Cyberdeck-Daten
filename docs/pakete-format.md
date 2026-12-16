# Format der Pakete (pakete.json und Dateien)

Die App liest `releases/latest/download/pakete.json`. Fassung des Verzeichnisses: `version` 1 – Neues kommt nur als
zusätzliche Felder bzw. Einträge hinzu, ältere Apps übergehen sie. Zusatzpakete (`lod2-berlin`, `lod2-brandenburg`)
stehen in `laender` mit `art`, `fuer`, `optional` und `lizenz`; sie werden nur auf Wunsch geladen.

## pakete.json

```jsonc
{
 "version": 1,                       // unverändert
 "tag": "daten-2026-11-15-8",
 "erzeugt": "2026-11-15T03:12:00Z",
 "basis": "https://github.com/feinschmeckerr/Cyberdeck-Daten/releases/download/daten-2026-11-15-8/",
 "lizenz": "… © OpenStreetMap … ; 3D-Dächer Berlin … dl-de/zero-2.0 …; 3D-Dächer Brandenburg: © GeoBasis-DE/LGB, dl-de/by-2.0 …",
 "arten": {                          // NEU: was es an Inhalten gibt (Katalog, für neue Apps)
   "gebaeude":  {"name": "3D-Gebäude", "fassung": 4, "inhalt": "Feature-ID (OSM-Kennung*4+Art) und Felder h, m, s, l, u, r, b, rs; eltern, bp, ml, xl, ly bei Gebäudeteilen"},
   "merkmale":  {"name": "Merkmale", "fassung": 2, "inhalt": "Bahnhöfe: level & Co. an Aufzügen und Bahnsteigen, Rolltreppen, …"},
   "geschosse": {"name": "Geschosse (OSM)"},
   "eingaenge": {"name": "Eingänge", "fassung": 2, "inhalt": "zusätzlich ebene, strasse, hausnummer, plz, ort, einheit, breite_m, hoehe_m"},
   "objekt":    {"name": "Objektakte", "fassung": 1, "inhalt": "Einspeisung, Feuermelder, …"},
   "strassenraum": {"name": "Straßenraum", "fassung": 1, "inhalt": "Übergänge (Zebra, Ampel) und Verkehrsinseln, Zoom 16–17", "nur": ["berlin"]},
   "strassenrand": {"name": "Straßenrand", "fassung": 1, "inhalt": "Halte- und Parkverbote, Ladezonen je Straßenseite …, Zoom 16"},
   "baeume":    {"name": "Bäume", "fassung": 1, "inhalt": "Einzelbäume und Baumreihen mit Krone und Laubart, Zoom 15–16"},
   "lod2":      {"name": "3D-Dächer (LoD2)", "fassung": 2, "inhalt": "Höfe richtig zerlegt", "optional": true, "nur": ["berlin", "brandenburg"]},
   "suchindex": {...}, "suchwoerter": {...}, "strassennetz": {...}, "grenzen": {...},
   "oepnv": {...}, "welt": {...}, "welt-osm": {...}
 },
 "laender": [ <Manifest>, … ]        // Länder, welt, weltosm, oepnv wie bisher + NEU lod2-berlin, lod2-brandenburg
}
```

Manifest (wie bisher) + optionale neue Felder:

```jsonc
{
 "land": "bremen",                 // bzw. "lod2-berlin"
 "stand": "2026-11-15",
 "groesse": 123, "gz_groesse": 45,
 "dateien": [
  {"pfad": "gebaeude.mbtiles", "groesse": 7524352, "sha256": "…", "gz_groesse": 7012345, "gz_sha256": "…",
   "name": "bremen--gebaeude.mbtiles.gz",
   "art": "gebaeude",              // NEU: erster Pfadteil ohne Endung
   "fassung": 2},                  // NEU, nur wenn die Datei sie nennt (SQLite info.fassung / MBTiles metadata.fassung)
  …
 ],
 // NEU nur bei Zusatzpaketen:
 "art": "lod2", "fuer": "berlin", "optional": true,
 "lizenz": "Senatsverwaltung für Stadtentwicklung, Bauen und Wohnen Berlin: 3D-Gebäudemodelle LoD2, dl-de/zero-2.0 …"
}
```

## Dateien

### gebaeude.mbtiles (Fassung 4; metadata `fassung`=4, `kennung`, `eltern`, `teile_mit_bp` …)
Ebene `gebaeude`, Zoom 14 und 15, wie bisher `h` (Höhe m), `m` (Unterkante), `s`=1 geschätzt, (`f t d a g q` nur mit LoD2 am Pi).
Neu, nur wenn in OSM eingetragen: `l` building:levels, `u` building:levels:underground, `r` roof:levels (Zahl; ganze
Zahlen als int), `b` building=* ohne „yes“ (kurzer Text, nur [a-z0-9_:;.-]), `rs` roof:shape.
**Feature-ID** (MVT-Feld 1): `osm_id*4 + art`, Bit 0 = Relation (sonst Weg), Bit 1 = Gebäudeteil (building:part).
Zurück: `osm = id >> 2`, `relation = id & 1`, `teil = (id >> 1) & 1`. Eindeutig je Kachel und in Z14/Z15 gleich;
< 2^53 (sicher als Double in Ausdrücken). Ein Gebäude an der Landesgrenze kann in zwei Länderpaketen dieselbe ID haben
(je Kachel liefert die App nur eine Datei – unkritisch).
**Fassung 3 – `eltern`** (G-036, nur bei Gebäudeteilen, Bit 1 der Feature-ID gesetzt): ganze Zahl (MVT uint_value) =
Feature-ID des Hauptgebäudes (`osm_id*4 + art`, Bit 1 = 0) – das kleinste Gebäude (building=*, kein Teil), in dem der
Mittelpunkt des Teils liegt (nicht im Hof); gesucht in der Kachel des Teils, sonst in den acht Nachbarkacheln. Fehlt,
wenn kein Gebäude den Teil umschließt. Alle Teile eines Hauses haben denselben Wert; der Umriss des Hauptgebäudes ist
meist nicht in der Kachel (die Teile ersetzen ihn) – steht er doch darin, ist seine Feature-ID gleich `eltern`. In Z14
und Z15 gleich. Ältere Apps übergehen das Feld. metadata `teile_mit_eltern` = Anzahl der Teile mit `eltern`.

**Fassung 4 – Gebäudeteile genauer** (P9 3.3, `werkzeuge/gebaeudeteile.py` nach dem Erzeuger): an Gebäudeteilen (Bit 1
der Feature-ID) zusätzlich, nur wenn in OSM eingetragen: `bp` building:part=* ohne „yes“ (roof, platform, tower …; kurzer
Text, nur [a-z0-9_:;.-]), `ml`/`xl` min_level/max_level (Etagen-Nummern wie `level`; fehlen beide, ersatzweise kleinste
und größte Etage aus `level` des Teils; ganze Zahlen als uint bzw. – negativ – als sint, sonst double), `ly` layer
(ganze Zahl −10 … 10). `rs` (roof:shape) tragen Teile schon seit Fassung 2. Alle bisherigen Felder, Geometrie und
Feature-ID bleiben gleich; ältere Apps übergehen die neuen Felder. metadata `teile_mit_bp`, `teile_mit_ebene`,
`teile_mit_layer` (Teile in den Kacheln), `teile` (Kurzbeschreibung), `json` nennt die neuen Felder. Das Werkzeug hebt
nur Fassung 3 auf 4 (eine ältere Datei bekommt die Felder, behält aber ihre Fassung).

### strassenraum.mbtiles (Fassung 1; metadata `fassung`=1, W90 Stufe B)
Optionale Datei im Länderpaket (`werkzeuge/strassenraum.py`, in `daten-lauf.sh` hinter `--strassenraum`, Standard aus), neben
`gebaeude.mbtiles`: wie diese in `kartendaten/details/<land>/`, vom Kern unter `/strassenraum/{z}/{x}/{y}.pbf` (Zoom 16 und 17,
TMS wie die anderen mbtiles, ohne `scheme`; MapLibre dehnt die 17er Kachel bis Zoom 22). Älteren Apps genügt das
Manifest: sie laden die Datei mit (rund 1–2 MB je Land) und übergehen sie, sie lesen nur bekannte Dateinamen.
Ebene `uebergaenge` (Linien quer über die Fahrbahn): `kind` = `zebra` (crossing:markings zebra/ladder oder crossing=zebra),
`ampel` (crossing=traffic_signals) oder `markiert` (sonstige Markierung); unmarkierte Übergänge fehlen. `syn`=1: aus einem
Punkt (highway=crossing auf einer Autostraße ohne Übergangsweg) errechnet – senkrecht zur Fahrbahn, so lang wie `width=`
bzw. die Klassenbreite der Straße im Stil (Autobahn/Hauptstraße 10 m, Sekundär 8,5, Neben 7,5, Wohn 6, Zufahrt 3,5);
ohne `syn`: der Weg footway=crossing wie in OSM. Ebene `inseln` (Flächen, Außenring im Uhrzeigersinn): `kind` = `insel`
(area:highway=traffic_island, traffic_calming=island, geschlossene Wege bis 5 000 m²). Nicht enthalten: Haltelinien,
Gleise (hat die Grundkarte), Relationen, Übergänge in Tunneln und auf Brücken. metadata: `uebergaenge`, `zebra`, `ampel`,
`markiert`, `errechnet`, `inseln`, `kacheln`, `z_*` (Zähler des Laufs), `json` (vector_layers).

Änderungen D1 (16.12.2026, alle additiv; ältere Apps übergehen Unbekanntes):
- `uebergaenge`: neue Art `querung` = `crossing=uncontrolled` ohne Markierungsangabe auf Fahrbahnen unter 8,5 m Bandbreite (Nebenstraßen);
  darüber bleibt es `markiert`. Ein Übergangsweg mit `crossing=unmarked` oder `crossing:markings=no` schlägt den Punkt. Ältere Apps
  filtern auf `ampel|markiert` und zeichnen `querung` nicht. Übergänge enden am gezeichneten Band (Zähler `z_uebergang_gekappt`,
  `z_uebergang_ohne_band`); metadata `querung` zählt sie.
- `markierungen` (Stufe C, `--markierungen`): `kind` = `fahrbahn` (Band, `b` m), `platz`, `leit`, `mitte`, `mitte-voll`, `rad`,
  `radstreifen`, `halt`, `pfeil`, `pfeil-flaeche`. Pfeile: Standard ist seit D1 die Flächenform nach RMS (`--pfeilform=rms`, metadata
  `pfeilform`): je Pfeil Flächen `pfeil-flaeche` und daneben die Strichform `pfeil` mit `fl`=1 (für ältere Apps; der neue Stil blendet
  Striche mit `fl` aus). `--pfeilform=linie` erzeugt nur Striche ohne `fl`. Maße: Länge 5,0 m belegt (DVR/DSGS-Leitfaden 2014, Anhang A2). Spitzenlänge 2,0 m, Spitzenbreite 0,5 m und Schaft 0,2 m sind
  **gemessen, ±0,1 m, nicht belegt** (D1b: 67 Pfeile im TrueDOP 2026). Die Zeichnung im Leitfaden (S. 31) nennt als Maßzahl nur die Länge;
  maßstäblich abgelesen ergibt sie Spitze 0,50 m × 1,96 m und Schaft 0,15 bis 0,27 m – passt zur Messung, ist aber keine Maßzahl (D1c).
  Abbiegewinkel und Form des Abbiegeasts sind geschätzt.
- Gabelungen (F275 neu; Regeln G1–G3 nach `docs/recherche/MARKIERUNG-REGELN.md` im Navoq-Repo): keine Kreuzungsfläche und kein Trichter;
  die ungeteilte Fahrbahn läuft durch, ab dem Teilungspunkt weiten sich zwei Einbahn-Äste stetig auf den echten Wegabstand (Bänder als
  `platz`-Flächen am Anfang, dann `fahrbahn`). **G1:** keine Linie endet am Gabelknoten – Leit- und Mittellinien der Straße und der Äste
  laufen bis zum Knoten, und die Mittellinie der Straße setzt sich zwischen den Ästen fort (auf der Mitte der Innenkanten), bis die
  dunkle Trennung beginnt (bleiben die Äste dicht beieinander, über die ganze Gabelung). **G2:** Art der Linie = die der Straße: bis 3
  Fahrstreifen eine Leitlinie (`mitte`), ab 4 Z 295 als Doppellinie (`mitte-voll`, Linienmitten ±0,12 m); ohne Fahrstreifenangabe keine
  Linie. **G3:** die dunkle Trennung (Nase) beginnt an der ersten OSM-Insel (`inseln`) auf der Mitte zwischen den Ästen (bis 60 m); bis dahin
  ist die Fläche Fahrbahn und die Mittellinie läuft. Ohne Insel beginnt sie dort, wo die Innenkanten 2 m auseinanderliegen. Zähler `z_gabel_*`
  nennen die Gründe, aus denen eine Gabel nicht erkannt wird (Insel am Knoten, Klasse/Name verschieden, Winkel, Äste zu kurz, kein Einbahnpaar),
  `z_gabel_ohne_trennung` und `z_gabel_insel_bestimmt_die_trennung`.
- Weitere Markierungsregeln nach `docs/recherche/MARKIERUNG-REGELN.md` (Navoq-Repo; Luftbildabgleich Berlin): **G4** Sperrflächen
  (`area:highway=prohibited`, Z 298): `markierungen` `kind` `sperr` (Fläche, Rand) und `sperr-strich` (Schrägstriche, 45° zur Fahrbahnachse,
  Abstand 1 m, mindestens 4); Leit-, Halte- und Pfeilmarkierungen laufen nicht darüber, die Mittellinie endet an ihr; Zähler `z_m_sperrflaechen`,
  `z_m_sperr_striche`. Ältere Apps kennen `sperr` nicht und zeichnen nichts. **G6** `lane_markings=no`: keine Leit- und Mittellinien (Zähler
  `z_m_linien_ohne_markierung`), `lane_markings=yes` ohne `lanes`: zwei Fahrstreifen. **G7** ohne `lanes` und `lane_markings` und mit `width` unter
  7 m keine geschätzte Mittellinie. **G8** liegt `railway=tram` auf mindestens der Hälfte der Achse (höchstens 1,5 m daneben), gibt es keine
  Mittellinie (`z_m_mitte_im_gleis`). **G9** Einmündung einer Nebenstraße (drei Arme, zwei gegenläufig; ohne Ampel, Übergang, Stoppschild,
  Haltelinie): die Mittellinie läuft durch, Z 295 (`mitte-voll`) wird über Breite der Nebenstraße plus 3 m je Seite zur Leitlinie (`mitte`).
  **G10** Radfahrstreifen: über die Einmündung auf der Seite des Radstreifens läuft der Breitstrich als `rad` mit `unterbr`=1 weiter (0,5 m Strich,
  0,5 m Lücke strichelt der Stil; `z_m_rad_unterbrochen_einmuendung`).
- F275-Reste (Luftbildabgleich, 16.12.): **lanes gegen width** – verlangt `lanes` × 2,75 m mehr als `width` + 1 m hergibt, gilt `lanes` als unsicher, es
  zählt, was die Breite hergibt (mindestens ein Streifen je Richtung); Zähler `z_m_lanes_unplausibel`. Ohne `width` keine Aussage. **Gabel-Mittellinie**
  ist wie die der Straße eine Linie (`mitte` bzw. `mitte-voll`; keine zwei Linien ±0,12 m mehr – der Stil zeichnet `mitte-voll` durchgezogen), beginnt
  am Ende der Straßen-Mittellinie (seitlicher Versatz, z. B. durch `placement`, wird über 15 m zurückgeführt; `z_m_gabel_mitte_angeschlossen`).
- Prüfung je Gabelung (F275): Jede erkannte Gabelung wird am fertigen Ergebnis geprüft (keine Längslinie schneidet eine andere, keine
  Mittellinie zwischen den Ästen in Kreuzungsfläche, auf Insel, an Übergang, Furt oder Haltelinie, keine dunkle Lücke und keine Naht in der
  Fläche zwischen den Ästen, keine Stufe über 0,5 m, keine Linie über 20° schräg zur Bandachse, keine Linie dicht an der Mittellinie oder mit
  Knick, kein Strichstummel abseits des Knotens). Es gibt keine Ausweichform: Eine Gabel, die eine Regel nicht besteht, bleibt wie sie ist
  und wird gemeldet: `z_m_gabel_geprueft`, `z_m_gabel_pruef_durchgefallen`, `z_m_gabel_pruef_<regel>` und `z_m_gabel_pruef_funde`
  („Knoten:Regel:Breitengrad:Längengrad“, kommagetrennt). Den D0-Trichter und die „ruhige“ Form gibt es nicht mehr. Fahrbahnstücke gleicher Breite und Klasse an einem Wegwechsel
  (kein Abzweig, Knick höchstens 25°) sind eine Linie (`z_m_fahrbahn_verbunden`): keine Stufe in der Außenkante. Der Rand auf Brücken
  bleibt und trägt `bruecke`=1 (der Straßenraum zeichnet dort kein Band).

### strassenrand.mbtiles (Fassung 1; metadata `fassung`=1, W12 „Verkehrszeichen“)
Datei in jedem Länderpaket (`werkzeuge/strassenrand.py`, in `daten-lauf.sh` immer; Berlin ~1,8 MB, ~12 s), wie
`gebaeude.mbtiles` in `kartendaten/details/<land>/`, vom Kern unter `/strassenrand/{z}/{x}/{y}.pbf` (nur Zoom 16, TMS;
MapLibre dehnt die Kachel bis Zoom 22). Ältere Apps laden sie mit und übergehen sie.
Ebene `rand` (Linien am Bordstein, um die halbe Fahrbahnbreite plus 0,6 m zur Seite versetzt, vor Kreuzungen gekürzt):
`kind` = `halten` (no_stopping, Zeichen 283), `parken` (no_parking, 286), `laden` (loading_only, Ladezone); `zeit`=1 und
`z` (opening_hours, „Mo-Fr 07:00-17:00“): gilt nur zu diesen Zeiten; `sonst` (Art zu den übrigen Zeiten), `mehr`
(„kind@zeiten|…“), `grund` (restriction:reason), `frei` (ausgenommene Fahrzeuge, deutsch), `seite` (links/rechts in
Wegrichtung), `name`, `osm` (Weg-Kennung). Ebene `zeichen` (Punkte): `z` Nummer der StVO (283, 286, 290.1, 290.2, 206,
205, 350, 220, 267, 250, 260, 237, 239, 240, 241, 244.1, 325.1, 314, 315), `zs` Lage/Zusatzzeichen, `herkunft` schild,
stopp, vorfahrt, zebra (Stopp, Vorfahrt, Zebra am rechten Fahrbahnrand in Fahrtrichtung). Nicht enthalten:
Bewohnerparken, Gebühren, Parkdauer, Wege in Tunneln. metadata: `rand`, `halten`, `parken`, `laden`, `zeichen`,
`kacheln`, `z_*`, `json` (vector_layers).

### baeume.mbtiles (Fassung 1; metadata `fassung`=1, W58)
Datei in jedem Länderpaket (`werkzeuge/baeume.py`, in `daten-lauf.sh` immer; Berlin ~4 MB, ~6 s), Kern
`/baeume/{z}/{x}/{y}.pbf` (Zoom 15 und 16, TMS). Ebene `baeume` (Punkte): `k` Kronendurchmesser in dm (diameter_crown,
sonst aus height oder circumference geschätzt; fehlt: App nimmt 6 m), `laub`=`n` Nadelbaum, `reihe`=1 aus einer
Baumreihe (natural=tree_row, alle 9 m, nicht neben einem eingetragenen Baum), `v` 0–2 Kronenton. Zoom 15 ist ausgedünnt.
metadata: `baeume`, `kacheln`, `z_*`, `json`.

### merkmale.sqlite (Fassung 2; info `fassung`=2 – vorher ohne)
Wie bisher (Tabelle `merkmale` mit `typ`, `name`, `breite`, `laenge`, `osm_typ`, `osm_id`, Zellen, `tags` als JSON,
`form`). Seit Fassung 2 ergänzt `werkzeuge/bahnhof.py` nach dem Erzeuger die Angaben für Bahnhöfe (P9 3.1; Tag-Namen
genau wie in OSM, nur wenn eingetragen):
- `highway=elevator`: dazu `level`, `repeat_on`, `level:ref`, `wheelchair:description`, `door`, `width`, `capacity`.
- `railway=platform`: dazu `level`, `layer`, `ref`, `railway:track_ref`, `local_ref`, `height`, `tactile_paving`, `covered`.
- neu `public_transport=platform` (Punkt): Steige, die nicht schon als `railway=platform` oder `highway=bus_stop` im
  Index stehen (Bus- und Trambahnsteige als Linie/Fläche), mit denselben Angaben und den Grundangaben (name, wheelchair,
  route_ref, bus, tram, highway …).
- Rolltreppen: die Stützpunkte von `highway=steps` (Form `linie`) mit `conveying` tragen `conveying`, `level`, `incline`
  (Abfrage der App: `typ = 'highway=steps' AND tags LIKE '%conveying%'`).
- neu `railway=subway_entrance`, `railway=train_station_entrance` (Punkt): `level`, `wheelchair`, `ref`, `name` u. a.
- neu `public_transport=station` (Punkt): Stationen, die nicht schon als `railway=station`/`halt` im Index stehen.
- Ein Objekt mit einer Zeile gleichwertiger Art (Aufzug, der zugleich U-Bahn-Zugang ist) bekommt keine zweite Zeile –
  die Angaben kommen an die vorhandene. Tabellen `typen`/`formen` sind neu gezählt; info `bahnhof` = JSON mit `anzahl`
  und `mit_level` je Art (Rolltreppen je OSM-Weg), `bahnhof_quelle`.

### objekt.sqlite (Fassung 1; info `fassung`=1)
```
objekt(id INTEGER PRIMARY KEY, art TEXT, breite REAL, laenge REAL, zelle INTEGER, name TEXT, ref TEXT, ebene TEXT,
       hoehe_max REAL, breite_max REAL, zugang TEXT, dach INTEGER, details TEXT, form TEXT, west REAL, sued REAL, ost REAL, nord REAL)
objekt_zelle(zelle INTEGER, id INTEGER)          -- INDEX auf zelle; alle Zellen, die der Rahmen berührt (≤ 64)
arten(art TEXT PRIMARY KEY, name TEXT)
info(schluessel TEXT PRIMARY KEY, wert TEXT)       -- erzeugt, quellen, zelle_grad (0.005), fassung, lizenz, anzahl_<art>
```
- `id` = OSM-Kennung*4 + Typ (0 Knoten, 1 Weg). `zelle` = `Int(breite/0.005)*100000 + Int(laenge/0.005)` (wie eingaenge).
- Arten: `einspeisung` (emergency=fire_service_inlet), `feuermelder`, `rettungspunkt` (emergency=access_point, `ref`!),
  `sammelplatz`, `zufahrt` (service=emergency_access / emergency=designated, Linie), `durchfahrt` (tunnel=building_passage,
  Linie, `hoehe_max`/`breite_max` aus maxheight/maxwidth in m), `tiefgarage`, `parkhaus` (amenity=parking + parking=…),
  `einfahrt` (entrance=garage, amenity=parking_entrance), `pv` (power=generator + generator:source=solar; `dach` 1/0/NULL).
- `form`: JSON `[[lon,lat],…]` (6 Stellen, ~1 m vereinfacht) nur bei Wegen von durchfahrt/zufahrt/tiefgarage/parkhaus/sammelplatz.
- `details`: JSON mit kurzen OSM-Werten je Art (z. B. `fire_service_inlet`, `couplings`, `capacity`, `access`, `highway`).
- Abfrage am Umriss: Zellen des Rahmens (mit Rand) → `SELECT o.* FROM objekt_zelle z JOIN objekt o ON o.id=z.id WHERE z.zelle IN (…)`
  (bei mehreren Zellen DISTINCT), dann Punkt im Umriss / nah an der Kante (wie Eingänge) bzw. Linie schneidet Umriss.
- Bewusst NICHT: Schlüsseldepots (emergency=key_depot), Feuerwehrpläne, Personen.

### eingaenge.sqlite (Fassung 2)
Bisher: `id, breite, laenge, art, name, ref, rollstuhl, tuer, zugang, zelle`. Neu hinten: `ebene` (level, Text wie OSM),
`strasse`, `hausnummer`, `plz`, `ort`, `einheit` (addr:*), `breite_m` (width in m), `hoehe_m` (maxheight/height in m, Tore).
`tuer` = door (schon bisher). `ref` bleibt „ref oder Hausnummer“.

### geschosse.sqlite (unverändert, neu im Länderpaket)
`geschosse(id, breite, laenge, geschosse, dach, unter, art, baujahr, zelle)` – wie am Pi.

### lod2.sqlite (Zusatzpaket lod2-<land>, Fassung 2; Blob-Format 1)
```
dach(tx INTEGER, ty INTEGER, daten BLOB, PRIMARY KEY (tx, ty)) WITHOUT ROWID   -- Zoom 15, XYZ (y von Norden)
info(schluessel, wert)   -- land, lizenz, quelle, fassung, format_fassung, zoom (15), extent (4096), gebaeude, dreiecke,
                         -- kacheln, zip_fehler, erzeugt, format
```
`fassung` (info, im Manifest je Datei) ist die Fassung des Inhalts: 1 = erste Pakete (Dächer mit zwei und mehr Höfen
falsch zerlegt), 2 = Höfe richtig zerlegt (G-037). Das Blob-Format (`format_fassung`, Byte nach „LD2“) bleibt 1 – die App
darf die Manifest-Fassung nicht mit dem Blob-Format vergleichen (ein Format > 1 lehnt sie ab).
`daten` = gzip von: `"LD2"`, Format (1 Byte, 1), Anzahl Gebäude (uint32), dann je Gebäude(teil):
`boden` uint16 (dm ü. NHN), `dachform` uint16 (roofType, ALKIS: 1000 Flach, 2100 Pult, 3100 Sattel, 3200 Walm, …; 0 unbekannt),
`n_punkte` uint16, `n_dreiecke` uint16, Punkte `n × (x int16, y int16, z uint16)` – x/y in Kachelpixeln (Extent 4096,
Ursprung oben links, darf über die Kachel hinaus), z in dm über `boden`; Dreiecke `n × 3` Indizes (uint8 wenn
n_punkte ≤ 255, sonst uint16), Umlauf beliebig (doppelseitig zeichnen). Little-endian. Gebäude gehören zur Kachel ihres
Mittelpunkts (wie gebaeude.mbtiles) – für ein gewähltes OSM-Gebäude die Kachel und ihre Nachbarn lesen und die Dächer
nehmen, deren Mittelpunkt im OSM-Umriss liegt. Nur Dachflächen; Wände = Umriss bis Traufe (tiefster Dachpunkt).
Höhe ü. Grund für MapLibre: z/10 (+ evtl. Differenz boden ↔ OSM-Boden ignorieren).
