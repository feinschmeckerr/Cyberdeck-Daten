"""Vergleichstafel: je Ort eine Zeile Luftbild | Stände unserer Karte, darunter eine Unterschrift (mehrzeilig).
Als Modul: vergleich.tafel(zeilen, aus_png, titel, PX) mit zeile = {'zellen': [(ordner|'bild:'+jpg, lat, lon, halb, kopf), …], 'unten': [Zeilen]}.
Schreibt aus_png (höchstens 2000 px breit) und aus_png mit -1600 (1600 px breit)."""
import os, subprocess, html
import tafel

ZEILE_TEXT = 19


def tafel_vergleich(zeilen, aus_png, titel='', PX=560):
    spalten = max(len(z['zellen']) for z in zeilen)
    kopf = 40 if titel else 0
    br = spalten * (PX + 6)
    hoehen = [PX + 28 + 10 + ZEILE_TEXT * len(z.get('unten', [])) + 14 for z in zeilen]
    ho = kopf + sum(hoehen)
    N = max(br, ho)
    teile = [f'<rect width="{N}" height="{N}" fill="#0C0E11"/>', f'<g transform="translate({(N-br)/2},{(N-ho)/2})">']
    if titel:
        teile.append(f'<text x="8" y="26" fill="#fff" font-family="Helvetica" font-size="20">{html.escape(titel)}</text>')
    y0 = kopf
    for z, h in zip(zeilen, hoehen):
        for i, (D, lat, lon, halb, text) in enumerate(z['zellen']):
            x0 = i * (PX + 6)
            teile.append(f'<text x="{x0+6}" y="{y0+19}" fill="#cfd6df" font-family="Helvetica" font-size="16">{html.escape(text)}</text>')
            teile.append(f'<g transform="translate({x0},{y0+26})"><svg width="{PX}" height="{PX}" viewBox="0 0 {PX} {PX}">'
                         f'{tafel.szene(D, lat, lon, halb, PX)}</svg></g>')
        for j, t in enumerate(z.get('unten', [])):
            farbe = '#FFD60A' if t.startswith(('falsch', 'Bewertung: falsch')) else '#e6ebf1'
            teile.append(f'<text x="8" y="{y0 + PX + 26 + 22 + j * ZEILE_TEXT}" fill="{farbe}" font-family="Helvetica" font-size="15">{html.escape(t)}</text>')
        y0 += h
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{N}" height="{N}" viewBox="0 0 {N} {N}">' + ''.join(teile) + '</g></svg>'
    pfad_svg = aus_png[:-4] + '.svg'
    open(pfad_svg, 'w').write(svg)
    ordner = os.path.dirname(os.path.abspath(aus_png))
    subprocess.run(['qlmanage', '-t', '-s', str(N), '-o', ordner, pfad_svg], capture_output=True)
    os.replace(pfad_svg + '.png', aus_png)
    subprocess.run(['sips', '--cropToHeightWidth', str(ho), str(br), aus_png], capture_output=True)
    if br > 2000:
        subprocess.run(['sips', '--resampleWidth', '2000', aus_png], capture_output=True)
    klein = aus_png[:-4] + '-1600.png'
    subprocess.run(['sips', '--resampleWidth', '1600', aus_png, '--out', klein], capture_output=True)
    os.remove(pfad_svg)
    return aus_png
