"""Slide source backends.

Three backends implement the :class:`SlideSource` interface:

* :class:`SvsSource` — our own tile-level TIFF reader (direct tile fetches,
  no external libraries): ``.svs`` and non-OME pyramidal TIFFs such as the
  HEST whole-slide images.
* :class:`OmeTiffSource` — OME-TIFF via tifffile with lazy, chunked reads
  through zarr (never the whole slide at once).
* :class:`QptiffSource` / :class:`PlainImageSource` — everything else.

The project deliberately has NO OpenSlide dependency: every format we work
with is served by the built-in readers, which keeps the distribution free of
the LGPL binary stack and gives us full control over tile-level reads.

``open_slide(path)`` picks a backend from the file extension so the GUI does
not care which backend serves a file.
"""

from __future__ import annotations

import math
import threading
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Sequence

import numpy as np

SVS_EXTENSIONS = frozenset({".svs"})
TIFF_EXTENSIONS = frozenset({".tif", ".tiff"})
QPTIFF_EXTENSIONS = frozenset({".qptiff"})
PLAIN_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp"})
SUPPORTED_EXTENSIONS = frozenset(
    SVS_EXTENSIONS | TIFF_EXTENSIONS | QPTIFF_EXTENSIONS | PLAIN_IMAGE_EXTENSIONS
)


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_EXTENSIONS


class SlideSource(ABC):
    """Random-access reader over a pyramidal slide.

    All locations are ``(x, y)`` in level-0 pixels; ``size`` is ``(w, h)``.
    ``read_region`` always returns an RGBA ``uint8`` array of shape
    ``(h, w, 4)``; pixels outside the slide get alpha 0.
    """

    @property
    @abstractmethod
    def dimensions(self) -> tuple[int, int]:
        """Level-0 ``(width, height)`` in pixels."""

    @property
    @abstractmethod
    def level_count(self) -> int: ...

    @property
    @abstractmethod
    def level_dimensions(self) -> Sequence[tuple[int, int]]: ...

    @property
    @abstractmethod
    def level_downsamples(self) -> Sequence[float]:
        """Level pixel size relative to level 0 (level 0 is always 1.0)."""

    @property
    @abstractmethod
    def mpp(self) -> float | None:
        """Microns per pixel at level 0, or ``None`` when unknown."""

    @property
    @abstractmethod
    def channel_count(self) -> int: ...

    @property
    @abstractmethod
    def channel_names(self) -> Sequence[str]: ...

    @abstractmethod
    def read_region(
        self,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        reduction: int = 0,
    ) -> np.ndarray:
        """Read a region.

        ``channel_mode``: ``-1`` composites up to three channels into RGB
        (a single channel becomes grayscale); ``>= 0`` renders that channel
        as grayscale.  ``reduction`` (only honored when
        :meth:`supports_reduction` is true) decodes a reduced-resolution
        DWT level: the returned ``size``-pixel array covers a native window
        of ``size * 2**reduction`` pixels.
        """

    def supports_reduction(self, level: int) -> bool:
        """Whether :meth:`read_region` honors ``reduction`` at ``level``."""
        return False

    def close(self) -> None:
        pass

    def __enter__(self) -> "SlideSource":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False


