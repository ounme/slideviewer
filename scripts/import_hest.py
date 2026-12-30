"""Convert HEST-1k sample files into an annotation sidecar next to the WSI.

Inputs (fetched by scripts/fetch_hest.py):
    wsis/<id>.tif                 pyramidal H&E whole-slide image
    cellvit_seg/<id>_cellvit_seg.parquet   per-cell WKB polygons + class
    st/<id>.h5ad                  Visium spots (coords + QC metrics)

Output: <wsi>.annotations.json with
  * every cell as a Polygon object, sets = CellViT class;
  * every Visium spot as a Point object, sets = total_counts quartile
    (descriptive clustering — HEST ships no cluster labels).

Usage:
    python scripts/import_hest.py [hest_dir] [id]
"""

from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import pyarrow.parquet as pq

from slideviewer.annotations import AnnotationObject, AnnotationStore

CLASS_COLORS = {
    "Neoplastic": (220, 60, 60),
    "Inflammatory": (60, 160, 90),
    "Immune": (60, 160, 90),
    "Stromal": (70, 130, 220),
    "Connective": (70, 130, 220),
    "Endothelial": (160, 90, 200),
    "Epithelial": (230, 170, 60),
    "Unknown": (150, 150, 150),
}
#: Per-cluster colors for expression-clustered Visium spots.
CLUSTER_COLORS = [
    (0, 170, 220), (120, 200, 40), (255, 150, 0), (200, 60, 220),
    (230, 40, 100), (60, 90, 230), (240, 210, 30), (0, 190, 150),
]
#: Spot marker radius in scene px (compact measurement points, not 55um disks).
SPOT_RADIUS_PX = 18.0


def _expression_clusters(h5ad_path, k: int = 8, n_components: int = 20) -> np.ndarray:
    """Cluster spots by expression: log1p -> CP10k -> top-variable genes ->
    PCA (SVD) -> k-means.  Pure numpy; the matrix is small (spots x genes)."""
    import h5py

    with h5py.File(h5ad_path, "r") as f:
        xg = f["X"]
        shape = tuple(int(v) for v in xg.attrs.get("shape", (0, 0)))
        if not shape or "data" not in xg:
            return None
        n_obs, n_var = shape
        data = np.asarray(xg["data"], dtype=np.float32)
        indices = np.asarray(xg["indices"], dtype=np.int64)
        indptr = np.asarray(xg["indptr"], dtype=np.int64)
    X = np.zeros((n_obs, n_var), dtype=np.float32)
    for i in range(n_obs):
        s, e = indptr[i], indptr[i + 1]
        if e > s:
            X[i, indices[s:e]] = data[s:e]
    X = np.log1p(X)
    lib = X.sum(axis=1, keepdims=True)
    X = X / np.maximum(lib, 1.0) * 1e4
    top = np.argsort(X.var(axis=0))[::-1][:1000]
    Z = X[:, top]
    Z = (Z - Z.mean(axis=0)) / (Z.std(axis=0) + 1e-6)
    U, S, _ = np.linalg.svd(Z, full_matrices=False)
    P = U[:, :n_components] * S[:n_components]
    rng = np.random.default_rng(0)
    cent = P[rng.choice(len(P), k, replace=False)].copy()
    labels = np.zeros(len(P), dtype=np.int64)
    for _ in range(40):
        dist = ((P[:, None, :] - cent[None, :, :]) ** 2).sum(axis=2)
        labels = dist.argmin(axis=1)
        newc = cent.copy()
        for i in range(k):
            m = labels == i
            if m.any():
                newc[i] = P[m].mean(axis=0)
        if np.allclose(newc, cent, atol=1e-6):
            break
        cent = newc
    return labels


