"""Custom dark window chrome for the frameless main window.

The native white Windows title bar is replaced by a slim dark row that also
hosts the QMenuBar: app icon + title on the left, menus next to it, and
minimize / maximize / close buttons on the right.  Dragging uses Qt's native
system move (keeps Aero snap); edges are resized through ``WM_NCHITTEST`` in
MainWindow.nativeEvent.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QMenuBar, QToolButton, QWidget)

from .icon import app_icon
from .i18n import tr


def _button_icon(kind: str, color: QColor, size: int = 20) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color, 1.35)
    pen.setCapStyle(Qt.PenCapStyle.SquareCap)
    p.setPen(pen)
    c = size / 2.0
    if kind == "min":
        y = size * 0.68
        p.drawLine(int(size * 0.25), int(y), int(size * 0.75), int(y))
    elif kind == "max":
        r = int(size * 0.25)
        p.drawRect(r, r, int(size * 0.5) - 1, int(size * 0.5) - 1)
    elif kind == "restore":
        r = int(size * 0.25)
        s = int(size * 0.5)
        p.drawRect(r + 2, r - 1, s - 2, s - 2)
        p.drawLine(r, r + 2, r + s - 2, r + 2)
        p.drawLine(r, r + 2, r, r + s - 1)
        p.drawLine(r, r + s - 1, r + s - 3, r + s - 1)
        p.drawLine(r + s - 3, r + 3, r + s - 3, r + s - 1)
    else:  # close
        a, b = int(size * 0.27), int(size * 0.73)
        p.drawLine(a, a, b, b)
        p.drawLine(b, a, a, b)
    p.end()
    return QIcon(pm)


class TitleBar(QWidget):
    """Slim custom title bar with integrated menus and window buttons."""

    def __init__(self, window, menubar: QMenuBar) -> None:
        super().__init__(window)
        self._window = window
        self.setObjectName("titlebar")
        # Scale with the logical screen height so the bar keeps the same
        # visual weight on 1080p / 1440p / 4K instead of looking miniature.
        screen = window.screen() or QGuiApplication.primaryScreen()
        logical_h = screen.availableGeometry().height() if screen is not None else 1080
        self._scale = max(1.0, min(1.8, logical_h / 1080.0))
        s = self._scale
        height = int(round(46 * s))
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            #titlebar {{ background: #232428; border-bottom: 1px solid #1e1f22; }}
            #titlebar QLabel#title_label {{
                background: transparent; color: #e3e4e8;
                font-size: {int(round(14 * s))}px; font-weight: 700;
            }}
            #titlebar QMenuBar {{
                background: transparent; border: none; padding: 0; margin: 0;
                font-size: {int(round(13 * s))}px;
            }}
            #titlebar QMenuBar::item {{
                background: transparent;
                padding: {int(round(6 * s))}px {int(round(12 * s))}px;
                border-radius: {int(round(4 * s))}px;
            }}
            #titlebar QMenuBar::item:selected {{ background: #3d3e44; }}
            #titlebar QToolButton {{
                background: transparent; border: none; border-radius: 0;
                padding: 0; margin: 0; min-width: 0;
            }}
            #titlebar QToolButton:hover {{ background: #3a3b40; }}
            #titlebar QToolButton#tb_close:hover {{ background: #c42b1c; }}
        """)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(int(round(12 * s)), 0, 0, 0)
        lay.setSpacing(int(round(8 * s)))

        icon = QLabel(self)
        self._icon_label = icon
        icon_px = int(round(28 * s))
        icon.setFixedSize(icon_px, icon_px)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setContentsMargins(0, 0, 0, 0)
        icon.setPixmap(app_icon().pixmap(icon_px, icon_px))
        icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self._title = QLabel(window.windowTitle() or "SlideViewer", self)
        self._title.setObjectName("title_label")
        self._title.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._title.setFixedHeight(height)
        self._title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._title, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(int(round(18 * s)))
        menubar.setParent(self)
        lay.addWidget(menubar, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)

        self._btns: dict[str, QToolButton] = {}
        neutral = QColor(214, 214, 218)
        btn_icon_px = int(round(20 * s))
        btn_w = int(round(54 * s))
        specs = (("min", "Minimize", "min"),
                 ("max", "Maximize", "max"),
                 ("close", "Close", "close"))
        for key, tip, kind in specs:
            btn = QToolButton(self)
            btn.setObjectName(f"tb_{key}")
            btn.setToolTip(tr(tip))
            btn.setIcon(_button_icon(kind, neutral, btn_icon_px))
            btn.setIconSize(QSize(btn_icon_px, btn_icon_px))
            btn.setFixedSize(btn_w, height)
            btn.setAutoRaise(False)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if key == "min":
                btn.clicked.connect(window.showMinimized)
            elif key == "max":
                btn.clicked.connect(self.toggle_max)
            else:
                btn.clicked.connect(window.close)
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignTop)
            self._btns[key] = btn

        window.windowTitleChanged.connect(self.set_title)
        window.installEventFilter(self)
        self._drag_offset: QPoint | None = None
        self._sync_max()

    # -- window state ------------------------------------------------------

    def set_title(self, title: str) -> None:
        self._title.setText(title or "SlideViewer")

    def toggle_max(self) -> None:
        if self._window.isMaximized():
            self._window.showNormal()
        else:
            self._window.showMaximized()
        self._sync_max()

    def retranslate(self) -> None:
        tips = {
            "min": tr("Minimize"),
            "max": tr("Restore") if self._window.isMaximized() else tr("Maximize"),
            "close": tr("Close"),
        }
        for key, btn in self._btns.items():
            btn.setToolTip(tips.get(key, ""))

    def _sync_max(self) -> None:
        maxed = self._window.isMaximized()
        btn = self._btns.get("max")
        if btn is not None:
            btn.setToolTip(tr("Restore") if maxed else tr("Maximize"))
            px = int(round(20 * self._scale))
            btn.setIcon(_button_icon("restore" if maxed else "max",
                                     QColor(214, 214, 218), px))

    def eventFilter(self, obj, event) -> bool:
        if obj is self._window and event.type() == QEvent.Type.WindowStateChange:
            self._sync_max()
        return super().eventFilter(obj, event)

    # -- dragging / double-click maximize ---------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._window.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = (event.globalPosition().toPoint()
                                 - self._window.frameGeometry().topLeft())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (
                event.buttons() & Qt.MouseButton.LeftButton):
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_max()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
