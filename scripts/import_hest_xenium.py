"""Convert a HEST-1k Xenium sample into an annotation sidecar next to the WSI.

Inputs (fetched by scripts/fetch_hest.py or manually via hf_hub_download):
    wsis/<id>.tif                              pyramidal H&E whole-slide image
    xenium_seg/<id>_xenium_cell_seg.parquet    per-cell WKB polygons (10x pipeline)
    transcripts/<id>_transcripts.parquet       subcellular transcript molecules
    tissue_seg/<id>_contours.geojson           coarse tissue-region contours

Output: <wsi>.annotations.json with
  * every Xenium cell as a Polygon object, sets = expression cluster
    (transcripts are aggregated per cell -> log1p CP10k -> top-variable genes
    -> PCA -> k-means; cluster markers are stored as set properties);
  * tissue-region contours as big Polygon objects (one set per region).

Coordinates are level-0 slide pixels, matching the WSI.

Usage:
    python scripts/import_hest_xenium.py [hest_dir] [id]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np
import pyarrow.parquet as pq

from import_hest import CLUSTER_COLORS, wkb_polygon  # noqa: E402
from slideviewer.annotations import AnnotationObject, AnnotationStore, geometry_centroid

#: k-means cluster count for expression clustering of cells.
K_CLUSTERS = 10
N_PCA = 30
N_TOP_GENES = 2000
N_MARKERS = 8
MAX_POLY_POINTS = 10
DP_EPS_PX = 1.0  # ~0.27 µm at level 0 — far below cell size, keeps membranes
#: Extended palette: CLUSTER_COLORS (8) + 4 more for k up to 12.
PALETTE = CLUSTER_COLORS + [(140, 90, 60), (90, 60, 140), (60, 140, 130), (190, 80, 160)]


def _expression_matrix(transcripts_path: Path, cell_ids: list[str]):
    """Aggregate transcripts to a dense [n_cells, n_genes] count matrix.

    Standard 10x filtering: assigned to a cell and QV >= 20 (official
    Xenium pipeline threshold for reliable molecule detection).
    """
    table = pq.read_table(transcripts_path, columns=["cell_id", "feature_name", "qv"])
    cell = table.column("cell_id").to_pylist()
    gene = table.column("feature_name").to_pylist()
    qv = np.fromiter((float(v) for v in table.column("qv").to_pylist()),
                     dtype=np.float32, count=table.num_rows)
    n = len(cell)
    assigned = np.fromiter(
        (bool(c) and c != "UNASSIGNED" for c in cell), dtype=bool, count=n)
    assigned &= qv >= 20.0
    cell_arr = np.asarray([c for c, a in zip(cell, assigned) if a], dtype=object)
    gene_arr = np.asarray([g for g, a in zip(gene, assigned) if a], dtype=object)
    genes = np.array(sorted(set(gene_arr.tolist())), dtype=object)
    gene_idx = {g: i for i, g in enumerate(genes)}
    cell_pos = {c: i for i, c in enumerate(cell_ids)}
    rows = np.fromiter((cell_pos[c] for c in cell_arr), dtype=np.int64,
                       count=len(cell_arr))
    cols = np.fromiter((gene_idx[g] for g in gene_arr), dtype=np.int64,
                       count=len(gene_arr))
    X = np.zeros((len(cell_ids), len(genes)), dtype=np.float32)
    np.add.at(X, (rows, cols), 1.0)
    return X, [str(g) for g in genes]


def _cluster_cells(X: np.ndarray, k: int, n_components: int, n_top: int):
    """log1p -> CP10k -> top-variable genes -> PCA -> k-means. Returns labels."""
    Z = np.log1p(X)
    lib = Z.sum(axis=1, keepdims=True)
    Z = Z / np.maximum(lib, 1.0) * 1e4
    keep = np.argsort(Z.var(axis=0))[::-1][:n_top]
    Z = Z[:, keep]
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


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "hest"
    sid = argv[2] if len(argv) > 2 else "TENX134"
    wsi = directory / "wsis" / f"{sid}.tif"
    if not wsi.is_file():
        print(f"missing {wsi} — download it from MahmoodLab/hest first")
        return 1

    # -- cells ---------------------------------------------------------------
    cells = pq.read_table(directory / "xenium_seg" / f"{sid}_xenium_cell_seg.parquet")
    cell_ids = [str(c) for c in cells.column("__index_level_0__").to_pylist()]
    geoms = cells.column("geometry").to_pylist()
    print(f"{sid}: {len(cell_ids)} cells")

    # -- expression -> clusters ----------------------------------------------
    labels = None
    genes: list[str] = []
    counts_per_cell = np.zeros(len(cell_ids), dtype=np.float32)
    tpath = directory / "transcripts" / f"{sid}_transcripts.parquet"
    if tpath.is_file():
        print("aggregating transcripts per cell ...")
        X, genes = _expression_matrix(tpath, cell_ids)
        counts_per_cell = X.sum(axis=1)
        print(f"  matrix {X.shape[0]} cells x {X.shape[1]} genes, "
              f"{int(counts_per_cell.sum())} molecules")
        labels = _cluster_cells(X, K_CLUSTERS, N_PCA, N_TOP_GENES)
        del X

    store = AnnotationStore()
    store.slide_path = str(wsi)

    cluster_props: dict[int, dict] = {}
    if labels is not None:
        k = int(labels.max()) + 1
        for ci in range(k):
            color = PALETTE[ci] if ci < len(PALETTE) else None
            store.add_set(f"clu:{ci}", f"cluster {ci}", color, alpha=200)

    # -- cell objects ----------------------------------------------------------
    for i, (geom_bytes, cid) in enumerate(zip(geoms, cell_ids)):
        rings = wkb_polygon(bytes(geom_bytes))
        if not rings or len(rings[0]) < 3:
            continue
        # shape-preserving simplification (Douglas-Peucker), not blind stride
        from slideviewer.annotations import douglas_peucker
        poly = douglas_peucker(rings[0], eps=DP_EPS_PX, max_points=MAX_POLY_POINTS)
        sets = [f"clu:{int(labels[i])}"] if labels is not None else []
        store.add_object(AnnotationObject(
            id=f"cell_{cid}",
            geometry={"type": "Polygon", "coordinates": [poly + [poly[0]]]},
            properties={
                "source": "dataset:HEST/Xenium-10x",
                "total_counts": float(counts_per_cell[i]),
            },
            sets=sets,
        ))

    # -- markers per cluster (needs the expression matrix; recompute lean) ----
    if labels is not None and genes:
        print("computing cluster markers ...")
        X, _ = _expression_matrix(tpath, cell_ids)
        Z = np.log1p(X)
        lib = Z.sum(axis=1, keepdims=True)
        Z = Z / np.maximum(lib, 1.0) * 1e4
        for ci in range(int(labels.max()) + 1):
            inside = labels == ci
            mean_in = Z[inside].mean(axis=0)
            mean_out = Z[~inside].mean(axis=0)
            pct_in = (X[inside] > 0).mean(axis=0)
            l2fc = np.log2((mean_in + 0.1) / (mean_out + 0.1))
            cand = np.where(pct_in >= 0.2)[0]
            if len(cand) == 0:
                cand = np.arange(len(genes))
            top = cand[np.argsort(l2fc[cand])[::-1][:N_MARKERS]]
            aset = store.sets[f"clu:{ci}"]
            aset.properties = {
                "n_cells": int(inside.sum()),
                "mean_counts": round(float(counts_per_cell[inside].mean()), 1),
                "markers": [[genes[g], round(float(l2fc[g]), 2)] for g in top],
            }
        del X, Z

    # -- tissue regions --------------------------------------------------------
    contours = directory / "tissue_seg" / f"{sid}_contours.geojson"
    if contours.is_file():
        doc = json.loads(contours.read_text(encoding="utf-8"))
        for f in doc.get("features", []):
            geom = f.get("geometry") or {}
            if geom.get("type") != "Polygon":
                continue
            tid = str((f.get("properties") or {}).get("tissue_id", "?"))
            sid_set = f"tissue:{tid}"
            if sid_set not in store.sets:
                store.add_set(sid_set, f"tissue region {tid}", (120, 120, 120),
                              alpha=70)
            ring = geom["coordinates"][0]
            store.add_object(AnnotationObject(
                id=f"tissue_{tid}_{len(store.objects)}",
                geometry={"type": "Polygon", "coordinates": [ring]},
                properties={"source": "dataset:HEST/tissue_seg"},
                sets=[sid_set],
            ))

    sidecar = store.save_sidecar_for(wsi)
    print(f"{sid}: {len(store.objects)} objects -> {sidecar.name} "
          f"({sidecar.stat().st_size / 1048576:.1f} MB)")
    if labels is not None:
        for ci in range(int(labels.max()) + 1):
            top = store.sets[f"clu:{ci}"].properties.get("markers", [["?", 0]])[0]
            print(f"  cluster {ci}: {store.sets[f'clu:{ci}'].properties['n_cells']} cells, "
                  f"top marker {top[0]} (+{top[1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