def _parse_float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class OmeTiffSource(SlideSource):
    """OME-TIFF via tifffile + zarr, with lazy chunked region reads.

    Each tifffile series level becomes one pyramid level.  Channels are read
    from the ``C`` axis of the OME axes string; names come from OME-XML when
    present.  One zarr store is opened per worker thread (thread-local), so
    concurrent reads never share mutable file state.
    """

    def __init__(self, path: str | Path) -> None:
        import tifffile

        self._path = str(path)
        self._lock = threading.Lock()
        self._scale_lock = threading.Lock()
        self._scale_cache: dict[int, tuple[float, float]] = {}
        self._local = threading.local()
        self._stores: list = []
        self._stores_lock = threading.Lock()

        with tifffile.TiffFile(self._path) as tif:
            if not tif.series:
                raise ValueError(f"No image series found in {self._path}")
            series = tif.series[0]
            levels = list(series.levels)
            # Order levels finest-first; tifffile normally stores them so
            # already, but OME files from other tools may differ.
            order = sorted(
                range(len(levels)),
                key=lambda i: levels[i].shape[-1] * levels[i].shape[-2],
                reverse=True,
            )
            levels = [levels[i] for i in order]
            self._level_axes = [lvl.axes for lvl in levels]
            self._level_shapes = [tuple(int(s) for s in lvl.shape) for lvl in levels]
            dims: list[tuple[int, int]] = []
            for axes, shape in zip(self._level_axes, self._level_shapes):
                # axes-aware: the last two array dims are NOT necessarily
                # (Y, X) — e.g. plain RGB TIFFs are YXS with the sample
                # axis last.
                h = shape[axes.index("Y")]
                w = shape[axes.index("X")]
                dims.append((w, h))
            self._level_dimensions = dims

            axes0 = self._level_axes[0]
            shape0 = self._level_shapes[0]
            if "C" in axes0:
                self._channel_count = int(shape0[axes0.index("C")])
            elif "S" in axes0 and int(shape0[axes0.index("S")]) > 1:
                # RGB(A) sample axis — treat samples as channels
                self._channel_count = int(shape0[axes0.index("S")])
            else:
                self._channel_count = 1
            if self._channel_count < 1:
                self._channel_count = 1

            self._channel_names = _ome_channel_names(tif.ome_metadata, self._channel_count)
            self._mpp = _ome_mpp(tif.ome_metadata)

        downsamples: list[float] = [1.0]
        w0, h0 = self._level_dimensions[0]
        for w, h in self._level_dimensions[1:]:
            ds = ((w0 / w) + (h0 / h)) / 2.0 if w and h else 1.0
            downsamples.append(max(downsamples[-1], ds))
        self._level_downsamples = downsamples

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._level_dimensions[0]

    @property
    def level_count(self) -> int:
        return len(self._level_dimensions)

    @property
    def level_dimensions(self) -> Sequence[tuple[int, int]]:
        return self._level_dimensions

    @property
    def level_downsamples(self) -> Sequence[float]:
        return self._level_downsamples

    @property
    def mpp(self) -> float | None:
        return self._mpp

    @property
    def channel_count(self) -> int:
        return self._channel_count

    @property
    def channel_names(self) -> Sequence[str]:
        return self._channel_names

    # -- zarr access ------------------------------------------------------

    def _arrays_for_thread(self) -> list:
        import zarr

        arrays = getattr(self._local, "arrays", None)
        if arrays is None:
            import tifffile

            pump = getattr(self, "_pump", None)
            if pump is not None and threading.current_thread() is not threading.main_thread():
                pump = None  # never pump Qt from a worker thread
            if pump is not None:
                pump()
            store = tifffile.imread(self._path, aszarr=True)
            if pump is not None:
                pump()
            root = zarr.open(store, mode="r")
            if pump is not None:
                pump()
            arrays = _collect_level_arrays(root)
            self._local.store = store
            self._local.arrays = arrays
            with self._stores_lock:
                self._stores.append(store)
        return arrays

    def _read_channels(self, level: int, xs: int, xe: int, ys: int, ye: int) -> np.ndarray:
        """Return array ``(C, ye-ys, xe-xs)`` for the level's pixel window.

        Channel axis is ``C`` when present, otherwise the RGB ``S`` sample
        axis; all other axes (T, Z, I, ...) take their first plane.
        """
        z = self._arrays_for_thread()[level]
        axes = self._level_axes[level]
        has_c = "C" in axes
        index: list = []
        for ax in axes:
            if ax == "Y":
                index.append(slice(ys, ye))
            elif ax == "X":
                index.append(slice(xs, xe))
            elif ax == "C":
                index.append(slice(None))
            elif ax == "S":
                # RGB(A) samples act as channels; if a real C axis exists
                # too, take the first sample plane only
                index.append(0 if has_c else slice(None))
            else:  # T, Z, I, ...: take the first plane
                index.append(0)
        data = np.asarray(z[tuple(index)])
        ypos = axes.index("Y")
        xpos = axes.index("X")
        if "C" in axes:
            cpos = axes.index("C")
            if not (cpos == 0 and ypos == 1 and xpos == 2):
                data = np.moveaxis(data, (cpos, ypos, xpos), (0, 1, 2))
        elif "S" in axes and data.ndim == 3:
            data = np.moveaxis(data, axes.index("S"), 0)
        else:
            data = data[np.newaxis, ...]
        return np.ascontiguousarray(data)

    def _scale_factors(self, channel: int, dtype: np.dtype) -> tuple[float, float]:
        """Per-channel ``(low, high)`` display range from the coarsest level."""
        if np.dtype(dtype) == np.uint8:
            return (0.0, 255.0)
        with self._scale_lock:
            factors = self._scale_cache.get(channel)
            if factors is not None:
                return factors
            plane = self._coarsest_plane(channel)
            if plane.size == 0:
                factors = (0.0, 1.0)
            else:
                step = max(1, int(math.sqrt(plane.size / 65536.0)))
                sample = plane[::step, ::step]
                lo, hi = np.percentile(sample, (0.5, 99.5))
                if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
                    lo, hi = float(plane.min()), float(plane.max())
                if hi <= lo:
                    hi = lo + 1.0
                factors = (float(lo), float(hi))
            self._scale_cache[channel] = factors
            return factors

    def _coarsest_plane(self, channel: int) -> np.ndarray:
        level = self.level_count - 1
        w, h = self._level_dimensions[level]
        return self._read_channels(level, 0, w, 0, h)[channel]

    def read_region(
        self,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        reduction: int = 0,
    ) -> np.ndarray:
        level = int(min(max(level, 0), self.level_count - 1))
        w_req, h_req = max(1, int(size[0])), max(1, int(size[1]))
        ds = self._level_downsamples[level]
        w_lvl, h_lvl = self._level_dimensions[level]
        x0 = int(location[0] / ds)
        y0 = int(location[1] / ds)

        # Clip the read window to the level; out-of-bounds stays alpha=0.
        xs, ys = max(x0, 0), max(y0, 0)
        xe, ye = min(x0 + w_req, w_lvl), min(y0 + h_req, h_lvl)
        cw, ch = max(xe - xs, 0), max(ye - ys, 0)

        rgb = np.zeros((h_req, w_req, 3), dtype=np.uint8)
        alpha = np.zeros((h_req, w_req, 1), dtype=np.uint8)
        if cw > 0 and ch > 0:
            data = self._read_channels(level, xs, xe, ys, ye)
            scaled = np.empty(data.shape, dtype=np.uint8)
            for c in range(data.shape[0]):
                lo, hi = self._scale_factors(c, data.dtype)
                scaled[c] = np.clip(
                    (data[c].astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255
                ).astype(np.uint8)

            n_ch = data.shape[0]
            mode = int(channel_mode)
            ox, oy = xs - x0, ys - y0
            if mode < 0:
                if n_ch == 1:
                    gray = scaled[0]
                    rgb[oy : oy + ch, ox : ox + cw, 0] = gray
                    rgb[oy : oy + ch, ox : ox + cw, 1] = gray
                    rgb[oy : oy + ch, ox : ox + cw, 2] = gray
                else:
                    for i in range(min(3, n_ch)):
                        rgb[oy : oy + ch, ox : ox + cw, i] = scaled[i]
            else:
                mode = min(mode, n_ch - 1)
                gray = scaled[mode]
                rgb[oy : oy + ch, ox : ox + cw, 0] = gray
                rgb[oy : oy + ch, ox : ox + cw, 1] = gray
                rgb[oy : oy + ch, ox : ox + cw, 2] = gray
            alpha[oy : oy + ch, ox : ox + cw, 0] = 255

        return np.concatenate([rgb, alpha], axis=2)

    def close(self) -> None:
        """Close the GUI thread's zarr store deterministically.

        Workers' thread-local stores are released when their pool threads
        exit.  Without this, the OME-TIFF stayed locked on Windows until a
        cyclic GC pass, so the file could not be renamed/deleted right after
        closing the tab.
        """
        store = getattr(self._local, "store", None)
        if store is not None:
            try:
                close = getattr(store, "close", None)
                if close is not None:
                    close()
            except Exception:
                pass
        self._local.store = None
        self._local.arrays = None
        with self._stores_lock:
            stores, self._stores = self._stores, []
        for store in stores:
            try:
                close = getattr(store, "close", None)
                if close is not None:
                    close()
            except Exception:
                pass


def _collect_level_arrays(root) -> list:
    """Pull pyramid level arrays out of a tifffile zarr store.

    A single-level file yields the array itself; a pyramidal OME-TIFF yields
    a group with digit-named arrays ("0", "1", ...), one per level.
    """
    import zarr

    if isinstance(root, zarr.Array):
        return [root]
    keys = sorted((k for k in root.keys() if str(k).isdigit()), key=lambda k: int(k))
    if not keys:
        raise ValueError("zarr store contains no pyramid levels")
    children = [root[k] for k in keys]
    if all(isinstance(c, zarr.Array) for c in children):
        return children
    # Some files nest levels under a series group; use the first series.
    first = children[0]
    sub = sorted(
        (k for k in first.keys() if str(k).isdigit()), key=lambda k: int(k)
    )
    arrays = [first[k] for k in sub]
    if arrays and all(isinstance(a, zarr.Array) for a in arrays):
        return arrays
    raise ValueError("could not locate pyramid level arrays in zarr store")


def _ome_channel_names(xml: str | None, count: int) -> tuple[str, ...]:
    names: list[str] = []
    if xml:
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            root = None
        if root is not None:
            for elem in root.iter():
                if elem.tag.rsplit("}", 1)[-1] == "Channel":
                    name = elem.attrib.get("Name")
                    names.append(name if name else "")
    while len(names) < count:
        names.append(f"Channel {len(names)}")
    return tuple(names[:count] if count else ())


def _ome_mpp(xml: str | None) -> float | None:
    if not xml:
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1] == "Pixels":
            sx = _parse_float(elem.attrib.get("PhysicalSizeX"))
            sy = _parse_float(elem.attrib.get("PhysicalSizeY"))
            if sx is not None and sy is not None:
                return (sx + sy) / 2.0
            if sx is not None:
                return sx
            if sy is not None:
                return sy
    return None


