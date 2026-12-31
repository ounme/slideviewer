"""Object-level morphometric features for the scatter/gating panel."""

from __future__ import annotations

import math

#: feature key -> default column title
FEATURES = (
    ("area", "Area"),
    ("perimeter", "Perimeter"),
    ("aspect", "Aspect ratio"),
    ("vertices", "Vertices"),
    ("compactness", "Compactness"),
)


def _ring_area(ring) -> float:
    if len(ring) < 3:
        return 0.0
    s = 0.0
    for i in range(len(ring) - 1):
        x0, y0 = float(ring[i][0]), float(ring[i][1])
        x1, y1 = float(ring[i + 1][0]), float(ring[i + 1][1])
        s += x0 * y1 - x1 * y0
    return abs(s) * 0.5


def _ring_perimeter(ring) -> float:
    total = 0.0
    for i in range(len(ring) - 1):
        x0, y0 = float(ring[i][0]), float(ring[i][1])
        x1, y1 = float(ring[i + 1][0]), float(ring[i + 1][1])
        total += math.hypot(x1 - x0, y1 - y0)
    return total


def _polygon_metrics(poly) -> tuple[float, float, int]:
    if not poly:
        return 0.0, 0.0, 0
    outer = poly[0]
    area = _ring_area(outer)
    perim = _ring_perimeter(outer)
    vertices = len(outer)
    for hole in poly[1:]:
        area -= _ring_area(hole)
        perim += _ring_perimeter(hole)
        vertices += len(hole)
    return max(0.0, area), perim, vertices


def object_features(obj, mpp: float | None = None) -> dict:
    """Feature dict for one AnnotationObject (scene pixels -> physical if mpp)."""
    geom = getattr(obj, "geometry", None) or {}
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    area = perim = 0.0
    vertices = 0
    pts: list[tuple[float, float]] = []
    if gtype == "Point" and coords:
        pts = [(float(coords[0]), float(coords[1]))]
        vertices = 1
    elif gtype == "LineString" and coords:
        pts = [(float(p[0]), float(p[1])) for p in coords]
        vertices = len(pts)
        perim = sum(math.hypot(pts[i + 1][0] - pts[i][0],
                               pts[i + 1][1] - pts[i][1])
                    for i in range(len(pts) - 1))
    elif gtype == "Polygon" and coords:
        polys = [coords]
        for poly in polys:
            a, p, v = _polygon_metrics(poly)
            area += a
            perim += p
            vertices += v
            if poly and poly[0]:
                pts.extend((float(q[0]), float(q[1])) for q in poly[0])
    elif gtype == "MultiPolygon" and coords:
        for poly in coords:
            a, p, v = _polygon_metrics(poly)
            area += a
            perim += p
            vertices += v
            if poly and poly[0]:
                pts.extend((float(q[0]), float(q[1])) for q in poly[0])
    if pts:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        aspect = (w / h) if h > 1e-9 else 0.0
    else:
        aspect = 0.0
    if mpp and mpp > 0:
        area *= mpp * mpp
        perim *= mpp
    compact = (4.0 * math.pi * area / (perim * perim)
               if perim > 1e-9 else 0.0)
    return {
        "area": area,
        "perimeter": perim,
        "aspect": aspect,
        "vertices": float(vertices),
        "compactness": compact,
    }
