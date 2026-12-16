"""Geometrie-Helfer für die Objektakte (nur Standardbibliothek): Punkt im Polygon, Punkt im Inneren, Abstände in Metern,
ein Raster zum schnellen Suchen und die Umrechnung des europäischen Gitters (ETRS89-LAEA, EPSG:3035) in WGS84.
Alle Ringe sind Listen von (lon, lat); ein Polygon ist eine Liste von Ringen (außen zuerst, dann Höfe).
"""

import math

ZELLE_GRAD = 0.005  # wie eingaenge.sqlite / objekt.sqlite: zelle = Int(breite/0.005)*100000 + Int(laenge/0.005)


def zelle(breite, laenge):
    return int(breite / ZELLE_GRAD) * 100000 + int(laenge / ZELLE_GRAD)


def meter_je_grad(breite):
    return 111320.0, 111320.0 * math.cos(math.radians(breite))


def abstand_m(a, b):
    """Abstand zweier (lon, lat)-Punkte in Metern (lokale Ebene, auf Berliner Maßstäben genau genug)."""
    my, mx = meter_je_grad((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * mx, (a[1] - b[1]) * my)


def peilung(von, nach):
    """Richtung von → nach in Grad (0 = Nord, 90 = Ost)."""
    my, mx = meter_je_grad((von[1] + nach[1]) / 2)
    return (math.degrees(math.atan2((nach[0] - von[0]) * mx, (nach[1] - von[1]) * my)) + 360) % 360


def rahmen(ring):
    lons = [p[0] for p in ring]
    lats = [p[1] for p in ring]
    return min(lons), min(lats), max(lons), max(lats)


def im_ring(punkt, ring):
    x, y = punkt
    innen = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            innen = not innen
        j = i
    return innen


def im_polygon(punkt, polygon):
    """Punkt im Außenring und in keinem Hof."""
    if not im_ring(punkt, polygon[0]):
        return False
    return not any(im_ring(punkt, hof) for hof in polygon[1:])


def im_ring_flach(punkt, flach):
    """Wie im_ring, auf einem flachen Feld [x0, y0, x1, y1, …] (array('d'))."""
    x, y = punkt
    n = len(flach) // 2
    innen = False
    xj, yj = flach[2 * n - 2], flach[2 * n - 1]
    for i in range(n):
        xi, yi = flach[2 * i], flach[2 * i + 1]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            innen = not innen
        xj, yj = xi, yi
    return innen


def im_polygon_flach(punkt, polygon):
    """Punkt im Außenring und in keinem Hof; polygon = Liste flacher Ringe."""
    if not im_ring_flach(punkt, polygon[0]):
        return False
    return not any(im_ring_flach(punkt, hof) for hof in polygon[1:])


def flaeche_qm(polygon):
    """Fläche in m² (Außenring minus Höfe), lokale Ebene."""
    def ring_qm(ring):
        my, mx = meter_je_grad(ring[0][1])
        s = 0.0
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            s += (x1 * mx) * (y2 * my) - (x2 * mx) * (y1 * my)
        return abs(s) / 2
    return max(0.0, ring_qm(polygon[0]) - sum(ring_qm(h) for h in polygon[1:]))


def schwerpunkt(ring):
    my, mx = meter_je_grad(ring[0][1])
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        k = x1 * y2 - x2 * y1
        a += k
        cx += (x1 + x2) * k
        cy += (y1 + y2) * k
    if abs(a) < 1e-18:
        return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)
    return cx / (3 * a), cy / (3 * a)


def innenpunkt(polygon):
    """Ein Punkt, der sicher im Polygon liegt: der Schwerpunkt, sonst die Mitte des breitesten Streifens einer
    waagerechten Linie durch den Schwerpunkt (bei L- und U-Formen, Höfen)."""
    s = schwerpunkt(polygon[0])
    if im_polygon(s, polygon):
        return s
    best, bestbreit = None, -1.0
    ys = [s[1]] + [rahmen(polygon[0])[1] + (rahmen(polygon[0])[3] - rahmen(polygon[0])[1]) * f for f in (0.5, 0.25, 0.75)]
    for y in ys:
        xs = []
        for ring in polygon:
            j = len(ring) - 1
            for i in range(len(ring)):
                (xi, yi), (xj, yj) = ring[i], ring[j]
                if (yi > y) != (yj > y):
                    xs.append((xj - xi) * (y - yi) / (yj - yi) + xi)
                j = i
        xs.sort()
        for a, b in zip(xs[0::2], xs[1::2]):
            if b - a > bestbreit:
                bestbreit, best = b - a, ((a + b) / 2, y)
    return best if best and im_polygon(best, polygon) else polygon[0][0]


def abstand_strecke_m(p, a, b):
    """Kleinster Abstand des Punkts p zur Strecke a–b in Metern → (abstand, nächster Punkt)."""
    my, mx = meter_je_grad(p[1])
    ax, ay, bx, by = (a[0] - p[0]) * mx, (a[1] - p[1]) * my, (b[0] - p[0]) * mx, (b[1] - p[1]) * my
    dx, dy = bx - ax, by - ay
    laenge2 = dx * dx + dy * dy
    t = 0.0 if laenge2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / laenge2))
    nx, ny = ax + t * dx, ay + t * dy
    return math.hypot(nx, ny), (p[0] + nx / mx, p[1] + ny / my)


def abstand_polygon_m(p, polygon):
    """Abstand eines Punkts zum Umriss (Außenring und Höfe) in Metern; 0, wenn er im Polygon liegt."""
    if im_polygon(p, polygon):
        return 0.0
    return abstand_kante_m(p, polygon)[0]


