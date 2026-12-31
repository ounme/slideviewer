"""Built-in extension: train-by-example pixel classifier (QuPath-style).

Workflow mirrors QuPath's beloved pixel classifier:
  1. define classes (e.g. Tissue / Background), activate one,
  2. draw example regions on the slide (rectangles work best) — they join
     the class's sample set automatically,
  3. Train — a softmax regression over per-pixel colour features
     (RGB, H&E colour deconvolution, gray + local mean), fitted off the GUI
     thread,
  4. "Live" paints the classification of every visible tile as an overlay,
     decoded on a worker pool so panning never blocks,
  5. "Create annotations" rasterises a chosen pyramid level (whole level,
     the visible view or a selected annotation), extracts connected-component
     contours and adds them as classified polygons.  A repeated run replaces
     the previous result and is undone in one step.

Classes, samples and the trained model are persisted in
``<slide>.pixelclassifier.json`` next to the slide and restored on reopen.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PySide6.QtCore import (QObject, QPointF, QRectF, QRunnable, Qt,
                            QThreadPool, Signal)
from PySide6.QtGui import (QColor, QImage, QPainter, QPainterPath, QPolygonF)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGraphicsItem,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..annotations import AnnotationObject, douglas_peucker
from ..i18n import tr
from . import Extension, ExtensionAPI

# H&E colour deconvolution stain vectors (normalised RGB), as used by
# standard histology toolkits.
_H = (0.644211353, 0.716556149, 0.266844127)
_E = (0.092789136, 0.954111144, 0.283066177)
_STAIN_MAT = np.array([_H, _E, (1, 1, 1)], dtype=np.float64)  # third: residual
_STAIN_INV = np.linalg.inv(_STAIN_MAT)

N_FEATURES = 7
MAX_SAMPLE_PER_CLASS = 30000

#: Classifier state lives next to the slide, like the vector tile cache.
_CLASSIFIER_SUFFIX = ".pixelclassifier.json"
#: Decoded live-overlay tiles kept in RAM (LRU, not a full flush).
_LIVE_TILE_CACHE = 300


# --------------------------------------------------------------------------
# feature extraction + classifier (pure numpy, unit-testable)
# --------------------------------------------------------------------------

def pixel_features(arr: np.ndarray) -> np.ndarray:
    """(h,w,3) uint8 RGB -> (h*w, N_FEATURES) float32 in sensible ranges."""
    rgb = arr[..., :3].astype(np.float32) / 255.0
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    od = -np.log(rgb + 1.0 / 256.0)
    deconv = od.reshape(-1, 3) @ _STAIN_INV.T
    h_ch = deconv[:, 0].reshape(r.shape)
    e_ch = deconv[:, 1].reshape(r.shape)
    gray = (r + g + b) / 3.0
    pad = np.pad(gray, 1, mode="edge")
    mean3 = sum(pad[dy:dy + gray.shape[0], dx:dx + gray.shape[1]]
                for dy in (0, 1, 2) for dx in (0, 1, 2)) / 9.0
    feats = np.stack([r, g, b, h_ch, e_ch, gray, mean3], axis=-1)
    return feats.reshape(-1, N_FEATURES).astype(np.float32)


def train_softmax(X: np.ndarray, y: np.ndarray, n_classes: int,
                  iters: int = 300, lr: float = 0.5, l2: float = 1e-4):
    """Full-batch softmax regression with momentum. Returns ((F+1), C) W."""
    n, f = X.shape
    mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-6
    Xs = np.hstack([(X - mu) / sd, np.ones((n, 1), dtype=np.float32)])
    W = np.zeros((f + 1, n_classes), dtype=np.float64)
    mom = np.zeros_like(W)
    eye = np.eye(n_classes, dtype=np.float64)[y.astype(np.int64)]
    for _ in range(iters):
        logits = Xs @ W
        logits -= logits.max(axis=1, keepdims=True)
        p = np.exp(logits)
        p /= p.sum(axis=1, keepdims=True)
        grad = Xs.T @ (p - eye) / n + l2 * W
        mom = 0.9 * mom - lr * grad
        W += mom
    return {"W": W, "mu": mu.astype(np.float64), "sd": sd.astype(np.float64)}


def predict_labels(model: dict, X: np.ndarray) -> np.ndarray:
    Xs = np.hstack([(X - model["mu"]) / model["sd"],
                    np.ones((X.shape[0], 1), dtype=np.float32)])
    return (Xs @ model["W"]).argmax(axis=1)


def train_accuracy(model: dict, X: np.ndarray, y: np.ndarray) -> float:
    return float((predict_labels(model, X) == y).mean()) if len(y) else 0.0


def _polygon_mask(geom: dict, x0: int, y0: int, w: int, h: int):
    """Rasterize a Polygon/MultiPolygon into an (h, w) bool mask.

    Samples used to be taken from the whole bbox, so a rectangle drawn around
    a tissue island also trained on the background in the corners.  Holes are
    kept (odd-even fill); ``None`` means the geometry has no usable rings.
    """
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon":
        polys = [coords] if coords else []
    elif gtype == "MultiPolygon":
        polys = coords or []
    else:
        return None
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    added = False
    for poly in polys:
        if not poly:
            continue
        for ring in poly:
            if not ring or len(ring) < 3:
                continue
            qp = QPolygonF([QPointF(float(p[0]) - x0, float(p[1]) - y0)
                            for p in ring])
            path.addPolygon(qp)
            added = True
    if not added:
        return None
    img = QImage(max(1, w), max(1, h), QImage.Format.Format_Grayscale8)
    img.fill(0)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.GlobalColor.white)
    painter.drawPath(path)
    painter.end()
    stride = img.bytesPerLine()
    raw = np.frombuffer(img.constBits(), dtype=np.uint8)
    if raw.size < stride * h:
        return None
    return raw[: stride * h].reshape(h, stride)[:, :w] > 0


def _geometry_bounds(geom: dict):
    """(x0, y0, x1, y1) over every ring of a Polygon/MultiPolygon."""
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon":
        rings = coords or []
    elif gtype == "MultiPolygon":
        rings = [ring for poly in (coords or []) if poly
                 for ring in poly if ring]
    else:
        return None
    xs = [float(p[0]) for ring in rings for p in ring]
    ys = [float(p[1]) for ring in rings for p in ring]
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------------------
# raster -> polygons
# --------------------------------------------------------------------------

def label_components(mask: np.ndarray):
    """Two-pass union-find labeling of a bool mask -> (int32 labels, count)."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    parent = [0]

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    ys, xs = np.nonzero(mask)
    nxt = 0
    for y, x in zip(ys.tolist(), xs.tolist()):
        up = int(labels[y - 1, x]) if y > 0 else 0
        lf = int(labels[y, x - 1]) if x > 0 else 0
        if up == 0 and lf == 0:
            nxt += 1
            parent.append(nxt)
            labels[y, x] = nxt
        elif up and lf and up != lf:
            ra, rb = find(up), find(lf)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
            labels[y, x] = min(ra, rb)
        else:
            labels[y, x] = up or lf
    remap: dict[int, int] = {}
    out = np.zeros((h, w), dtype=np.int32)
    for y, x in zip(ys.tolist(), xs.tolist()):
        r = find(int(labels[y, x]))
        if r not in remap:
            remap[r] = len(remap) + 1
        out[y, x] = remap[r]
    return out, len(remap)


