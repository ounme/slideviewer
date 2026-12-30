"""Viewport chrome: the opening/loading strip and the µm scale bar.

Both are custom-painted overlays anchored to the viewport — deliberately
NOT the built-in QProgressBar/QLabel look.  The strip follows the visual
register of clinical software: restrained, typographic, one calm accent.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .i18n import tr

#: Strip geometry.
STRIP_H = 42
#: Calm clinical blue for the progress line.
ACCENT = QColor(91, 135, 180)
_TEXT_DIM = QColor(154, 160, 168)
_TEXT_MAIN = QColor(214, 216, 218)
_LINE = QColor(58, 59, 64)
_BG = QColor(32, 33, 37, 244)


class LoadingStrip(QWidget):
    """Bottom-anchored progress strip for slide opening and warmup.

    Stages advance even through blocking steps (the caller pumps the event
    loop between them); the progress line runs determinate when a fraction
    is known and as a slow marquee while tiles decode.
    """

    def __init__(self, view, parent=None) -> None:
        super().__init__(parent)
        self._view = view
        self._file = ""
        self._stage = ""
        self._progress: float | None = None
        self._offset = 0.0
        self._marquee = QTimer(self)
        self._marquee.setInterval(33)
        self._marquee.timeout.connect(self._tick)
        self.hide()

    # -- API ---------------------------------------------------------------

    def begin(self, file_name: str) -> None:
        self._file = file_name
        self._stage = "Opening file"
        self._progress = None
        self._anchor()
        self.show()
        self._marquee.start()
        self.update()

    def set_stage(self, text: str, progress: float | None = None) -> None:
        self._stage = text
        self._progress = progress
        self.update()

    def end(self) -> None:
        self._marquee.stop()
        self.hide()

    def _tick(self) -> None:
        self._offset = (self._offset + 0.008) % 1.0
        if self._progress is None:
            self.update()

    def _anchor(self) -> None:
        vp = self.parentWidget()
        if vp is None:
            return
        self.setGeometry(0, vp.height() - STRIP_H, vp.width(), STRIP_H)

    def update_geometry(self) -> None:
        if self.isVisible():
            self._anchor()

    # -- paint ---------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), _BG)
        p.fillRect(QRectF(0, 0, self.width(), 1), _LINE)

        font = QFont(self.font())
        font.setPointSizeF(8.5)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.2)
        p.setFont(font)

        margin = 14
        # status square: a calm marker, filled while work runs
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ACCENT)
        p.drawRect(QRectF(margin, self.height() / 2 - 4, 8, 8))

        x = margin + 18
        # stage label in spaced caps
        p.setPen(QPen(_TEXT_DIM))
        stage = tr(self._stage).upper()
        p.drawText(QRectF(x, 0, self.width() * 0.55, self.height() - 3),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   stage)
        # file name, right-aligned, dimmed
        p.setPen(QPen(QColor(120, 124, 130)))
        name = self._file if len(self._file) <= 48 else "…" + self._file[-46:]
        p.drawText(QRectF(self.width() * 0.45, 0, self.width() - self.width() * 0.45 - margin,
                          self.height() - 3),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                   name)

        # progress line: 2 px along the very bottom
        bar = QRectF(0, self.height() - 2, self.width(), 2)
        p.fillRect(bar, QColor(58, 59, 64, 160))
        if self._progress is not None:
            frac = max(0.0, min(1.0, self._progress))
            p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * frac, 2), ACCENT)
        else:
            # slow marquee: a third of the width drifting right
            w = bar.width() * 0.34
            x0 = bar.left() + (bar.width() + w) * self._offset - w
            p.fillRect(QRectF(x0, bar.top(), w, 2), ACCENT)
        p.end()


#: Nice 1-2-5 series for scale-bar lengths (µm).
_NICE_UM = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000]


def nice_scale_length(target_px: float, px_per_um: float) -> tuple[float, float]:
    """(length_px, length_um) closest to *target_px* on the 1-2-5 series."""
    if px_per_um <= 0:
        return 0.0, 0.0
    target_um = target_px / px_per_um
    best = min(_NICE_UM, key=lambda v: abs(v - target_um))
    return best * px_per_um, float(best)


class ScaleBar(QWidget):
    """µm scale bar, bottom-left over the viewport."""

    def __init__(self, view, parent=None) -> None:
        super().__init__(parent)
        self._view = view
        self.setFixedHeight(30)
        self.hide()

    def refresh(self, mpp: float | None) -> None:
        self._mpp = mpp
        if mpp is None or mpp <= 0:
            self.hide()
            return
        px_per_um = 1.0 / mpp
        # aim for ~110 scene px on screen at the current zoom
        scale = max(self._view.transform().m11(), 1e-9)
        px, self._um = nice_scale_length(110.0 * scale, px_per_um)
        self._px = int(px / scale)  # widget px
        self.setFixedSize(max(46, self._px + 2), 30)
        self.show()
        self.update()

    def um_label(self) -> str:
        v = getattr(self, "_um", 0.0)
        return f"{v:g} µm"

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        w = self.width()
        y = 10
        white = QColor(245, 245, 247, 235)
        shadow = QColor(20, 20, 24, 200)
        pen = QPen(white, 1.6)
        pen.setCosmetic(True)
        # shadow pass then crisp pass
        for dx, dy, col in ((0, 1, shadow), (0, 0, None)):
            p.setPen(QPen(col or white, 1.6))
            x0, x1 = 1 + dx, w - 2 + dx
            p.drawLine(int(x0), int(y + dy), int(x1), int(y + dy))
            p.drawLine(int(x0), int(y - 4 + dy), int(x0), int(y + 4 + dy))
            p.drawLine(int(x1), int(y - 4 + dy), int(x1), int(y + 4 + dy))
        font = QFont(self.font())
        font.setPointSizeF(8.5)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
        p.setFont(font)
        p.setPen(QPen(shadow))
        p.drawText(QRectF(0, 12, w, 16), Qt.AlignmentFlag.AlignHCenter,
                   self.um_label())
        p.setPen(QPen(white))
        p.drawText(QRectF(0, 11, w, 16), Qt.AlignmentFlag.AlignHCenter,
                   self.um_label())
        p.end()
class BrightnessContrastDialog(QWidget):
    """Modeless brightness/contrast/gamma panel (the pathologist habit)."""

    def __init__(self, window) -> None:
        super().__init__(window, Qt.WindowType.Tool)
        self.setWindowTitle(tr("Brightness / Contrast"))
        self._window = window
        from PySide6.QtWidgets import (
            QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout,
        )
        lay = QVBoxLayout(self)
        self._sliders: dict[str, QSlider] = {}
        self._name_labels: dict[str, QLabel] = {}
        specs = (
            ("Brightness", -100, 100, 0),
            ("Contrast", -100, 100, 0),
            ("Gamma", -100, 100, 0),  # mapped: 0 -> 1.0, log-ish
        )
        for name, lo, hi, default in specs:
            row = QHBoxLayout()
            label = QLabel(f"{tr(name)}:")
            self._name_labels[name] = label
            row.addWidget(label)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(lo, hi)
            slider.setValue(default)
            slider.valueChanged.connect(self._apply)
            row.addWidget(slider)
            self._sliders[name] = slider
            lay.addLayout(row)
        reset = QPushButton(tr("Reset"))
        self._reset_btn = reset
        reset.clicked.connect(self._reset)
        lay.addWidget(reset)

    def retranslate(self) -> None:
        self.setWindowTitle(tr("Brightness / Contrast"))
        for name, label in self._name_labels.items():
            label.setText(f"{tr(name)}:")
        self._reset_btn.setText(tr("Reset"))

    def _values(self) -> tuple[float, float, float]:
        b = self._sliders["Brightness"].value() / 100.0
        c = self._sliders["Contrast"].value() / 100.0
        g = 1.0 if self._sliders["Gamma"].value() == 0 else 10.0 ** (
            self._sliders["Gamma"].value() / 100.0)  # -100..100 -> 0.1..10
        return b, c, g

    def _apply(self) -> None:
        b, c, g = self._values()
        self._window.view.set_bc_values(b, c, g)

    def _reset(self) -> None:
        for slider in self._sliders.values():
            slider.blockSignals(True)
            slider.setValue(0)
            slider.blockSignals(False)
        self._window.view.set_bc_values(0.0, 0.0, 1.0)
