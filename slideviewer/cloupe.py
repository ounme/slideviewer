"""Reader for 10x Loupe Browser (.cloupe) files.

The format is proprietary and undocumented by 10x; the container layout
below reflects the community reverse-engineering of that format.  This
implementation was written from scratch for SlideViewer (independent code,
MIT/Apache-style terms) and only shares the public, uncopyrightable facts
about the on-disk layout.

Layout (facts):
* The file begins with a null-padded JSON header holding the byte range of
  the index block and the offset of a secondary header.
* The index block (gzip or plain JSON) lists sections.  We use:
    - ``Projections`` — per-projection float64 column-major arrays
      (``Dims == [n_dims, n_cells]``);
    - ``Matrices`` — fixed-width barcode strings plus per-cell UMI counts;
    - the secondary header's ``CellTracks`` — named per-cell label groups
      (these are the clusterings: graphclust, kmeans resolutions, and any
      user-defined tracks).

Everything maps onto our annotation model: cells become point objects at
the chosen projection's coordinates, and every cell track becomes a set
tree — Cloupe files routinely carry several clustering resolutions at
once, which is exactly our multi-set document.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .annotations import AnnotationObject, AnnotationStore

_GZIP_MAGIC = b"\x1f\x8b"
_HEADER_READ = 4096


@dataclass
class CloupeData:
    """What SlideViewer needs out of a .cloupe file."""

    path: str
    barcodes: list[str] = field(default_factory=list)
    projections: dict[str, np.ndarray] = field(default_factory=dict)  # (n_cells, dim)
    tracks: dict[str, list[str]] = field(default_factory=dict)        # name -> label/cell
    umi_counts: np.ndarray | None = None


def _block(fh, start: int, end: int) -> bytes:
    fh.seek(start)
    raw = fh.read(end - start)
    if raw[:2] == _GZIP_MAGIC:
        raw = gzip.decompress(raw)
    return raw


def _json_block(fh, start: int, end: int) -> dict:
    return json.loads(_block(fh, start, end).decode("utf-8", "replace"))


def _fixed_strings(fh, spec: dict) -> list[str]:
    width = int(spec["ArrayWidth"])
    total = int(spec["ArraySize"]) * width
    raw = _block(fh, spec["Start"], spec["End"])[:total]
    return [
        raw[i : i + width].decode("utf-8", "replace").strip("\x00")
        for i in range(0, total, width)
    ]


def _header_at(fh, offset: int) -> dict:
    fh.seek(offset)
    raw = fh.read(_HEADER_READ)
    text = raw.split(b"\x00", 1)[0].decode("utf-8", "replace")
    return json.loads(text)


def read_cloupe(path: str | Path) -> CloupeData:
    """Parse projections, barcodes, UMI counts and cell tracks."""
    path = str(path)
    data = CloupeData(path=path)
    with open(path, "rb") as fh:
        header = _header_at(fh, 0)
        index = _json_block(fh, header["indexBlock"]["Start"],
                            header["indexBlock"]["End"])

        for proj in index.get("Projections", []):
            matrix = proj.get("Matrix")
            if not matrix:
                continue
            try:
                raw = _block(fh, matrix["Start"], matrix["End"])
                arr = np.frombuffer(raw, dtype="<f8", count=int(matrix["ArraySize"]))
                n_dims, n_cells = (int(v) for v in proj["Dims"])
                data.projections[str(proj["Name"])] = arr.reshape(n_dims, n_cells).T
            except (KeyError, ValueError, TypeError):
                continue

        for mtx in index.get("Matrices", []):
            if "Barcodes" in mtx and not data.barcodes:
                data.barcodes = _fixed_strings(fh, mtx["Barcodes"])
            umi = mtx.get("UMICounts")
            if umi is not None and data.umi_counts is None:
                raw = _block(fh, umi["Start"], umi["End"])
                # stored as float64 (counts), despite the "Counts" name
                data.umi_counts = np.frombuffer(
                    raw, dtype="<f8", count=int(umi["ArraySize"])).astype(np.int64).copy()

        # automatic clusterings (graphclust / kmeans) live in the index
        for cl in index.get("Clusterings", []):
            try:
                meta = _json_block(fh, cl["Metadata"]["Start"], cl["Metadata"]["End"])
                groups = meta.get("groups", [])
                raw = _block(fh, cl["Assignments"]["Start"], cl["Assignments"]["End"])
                n = int(cl["Assignments"]["ArraySize"])
                per = len(raw) // max(n, 1)
                dtype = {1: "<u1", 2: "<u2", 4: "<u4", 8: "<u8"}.get(per, "<u4")
                values = np.frombuffer(raw, dtype=dtype, count=n)
                data.tracks[str(cl["Name"])] = [
                    groups[v] if 0 <= int(v) < len(groups) else "UNASSIGNED"
                    for v in values
                ]
            except (KeyError, ValueError, TypeError, OSError, ZeroDivisionError):
                continue

        next_offset = header.get("nextHeaderOffset")
        fh.seek(0, 2)
        if next_offset and next_offset != fh.tell():
            header2 = _header_at(fh, next_offset)
            index2 = _json_block(fh, header2["indexBlock"]["Start"],
                                 header2["indexBlock"]["End"])
            for track in index2.get("CellTracks", []):
                try:
                    meta = _json_block(fh, track["Metadata"]["Start"],
                                       track["Metadata"]["End"])
                    groups = meta.get("groups", [])
                    raw = _block(fh, track["Values"]["Start"], track["Values"]["End"])
                    values = np.frombuffer(raw, dtype="<i2")
                    data.tracks[str(track["Name"])] = [
                        groups[v] if 0 <= v < len(groups) else "UNASSIGNED"
                        for v in values
                    ]
                except (KeyError, ValueError, TypeError, OSError):
                    continue
    return data


def pick_projection(data: CloupeData, name: str | None = None) -> tuple[str, np.ndarray]:
    """Choose a 2-D projection, preferring UMAP/t-SNE, then any 2-D one."""
    if name is not None:
        if name not in data.projections:
            raise ValueError(f"projection {name!r} not in {sorted(data.projections)}")
        return name, data.projections[name]
    for preferred in ("UMAP", "umap", "t-SNE", "tSNE", "TSNE"):
        arr = data.projections.get(preferred)
        if arr is not None and arr.shape[1] == 2:
            return preferred, arr
    for pname, arr in data.projections.items():
        if arr.shape[1] == 2:
            return pname, arr
    raise ValueError("no 2-D projection in cloupe file")


def store_from_cloupe(
    data: CloupeData,
    projection: str | None = None,
    tracks: list[str] | None = None,
    margin: float = 5.0,
) -> tuple[AnnotationStore, tuple[float, float, float, float]]:
    """Build an AnnotationStore of point objects at projection coordinates.

    Returns (store, scene_bounds) where bounds are (x0, y0, x1, y1) in
    scene units (projection coordinates shifted positive by ``margin``).
    """
    pname, coords = pick_projection(data, projection)
    n_cells = coords.shape[0]
    selected = [t for t in (tracks or data.tracks.keys()) if t in data.tracks]

    store = AnnotationStore()
    store.slide_path = data.path
    # every cell track becomes a set tree: track root -> value sets
    value_color: dict[tuple[str, str], tuple[int, int, int]] = {}
    for tname in selected:
        store.add_set(f"track:{tname}", tname)
        values = data.tracks[tname]
        for v in values:
            key = (tname, v)
            if key not in value_color and len(value_color) < 4096:
                value_color[key] = _hash_color(v)
        for (tn, v), color in value_color.items():
            if tn == tname:
                store.add_set(f"{tn}|{v}", v, color, parents=[f"track:{tname}"])

    # robust bounds: t-SNE/UMAP have far outliers; the 1st-99th percentile
    # box keeps the dense cloud filling the viewport
    x_lo, x_hi = np.percentile(coords[:, 0], (1, 99))
    y_lo, y_hi = np.percentile(coords[:, 1], (1, 99))
    x0, y0 = float(x_lo), float(y_lo)
    margin = max(float(margin), 0.05 * float(max(x_hi - x_lo, y_hi - y_lo)))
    for i in range(n_cells):
        barcode = data.barcodes[i] if i < len(data.barcodes) else f"cell_{i}"
        props: dict = {"barcode": barcode, "projection": pname}
        if data.umi_counts is not None and i < len(data.umi_counts):
            props["umi_counts"] = int(data.umi_counts[i])
        obj_sets = [f"{tn}|{data.tracks[tn][i]}"
                    for tn in selected if i < len(data.tracks[tn])]
        store.add_object(AnnotationObject(
            id=barcode,
            geometry={"type": "Point",
                      "coordinates": [float(coords[i, 0] - x0 + margin),
                                      float(coords[i, 1] - y0 + margin)]},
            properties=props,
            sets=obj_sets,
        ))
    span_x = float(x_hi - x_lo) + 2 * margin
    span_y = float(y_hi - y_lo) + 2 * margin
    bounds = (0.0, 0.0, span_x, span_y)
    return store, bounds


def _hash_color(name: str) -> tuple[int, int, int]:
    import hashlib

    digest = hashlib.md5(name.encode("utf-8")).digest()
    return (96 + digest[0] % 160, 96 + digest[1] % 160, 96 + digest[2] % 160)