def trace_boundary(mask: np.ndarray) -> list[tuple[int, int]]:
    """Moore-neighbour boundary trace. Returns [(y, x), ...] or []."""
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
    b = 6  # entered from the west
    for _ in range(min(4 * int(mask.sum()) + 32, 150_000)):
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


def _ring_from_trace(trace, x0: int, y0: int, ds: float,
                     origin: tuple[float, float]):
    """Trace pixels relative to (x0, y0) -> simplified, closed scene ring."""
    if len(trace) < 3:
        return None
    if len(trace) > 4000:  # pre-decimate very long raster boundaries
        stride = len(trace) // 4000 + 1
        trace = trace[::stride]
    ox, oy = origin
    ring = [[float((x0 + x) * ds) + ox, float((y0 + y) * ds) + oy]
            for y, x in trace]
    ring = douglas_peucker(ring, eps=max(ds, 1.0))
    if len(ring) < 3:
        return None
    ring.append(ring[0])
    return ring


def _ring_area(ring) -> float:
    """Signed shoelace area (used to keep hole winding opposite to outer)."""
    area = 0.0
    for i in range(len(ring) - 1):
        x0, y0 = ring[i]
        x1, y1 = ring[i + 1]
        area += x0 * y1 - x1 * y0
    return area * 0.5


