"""Built-in extension: object morphometry scatter plot with rectangular gating.

Inspired by the virtual-flow-cytometry view of nuclei.io, but working on the
objects already present in the annotation store: area/perimeter/aspect ratio/
vertex count/compactness are computed directly from geometry, drawn as a
scatter plot, and a rectangular gate turns the selected objects into a new
annotation set.

Large sidecars (tens of thousands of cells) are computed on a worker thread
and cached incrementally; the scatter plot rasterizes points into a cached
QImage (numpy scatter) so repaints and gate dragging stay interactive.
"""

from __future__ import annotations

from PySide6.QtCore import (
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import numpy as np

from ..features import FEATURES, FEATURE_INDEX, features_tuple
from ..i18n import tr
from . import Extension, ExtensionAPI

_SYNC_FEATURE_LIMIT = 1500


class ScatterPlot(QWidget):
    """Dependency-free scatter plot with a cached raster and rectangle gate."""

    gateChanged = Signal(object)  # list of object ids in the gate

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self._points: list[tuple[float, float, str, tuple[int, int, int]]] = []
        self._xs = np.zeros(0, dtype=np.float64)
        self._ys = np.zeros(0, dtype=np.float64)
        self._ids: list[str] = []
        self._rgba = np.zeros(0, dtype=np.uint32)
        self._x_key = "area"
        self._y_key = "perimeter"
        self._bounds = (0.0, 1.0, 0.0, 1.0)
        self._gate: tuple[float, float, float, float] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._selected: list[str] = []
        self._cache: QImage | None = None

    def set_points(self, points, x_key: str, y_key: str) -> None:
        self._points = list(points)
        self._x_key = x_key
        self._y_key = y_key
        self._gate = None
        self._selected = []
        n = len(self._points)
        if n:
            self._xs = np.fromiter((p[0] for p in self._points),
                                   dtype=np.float64, count=n)
            self._ys = np.fromiter((p[1] for p in self._points),
                                   dtype=np.float64, count=n)
            self._ids = [p[2] for p in self._points]
            self._rgba = np.fromiter(
                ((0xFF << 24) | (p[3][0] << 16) | (p[3][1] << 8) | p[3][2]
                 for p in self._points), dtype=np.uint32, count=n)
            x0, x1 = float(self._xs.min()), float(self._xs.max())
            y0, y1 = float(self._ys.min()), float(self._ys.max())
        else:
            self._xs = np.zeros(0)
            self._ys = np.zeros(0)
            self._ids = []
            self._rgba = np.zeros(0, dtype=np.uint32)
            x0, x1, y0, y1 = 0.0, 1.0, 0.0, 1.0
        if x1 <= x0:
            x0, x1 = x0 - 0.5, x1 + 0.5
        if y1 <= y0:
            y0, y1 = y0 - 0.5, y1 + 0.5
        padx = (x1 - x0) * 0.05
        pady = (y1 - y0) * 0.05
        self._bounds = (x0 - padx, x1 + padx, y0 - pady, y1 + pady)
        self._cache = None
        self.update()

    def selected_ids(self) -> list[str]:
        return list(self._selected)

    def set_gate(self, x0: float, y0: float, x1: float, y1: float) -> list[str]:
        self._gate = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        self._update_selected()
        self.update()
        return self.selected_ids()

    def clear_gate(self) -> None:
        self._gate = None
        self._selected = []
        self.gateChanged.emit([])
        self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(42, 8, max(10, self.width() - 54),
                      max(10, self.height() - 34))

    def _to_widget(self, x: float, y: float) -> QPointF:
        bx0, bx1, by0, by1 = self._bounds
        r = self._plot_rect()
        px = r.left() + (x - bx0) / max(bx1 - bx0, 1e-12) * r.width()
        py = r.bottom() - (y - by0) / max(by1 - by0, 1e-12) * r.height()
        return QPointF(px, py)

    def _to_data(self, pos: QPointF) -> tuple[float, float]:
        bx0, bx1, by0, by1 = self._bounds
        r = self._plot_rect()
        fx = min(1.0, max(0.0, (pos.x() - r.left()) / max(r.width(), 1e-9)))
        fy = min(1.0, max(0.0, (r.bottom() - pos.y()) / max(r.height(), 1e-9)))
        return bx0 + fx * (bx1 - bx0), by0 + fy * (by1 - by0)

    def _update_selected(self) -> None:
        if self._gate is None or not len(self._xs):
            self._selected = []
        else:
            x0, y0, x1, y1 = self._gate
            mask = ((self._xs >= x0) & (self._xs <= x1)
                    & (self._ys >= y0) & (self._ys <= y1))
            self._selected = [self._ids[i] for i in np.flatnonzero(mask)]
        self.gateChanged.emit(list(self._selected))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = self._to_data(event.position())
            self._gate = None
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_start is not None and event.buttons() & Qt.MouseButton.LeftButton:
            x0, y0 = self._drag_start
            x1, y1 = self._to_data(event.position())
            self._gate = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            x0, y0 = self._drag_start
            x1, y1 = self._to_data(event.position())
            self._drag_start = None
            self._gate = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            self._update_selected()
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._cache = None
        super().resizeEvent(event)

    def _ensure_cache(self) -> None:
        w, h = max(1, self.width()), max(1, self.height())
        if self._cache is not None and self._cache.width() == w \
                and self._cache.height() == h:
            return
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(QColor(30, 31, 35))
        r = self._plot_rect()
        if len(self._xs):
            bx0, bx1, by0, by1 = self._bounds
            px = (r.left() + (self._xs - bx0) / max(bx1 - bx0, 1e-12)
                  * r.width()).astype(np.int32)
            py = (r.bottom() - (self._ys - by0) / max(by1 - by0, 1e-12)
                  * r.height()).astype(np.int32)
            inside = ((px >= int(r.left()) + 1) & (px <= int(r.right()) - 1)
                      & (py >= int(r.top()) + 1) & (py <= int(r.bottom()) - 1))
            if inside.any():
                buf = np.frombuffer(img.bits(), dtype=np.uint32).reshape(h, w)
                x = px[inside]
                y = py[inside]
                col = self._rgba[inside]
                for ox, oy in ((-1, 0), (0, 0), (1, 0),
                               (0, -1), (0, 1)):
                    xx, yy = x + ox, y + oy
                    ok = (xx >= 1) & (xx < w - 1) & (yy >= 1) & (yy < h - 1)
                    if ok.any():
                        buf[yy[ok], xx[ok]] = col[ok]
        self._cache = img

    def paintEvent(self, event) -> None:  # noqa: N802
        self._ensure_cache()
        p = QPainter(self)
        p.drawImage(0, 0, self._cache)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._plot_rect()
        pen = QPen(QColor(90, 94, 102), 1)
        p.setPen(pen)
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.drawLine(r.bottomLeft(), r.topLeft())
        p.setPen(QColor(154, 160, 168))
        font = p.font()
        font.setPointSizeF(8.0)
        p.setFont(font)
        labels = dict(FEATURES)
        p.drawText(QRectF(r.left(), r.bottom() + 4, r.width(), 18),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                   tr(labels.get(self._x_key, self._x_key)))
        p.save()
        p.translate(10, r.center().y())
        p.rotate(-90)
        p.drawText(QRectF(-r.height() / 2, -8, r.height(), 16),
                   Qt.AlignmentFlag.AlignCenter,
                   tr(labels.get(self._y_key, self._y_key)))
        p.restore()
        if self._gate is not None:
            a = self._to_widget(self._gate[0], self._gate[3])
            b = self._to_widget(self._gate[2], self._gate[1])
            gate_rect = QRectF(a, b).normalized()
            p.setPen(QPen(QColor(255, 210, 90), 1.2,
                          Qt.PenStyle.DashLine))
            p.setBrush(QColor(255, 210, 90, 24))
            p.drawRect(gate_rect)
        if not len(self._xs):
            p.setPen(QColor(140, 145, 154))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       tr("No annotation objects"))
        p.end()


