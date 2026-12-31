"""Similar-tissue search using simple colour/texture patch features.

A lightweight, dependency-free alternative to embedding search: every tile of
a coarse grid is described by mean/std RGB, saturation and gradient energy;
the query region is compared with cosine/L2 distance and the closest regions
are returned in level-0 scene coordinates.
"""

from __future__ import annotations

import numpy as np


def patch_features(rgb: np.ndarray) -> np.ndarray:
    """Compact colour/texture descriptor of an H×W×3/4 patch."""
    arr = np.asarray(rgb)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    if arr.ndim != 3 or arr.shape[0] == 0 or arr.shape[1] == 0:
        return np.zeros(10, dtype=np.float32)
    rgb3 = arr[..., :3].astype(np.float32) / 255.0
    mean = rgb3.mean(axis=(0, 1))
    std = rgb3.std(axis=(0, 1))
    sat = float((rgb3.max(axis=-1) - rgb3.min(axis=-1)).mean())
    gray = rgb3.mean(axis=-1)
    if gray.shape[0] > 1 and gray.shape[1] > 1:
        gy, gx = np.gradient(gray)
        grad = float(np.hypot(gx, gy).mean()) * 4.0
    else:
        grad = 0.0
    return np.concatenate([mean, std, [sat, grad]]).astype(np.float32)


def _choose_level(source, scene_size: float) -> int:
    dss = list(source.level_downsamples)
    target = max(1e-6, scene_size / 48.0)
    best = 0
    best_err = float("inf")
    for i, ds in enumerate(dss):
        err = abs(np.log(max(float(ds), 1e-9) / target))
        if err < best_err:
            best_err = err
            best = i
    return best


def _read_patch(source, x: float, y: float, w: float, h: float):
    if w <= 0 or h <= 0:
        return None
    level = _choose_level(source, max(w, h))
    ds = float(source.level_downsamples[level])
    sw = int(max(2, min(256, round(w / ds))))
    sh = int(max(2, min(256, round(h / ds))))
    try:
        arr = source.read_region((x, y), level, (sw, sh), -1, 0)
    except Exception:
        return None
    if arr is None or getattr(arr, "size", 0) == 0:
        return None
    if arr.shape[0] < 2 or arr.shape[1] < 2:
        return None
    return arr


def find_similar_regions(source, query_rect: tuple[float, float, float, float],
                         cols: int = 12, top_k: int = 12,
                         min_std: float = 0.015):
    """Return ``[(x, y, w, h, similarity), ...]`` best-first in scene coords."""
    W, H = source.dimensions
    if W <= 0 or H <= 0:
        return []
    qx, qy, qw, qh = query_rect
    qx0, qy0 = max(0.0, qx), max(0.0, qy)
    qx1, qy1 = min(float(W), qx + qw), min(float(H), qy + qh)
    if qx1 - qx0 < 2 or qy1 - qy0 < 2:
        return []
    qarr = _read_patch(source, qx0, qy0, qx1 - qx0, qy1 - qy0)
    if qarr is None:
        return []
    qf = patch_features(qarr)
    cols = max(1, int(cols))
    rows = max(1, min(24, int(round(cols * H / max(W, 1)))))
    cw, ch = W / cols, H / rows
    feats = []
    for row in range(rows):
        for col in range(cols):
            x0, y0 = col * cw, row * ch
            # Ignore the query cell's own centre to avoid trivial self-match?
            # Keeping it is fine: the caller sees the query region itself first.
            arr = _read_patch(source, x0, y0, cw, ch)
            if arr is None:
                continue
            f = patch_features(arr)
            bright = float(f[0:3].mean())
            if bright > 0.97 or bright < 0.02:
                continue
            if float(f[3:6].mean()) < min_std and bright > 0.90:
                continue  # near-white glass
            dist = float(np.linalg.norm(f - qf))
            feats.append((dist, x0, y0, cw, ch))
    if not feats:
        return []
    feats.sort(key=lambda t: t[0])
    out = []
    for dist, x0, y0, w, h in feats[:max(1, int(top_k))]:
        out.append((float(x0), float(y0), float(w), float(h),
                    1.0 / (1.0 + dist)))
    return out
