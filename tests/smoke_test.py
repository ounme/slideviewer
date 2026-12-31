"""Smoke tests for SlideViewer.

Run with the project venv:

    python tests/smoke_test.py

Covers: (a) OmeTiffSource metadata and region reads, (b) LRU cache eviction
under a tiny byte budget, (c) an offscreen GUI session that opens the
synthetic OME-TIFF, forces tile loading and repaints.  Prints PASS/FAIL per
check and exits non-zero if anything failed.
"""

from __future__ import annotations

import math
import os
import sys
import time
import traceback
from pathlib import Path
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np

TEST_FILE = ROOT / "test_data" / "sample.ome.tif"

_results: list[tuple[str, bool, str]] = []
_checks: list[tuple[str, object]] = []


def check(name: str):
    def decorator(fn):
        _checks.append((name, fn))

    return decorator


def require_file() -> None:
    if not TEST_FILE.is_file():
        raise RuntimeError(
            f"{TEST_FILE} not found — run scripts/make_test_slide.py first"
        )


# --------------------------------------------------------------------------
# (a0) geometry simplification
# --------------------------------------------------------------------------


@check("douglas-peucker: shape kept, collinear dropped, cap honoured")
def _():
    from slideviewer.annotations import douglas_peucker

    square = [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (20.0, 20.0),
              (10.0, 20.0), (0.0, 20.0), (0.0, 0.0)]
    out = douglas_peucker(square, eps=0.5)
    assert len(out) <= 5, f"collinear points kept: {out}"
    assert out[0] == out[-1], "ring must stay closed"

    wiggle = [(float(i), (2.0 if i % 2 else 0.0)) for i in range(21)]
    out = douglas_peucker(wiggle, eps=3.0)
    assert len(out) < len(wiggle), "no simplification happened"
    # below the deviation amplitude nothing may be dropped
    out = douglas_peucker(wiggle, eps=0.5)
    assert len(out) == len(wiggle), "eps below deviation must keep all points"

    big = [(float(i % 7), float(i)) for i in range(500)]
    out = douglas_peucker(big, eps=0.01, max_points=24)
    assert len(out) <= 24, f"cap violated: {len(out)}"


@check("wkb: all geometry types round-trip byte-exact in coordinates")
def _():
    from slideviewer.wkbio import read_wkb, write_wkb

    geoms = [
        {"type": "Point", "coordinates": [12.5, -3.25]},
        {"type": "LineString", "coordinates": [(0.0, 0.0), (1.5, 2.5), (3.0, 4.0)]},
        {"type": "Polygon", "coordinates": [[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0),
                                             (0.0, 10.0), (0.0, 0.0)]]},
        {"type": "MultiPolygon", "coordinates": [
            [[(0.0, 0.0), (5.0, 0.0), (5.0, 5.0), (0.0, 5.0), (0.0, 0.0)]],
            [[(8.0, 8.0), (9.0, 8.0), (9.0, 9.0), (8.0, 9.0), (8.0, 8.0)]],
        ]},
    ]
    for g in geoms:
        back = read_wkb(write_wkb(g))
        assert back["type"] == g["type"]
        assert back["coordinates"] == g["coordinates"], f"{g['type']} mismatch"
    assert read_wkb(b"") is None


# --------------------------------------------------------------------------
# (a) OME-TIFF source
# --------------------------------------------------------------------------


@check("ometiff metadata")
def _():
    require_file()
    from slideviewer.sources import OmeTiffSource

    src = OmeTiffSource(TEST_FILE)
    try:
        assert src.level_count == 3, f"level_count={src.level_count}"
        assert src.dimensions == (2048, 2048), f"dimensions={src.dimensions}"
        assert list(src.level_dimensions) == [
            (2048, 2048),
            (1024, 1024),
            (512, 512),
        ], f"level_dimensions={list(src.level_dimensions)}"
        downs = list(src.level_downsamples)
        assert np.allclose(downs, [1.0, 2.0, 4.0]), f"downsamples={downs}"
        assert src.channel_count == 3, f"channels={src.channel_count}"
        assert tuple(src.channel_names) == ("DAPI", "FITC", "TRITC"), (
            f"names={src.channel_names}"
        )
        assert src.mpp is not None and abs(src.mpp - 0.25) < 1e-9, f"mpp={src.mpp}"
    finally:
        src.close()


@check("read_region shapes per level")
def _():
    require_file()
    from slideviewer.sources import OmeTiffSource

    src = OmeTiffSource(TEST_FILE)
    try:
        for level, (w, h) in enumerate(src.level_dimensions):
            arr = src.read_region((10, 20), level, (128, 96), -1)
            assert arr.shape == (96, 128, 4), f"level {level}: shape={arr.shape}"
            assert arr.dtype == np.uint8, f"level {level}: dtype={arr.dtype}"
            # fully inside the slide -> fully opaque
            assert arr[..., 3].min() == 255, f"level {level}: alpha={arr[..., 3].min()}"
    finally:
        src.close()


@check("out-of-bounds region handling")
def _():
    require_file()
    from slideviewer.sources import OmeTiffSource

    src = OmeTiffSource(TEST_FILE)
    try:
        # window sticking out past the bottom-right corner of level 0
        arr = src.read_region((2000, 2000), 0, (256, 256), -1)
        assert arr.shape == (256, 256, 4), f"shape={arr.shape}"
        assert arr[-1, -1, 3] == 0, "expected transparent out-of-bounds pixel"
        assert arr[0, 0, 3] == 255, "expected opaque in-bounds pixel"
        assert arr[..., :3].max() > 0, "in-bounds area must not be empty"
    finally:
        src.close()


@check("channel pixels differ / selection works")
def _():
    require_file()
    from slideviewer.sources import OmeTiffSource

    src = OmeTiffSource(TEST_FILE)
    try:
        loc, size = (300, 300), (128, 128)
        composite = src.read_region(loc, 0, size, -1)
        ch0 = src.read_region(loc, 0, size, 0)
        ch1 = src.read_region(loc, 0, size, 1)
        ch2 = src.read_region(loc, 0, size, 2)

        # channels must not be identical to each other
        assert not np.array_equal(ch0[..., 0], ch1[..., 0])
        assert not np.array_equal(ch1[..., 0], ch2[..., 0])

        # single-channel mode is grayscale: R == G == B
        assert np.array_equal(ch0[..., 0], ch0[..., 1])
        assert np.array_equal(ch0[..., 1], ch0[..., 2])

        # composite R/G/B planes come from the first three channels
        assert np.array_equal(composite[..., 0], ch0[..., 0])
        assert np.array_equal(composite[..., 1], ch1[..., 1])
        assert not np.array_equal(composite[..., 0], composite[..., 1])

        # unknown channel index falls back to a valid channel instead of crashing
        fallback = src.read_region(loc, 0, size, 99)
        assert fallback.shape == (128, 128, 4)
    finally:
        src.close()


@check("open_slide factory")
def _():
    require_file()
    from slideviewer.sources import OmeTiffSource, open_slide

    src = open_slide(TEST_FILE)
    try:
        assert isinstance(src, OmeTiffSource), type(src)
    finally:
        src.close()
    try:
        open_slide(ROOT / "test_data" / "bogus.svs")
    except Exception:
        pass
    else:
        raise AssertionError("opening a missing .svs should have failed")


# --------------------------------------------------------------------------
# (b) LRU cache
# --------------------------------------------------------------------------


@check("tile cache LRU eviction")
def _():
    from PySide6.QtWidgets import QApplication

    from slideviewer.cache import TileCache

    if QApplication.instance() is None:
        QApplication([])

    tile_bytes = 256 * 256 * 4
    cache = TileCache(budget_bytes=4 * tile_bytes)
    keys = []
    for i in range(5):
        key = (0, i, 0, -1)
        keys.append(key)
        cache.put(key, QPixmap_for_test())

    assert len(cache) == 4, f"len={len(cache)}"
    assert cache.peek(keys[0]) is None, "oldest tile should have been evicted"
    assert cache.peek(keys[4]) is not None
    assert cache.bytes_used <= cache.budget

    # touching keys[1] makes keys[2] the next victim
    assert cache.get(keys[1]) is not None
    cache.put((0, 99, 0, -1), QPixmap_for_test())
    assert cache.peek(keys[2]) is None, "expected keys[2] evicted after recency bump"
    assert cache.peek(keys[1]) is not None

    cache.clear()
    assert len(cache) == 0 and cache.bytes_used == 0


def QPixmap_for_test():
    from PySide6.QtGui import QPixmap

    return QPixmap(256, 256)


# --------------------------------------------------------------------------
# (c) offscreen GUI
# --------------------------------------------------------------------------


@check("offscreen GUI session")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    # the startup splash paints its animated frame and closes cleanly
    from slideviewer.splash import SplashScreen
    splash = SplashScreen(str(TEST_FILE))
    splash.show()
    splash.set_status("Opening slide")
    app.processEvents()
    shot = splash.grab()
    assert not shot.isNull() and shot.width() >= 800
    splash.start_fade_out(60)
    deadline = time.time() + 2.0
    while splash.isVisible() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert not splash.isVisible(), "splash did not fade out and close"
    window = MainWindow()
    window.show()
    app.processEvents()
    assert not window.windowIcon().isNull(), "app icon missing on main window"
    assert window.menuBar() is window._menubar, "title-bar menu bar not wired"
    assert window._titlebar.isVisible(), "custom title bar missing"

    # opening must not raise; errors go through _show_error (patched to not
    # block offscreen on a modal dialog)
    errors: list[str] = []
    window._show_error = lambda title, msg: errors.append(f"{title}: {msg}")
    assert window.open_path(str(TEST_FILE)) is True, f"open failed: {errors}"
    assert not errors, f"errors: {errors}"
    app.processEvents()

    # failed open path returns False instead of raising
    assert window.open_path(str(ROOT / "test_data" / "missing.tif")) is False
    assert errors, "expected a message box for the missing file"

    status = window.status_summary()
    assert "2048" in status and "2048" in status, f"status lacks dims: {status}"
    assert "µm/px" in status, f"status lacks mpp: {status}"
    assert "zoom" in status, f"status lacks zoom: {status}"
    assert "level" in status, f"status lacks level: {status}"

    view = window.view

    # repaint immediately while the first batch is still in flight: misses
    # must paint placeholders without raising
    assert view.tile_loader is not None and view.tile_loader.inflight_count() > 0
    view.viewport().repaint()
    app.processEvents()

    # force tile loading without waiting for the debounce timer
    view.flush_pending_loads()
    loader = view.tile_loader
    assert loader is not None
    deadline = time.time() + 15.0
    while loader.inflight_count() > 0 and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert loader.inflight_count() == 0, "tile loads did not finish in time"
    assert len(view.tile_cache) > 0, "cache stayed empty after loading"

    # the load batch must have populated parent levels too (they serve as
    # upscaled placeholders while fine tiles are loading).  The visible level
    # depends on the (timing-sensitive) opening zoom, so derive it from the
    # view instead of assuming level 0: a faster machine may finish the fit
    # animation before the flush, landing on a coarser level.
    level_count = view.slide_source.level_count
    level = view._item.select_level()
    levels_cached = {key[0] for key in view.tile_cache.keys()}
    assert levels_cached.issuperset({level, min(level + 1, level_count - 1)}), (
        f"levels in cache: {levels_cached} (visible level {level})"
    )

    # paint path (cached tiles + placeholders) must not raise
    view.viewport().repaint()
    app.processEvents()

    # zoom in -> zoom percent grows and the status bar follows once the
    # (tile-gated) animation finishes
    before = view.zoom_percent()
    view.zoom_in()
    app.processEvents()
    assert view.zoom_percent() > before, "zoom_in had no effect"
    deadline = time.time() + 15.0
    while view.zoom_timer_active and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert f"{view.zoom_percent():.0f}%" in window.status_summary()

    view.zoom_to_fit()
    view.zoom_actual()
    deadline = time.time() + 15.0
    while view.zoom_timer_active and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    assert abs(view.zoom_percent() - 100.0) < 1e-6, "zoom_actual != 100%"
    view.viewport().repaint()
    app.processEvents()

    # zooming far out must move the pyramid level selection to a coarser level
    for _ in range(30):
        view.zoom_out()
    # the zoom is tile-gated: drain loads so the animation can advance
    deadline = time.time() + 30.0
    while view.zoom_timer_active and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    view.viewport().repaint()
    app.processEvents()
    assert view.current_level == view.slide_source.level_count - 1, (
        f"expected coarsest level after heavy zoom-out, got {view.current_level}"
    )

    # channel switch: cache resets, loads again, no exceptions, no growth
    cache_sizes = [view.tile_cache.bytes_used]
    for mode in (0, 1, 2, -1):
        view.set_channel_mode(mode)
        view.flush_pending_loads()
        deadline = time.time() + 15.0
        while loader.inflight_count() > 0 and time.time() < deadline:
            app.processEvents()
            time.sleep(0.005)
        view.viewport().repaint()
        app.processEvents()
        cache_sizes.append(view.tile_cache.bytes_used)
    assert len(view.tile_cache) > 0
    assert view.tile_cache.bytes_used <= view.tile_cache.budget
    assert all(s <= view.tile_cache.budget for s in cache_sizes), cache_sizes

    window.close()
    app.processEvents()

    # Regression: startup (splash) opens the slide while the main window is
    # still hidden.  The warmup fit used the pre-layout viewport (~0.1%) and
    # the window stayed microscopic after show.  It must fit the real size.
    from PySide6.QtCore import QSettings
    _st = QSettings()
    _st.beginGroup("viewstate")
    _st.remove(str(TEST_FILE.resolve()))
    _st.endGroup()
    hidden = MainWindow()
    hidden.resize(1000, 700)
    hidden._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    try:
        assert hidden.open_path(str(TEST_FILE)) is True
        hidden.show()
        app.processEvents()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            app.processEvents()
            hidden.view.flush_pending_loads()
            hidden.view.apply_pending()
            if hidden.view.is_ready and hidden.view.zoom_percent() > 10.0:
                break
            time.sleep(0.005)
        assert hidden.view.zoom_percent() > 10.0, (
            f"hidden-open fit stayed microscopic: {hidden.view.zoom_percent():.2f}%")
    finally:
        hidden.close()
        app.processEvents()


# --------------------------------------------------------------------------
# (d) rendering performance regressions
# --------------------------------------------------------------------------


@check("paint after zoom-in storm is cull-bounded")
def _():
    """Regression: paint() once iterated the WHOLE slide grid because
    option.exposedRect is the full boundingRect in Qt.  A single repaint at
    extreme zoom must stay far below half a second offscreen."""
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.resize(1200, 800)
    window.show()
    app.processEvents()
    errors: list[str] = []
    window._show_error = lambda title, msg: errors.append(f"{title}: {msg}")
    assert window.open_path(str(TEST_FILE)) is True, f"open failed: {errors}"
    view = window.view

    for _ in range(30):
        view.zoom_in()
    view.flush_pending_loads()
    loader = view.tile_loader
    deadline = time.time() + 15.0
    while loader.inflight_count() > 0 and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert loader.inflight_count() == 0, "tile loads did not finish in time"

    t0 = time.perf_counter()
    view.viewport().repaint()
    app.processEvents()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 500.0, f"repaint after zoom-in storm took {elapsed_ms:.0f} ms"
    window.close()
    app.processEvents()


@check("wheel zoom animates and settles")
def _():
    require_file()
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    app.processEvents()

    # the zoom gate holds animation until the visible tiles are loaded —
    # settle (and let the gate open) so the wheel step may advance immediately
    loader = view.tile_loader
    assert loader is not None
    deadline = time.time() + 15.0
    while ((not view.is_ready or loader.inflight_count() > 0)
           and time.time() < deadline):
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert view.is_ready, "view never became ready"

    before = view.zoom_percent()
    center = view.viewport().rect().center()
    event = QWheelEvent(
        QPointF(center), QPointF(center), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )
    view.wheelEvent(event)
    # transactional zoom: the animation holds until the target state's
    # tiles are decoded, then settles exactly on the 1.25x target
    deadline = time.time() + 15.0
    while view.zoom_timer_active and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert view.zoom_percent() > before, "wheel zoom had no effect"
    expected = before * 1.25
    got = view.zoom_percent()
    assert abs(got - expected) / expected < 0.02, (
        f"expected ~{expected:.1f}% after one wheel notch, got {got:.1f}%"
    )

    # pixelDelta-only wheel event (precision touchpad / high-res mouse on
    # Windows) must zoom too, and must work when delivered through the
    # viewport event filter (the path a real GUI wheel event takes).
    deadline = time.time() + 15.0
    while (view.zoom_timer_active or loader.inflight_count() > 0) and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    before_px = view.zoom_percent()
    center = view.viewport().rect().center()
    px_event = QWheelEvent(
        QPointF(center), QPointF(center), QPoint(0, 60), QPoint(0, 0),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )
    app.sendEvent(view.viewport(), px_event)
    deadline = time.time() + 15.0
    while view.zoom_timer_active and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert view.zoom_percent() > before_px, "pixelDelta wheel zoom had no effect"
    window.close()
    app.processEvents()


