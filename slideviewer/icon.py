"""Application icon derived from the startup splash lens.

The same neon microscopy circle — dark glass disc, coloured cell outlines and
a scanning line — rendered as a QPainter vector so every window/taskbar size
(16 px to 256 px) stays crisp without external assets.
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QConicalGradient, QIcon, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QRadialGradient)

_NEON = (
    QColor(125, 242, 107),   # lime
    QColor(255, 154, 60),    # orange
    QColor(87, 215, 255),    # cyan
    QColor(255, 111, 176),   # pink
    QColor(255, 214, 92),    # amber
)

# Icon geometry in a 256×256 design space.
_CELLS = (
    # cx, cy, radius, sides, colour index
    (96.0, 98.0, 25.0, 6, 1),
    (154.0, 102.0, 27.0, 5, 0),
    (178.0, 142.0, 22.0, 6, 2),
    (146.0, 166.0, 26.0, 5, 3),
    (101.0, 154.0, 21.0, 6, 4),
)

_ICON: QIcon | None = None
_ICO_GRID: QIcon | None = None


def _cell_points(cx: float, cy: float, r: float, sides: int,
                 rot: float) -> QPainterPath:
    path = QPainterPath()
    for i in range(sides):
        a = rot + i * math.tau / sides
        rr = r * (0.84 if i % 2 else 1.0)
        x = cx + math.cos(a) * rr
        y = cy + math.sin(a) * rr * 0.9
        if i == 0:
            path.moveTo(x, y)
        else:
            path.lineTo(x, y)
    path.closeSubpath()
    return path


def render_icon_image(size: int = 256) -> QImage:
    """Render the app icon at ``size`` pixels (square, transparent outside)."""
    size = max(8, int(size))
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 256.0, size / 256.0)
    cx = cy = 128.0

    # Soft outer glow behind the round badge.
    for i in range(4, 0, -1):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(125, 242, 107, 10))
        p.drawEllipse(QPointF(cx, cy), 120.0 + i * 2.5, 120.0 + i * 2.5)

    # Dark glass disc with a subtle diagonal tint.
    disc = QRectF(18, 18, 220, 220)
    bg = QLinearGradient(18, 18, 238, 238)
    bg.setColorAt(0.0, QColor(17, 23, 31))
    bg.setColorAt(0.55, QColor(25, 31, 41))
    bg.setColorAt(1.0, QColor(15, 18, 25))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bg)
    p.drawEllipse(disc)

    clip = QPainterPath()
    clip.addEllipse(disc.adjusted(12, 12, -12, -12))
    p.save()
    p.setClipPath(clip)
    rg = QRadialGradient(QPointF(100, 92), 150)
    rg.setColorAt(0.0, QColor(48, 67, 76, 150))
    rg.setColorAt(0.65, QColor(18, 25, 34, 80))
    rg.setColorAt(1.0, QColor(7, 10, 15, 160))
    p.fillRect(disc, rg)

    # Coloured cells.
    for idx, (x, y, r, sides, ci) in enumerate(_CELLS):
        col = _NEON[ci]
        path = _cell_points(x, y, r, sides, idx * 0.7 + 0.3)
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 46))
        p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), 235), 6.0,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 220))
        p.drawEllipse(QPointF(x, y), max(4.2, r * 0.17),
                      max(4.2, r * 0.17))

    # Scanning beam.
    beam = QLinearGradient(166, 0, 194, 0)
    beam.setColorAt(0.0, QColor(170, 255, 180, 0))
    beam.setColorAt(0.5, QColor(190, 255, 200, 115))
    beam.setColorAt(1.0, QColor(170, 255, 180, 0))
    p.fillRect(QRectF(160, 36, 40, 184), beam)
    p.setPen(QPen(QColor(225, 255, 225, 210), 4.0))
    p.drawLine(QPointF(180, 48), QPointF(180, 208))
    p.restore()

    # Neon ring (conic gradient) + inner glass rim.
    ring = QConicalGradient(QPointF(cx, cy), 35.0)
    ring.setColorAt(0.0, QColor(125, 242, 107))
    ring.setColorAt(0.28, QColor(87, 215, 255))
    ring.setColorAt(0.52, QColor(255, 154, 60))
    ring.setColorAt(0.76, QColor(255, 111, 176))
    ring.setColorAt(1.0, QColor(125, 242, 107))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(ring, 11.0))
    p.drawEllipse(QRectF(22, 22, 212, 212))
    p.setPen(QPen(QColor(255, 255, 255, 55), 2.5))
    p.drawEllipse(QRectF(35, 35, 186, 186))
    p.end()
    return img


def app_icon() -> QIcon:
    """Multi-resolution :class:`QIcon` for windows and the taskbar."""
    global _ICON
    if _ICON is None:
        icon = QIcon()
        for size in (16, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(QPixmap.fromImage(render_icon_image(size)))
        _ICON = icon
    return _ICON


def icon_asset_path() -> Path:
    return Path(__file__).resolve().parent / "assets" / "icon.ico"
