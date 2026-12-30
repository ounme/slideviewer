"""Convert the HF MoNuSAC parquet into PNG slides + annotation sidecars.

Each row is a histology patch whose ``instances`` field is a list of
per-object binary masks — every object already OWNS its area.  This script
traces each mask into a polygon (Moore boundary tracing), fills holes, and
writes ``<patch>.png`` + ``<patch>.png.annotations.json`` with objects
carrying TWO orthogonal set axes (cell class x tissue) — a live demo of the
multi-set annotation model.

Usage:
    python scripts/import_monusac.py [parquet] [n_rows]
"""

from __future__ import annotations

import io
import json
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
from PIL import Image

from slideviewer.annotations import AnnotationObject, AnnotationStore

CATEGORIES = {0: "Ambiguous", 1: "Epithelial", 2: "Lymphocyte",
              3: "Macrophage", 4: "Neutrophil"}
TISSUES = {0: "Breast", 1: "Kidney", 2: "Lung"}
CATEGORY_COLORS = {
    "Epithelial": (220, 60, 60),
    "Lymphocyte": (60, 120, 230),
    "Macrophage": (240, 180, 40),
    "Neutrophil": (40, 190, 140),
    "Ambiguous": (150, 150, 150),
}
TISSUE_COLORS = {"Breast": (200, 120, 160), "Kidney": (120, 160, 80),
                 "Lung": (90, 150, 190)}


def fill_holes(mask: np.ndarray) -> np.ndarray:
    """Object mask with internal holes filled (4-connected background)."""
    inv = ~mask
    h, w = mask.shape
    bg = np.zeros_like(inv)
    dq: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            if inv[y, x] and not bg[y, x]:
                bg[y, x] = True
                dq.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if inv[y, x] and not bg[y, x]:
                bg[y, x] = True
                dq.append((y, x))
    while dq:
        y, x = dq.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and inv[ny, nx] and not bg[ny, nx]:
                bg[ny, nx] = True
                dq.append((ny, nx))
    return mask | ~bg


def trace_polygon(mask: np.ndarray) -> list[tuple[float, float]] | None:
    """Moore-neighbor boundary trace; returns [(x, y), ...] or None."""
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    start = (int(ys[0]), int(xs[0]))  # topmost, then leftmost
    if len(ys) == 1:
        x, y = start[1], start[0]
        return [(x, y)] * 5  # degenerate -> tiny box
    neigh = [(-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1)]
    boundary = [start]
    cur = start
    b = 7  # entered start from the west
    for _ in range(mask.size * 2 + 16):  # hard cap, never loop forever
        moved = False
        for k in range(8):
            idx = (b + 1 + k) % 8
            dy, dx = neigh[idx]
            ny, nx = cur[0] + dy, cur[1] + dx
            if 0 <= ny < mask.shape[0] and 0 <= nx < mask.shape[1] and mask[ny, nx]:
                cur = (ny, nx)
                b = (idx + 4) % 8
                moved = True
                break
        if not moved:
            break
        if cur == start:
            break
        boundary.append(cur)
    if len(boundary) < 3:
        return None
    # decimate very dense boundaries to keep sidecars lean
    if len(boundary) > 400:
        stride = len(boundary) // 300 + 1
        boundary = boundary[::stride]
    return [(float(x), float(y)) for y, x in boundary]


def main(argv: list[str]) -> int:
    import pyarrow.parquet as pq

    parquet = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "monusac" / "train.parquet"
    n_rows = int(argv[2]) if len(argv) > 2 else 4
    out_dir = parquet.parent

    table = pq.read_table(parquet, columns=["patient", "image", "instances", "categories", "tissue"])
    rows = table.slice(0, n_rows).to_pylist()

    total_objects = 0
    for i, row in enumerate(rows):
        patient = row["patient"] or f"row{i}"
        img_bytes = row["image"]["bytes"]
        png_path = out_dir / f"{patient}_{i}.png"
        png_path.write_bytes(img_bytes)
        image = np.array(Image.open(io.BytesIO(img_bytes)).convert("RGB"))
        h, w = image.shape[:2]

        store = AnnotationStore()
        store.slide_path = str(png_path)
        for cat_id, name in CATEGORIES.items():
            store.add_set(f"cat:{name}", name, CATEGORY_COLORS[name])
        tissue_name = TISSUES.get(int(row["tissue"]), "Unknown")
        store.add_set(f"tis:{tissue_name}", f"tissue: {tissue_name}", TISSUE_COLORS.get(tissue_name))

        instances = row["instances"]
        categories = row["categories"]
        for j, inst in enumerate(instances):
            mask = np.array(Image.open(io.BytesIO(inst["bytes"])).convert("L")) > 0
            if mask.shape != (h, w):
                continue
            # work on the instance bbox only — the full frame is ~1 Mpx
            ys, xs = np.nonzero(mask)
            if len(ys) == 0:
                continue
            y0, y1 = int(ys.min()), int(ys.max()) + 1
            x0, x1 = int(xs.min()), int(xs.max()) + 1
            sub = mask[y0:y1, x0:x1]
            poly = trace_polygon(fill_holes(sub))
            if not poly:
                continue
            poly = [(x + x0, y + y0) for x, y in poly]
            cat_name = CATEGORIES.get(int(categories[j]), "Ambiguous")
            store.add_object(AnnotationObject(
                id=f"obj_{j}",
                geometry={"type": "Polygon", "coordinates": [poly + [(poly[0][0], poly[0][1])]]},
                properties={
                    "classification": {"name": cat_name,
                                       "color": list(CATEGORY_COLORS[cat_name])},
                    "source": "dataset:MoNuSAC",
                    "patient": patient,
                },
                sets=[f"cat:{cat_name}", f"tis:{tissue_name}"],
            ))
        sidecar = store.save_sidecar_for(png_path)
        total_objects += len(store.objects)
        print(f"{png_path.name}: {w}x{h}, {len(store.objects)} objects -> {sidecar.name}")
    print(f"done: {total_objects} objects in {len(rows)} images")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