@check("worker results apply in batches")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view

    loader = view.tile_loader
    assert loader is not None
    deadline = time.time() + 15.0
    while time.time() < deadline:
        app.processEvents()
        view.flush_pending_loads()
        view.apply_pending()
        if loader.inflight_count() == 0 and not view.has_pending():
            break
        time.sleep(0.005)
    assert loader.inflight_count() == 0 and not view.has_pending()
    assert len(view.tile_cache) > 0, "batched application left the cache empty"
    window.close()
    app.processEvents()


# --------------------------------------------------------------------------
# (e) own SVS backend (direct TIFF tile access)
# --------------------------------------------------------------------------

SVS_FILES = {
    "CMU-1-Small-Region.svs": ((2220, 2967), 1),
    "CMU-1-JP2K-33005.svs": ((46000, 32893), 3),
    "CMU-3.svs": ((66000, 45402), 4),
}


@check("svs backend metadata + region reads")
def _():
    from slideviewer.sources import open_slide
    from slideviewer.svs import SvsSource

    available = {n: e for n, e in SVS_FILES.items() if (ROOT / n).is_file()}
    if not available:
        print("    (no CMU .svs files in project root — skipped)", end=" ")
        return
    for name, (dims, nlevels) in available.items():
        path = ROOT / name
        src = SvsSource(path)
        try:
            assert src.dimensions == dims, (name, src.dimensions)
            assert src.level_count == nlevels, (name, src.level_count)
            assert src.mpp is not None and abs(src.mpp - 0.499) < 1e-3
            assert src.channel_count == 3
            for lvl in range(nlevels):
                x = min(1000, dims[0] - 256)
                y = min(1000, dims[1] - 256)
                arr = src.read_region((x, y), lvl, (256, 256), -1)
                assert arr.shape == (256, 256, 4) and arr.dtype == np.uint8
                assert arr[..., 3].min() == 255, f"{name} lvl{lvl} alpha"
            # out-of-bounds reads come back transparent at the far corner
            oob = src.read_region((dims[0] - 100, dims[1] - 100), 0, (256, 256), -1)
            assert oob[-1, -1, 3] == 0 and oob[0, 0, 3] == 255
            # single-channel mode renders grayscale
            ch1 = src.read_region((100, 100), 0, (128, 128), 1)
            assert np.array_equal(ch1[..., 0], ch1[..., 1])
            assert np.array_equal(ch1[..., 1], ch1[..., 2])
            # factory prefers the custom backend
            assert open_slide(path).__class__ is SvsSource
        finally:
            src.close()


# --------------------------------------------------------------------------
# (f) JPEG2000 DWT reduction reads
# --------------------------------------------------------------------------


