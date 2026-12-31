"""Self-drawn vector icons for the tool toolbar (dark-theme friendly).

No icon assets: every glyph is painted programmatically, so the set stays
crisp at any DPI and can recolor instantly for the checked state.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

ICON = 22
INK = QColor(226, 228, 232)
ACCENT = QColor(96, 160, 240)


def _canvas() -> tuple[QPixmap, QPainter]:
    pix = QPixmap(ICON, ICON)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    return pix, p


def _stroke(p: QPainter, color: QColor, width: float = 1.8) -> QPen:
    pen = QPen(color)
    pen.setWidthF(width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _glyph(mode: str, color: QColor) -> QPixmap:
    pix, p = _canvas()
    m = 4.0
    r = QRectF(m, m, ICON - 2 * m, ICON - 2 * m)
    p.setPen(_stroke(p, color))
    p.setBrush(Qt.BrushStyle.NoBrush)

    if mode == "off":  # select: arrow
        pts = [QPointF(8, 4), QPointF(8, 15), QPointF(11, 12), QPointF(13.5, 17),
               QPointF(15.5, 16), QPointF(13, 11), QPointF(17, 11)]
        path = QPainterPath(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        p.drawPath(path)
    elif mode == "move":  # four-way arrows: drag the object
        c = 11.0
        for ex, ey in ((c, 3.5), (c, 18.5), (3.5, c), (18.5, c)):
            p.drawLine(QPointF(c, c), QPointF(ex, ey))
        p.drawLine(QPointF(c, 3.5), QPointF(c - 2.2, 6.2))
        p.drawLine(QPointF(c, 3.5), QPointF(c + 2.2, 6.2))
        p.drawLine(QPointF(c, 18.5), QPointF(c - 2.2, 15.8))
        p.drawLine(QPointF(c, 18.5), QPointF(c + 2.2, 15.8))
        p.drawLine(QPointF(3.5, c), QPointF(6.2, c - 2.2))
        p.drawLine(QPointF(3.5, c), QPointF(6.2, c + 2.2))
        p.drawLine(QPointF(18.5, c), QPointF(15.8, c - 2.2))
        p.drawLine(QPointF(18.5, c), QPointF(15.8, c + 2.2))
    elif mode == "rect":
        p.drawRect(r.adjusted(1, 2, -1, 0))
    elif mode == "ellipse":
        p.drawEllipse(r.adjusted(0, 1.5, 0, -0.5))
    elif mode == "line":
        p.drawLine(QPointF(r.left() + 1, r.bottom() - 1), QPointF(r.right(), r.top() + 1))
    elif mode == "polygon":
        pts = [QPointF(11, 3.5), QPointF(18, 8.5), QPointF(15.5, 17),
               QPointF(6.5, 17), QPointF(4, 8.5)]
        path = QPainterPath(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        p.drawPath(path)
    elif mode == "point":
        p.setBrush(color)
        p.drawEllipse(QPointF(11, 11), 3.2, 3.2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(11, 3), QPointF(11, 7))
        p.drawLine(QPointF(11, 15), QPointF(11, 19))
        p.drawLine(QPointF(3, 11), QPointF(7, 11))
        p.drawLine(QPointF(15, 11), QPointF(19, 11))
    elif mode == "wand":  # magic wand: diagonal rod + sparkles
        p.drawLine(QPointF(5, 17), QPointF(14, 8))
        p.drawLine(QPointF(15.5, 6.5), QPointF(18, 4))
        p.drawLine(QPointF(17.5, 8.5), QPointF(19, 8.5))
        p.drawLine(QPointF(14.5, 5.5), QPointF(14.5, 3.5))
        p.drawLine(QPointF(12.5, 7.5), QPointF(10.5, 7.5))
    p.end()
    return pix


def tool_icon(mode: str, checked: bool) -> QIcon:
    """Glyph for an edit tool; checked state gets the accent color."""
    return QIcon(_glyph(mode, ACCENT if checked else INK))


def activity_icon(kind: str, active: bool) -> QIcon:
    """Activity bar glyphs: folder (slides), tag (annotations), grid (ext)."""
    color = ACCENT if active else QColor(150, 154, 162)
    pix, p = _canvas()
    p.setPen(_stroke(p, color))
    p.setBrush(Qt.BrushStyle.NoBrush)
    m = 4.0
    if kind == "slides":
        p.drawRect(QRectF(m, 8, 14, 10))
        path = QPainterPath(QPointF(m, 8))
        path.lineTo(m, 5)
        path.lineTo(10, 5)
        path.lineTo(12, 8)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "annotations":
        pts = [QPointF(5, 4), QPointF(18, 4), QPointF(12.5, 12)]
        path = QPainterPath(pts[0])
        for pt in pts[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(12.5, 12), QPointF(12.5, 19))
    else:  # extensions
        for dx in (4, 12):
            for dy in (4, 12):
                p.drawRect(QRectF(dx, dy, 6, 6))
    p.end()
    return QIcon(pix)
