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


def _ring_metrics(ring) -> tuple[float, float]:
    """Signed shoelace area and open-ring perimeter in one pass."""
    n = len(ring)
    if n < 2:
        return 0.0, 0.0
    px, py = ring[0][0], ring[0][1]
    area = 0.0
    perim = 0.0
    hypot = math.hypot
    for i in range(1, n):
        x, y = ring[i][0], ring[i][1]
        area += px * y - x * py
        perim += hypot(x - px, y - py)
        px, py = x, y
    return area * 0.5, perim


def _polygon_metrics(poly) -> tuple[float, float, int]:
    if not poly:
        return 0.0, 0.0, 0
    outer = poly[0]
    area_s, perim = _ring_metrics(outer)
    area = abs(area_s)
    vertices = len(outer)
    for hole in poly[1:]:
        ha, hp = _ring_metrics(hole)
        area -= abs(ha)
        perim += hp
        vertices += len(hole)
    return max(0.0, area), perim, vertices


def features_from_geometry(geom: dict | None,
                           mpp: float | None = None) -> dict:
    """Feature dict for one geometry (scene pixels -> physical if mpp)."""
    geom = geom or {}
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


def object_features(obj, mpp: float | None = None) -> dict:
    """Feature dict for one AnnotationObject (scene pixels -> physical if mpp)."""
    return features_from_geometry(getattr(obj, "geometry", None), mpp)


FEATURE_INDEX = {key: i for i, (key, _label) in enumerate(FEATURES)}


def features_tuple(geom: dict | None) -> tuple[float, float, float, float, float]:
    f = features_from_geometry(geom)
    return (f["area"], f["perimeter"], f["aspect"],
            f["vertices"], f["compactness"])