def _hole_rings(comp: np.ndarray, x0: int, y0: int, ds: float,
                min_area_px: int, origin: tuple[float, float]) -> list:
    """Interior background components of one foreground component.

    ``trace_boundary`` alone loses holes; tracing every background pocket not
    connected to the crop border preserves them as GeoJSON interior rings
    (oriented opposite to the outer ring for the WindingFill renderer).
    """
    padded = np.pad(comp, 1, constant_values=False)
    labels, count = label_components(~padded)
    if count <= 1:
        return []
    exterior = int(labels[0, 0])
    sizes = np.bincount(labels.ravel(), minlength=count + 1)
    min_hole = max(4, min_area_px // 4)
    holes = []
    for lab in range(1, count + 1):
        if lab == exterior or int(sizes[lab]) < min_hole:
            continue
        hmask = labels == lab
        ys, xs = np.nonzero(hmask)
        hy0, hx0 = int(ys.min()), int(xs.min())
        hy1, hx1 = int(ys.max()) + 1, int(xs.max()) + 1
        trace = trace_boundary(hmask[hy0:hy1, hx0:hx1])
        ring = _ring_from_trace(trace, x0 + hx0 - 1, y0 + hy0 - 1,
                                ds, origin)
        if ring is not None:
            holes.append(ring)
    return holes


def mask_to_regions(mask: np.ndarray, ds: float, min_area_px: int,
                    max_polys: int = 1000,
                    origin: tuple[float, float] = (0.0, 0.0)
                    ) -> list[tuple[list[tuple[float, float]], list]]:
    """Connected components -> ``[(outer_ring, [hole_rings...]), ...]``.

    Rings are in scene coordinates (``origin`` offsets a sub-region ROI).
    Holes are preserved for Polygon geometries with interior rings.
    """
    fg = int(mask.sum())
    if fg == 0:
        return []
    if fg > 120_000:  # keep labeling interactive: majority downsample x2
        h2, w2 = mask.shape[0] // 2, mask.shape[1] // 2
        if h2 and w2:
            # ROI reads can have odd dimensions; crop before the 2x reshape
            m = mask[:h2 * 2, :w2 * 2].reshape(h2, 2, w2, 2).mean(
                axis=(1, 3)) >= 0.5
            return mask_to_regions(m, ds * 2, max(1, min_area_px // 4),
                                   max_polys, origin)
    labels, count = label_components(mask)
    areas = []
    for lab in range(1, count + 1):
        comp = labels == lab
        area = int(comp.sum())
        if area >= min_area_px:
            areas.append((area, lab))
    areas.sort(reverse=True)
    regions = []
    for area, lab in areas[:max_polys]:
        comp = labels == lab
        ys, xs = np.nonzero(comp)
        y0, x0 = int(ys.min()), int(xs.min())
        y1, x1 = int(ys.max()) + 1, int(xs.max()) + 1
        sub = comp[y0:y1, x0:x1]
        ring = _ring_from_trace(trace_boundary(sub), x0, y0, ds, origin)
        if ring is None:
            continue
        holes = _hole_rings(sub, x0, y0, ds, min_area_px, origin)
        outer_sign = _ring_area(ring) > 0
        fixed_holes = []
        for hole in holes:
            if (_ring_area(hole) > 0) == outer_sign:
                hole = list(reversed(hole))
            fixed_holes.append(hole)
        regions.append((ring, fixed_holes))
    return regions


def mask_to_polygons(mask: np.ndarray, ds: float, min_area_px: int,
                     max_polys: int = 1000,
                     origin: tuple[float, float] = (0.0, 0.0)
                     ) -> list[list[tuple[float, float]]]:
    """Connected components of a bool level-mask -> scene-px outer rings.

    ``origin`` is the scene-pixel offset of the mask's top-left corner, so a
    mask read from a sub-region (ROI) still produces whole-slide coordinates.
    Use :func:`mask_to_regions` when holes are needed.
    """
    return [outer for outer, _holes in mask_to_regions(
        mask, ds, min_area_px, max_polys, origin)]


# --------------------------------------------------------------------------
# live overlay
# --------------------------------------------------------------------------

def _classify_tile(arr: np.ndarray, model: dict, colors: list[QColor],
                   span: int) -> QImage | None:
    """Colour one level tile from a trained model (pure, thread-safe)."""
    if arr is None or arr.size == 0:
        return None
    if arr.ndim != 3 or arr.shape[0] != span or arr.shape[1] != span:
        canvas = np.zeros((span, span, 3), dtype=np.uint8)
        h = min(span, arr.shape[0])
        w = min(span, arr.shape[1])
        canvas[:h, :w] = arr[:h, :w, :3]
        arr = canvas
    labels = predict_labels(model, pixel_features(arr)).reshape(span, span)
    img = QImage(span, span, QImage.Format.Format_ARGB32)
    img.fill(0)
    bits = np.frombuffer(img.bits(), dtype=np.uint8).reshape(span, span, 4)
    for ci, color in enumerate(colors):
        m = labels == ci
        if not m.any():
            continue
        bits[..., 0][m] = color.blue()
        bits[..., 1][m] = color.green()
        bits[..., 2][m] = color.red()
        bits[..., 3][m] = 110
    return img


class _CallRelay(QObject):
    """Queued bridge from a worker signal to a plain Python callable.

    QGraphicsItem and Extension are not QObjects, so connecting a worker
    signal straight to their bound methods would run the slot on the worker
    thread.  The relay lives on the GUI thread and forwards there.
    """

    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def deliver(self, *args) -> None:
        fn = self._fn
        if fn is not None:
            fn(*args)

    def detach(self) -> None:
        self._fn = None


class _TileSignals(QObject):
    ready = Signal(int, object, object)  # token, key, QImage|None


class _TileTask(QRunnable):
    """Classify one visible tile off the GUI thread."""

    def __init__(self, token: int, key: tuple, model: dict,
                 colors: list[QColor], src, level: int, tx: int, ty: int,
                 span: int, signals: _TileSignals) -> None:
        super().__init__()
        self._token = token
        self._key = key
        self._model = model
        self._colors = colors
        self._src = src
        self._level = level
        self._tx = tx
        self._ty = ty
        self._span = span
        self._signals = signals

    def run(self) -> None:
        try:
            ds = float(self._src.level_downsamples[self._level])
            arr = self._src.read_region(
                (self._tx * self._span * ds, self._ty * self._span * ds),
                self._level, (self._span, self._span))
            img = _classify_tile(arr, self._model, self._colors, self._span)
        except Exception:
            img = None
        try:
            self._signals.ready.emit(self._token, self._key, img)
        except RuntimeError:
            pass  # overlay gone while the tile was in flight


class ClassifierOverlay(QGraphicsItem):
    """Paints the classification of visible tiles, decoded off-thread."""

    def __init__(self, view, tile_size: int) -> None:
        super().__init__()
        self._view = view
        self._tile = tile_size
        self._model = None
        self._colors: list[QColor] = []
        self._version = 0
        self._cache: OrderedDict = OrderedDict()
        self._inflight: set = set()
        self._token = 0
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(2)
        self._signals = _TileSignals()
        self._relay = _CallRelay(self._deliver)
        self._signals.ready.connect(self._relay.deliver)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def set_classifier(self, model, colors) -> None:
        new_colors = [QColor(*c) for c in colors]
        if self._model is model and [
                c.rgba() for c in self._colors] == [
                c.rgba() for c in new_colors]:
            return  # tab switch: keep the per-band tile cache
        self._model = model
        self._colors = new_colors
        self._version += 1
        self._token += 1
        self._cache.clear()
        self._inflight.clear()
        src = self._view.slide_source
        if src is not None:
            w, h = src.dimensions
            self.prepareGeometryChange()
            self._bounds = QRectF(0, 0, w, h)
        self.update()

    def clear_classifier(self) -> None:
        self._model = None
        self._cache.clear()
        self._inflight.clear()
        self._token += 1
        self.update()

    def shutdown(self) -> None:
        self._model = None
        self._token += 1
        self._cache.clear()
        self._inflight.clear()
        try:
            self._relay.detach()
        except (RuntimeError, SystemError):
            pass
        try:
            self._signals.ready.disconnect(self._relay.deliver)
        except (RuntimeError, TypeError, SystemError):
            pass
        try:
            self._pool.clear()
        except (RuntimeError, SystemError):
            pass

    _bounds = QRectF()

    def boundingRect(self):  # noqa: N802
        return self._bounds

    def _tile_image(self, level: int, tx: int, ty: int) -> QImage | None:
        src = self._view.slide_source
        if src is None or self._model is None:
            return None
        key = (level, tx, ty, self._version)
        img = self._cache.get(key)
        if img is not None:
            self._cache.move_to_end(key)
            return img
        if key not in self._inflight:
            self._inflight.add(key)
            self._pool.start(_TileTask(
                self._token, key, self._model, self._colors, src,
                level, tx, ty, self._tile, self._signals))
        return None

    def _deliver(self, token: int, key: tuple, img) -> None:
        self._inflight.discard(key)
        if token != self._token:
            return  # a newer model/source superseded this tile
        if img is not None:
            self._cache[key] = img
            while len(self._cache) > _LIVE_TILE_CACHE:
                self._cache.popitem(last=False)
            self.update()

    def paint(self, painter, option, widget=None) -> None:
        if self._model is None:
            return
        src = self._view.slide_source
        item = getattr(self._view, "slide_item", None)
        if src is None or item is None:
            return
        exposed = self._view.mapToScene(
            self._view.viewport().rect()).boundingRect()
        # classify at the CURRENT pyramid level, like the slide itself:
        # at an overview only a handful of coarse tiles are visible
        level = item._level
        ds = float(src.level_downsamples[level])
        span_scene = self._tile * ds
        tx0, ty0 = max(0, int(exposed.left() // span_scene)), max(0, int(exposed.top() // span_scene))
        tx1 = int(exposed.right() // span_scene)
        ty1 = int(exposed.bottom() // span_scene)
        painter.save()
        painter.resetTransform()
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                img = self._tile_image(level, tx, ty)
                if img is None:
                    continue
                tl = self._view.mapFromScene(QPointF(tx * span_scene, ty * span_scene))
                br = self._view.mapFromScene(QPointF((tx + 1) * span_scene,
                                                     (ty + 1) * span_scene))
                painter.drawImage(QRectF(int(round(tl.x())), int(round(tl.y())),
                                   int(round(br.x() - tl.x())),
                                   int(round(br.y() - tl.y()))), img)
        painter.restore()


# --------------------------------------------------------------------------
# background training
# --------------------------------------------------------------------------

class _TrainSignals(QObject):
    done = Signal(int, object, object)  # token, view, payload


class _TrainTask(QRunnable):
    """Fit the softmax regression away from the GUI thread."""

    def __init__(self, token: int, view, X: np.ndarray, y: np.ndarray,
                 n_classes: int, counts: list[int],
                 signals: _TrainSignals) -> None:
        super().__init__()
        self._token = token
        self._view = view
        self._X = X
        self._y = y
        self._n = n_classes
        self._counts = counts
        self._signals = signals

    def run(self) -> None:
        try:
            X, y, n = self._X, self._y, self._n
            rng = np.random.default_rng(0)
            val_mask = np.zeros(len(y), dtype=bool)
            # Stratified hold-out per class: report accuracy on pixels the
            # model did NOT train on, not the usual 100% on the training set.
            for cls in np.unique(y):
                idx = np.flatnonzero(y == cls)
                if len(idx) < 5:
                    continue
                take = max(1, int(round(len(idx) * 0.2)))
                val_mask[rng.choice(idx, take, replace=False)] = True
            train_mask = ~val_mask
            if (val_mask.any() and train_mask.sum() >= 2
                    and len(np.unique(y[train_mask])) >= 2):
                model = train_softmax(X[train_mask], y[train_mask], n)
                acc = train_accuracy(model, X[val_mask], y[val_mask])
            else:
                # Too few samples to hold anything out: fall back to the
                # training accuracy and say so through the same number.
                model = train_softmax(X, y, n)
                acc = train_accuracy(model, X, y)
            payload = {"model": model, "acc": acc,
                       "counts": self._counts, "error": None}
        except Exception as exc:  # keep the panel alive on a bad sample set
            payload = {"model": None, "acc": 0.0,
                       "counts": self._counts, "error": str(exc)}
        try:
            self._signals.done.emit(self._token, self._view, payload)
        except RuntimeError:
            pass


# --------------------------------------------------------------------------
# extension
# --------------------------------------------------------------------------

_CLASS_COLORS = [(230, 85, 85), (85, 170, 100), (90, 130, 230), (240, 190, 70),
                 (170, 100, 220), (60, 180, 180)]


class _ViewState:
    """Per-document classifier state.

    A tab owns its slide, classes, samples and trained model; switching tabs
    must neither drop the model nor leave the live overlay in the old scene.
    State is persisted next to the slide so a restart resumes where it was.
    """

    __slots__ = ("view", "overlay", "source", "model", "train_text",
                 "train_kind", "train_args", "live",
                 "level", "levels_filled", "classes", "persist_path",
                 "loaded", "active_class_id", "file_loaded", "legacy_checked",
                 "conn_ready", "conn_destroyed")

    def __init__(self, view, overlay) -> None:
        self.view = view
        self.overlay = overlay
        self.source = None
        self.model = None
        self.train_text = "no model yet"
        self.train_kind = "none"
        self.train_args: dict = {}
        self.live = False
        self.level = None
        self.levels_filled = False
        self.classes: list[dict] = []
        self.persist_path: Path | None = None
        self.loaded = False
        self.active_class_id: str | None = None
        self.file_loaded = False
        self.legacy_checked = False
        self.conn_ready = None
        self.conn_destroyed = None


class PixelClassifierExtension(Extension):
    id = "slideviewer.pixel-classifier"
    name = "Pixel Classifier"
    version = "1.1"
    description = ("Train-by-example tissue classification (QuPath-style): "
                   "draw sample regions per class, train, watch the live "
                   "overlay, convert to annotations. Classes and the trained "
                   "model are saved next to the slide and restored on reopen.")

    def __init__(self) -> None:
        super().__init__()
        self._classes: list[dict] = []
        self._states: dict = {}
        self._levels_view = None  # document whose levels fill the chooser
        # aliases of the ACTIVE tab's state (kept for the panel code)
        self._model = None
        self._overlay = None
        self._panel = None
        self._classes_view = None
        self._classes_id = None
        self._creating = False
        self._training = False
        self._train_token = 0
        self._train_pool = QThreadPool()
        self._train_pool.setMaxThreadCount(1)
        self._train_signals = _TrainSignals()
        self._train_relay = _CallRelay(self._on_train_done)
        self._train_signals.done.connect(self._train_relay.deliver)
        self._slide_hook_off = None

    # -- lifecycle -----------------------------------------------------------
    def activate(self, api: ExtensionAPI) -> None:
        self.api = api
        self._panel = self._build_panel()
        api.add_sidebar_tab(self.id, tr("Pixel clf."), self._panel)
        self._slide_hook_off = api.on_slide_changed(self._on_slide_changed)
        self._sync_view(api.view)
        api.status(tr("Pixel Classifier enabled — add classes, draw samples, Train"))

    def _set_train_status(self, state, kind: str, **args) -> None:
        state.train_kind = kind
        state.train_args = args
        state.train_text = self._train_text(state)

    def _train_text(self, state) -> str:
        kind = getattr(state, "train_kind", "none")
        args = getattr(state, "train_args", {}) or {}
        if kind == "restored":
            return tr("restored model · {count} classes",
                      count=args.get("count", 0))
        if kind == "need":
            return tr("need samples for at least 2 classes (counts: {counts})",
                      counts=args.get("counts"))
        if kind == "training":
            return tr("training on {pixels} pixels…",
                      pixels=args.get("pixels", ""))
        if kind == "failed":
            return tr("training failed: {error}",
                      error=args.get("error", ""))
        if kind == "classes_changed":
            return tr("classes changed — retrain")
        if kind == "classes_changed_training":
            return tr("classes changed during training — retrain")
        if kind == "trained":
            return tr("train acc {acc} · pixels/class {counts}",
                      acc=args.get("acc", ""), counts=args.get("counts"))
        return tr("no model yet")

    def retranslate(self) -> None:
        """Apply the active language to the extension panel and state text."""
        if self.api is not None:
            self.api.set_sidebar_tab_title(self.id, tr("Pixel clf."))
        if self._panel is None:
            return
        self._hint_label.setText(tr(
            "1) Add classes, activate one\n"
            "2) Draw rectangles on the slide as its samples\n"
            "3) Train, toggle the live overlay\n"
            "4) Create annotations from the classification\n"
            "Classes and the model are saved next to the slide."))
        self._add_btn.setText(tr("Add class"))
        self._del_btn.setText(tr("Delete class"))
        self._capture_btn.setText(
            tr("Capture: on") if self._capture_btn.isChecked()
            else tr("Capture: off"))
        self._train_btn.setText(tr("Train"))
        self._live.setText(tr("Live classification overlay"))
        self._run_label.setText(tr("Run on:"))
        self._point_label.setText(tr("Point patch:"))
        for data, key in (("visible", "Visible view"),
                          ("selected", "Selected annotation"),
                          ("whole", "Whole level")):
            idx = self._roi.findData(data)
            if idx >= 0:
                self._roi.setItemText(idx, tr(key))
        self._level_label.setText(tr("Level:"))
        self._min_label.setText(tr("Min µm²:"))
        self._create_btn.setText(
            tr("Create annotations from classification"))
        for state in self._states.values():
            state.train_text = self._train_text(state)
        state = self._current_state() if self.api is not None else None
        if state is not None:
            self._train_label.setText(state.train_text)

    def deactivate(self) -> None:
        if self.api is None:
            return
        self._train_token += 1
        self._training = False
        try:
            self._train_pool.clear()
        except RuntimeError:
            pass
        self._set_capture(None)
        if self._slide_hook_off is not None:
            try:
                self._slide_hook_off()
            except (RuntimeError, ValueError):
                pass
            self._slide_hook_off = None
        for state in list(self._states.values()):
            self._disconnect_state(state)
            self._remove_overlay(state)
        self._states.clear()
        self._levels_view = None
        self.api.remove_sidebar_tab(self.id)
        self._overlay = None
        self._panel = None
        self._model = None
        self._classes = []
        self._classes_view = None
        self._classes_id = None
        self.api = None

    def _disconnect_state(self, state) -> None:
        """Drop the view->extension signal connections for one document."""
        view = state.view
        for attr, signal in (("conn_ready", "readyChanged"),
                             ("conn_destroyed", "destroyed")):
            cb = getattr(state, attr, None)
            if cb is None:
                continue
            try:
                getattr(view, signal).disconnect(cb)
            except (RuntimeError, TypeError, SystemError):
                pass
            setattr(state, attr, None)

    def _remove_overlay(self, state) -> None:
        try:
            state.overlay.shutdown()
        except (RuntimeError, SystemError):
            pass
        try:
            scene = state.overlay.scene()
            if scene is not None:
                scene.removeItem(state.overlay)
        except RuntimeError:  # tab/scene already gone
            pass

    def _on_view_destroyed(self, view) -> None:
        state = self._states.pop(view, None)
        if state is not None:
            self._disconnect_state(state)
            try:
                state.overlay.shutdown()
            except (RuntimeError, SystemError):
                pass
            if self._overlay is state.overlay:
                self._overlay = None
                self._model = None
            if self._classes_view is view:
                self._classes_view = None
                self._classes_id = None

    def _current_state(self):
        if self.api is None:
            return None
        return self._states.get(self.api.view)

    def _view_path(self, view):
        if self.api is None:
            return None
        for doc in getattr(self.api.window, "_docs", []):
            if doc.view is view and doc.path is not None:
                return Path(doc.path)
        store = view.annotation_store
        sp = getattr(store, "slide_path", None) if store is not None else None
        return Path(sp) if sp else None

    # -- persisted state ------------------------------------------------------
    @staticmethod
    def _valid_classes(raw) -> list[dict] | None:
        if not isinstance(raw, list) or not raw:
            return None
        out = []
        for entry in raw:
            if not isinstance(entry, dict):
                return None
            cid = str(entry.get("id") or "").strip()
            name = str(entry.get("name") or "").strip()
            color = entry.get("color")
            if not cid or not name or not isinstance(color, (list, tuple)) \
                    or len(color) != 3:
                return None
            try:
                color = tuple(int(v) for v in color)
            except (TypeError, ValueError):
                return None
            out.append({"id": cid, "name": name, "color": color})
        return out

    @staticmethod
    def _model_from_doc(raw, n_classes: int) -> dict | None:
        if not isinstance(raw, dict):
            return None
        try:
            W = np.asarray(raw["W"], dtype=np.float64)
            mu = np.asarray(raw["mu"], dtype=np.float64)
            sd = np.asarray(raw["sd"], dtype=np.float64)
        except (KeyError, TypeError, ValueError):
            return None
        if (W.ndim != 2 or W.shape[1] != n_classes
                or W.shape[0] != mu.size + 1 or sd.size != mu.size
                or mu.size != N_FEATURES):
            return None
        if not (np.isfinite(W).all() and np.isfinite(mu).all()
                and np.isfinite(sd).all()):
            return None
        return {"W": W, "mu": mu, "sd": sd}

    @staticmethod
    def _classes_from_store(store) -> list[dict] | None:
        if store is None:
            return None
        out = []
        for sid, aset in store.sets.items():
            if sid.startswith("pc:") and len(sid) > 3:
                out.append({"id": sid[3:], "name": aset.name,
                            "color": tuple(aset.rgb())})
        return out or None

    def _load_classifier(self, state, path, store) -> None:
        state.persist_path = path
        classes = None
        model = None
        live = False
        file_loaded = False
        if path is not None:
            fp = Path(str(path) + _CLASSIFIER_SUFFIX)
            if fp.is_file():
                try:
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    doc = None
                if isinstance(doc, dict):
                    classes = self._valid_classes(doc.get("classes"))
                    if classes:
                        file_loaded = True
                        model = self._model_from_doc(
                            doc.get("model"), len(classes))
                        live = bool(doc.get("live")) and model is not None
        if not classes:
            # upgrade path: recover the classes a previous version left in
            # the sidecar as ``pc:`` sample sets (their ids are the class ids)
            classes = self._classes_from_store(store)
        if not classes:
            classes = self._default_classes()
        state.classes = classes
        state.model = model
        state.live = live
        state.file_loaded = file_loaded
        state.legacy_checked = file_loaded or store is not None
        if model is not None:
            self._set_train_status(state, "restored", count=len(classes))
        else:
            self._set_train_status(state, "none")
        state.active_class_id = classes[0]["id"] if classes else None
        state.loaded = True
        self._ensure_sets(store, classes)

    def _save_classifier(self, state) -> None:
        path = state.persist_path
        if path is None or self.api is None:
            return
        doc = {
            "version": 1,
            "classes": [{"id": c["id"], "name": c["name"],
                         "color": list(c["color"])} for c in state.classes],
            "live": bool(state.live),
            "model": None,
        }
        if state.model is not None:
            try:
                doc["model"] = {
                    "W": state.model["W"].tolist(),
                    "mu": state.model["mu"].tolist(),
                    "sd": state.model["sd"].tolist(),
                }
            except (AttributeError, TypeError):
                doc["model"] = None
        try:
            Path(str(path) + _CLASSIFIER_SUFFIX).write_text(
                json.dumps(doc, indent=1), encoding="utf-8")
        except OSError as exc:
            self.api.status(
                tr("Pixel Classifier: could not save state ({error})",
                   error=exc), 8000)

    # -- view binding ---------------------------------------------------------
    def _sync_view(self, view) -> None:
        """Bind the panel and a live overlay to ``view`` (a document tab)."""
        if self.api is None or view is None:
            return
        state = self._states.get(view)
        if state is None:
            from ..viewport import TILE_SIZE
            overlay = ClassifierOverlay(view, TILE_SIZE)
            overlay.setZValue(5.0)  # above the slide, below annotations
            view._scene.addItem(overlay)
            state = _ViewState(view, overlay)
            self._states[view] = state
            ready_cb = lambda _ready, v=view: self._sync_view(v)
            destroyed_cb = lambda *_args, v=view: self._on_view_destroyed(v)
            view.readyChanged.connect(ready_cb)
            view.destroyed.connect(destroyed_cb)
            state.conn_ready = ready_cb
            state.conn_destroyed = destroyed_cb

        src = view.slide_source
        path = self._view_path(view)
        if src is not state.source or path != state.persist_path:
            # a view can start empty and then load a slide; a model trained
            # on another image must never classify this one
            state.source = src
            state.model = None
            self._set_train_status(state, "none")
            state.levels_filled = False
            state.level = None
            state.loaded = False
            state.classes = []
            state.active_class_id = None
            state.live = False
        store = view.annotation_store
        if not state.loaded:
            self._load_classifier(state, path, store)
        elif store is not None:
            self._ensure_sets(store, state.classes)
        if (store is not None and state.loaded and not state.file_loaded
                and not state.legacy_checked):
            # the sidecar can arrive after the first readyChanged(False);
            # recover the classes its ``pc:`` sets describe exactly once
            recovered = self._classes_from_store(store)
            if recovered:
                state.classes = recovered
                state.active_class_id = recovered[0]["id"]
                self._ensure_sets(store, recovered)
            state.legacy_checked = True
        if store is not None:
            for c in state.classes:
                aset = store.sets.get(f"pc:{c['id']}")
                if aset is not None:
                    aset.name = c["name"]

        if src is None:
            state.overlay.clear_classifier()
            state.overlay.setVisible(False)
        else:
            if state.model is not None:
                state.overlay.set_classifier(
                    state.model, [c["color"] for c in state.classes])
            else:
                state.overlay.clear_classifier()
            state.overlay.setVisible(
                bool(state.live and state.model is not None))

        if view is not self.api.view:
            return  # background tab finished loading: panel stays on active
        self._overlay = state.overlay
        self._model = state.model
        self._classes = state.classes
        if (self._classes_view is not view
                or self._classes_id != id(state.classes)):
            self._classes_view = view
            self._classes_id = id(state.classes)
            self._populate_class_list(state.classes, state.active_class_id)
        self._sync_levels(state)
        self._live.blockSignals(True)
        self._live.setChecked(state.live)
        self._live.blockSignals(False)
        self._train_label.setText(state.train_text)
        if self._capture_btn.isChecked():
            self._set_capture(self._active_class())

    def _sync_levels(self, state) -> None:
        """Populate/restore the level chooser without losing the choice."""
        if state.view.slide_source is None:
            self._level.blockSignals(True)
            self._level.clear()
            self._level.blockSignals(False)
            self._levels_view = None
            state.levels_filled = False
            state.level = None
            return
        if self._levels_view is not state.view or not state.levels_filled:
            # the combo is shared by all tabs: refill when the owner changes
            self._fill_levels(state)
        elif state.level is not None:
            idx = self._level.findData(state.level)
            if idx >= 0:
                self._level.blockSignals(True)
                self._level.setCurrentIndex(idx)
                self._level.blockSignals(False)

    def _on_slide_changed(self) -> None:
        self._sync_view(self.api.view if self.api is not None else None)

    # -- panel -----------------------------------------------------------------
    def _build_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        hint = QLabel(tr(
            "1) Add classes, activate one\n"
            "2) Draw rectangles on the slide as its samples\n"
            "3) Train, toggle the live overlay\n"
            "4) Create annotations from the classification\n"
            "Classes and the model are saved next to the slide."))
        self._hint_label = hint
        hint.setStyleSheet("color:#9aa0a8;")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self._class_list = QListWidget()
        self._class_list.setMaximumHeight(150)
        lay.addWidget(self._class_list)
        row = QHBoxLayout()
        add = QPushButton(tr("Add class"))
        self._add_btn = add
        add.clicked.connect(
            lambda: self._add_class(tr("class {n}", n=len(self._classes) + 1)))
        row.addWidget(add)
        self._del_btn = QPushButton(tr("Delete class"))
        self._del_btn.setEnabled(False)
        self._del_btn.clicked.connect(self._delete_class)
        row.addWidget(self._del_btn)
        lay.addLayout(row)

        row_cap = QHBoxLayout()
        self._capture_btn = QPushButton(tr("Capture: off"))
        self._capture_btn.setCheckable(True)
        self._capture_btn.toggled.connect(self._on_capture_toggled)
        row_cap.addWidget(self._capture_btn)
        train = QPushButton(tr("Train"))
        train.clicked.connect(self._train)
        self._train_btn = train
        row_cap.addWidget(train)
        lay.addLayout(row_cap)
        self._train_label = QLabel(tr("no model yet"))
        self._train_label.setStyleSheet("color:#9aa0a8;")
        self._train_label.setWordWrap(True)
        lay.addWidget(self._train_label)

        self._live = QCheckBox(tr("Live classification overlay"))
        self._live.toggled.connect(self._on_live_toggled)
        lay.addWidget(self._live)

        row_roi = QHBoxLayout()
        self._run_label = QLabel(tr("Run on:"))
        row_roi.addWidget(self._run_label)
        self._roi = QComboBox()
        self._roi.addItem(tr("Visible view"), "visible")
        self._roi.addItem(tr("Selected annotation"), "selected")
        self._roi.addItem(tr("Whole level"), "whole")
        row_roi.addWidget(self._roi)
        lay.addLayout(row_roi)

        row2 = QHBoxLayout()
        self._level_label = QLabel(tr("Level:"))
        row2.addWidget(self._level_label)
        self._level = QComboBox()
        row2.addWidget(self._level)
        self._min_label = QLabel(tr("Min µm²:"))
        row2.addWidget(self._min_label)
        self._min_area = QSpinBox()
        self._min_area.setRange(10, 1_000_000)
        self._min_area.setValue(500)
        self._min_area.setSingleStep(100)
        row2.addWidget(self._min_area)
        lay.addLayout(row2)

        row3 = QHBoxLayout()
        self._point_label = QLabel(tr("Point patch:"))
        row3.addWidget(self._point_label)
        self._point_size = QComboBox()
        for size in (3, 5, 7):
            self._point_size.addItem(f"{size}×{size}", size)
        self._point_size.setCurrentIndex(0)
        row3.addWidget(self._point_size)
        row3.addStretch(1)
        lay.addLayout(row3)

        create = QPushButton(tr("Create annotations from classification"))
        create.clicked.connect(self._create_annotations)
        self._create_btn = create
        lay.addWidget(create)
        self._progress = QProgressBar()
        self._progress.setVisible(False)
        lay.addWidget(self._progress)
        lay.addStretch(1)

        self._class_list.itemChanged.connect(self._on_class_renamed)
        self._class_list.currentRowChanged.connect(
            self._on_active_class_changed)
        self._level.currentIndexChanged.connect(self._on_level_changed)
        return w

    def _default_classes(self) -> list[dict]:
        return [self._new_class(tr("Tissue"), 0),
                self._new_class(tr("Background"), 1)]

    @staticmethod
    def _new_class(name: str, idx: int) -> dict:
        return {"id": f"c{uuid.uuid4().hex[:10]}", "name": name,
                "color": _CLASS_COLORS[idx % len(_CLASS_COLORS)]}

    def _populate_class_list(self, classes, selected_id=None) -> None:
        self._class_list.blockSignals(True)
        self._class_list.clear()
        for c in classes:
            item = QListWidgetItem(f"■ {c['name']}")
            item.setForeground(QColor(*c["color"]))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
            item.setData(Qt.ItemDataRole.UserRole, c["id"])
            self._class_list.addItem(item)
        idx = 0
        if selected_id is not None:
            for i in range(self._class_list.count()):
                if self._class_list.item(i).data(
                        Qt.ItemDataRole.UserRole) == selected_id:
                    idx = i
                    break
        if self._class_list.count():
            self._class_list.setCurrentRow(idx)
        self._class_list.blockSignals(False)
        self._update_class_buttons()
        state = self._current_state()
        if state is not None and self._class_list.currentItem() is not None:
            state.active_class_id = self._class_list.currentItem().data(
                Qt.ItemDataRole.UserRole)

    def _update_class_buttons(self) -> None:
        if getattr(self, "_del_btn", None) is not None:
            self._del_btn.setEnabled(len(self._classes) > 1)

    def _add_class(self, name: str) -> None:
        idx = len(self._classes)
        cls = self._new_class(name, idx)
        self._classes.append(cls)
        item = QListWidgetItem(f"■ {name}")
        item.setForeground(QColor(*cls["color"]))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        item.setData(Qt.ItemDataRole.UserRole, cls["id"])
        self._class_list.addItem(item)
        self._class_list.setCurrentRow(self._class_list.count() - 1)
        self._update_class_buttons()
        state = self._current_state()
        if state is not None:
            state.classes = self._classes
            state.active_class_id = cls["id"]
            state.loaded = True
            state.legacy_checked = True
            self._invalidate_model_if_class_count_changed(state)
            self._save_classifier(state)
        self._ensure_sets()

    def _invalidate_model_if_class_count_changed(self, state) -> None:
        model = state.model
        if model is None or model["W"].shape[1] == len(self._classes):
            return
        # The saved softmax has one column per old class.  Silently keeping it
        # made the next open discard the model; require a retrain explicitly.
        state.model = None
        state.live = False
        self._set_train_status(state, "classes_changed")
        try:
            state.overlay.clear_classifier()
            state.overlay.setVisible(False)
        except RuntimeError:
            pass
        if state.view is getattr(self.api, "view", None):
            self._model = None
            self._train_label.setText(state.train_text)

    def _delete_class(self, confirm: bool = True) -> None:
        """Remove the selected class and its sample/result annotations."""
        state = self._current_state()
        if self.api is None or state is None:
            return
        item = self._class_list.currentItem()
        if item is None or not self._classes:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        idx = next((i for i, c in enumerate(self._classes)
                    if c["id"] == cid), -1)
        if idx < 0:
            return
        cls = self._classes[idx]
        if len(self._classes) <= 1:
            self.api.status(
                tr("Pixel Classifier: keep at least one class"), 6000)
            return
        if confirm:
            ans = QMessageBox.question(
                self._panel,
                tr("Delete class"),
                tr("Delete class '{name}' and its sample/result annotations?",
                   name=cls["name"]),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return
        remove_sids = {f"pc:{cid}", f"cls:{cid}"}
        store = self.api.store
        if store is not None:
            dead = []
            touched = []
            for obj in list(store.objects):
                if not remove_sids.intersection(obj.sets):
                    continue
                keep = [s for s in obj.sets if s not in remove_sids]
                if keep:
                    obj.sets = keep
                    touched.append(obj)
                else:
                    dead.append(obj.id)
            if dead:
                store.remove_objects(dead)
            for obj in touched:
                store.touch(obj)
            for sid in remove_sids:
                store.sets.pop(sid, None)
            store.mark_dirty()
        self._classes = [c for c in self._classes if c["id"] != cid]
        state.classes = self._classes
        if state.active_class_id == cid:
            state.active_class_id = self._classes[0]["id"] if self._classes else None
        self._invalidate_model_if_class_count_changed(state)
        self._populate_class_list(state.classes, state.active_class_id)
        self._ensure_sets(store, state.classes)
        if self._capture_btn.isChecked():
            self._set_capture(self._active_class())
        self._save_classifier(state)
        if state.view is getattr(self.api, "view", None):
            self._train_label.setText(state.train_text)
            if self.api.window is not None:
                self.api.window._update_legend()
        self.api.status(
            tr("Pixel Classifier: deleted class '{name}'", name=cls["name"]),
            5000)

    def _active_class(self):
        item = self._class_list.currentItem()
        if item is None:
            return None
        cid = item.data(Qt.ItemDataRole.UserRole)
        return next((c for c in self._classes if c["id"] == cid), None)

    def _on_class_renamed(self, item) -> None:
        """Editable list entries are the class names — keep the model in sync."""
        row = self._class_list.row(item)
        if not (0 <= row < len(self._classes)):
            return
        name = item.text().replace("■", "").strip()
        if not name:
            self._class_list.blockSignals(True)
            item.setText(f"■ {self._classes[row]['name']}")
            self._class_list.blockSignals(False)
            return
        self._classes[row]["name"] = name
        store = self.api.store if self.api is not None else None
        if store is not None:
            aset = store.sets.get(f"pc:{self._classes[row]['id']}")
            if aset is not None:
                aset.name = name
            out = store.sets.get(f"cls:{self._classes[row]['id']}")
            if out is not None:
                out.name = name
            store.mark_dirty()
        if self._capture_btn.isChecked() and item is self._class_list.currentItem():
            self._set_capture(self._classes[row])
        state = self._current_state()
        if state is not None:
            self._save_classifier(state)

    def _on_active_class_changed(self, _row: int) -> None:
        """While capture is on, the clicked class becomes the draw target."""
        state = self._current_state()
        if state is not None:
            item = self._class_list.currentItem()
            state.active_class_id = (item.data(Qt.ItemDataRole.UserRole)
                                     if item is not None else None)
        if self._capture_btn.isChecked():
            self._set_capture(self._active_class())

    def _on_level_changed(self, _index: int) -> None:
        state = self._current_state()
        if state is not None and state.levels_filled:
            state.level = self._level.currentData()

    def _ensure_sets(self, store=None, classes=None) -> None:
        if store is None and self.api is not None:
            store = self.api.store
        if classes is None:
            classes = self._classes
        if store is None:
            return
        for c in classes:
            sid = f"pc:{c['id']}"
            if sid not in store.sets:
                store.add_set(sid, c["name"], c["color"], alpha=140)

    def _on_capture_toggled(self, on: bool) -> None:
        self._capture_btn.setText(
            tr("Capture: on") if on else tr("Capture: off"))
        self._set_capture(self._active_class() if on else None)

    def _set_capture(self, cls) -> None:
        if self.api is None:
            return
        if cls is None:
            self.api.set_draw_target(None)
            return
        self._ensure_sets()
        sid = f"pc:{cls['id']}"

        def _target(s=sid):
            # a tab switch changes the store: make sure the set exists there
            self._ensure_sets()
            return s

        self.api.set_draw_target(_target)
        self.api.status(
            tr("Draw regions for '{name}' (rectangle tool works best)",
               name=cls["name"]))

    # -- training ---------------------------------------------------------------
    def _collect_samples(self):
        store = self.api.store
        if store is None:
            return None, None, []
        self._ensure_sets()
        Xs, ys, counts = [], [], []
        for ci, c in enumerate(self._classes):
            sid = f"pc:{c['id']}"
            px = []
            for obj in store.objects:
                if sid not in obj.sets:
                    continue
                geom = obj.geometry or {}
                coords = geom.get("coordinates")
                feats = None
                if geom.get("type") == "Point" and coords:
                    # a point sample is a small patch around the click
                    x, y = float(coords[0]), float(coords[1])
                    patch_size = int(
                        getattr(self._point_size, "currentData", lambda: 3)()
                        or 3)
                    half = patch_size // 2
                    arr = self.api.source.read_region(
                        (x - half, y - half), 0,
                        (patch_size, patch_size))
                    if arr is not None and arr.size:
                        feats = pixel_features(arr)
                elif geom.get("type") in ("Polygon", "MultiPolygon"):
                    bounds = _geometry_bounds(geom)
                    if bounds is not None:
                        x0 = int(math.floor(bounds[0]))
                        y0 = int(math.floor(bounds[1]))
                        x1 = int(math.ceil(bounds[2]))
                        y1 = int(math.ceil(bounds[3]))
                        w, h = max(1, x1 - x0), max(1, y1 - y0)
                        if w * h > 512 * 512:
                            # Center crop instead of silently sampling only
                            # the top-left corner of a large region.
                            cx = (x0 + x1) // 2
                            cy = (y0 + y1) // 2
                            x0, y0 = cx - 256, cy - 256
                            w = h = 512
                        arr = self.api.source.read_region((x0, y0), 0, (w, h))
                        if arr is not None and arr.size:
                            feats = pixel_features(arr)
                            mask = _polygon_mask(geom, x0, y0, w, h)
                            if mask is not None and mask.size == len(feats):
                                feats = feats[mask.reshape(-1)]
                elif coords:
                    # LineString/other: its bbox is the only practical sample
                    ring = coords
                    xs = [float(p[0]) for p in ring]
                    ys_ = [float(p[1]) for p in ring]
                    x0, y0 = int(math.floor(min(xs))), int(math.floor(min(ys_)))
                    w = max(1, int(math.ceil(max(xs))) - x0)
                    h = max(1, int(math.ceil(max(ys_))) - y0)
                    arr = self.api.source.read_region((x0, y0), 0, (w, h))
                    if arr is not None and arr.size:
                        feats = pixel_features(arr)
                if feats is not None and len(feats):
                    px.append(feats)
            if px:
                cat = np.concatenate(px)
                if len(cat) > MAX_SAMPLE_PER_CLASS:
                    # Random sub-sample instead of "first objects win": the
                    # old [:MAX] kept the earliest annotations and ignored
                    # everything drawn later.
                    rng = np.random.default_rng(0)
                    take = rng.choice(len(cat), MAX_SAMPLE_PER_CLASS,
                                      replace=False)
                    cat = cat[take]
                Xs.append(cat)
                ys.append(np.full(len(cat), ci, dtype=np.int64))
                counts.append(len(cat))
            else:
                counts.append(0)
        if not Xs:
            return None, None, counts
        return np.concatenate(Xs), np.concatenate(ys), counts

    def _train(self) -> None:
        state = self._current_state()
        if self.api is None or state is None or self._training:
            return
        if self.api.source is None:
            self.api.status(
                tr("Pixel Classifier: open a slide first"), 6000)
            return
        X, y, counts = self._collect_samples()
        if X is None or len(np.unique(y)) < 2:
            self._set_train_status(state, "need", counts=counts)
            self._train_label.setText(state.train_text)
            self.api.status(
                tr("Pixel Classifier: not enough sample classes"), 6000)
            return
        self._training = True
        self._train_btn.setEnabled(False)
        state.live = bool(self._live.isChecked())
        self._set_train_status(state, "training", pixels=f"{len(X):,}")
        self._train_label.setText(state.train_text)
        self._train_token += 1
        self._train_pool.start(_TrainTask(
            self._train_token, state.view, X, y, len(self._classes),
            counts, self._train_signals))

    def _on_train_done(self, token: int, view, payload: dict) -> None:
        self._training = False
        if self.api is None or token != self._train_token:
            return
        try:
            if self._train_btn is not None:
                self._train_btn.setEnabled(True)
        except RuntimeError:
            pass
        state = self._states.get(view)
        if state is None:
            return
        model = payload.get("model")
        acc = float(payload.get("acc") or 0.0)
        counts = payload.get("counts")
        error = payload.get("error")
        if model is None:
            self._set_train_status(state, "failed", error=error)
        elif model["W"].shape[1] != len(state.classes):
            self._set_train_status(state, "classes_changed_training")
            model = None
        else:
            state.model = model
            self._set_train_status(
                state, "trained", acc=f"{acc:.0%}", counts=counts)
            state.overlay.set_classifier(
                model, [c["color"] for c in state.classes])
            state.overlay.setVisible(state.live)
            state.overlay.update()
            self._save_classifier(state)
        if view is self.api.view:
            self._model = state.model
            self._overlay = state.overlay
            self._train_label.setText(state.train_text)
            if model is not None:
                self.api.status(tr(
                    "Pixel Classifier trained ({acc} on samples)",
                    acc=f"{acc:.0%}"))
            else:
                self.api.status(tr(
                    "Pixel Classifier: {text}", text=state.train_text), 6000)

    def _on_live_toggled(self, on: bool) -> None:
        state = self._current_state()
        if state is None:
            return
        state.live = bool(on)
        state.overlay.setVisible(bool(on and state.model is not None))
        state.overlay.update()
        self._save_classifier(state)

    # -- annotations --------------------------------------------------------------
    def _fill_levels(self, state) -> None:
        """Fill the level chooser for one document (keeps the tab's choice)."""
        src = state.view.slide_source
        previous = state.level
        self._level.blockSignals(True)
        self._level.clear()
        if src is not None:
            for lvl in range(src.level_count):
                w, h = src.level_dimensions[lvl]
                # pure-Python component labeling must stay interactive: cap
                # the candidate levels at ~1 Mpx total (larger ones re-bin)
                if max(w, h) <= 1000:
                    self._level.addItem(f"{lvl} ({w}×{h})", lvl)
            if self._level.count() == 0:
                lvl = src.level_count - 1
                w, h = src.level_dimensions[lvl]
                self._level.addItem(f"{lvl} ({w}×{h})", lvl)
            idx = self._level.findData(previous) if previous is not None else -1
            if idx < 0:
                # Prefer the finest level within the 1-Mpx cap, not the
                # coarsest: 512x512 keeps detail that a 165x150 level throws
                # away while still staying interactive.
                idx = 0
            self._level.setCurrentIndex(idx)
            state.level = self._level.currentData()
            state.levels_filled = True
            self._levels_view = state.view
        self._level.blockSignals(False)

    def _create_annotations(self) -> None:
        state = self._current_state()
        if self.api is None or state is None or state.model is None:
            return
        if self._creating:
            return
        self._sync_levels(state)
        src = self.api.source
        store = self.api.store
        view = self.api.view
        lvl = self._level.currentData()
        if lvl is None:
            self.api.status(tr(
                "Pixel Classifier: no pyramid level available"), 6000)
            return
        classes = list(self._classes)
        model = state.model
        ds = float(src.level_downsamples[lvl])
        mpp = src.mpp or 1.0
        if src.mpp is None:
            self.api.status(tr(
                "Pixel Classifier: mpp unknown — Min area is "
                "interpreted as px²"), 6000)
        min_area_px = max(1, int(self._min_area.value() / (ds * ds * mpp * mpp)))
        w, h = src.level_dimensions[lvl]

        mode = self._roi.currentData()
        x0 = y0 = 0
        rw, rh = w, h
        if mode == "visible":
            rect = view.mapToScene(view.viewport().rect()).boundingRect()
            x0 = max(0, int(math.floor(rect.left() / ds)))
            y0 = max(0, int(math.floor(rect.top() / ds)))
            x1 = min(w, int(math.ceil(rect.right() / ds)))
            y1 = min(h, int(math.ceil(rect.bottom() / ds)))
            rw, rh = max(1, x1 - x0), max(1, y1 - y0)
        elif mode == "selected":
            entry = view._annotations.selected_entry()
            if entry is None:
                self.api.status(tr(
                    "Pixel Classifier: select an annotation first"), 6000)
                return
            rect = entry.rect
            x0 = max(0, int(math.floor(rect.left() / ds)))
            y0 = max(0, int(math.floor(rect.top() / ds)))
            x1 = min(w, int(math.ceil(rect.right() / ds)))
            y1 = min(h, int(math.ceil(rect.bottom() / ds)))
            rw, rh = max(1, x1 - x0), max(1, y1 - y0)

        self._creating = True
        self._create_btn.setEnabled(False)
        self._progress.setVisible(True)
        self._progress.setRange(0, max(1, rh // 512))
        polys_total = 0
        out_sets = []
        try:
            if store is not None:
                self._ensure_sets(store, classes)
            for c in classes:
                out_sid = f"cls:{c['id']}"
                aset = store.sets.get(out_sid) if store is not None else None
                if aset is None and store is not None:
                    aset = store.add_set(out_sid, c["name"], c["color"],
                                         alpha=120)
                elif aset is not None:
                    aset.name = c["name"]
                    aset.color = tuple(c["color"])
                    aset.alpha = 120
                out_sets.append(out_sid)

            # classify row-bands to keep peak memory modest
            labels_full = np.zeros((rh, rw), dtype=np.int32)
            for y in range(0, rh, 512):
                band = min(512, rh - y)
                arr = src.read_region((x0 * ds, (y0 + y) * ds), lvl, (rw, band))
                if arr is None or arr.size == 0:
                    continue
                labels_full[y:y + band] = predict_labels(
                    model, pixel_features(arr)).reshape(band, rw)
                self._progress.setValue(y // 512)
                QApplication.processEvents()

            # Build the replacement geometry first; only then touch the store.
            # If rasterization/polygonization fails halfway, the previous
            # classifier result is still intact (previously it was removed
            # before the new polygons existed and an exception lost it for
            # good, with no undo entry).
            new_objects: list[AnnotationObject] = []
            origin = (x0 * ds, y0 * ds)
            for ci, out_sid in enumerate(out_sets):
                mask = labels_full == ci
                regions = mask_to_regions(mask, ds, min_area_px, origin=origin)
                polys_total += len(regions)
                if store is None:
                    continue
                for i, (ring, holes) in enumerate(regions):
                    new_objects.append(AnnotationObject(
                        id=f"pc_{ci}_{uuid.uuid4().hex[:8]}_{i}",
                        geometry={"type": "Polygon",
                                  "coordinates": [ring, *holes]},
                        properties={"source": "ext:pixel-classifier",
                                    "class": classes[ci]["name"]},
                        sets=[out_sid],
                    ))
            # "Create" replaces the previous result instead of piling up
            # duplicate polygons; the old objects are kept for one undo.
            wanted = set(out_sets) | {f"cls:{c['name']}" for c in classes}
            old = ([o for o in store.objects if wanted.intersection(o.sets)]
                   if store is not None else [])
            if store is not None:
                if old:
                    store.remove_objects([o.id for o in old])
                if new_objects:
                    store.add_objects(new_objects)
            new_ids = [o.id for o in new_objects]
            if new_ids or old:
                window = self.api.window
                window._undo_stack.append(("batch", view, new_ids, old))
                window._undo_ann_action.setEnabled(True)
        finally:
            self._creating = False
            try:
                self._create_btn.setEnabled(True)
            except RuntimeError:
                pass
            try:
                self._progress.setVisible(False)
            except RuntimeError:
                pass
        if self.api is None:
            return
        self.api.window._update_legend()
        where = tr({"visible": "visible view", "selected": "selected annotation",
                    "whole": "whole level"}.get(mode, str(mode)))
        self.api.status(tr(
            "Pixel Classifier: {count} annotation polygons (level {level}, {where})",
            count=polys_total, level=lvl, where=where))