@check("jp2k reduced-resolution reads")
def _():
    """reduction=k must return a size/2**k image covering the same native
    window, close to a box-mean of the full decode, and be gated per level."""
    jp2k = ROOT / "CMU-1-JP2K-33005.svs"
    jpeg = ROOT / "CMU-3.svs"
    if not jp2k.is_file() or not jpeg.is_file():
        print("    (CMU files missing — skipped)", end=" ")
        return
    from slideviewer.svs import SvsSource

    src = SvsSource(jp2k)
    try:
        assert src.supports_reduction(0), "JP2K level must support reduction"
        ds = src.level_downsamples[0]
        loc = (960 * ds, 960 * ds)
        full = src.read_region(loc, 0, (240, 240), -1, reduction=0)[..., :3].astype(float)
        for k in (1, 2, 3):
            s = 1 << k
            red = src.read_region(loc, 0, (240 // s, 240 // s), -1, reduction=k)
            assert red.shape == (240 // s, 240 // s, 4), red.shape
            assert red[..., 3].min() == 255
            box = full.reshape(240 // s, s, 240 // s, s, 3).mean(axis=(1, 3))
            assert np.abs(red[..., :3].astype(float) - box).mean() < 2.0, k
        # OOB alpha works at reduced resolution too
        oob = src.read_region(
            (src.dimensions[0] - 100, src.dimensions[1] - 100), 0, (128, 128), -1, reduction=1
        )
        assert oob.shape == (128, 128, 4)
        assert oob[..., 3].min() == 0 and oob[..., 3].max() == 255
    finally:
        src.close()

    jpg = SvsSource(jpeg)
    try:
        assert not jpg.supports_reduction(0), "JPEG level must not claim reduction"
        arr = jpg.read_region((1000, 1000), 0, (256, 256), -1, reduction=2)
        assert arr.shape == (256, 256, 4), "JPEG reduction must be ignored (full size)"
    finally:
        jpg.close()


# --------------------------------------------------------------------------
# (g) QPTIFF backend (multi-channel pyramidal TIFF)
# --------------------------------------------------------------------------


@check("qptiff reader (synthetic multi-channel file)")
def _():
    import tempfile

    import tifffile

    from slideviewer.qptiff import QptiffSource
    from slideviewer.sources import open_slide

    rng = np.random.default_rng(11)
    ch0 = rng.integers(0, 255, (384, 512), dtype=np.uint8)
    ch1 = rng.integers(0, 255, (384, 512), dtype=np.uint8)

    def half(a):
        return a.reshape(a.shape[0] // 2, 2, a.shape[1] // 2, 2).mean(axis=(1, 3)).astype(np.uint8)

    xml = (
        "<PerkinElmer-QPI-ImageDescription>"
        '<Image Name="DAPI" SampleIndex="0"/>'
        '<Image Name="FITC" SampleIndex="1"/>'
        "</PerkinElmer-QPI-ImageDescription>"
    )
    tag = (270, "s", len(xml), xml, False)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic.qptiff"
        with tifffile.TiffWriter(path) as tif:
            for plane in (ch0, ch1, half(ch0), half(ch1)):
                tif.write(plane, tile=(128, 128), compression="lzw",
                          metadata=None, extratags=[tag])

        assert open_slide(path).__class__ is QptiffSource
        src = QptiffSource(path)
        try:
            assert src.dimensions == (512, 384) and src.level_count == 2
            assert src.channel_count == 2 and src.channel_names == ("DAPI", "FITC")
            assert list(src.level_dimensions) == [(512, 384), (256, 192)]

            comp = src.read_region((0, 0), 0, (200, 150), -1)
            assert comp.shape == (150, 200, 4) and comp.dtype == np.uint8
            assert comp[..., 3].min() == 255
            assert np.array_equal(comp[..., 0], ch0[:150, :200])
            assert np.array_equal(comp[..., 1], ch1[:150, :200])

            single = src.read_region((0, 0), 0, (200, 150), 1)
            assert np.array_equal(single[..., 0], single[..., 1])
            assert np.array_equal(single[..., 0], ch1[:150, :200])

            lvl1 = src.read_region((0, 0), 1, (128, 96), -1)
            assert np.array_equal(lvl1[..., 0], half(ch0)[:96, :128])
            assert np.array_equal(lvl1[..., 1], half(ch1)[:96, :128])

            oob = src.read_region((450, 330), 0, (100, 80), -1)
            assert oob.shape == (80, 100, 4)
            assert oob[-1, -1, 3] == 0 and oob[0, 0, 3] == 255
        finally:
            src.close()


# --------------------------------------------------------------------------
# (h) real-world QPTIFF (conditional on the file being present)
# --------------------------------------------------------------------------


@check("real QPTIFF (17642.22, if present)")
def _():
    path = ROOT / "17642.22_MelA+Tr+CD1632025-01-21_11_52_05.qptiff"
    if not path.is_file():
        print("    (file not in project root — skipped)", end=" ")
        return
    from slideviewer.qptiff import QptiffSource
    from slideviewer.sources import open_slide

    assert open_slide(path).__class__.__name__ == "QptiffSource"
    src = QptiffSource(path)
    try:
        assert src.channel_count >= 3, src.channel_count
        assert src.level_count >= 4, src.level_count
        w, h = src.dimensions
        assert w > 50000 and h > 40000, src.dimensions
        for mode in (-1, 0, src.channel_count - 1):
            arr = src.read_region((w // 3, h // 3), 0, (256, 256), mode)
            assert arr.shape == (256, 256, 4) and arr.dtype == np.uint8
            assert arr[..., 3].min() == 255
        coarse = src.read_region((0, 0), src.level_count - 1, (64, 64), -1)
        assert coarse.shape == (64, 64, 4)
        oob = src.read_region((w - 50, h - 50), 0, (128, 128), -1)
        assert oob[-1, -1, 3] == 0 and oob[0, 0, 3] == 255
    finally:
        src.close()


# --------------------------------------------------------------------------
# (i) display gating: no progressive square reveal, ever
# --------------------------------------------------------------------------


@check("opening gates the display until the first view is decoded")
def _():
    require_file()
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    loader = view.tile_loader
    assert loader is not None

    # immediately after open: hidden, not ready, zoom input ignored
    assert not view.is_ready
    assert not view.slide_item.isVisible()
    view.zoom_in()
    view.wheelEvent(
        QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(0, 0), QPoint(0, 120),
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
    )
    app.processEvents()
    assert not view.zoom_timer_active, "zoom animation started during warmup"

    # draining loads flips readiness and reveals the fully-decoded frame
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert view.is_ready, "view never became ready"
    assert view.slide_item.isVisible()
    # the dropped input left the view exactly at the fit (a layout re-fit
    # while the gate was closed is allowed; a zoom step is not)
    src = view.slide_source
    vp = view.viewport().rect()
    fit = min(vp.width() / src.dimensions[0], vp.height() / src.dimensions[1]) * 0.98
    assert abs(view.transform().m11() - fit) < fit * 0.02, (
        f"zoom advanced during warmup: {view.transform().m11():.4f} vs fit {fit:.4f}")
    view.viewport().repaint()
    app.processEvents()

    # channel switch re-gates until the new mode is decoded
    view.set_channel_mode(1)
    assert not view.is_ready
    assert not view.slide_item.isVisible()
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        view.flush_pending_loads()
        view.apply_pending()
        app.processEvents()
        time.sleep(0.005)
    assert view.is_ready and view.slide_item.isVisible()
    view.viewport().repaint()
    app.processEvents()
    window.close()
    app.processEvents()


# --------------------------------------------------------------------------
# (j) annotation model + overlay
# --------------------------------------------------------------------------


@check("annotation model: GeoJSON round-trip + COCO import")
def _():
    import tempfile

    from slideviewer.annotations import AnnotationObject, AnnotationStore

    store = AnnotationStore()
    store.add_set("ph.tcell", "T cells")
    store.add_set("ph.cd8", "CD8+ cells", (10, 200, 10), parents=["ph.tcell"])
    store.add_set("clu:1", "cluster 1", (255, 150, 0), properties={
        "n_spots": 207,
        "markers": [["IGHA2", 1.73], ["MMP9", 1.51]],
        "composition": [["Connective", 57.3], ["Epithelial", 28.8]],
    })
    store.add_object(AnnotationObject(
        id="c1",
        geometry={"type": "Point", "coordinates": [100.0, 200.0]},
        properties={"source": "human", "top_genes": [["CALD1", 48.7]]},
        sets=["ph.cd8"],
    ))
    with tempfile.TemporaryDirectory() as tmp:
        slide = Path(tmp) / "slide.svs"
        slide.write_bytes(b"fake")
        store.save_sidecar_for(slide)
        loaded = AnnotationStore.load_sidecar_for(slide)
        assert loaded is not None and len(loaded.objects) == 1
        assert loaded.sets["ph.cd8"].parents == ["ph.tcell"]
        props = loaded.sets["clu:1"].properties
        assert props["n_spots"] == 207 and props["markers"][0] == ["IGHA2", 1.73]
        assert props["composition"][0] == ["Connective", 57.3]
        obj = loaded.objects[0]
        assert obj.geometry["coordinates"] == [100.0, 200.0]
        assert obj.sets == ["ph.cd8"]
        assert obj.properties["source"] == "human"
        assert obj.properties["top_genes"] == [["CALD1", 48.7]]

    # binary cache round-trip: same data through parquet+WKB
    with tempfile.TemporaryDirectory() as tmp:
        bin_path = Path(tmp) / "cache.bin"
        store.save_binary(bin_path)
        loaded = AnnotationStore.load_binary(bin_path)
        assert loaded.slide_path == str(slide)
        assert len(loaded.objects) == 1
        assert loaded.sets["clu:1"].properties["markers"][0] == ["IGHA2", 1.73]
        assert loaded.sets["ph.cd8"].parents == ["ph.tcell"]
        assert loaded.sets["clu:1"].alpha is None or loaded.sets["clu:1"].alpha == 220
        lo = loaded.objects[0]
        assert lo.id == "c1" and lo.sets == ["ph.cd8"]
        assert lo.properties["top_genes"] == [["CALD1", 48.7]]

    # cache preference: fresh bin wins, stale bin falls back to JSON
    with tempfile.TemporaryDirectory() as tmp:
        slide2 = Path(tmp) / "s.svs"
        slide2.write_bytes(b"fake")
        store.save_sidecar_for(slide2)
        bin2 = Path(str(slide2) + ".annotations.bin")
        assert bin2.is_file(), "save_sidecar_for must write the binary cache"
        fresh = AnnotationStore.load_sidecar_for(slide2)
        assert fresh is not None and len(fresh.objects) == 1
        # touching the JSON makes the cache stale -> JSON parse re-warms it
        import os
        os.utime(slide2.with_name(slide2.name + ".annotations.json"), (0, 0))
        stale = AnnotationStore.load_sidecar_for(slide2)
        assert stale is not None and len(stale.objects) == 1
        assert bin2.stat().st_mtime > 0

    midog = ROOT / "test_data" / "midogpp" / "MIDOGpp.json"
    if midog.is_file():
        imported = AnnotationStore.from_coco(midog, "541.tiff")
        assert len(imported.objects) == 16
        assert len(imported.sets) == 2
        geom = imported.objects[0].geometry
        assert geom["type"] == "Polygon"
        xs = [p[0] for p in geom["coordinates"][0]]
        assert 0 <= min(xs) <= max(xs) <= 7215, "bbox outside image width"
    else:
        print("    (MIDOG++ not downloaded — skipped import part)", end=" ")


@check("annotation overlay paints offscreen")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    store = AnnotationStore()
    store.add_set("tumor", "tumor", (220, 40, 40))
    store.add_object(AnnotationObject(
        id="p1", geometry={"type": "Point", "coordinates": [500.0, 500.0]}, sets=["tumor"]))
    store.add_object(AnnotationObject(
        id="r1", geometry={"type": "Polygon", "coordinates": [[[600.0, 600.0], [900.0, 600.0],
                                                               [900.0, 900.0], [600.0, 900.0],
                                                               [600.0, 600.0]]]},
                         sets=["tumor"]))
    view.set_annotations(store)
    assert view.annotation_count == 2
    view.viewport().repaint()
    app.processEvents()
    window._annotations_action.setChecked(False)
    view.viewport().repaint()
    app.processEvents()
    window._annotations_action.setChecked(True)
    view.viewport().repaint()
    app.processEvents()
    window.close()
    app.processEvents()


@check("annotation overview: per-tile raster, band cache, frozen mid-zoom")
def _():
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.viewport import SlideView

    app = QApplication.instance() or QApplication([])
    view = SlideView()
    store = AnnotationStore()
    store.add_set("s", "s", (200, 80, 80))
    for i in range(600):
        store.add_object(AnnotationObject(
            id=f"p{i}",
            geometry={"type": "Point",
                      "coordinates": [float(40 + (i % 30) * 60),
                                      float(40 + (i // 30) * 60)]},
            sets=["s"]))
    # a region large enough to need a real footprint, not a dot
    store.add_object(AnnotationObject(
        id="r", geometry={"type": "Polygon", "coordinates": [[
            [400.0, 400.0], [600.0, 400.0], [600.0, 600.0], [400.0, 600.0],
            [400.0, 400.0]]]}, sets=["s"]))
    view.set_annotations(store)
    app.processEvents()
    layer = view._annotations
    assert layer._buckets, "dense layer must be spatially indexed"

    img = layer._points_tile_image(0, 0, 0.5)
    assert not img.isNull()
    assert any(bytes(img.constBits())), "overview tile stayed empty"
    # same zoom band (2x steps): the cached tile is blitted, not re-rendered
    assert layer._points_tile_image(0, 0, 0.52) is img

    # while the eased zoom animation runs the settled band is kept as is ...
    view._zoom_timer.start()
    try:
        assert layer._points_tile_image(0, 0, 2.0) is img
    finally:
        view._zoom_timer.stop()
    # ... and the settled frame rasterizes the new band exactly once
    assert layer._points_tile_image(0, 0, 2.0) is not img

    # bands go NEGATIVE below 1.0: a tile rasterized at fit resolution must
    # not be reused at a 3x higher zoom (clamping every scale under 1.0 to
    # band 0 made the overview upsample its fit-resolution tile into blocks)
    fit = layer._points_tile_image(0, 0, 0.06)
    assert fit is not img
    assert fit.width() < img.width()

    # any data change drops the overview tiles with the rest of the cache
    layer.add_entry(AnnotationObject(
        id="extra", geometry={"type": "Point", "coordinates": [10.0, 10.0]},
        sets=["s"]))
    assert not layer._ptiles
    overview = layer.render_overview(120)
    assert overview is not None and not overview.isNull()
    # an edit keeps the old minimap raster visible immediately (no 1 s
    # freeze redrawing all objects in paint) and repacks the overview arrays
    # on a worker thread; the next render picks up the refreshed image.
    layer.add_entry(AnnotationObject(
        id="extra2", geometry={"type": "Point", "coordinates": [20.0, 20.0]},
        sets=["s"]))
    assert layer._ov_arrays is None
    assert layer.render_overview(120) is overview
    deadline = time.time() + 5.0
    while layer._ov_arrays is None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert layer._ov_arrays is not None, "background overview repack stalled"
    refreshed = layer.render_overview(120)
    assert refreshed is not None and refreshed is not overview


@check("overview groups: specks merge per (cell, set, color); hit-test + drill-down")
def _():
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.overlay import _BUCKET, _tile_band
    from slideviewer.viewport import SlideView

    app = QApplication.instance() or QApplication([])
    view = SlideView()
    store = AnnotationStore()
    store.add_set("a", "A", (200, 80, 80))
    store.add_set("b", "B", (200, 80, 80))  # same color, different set
    store.add_set("c", "C", (60, 120, 220))
    for i in range(600):
        store.add_object(AnnotationObject(
            id=f"a{i}", geometry={"type": "Point",
                                  "coordinates": [20.0 + (i % 20) * 10.0,
                                                  20.0 + (i // 20) * 10.0]},
            sets=["a"]))
    for i in range(300):
        store.add_object(AnnotationObject(
            id=f"b{i}", geometry={"type": "Point",
                                  "coordinates": [220.0 + (i % 20) * 10.0,
                                                  20.0 + (i // 20) * 10.0]},
            sets=["b"]))
    for i in range(3):  # below _GROUP_MIN_COUNT: stays an ordinary dot
        store.add_object(AnnotationObject(
            id=f"c{i}", geometry={"type": "Point",
                                  "coordinates": [5000.0 + i * 10.0, 5000.0]},
            sets=["c"]))
    view.set_annotations(store)
    app.processEvents()
    layer = view._annotations
    assert layer._buckets, "dense layer must be spatially indexed"

    scale = 0.1
    by_cell, _grouped, level, _cut = layer._cluster_markers(_tile_band(scale))
    assert _BUCKET * (1 << level) >= _BUCKET
    markers = [m for ms in by_cell.values() for m in ms]
    # two sets of the SAME color are two markers; the 3-point set is not one
    assert sorted(m[2] for m in markers) == [300, 600], markers
    assert all(m[3].rgba() == QColor(200, 80, 80).rgba() for m in markers)

    ax, ay = next((m[0], m[1]) for m in markers if m[2] == 600)
    # "vectors" (the default) draws the annotations themselves, so the
    # cluster is invisible and must not swallow the click
    assert layer.group_at(QPointF(ax, ay), 7.0 / scale, scale) is None
    # the faction map is where overview grouping lives
    layer.set_overview_mode("map")
    group = layer.region_at(QPointF(ax, ay), scale)
    assert group is not None and group.count == 600 and group.set_id == "a"
    assert layer.group_at(QPointF(ax, ay), 7.0 / scale, scale) is None
    assert layer.region_at(QPointF(3000.0, 3000.0), scale) is None

    entries = layer.group_entries(group)
    assert len(entries) == 600
    assert all(e.obj.id.startswith("a") for e in entries)
    bounds = layer.group_bounds(group)
    # exact member extent (20x30 lattice, 10 px steps), not the 512-px cell
    assert abs(bounds.width() - 190.0) < 1e-6
    assert abs(bounds.height() - 290.0) < 1e-6
    assert bounds.left() >= 20.0 and bounds.right() <= 210.0

    # selection is display-only and survives a drill-down zoom
    layer.set_selected_group(group)
    assert layer.selected_group() is group
    assert not layer.group_bounds(group).isNull()
    view._ready = True
    assert view.zoom_to_annotation(entries[0].obj.id) is True
    assert layer.selected_group() is group
    view._load_timer.stop()


@check("overview group inspector: member list, zoom link keeps selection")
def _():
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.overlay import _tile_band
    from slideviewer.ui.object_card import ObjectCardMixin
    from slideviewer.viewport import SlideView

    class _Host(ObjectCardMixin):
        def __init__(self, view):
            self._view = view
            self._create_info_card()

        def group_auto_zoom(self):
            return False

    app = QApplication.instance() or QApplication([])
    view = SlideView()
    view.resize(640, 480)
    store = AnnotationStore()
    store.add_set("s", "spots", (220, 120, 60))
    for i in range(600):
        store.add_object(AnnotationObject(
            id=f"p{i}", geometry={"type": "Point",
                                  "coordinates": [20.0 + (i % 20) * 10.0,
                                                  20.0 + (i // 20) * 10.0]},
            sets=["s"]))
    view.set_annotations(store)
    app.processEvents()
    layer = view._annotations
    scale = 0.1
    by_cell, _grouped, _level, _cut = layer._cluster_markers(_tile_band(scale))
    mx, my = next(iter(by_cell.values()))[0][:2]
    layer.set_overview_mode("map")
    group = layer.region_at(QPointF(mx, my), scale)
    assert group is not None and group.count == 600
    layer.set_selected_group(group)

    host = _Host(view)
    host._on_group_selected(group)
    assert "Group" in host._card_title.text() and "600" in host._card_title.text()
    body = host._card_body.text()
    assert "members" in body and "zoom:0" in body
    assert host._card_name.isHidden(), "object-only fields hide for a group"

    view._ready = True
    host._on_card_link("zoom:0")
    assert layer.selected_group() is group
    view._load_timer.stop()


@check("overview factions: specks bin into a class map drawn as thin borders")
def _():
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.overlay import (_REGION_MAX_SCALE, _VTILE_BAND,
                                     _frontier_mask, _tile_band)
    from slideviewer.viewport import SlideView

    app = QApplication.instance() or QApplication([])
    view = SlideView()
    store = AnnotationStore()
    store.add_set("a", "A", (200, 80, 80))
    store.add_set("c", "C", (200, 80, 80))  # same color, different set
    store.add_set("b", "B", (60, 120, 220))
    # 40x25 lattice, 120 scene px steps: two blocks with a wide empty gap
    for i in range(1000):
        col, row = i % 40, i // 40
        if 10 <= col < 28:
            continue  # empty middle -> zones must stay separate
        store.add_object(AnnotationObject(
            id=f"a{i}", geometry={"type": "Point",
                                  "coordinates": [20.0 + col * 120.0,
                                                  20.0 + row * 120.0]},
            sets=["a"]))
    for i in range(80):  # same color as "a", own zone far to the right
        store.add_object(AnnotationObject(
            id=f"c{i}", geometry={"type": "Point",
                                  "coordinates": [20000.0 + (i % 8) * 120.0,
                                                  20.0 + (i // 8) * 120.0]},
            sets=["c"]))
    for i in range(80):  # different color, its own zone
        store.add_object(AnnotationObject(
            id=f"b{i}", geometry={"type": "Point",
                                  "coordinates": [20.0 + (i % 8) * 120.0,
                                                  6000.0 + (i // 8) * 120.0]},
            sets=["b"]))
    store.add_object(AnnotationObject(
        id="lone", geometry={"type": "Point",
                             "coordinates": [9900.0, 9900.0]}, sets=["a"]))
    store.add_object(AnnotationObject(
        id="poly", geometry={"type": "Polygon", "coordinates": [[
            [100.0, 100.0], [220.0, 100.0], [220.0, 220.0], [100.0, 100.0]]]},
        sets=["a"]))
    view.set_annotations(store)
    app.processEvents()
    layer = view._annotations
    assert layer._buckets, "dense layer must be spatially indexed"

    scale = 0.05
    assert _VTILE_BAND ** _tile_band(scale) <= _REGION_MAX_SCALE
    band_obj = layer._region_masks(_tile_band(scale))
    by_set = {reg.set_id: (i, reg) for i, reg in enumerate(band_obj.regions)}
    assert set(by_set) == {"a", "b", "c"}, by_set.keys()
    assert not band_obj.image.isNull()
    assert band_obj.image.format() == QImage.Format.Format_ARGB32_Premultiplied
    red_idx, red = by_set["a"]
    assert red.color.rgba() == QColor(200, 80, 80).rgba()
    assert (band_obj.winner == red_idx).any(), "no cell won by class A"

    def cell_pt(sx, sy):
        x = math.floor((sx - band_obj.x0) / band_obj.cell)
        y = math.floor((sy - band_obj.y0) / band_obj.cell)
        return y, x

    # both blocks are covered, the empty middle is not (no false bridge)
    for sx in (70.0, 3500.0, 4500.0):
        y, x = cell_pt(sx, 70.0)
        assert band_obj.winner[y, x] == red_idx, f"block missing at x={sx}"
    y, x = cell_pt(2300.0, 70.0)  # x between the two blocks
    assert band_obj.winner[max(y, 0), max(x, 0)] == -1, "empty gap bridged"

    # sets sharing one color never share a territory
    y, x = cell_pt(70.0, 70.0)
    assert band_obj.winner[y, x] == red_idx
    y, x = cell_pt(20000.0, 70.0)
    assert band_obj.winner[y, x] == by_set["c"][0]
    y, x = cell_pt(70.0, 6100.0)
    assert band_obj.winner[y, x] == by_set["b"][0]

    # a lone speck stays a dot: no one-cell hollow square in the raster
    y, x = cell_pt(9900.0, 9900.0)
    assert band_obj.winner[y, x] == -1, "lone speck must not become a zone"
    assert any(abs(px - 9900.0) < band_obj.cell
               and abs(py - 9900.0) < band_obj.cell for px, py in red.dots)

    # vectors mode (the default) renders the real geometry into tiles and
    # never builds the synthetic map
    assert layer.overview_mode == "vectors"
    vimg = layer._vtile_image(0, 0, scale)
    assert vimg is not None and any(bytes(vimg.constBits())), (
        "vectors mode did not rasterize the objects")
    # click hit-test returns a synthetic group with exact member bounds.
    # Vectors mode has no map, so it has no faction to hit.
    assert layer.region_at(QPointF(200.0, 200.0), scale) is None
    layer.set_overview_mode("map")
    group = layer.region_at(QPointF(200.0, 200.0), scale)
    assert group is not None and group.set_id == "a"
    assert group.color.rgba() == red.color.rgba()
    assert group.count > 0 and not group.bounds.isNull()
    assert layer.region_at(QPointF(200.0, 200.0), 0.5) is None
    assert layer.region_at(QPointF(50000.0, 50000.0), scale) is None

    # the raster paints crisp faction borders and leaves the territory
    # interiors transparent: a fill over the tissue is exactly what the
    # border-only format exists to avoid (opt-in: vectors are the default)
    band = _tile_band(scale)
    img = layer._points_tile_image(0, 0, scale)
    assert not img.isNull()
    assert any(bytes(img.constBits())), "region raster did not reach the tile"
    px = np.frombuffer(band_obj.image.constBits(), dtype=np.uint32,
                       count=band_obj.image.sizeInBytes() // 4)
    opaque = (px >> 24) > 0
    assert opaque.any(), "faction borders were not rasterized"
    assert opaque.mean() < 0.25, "the map is a fill, not borders"
    edge = _frontier_mask(band_obj.winner)
    assert edge.any(), "no frontier between classes"
    ey, ex = np.argwhere(edge)[0]
    assert opaque[ey * band_obj.image.width() + ex], "border cell is transparent"
    iy, ix = cell_pt(530.0, 530.0)
    assert not opaque[iy * band_obj.image.width() + ix], (
        "territory interior must stay transparent")
    # cached per band: a second band does not rebuild the first
    first = layer._region_masks(band)
    assert layer._region_masks(band) is first
    layer.set_selected_group(group)
    assert layer.selected_group() is group
    entries = layer.group_entries(group)
    assert entries and all(e.obj.id.startswith("a") for e in entries)
    view._ready = True
    assert view.zoom_to_annotation(entries[0].obj.id) is True
    assert layer.selected_group() is group
    view._load_timer.stop()


@check("split panes: pane2 follows pan/zoom; minimap tracks")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1100, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    # minimap appeared with a thumbnail of the opened slide
    assert window._minimap.isVisible(), "minimap hidden after open"
    assert window._minimap._thumb is not None, "minimap has no thumbnail"

    window._set_split(True)
    app.processEvents()
    assert window._view2 is not None, "pane2 was not created"
    v2 = window._view2
    assert v2.slide_source is not None, "pane2 has no source"
    t_deadline = time.time() + 15.0
    while not v2.is_ready and time.time() < t_deadline:
        app.processEvents()
        time.sleep(0.005)

    # zoom in the primary pane -> the pane mirrors scale and center
    view.zoom_by(3.0)
    for _ in range(80):
        app.processEvents()
        time.sleep(0.02)
    while view.zoom_timer_active:
        app.processEvents()
        time.sleep(0.02)
    s1 = view.transform().m11()
    s2 = v2.transform().m11()
    assert abs(s1 - s2) / s1 < 0.02, f"scale drift: {s1} vs {s2}"
    c1 = view.mapToScene(view.viewport().rect().center())
    c2 = v2.mapToScene(v2.viewport().rect().center())
    assert abs(c1.x() - c2.x()) < 4.0 and abs(c1.y() - c2.y()) < 4.0, \
        f"center drift: {c1} vs {c2}"

    # annotations are shared into pane2
    assert v2.annotation_count == view.annotation_count

    # unlink freezes the mirror
    window._link_action.setChecked(False)
    app.processEvents()
    before = v2.transform().m11()
    view.zoom_by(1.5)
    for _ in range(60):
        app.processEvents()
        time.sleep(0.02)
    assert abs(v2.transform().m11() - before) < 1e-9, "unlink did not freeze pane2"
    window._link_action.setChecked(True)

    window._set_split(False)
    app.processEvents()
    assert window._view2 is None, "pane2 was not destroyed"

    # minimap keeps tracking the primary view and repaints without errors
    view.viewport().update()
    window._minimap.repaint()
    app.processEvents()
    assert window._minimap._thumb is not None
    window.close()
    app.processEvents()


@check("loading strip: stages, visibility; scale bar: nice lengths")
def _():
    require_file()
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

    from slideviewer.chrome import ScaleBar, nice_scale_length
    from slideviewer.mainwindow import MainWindow

    QCoreApplication.setOrganizationName("SlideViewerTest")
    QCoreApplication.setApplicationName("smoke")
    app = QApplication.instance() or QApplication([])

    # earlier runs persist view state in QSettings — start this slide clean,
    # otherwise a restored cap-level zoom makes zoom_by a no-op
    from PySide6.QtCore import QSettings
    _st = QSettings()
    _st.beginGroup("viewstate")
    _st.remove(str(TEST_FILE.resolve()))
    _st.endGroup()

    # nice 1-2-5 lengths: on-series, proportional, within 2.5x of the target
    px_per_um = 1.0 / 0.458  # INT10
    for target_px in (36.0, 110.0, 480.0, 2100.0):
        px, um = nice_scale_length(target_px, px_per_um)
        assert um in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)
        assert abs(px - um * px_per_um) < 1e-6
        assert 0.4 * target_px <= px <= 2.6 * target_px
    assert nice_scale_length(100.0, 0.0) == (0.0, 0.0)

    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    # strip ran and finished; scale bar shows when mpp is known
    assert not window._strip.isVisible(), "strip still visible after ready"
    if window._source.mpp:
        assert window._scalebar.isVisible(), "scale bar hidden with known mpp"
        assert window._scalebar.um_label().endswith("µm")

    # strip API drives stages visibly
    window._strip.begin("demo.svs")
    window._strip.set_stage("Decoding tiles", 0.4)
    window._strip.repaint()
    app.processEvents()
    assert window._strip.isVisible()
    assert "DECODING" in window._strip._stage.upper()
    window._strip.end()
    assert not window._strip.isVisible()

    # view-state: an odd zoom is remembered and restored on reopen
    fit = view.transform().m11()
    view.zoom_by(2.5)
    # the transactional zoom may gate on tile decode: pump until it settles
    t0 = time.time()
    while time.time() - t0 < 10.0:
        app.processEvents()
        time.sleep(0.02)
        if view.transform().m11() > fit * 2.2 and not view.zoom_timer_active:
            break
    while view.zoom_timer_active:
        app.processEvents()
        time.sleep(0.02)
    zoomed = view.transform().m11()
    assert zoomed > fit * 2.2, f"zoom did not settle: {zoomed} vs fit {fit}"
    window._annotations_action.setChecked(False)
    window._save_view_state()
    window.close_slide()
    app.processEvents()
    assert window.open_path(str(TEST_FILE)) is True
    t0 = time.time()
    while not view.is_ready and time.time() < t0 + 15.0:
        app.processEvents()
        time.sleep(0.005)
    restored = view.transform().m11()
    assert abs(restored - zoomed) / zoomed < 0.05, \
        f"zoom not restored: {restored} vs {zoomed}"
    assert restored > fit * 1.5, "restored zoom should exceed the fit scale"
    window.close()
    app.processEvents()


@check("command palette: lists commands, filters, executes")
def _():
    require_file()
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    window._show_palette()
    pal = window._palette
    assert pal is not None and pal.isVisible()
    total = pal._list.count()
    assert total > 5, f"palette suspiciously empty: {total}"
    pal._input.setText("minimap")
    app.processEvents()
    n_mm = pal._list.count()
    assert 1 <= n_mm < total, "filter did not narrow the list"

    # executing the first match toggles the minimap
    was = window._minimap_action.isChecked()
    pal._run_current()
    for _ in range(10):
        app.processEvents()
        time.sleep(0.01)
    assert window._minimap_action.isChecked() == (not was)

    # Escape dismisses
    window._show_palette()
    assert pal.isVisible()
    esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                    Qt.KeyboardModifier.NoModifier)
    pal.keyPressEvent(esc)
    app.processEvents()
    assert not pal.isVisible()
    window.close()
    app.processEvents()


@check("kinetic panning: a flick coasts, then decays to a stop")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    view.zoom_by(3.0)
    for _ in range(60):
        app.processEvents()
        time.sleep(0.02)
    while view.zoom_timer_active:
        app.processEvents()
        time.sleep(0.02)

    h = view.horizontalScrollBar()
    h.setValue(max(h.minimum(), h.maximum() // 2))
    app.processEvents()
    start = h.value()

    # too slow: no coast
    now = time.monotonic()
    view._drag_samples = [(now - 0.10, 0.0, 0.0), (now - 0.05, 4.0, 0.0),
                          (now, 9.0, 0.0)]
    view._maybe_start_inertia()
    assert not view._kinetic_timer.isActive(), "slow drag must not coast"

    # a flick: cursor moving right -> scrollbar coasts leftwards
    view._drag_samples = [(now - 0.10, 0.0, 0.0), (now - 0.05, 600.0, 0.0),
                          (now, 1300.0, 0.0)]
    view._maybe_start_inertia()
    assert view._kinetic_timer.isActive(), "flick did not start inertia"
    moved = 0
    for _ in range(160):  # up to ~2 s of coasting
        app.processEvents()
        time.sleep(0.012)
        moved = start - h.value()
        if not view._kinetic_timer.isActive():
            break
    assert not view._kinetic_timer.isActive(), "inertia never stopped"
    assert moved > 30, f"flick moved too little: {moved}px"
    final = h.value()
    for _ in range(30):
        app.processEvents()
        time.sleep(0.012)
    assert h.value() == final, "scroll continued after inertia stopped"
    window.close()
    app.processEvents()


@check("manual annotation: point + polygon draw, undo, save")
def _():
    import shutil
    import tempfile

    require_file()
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp())
    slide = tmp / "markup.tif"
    shutil.copy(TEST_FILE, slide)

    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(slide)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    assert view.edit_mode == "off"
    n0 = view.annotation_count  # 0 (no sidecar on the copy)

    # point tool: one click creates a Point object in a fresh user set
    view.set_edit_mode("point")
    assert view.edit_mode == "point"
    view._edit_click(QPointF(view.mapFromScene(QPointF(100.0, 120.0))))
    app.processEvents()
    assert view.annotation_count == n0 + 1
    store = view.annotation_store
    obj = store.objects[-1]
    assert obj.geometry["type"] == "Point"
    assert abs(obj.geometry["coordinates"][0] - 100.0) < 2.0
    assert abs(obj.geometry["coordinates"][1] - 120.0) < 2.0
    assert any(s.startswith("user:") for s in obj.sets)
    assert obj.properties.get("source") == "user"

    # polygon tool: three clicks, Enter closes the ring
    view.set_edit_mode("polygon")
    for sx, sy in ((200.0, 200.0), (280.0, 200.0), (280.0, 280.0)):
        view._edit_click(QPointF(view.mapFromScene(QPointF(sx, sy))))
    assert len(view._draft) == 3
    view.edit_finish_polygon()
    app.processEvents()
    assert view.annotation_count == n0 + 2
    poly = store.objects[-1]
    assert poly.geometry["type"] == "Polygon"
    ring = poly.geometry["coordinates"][0]
    assert len(ring) == 4 and ring[0] == ring[-1], "ring must be closed"
    assert abs(ring[0][0] - 200.0) < 2.0 and abs(ring[0][1] - 200.0) < 2.0
    assert not view._draft

    # draft cancel: Esc clears vertices without drawing
    view._edit_click(QPointF(view.mapFromScene(QPointF(10.0, 10.0))))
    view._edit_click(QPointF(view.mapFromScene(QPointF(20.0, 10.0))))
    assert view.edit_cancel_draft()
    assert not view._draft
    assert view.annotation_count == n0 + 2

    # undo removes the last two objects
    window._undo_annotation()
    window._undo_annotation()
    app.processEvents()
    assert view.annotation_count == n0

    # redraw one and save: JSON + binary sidecars appear and reload
    view.set_edit_mode("point")
    view._edit_click(QPointF(view.mapFromScene(QPointF(30.0, 30.0))))
    app.processEvents()
    window._save_annotations()
    assert Path(str(slide) + ".annotations.json").is_file()
    assert Path(str(slide) + ".annotations.bin").is_file()
    from slideviewer.annotations import AnnotationStore
    reloaded = AnnotationStore.load_sidecar_for(slide)
    assert reloaded is not None and len(reloaded.objects) == 1
    assert reloaded.objects[0].properties.get("source") == "user"

    # selection -> info-card anchor path (regression: _Entry subscript crash)
    view._annotations.set_selected(store.objects[-1].id)
    pos = view.selected_annotation_scene_pos()
    assert pos is not None
    window._on_annotation_selected(store.objects[-1])
    assert window._info_card.isVisibleTo(window)
    window._reposition_info_card()  # must not raise
    window.close()
    app.processEvents()


@check("qupath comfort: band tools, B&C, classification round-trip")
def _():
    import tempfile

    require_file()
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow
    from slideviewer.viewport import SlideView

    app = QApplication.instance() or QApplication([])
    # hermetic: previous tests persist view state for TEST_FILE
    from PySide6.QtCore import QSettings
    _st = QSettings()
    _st.beginGroup("viewstate")
    _st.remove(str(TEST_FILE.resolve()))
    _st.endGroup()

    # band geometry builders (pure)
    g = SlideView._band_geometry("rect", QPointF(10, 20), QPointF(110, 90))
    assert g["type"] == "Polygon" and len(g["coordinates"][0]) == 5
    g = SlideView._band_geometry("ellipse", QPointF(0, 0), QPointF(100, 50))
    assert g["type"] == "Polygon" and len(g["coordinates"][0]) == 25
    g = SlideView._band_geometry("line", QPointF(5, 5), QPointF(50, 80))
    assert g["type"] == "LineString" and len(g["coordinates"]) == 2

    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    # brightness/contrast: LUT applied at pixmap conversion, reset restores
    import numpy as _np
    arr = _np.zeros((4, 4, 4), dtype=_np.uint8)
    arr[..., 0] = 100
    arr[..., 3] = 255
    c0 = view.pixmap_from_array(arr.copy()).toImage().pixelColor(1, 1).red()
    view.set_bc_values(0.3, 0.0, 1.0)
    c1 = view.pixmap_from_array(arr.copy()).toImage().pixelColor(1, 1).red()
    assert c1 > c0, f"B&C LUT not applied: {c0} -> {c1}"
    view.set_bc_values(0.0, 0.0, 1.0)
    c2 = view.pixmap_from_array(arr.copy()).toImage().pixelColor(1, 1).red()
    assert c2 == c0, f"B&C reset failed: {c0} -> {c1} -> {c2}"

    # objective magnification in the status bar
    assert "×" in window._mpp_label.text() or "mpp n/a" in window._mpp_label.text()

    # QuPath GeoJSON round-trip: classification blocks -> sets on import
    store = AnnotationStore()
    store.add_set("cls:Neoplastic", "Neoplastic", (220, 60, 60))
    store.add_object(AnnotationObject(
        id="o1", geometry={"type": "Point", "coordinates": [10.0, 20.0]},
        sets=["cls:Neoplastic"]))
    doc = store.to_dict()
    for feat in doc["features"]:
        props = feat["properties"]
        props["objectType"] = "annotation"
        props["classification"] = {"name": props["sets_named"][0]}
        # genuine QuPath GeoJSON carries no multi-set extension
        props.pop("sets", None)
        props.pop("sets_named", None)
    with tempfile.TemporaryDirectory() as tmp:
        qpath = Path(tmp) / "qp.geojson"
        import json as _json
        qpath.write_text(_json.dumps(doc), encoding="utf-8")
        loaded = AnnotationStore.load(qpath)
    assert len(loaded.objects) == 1
    assert any(s.startswith("qp:") for s in loaded.objects[0].sets),         "QuPath classification did not become a set"

    # draw -> auto-select: the new object is selected and its card is up
    view.set_annotations(loaded)
    window._path = TEST_FILE  # pretend the slide owns the store
    view.set_edit_mode("point")
    view._edit_click(QPointF(view.mapFromScene(QPointF(500.0, 500.0))))
    app.processEvents()
    assert view._annotations.selected_entry() is not None
    assert window._info_card.isVisibleTo(window)
    window.close()
    app.processEvents()


@check("band tools: press-drag draws via the real event path, no pan")
def _():
    require_file()
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    # hermetic: previous tests persist view state for TEST_FILE
    from PySide6.QtCore import QSettings
    _st = QSettings()
    _st.beginGroup("viewstate")
    _st.remove(str(TEST_FILE.resolve()))
    _st.endGroup()
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    store = AnnotationStore()
    view.set_annotations(store)
    window._path = TEST_FILE
    window._annotations_action.setChecked(True)
    app.processEvents()

    for mode in ("rect", "ellipse", "line"):
        view.set_edit_mode(mode)
        hbar = view.horizontalScrollBar()
        vbar = view.verticalScrollBar()
        h0, v0 = hbar.value(), vbar.value()
        n0 = view.annotation_count
        vp = view.viewport()
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(200, 200))
        for t in range(1, 6):
            QTest.mouseMove(vp, QPoint(200 + t * 20, 200 + t * 10))
            app.processEvents()
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                           QPoint(300, 250))
        for _ in range(5):
            app.processEvents()
            time.sleep(0.01)
        assert view.annotation_count == n0 + 1,             f"{mode}: object was not drawn"
        assert hbar.value() == h0 and vbar.value() == v0,             f"{mode}: the band drag panned instead of drawing"
        # the freshly drawn object is selected (auto-select habit)
        assert view._annotations.selected_entry() is not None
        window._undo_annotation()
        app.processEvents()
    view.set_edit_mode("off")
    window.close()
    app.processEvents()


@check("workspace rethink: icons, zoom slider, telemetry, project tab")
def _():
    require_file()
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow
    from slideviewer.toolicons import tool_icon

    app = QApplication.instance() or QApplication([])

    # icon factory: every tool has both states and a non-empty pixmap
    for mode in ("off", "move", "rect", "ellipse", "line", "polygon", "point"):
        for checked in (False, True):
            ic = tool_icon(mode, checked)
            assert not ic.pixmap(22, 22).isNull()

    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    # icon toolbar: the seven tool actions carry icons
    for act in (window._tool_select_action, window._tool_move_action,
                window._tool_rect_action, window._tool_ellipse_action,
                window._tool_line_action, window._tool_polygon_action,
                window._tool_point_action):
        assert not act.icon().isNull()

    # zoom slider drives the scale and stays in sync with wheel zoom
    window._zoom_slider.setValue(window._scale_to_slider(2.0))
    app.processEvents()
    for _ in range(40):
        app.processEvents()
        time.sleep(0.02)
    assert abs(view.transform().m11() - 2.0) / 2.0 < 0.03
    view.zoom_by(1.5)
    for _ in range(60):
        app.processEvents()
        time.sleep(0.02)
    while view.zoom_timer_active:
        app.processEvents()
        time.sleep(0.02)
    assert abs(window._zoom_slider.value()
               - window._scale_to_slider(view.transform().m11())) <= 1
    assert "%" in window._zoom_readout.text()

    # telemetry: cursor position in µm (or px) and an RGB probe after warmup
    window._on_cursor_moved(120.0, 140.0)
    text = window._cursor_label.text()
    assert ("µm" in text) or ("px" in text), text
    if window._source.mpp and window._probe_pixel(120.0, 140.0) is not None:
        assert "," in text

    # project tab lists the just-opened slide
    names = [window._project_list.item(i).text()
             for i in range(window._project_list.count())]
    assert any("sample" in n or ".ome" in n for n in names), names
    window.close()
    app.processEvents()


@check("i18n: language switch translates UI, persists and restores")
def _():
    require_file()
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from slideviewer import i18n
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    st = QSettings()
    st.remove("ui/language")
    i18n.set_language("en", persist=False)
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        assert window._open_action.text() == "&Open…"
        assert window._menubar.actions()[0].text() == "&File"
        assert window._tool_label.text() == "Select"

        window._set_language("ru")
        app.processEvents()
        assert window._open_action.text() == "&Открыть…"
        assert window._open_action.statusTip() == "Открыть изображение целого слайда"
        assert window._menubar.actions()[0].text() == "&Файл"
        assert window._tool_label.text() == "Выбор"
        assert window._titlebar._btns["close"].toolTip() == "Закрыть"
        assert window._panel_action.text() == "&Панель вывода"
        assert window._card_name.placeholderText() == "имя (необязательно)"
        assert window._card_delete.text() == "Удалить  (Del)"
        assert st.value("ui/language") == "ru"

        window._show_palette()
        app.processEvents()
        assert window._palette._input.placeholderText() == "Введите команду…"
        window._palette.hide()

        # extension panel + tab title retranslate live
        mgr = window._extensions
        ext_id = "slideviewer.pixel-classifier"
        mgr.set_enabled(ext_id, True)
        app.processEvents()
        window._set_language("zh")
        app.processEvents()
        ext = next(e for e in mgr.extensions() if e.id == ext_id)
        assert window._open_action.text() == "打开(&O)…"
        assert window._tool_label.text() == "选择"
        assert ext._train_btn.text() == "训练"
        assert window._ext_tabs.tabText(0) == "像素分类"
        mgr.set_enabled(ext_id, False)
        app.processEvents()

        # a new window starts in the persisted language
        window._set_language("es")
        app.processEvents()
        assert window._open_action.text() == "&Abrir…"
        assert window._tool_label.text() == "Seleccionar"
        other = MainWindow()
        try:
            assert other._open_action.text() == "&Abrir…"
            assert other._menubar.actions()[0].text() == "&Archivo"
        finally:
            other.close()
            app.processEvents()
    finally:
        window._set_language("en")
        app.processEvents()
        QSettings().remove("ui/language")
        window.close()
        app.processEvents()


@check("object workflow: edit fields, sets, delete+undo, move+undo")
def _():
    require_file()
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication, QCheckBox

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    store = AnnotationStore()
    store.add_set("a", "tissue A", (200, 80, 80))
    store.add_set("b", "tissue B", (80, 200, 80))
    obj = AnnotationObject(
        id="o1", geometry={"type": "Point", "coordinates": [50.0, 60.0]},
        sets=["a"])
    store.add_object(obj)
    view.set_annotations(store)
    window._path = TEST_FILE
    window._annotations_action.setChecked(True)
    app.processEvents()
    view._annotations.set_selected("o1")
    window._on_annotation_selected(obj)
    app.processEvents()

    # editable fields
    assert window._card_name is not None and window._card_comment is not None
    window._card_name.setText("vessel wall")
    window._card_name_edited("vessel wall")
    window._card_comment_edited("suspicious border")
    assert obj.properties["name"] == "vessel wall"
    assert obj.properties["comment"] == "suspicious border"

    # set-membership checkboxes reflect and drive the multi-set model
    boxes = [window._card_sets_layout.itemAt(i).widget()
             for i in range(window._card_sets_layout.count())]
    by_name = {cb.text(): cb for cb in boxes if isinstance(cb, QCheckBox)}
    assert by_name["tissue A"].isChecked() and not by_name["tissue B"].isChecked()
    window._assign_to_set(obj, "b", True)
    assert set(obj.sets) == {"a", "b"}
    window._assign_to_set(obj, "a", False)
    assert obj.sets == ["b"]

    # move: signal translates geometry; undo restores it
    old_geom = dict(obj.geometry)
    window._on_annotation_moved(obj, 100.0, -40.0)
    assert abs(obj.geometry["coordinates"][0] - 150.0) < 1e-6
    assert abs(obj.geometry["coordinates"][1] - 20.0) < 1e-6
    window._undo_annotation()
    assert obj.geometry == old_geom

    # delete via the card button; undo restores the object
    n0 = view.annotation_count
    window._delete_selected_annotation()
    app.processEvents()
    assert view.annotation_count == n0 - 1
    window._undo_annotation()
    app.processEvents()
    assert view.annotation_count == n0
    assert any(o.id == "o1" for o in store.objects)

    # Delete key path asks for deletion of the current selection
    view._annotations.set_selected("o1")
    window._on_annotation_selected(obj)
    view.annotationDeleteRequested.emit()
    app.processEvents()
    assert view.annotation_count == n0 - 1
    window._undo_annotation()
    app.processEvents()
    window.close()
    app.processEvents()


@check("move tool: Select never displaces annotations, Move does (+undo)")
def _():
    require_file()
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while ((not view.is_ready or view.zoom_timer_active)
           and time.time() < deadline):
        app.processEvents()
        time.sleep(0.005)
    view.zoom_to_fit()
    deadline = time.time() + 5.0
    while view.zoom_timer_active and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    store = AnnotationStore()
    store.add_set("s", "test set", (200, 80, 80))
    w, h = view.slide_source.dimensions
    cx, cy = w / 2.0, h / 2.0
    box = min(w, h) * 0.15
    ring = [[cx - box, cy - box], [cx + box, cy - box],
            [cx + box, cy + box], [cx - box, cy + box],
            [cx - box, cy - box]]
    obj = AnnotationObject(
        id="mv1", geometry={"type": "Polygon", "coordinates": [ring]},
        sets=["s"])
    store.add_object(obj)
    view.set_annotations(store)
    window._path = TEST_FILE
    window._annotations_action.setChecked(True)
    app.processEvents()

    vp = view.viewport()
    pos = view.mapFromScene(QPointF(cx, cy))
    assert vp.rect().contains(pos), (pos, vp.rect())
    scale = view.transform().m11()
    original = [list(pt) for pt in ring]

    def drag(dx, dy):
        QTest.mousePress(vp, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, pos)
        for t in range(1, 6):
            QTest.mouseMove(vp, pos + QPoint(dx * t // 5, dy * t // 5))
            app.processEvents()
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier, pos + QPoint(dx, dy))
        for _ in range(5):
            app.processEvents()
            time.sleep(0.01)

    # Select tool: the object can be selected but a drag over it only pans —
    # panning must never edit data
    view.set_edit_mode("off")
    view.select_annotation_at(pos)
    app.processEvents()
    drag(60, 40)
    assert obj.geometry["coordinates"] == [original], (
        "Select tool displaced the annotation")
    # the pan may coast and the object is now drawn elsewhere on screen:
    # stop the inertia and re-project its center before the Move drag
    view._kinetic_stop()
    app.processEvents()
    pos = view.mapFromScene(QPointF(cx, cy))
    assert vp.rect().contains(pos), (pos, vp.rect())

    # Move tool: the same drag translates the object and selects it
    window._tool_move_action.trigger()
    app.processEvents()
    assert view.edit_mode == "move"
    assert window._tool_move_action.isChecked()
    drag(60, 40)
    moved = obj.geometry["coordinates"][0]
    dx_scene, dy_scene = 60 / scale, 40 / scale
    assert abs((moved[0][0] - original[0][0]) - dx_scene) < abs(dx_scene) * 0.1 + 2, (
        f"x not translated: {moved[0][0] - original[0][0]:.2f} vs {dx_scene:.2f}")
    assert abs((moved[0][1] - original[0][1]) - dy_scene) < abs(dy_scene) * 0.1 + 2, (
        f"y not translated: {moved[0][1] - original[0][1]:.2f} vs {dy_scene:.2f}")
    assert view._annotations.selected_entry() is not None
    assert view._annotations.selected_entry().obj.id == "mv1"

    # moving is undoable as one step
    window._undo_annotation()
    app.processEvents()
    assert obj.geometry["coordinates"] == [original], "move undo failed"

    # arrow keys nudge the selection only in Move mode
    window._tool_select_action.trigger()
    app.processEvents()
    assert view.edit_mode == "off"
    view._annotations.set_selected("mv1")
    view.keyPressEvent(_key_event(Qt.Key.Key_Right))
    assert obj.geometry["coordinates"] == [original], "arrow nudged in Select"
    window._tool_move_action.trigger()
    app.processEvents()
    view.keyPressEvent(_key_event(Qt.Key.Key_Right))
    assert obj.geometry["coordinates"][0][0][0] > original[0][0], (
        "arrow did not nudge in Move mode")
    window._undo_annotation()
    app.processEvents()
    assert obj.geometry["coordinates"] == [original]
    view.set_edit_mode("off")
    window.close()
    app.processEvents()


def _key_event(key):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)


@check("extensions: manager lifecycle + pixel classifier quality")
def _():
    require_file()
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    QSettings().clear()
    clf_path = Path(str(TEST_FILE) + ".pixelclassifier.json")
    clf_path.unlink(missing_ok=True)
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    def _wait(cond, timeout=10.0):
        t0 = time.time()
        while not cond() and time.time() - t0 < timeout:
            app.processEvents()
            time.sleep(0.01)
        return cond()

    mgr = window._extensions
    exts = mgr.extensions()
    assert len(exts) >= 1 and any("pixel" in e.id for e in exts)

    # enable: contributed sidebar panel + overlay item appear; persisted across windows
    n_items = len(view._scene.items())
    mgr.set_enabled("slideviewer.pixel-classifier", True)
    app.processEvents()
    assert "slideviewer.pixel-classifier" in window._extension_tabs
    assert window._ext_tabs.count() == 1 and not window._ext_tabs.isHidden()
    assert len(view._scene.items()) == n_items + 1

    # draw target provider: extension can steer new annotations into its set
    ext = next(e for e in exts if "pixel" in e.id)
    ext._capture_btn.setChecked(True)
    sid = window._draw_target_provider()
    assert sid and sid.startswith("pc:")

    # the provider must actually route drawing (not just report an id)
    def _rect(x, y, s=64):
        return {"type": "Polygon",
                "coordinates": [[[x, y], [x + s, y], [x + s, y + s],
                                 [x, y + s], [x, y]]]}

    window._on_annotation_drawn(_rect(500.0, 500.0))
    store = view.annotation_store
    assert store is not None
    assert store.objects[-1].sets == [f"pc:{ext._classes[0]['id']}"]

    # a point sample must contribute pixels (it used to be silently ignored)
    before = ext._collect_samples()[2][0]
    window._on_annotation_drawn({"type": "Point", "coordinates": [600.0, 600.0]})
    after = ext._collect_samples()[2][0]
    assert after >= before + 1, "point sample ignored by training"

    # point patch size option: 5x5 adds 25 pixels instead of 9
    mid = ext._collect_samples()[2][0]
    ext._point_size.setCurrentIndex(ext._point_size.findData(5))
    window._on_annotation_drawn({"type": "Point", "coordinates": [610.0, 610.0]})
    after5 = ext._collect_samples()[2][0]
    assert after5 >= mid + 25, f"5x5 point patch ignored: {mid} -> {after5}"

    # class names are editable and propagate to the sample set
    first_id = ext._classes[0]["id"]
    ext._class_list.item(0).setText("■ Tissue sample")
    assert ext._classes[0]["name"] == "Tissue sample"
    assert store.sets[f"pc:{first_id}"].name == "Tissue sample"

    # capture follows the active class; Live ticked before Train must show
    ext._class_list.setCurrentRow(1)
    window._on_annotation_drawn(_rect(16000.0, 14000.0))
    assert store.objects[-1].sets == [f"pc:{ext._classes[1]['id']}"]
    assert ext._level.count() >= 1, "level chooser fills on activation"
    chosen_level = ext._level.itemData(0)
    ext._level.setCurrentIndex(0)
    ext._live.setChecked(True)
    ext._train()
    assert _wait(lambda: ext._model is not None), "training did not finish"
    assert ext._overlay.isVisible()

    # per-tab state: another tab starts untrained, switching back restores
    window._new_doc()
    app.processEvents()
    assert ext._model is None and not ext._overlay.isVisible()
    window._tabs_center.setCurrentIndex(0)
    app.processEvents()
    assert ext._model is not None and ext._overlay.isVisible()
    assert ext._level.currentData() == chosen_level

    # classes and the trained model survive disable/enable (a restart)
    assert clf_path.is_file(), "classifier state not saved next to the slide"
    mgr.set_enabled("slideviewer.pixel-classifier", False)
    app.processEvents()
    mgr.set_enabled("slideviewer.pixel-classifier", True)
    app.processEvents()
    assert ext._classes[0]["name"] == "Tissue sample"
    assert ext._model is not None, "trained model not restored"
    assert ext._overlay.isVisible(), "live state not restored"

    # Create replaces the previous result instead of duplicating it, and the
    # whole replacement is a single undo step.
    ext._roi.setCurrentIndex(ext._roi.findData("whole"))
    ext._create_annotations()
    ids1 = {o.id for o in store.objects
            if any(s.startswith("cls:") for s in o.sets)}
    assert ids1, "classifier produced no polygons"
    ext._create_annotations()
    ids2 = {o.id for o in store.objects
            if any(s.startswith("cls:") for s in o.sets)}
    assert ids2 and ids1.isdisjoint(ids2), "repeat created duplicates"
    assert window._undo_stack[-1][0] == "batch"
    window._undo_annotation()
    app.processEvents()
    ids3 = {o.id for o in store.objects
            if any(s.startswith("cls:") for s in o.sets)}
    assert ids3 == ids1, "undo did not restore the previous result"

    # classifier quality on synthetic two-colour pixels
    import numpy as np
    from slideviewer.extensions.pixel_classifier import (
        pixel_features, train_softmax, train_accuracy,
        label_components, trace_boundary, mask_to_polygons)
    rng = np.random.default_rng(0)
    img0 = np.clip(rng.normal((215, 130, 170), 8, (40, 40, 3)), 0, 255).astype(np.uint8)
    img1 = np.clip(rng.normal((120, 90, 190), 8, (40, 40, 3)), 0, 255).astype(np.uint8)
    X = np.concatenate([pixel_features(img0), pixel_features(img1)])
    y = np.concatenate([np.zeros(1600, dtype=np.int64), np.ones(1600, dtype=np.int64)])
    model = train_softmax(X, y, 2, iters=200)
    assert train_accuracy(model, X, y) > 0.9, "synthetic colours not separated"

    # raster -> polygons: one square component, simplified ring
    mask = np.zeros((60, 60), dtype=bool)
    mask[10:30, 12:34] = True
    labels, count = label_components(mask)
    assert count == 1
    boundary = trace_boundary(mask[10:30, 12:34])
    # Moore tracing returns every boundary pixel, not just corners
    assert len(boundary) >= 2 * (20 + 22) - 8
    assert boundary[0] == boundary[-1] or boundary[-1] != boundary[0]
    polys = mask_to_polygons(mask, ds=2.0, min_area_px=50)
    assert len(polys) == 1 and len(polys[0]) >= 4
    xs = [p[0] for p in polys[0]]
    assert max(xs) - min(xs) > 30, "polygon not in scene coords"
    shifted = mask_to_polygons(mask, ds=2.0, min_area_px=50,
                               origin=(100.0, 200.0))
    assert min(p[0] for p in shifted[0]) >= 100.0
    assert min(p[1] for p in shifted[0]) >= 200.0

    # deleting a class removes its pc:/cls: sets and annotation objects
    ext._class_list.setCurrentRow(0)
    ext._delete_class(confirm=False)
    assert len(ext._classes) == 1, "class was not deleted"
    assert f"pc:{first_id}" not in store.sets and f"cls:{first_id}" not in store.sets
    assert not any(f"pc:{first_id}" in o.sets or f"cls:{first_id}" in o.sets
                   for o in store.objects), "deleted class left objects/sets behind"
    # the last remaining class is protected
    ext._class_list.setCurrentRow(0)
    ext._delete_class(confirm=False)
    assert len(ext._classes) == 1, "last class should not be deleted"

    # disable: contributions removed, state cleared
    mgr.set_enabled("slideviewer.pixel-classifier", False)
    app.processEvents()
    assert "slideviewer.pixel-classifier" not in window._extension_tabs
    assert window._ext_tabs.count() == 0 and window._ext_tabs.isHidden()
    assert window._draw_target_provider is None
    assert len(view._scene.items()) == n_items
    clf_path.unlink(missing_ok=True)
    window.close()
    app.processEvents()


@check("vscode workspace: multi-tab docs, activity bar, output panel")
def _():
    import shutil
    import tempfile

    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1100, 760)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view_a = window.view
    deadline = time.time() + 15.0
    while not view_a.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    store = AnnotationStore()
    store.add_set("onlyA", "only A", (200, 80, 80))
    store.add_object(AnnotationObject(
        id="a1", geometry={"type": "Point", "coordinates": [10.0, 10.0]}, sets=["onlyA"]))
    view_a.set_annotations(store)

    # opening a second slide creates a second tab; state is per document
    tmp = Path(tempfile.mkdtemp())
    second = tmp / "second.ome.tif"
    shutil.copy(TEST_FILE, second)
    assert window.open_path(str(second)) is True
    assert len(window._docs) == 2
    view_b = window.view
    assert view_b is not view_a
    assert view_b.annotation_store is None or         not any(s.id.startswith("onlyA") for s in (view_b.annotation_store or store).sets.values())
    t0 = time.time()
    while not view_b.is_ready and time.time() - t0 < 15.0:
        app.processEvents()
        time.sleep(0.005)

    # reopening the first path activates its tab (no duplicates)
    assert window.open_path(str(TEST_FILE)) is True
    assert len(window._docs) == 2
    assert window.view is view_a
    assert window.view.annotation_store is store

    # menu actions follow the ACTIVE tab: each tab owns its own view
    window._tabs_center.setCurrentIndex(1)
    app.processEvents()
    assert window.view is view_b
    scale_a = view_a.transform().m11()
    scale_b = view_b.transform().m11()
    window._zoom_in_action.trigger()
    deadline = time.time() + 3.0
    while abs(view_b.transform().m11() - scale_b) < 1e-9 and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert abs(view_b.transform().m11() - scale_b) > 1e-9, "zoom missed the active tab"
    assert abs(view_a.transform().m11() - scale_a) < 1e-9, "zoom leaked to the other tab"
    window._annotations_action.setChecked(False)
    app.processEvents()
    assert not view_b.annotations_visible, "annotation toggle missed the active tab"
    assert view_a.annotations_visible, "annotation toggle leaked to the other tab"
    window._annotations_action.setChecked(True)
    assert view_b.annotations_visible
    window._tabs_center.setCurrentIndex(0)
    app.processEvents()
    assert window._annotations_action.isChecked() == view_a.annotations_visible

    # the edit tool is per tab too: the toolbar follows what is on screen
    window._tabs_center.setCurrentIndex(1)
    app.processEvents()
    window._tool_move_action.trigger()
    app.processEvents()
    assert view_b.edit_mode == "move"
    assert window._tool_label.text() == "Move object"
    window._tabs_center.setCurrentIndex(0)
    app.processEvents()
    assert view_a.edit_mode == "off"
    assert window._tool_select_action.isChecked()
    assert not window._tool_move_action.isChecked()
    assert window._tool_label.text() == "Select"
    window._tabs_center.setCurrentIndex(1)
    app.processEvents()
    assert window._tool_move_action.isChecked()
    assert window._tool_label.text() == "Move object"
    window._tabs_center.setCurrentIndex(0)
    app.processEvents()

    # activity bar switches sidebar pages
    acts = window._activity.actions()
    assert len(acts) == 3
    acts[2].trigger()
    app.processEvents()
    assert window._activity_pages.currentIndex() == 2
    acts[0].trigger()
    app.processEvents()
    assert window._activity_pages.currentIndex() == 0

    # output panel logs and toggles
    window.log("hello-output")
    assert "hello-output" in window._output.toPlainText()
    window._panel_action.setChecked(True)
    app.processEvents()
    assert window._panel_dock.isVisible()
    window._panel_action.setChecked(False)

    # closing the CURRENT tab (doc A, active since the reopen) removes its
    # document and leaves the other one
    window.close_slide()
    app.processEvents()
    assert len(window._docs) == 1
    assert window.view is view_b
    window.close()
    app.processEvents()


@check("vtile border: a polygon crossing a tile edge fills past the edge")
def _():
    require_file()
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow
    from slideviewer.overlay import _BUCKET_THRESHOLD, _VTILE

    app = QApplication.instance() or QApplication([])
    # hermetic: earlier tests persist view state (incl. annotation
    # visibility) for TEST_FILE — start clean
    from PySide6.QtCore import QSettings
    _st = QSettings()
    _st.beginGroup("viewstate")
    _st.remove(str(TEST_FILE.resolve()))
    _st.endGroup()

    window = MainWindow()
    window.show()
    window.resize(900, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    # fill enough to cross the bucket threshold (>512) so the vtile
    # paint path is active, then one polygon straddling the tile edge
    store = AnnotationStore()
    store.add_set("s", "s", (200, 80, 80))
    # corner sheet (must stay under the big-shape threshold so it renders
    # through the vtile path): guarantees geometry over the tile region's
    # top/left edges for the edge-opacity check below
    sheet = [(0.0, -6.0), (250.0, -6.0), (250.0, 250.0), (0.0, 250.0),
             (0.0, -6.0)]
    store.add_object(AnnotationObject(
        id="sheet", geometry={"type": "Polygon", "coordinates": [sheet]},
        sets=["s"]))
    for i in range(_BUCKET_THRESHOLD + 8):
        x = 40.0 + (i % 40) * 22.0
        y = 40.0 + (i // 40) * 22.0
        store.add_object(AnnotationObject(
            id=f"f{i}", geometry={"type": "Point", "coordinates": [x, y]},
            sets=["s"]))
    # centroid tile [0..1024): polygon reaches 100 px past the x=1024 edge,
    # well inside the 128-scene-px vtile pad
    cx, cy, r = _VTILE - 30.0, 512.0, 90.0
    ring = [(cx + r * __import__("math").cos(2 * __import__("math").pi * k / 8),
             cy + r * __import__("math").sin(2 * __import__("math").pi * k / 8))
            for k in range(8)]
    ring.append(ring[0])
    store.add_object(AnnotationObject(
        id="straddler", geometry={"type": "Polygon", "coordinates": [ring]},
        sets=["s"]))
    view.set_annotations(store)
    window._annotations_action.setChecked(True)  # defeat persisted visibility
    assert len(view._annotations._buckets) > 0, "bucketed path not active"

    view._set_zoom(1.0)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    view.centerOn(QPointF(_VTILE, cy))  # after zoom: scrollbars have range
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    view.viewport().repaint()
    app.processEvents()

    # NOTE: viewport().grab() is black under the GL viewport offscreen —
    # grab the window and map scene → window coordinates instead
    grab = window.grab().toImage()
    for sx, sy in ((_VTILE + 8.0, cy), (_VTILE + 20.0, cy - 30.0),
                   (_VTILE + 20.0, cy + 30.0)):
        vp = view.viewport().mapTo(window, view.mapFromScene(QPointF(sx, sy)))
        col = grab.pixelColor(vp)
        assert col.alpha() > 60 and col.red() > 60, \
            f"fill missing at scene ({sx}, {sy}): {col.red()},{col.green()},{col.blue()},{col.alpha()}"
    # no jitter: reuse the band-0 cache at a slightly different scale — the
    # fill must land exactly where mapFromScene puts it (a frame-scale crop
    # made the whole annotation layer drift during zoom animations)
    view._set_zoom(1.06)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    view.viewport().repaint()
    app.processEvents()
    grab = window.grab().toImage()
    for sx in (_VTILE + 8.0, 1080.0):
        vp = view.viewport().mapTo(window, view.mapFromScene(QPointF(sx, cy)))
        col = grab.pixelColor(vp)
        assert col.red() > 60, \
            f"annotation layer drifted at 1.06x, scene x={sx}: {col.red()},{col.green()},{col.blue()}"
    # no seam gap: the device columns straddling the tile border must both
    # be covered (a fractional scene-space blit could leave a 1-px strip)
    dev_x = view.mapFromScene(QPointF(_VTILE, cy)).x()
    row = view.mapFromScene(QPointF(_VTILE, cy)).y()
    for dx in (-1, 0, 1):
        col = grab.pixelColor(view.viewport().mapTo(
            window, QPoint(int(round(dev_x)) + dx, row)))
        assert col.red() > 60, f"seam gap at device x={dev_x:.1f}{dx:+d}: {col.red()},{col.green()},{col.blue()}"
    # deterministic seam check at the IMAGE level: FRESH render at a
    # fractional raster scale (cache cleared -> rs=1.06, the clip boundary
    # falls mid-pixel at image row int(128*rs)), then demand the boundary
    # row to be as opaque as the interior where the sheet guarantees
    # coverage.  A hard clip drops the boundary row (raster clip keeps
    # pixel centers), leaving it transparent - the blit's bilinear sampling
    # then blends it with the pad = the 1-px semi-transparent seam.
    ann = view._annotations
    ann._vtiles.clear()
    ann._vtile_bytes = 0
    view._set_zoom(1.06)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    view.viewport().repaint()
    app.processEvents()
    img = ann._vtile_image(0, 0, 1.06)
    rs_img = img.width() / (_VTILE + 2 * 128.0)
    x_mid = int((128 + 64) * rs_img)
    a_in = img.pixelColor(x_mid, int((128 + 48) * rs_img)).alpha()
    a_edge = img.pixelColor(x_mid, int(128 * rs_img)).alpha()
    assert a_in > 40, f"sheet missing at 1.06: interior alpha {a_in}"
    assert a_edge >= 0.75 * a_in,         f"transparent tile edge row: {a_edge} vs interior {a_in}"
    window.close()
    app.processEvents()


@check("vector tiles: warmed pyramid, LOD placeholders, stale-while-revalidate")
def _():
    """Offline vector-tile invariants: no slide file needed.

    The rasters are a derived cache over the vector geometry, so these
    cover the guarantees the view relies on: an index that edits update in
    place, a cold band borrowing the neighbouring band's cell instead of a
    hole, centre-out build order, and an edit marking only the touched
    cells stale while the old bitmap keeps covering them.
    """
    from PySide6.QtCore import QPointF, QRect, QRectF
    from PySide6.QtGui import QImage, QPainter, QPolygonF
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.overlay import (AnnotationItem, _POLY_MIN_SCALE,
                                     _VTILE, _tile_band)

    app = QApplication.instance() or QApplication([])

    class _VP:
        def width(self):
            return 120

        def height(self):
            return 80

        def rect(self):
            return QRect(0, 0, 120, 80)

    class _Src:
        dimensions = (2860.0, 160.0)
        level_downsamples = [1.0]
        level_dimensions = [(2860, 160)]
        level_count = 1

    class _Xform:
        def __init__(self, scale):
            self.scale = scale

        def m11(self):
            return self.scale

    class _View:
        zoom_timer_active = False
        slide_source = _Src()

        def __init__(self):
            self.current_level = -1
            self._xf = _Xform(0.2)

        def viewport(self):
            return _VP()

        def transform(self):
            return self._xf

        def is_ready(self):
            return True

        def mapFromScene(self, p):
            return QPointF(p.x() * 0.5, p.y() * 0.5)

        def mapToScene(self, rect):
            return QPolygonF(QRectF(0.0, 0.0, 3000.0, 2000.0))

    store = AnnotationStore()
    store.add_set("s", "s", (200, 80, 80))
    for i in range(6):
        x = 100.0 + i * 400.0
        ring = [(x, 100.0), (x + 60.0, 100.0), (x + 60.0, 160.0),
                (x, 160.0), (x, 100.0)]
        store.add_object(AnnotationObject(
            id=f"c{i}", geometry={"type": "Polygon", "coordinates": [ring]},
            sets=["s"]))
    layer = AnnotationItem(_View())
    layer.set_store(store)
    layer._warm_pending = False  # deterministic: no idle timer in this test
    assert len(layer._shapes) == 6

    # -- index is incremental: add/remove do not rebuild it ---------------
    index = layer._build_tile_index()
    assert index, "tile index is empty"
    layer._vtile_entries = index
    extra = [e for e in layer._shapes if e.obj.id == "c5"][0]
    key = (int(extra.cx // _VTILE), int(extra.cy // _VTILE))
    before = len(index.get(key, ()))
    index[key].remove(extra)  # pretend it was already indexed, then re-add
    layer._index_add(extra)
    assert len(index[key]) == before, "index add did not reuse the live dict"
    layer._index_remove(extra)
    assert len(index.get(key, ())) == before - 1, "index remove failed"
    layer._index_add(extra)

    # -- placeholder: a cold band borrows the same cell nearby ------------
    probe = QImage(8, 8, QImage.Format.Format_ARGB32)
    probe.fill(0)
    band = _tile_band(0.2)
    layer._vtiles[(_VTILE, 3, 4, band + 2)] = probe
    assert layer._band_placeholder(3, 4, band) is probe, \
        "band placeholder did not borrow the neighbouring band"
    assert layer._band_placeholder(9, 9, band) is None, \
        "placeholder invented a cell that is not cached"
    layer._ltiles[(0, 3, 4, band + 1)] = probe
    assert layer._level_placeholder(0, 3, 4, band) is probe, \
        "aligned placeholder did not borrow the neighbouring band"

    # -- paint asks for cold cells centre-out ------------------------------
    exposed = QRectF(0.0, 0.0, 3000.0, 2000.0)
    for by in range(2):
        for bx in range(3):
            layer._vtiles[(_VTILE, bx, by, band)] = None
    captured = []
    layer._queue_band_build = (
        lambda scale, size, b, missing: captured.extend(missing))
    canvas = QImage(600, 400, QImage.Format.Format_ARGB32)
    canvas.fill(0)
    painter = QPainter(canvas)
    # forget a few cached cells -> all of them must be requested
    for by in range(2):
        for bx in range(3):
            layer._vtiles.pop((_VTILE, bx, by, band), None)
    layer._paint_band_tiles(painter, exposed, 0.2)
    painter.end()
    # the paint pads the exposed rect by _VTILE_PAD before choosing cells,
    # exactly as the compositor does
    rect = exposed.adjusted(-128.0, -128.0, 128.0, 128.0)
    want = [(bx, by)
            for by in range(int(rect.top() // _VTILE),
                            int(rect.bottom() // _VTILE) + 1)
            for bx in range(int(rect.left() // _VTILE),
                            int(rect.right() // _VTILE) + 1)]
    assert sorted(captured) == sorted(want), \
        f"paint did not request every cold cell: {captured}"
    cx, cy = exposed.center().x(), exposed.center().y()
    dist = [((bx + 0.5) * _VTILE - cx) ** 2 + ((by + 0.5) * _VTILE - cy) ** 2
            for bx, by in captured]
    assert dist == sorted(dist), f"cold cells not centre-out: {captured}"

    # -- an edit keeps the old raster and marks only nearby cells stale ---
    near = layer._vtile_image(0, 0, 0.2)
    far = layer._vtile_image(2, 0, 0.2)
    assert near is not None and far is not None
    layer._drop_vtiles_in_rect(QRectF(60.0, 90.0, 80.0, 80.0))
    assert (_VTILE, 0, 0, band) in layer._stale_vtiles
    assert (_VTILE, 2, 0, band) not in layer._stale_vtiles, \
        "a distant cell was marked stale"
    assert layer._vtiles[(_VTILE, 0, 0, band)] is near, \
        "an edit blanked the cell instead of keeping the old raster"
    refreshed = layer._vtile_image(0, 0, 0.2)
    assert refreshed is not near, "stale raster was not rebuilt"
    assert (_VTILE, 0, 0, band) not in layer._stale_vtiles
    assert layer._vtiles[(_VTILE, 2, 0, band)] is far, \
        "an untouched cell was rebuilt"

    # -- warm queue: the viewport comes before the off-screen remainder ---
    layer._vtiles.clear()
    layer._vtile_bytes = 0
    layer._vtile_entries[(5, 3)] = [extra]  # an off-screen cell
    bands = layer._warm_bands()
    top = _tile_band(_POLY_MIN_SCALE)
    assert bands and bands[0] == top, \
        f"warm bands do not start at the detail boundary: {bands}"
    assert bands == sorted(bands, key=lambda b: (abs(b - top), b)), \
        f"warm bands are not boundary-first: {bands}"
    # pre-render is the WHOLE overview range, including the expensive -2
    # band a zoom-out from detail lands on: no band is left to lazy filling
    assert top == -2, top
    assert set(bands) == set(range(min(bands), top + 1)), bands
    # aligned tiles collapse to one raster per image tile at the deep cap
    assert layer._level_band(0, 4096.0) == layer._level_band(0, 1024.0), \
        "deep zoom bands duplicate the capped raster"
    queue = layer._warm_queue()
    assert queue, "warm queue is empty"
    assert (bands[0], 5, 3) in queue, "off-screen cell was not queued"
    margin = _VTILE
    region = layer._visible_exposed(None).adjusted(
        -margin, -margin, margin, margin)
    by_band: dict[int, list] = {}
    for b, bx, by in queue:
        by_band.setdefault(b, []).append((bx, by))
    assert len(by_band) > 1, f"only one warm band: {sorted(by_band)}"
    for b, cells in by_band.items():
        seen_far = False
        for bx, by in cells:
            inside = QRectF(bx * _VTILE, by * _VTILE,
                            _VTILE, _VTILE).intersects(region)
            if not inside:
                seen_far = True
            elif seen_far:
                raise AssertionError(
                    "an off-screen cell was queued before a visible one")

    # -- detail belt: at a detail zoom the current level is pre-rendered
    #    around the viewport, not only where the paint happened to look ----
    layer._view._xf.scale = 1.0
    layer._view.current_level = 0
    belt = layer._warm_detail_queue()
    assert belt, "detail belt is empty"
    band0 = layer._level_band(0, 1.0)
    assert all(item[0] == 0 for item in belt), \
        f"detail belt has the wrong level: {belt[:3]}"
    assert all(item[3] in (band0 - 1, band0, band0 + 1) for item in belt), \
        f"detail belt has the wrong bands: {sorted({i[3] for i in belt})}"
    assert sum(1 for item in belt if item[3] == band0) == 12, \
        "the current-band belt is not a screen plus ring"
    counts = {b: sum(1 for i in belt if i[3] == b)
              for b in {i[3] for i in belt}}
    # 12 belt cells for the current band (ring around the bounds) plus the
    # 9 visible cells at each neighbouring band
    assert counts.get(band0) == 12, counts
    assert len(belt) == 30, \
        f"one-step lookahead is not bounded: {len(belt)} {counts}"


@check("detail vector tiles: one raster per image tile, still clickable")
def _():
    require_file()
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(
        AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    # enough polygons for the bucketed/tile path, spread over the viewport
    store = AnnotationStore()
    store.add_set("s", "s", (200, 80, 80))
    for i in range(600):
        x = 200.0 + (i % 30) * 45.0
        y = 200.0 + (i // 30) * 45.0
        ring = [(x, y), (x + 30.0, y), (x + 30.0, y + 30.0),
                (x, y + 30.0), (x, y)]
        store.add_object(AnnotationObject(
            id=f"p{i}", geometry={"type": "Polygon", "coordinates": [ring]},
            sets=["s"]))
    view.set_annotations(store)
    window._annotations_action.setChecked(True)  # defeat persisted visibility

    view._set_zoom(1.0)
    for _ in range(10):
        app.processEvents()
        time.sleep(0.01)
    view.centerOn(800.0, 800.0)  # after zoom: scrollbars have range
    for _ in range(10):
        app.processEvents()
        time.sleep(0.01)
    view.viewport().repaint()
    app.processEvents()
    layer = view._annotations
    deadline = time.time() + 10.0
    while layer._ltile_build is not None and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert layer._ltile_build is None, "aligned tile build did not drain"

    # every visible image tile has a vector tile in the SAME grid: the
    # cache key carries the image pyramid level and tile indices
    level = view.current_level
    src = view.slide_source
    ds = float(src.level_downsamples[level])
    edge = 256.0 * ds
    w, h = src.level_dimensions[level]
    ntx = max(1, math.ceil(w / 256))
    nty = max(1, math.ceil(h / 256))
    exposed = layer._visible_exposed(None)
    assert not exposed.isEmpty(), "no visible annotation area"
    tx0 = max(0, int(math.floor(exposed.left() / edge)))
    ty0 = max(0, int(math.floor(exposed.top() / edge)))
    tx1 = min(ntx - 1, int(math.floor((exposed.right() - 1e-9) / edge)))
    ty1 = min(nty - 1, int(math.floor((exposed.bottom() - 1e-9) / edge)))
    want = {(tx, ty) for ty in range(ty0, ty1 + 1)
            for tx in range(tx0, tx1 + 1)}
    cached = {(tx, ty) for (lv, tx, ty, _band) in layer._ltiles
              if lv == level}
    assert not (want - cached), f"image tiles without vector tiles: {want - cached}"

    # at 100% the level-0 image tile is 256 scene px; the vector raster's
    # core is exactly that size (plus the small sampling pad)
    imgs = [img for (lv, _tx, _ty, _b), img in layer._ltiles.items()
            if lv == level and img is not None]
    assert imgs, "no vector raster was built"
    assert all(img.width() == 256 + 2 * 4 for img in imgs), \
        f"raster not sized to the image tile: {[i.width() for i in imgs[:4]]}"

    # rasterizing did not cost clickability: geometry hit-test still wins
    entry = next(e for e in layer._shapes if e.geom.get("type") == "Polygon")
    view.centerOn(entry.cx, entry.cy)
    for _ in range(5):
        app.processEvents()
        time.sleep(0.005)
    view.viewport().repaint()
    app.processEvents()
    pos = view.mapFromScene(QPointF(entry.cx, entry.cy).toPoint())
    assert view.select_annotation_at(pos) is not None, \
        "detail click did not hit the annotation"
    window.close()
    app.processEvents()


@check("persistent vector pyramid: image-tile grid, survives a no-op save")
def _():
    """The second, on-disk image pyramid mirrors the base image pyramid.

    One raster per ``TILE_SIZE * downsample`` tile, rebuilt only when the
    annotation DATA changes — not when the sidecar is merely re-saved with
    the same content (that used to rebuild 47 MB of tiles on every open).
    """
    import tempfile
    from pathlib import Path

    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage

    from slideviewer.annotations import (AnnotationObject, AnnotationStore,
                                         SIDECAR_SUFFIX)
    from slideviewer.vectortiles import VectorTilePyramid

    tmp = Path(tempfile.mkdtemp(prefix="vtiles_"))
    slide = tmp / "slide.tif"
    slide.write_bytes(b"slide-bytes")
    store = AnnotationStore()
    store.add_set("t", "track", (200, 80, 80))
    store.add_object(AnnotationObject(
        id="a", geometry={"type": "Point", "coordinates": [10.0, 10.0]},
        sets=["t"]))
    sidecar = store.save_sidecar_for(slide)
    assert sidecar.is_file()
    dims = [(2048, 2048), (1024, 1024), (512, 512)]
    dss = [1.0, 2.0, 4.0]

    pyr = VectorTilePyramid(slide, dims, dss)
    assert pyr.adopt() is False, "a fresh cache must be reset, not adopted"

    # -- the tile grid IS the base image tile grid ------------------------
    assert pyr.level_edge(0) == 256.0
    assert pyr.level_edge(1) == 512.0
    assert pyr.level_edge(2) == 1024.0
    assert (0, 0) in pyr.level_tiles(0, QRectF(0, 0, 600, 600))
    assert (2, 2) in pyr.level_tiles(0, QRectF(0, 0, 600, 600))
    assert (3, 0) not in pyr.level_tiles(0, QRectF(0, 0, 600, 600))
    assert pyr.base_level(0.35) == 2
    assert not pyr.include_points(0, 0.35)
    assert not pyr.include_points(2, 0.35), \
        "points are live-only (screen-constant radius)"

    # -- a saved tile is readable and marks the level done ----------------
    img = QImage(520, 520, QImage.Format.Format_ARGB32)
    img.fill(0x80FF0000)
    pyr.save_tile(0, 1, 1, img)
    pyr.mark_level_done(0)
    assert pyr.has_tile(0, 1, 1)
    loaded = pyr.load_tile(0, 1, 1)
    assert loaded is not None and loaded.size() == img.size()

    # -- a save with identical content must not touch the sidecar ---------
    mtime = sidecar.stat().st_mtime_ns
    again = AnnotationStore.load_sidecar_for(slide)
    again.save_sidecar_for(slide)
    assert sidecar.stat().st_mtime_ns == mtime, \
        "an unchanged save rewrote the sidecar and staled every cache"

    # -- identical rewrite (new mtime) keeps the pyramids -----------------
    time.sleep(0.02)
    sidecar.write_bytes(sidecar.read_bytes())
    reopened = VectorTilePyramid(slide, dims, dss)
    assert reopened.adopt() is True, \
        "metadata-only sidecar change wiped the raster pyramid"
    assert reopened.level_done(0) and reopened.has_tile(0, 1, 1)
    assert reopened.is_fresh()

    # -- a deleted PNG of a finished level is noticed and repaired --------
    reopened.tile_path(0, 1, 1).unlink()
    probe = VectorTilePyramid(slide, dims, dss)
    assert probe.adopt() is True
    assert probe.verify_level(0) is False, "deleted tile went unnoticed"
    probe.drop_level(0)
    assert not probe.level_done(0), "a torn level must be rebuilt"

    # -- real data change invalidates it ----------------------------------
    store.add_object(AnnotationObject(
        id="b", geometry={"type": "Point", "coordinates": [20.0, 20.0]},
        sets=["t"]))
    store.save_sidecar_for(slide)
    changed = VectorTilePyramid(slide, dims, dss)
    assert changed.adopt() is False, "changed annotations kept a stale cache"
    assert not changed.has_tile(0, 1, 1)


@check("roadmap: style cache, contour holes, plain-image mip levels")
def _():
    import shutil
    import tempfile
    from pathlib import Path

    import numpy as np
    from PIL import Image
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.extensions.pixel_classifier import (
        mask_to_polygons, mask_to_regions)
    from slideviewer.overlay import _shape_from_geom
    from slideviewer.sources import PlainImageSource, open_slide
    from slideviewer.vectortiles import VectorTilePyramid

    QApplication.instance() or QApplication([])
    tmp = Path(tempfile.mkdtemp(prefix="sv_road_"))
    try:
        # non-default colour tracks/styles live in separate cache dirs
        slide = tmp / "s.tif"
        slide.write_bytes(b"x")
        store = AnnotationStore()
        store.add_set("t", "track", (200, 80, 80))
        store.add_object(AnnotationObject(
            id="a", geometry={"type": "Point", "coordinates": [10.0, 10.0]},
            sets=["t"]))
        store.save_sidecar_for(slide)
        dims = [(2048, 2048), (1024, 1024), (512, 512)]
        dss = [1.0, 2.0, 4.0]
        base = VectorTilePyramid(slide, dims, dss)
        assert base.adopt() is False
        tile = QImage(520, 520, QImage.Format.Format_ARGB32)
        tile.fill(0x80FF0000)
        base.save_tile(0, 1, 1, tile)
        base.mark_level_done(0)
        styled = VectorTilePyramid(slide, dims, dss,
                                   style="track A", base_style="")
        assert styled.root != base.root
        assert base.root in styled.root.parents
        assert styled.adopt() is False
        styled.save_tile(0, 1, 1, tile)
        styled.mark_level_done(0)
        again = VectorTilePyramid(slide, dims, dss,
                                  style="track A", base_style="")
        assert again.adopt() is True and again.has_tile(0, 1, 1)
        base2 = VectorTilePyramid(slide, dims, dss)
        assert base2.adopt() is True and base2.has_tile(0, 1, 1), \
            "style-specific cache wiped the default style"

        # contour holes: a donut keeps its interior ring in mask_to_regions
        mask = np.zeros((80, 80), dtype=bool)
        mask[10:70, 10:70] = True
        mask[30:50, 30:50] = False
        regions = mask_to_regions(mask, ds=1.0, min_area_px=50)
        assert len(regions) == 1 and len(regions[0][1]) == 1, regions
        outer, holes = regions[0]
        assert mask_to_polygons(mask, ds=1.0, min_area_px=50) == [outer]
        geom = {"type": "Polygon", "coordinates": [outer, holes[0]]}
        shape = _shape_from_geom(geom)
        assert isinstance(shape, list) and len(shape) == 2, \
            "overlay shape lost the hole ring"

        # plain images expose a virtual mip chain (one-level raster)
        png = tmp / "img.png"
        arr = np.zeros((1024, 1024, 3), dtype=np.uint8)
        arr[:512, :, 0] = 220
        arr[512:, :, 1] = 180
        Image.fromarray(arr).save(png)
        src = open_slide(png)
        try:
            assert isinstance(src, PlainImageSource)
            assert src.level_count >= 3, src.level_count
            coarse = src.read_region((0.0, 0.0), src.level_count - 1, (256, 256))
            assert coarse.shape == (256, 256, 4) and coarse[..., 3].max() == 255
            mid = src.read_region((512.0, 512.0), 1, (128, 128))
            assert mid.shape == (128, 128, 4) and mid[..., 3].max() == 255
        finally:
            src.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# (k) cloupe reader + projection scene
# --------------------------------------------------------------------------


@check("interop: QuPath GeoJSON + ASAP/Aperio XML round-trip")
def _():
    import json
    import shutil
    import tempfile
    from pathlib import Path

    from slideviewer import interop
    from slideviewer.annotations import AnnotationObject, AnnotationStore

    store = AnnotationStore()
    store.add_set("t", "Tumor", (220, 40, 40), alpha=150)
    store.add_set("s", "Stroma", (40, 160, 220))
    store.add_object(AnnotationObject(
        id="p1", geometry={"type": "Point", "coordinates": [12.5, 22.0]},
        properties={"name": "pin", "note": "hello"}, sets=["t"]))
    store.add_object(AnnotationObject(
        id="poly1", geometry={"type": "Polygon", "coordinates": [[
            [10.0, 10.0], [100.0, 10.0], [100.0, 100.0], [10.0, 100.0],
            [10.0, 10.0]]]},
        properties={"name": "tumor", "comment": "c"}, sets=["t"]))
    store.add_object(AnnotationObject(
        id="line1", geometry={"type": "LineString",
                              "coordinates": [[0.0, 0.0], [50.0, 50.0]]},
        sets=["s"]))

    doc = interop.store_to_qupath_dict(store)
    assert len(doc["features"]) == 3
    for feat in doc["features"]:
        props = feat["properties"]
        assert props["objectType"] == "annotation"
        assert props["classification"]["name"]

    tmp = Path(tempfile.mkdtemp(prefix="interop_"))
    try:
        p = tmp / "a.geojson"
        p.write_text(json.dumps(store.to_dict()), encoding="utf-8")
        loaded = interop.load_annotation_file(p)
        assert len(loaded.objects) == 3
        assert {s.name for s in loaded.sets.values()} >= {"Tumor", "Stroma"}

        asap = interop.export_asap_xml(store)
        assert "<ASAP_Annotations>" in asap and 'Type="Point"' in asap
        ap = tmp / "a.xml"
        ap.write_text(asap, encoding="utf-8")
        s2 = interop.load_annotation_file(ap)
        assert len(s2.objects) == 3
        assert any(o.geometry["type"] == "Point" for o in s2.objects)
        assert any(o.properties.get("name") == "pin" for o in s2.objects)
        assert {s.name for s in s2.sets.values()} >= {"Tumor", "Stroma"}

        aperio = interop.export_aperio_xml(store)
        assert "<Annotations>" in aperio and 'Type="Dot"' in aperio
        s3 = interop.import_xml_annotations(aperio)
        assert len(s3.objects) == 3
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@check("roadmap: wand, similar tissue, feature plot, DZI export")
def _():
    import shutil
    import tempfile
    from pathlib import Path

    import numpy as np
    from PIL import Image
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.dzi import export_dzi
    from slideviewer.extensions.feature_plot import FeaturePlotExtension, ScatterPlot
    from slideviewer.features import object_features
    from slideviewer.similar import find_similar_regions, patch_features
    from slideviewer.sources import open_slide
    from slideviewer.wand import wand_polygon

    QApplication.instance() or QApplication([])

    # wand: trace a red rectangle on white
    img = np.full((96, 96, 3), 255, dtype=np.uint8)
    img[20:70, 25:65] = (200, 40, 40)
    ring = wand_polygon(img, (40, 40), tolerance=30.0)
    assert ring is not None and len(ring) >= 5
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    assert min(xs) <= 27 and max(xs) >= 63
    assert min(ys) <= 22 and max(ys) >= 68

    # object features: physical units and shape metrics
    sq = AnnotationObject(id="sq", geometry={"type": "Polygon", "coordinates": [[
        [0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0],
        [0.0, 0.0]]]})
    f = object_features(sq, mpp=None)
    assert abs(f["area"] - 100.0) < 1e-6
    assert abs(f["perimeter"] - 40.0) < 1e-6
    assert abs(f["aspect"] - 1.0) < 1e-6
    f2 = object_features(sq, mpp=0.5)
    assert abs(f2["area"] - 25.0) < 1e-6 and abs(f2["perimeter"] - 20.0) < 1e-6

    tmp = Path(tempfile.mkdtemp(prefix="sv_feat_"))
    try:
        # similar tissue: one red grid cell on a blue slide
        arr = np.zeros((512, 512, 3), dtype=np.uint8)
        arr[...] = (30, 70, 180)
        arr[64:128, 64:128] = (210, 40, 40)
        png = tmp / "sim.png"
        Image.fromarray(arr).save(png)
        src = open_slide(png)
        try:
            assert patch_features(arr[:32, :32]) is not None
            found = find_similar_regions(src, (64.0, 64.0, 64.0, 64.0),
                                         cols=8, top_k=3)
            assert found, "similar-tissue search returned nothing"
            x, y, w, h, score = found[0]
            assert abs(x - 64.0) < 1.0 and abs(y - 64.0) < 1.0, found[0]
            assert 0.0 < score <= 1.0
            # DZI export + minimal viewer page
            out = tmp / "export"
            dzi = export_dzi(src, out, basename="sim", tile_size=254,
                             overlap=1)
            assert dzi.is_file()
            assert 'Width="512"' in dzi.read_text(encoding="utf-8")
            assert (out / "index.html").is_file()
            assert (out / "sim_files" / "0" / "0_0.jpg").is_file()
            top = out / "sim_files" / "9" / "0_0.jpg"  # max level for 512
            assert top.is_file(), list((out / "sim_files").rglob("*.jpg"))
            tile_img = Image.open(top)
            assert tile_img.size[0] == 255, tile_img.size
        finally:
            src.close()

        # feature plot gating turns a rectangle into a set
        store = AnnotationStore()
        store.add_set("a", "A", (220, 80, 80))
        for i, side in enumerate((10.0, 20.0, 30.0)):
            store.add_object(AnnotationObject(
                id=f"o{i}", sets=["a"], geometry={"type": "Polygon",
                "coordinates": [[[i * 100.0, 0.0],
                                 [i * 100.0 + side, 0.0],
                                 [i * 100.0 + side, side],
                                 [i * 100.0, side],
                                 [i * 100.0, 0.0]]]}))

        class _FakeApi:
            def __init__(self, st):
                self.store = st
                self.view = object()
                self.source = None
                self.window = object()
                self.last_status = ""

            def add_sidebar_tab(self, key, title, widget):
                self.panel = widget

            def remove_sidebar_tab(self, key):
                pass

            def set_sidebar_tab_title(self, key, title):
                pass

            def status(self, msg, timeout=5000):
                self.last_status = msg

            def on_slide_changed(self, cb):
                return lambda: None

        api = _FakeApi(store)
        ext = FeaturePlotExtension()
        ext.activate(api)
        try:
            assert len(ext._plot._points) == 3
            gate = ext._plot.set_gate(0.0, 0.0, 450.0, 100.0)
            assert len(gate) == 2, gate
            ext._create_set_from_gate()
            sids = [sid for sid in store.sets if sid.startswith("gate:")]
            assert sids, "gate set was not created"
            gated = {o.id for o in store.objects if sids[0] in o.sets}
            assert gated == {"o0", "o1"}, gated
        finally:
            ext.deactivate()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@check("cloupe reader: clusterings + projections -> multi-set store")
def _():
    path = ROOT / "test_data" / "cloupe" / "pbmc_1k_v3.cloupe"
    if not path.is_file():
        print("    (sample cloupe not downloaded — skipped)", end=" ")
        return
    from slideviewer.cloupe import read_cloupe, store_from_cloupe

    data = read_cloupe(path)
    assert data.barcodes, "no barcodes"
    assert any(arr.shape[1] == 2 for arr in data.projections.values()), "no 2-D projection"
    assert data.tracks, "no clusterings"
    n_cells = len(data.barcodes)
    for values in data.tracks.values():
        assert len(values) == n_cells

    store, bounds = store_from_cloupe(data)
    assert len(store.objects) == n_cells
    assert bounds[2] > 0 and bounds[3] > 0
    obj = store.objects[0]
    assert obj.geometry["type"] == "Point"
    assert len(obj.sets) == len(data.tracks), "one set per clustering per cell"
    assert obj.properties["umi_counts"] > 0
    # multi-resolution: graph + several kmeans levels as parallel set trees
    roots = [s for s in store.sets.values() if not s.parents]
    assert len(roots) >= 2, roots


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


@check("opening restores the saved zoom and does not re-fit it")
def _():
    require_file()
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    saved = 3.0
    # the app keys the saved view by the RESOLVED path (test_data is a link)
    key = str(TEST_FILE.resolve())
    st = QSettings()
    st.beginGroup("viewstate")
    st.beginGroup(key)
    st.setValue("fx", 0.5)
    st.setValue("fy", 0.5)
    st.setValue("scale", saved)
    st.setValue("ann", True)
    st.endGroup()
    st.endGroup()
    st.sync()

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1100, 760)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    assert window.open_path(str(TEST_FILE)) is True
    view = window.view
    deadline = time.time() + 15.0
    while not view.is_ready and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert view.is_ready, "slide never became ready"
    # the warmup -> ready transition and any layout resize must keep the
    # restored zoom instead of fitting the slide again
    assert abs(view.transform().m11() - saved) < 1e-6, (
        f"restored zoom lost: {view.transform().m11():.4f} != {saved}")
    window.close()
    app.processEvents()


@check("overview modes: vectors default, map opt-in, setting persists")
def _():
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    st = QSettings()
    st.remove("ui/overview_mode")
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        assert window.overview_mode() == "vectors"
        assert window.view._annotations.overview_mode == "vectors"
        # an unknown value must fall back, never crash
        window.view.set_overview_mode("bogus")
        assert window.view._annotations.overview_mode == "vectors"
        # the menu action applies to the live view and is persisted
        window._overview_actions["map"].trigger()
        assert window.overview_mode() == "map"
        assert window.view._annotations.overview_mode == "map"
        assert QSettings().value("ui/overview_mode") == "map"
        # a new tab inherits the current presentation
        window._new_doc()
        app.processEvents()
        assert window.view._annotations.overview_mode == "map"
    finally:
        window.close()
        app.processEvents()
        QSettings().remove("ui/overview_mode")


# --------------------------------------------------------------------------
# (d) lifecycle / state regressions found in the f19 audit
# --------------------------------------------------------------------------


@check("tabs: closing one keeps shared chrome bound to the survivor")
def _():
    require_file()
    import shutil
    import tempfile

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    tmp = Path(tempfile.mkdtemp(prefix="sv_tabs_"))
    other = tmp / "other.ome.tif"
    shutil.copyfile(TEST_FILE, other)
    try:
        assert window.open_path(str(TEST_FILE)) is True
        assert window.open_path(str(other)) is True
        assert window._legend_dock.isVisible(), "sidebar hidden without sets"
        window._tabs_center.setCurrentIndex(0)
        app.processEvents()
        window._close_doc_at(0)
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert len(window._docs) == 1, "expected one surviving document"
        assert isValid(window._minimap), "minimap died with the closed tab"
        assert window._minimap.parent() is window.view.viewport(), \
            "chrome not rebound to the surviving view"
        assert isValid(window._scalebar), "scalebar died with the closed tab"
        # A repaint/zoom after the close must not hit a deleted C++ view.
        window.view.zoom_by(1.1)
        app.processEvents()
        window._minimap.repaint()
        app.processEvents()
    finally:
        window.close()
        app.processEvents()
        shutil.rmtree(tmp, ignore_errors=True)


@check("undo: an edit from another tab is never applied here")
def _():
    require_file()
    import shutil
    import tempfile

    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    tmp = Path(tempfile.mkdtemp(prefix="sv_undo_"))
    other = tmp / "other.ome.tif"
    shutil.copyfile(TEST_FILE, other)
    try:
        assert window.open_path(str(TEST_FILE)) is True
        assert window.open_path(str(other)) is True
        # Draw and delete in tab A.
        window._tabs_center.setCurrentIndex(0)
        app.processEvents()
        window._on_annotation_drawn(
            {"type": "Point", "coordinates": [10.0, 10.0]})
        a_store = window.view.annotation_store
        assert a_store is not None and len(a_store.objects) == 1
        window._delete_selected_annotation()
        assert not a_store.objects
        assert len(window._undo_stack) == 2  # add + delete
        # Undo in tab B must leave both the stack and B's store alone.
        window._tabs_center.setCurrentIndex(1)
        app.processEvents()
        b_store = AnnotationStore()
        window.view.set_annotations(b_store)
        window._undo_annotation()
        app.processEvents()
        assert not b_store.objects, "undo injected another tab's object"
        assert len(window._undo_stack) == 2, "undo was consumed in the wrong tab"
        # Back in A the pending undo still restores the object.
        window._tabs_center.setCurrentIndex(0)
        app.processEvents()
        window._undo_annotation()
        assert len(a_store.objects) == 1
    finally:
        window.close()
        app.processEvents()
        shutil.rmtree(tmp, ignore_errors=True)


@check("tile errors unblock the gate with placeholders instead of a blank window")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(900, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    try:
        assert window.open_path(str(TEST_FILE)) is True
        view = window.view
        source = window._source
        source.read_region = lambda *a, **k: None  # every tile read fails
        view.set_source(source)
        deadline = time.time() + 8.0
        while not view.is_ready and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert view.is_ready, "gate stayed closed forever after read errors"
        assert view.slide_item.isVisible(), "slide stayed hidden"
        assert view.failed_tile_count > 0
        assert view._visible_tiles_ready(), (
            "failed tiles must not block the transactional zoom gate")
        assert "could not be decoded" in window.statusBar().currentMessage()
        assert "tile decode errors" in window._output.toPlainText()
    finally:
        window.close()
        app.processEvents()


@check("sidecar: an unsupported geometry does not hide the rest of the file")
def _():
    require_file()
    import json
    import shutil
    import tempfile

    from PySide6.QtWidgets import QApplication

    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    tmp = Path(tempfile.mkdtemp(prefix="sv_side_"))
    slide = tmp / "mixed.ome.tif"
    shutil.copyfile(TEST_FILE, slide)
    with open(str(slide) + ".annotations.json", "w", encoding="utf-8") as fh:
        json.dump({
            "type": "FeatureCollection", "slide": str(slide), "sets": [],
            "features": [
                {"type": "Feature", "id": "pt", "properties": {"sets": []},
                 "geometry": {"type": "Point", "coordinates": [5.0, 5.0]}},
                {"type": "Feature", "id": "gc", "properties": {"sets": []},
                 "geometry": {"type": "GeometryCollection", "geometries": [
                     {"type": "Point", "coordinates": [7.0, 7.0]}]}},
            ],
        }, fh)
    try:
        assert window.open_path(str(slide)) is True
        assert window.view.annotation_store is not None, \
            "valid sidecar was dropped because of one unsupported geometry"
        assert window.view.annotation_count == 1
    finally:
        window.close()
        app.processEvents()
        shutil.rmtree(tmp, ignore_errors=True)


@check("points: point-only layers have bounds, hit-test, and a minimap raster")
def _():
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.sources import BlankSource
    from slideviewer.viewport import SlideView

    app = QApplication.instance() or QApplication([])
    view = SlideView()
    view.resize(800, 600)
    view.show()
    view.set_source(BlankSource(1000.0, 1000.0))
    store = AnnotationStore()
    for i in range(20):
        store.add_object(AnnotationObject(
            id=f"p{i}",
            geometry={"type": "Point",
                      "coordinates": [100.0 + i * 20, 100.0 + i * 10]}))
    store.add_object(AnnotationObject(
        id="mp",
        geometry={"type": "MultiPolygon", "coordinates": [
            [[[0, 0], [10, 0], [10, 10], [0, 0]]],
            [[[1000, 1000], [1010, 1000], [1010, 1010], [1000, 1000]]]]}))
    view.set_annotations(store)
    app.processEvents()

    layer = view._annotations
    assert layer._has_bounds and not layer.boundingRect().isEmpty(), \
        "point-only document has no bounds"
    assert layer.render_overview(200) is not None, "no minimap raster"
    assert layer.object_at(QPointF(100.0, 100.0), 12.0).id == "p0"
    assert layer.object_at(QPointF(5000.0, 5000.0), 12.0) is None, \
        "far click selected an object"
    # MultiPolygon bbox covers both parts (not just the first ring).
    entry = layer.entry_for("mp")
    assert entry.rect.right() >= 1010.0, f"second part dropped: {entry.rect}"
    # Clicking in the void between disjoint parts must not select it.
    assert layer.object_at(QPointF(250.0, 130.0), 12.0) is None
    view.close_source()
    view.deleteLater()
    app.processEvents()


@check("batch removal: replacing thousands of objects is one pass")
def _():
    from slideviewer.annotations import AnnotationObject, AnnotationStore

    store = AnnotationStore()
    n = 77097
    for i in range(n):
        store.objects.append(AnnotationObject(
            id=f"o{i}", geometry={"type": "Point", "coordinates": [0.0, 0.0]}))
    ids = [f"o{i}" for i in range(n - 2000, n)]
    started = time.perf_counter()
    removed = store.remove_objects(ids)
    elapsed = time.perf_counter() - started
    assert removed == 2000
    assert len(store.objects) == n - 2000
    assert not any(o.id in set(ids) for o in store.objects[-10:])
    assert elapsed < 5.0, f"batch removal too slow: {elapsed:.2f}s"


@check("split view: an edit in pane1 is reflected in pane2")
def _():
    require_file()
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1100, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    try:
        assert window.open_path(str(TEST_FILE)) is True
        view = window.view
        store = AnnotationStore()
        obj = AnnotationObject(
            id="shared", geometry={"type": "Point", "coordinates": [50.0, 60.0]})
        store.add_object(obj)
        view.set_annotations(store)
        window._path = TEST_FILE
        window._set_split(True)
        app.processEvents()
        pane2 = window._view2
        assert pane2 is not None
        assert pane2.annotation_store is store
        before = pane2._annotations.entry_for("shared")
        assert before is not None
        window._on_annotation_moved(obj, 100.0, -40.0)
        app.processEvents()
        after = pane2._annotations.entry_for("shared")
        assert after is not None and after is not before
        assert abs(after.cx - 150.0) < 1e-6 and abs(after.cy - 20.0) < 1e-6, \
            f"pane2 kept stale geometry: {after.cx},{after.cy}"
        window._set_split(False)
        app.processEvents()
    finally:
        window.close()
        app.processEvents()


@check("vector pyramid: one edit patches tiles and Save commits without rebuild")
def _():
    require_file()
    import shutil
    import tempfile

    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    tmp = Path(tempfile.mkdtemp(prefix="sv_pyr_"))
    slide = tmp / "inc.ome.tif"
    shutil.copyfile(TEST_FILE, slide)

    def pump(seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)

    try:
        assert window.open_path(str(slide)) is True
        store = AnnotationStore()
        store.add_set("s", "S", (200, 80, 80))
        for i in range(5):
            store.add_object(AnnotationObject(
                id=f"o{i}", sets=["s"],
                geometry={"type": "Polygon", "coordinates": [[
                    [400.0 + i * 100, 400.0], [480.0 + i * 100, 400.0],
                    [480.0 + i * 100, 480.0], [400.0 + i * 100, 480.0],
                    [400.0 + i * 100, 400.0]]]}))
        view = window.view
        view.set_annotations(store)
        window._path = slide
        window._save_annotations()
        layer = view._annotations
        deadline = time.time() + 20.0
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
            if layer._pyramid is not None and layer._pyramid.complete():
                break
        assert layer._pyramid is not None and layer._pyramid.complete()

        # One moved object must patch only its image tiles, not the pyramid.
        window._on_annotation_moved(store.objects[0], 40.0, 20.0)
        assert not layer._pyramid_dirty, "single edit forced a full rebuild"
        assert layer._pending_tile_images or layer._dirty_disk_tiles

        # The visible level is patched immediately; the rest is queued for
        # background patches.  The manifest stays uncommitted until Save.
        deadline = time.time() + 20.0
        while (layer._dirty_disk_tiles or layer._patch_queue) \
                and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert not layer._dirty_disk_tiles, "background re-bake did not finish"
        assert not layer._patch_queue, "background patch queue did not finish"
        assert layer._pending_tile_images, "re-baked images were not kept in RAM"
        level = layer._display_level(layer._visible_exposed(None))
        from slideviewer.viewport import TILE_SIZE
        edge = TILE_SIZE * float(view.slide_source.level_downsamples[level])
        tx, ty = int(400.0 // edge), int(400.0 // edge)
        assert layer._disk_get(level, tx, ty) is not None, \
            "dirty tile has no re-baked image"
        assert not layer._pyramid._manifest.get("pending"), \
            "unsaved edits must not touch the committed disk cache"

        window._save_annotations()
        assert not layer._dirty_disk_tiles, "dirty tiles were not flushed"
        assert not layer._pending_tile_images
        assert layer._pyramid.is_fresh(), "manifest signature was not committed"
        assert not layer._pyramid._manifest.get("pending")

        # Reopen: the incremental result must be adopted, not rebuilt.
        window.close()
        app.processEvents()
        window = MainWindow()
        window.show()
        window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
        assert window.open_path(str(slide)) is True
        pump(1.0)
        layer2 = window.view._annotations
        assert layer2._pyramid is not None
        assert layer2._pyramid.is_fresh(), "incremental cache rejected on reopen"
        assert not layer2._pyramid_dirty
    finally:
        window.close()
        app.processEvents()
        shutil.rmtree(tmp, ignore_errors=True)


@check("combined tiles: photo+vector opaque, edit cascade, committed on Save")
def _():
    require_file()
    import shutil
    import tempfile

    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication

    from slideviewer.annotations import AnnotationObject, AnnotationStore
    from slideviewer.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    window.show()
    window.resize(1000, 700)
    app.processEvents()
    window._show_error = lambda title, msg: (_ for _ in ()).throw(AssertionError(msg))
    tmp = Path(tempfile.mkdtemp(prefix="sv_comb_"))
    slide = tmp / "comb.ome.tif"
    shutil.copyfile(TEST_FILE, slide)

    def pump(seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)

    try:
        assert window.open_path(str(slide)) is True
        store = AnnotationStore()
        store.add_set("s", "S", (220, 60, 60))
        for i in range(3):
            store.add_object(AnnotationObject(
                id=f"o{i}", sets=["s"],
                geometry={"type": "Polygon", "coordinates": [[
                    [400.0 + i * 200, 400.0], [560.0 + i * 200, 400.0],
                    [560.0 + i * 200, 560.0], [400.0 + i * 200, 560.0],
                    [400.0 + i * 200, 400.0]]]}))
        view = window.view
        view.set_annotations(store)
        window._path = slide
        window._save_annotations()
        layer = view._annotations
        deadline = time.time() + 30.0
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
            if layer._combined is not None and layer._combined.complete():
                break
        assert layer._combined is not None and layer._combined.complete(), \
            "combined photo+vector pyramid was not built"
        root = Path(str(slide) + ".combtiles")
        pngs = list(root.rglob("*.png"))
        assert pngs, "no combined tiles on disk"
        img = QImage(str(pngs[0]))
        assert not img.isNull() and img.width() == 256
        assert img.pixelColor(img.width() // 2, img.height() // 2).alpha() == 255, \
            "combined tile is not opaque"

        # Toggling annotations must not shift/rescale the photo underneath:
        # a pixel of the combined tile outside any vector must equal the
        # plain photo pixel.
        from PySide6.QtCore import QPointF
        window._annotations_action.setChecked(True)
        app.processEvents()
        on_img = window.grab().toImage()
        window._annotations_action.setChecked(False)
        app.processEvents()
        off_img = window.grab().toImage()
        pt = view.viewport().mapTo(window, view.mapFromScene(QPointF(300.0, 300.0)))
        assert on_img.pixelColor(pt) == off_img.pixelColor(pt), \
            "toggling annotations moved the combined tile relative to photo"
        window._annotations_action.setChecked(True)
        app.processEvents()

        # The edit cascade must cover both vector and combined tiles.
        level = layer._display_level(layer._visible_exposed(None))
        from slideviewer.viewport import TILE_SIZE
        edge = TILE_SIZE * float(view.slide_source.level_downsamples[level])
        tx, ty = int(680.0 // edge), int(480.0 // edge)
        before_tile = layer._combined.load_tile(level, tx, ty)
        assert before_tile is not None
        window._on_annotation_moved(store.objects[0], 40.0, 15.0)
        assert layer._pending_tile_images or layer._dirty_disk_tiles
        assert layer._combined_pending_images or layer._combined_dirty
        deadline = time.time() + 20.0
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
            if not layer._dirty_disk_tiles and not layer._patch_queue:
                break
        assert not layer._dirty_disk_tiles and not layer._patch_queue
        assert layer._combined_pending_images, "combined re-bake was not kept"
        after_tile = layer._combined_pending_images.get((level, tx, ty))
        assert after_tile is not None
        r = 256.0 / edge
        px = int((680.0 - tx * edge) * r)
        py = int((480.0 - ty * edge) * r)
        assert before_tile.pixel(px, py) == after_tile.pixel(px, py), \
            "patching one object shifted the rest of the tile"
        window._save_annotations()
        assert layer._combined.is_fresh(), "combined manifest not committed"
        assert not layer._combined._manifest.get("pending")
    finally:
        window.close()
        app.processEvents()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    import shutil
    import tempfile

    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtWidgets import QApplication

    # Same isolation as tests/conftest.py: a throw-away INI store cleared
    # before every check, so the standalone runner never inherits saved zoom,
    # recent files or extension state from an earlier check or a real run.
    QApplication.instance() or QApplication([])
    QCoreApplication.setOrganizationName("SlideViewerTest")
    QCoreApplication.setApplicationName("smoke")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    settings_dir = tempfile.mkdtemp(prefix="slideviewer_qsettings_")
    QSettings.setPath(QSettings.Format.IniFormat,
                     QSettings.Scope.UserScope, settings_dir)
    try:
        for name, fn in _checks:
            QSettings().clear()
            try:
                fn()
            except Exception:
                _results.append((name, False, traceback.format_exc()))
            else:
                _results.append((name, True, ""))
    finally:
        QSettings().clear()
        shutil.rmtree(settings_dir, ignore_errors=True)

    for name, ok, detail in _results:
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name}")
        if not ok:
            print(detail)
    failed = sum(1 for _, ok, _ in _results if not ok)
    print(f"\n{len(_results) - failed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
