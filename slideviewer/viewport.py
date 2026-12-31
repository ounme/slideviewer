"""Tiled pyramid viewport.

A :class:`QGraphicsView` shows the slide through a custom
:class:`SlideItem` whose coordinate system is level-0 slide pixels.

Rendering rules (in order of importance):

* **Visible-region culling.** ``paint()`` never trusts
  ``QStyleOptionGraphicsItem.exposedRect`` — Qt reports the item's full
  bounding rect there.  The visible scene rect is computed from the view
  transform instead, so a frame paints at most a viewport's worth of tiles.
* **Level clamp.** When more than :data:`MAX_TILES_PAINTED` tiles would
  cover the viewport (mid-zoom before hysteresis catches up), painting and
  loading switch to a coarser pyramid level.  A frame is bounded by tile
  count, not by slide size.
* **Interaction quality.** Wheel/drag/scroll mark the view as interacting:
  frames paint with nearest-neighbour sampling (cheap), and ~140 ms after
  the last gesture a crisp smooth pass repaints once.
* **Placeholder ladder.** A missing tile is covered by the finest cached
  ancestor, so the screen is rarely blank while loads land.
* **Load batching.** Worker results are collected per event-loop turn and
  applied in one cache refill + one repaint.  Results carrying an epoch
  older than the last scheduled batch and no longer wanted are dropped
  before they ever become pixmaps.
"""

from __future__ import annotations

import math
import os
import time
from typing import Hashable, Iterator

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView

from .cache import DecodedTileCache, TileCache
from .loader import TileLoader
from .overlay import AnnotationItem
from .profile import PerfProfile, probe
from .sources import SlideSource

#: Tile edge, in pixels of the pyramid level being read.
TILE_SIZE = 256
#: Delay between the last scroll/zoom event and tile loading.
DEBOUNCE_MS = 90
#: While a gesture streams in, drip-feed visible tiles at this interval so
#: the screen fills during the zoom instead of after it.
GESTURE_LOAD_MS = 160
#: Nearest-neighbour window after the last pan/zoom gesture.
INTERACTION_MS = 140
#: Wheel zoom factor per notch.
ZOOM_STEP = 1.25
#: Duration of the animated wheel zoom.
ZOOM_ANIM_MS = 110
#: How many pyramid levels up the placeholder ladder may reach.  Must span
#: the whole pyramid: the coarsest level is fully cached after zoom-to-fit,
#: so any freshly-entered region can borrow a blurry tile from it instead
#: of showing a bare fill color.
MAX_PLACEHOLDER_DEPTH = 12
#: Absolute zoom limits (level-0 slide px per screen px).
MIN_ZOOM = 1.0 / 1024.0
MAX_ZOOM = 256.0
#: Paint at most this many tiles per frame; coarsen beyond that.
MAX_TILES_PAINTED = 128
#: Decode reduction cap: at deep zoom-out within a level, read tiles at
#: 1/2^k resolution (JPEG2000 DWT levels) — visually free when the screen
#: downsamples the level anyway, up to 7x cheaper to decode.
MAX_REDUCTION = 3
#: Prefetch ring thickness (in tiles) while idle / while interacting.
RING_TILES_IDLE = 2
RING_TILES_ACTIVE = 1
#: Cap for warming the level one step finer than the painted one.
FINER_WARM_MAX_TILES = 128
#: Past this many in-flight reads only visible tiles are requested.
SOFT_INFLIGHT_CAP = 96

# Request priorities.  Qt's QThreadPool executes HIGHER integer priorities
# first (verified on the bundled Qt 6.12; the old negative values did the
# opposite of what the comments promised).  Parents go FIRST: a coarse
# placeholder on screen beats a blank square, and parent decodes are few and
# cheap.  Visible tiles follow, speculative/ring/finer work last.
PRIORITY_PARENT = 50
PRIORITY_VISIBLE = 40
PRIORITY_SPECULATIVE = 30  # goal-state prefetch (zoom destination)
PRIORITY_RING = 20
PRIORITY_FINER = 10

#: How many pyramid levels up the ancestor chain is requested per tile.
#: Two levels cover the placeholder ladder (2x2..4x4 tile area) without
#: flooding the pool at deep zoom.
PARENT_CHAIN_DEPTH = 2

TileKey = tuple[int, int, int, int, int]  # (level, tile_x, tile_y, channel_mode, reduction)
Request = tuple[TileKey, tuple[float, float], int, tuple[int, int], int, int]


def _ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def _make_gl_viewport():
    """GPU-backed viewport where viable; ``None`` keeps the CPU raster engine.

    Qt Widgets paint through the CPU raster engine unless the view owns a
    ``QOpenGLWidget`` viewport, in which case ``QPainter`` pixmap ops run as
    GPU texture work — this is what makes high-quality scaling during zoom
    essentially free.  Skipped for offscreen/minimal platforms (tests) and
    when ``SLIDEVIEWER_SOFTWARE=1`` forces software rendering.
    """
    if os.environ.get("SLIDEVIEWER_SOFTWARE"):
        return None
    try:
        from PySide6.QtOpenGLWidgets import QOpenGLWidget
    except Exception:
        return None
    try:
        if QGuiApplication.platformName() in ("offscreen", "minimal"):
            return None
        return QOpenGLWidget()
    except Exception:
        return None


