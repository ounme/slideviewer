"""Convert 10x Xenium outputs into an annotation sidecar for the IF image.

Xenium's ``cell_boundaries.parquet`` holds every cell's boundary polygon in
full-resolution morphology pixels; ``cells.parquet`` holds per-cell
descriptors (area, nucleus area, counts).  The ``*_imagealignment.csv`` is
the 2x3 affine that maps IMAGE pixels -> morphology pixels, so we invert it
to place boundaries onto the pyramidal IF image.

Objects get a *descriptive* set axis: cell-area quartiles within the ROI —
a live demo of "descriptors -> descriptive clustering -> sets".  The rest
of the descriptor vector (areas, counts) stays in properties for the ML
loop, undisplayed.

Usage:
    python scripts/import_xenium.py [dir] [roi_size] [image_name] [alignment_name]
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import pyarrow.parquet as pq

from slideviewer.annotations import AnnotationObject, AnnotationStore

QUARTILE_COLORS = [
    (70, 130, 220),   # smallest cells — blue
    (80, 190, 160),   # green-teal
    (235, 180, 60),   # amber
    (220, 70, 70),    # largest cells — red
]


def load_alignment(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Parse the 2x3 image->morphology affine from the alignment CSV."""
    rows = [row for row in csv.reader(path.read_text().strip().splitlines())
            if row]
    mat = np.array([[float(v) for v in rows[0][:3]],
                    [float(v) for v in rows[1][:3]]], dtype=np.float64)
    return mat[:, :2], mat[:, 2]  # A, t


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "xenium"
    roi_size = float(argv[2]) if len(argv) > 2 else 1000.0
    image_name = argv[3] if len(argv) > 3 else "if_image.ome.tif"
    align_name = argv[4] if len(argv) > 4 else "if_imagealignment.csv"
    image_path = directory / image_name

    # morphology -> target image: invert that image's alignment
    # (each alignment maps the image's pixels -> morphology pixels)
    a, t = load_alignment(directory / align_name)
    a_inv = np.linalg.inv(a)

    cells_tbl = pq.read_table(directory / "cells.parquet",
                              columns=["cell_id", "x_centroid", "y_centroid",
                                       "cell_area", "nucleus_area", "total_counts"])
    cells = cells_tbl.to_pylist()
    desc = {int(c["cell_id"]): c for c in cells}

    b = pq.read_table(directory / "cell_boundaries.parquet").to_pydict()
    vcell = np.asarray(b["cell_id"], dtype=np.int64)
    vx = np.asarray(b["vertex_x"], dtype=np.float64)
    vy = np.asarray(b["vertex_y"], dtype=np.float64)
    order = np.argsort(vcell, kind="stable")
    vcell, vx, vy = vcell[order], vx[order], vy[order]
    starts = np.flatnonzero(np.r_[True, vcell[1:] != vcell[:-1]])

    import tifffile
    with tifffile.TiffFile(str(image_path)) as tif:
        lvl0 = tif.series[0].levels[0]
        axes = lvl0.axes
        w = int(lvl0.shape[axes.index("X")])
        h = int(lvl0.shape[axes.index("Y")])

    # ROI in IF pixel space: centred square
    roi_x0 = (w - roi_size) / 2.0
    roi_y0 = (h - roi_size) / 2.0

    def to_if(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        pts = np.stack([x - t[0], y - t[1]], axis=-1) @ a_inv.T
        return pts[:, 0], pts[:, 1]

    # pass 1: transform centroids, find where the tissue actually is, and
    # select a centred ROI there (the IF slide covers more than the FOV)
    cids = np.fromiter(desc.keys(), dtype=np.int64, count=len(desc))
    cx = np.array([desc[int(c)]["x_centroid"] for c in cids], dtype=np.float64)
    cy = np.array([desc[int(c)]["y_centroid"] for c in cids], dtype=np.float64)
    ix, iy = to_if(cx, cy)
    bx0, bx1 = float(ix.min()), float(ix.max())
    by0, by1 = float(iy.min()), float(iy.max())
    roi_x0 = min(max((bx0 + bx1) / 2.0 - roi_size / 2.0, 0.0), max(w - roi_size, 0.0))
    roi_y0 = min(max((by0 + by1) / 2.0 - roi_size / 2.0, 0.0), max(h - roi_size, 0.0))

    roi_cells: dict[int, tuple] = {}
    for k, cid in enumerate(cids):
        if roi_x0 <= ix[k] < roi_x0 + roi_size and roi_y0 <= iy[k] < roi_y0 + roi_size:
            roi_cells[int(cid)] = (float(ix[k]), float(iy[k]))

    if not roi_cells:
        print("no cells in ROI — check alignment direction")
        return 1

    # descriptive clustering: area quartiles within the ROI
    areas = np.array([desc[c]["cell_area"] for c in roi_cells], dtype=np.float64)
    qs = np.percentile(areas, (25, 50, 75))
    labels = np.digitize(areas, qs)  # 0..3

    store = AnnotationStore()
    store.slide_path = str(image_path)
    for qi, qname in enumerate(("size:smallest", "size:small", "size:large", "size:largest")):
        n = int((labels == qi).sum())
        store.add_set(f"q{qi}", f"{qname} (n={n})", QUARTILE_COLORS[qi])

    kept = 0
    for s, start in enumerate(starts):
        cid = int(vcell[start])
        if cid not in roi_cells:
            continue
        end = starts[s + 1] if s + 1 < len(starts) else len(vcell)
        xs, ys = to_if(vx[start:end], vy[start:end])
        poly = list(zip(xs.tolist(), ys.tolist()))
        if len(poly) > 24:  # decimate dense boundaries for a lean sidecar
            stride = len(poly) // 24 + 1
            poly = poly[::stride]
        kept += 1
        d = desc[cid]
        # quartile index by area lookup
        qi = min(int(np.digitize(d["cell_area"], qs)), 3)
        store.add_object(AnnotationObject(
            id=f"cell_{cid}",
            geometry={"type": "Polygon",
                      "coordinates": [poly + [poly[0]]]},
            properties={
                "source": "dataset:Xenium",
                "cell_area": float(d["cell_area"]),
                "nucleus_area": float(d["nucleus_area"]),
                "total_counts": int(d["total_counts"]),
            },
            sets=[f"q{qi}"],
        ))

    sidecar = store.save_sidecar_for(image_path)
    print(f"image {w}x{h}, ROI {roi_size:.0f}px at ({roi_x0:.0f},{roi_y0:.0f})")
    print(f"{kept} cells -> {Path(str(image_path) + '.annotations.json').name} "
          f"({Path(str(image_path) + '.annotations.json').stat().st_size / 1048576:.1f} MB), "
          f"quartiles q25={qs[0]:.0f} q50={qs[1]:.0f} q75={qs[2]:.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
