"""Vector overlay of annotation objects on top of the slide tiles.

A separate :class:`QGraphicsItem` keeps annotation painting independent of
the tile pipeline: points are drawn with screen-constant size (radius in
scene units = radius_px / zoom), polygons/regions as filled shapes with
per-set colors.  Coordinates are level-0 slide pixels, i.e. scene units.

Dense documents (10^5+ objects) are spatially bucketed at load time and
culled per frame against the exposed rect, so paint cost scales with the
viewport, not the document.
"""

from __future__ import annotations

import math
import os
import time
from bisect import bisect_left
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PySide6.QtCore import (QObject, QPointF, QRectF, QRunnable, Qt, QThreadPool,
                            QTimer, Signal)
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem

from .annotations import (AnnotationObject, AnnotationStore,
                          SIDECAR_SUFFIX)
from .vectortiles import PAD_PX as VPAD_PX, TILE_PX as VTILE_PX
from .vectortiles import VectorTilePyramid

#: Screen-constant marker radius for point objects.
POINT_RADIUS_PX = 8.0
#: Screen-constant stroke width for outlines.
PEN_WIDTH_PX = 1.6
#: Fill opacity (0-255) for markers and regions.
FILL_ALPHA = 80
#: Margin (scene px) around the geometry union for boundingRect.
_BOUND_MARGIN = 512.0
#: Spatial bucket size (scene px) for dense annotation culling.
_BUCKET = 256.0
#: Documents larger than this get the spatial index.
_BUCKET_THRESHOLD = 512
#: Below this zoom, dense polygons are drawn as centroid points (they are
# sub-pixel anyway — identical look at a fraction of the cost).
_POLY_MIN_SCALE = 0.35
#: Device-px radius from which the overview draws an object's true footprint
#: (fill + outline) instead of a single dot.  One ellipse per object costs
#: ~14 us, which is why the overview rasterizes only the tiles that are on
#: screen; raising this number would turn real 2-3 px rings into dots.
_LOD_FOOTPRINT_PX = 2.0
#: Overview presentation, persisted as ``ui/overview_mode``:
#:   "vectors"     - the annotations themselves, no synthetic map (default);
#:   "map"         - only the synthetic faction map;
#:   "map+vectors" - the map plus the annotation dots/outlines on top.
_OVERVIEW_MODES = ("vectors", "map", "map+vectors")
_OVERVIEW_MODE_DEFAULT = "vectors"
#: Overview grouping ("map clustering"): an object whose bbox half-extent is
#: below this many device px is a speck at the current zoom band.  Same-color
#: specks inside one grid cell merge into one clickable group marker; the
#: cell is picked so it is ~_GROUP_CELL_PX wide on screen.  Groups are a
#: display-only construct — membership is recomputed from the buckets on
#: demand, so nothing is added to the annotation store.
_GROUP_EPS_PX = 2.0
_GROUP_MIN_COUNT = 4
_GROUP_CELL_PX = 96.0
_GROUP_MARKER_MIN_PX = 3.0
_GROUP_MARKER_MAX_PX = 11.0
#: A lone speck is still drawn as a dot (not merged): make it a bit larger
#: so a single small annotation cannot vanish among dense neighbours.
_GROUP_DOT_PX = 4.0
#: Overview factions ("class map"): below this zoom, specks of one
#: (set, color) are no longer separate dots/circles — they are binned into
#: a categorical territory grid (each cell belongs to the dominant class,
#: colours never stack into mud).  The map is drawn as THIN FACTION
#: BORDERS: a line wherever two classes meet (and where an annotated
#: territory ends).  There is no fill at all, so at a distance the tissue
#: itself stays the main image and the borders only divide it into
#: readable factions.
_REGION_MAX_SCALE = 0.25
_REGION_CELL_PX = 2.0
#: Window (in cells) used to bridge nearby specks into one territory.
_REGION_FILL_CELLS = 4
#: Cells with this many occupied cells in the window join one territory:
#: neighbours are bridged, but a lone speck (or a pair) stays a dot instead
#: of a one-cell hollow artifact.
_REGION_FILL_MIN = 3
#: Faction borders are crisp and one cell wide; this is the line colour.
#: There is no fill at all — a filled zone is what used to hide the tissue.
_REGION_EDGE_ALPHA = 215
#: Click radius (device px) that gathers a selected region's local members.
_REGION_SELECT_PX = 52.0
_REGION_GRID_MAX = 512
_REGION_CACHE_BUDGET = 64 * 1024 * 1024

#: Per-frame polygon budget; beyond this, buckets are decimated (LOD).
_FRAME_POLY_CAP = 4000
#: Vector-tile renderer (the Mapbox pattern): geometry is cut into scene
# tiles, each rendered ONCE per zoom band into a cached bitmap; pans become
# blits at every magnification and only newly visible tiles rasterize.
_VTILE = 1024.0
_VTILE_PAD = 128.0
_VTILE_MAX_PX = 1600
_VTILE_CACHE_BUDGET = 256 * 1024 * 1024
_VTILE_BAND = 2.0  # zoom bands, like the image pyramid levels
_VTILE_POLY_CAP = 8000
#: Rasterization slice for the background band builder (never inside paint).
#: One 1024-px tile is ~10-60 ms, so a slice mostly does one or two tiles;
#: input stays responsive while a cold band fills in over a second or two.
_VTILE_BUILD_BUDGET = 0.045
#: Aligned vector tiles: at detail zooms the vectors use the IMAGE tile grid
#: (``TILE_SIZE * level_downsample`` scene px), so every visible image tile
#: has exactly one vector tile and a miss can never blank a region larger
#: than that image tile.  The raster is capped at this many px per side so a
#: deep zoom does not allocate giant bitmaps; the blit upscales the rest.
_LTILE_MAX_PX = 1024
#: Padding (raster px) around an aligned tile: enough for the pen and for
#: bilinear sampling at the core edge.  It is not scene-scaled because the
#: blit only reads the core; the pad exists solely to keep the boundary row
#: from being clipped away during rasterization.
_LTILE_PAD_PX = 4
_LTILE_CACHE_BUDGET = 128 * 1024 * 1024
#: A level tile covers at most 1024 scene px at the overview threshold and a
#: few dozen objects at fine levels, so a smaller slice than the band builder
#: still finishes all visible tiles almost at once.
_LTILE_BUILD_BUDGET = 0.030
#: Idle pre-render of the overview pyramid ("warm bands").  Vectors are a
#: derived raster cache, exactly like the image pyramid: after the view
#: settles, the same 1024-px tiles are rasterized for every band the wheel
#: can reach, nearest band first.  A later zoom then finds the raster
#: already cached instead of watching a cold band fill in.  The slice is
#: deliberately small: this is background work, never a frame.
_WARM_BUDGET = 0.028
_WARM_PAUSE_MS = 6
_WARM_START_MS = 600
_WARM_IDLE_S = 1.0
_WARM_CACHE_FRACTION = 0.75
_WARM_MAX_BANDS = 10
#: A tile that is not cached at the current band falls back to the same
#: cell at a neighbouring band (the raster is 2x larger/smaller): this is the
#: vector equivalent of the image LOD placeholder, so a band switch never
#: blanks the annotation layer while the new band rasterizes.
_PLACEHOLDER_BANDS = 3


def _tile_band(scale: float) -> int:
    """Zoom-band index for the tile caches.

    Bands are 2x steps in log space (the same cadence as the image
    pyramid) and go NEGATIVE below 1: clamping them at 0 (as an early
    version did) made every zoom out to fit share one band, so tiles
    rasterized at the fit resolution were upscaled up to ~40x — the
    annotations turned into blocks instead of re-rasterizing.
    """
    return int(round(math.log(max(scale, 1e-9)) / math.log(_VTILE_BAND)))


#: Decoded disk tiles kept in RAM: the on-disk pyramid is the source, this is
#: only the blit cache (same role as the image pipeline's TileCache).
_PYRAMID_CACHE_BUDGET = 192 * 1024 * 1024
#: Opaque photo+vector display tiles: base image + vector, one texture.
_COMBINED_CACHE_BUDGET = 192 * 1024 * 1024
_COMBINED_MAX_PENDING_IMAGES = 160
#: Above this many affected tiles an edit falls back to full tile rebuild.
_PATCH_MAX_TILES = 64
_BASE_TILE_CACHE_BUDGET = 64 * 1024 * 1024
#: Bump when the composition rules change (channel/BC handling, blending).
COMBINED_VERSION = 1
#: In-memory re-baked tiles kept until Save before switching to eager disk
#: writes (bulk edits).  ~160 MB at 512² RGBA.
_PYRAMID_MAX_PENDING_IMAGES = 160


class _OverviewSignals(QObject):
    ready = Signal(int, object)  # token, packed overview arrays


def _pack_overview(entries):
    """Flat per-entry render arrays for the minimap (numpy-friendly)."""
    n = len(entries)
    cx = np.fromiter((e.cx for e in entries), dtype=np.float64, count=n)
    cy = np.fromiter((e.cy for e in entries), dtype=np.float64, count=n)
    rgba = np.fromiter((e.rgba for e in entries), dtype=np.uint32, count=n)
    half = np.fromiter((e.half_max for e in entries),
                       dtype=np.float64, count=n)
    is_point = np.fromiter((e.is_point for e in entries),
                           dtype=bool, count=n)
    return (entries, cx, cy, rgba, half, is_point)


class _OverviewBuildTask(QRunnable):
    """Pack the minimap arrays off the GUI thread (stale-while-revalidate)."""

    def __init__(self, token: int, entries, signals: _OverviewSignals) -> None:
        super().__init__()
        self._token = token
        self._entries = entries
        self._signals = signals

    def run(self) -> None:
        try:
            data = _pack_overview(self._entries)
            self._signals.ready.emit(self._token, data)
        except (RuntimeError, ValueError, TypeError):
            pass


class _PyramidSignals(QObject):
    ready = Signal(int, object, object)  # token, (level, tx, ty), QImage|None


class _PyramidLoadTask(QRunnable):
    """Decode one persistent vector PNG off the GUI thread."""

    def __init__(self, token: int, key: tuple, path, signals: _PyramidSignals):
        super().__init__()
        self._token = token
        self._key = key
        self._path = path
        self._signals = signals

    def run(self) -> None:
        img = QImage(str(self._path))
        if img.isNull():
            img = None
        elif img.format() != QImage.Format.Format_ARGB32_Premultiplied:
            # PNG tiles decode as non-premultiplied ARGB32/RGB32; converting
            # once here (off the GUI thread) makes every QPainter blit use
            # the native premultiplied fast path instead of converting per
            # draw on every pan/zoom frame.
            img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        try:
            self._signals.ready.emit(self._token, self._key, img)
        except RuntimeError:
            pass  # the overlay is gone (window closed while decoding)


