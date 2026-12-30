"""Export a training dataset from a slide + annotation sidecar.

Reads the WSI through slideviewer's source layer and rasterizes annotated
cells into instance masks, producing a standard, framework-agnostic pack:

    <out>/
      images/<split>/<tile_id>.png    RGB tile at the chosen pyramid level
      masks/<split>/<tile_id>.png     uint16 instance mask (0 = background)
      coco.json                       COCO instances (polygons, tile px)
      manifest.json                   per-tile/per-instance details + provenance

Sampling is stratified by cluster (every cluster gets its quota of tiles,
centred on its cells) and the train/val split is SPATIAL (horizontal bands)
so neighbouring tiles never leak across the split.

Designed to stay lightweight: run it on a weak PC, copy the folder to the
training PC. Later this becomes the in-app "Export training dataset" action.

Usage:
    python scripts/export_tiles.py [slide] [out_dir] [--level 1] [--tile 512]
        [--per-cluster 30] [--seed 0]
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
from PIL import Image, ImageDraw

from slideviewer.annotations import AnnotationStore, SIDECAR_SUFFIX, geometry_centroid
from slideviewer.sources import open_slide

#: Bands of level-0 y-range designated for validation (fractions of height).
VAL_BANDS = ((0.40, 0.55),)


def _rasterize(poly: list, size: int, origin: tuple[float, float], scale: float,
               fill: int) -> Image.Image:
    """Rasterize one level-0 polygon into a tile-local uint16 image."""
    img = Image.new("I;16", (size, size), 0)
    pts = [((x - origin[0]) / scale, (y - origin[1]) / scale) for x, y in poly]
    ImageDraw.Draw(img).polygon(pts, fill=fill)
    return img


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slide", nargs="?", default=str(ROOT / "test_data/hest/wsis/TENX134.tif"))
    ap.add_argument("out", nargs="?", default=str(ROOT / "dataset/tenx134_min"))
    ap.add_argument("--level", type=int, default=1)
    ap.add_argument("--tile", type=int, default=512)
    ap.add_argument("--per-cluster", type=int, default=30)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    slide_path = Path(args.slide)
    out = Path(args.out)
    sidecar = Path(str(slide_path) + SIDECAR_SUFFIX)
    if not slide_path.is_file() or not sidecar.is_file():
        print(f"missing slide or sidecar for {slide_path}")
        return 1

    rng = random.Random(args.seed)
    store = AnnotationStore.load(sidecar)
    src = open_slide(str(slide_path))
    level = min(args.level, src.level_count - 1)
    scale = float(2 ** level)
    tile = args.tile
    tile0 = tile * scale  # tile footprint in level-0 px
    w0, h0 = src.level_dimensions[0]

    cluster_sets = sorted(s for s in store.sets if s.startswith("clu:"))
    categories = [{"id": i + 1, "name": store.sets[s].name, "set_id": s}
                  for i, s in enumerate(cluster_sets)]
    cat_by_set = {c["set_id"]: c["id"] for c in categories}

    # cells grouped by primary cluster + global spatial index (tile grid)
    by_cluster: dict[str, list] = {s: [] for s in cluster_sets}
    grid: dict[tuple[int, int], list] = {}
    for obj in store.objects:
        clusters = [s for s in obj.sets if s in cat_by_set]
        if not clusters:
            continue
        c = geometry_centroid(obj.geometry)
        if not c:
            continue
        by_cluster[clusters[0]].append((c, obj))
        grid.setdefault((int(c[0] // tile0), int(c[1] // tile0)), []).append((c, obj))

    # -- stratified tile sampling ------------------------------------------
    taken: set[tuple[int, int]] = set()
    tile_specs: list[tuple[int, int, int, tuple[int, int]]] = []
    quota = args.per_cluster
    for s in cluster_sets:
        cells = by_cluster[s]
        rng.shuffle(cells)
        got, attempts = 0, 0
        while got < quota and attempts < len(cells) * 3:
            attempts += 1
            (cx, cy), _ = cells[attempts % len(cells)]
            # snap to the tile grid so one tile == one grid bucket of cells
            x0 = int(cx // tile0) * tile0
            y0 = int(cy // tile0) * tile0
            if x0 < 0 or y0 < 0 or x0 + tile0 > w0 or y0 + tile0 > h0:
                continue
            key = (x0 // tile0, y0 // tile0)
            if key in taken:
                continue
            taken.add(key)
            tile_specs.append((x0, y0, level, key))
            got += 1

    # -- spatial split -------------------------------------------------------
    def band_of(y_center: float) -> str:
        frac = y_center / h0
        for lo, hi in VAL_BANDS:
            if lo <= frac < hi:
                return "val"
        return "train"

    for sub in ("images/train", "images/val", "masks/train", "masks/val"):
        (out / sub).mkdir(parents=True, exist_ok=True)

    coco = {"info": {"slide": slide_path.name, "level": level, "scale": scale},
            "categories": [{"id": c["id"], "name": c["name"]} for c in categories],
            "images": [], "annotations": []}
    manifest = {
        "slide": str(slide_path),
        "sidecar": str(sidecar),
        "level": level,
        "scale_level0_per_tile_px": scale,
        "tile_px": tile,
        "tile_level0_px": tile0,
        "categories": categories,
        "provenance": {
            "labels": "expression clusters from measured Xenium transcripts "
                      "(QV>=20, per-cell aggregation, PCA+k-means) — algorithmic, "
                      "but based on measured molecules, not model predictions",
            "geometry": "10x Xenium cell segmentation pipeline",
        },
        "tiles": [],
    }
    ann_id = 0
    counts = {"train": {}, "val": {}}
    t0 = time.time()
    for ti, (x0, y0, lvl, key) in enumerate(tile_specs):
        split = band_of(y0 + tile0 / 2)
        img = src.read_region((x0 / scale, y0 / scale), lvl, (tile, tile))
        if img.shape[:2] != (tile, tile):
            continue
        Image.fromarray(img[:, :, :3] if img.ndim == 3 else img).save(
            out / "images" / split / f"{ti:05d}.png")
        mask = Image.new("I;16", (tile, tile), 0)
        inst_list = []
        instances = sorted(grid.get(key, []),
                           key=lambda co: -(co[1].geometry and len(
                               (co[1].geometry.get("coordinates") or [[[]]])[0]) or 0))
        for ii, (c, obj) in enumerate(instances):
            geom = obj.geometry or {}
            ring = (geom.get("coordinates") or [[]])[0]
            if len(ring) < 3:
                continue
            m = _rasterize(ring, tile, (x0, y0), scale, ii + 1)
            mask = Image.fromarray(
                np.maximum(np.asarray(mask, dtype=np.uint16),
                           np.asarray(m, dtype=np.uint16)))
            cls_sets = [s for s in obj.sets if s in cat_by_set]
            tile_poly = [[(px - x0) / scale, (py - y0) / scale] for px, py in ring]
            xs = [p[0] for p in tile_poly]
            ys = [p[1] for p in tile_poly]
            bbox = [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]
            area = 0.5 * abs(sum(tile_poly[i][0] * tile_poly[(i + 1) % len(tile_poly)][1]
                                 - tile_poly[(i + 1) % len(tile_poly)][0] * tile_poly[i][1]
                                 for i in range(len(tile_poly))))
            cat = cat_by_set.get(cls_sets[0], 0) if cls_sets else 0
            coco["annotations"].append({
                "id": ann_id, "image_id": ti, "category_id": cat,
                "segmentation": [[v for p in tile_poly for v in p]],
                "bbox": bbox, "area": area,
                "iscrowd": 0,
            })
            ann_id += 1
            inst_list.append({"mask_id": ii + 1, "object_id": obj.id,
                              "sets": cls_sets, "counts": obj.properties.get("total_counts")})
            counts[split][cat] = counts[split].get(cat, 0) + 1
        mask.save(out / "masks" / split / f"{ti:05d}.png")
        coco["images"].append({"id": ti, "file_name": f"images/{split}/{ti:05d}.png",
                               "width": tile, "height": tile})
        manifest["tiles"].append({"tile": ti, "split": split,
                                  "bbox_level0": [x0, y0, tile0, tile0],
                                  "instances": inst_list})

    (out / "coco.json").write_text(json.dumps(coco), encoding="utf-8")
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(tile_specs)} tiles -> {out} in {time.time() - t0:.1f}s")
    print("instances per split/category:", json.dumps(counts))
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"total size: {size / 1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