class BlankSource(SlideSource):
    """Constant-color canvas — the "slide" behind projection scenes
    (e.g. a UMAP from a .cloupe file: points in arbitrary coordinate space
    need a background, not a scan).

    A projection can span tens of thousands of scene units; a single level
    would make the viewport request thousands of 256-px tiles at overview.
    Virtual mip levels (all the same fill) keep it to a handful.
    """

    #: Virtual downsample ladder; the renderer picks the best level for zoom.
    _DOWNSAMPLES = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0)

    def __init__(self, width: float, height: float,
                 fill: tuple[int, int, int] = (30, 30, 33)) -> None:
        self._dimensions = (max(1, int(math.ceil(width))),
                            max(1, int(math.ceil(height))))
        self._fill = fill
        w, h = self._dimensions
        self._level_dims = [
            (max(1, int(math.ceil(w / ds))), max(1, int(math.ceil(h / ds))))
            for ds in self._DOWNSAMPLES
        ]

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._dimensions

    @property
    def level_count(self) -> int:
        return len(self._DOWNSAMPLES)

    @property
    def level_dimensions(self):
        return list(self._level_dims)

    @property
    def level_downsamples(self):
        return list(self._DOWNSAMPLES)

    @property
    def mpp(self) -> float | None:
        return None

    @property
    def channel_count(self) -> int:
        return 3

    @property
    def channel_names(self):
        return ("Red", "Green", "Blue")

    def read_region(
        self,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        reduction: int = 0,
    ) -> np.ndarray:
        level = int(min(max(level, 0), len(self._DOWNSAMPLES) - 1))
        ds = self._DOWNSAMPLES[level]
        lw, lh = self._level_dims[level]
        w_req, h_req = max(1, int(size[0])), max(1, int(size[1]))
        out = np.zeros((h_req, w_req, 4), dtype=np.uint8)
        x0, y0 = int(location[0] / ds), int(location[1] / ds)
        xs, ys = max(x0, 0), max(y0, 0)
        xe, ye = min(x0 + w_req, lw), min(y0 + h_req, lh)
        if xe <= xs or ye <= ys:
            return out
        ox, oy = xs - x0, ys - y0
        out[oy : oy + (ye - ys), ox : ox + (xe - xs), :3] = self._fill
        out[oy : oy + (ye - ys), ox : ox + (xe - xs), 3] = 255
        return out