class _PyramidLoader(QObject):
    """Small worker pool for PNG loads; mirrors the image tile behaviour."""

    tile_ready = Signal(object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        # PNG decode is off the GUI thread; up to 4 workers hide a zoom level
        # switch / cold pan behind the prefetch (was 2, which left visible
        # combined tiles waiting behind speculative neighbours).
        self._pool.setMaxThreadCount(max(2, min(4, os.cpu_count() or 2)))
        self._signals = _PyramidSignals(self)
        self._signals.ready.connect(self._deliver)
        self._token = 0

    def request(self, key: tuple, path) -> None:
        self._pool.start(
            _PyramidLoadTask(self._token, key, path, self._signals))

    def clear(self) -> None:
        self._token += 1

    def _deliver(self, token: int, key: tuple, img) -> None:
        if token == self._token:
            self.tile_ready.emit(key, img)


def _group_marker_px(count: int) -> float:
    """Marker radius on screen from the member count (size is the only cue;
    the count itself is shown in the inspector, not on the map)."""
    return min(_GROUP_MARKER_MAX_PX,
               max(_GROUP_MARKER_MIN_PX,
                   3.0 + 1.5 * math.log2(max(count, 1))))


def _group_cut_scene(scale: float) -> float:
    """Scene-px half-extent below which an object is a speck at ``scale``."""
    return _GROUP_EPS_PX / max(scale, 1e-9)


def _box_sum(counts, radius: int):
    """Sum over a (2r+1)² window, all styles at once (separable cumsum).

    Used to bridge cells that have enough occupied neighbours: two nearby
    cells leave the gap between them with a count of 2, so it joins the zone
    without a dilate/erode pair (which cost four more full-grid passes and
    made a band change hitch).
    """
    out = counts
    for axis in (1, 2):
        pad = [(0, 0)] * counts.ndim
        pad[axis] = (radius, radius)
        padded = np.pad(out, pad, constant_values=0)
        cs = np.cumsum(padded, axis=axis, dtype=np.int32)
        zshape = list(cs.shape)
        zshape[axis] = 1
        cs = np.concatenate(
            [np.zeros(zshape, dtype=np.int32), cs], axis=axis)
        n = out.shape[axis]
        hi = [slice(None)] * cs.ndim
        lo = [slice(None)] * cs.ndim
        hi[axis] = slice(2 * radius + 1, 2 * radius + 1 + n)
        lo[axis] = slice(0, n)
        out = cs[tuple(hi)] - cs[tuple(lo)]
    return out


def _frontier_mask(winner):
    """Cells on a border between two different classes.

    ``winner`` is the categorical grid (-1 = empty).  A cell is a frontier
    when any 4-neighbour has a different class; the mask keeps only the
    class side, so empty glass never gets a line.  The map is drawn from
    this mask: borders, not filled zones, so the tissue stays visible.
    """
    out = np.zeros_like(winner, dtype=bool)
    diff = winner[:, 1:] != winner[:, :-1]
    out[:, 1:] |= diff
    out[:, :-1] |= diff
    diff = winner[1:, :] != winner[:-1, :]
    out[1:, :] |= diff
    out[:-1, :] |= diff
    return out & (winner >= 0)


def _premul_lut(regions, alpha: int):
    """Premultiplied ARGB lookup table indexed by ``winner + 1``.

    Building the band's raster used to loop one boolean mask per class over
    the whole grid (12 full passes); a gather through this table is a single
    pass, and empty cells (index 0) stay transparent.
    """
    lut = np.zeros(len(regions) + 1, dtype=np.uint32)
    for i, reg in enumerate(regions):
        r, g, b = reg.color.red(), reg.color.green(), reg.color.blue()
        lut[i + 1] = ((alpha << 24) | ((r * alpha // 255) << 16)
                      | ((g * alpha // 255) << 8) | (b * alpha // 255))
    return lut


_GEOM_FILL = ("Polygon", "MultiPolygon", "Rect")


class _Entry:
    """One annotated object: raw geometry + lazily built Qt shape.

    Building QPolygonF for hundreds of thousands of objects up front made
    opening a large sidecar take tens of seconds.  Metrics needed for
    indexing and overview rendering (centroid, bbox) are computed from the
    raw coordinates at load — pure-Python and cheap — while the Qt shape is
    materialized only when the object actually gets painted or hit-tested.
    """

    __slots__ = ("obj", "geom", "color", "gkey", "_shape", "cx", "cy", "rect",
                 "rgba", "half_max", "is_point")

    def __init__(self, obj: AnnotationObject, color, gkey: str = "") -> None:
        self.obj = obj
        self.geom = obj.geometry or {}
        self.color = color
        # Cached render metadata: the minimap/overview and tile paths walk
        # 77k entries often; QColor.rgba()/rect()/geom.get() per entry was a
        # significant share of the frame cost.
        self.rgba = color.rgba()
        self.is_point = self.geom.get("type") == "Point"
        #: set id that determines the displayed color; overview groups merge
        #: specks only inside one (color, set) — never across labelings
        self.gkey = gkey
        self._shape = None
        self.cx, self.cy, self.rect = self._metrics(self.geom)
        self.half_max = 0.0 if self.is_point else max(
            self.rect.width(), self.rect.height()) * 0.5

    @property
    def shape(self):
        if self._shape is None:
            self._shape = _shape_from_geom(self.geom)
        return self._shape

    @staticmethod
    def _metrics(geom: dict) -> tuple[float, float, QRectF]:
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if not coords:
            return 0.0, 0.0, QRectF()
        if gtype == "Point":
            x, y = float(coords[0]), float(coords[1])
            return x, y, QRectF(x, y, 0.0, 0.0)
        if gtype == "LineString":
            rings = (coords,)
        elif gtype == "Polygon":
            rings = (coords[0],) if coords[0] else ()
        elif gtype == "MultiPolygon":
            # Every part counts: index/bbox/raster for the second polygon
            # must not silently disappear.
            rings = [ring for poly in coords if poly for ring in poly if ring]
        else:
            rings = ()
        # Single pass, no intermediate xs/ys lists: 77k cells per open and
        # this was ~0.5 s of the load time.
        x0 = x1 = y0 = y1 = None
        for ring in rings:
            for p in ring:
                x = float(p[0])
                y = float(p[1])
                if x0 is None:
                    x0 = x1 = x
                    y0 = y1 = y
                else:
                    if x < x0:
                        x0 = x
                    elif x > x1:
                        x1 = x
                    if y < y0:
                        y0 = y
                    elif y > y1:
                        y1 = y
        if x0 is None:
            return 0.0, 0.0, QRectF()
        return (x0 + x1) * 0.5, (y0 + y1) * 0.5, QRectF(x0, y0, x1 - x0, y1 - y0)


class AnnotationGroup:
    """Synthetic overview cluster: one grid cell × one displayed color.

    Not an annotation in the store (nothing is written, exported or undone):
    it exists only while the objects in it are sub-pixel specks, so they can
    stay visible and clickable as one marker.  Selecting it freezes the
    member buckets; the dashed frame follows the parts still on screen and
    the inspector lists the members.
    """

    __slots__ = ("bounds", "cell", "cell_x", "cell_y", "color", "count",
                 "cut", "cx", "cy", "entries", "level", "member_buckets",
                 "set_id")

    def __init__(self, level: int, cell_x: int, cell_y: int, cell: float,
                 color: QColor, count: int, cx: float, cy: float,
                 cut: float = 0.0, set_id: str = "") -> None:
        self.level = level
        self.cell_x = cell_x
        self.cell_y = cell_y
        self.cell = cell
        self.color = QColor(color)
        self.count = count
        self.cx = cx
        self.cy = cy
        self.cut = cut
        self.set_id = set_id
        self.bounds = QRectF()
        self.entries: list | None = None
        self.member_buckets: frozenset = frozenset()

    @property
    def rect(self) -> QRectF:
        return QRectF(self.cell_x * self.cell, self.cell_y * self.cell,
                      self.cell, self.cell)

    def __repr__(self) -> str:
        return (f"AnnotationGroup(cell={self.cell_x},{self.cell_y} "
                f"level={self.level} count={self.count})")


class _Region:
    """Palette entry of one (set, color) class inside an overview band.

    Factions are a categorical map: every grid cell belongs to ONE winning
    class, so colours stay pure instead of stacking into mud.  This record
    keeps what the click hit-test and the lone-speck dots need.
    """

    __slots__ = ("color", "dots", "rgba", "set_id")

    def __init__(self, color: QColor, set_id: str, dots=None) -> None:
        self.color = QColor(color)
        self.set_id = set_id
        self.rgba = self.color.rgba()
        self.dots = dots if dots is not None else []

    @property
    def nbytes(self) -> int:
        return int(getattr(self.dots, "nbytes", 0))

    def __repr__(self) -> str:
        return f"_Region(set={self.set_id!r} dots={len(self.dots)})"


class _RegionBand:
    """Pre-rendered categorical faction map of one overview band.

    ``winner`` is the per-cell class index (-1 = empty); the raster is ONE
    premultiplied ARGB image holding crisp borders where classes meet and
    nothing inside a territory.  One blit per overview tile keeps pace with
    the old dot raster, while the border-only drawing leaves the H&E as the
    main image.
    """

    __slots__ = ("cell", "image", "nbytes", "regions", "winner", "x0", "y0")

    def __init__(self, image: QImage, regions, winner, x0: float, y0: float,
                 cell: float) -> None:
        self.image = image
        self.regions = tuple(regions)
        self.winner = winner
        self.x0 = x0
        self.y0 = y0
        self.cell = cell
        self.nbytes = int(image.sizeInBytes() + winner.nbytes
                          + sum(reg.nbytes for reg in self.regions))

    def __repr__(self) -> str:
        return (f"_RegionBand(styles={len(self.regions)} cell={self.cell:g} "
                f"grid={self.image.width()}x{self.image.height()})")


def _shape_from_geom_supported(geom: dict | None) -> bool:
    if not geom:
        return False
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype in ("Point", "LineString"):
        return bool(coords)
    if gtype == "Polygon":
        return bool(coords and coords[0])
    if gtype == "MultiPolygon":
        return bool(coords and any(coords))
    return False


def _polygon_signed_area(poly: QPolygonF) -> float:
    n = poly.count()
    area = 0.0
    for i in range(n):
        p = poly[i]
        q = poly[(i + 1) % n]
        area += p.x() * q.y() - q.x() * p.y()
    return area * 0.5


def _oriented_rings(poly) -> list:
    """QPolygonF rings of one GeoJSON polygon, holes winding opposite outer."""
    rings = [QPolygonF([QPointF(float(x), float(y)) for x, y in ring])
             for ring in (poly or []) if ring]
    if len(rings) <= 1:
        return rings
    outer_area = _polygon_signed_area(rings[0])
    out = [rings[0]]
    for hole in rings[1:]:
        if _polygon_signed_area(hole) * outer_area > 0:
            hole = QPolygonF(list(reversed(hole)))
        out.append(hole)
    return out


def _shape_from_geom(geom: dict):
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point" and coords:
        return QPointF(float(coords[0]), float(coords[1]))
    if gtype == "LineString" and coords:
        return QPolygonF([QPointF(float(x), float(y)) for x, y in coords])
    if gtype == "Polygon" and coords and coords[0]:
        rings = _oriented_rings(coords)
        if not rings:
            return None
        return rings[0] if len(rings) == 1 else rings
    if gtype == "MultiPolygon" and coords:
        parts = []
        for poly in coords:
            parts.extend(_oriented_rings(poly))
        return parts
    return None


class AnnotationItem(QGraphicsItem):
    """Displays an :class:`AnnotationStore` over the slide."""

    def __init__(self, view) -> None:
        super().__init__()
        self._view = view
        self._store: AnnotationStore | None = None
        self._shapes: list[_Entry] = []
        self._buckets: dict[tuple[int, int], list] = {}
        self._labels: list[tuple[QPointF, str, QColor]] = []
        self._color_key: str | None = None
        self._bounds = QRectF()
        self._has_bounds = False
        #: opt-in faction-map tiles: centroid dots + small footprints, one raster per
        #: 1024-px scene tile per zoom band (like the polygon renderer below)
        self._ptiles: "OrderedDict[tuple[int, int, int], QImage]" = OrderedDict()
        self._ptile_bytes = 0
        #: last settled raster scale — mid-zoom the tiles keep this band
        self._ptile_scale = 0.0
        #: last settled polygon-tile scale (same mid-zoom freeze)
        self._vtile_scale = 0.0
        #: per-tile candidate entries (bbox vs tile): scale independent,
        #: built in one pass and reused across every zoom band
        self._vtile_entries: "dict | None" = None
        #: pending band rasterization: [scale, size, band, tiles, next, stamp]
        self._band_build: "list | None" = None
        #: per-bucket grouped draw lists shared by every tile and zoom band
        self._bucket_prims_cache: dict = {}
        #: overview group markers, per zoom band: (by_cell, grouped, level)
        self._clusters: dict = {}
        #: numpy side-table for cluster aggregation (lazy, per data change)
        self._cluster_table = None
        #: categorical faction map per band (borders only, no fill)
        self._regions: OrderedDict[int, tuple] = OrderedDict()
        self._region_bytes = 0
        #: "vectors" | "map" | "map+vectors" (View -> Overview annotations)
        self.overview_mode = _OVERVIEW_MODE_DEFAULT
        #: cell-level spot sets (Visium clusters) hidden in the overview
        self._quiet_sets_cache: set[str] | None = None
        self._selected_group: AnnotationGroup | None = None
        self._ov_image: QImage | None = None  # minimap overview raster cache
        self._ov_w = 0
        #: flat overview arrays rebuilt lazily per data revision
        self._ov_arrays = None
        self._ov_serial = 0
        self._ov_build_token = -1
        self._ov_signals = _OverviewSignals()
        self._ov_signals.ready.connect(self._on_overview_ready)
        self._vtiles: "OrderedDict[tuple[float, int, int, int], QImage]" = OrderedDict()
        self._vtile_bytes = 0
        #: aligned pyramid vector tiles, one per IMAGE tile at detail zooms:
        #: key = (level, tx, ty, band); the value is the raster or None for an
        #: empty tile.  Kept separately from the overview band tiles so the
        #: two grids can coexist while zooming across the threshold.
        self._ltiles: "OrderedDict[tuple[int, int, int, int], QImage | None]" = OrderedDict()
        self._ltile_bytes = 0
        #: stale rasters stay blittable until the rebuilt image replaces
        #: them: an edit never blanks a cell, it only asks for a refresh
        self._stale_vtiles: set = set()
        self._stale_ltiles: set = set()
        #: pending aligned-tile rasterization: [level, scale, band, tiles, next, stamp]
        self._ltile_build: "list | None" = None
        #: idle warm-pyramid job: list of [band, tiles|None, next]
        self._warm_job: "list | None" = None
        self._warm_pending = False
        self._warm_stamp = 0.0
        self._warm_exposed = QRectF()
        self._paint_stamp = 0.0
        self._update_queued = False
        #: persistent vector pyramid paired with the image tiles: the on-disk
        #: PNG is the source, ``_disk_tiles`` is only the decoded blit cache
        self._pyramid: VectorTilePyramid | None = None
        self._pyramid_fresh = False
        self._pyramid_dirty = False
        self._pyramid_job: "list | None" = None
        self._pyramid_loader: _PyramidLoader | None = None
        #: Opaque photo+vector composite pyramid (display path).
        self._combined: VectorTilePyramid | None = None
        self._combined_job: "list | None" = None
        self._combined_loader: _PyramidLoader | None = None
        self._combined_tiles: "OrderedDict[tuple[int, int, int], QImage | None]" = OrderedDict()
        self._combined_bytes = 0
        self._combined_pending_loads: set = set()
        self._combined_pending_images: dict = {}
        self._combined_dirty: set = set()
        self._combined_dirty_job_scheduled = False
        #: Small cache of base photo tiles used by incremental combined patches.
        self._base_tiles: "OrderedDict[tuple[int, int, int], QImage]" = OrderedDict()
        self._base_bytes = 0
        #: (level,tx,ty) -> scene patch rect for backgrounds not on screen.
        self._patch_queue: dict[tuple[int, int, int], QRectF] = {}
        self._patch_job_scheduled = False
        self._disk_tiles: "OrderedDict[tuple[int, int, int], QImage | None]" = OrderedDict()
        self._disk_bytes = 0
        self._disk_pending: set = set()
        #: PNGs whose pixels no longer match the store; rendered on demand in
        #: paint and written to disk (with a manifest commit) on Save.
        self._dirty_disk_tiles: set = set()
        #: dirty tiles whose decoded copy must be re-rasterized before the
        #: next paint (separate from "needs writing to disk").
        self._stale_disk_tiles: set = set()
        self._dirty_job_scheduled = False
        #: Re-baked images for unsaved edits, all pyramid levels.  Written on
        #: Save; discarded on close so the committed disk cache is untouched.
        self._pending_tile_images: dict = {}
        self._dirty_write_mode = False
        self._pyramid_done = 0
        self._pyramid_total = 0
        self._pyramid_errors = 0
        self._pyramid_deferred = False
        self._defer_pyramid_style = False
        self._pyramid_note_at = 0.0
        #: optional callback(done, total) for the status bar
        self.on_pyramid_progress = None
        #: sliced shape-priming cursor: Qt polygons are built lazily, and
        #: letting one warmed tile build thousands at once was a 200-350 ms
        #: hitch.  The idle slices materialize them a bit at a time instead.
        self._shape_prime_pos = 0
        #: sliced tile-index build: [iterator, dict] while warming
        self._index_job: "list | None" = None
        self._by_id: dict = {}
        self._selected_id = None
        self._hover_id = None  # object under the cursor: thin on-canvas hint
        # shapes larger than a bucket are indexed by centroid only, which
        # makes their area vanish when the centroid leaves the view; they go
        # into a separate short list, always bbox-tested against the exposed
        # rect (few such shapes — a linear scan is cheap and seam-free)
        self._big_shapes: list = []
        self._big_ids: set[int] = set()
        self._has_points = False
        self.setZValue(10.0)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def _invalidate_lod(self) -> None:
        self._ptiles.clear()
        self._ptile_bytes = 0
        self._bucket_prims_cache.clear()
        self._clusters.clear()
        self._cluster_table = None
        self._regions.clear()
        self._region_bytes = 0
        self._quiet_sets_cache = None
        # a data/color change can delete or recolor group members: the frozen
        # member list and dashed frame would otherwise point at stale entries
        self._selected_group = None
        # The old overview image stays visible while the packed arrays are
        # rebuilt in the background (stale-while-revalidate); clearing is
        # done explicitly when the document/style changes.
        self._ov_serial += 1
        self._ov_arrays = None

    def _invalidate_vtiles(self) -> None:
        self._vtiles.clear()
        self._vtile_bytes = 0
        self._vtile_scale = 0.0
        self._vtile_entries = None
        self._index_job = None
        self._shape_prime_pos = 0
        self._band_build = None
        self._ltiles.clear()
        self._ltile_bytes = 0
        self._stale_vtiles.clear()
        self._stale_ltiles.clear()
        self._ltile_build = None
        self._warm_job = None
        self._pyramid_job = None
        self._disk_tiles.clear()
        self._disk_bytes = 0
        self._disk_pending.clear()
        self._dirty_disk_tiles.clear()
        self._stale_disk_tiles.clear()
        self._pending_tile_images.clear()
        self._dirty_write_mode = False
        if self._pyramid_loader is not None:
            self._pyramid_loader.clear()

    # -- bounds -------------------------------------------------------------

    def _extend_bounds(self, rect: QRectF) -> None:
        """Grow the layer bounds; degenerate rects (points, straight lines)
        still make the layer non-empty, otherwise a point-only document is
        invisible and un-hit-testable."""
        if rect is None:
            return
        x0, y0 = rect.left(), rect.top()
        x1, y1 = rect.right(), rect.bottom()
        if x1 - x0 <= 0.0:
            x0 -= 0.5
            x1 += 0.5
        if y1 - y0 <= 0.0:
            y0 -= 0.5
            y1 += 0.5
        grown = QRectF(x0, y0, x1 - x0, y1 - y0)
        if not self._has_bounds:
            self._bounds = grown
            self._has_bounds = True
        else:
            self._bounds = self._bounds.united(grown)

    def _recompute_bounds(self) -> None:
        self._bounds = QRectF()
        self._has_bounds = False
        for entry in self._shapes:
            self._extend_bounds(entry.rect)

    def _entry_touch_rect(self, entry) -> QRectF:
        pad = _VTILE_PAD
        return entry.rect.adjusted(-pad, -pad, pad, pad)

    # -- data -------------------------------------------------------------

    def set_store(self, store: AnnotationStore | None) -> None:
        self.prepareGeometryChange()
        if self._store is not None:
            self._store.unsubscribe(self._on_store_event)
        self._store = store
        self._color_key = None
        # a new store is a fresh data source: whatever was dirty belonged to
        # the previous document, never to this one
        self._pyramid_dirty = False
        self._shapes = []
        self._buckets = {}
        self._labels = []
        self._by_id = {}
        self._selected_id = None
        self._selected_group = None
        self._hover_id = None
        self._big_shapes = []
        self._big_ids = set()
        self._has_points = False
        self._bounds = QRectF()
        self._has_bounds = False
        self._ov_serial += 1
        self._ov_arrays = None
        self._ov_image = None
        self._ov_w = 0
        if store is not None:
            self._pick_color_key()
            style_cache: dict = {}
            min_x = min_y = float("inf")
            max_x = max_y = float("-inf")
            # Pump the UI while building 77k entries so the startup splash
            # keeps animating instead of freezing for ~1 s.
            pump = getattr(self._view, "_pump_events", None)
            for oi, obj in enumerate(store.objects):
                if pump is not None and (oi & 255) == 255:
                    pump()
                geom = obj.geometry
                gtype = geom.get("type") if geom else None
                if gtype in ("Point", "LineString"):
                    if not geom.get("coordinates"):
                        continue
                elif gtype == "Polygon":
                    coords = geom.get("coordinates")
                    if not (coords and coords[0]):
                        continue
                elif gtype == "MultiPolygon":
                    coords = geom.get("coordinates")
                    if not (coords and any(coords)):
                        continue
                else:
                    continue
                skey = tuple(obj.sets)
                style = style_cache.get(skey)
                if style is None:
                    style = (self._color_for(obj), self._display_set_id(obj))
                    style_cache[skey] = style
                entry = _Entry(obj, style[0], style[1])
                self._shapes.append(entry)
                self._by_id[obj.id] = entry
                if entry.is_point:
                    self._has_points = True
                if entry.half_max > _BUCKET * 0.5:
                    self._big_shapes.append(entry)
                    self._big_ids.add(id(obj))
                r = entry.rect
                x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
                if x1 - x0 <= 0.0:
                    x0 -= 0.5
                    x1 += 0.5
                if y1 - y0 <= 0.0:
                    y0 -= 0.5
                    y1 += 0.5
                if x0 < min_x:
                    min_x = x0
                if x1 > max_x:
                    max_x = x1
                if y0 < min_y:
                    min_y = y0
                if y1 > max_y:
                    max_y = y1
            if min_x != float("inf"):
                self._bounds = QRectF(min_x, min_y, max_x - min_x, max_y - min_y)
                self._has_bounds = True
            store.subscribe(self._on_store_event)
        # the window restores the saved colour track right after the store is
        # loaded; defer the cache pairing until then so a cache rendered with
        # that track is adopted instead of wiped by the default track
        self._defer_pyramid_style = True
        self._rebuild()
        self.update()

    # -- store notifications ------------------------------------------------

    def _on_store_event(self, kind: str, objects, ids) -> None:
        """React to a mutation of the shared AnnotationStore.

        The active overlay usually already applied its own incremental edit,
        and these handlers are idempotent, so the same operation arriving
        twice is harmless.  The real beneficiary is the split-view second
        pane, which otherwise kept drawing the geometry from before the edit.
        """
        if kind == "add":
            self.add_entries(objects)
        elif kind == "remove":
            self.remove_entries(ids)
        elif kind == "update":
            self.replace_entries(objects)

    def _pick_color_key(self) -> None:
        """Default coloring: the first track (clustering) with >1 value."""
        store = self._store
        if store is None:
            return
        roots = [s for s in store.sets.values() if not s.parents]
        for root in roots:
            n_values = sum(1 for s in store.sets.values() if root.id in s.parents)
            if n_values > 1:
                self._color_key = root.name
                return

    def set_color_key(self, track_name: str | None) -> None:
        """Recolor by a different track (clustering) and relabel clusters."""
        self._color_key = track_name
        self._ov_image = None
        self._ov_w = 0
        style_cache: dict = {}
        for entry in self._shapes:
            skey = tuple(entry.obj.sets)
            style = style_cache.get(skey)
            if style is None:
                style = (self._color_for(entry.obj),
                         self._display_set_id(entry.obj))
                style_cache[skey] = style
            entry.color = style[0]
            entry.rgba = style[0].rgba()
            entry.gkey = style[1]
        self._rebuild()
        self.update()

    def _rebuild(self) -> None:
        self._buckets = {}
        self._labels = []
        self._invalidate_lod()
        self._invalidate_vtiles()
        store = self._store
        prefix = f"{self._color_key}|" if self._color_key else ""
        acc: dict[str, list[float]] = {}
        bucketed = len(self._shapes) > _BUCKET_THRESHOLD
        pump = getattr(self._view, "_pump_events", None)
        if bucketed or prefix:
            for bi, entry in enumerate(self._shapes):
                if pump is not None and (bi & 511) == 511:
                    pump()
                if bucketed:
                    key = (int(entry.cx // _BUCKET), int(entry.cy // _BUCKET))
                    bucket = self._buckets.get(key)
                    if bucket is None:
                        self._buckets[key] = [entry]
                    else:
                        bucket.append(entry)
                if prefix:
                    for sid in entry.obj.sets:
                        if sid.startswith(prefix):
                            pts = acc.get(sid)
                            if pts is None:
                                acc[sid] = [entry.cx, entry.cy]
                            else:
                                pts.append(entry.cx)
                                pts.append(entry.cy)
                            break
        for sid, flat in acc.items():
            n = len(flat) // 2
            if n < 3:
                continue
            x = sum(flat[0::2]) / n
            y = sum(flat[1::2]) / n
            s = store.sets.get(sid) if store is not None else None
            color = QColor(*(s.rgb() if s else (255, 255, 255)))
            color = color.lighter(160)
            self._labels.append((QPointF(x, y), sid[len(prefix):], color))
        self._reload_pyramid()
        self._schedule_warm()

    def color_tracks(self) -> list[str]:
        """Track (clustering) names available for coloring."""
        store = self._store
        if store is None:
            return []
        return [s.name for s in store.sets.values() if not s.parents]

    @property
    def color_key(self) -> str | None:
        return self._color_key

    def add_entry(self, obj: AnnotationObject) -> None:
        """Append one object (manual annotation) without a full rebuild."""
        self.add_entries((obj,))

    def add_entries(self, objects, *, _cascade: bool = True) -> None:
        """Append a batch, touching the derived caches once."""
        added = []
        for obj in objects:
            if obj.id in self._by_id:
                continue  # idempotent: the active overlay may have added it
            if not _shape_from_geom_supported(obj.geometry):
                continue
            added.append(_Entry(obj, self._color_for(obj),
                                self._display_set_id(obj)))
        if not added:
            return
        self._shapes.extend(added)
        for entry in added:
            self._by_id[entry.obj.id] = entry
            if entry.is_point:
                self._has_points = True
            if max(entry.rect.width(), entry.rect.height()) > _BUCKET:
                self._big_shapes.append(entry)
                self._big_ids.add(id(entry.obj))
            self._extend_bounds(entry.rect)
        if len(self._shapes) > _BUCKET_THRESHOLD:
            if not self._buckets:
                self._rebuild()  # crossed the threshold: index everything
            else:
                for entry in added:
                    key = (int(entry.cx // _BUCKET), int(entry.cy // _BUCKET))
                    self._buckets.setdefault(key, []).append(entry)
        self._index_job = None
        for entry in added:
            self._index_add(entry)
        self._invalidate_lod()
        if _cascade:
            # rasters are derived: drop only the cells these objects can touch
            touched = QRectF()
            for entry in added:
                touched = touched.united(self._entry_touch_rect(entry))
            if not touched.isEmpty():
                self._drop_vtiles_in_rect(touched)
        self._schedule_warm()
        self.update()

    def remove_entry(self, obj_id: str) -> bool:
        """Drop one object (undo) without a full rebuild."""
        return self.remove_entries((obj_id,)) > 0

    def remove_entries(self, obj_ids, *, _cascade: bool = True) -> int:
        """Remove a batch in one pass; O(n) for the whole batch, not per id."""
        ids = set(obj_ids)
        if not ids:
            return 0
        removed = [entry for entry in self._shapes if entry.obj.id in ids]
        if not removed:
            return 0
        removed_objs = {id(entry) for entry in removed}
        self._shapes = [entry for entry in self._shapes
                        if id(entry) not in removed_objs]
        if self._big_shapes:
            self._big_shapes = [entry for entry in self._big_shapes
                                if id(entry) not in removed_objs]
        for entry in removed:
            self._by_id.pop(entry.obj.id, None)
            self._big_ids.discard(id(entry.obj))
        if any(entry.geom.get("type") == "Point" for entry in removed):
            self._has_points = any(
                entry.geom.get("type") == "Point" for entry in self._shapes)
        if self._selected_id in ids:
            self._selected_id = None
        if self._hover_id in ids:
            self._hover_id = None
        if self._buckets:
            if len(removed) > 64:
                self._buckets = {}
                for entry in self._shapes:
                    key = (int(entry.cx // _BUCKET), int(entry.cy // _BUCKET))
                    self._buckets.setdefault(key, []).append(entry)
            else:
                for entry in removed:
                    key = (int(entry.cx // _BUCKET), int(entry.cy // _BUCKET))
                    bucket = self._buckets.get(key)
                    if bucket and entry in bucket:
                        bucket.remove(entry)
        self._index_job = None
        if self._vtile_entries is not None:
            if len(removed) > 64:
                # Rebuilding once on the next tile request beats removing
                # thousands of entries from every tile list.
                self._vtile_entries = None
            else:
                for entry in removed:
                    self._index_remove(entry)
        self._invalidate_lod()
        touched = QRectF()
        for entry in removed:
            touched = touched.united(self._entry_touch_rect(entry))
        if not self._shapes:
            self._bounds = QRectF()
            self._has_bounds = False
        elif len(removed) > 1:
            self._recompute_bounds()
        if _cascade and not touched.isEmpty():
            self._drop_vtiles_in_rect(touched)
        self._schedule_warm()
        self.update()
        return len(removed)

    def replace_entries(self, objects) -> None:
        """Geometry/properties of these objects changed in place."""
        objects = tuple(objects)
        if not objects:
            return
        selected = self._selected_id
        hover = self._hover_id
        # One cascade for old ∪ new: remove_entries + add_entries used to
        # patch the same coarse tile twice and scan half the document each
        # time (~300 ms hitch on INT10 per move).
        touched = QRectF()
        ids = [obj.id for obj in objects]
        for obj_id in ids:
            old = self._by_id.get(obj_id)
            if old is not None:
                touched = touched.united(self._entry_touch_rect(old))
        self.remove_entries(ids, _cascade=False)
        self.add_entries(objects, _cascade=False)
        for obj_id in ids:
            entry = self._by_id.get(obj_id)
            if entry is not None:
                touched = touched.united(self._entry_touch_rect(entry))
        if not touched.isEmpty():
            self._drop_vtiles_in_rect(touched)
        self._schedule_warm()
        self.update()
        if selected in self._by_id:
            self._selected_id = selected
        if hover in self._by_id:
            self._hover_id = hover

    def clear(self) -> None:
        self.set_store(None)

    def set_selected(self, obj_id) -> None:
        if obj_id is not None:
            # selecting a concrete object ends the overview-group drill-down
            self._selected_group = None
        if obj_id != self._selected_id:
            self._selected_id = obj_id
            self.update()

    def set_hover(self, obj_id) -> None:
        """Object under the cursor: repainted with a thin halo."""
        if obj_id != self._hover_id:
            self._hover_id = obj_id
            self.update()

    def selected_entry(self) -> "_Entry | None":
        if self._selected_id is None:
            return None
        return self._by_id.get(self._selected_id)

    def selected_id(self):
        return self._selected_id

    def object_count(self) -> int:
        return len(self._shapes)

    # -- painting ----------------------------------------------------------

    def boundingRect(self) -> QRectF:
        if not self._has_bounds or not self._shapes:
            return QRectF()
        return self._bounds.adjusted(-_BOUND_MARGIN, -_BOUND_MARGIN,
                                     _BOUND_MARGIN, _BOUND_MARGIN)

    def _color_for(self, obj: AnnotationObject) -> QColor:
        store = self._store
        if store is not None:
            if self._color_key:
                prefix = f"{self._color_key}|"
                for set_id in obj.sets:
                    if set_id.startswith(prefix):
                        s = store.sets.get(set_id)
                        if s is not None:
                            return QColor(*s.rgb())
            for set_id in obj.sets:
                s = store.sets.get(set_id)
                if s is not None:
                    return QColor(*s.rgb())
        cls = obj.properties.get("classification")
        if isinstance(cls, dict) and cls.get("color"):
            c = cls["color"]
            return QColor(int(c[0]), int(c[1]), int(c[2]))
        return QColor(255, 90, 90)

    def _display_set_id(self, obj: AnnotationObject) -> str:
        """Set whose color is displayed (same precedence as ``_color_for``).

        Overview groups key on this id, so two labelings that happen to
        share a color never merge into one marker.
        """
        store = self._store
        if store is not None:
            if self._color_key:
                prefix = f"{self._color_key}|"
                for set_id in obj.sets:
                    if set_id.startswith(prefix) and set_id in store.sets:
                        return set_id
            for set_id in obj.sets:
                if set_id in store.sets:
                    return set_id
        return ""

    def _fill_alpha_for(self, obj: AnnotationObject) -> int:
        """Per-set fill opacity override (Visium spots stay light so the
        tissue beneath remains readable)."""
        store = self._store
        if store is not None:
            for set_id in obj.sets:
                s = store.sets.get(set_id)
                if s is not None and s.alpha is not None:
                    return s.alpha
        return FILL_ALPHA

    def _overview_quiet_sets(self) -> set[str]:
        """Cell-level spot sets excluded from the synthetic faction map.

        A slide can carry thousands of ``clu:N`` spots split by expression
        cluster; letting them claim territory would paint the map with a
        label whose meaning is orthogonal to the cell classes.  They still
        render as ordinary vectors in every overview mode, and the vectors
        mode (the default) never builds the map at all.
        """
        cached = self._quiet_sets_cache
        if cached is not None:
            return cached
        quiet: set[str] = set()
        store = self._store
        if store is not None:
            for sid, aset in store.sets.items():
                if sid.startswith("clu:") or "n_spots" in aset.properties:
                    quiet.add(sid)
        self._quiet_sets_cache = quiet
        return quiet

    def set_overview_mode(self, mode: str) -> None:
        """Switch the overview presentation (see ``_OVERVIEW_MODES``)."""
        if mode not in _OVERVIEW_MODES:
            mode = _OVERVIEW_MODE_DEFAULT
        if mode == self.overview_mode:
            return
        self.overview_mode = mode
        # a group is a map construct: switching to the vector overview makes
        # the dashed frame a phantom, so drop the selection with it
        if mode == "vectors":
            self._selected_group = None
        # tiles are rasterized per mode: drop them, keep the data caches
        self._ptiles.clear()
        self._ptile_bytes = 0
        self._schedule_warm()
        self.update()

    def _visible_exposed(self, option) -> QRectF:
        if not self._has_bounds or not self._shapes:
            return QRectF()
        if self._view is not None and self._view.viewport() is not None:
            view_rect = self._view.mapToScene(self._view.viewport().rect()).boundingRect()
            if not view_rect.isEmpty():
                return self._bounds.intersected(view_rect)
        if option is not None:
            return option.exposedRect
        return self._bounds

    def _display_level(self, exposed: QRectF | None = None,
                       scale: float | None = None) -> int:
        """Pyramid level shared by the photo and the vector layer."""
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or source.level_count <= 1:
            return 0
        if scale is None:
            scale = max(view.transform().m11(), 1e-9)
        if exposed is None or exposed.isEmpty():
            exposed = self._visible_exposed(None)
        item = getattr(view, "slide_item", None)
        if item is None:
            return 0
        level = item.level_for_scale(scale)
        if not exposed.isEmpty():
            level = item.clamp_level(level, exposed)
        return max(0, min(level, source.level_count - 1))

    def _bucket_keys(self, exposed: QRectF, margin: float | None = None) -> list:
        pad = _BOUND_MARGIN if margin is None else margin
        rect = exposed.adjusted(-pad, -pad, pad, pad)
        bx0, by0 = int(rect.left() // _BUCKET), int(rect.top() // _BUCKET)
        bx1, by1 = int(rect.right() // _BUCKET), int(rect.bottom() // _BUCKET)
        return [
            (bx, by)
            for by in range(by0, by1 + 1)
            for bx in range(bx0, bx1 + 1)
            if (bx, by) in self._buckets
        ]

    def _buckets_for(self, exposed: QRectF) -> list:
        return [self._buckets[key] for key in self._bucket_keys(exposed)]

    def _entries_for(self, exposed: QRectF) -> list:
        """Bucket entries for a rect, oversized shapes excluded.

        Big shapes are indexed separately (``self._big_shapes``) because
        bucket-by-centroid loses them when the centroid leaves the view;
        the vector-tile path and hit-testing add them back by bbox.
        """
        return [
            entry
            for bucket in self._buckets_for(exposed)
            for entry in bucket
            if id(entry.obj) not in self._big_ids
        ]

    def _paint_big_shapes(self, painter: QPainter, exposed: QRectF,
                          scale: float) -> None:
        """Oversized shapes (tissue regions) drawn once, bbox-culled."""
        if not self._big_shapes:
            return
        pad = _BOUND_MARGIN
        rect = exposed.adjusted(-pad, -pad, pad, pad)
        was_aa = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen_scene = self._geometry_pen_scene(scale)
        for entry in self._big_shapes:
            if not entry.rect.intersects(rect):
                continue
            shape = entry.shape
            base = entry.color
            fill = QColor(base)
            fill.setAlpha(self._fill_alpha_for(entry.obj))
            line = QColor(base)
            line.setAlpha(230)
            pen = QPen(line)
            pen.setWidthF(pen_scene)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.setBrush(fill if entry.geom.get("type") in _GEOM_FILL
                             else Qt.BrushStyle.NoBrush)
            if isinstance(shape, list):
                path = QPainterPath()
                for poly in shape:
                    path.addPolygon(poly)
                painter.drawPath(path)
            elif isinstance(shape, QPolygonF):
                painter.drawPolygon(shape)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, was_aa)

    def _geometry_pen_scene(self, scale: float | None = None) -> float:
        """Scene-space pen width shared by raster tiles and live vectors.

        A vector tile is sampled together with the photo tile, so the line
        has to thicken with zoom exactly like the photo's pixels do.  The old
        live path used a screen-constant width; switching between live and a
        tile then visibly changed the stroke.  One formula now serves disk
        tiles, band tiles, patches and live objects.
        """
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or not source.level_downsamples:
            return PEN_WIDTH_PX
        level = self._display_level(scale=scale)
        level = max(0, min(level, len(source.level_downsamples) - 1))
        return PEN_WIDTH_PX * float(source.level_downsamples[level])

    def _paint_bucketed(self, painter: QPainter, exposed: QRectF, radius: float) -> None:
        """Dense path: bucket-culled batch draws; antialiasing off (sub-pixel
        polygons gain nothing from AA and cost 5x raster time)."""
        scale = max(self._view.transform().m11(), 1e-9)
        if self.overview_mode == "vectors" or scale >= _POLY_MIN_SCALE:
            # the annotations themselves, rendered as vector tiles: a tile
            # is rasterized once per band and blitted; at a distance the
            # screen is simply the image tile plus this vector tile
            buckets = self._buckets_for(exposed) if self._has_points else []
            self._paint_tiles(painter, exposed, scale)
            # Points are never baked: a screen-constant marker cannot live in
            # a level tile without changing size at the next zoom.
            if self._has_points:
                dot_pen = QPen()
                dot_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                dot_pen.setWidthF(2.5 / scale)
                merged_pts: dict = {}
                for bucket in buckets:
                    for entry in bucket:
                        if entry.geom.get("type") != "Point":
                            continue
                        alpha = self._fill_alpha_for(entry.obj)
                        akey = (entry.color.rgba(), alpha)
                        dst = merged_pts.get(akey)
                        if dst is None:
                            merged_pts[akey] = (entry.color, alpha,
                                                [QPointF(entry.cx, entry.cy)])
                        else:
                            dst[2].append(QPointF(entry.cx, entry.cy))
                for color, alpha, pts in merged_pts.values():
                    dot_pen.setColor(color)
                    painter.setPen(dot_pen)
                    painter.drawPoints(pts)
            return
        # opt-in faction map: cached overview tiles (dots / tiny footprints)
        self._paint_tiles(painter, exposed, scale, points=True)

    def _vtile_band_scale(self, scale: float) -> float:
        """Effective raster scale for the vector tiles.

        Mid-zoom the settled band keeps being blitted (rasterizing every
        animation frame would make the wheel stutter); the new band builds
        once the animation stops.
        """
        if self._view is not None and self._view.zoom_timer_active \
                and self._vtile_scale > 0:
            return self._vtile_scale
        self._vtile_scale = scale
        return scale

    @staticmethod
    def _entry_tile_keys(entry) -> list[tuple[int, int]]:
        """1024-px scene tiles whose raster must contain ``entry``.

        The same key set drives the full index, the incremental edit path
        and region invalidation, so a moved object can never leave a stale
        copy in a tile the index forgot about.
        """
        if entry.geom.get("type") == "Point":
            x0 = entry.cx - _VTILE_PAD
            x1 = entry.cx + _VTILE_PAD
            y0 = entry.cy - _VTILE_PAD
            y1 = entry.cy + _VTILE_PAD
        else:
            r = entry.rect
            # A stroke sitting exactly on a tile edge paints into the tile's
            # transparent pad; without this small pad the neighbouring tile
            # does not own the object and the outline gets a one-pixel gap.
            x0, y0, x1, y1 = r.left() - 2.0, r.top() - 2.0, r.right() + 2.0, r.bottom() + 2.0
        tx0 = int(math.floor(x0 / _VTILE))
        tx1 = int(math.floor(x1 / _VTILE))
        ty0 = int(math.floor(y0 / _VTILE))
        ty1 = int(math.floor(y1 / _VTILE))
        return [(tx, ty)
                for ty in range(ty0, ty1 + 1)
                for tx in range(tx0, tx1 + 1)]

    def _build_tile_index(self) -> dict:
        """Scatter every entry into the scene tiles its bbox touches.

        The candidate set for a tile depends only on geometry, not zoom, so
        it is built once per data change.  A per-tile gather (scanning the
        buckets around each of hundreds of tiles) cost ~0.8 s on 77k cells
        and repeated on every zoom band; this one pass is linear in objects.
        Values stay mutable lists: a single edit then adds/removes its entry
        in place instead of rebuilding this 77k-object index.
        """
        index: dict = {}
        for entry in self._shapes:
            if id(entry.obj) in self._big_ids:
                continue
            for key in self._entry_tile_keys(entry):
                bucket_list = index.get(key)
                if bucket_list is None:
                    index[key] = [entry]
                else:
                    bucket_list.append(entry)
        return index

    def _index_add(self, entry) -> None:
        """Incrementally add one entry to the live tile index."""
        index = self._vtile_entries
        if index is None or id(entry.obj) in self._big_ids:
            return
        for key in self._entry_tile_keys(entry):
            index.setdefault(key, []).append(entry)

    def _index_remove(self, entry) -> None:
        """Incrementally drop one entry from the live tile index."""
        index = self._vtile_entries
        if index is None:
            return
        for key in self._entry_tile_keys(entry):
            bucket_list = index.get(key)
            if not bucket_list:
                continue
            try:
                bucket_list.remove(entry)
            except ValueError:
                pass
            if not bucket_list:
                index.pop(key, None)

    def _base_tile_image(self, level: int, tx: int, ty: int) -> "QImage | None":
        key = (level, tx, ty)
        img = self._base_tiles.get(key)
        if img is not None:
            self._base_tiles.move_to_end(key)
            return img
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None:
            return None
        from .viewport import TILE_SIZE

        edge = TILE_SIZE * float(source.level_downsamples[level])
        try:
            arr = source.read_region((tx * edge, ty * edge), level,
                                     (TILE_SIZE, TILE_SIZE), -1)
        except Exception:
            return None
        if arr is None or arr.size == 0:
            return None
        h, w = arr.shape[:2]
        img = QImage(arr.data, w, h, w * 4,
                     QImage.Format.Format_RGBA8888).copy()
        self._base_tiles[key] = img
        self._base_bytes += int(img.sizeInBytes())
        while self._base_bytes > _BASE_TILE_CACHE_BUDGET and self._base_tiles:
            _, old = self._base_tiles.popitem(last=False)
            self._base_bytes -= int(old.sizeInBytes())
        return img

    def _patch_persistent_tiles(self, rect: QRectF, source) -> bool:
        """Apply a small geometry edit to baked tiles immediately."""
        pyr = self._pyramid
        if pyr is None or not pyr.complete():
            return False
        combined = self._combined
        if combined is not None and not combined.complete():
            combined = None
        keys: list[tuple[int, int, int]] = []
        for level in range(len(pyr.level_dimensions)):
            for tx, ty in pyr.level_tiles(level, rect):
                keys.append((level, tx, ty))
        if not keys or len(keys) > _PATCH_MAX_TILES:
            return False
        visible_level = self._display_level(self._visible_exposed(None))
        for level, tx, ty in keys:
            if level == visible_level:
                if not self._patch_vector_tile(level, tx, ty, rect):
                    return False
                if (combined is not None
                        and self._combined_supported()):
                    if not self._patch_combined_tile(level, tx, ty, rect):
                        return False
            else:
                previous = self._patch_queue.get((level, tx, ty))
                self._patch_queue[(level, tx, ty)] = (
                    previous.united(rect) if previous is not None
                    else QRectF(rect))
        if self._patch_queue:
            self._schedule_patch_job()
        if (len(self._pending_tile_images)
                + len(self._combined_pending_images)
                > _PYRAMID_MAX_PENDING_IMAGES):
            self._switch_to_disk_write(pyr)
        self.update()
        return True

    def _patch_vector_tile(self, level: int, tx: int, ty: int,
                           rect: QRectF) -> bool:
        from .viewport import TILE_SIZE

        pyr = self._pyramid
        key = (level, tx, ty)
        edge = TILE_SIZE * float(pyr.level_downsamples[level])
        patch = rect.intersected(QRectF(tx * edge, ty * edge, edge, edge))
        if patch.isEmpty():
            return True
        full = VTILE_PX + 2 * VPAD_PX
        img = self._pending_tile_images.get(key)
        if img is None:
            img = self._disk_tiles.get(key) if key in self._disk_tiles else None
        if img is None and pyr.has_tile(level, tx, ty):
            img = pyr.load_tile(level, tx, ty)
        if img is not None:
            img = img.copy()
        else:
            img = QImage(full, full, QImage.Format.Format_ARGB32)
            img.fill(0)
        r = VTILE_PX / max(edge, 1e-9)
        pad_scene = VPAD_PX / r
        x0 = int(math.floor(VPAD_PX + (patch.left() - tx * edge) * r))
        y0 = int(math.floor(VPAD_PX + (patch.top() - ty * edge) * r))
        x1 = int(math.ceil(VPAD_PX + (patch.right() - tx * edge) * r))
        y1 = int(math.ceil(VPAD_PX + (patch.bottom() - ty * edge) * r))
        x0, x1 = max(0, min(full, x0)), max(0, min(full, x1))
        y0, y1 = max(0, min(full, y0)), max(0, min(full, y1))
        if x1 <= x0 or y1 <= y0:
            return True
        p = QPainter(img)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.fillRect(QRectF(x0, y0, x1 - x0, y1 - y0), Qt.GlobalColor.transparent)
        p.end()
        entries = self._patch_entries(patch)
        if entries:
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.scale(r, r)
            p.translate(-(tx * edge - pad_scene), -(ty * edge - pad_scene))
            p.setClipRect(patch)
            self._paint_entries(
                p, entries,
                PEN_WIDTH_PX * float(pyr.level_downsamples[level]), 0.0)
            p.end()
        self._pending_tile_images[key] = img
        self._dirty_disk_tiles.discard(key)
        self._stale_disk_tiles.discard(key)
        return True

    def _patch_combined_tile(self, level: int, tx: int, ty: int,
                             rect: QRectF) -> bool:
        from .viewport import TILE_SIZE

        combined = self._combined
        pyr = self._pyramid
        if combined is None or pyr is None:
            return True
        key = (level, tx, ty)
        edge = TILE_SIZE * float(pyr.level_downsamples[level])
        patch = rect.intersected(QRectF(tx * edge, ty * edge, edge, edge))
        if patch.isEmpty():
            return True
        # Only the objects overlapping the patch matter for the patch; the
        # whole-tile emptiness check is unnecessary because painting the
        # base photo into the cleared patch is exactly the empty-vector
        # appearance (and avoids walking the whole coarse tile's objects).
        hits = self._patch_entries(patch)
        img = self._combined_pending_images.get(key)
        if img is None and key in self._combined_tiles:
            img = self._combined_tiles.get(key)
        if img is None and combined.has_tile(level, tx, ty):
            img = combined.load_tile(level, tx, ty)
        if img is None:
            vec = self._pending_tile_images.get(key)
            if vec is None and pyr.has_tile(level, tx, ty):
                vec = pyr.load_tile(level, tx, ty)
            if vec is None:
                return False
            img = self._compose_combined(level, tx, ty, vec)
            if img is None:
                return False
            self._combined_pending_images[key] = img
            self._combined_dirty.add(key)
            return True
        base = self._base_tile_image(level, tx, ty)
        if base is None:
            return False
        r = TILE_SIZE / max(edge, 1e-9)
        x0 = max(0, int(math.floor((patch.left() - tx * edge) * r)))
        y0 = max(0, int(math.floor((patch.top() - ty * edge) * r)))
        x1 = min(TILE_SIZE, int(math.ceil((patch.right() - tx * edge) * r)))
        y1 = min(TILE_SIZE, int(math.ceil((patch.bottom() - ty * edge) * r)))
        if x1 <= x0 or y1 <= y0:
            return True
        # Draw into a full-size copy of the base tile first: the painter
        # transform is defined relative to the tile origin, while a cropped
        # patch image has its own (x0, y0) origin.  Painting directly into a
        # cropped image shifted every vector in the patch by (x0, y0).
        work = base.copy()
        if hits:
            p = QPainter(work)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.scale(r, r)
            p.translate(-(tx * edge), -(ty * edge))
            p.setClipRect(patch)
            self._paint_entries(
                p, hits,
                PEN_WIDTH_PX * float(pyr.level_downsamples[level]), 0.0)
            p.end()
        patch_img = work.copy(x0, y0, x1 - x0, y1 - y0)
        out = img.copy()
        p = QPainter(out)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.drawImage(x0, y0, patch_img)
        p.end()
        self._combined_pending_images[key] = out
        self._combined_dirty.add(key)
        self._combined_tiles.pop(key, None)
        return True

    def _drop_vtiles_in_rect(self, rect: QRectF) -> None:
        """Mark cached rasters a geometry change touched as stale.

        A single edit used to clear every band every time; on a dense slide
        that turned one moved polygon into a visible cold reload.  The raster
        is derived data, so the affected cells are simply marked stale: the
        old bitmap keeps covering the cell (image-pyramid style stale-while-
        revalidate, no blank frame) and the normal background builder swaps
        in the correct image as soon as it has it.
        """
        if rect.isEmpty():
            return
        r = rect.normalized()
        bx0 = int(math.floor(r.left() / _VTILE))
        bx1 = int(math.floor(r.right() / _VTILE))
        by0 = int(math.floor(r.top() / _VTILE))
        by1 = int(math.floor(r.bottom() / _VTILE))
        for key in self._vtiles:
            _size, bx, by, _band = key
            if bx0 <= bx <= bx1 and by0 <= by <= by1:
                self._stale_vtiles.add(key)
        source = self._view.slide_source if self._view is not None else None
        if source is not None:
            from .viewport import TILE_SIZE

            r2 = r.adjusted(-_LTILE_PAD_PX, -_LTILE_PAD_PX,
                            _LTILE_PAD_PX, _LTILE_PAD_PX)
            for key in self._ltiles:
                level, tx, ty, _band = key
                ds = float(source.level_downsamples[level])
                edge = TILE_SIZE * ds
                if QRectF(tx * edge, ty * edge, edge, edge).intersects(r2):
                    self._stale_ltiles.add(key)
        # pending builders hold tile lists computed before the edit; the
        # next paint re-queues the stale cells
        self._band_build = None
        self._ltile_build = None
        self._warm_job = None
        if self._pyramid is not None and not self._pyramid_dirty \
                and source is not None:
            if self._patch_persistent_tiles(r2, source):
                return
            # Keep using the persistent pyramid: mark only the image tiles
            # the edit touches.  They are re-rendered from geometry on demand
            # and written (with a manifest commit) on Save.  Bulk changes
            # fall back to the live raster path instead.
            pyr = self._pyramid
            fresh = []
            for level in range(len(pyr.level_dimensions)):
                for tx, ty in pyr.level_tiles(level, r2):
                    key = (level, tx, ty)
                    if key not in self._dirty_disk_tiles:
                        fresh.append(key)
            for key in fresh:
                self._dirty_disk_tiles.add(key)
                self._stale_disk_tiles.add(key)
                self._pending_tile_images.pop(key, None)
                old = self._disk_tiles.pop(key, None)
                if old is not None:
                    self._disk_bytes -= int(old.sizeInBytes())
                self._disk_pending.discard(key)
            if fresh:
                # The coordinate state changed; its image representation is
                # re-baked for every level in the background.  Normal edits
                # keep those images in RAM until Save (the committed disk
                # cache stays untouched); bulk edits switch to eager writes
                # with a `pending` manifest.
                if self._combined is not None and self._combined_supported():
                    for key in fresh:
                        self._combined_dirty.add(key)
                        self._combined_pending_images.pop(key, None)
                        old = self._combined_tiles.pop(key, None)
                        if old is not None:
                            self._combined_bytes -= int(old.sizeInBytes())
                        self._combined_pending_loads.discard(key)
                if (not self._dirty_write_mode
                        and len(self._pending_tile_images)
                        + len(self._dirty_disk_tiles)
                        > _PYRAMID_MAX_PENDING_IMAGES):
                    self._switch_to_disk_write(pyr)
                self._schedule_dirty_build()

    def _tile_entries(self, bx: int, by: int) -> tuple:
        """Entries whose bbox reaches this scene tile (scale independent)."""
        if self._vtile_entries is None:
            # a synchronous caller (a real tile build) cannot wait for the
            # idle slicer: finish the index now and drop the partial one
            self._index_job = None
            self._vtile_entries = self._build_tile_index()
        base = self._vtile_entries.get((bx, by), ())
        if not self._big_shapes:
            return base
        rect = QRectF(bx * _VTILE, by * _VTILE, _VTILE, _VTILE)
        rect = rect.adjusted(-_VTILE_PAD, -_VTILE_PAD, _VTILE_PAD, _VTILE_PAD)
        big = tuple(entry for entry in self._big_shapes
                    if entry.rect.intersects(rect))
        return tuple(base) + big if big else base

    def _paint_entries(self, painter: QPainter, entries, stroke_w: float,
                       dot_w: float) -> None:
        """Rasterize annotation entries into a tile painter (scene coords).

        Every shape intersecting the tile is drawn into the PADDED image.
        Deliberately NO clip to the tile rect: with a hard clip the
        boundary pixel row of the image is dropped (raster clip keeps
        pixel centers), and the blit's bilinear sampling then blends
        that row with the transparent pad — a half-transparent 1-px
        strip showed along every tile border.  The blit samples only this
        tile's own core region of each image, so whatever a shape paints
        into the pad margins is never read; adjacent regions are disjoint,
        so nothing is double-painted either.
        """
        # key by (color, fill alpha); two passes — big shapes (spots, regions)
        # under small ones (cells) so fine detail stays on top
        pts_by_key: dict = {}
        big: list = []      # (color, alpha, shapes)
        small: list = []
        n_polys = 0
        for entry in entries:
            center = QPointF(entry.cx, entry.cy)
            alpha = self._fill_alpha_for(entry.obj)
            akey = (entry.color.rgba(), alpha)
            if entry.geom.get("type") == "Point":
                batch = pts_by_key.get(akey)
                if batch is None:
                    pts_by_key[akey] = (entry.color, alpha, [center])
                else:
                    batch[2].append(center)
            else:
                shape = entry.shape  # lazy: built for visible entries only
                gtype = entry.geom.get("type")
                if max(entry.rect.width(), entry.rect.height()) >= 128.0:
                    big.append((entry.color, alpha, shape, gtype))
                else:
                    small.append((entry.color, alpha, shape, gtype))
                n_polys += 1
        stride = max(1, n_polys // _VTILE_POLY_CAP)

        def add_line(path: QPainterPath, poly) -> None:
            if poly.count() < 2:
                return
            first = poly[0]
            path.moveTo(first)
            for i in range(1, poly.count()):
                path.lineTo(poly[i])

        def draw_polys(seq):
            # One QPainterPath per (color, alpha, fill) instead of one draw
            # call per polygon: with thousands of cells per tile the per-shape
            # Python/paint-state overhead, not rasterization, was the cost.
            grouped: dict = {}
            for color, alpha, shape, gtype in (seq[::stride] if stride > 1 else seq):
                filled = gtype in _GEOM_FILL
                k = (color.rgba(), alpha, filled)
                b = grouped.get(k)
                if b is None:
                    b = [color, alpha, filled, QPainterPath()]
                    b[3].setFillRule(Qt.FillRule.WindingFill)
                    grouped[k] = b
                path = b[3]
                if isinstance(shape, list):
                    for poly in shape:
                        path.addPolygon(poly)
                elif gtype == "LineString":
                    add_line(path, shape)
                else:
                    path.addPolygon(shape)
            for color, alpha, filled, path in grouped.values():
                fill = QColor(color)
                fill.setAlpha(alpha)
                line = QColor(color)
                line.setAlpha(230)
                pen = QPen(line)
                pen.setWidthF(stroke_w)
                pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
                painter.setPen(pen)
                painter.setBrush(fill if filled else Qt.BrushStyle.NoBrush)
                painter.drawPath(path)

        draw_polys(big)
        draw_polys(small)
        if dot_w <= 0.0 or not pts_by_key:
            return
        dot_pen = QPen()
        dot_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        dot_pen.setWidthF(dot_w)
        for color, alpha, pts in pts_by_key.values():
            dot_pen.setColor(color)
            painter.setPen(dot_pen)
            painter.drawPoints(pts)

    def _band_placeholder(self, bx: int, by: int, band: int) -> "QImage | None":
        """Same 1024-px cell from a neighbouring zoom band.

        Mirrors the image pyramid's LOD placeholder: the geometry and the
        cell are identical, only the raster resolution differs (bands are 2x
        steps), so a cold band can blit the previous band scaled instead of
        leaving a transparent hole while it rasterizes.
        """
        for d in range(1, _PLACEHOLDER_BANDS + 1):
            for b in (band + d, band - d):
                key = (_VTILE, bx, by, b)
                img = self._vtiles.get(key)
                if img is not None:
                    self._vtiles.move_to_end(key)
                    return img
        return None

    def _level_placeholder(self, level: int, tx: int, ty: int,
                           band: int) -> "QImage | None":
        """Neighbouring-band raster for one image-grid vector tile."""
        for d in range(1, _PLACEHOLDER_BANDS + 1):
            for b in (band + d, band - d):
                key = (level, tx, ty, b)
                img = self._ltiles.get(key)
                if img is not None:
                    self._ltiles.move_to_end(key)
                    return img
        return None

    def _vtile_image(self, bx: int, by: int, scale: float) -> "QImage | None":
        """Render (or fetch cached) one 1024-scene-px tile at the current
        zoom band.  Like map vector tiles: rasterized once, blitted until
        the zoom band changes or the tile leaves the LRU.

        Tiles hold the real vector geometry (fill + outline), so at any
        distance the screen is the image tile plus this vector tile — no
        per-object dot/marker substitution.  During a zoom animation the
        last settled band keeps being blitted; the new band rasterizes once
        when the animation stops.
        """
        scale = self._vtile_band_scale(scale)
        band = _tile_band(scale)
        key = (_VTILE, bx, by, band)
        stale = key in self._stale_vtiles
        if key in self._vtiles and not stale:
            img = self._vtiles[key]
            self._vtiles.move_to_end(key)
            return img
        rs = min(scale, _VTILE_MAX_PX / _VTILE)
        # The image carries PAD on every side: shapes with their centroid in
        # this tile may cross the border by up to _VTILE_PAD scene px, and
        # without the margin their fill/stroke would be clipped at the tile
        # edge (visible as a straight cut through objects at low zooms).
        full = _VTILE + 2 * _VTILE_PAD
        entries = self._tile_entries(bx, by)
        old = self._vtiles.get(key)
        if not entries:
            # empty tiles are the majority at fit; do not allocate or blit
            if old is not None:
                self._vtile_bytes -= old.sizeInBytes()
            if old is not None or key not in self._vtiles:
                self._vtiles[key] = None
                self._vtiles.move_to_end(key)
            self._stale_vtiles.discard(key)
            return None
        img = QImage(max(1, int(full * rs)), max(1, int(full * rs)),
                     QImage.Format.Format_ARGB32)
        img.fill(0)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.scale(rs, rs)
        painter.translate(-(bx * _VTILE - _VTILE_PAD),
                          -(by * _VTILE - _VTILE_PAD))
        self._paint_entries(painter, entries, self._geometry_pen_scene(scale),
                            0.0)
        painter.end()
        nbytes = img.sizeInBytes()
        if old is not None:
            self._vtile_bytes -= old.sizeInBytes()
        self._vtiles[key] = img
        self._vtiles.move_to_end(key)
        self._stale_vtiles.discard(key)
        self._vtile_bytes += nbytes
        while self._vtile_bytes > _VTILE_CACHE_BUDGET and self._vtiles:
            _, old = self._vtiles.popitem(last=False)
            if old is not None:
                self._vtile_bytes -= old.sizeInBytes()
        return img

    def _level_band(self, level: int, scale: float) -> int:
        """Zoom band for one aligned tile, collapsed at the raster cap.

        Above ``_LTILE_MAX_PX`` the raster is identical for every band (the
        scale is clamped), so keying by the raw band would duplicate a full
        raster per notch at deep zooms.  The key collapses to the first band
        at the cap and all higher zooms reuse it.
        """
        band = _tile_band(max(scale, 1e-9))
        source = self._view.slide_source if self._view is not None else None
        if source is None or level < 0 or level >= source.level_count:
            return band
        from .viewport import TILE_SIZE

        edge = TILE_SIZE * float(source.level_downsamples[level])
        if edge <= 0:
            return band
        return min(band, _tile_band(_LTILE_MAX_PX / edge))

    def _patch_entries(self, patch: QRectF) -> list:
        """Non-point entries whose bbox intersects a small patch rectangle.

        Equivalent to filtering ``_level_tile_entries`` by ``patch`` but
        gathers only the centroid buckets around ``patch``: on a coarse tile
        the old code walked tens of thousands of cells in the whole tile for
        every moved object, on every level and twice per store update.
        """
        if self._buckets:
            gather = patch.adjusted(-_BUCKET, -_BUCKET, _BUCKET, _BUCKET)
            entries = [
                entry
                for key in self._bucket_keys(gather, margin=0.0)
                for entry in self._buckets[key]
                if id(entry.obj) not in self._big_ids
            ]
        else:
            entries = [entry for entry in self._shapes
                       if id(entry.obj) not in self._big_ids]
        out = [
            entry for entry in entries
            if not entry.is_point and entry.rect.intersects(patch)
        ]
        if self._big_shapes:
            out.extend(
                entry for entry in self._big_shapes
                if not entry.is_point and entry.rect.intersects(patch)
            )
        return out

    def _level_tile_entries(self, level: int, tx: int, ty: int,
                            edge: float,
                            include_points: bool = False) -> list:
        """Entries whose bbox reaches one IMAGE tile at ``level``.

        The image grid changes with the pyramid level, so this cannot use
        the fixed 1024-px overview index.  Entries are gathered from the
        centroid buckets with a one-bucket margin (a non-big shape is at
        most ``_BUCKET`` wide, so its centroid cannot be farther than that
        from a tile its bbox touches) and then bbox-tested exactly.  Points
        are excluded at detail zooms: they are stamped per frame with a
        screen-constant radius, which a raster tile cannot provide.  The
        persistent overview tiles bake them in instead.
        """
        rect = QRectF(tx * edge, ty * edge, edge, edge)
        if self._buckets:
            gather = rect.adjusted(-_BUCKET, -_BUCKET, _BUCKET, _BUCKET)
            entries = [
                entry
                for key in self._bucket_keys(gather, margin=0.0)
                for entry in self._buckets[key]
                if id(entry.obj) not in self._big_ids
            ]
        else:
            entries = [entry for entry in self._shapes
                       if id(entry.obj) not in self._big_ids]
        if self._big_shapes:
            entries = list(entries) + [
                entry for entry in self._big_shapes
                if entry.rect.intersects(rect)
            ]
        # A point's rect is empty, so intersects() would reject every point.
        # Test its centre with a small pad for the stamped marker instead.
        pad = max(1.0, edge * 0.03)

        def reaches(entry) -> bool:
            if entry.geom.get("type") == "Point":
                return (rect.left() - pad <= entry.cx <= rect.right() + pad
                        and rect.top() - pad <= entry.cy <= rect.bottom() + pad)
            return entry.rect.intersects(rect)

        return [
            entry for entry in entries
            if (include_points or entry.geom.get("type") != "Point")
            and reaches(entry)
        ]

    def _level_tile_image(self, level: int, tx: int, ty: int,
                          scale: float, band: int) -> "QImage | None":
        """Render (or fetch) the vector raster for one IMAGE tile.

        The tile covers exactly ``TILE_SIZE * level_downsample`` scene px,
        the same rectangle the slide's image tile covers, so an image tile
        can never be on screen without its vector counterpart having been
        requested.  The raster is drawn at the display scale (capped at
        ``_LTILE_MAX_PX``) rather than the level's native resolution: deep
        zooms stay crisp even though the underlying image tile is upscaled.
        """
        key = (level, tx, ty, band)
        stale = key in self._stale_ltiles
        if key in self._ltiles and not stale:
            img = self._ltiles[key]
            self._ltiles.move_to_end(key)
            return img
        from .viewport import TILE_SIZE

        source = self._view.slide_source if self._view is not None else None
        if source is None:
            return None
        ds = float(source.level_downsamples[level])
        edge = TILE_SIZE * ds
        entries = self._level_tile_entries(level, tx, ty, edge)
        old = self._ltiles.get(key)
        if not entries:
            if old is not None:
                self._ltile_bytes -= old.sizeInBytes()
            self._ltiles[key] = None
            self._stale_ltiles.discard(key)
            return None
        rs = min(scale, _LTILE_MAX_PX / max(edge, 1e-9))
        rs = max(rs, 1e-9)
        pad_scene = _LTILE_PAD_PX / rs
        full = edge + 2.0 * pad_scene
        px = max(1, int(round(full * rs)))
        rs_img = px / full
        img = QImage(px, px, QImage.Format.Format_ARGB32)
        img.fill(0)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.scale(rs_img, rs_img)
        painter.translate(-(tx * edge - pad_scene),
                          -(ty * edge - pad_scene))
        # Same scene-space pen as the persistent tile: live and disk strokes
        # must have identical thickness at every display scale.
        self._paint_entries(painter, entries, PEN_WIDTH_PX * ds, 0.0)
        painter.end()
        if old is not None:
            self._ltile_bytes -= old.sizeInBytes()
        self._ltiles[key] = img
        self._stale_ltiles.discard(key)
        self._ltile_bytes += img.sizeInBytes()
        while self._ltile_bytes > _LTILE_CACHE_BUDGET and self._ltiles:
            _, old = self._ltiles.popitem(last=False)
            if old is not None:
                self._ltile_bytes -= old.sizeInBytes()
        return img

    def _paint_level_tiles(self, painter: QPainter, exposed: QRectF,
                           scale: float) -> None:
        """Blit the vector tiles that share the IMAGE tile grid.

        This is the detail-zoom path: one vector raster per image tile, so
        a miss is bounded by that tile instead of a whole 1024-px band
        cell.  The lowest (fit) zoom deliberately keeps the flexible
        1024-px band tiles: there a tile aggregates many image tiles and
        the overview needs that aggregation for editing.
        """
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or exposed.isEmpty():
            return
        from .viewport import TILE_SIZE

        level = self._display_level(exposed, scale)
        if level < 0 or level >= source.level_count:
            return
        eff = self._vtile_band_scale(scale)
        band = self._level_band(level, eff)
        ds = float(source.level_downsamples[level])
        edge = TILE_SIZE * ds
        w, h = source.level_dimensions[level]
        ntx = max(1, math.ceil(w / TILE_SIZE))
        nty = max(1, math.ceil(h / TILE_SIZE))
        tx0 = max(0, int(math.floor(exposed.left() / edge)))
        ty0 = max(0, int(math.floor(exposed.top() / edge)))
        tx1 = min(ntx - 1, int(math.floor((exposed.right() - 1e-9) / edge)))
        ty1 = min(nty - 1, int(math.floor((exposed.bottom() - 1e-9) / edge)))
        if tx1 < tx0 or ty1 < ty0:
            return
        missing: list = []
        painter.save()
        painter.resetTransform()
        try:
            for ty in range(ty0, ty1 + 1):
                for tx in range(tx0, tx1 + 1):
                    key = (level, tx, ty, band)
                    if key in self._ltiles:
                        img = self._ltiles[key]
                        if key in self._stale_ltiles:
                            # stale-while-revalidate: the old bitmap still
                            # covers the cell, the builder swaps in the
                            # correct one without a blank frame
                            missing.append((tx, ty))
                        self._ltiles.move_to_end(key)
                        if img is None:
                            continue
                    else:
                        # same image tile, neighbouring band: the vector
                        # counterpart of a coarse-level image placeholder
                        missing.append((tx, ty))
                        img = self._level_placeholder(level, tx, ty, band)
                        if img is None:
                            continue
                    t = QRectF(tx * edge, ty * edge, edge, edge)
                    tl = view.mapFromScene(t.topLeft())
                    br = view.mapFromScene(t.bottomRight())
                    dev = QRectF(int(round(tl.x())), int(round(tl.y())),
                                 int(round(br.x() - tl.x())),
                                 int(round(br.y() - tl.y())))
                    if dev.width() <= 0 or dev.height() <= 0:
                        continue
                    # sample the core, not the pad; the pad only exists so
                    # rasterization keeps the boundary row intact
                    src = QRectF(_LTILE_PAD_PX, _LTILE_PAD_PX,
                                 max(1, img.width() - 2 * _LTILE_PAD_PX),
                                 max(1, img.height() - 2 * _LTILE_PAD_PX))
                    painter.drawImage(dev, img, src)
        finally:
            painter.restore()
        if missing:
            cx = (exposed.left() + exposed.right()) * 0.5
            cy = (exposed.top() + exposed.bottom()) * 0.5

            def _dist(tile: tuple[int, int]) -> float:
                dx = (tile[0] + 0.5) * edge - cx
                dy = (tile[1] + 0.5) * edge - cy
                return dx * dx + dy * dy

            # centre-out: a cold level fills from the middle of the screen
            # instead of leaving a hard "top has vectors, bottom does not"
            # seam while the background builder works through the queue
            missing.sort(key=_dist)
            self._queue_level_build(level, eff, band, missing)

    def _queue_level_build(self, level: int, scale: float, band: int,
                           missing: list) -> None:
        """Register image tiles whose vector raster a paint could not blit."""
        job = self._ltile_build
        if job is not None and job[0] == level and job[2] == band:
            tiles = job[3]
            pending = set(tiles[job[4]:])
            for tile in missing:
                if tile not in pending:
                    tiles.append(tile)
                    pending.add(tile)
            return
        self._ltile_build = [level, scale, band, list(missing), 0, 0.0]
        QTimer.singleShot(0, self._build_level_step)

    def _build_level_step(self) -> None:
        """Rasterize a slice of the pending aligned-tile band.

        Unlike the overview band builder this does not pause for a zoom
        animation: the image itself keeps switching levels while zooming,
        and these tiles are cheap enough to follow it.  A level change drops
        the job; the next paint queues the new level.
        """
        job = self._ltile_build
        if job is None:
            return
        level, scale, band, tiles, i, stamp = job
        if self._view is not None:
            if self._view.zoom_timer_active:
                # let the animation own the frame; the image level is still
                # changing, so building now would rasterize tiles the view
                # is about to leave.  Resume as soon as it settles.
                QTimer.singleShot(30, self._build_level_step)
                return
            cur = max(self._view.transform().m11(), 1e-9)
            if cur < _POLY_MIN_SCALE:
                self._ltile_build = None
                return
            if self._display_level(scale=cur) != level \
                    or self._level_band(level, cur) != band:
                self._ltile_build = None
                return
        deadline = time.perf_counter() + _LTILE_BUILD_BUDGET
        while i < len(tiles):
            tx, ty = tiles[i]
            i += 1
            key = (level, tx, ty, band)
            if key in self._ltiles and key not in self._stale_ltiles:
                continue
            self._level_tile_image(level, tx, ty, scale, band)
            if time.perf_counter() >= deadline:
                break
        job[4] = i
        if i < len(tiles):
            now = time.perf_counter()
            if now - stamp > 0.15:
                job[5] = now
                self.update()
            QTimer.singleShot(5, self._build_level_step)
        else:
            self._ltile_build = None
            self.update()

    def _paint_tiles(self, painter: QPainter, exposed: QRectF, scale: float,
                     points: bool = False) -> None:
        """Draw the vector overlay from the persistent raster pyramid.

        Navigation never rasterizes geometry: it blits image tiles (or the
        nearest ready coarser level scaled) exactly like the photo pyramid.
        """
        if points:
            self._paint_band_tiles(painter, exposed, scale, points=True)
            return
        if self._view is None:
            return
        if (self._combined is None and self._combined_supported()
                and self._pyramid is not None and self._pyramid.complete()):
            # The view returned from a non-default channel/BC mode: pair the
            # combined cache now (it will bake in the background).
            self._reload_combined(self._pyramid)
        if self._combined is not None and self._combined_supported():
            if not self._combined.complete():
                # Strict pre-render: do not show a partially composed layer.
                return
            self._paint_combined_level(painter, exposed, scale)
            return
        level = self._display_level(exposed, scale)
        pyr = self._pyramid
        if pyr is None:
            sidecar = None
            store = self._store
            if store is not None and getattr(store, "slide_path", None):
                sidecar = Path(str(store.slide_path) + SIDECAR_SUFFIX)
            if sidecar is not None and sidecar.is_file():
                # A saved document must never fall back to drawing geometry
                # because pyramid pairing was deferred/failed.  Show nothing
                # until finalize_open pairs the cache.
                return
            # No sidecar at all (annotations not saved yet): only here is an
            # in-memory raster preview allowed.
            if scale >= _POLY_MIN_SCALE and self._view.slide_source is not None:
                self._paint_level_tiles(painter, exposed, scale)
            else:
                self._paint_band_tiles(painter, exposed, scale, points=False)
            return
        if not pyr.complete():
            # Pre-render is not finished: do not reveal a partially baked
            # pyramid that would visibly refine during navigation.  The
            # builder finishes it in the background; _finish_pyramid repaints.
            return
        done = sorted(pyr.done_levels)
        if not done:
            # A sidecar/pyramid exists but the first level is still baking.
            # Do not fall back to geometry rasterization during navigation.
            return
        coarser = [lvl for lvl in done if lvl >= level]
        src = min(coarser) if coarser else max(done)
        self._paint_raster_level(painter, exposed, scale, src)
        # Pre-decode the neighbouring levels for the next zoom step, so a
        # level switch finds decoded images instead of blinking through a
        # proxy.  Never rasterizes geometry.
        for lvl in (src - 1, src + 1):
            if 0 <= lvl < len(pyr.level_dimensions) and pyr.level_done(lvl):
                self._request_pyramid_tiles(lvl, exposed)
        if getattr(self._view, "zoom_timer_active", False):
            target = getattr(self._view, "_zoom_to", None)
            if target:
                from .viewport import SlideItem
                item = getattr(self._view, "slide_item", None)
                if isinstance(item, SlideItem):
                    lvl = item.level_for_scale(max(target, 1e-9))
                    lvl = max(0, min(lvl, len(pyr.level_dimensions) - 1))
                    if lvl != src and pyr.level_done(lvl):
                        self._request_pyramid_tiles(lvl, exposed)

    def _paint_raster_level(self, painter: QPainter, exposed: QRectF,
                            scale: float, level: int) -> None:
        """Blit ready PNGs of ``level``; missing ones use a coarser image."""
        info = self._pyramid_tile_range(level, exposed)
        if info is None:
            return
        _level, edge, ntx, nty, tx0, ty0, tx1, ty1 = info
        view = self._view
        pyr = self._pyramid
        if view is None or pyr is None:
            return
        ready: list[tuple[QRectF, QImage]] = []
        proxies: dict[tuple, tuple[QRectF, QImage]] = {}
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                key = (level, tx, ty)
                cached = key in self._disk_tiles or key in self._pending_tile_images
                if key in self._pending_tile_images:
                    img = self._pending_tile_images[key]
                elif key in self._dirty_disk_tiles or key in self._stale_disk_tiles:
                    img = self._disk_get(level, tx, ty)
                elif key in self._disk_tiles:
                    img = self._disk_tiles.get(key)
                else:
                    self._disk_get(level, tx, ty)  # start background decode
                    img = None
                if img is not None:
                    ready.append((QRectF(tx * edge, ty * edge, edge, edge), img))
                    continue
                if cached and img is None:
                    continue  # empty tile, not a miss
                proxy = self._cached_proxy(level, tx, ty, edge)
                if proxy is not None:
                    pkey, prect, pimg = proxy
                    proxies[pkey] = (prect, pimg)
        painter.save()
        painter.resetTransform()
        try:
            for prect, pimg in proxies.values():
                self._draw_disk_image(painter, prect, pimg)
            for rect, img in ready:
                self._draw_disk_image(painter, rect, img)
        finally:
            painter.restore()
        self._request_pyramid_tiles(level, exposed)

    def _cached_proxy(self, level: int, tx: int, ty: int, edge: float):
        """A decoded coarser tile covering this cell, if one is in RAM."""
        pyr = self._pyramid
        if pyr is None:
            return None
        cx = (tx + 0.5) * edge
        cy = (ty + 0.5) * edge
        for lvl in range(level + 1, len(pyr.level_dimensions)):
            e = pyr.level_edge(lvl)
            if e <= 0:
                continue
            w, h = pyr.level_dimensions[lvl]
            ntx = max(1, (w + pyr.tile_size - 1) // pyr.tile_size)
            nty = max(1, (h + pyr.tile_size - 1) // pyr.tile_size)
            ptx = min(ntx - 1, max(0, int(cx // e)))
            pty = min(nty - 1, max(0, int(cy // e)))
            key = (lvl, ptx, pty)
            if key in self._dirty_disk_tiles or key in self._stale_disk_tiles:
                continue
            img = self._pending_tile_images.get(key)
            if img is None:
                img = self._disk_tiles.get(key)
            if img is not None:
                return key, QRectF(ptx * e, pty * e, e, e), img
        return None

    def _draw_disk_image(self, painter: QPainter, scene_rect: QRectF,
                         img: QImage) -> None:
        view = self._view
        if view is None:
            return
        full = img.width()
        core = max(1, full - 2 * VPAD_PX)
        src = QRectF(VPAD_PX, VPAD_PX, core, core)
        tl = view.mapFromScene(scene_rect.topLeft())
        br = view.mapFromScene(scene_rect.bottomRight())
        dev = QRectF(int(round(tl.x())), int(round(tl.y())),
                     int(round(br.x() - tl.x())),
                     int(round(br.y() - tl.y())))
        if dev.width() > 0 and dev.height() > 0:
            painter.drawImage(dev, img, src)

    def _draw_plain_image(self, painter: QPainter, scene_rect: QRectF,
                          img: QImage) -> None:
        view = self._view
        if view is None:
            return
        source = view.slide_source
        draw_rect = scene_rect
        if source is not None:
            # Same 1-scene-px overlap as SlideItem.paint: photo tiles are
            # inflated to hide fractional border gaps, so an opaque combined
            # tile drawn on the exact rect looked slightly shifted/rescaled
            # when toggling annotations.
            dims = source.dimensions
            draw_rect = scene_rect.adjusted(
                -1.0 if scene_rect.left() > 0 else 0.0,
                -1.0 if scene_rect.top() > 0 else 0.0,
                1.0 if scene_rect.right() < dims[0] else 0.0,
                1.0 if scene_rect.bottom() < dims[1] else 0.0)
        if draw_rect.width() > 0 and draw_rect.height() > 0:
            # Draw in scene coordinates, in the same painter transform as
            # SlideItem.paint.  Mapping through integer mapFromScene() rounded
            # each tile independently and made the layer jump ~1 px when
            # toggling annotations.
            painter.drawImage(draw_rect, img)

    def _combined_loader_get(self) -> _PyramidLoader:
        if self._combined_loader is None:
            self._combined_loader = _PyramidLoader()
            self._combined_loader.tile_ready.connect(self._on_combined_tile)
        return self._combined_loader

    def _cache_combined_tile(self, key: tuple, img: "QImage | None") -> None:
        old = self._combined_tiles.pop(key, None)
        if old is not None:
            self._combined_bytes -= int(old.sizeInBytes())
        self._combined_tiles[key] = img
        if img is not None:
            self._combined_bytes += int(img.sizeInBytes())
        while self._combined_bytes > _COMBINED_CACHE_BUDGET \
                and self._combined_tiles:
            old_key, old = self._combined_tiles.popitem(last=False)
            if old is not None:
                self._combined_bytes -= int(old.sizeInBytes())
            self._combined_pending_loads.discard(old_key)

    def _combined_disk_get(self, level: int, tx: int, ty: int) -> "QImage | None":
        key = (level, tx, ty)
        if key in self._combined_pending_images:
            return self._combined_pending_images[key]
        if key in self._combined_tiles:
            self._combined_tiles.move_to_end(key)
            return self._combined_tiles[key]
        if key in self._combined_pending_loads:
            return None
        combined = self._combined
        if combined is None:
            return None
        if not combined.has_tile(level, tx, ty):
            self._combined_tiles[key] = None
            return None
        self._combined_pending_loads.add(key)
        self._combined_loader_get().request(
            key, combined.tile_path(level, tx, ty))
        return None

    def _queue_update(self) -> None:
        """Coalesce tile-arrival repaints into one per event-loop turn."""
        if self._update_queued:
            return
        self._update_queued = True
        QTimer.singleShot(0, self._flush_update)

    def _flush_update(self) -> None:
        self._update_queued = False
        self.update()

    def _on_combined_tile(self, key: tuple, img: "QImage | None") -> None:
        self._combined_pending_loads.discard(key)
        if key in self._combined_dirty:
            return
        self._cache_combined_tile(key, img)
        self._queue_update()

    def _paint_combined_level(self, painter: QPainter, exposed: QRectF,
                              scale: float) -> None:
        """Blit opaque photo+vector tiles; empty tiles leave the photo visible."""
        level = self._display_level(exposed, scale)
        info = self._pyramid_tile_range(level, exposed)
        if info is None:
            return
        _level, edge, ntx, nty, tx0, ty0, tx1, ty1 = info
        ready: list[tuple[QRectF, QImage]] = []
        proxies: dict[tuple, tuple[QRectF, QImage]] = {}
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                key = (level, tx, ty)
                if key in self._combined_pending_images:
                    img = self._combined_pending_images[key]
                    cached = True
                else:
                    img = self._combined_disk_get(level, tx, ty)
                    cached = key in self._combined_tiles
                if img is not None:
                    ready.append((QRectF(tx * edge, ty * edge, edge, edge), img))
                    continue
                if cached:
                    continue  # empty vector tile: photo underneath is correct
                proxy = self._cached_combined_proxy(level, tx, ty, edge)
                if proxy is not None:
                    pkey, prect, pimg = proxy
                    proxies[pkey] = (prect, pimg)
        for prect, pimg in proxies.values():
            self._draw_plain_image(painter, prect, pimg)
        for rect, img in ready:
            self._draw_plain_image(painter, rect, img)
        # One ring of margin at the visible level (pan hits decoded tiles
        # instead of blinking through proxies) + the neighbouring levels.
        self._request_combined_tiles(level, exposed, ring=True)
        for lvl in (level - 1, level + 1):
            if 0 <= lvl < len(self._combined.level_dimensions) \
                    and self._combined.level_done(lvl):
                self._request_combined_tiles(lvl, exposed)

    def _request_combined_tiles(self, level: int, exposed: QRectF,
                                ring: bool = False) -> None:
        info = self._pyramid_tile_range(level, exposed)
        if info is None:
            return
        _level, _edge, ntx, nty, tx0, ty0, tx1, ty1 = info
        if ring:
            tx0r, ty0r = max(0, tx0 - 1), max(0, ty0 - 1)
            tx1r, ty1r = min(ntx - 1, tx1 + 1), min(nty - 1, ty1 + 1)
        else:
            tx0r, ty0r, tx1r, ty1r = tx0, ty0, tx1, ty1
        for ty in range(ty0r, ty1r + 1):
            for tx in range(tx0r, tx1r + 1):
                self._combined_disk_get(level, tx, ty)

    def _cached_combined_proxy(self, level: int, tx: int, ty: int, edge: float):
        combined = self._combined
        if combined is None:
            return None
        cx = (tx + 0.5) * edge
        cy = (ty + 0.5) * edge
        for lvl in range(level + 1, len(combined.level_dimensions)):
            e = combined.level_edge(lvl)
            if e <= 0:
                continue
            w, h = combined.level_dimensions[lvl]
            ntx = max(1, (w + combined.tile_size - 1) // combined.tile_size)
            nty = max(1, (h + combined.tile_size - 1) // combined.tile_size)
            ptx = min(ntx - 1, max(0, int(cx // e)))
            pty = min(nty - 1, max(0, int(cy // e)))
            key = (lvl, ptx, pty)
            img = self._combined_pending_images.get(key)
            if img is None:
                img = self._combined_tiles.get(key)
            if img is not None:
                return key, QRectF(ptx * e, pty * e, e, e), img
        return None

    def _paint_band_tiles(self, painter: QPainter, exposed: QRectF,
                          scale: float, points: bool = False) -> None:
        pad = _VTILE_PAD
        size = _VTILE
        band = 0
        missing: list = []
        if points:
            eff = scale
        else:
            eff = self._vtile_band_scale(scale)
            band = _tile_band(eff)
        rect = exposed.adjusted(-pad, -pad, pad, pad)
        bx0, by0 = int(rect.left() // size), int(rect.top() // size)
        bx1, by1 = int(rect.right() // size), int(rect.bottom() // size)
        full = size + 2 * _VTILE_PAD
        painter.save()
        painter.resetTransform()
        try:
            for by in range(by0, by1 + 1):
                for bx in range(bx0, bx1 + 1):
                    if points:
                        img = self._points_tile_image(bx, by, scale)
                    else:
                        key = (size, bx, by, band)
                        if key not in self._vtiles:
                            # never rasterize inside a paint: a cold band can
                            # cost hundreds of ms and freeze the window.  The
                            # neighbouring band's raster covers the cell in
                            # the meantime (image-pyramid LOD placeholder).
                            missing.append((bx, by))
                            img = self._band_placeholder(bx, by, band)
                            if img is None:
                                continue
                        elif key in self._stale_vtiles:
                            # the old raster still covers the cell; ask the
                            # builder for the refreshed bitmap
                            missing.append((bx, by))
                            img = self._vtiles[key]
                            self._vtiles.move_to_end(key)
                        else:
                            img = self._vtile_image(bx, by, scale)
                    if img is None:
                        continue  # empty tile: nothing to composite
                    # The crop MUST be derived from the cached image's own
                    # raster scale: the cache key is the zoom BAND, so the
                    # image may predate the current frame's scale - using
                    # the frame scale here made the layer drift (jitter).
                    rs_img = img.width() / full
                    src = QRectF(_VTILE_PAD * rs_img, _VTILE_PAD * rs_img,
                                 size * rs_img, size * rs_img)
                    # Blit in INTEGER device coords: adjacent tiles share the
                    # exact boundary ints, so rasterization can neither leave
                    # a 1-px gap (a background strip at tile borders) nor
                    # double-paint a translucent seam.  Device rects follow
                    # the scene-to-device transform directly, so the content
                    # stays scene-accurate at every frame of a zoom.
                    t = QRectF(bx * size, by * size, size, size)
                    tl = self._view.mapFromScene(t.topLeft())
                    br = self._view.mapFromScene(t.bottomRight())
                    dev = QRectF(int(round(tl.x())), int(round(tl.y())),
                                int(round(br.x() - tl.x())),
                                 int(round(br.y() - tl.y())))
                    painter.drawImage(dev, img, src)
        finally:
            painter.restore()
        if missing:
            # centre-out, exactly like the aligned detail builder: the area
            # under the cursor sharpens first instead of a hard top-to-bottom
            # front crawling across the screen
            cx = exposed.center().x()
            cy = exposed.center().y()

            def _dist(tile: tuple[int, int]) -> float:
                dx = (tile[0] + 0.5) * size - cx
                dy = (tile[1] + 0.5) * size - cy
                return dx * dx + dy * dy

            missing.sort(key=_dist)
            self._queue_band_build(eff, size, band, missing)

    def _queue_band_build(self, scale: float, size: float, band: int,
                          missing: list) -> None:
        """Register tiles a paint could not blit and start/merge the builder."""
        job = self._band_build
        if job is not None and job[0] == scale and job[1] == size \
                and job[2] == band:
            # same band: append tiles that came into view since the job began
            tiles = job[3]
            pending = set(tiles[job[4]:])
            for tile in missing:
                if tile not in pending:
                    tiles.append(tile)
                    pending.add(tile)
            return
        self._band_build = [scale, size, band, list(missing), 0, 0.0]
        QTimer.singleShot(0, self._build_band_step)

    def _build_band_step(self) -> None:
        """Rasterize a slice of the pending band outside the paint path.

        Building inside paint made every chunk force a full viewport repaint
        (slide + GL), which turned a one-second cold band into three seconds
        of jank.  Here chunks only rasterize; the view is refreshed a few
        times per second and once when the band is complete.
        """
        job = self._band_build
        if job is None:
            return
        scale, size, band, tiles, i, stamp = job
        if self._view is not None:
            if self._view.zoom_timer_active:
                # let the animation own the frame; resume when it settles
                QTimer.singleShot(30, self._build_band_step)
                return
            cur = max(self._view.transform().m11(), 1e-9)
            if cur >= _POLY_MIN_SCALE:
                # detail zooms use the image-aligned tiles; the overview
                # band job is stale
                self._band_build = None
                return
            if _tile_band(cur) != band:
                # the view moved to another band: the next paint re-queues
                self._band_build = None
                return
        deadline = time.perf_counter() + _VTILE_BUILD_BUDGET
        while i < len(tiles):
            bx, by = tiles[i]
            i += 1
            key = (size, bx, by, band)
            if key in self._vtiles and key not in self._stale_vtiles:
                continue
            self._vtile_image(bx, by, scale)
            if time.perf_counter() >= deadline:
                break
        job[4] = i
        if i < len(tiles):
            # show the band filling in a few times per second; the paint
            # itself is cheap while tiles are missing, and letting the user
            # see progress beats a long blank wait for the last tile
            now = time.perf_counter()
            if now - stamp > 0.3:
                job[5] = now
                self.update()
            # yield to input and the latency probe between slices
            QTimer.singleShot(5, self._build_band_step)
        else:
            self._band_build = None
            self.update()

    # -- idle warm pyramid ------------------------------------------------

    def _schedule_warm(self, delay_ms: int = _WARM_START_MS) -> None:
        """Start the background pyramid filler after a data change."""
        if self._warm_pending:
            return
        if self._store is None or not self._shapes:
            return
        # a finished/dormant job (hidden view, overview mode without vector
        # rasters) must not block a fresh start: the timer chain is the only
        # driver, and it is re-armed by _warm_step only while it is alive
        self._arm_warm(delay_ms)

    def _arm_warm(self, delay_ms: int) -> None:
        if self._warm_pending:
            return
        self._warm_pending = True
        QTimer.singleShot(delay_ms, self._warm_step)

    # -- persistent pairing with the image tile pyramid --------------------

    def _reload_pyramid(self, force_clean: bool = False) -> None:
        """Pair the overlay with ``<slide>.vectiles`` for the current store.

        The sidecar's mtime/size is the freshness marker: a saved annotation
        store gets a new file and the raster cache is rebuilt.  With no
        sidecar there is nothing canonical to persist, so the old in-memory
        pre-render remains the fallback.

        ``force_clean`` is used after Save (the sidecar now holds every
        edit).  Every other rebuild (recolor, relabel) keeps the dirty flag:
        unsaved in-memory edits are not on disk, so the persistent tiles
        must not replace them until the next save.
        """
        dirty = False if force_clean else self._pyramid_dirty
        defer_style = self._defer_pyramid_style
        self._defer_pyramid_style = False
        self._pyramid = None
        self._combined = None
        self._combined_job = None
        self._combined_pending_images.clear()
        self._combined_dirty.clear()
        self._combined_tiles.clear()
        self._combined_bytes = 0
        self._combined_pending_loads.clear()
        self._patch_queue.clear()
        if self._combined_loader is not None:
            self._combined_loader.clear()
        self._pyramid_fresh = False
        self._pyramid_dirty = dirty
        self._pyramid_job = None
        self._pyramid_errors = 0
        self._pyramid_deferred = False
        self._pyramid_done = 0
        self._pyramid_total = 0
        self._disk_tiles.clear()
        self._disk_bytes = 0
        self._disk_pending.clear()
        self._dirty_disk_tiles.clear()
        self._stale_disk_tiles.clear()
        self._pending_tile_images.clear()
        self._dirty_write_mode = False
        if self._pyramid_loader is not None:
            self._pyramid_loader.clear()
        view = self._view
        store = self._store
        source = view.slide_source if view is not None else None
        if store is None or source is None or not source.level_dimensions:
            return
        slide = getattr(store, "slide_path", None)
        if not slide:
            return
        sidecar = Path(str(slide) + SIDECAR_SUFFIX)
        if not sidecar.is_file():
            return
        try:
            pyr = VectorTilePyramid(
                slide, source.level_dimensions, source.level_downsamples,
                style=self._color_key or "", base_style="")
            style = self._color_key or ""
            if (defer_style and pyr.cached_style() not in (None, style)
                    and pyr.matches_except_style()):
                # complete cache rendered with the colour track the window
                # is about to restore: wait for it instead of rebuilding
                self._pyramid_deferred = True
                return
            pyr.adopt()
            # a finished level whose PNGs were deleted would be a permanent
            # hole: mark it unfinished and let the idle builder fill it
            for level in sorted(pyr.done_levels):
                if not pyr.verify_level(level):
                    pyr.drop_level(level)
        except (OSError, ValueError, TypeError, KeyError):
            # A broken manifest/cache must not break opening the slide; the
            # overlay simply falls back to live rasterization.
            return
        self._pyramid = pyr
        self._pyramid_fresh = pyr.complete()
        self._reload_combined(pyr)

    # -- combined (photo + vector) display pyramid -------------------------

    def _combined_supported(self) -> bool:
        view = self._view
        if view is None or view.slide_source is None:
            return False
        if int(getattr(view, "channel_mode", -1)) != -1:
            return False
        bc = getattr(view, "_bc", (0.0, 0.0, 1.0))
        return tuple(round(float(v), 6) for v in bc) == (0.0, 0.0, 1.0)

    def _combined_style_key(self, color_key: str | None = None) -> str:
        color = (self._color_key or "") if color_key is None else color_key
        return (f"{color}|ch=-1|bc=0,0,1"
                f"|v={COMBINED_VERSION}")

    def _reload_combined(self, pyr: VectorTilePyramid | None) -> None:
        """Pair with ``<slide>.combtiles``: opaque photo+vector tiles."""
        self._combined = None
        self._combined_job = None
        self._combined_pending_images.clear()
        self._combined_dirty.clear()
        self._combined_tiles.clear()
        self._combined_bytes = 0
        self._combined_pending_loads.clear()
        self._patch_queue.clear()
        if pyr is None or not self._combined_supported():
            return
        view = self._view
        source = view.slide_source if view is not None else None
        store = self._store
        slide = getattr(store, "slide_path", None) if store is not None else None
        if source is None or not slide:
            return
        try:
            combined = VectorTilePyramid(
                slide, source.level_dimensions, source.level_downsamples,
                tile_px=256, tile_size=256,
                style=self._combined_style_key(),
                kind="combtiles",
                base_style=self._combined_style_key(""))
            combined.adopt()
        except (OSError, ValueError, TypeError, KeyError):
            return
        self._combined = combined

    def _combined_sig(self) -> str:
        return self._combined_style_key()

    def finalize_open(self) -> None:
        """Resolve deferred pyramid pairing and start the vector bake once.

        Called after the window restored the colour track / view state.  A
        sidecar document must never fall back to drawing geometry because the
        pyramid was left deferred or failed to pair.
        """
        store = self._store
        sidecar = None
        if store is not None:
            slide = getattr(store, "slide_path", None)
            if slide:
                sidecar = Path(str(slide) + SIDECAR_SUFFIX)
        if self._pyramid_deferred or (
                self._pyramid is None and sidecar is not None and sidecar.is_file()):
            self._reload_pyramid()
        self._schedule_warm(0)

    def refresh_pyramid(self) -> None:
        """Re-check the sidecar after Save and rebuild stale tiles."""
        self._reload_pyramid(force_clean=True)
        self._schedule_warm(200)

    def after_save(self) -> None:
        """Persist edits made since the last Save into the tile pyramid.

        Ordinary edits only mark the touched image tiles dirty; this writes
        just those PNGs and commits the manifest signature, so a 77k-object
        pyramid is not thrown away and rebuilt after every Ctrl+S.
        """
        if self._pyramid is None or self._pyramid_dirty:
            self.refresh_pyramid()
            return
        if self._patch_queue:
            self._drain_patch_queue()
        pyr = self._pyramid
        levels: set[int] = set()
        ok = True
        try:
            pyr.begin_pending()
        except (OSError, ValueError):
            pass
        pending = list(self._pending_tile_images.items())
        self._pending_tile_images.clear()
        vec_imgs: dict[tuple, "QImage | None"] = dict(pending)
        for key, img in pending:
            if not self._write_tile_image(pyr, key, img):
                ok = False
                self._pending_tile_images[key] = img
            else:
                levels.add(key[0])
        for level, tx, ty in sorted(self._dirty_disk_tiles):
            key = (level, tx, ty)
            try:
                img = self._render_pyramid_tile(level, tx, ty)
            except Exception:
                ok = False
                continue
            vec_imgs[key] = img
            if not self._write_tile_image(pyr, key, img):
                ok = False
            else:
                levels.add(level)
        combined = self._combined
        if combined is not None and self._combined_supported():
            combined_levels: set[int] = set()
            combined_ok = True
            try:
                combined.begin_pending()
            except (OSError, ValueError):
                pass
            for key, img in list(self._combined_pending_images.items()):
                if self._write_combined_image(key, img):
                    combined_levels.add(key[0])
                else:
                    combined_ok = False
            for key in list(self._combined_dirty):
                level, tx, ty = key
                vec = vec_imgs.get(key)
                if vec is None and key not in vec_imgs:
                    try:
                        vec = pyr.load_tile(level, tx, ty)
                    except Exception:
                        vec = None
                cimg = (self._compose_combined(level, tx, ty, vec)
                        if vec is not None else None)
                if self._write_combined_image(key, cimg):
                    combined_levels.add(level)
                else:
                    combined_ok = False
            try:
                for level in combined_levels:
                    combined.refresh_counts(level)
                if (combined_ok and not self._combined_dirty
                        and not self._combined_pending_images):
                    combined.commit_annotations()
            except (OSError, ValueError):
                combined_ok = False
            if combined_ok:
                self._combined_dirty.clear()
        try:
            for level in levels:
                pyr.refresh_counts(level)
            if ok and not self._dirty_disk_tiles and not self._pending_tile_images:
                pyr.commit_annotations()
            else:
                ok = False
        except (OSError, ValueError):
            ok = False
        if ok:
            self._dirty_disk_tiles.clear()
            self._dirty_write_mode = False
        self._stale_disk_tiles.clear()
        self.update()

    def _switch_to_disk_write(self, pyr) -> None:
        """Fall back to eager disk writes for very large edits."""
        if self._dirty_write_mode:
            return
        self._dirty_write_mode = True
        try:
            pyr.begin_pending()
        except (OSError, ValueError):
            pass
        for key, img in list(self._pending_tile_images.items()):
            if self._write_tile_image(pyr, key, img):
                self._pending_tile_images.pop(key, None)
        for key, img in list(self._combined_pending_images.items()):
            if self._write_combined_image(key, img):
                self._combined_pending_images.pop(key, None)

    def _write_tile_image(self, pyr, key: tuple, img: "QImage | None") -> bool:
        level, tx, ty = key
        try:
            if img is None:
                try:
                    pyr.tile_path(level, tx, ty).unlink()
                except OSError:
                    pass
            else:
                pyr.save_tile(level, tx, ty, img)
        except Exception:
            return False
        self._cache_disk_tile(key, img)
        self._dirty_disk_tiles.discard(key)
        self._stale_disk_tiles.discard(key)
        return True

    def _write_combined_image(self, key: tuple,
                              img: "QImage | None") -> bool:
        combined = self._combined
        if combined is None:
            return True
        level, tx, ty = key
        try:
            combined.begin_pending()
            if img is None:
                try:
                    combined.tile_path(level, tx, ty).unlink()
                except OSError:
                    pass
            else:
                combined.save_tile(level, tx, ty, img)
        except Exception:
            return False
        self._cache_combined_tile(key, img)
        self._combined_dirty.discard(key)
        self._combined_pending_images.pop(key, None)
        return True

    def _schedule_patch_job(self) -> None:
        if self._patch_job_scheduled or not self._patch_queue:
            return
        self._patch_job_scheduled = True
        # Give the edit a quiet moment first: patching dense coarse tiles is
        # still a QPainter call, and it must not compete with the user's
        # immediate zoom/pan after releasing the object.
        QTimer.singleShot(400, self._patch_step)

    def _patch_step(self) -> None:
        self._patch_job_scheduled = False
        if not self._patch_queue or self._pyramid is None:
            return
        view = self._view
        if view is not None and (view.zoom_timer_active or view.interacting):
            self._patch_job_scheduled = True
            QTimer.singleShot(200, self._patch_step)
            return
        if time.perf_counter() - self._paint_stamp < 0.25:
            self._patch_job_scheduled = True
            QTimer.singleShot(120, self._patch_step)
            return
        key = next(iter(self._patch_queue))
        rect = self._patch_queue.pop(key)
        level, tx, ty = key
        ok = self._patch_vector_tile(level, tx, ty, rect)
        if ok and self._combined is not None and self._combined_supported():
            ok = self._patch_combined_tile(level, tx, ty, rect)
        if not ok:
            self._dirty_disk_tiles.add(key)
            self._stale_disk_tiles.add(key)
            if self._combined is not None:
                self._combined_dirty.add(key)
            self._schedule_dirty_build()
            return
        # Only the on-screen level needs a repaint; updating for an off-screen
        # level bumped _paint_stamp and made every queued patch wait another
        # ~0.3 s (the whole idle queue took 3-4 s after one move).
        if level == self._display_level(self._visible_exposed(None)):
            self.update()
        if self._patch_queue:
            self._patch_job_scheduled = True
            QTimer.singleShot(40, self._patch_step)

    def _drain_patch_queue(self) -> None:
        while self._patch_queue:
            key = next(iter(self._patch_queue))
            rect = self._patch_queue.pop(key)
            level, tx, ty = key
            self._patch_vector_tile(level, tx, ty, rect)
            if self._combined is not None and self._combined_supported():
                self._patch_combined_tile(level, tx, ty, rect)

    def _schedule_dirty_build(self) -> None:
        if self._dirty_job_scheduled or not self._dirty_disk_tiles:
            return
        self._dirty_job_scheduled = True
        QTimer.singleShot(0, self._build_dirty_step)

    def _build_dirty_step(self) -> None:
        """Re-bake dirty tiles for every level in small GUI slices.

        After a vector state change its image representation must catch up on
        all pyramid levels, not lazily when the user navigates there.  The
        manifest stays ``pending`` until Save, so unsaved tiles are never
        mistaken for a committed cache after a crash.
        """
        self._dirty_job_scheduled = False
        pyr = self._pyramid
        if pyr is None or not self._dirty_disk_tiles:
            return
        levels: set[int] = set()
        deadline = time.perf_counter() + 0.02
        failed = False
        while self._dirty_disk_tiles and time.perf_counter() < deadline:
            key = next(iter(self._dirty_disk_tiles))
            level, tx, ty = key
            try:
                img = self._render_pyramid_tile(level, tx, ty)
                combined_img = None
                has_combined = (self._combined is not None
                                and self._combined_supported()
                                and key in self._combined_dirty)
                if has_combined:
                    combined_img = (
                        self._compose_combined(level, tx, ty, img)
                        if img is not None else None)
                if self._dirty_write_mode:
                    if not self._write_tile_image(pyr, key, img):
                        failed = True
                        break
                    if has_combined:
                        self._write_combined_image(key, combined_img)
                    levels.add(level)
                else:
                    self._pending_tile_images[key] = img
                    if has_combined:
                        self._combined_pending_images[key] = combined_img
                        self._combined_dirty.discard(key)
                        self._combined_tiles.pop(key, None)
                    self._dirty_disk_tiles.discard(key)
                    self._stale_disk_tiles.discard(key)
                    levels.add(level)
            except Exception:
                failed = True
                break
        if levels:
            if self._dirty_write_mode:
                try:
                    for level in levels:
                        pyr.refresh_counts(level)
                        if self._combined is not None:
                            self._combined.refresh_counts(level)
                except (OSError, ValueError):
                    pass
            self.update()
        if failed:
            return
        if self._dirty_disk_tiles:
            self._dirty_job_scheduled = True
            QTimer.singleShot(20, self._build_dirty_step)

    def _pyramid_loader_get(self) -> _PyramidLoader:
        if self._pyramid_loader is None:
            self._pyramid_loader = _PyramidLoader()
            self._pyramid_loader.tile_ready.connect(self._on_pyramid_tile)
        return self._pyramid_loader

    def _pyramid_level_ready(self, level: int) -> bool:
        pyr = self._pyramid
        return (pyr is not None and not self._pyramid_dirty
                and 0 <= level < len(pyr.level_dimensions)
                and pyr.level_done(level))

    def _pyramid_paints_points(self) -> bool:
        """True when the disk tile for the current level already has dots."""
        pyr = self._pyramid
        view = self._view
        if pyr is None or view is None or self._pyramid_dirty:
            return False
        level = view.current_level
        return self._pyramid_level_ready(level) \
            and pyr.include_points(level, _POLY_MIN_SCALE)

    def _cache_disk_tile(self, key: tuple, img: "QImage | None") -> None:
        old = self._disk_tiles.pop(key, None)
        if old is not None:
            self._disk_bytes -= int(old.sizeInBytes())
        self._disk_tiles[key] = img
        if img is not None:
            self._disk_bytes += int(img.sizeInBytes())
        while self._disk_bytes > _PYRAMID_CACHE_BUDGET and self._disk_tiles:
            old_key, old = self._disk_tiles.popitem(last=False)
            if old is not None:
                self._disk_bytes -= int(old.sizeInBytes())
            self._disk_pending.discard(old_key)

    def _disk_get(self, level: int, tx: int, ty: int) -> "QImage | None":
        """Decoded tile from the memory cache, or start a background load."""
        key = (level, tx, ty)
        if key in self._pending_tile_images:
            return self._pending_tile_images[key]
        stale = key in self._stale_disk_tiles
        if key in self._disk_tiles and not stale:
            self._disk_tiles.move_to_end(key)
            return self._disk_tiles[key]
        if key in self._dirty_disk_tiles or stale:
            # A vector state change is waiting for its image re-bake.  Never
            # rasterize geometry inside paint/navigation: return the stale
            # decoded image (or None) and let _build_dirty_step produce the
            # new image off the critical path.
            return self._disk_tiles.get(key)
        if key in self._disk_pending:
            return None
        pyr = self._pyramid
        if pyr is None:
            return None
        if not pyr.has_tile(level, tx, ty):
            # a completed level omits only truly empty tiles
            self._disk_tiles[key] = None
            return None
        self._disk_pending.add(key)
        self._pyramid_loader_get().request(key, pyr.tile_path(level, tx, ty))
        return None

    def _on_pyramid_tile(self, key: tuple, img: "QImage | None") -> None:
        self._disk_pending.discard(key)
        if key in self._dirty_disk_tiles:
            return  # a worker loaded the old PNG; geometry is newer
        if self._pyramid is None:
            return
        if img is None and len(key) >= 3:
            # A tile that exists on disk but cannot be decoded (truncated by
            # a crash/antivirus) used to be cached as "empty" forever while
            # the level still counted as done.  Drop the bad PNG and rebuild.
            level, tx, ty = key[0], key[1], key[2]
            try:
                self._pyramid.tile_path(level, tx, ty).unlink()
            except OSError:
                pass
            try:
                self._pyramid.drop_level(level)
            except (OSError, ValueError, TypeError):
                pass
            self._pyramid_job = None
            self._schedule_warm(500)
        self._cache_disk_tile(key, img)
        self._queue_update()

    def _note_pyramid_progress(self) -> None:
        cb = self.on_pyramid_progress
        if cb is None:
            return
        now = time.perf_counter()
        if now - self._pyramid_note_at < 0.4:
            return
        self._pyramid_note_at = now
        total = max(self._pyramid_total, self._pyramid_done)
        cb(self._pyramid_done, total)

    def _build_pyramid_job(self, pyr: VectorTilePyramid) -> "list | None":
        """Levels in usefulness order: on screen, base, coarser, detail.

        The level the user is looking at comes first, so the very next open
        already has its rasters; the base follows, and only then the coarser
        levels.  Finer detail levels (the expensive ones: thousands of tiles)
        come last.
        """
        base = pyr.base_level(_POLY_MIN_SCALE)
        count = len(pyr.level_dimensions)
        current = base
        if self._view is not None:
            current = self._display_level()
        order: list[int] = []
        for level in ([current, base] + list(range(base + 1, count))
                      + list(range(base - 1, -1, -1))):
            if level not in order:
                order.append(level)
        bounds = QRectF(self._bounds)
        cx = bounds.center().x()
        cy = bounds.center().y()
        levels: list = []
        total = 0
        for level in order:
            if pyr.level_done(level):
                continue
            tiles = pyr.level_tiles(level, bounds)
            edge = pyr.level_edge(level)
            tiles.sort(key=lambda t: ((t[0] + 0.5) * edge - cx) ** 2
                       + ((t[1] + 0.5) * edge - cy) ** 2)
            levels.append((level, tiles))
            total += len(tiles)
        if not levels:
            return None
        self._pyramid_done = 0
        self._pyramid_total = total
        return [levels, 0, 0, 0]

    def _render_pyramid_tile(self, level: int, tx: int,
                             ty: int) -> "QImage | None":
        """Rasterize one image-grid tile for the persistent pyramid."""
        from .viewport import TILE_SIZE

        source = self._view.slide_source if self._view is not None else None
        if source is None or level < 0 or level >= source.level_count:
            return None
        edge = TILE_SIZE * float(source.level_downsamples[level])
        # Points are stamped live (screen-constant radius); a level tile must
        # not bake them or they would change size at the next zoom.
        include_points = False
        entries = self._level_tile_entries(level, tx, ty, edge,
                                           include_points=include_points)
        if not entries:
            return None
        rs = VTILE_PX / edge
        pad_scene = VPAD_PX / rs
        side = VTILE_PX + 2 * VPAD_PX
        img = QImage(side, side, QImage.Format.Format_ARGB32)
        img.fill(0)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.scale(rs, rs)
        painter.translate(-(tx * edge - pad_scene),
                          -(ty * edge - pad_scene))
        self._paint_entries(
            painter, entries, PEN_WIDTH_PX * edge / TILE_SIZE, 0.0)
        painter.end()
        return img

    def _pyramid_step(self) -> None:
        """Fill the persistent pyramid in idle slices, visible level first."""
        self._warm_pending = False
        view = self._view
        pyr = self._pyramid
        if view is None or pyr is None or self._store is None \
                or not self._shapes:
            return
        if not view.is_ready or view.zoom_timer_active:
            self._arm_warm(120)
            return
        if self._band_build is not None or self._ltile_build is not None:
            self._arm_warm(_WARM_PAUSE_MS)
            return
        now = time.perf_counter()
        if now - self._paint_stamp < _WARM_IDLE_S:
            self._arm_warm(150)
            return
        deadline = now + _WARM_BUDGET
        if self._shape_prime_pos < len(self._shapes):
            while self._shape_prime_pos < len(self._shapes) \
                    and time.perf_counter() < deadline:
                _ = self._shapes[self._shape_prime_pos].shape
                self._shape_prime_pos += 1
            if self._shape_prime_pos < len(self._shapes):
                self._arm_warm(_WARM_PAUSE_MS)
                return
        job = self._pyramid_job
        if job is None:
            job = self._build_pyramid_job(pyr)
            if job is None:
                self._finish_pyramid(pyr)
                return
            self._pyramid_job = job
        levels, li, ti, done = job
        deadline = time.perf_counter() + max(_WARM_BUDGET, 0.05)
        while li < len(levels):
            level, tiles = levels[li]
            while ti < len(tiles) and time.perf_counter() < deadline:
                tx, ty = tiles[ti]
                ti += 1
                if not pyr.has_tile(level, tx, ty):
                    # always rasterize from the geometry: downsampling a
                    # coarser level would thin the outlines and make the
                    # persisted layer fade relative to the live one
                    img = self._render_pyramid_tile(level, tx, ty)
                    if img is not None:
                        try:
                            pyr.save_tile(level, tx, ty, img)
                            self._pyramid_errors = 0
                        except OSError:
                            self._pyramid_errors += 1
                            if self._pyramid_errors >= 4:
                                # the cache is not writable: stop writing and
                                # reuse the in-memory bands instead of
                                # hammering the disk on every idle slice
                                self._pyramid_dirty = True
                                self._pyramid_job = None
                                return
                        self._disk_tiles.pop((level, tx, ty), None)
                done += 1
            if ti < len(tiles):
                job[2] = ti
                job[3] = done
                self._pyramid_done = done
                self._note_pyramid_progress()
                self._arm_warm(_WARM_PAUSE_MS)
                return
            pyr.mark_level_done(level)
            li += 1
            ti = 0
            job[1] = li
            job[2] = 0
            job[3] = done
            self._pyramid_done = done
            self._note_pyramid_progress()
        self._pyramid_job = None
        self._pyramid_done = done
        self._finish_pyramid(pyr)

    def _build_combined_job(self, combined: VectorTilePyramid) -> "list | None":
        pyr = self._pyramid
        if pyr is None:
            return None
        base = combined.base_level(_POLY_MIN_SCALE)
        count = len(combined.level_dimensions)
        current = self._display_level() if self._view is not None else base
        order: list[int] = []
        for level in ([current, base] + list(range(base + 1, count))
                      + list(range(base - 1, -1, -1))):
            if level not in order:
                order.append(level)
        bounds = QRectF(self._bounds)
        cx = bounds.center().x()
        cy = bounds.center().y()
        levels: list = []
        total = 0
        for level in order:
            if combined.level_done(level):
                continue
            edge = combined.level_edge(level)
            tiles = [ (tx, ty) for tx, ty in combined.level_tiles(level)
                      if pyr.has_tile(level, tx, ty) ]
            tiles.sort(key=lambda t: ((t[0] + 0.5) * edge - cx) ** 2
                       + ((t[1] + 0.5) * edge - cy) ** 2)
            levels.append((level, tiles))
            total += len(tiles)
        if not levels:
            return None
        self._pyramid_done = 0
        self._pyramid_total = total
        return [levels, 0, 0, 0]

    def _combined_step(self) -> None:
        """Compose opaque photo+vector tiles after the vector bake is ready."""
        self._warm_pending = False
        view = self._view
        combined = self._combined
        pyr = self._pyramid
        if view is None or combined is None or pyr is None:
            return
        if not pyr.complete():
            self._arm_warm(120)
            return
        if not view.is_ready or view.zoom_timer_active:
            self._arm_warm(120)
            return
        job = self._combined_job
        if job is None:
            job = self._build_combined_job(combined)
            if job is None:
                self.update()
                return
            self._combined_job = job
        levels, li, ti, done = job
        deadline = time.perf_counter() + max(_WARM_BUDGET, 0.05)
        while li < len(levels):
            level, tiles = levels[li]
            while ti < len(tiles) and time.perf_counter() < deadline:
                tx, ty = tiles[ti]
                ti += 1
                vec = pyr.load_tile(level, tx, ty)
                if vec is not None:
                    img = self._compose_combined(level, tx, ty, vec)
                    if img is not None:
                        try:
                            combined.save_tile(level, tx, ty, img)
                        except OSError:
                            self._combined_job = None
                            return
                        self._combined_tiles.pop((level, tx, ty), None)
                done += 1
            if ti < len(tiles):
                job[2] = ti
                job[3] = done
                self._pyramid_done = done
                self._note_pyramid_progress()
                self._arm_warm(_WARM_PAUSE_MS)
                return
            combined.mark_level_done(level)
            li += 1
            ti = 0
            job[1] = li
            job[2] = 0
            job[3] = done
            self._pyramid_done = done
            self._note_pyramid_progress()
        self._combined_job = None
        self._pyramid_done = done
        total = max(self._pyramid_total, done)
        self._pyramid_total = total
        if combined.complete():
            cb = self.on_pyramid_progress
            if cb is not None:
                cb(total, total)
        self.update()

    def _compose_combined(self, level: int, tx: int, ty: int,
                          vector_img: QImage) -> "QImage | None":
        from .viewport import TILE_SIZE

        view = self._view
        source = view.slide_source if view is not None else None
        if source is None:
            return None
        edge = TILE_SIZE * float(source.level_downsamples[level])
        try:
            base = source.read_region((tx * edge, ty * edge), level,
                                      (TILE_SIZE, TILE_SIZE), -1)
        except Exception:
            return None
        if base is None or base.size == 0:
            return None
        h, w = base.shape[:2]
        base_img = QImage(base.data, w, h, w * 4,
                          QImage.Format.Format_RGBA8888).copy()
        out = QImage(TILE_SIZE, TILE_SIZE,
                     QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(0)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.drawImage(0, 0, base_img)
        full = vector_img.width()
        core = max(1, full - 2 * VPAD_PX)
        p.drawImage(QRectF(0, 0, TILE_SIZE, TILE_SIZE), vector_img,
                    QRectF(VPAD_PX, VPAD_PX, core, core))
        p.end()
        return out

    def _finish_pyramid(self, pyr: VectorTilePyramid) -> None:
        if not pyr.complete():
            return
        self._pyramid_fresh = True
        total = max(self._pyramid_total, self._pyramid_done)
        self._pyramid_total = total
        self._pyramid_done = total
        cb = self.on_pyramid_progress
        if cb is not None:
            cb(total, total)
        # The vector bake is done: now compose the opaque display tiles.
        self._arm_warm(0)
        self.update()

    def _pyramid_tile_range(self, level: int, exposed: QRectF):
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or level < 0 or level >= source.level_count:
            return None
        from .viewport import TILE_SIZE

        ds = float(source.level_downsamples[level])
        edge = TILE_SIZE * ds
        w, h = source.level_dimensions[level]
        ntx = max(1, math.ceil(w / TILE_SIZE))
        nty = max(1, math.ceil(h / TILE_SIZE))
        tx0 = max(0, int(math.floor(exposed.left() / edge)))
        ty0 = max(0, int(math.floor(exposed.top() / edge)))
        tx1 = min(ntx - 1, int(math.floor((exposed.right() - 1e-9) / edge)))
        ty1 = min(nty - 1, int(math.floor((exposed.bottom() - 1e-9) / edge)))
        if tx1 < tx0 or ty1 < ty0:
            return None
        return level, edge, ntx, nty, tx0, ty0, tx1, ty1

    def _request_pyramid_tiles(self, level: int, exposed: QRectF) -> None:
        info = self._pyramid_tile_range(level, exposed)
        if info is None:
            return
        _level, _edge, ntx, nty, tx0, ty0, tx1, ty1 = info
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                self._disk_get(level, tx, ty)
        # one ring of margin outside the viewport
        for ty in range(max(0, ty0 - 1), min(nty - 1, ty1 + 1) + 1):
            for tx in range(max(0, tx0 - 1), min(ntx - 1, tx1 + 1) + 1):
                if tx0 <= tx <= tx1 and ty0 <= ty <= ty1:
                    continue
                if (level, tx, ty) in self._dirty_disk_tiles:
                    continue  # do not rasterize off-screen edits synchronously
                self._disk_get(level, tx, ty)

    def _pyramid_visible_ready(self, level: int, exposed: QRectF) -> bool:
        info = self._pyramid_tile_range(level, exposed)
        if info is None:
            return True
        _level, _edge, _ntx, _nty, tx0, ty0, tx1, ty1 = info
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                key = (level, tx, ty)
                if key in self._stale_disk_tiles:
                    return False
                if key not in self._disk_tiles:
                    return False
        return True

    def _paint_pyramid_tiles(self, painter: QPainter, exposed: QRectF,
                             scale: float) -> None:
        """Blit persistent PNGs; a missing tile loads in the background."""
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or exposed.isEmpty():
            return
        from .viewport import TILE_SIZE

        level = self._display_level(exposed, scale)
        if level < 0 or level >= source.level_count:
            return
        ds = float(source.level_downsamples[level])
        edge = TILE_SIZE * ds
        w, h = source.level_dimensions[level]
        ntx = max(1, math.ceil(w / TILE_SIZE))
        nty = max(1, math.ceil(h / TILE_SIZE))
        tx0 = max(0, int(math.floor(exposed.left() / edge)))
        ty0 = max(0, int(math.floor(exposed.top() / edge)))
        tx1 = min(ntx - 1, int(math.floor((exposed.right() - 1e-9) / edge)))
        ty1 = min(nty - 1, int(math.floor((exposed.bottom() - 1e-9) / edge)))
        if tx1 < tx0 or ty1 < ty0:
            return
        painter.save()
        painter.resetTransform()
        try:
            for ty in range(ty0, ty1 + 1):
                for tx in range(tx0, tx1 + 1):
                    img = self._disk_get(level, tx, ty)
                    if img is None:
                        continue
                    full = img.width()
                    pad = VPAD_PX
                    core = max(1, full - 2 * pad)
                    src = QRectF(pad, pad, core, core)
                    t = QRectF(tx * edge, ty * edge, edge, edge)
                    tl = view.mapFromScene(t.topLeft())
                    br = view.mapFromScene(t.bottomRight())
                    dev = QRectF(int(round(tl.x())), int(round(tl.y())),
                                 int(round(br.x() - tl.x())),
                                 int(round(br.y() - tl.y())))
                    if dev.width() <= 0 or dev.height() <= 0:
                        continue
                    painter.drawImage(dev, img, src)
            # one ring of margin outside the viewport, so a pan finds its
            # tiles decoded; requests only, nothing is drawn off-screen
            for ty in range(max(0, ty0 - 1), min(nty - 1, ty1 + 1) + 1):
                for tx in range(max(0, tx0 - 1), min(ntx - 1, tx1 + 1) + 1):
                    if tx0 <= tx <= tx1 and ty0 <= ty <= ty1:
                        continue
                    if (level, tx, ty) in self._dirty_disk_tiles:
                        continue
                    self._disk_get(level, tx, ty)
        finally:
            painter.restore()

    def _warm_bands(self) -> list[int]:
        """Every overview band, from the detail boundary to the fit band.

        The pyramid is pre-rendered on purpose: zooming must only blit
        rasters, never rasterize geometry.  Band -2 is first because it is
        the band a zoom-out from the detail view lands on, and it is the
        most expensive one (hundreds of small polygons per cell); the deeper
        bands are cheap and follow.
        """
        view = self._view
        source = view.slide_source if view is not None else None
        vp = view.viewport() if view is not None else None
        if source is None or vp is None or vp.width() < 10 or vp.height() < 10:
            return []
        w, h = source.dimensions
        if w <= 0 or h <= 0:
            return []
        fit = min(vp.width() / w, vp.height() / h) * 0.98
        fit_band = _tile_band(max(fit, 1e-9))
        lo = max(min(fit_band - 1, -2), -12)
        top = _tile_band(_POLY_MIN_SCALE)
        if top < lo:
            return []
        bands = list(range(lo, top + 1))
        if len(bands) > _WARM_MAX_BANDS:
            bands = sorted(bands, key=lambda b: abs(b - top))[:_WARM_MAX_BANDS]
        # boundary first, then toward the fit band
        bands.sort(key=lambda b: (abs(b - top), b))
        return bands

    def _ensure_index_step(self, deadline: float) -> bool:
        """Advance the tile-index build within the warm budget."""
        if self._vtile_entries is not None:
            return True
        job = self._index_job
        if job is None:
            job = [iter(tuple(self._shapes)), {}]
            self._index_job = job
        it, index = job
        while time.perf_counter() < deadline:
            try:
                entry = next(it)
            except StopIteration:
                self._vtile_entries = index
                self._index_job = None
                return True
            if id(entry.obj) in self._big_ids:
                continue
            for key in self._entry_tile_keys(entry):
                bucket_list = index.get(key)
                if bucket_list is None:
                    index[key] = [entry]
                else:
                    bucket_list.append(entry)
        return False

    def _warm_tiles(self, band: int,
                    region: QRectF | None = None) -> list[tuple[int, int]]:
        """Uncached 1024-px cells of one band, centre-out.

        ``region`` restricts the list to tiles a viewport (plus margin)
        touches: that pass runs first for every band, so the area the user
        is actually looking at is warm before the off-screen remainder.
        """
        if self._vtile_entries is None:
            return []
        exposed = self._visible_exposed(None)
        if exposed.isEmpty():
            exposed = self._bounds
        cx = exposed.center().x()
        cy = exposed.center().y()
        tiles = [
            key for key in self._vtile_entries
            if (_VTILE, key[0], key[1], band) not in self._vtiles
        ]
        if region is not None:
            tiles = [
                t for t in tiles
                if QRectF(t[0] * _VTILE, t[1] * _VTILE,
                          _VTILE, _VTILE).intersects(region)
            ]
        tiles.sort(key=lambda t: ((t[0] + 0.5) * _VTILE - cx) ** 2
                   + ((t[1] + 0.5) * _VTILE - cy) ** 2)
        return tiles

    def _warm_queue(self) -> list[tuple]:
        """Flat work list: viewport cells of every band first, then the rest.

        The whole screen is covered for all overview bands before any
        off-screen cell is rendered, so whichever notch the wheel takes is
        already warm on the visible area.  The off-screen remainder follows
        band by band (boundary band first).
        """
        bands = self._warm_bands()
        if not bands:
            return []
        exposed = self._visible_exposed(None)
        queue: list[tuple] = []
        seen: dict[int, set] = {}
        if exposed.isEmpty():
            # the viewport currently shows no annotated area: still
            # pre-render the whole pyramid, from the data centre out
            for band in bands:
                queue.extend((band, bx, by) for bx, by in self._warm_tiles(band))
            return queue
        # one scene tile of margin: the viewport plus whatever scrolls in
        margin = _VTILE
        region = exposed.adjusted(-margin, -margin, margin, margin)
        for band in bands:
            visible = self._warm_tiles(band, region)
            seen[band] = set(visible)
            queue.extend((band, bx, by) for bx, by in visible)
        for band in bands:
            rest = [t for t in self._warm_tiles(band) if t not in seen[band]]
            queue.extend((band, bx, by) for bx, by in rest)
        return queue

    def _warm_detail_queue(self) -> list[tuple]:
        """Current detail level around the viewport, one screen of margin.

        Detail rasters cannot all live in memory (level 0 alone is ~1.5k
        image tiles at up to 1024 px), so the pre-render keeps a warm belt
        around the visible area instead: panning and the next notch find
        their rasters ready, while memory stays bounded.
        """
        view = self._view
        source = view.slide_source if view is not None else None
        if source is None or view is None:
            return []
        cur = max(view.transform().m11(), 1e-9)
        if cur < _POLY_MIN_SCALE:
            return []
        level = self._display_level(scale=cur)
        if level < 0 or level >= source.level_count:
            return []
        band = self._level_band(level, self._vtile_band_scale(cur))
        from .viewport import TILE_SIZE

        ds = float(source.level_downsamples[level])
        edge = TILE_SIZE * ds
        width, height = source.level_dimensions[level]
        ntx = max(1, math.ceil(width / TILE_SIZE))
        nty = max(1, math.ceil(height / TILE_SIZE))
        exposed = self._visible_exposed(None)
        if exposed.isEmpty():
            return []
        margin_x = exposed.width() * 0.5
        margin_y = exposed.height() * 0.5
        ring = exposed.adjusted(-margin_x, -margin_y, margin_x, margin_y)
        tx0 = max(0, int(math.floor(ring.left() / edge)))
        ty0 = max(0, int(math.floor(ring.top() / edge)))
        tx1 = min(ntx - 1, int(math.floor(ring.right() / edge)))
        ty1 = min(nty - 1, int(math.floor(ring.bottom() / edge)))
        cx = exposed.center().x()
        cy = exposed.center().y()
        cells = [
            (tx, ty)
            for ty in range(ty0, ty1 + 1)
            for tx in range(tx0, tx1 + 1)
            if (level, tx, ty, band) not in self._ltiles
            or (level, tx, ty, band) in self._stale_ltiles
        ]
        cells.sort(key=lambda t: ((t[0] + 0.5) * edge - cx) ** 2
                   + ((t[1] + 0.5) * edge - cy) ** 2)
        scale = _VTILE_BAND ** band
        queue = [(level, tx, ty, band, scale) for tx, ty in cells]
        # one zoom step ahead: the same level at the neighbouring bands and
        # the next finer level where the next notch lands.  Visible cells
        # only (no belt) and only while the cache is far from full, so this
        # never competes with what is on screen right now.
        if self._ltile_bytes > _LTILE_CACHE_BUDGET * 0.35:
            return queue
        vx0 = max(0, int(math.floor(exposed.left() / edge)))
        vy0 = max(0, int(math.floor(exposed.top() / edge)))
        vx1 = min(ntx - 1, int(math.floor(exposed.right() / edge)))
        vy1 = min(nty - 1, int(math.floor(exposed.bottom() / edge)))
        ahead = []
        for raw in (band + 1, band - 1):
            b = self._level_band(level, _VTILE_BAND ** raw)
            if b == band:
                continue
            bscale = _VTILE_BAND ** b
            for ty in range(vy0, vy1 + 1):
                for tx in range(vx0, vx1 + 1):
                    key = (level, tx, ty, b)
                    if key in self._ltiles \
                            and key not in self._stale_ltiles:
                        continue
                    ahead.append((level, tx, ty, b, bscale))
        if level > 0:
            finer = level - 1
            fds = float(source.level_downsamples[finer])
            fedge = TILE_SIZE * fds
            fw, fh = source.level_dimensions[finer]
            fnx = max(1, math.ceil(fw / TILE_SIZE))
            fny = max(1, math.ceil(fh / TILE_SIZE))
            fx0 = max(0, int(math.floor(exposed.left() / fedge)))
            fy0 = max(0, int(math.floor(exposed.top() / fedge)))
            fx1 = min(fnx - 1, int(math.floor(exposed.right() / fedge)))
            fy1 = min(fny - 1, int(math.floor(exposed.bottom() / fedge)))
            b = self._level_band(finer, _VTILE_BAND ** (band + 1))
            fscale = _VTILE_BAND ** b
            for ty in range(fy0, fy1 + 1):
                for tx in range(fx0, fx1 + 1):
                    key = (finer, tx, ty, b)
                    if key in self._ltiles \
                            and key not in self._stale_ltiles:
                        continue
                    ahead.append((finer, tx, ty, b, fscale))
        queue.extend(ahead)
        return queue

    def _warm_step(self) -> None:
        """Rasterize a small idle slice of the pre-render pyramid.

        This is pure pre-render: it only runs when the view has been still
        for a moment (no paint in ``_WARM_IDLE_S``), never during a zoom
        animation or a pending visible-band job.  The queue covers the
        viewport for every overview band first, then the off-screen
        remainder; at detail zooms a belt around the viewport is filled for
        the current level before the overview pyramid.
        """
        self._warm_pending = False
        view = self._view
        if view is None or self._store is None or not self._shapes \
                or not self.isVisible():
            return
        if self._pyramid_deferred:
            # the saved colour track has been restored by now: pair with the
            # cache again, this time taking the final style (and only now is
            # a genuine mismatch allowed to reset the cache)
            self._reload_pyramid()
        if self._pyramid is not None and not self._pyramid_dirty:
            # the persistent pyramid replaces the in-memory warm bands: fill
            # missing levels once, then disk reads are the whole render path
            if not self._pyramid.complete():
                self._pyramid_step()
                return
            if self._combined is not None and not self._combined.complete():
                self._combined_step()
            return
        if not view.is_ready or view.zoom_timer_active:
            self._arm_warm(120)
            return
        if self._band_build is not None or self._ltile_build is not None:
            self._arm_warm(_WARM_PAUSE_MS)
            return
        cur_scale = max(view.transform().m11(), 1e-9)
        if cur_scale < _POLY_MIN_SCALE and self.overview_mode != "vectors":
            self._warm_job = None
            return  # the faction map does not draw the vector band rasters
        now = time.perf_counter()
        if now - self._paint_stamp < _WARM_IDLE_S:
            # any frame means the user (or a load) still owns the view
            self._arm_warm(150)
            return
        exposed = self._visible_exposed(None)
        if exposed.isEmpty():
            # no annotated area on screen: still fill the pyramid now, so
            # panning into the data finds the rasters ready.  Anchor the
            # centre-out order on the data, not on a null rect.
            exposed = QRectF(self._bounds)
        # only fill while the view is still: if the exposed rect moved,
        # the user is panning and the slice would compete with the frame
        if not self._warm_exposed.isNull():
            dx = abs(exposed.left() - self._warm_exposed.left())
            dy = abs(exposed.top() - self._warm_exposed.top())
            if dx > 4.0 or dy > 4.0:
                self._warm_exposed = QRectF(exposed)
                self._warm_stamp = now
                self._arm_warm(int(_WARM_IDLE_S * 1000))
                return
        self._warm_exposed = QRectF(exposed)
        deadline = time.perf_counter() + _WARM_BUDGET
        if not self._ensure_index_step(deadline):
            self._arm_warm(_WARM_PAUSE_MS)
            return
        if self._shape_prime_pos < len(self._shapes):
            while self._shape_prime_pos < len(self._shapes) \
                    and time.perf_counter() < deadline:
                _ = self._shapes[self._shape_prime_pos].shape
                self._shape_prime_pos += 1
            if self._shape_prime_pos < len(self._shapes):
                self._arm_warm(_WARM_PAUSE_MS)
                return
        job = self._warm_job
        if job is None:
            # detail rasters first when the view is zoomed in: the visible
            # builder already covers the screen, and panning is what a warm
            # belt around it helps most; the overview pyramid follows
            queue = []
            if cur_scale >= _POLY_MIN_SCALE:
                queue.extend(self._warm_detail_queue())
            queue.extend(self._warm_queue())
            if not queue:
                return
            job = [queue, 0]
            self._warm_job = job
        queue, i = job
        while i < len(queue) and time.perf_counter() < deadline:
            item = queue[i]
            i += 1
            if len(item) == 3:
                band, bx, by = item
                key = (_VTILE, bx, by, band)
                if key in self._vtiles and key not in self._stale_vtiles:
                    continue
                if self._vtile_bytes > _VTILE_CACHE_BUDGET * _WARM_CACHE_FRACTION:
                    continue
                self._vtile_image(bx, by, _VTILE_BAND ** band)
            else:
                level, tx, ty, band, scale = item
                key = (level, tx, ty, band)
                if key in self._ltiles and key not in self._stale_ltiles:
                    continue
                if self._ltile_bytes > _LTILE_CACHE_BUDGET * _WARM_CACHE_FRACTION:
                    continue
                self._level_tile_image(level, tx, ty, scale, band)
        job[1] = i
        if i < len(queue):
            self._arm_warm(_WARM_PAUSE_MS)
        else:
            self._warm_job = None

    def _bucket_prims(self, key: tuple[int, int]) -> list:
        """Draw lists for one spatial bucket, grouped once per data change.

        The tile raster asks for the same bucket from several tiles and on
        every zoom band.  Grouping the bucket's objects per (color, alpha)
        here means a tile only issues draw calls: with 77k objects the
        per-object Python inside each tile was the whole cost.
        """
        groups = self._bucket_prims_cache.get(key)
        if groups is not None:
            return groups
        by_key: dict = {}
        order: list = []
        for entry in self._buckets.get(key, ()):
            if id(entry.obj) in self._big_ids:
                continue  # drawn per tile from _big_shapes (bbox test)
            alpha = self._fill_alpha_for(entry.obj)
            akey = (entry.color.rgba(), alpha, entry.gkey)
            group = by_key.get(akey)
            if group is None:
                # [color, alpha, set_id, dots, radii, centers,
                #  dot_sum_x, dot_sum_y, prefix_x, prefix_y]
                group = [QColor(entry.color), alpha, entry.gkey, [], [], [],
                         0.0, 0.0]
                by_key[akey] = group
                order.append(group)
            if entry.geom.get("type") == "Point":
                group[3].append(QPointF(entry.cx, entry.cy))
                group[6] += entry.cx
                group[7] += entry.cy
            else:
                group[4].append((max(entry.rect.width(), entry.rect.height()) * 0.5,
                                 QPointF(entry.cx, entry.cy)))
        for group in order:
            if not group[4]:
                group.extend(([0.0], [0.0]))
                continue
            group[4].sort(key=lambda item: item[0])
            group[5] = [center for _radius, center in group[4]]
            group[4] = [radius for radius, _center in group[4]]
            # prefix sums of the (radius-sorted) centers: the overview can
            # then aggregate "everything below this radius" with a bisect
            # instead of walking the bucket again
            pref_x = [0.0]
            pref_y = [0.0]
            sx = sy = 0.0
            for center in group[5]:
                sx += center.x()
                sy += center.y()
                pref_x.append(sx)
                pref_y.append(sy)
            group.extend((pref_x, pref_y))
        self._bucket_prims_cache[key] = order
        return order

    def _group_level(self, scale: float) -> int:
        """Grid level whose cells are closest to ``_GROUP_CELL_PX`` on screen.

        Levels double (256, 512, 1024…), so groups regroup only on 2x zoom
        steps instead of on every tile band.
        """
        raw = _GROUP_CELL_PX / max(_BUCKET * scale, 1e-9)
        level = math.floor(math.log2(max(raw, 1.0)))
        return max(0, min(level, 8))

    def _build_cluster_table(self):
        """Numpy side-table for O(n) group aggregation (rebuilt on edits).

        Python dict/object loops over 77k specks cost ~200 ms per zoom band
        and made the wheel visibly hitch.  Centroids, half-extents, colors
        and set keys are flattened once; aggregation below is then a few
        vector ops (10–15 ms) and the UI thread never walks objects.
        """
        cached = self._cluster_table
        if cached is not None:
            return cached
        n = len(self._shapes)
        xs = np.empty(n, dtype=np.float64)
        ys = np.empty(n, dtype=np.float64)
        radii = np.empty(n, dtype=np.float64)
        sids = np.empty(n, dtype=np.int32)
        gmap: dict = {}
        style_map: dict = {}
        style_info: list = []
        for i, entry in enumerate(self._shapes):
            xs[i] = entry.cx
            ys[i] = entry.cy
            if entry.geom.get("type") == "Point":
                radii[i] = 0.0
            else:
                radii[i] = max(entry.rect.width(),
                               entry.rect.height()) * 0.5
            gid = gmap.get(entry.gkey)
            if gid is None:
                gid = len(gmap)
                gmap[entry.gkey] = gid
            rgba = entry.color.rgba()
            skey = (gid, rgba)
            sid = style_map.get(skey)
            if sid is None:
                sid = len(style_info)
                style_map[skey] = sid
                style_info.append((entry.gkey, QColor(entry.color)))
            sids[i] = sid
        cached = (xs, ys, radii, sids, style_info, len(style_info))
        self._cluster_table = cached
        return cached

    def _cluster_markers(self, band: int):
        """Group markers for one zoom band, built from flat numpy arrays.

        Returns ``(by_cell, grouped, level, cut)`` where ``by_cell`` maps a
        grid cell to ``(scene_x, scene_y, count, color, set_id)`` marker
        tuples, ``grouped`` is the set of ``(bucket, set_id, rgba)`` whose
        specks are represented by a marker (the tile raster must skip
        those), and ``cut`` is the scene radius below which an object
        counts as a speck.  Cached per band and invalidated with the tiles.
        """
        cached = self._clusters.get(band)
        if cached is not None:
            return cached
        scale = _VTILE_BAND ** band
        cut = _group_cut_scene(scale)
        level = self._group_level(scale)
        xs, ys, radii, sids, styles, n_styles = self._build_cluster_table()
        if xs.size == 0 or n_styles == 0:
            result = ({}, set(), level, cut)
            self._clusters[band] = result
            return result
        sel = np.nonzero((radii <= 0.0) | (radii < cut))[0]
        if sel.size == 0:
            result = ({}, set(), level, cut)
            self._clusters[band] = result
            return result
        xs_s = xs[sel]
        ys_s = ys[sel]
        sid_s = sids[sel]
        cell = _BUCKET * (1 << level)
        cx = np.floor(xs_s / cell).astype(np.int64)
        cy = np.floor(ys_s / cell).astype(np.int64)
        min_cx, min_cy = int(cx.min()), int(cy.min())
        ny = int(cy.max()) - min_cy + 1
        cell_idx = (cx - min_cx) * ny + (cy - min_cy)
        code = cell_idx * n_styles + sid_s
        uniq, inv = np.unique(code, return_inverse=True)
        counts = np.bincount(inv, minlength=uniq.size)
        sumx = np.bincount(inv, weights=xs_s, minlength=uniq.size)
        sumy = np.bincount(inv, weights=ys_s, minlength=uniq.size)
        by_cell: dict = {}
        qualified = []
        for j in np.nonzero(counts >= _GROUP_MIN_COUNT)[0]:
            u = int(uniq[j])
            n = int(counts[j])
            ci, sid = divmod(u, n_styles)
            gx, gy = divmod(ci, ny)
            gkey, color = styles[sid]
            by_cell.setdefault((gx + min_cx, gy + min_cy), []).append(
                (float(sumx[j] / n), float(sumy[j] / n), n,
                 QColor(color), gkey))
            qualified.append(u)
        grouped: set = set()
        if qualified:
            keep = np.isin(code, np.asarray(qualified, dtype=np.int64))
            if keep.any():
                bxs = np.floor(xs_s[keep] / _BUCKET).astype(np.int64)
                bys = np.floor(ys_s[keep] / _BUCKET).astype(np.int64)
                min_bx, min_by = int(bxs.min()), int(bys.min())
                nby = int(bys.max()) - min_by + 1
                bidx = (bxs - min_bx) * nby + (bys - min_by)
                bcode = bidx * n_styles + sid_s[keep]
                for bv in np.unique(bcode):
                    bi, sid = divmod(int(bv), n_styles)
                    bx, by = divmod(bi, nby)
                    gkey, color = styles[sid]
                    grouped.add(((bx + min_bx, by + min_by), gkey,
                                 color.rgba()))
        result = (by_cell, grouped, level, cut)
        self._clusters[band] = result
        return result

    def _region_masks(self, band: int) -> _RegionBand | tuple:
        """Categorical faction map for one band, cached by band.

        Specks are binned on a ~2-device-px grid per (set, color); cells
        with enough occupied neighbours are active, and each active cell is
        assigned to its dominant class.  One class per cell keeps colours
        pure (stacking 12 translucent fills turned the map to mud).  The
        raster is crisp one-cell borders wherever two classes meet, with no
        interior fill: at a distance the tissue remains the main image, and
        the borders read as a division into factions instead of blotches.
        """
        cached = self._regions.get(band)
        if cached is not None:
            self._regions.move_to_end(band)
            return cached
        scale = _VTILE_BAND ** band
        if scale > _REGION_MAX_SCALE or not self._buckets:
            self._regions[band] = ()
            return ()
        xs, ys, radii, sids, styles, n_styles = self._build_cluster_table()
        cut = _group_cut_scene(scale)
        sel = np.nonzero((radii <= 0.0) | (radii < cut))[0]
        if sel.size == 0:
            self._regions[band] = ()
            return ()
        xs_s = xs[sel]
        ys_s = ys[sel]
        sid_s = sids[sel]
        x0 = float(xs_s.min())
        y0 = float(ys_s.min())
        x1 = float(xs_s.max())
        y1 = float(ys_s.max())
        # ~2 device px per cell keeps a faction border thin; the cap only
        # matters if a band ever reaches a very large scene extent
        cell = max(_REGION_CELL_PX / max(scale, 1e-9),
                   max(x1 - x0, y1 - y0) / _REGION_GRID_MAX)
        margin = 2 * cell
        x0 -= margin
        y0 -= margin
        nx = max(1, min(math.ceil((x1 - x0) / cell) + 1,
                        _REGION_GRID_MAX + 2))
        ny = max(1, min(math.ceil((y1 - y0) / cell) + 1,
                        _REGION_GRID_MAX + 2))
        ix = np.clip(((xs_s - x0) / cell).astype(np.int64), 0, nx - 1)
        iy = np.clip(((ys_s - y0) / cell).astype(np.int64), 0, ny - 1)
        code = sid_s * (nx * ny) + iy * nx + ix
        counts = np.bincount(code, minlength=n_styles * nx * ny).reshape(
            n_styles, ny, nx)
        # expression-cluster spots are hidden in the overview: they must not
        # claim territory cells either, or the map would show a class whose
        # dots are not drawn
        quiet = self._overview_quiet_sets()
        if quiet:
            for sid, (gkey, _color) in enumerate(styles):
                if gkey in quiet:
                    counts[sid] = 0
        # cells with >=_REGION_FILL_MIN occupied cells in the window bridge
        # the gaps between nearby specks: that is the faction area the user
        # sees.  Everything else stays a DOT: a cell is ~2 device px, so a
        # one/two-cell territory would read as a hollow square artifact.
        raw = counts > 0
        density = _box_sum(counts, _REGION_FILL_CELLS)
        active = density.sum(axis=0) >= _REGION_FILL_MIN
        lone = raw & ~active
        # ONE class per cell: the categorical map stays readable (stacked
        # translucent fills of 12 classes turned into mud).  argmax over the
        # same density window also smooths the faction border.
        winner = np.full((ny, nx), -1, dtype=np.int16)
        winner[active] = np.argmax(density[:, active], axis=0)
        result = []
        for sid in range(n_styles):
            ly, lx = np.nonzero(lone[sid])
            dots = np.column_stack(
                (x0 + (lx + 0.5) * cell, y0 + (ly + 0.5) * cell))
            gkey, color = styles[sid]
            result.append(_Region(color, gkey, dots))
        # CRISP faction borders, one cell wide, on a transparent band: the
        # border is what makes the map legible, and any interior fill would
        # put a coloured layer between the researcher and the H&E.  A colour
        # LUT indexed by the winner grid is one gather over the band; the
        # per-style mask loop cost ~4x more on a 512-px grid.
        idx = winner + 1  # -1 (empty) -> 0
        argb = np.zeros((ny, nx), dtype=np.uint32)
        edge = _frontier_mask(winner)
        argb[edge] = _premul_lut(result, _REGION_EDGE_ALPHA)[idx[edge]]
        img = QImage(argb.data, nx, ny, nx * 4,
                     QImage.Format.Format_ARGB32_Premultiplied)
        band_obj = _RegionBand(img, result, winner, x0, y0, cell)
        self._regions[band] = band_obj
        self._region_bytes += band_obj.nbytes
        while (self._region_bytes > _REGION_CACHE_BUDGET
               and len(self._regions) > 1):
            old_band, old = self._regions.popitem(last=False)
            if old_band == band or not old:
                if old_band == band:
                    self._regions[old_band] = old
                continue
            self._region_bytes -= old.nbytes
        return band_obj

    @staticmethod
    def _paint_regions(painter: QPainter, band, ox: float, oy: float,
                       full: float, rs_img: float) -> None:
        """Blit the band's faction map for the tile's scene rect.

        Only the intersection is sampled: a 1000x1000 map drawn whole for
        every tile would keep QPainter busy outside the clip.  Lone specks
        (cells outside any faction) are stamped as dots, not filled
        squares.
        """
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        tx1 = ox + full
        ty1 = oy + full
        mx0 = band.x0
        my0 = band.y0
        cell = band.cell
        iw = band.image.width()
        ih = band.image.height()
        ix0 = max(ox, mx0)
        iy0 = max(oy, my0)
        ix1 = min(tx1, mx0 + iw * cell)
        iy1 = min(ty1, my0 + ih * cell)
        if ix1 > ix0 and iy1 > iy0:
            src = QRectF((ix0 - mx0) / cell, (iy0 - my0) / cell,
                         (ix1 - ix0) / cell, (iy1 - iy0) / cell)
            painter.drawImage(
                QRectF(ix0, iy0, ix1 - ix0, iy1 - iy0), band.image, src)
        dot_w = 3.0 / max(rs_img, 1e-9)
        for reg in band.regions:
            d = reg.dots
            if not len(d):
                continue
            # numpy filter first: iterating every lone cell for every tile
            # was the whole per-tile cost (the points are numpy scalars)
            inside = d[(d[:, 0] >= ix0) & (d[:, 0] <= ix1)
                       & (d[:, 1] >= iy0) & (d[:, 1] <= iy1)]
            if not len(inside):
                continue
            pen = QPen(reg.color)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setWidthF(dot_w)
            painter.setPen(pen)
            painter.drawPoints(QPolygonF(
                [QPointF(float(px), float(py)) for px, py in inside]))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                              False)

    def _points_tile_image(self, bx: int, by: int, scale: float) -> QImage:
        """Render (or fetch) one overview tile: centroid dots + tiny
        footprints, for the buckets it covers.

        The overview used to be ONE whole-layer raster, rebuilt on every
        zoom band: at 0.34 that is 72k ellipse footprints (~1 s), while the
        viewport shows ~6% of the slide.  The same 1024-px scene tile grid
        as the polygon renderer keeps a band to the tiles on screen and
        pans reuse them, so a band change cannot stall the zoom.
        """
        if self._view is not None and self._view.zoom_timer_active \
                and self._ptile_scale > 0:
            # Mid-zoom: keep blitting the settled band, whose tiles are all
            # cached; the new band rasterizes once the animation stops.
            scale = self._ptile_scale
        else:
            self._ptile_scale = scale
        band = _tile_band(scale)
        key = (bx, by, band)
        img = self._ptiles.get(key)
        if img is not None:
            self._ptiles.move_to_end(key)
            return img
        full = _VTILE + 2 * _VTILE_PAD
        rs = min(scale, _VTILE_MAX_PX / _VTILE)
        px = max(1, int(full * rs))
        # paint on the image's OWN pixel grid: the blit samples it at
        # px/full, and a painter scale that differed by the int() rounding
        # would shift dots by a fraction of a pixel tile to tile
        rs_img = px / full
        img = QImage(px, px, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.scale(rs_img, rs_img)
        ox = bx * _VTILE - _VTILE_PAD
        oy = by * _VTILE - _VTILE_PAD
        p.translate(-ox, -oy)
        big = _LOD_FOOTPRINT_PX / rs_img
        core = QRectF(bx * _VTILE, by * _VTILE, _VTILE, _VTILE)
        mode = self.overview_mode
        # the synthetic factions are opt-in: "vectors" (the default) never
        # builds the map, it draws the annotations themselves
        regions = ()
        if mode != "vectors" and self._buckets:
            regions = self._region_masks(band)
        region_mode = bool(regions)
        if region_mode:
            self._paint_regions(p, regions, ox, oy, full, rs_img)
        # gather one pad wider than the tile: a footprint whose centroid
        # sits just outside still paints into the tile, clipped at the image
        # edge (the sampled core has no seams because every tile that needs
        # an object draws it)
        keys = self._bucket_keys(QRectF(ox, oy, full, full), margin=0.0)
        groups = [(k, self._bucket_prims(k)) for k in keys]
        cut = _group_cut_scene(scale)
        if region_mode:
            by_cell, grouped, level = {}, set(), 0
        elif self._buckets:
            by_cell, grouped, level, cut = self._cluster_markers(band)
        else:
            by_cell, grouped, level = {}, set(), 0
        for _key, entries in groups:
            for color, alpha, gkey, _dots, radii, centers, _dsx, _dsy, \
                    _px, _py in entries:
                if not radii:
                    continue
                # the map owns the overview: no rings over the factions
                if region_mode:
                    continue
                # an object with a readable footprint keeps its ring; only
                # sub-pixel specks collapse to a dot
                first = bisect_left(radii, big)
                if (_key, gkey, color.rgba()) in grouped:
                    first = max(first, bisect_left(radii, cut))
                if first >= len(radii):
                    continue
                fill = QColor(color)
                fill.setAlpha(alpha)
                line = QColor(color)
                line.setAlpha(230)
                sp = QPen(line)
                sp.setWidthF(1.2 / rs_img)
                p.setPen(sp)
                p.setBrush(fill)
                for i in range(first, len(radii)):
                    p.drawEllipse(centers[i], radii[i], radii[i])
        p.setBrush(Qt.BrushStyle.NoBrush)
        dot_pen = QPen()
        dot_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        # an isolated speck gets a slightly larger dot; grouped specks are
        # not drawn here at all (their marker is below)
        dot_pen.setWidthF(_GROUP_DOT_PX / rs_img)
        small_pen = QPen()
        small_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        small_pen.setWidthF(2.5 / rs_img)
        for _key, entries in groups:
            for color, _alpha, gkey, dots, radii, centers, _dsx, _dsy, \
                    _px, _py in entries:
                first = bisect_left(radii, big)
                n_elig = min(bisect_left(radii, cut), first)
                if region_mode:
                    # the map owns everything below ring size; only
                    # "map+vectors" also stamps the dots on top
                    if mode == "map+vectors" and first > n_elig:
                        small_pen.setColor(color)
                        p.setPen(small_pen)
                        p.drawPoints(centers[n_elig:first])
                    continue
                if (_key, gkey, color.rgba()) in grouped:
                    # specks below the cut live in one marker
                    if first > n_elig:
                        small_pen.setColor(color)
                        p.setPen(small_pen)
                        p.drawPoints(centers[n_elig:first])
                    continue
                if dots:
                    dot_pen.setColor(color)
                    p.setPen(dot_pen)
                    p.drawPoints(dots)
                if n_elig:
                    dot_pen.setColor(color)
                    p.setPen(dot_pen)
                    p.drawPoints(centers[:n_elig])
                if first > n_elig:
                    small_pen.setColor(color)
                    p.setPen(small_pen)
                    p.drawPoints(centers[n_elig:first])
        # one marker per (grid cell × color × set): size encodes the member
        # count, no label on the map (the inspector shows the list).  Region
        # mode replaces this with the monolithic fill drawn above.
        if by_cell and not region_mode:
            cell = _BUCKET * (1 << level)
            reach = _GROUP_MARKER_MAX_PX / rs_img
            rect = core.adjusted(-reach, -reach, reach, reach)
            c0x = math.floor(rect.left() / cell)
            c1x = math.floor(rect.right() / cell)
            c0y = math.floor(rect.top() / cell)
            c1y = math.floor(rect.bottom() / cell)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(Qt.PenStyle.NoPen)
            for cy in range(c0y, c1y + 1):
                for cx in range(c0x, c1x + 1):
                    for mx, my, count, color, _gkey in by_cell.get((cx, cy), ()):
                        fill = QColor(color)
                        fill.setAlpha(235)
                        p.setBrush(fill)
                        r = _group_marker_px(count) / rs_img
                        p.drawEllipse(QPointF(mx, my), r, r)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setBrush(Qt.BrushStyle.NoBrush)
        # oversized shapes are indexed by centroid only: draw them per tile
        # from the bbox list, or a region spanning tiles would vanish
        # outside the one holding its centroid
        big_pen = QPen()
        big_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        big_pen.setWidthF(2.5 / rs_img)
        for entry in self._big_shapes:
            if not entry.rect.intersects(core):
                continue
            alpha = self._fill_alpha_for(entry.obj)
            radius = max(entry.rect.width(), entry.rect.height()) * 0.5
            center = QPointF(entry.cx, entry.cy)
            if radius >= big:
                fill = QColor(entry.color)
                fill.setAlpha(alpha)
                line = QColor(entry.color)
                line.setAlpha(230)
                sp = QPen(line)
                sp.setWidthF(1.2 / rs_img)
                p.setPen(sp)
                p.setBrush(fill)
                p.drawEllipse(center, radius, radius)
                p.setBrush(Qt.BrushStyle.NoBrush)
            else:
                big_pen.setColor(entry.color)
                p.setPen(big_pen)
                p.drawPoints([center])
        p.end()
        self._ptiles[key] = img
        self._ptile_bytes += img.sizeInBytes()
        while self._ptile_bytes > _VTILE_CACHE_BUDGET and self._ptiles:
            _, old = self._ptiles.popitem(last=False)
            self._ptile_bytes -= old.sizeInBytes()
        return img

    def render_overview(self, target_w: int) -> "QImage | None":
        """Whole-layer raster sized for an external overview (the minimap).

        Uses its own cache: the viewport never asks for it and the minimap
        only rebuilds when its width or the data changes.
        """
        if not self._shapes or self._bounds.isNull():
            return None
        if self._ov_image is not None and self._ov_w == target_w:
            if self._ov_arrays is None:
                self._start_overview_build()  # stale-while-revalidate
            return self._ov_image
        scale = target_w / max(self._bounds.width(), 1e-9)
        img = self._render_layer(scale)
        self._ov_image = img
        self._ov_w = target_w
        return img

    def _overview_arrays(self):
        """Flat per-entry arrays for the minimap raster (cached per revision).

        Building them once from the entry attributes turns the whole-layer
        minimap render from a 77k-object Python/QPainter walk (~1.2 s on
        INT10, repeated after every edit) into a few numpy ops (~10 ms).
        On edits the packing runs on a worker thread so the stale overview
        stays on screen for the next frame instead of freezing the UI.
        """
        cached = self._ov_arrays
        if cached is not None:
            return cached
        data = _pack_overview(self._shapes)
        self._ov_arrays = data
        return data

    def _start_overview_build(self) -> None:
        if self._ov_build_token == self._ov_serial:
            return
        self._ov_build_token = self._ov_serial
        token = self._ov_serial
        entries = list(self._shapes)
        QThreadPool.globalInstance().start(
            _OverviewBuildTask(token, entries, self._ov_signals))

    def _on_overview_ready(self, token: int, data) -> None:
        if token != self._ov_serial:
            return
        self._ov_arrays = data
        # drop the stale overview raster; the next paint regenerates it
        # from the worker-packed arrays (a few ms of numpy scatter)
        self._ov_image = None
        self._ov_w = 0
        view = self._view
        if view is not None:
            mm = getattr(view.window(), "_minimap", None)
            if mm is not None:
                mm.update()
            view.viewport().update()

    def _render_layer(self, scale: float) -> QImage:
        """Rasterize the whole annotation layer at ``scale`` (scene px → px).

        Used only by the minimap thumbnail (``render_overview``): at ~200 px
        wide every object is a sub-pixel dot, so a numpy scatter into the
        ARGB raster is enough (a per-object QPainter walk took >1 s for 77k
        cells and froze the minimap after every open/edit).  Large objects
        (tissue regions) are still drawn as real footprints underneath.
        The viewport paint path never calls this — it blits cached tiles.
        """
        w = max(1, min(int(self._bounds.width() * scale), 8192))
        h = max(1, min(int(self._bounds.height() * scale), 8192))
        render_scale = min(scale, 8192 / max(self._bounds.width(), 1))
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(0)
        entries, cx, cy, rgba, half, is_point = self._overview_arrays()
        if not entries:
            return img
        left = self._bounds.left()
        top = self._bounds.top()
        # scene-px radius below which an object is just a dot at this scale
        big = _LOD_FOOTPRINT_PX / render_scale
        px = ((cx - left) * render_scale).astype(np.int32)
        py = ((cy - top) * render_scale).astype(np.int32)
        inb = (px >= 0) & (px < w) & (py >= 0) & (py < h)
        is_big = (~is_point) & (half >= big)
        blobs = np.flatnonzero(inb & is_big)
        if blobs.size:
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.scale(render_scale, render_scale)
            p.translate(-left, -top)
            for idx in blobs:
                entry = entries[int(idx)]
                fill = QColor(entry.color)
                fill.setAlpha(self._fill_alpha_for(entry.obj))
                line = QColor(entry.color)
                line.setAlpha(230)
                sp = QPen(line)
                sp.setWidthF(1.2 / render_scale)
                p.setPen(sp)
                p.setBrush(fill)
                r = float(half[idx])
                p.drawEllipse(QPointF(float(cx[idx]), float(cy[idx])), r, r)
            p.end()
        dots = inb & ~is_big
        if dots.any():
            buf = np.frombuffer(img.bits(), dtype=np.uint32).reshape(h, w)
            dpx = px[dots]
            dpy = py[dots]
            drgba = rgba[dots]
            # Group order = first occurrence in the data (matches the old
            # batched drawPoints order, so overlapping specks keep colours).
            uniq, first = np.unique(drgba, return_index=True)
            for oi in np.argsort(first):
                color = int(uniq[oi])
                mask = drgba == color
                xs = dpx[mask]
                ys = dpy[mask]
                # ~2.5-px round dot: a 3x3 device footprint around the center
                for ox in (-1, 0, 1):
                    xx = xs + ox
                    vx = (xx >= 0) & (xx < w)
                    for oy in (-1, 0, 1):
                        yy = ys + oy
                        ok = vx & (yy >= 0) & (yy < h)
                        if ok.any():
                            buf[yy[ok], xx[ok]] = color
        return img

    def object_at(self, pt: QPointF, tol_scene: float):
        """Best annotation object at a scene point.

        Priority: a shape that actually contains the point wins (smallest
        area first — the small object is drawn on top and is the more
        specific intent); otherwise the nearest centroid within ``tol_scene``
        is taken. Points are zero-area, so they compete with a virtual
        tolerance-sized footprint.
        """
        best = None
        best_key = None
        tol_rect = QRectF(pt.x() - tol_scene, pt.y() - tol_scene,
                          2 * tol_scene, 2 * tol_scene)
        if self._buckets:
            candidates = self._entries_for(tol_rect)
            # oversized shapes live outside the buckets entirely
            for entry in self._big_shapes:
                if entry.rect.intersects(tol_rect):
                    candidates.append(entry)
        else:
            candidates = self._shapes
        for entry in candidates:
            obj = entry.obj
            shape = entry.shape
            if isinstance(shape, QPointF):
                d = max(abs(shape.x() - pt.x()), abs(shape.y() - pt.y()))
                if d > tol_scene:
                    continue
                key = (0, (2.0 * tol_scene) ** 2, d)
            else:
                if isinstance(shape, list):
                    path = QPainterPath()
                    for poly in shape:
                        path.addPolygon(poly)
                    rect = path.boundingRect()
                    contains = path.contains(pt)
                    gap_rects = [poly.boundingRect() for poly in shape]
                else:
                    rect = shape.boundingRect()
                    contains = shape.containsPoint(pt, Qt.FillRule.OddEvenFill)
                    gap_rects = [rect]
                d = max(abs(rect.center().x() - pt.x()), abs(rect.center().y() - pt.y()))
                area = rect.width() * rect.height()
                if contains:
                    key = (0, area, d)
                else:
                    # Never select an object whose geometry is farther away
                    # than the tolerance: clicking empty space must clear the
                    # selection, not teleport to a far centroid.  For a
                    # MultiPolygon, measure to its parts, not the giant
                    # bounding box that spans the gaps between them.
                    gap = min(
                        math.hypot(
                            max(r.left() - pt.x(), 0.0, pt.x() - r.right()),
                            max(r.top() - pt.y(), 0.0, pt.y() - r.bottom()))
                        for r in gap_rects
                    ) if gap_rects else math.inf
                    if gap > tol_scene:
                        continue
                    key = (1, gap, area)
            if best_key is None or key < best_key:
                best_key = key
                best = obj
        return best

    # -- overview groups ---------------------------------------------------

    def entry_for(self, obj_id):
        """Entry for an object id (used by the group inspector drill-down)."""
        return self._by_id.get(obj_id)

    def _group_markers_drawn(self, scale: float) -> bool:
        """Whether overview group markers are rasterized at ``scale``.

        Markers and the faction map are mutually exclusive: the map owns
        the overview whenever it builds, and "vectors" never groups at all.
        Hit-testing must obey the same rule, otherwise a click lands on an
        invisible cluster instead of the object (or empty space) under it.
        """
        if self.overview_mode == "vectors" or scale >= _POLY_MIN_SCALE:
            return False
        return not self._region_masks(_tile_band(scale))

    def group_at(self, pt: QPointF, tol_scene: float, scale: float):
        """Group marker at a scene point, if one is drawn at ``scale``.

        Looks at the marker grid of the current band — the same list the
        tiles were rasterized from — so clicking always hits what is on
        screen.  Neighbour cells are checked too: a marker is a few px wide
        and may cross a cell edge.
        """
        if not self._buckets:
            return None
        # mid-zoom the tiles still show the settled band (see
        # _points_tile_image): hit-test that band, not the moving frame
        if self._view is not None and self._view.zoom_timer_active \
                and self._ptile_scale > 0:
            scale = self._ptile_scale
        if not self._group_markers_drawn(scale):
            return None
        band = _tile_band(scale)
        by_cell, _grouped, level, cut = self._cluster_markers(band)
        if not by_cell:
            return None
        cell = _BUCKET * (1 << level)
        px = math.floor(pt.x() / cell)
        py = math.floor(pt.y() / cell)
        best = None
        best_d = 0.0
        for gy in (py - 1, py, py + 1):
            for gx in (px - 1, px, px + 1):
                for mx, my, count, color, gkey in by_cell.get((gx, gy), ()):
                    reach = _group_marker_px(count) / max(scale, 1e-9) + tol_scene
                    d = math.hypot(pt.x() - mx, pt.y() - my)
                    if d <= reach and (best is None or d < best_d):
                        best = (mx, my, count, color, gkey, gx, gy)
                        best_d = d
        if best is None:
            return None
        mx, my, count, color, gkey, gx, gy = best
        group = AnnotationGroup(level, gx, gy, cell, color, count, mx, my,
                                cut, gkey)
        entries = self.group_entries(group)
        group.bounds = self._entries_bounds(entries)
        group.member_buckets = frozenset(
            (int(e.cx // _BUCKET), int(e.cy // _BUCKET)) for e in entries)
        return group

    def region_at(self, pt: QPointF, scale: float):
        """Overview faction at a scene point, if one is drawn.

        Region mode replaces cell markers, so the hit-test reads the same
        ``winner`` grid the raster was built from.  A click gathers the
        winning class's specks around it and returns a synthetic group,
        keeping the dashed frame / inspector / drill-down untouched.
        """
        if not self._buckets:
            return None
        # no factions are drawn in "vectors" mode, so nothing to hit
        if self.overview_mode == "vectors":
            return None
        if self._view is not None and self._view.zoom_timer_active \
                and self._ptile_scale > 0:
            scale = self._ptile_scale
        if scale > _REGION_MAX_SCALE:
            return None
        band_id = _tile_band(scale)
        band = self._region_masks(band_id)
        if not band:
            return None
        h, w = band.winner.shape
        gx = math.floor((pt.x() - band.x0) / band.cell)
        gy = math.floor((pt.y() - band.y0) / band.cell)
        best = -1
        best_d = 0.0
        for yy in (gy - 1, gy, gy + 1):
            if yy < 0 or yy >= h:
                continue
            for xx in (gx - 1, gx, gx + 1):
                if xx < 0 or xx >= w:
                    continue
                sid = int(band.winner[yy, xx])
                if sid < 0:
                    continue
                cx = band.x0 + (xx + 0.5) * band.cell
                cy = band.y0 + (yy + 0.5) * band.cell
                d = math.hypot(pt.x() - cx, pt.y() - cy)
                if best < 0 or d < best_d:
                    best = sid
                    best_d = d
        if best < 0:
            return None
        reg = band.regions[best]
        radius = _REGION_SELECT_PX / max(scale, 1e-9)
        cut = _group_cut_scene(scale)
        x0 = pt.x() - radius
        x1 = pt.x() + radius
        y0 = pt.y() - radius
        y1 = pt.y() + radius
        bx0 = math.floor(x0 / _BUCKET)
        bx1 = math.floor(x1 / _BUCKET)
        by0 = math.floor(y0 / _BUCKET)
        by1 = math.floor(y1 / _BUCKET)
        entries = []
        rgba = reg.rgba
        for by in range(by0, by1 + 1):
            for bx in range(bx0, bx1 + 1):
                bucket = self._buckets.get((bx, by))
                if not bucket:
                    continue
                for entry in bucket:
                    if entry.gkey != reg.set_id:
                        continue
                    if entry.color.rgba() != rgba:
                        continue
                    if max(entry.rect.width(),
                           entry.rect.height()) * 0.5 >= cut:
                        continue
                    if not (x0 <= entry.cx <= x1 and y0 <= entry.cy <= y1):
                        continue
                    entries.append(entry)
        if not entries:
            return None
        entries.sort(key=lambda e: (e.rect.width() * e.rect.height(),
                                    str(e.obj.id)))
        cx = sum(e.cx for e in entries) / len(entries)
        cy = sum(e.cy for e in entries) / len(entries)
        gx = math.floor((pt.x() - band.x0) / band.cell)
        gy = math.floor((pt.y() - band.y0) / band.cell)
        group = AnnotationGroup(0, gx, gy, band.cell, reg.color,
                                len(entries), cx, cy, cut, reg.set_id)
        group.entries = entries
        group.bounds = self._entries_bounds(entries)
        group.member_buckets = frozenset(
            (int(e.cx // _BUCKET), int(e.cy // _BUCKET)) for e in entries)
        return group

    @staticmethod
    def _entries_bounds(entries) -> QRectF:
        """Union of entry rects; zero-size point rects must still count."""
        if not entries:
            return QRectF()
        x0 = min(e.rect.left() for e in entries)
        y0 = min(e.rect.top() for e in entries)
        x1 = max(e.rect.right() for e in entries)
        y1 = max(e.rect.bottom() for e in entries)
        return QRectF(x0, y0, max(x1 - x0, 0.0), max(y1 - y0, 0.0))

    def group_entries(self, group: AnnotationGroup) -> list:
        """Member entries of a group, smallest first (the drill-down list)."""
        if group.entries is not None:
            return group.entries
        factor = 1 << group.level
        rgba = group.color.rgba()
        out = []
        for bx in range(group.cell_x * factor, (group.cell_x + 1) * factor):
            for by in range(group.cell_y * factor, (group.cell_y + 1) * factor):
                bucket = self._buckets.get((bx, by))
                if not bucket:
                    continue
                for entry in bucket:
                    if entry.gkey != group.set_id:
                        continue
                    if entry.color.rgba() != rgba:
                        continue
                    if max(entry.rect.width(), entry.rect.height()) * 0.5 >= group.cut:
                        continue
                    out.append(entry)
        out.sort(key=lambda e: (e.rect.width() * e.rect.height(), str(e.obj.id)))
        group.entries = out
        return out

    def group_bounds(self, group: AnnotationGroup) -> QRectF:
        """Exact scene bounds of the group's member specks."""
        if not group.bounds.isNull():
            return group.bounds
        group.bounds = self._entries_bounds(self.group_entries(group))
        return group.bounds

    def set_selected_group(self, group: AnnotationGroup | None) -> None:
        """Select an overview group (dashed frame) or clear it."""
        if group is not self._selected_group:
            self._selected_group = group
            self.update()

    def selected_group(self) -> AnnotationGroup | None:
        return self._selected_group

    def _paint_hover(self, painter: QPainter, scale: float) -> None:
        """Thin colored halo around the object under the cursor."""
        hid = self._hover_id
        if hid is None or hid == self._selected_id:
            return
        entry = self._by_id.get(hid)
        if entry is None:
            return
        was_aa = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        halo = QPen(QColor(entry.color))
        halo.setWidthF(3.2 / scale)
        halo.setColor(QColor(entry.color.red(), entry.color.green(),
                             entry.color.blue(), 150))
        painter.setPen(halo)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        self._stroke_shape(painter, entry.shape, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, was_aa)

    def _paint_selection(self, painter: QPainter, scale: float) -> None:
        """Selected object on top of everything: color halo + white outline."""
        group = self._selected_group
        if group is not None:
            self._paint_group_selection(painter, scale)
        entry = self.selected_entry()
        if entry is None or not self.isVisible():
            return
        shape = entry.shape
        color = entry.color
        was_aa = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        halo = QPen(QColor(color))
        halo.setWidthF(5.0 / scale)
        halo.setColor(QColor(color.red(), color.green(), color.blue(), 140))
        painter.setPen(halo)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        self._stroke_shape(painter, shape, scale)
        pen = QPen(QColor(255, 255, 255, 235))
        pen.setWidthF(2.2 / scale)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        self._stroke_shape(painter, shape, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, was_aa)

    def _paint_group_selection(self, painter: QPainter, scale: float) -> None:
        """Dashed frame around the selected overview group.

        Uses the frozen scene bounds of the member specks, not the bucket
        cell: as the user zooms in, the frame stays exactly where the
        members are and the individual vectors appear inside it.
        """
        group = self._selected_group
        if group is None or not self.isVisible():
            return
        # vectors draw real objects: an old group frame would be a phantom
        if self.overview_mode == "vectors":
            return
        rect = self.group_bounds(group)
        pad = 9.0 / max(scale, 1e-9)
        rect = rect.adjusted(-pad, -pad, pad, pad)
        if rect.isEmpty():
            rect = QRectF(group.cx - pad, group.cy - pad, 2 * pad, 2 * pad)
        was_aa = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor(group.color)
        fill.setAlpha(26)
        painter.setBrush(fill)
        under = QPen(QColor(0, 0, 0, 130))
        under.setWidthF(3.0 / scale)
        under.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(under)
        painter.drawRect(rect)
        pen = QPen(QColor(255, 255, 255, 240))
        pen.setWidthF(1.5 / scale)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, was_aa)

    @staticmethod
    def _stroke_shape(painter: QPainter, shape, scale: float) -> None:
        if isinstance(shape, QPointF):
            r = max(POINT_RADIUS_PX, 10.0) / scale
            painter.drawEllipse(shape, r, r)
        elif isinstance(shape, list):
            path = QPainterPath()
            for poly in shape:
                path.addPolygon(poly)
            painter.drawPath(path)
        else:
            painter.drawPolygon(shape)

    def _paint_labels(self, painter: QPainter, scale: float) -> None:
        """Cluster labels at member centroids, screen-constant size."""
        if not self._labels:
            return
        font = QFont("Segoe UI")
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        for pos, text, color in self._labels:
            painter.save()
            painter.translate(pos)
            painter.scale(1.0 / scale, 1.0 / scale)
            painter.setPen(QColor(10, 10, 12, 200))
            painter.drawText(1, -9, text)
            painter.setPen(QPen(color))
            painter.drawText(0, -10, text)
            painter.restore()

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem,
              widget=None) -> None:
        if not self._shapes or not self.isVisible():
            return
        self._paint_stamp = time.perf_counter()
        # Sample the vector tiles exactly like the photo tiles: nearest while
        # a gesture streams in, smooth after it settles.
        if self._view is not None:
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform,
                not self._view.interacting)
        # keep the pre-render alive across navigation: the warm job stops
        # once its queue drains, and the next settled frame starts the fill
        # for wherever the view is now (paint is the reliable "view settled"
        # signal for pan, zoom and level change alike)
        if self._warm_job is None and not self._warm_pending \
                and self._store is not None and self._shapes \
                and not (self._pyramid is not None
                         and not self._pyramid_dirty
                         and self._pyramid.complete()):
            self._arm_warm(_WARM_START_MS)
        scale = max(self._view.transform().m11(), 1e-9) if self._view is not None else 1.0
        radius = POINT_RADIUS_PX / scale
        # never trust option.exposedRect: on full repaints Qt reports the
        # item's entire bounding rect; cull against the visible viewport
        exposed = self._visible_exposed(option)
        antialias = bool(painter.renderHints() & QPainter.RenderHint.Antialiasing)
        if self._buckets:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            self._paint_bucketed(painter, exposed, radius)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, antialias)
            self._paint_labels(painter, scale)
            self._paint_hover(painter, scale)
            self._paint_selection(painter, scale)
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for entry in self._shapes:
            obj = entry.obj
            shape = entry.shape
            base = entry.color
            fill = QColor(base)
            fill.setAlpha(self._fill_alpha_for(obj))
            line = QColor(base)
            line.setAlpha(230)
            pen = QPen(line)
            pen.setWidthF(self._geometry_pen_scene(scale))
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            geom_type = entry.geom.get("type")
            if isinstance(shape, QPointF):
                painter.setBrush(fill)
                painter.drawEllipse(shape, radius, radius)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                d = radius * 0.35
                painter.drawLine(QPointF(shape.x() - d, shape.y()),
                                 QPointF(shape.x() + d, shape.y()))
                painter.drawLine(QPointF(shape.x(), shape.y() - d),
                                 QPointF(shape.x(), shape.y() + d))
            else:
                painter.setBrush(fill if geom_type in _GEOM_FILL
                                 else Qt.BrushStyle.NoBrush)
                if isinstance(shape, list):
                    path = QPainterPath()
                    for poly in shape:
                        path.addPolygon(poly)
                    painter.drawPath(path)
                else:
                    painter.drawPolygon(shape)
        self._paint_labels(painter, scale)
        self._paint_hover(painter, scale)
        self._paint_selection(painter, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, antialias)

