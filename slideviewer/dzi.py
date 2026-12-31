"""Export a slide pyramid as Deep Zoom Image (DZI) + a minimal web viewer."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np


def _tile_specs(level_w: int, level_h: int, tile_size: int, overlap: int):
    cols = max(1, math.ceil(level_w / tile_size))
    rows = max(1, math.ceil(level_h / tile_size))
    for row in range(rows):
        cy0 = row * tile_size
        cy1 = min(level_h, cy0 + tile_size)
        top = overlap if row > 0 else 0
        bottom = overlap if cy1 < level_h else 0
        oy = cy0 - top
        oh = (cy1 - cy0) + top + bottom
        for col in range(cols):
            cx0 = col * tile_size
            cx1 = min(level_w, cx0 + tile_size)
            left = overlap if col > 0 else 0
            right = overlap if cx1 < level_w else 0
            ox = cx0 - left
            ow = (cx1 - cx0) + left + right
            yield col, row, ox, oy, ow, oh


def _choose_level(source, scene_scale: float) -> int:
    best, best_err = 0, float("inf")
    for i, ds in enumerate(source.level_downsamples):
        err = abs(math.log(max(float(ds), 1e-9) / max(scene_scale, 1e-9)))
        if err < best_err:
            best_err, best = err, i
    return best


def export_dzi(source, out_dir: str | Path, basename: str = "slide",
               tile_size: int = 254, overlap: int = 1, quality: int = 82,
               progress=None) -> Path:
    """Write ``<basename>.dzi``, ``<basename>_files/<level>/<col>_<row>.jpg``
    and an ``index.html`` viewer using OpenSeadragon.

    ``progress(done, total)`` is called after each tile (optional).
    """
    from PIL import Image

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in basename) \
        or "slide"
    W, H = source.dimensions
    if W <= 0 or H <= 0:
        raise ValueError("empty slide")
    max_level = max(0, math.ceil(math.log2(max(W, H))))
    files_dir = out_dir / f"{name}_files"
    # total tile count for progress
    specs_by_level = []
    total = 0
    for level in range(max_level + 1):
        factor = 2 ** (max_level - level)
        lw = max(1, math.ceil(W / factor))
        lh = max(1, math.ceil(H / factor))
        specs = list(_tile_specs(lw, lh, tile_size, overlap))
        specs_by_level.append((level, lw, lh, specs))
        total += len(specs)
    done = 0
    for level, lw, lh, specs in specs_by_level:
        level_dir = files_dir / str(level)
        level_dir.mkdir(parents=True, exist_ok=True)
        sx = W / lw
        sy = H / lh
        src_level = _choose_level(source, max(sx, sy))
        ds = float(source.level_downsamples[src_level])
        for col, row, ox, oy, ow, oh in specs:
            sw = int(max(2, min(1024, round(ow * sx / ds))))
            sh = int(max(2, min(1024, round(oh * sy / ds))))
            arr = source.read_region((ox * sx, oy * sy), src_level,
                                     (sw, sh), -1, 0)
            if arr is None or getattr(arr, "size", 0) == 0:
                rgb = np.full((oh, ow, 3), 255, dtype=np.uint8)
            else:
                a = arr[..., :3].astype(np.float32)
                if arr.shape[-1] >= 4:
                    alpha = arr[..., 3:4].astype(np.float32) / 255.0
                    a = a * alpha + 255.0 * (1.0 - alpha)
                rgb = np.clip(a, 0, 255).astype(np.uint8)
                img = Image.fromarray(rgb, "RGB")
                if img.size != (ow, oh):
                    img = img.resize((ow, oh), Image.Resampling.BILINEAR)
                rgb = np.asarray(img)
            Image.fromarray(rgb, "RGB").save(
                level_dir / f"{col}_{row}.jpg", "JPEG", quality=quality)
            done += 1
            if progress is not None:
                progress(done, total)
    dzi = out_dir / f"{name}.dzi"
    dzi.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<Image TileSize="{tile_size}" Overlap="{overlap}" Format="jpg" '
        'xmlns="http://schemas.microsoft.com/deepzoom/2008">\n'
        f'  <Size Width="{W}" Height="{H}"/>\n'
        '</Image>\n', encoding="utf-8")
    (out_dir / "index.html").write_text(
        "<!doctype html>\n<html><head><meta charset='utf-8'>"
        f"<title>{name} — DZI viewer</title>"
        "<style>html,body,#viewer{width:100%;height:100%;margin:0;"
        "background:#15161a}</style></head><body>"
        "<div id='viewer'></div>"
        "<script src='https://cdn.jsdelivr.net/npm/openseadragon@5/"
        "build/openseadragon/openseadragon.min.js'></script>"
        "<script>OpenSeadragon({id:'viewer',prefixUrl:'"
        "https://cdn.jsdelivr.net/npm/openseadragon@5/build/openseadragon/"
        "images/',showNavigationControl:true,tileSources:'"
        f"{name}.dzi'}});</script></body></html>\n", encoding="utf-8")
    return dzi
