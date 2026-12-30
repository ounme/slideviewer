"""Application entry point: ``python -m slideviewer [file]``."""

from __future__ import annotations

import gc
import os
import sys
import threading
import time

# Qt 6 dropped the ANGLE backend; an old shell/system QT_OPENGL=angle makes
# Qt print a qpa warning on every start (and is ignored anyway).  Drop the
# legacy value before Qt initializes its platform plugin.
if os.environ.get("QT_OPENGL", "").strip().lower() == "angle":
    os.environ.pop("QT_OPENGL", None)

from PySide6.QtWidgets import QApplication

from . import i18n
from .icon import app_icon
from .mainwindow import MainWindow
from .splash import SplashScreen, _MIN_SPLASH_S


def _preload_heavy_modules(done: threading.Event) -> None:
    """Warm optional heavy imports while the splash animates.

    ``zarr`` (~0.7 s cold) and ``pyarrow.parquet`` are imported lazily when a
    slide/sidecar is opened; doing it on the GUI thread froze the splash for
    ~0.5-1 s right after startup.  Importing on a worker keeps the timer alive
    (Python switches threads between bytecode slices).
    """
    try:
        import zarr  # noqa: F401
        import pyarrow.parquet  # noqa: F401
        import imagecodecs  # noqa: F401
    except Exception:
        pass
    finally:
        done.set()

#: Neutral dark theme.  Deliberately NOT black: the tissue is bright, and a
#: black chrome forces the eye to re-adapt on every glance off the slide.
#: Color is reserved for data — the chrome is shades of gray only.
DARK_QSS = """
QWidget { background: #2b2c30; color: #d6d6da; font-size: 12px; }
QMainWindow::separator { background: #1e1f22; width: 3px; height: 3px; }

QMenuBar { background: #2b2c30; border-bottom: 1px solid #3a3b40; }
QMenuBar::item { padding: 3px 8px; background: transparent; }
QMenuBar::item:selected { background: #3d3e44; border-radius: 3px; }


QMenu { background: #2e2f34; border: 1px solid #3a3b40; padding: 4px; }
QMenu::item { padding: 4px 22px 4px 24px; border-radius: 3px; }
QMenu::item:selected { background: #40414a; }
QMenu::separator { height: 1px; background: #3a3b40; margin: 4px 8px; }

QToolBar { background: #2b2c30; border: none; spacing: 4px; padding: 2px 4px; }
QComboBox {
    background: #232428; border: 1px solid #3a3b40; border-radius: 3px;
    padding: 2px 8px; min-height: 20px;
}
QComboBox:focus { border-color: #4a5a70; }
QComboBox::drop-down { border: none; width: 18px; }
QComboBox QAbstractItemView {
    background: #2e2f34; border: 1px solid #3a3b40;
    selection-background-color: #40414a; selection-color: #ffffff;
}

QStatusBar { background: #232428; border-top: 1px solid #3a3b40; }
QStatusBar QLabel { background: transparent; color: #b9bac0; }

QDockWidget::title {
    background: #26272b; color: #b9bac0;
    padding: 5px 8px; border-bottom: 1px solid #3a3b40;
}
QScrollArea { background: #26272b; border: none; }

QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical {
    background: #44454c; min-height: 30px; border-radius: 5px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal {
    background: #44454c; min-width: 30px; border-radius: 5px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QSplitter::handle { background: #1e1f22; }
QSplitter::handle:hover { background: #3d4e66; }

QToolTip { background: #2e2f34; color: #d6d6da; border: 1px solid #3a3b40; padding: 4px 6px; }

QPushButton {
    background: #3a3b40; border: 1px solid #4a4b52; border-radius: 4px;
    padding: 4px 14px; min-width: 60px;
}
QPushButton:hover { background: #44454c; }
QPushButton:pressed { background: #35363b; }
QPushButton:default { border-color: #4a5a70; }

QLineEdit, QSpinBox {
    background: #232428; border: 1px solid #3a3b40; border-radius: 3px;
    padding: 2px 6px; min-height: 20px;
}
QListView, QTreeView, QTableView {
    background: #26272b; border: 1px solid #3a3b40;
    selection-background-color: #40414a; selection-color: #ffffff;
}
"""


def create_app(argv: list[str]) -> QApplication:
    app = QApplication(argv)
    app.setApplicationName("SlideViewer")
    app.setOrganizationName("slideviewer")
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)
    i18n.load_language()
    return app


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    app = create_app(argv)
    slide = argv[1] if len(argv) > 1 and argv[1] else None
    # Collecting generation-2 while building 77k annotation objects caused
    # 100-300 ms stalls that froze the splash; keep GC paused for startup and
    # freeze the surviving objects before re-enabling it.
    gc_was_enabled = gc.isenabled()
    if gc_was_enabled:
        gc.disable()
    splash = SplashScreen(slide)
    splash.show()
    t0 = time.perf_counter()
    app.processEvents()
    preload_done = threading.Event()
    threading.Thread(target=_preload_heavy_modules, args=(preload_done,),
                     daemon=True).start()
    window = MainWindow()
    # Let the background imports finish while the splash keeps moving —
    # then opening the slide/sidecar imports nothing heavy on the GUI.
    while not preload_done.is_set():
        app.processEvents()
        time.sleep(0.004)
    if slide:
        splash.set_status("Opening slide")
        app.processEvents()
        window.open_path(slide)
    else:
        splash.set_status("Ready")
        app.processEvents()
    # Let the splash animate for a moment even on an instant empty start.
    deadline = t0 + _MIN_SPLASH_S
    while True:
        app.processEvents()
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        time.sleep(min(0.01, remaining))
    splash.set_status("Ready")
    app.processEvents()
    # Show the GUI immediately and let the splash dissolve on top of it in
    # the event loop — the window is usable before the fade even finishes.
    # Keep the splash above the freshly shown window (WindowStaysOnTopHint +
    # raise) so the fade is actually visible instead of the window covering
    # an opaque splash.
    window.show()
    app.processEvents()
    # Let the newly shown window finish its first fit/decoded frame (and its
    # OpenGL viewport kick) behind the still-opaque splash: starting the fade
    # too early exposed a not-yet-painted window and showed a flicker (and a
    # slide opened while hidden could still be at its pre-layout fit scale).
    settle_until = time.perf_counter() + 0.16
    view = getattr(window, "view", None)
    max_settle = time.perf_counter() + 1.2
    while True:
        app.processEvents()
        now = time.perf_counter()
        if now >= settle_until and (not slide or view is None
                                    or view.is_ready):
            break
        if now >= max_settle:
            break
        time.sleep(0.008)
    splash.start_fade_out()
    app.processEvents()
    if gc_was_enabled:
        gc.freeze()
        gc.enable()
    return int(app.exec())