class PlainImageSource(SlideSource):
    """Single-level source for ordinary image files (PNG/JPG/BMP).

    Handy for small utility images, ROIs and dataset patches; every thread
    gets its own PIL handle.
    """

    def __init__(self, path: str | Path) -> None:
        from PIL import Image

        self._path = str(path)
        with Image.open(self._path) as im:
            self._size = (int(im.width), int(im.height))
        # Virtual mip chain: single-level rasters (PNG/JPG/BMP) no longer make
        # the overview request thousands of full-resolution tiles.  Levels are
        # generated on the fly by resizing the requested region.
        levels = [self._size]
        w, h = self._size
        while max(w, h) > 256:
            w = max(1, (w + 1) // 2)
            h = max(1, (h + 1) // 2)
            if (w, h) == levels[-1]:
                break
            levels.append((w, h))
        self._levels = levels
        self._downsamples = [float(1 << i) for i in range(len(levels))]
        self._local = threading.local()
        self._images: list = []
        self._images_lock = threading.Lock()

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._size

    @property
    def level_count(self) -> int:
        return len(self._levels)

    @property
    def level_dimensions(self):
        return list(self._levels)

    @property
    def level_downsamples(self):
        return list(self._downsamples)

    @property
    def mpp(self) -> float | None:
        return None

    @property
    def channel_count(self) -> int:
        return 3

    @property
    def channel_names(self):
        return ("Red", "Green", "Blue")

    def _image(self):
        from PIL import Image

        im = getattr(self._local, "im", None)
        if im is None:
            im = Image.open(self._path)
            self._local.im = im
            with self._images_lock:
                self._images.append(im)
        return im

    def read_region(
        self,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        reduction: int = 0,
    ) -> np.ndarray:
        from PIL import Image

        w_req, h_req = max(1, int(size[0])), max(1, int(size[1]))
        lvl = int(min(max(int(level), 0), len(self._levels) - 1))
        ds = int(self._downsamples[lvl])
        x0, y0 = int(location[0]), int(location[1])
        img_w, img_h = self._size
        out = np.zeros((h_req, w_req, 4), dtype=np.uint8)
        # Output pixels whose level-0 footprint intersects the image.
        ix0 = max(0, (-x0 + ds - 1) // ds) if x0 < 0 else 0
        iy0 = max(0, (-y0 + ds - 1) // ds) if y0 < 0 else 0
        ix1 = min(w_req, (img_w - x0 + ds - 1) // ds) if x0 < img_w else 0
        iy1 = min(h_req, (img_h - y0 + ds - 1) // ds) if y0 < img_h else 0
        if ix1 <= ix0 or iy1 <= iy0:
            return out
        sx0, sy0 = x0 + ix0 * ds, y0 + iy0 * ds
        sx1 = min(img_w, x0 + ix1 * ds)
        sy1 = min(img_h, y0 + iy1 * ds)
        crop = self._image().crop((sx0, sy0, sx1, sy1)).convert("RGB")
        target = (ix1 - ix0, iy1 - iy0)
        if lvl > 0 or crop.size != target:
            crop = crop.resize(target, Image.Resampling.BILINEAR)
        arr = np.asarray(crop, dtype=np.uint8)
        out[iy0:iy1, ix0:ix1, :3] = arr
        out[iy0:iy1, ix0:ix1, 3] = 255
        mode = int(channel_mode)
        if mode >= 0:
            plane = min(mode, 2)
            gray = out[..., plane].copy()
            out[..., 0] = gray
            out[..., 1] = gray
            out[..., 2] = gray
        return out

    def close(self) -> None:
        im = getattr(self._local, "im", None)
        if im is not None:
            im.close()
            self._local.im = None
        with self._images_lock:
            images, self._images = self._images, []
        for image in images:
            try:
                image.close()
            except Exception:
                pass


def open_slide(path: str | Path) -> SlideSource:
    """Open *path* with the backend matching its extension."""
    ext = Path(path).suffix.lower()
    if ext in SVS_EXTENSIONS:
        from .svs import SvsSource

        try:
            return SvsSource(path)
        except Exception as exc:
            raise ValueError(
                f"{path}: this SVS variant is not supported by the built-in "
                f"reader ({type(exc).__name__}: {exc}). Convert the slide to "
                f"an OME/pyramidal TIFF (e.g. with tifftools or bioformats2raw)."
            ) from exc
    if ext in QPTIFF_EXTENSIONS:
        from .qptiff import QptiffSource

        return QptiffSource(path)
    if ext in TIFF_EXTENSIONS:
        try:
            return OmeTiffSource(path)
        except Exception:
            # non-OME pyramidal TIFFs (e.g. HEST WSIs) whose series assembly
            # tifffile refuses: our own reader handles them fine
            from .svs import SvsSource

            return SvsSource(path)
    if ext in PLAIN_IMAGE_EXTENSIONS:
        return PlainImageSource(path)
    raise ValueError(
        f"Unsupported file extension '{ext}'. "
        f"Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
    )
