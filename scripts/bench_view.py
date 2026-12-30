"""Rendering benchmark for SlideViewer (offscreen).

Usage:
    python scripts/bench_view.py [slide-path]

Measures, on the project venv with QT_QPA_PLATFORM=offscreen:
  1. paint_ms@fit     — full repaint time at zoom-to-fit
  2. storm_ms         — 40 wheel zoom-outs with repaint after each
  3. settle_ms        — time from "zoom stopped" to all visible tiles cached
  4. pan_ms           — 20 small scroll steps with repaint after each
  5. paint_ms@zoomout — repaint right after the zoom-out storm (worst case:
                        hysteresis keeps a fine level, hundreds of tiles on screen)

Numbers are wall-clock on the raster engine; use them comparatively
(before vs after an optimization), not as absolute GPU-backed figures.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SLIDE = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "CMU-1-Small-Region.svs"

from PySide6.QtWidgets import QApplication

from slideviewer.mainwindow import MainWindow


def _apply_pending(view) -> None:
    apply_pending = getattr(view, "apply_pending", None)
    if apply_pending is not None:
        apply_pending()


def _has_pending(view) -> bool:
    has_pending = getattr(view, "has_pending", None)
    return bool(has_pending and has_pending())


def settle(app, window, deadline_s: float = 30.0) -> float:
    """Flush loads and wait until nothing is in flight; return elapsed ms."""
    start = time.perf_counter()
    while time.perf_counter() - start < deadline_s:
        app.processEvents()
        view = window.view
        if view.tile_loader is None:
            break
        view.flush_pending_loads()
        _apply_pending(view)
        if view.tile_loader.inflight_count() == 0 and not _has_pending(view):
            break
        time.sleep(0.004)
    return (time.perf_counter() - start) * 1000.0


def main() -> int:
    app = QApplication([])
    window = MainWindow()
    window.resize(1400, 900)
    window.show()
    app.processEvents()

    errors: list[str] = []
    window._show_error = lambda title, msg: errors.append(f"{title}: {msg}")
    if not window.open_path(str(SLIDE)):
        print(f"FAILED to open {SLIDE}: {errors}")
        return 1
    view = window.view

    # 1. paint at fit
    settle(app, window)
    t0 = time.perf_counter()
    view.viewport().repaint()
    paint_fit = (time.perf_counter() - t0) * 1000.0

    # 2. zoom-out storm: 40 wheel notches, repaint per notch
    t0 = time.perf_counter()
    for _ in range(40):
        view.zoom_out()
        view.viewport().repaint()
        app.processEvents()
    storm = (time.perf_counter() - t0) * 1000.0

    # 3. repaint immediately after the storm (worst case: fine level still selected)
    t0 = time.perf_counter()
    view.viewport().repaint()
    paint_storm = (time.perf_counter() - t0) * 1000.0
    level_after_storm = view.current_level

    # 4. settle: everything visible must become available
    settle_ms = settle(app, window)
    t0 = time.perf_counter()
    view.viewport().repaint()
    paint_settled = (time.perf_counter() - t0) * 1000.0

    # 5. pan storm: 20 small scroll steps
    hbar, vbar = view.horizontalScrollBar(), view.verticalScrollBar()
    t0 = time.perf_counter()
    for i in range(20):
        vbar.setValue(vbar.value() + 40)
        hbar.setValue(hbar.value() + 15)
        view.viewport().repaint()
        app.processEvents()
    pan = (time.perf_counter() - t0) * 1000.0

    # 6. zoom-in storm back to 100%
    for _ in range(40):
        view.zoom_in()
    settle(app, window)
    t0 = time.perf_counter()
    view.viewport().repaint()
    paint_100 = (time.perf_counter() - t0) * 1000.0

    src = view.slide_source
    print(f"slide              : {SLIDE.name} {src.dimensions[0]}x{src.dimensions[1]}, "
          f"{src.level_count} levels")
    print(f"paint_ms@fit       : {paint_fit:8.1f}")
    print(f"storm_ms (40 out)  : {storm:8.1f}")
    print(f"paint_ms@storm     : {paint_storm:8.1f}  (level selected: {level_after_storm})")
    print(f"settle_ms          : {settle_ms:8.1f}")
    print(f"paint_ms@settled   : {paint_settled:8.1f}")
    print(f"pan_ms (20 steps)  : {pan:8.1f}")
    print(f"paint_ms@100%      : {paint_100:8.1f}")
    print(f"cache              : {len(view.tile_cache)} tiles, "
          f"{view.tile_cache.bytes_used / 1048576:.0f} MiB")
    window.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
