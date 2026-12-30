"""Animated startup splash for SlideViewer.

A frameless, dark "studio" panel: a neon microscopy lens with drifting cell
outlines and a scanning beam on the left, the product monogram on the right,
and a segmented equalizer-style loading strip along the bottom.  Painted
entirely with QPainter (no image assets), so it also works in the frozen build.
"""

from __future__ import annotations

import math
import random
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QGuiApplication, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import QWidget

from .i18n import tr

_W, _H = 900, 520
_MARGIN = 22
_MIN_SPLASH_S = 0.95

_NEON = (
    QColor(125, 242, 107),   # lime
    QColor(255, 154, 60),    # orange
    QColor(87, 215, 255),    # cyan
    QColor(255, 111, 176),   # pink
    QColor(255, 214, 92),    # amber
)


class SplashScreen(QWidget):
    """Frameless animated splash shown while the workspace starts up."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(_W, _H)
        self._path = Path(path) if path else None
        self._status = "Initializing workspace"
        self._prev_status = ""
        self._status_t0 = -1.0
        self._t0 = time.perf_counter()
        self._fade_in_t0 = self._t0
        self._fade_in_dur = 0.55
        self._fade_out_t0: float | None = None
        self._fade_out_dur = 0.48
        self._bg: QPixmap | None = None
        self._timer = QTimer(self)
        # 60 Hz: the 30 Hz timer visibly stepped the rotating ring and the
        # loader wave; precise timing keeps the motion fluid.
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_tick)
        # deterministic "cells" scattered inside the lens
        rng = random.Random(17)
        self._cells = []
        colors = (0, 2, 1, 3, 0, 4, 2, 1, 3, 2, 0, 1)
        for i in range(12):
            ang = rng.random() * math.tau
            dist = 12.0 + rng.random() * 86.0
            cx = math.cos(ang) * dist
            cy = math.sin(ang) * dist
            r = 12.0 + rng.random() * 19.0
            n = 5 + (i % 4)
            rot = rng.random() * math.tau
            pts = []
            for k in range(n):
                a = rot + k * math.tau / n
                rr = r * (0.78 + 0.32 * rng.random())
                pts.append((math.cos(a) * rr, math.sin(a) * rr * 0.78))
            self._cells.append((cx, cy, r, pts, colors[i % len(colors)],
                                rng.random() * math.tau))

    # -- lifecycle ---------------------------------------------------------

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2,
                      geo.center().y() - self.height() // 2)
        now = time.perf_counter()
        self._t0 = now
        self._fade_in_t0 = now
        self._fade_out_t0 = None
        if not self._timer.isActive():
            self._timer.start()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._timer.stop()
        super().closeEvent(event)

    def _on_tick(self) -> None:
        if self._fade_out_t0 is not None:
            if time.perf_counter() - self._fade_out_t0 >= self._fade_out_dur:
                self._timer.stop()
                # paint the truly transparent last frame synchronously before
                # destroying the window — closing straight from an almost
                # transparent frame left a tiny brightness flicker
                self.repaint()
                self.close()
                return
        self.update()

    @staticmethod
    def _smooth(x: float) -> float:
        x = min(1.0, max(0.0, x))
        return x * x * (3.0 - 2.0 * x)

    def _opacity(self) -> float:
        now = time.perf_counter()
        if self._fade_out_t0 is not None:
            k = (now - self._fade_out_t0) / max(self._fade_out_dur, 1e-6)
            return 1.0 - self._smooth(k)
        k = (now - self._fade_in_t0) / max(self._fade_in_dur, 1e-6)
        return self._smooth(k)

    def set_status(self, text: str) -> None:
        if text == self._status:
            return
        self._prev_status = self._status
        self._status = text
        self._status_t0 = time.perf_counter()
        self.update()

    def start_fade_out(self, duration_ms: float = 540.0) -> None:
        """Dissolve over the already-visible main window, then close."""
        if self._fade_out_t0 is not None:
            return
        self._fade_out_dur = max(0.03, float(duration_ms) / 1000.0)
        self._fade_out_t0 = time.perf_counter()
        # The main window has just been shown; keep the splash above it while
        # it fades so the reveal is actually visible (otherwise the new window
        # covers the still-opaque splash and it looks frozen).
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()

    def finish(self) -> None:
        self._timer.stop()
        self.close()

    # -- painting ----------------------------------------------------------

    def _ensure_bg(self) -> QPixmap:
        if self._bg is not None:
            return self._bg
        img = QImage(self.width(), self.height(), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        panel = QRectF(_MARGIN, _MARGIN, self.width() - 2 * _MARGIN,
                       self.height() - 2 * _MARGIN)
        # soft drop shadow (outer rounded rects fading into the transparent margin)
        for i in range(7, 0, -1):
            grow = i * 1.8
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 14))
            p.drawRoundedRect(panel.adjusted(-grow, -grow + 3, grow, grow + 3),
                              26 + grow, 26 + grow)
        path = QPainterPath()
        path.addRoundedRect(panel, 24, 24)
        p.setClipPath(path)
        g = QLinearGradient(panel.topLeft(), panel.bottomRight())
        g.setColorAt(0.0, QColor(15, 17, 23))
        g.setColorAt(0.55, QColor(25, 28, 36))
        g.setColorAt(1.0, QColor(19, 21, 28))
        p.fillRect(panel, g)
        # colour washes: teal top-left, orange bottom-right, faint magenta
        for cx, cy, radius, col in (
            (95, 90, 300, QColor(30, 130, 150, 58)),
            (790, 440, 340, QColor(200, 90, 30, 48)),
            (520, 40, 260, QColor(120, 40, 150, 28)),
        ):
            rg = QRadialGradient(QPointF(cx, cy), radius)
            rg.setColorAt(0.0, col)
            rg.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
            p.fillRect(panel, rg)
        # faint dot grid
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 16))
        for y in range(42, self.height() - 28, 26):
            for x in range(36, self.width() - 28, 26):
                p.drawEllipse(QPointF(x, y), 1.1, 1.1)
        # thin inner rim
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.2))
        p.drawRoundedRect(panel.adjusted(0.5, 0.5, -0.5, -0.5), 24, 24)
        p.end()
        self._bg = QPixmap.fromImage(img)
        return self._bg

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        t = time.perf_counter() - self._t0
        p = QPainter(self)
        p.setOpacity(self._opacity())
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.drawPixmap(0, 0, self._ensure_bg())
        panel = QRectF(_MARGIN, _MARGIN, self.width() - 2 * _MARGIN,
                       self.height() - 2 * _MARGIN)
        p.setClipPath(self._panel_path(panel))

        cx, cy, R = 224.0, 246.0, 122.0
        self._paint_lens(p, cx, cy, R, t)
        self._paint_brand(p, t)
        self._paint_loader(p, t)
        p.end()

    @staticmethod
    def _panel_path(panel: QRectF) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(panel, 24, 24)
        return path

    def _paint_lens(self, p: QPainter, cx: float, cy: float, R: float, t: float) -> None:
        # outer rotating tick ring
        p.save()
        p.translate(cx, cy)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(125, 242, 107, 55), 1.2))
        p.drawEllipse(QPointF(0, 0), R + 42, R + 42)
        p.setPen(QPen(QColor(255, 154, 60, 40), 1.0, Qt.PenStyle.DotLine))
        p.drawEllipse(QPointF(0, 0), R + 30, R + 30)
        rot = (t * 8.0) % 360.0
        p.rotate(rot)
        p.setPen(Qt.PenStyle.NoPen)
        for k in range(36):
            a = k * math.tau / 36
            col = _NEON[k % len(_NEON)]
            col = QColor(col.red(), col.green(), col.blue(),
                         130 if k % 4 == 0 else 60)
            p.setBrush(col)
            px, py = math.cos(a) * (R + 36), math.sin(a) * (R + 36)
            p.drawEllipse(QPointF(px, py), 1.8 if k % 4 == 0 else 1.0,
                          1.8 if k % 4 == 0 else 1.0)
        p.restore()

        # lens disc + neon rim
        disc = QPainterPath()
        disc.addEllipse(QPointF(cx, cy), R, R)
        p.save()
        p.setClipPath(disc)
        rg = QRadialGradient(QPointF(cx - 28, cy - 34), R * 1.5)
        rg.setColorAt(0.0, QColor(35, 48, 58))
        rg.setColorAt(0.65, QColor(16, 22, 29))
        rg.setColorAt(1.0, QColor(9, 12, 17))
        p.fillPath(disc, rg)
        # drifting cell outlines
        for i, (ox, oy, r, pts, ci, phase) in enumerate(self._cells):
            dx = ox + math.sin(t * 0.27 + phase) * 5.5
            dy = oy + math.cos(t * 0.23 + phase * 1.3) * 4.5
            col = _NEON[ci]
            fill = QColor(col.red(), col.green(), col.blue(), 34)
            line = QColor(col.red(), col.green(), col.blue(), 190)
            path = QPainterPath()
            for j, (px, py) in enumerate(pts):
                x, y = cx + dx + px, cy + dy + py
                if j == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            path.closeSubpath()
            p.setPen(QPen(line, 1.7))
            p.setBrush(fill)
            p.drawPath(path)
            # nucleus dot
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 150))
            p.drawEllipse(QPointF(cx + dx, cy + dy), max(2.2, r * 0.16),
                          max(2.2, r * 0.16))
        # scanning beam sweeping across the lens
        sweep = (math.sin(t * 0.62) * 0.5 + 0.5)
        bx = cx - R + sweep * 2 * R
        beam = QLinearGradient(bx - 28, 0, bx + 28, 0)
        beam.setColorAt(0.0, QColor(125, 242, 107, 0))
        beam.setColorAt(0.5, QColor(125, 242, 107, 55))
        beam.setColorAt(1.0, QColor(125, 242, 107, 0))
        p.fillRect(QRectF(bx - 28, cy - R, 56, 2 * R), beam)
        p.setPen(QPen(QColor(220, 255, 220, 170), 1.4))
        p.drawLine(QPointF(bx, cy - R * 0.88), QPointF(bx, cy + R * 0.88))
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 55), 1.5))
        p.drawEllipse(QPointF(cx, cy), R, R)
        p.setPen(QPen(QColor(125, 242, 107, 150), 2.0))
        p.drawArc(QRectF(cx - R - 8, cy - R - 8, 2 * R + 16, 2 * R + 16),
                  int((t * 34) % 360 * 16), 70 * 16)
        p.setPen(QPen(QColor(255, 154, 60, 140), 2.0))
        p.drawArc(QRectF(cx - R - 14, cy - R - 14, 2 * R + 28, 2 * R + 28),
                  int(((-t * 25) % 360) * 16), 44 * 16)

        # wordmark under the lens
        p.setPen(QColor(150, 160, 174))
        f = QFont("Segoe UI", 9)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.0)
        p.setFont(f)
        p.drawText(QRectF(cx - R - 40, cy + R + 28, 2 * R + 80, 24),
                   Qt.AlignmentFlag.AlignCenter, "WSI  ·  VECTORS  ·  AI")

    def _paint_brand(self, p: QPainter, t: float) -> None:
        x = 405.0
        y = 102.0
        # small eyebrow
        p.setPen(QColor(125, 242, 107))
        f = QFont("Segoe UI", 9, QFont.Weight.Bold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 3.2)
        p.setFont(f)
        p.drawText(QPointF(x + 2, y - 2), "MICROSCOPY WORKSPACE")

        # big title with gradient + glow
        f = QFont("Segoe UI", 43, QFont.Weight.Black)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.8)
        p.setFont(f)
        path = QPainterPath()
        path.addText(QPointF(x, y + 62), f, "SlideViewer")
        p.setPen(QPen(QColor(0, 0, 0, 120), 3.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path.translated(2, 3))
        grad = QLinearGradient(x, y + 10, x + 400, y + 62)
        grad.setColorAt(0.0, QColor(255, 255, 255))
        grad.setColorAt(0.55, QColor(190, 244, 255))
        grad.setColorAt(1.0, QColor(125, 242, 107))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPath(path)

        # accent underline
        ug = QLinearGradient(x, 0, x + 330, 0)
        ug.setColorAt(0.0, QColor(125, 242, 107, 230))
        ug.setColorAt(0.5, QColor(87, 215, 255, 200))
        ug.setColorAt(1.0, QColor(255, 154, 60, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ug)
        p.drawRoundedRect(QRectF(x + 2, y + 84, 330, 3), 1.5, 1.5)

        p.setPen(QColor(168, 177, 190))
        f = QFont("Segoe UI", 11)
        p.setFont(f)
        p.drawText(QPointF(x + 2, y + 118),
                   tr("Whole-slide imaging studio"))

        # feature pills
        pills = ("SVS / OME-TIFF", "QPTIFF", "CLOUPE", "PIXEL CLASSIFIER")
        px = x + 2
        py = y + 148
        f = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        p.setFont(f)
        fm = p.fontMetrics()
        for i, label in enumerate(pills):
            w = fm.horizontalAdvance(label) + 22
            col = _NEON[i % len(_NEON)]
            pulse = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(t * 0.85 + i * 1.1))
            fill = QColor(col.red(), col.green(), col.blue(), int(26 + 20 * pulse))
            edge = QColor(col.red(), col.green(), col.blue(), int(110 + 80 * pulse))
            p.setPen(QPen(edge, 1.0))
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(px, py, w, 24), 12, 12)
            p.setPen(QColor(226, 232, 240))
            p.drawText(QRectF(px, py, w, 24), Qt.AlignmentFlag.AlignCenter, label)
            px += w + 8

        # status text above the loader (crossfades on set_status)
        f = QFont("Segoe UI", 10)
        p.setFont(f)
        dots = "." * (int(t * 0.9) % 4)
        now = time.perf_counter()
        blend = 1.0
        if self._status_t0 >= 0.0:
            blend = self._smooth((now - self._status_t0) / 0.45)
        rect = QRectF(x + 2, 386, 430, 22) if self._path is not None \
            else QRectF(x + 2, 392, 430, 22)
        if blend < 1.0 and self._prev_status:
            p.setPen(QColor(205, 213, 224, int(255 * (1.0 - blend))))
            p.drawText(rect,
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       tr(self._prev_status) + dots)
        p.setPen(QColor(205, 213, 224, int(255 * blend)))
        p.drawText(rect,
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   tr(self._status) + dots)
        if self._path is not None:
            # keep long paths from colliding with the lens / edge
            name = self._path.name
            if len(name) > 34:
                name = name[:14] + "…" + name[-17:]
            p.setPen(QColor(135, 145, 160))
            f = QFont("Segoe UI", 9)
            p.setFont(f)
            p.drawText(QRectF(x + 2, 410, 430, 20),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       name)

    def _paint_loader(self, p: QPainter, t: float) -> None:
        left = 326.0
        right = self.width() - 68.0
        y = self.height() - 72.0
        h = 12.0
        track = QRectF(left, y - h / 2, right - left, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 16))
        p.drawRoundedRect(track, h / 2, h / 2)
        n = 44
        gap = 3.0
        seg_w = (track.width() - gap * (n - 1)) / n
        for i in range(n):
            wave = 0.5 + 0.5 * math.sin(i * 0.42 - t * 2.0)
            wave = 0.25 + 0.75 * wave
            mix = i / max(1, n - 1)
            # teal/lime on the left -> orange on the right
            if mix < 0.5:
                k = mix * 2.0
                col = QColor(int(87 + (125 - 87) * k),
                             int(215 + (242 - 215) * k),
                             int(255 + (107 - 255) * k))
            else:
                k = (mix - 0.5) * 2.0
                col = QColor(int(125 + (255 - 125) * k),
                             int(242 + (154 - 242) * k),
                             int(107 + (60 - 107) * k))
            col.setAlpha(int(55 + 190 * wave))
            p.setBrush(col)
            x = left + i * (seg_w + gap)
            p.drawRoundedRect(QRectF(x, y - h / 2, seg_w, h), 2.5, 2.5)

        # small footer hints
        p.setPen(QColor(110, 120, 135))
        f = QFont("Segoe UI", 8)
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        p.setFont(f)
        p.drawText(QPointF(70, self.height() - 56), "SLIDEVIEWER  ·  WSI STUDIO")
        p.drawText(QRectF(right - 150, self.height() - 68, 150, 16),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   tr("STARTING UP"))
