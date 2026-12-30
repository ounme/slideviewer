"""Minimap inset: overview thumbnail + annotation layer + visible-area frame.

Floats over the viewport corner like the map-services inset: slide thumbnail
at a low pyramid level, the annotation layer composited from its overview
raster, and a frame marking the visible scene rect. Click/drag jumps the
view there.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from .i18n import tr

#: Preferred minimap width (px); height follows the slide aspect.
MINIMAP_W = 200
#: Margin from the viewport corner.
MINIMAP_MARGIN = 10
#: Levels below this max-dimension are too coarse for a useful inset.
_MIN_LEVEL_DIM = 160


def _np_to_qimage(arr: np.ndarray) -> QImage:
    rgb = arr[:, :, :3] if arr.ndim == 3 else np.stack([arr] * 3, axis=-1)
    rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
    h, w, _ = rgb.shape
    # QImage keeps the pointer, so copy() detaches the bytes buffer
    return QImage(rgb.tobytes(), w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class MiniMap(QWidget):
    """Corner inset showing where the view is on the slide."""

    def __init__(self, view, parent=None) -> None:
        super().__init__(parent)
        self._view = view
        self._thumb: QImage | None = None
        #: scene rect covered by the thumbnail (QRectF in scene coords)
        self._thumb_rect = QRectF()
        self._ov_w = 0
        self.setMinimumSize(64, 64)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    # -- data ---------------------------------------------------------------

    def set_source(self, source) -> None:
        """Rebuild the thumbnail from the slide's lowest useful level."""
        self._thumb = None
        self._thumb_rect = QRectF()
        if source is None:
            self.hide()
            return
        # coarsest level that still resolves to >= _MIN_LEVEL_DIM px on its
        # long side (finer levels only cost decode time, not detail)
        level = source.level_count - 1
        for lvl in reversed(range(source.level_count)):
            w, h = source.level_dimensions[lvl]
            if max(w, h) >= _MIN_LEVEL_DIM:
                level = lvl
                break
        w, h = source.level_dimensions[level]
        try:
            arr = source.read_region((0.0, 0.0), level, (w, h))
        except Exception:
            self.hide()
            return
        if arr is None or arr.size == 0:
            self.hide()
            return
        self._thumb = _np_to_qimage(arr)
        scale = float(source.level_downsamples[level])
        self._thumb_rect = QRectF(0.0, 0.0, float(w) * scale,
                                  float(h) * scale)
        self.adjustSize()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        if self._thumb is None or self._thumb.width() == 0:
            return QSize(MINIMAP_W, MINIMAP_W // 2)
        h = int(MINIMAP_W * self._thumb.height() / self._thumb.width())
        return QSize(MINIMAP_W, max(64, h))

    def update_geometry(self) -> None:
        """Re-anchor to the viewport's bottom-right corner."""
        vp = self.parentWidget()
        if vp is None:
            return
        hint = self.sizeHint()
        w = min(hint.width(), max(64, vp.width() - 2 * MINIMAP_MARGIN))
        h = min(hint.height(), max(64, vp.height() - 2 * MINIMAP_MARGIN))
        self.resize(w, h)
        self.move(vp.width() - w - MINIMAP_MARGIN,
                  vp.height() - h - MINIMAP_MARGIN)

    # -- drawing --------------------------------------------------------------

    def _content_rect(self) -> QRectF:
        """Thumbnail drawn here, aspect preserved, centered."""
        if self._thumb is None:
            return QRectF()
        tw, th = self._thumb.width(), self._thumb.height()
        s = min(self.width() / tw, self.height() / th)
        w, h = tw * s, th * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(24, 24, 28, 235))
        content = self._content_rect()
        if self._thumb is None or content.isEmpty():
            p.setPen(QColor(150, 150, 155))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       tr("no slide"))
            p.end()
            return
        p.drawImage(content, self._thumb)
        # annotation overview, same geometry
        ann = self._view._annotations.render_overview(self._thumb.width())
        if ann is not None:
            p.drawImage(content, ann)
        # visible-area frame
        vis = self._view.mapToScene(self._view.viewport().rect()).boundingRect()
        if not self._thumb_rect.isEmpty():
            s = content.width() / max(self._thumb_rect.width(), 1e-9)
            fx = content.left() + (vis.left() - self._thumb_rect.left()) * s
            fy = content.top() + (vis.top() - self._thumb_rect.top()) * s
            fw = vis.width() * s
            fh = vis.height() * s
            pen = QPen(QColor(255, 255, 255, 230))
            pen.setWidthF(1.5)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(fx, fy, fw, fh))
        p.setPen(QPen(QColor(90, 90, 96)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()

    # -- navigation -------------------------------------------------------------

    def _scene_at(self, pos) -> QPointF | None:
        content = self._content_rect()
        if content.isEmpty() or self._thumb is None:
            return None
        s = self._thumb_rect.width() / max(content.width(), 1e-9)
        return QPointF(self._thumb_rect.left() + (pos.x() - content.left()) * s,
                       self._thumb_rect.top() + (pos.y() - content.top()) * s)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            scene_pt = self._scene_at(event.position())
            if scene_pt is not None:
                self._view.centerOn(scene_pt)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            scene_pt = self._scene_at(event.position())
            if scene_pt is not None:
                self._view.centerOn(scene_pt)
