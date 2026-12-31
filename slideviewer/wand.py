"""Smart wand: colour-similarity flood fill traced to a simplified polygon."""

from __future__ import annotations

from collections import deque

import numpy as np

from .annotations import douglas_peucker


def _trace_boundary(mask: np.ndarray) -> list[tuple[int, int]]:
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return []
    start = (int(ys[0]), int(xs[0]))
    nei = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]
    h, w = mask.shape

    def fg(p):
        return 0 <= p[0] < h and 0 <= p[1] < w and bool(mask[p])

    boundary = [start]
    cur = start
    b = 6
    for _ in range(min(4 * int(mask.sum()) + 32, 120_000)):
        nxt = None
        for k in range(8):
            idx = (b + k) % 8
            p = (cur[0] + nei[idx][0], cur[1] + nei[idx][1])
            if fg(p):
                nxt, idx = p, idx
                break
        if nxt is None:
            break
        b = (idx - 1) % 8
        if nxt == start and len(boundary) > 1:
            break
        boundary.append(nxt)
        cur = nxt
    return boundary


def wand_polygon(rgb: np.ndarray, seed: tuple[int, int],
                 tolerance: float = 32.0,
                 min_area: int = 12) -> list[list[float]] | None:
    """Flood-fill a colour-similar region around *seed* and trace its outline.

    *rgb* is H×W×3/4 (uint8 or float); returns a closed ring in local pixel
    coordinates, or ``None`` when the region is too small.
    """
    if rgb is None or getattr(rgb, "ndim", 0) not in (2, 3):
        return None
    arr = np.asarray(rgb)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    rgb3 = arr[..., :3].astype(np.float32)
    h, w = rgb3.shape[:2]
    sx, sy = int(seed[0]), int(seed[1])
    if not (0 <= sx < w and 0 <= sy < h):
        return None
    seed_color = rgb3[sy, sx]
    diff = rgb3 - seed_color
    dist2 = np.einsum("ijk,ijk->ij", diff, diff)
    allowed = dist2 <= float(tolerance) ** 2
    if not allowed[sy, sx]:
        return None
    visited = np.zeros((h, w), dtype=bool)
    mask = np.zeros((h, w), dtype=bool)
    stack = [(sx, sy)]
    visited[sy, sx] = True
    while stack:
        x, y = stack.pop()
        mask[y, x] = True
        if x > 0 and allowed[y, x - 1] and not visited[y, x - 1]:
            visited[y, x - 1] = True
            stack.append((x - 1, y))
        if x + 1 < w and allowed[y, x + 1] and not visited[y, x + 1]:
            visited[y, x + 1] = True
            stack.append((x + 1, y))
        if y > 0 and allowed[y - 1, x] and not visited[y - 1, x]:
            visited[y - 1, x] = True
            stack.append((x, y - 1))
        if y + 1 < h and allowed[y + 1, x] and not visited[y + 1, x]:
            visited[y + 1, x] = True
            stack.append((x, y + 1))
    area = int(mask.sum())
    if area < min_area:
        return None
    ys, xs = np.nonzero(mask)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    sub = mask[y0:y1, x0:x1]
    trace = _trace_boundary(sub)
    if len(trace) < 3:
        return None
    if len(trace) > 2500:
        stride = len(trace) // 2500 + 1
        trace = trace[::stride]
    ring = [[float(x0 + x), float(y0 + y)] for y, x in trace]
    ring = douglas_peucker(ring, eps=1.1)
    if len(ring) < 3:
        return None
    ring.append(list(ring[0]))
    return ring