class SlideItem(QGraphicsItem):
    """The slide, painted as a grid of cached tiles in scene coordinates."""

    def __init__(self, view: "SlideView") -> None:
        super().__init__()
        self._view = view
        self._source: SlideSource | None = None
        self._level = 0
        self._channel_mode = -1
        self._log2_ds: list[float] = []
        self._grids: dict[int, tuple[int, int]] = {}

    # -- setup -------------------------------------------------------------

    def set_source(self, source: SlideSource) -> None:
        self.prepareGeometryChange()
        self._source = source
        self._level = 0
        self._log2_ds = [math.log2(d) for d in source.level_downsamples]
        self._grids = {lv: self._grid(lv) for lv in range(source.level_count)}
        self.update()

    def clear_source(self) -> None:
        self.prepareGeometryChange()
        self._source = None
        self._level = 0
        self._log2_ds = []
        self._grids = {}
        self.update()

    @property
    def source(self) -> SlideSource | None:
        return self._source

    @property
    def current_level(self) -> int:
        return self._level

    @property
    def channel_mode(self) -> int:
        return self._channel_mode

    def set_channel_mode(self, mode: int) -> None:
        if mode != self._channel_mode:
            self._channel_mode = int(mode)
            self.update()

    # -- geometry ----------------------------------------------------------

    def boundingRect(self) -> QRectF:
        if self._source is None:
            return QRectF()
        w, h = self._source.dimensions
        return QRectF(0.0, 0.0, float(w), float(h))

    def visible_rect(self) -> QRectF:
        """Scene rect actually on screen (never trust exposedRect)."""
        if self._source is None:
            return QRectF()
        exposed = self._view.mapToScene(self._view.viewport().rect()).boundingRect()
        return exposed.intersected(self.boundingRect())

    def tile_scene_rect(self, level: int, tx: int, ty: int) -> QRectF:
        ds = self._source.level_downsamples[level]
        edge = TILE_SIZE * ds
        return QRectF(tx * edge, ty * edge, edge, edge)

    def _grid(self, level: int) -> tuple[int, int]:
        w, h = self._source.level_dimensions[level]
        return (
            max(1, math.ceil(w / TILE_SIZE)),
            max(1, math.ceil(h / TILE_SIZE)),
        )

    def _tile_range(self, level: int, rect: QRectF) -> tuple[int, int, int, int]:
        """Clamped (tx0, ty0, tx1, ty1) index range covering ``rect``."""
        ds = self._source.level_downsamples[level]
        edge = TILE_SIZE * ds
        ntx, nty = self._grids[level]
        tx0 = max(0, int(math.floor(rect.left() / edge)))
        ty0 = max(0, int(math.floor(rect.top() / edge)))
        tx1 = min(ntx - 1, int(math.floor((rect.right() - 1e-9) / edge)))
        ty1 = min(nty - 1, int(math.floor((rect.bottom() - 1e-9) / edge)))
        return tx0, ty0, tx1, ty1

    def _count_tiles_in_rect(self, level: int, rect: QRectF) -> int:
        tx0, ty0, tx1, ty1 = self._tile_range(level, rect)
        return max(0, tx1 - tx0 + 1) * max(0, ty1 - ty0 + 1)

    def _tiles_for_rect(self, level: int, rect: QRectF) -> Iterator[tuple[int, int]]:
        tx0, ty0, tx1, ty1 = self._tile_range(level, rect)
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                yield tx, ty

    # -- level selection ---------------------------------------------------

    def _current_scale(self) -> float:
        return max(self._view.transform().m11(), 1e-9)

    def select_level(self) -> int:
        """Best pyramid level for the current zoom (see level_for_scale)."""
        return self.level_for_scale(self._current_scale())

    def level_for_scale(self, scale: float) -> int:
        """Best pyramid level for an arbitrary scale — a pure function, so
        the zoom gate can evaluate hypothetical states (speculative
        prefetch of the zoom destination) and get the same answer paint
        will give for the real one."""
        source = self._source
        if source is None or source.level_count <= 1:
            return 0
        log_scale = -math.log2(max(scale, 1e-9))  # ~= log2(downsample) we want
        return min(
            range(source.level_count),
            key=lambda i: abs(self._log2_ds[i] - log_scale),
        )

    def clamp_level(self, level: int, exposed: QRectF) -> int:
        """Coarsen ``level`` until at most MAX_TILES_PAINTED tiles are exposed.

        During a fast zoom-out the hysteresis keeps a fine level selected
        for a few frames; painting its tiles would mean thousands of
        drawPixmap calls per frame, so both painting and loading switch to
        a coarser level instead (QuPath does the same via its
        ``getPreferredPixelSize`` cap).
        """
        source = self._source
        if source is None:
            return level
        while level < source.level_count - 1:
            if self._count_tiles_in_rect(level, exposed) <= MAX_TILES_PAINTED:
                break
            level += 1
        return level

    def _reduction(self, level: int, scale: float | None = None) -> int:
        """Decode-reduction factor for tiles at ``level`` at a given zoom
        (defaults to the current transform).

        When the screen renders more than one level pixel per screen pixel
        (``scale * downsample < 1`` — the bands between coarse pyramid
        levels), decoding the JPEG2000 DWT level directly is visually free
        and up to ``2^MAX_REDUCTION`` times cheaper.  Slow decoders get an
        extra bias toward fluidity (profile).  Zero when the source cannot
        decode reduced or when zoomed in.
        """
        source = self._source
        if source is None or not source.supports_reduction(level):
            return 0
        if scale is None:
            scale = self._current_scale()
        scale_ds = scale * source.level_downsamples[level]
        if scale_ds >= 1.0:
            return 0
        bias = getattr(self._view, "_profile", None)
        bias = bias.reduction_bias if bias is not None else 0
        k = int(math.floor(-math.log2(scale_ds))) + bias
        return max(0, min(MAX_REDUCTION, k))

    def _peek_any_reduction(
        self, cache: TileCache, level: int, tx: int, ty: int, mode: int
    ):
        """(key, pixmap) for this tile at ANY decode reduction — a tile that
        was fetched for another zoom state still beats a bare fill color.
        Prefers the coarsest (cheapest) hit."""
        for red in range(MAX_REDUCTION, -1, -1):
            key: TileKey = (level, tx, ty, mode, red)
            pix = cache.peek(key)
            if pix is not None:
                return key, pix
        return None, None

    # -- painting ----------------------------------------------------------

    def paint(self, painter: QPainter, option, widget=None) -> None:
        source = self._source
        if source is None:
            return
        exposed = self.visible_rect()
        if exposed.isEmpty():
            return
        level = self.clamp_level(self.select_level(), exposed)
        if level != self._level:
            self._level = level
            self._view.stateChanged.emit()

        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform,
            not self._view.interacting,
        )
        cache = self._view.tile_cache
        loader = self._view.tile_loader
        mode = self._channel_mode
        reduction = self._reduction(level)
        drawn_parents: set[Hashable] = set()

        for tx, ty in self._tiles_for_rect(level, exposed):
            rect = self.tile_scene_rect(level, tx, ty)
            key: TileKey = (level, tx, ty, mode, reduction)
            pix = cache.get(key)
            if pix is None:
                # the same tile fetched for another zoom state (different
                # decode reduction) is still a perfectly good placeholder
                _, pix = self._peek_any_reduction(cache, level, tx, ty, mode)
            if pix is None and loader is not None:
                # Recently decoded by a worker but not yet pixmapped: upgrade
                # synchronously instead of showing a bare fill color.
                for red in range(MAX_REDUCTION + 1):
                    arr = loader.peek_decoded((level, tx, ty, mode, red))
                    if arr is not None:
                        pix = self._view.pixmap_from_array(arr)
                        cache.put((level, tx, ty, mode, red), pix)
                        break
            if pix is not None:
                # Seam fix, opaque-layer style: inflate the target ~1 scene
                # px per side.  Fractional scene-space targets can leave a
                # 1-px gap at shared tile borders (the dark viewport
                # background showed through as full-width hairlines); with
                # OPAQUE tiles an overlap is invisible, so overlap beats
                # gap.  Adjacent source columns are neighbours in the
                # original image, so the overlapped content is continuous.
                # Outer slide edges are not inflated (no frame artifacts).
                dims = source.dimensions
                draw = rect.adjusted(
                    -1.0 if rect.left() > 0 else 0.0,
                    -1.0 if rect.top() > 0 else 0.0,
                    1.0 if rect.right() < dims[0] else 0.0,
                    1.0 if rect.bottom() < dims[1] else 0.0)
                painter.drawPixmap(draw, pix, QRectF(pix.rect()))
            elif not self._draw_placeholder(painter, cache, level, rect, mode, drawn_parents):
                painter.fillRect(rect, self._view.placeholder_color)

    def _draw_placeholder(
        self,
        painter: QPainter,
        cache: TileCache,
        level: int,
        rect: QRectF,
        mode: int,
        drawn: set[Hashable],
    ) -> bool:
        """Cover ``rect`` from the best cached nearby level: the finest
        coarse ancestor first (cheap upscaling), otherwise the level one
        step finer drawn downscaled — that covers zooming *into* a level
        whose tiles are not cached yet while the previous level still is,
        which is exactly when a bare fill color would show."""
        source = self._source
        level_stop = min(level + MAX_PLACEHOLDER_DEPTH, source.level_count - 1)
        for parent_level in range(level + 1, level_stop + 1):
            if self._blit_level(painter, cache, parent_level, rect, mode, drawn):
                return True  # finest cached ancestor wins
        if level > 0:
            return self._blit_level(painter, cache, level - 1, rect, mode, drawn)
        return False

    def _blit_level(
        self,
        painter: QPainter,
        cache: TileCache,
        src_level: int,
        rect: QRectF,
        mode: int,
        _drawn: set[Hashable] | None = None,
    ) -> bool:
        """Draw whatever cached ``src_level`` tiles intersect ``rect``.

        Each missing child tile may need the same parent blitted into its own
        rectangle, so there is deliberately no per-frame "already drawn" set:
        skipping the second child left a grey mosaic over the viewport.
        """
        ds = self._source.level_downsamples[src_level]
        painted = False
        tx0, ty0, tx1, ty1 = self._tile_range(src_level, rect)
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                key, pix = self._peek_any_reduction(cache, src_level, tx, ty, mode)
                if pix is None:
                    continue
                tile_rect = self.tile_scene_rect(src_level, tx, ty)
                inter = rect.intersected(tile_rect)
                if inter.isEmpty():
                    continue
                # A tile decoded with a DWT reduction is 2**r times smaller
                # than the level's native grid.
                reduction = int(key[4]) if len(key) > 4 else 0
                step = ds * (1 << reduction)
                src = QRectF(
                    (inter.left() - tile_rect.left()) / step,
                    (inter.top() - tile_rect.top()) / step,
                    inter.width() / step,
                    inter.height() / step,
                )
                painter.drawPixmap(inter, pix, src)
                painted = True
        return painted

    # -- load scheduling ---------------------------------------------------

    def build_requests(self, exposed: QRectF, idle: bool) -> list[Request]:
        """Tile reads for the visible misses, their ancestors, a prefetch
        ring, and (when cheap) the level one step finer.

        When the loader is saturated (SOFT_INFLIGHT_CAP reads in flight)
        only visible tiles are requested; parents, ring and finer warm-up
        are shed until the pool drains.
        """
        source = self._source
        loader = self._view.tile_loader
        if source is None or loader is None:
            return []
        prof = getattr(self._view, "_profile", None)
        ring_idle = RING_TILES_IDLE if prof is None else prof.ring_tiles_idle
        ring_active = RING_TILES_ACTIVE if prof is None else prof.ring_tiles_active
        warm_cap = FINER_WARM_MAX_TILES if prof is None else prof.finer_warm_cap
        parent_depth = PARENT_CHAIN_DEPTH if prof is None else prof.parent_depth
        level = self.clamp_level(self.select_level(), exposed)
        ds = source.level_downsamples[level]
        edge = TILE_SIZE * ds
        mode = self._channel_mode
        cache = self._view.tile_cache
        shed = loader.inflight_count() >= SOFT_INFLIGHT_CAP

        # Visible tiles read at the (possibly reduced) resolution the screen
        # actually resolves; ring/parent/warm tiles stay full-size so the
        # placeholder ladder and zoom-in transitions are unaffected.
        reduction = self._reduction(level)

        requests: list[Request] = []
        seen: set[Hashable] = set()

        def add(tl: int, tx: int, ty: int, priority: int, red: int = 0) -> None:
            key: TileKey = (tl, tx, ty, mode, red)
            if key in seen:
                return
            if cache.peek(key) is not None or loader.is_inflight(key):
                return
            seen.add(key)
            d = source.level_downsamples[tl]
            size = TILE_SIZE >> red
            requests.append(
                (key, (tx * TILE_SIZE * d, ty * TILE_SIZE * d), tl, (size, size), priority, red)
            )

        primaries: list[tuple[int, int, int]] = []
        primary_set: set[tuple[int, int, int]] = set()
        for tx, ty in self._tiles_for_rect(level, exposed):
            primaries.append((level, tx, ty))
            primary_set.add((level, tx, ty))
            add(level, tx, ty, PRIORITY_VISIBLE, reduction)

        # Ancestor chain of every primary tile so placeholders can render
        # while the fine tiles are still loading.  Never shed: a missing
        # parent is exactly what turns into a black square on screen.
        parent_stop = min(level + parent_depth, source.level_count - 1)
        for tl, tx, ty in primaries:
            center = self.tile_scene_rect(tl, tx, ty).center()
            for pl in range(tl + 1, parent_stop + 1):
                pds = source.level_downsamples[pl]
                ntx, nty = self._grids[pl]
                ptx = min(ntx - 1, max(0, int(center.x() // (TILE_SIZE * pds))))
                pty = min(nty - 1, max(0, int(center.y() // (TILE_SIZE * pds))))
                add(pl, ptx, pty, PRIORITY_PARENT + (pl - tl))

        if not shed:
            margin = ring_idle if idle else ring_active
            # Pan lookahead: drag velocity stretches the prefetch ring in
            # the direction content is entering the viewport.
            vx, vy = getattr(self._view, "_pan_velocity", (0.0, 0.0))
            look = 0.0 if prof is None else prof.pan_lookahead
            ext_x = min(2.0, abs(vx) / 120.0) * look * 4.0
            ext_y = min(2.0, abs(vy) / 120.0) * look * 4.0
            ring = exposed.adjusted(-edge * (margin + ext_x), -edge * (margin + ext_y),
                                    edge * (margin + ext_x), edge * (margin + ext_y))
            ring = ring.intersected(self.boundingRect())
            if not ring.isEmpty():
                for tx, ty in self._tiles_for_rect(level, ring):
                    if (level, tx, ty) not in primary_set:
                        primaries.append((level, tx, ty))
                        primary_set.add((level, tx, ty))
                        add(level, tx, ty, PRIORITY_RING)

            # One level finer than the painted one: keeps the next zoom-in
            # instant and (for dense pyramids) fills the in-between range.
            if level > 0 and self._count_tiles_in_rect(level - 1, exposed) <= warm_cap:
                for tx, ty in self._tiles_for_rect(level - 1, exposed):
                    add(level - 1, tx, ty, PRIORITY_FINER)

        return requests

    def wanted_keys(self, exposed: QRectF, idle: bool) -> set[Hashable]:
        """All tile keys a batch at this view state cares about — including
        ones already cached or in flight — used for stale-result culling.

        Covers visible tiles, the prefetch ring, the one-level-finer warm-up
        and the ancestor chain of the primaries: a parent result must never
        be dropped just because a later flush bumped the epoch, or the keys
        would be re-requested forever and the pool would never drain.
        """
        source = self._source
        if source is None:
            return set()
        prof = getattr(self._view, "_profile", None)
        ring_idle = RING_TILES_IDLE if prof is None else prof.ring_tiles_idle
        ring_active = RING_TILES_ACTIVE if prof is None else prof.ring_tiles_active
        parent_depth = PARENT_CHAIN_DEPTH if prof is None else prof.parent_depth
        level = self.clamp_level(self.select_level(), exposed)
        ds = source.level_downsamples[level]
        edge = TILE_SIZE * ds
        mode = self._channel_mode
        keys: set[Hashable] = set()
        primaries: list[tuple[int, int, int]] = []
        primary_set: set[tuple[int, int, int]] = set()
        reduction = self._reduction(level)
        for tx, ty in self._tiles_for_rect(level, exposed):
            for red in range(MAX_REDUCTION + 1):
                keys.add((level, tx, ty, mode, red))
            primaries.append((level, tx, ty))
            primary_set.add((level, tx, ty))
        margin = ring_idle if idle else ring_active
        # Mirror the pan lookahead used by build_requests; otherwise the
        # speculative results are classified as stale exactly while panning.
        vx, vy = getattr(self._view, "_pan_velocity", (0.0, 0.0))
        look = 0.0 if prof is None else prof.pan_lookahead
        ext_x = min(2.0, abs(vx) / 120.0) * look * 4.0
        ext_y = min(2.0, abs(vy) / 120.0) * look * 4.0
        ring = exposed.adjusted(-edge * (margin + ext_x), -edge * (margin + ext_y),
                                edge * (margin + ext_x), edge * (margin + ext_y))
        for tx, ty in self._tiles_for_rect(level, ring.intersected(self.boundingRect())):
            for red in range(MAX_REDUCTION + 1):
                keys.add((level, tx, ty, mode, red))
            if (level, tx, ty) not in primary_set:
                primaries.append((level, tx, ty))
                primary_set.add((level, tx, ty))
        if level > 0:
            for tx, ty in self._tiles_for_rect(level - 1, exposed):
                for red in range(MAX_REDUCTION + 1):
                    keys.add((level - 1, tx, ty, mode, red))
        parent_stop = min(level + parent_depth, source.level_count - 1)
        for tl, tx, ty in primaries:
            center = self.tile_scene_rect(tl, tx, ty).center()
            for pl in range(tl + 1, parent_stop + 1):
                pds = source.level_downsamples[pl]
                ntx, nty = self._grids[pl]
                ptx = min(ntx - 1, max(0, int(center.x() // (TILE_SIZE * pds))))
                pty = min(nty - 1, max(0, int(center.y() // (TILE_SIZE * pds))))
                keys.add((pl, ptx, pty, mode, 0))
        return keys


class _DraftItem(QGraphicsItem):
    """In-progress polygon while editing: polyline, vertices, cursor tail."""

    def __init__(self, view: "SlideView") -> None:
        super().__init__()
        self._view = view
        self._points: list[QPointF] = []
        self._cursor = QPointF()
        self.setZValue(20.0)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.hide()

    def set_points(self, points: list[QPointF], cursor: QPointF | None = None) -> None:
        self.prepareGeometryChange()
        self._points = list(points)
        if cursor is not None:
            self._cursor = cursor
        if self._points:
            self.show()
        else:
            self.hide()

    def boundingRect(self) -> QRectF:  # noqa: N802
        if not self._points:
            return QRectF()
        xs = [p.x() for p in self._points] + [self._cursor.x()]
        ys = [p.y() for p in self._points] + [self._cursor.y()]
        pad = 12.0 / max(self._view.transform().m11(), 1e-9)
        return QRectF(min(xs) - pad, min(ys) - pad,
                      max(xs) - min(xs) + 2 * pad,
                      max(ys) - min(ys) + 2 * pad)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if not self._points:
            return
        scale = max(self._view.transform().m11(), 1e-9)
        pen = QPen(QColor(255, 255, 255, 220))
        pen.setWidthF(1.8 / scale)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        path = list(self._points)
        if len(path) >= 2:
            painter.drawPolyline(path)
        if len(path) >= 1:
            tail = QPen(QColor(120, 200, 255, 180))
            tail.setWidthF(1.2 / scale)
            tail.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(tail)
            painter.drawLine(path[-1], self._cursor)
        dot = 3.0 / scale
        fill = QPen(QColor(255, 255, 255, 230))
        fill.setWidthF(1.0 / scale)
        painter.setPen(fill)
        painter.setBrush(QColor(70, 130, 190, 220))
        for p in path:
            painter.drawEllipse(p, dot, dot)


class SlideView(QGraphicsView):
    """Viewport with anchored animated wheel zoom, debounced tile loading,
    batched result application and an LRU tile cache.  Pixmaps are created
    only in this (GUI) thread; workers return numpy arrays.

    The view is "ready" only while every tile it needs is decoded; slide
    open and channel switch hide the item until then, so the user never
    sees a partially-loaded frame.  Zoom input is ignored while not ready.
    """

    stateChanged = Signal()
    readyChanged = Signal(bool)
    hoverAnnotation = Signal(object)  # AnnotationObject | None under cursor
    annotationSelected = Signal(object)  # AnnotationObject | None (click)
    groupSelected = Signal(object)  # overview cluster | None (click marker)
    annotationDrawn = Signal(object)  # GeoJSON geometry dict (manual edit)
    editModeChanged = Signal(str)
    cursorMoved = Signal(float, float)  # scene coords under the cursor
    annotationMoved = Signal(object, float, float)  # obj, dx, dy (scene px)
    annotationDeleteRequested = Signal()  # Delete key on a selection
    annotationContextRequested = Signal(object, object)  # obj, global QPointF
    viewChanged = Signal()  # pan/zoom/resize — info cards re-anchor here
    tileErrors = Signal(int)  # visible tiles that failed to decode

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        # The scene has only 3-4 huge items (slide, annotation layer, draft);
        # a BSP index brings nothing and could keep a stale bounds entry for
        # the annotation item when the store is populated before the window
        # is first shown (startup splash path) — the overlay then never
        # repainted after zooming.
        self._scene.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.NoIndex)
        self.setScene(self._scene)
        self._item = SlideItem(self)
        self._scene.addItem(self._item)
        self._annotations = AnnotationItem(self)
        self._scene.addItem(self._annotations)

        self._cache = TileCache()
        self._loader: TileLoader | None = None
        self._profile = PerfProfile()
        self._pan_velocity = [0.0, 0.0]
        self._annotation_store = None
        self._generation = 0
        self._epoch = 0
        self._wanted: set[Hashable] = set()
        self._pending: dict[Hashable, np.ndarray] = {}
        self._failed_keys: set[Hashable] = set()
        self._tile_errors_reported = False
        self._interacting = False
        self._placeholder_color = QColor(70, 70, 76)

        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.setInterval(DEBOUNCE_MS)
        self._load_timer.timeout.connect(self._load_visible)

        # Worker results are applied once per event-loop turn, not per signal.
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(0)
        self._apply_timer.timeout.connect(self.apply_pending)

        # Nearest-neighbour while gestures stream in, one smooth pass after.
        self._crisp_timer = QTimer(self)
        self._crisp_timer.setSingleShot(True)
        self._crisp_timer.setInterval(INTERACTION_MS)
        self._crisp_timer.timeout.connect(self._go_crisp)

        # While a pan/zoom streams in, loads must still drip through —
        # otherwise the user stares at placeholders for the whole gesture.
        self._gesture_timer = QTimer(self)
        self._gesture_timer.setInterval(GESTURE_LOAD_MS)
        self._gesture_timer.timeout.connect(self._load_visible)

        self._zoom_timer = QTimer(self)
        self._zoom_timer.setInterval(16)
        self._zoom_timer.timeout.connect(self._zoom_tick)
        self._zoom_from = 1.0
        self._zoom_to = 1.0
        self._zoom_t0 = 0.0
        self._zoom_gated = False
        self._zoom_gate_retries = 0
        self._zoom_anchor: QPointF | None = None

        # kinetic panning: cursor samples during a drag feed a velocity
        # estimate; on release the view coasts with exponential decay
        self._drag_samples: list[tuple[float, float, float]] = []
        self._kinetic_v = (0.0, 0.0)
        self._kinetic_timer = QTimer(self)
        self._kinetic_timer.setInterval(16)
        self._kinetic_timer.timeout.connect(self._kinetic_tick)

        # manual annotation editing: "off" | "point" | "polygon"
        self._edit_mode = "off"
        self._draft: list[QPointF] = []
        self._draft_item = _DraftItem(self)
        self._scene.addItem(self._draft_item)
        self._band_start: QPointF | None = None
        self._mid_pan: QPointF | None = None
        self._move_start: QPointF | None = None
        self._move_obj = None
        self._bc_lut: np.ndarray | None = None
        self._bc = (0.0, 0.0, 1.0)

        # Warmup: the item stays hidden (and zoom input is ignored) until
        # the first view's tiles are fully decoded — no progressive
        # square-by-square reveal, ever.
        self._ready = False
        self._initial_fit_done = False
        #: an explicitly positioned view (restored from QSettings, or the
        #: user's own zoom) must survive the warmup -> ready transition
        self._fit_locked = False
        #: viewport size the last warmup fit was computed for
        self._warmup_fit_size = (0, 0)
        self._warmup_timer = QTimer(self)
        self._warmup_timer.setInterval(30)
        self._warmup_timer.timeout.connect(self._check_ready)

        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # Anchoring is done manually in _apply_scale_anchored: Qt's
        # AnchorUnderMouse finishes part of its scrollbar math *after* the
        # event loop resumes, which made the zoom-gate verify a transient
        # state.  NoAnchor keeps the transform/scrollbars fully synchronous.
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setBackgroundBrush(QColor(30, 30, 33))
        self.setMouseTracking(False)
        gl_viewport = _make_gl_viewport()
        if gl_viewport is not None:
            self.setViewport(gl_viewport)
        self._gl_viewport = gl_viewport
        self._gl_kicked = gl_viewport is None
        # QGraphicsView marks the viewport WA_StaticContents, which makes
        # Qt *blit* old pixels on every scrollbar adjustment — and the
        # anchored wheel zoom works by adjusting scrollbars.  The result is
        # stale content from the previous zoom scale smeared across the
        # view.  Force full repaints: the paint path is bounded by
        # MAX_TILES_PAINTED and cheap enough per frame.
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_StaticContents, False)
        self.viewport().installEventFilter(self)

    # -- properties --------------------------------------------------------

    @property
    def tile_cache(self) -> TileCache:
        return self._cache

    @property
    def tile_loader(self) -> TileLoader | None:
        return self._loader

    @property
    def slide_item(self) -> SlideItem:
        return self._item

    @property
    def slide_source(self) -> SlideSource | None:
        return self._item.source

    @property
    def annotation_count(self) -> int:
        return self._annotations.object_count()

    @property
    def annotation_store(self):
        return self._annotation_store

    def describe_annotation_at(self, view_pos) -> object:
        """Annotation object near a viewport position (for hover info)."""
        if self._annotation_store is None or not self._annotations.object_count():
            return None
        pt = view_pos if isinstance(view_pos, QPointF) else QPointF(view_pos)
        scene_pt = self.mapToScene(pt.toPoint())
        tol = 12.0 / max(self.transform().m11(), 1e-9)
        return self._annotations.object_at(scene_pt, tol)

    #: tools that draw by press-drag-release (rubber band, pan suppressed)
    _BAND_MODES = ("rect", "ellipse", "line")

    def set_edit_mode(self, mode: str) -> None:
        """Edit tool: "off" (navigate/select), "move" (drag annotations),
        "point", "polygon", "rect"/"ellipse"/"line" (QuPath-style
        press-drag-release).

        In "off" the mouse never edits: dragging pans and a click only
        selects.  Moving an object requires the dedicated "move" tool, so a
        pan that happens to start on an annotation cannot displace data.
        """
        if mode not in ("off", "move", "point", "polygon", "rect",
                        "ellipse", "line", "wand"):
            raise ValueError(f"unknown edit mode: {mode!r}")
        self._edit_mode = mode
        self._band_start = None
        self._draft_item.set_points([])
        if mode != "polygon":
            self._draft = []
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        if mode == "move":
            cursor = Qt.CursorShape.OpenHandCursor
        elif mode == "off":
            cursor = Qt.CursorShape.ArrowCursor
        else:
            cursor = Qt.CursorShape.CrossCursor
        self.viewport().setCursor(cursor)
        self.viewport().update()
        self.editModeChanged.emit(mode)

    @property
    def edit_mode(self) -> str:
        return self._edit_mode

    @staticmethod
    def _band_geometry(mode: str, start: QPointF, end: QPointF) -> dict:
        """Rubber-band geometry for rect/ellipse/line (scene coords)."""
        x0, x1 = sorted((start.x(), end.x()))
        y0, y1 = sorted((start.y(), end.y()))
        if mode == "rect":
            ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
            return {"type": "Polygon", "coordinates": [ring]}
        if mode == "ellipse":
            cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            rx, ry = (x1 - x0) / 2.0, (y1 - y0) / 2.0
            ring = [[cx + rx * math.cos(2 * math.pi * k / 24),
                     cy + ry * math.sin(2 * math.pi * k / 24)]
                    for k in range(24)]
            ring.append(ring[0])
            return {"type": "Polygon", "coordinates": [ring]}
        return {"type": "LineString",
                "coordinates": [[start.x(), start.y()], [end.x(), end.y()]]}

    def _edit_click(self, view_pos) -> None:
        scene_pt = self.mapToScene(view_pos.toPoint())
        if self._edit_mode == "point":
            self.annotationDrawn.emit(
                {"type": "Point",
                 "coordinates": [float(scene_pt.x()), float(scene_pt.y())]})
        elif self._edit_mode == "polygon":
            self._draft.append(scene_pt)
            self._draft_item.set_points(self._draft, scene_pt)
        elif self._edit_mode == "wand":
            self._wand_at(scene_pt)

    def _wand_at(self, scene_pt: QPointF) -> None:
        """Trace a colour-similar region around the click and emit a polygon."""
        source = self.slide_source
        if source is None:
            return
        from .i18n import tr
        from .wand import wand_polygon

        level = int(getattr(self.slide_item, "_level", 0) or 0)
        level = max(0, min(level, source.level_count - 1))
        ds = float(source.level_downsamples[level])
        patch = 160
        half = patch / 2.0
        x0 = scene_pt.x() - half * ds
        y0 = scene_pt.y() - half * ds
        try:
            arr = source.read_region((x0, y0), level, (patch, patch), -1, 0)
        except Exception:
            arr = None
        ring = None
        if arr is not None and getattr(arr, "size", 0):
            ring = wand_polygon(arr, (patch // 2, patch // 2), tolerance=34.0)
        if not ring:
            win = self.window()
            sb = win.statusBar() if hasattr(win, "statusBar") else None
            if sb is not None:
                sb.showMessage(tr("Wand: no tissue region found at click"), 4000)
            return
        scene_ring = [[x0 + x * ds, y0 + y * ds] for x, y in ring]
        self.annotationDrawn.emit(
            {"type": "Polygon", "coordinates": [scene_ring]})

    def edit_finish_polygon(self) -> None:
        if self._edit_mode == "polygon" and len(self._draft) >= 3:
            ring = [[float(p.x()), float(p.y())] for p in self._draft]
            ring.append(list(ring[0]))
            self.annotationDrawn.emit(
                {"type": "Polygon", "coordinates": [ring]})
        self._draft = []
        self._draft_item.set_points([])

    def edit_cancel_draft(self) -> bool:
        """Drop the in-progress draft. Returns True if there was one."""
        if self._draft:
            self._draft = []
            self._draft_item.set_points([])
            return True
        return False

    def edit_pop_vertex(self) -> None:
        if self._draft:
            self._draft.pop()
            self._draft_item.set_points(self._draft)

    def select_annotation_at(self, view_pos) -> object:
        """Click-selection: highlight the object and return it (None clears).

        Overview group markers are checked first: while objects are specks
        they are drawn inside one marker, so a click on that marker selects
        the group and opens its inspector instead of an invisible tiny dot.
        """
        if self._edit_mode == "off" and self._annotations.isVisible():
            group = self._group_at_view(view_pos)
            if group is not None:
                self._annotations.set_selected(None)
                self._annotations.set_selected_group(group)
                self.viewport().update()
                # order matters: clear the object card first, then show the
                # group card (both are handled by the same floating frame)
                self.annotationSelected.emit(None)
                self.groupSelected.emit(group)
                return None
        obj = self.describe_annotation_at(view_pos)
        self._annotations.set_selected_group(None)
        self._annotations.set_selected(obj.id if obj is not None else None)
        self.viewport().update()
        self.annotationSelected.emit(obj)
        return obj

    def _group_at_view(self, view_pos):
        """Overview group marker under a viewport position (or None)."""
        if not self._annotations.object_count():
            return None
        pt = view_pos if isinstance(view_pos, QPointF) else QPointF(view_pos)
        scene_pt = self.mapToScene(pt.toPoint())
        scale = max(self.transform().m11(), 1e-9)
        group = self._annotations.region_at(scene_pt, scale)
        if group is not None:
            return group
        return self._annotations.group_at(scene_pt, 7.0 / scale, scale)

    def selected_annotation(self):
        entry = self._annotations.selected_entry()
        return entry.obj if entry is not None else None

    def selected_annotation_scene_pos(self) -> QPointF | None:
        group = self._annotations.selected_group()
        if group is not None:
            return QPointF(group.cx, group.cy)
        entry = self._annotations.selected_entry()
        if entry is None:
            return None
        return QPointF(entry.cx, entry.cy)

    def zoom_to_annotation(self, obj_id, target_px: float = 28.0) -> bool:
        """Animate the view until one annotation is plainly readable.

        Used by the group inspector: a member speck becomes a real object at
        the centre of the viewport.  Only ever zooms in (never yanks the user
        back out), and points get a fixed 100% because their marker is
        screen-constant.
        """
        entry = self._annotations.entry_for(obj_id)
        if entry is None:
            return False
        if not self._ready:
            return False
        current = max(self.transform().m11(), 1e-9)
        extent = max(entry.rect.width(), entry.rect.height())
        if extent <= 1e-9:
            target = max(current, 1.0)
        else:
            target = min(MAX_ZOOM, max(current, target_px / extent))
        if abs(target - current) < 1e-9:
            self.centerOn(entry.cx, entry.cy)
            self._schedule_load()
            return True
        self._zoom_anchor = QPointF(self.viewport().rect().center())
        self.centerOn(entry.cx, entry.cy)
        self._animated_jump(target)
        self._schedule_load()
        return True

    def set_annotations(self, store) -> None:
        """Display an AnnotationStore over the slide (or None to clear)."""
        self._annotation_store = store
        self._annotations.set_store(store)

    def annotation_points(self) -> list[tuple[str, QPointF]]:
        """(object id, centroid) pairs in scene coordinates, for navigation."""
        from .annotations import geometry_centroid

        store = getattr(self, "_annotation_store", None)
        if store is None:
            return []
        pts: list[tuple[str, QPointF]] = []
        for obj in store.objects:
            c = geometry_centroid(obj.geometry)
            if c is not None:
                pts.append((obj.id, QPointF(c[0], c[1])))
        return pts

    def center_on_annotation(self, index: int) -> None:
        pts = self.annotation_points()
        if not pts:
            return
        self.centerOn(pts[index % len(pts)][1])
        self._schedule_load()

    def set_annotations_visible(self, visible: bool) -> None:
        self._annotations.setVisible(visible)
        self.viewport().update()

    def set_overview_mode(self, mode: str) -> None:
        """Overview presentation: ``vectors``, ``map`` or ``map+vectors``."""
        had_group = self._annotations.selected_group() is not None
        self._annotations.set_overview_mode(mode)
        if had_group and self._annotations.selected_group() is None:
            # the layer dropped the map-only selection; close its inspector
            self.groupSelected.emit(None)
        self.viewport().update()

    @property
    def annotations_visible(self) -> bool:
        return self._annotations.isVisible()

    def set_annotation_color_key(self, name: str | None) -> None:
        self._annotations.set_color_key(name)

    def annotation_color_tracks(self) -> list[str]:
        return self._annotations.color_tracks()

    def annotation_color_key(self) -> str | None:
        return self._annotations.color_key

    @property
    def placeholder_color(self) -> QColor:
        return self._placeholder_color

    @property
    def current_level(self) -> int:
        return self._item.current_level

    @property
    def channel_mode(self) -> int:
        return self._item.channel_mode

    @property
    def interacting(self) -> bool:
        return self._interacting

    @property
    def zoom_timer_active(self) -> bool:
        return self._zoom_timer.isActive()

    @property
    def is_ready(self) -> bool:
        """Every tile the current view needs is decoded."""
        return self._ready

    @property
    def profile(self) -> PerfProfile:
        return self._profile

    def zoom_percent(self) -> float:
        """Level-0 slide pixels per screen pixel, in percent."""
        return self.transform().m11() * 100.0

    def render_stats(self) -> str:
        """Short cache/pool summary for the status bar."""
        inflight = self._loader.inflight_count() if self._loader is not None else 0
        return f"{len(self._cache)} tiles · {inflight} in flight · {self._profile.name}"

    # -- slide management --------------------------------------------------

    def _pump_events(self) -> None:
        """Let the startup splash/timers run during synchronous warmup.

        Only while the view is hidden: during startup the main window is not
        shown yet and the splash owns the screen.  Pumping while a visible
        view is being mutated would let paint/timers observe half-built
        annotation state (and breaks synchronous tests).
        """
        if self.isVisible():
            return
        app = QGuiApplication.instance()
        if app is not None:
            app.processEvents()

    def set_source(self, source: SlideSource) -> None:
        self.close_source()
        self._generation += 1
        try:
            source._pump = self._pump_events
        except Exception:
            pass
        # One-time probe inside the (hidden) warmup: derives thread count,
        # cache budgets, prefetch aggressiveness and gate strictness from
        # this machine and THIS slide's codec speed.
        self._profile = probe(source, pump=self._pump_events)
        self._cache.set_budget(self._profile.pixmap_budget)
        self._loader = TileLoader(
            source,
            parent=self,
            decode_cache=DecodedTileCache(self._profile.decode_budget),
            max_threads=self._profile.worker_threads,
        )
        self._loader.tile_ready.connect(self._on_tile_ready)
        self._item.set_source(source)
        self._scene.setSceneRect(self._item.boundingRect())
        self._gate_display()
        self.zoom_to_fit()
        self.stateChanged.emit()
        self._load_visible()  # first batch goes out immediately
        self._warmup_timer.start()

    def close_source(self) -> None:
        self._cancel_zoom_animation()
        self._kinetic_stop()
        self._generation += 1
        self._load_timer.stop()
        self._apply_timer.stop()
        self._gesture_timer.stop()
        self._warmup_timer.stop()
        self._pending.clear()
        self._wanted.clear()
        self._failed_keys.clear()
        self._tile_errors_reported = False
        if self._loader is not None:
            try:
                self._loader.tile_ready.disconnect(self._on_tile_ready)
            except (RuntimeError, TypeError):
                pass
            self._loader.shutdown(wait_ms=1000)
            self._loader.deleteLater()
            self._loader = None
        self._cache.clear()
        self._item.clear_source()
        self._annotations.clear()
        self._annotation_store = None
        self.annotationSelected.emit(None)
        self._item.setVisible(True)
        self._ready = False
        self._scene.setSceneRect(QRectF())

    def set_channel_mode(self, mode: int) -> None:
        if mode == self._item.channel_mode:
            return
        # Invalidate in-flight results for the old channel and drop decoded
        # pixmaps: channel switching must not accumulate QPixmap memory.
        # The worker-side decode cache is keyed by channel mode, so its
        # entries stay valid and bounded by their own LRU budget.
        self._generation += 1
        self._pending.clear()
        self._failed_keys.clear()
        self._tile_errors_reported = False
        self._cache.clear()
        self._item.set_channel_mode(mode)
        self._gate_display()
        self.stateChanged.emit()
        self._load_visible()
        self._warmup_timer.start()

    def _gate_display(self) -> None:
        """Hide the slide and block zoom until the view is fully decoded."""
        self._ready = False
        self._item.setVisible(False)
        self.readyChanged.emit(False)

    def _check_ready(self) -> None:
        if self._ready or self._item.source is None:
            return
        width, height = self.viewport().width(), self.viewport().height()
        if not self._fit_locked and width >= 10 and height >= 10:
            # the warmup fit may have run against a pre-layout viewport and
            # no resize follows when a slide is opened before the window is
            # laid out: fit again for the size the view really has.  The
            # automatic fit is then DONE — a scrollbar appearing during the
            # user's first zoom must not re-fit on top of it.  While the
            # window is still hidden (startup splash), leave the fit marked
            # pending so the first real resize/show refits immediately.
            if self._warmup_fit_size != (width, height):
                self._apply_fit_direct()
            if self.isVisible():
                self._initial_fit_done = True
        missing = self._visible_missing_keys()
        failed_missing = 0
        if missing:
            if not missing.issubset(self._failed_keys):
                return
            # Every remaining tile failed to decode.  Keeping the slide
            # hidden forever (and zoom locked) is worse than showing the
            # placeholders and telling the user what happened.
            if not self._tile_errors_reported:
                self._tile_errors_reported = True
                failed_missing = len(missing)
        self._ready = True
        self._warmup_timer.stop()
        self._item.setVisible(True)
        self.readyChanged.emit(True)
        if failed_missing:
            # After readyChanged so its "loading" status handler cannot erase
            # the warning message.
            self.tileErrors.emit(failed_missing)
        self.stateChanged.emit()
        self.viewport().update()

    @property
    def failed_tile_count(self) -> int:
        return len(self._failed_keys)

    # -- zoom --------------------------------------------------------------

    def zoom_by(self, factor: float) -> None:
        """Immediate zoom step (menus, keyboard)."""
        self._set_zoom(self.transform().m11() * factor)

    def zoom_in(self) -> None:
        """Animated, tile-gated zoom step (keyboard/menu)."""
        self._start_zoom_animation(ZOOM_STEP)

    def zoom_out(self) -> None:
        self._start_zoom_animation(1.0 / ZOOM_STEP)

    def keep_current_view(self) -> None:
        """Pin the current transform: no automatic first-fit after warmup.

        Used right after a saved view (zoom + center) is restored — the
        warmup -> ready transition otherwise re-fits at the first real
        resize and throws the restored zoom away.
        """
        self._fit_locked = True
        self._initial_fit_done = True

    def _apply_fit_direct(self) -> None:
        """Fit the whole slide immediately, without the zoom animation."""
        source = self._item.source
        if source is None:
            return
        w, h = source.dimensions
        viewport = self.viewport().rect()
        if w <= 0 or h <= 0 or viewport.width() < 10 or viewport.height() < 10:
            return
        scale = min(viewport.width() / w, viewport.height() / h) * 0.98
        self._cancel_zoom_animation()
        self.resetTransform()
        self._apply_scale(scale)
        self.centerOn(w / 2.0, h / 2.0)
        self._warmup_fit_size = (self.viewport().width(), self.viewport().height())
        self.stateChanged.emit()
        self._schedule_load()

    def zoom_to_fit(self) -> None:
        if self._ready:
            # only post-warmup fits count: the warmup fit may run against a
            # pre-layout viewport and must not block the first real refit
            self._initial_fit_done = True
            self._fit_locked = True
        source = self._item.source
        if source is None:
            return
        if not self._ready:
            # warmup positioning while the item is hidden: apply directly
            self._apply_fit_direct()
            return
        w, h = source.dimensions
        viewport = self.viewport().rect()
        if w <= 0 or h <= 0 or viewport.width() < 10 or viewport.height() < 10:
            return
        scale = min(viewport.width() / w, viewport.height() / h) * 0.98
        # center first and anchor at the viewport center: every state the
        # gate verifies during the jump already includes the centering
        self._zoom_anchor = QPointF(self.viewport().rect().center())
        self.centerOn(w / 2.0, h / 2.0)
        self._animated_jump(scale)

    def zoom_actual(self) -> None:
        """100%: one level-0 slide pixel per screen pixel."""
        source = self._item.source
        if source is None:
            return
        w, h = source.dimensions
        if not self._ready:
            self._cancel_zoom_animation()
            self.resetTransform()
            self._apply_scale(1.0)
            self.centerOn(w / 2.0, h / 2.0)
            self._fit_locked = True  # an explicit zoom wins over the refit
            self.stateChanged.emit()
            self._schedule_load()
            return
        self._zoom_anchor = QPointF(self.viewport().rect().center())
        self.centerOn(w / 2.0, h / 2.0)
        self._animated_jump(1.0)

    def _animated_jump(self, target_scale: float) -> None:
        # factor relative to the same base _start_zoom_animation uses
        # (the pending target while an animation runs)
        base = self._zoom_to if self._zoom_timer.isActive() else self.transform().m11()
        if base <= 0:
            return
        self._start_zoom_animation(target_scale / base)

    def _set_zoom(self, scale: float) -> None:
        if not self._ready:
            return
        self._initial_fit_done = True
        self._fit_locked = True
        scale = min(max(scale, MIN_ZOOM), MAX_ZOOM)
        current = self.transform().m11()
        if current <= 0 or abs(scale - current) < 1e-12:
            return
        self._cancel_zoom_animation()
        self._begin_interaction()
        # Zoom around the viewport centre: plain QGraphicsView.scale() with
        # NoAnchor drifts towards the scene origin, so the slider used to
        # "zoom into the top-left corner".
        self._apply_scale_anchored(
            scale / current, QPointF(self.viewport().rect().center()))
        self.stateChanged.emit()
        self._schedule_load()

    def _apply_scale(self, ratio: float) -> None:
        if ratio > 0:
            self.scale(ratio, ratio)
            self.viewChanged.emit()

    def _apply_scale_anchored(self, ratio: float, anchor: QPointF) -> None:
        """Scale keeping the scene point under ``anchor`` (viewport coords)
        fixed — fully synchronous, unlike AnchorUnderMouse whose scrollbar
        math settles after the event loop resumes."""
        scene_pt = self.mapToScene(anchor.toPoint())
        self._apply_scale(ratio)
        self.viewChanged.emit()
        now = self.mapFromScene(scene_pt)
        dx = int(now.x() - anchor.x())
        dy = int(now.y() - anchor.y())
        if dx:
            h = self.horizontalScrollBar()
            h.setValue(h.value() + dx)
        if dy:
            v = self.verticalScrollBar()
            v.setValue(v.value() + dy)

    def _start_zoom_animation(self, factor: float, anchor: QPointF | None = None) -> None:
        if not self._ready:
            return  # zoom input is ignored until the view is fully decoded
        if anchor is not None:
            self._zoom_anchor = anchor
        elif not self._zoom_timer.isActive() or self._zoom_anchor is None:
            self._zoom_anchor = QPointF(self.viewport().rect().center())
        # Retarget from the pending target: wheel notches that arrive
        # faster than ticks accumulate into the running segment.  (The
        # clock pause below keeps the eased progress frozen while the
        # gate holds, so accumulation never applies in one frame.)
        current = self._zoom_to if self._zoom_timer.isActive() else self.transform().m11()
        target = min(max(current * factor, MIN_ZOOM), MAX_ZOOM)
        if abs(target - current) < 1e-12:
            return
        self._zoom_from = current
        self._zoom_to = target
        # Back-date by one frame so the synchronously applied first tick
        # already shows a visible step.
        self._zoom_t0 = time.perf_counter() - 0.016
        if not self._zoom_timer.isActive():
            self._zoom_gated = False
            self._zoom_gate_retries = 0
        # (retarget while running: the fresh _zoom_t0 above starts a new
        # eased segment from the pending target, so accumulated wheel
        # notches never apply in one frame)
        self._begin_interaction()
        if not self._zoom_timer.isActive():
            self._zoom_tick()
        if self._zoom_timer.isActive():
            # The animation is running: its destination is known — start
            # loading the destination's tiles NOW, so the gate finds them
            # ready by the time the eased steps arrive (strong PCs never
            # wait; weak ones wait less).
            self._submit_goal_prefetch(self._zoom_to)

    def _submit_goal_prefetch(self, target_scale: float) -> None:
        """Request the visible tiles of the zoom DESTINATION, computed
        analytically from the anchor — the view itself never moves."""
        if not self._profile.goal_prefetch or not self._ready:
            return
        item = self._item
        source = item.source
        loader = self._loader
        if source is None or loader is None:
            return
        anchor_vp = self._zoom_anchor
        if anchor_vp is None:
            anchor_vp = QPointF(self.viewport().rect().center())
        anchor_scene = self.mapToScene(anchor_vp.toPoint())
        vw = float(self.viewport().width())
        vh = float(self.viewport().height())
        if vw < 10 or vh < 10 or target_scale <= 0:
            return
        # the viewport center maps to the scene point that keeps the anchor fixed
        cx = anchor_scene.x() + (vw / 2.0 - anchor_vp.x()) / target_scale
        cy = anchor_scene.y() + (vh / 2.0 - anchor_vp.y()) / target_scale
        exposed = QRectF(
            cx - vw / (2.0 * target_scale),
            cy - vh / (2.0 * target_scale),
            vw / target_scale,
            vh / target_scale,
        ).intersected(item.boundingRect())
        if exposed.isEmpty():
            return
        level = item.clamp_level(item.level_for_scale(target_scale), exposed)
        reduction = item._reduction(level, scale=target_scale)
        mode = item.channel_mode
        epoch = self._epoch
        submitted = 0
        for tx, ty in item._tiles_for_rect(level, exposed):
            key: TileKey = (level, tx, ty, mode, reduction)
            if self._cache.peek(key) is not None or loader.is_inflight(key):
                continue
            self._wanted.add(key)
            d = source.level_downsamples[level]
            loader.request(
                self._generation, epoch, key,
                (tx * TILE_SIZE * d, ty * TILE_SIZE * d),
                level, (TILE_SIZE >> reduction, TILE_SIZE >> reduction),
                mode, PRIORITY_SPECULATIVE, reduction,
            )
            submitted += 1
            if submitted >= 192:
                break

    def _zoom_tick(self) -> None:
        start = time.perf_counter()
        elapsed = start - self._zoom_t0
        t = min(1.0, elapsed / (ZOOM_ANIM_MS / 1000.0))
        target = self._zoom_from + (self._zoom_to - self._zoom_from) * _ease_out_cubic(t)
        current = self.transform().m11()
        strict = self._profile.gate_mode == "strict"
        if not strict and current > 0 and abs(target - current) > 1e-12:
            # Efficiency profile: placeholders are acceptable, fluidity wins.
            self._apply_scale_anchored(target / current, self._zoom_anchor)
        elif strict and current > 0 and abs(target - current) > 1e-12:
            # Transactional step: apply, verify the NEW state is fully
            # decoded, roll back before returning to the event loop if it
            # is not.  An under-decoded scale is never left applied, so no
            # paint can ever show a partially-loaded frame.
            saved_transform = self.transform()
            saved_h = self.horizontalScrollBar().value()
            saved_v = self.verticalScrollBar().value()
            self._apply_scale_anchored(target / current, self._zoom_anchor)
            if not self._visible_tiles_ready():
                # Request the ATTEMPTED state's tiles while its transform
                # is still applied — asking after the rollback would
                # re-request the old (already-cached) state instead.
                self._load_visible()
                self.setTransform(saved_transform)
                self.horizontalScrollBar().setValue(saved_h)
                self.verticalScrollBar().setValue(saved_v)
                if not self._handle_zoom_blocked():
                    # Pause the animation clock for the time this tick
                    # waited: while the gate holds, the eased progress must
                    # not run ahead — otherwise the first tick after the
                    # unblock would apply the whole remaining path (up to
                    # the accumulated target) in a single frame.
                    self._zoom_t0 += time.perf_counter() - start
                    self._begin_interaction()
                    if not self._zoom_timer.isActive():
                        self._zoom_timer.start()
                    return
                # gating gave up (no pool progress): proceed anyway
                self._apply_scale_anchored(target / current, self._zoom_anchor)
            self._zoom_gated = False
            self._zoom_gate_retries = 0
        self._begin_interaction()
        if t >= 1.0:
            self._zoom_timer.stop()
            # the annotation tiles froze on their old band while the
            # animation ran: repaint so the settled view rasterizes the
            # new band once
            self.viewport().update()
            self.stateChanged.emit()
            self._load_visible()  # first batch the instant the zoom lands
            self._schedule_load()
        elif not self._zoom_timer.isActive():
            self._zoom_timer.start()

    def _handle_zoom_blocked(self) -> bool:
        """Bookkeeping while a zoom step waits for tiles.  Returns True when
        gating should give up (nothing in flight — a read may be failing).
        The attempted state's requests already went out before the rollback."""
        if not self._zoom_gated:
            self._zoom_gated = True
            self._zoom_gate_retries = 0
            return False
        if self._loader is not None and self._loader.inflight_count() == 0 and not self.has_pending():
            self._zoom_gate_retries += 1
            if self._zoom_gate_retries > 40:
                return True
            self._load_visible()
        return False

    def _visible_missing_keys(self) -> set:
        """Tile keys the current view needs but does not have yet.

        Ring/parent placeholders are deliberately not required.
        """
        item = self._item
        source = item.source
        loader = self._loader
        if source is None or loader is None:
            return set()
        exposed = item.visible_rect()
        if exposed.isEmpty():
            return set()
        level = item.clamp_level(item.select_level(), exposed)
        mode = item.channel_mode
        reduction = item._reduction(level)
        missing = set()
        for tx, ty in item._tiles_for_rect(level, exposed):
            key: TileKey = (level, tx, ty, mode, reduction)
            if self._cache.peek(key) is not None:
                continue
            if loader.peek_decoded(key) is not None:
                continue
            missing.add(key)
        return missing

    def _visible_tiles_ready(self) -> bool:
        missing = self._visible_missing_keys()
        if not missing:
            return True
        # Tiles that failed to decode will never arrive: waiting for them
        # froze wheel zoom forever on slides with an unreadable codec/tile.
        return missing.issubset(self._failed_keys)

    def _cancel_zoom_animation(self) -> None:
        self._zoom_timer.stop()
        self._zoom_gated = False
        self._zoom_anchor = None

    # -- interaction quality -------------------------------------------------

    def _begin_interaction(self) -> None:
        self._interacting = True
        self._crisp_timer.start()
        if self._gesture_timer.interval() != self._profile.drip_ms:
            self._gesture_timer.setInterval(self._profile.drip_ms)
        if not self._gesture_timer.isActive():
            self._gesture_timer.start()

    def _go_crisp(self) -> None:
        if not self._interacting:
            return
        self._interacting = False
        self._gesture_timer.stop()
        self.viewport().update()

    # -- loading -----------------------------------------------------------

    def _schedule_load(self) -> None:
        self._load_timer.start()

    def flush_pending_loads(self) -> None:
        """Skip the debounce and request visible tiles now (tests)."""
        self._load_timer.stop()
        self._load_visible()

    def _load_visible(self) -> None:
        loader = self._loader
        if loader is None or self._item.source is None:
            return
        exposed = self._item.visible_rect()
        if exposed.isEmpty():
            return
        self._epoch += 1
        epoch = self._epoch
        idle = not self._interacting
        wanted = self._item.wanted_keys(exposed, idle)
        if self._zoom_gated:
            # While a zoom step waits, the view shows the rolled-back state
            # but the pool serves the ATTEMPTED one — keep the union so
            # in-flight results are never culled as stale between the two.
            self._wanted |= wanted
        else:
            self._wanted = wanted
        mode = self._item.channel_mode
        for key, location, level, size, priority, reduction in self._item.build_requests(exposed, idle):
            loader.request(
                self._generation, epoch, key, location, level, size,
                mode, priority, reduction,
            )

    def _on_tile_ready(self, generation: int, epoch: int, key: Hashable, arr) -> None:
        if generation != self._generation:
            return
        if arr is None:
            self._failed_keys.add(key)
            # The warmup timer notices that every remaining tile failed and
            # unblocks the gate with placeholders instead of hiding the slide
            # forever.  Do not record a pending pixmap for a failed read.
            return
        self._failed_keys.discard(key)
        if epoch != self._epoch and key not in self._wanted:
            return  # stale result from an abandoned view state
        self._pending[key] = arr
        if not self._apply_timer.isActive():
            self._apply_timer.start()

    def apply_pending(self) -> None:
        """Convert every tile that arrived this event-loop turn in one go,
        then trigger a single repaint."""
        self._apply_timer.stop()
        if not self._pending:
            return
        pending, self._pending = self._pending, {}
        cache = self._cache
        for key, arr in pending.items():
            cache.put(key, self.pixmap_from_array(arr))
        self._check_ready()
        self._item.update(self._item.boundingRect())

    def has_pending(self) -> bool:
        return bool(self._pending)

    def pixmap_from_array(self, arr: np.ndarray) -> QPixmap:
        lut = self._bc_lut
        if lut is not None and arr.dtype == np.uint8:
            rgb = arr[..., :3]
            arr = arr.copy()
            arr[..., 0] = lut[rgb[..., 0]]
            arr[..., 1] = lut[rgb[..., 1]]
            arr[..., 2] = lut[rgb[..., 2]]
        arr = np.ascontiguousarray(arr)
        h, w = arr.shape[:2]
        image = QImage(arr.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
        return QPixmap.fromImage(image)

    # -- brightness / contrast / gamma -------------------------------------
    # The LUT is applied at pixmap conversion; the decoded-tile cache keeps
    # raw arrays, so a B&C change only re-converts the visible tiles (no
    # re-decode) and the pixmap cache is simply cleared.

    def set_brightness_contrast(self, brightness: float = 0.0,
                                contrast: float = 0.0,
                                gamma: float = 1.0) -> None:
        """Set display B&C/gamma; values 0/0/1 reset to the identity LUT."""
        if abs(brightness) < 1e-6 and abs(contrast) < 1e-6 and abs(gamma - 1.0) < 1e-6:
            if self._bc_lut is None:
                return
            self._bc_lut = None
        else:
            x = np.arange(256, dtype=np.float64) / 255.0
            x = x + 0.5 * float(brightness)
            x = (x - 0.5) * (1.0 + 0.9 * float(contrast)) + 0.5
            x = np.clip(x, 0.0, 1.0) ** (1.0 / max(float(gamma), 1e-3))
            self._bc_lut = (x * 255.0 + 0.5).astype(np.uint8)
        self._cache.clear()
        self.viewport().update()

    @property
    def brightness_contrast(self) -> tuple[float, float, float]:
        return self._bc

    def set_bc_values(self, brightness: float, contrast: float, gamma: float) -> None:
        self._bc = (float(brightness), float(contrast), float(gamma))
        self.set_brightness_contrast(brightness, contrast, gamma)

    # -- events ------------------------------------------------------------

    def wheelEvent(self, event) -> None:
        self._kinetic_stop()
        delta = event.angleDelta().y() if event.angleDelta() else 0
        if delta:
            factor = ZOOM_STEP if delta > 0 else 1.0 / ZOOM_STEP
        else:
            # Precision touchpads / high-resolution wheels on some Windows
            # drivers report pixelDelta() with angleDelta() == 0.  Treat
            # ~120 px of scroll as one notch (continuous, so gestures feel
            # smooth) instead of silently dropping the event.
            pixel = event.pixelDelta().y() if event.pixelDelta() else 0
            if not pixel:
                return
            factor = ZOOM_STEP ** (pixel / 120.0)
            if abs(factor - 1.0) < 1e-9:
                return
        self._start_zoom_animation(factor, anchor=event.position())
        event.accept()

    def eventFilter(self, obj, event) -> bool:
        # ScrollHandDrag presses/moves: nearest-neighbour until the drag ends;
        # hover identifies the object under the cursor; a short left
        # press-release without movement is a CLICK -> select the object.
        if obj is self.viewport():
            etype = event.type()
            if etype == event.Type.Wheel:
                # QOpenGLWidget viewports (used in the frozen build on real
                # displays) do not always forward wheel events through
                # QAbstractScrollArea on every Windows driver; handle them
                # here explicitly so wheel zoom never depends on that path.
                self.wheelEvent(event)
                return True
            if etype == event.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._kinetic_stop()
                    self._press_pos = event.position()
                    self._press_moved = False
                    self._drag_samples = [
                        (time.monotonic(), event.position().x(), event.position().y())]
                    if (self._edit_mode == "move" and self._move_obj is None):
                        hit = self.describe_annotation_at(event.position())
                        if hit is not None and self._annotations.isVisible():
                            # Move tool: press on an object drags it.  The
                            # press consumes the pan (NoDrag) and selects the
                            # object so its halo follows the translation.
                            self._annotations.set_selected(hit.id)
                            self._annotations.set_selected_group(None)
                            self.annotationSelected.emit(hit)
                            self.setDragMode(QGraphicsView.DragMode.NoDrag)
                            self._move_start = event.position()
                            self._move_obj = hit
                            self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
                            self._begin_interaction()
                            return True
                    if self._edit_mode in self._BAND_MODES:
                        # Rubber-band tools own the drag.  Consume the press:
                        # the view's own event filter (installed before ours)
                        # would otherwise see ScrollHandDrag and start a pan
                        # before our NoDrag lands - the ellipse flashed for a
                        # moment and then the drag panned instead of drawing.
                        self.setDragMode(QGraphicsView.DragMode.NoDrag)
                        self._band_start = event.position()
                        self._begin_interaction()
                        return True
                    self._begin_interaction()
                elif event.button() == Qt.MouseButton.RightButton:
                    self._press_pos = event.position()
                    self._press_moved = False
                elif event.button() == Qt.MouseButton.MiddleButton:
                    # middle-drag pans in every mode (band tools have no
                    # left-drag pan, drawing tools keep it as a bonus)
                    self._mid_pan = event.position()
                    self._begin_interaction()
                    return True
            elif etype == event.Type.MouseMove:
                if event.buttons() & Qt.MouseButton.LeftButton and hasattr(self, "_press_pos"):
                    d = event.position() - self._press_pos
                    if abs(d.x()) + abs(d.y()) > 5:
                        self._press_moved = True
                    self._drag_samples.append(
                        (time.monotonic(), event.position().x(), event.position().y()))
                    cutoff = time.monotonic() - 0.12
                    while len(self._drag_samples) > 2 and self._drag_samples[0][0] < cutoff:
                        self._drag_samples.pop(0)
                    if self._band_start is not None:
                        a = self.mapToScene(self._band_start.toPoint())
                        b = self.mapToScene(event.position().toPoint())
                        geom = self._band_geometry(self._edit_mode, a, b)
                        coords = geom["coordinates"]
                        ring = coords[0] if geom["type"] == "Polygon" else coords
                        pts = [QPointF(float(px), float(py)) for px, py in ring]
                        self._draft_item.set_points(pts, b)
                    if self._move_start is not None and self._move_obj is not None:
                        from .annotations import translate_geometry
                        a = self.mapToScene(self._move_start.toPoint())
                        b = self.mapToScene(event.position().toPoint())
                        geom = translate_geometry(self._move_obj.geometry,
                                                  b.x() - a.x(), b.y() - a.y())
                        coords = geom.get("coordinates") or []
                        ring = coords[0] if geom.get("type") == "Polygon" else coords
                        pts = [QPointF(float(px), float(py)) for px, py in ring]
                        self._draft_item.set_points(pts, b)
                    if self._mid_pan is not None:
                        h = self.horizontalScrollBar()
                        v = self.verticalScrollBar()
                        h.setValue(h.value()
                                   - int(event.position().x() - self._mid_pan.x()))
                        v.setValue(v.value()
                                   - int(event.position().y() - self._mid_pan.y()))
                        self._mid_pan = event.position()
                scene_pt = self.mapToScene(event.position().toPoint())
                self.cursorMoved.emit(scene_pt.x(), scene_pt.y())
                hit = self.describe_annotation_at(event.position())
                self.hoverAnnotation.emit(hit)
                self._annotations.set_hover(hit.id if hit is not None else None)
                if self._edit_mode == "move" and not event.buttons():
                    # "grab" hint over an object, plain pan hand elsewhere
                    self.viewport().setCursor(
                        Qt.CursorShape.SizeAllCursor if hit is not None
                        else Qt.CursorShape.OpenHandCursor)
                if self._edit_mode == "polygon" and self._draft:
                    self._draft_item.set_points(self._draft,
                                                self.mapToScene(event.position().toPoint()))
            elif etype == event.Type.MouseButtonRelease:
                if event.button() == Qt.MouseButton.MiddleButton:
                    self._mid_pan = None
                    self._begin_interaction()
                elif event.button() == Qt.MouseButton.LeftButton and self._move_start is not None:
                    self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
                    if self._edit_mode == "move":
                        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
                    a = self.mapToScene(self._move_start.toPoint())
                    b = self.mapToScene(event.position().toPoint())
                    obj = self._move_obj
                    self._move_start = None
                    self._move_obj = None
                    self._draft_item.set_points([])
                    self._begin_interaction()
                    if abs(b.x() - a.x()) + abs(b.y() - a.y()) > 1e-9:
                        self.annotationMoved.emit(obj, b.x() - a.x(), b.y() - a.y())
                    return True
                elif event.button() == Qt.MouseButton.LeftButton and hasattr(self, "_press_pos"):
                    if self._band_start is not None:
                        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
                        a = self.mapToScene(self._band_start.toPoint())
                        b = self.mapToScene(event.position().toPoint())
                        band = self._band_start
                        self._band_start = None
                        self._draft_item.set_points([])
                        self._begin_interaction()
                        if (abs(event.position().x() - band.x())
                                + abs(event.position().y() - band.y()) > 4):
                            self.annotationDrawn.emit(
                                self._band_geometry(self._edit_mode, a, b))
                        return True  # the consumed press's release
                    elif not self._press_moved:
                        if self._edit_mode != "off":
                            self._edit_click(event.position())
                        else:
                            self.select_annotation_at(event.position())
                    else:
                        self._maybe_start_inertia()
                elif (event.button() == Qt.MouseButton.RightButton
                        and hasattr(self, "_press_pos")):
                    # QuPath habit: right-click selects and offers a menu
                    if not self._press_moved and self._edit_mode == "off":
                        obj = self.select_annotation_at(event.position())
                        if obj is not None:
                            self.annotationContextRequested.emit(
                                obj, event.globalPosition())
                self._begin_interaction()  # restart the crisp countdown
            elif etype == event.Type.MouseButtonDblClick:
                if self._edit_mode == "polygon":
                    self.edit_finish_polygon()
                    event.accept()
            elif etype == event.Type.Leave:
                self.hoverAnnotation.emit(None)
                self._annotations.set_hover(None)
                if self._edit_mode == "move":
                    self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        return super().eventFilter(obj, event)

    # -- kinetic panning -------------------------------------------------------

    #: px/s below which coasting stops (~imperceptible drift)
    _KINETIC_MIN = 25.0
    #: px/s flick floor — a calm release must not coast
    _KINETIC_START = 120.0
    #: px/s flick ceiling (a violent flick must not fly for seconds)
    _KINETIC_MAX = 3500.0
    #: per-tick velocity decay (16 ms ticks ≈ 2.4%/frame, halts in ~1 s)
    _KINETIC_DECAY = 0.94

    def _maybe_start_inertia(self) -> None:
        samples = self._drag_samples
        if len(samples) < 3:
            return
        t0, x0, y0 = samples[0]
        t1, x1, y1 = samples[-1]
        dt = t1 - t0
        if dt <= 1e-4:
            return
        vx, vy = (x1 - x0) / dt, (y1 - y0) / dt  # px per second
        speed = (vx * vx + vy * vy) ** 0.5
        if speed < self._KINETIC_START:
            return
        scale = min(1.0, self._KINETIC_MAX / speed)
        self._kinetic_v = (vx * scale, vy * scale)
        self._kinetic_timer.start()

    def _kinetic_stop(self) -> None:
        self._kinetic_timer.stop()
        self._kinetic_v = (0.0, 0.0)

    def _kinetic_tick(self) -> None:
        vx, vy = self._kinetic_v
        h = self.horizontalScrollBar()
        v = self.verticalScrollBar()
        dt_s = self._kinetic_timer.interval() / 1000.0
        # dragging right moves content right => scrollbars decrease
        h.setValue(h.value() - int(round(vx * dt_s)))
        v.setValue(v.value() - int(round(vy * dt_s)))
        vx *= self._KINETIC_DECAY
        vy *= self._KINETIC_DECAY
        self._kinetic_v = (vx, vy)
        if max(abs(vx), abs(vy)) < self._KINETIC_MIN:
            self._kinetic_stop()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        # pan velocity (EMA, viewport px per scroll event) drives the
        # lookahead prefetch in build_requests
        self._pan_velocity[0] = 0.8 * self._pan_velocity[0] + 0.2 * dx
        self._pan_velocity[1] = 0.8 * self._pan_velocity[1] + 0.2 * dy
        self._begin_interaction()
        self._schedule_load()
        self.viewChanged.emit()

    def _fit_if_needed(self) -> None:
        """Apply the first fit once the view really has its on-screen size.

        A slide opened before the main window is shown (startup splash path)
        used to fit against the hidden viewport (~0.1%), mark the fit as done
        and stay microscopic after the window appeared.
        """
        if not self.isVisible():
            return
        width, height = self.viewport().width(), self.viewport().height()
        if not (self._ready and not self._fit_locked
                and width > 200 and height > 200):
            return
        pw, ph = self._warmup_fit_size
        if not self._initial_fit_done or pw < 200 or ph < 200:
            self._initial_fit_done = True
            self._apply_fit_direct()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_if_needed()
        self._schedule_load()
        self.viewChanged.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit_if_needed()
        if self._gl_kicked:
            return
        self._gl_kicked = True
        # A QOpenGLWidget viewport created before the top-level window exists
        # is never composited: Qt's first paint goes into a GL surface that
        # was never set up, so the slide area stays blank (image and
        # annotations alike) until the window is hidden and shown again.
        # Re-showing the viewport once the window is on screen wires the
        # surface up; no context exists yet, so nothing is torn down.
        QTimer.singleShot(0, self._kick_gl_viewport)

    def _kick_gl_viewport(self) -> None:
        vp = self._gl_viewport
        if vp is None or vp.isValid() or not vp.isVisible():
            return
        vp.hide()
        vp.show()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Delete:
            if self._annotations.selected_entry() is not None:
                self.annotationDeleteRequested.emit()
                return
        if key == Qt.Key.Key_Escape:
            self._move_start = None
            self._move_obj = None
            self._draft_item.set_points([])
            if self.edit_cancel_draft():
                return
            if self._edit_mode != "off":
                self.set_edit_mode("off")
                return
            self._kinetic_stop()
            self._annotations.set_selected(None)
            self._annotations.set_selected_group(None)
            self.annotationSelected.emit(None)
            self.viewport().update()
            return
        if self._edit_mode == "polygon":
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.edit_finish_polygon()
                return
            if key == Qt.Key.Key_Backspace:
                self.edit_pop_vertex()
                return
        if (self._edit_mode == "move"
                and key in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                            Qt.Key.Key_Up, Qt.Key.Key_Down)):
            # precise placement: arrows nudge the selected object by screen
            # pixels (Shift: 10 px) instead of panning the view
            obj = self.selected_annotation()
            if obj is not None:
                px = (10.0 if event.modifiers()
                      & Qt.KeyboardModifier.ShiftModifier else 1.0)
                step = px / max(self.transform().m11(), 1e-9)
                dx = -step if key == Qt.Key.Key_Left else (
                    step if key == Qt.Key.Key_Right else 0.0)
                dy = -step if key == Qt.Key.Key_Up else (
                    step if key == Qt.Key.Key_Down else 0.0)
                self.annotationMoved.emit(obj, dx, dy)
                return
        self._kinetic_stop()
        step = 64
        if key in (Qt.Key.Key_Left, Qt.Key.Key_A):
            self._begin_interaction()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - step)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_D):
            self._begin_interaction()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + step)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_W):
            self._begin_interaction()
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - step)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_S):
            self._begin_interaction()
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() + step)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.zoom_out()
        else:
            super().keyPressEvent(event)
