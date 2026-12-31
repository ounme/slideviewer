"""Built-in extension: object morphometry scatter plot with rectangular gating.

Inspired by the virtual-flow-cytometry view of nuclei.io, but working on the
objects already present in the annotation store: area/perimeter/aspect ratio/
vertex count/compactness are computed directly from geometry, drawn as a
scatter plot, and a rectangular gate turns the selected objects into a new
annotation set.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..features import FEATURES, object_features
from ..i18n import tr
from . import Extension, ExtensionAPI


class ScatterPlot(QWidget):
    """Small dependency-free scatter plot with a drag-rectangle gate."""

    gateChanged = Signal(object)  # list of object ids in the gate

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self._points: list[tuple[float, float, str, tuple[int, int, int]]] = []
        self._x_key = "area"
        self._y_key = "perimeter"
        self._bounds = (0.0, 1.0, 0.0, 1.0)
        self._gate: tuple[float, float, float, float] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._selected: list[str] = []

    def set_points(self, points, x_key: str, y_key: str) -> None:
        self._points = list(points)
        self._x_key = x_key
        self._y_key = y_key
        self._gate = None
        self._selected = []
        xs = [p[0] for p in self._points]
        ys = [p[1] for p in self._points]
        x0, x1 = (min(xs), max(xs)) if xs else (0.0, 1.0)
        y0, y1 = (min(ys), max(ys)) if ys else (0.0, 1.0)
        if x1 <= x0:
            x0, x1 = x0 - 0.5, x1 + 0.5
        if y1 <= y0:
            y0, y1 = y0 - 0.5, y1 + 0.5
        padx = (x1 - x0) * 0.05
        pady = (y1 - y0) * 0.05
        self._bounds = (x0 - padx, x1 + padx, y0 - pady, y1 + pady)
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
        if self._gate is None:
            self._selected = []
        else:
            x0, y0, x1, y1 = self._gate
            self._selected = [p[2] for p in self._points
                              if x0 <= p[0] <= x1 and y0 <= p[1] <= y1]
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

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor(30, 31, 35))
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
        for x, y, oid, rgb in self._points:
            pt = self._to_widget(x, y)
            color = QColor(*rgb)
            if self._gate is not None:
                gx0, gy0, gx1, gy1 = self._gate
                inside = gx0 <= x <= gx1 and gy0 <= y <= gy1
                color.setAlpha(255 if inside else 60)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(pt, 2.6, 2.6)
        if not self._points:
            p.setPen(QColor(140, 145, 154))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       tr("No annotation objects"))
        p.end()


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

    def _on_slide_changed(self) -> None:
        if self.api is not None:
            self._bind_store(self.api.store)
            self.refresh()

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

    def _on_store_event(self, *_args) -> None:
        if not self._suppress:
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
        self._x_combo.setCurrentIndex(0)  # area
        self._y_combo.setCurrentIndex(1)  # perimeter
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
        self._x_combo.currentIndexChanged.connect(self.refresh)
        self._y_combo.currentIndexChanged.connect(self.refresh)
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
        self.refresh()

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
        view = self.api.view
        source = self.api.source
        mpp = source.mpp if source is not None else None
        x_key = self._x_combo.currentData() or "area"
        y_key = self._y_combo.currentData() or "perimeter"
        points = []
        if store is not None:
            for obj in store.objects:
                if obj.geometry is None:
                    continue
                feats = object_features(obj, mpp)
                points.append((float(feats.get(x_key, 0.0)),
                               float(feats.get(y_key, 0.0)),
                               obj.id, self._rgb_for(obj)))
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
        win = self.api.window
        if hasattr(win, "_update_legend"):
            win._update_legend()
        self.refresh()
        self.api.status(
            tr("Feature plot: created set '{name}' ({count} objects)",
               name=name, count=len(touched)), 5000)
