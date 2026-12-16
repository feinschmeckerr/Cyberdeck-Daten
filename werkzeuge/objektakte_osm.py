"""OSM-Teil der Objektakte (nur pyosmium, Lesen): Gebäudeumrisse mit der Feature-ID der App, Eingänge, U-Bahn-Zugänge,
Löschwasser, Einspeisungen, Feuerwehrzufahrten und Aufstellflächen.

Die Feature-ID eines Gebäudes ist dieselbe wie in gebaeude.mbtiles (Erzeuger gebaeude-erzeugen.py im App-Repo):
OSM-Kennung × 4 + 2 × (Gebäudeteil) + 1 × (Relation). Hier stehen nur Hauptgebäude (building=*, kein reiner Teil) – die App
löst Teile über das Feld „eltern“ auf.
"""

import re
import sys
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from objektakte_geo import abstand_linie_m, innenpunkt, rahmen

BAUTEN_KLEIN = {"garage", "garages", "shed", "carport", "roof", "hut", "cabin", "greenhouse", "service", "kiosk", "ruins",
                "construction", "container", "toilets", "bunker", "static_caravan", "allotment_house", "barn", "stable",
                "farm_auxiliary", "silo", "storage_tank", "transformer_tower", "pavilion", "gazebo", "bridge", "houseboat"}
_MASS = re.compile(r"^\s*~?\s*(\d+(?:[.,]\d+)?)\s*(m|cm)?\s*$", re.IGNORECASE)


def kennung(osm_id, relation, teil=False):
    """Feature-ID wie im Erzeuger der 3D-Gebäude."""
    return osm_id * 4 + (2 if teil else 0) + (1 if relation else 0)


def meter(text):
    """„3,5“, „3.5 m“, „250 cm“ → Meter (0 < m < 50) oder None; Fuß und Unsinn → None."""
    treffer = _MASS.match(text or "")
    if not treffer:
        return None
    wert = float(treffer.group(1).replace(",", "."))
    if (treffer.group(2) or "").lower() == "cm":
        wert /= 100
    return round(wert, 2) if 0 < wert < 50 else None


def packen(polygon):
    """Polygon (Liste von Ringen aus (lon, lat)) → Liste flacher array('d')."""
    return [array("d", [c for p in ring for c in p]) for ring in polygon]


def entpacken(gepackt):
    return [list(zip(r[0::2], r[1::2])) for r in gepackt]


def _kurz(text, n):
    return (text or "").strip()[:n] or None


def gebaeude_lesen(pfad):
    """→ [dict(id, osm, relation, bauart, polygone=[gepackt, …], west, sued, ost, nord, innen=(lon, lat))]."""
    import osmium

    ergebnis = []

    class Leser(osmium.SimpleHandler):
        def area(self, a):
            t = a.tags
            art, teil = t.get("building"), t.get("building:part")
            if not art or art == "no" or t.get("location") == "underground":
                return
            polygone = []
            for aussen in a.outer_rings():
                ringe = [[(n.lon, n.lat) for n in aussen]]
                ringe += [[(n.lon, n.lat) for n in innen] for innen in a.inner_rings(aussen)]
                if len(ringe[0]) >= 4:
                    polygone.append(ringe)
            if not polygone:
                return
            groesst = max(polygone, key=lambda p: len(p[0]))
            w, s, o, n = rahmen([p for pg in polygone for p in pg[0]])
            ergebnis.append({"id": kennung(a.orig_id(), not a.from_way()), "osm": a.orig_id(), "relation": not a.from_way(),
                             "bauart": art if art != "yes" else None, "polygone": [packen(p) for p in polygone],
                             "west": w, "sued": s, "ost": o, "nord": n, "innen": innenpunkt(groesst), "teil": bool(teil)})

    Leser().apply_file(str(pfad), locations=True, idx="flex_mem")
    return ergebnis


# Löschwasser und Zufahrten: emergency=*-Werte
HYDRANT = {"fire_hydrant": "hydrant"}
WASSER_SONST = {"fire_water_pond": "loeschteich", "suction_point": "saugstelle", "water_tank": "loeschbehaelter"}
EINSPEISUNG = "fire_service_inlet"
SPERREN = {"bollard", "gate", "lift_gate", "swing_gate", "chain", "block", "bump_gate", "sliding_gate"}