# -- background feature computation ------------------------------------------

class _FeatureSignals(QObject):
    done = Signal(int, object)  # token, list[(id, tuple(features), rgb)]


class _FeatureRelay(QObject):
    def __init__(self, fn) -> None:
        super().__init__()
        self._fn = fn

    def deliver(self, token: int, data) -> None:
        self._fn(token, data)


class _FeatureTask(QRunnable):
    def __init__(self, token: int, items: list, signals: _FeatureSignals) -> None:
        super().__init__()
        self._token = token
        self._items = items
        self._signals = signals

    def run(self) -> None:
        out = []
        try:
            for oid, geom, rgb in self._items:
                out.append((oid, features_tuple(geom), rgb))
        except Exception:
            out = []
        try:
            self._signals.done.emit(self._token, out)
        except RuntimeError:
            pass


class FeaturePlotExtension(Extension):
    id = "slideviewer.feature-plot"
    name = "Feature plot"
    version = "1.0"
    description = (
        "Object-level morphometry scatter plot with rectangular gating: gate "
        "objects by area, perimeter, aspect ratio, vertex count or "
        "compactness and turn the gate into a new annotation set."
    )

    def __init__(self) -> None:
        self.api: ExtensionAPI | None = None
        self._panel: QWidget | None = None
        self._store = None
        self._slide_hook_off = None
        self._gate_ids: list[str] = []
        self._counter = 0
        self._suppress = False
        self._cache: dict | None = None
        self._cache_store = None
        self._cache_rev = -1
        self._worker_store = None
        self._worker_rev = -1
        self._computing = False
        self._token = 0
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)
        self._signals = _FeatureSignals()
        self._relay = _FeatureRelay(self._on_features_done)
        self._signals.done.connect(self._relay.deliver)
        self._refresh_scheduled = False

    # -- lifecycle ---------------------------------------------------------
    def activate(self, api: ExtensionAPI) -> None:
        self.api = api
        self._panel = self._build_panel()
        api.add_sidebar_tab(self.id, tr("Features"), self._panel)
        self._slide_hook_off = api.on_slide_changed(self._on_slide_changed)
        self._bind_store(api.store)
        self.refresh()

    def deactivate(self) -> None:
        if self.api is None:
            return
        self._token += 1
        self._computing = False
        self._suppress = True
        self._bind_store(None)
        if self._slide_hook_off is not None:
            try:
                self._slide_hook_off()
            except (RuntimeError, ValueError):
                pass
            self._slide_hook_off = None
        self.api.remove_sidebar_tab(self.id)
        self._panel = None
        self.api = None
        self._suppress = False

    def _on_slide_changed(self) -> None:
        if self.api is not None:
            self._token += 1
            self._computing = False
            self._bind_store(self.api.store)
            self._cache = None
            self._cache_store = None
            self.schedule_refresh()

    def _bind_store(self, store) -> None:
        if self._store is store:
            return
        if self._store is not None:
            try:
                self._store.unsubscribe(self._on_store_event)
            except Exception:
                pass
        self._store = store
        if store is not None:
            try:
                store.subscribe(self._on_store_event)
            except Exception:
                pass

    def _on_store_event(self, kind=None, objects=(), ids=()) -> None:
        if self._suppress or self.api is None:
            return
        store = self.api.store
        if store is None:
            return
        if self._cache is not None and self._cache_store is store:
            try:
                if kind == "remove":
                    for oid in ids:
                        self._cache.pop(str(oid), None)
                elif kind in ("add", "update"):
                    if len(objects) > _SYNC_FEATURE_LIMIT:
                        self._cache = None
                    else:
                        for obj in objects:
                            if obj.geometry is None:
                                self._cache.pop(obj.id, None)
                                continue
                            rgb = self._rgb_for(obj)
                            self._cache[obj.id] = (features_tuple(obj.geometry), rgb)
                self._cache_rev = store.revision
            except Exception:
                self._cache = None
        else:
            self._cache = None
        self.schedule_refresh()

    def schedule_refresh(self) -> None:
        if self._refresh_scheduled:
            return
        self._refresh_scheduled = True
        QTimer.singleShot(140, self._run_scheduled_refresh)

    def _run_scheduled_refresh(self) -> None:
        self._refresh_scheduled = False
        self.refresh()

    # -- panel -------------------------------------------------------------
    def _build_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        self._hint = QLabel(tr("Drag a rectangle on the plot to gate objects"))
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color:#9aa0a8;")
        lay.addWidget(self._hint)
        row = QHBoxLayout()
        self._x_label = QLabel(tr("X axis:"))
        row.addWidget(self._x_label)
        self._x_combo = QComboBox()
        for key, _label in FEATURES:
            self._x_combo.addItem(tr(_label), key)
        row.addWidget(self._x_combo)
        self._y_label = QLabel(tr("Y axis:"))
        row.addWidget(self._y_label)
        self._y_combo = QComboBox()
        for key, _label in FEATURES:
            self._y_combo.addItem(tr(_label), key)
        row.addWidget(self._y_combo)
        lay.addLayout(row)
        self._x_combo.setCurrentIndex(0)
        self._y_combo.setCurrentIndex(1)
        self._plot = ScatterPlot()
        self._plot.gateChanged.connect(self._on_gate_changed)
        lay.addWidget(self._plot, 1)
        self._gate_label = QLabel(tr("{n} objects in gate", n=0))
        lay.addWidget(self._gate_label)
        row2 = QHBoxLayout()
        self._create_btn = QPushButton(tr("Create set from gate"))
        self._create_btn.setEnabled(False)
        self._create_btn.clicked.connect(self._create_set_from_gate)
        row2.addWidget(self._create_btn)
        self._refresh_btn = QPushButton(tr("Refresh"))
        self._refresh_btn.clicked.connect(self.refresh)
        row2.addWidget(self._refresh_btn)
        lay.addLayout(row2)
        self._x_combo.currentIndexChanged.connect(self._apply_axes)
        self._y_combo.currentIndexChanged.connect(self._apply_axes)
        return w

    def retranslate(self) -> None:
        if self.api is not None:
            self.api.set_sidebar_tab_title(self.id, tr("Features"))
        if self._panel is None:
            return
        self._hint.setText(tr("Drag a rectangle on the plot to gate objects"))
        self._x_label.setText(tr("X axis:"))
        self._y_label.setText(tr("Y axis:"))
        for combo in (self._x_combo, self._y_combo):
            for i in range(combo.count()):
                key = combo.itemData(i)
                label = dict(FEATURES).get(key, key)
                combo.setItemText(i, tr(label))
        self._gate_label.setText(
            tr("{n} objects in gate", n=len(self._gate_ids)))
        self._create_btn.setText(tr("Create set from gate"))
        self._refresh_btn.setText(tr("Refresh"))
        self._plot.update()

    def _rgb_for(self, obj) -> tuple[int, int, int]:
        store = self._store
        if store is not None:
            for sid in obj.sets:
                aset = store.sets.get(sid)
                if aset is not None:
                    return tuple(aset.rgb())
        return (200, 200, 200)

    def refresh(self) -> None:
        if self._panel is None or self.api is None:
            return
        store = self.api.store
        if store is None:
            self._cache = None
            self._apply_points([])
            return
        if self._cache is not None and self._cache_store is store \
                and self._cache_rev == store.revision:
            self._apply_points(self._points_from_cache(store))
            return
        objects = list(store.objects)
        if len(objects) <= _SYNC_FEATURE_LIMIT:
            self._cache = {}
            for obj in objects:
                if obj.geometry is not None:
                    self._cache[obj.id] = (features_tuple(obj.geometry),
                                           self._rgb_for(obj))
            self._cache_store = store
            self._cache_rev = store.revision
            self._apply_points(self._points_from_cache(store))
            return
        # Large sidecar: compute features off the GUI thread.
        if self._computing and self._worker_store is store \
                and self._worker_rev == store.revision:
            return  # already running for this revision
        self._token += 1
        token = self._token
        self._computing = True
        self._worker_store = store
        self._worker_rev = store.revision
        items = [(obj.id, obj.geometry, self._rgb_for(obj))
                 for obj in objects if obj.geometry is not None]
        self._gate_label.setText(tr("Computing features…"))
        self._pool.clear()
        self._pool.start(_FeatureTask(token, items, self._signals))

    def _on_features_done(self, token: int, data) -> None:
        if token != self._token or self.api is None:
            return
        self._computing = False
        store = self.api.store
        if store is None or self._worker_store is not store:
            return
        if store.revision != self._worker_rev:
            # the store changed while the worker was computing
            self._cache = None
            self.schedule_refresh()
            return
        cache = {}
        for oid, feats, rgb in data or ():
            cache[oid] = (feats, rgb)
        self._cache = cache
        self._cache_store = store
        self._cache_rev = self._worker_rev
        self._apply_points(self._points_from_cache(store))

    def _apply_axes(self) -> None:
        if self._panel is None or self.api is None:
            return
        store = self.api.store
        if store is not None and self._cache is not None \
                and self._cache_store is store:
            self._apply_points(self._points_from_cache(store))

    def _points_from_cache(self, store) -> list:
        x_key = self._x_combo.currentData() or "area"
        y_key = self._y_combo.currentData() or "perimeter"
        xi = FEATURE_INDEX.get(x_key, 0)
        yi = FEATURE_INDEX.get(y_key, 1)
        source = self.api.source if self.api is not None else None
        mpp = source.mpp if source is not None else None
        scale_area = (mpp * mpp) if mpp else 1.0
        scale_len = mpp if mpp else 1.0
        cache = self._cache or {}
        points = []
        for obj in store.objects:
            rec = cache.get(obj.id)
            if rec is None:
                continue
            feats, rgb = rec
            x = feats[xi]
            y = feats[yi]
            if xi == 0:
                x *= scale_area
            elif xi == 1:
                x *= scale_len
            if yi == 0:
                y *= scale_area
            elif yi == 1:
                y *= scale_len
            points.append((float(x), float(y), obj.id, rgb))
        return points

    def _apply_points(self, points: list) -> None:
        if self._panel is None or self.api is None:
            return
        x_key = self._x_combo.currentData() or "area"
        y_key = self._y_combo.currentData() or "perimeter"
        self._gate_ids = []
        self._plot.set_points(points, x_key, y_key)
        self._gate_label.setText(tr("{n} objects in gate", n=0))
        self._create_btn.setEnabled(False)

    def _on_gate_changed(self, ids) -> None:
        self._gate_ids = list(ids)
        self._gate_label.setText(
            tr("{n} objects in gate", n=len(self._gate_ids)))
        self._create_btn.setEnabled(bool(self._gate_ids))

    def _create_set_from_gate(self) -> None:
        if self.api is None or not self._gate_ids:
            return
        store = self.api.store
        if store is None:
            return
        self._counter += 1
        n = 1 + sum(1 for sid in store.sets if sid.startswith("gate:"))
        sid = f"gate:{self._counter}"
        while sid in store.sets:
            self._counter += 1
            sid = f"gate:{self._counter}"
        name = tr("Gate {n}", n=n)
        color = (255, 196, 64)
        store.add_set(sid, name, color, alpha=90)
        gated = set(self._gate_ids)
        touched = []
        self._suppress = True
        try:
            for obj in store.objects:
                if obj.id in gated and sid not in obj.sets:
                    obj.sets.append(sid)
                    touched.append(obj)
            for obj in touched:
                store.touch(obj)
            store.mark_dirty()
        finally:
            self._suppress = False
        if self._cache is not None:
            for obj in touched:
                self._cache[obj.id] = (features_tuple(obj.geometry),
                                       self._rgb_for(obj))
            self._cache_rev = store.revision
        win = self.api.window
        if hasattr(win, "_update_legend"):
            win._update_legend()
        self._apply_points(self._points_from_cache(store))
        self.api.status(
            tr("Feature plot: created set '{name}' ({count} objects)",
               name=name, count=len(touched)), 5000)
