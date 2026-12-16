# Luftbild neben unserer Darstellung (Arbeitswerkzeug, nur Berlin)

Vergleichstafeln „Luftbild | Stand A | Stand B“ für Markierungen (F275, Regeln in `docs/recherche/MARKIERUNG-REGELN.md` im Navoq-Repo).
Aufruf und Optionen: `python3 -I werkzeuge/luftbild/luftbild_vergleich.py --hilfe`.

Luftbilder: Digitale farbige TrueOrthophotos Berlin 2026 (DOP20RGBI), Geoportal Berlin, Datenlizenz Deutschland – Zero – 2.0
(<https://www.govdata.de/dl-de/zero-2-0>), Abruf über den WMS `gdi.berlin.de/services/wms/truedop_2026`. Die Bilder kommen nie ins
Repo; abgerufen wird je Ort und Größe einmal (Zwischenspeicher neben der Ausgabedatei), nacheinander, mit eigener Kennung im User-Agent.
Außerhalb Berlins liefert der Dienst eine weiße Fläche.
