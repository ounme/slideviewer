"""Minimal WKB codec for GeoJSON geometries (2D, little-endian).

Used by the binary annotation sidecar: geometry travels as a compact WKB
blob instead of nested JSON coordinate arrays.  Supports the four geometry
types the annotation model produces: Point, LineString, Polygon,
MultiPolygon.  Rings are stored exactly as given (closing point included).
"""

from __future__ import annotations

import struct

_TYPE = {"Point": 1, "LineString": 2, "Polygon": 3, "MultiPolygon": 6}
_TYPE_REV = {v: k for k, v in _TYPE.items()}


def write_wkb(geom: dict | None) -> bytes:
    """Encode a GeoJSON geometry dict to WKB bytes (empty for None)."""
    if not geom:
        return b""
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    t = _TYPE.get(gtype)
    if t is None:
        raise ValueError(f"unsupported geometry type: {gtype!r}")
    out = bytearray(struct.pack("<BI", 1, t))
    if t == 1:
        _pt(out, coords)
    elif t == 2:
        _ring(out, coords)
    elif t == 3:
        out += struct.pack("<I", len(coords))
        for ring in coords:
            _ring(out, ring)
    else:  # MultiPolygon
        out += struct.pack("<I", len(coords))
        for poly in coords:
            out += struct.pack("<I", len(poly))
            for ring in poly:
                _ring(out, ring)
    return bytes(out)


def _pt(out: bytearray, xy) -> None:
    out += struct.pack("<2d", float(xy[0]), float(xy[1]))


def _ring(out: bytearray, ring) -> None:
    out += struct.pack("<I", len(ring))
    for xy in ring:
        _pt(out, xy)


_I = struct.Struct("<I")
_DD = struct.Struct("<2d")


def _read_ring(data: bytes, pos: int):
    # one bulk unpack per ring, not one per point
    (n,) = _I.unpack_from(data, pos)
    pos += 4
    if not n:
        return [], pos
    vals = struct.unpack_from(f"<{2 * n}d", data, pos)
    return list(zip(vals[::2], vals[1::2])), pos + 16 * n


def read_wkb(data: bytes) -> dict | None:
    """Decode WKB bytes back to a GeoJSON geometry dict (None for empty)."""
    if not data:
        return None
    if data[0] != 1:
        raise ValueError("only little-endian WKB is supported")
    t = _I.unpack_from(data, 1)[0]
    pos = 5
    gtype = _TYPE_REV.get(t)
    if gtype is None:
        raise ValueError(f"unsupported WKB geometry type: {t}")
    if t == 1:
        (x, y) = _DD.unpack_from(data, pos)
        return {"type": gtype, "coordinates": [x, y]}
    if t == 2:
        (pts, _) = _read_ring(data, pos)
        return {"type": gtype, "coordinates": pts}
    if t == 3:
        # Polygon is the overwhelming majority in cell datasets: inline the
        # common single-ring case instead of building a closure and looping.
        (n,) = _I.unpack_from(data, pos)
        pos += 4
        if n == 1:
            pts, _ = _read_ring(data, pos)
            return {"type": gtype, "coordinates": [pts]}
        rings = []
        for _ in range(n):
            (pts, pos) = _read_ring(data, pos)
            rings.append(pts)
        return {"type": gtype, "coordinates": rings}
    (npoly,) = _I.unpack_from(data, pos)
    pos += 4
    polys = []
    for _ in range(npoly):
        (nrings,) = _I.unpack_from(data, pos)
        pos += 4
        rings = []
        for _ in range(nrings):
            (pts, pos) = _read_ring(data, pos)
            rings.append(pts)
        polys.append(rings)
    return {"type": gtype, "coordinates": polys}
