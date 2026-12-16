"""Luftbild und unsere Kartendarstellung nebeneinander – Begleiter für jede Markierungs-Tafel.

Aufruf (ohne venv, nur Python-Standardbibliothek, macOS: qlmanage/sips für SVG→PNG):
    python3 -I luftbild_vergleich.py <lat> <lon> <halb_m> <aus.png> <ordner>[=Beschriftung] [<ordner>[=Beschriftung] …]
        [--titel "Text"] [--px 500] [--unten "Zeile 1|Zeile 2"] [--ebene truedop_2026]

  lat, lon      Mitte (WGS84), z. B. der Gabelknoten
  halb_m        halbe Kantenlänge in Bodenmetern (32 → 64 m Ausschnitt; 32–150 sinnvoll)
  ordner        Ordner mit strassenraum.mbtiles (und optional strassenrand.mbtiles), z. B. ein Datenlauf;
                beliebig viele Spalten (heute | Vorschlag | …), Beschriftung nach "="
  --ebene       WMS-Ebene des Geoportals Berlin: truedop_2026 (Standard, lagetreu, 20 cm) oder
                dop_2025_fruehjahr:dop_2025 (Dienst:Ebene)
  --unten       Unterschrift unter der Zeile, Zeilen mit "|" getrennt ("echt: …|wir: …|richtig/falsch …")

Ergebnis: <aus.png> (Breite = Spalten × (px+6), höchstens 2000 px) und <aus>-1600.png.
Luftbild: Digitale TrueOrthophotos Berlin (Geoportal Berlin, gdi.berlin.de), Lizenz dl-de/zero-2.0 – nur Arbeitsbild,
nicht ins Repo. Ein Abruf je Ort und Größe; das Bild wird neben aus.png zwischengespeichert (…-luftbild.jpg).
Grundkarte (Gebäude): Umgebungsvariable NAVOQ_GRUNDKARTE = Pfad einer Shortbread-.mbtiles (ohne Angabe keine Gebäude).
Gilt nur in Berlin; außerhalb liefert der Dienst eine weiße Fläche.

Beispiel (Gabel B4, D0 gegen einen neuen Lauf):
    python3 -I luftbild_vergleich.py 52.5029147 13.3530365 32 /tmp/b4.png \
        <lauf-alt>="heute (D0)" <lauf-neu>="Vorschlag" --unten "echt: Leitlinie bis zur Sperrfläche|wir: …"
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import luftbild, vergleich


def main(a):
    if len(a) < 5 or '--hilfe' in a or '-h' in a:
        sys.exit(__doc__)
    opt = {}
    rest = []
    i = 0
    while i < len(a):
        if a[i].startswith('--'):
            opt[a[i][2:]] = a[i + 1]; i += 2
        else:
            rest.append(a[i]); i += 1
    lat, lon, halb, aus = float(rest[0]), float(rest[1]), float(rest[2]), os.path.abspath(rest[3])
    px = int(opt.get('px', 500))
    ebene = opt.get('ebene', 'truedop_2026')
    bild = aus[:-4] + f'-luftbild-{ebene.replace(":", "_")}.jpg'
    luftbild.holen(lat, lon, halb, max(640, px), bild, ebene)
    zellen = [('bild:' + bild, lat, lon, halb, f'Luftbild {ebene}')]
    for s in rest[4:]:
        ordner, _, text = s.partition('=')
        zellen.append((os.path.abspath(os.path.expanduser(ordner)), lat, lon, halb, text or os.path.basename(ordner)))
    unten = opt['unten'].split('|') if opt.get('unten') else []
    vergleich.tafel_vergleich([{'zellen': zellen, 'unten': unten}], aus, opt.get('titel', f'{lat:.6f}, {lon:.6f} · {2*halb:.0f} m'), PX=px)
    print(aus)


if __name__ == '__main__':
    main(sys.argv[1:])