def umfeld_lesen(pfad):
    """OSM-Objekte für den Feuerwehrbezug und die Eingänge. Gibt ein dict zurück:

    hydranten   [dict(osm, art, lon, lat, tags)]   Hydranten, Löschteiche, Saugstellen, Löschwasserbehälter
    einspeisung [dict(osm, lon, lat, …)]
    aufstell    [dict(osm, lon, lat)]               emergency=ladder_site (Punkt oder Fläche, dann Schwerpunkt)
    zufahrten   [dict(osm, linie, hoehe_max, breite_max, …)]   service=emergency_access / emergency=designated / fire_lane
    sperren     [(lon, lat, art)]                   Poller, Tore, Schranken
    eingaenge   [dict(osm, lon, lat, tags)]         entrance=* und railway=subway_entrance/train_station_entrance
    """
    import osmium

    ergebnis = {"hydranten": [], "einspeisung": [], "aufstell": [], "zufahrten": [], "sperren": [], "eingaenge": []}
    # nur Schlüssel, die uns interessieren (schnell, locations=True hält trotzdem alle Knotenorte)
    filter_ = osmium.filter.KeyFilter("emergency", "entrance", "railway", "barrier", "highway", "service", "access")

    def tags(objekt):
        return {t.k: t.v for t in objekt.tags}

    class Leser(osmium.SimpleHandler):
        def node(self, n):
            if not n.location.valid():
                return
            t = tags(n)
            lon, lat = n.location.lon, n.location.lat
            em = t.get("emergency")
            if em in HYDRANT or em in WASSER_SONST:
                art = HYDRANT.get(em) or WASSER_SONST[em]
                ergebnis["hydranten"].append({"osm": n.id, "art": art, "lon": lon, "lat": lat, "tags": t})
            elif em == EINSPEISUNG:
                ergebnis["einspeisung"].append({"osm": n.id, "lon": lon, "lat": lat, "tags": t})
            elif em == "ladder_site":
                ergebnis["aufstell"].append({"osm": n.id, "lon": lon, "lat": lat, "tags": t})
            if t.get("barrier") in SPERREN:
                ergebnis["sperren"].append((lon, lat, t["barrier"]))
            if "entrance" in t or t.get("railway") in ("subway_entrance", "train_station_entrance"):
                ergebnis["eingaenge"].append({"osm": n.id, "lon": lon, "lat": lat, "tags": t})

        def way(self, w):
            t = tags(w)
            punkte = [(p.lon, p.lat) for p in w.nodes if p.location.valid()]
            if len(punkte) < 2:
                return
            if t.get("emergency") == "ladder_site":
                lon = sum(p[0] for p in punkte) / len(punkte)
                lat = sum(p[1] for p in punkte) / len(punkte)
                ergebnis["aufstell"].append({"osm": w.id, "lon": lon, "lat": lat, "tags": t})
                return
            # wie der Erzeuger der App (objekt.sqlite): service=emergency_access, emergency=designated; dazu fire_lane.
            # emergency=yes heißt nur „Rettungsfahrzeuge dürfen“ auf einer gewöhnlichen Straße – keine Zufahrt.
            zufahrt = ("highway" in t and (t.get("service") == "emergency_access" or t.get("emergency") == "designated"
                                           or t.get("highway") == "emergency_access"))
            if zufahrt or t.get("emergency") == "fire_lane":
                ergebnis["zufahrten"].append({"osm": w.id, "linie": punkte, "tags": t,
                                              "hoehe_max": meter(t.get("maxheight")), "breite_max": meter(t.get("maxwidth") or t.get("width"))})
            if t.get("barrier") in SPERREN and len(punkte) == 2:
                ergebnis["sperren"].append((punkte[0][0], punkte[0][1], t["barrier"]))

    Leser().apply_file(str(pfad), locations=True, filters=[filter_])
    return ergebnis


def sperre_an(linie, sperren, max_m=3.0):
    """Art der ersten Sperre (Poller, Tor, Schranke …) nahe der Linie oder None."""
    if not sperren:
        return None
    west, sued, ost, nord = rahmen(linie)
    for lon, lat, art in sperren:
        if west - 0.0001 <= lon <= ost + 0.0001 and sued - 0.0001 <= lat <= nord + 0.0001:
            if abstand_linie_m((lon, lat), linie)[0] <= max_m:
                return art
    return None
