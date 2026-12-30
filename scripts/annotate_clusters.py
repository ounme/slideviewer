"""Annotate expression-clustered Visium spots in a HEST sidecar.

Reads the h5ad expression matrix and enriches the sidecar produced by
scripts/import_hest.py:

* per-cluster set properties: n spots, mean total_counts, top marker genes
  (log2 fold-change of CP10k mean expression inside vs outside the cluster,
  pct of cluster spots expressing), and CellViT class composition of the
  cells whose centroid falls inside a member spot;
* per-spot object properties: top-3 expressed genes (CP10k).

This is the standard way clusters get a biological reading: a cluster is
explained by its marker genes (CD3D/CD3E -> T cells, MS4A1 -> B cells, ...).

Usage:
    python scripts/annotate_clusters.py [hest_dir] [id]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import h5py
import numpy as np

from slideviewer.annotations import AnnotationStore, geometry_centroid

N_MARKERS = 8
N_TOP_GENES = 3
MIN_PCT_EXPRESSING = 0.2


def _load_x(h5ad_path: Path) -> tuple[np.ndarray, list[str]]:
    """Sparse X -> dense float32 [n_spots, n_genes] + gene symbols."""
    with h5py.File(h5ad_path, "r") as f:
        xg = f["X"]
        shape = tuple(int(v) for v in xg.attrs.get("shape", (0, 0)))
        data = np.asarray(xg["data"], dtype=np.float32)
        indices = np.asarray(xg["indices"], dtype=np.int64)
        indptr = np.asarray(xg["indptr"], dtype=np.int64)
        genes = [g.decode("utf-8", "replace") if isinstance(g, bytes) else str(g)
                 for g in f["var"]["_index"][:]]
    n_obs, n_var = shape
    X = np.zeros((n_obs, n_var), dtype=np.float32)
    for i in range(n_obs):
        s, e = indptr[i], indptr[i + 1]
        if e > s:
            X[i, indices[s:e]] = data[s:e]
    return X, genes


def main(argv: list[str]) -> int:
    directory = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "hest"
    sid = argv[2] if len(argv) > 2 else "INT10"
    wsi = directory / "wsis" / f"{sid}.tif"
    sidecar = Path(str(wsi) + ".annotations.json")
    if not sidecar.is_file():
        print(f"missing {sidecar} — run scripts/import_hest.py first")
        return 1

    store = AnnotationStore.load(sidecar)
    spots = [o for o in store.objects if o.id.startswith("spot_")]
    cells = [o for o in store.objects if o.id.startswith("cell_")]
    if not spots:
        print("no spots in sidecar")
        return 1
    order = [int(o.id.split("_")[1]) for o in spots]
    spots = [spots[i] for i in np.argsort(order)]
    spot_rows = np.array([int(o.id.split("_")[1]) for o in spots])
    print(f"{len(spots)} spots, {len(cells)} cells")

    X, genes = _load_x(directory / "st" / f"{sid}.h5ad")
    X = np.log1p(X)
    lib = X.sum(axis=1, keepdims=True)
    Xc = X / np.maximum(lib, 1.0) * 1e4  # CP10k, comparable across spots

    # per-spot top genes
    for i, o in enumerate(spots):
        row = spot_rows[i]
        top = np.argpartition(Xc[row], -N_TOP_GENES)[-N_TOP_GENES:]
        top = top[np.argsort(Xc[row][top])[::-1]]
        o.properties["top_genes"] = [[genes[g], round(float(Xc[row, g]), 1)] for g in top]

    # spot centers + radius from the h5ad scalefactors (fullres px)
    with h5py.File(directory / "st" / f"{sid}.h5ad", "r") as f:
        diameter = float(f["uns"]["spatial"]["ST"]["scalefactors"]
                         ["spot_diameter_fullres"][()])
    radius = diameter / 2.0
    centers = np.array([geometry_centroid(o.geometry) for o in spots], dtype=np.float32)

    # assign each cell centroid to the nearest spot within the spot radius
    cell_sets = {o.id: o.sets for o in cells}
    cell_centers = np.array(
        [geometry_centroid(o.geometry) or (np.nan, np.nan) for o in cells],
        dtype=np.float32,
    )
    cell_spot = -np.ones(len(cells), dtype=np.int64)  # index into spots
    chunk = 4096
    for s in range(0, len(cells), chunk):
        d2 = ((cell_centers[s:s + chunk, 0, None] - centers[None, :, 0]) ** 2
              + (cell_centers[s:s + chunk, 1, None] - centers[None, :, 1]) ** 2)
        nearest = d2.argmin(axis=1)
        ok = d2[np.arange(len(nearest)), nearest] <= radius ** 2
        cell_spot[s:s + chunk] = np.where(ok, nearest, -1)
    print(f"cells inside a spot: {(cell_spot >= 0).sum()} / {len(cells)}")

    # cluster-level annotation
    n_clusters = 0
    for sid_, aset in store.sets.items():
        if not sid_.startswith("clu:"):
            continue
        members = [i for i, o in enumerate(spots) if sid_ in o.sets]
        if not members:
            continue
        n_clusters += 1
        rows = spot_rows[members]
        inside = np.zeros(len(spots), dtype=bool)
        inside[members] = True
        mean_in = Xc[rows].mean(axis=0)
        mean_out = Xc[~inside[spot_rows]].mean(axis=0) if (~inside[spot_rows]).any() \
            else np.zeros(Xc.shape[1], dtype=np.float32)
        pct_in = (X[rows] > 0).mean(axis=0)
        l2fc = np.log2((mean_in + 0.1) / (mean_out + 0.1))
        cand = np.where(pct_in >= MIN_PCT_EXPRESSING)[0]
        if len(cand) == 0:
            cand = np.arange(Xc.shape[1])
        top = cand[np.argsort(l2fc[cand])[::-1][:N_MARKERS]]
        markers = [[genes[g], round(float(l2fc[g]), 2)] for g in top]

        comp: dict[str, int] = {}
        for ci in range(len(cells)):
            si = cell_spot[ci]
            if si < 0 or not inside[si]:
                continue
            for s in cell_sets[cells[ci].id]:
                if s.startswith("cls:"):
                    name = store.sets[s].name if s in store.sets else s
                    comp[name] = comp.get(name, 0) + 1
        total = sum(comp.values())
        composition = sorted(
            ([[k, round(100.0 * v / total, 1)] for k, v in comp.items()]),
            key=lambda kv: -kv[1],
        ) if total else []

        counts = [float(spots[i].properties.get("total_counts", 0.0)) for i in members]
        aset.properties = {
            "n_spots": len(members),
            "mean_counts": round(float(np.mean(counts)), 1),
            "markers": markers,
            "composition": composition,
        }
        print(f"  {aset.name}: {len(members)} spots, top marker {markers[0][0]} "
              f"(+{markers[0][1]})")

    store.save_sidecar_for(wsi)
    print(f"annotated {n_clusters} clusters -> {sidecar.name} "
          f"({sidecar.stat().st_size / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