def wkb_polygon(data: bytes) -> list[list[tuple[float, float]]]:
    """Minimal WKB polygon parser (2D, single/multi ring)."""
    endian = "<" if data[0] == 1 else ">"
    gtype = struct.unpack(endian + "I", data[1:5])[0]
    if gtype != 3:
        return []
    n_rings = struct.unpack(endian + "I", data[5:9])[0]
    off = 9
    rings = []
    for _ in range(n_rings):
        (n,) = struct.unpack(endian + "I", data[off : off + 4])
        off += 4
        vals = struct.unpack(endian + f"{2 * n}d", data[off : off + 16 * n])
        off += 16 * n
        rings.append([(vals[2 * i], vals[2 * i + 1]) for i in range(n)])
    return rings


def _color_for_class(name: str) -> tuple[int, int, int]:
    return CLASS_COLORS.get(name, (150, 150, 150))


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "hest"
    sid = argv[2] if len(argv) > 2 else "INT10"
    wsi = directory / "wsis" / f"{sid}.tif"
    if not wsi.is_file():
        print(f"missing {wsi} — run scripts/fetch_hest.py first")
        return 1

    store = AnnotationStore()
    store.slide_path = str(wsi)

    # -- cells --------------------------------------------------------------
    cells = pq.read_table(directory / "cellvit_seg" / f"{sid}_cellvit_seg.parquet")
    classes = cells.column("class").to_pylist()
    class_set_ids: dict[str, str] = {}
    for cls in sorted(set(classes)):
        set_id = f"cls:{cls}"
        store.add_set(set_id, cls, _color_for_class(cls))
        class_set_ids[cls] = set_id

    n_cells = 0
    for geom_bytes, cls, cid in zip(
        cells.column("geometry").to_pylist(), classes, cells.column("cell_id").to_pylist()
    ):
        rings = wkb_polygon(geom_bytes)
        if not rings or len(rings[0]) < 3:
            continue
        poly = rings[0]
        # shape-preserving simplification (Douglas-Peucker), not blind stride
        from slideviewer.annotations import douglas_peucker
        poly = douglas_peucker(poly, eps=1.0, max_points=16)
        store.add_object(AnnotationObject(
            id=f"cell_{cid}",
            geometry={"type": "Polygon", "coordinates": [poly + [poly[0]]]},
            properties={"source": "dataset:HEST/CellViT"},
            sets=[class_set_ids[cls]],
        ))
        n_cells += 1

    # -- Visium spots ---------------------------------------------------------
    try:
        import h5py

        h5ad = directory / "st" / f"{sid}.h5ad"
        with h5py.File(h5ad, "r") as f:
            spatial = np.asarray(f["obsm"]["spatial"], dtype=np.float64)
            counts = np.asarray(f["obs"]["total_counts"], dtype=np.float64)

        labels = _expression_clusters(h5ad)
        if labels is None:  # fall back to count quartiles
            qs = np.percentile(counts, (25, 50, 75))
            labels = np.minimum(np.digitize(counts, qs), 3)
        k = int(labels.max()) + 1
        palette = CLUSTER_COLORS[:k] if k <= len(CLUSTER_COLORS) else None
        for ci in range(k):
            color = palette[ci] if palette else None
            store.add_set(f"clu:{ci}", f"cluster {ci}", color, alpha=220)

        # compact measurement-point markers, not the 55um physical disks
        n_gon = 24
        ring_unit = [(math.cos(2 * math.pi * t / n_gon), math.sin(2 * math.pi * t / n_gon))
                     for t in range(n_gon)]
        for i, (xy, c) in enumerate(zip(spatial, counts)):
            ci = int(labels[i])
            cx, cy = float(xy[0]), float(xy[1])
            circle = [[cx + SPOT_RADIUS_PX * dx, cy + SPOT_RADIUS_PX * dy] for dx, dy in ring_unit]
            store.add_object(AnnotationObject(
                id=f"spot_{i}",
                geometry={"type": "Polygon", "coordinates": [circle + [circle[0]]]},
                properties={"source": "dataset:HEST/Visium", "total_counts": float(c)},
                sets=[f"clu:{ci}"],
            ))
    except OSError:
        print("  (no st h5ad — cells only)")

    sidecar = store.save_sidecar_for(wsi)
    print(f"{sid}: {n_cells} cells + spots -> {sidecar.name} "
          f"({sidecar.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