def abstand_kante_m(p, polygon):
    """Abstand zur nächsten Kante (auch von innen) → (m, Punkt auf der Kante)."""
    best = (float("inf"), None)
    for ring in polygon:
        for a, b in zip(ring, ring[1:] + ring[:1]):
            d = abstand_strecke_m(p, a, b)
            if d[0] < best[0]:
                best = d
    return best


def abstand_linie_m(p, linie):
    best = (float("inf"), None)
    for a, b in zip(linie, linie[1:]):
        d = abstand_strecke_m(p, a, b)
        if d[0] < best[0]:
            best = d
    return best


class Raster:
    """Raster über Rahmen (west, sued, ost, nord): `suche(punkt, rand)` liefert die Kennungen, deren Rahmen in der Nähe
    liegen. Zellen ~ `grad` groß (Standard 0,001° ≈ 110 × 70 m)."""

    def __init__(self, grad=0.001):
        self.grad = grad
        self.zellen = {}
        self.rahmen = {}

    def _bereich(self, west, sued, ost, nord):
        g = self.grad
        return range(int(math.floor(west / g)), int(math.floor(ost / g)) + 1), range(int(math.floor(sued / g)), int(math.floor(nord / g)) + 1)

    def einfuegen(self, kennung, west, sued, ost, nord):
        self.rahmen[kennung] = (west, sued, ost, nord)
        xs, ys = self._bereich(west, sued, ost, nord)
        for x in xs:
            for y in ys:
                self.zellen.setdefault((x, y), []).append(kennung)

    def suche(self, punkt, rand_grad=0.0):
        """Kennungen, deren Rahmen (um rand_grad erweitert) den Punkt enthalten."""
        x, y = punkt
        treffer = []
        g = self.grad
        for kennung in self.zellen.get((int(math.floor(x / g)), int(math.floor(y / g))), ()):
            w, s, o, n = self.rahmen[kennung]
            if w - rand_grad <= x <= o + rand_grad and s - rand_grad <= y <= n + rand_grad:
                treffer.append(kennung)
        return treffer

    def umkreis(self, punkt, radius_m):
        """Kennungen, deren Rahmen näher als radius_m am Punkt liegen könnte (Rahmen-Test, nicht exakt)."""
        my, mx = meter_je_grad(punkt[1])
        dy, dx = radius_m / my, radius_m / mx
        xs, ys = self._bereich(punkt[0] - dx, punkt[1] - dy, punkt[0] + dx, punkt[1] + dy)
        gesehen, treffer = set(), []
        for x in xs:
            for y in ys:
                for kennung in self.zellen.get((x, y), ()):
                    if kennung in gesehen:
                        continue
                    gesehen.add(kennung)
                    w, s, o, n = self.rahmen[kennung]
                    if w - dx <= punkt[0] <= o + dx and s - dy <= punkt[1] <= n + dy:
                        treffer.append(kennung)
        return treffer


# ---------- ETRS89-LAEA (EPSG:3035) ↔ WGS84 ----------

_A = 6378137.0
_F = 1 / 298.257222101
_E2 = 2 * _F - _F * _F
_E = math.sqrt(_E2)
_LAT0 = math.radians(52.0)
_LON0 = math.radians(10.0)
_FE, _FN = 4321000.0, 3210000.0


def _q(phi):
    s = math.sin(phi)
    return (1 - _E2) * (s / (1 - _E2 * s * s) - (1 / (2 * _E)) * math.log((1 - _E * s) / (1 + _E * s)))


_QP = _q(math.pi / 2)
_Q0 = _q(_LAT0)
_RQ = _A * math.sqrt(_QP / 2)
_BETA0 = math.asin(_Q0 / _QP)
_D = _A * (math.cos(_LAT0) / math.sqrt(1 - _E2 * math.sin(_LAT0) ** 2)) / (_RQ * math.cos(_BETA0))


def laea_vor(lon, lat):
    """WGS84 (Grad) → (E, N) in EPSG:3035."""
    phi, lam = math.radians(lat), math.radians(lon)
    beta = math.asin(_q(phi) / _QP)
    b = _RQ * math.sqrt(2 / (1 + math.sin(_BETA0) * math.sin(beta) + math.cos(_BETA0) * math.cos(beta) * math.cos(lam - _LON0)))
    x = b * _D * math.cos(beta) * math.sin(lam - _LON0)
    y = (b / _D) * (math.cos(_BETA0) * math.sin(beta) - math.sin(_BETA0) * math.cos(beta) * math.cos(lam - _LON0))
    return _FE + x, _FN + y


def laea_rueck(e, n):
    """(E, N) in EPSG:3035 → (lon, lat) in Grad."""
    x, y = e - _FE, n - _FN
    rho = math.hypot(x / _D, _D * y)
    if rho == 0:
        return math.degrees(_LON0), math.degrees(_LAT0)
    c = 2 * math.asin(rho / (2 * _RQ))
    beta = math.asin(math.cos(c) * math.sin(_BETA0) + (_D * y * math.sin(c) * math.cos(_BETA0)) / rho)
    lam = _LON0 + math.atan2(x * math.sin(c), _D * rho * math.cos(_BETA0) * math.cos(c) - _D * _D * y * math.sin(_BETA0) * math.sin(c))
    # Breite aus beta (Reihe nach Snyder 3-18)
    e2, e4, e6 = _E2, _E2 ** 2, _E2 ** 3
    phi = (beta + (e2 / 3 + 31 * e4 / 180 + 517 * e6 / 5040) * math.sin(2 * beta)
           + (23 * e4 / 360 + 251 * e6 / 3780) * math.sin(4 * beta) + (761 * e6 / 45360) * math.sin(6 * beta))
    return math.degrees(lam), math.degrees(phi)
