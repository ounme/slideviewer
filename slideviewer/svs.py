"""Aperio SVS reader with direct, tile-level access to the file.

SVS is a tiled TIFF: pyramid levels are separate IFDs of JPEG (with a
shared JPEGTables stream) or JPEG2000 tiles.  This module owns the
container end to end instead of going through OpenSlide:

* a minimal classic-TIFF/BigTIFF IFD parser reads only the tags we need;
* every worker thread gets its own file handle, so tile fetches are plain
  seek+read with zero locking and full parallelism;
* only the tiles intersecting the requested window are decoded — JPEG via
  the shared-tables trick (SOI + tables-without-SOI/EOI + tile-without-SOI),
  JPEG2000 codestreams directly;
* codec work is delegated to imagecodecs when installed, Pillow otherwise.

Anything outside the supported subset (8-bit RGB, chunky, tiled, JPEG /
Aperio-JP2000) raises; :func:`slideviewer.sources.open_slide` wraps the error
in a clear message with conversion advice (there is no OpenSlide fallback).
"""

from __future__ import annotations

import re
import struct
import threading
from pathlib import Path

import numpy as np

from .sources import SlideSource

# TIFF tags (ids) we parse.
T_NEW_SUBFILE_TYPE = 254
T_IMAGE_WIDTH = 256
T_IMAGE_LENGTH = 257
T_COMPRESSION = 259
T_PHOTOMETRIC = 262
T_IMAGE_DESCRIPTION = 270
T_SAMPLES_PER_PIXEL = 277
T_PLANAR_CONFIG = 284
T_TILE_WIDTH = 322
T_TILE_LENGTH = 323
T_TILE_OFFSETS = 324
T_TILE_BYTE_COUNTS = 325
T_JPEG_TABLES = 347
T_X_RESOLUTION = 282
T_Y_RESOLUTION = 283
T_RESOLUTION_UNIT = 296

COMPRESSION_JPEG = 7
COMPRESSION_DEFLATE = 8
COMPRESSION_LZW = 5
COMPRESSION_ADOBE_DEFLATE = 32946
COMPRESSION_JP2K_RGB = 33003  # Aperio JP2000 RGB
COMPRESSION_JP2K_YCC = 33005  # Aperio JP2000 YCbCr
COMPRESSIONS_JP2K = (COMPRESSION_JP2K_RGB, COMPRESSION_JP2K_YCC)
#: Everything our own reader can decode (deflate via imagecodecs/Pillow-free path).
COMPRESSIONS_SUPPORTED = COMPRESSIONS_JP2K + (COMPRESSION_JPEG,
                                              COMPRESSION_DEFLATE,
                                              COMPRESSION_ADOBE_DEFLATE)

#: Bytes per TIFF field type (1..18); used to skip tags we do not parse.
_TYPE_SIZES = {
    1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4,
    10: 8, 11: 4, 12: 8, 13: 4, 14: 8, 15: 8, 16: 8, 17: 8, 18: 8,
}
#: struct formats for the scalar/array types we actually decode
#: (1=BYTE, 7=UNDEFINED — raw bytes such as JPEGTables — 3=SHORT,
#: 4=LONG, 16=LONG8).
_TYPE_FMT = {1: "B", 7: "B", 3: "H", 4: "I", 16: "Q"}
#: RATIONAL/SRATIONAL: pairs of unsigned/signed LONGs (e.g. XResolution).
_TYPE_RATIONAL = {5: "I", 10: "i"}
_TYPE_DECODED = {**_TYPE_FMT, **_TYPE_RATIONAL}

_MPP_RE = re.compile(r"(?i)\bmpp\s*=\s*([0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?)")


def _mpp_from_resolution_tags(tags: dict) -> float | None:
    """Standard TIFF fallback: XResolution/YResolution + ResolutionUnit.

    HEST and many scanners write the pixel size only there (no Aperio-style
    ``mpp=`` in the description).  Unit 2 = inch (25400 µm), 3 = cm (1e4 µm).
    """
    unit = int(tags.get(T_RESOLUTION_UNIT, 1))
    um_per_unit = {2: 25400.0, 3: 10000.0}.get(unit)
    if um_per_unit is None:
        return None
    vals = []
    for key in (T_X_RESOLUTION, T_Y_RESOLUTION):
        v = tags.get(key)
        if v is None:
            continue
        if isinstance(v, (tuple, list)) and len(v) == 2:
            num, den = float(v[0]), float(v[1])
            res = num / den if den else 0.0
        else:
            res = float(v)
        if res > 0:
            vals.append(res)
    if not vals:
        return None
    res = sum(vals) / len(vals)
    return um_per_unit / res

_TILE_SIZE_MAX = 4096


class _Level:
    """One pyramid level: a tiled IFD."""

    __slots__ = (
        "width", "height", "tile_w", "tile_h", "tiles_x", "tiles_y",
        "offsets", "bytecounts", "jpeg_tables", "compression",
    )


def _read_ifd(fh, endian: str, bigtiff: bool, offset: int) -> tuple[dict, int]:
    """Parse one IFD at ``offset``; returns (tags, next_ifd_offset)."""
    fh.seek(offset)
    if bigtiff:
        (count,) = struct.unpack(endian + "Q", fh.read(8))
        entry_size, fmt = 20, endian + "HHQQ"
    else:
        (count,) = struct.unpack(endian + "H", fh.read(2))
        entry_size, fmt = 12, endian + "HHII"
    tags: dict[int, object] = {}
    for _ in range(count):
        entry = fh.read(entry_size)
        if len(entry) < entry_size:
            break
        tag, ftype, num, value = struct.unpack(fmt, entry)
        size = _TYPE_SIZES.get(ftype)
        if size is None:
            continue
        nbytes = size * num
        if nbytes > 64 * 1024 * 1024:
            continue  # corrupt/hostile tag size: do not allocate GBs
        inline = 8 if bigtiff else 4
        if ftype == 2:  # ASCII
            if nbytes <= inline:
                raw = struct.pack(endian + ("Q" if bigtiff else "I"), value)[:nbytes]
            else:
                pos = fh.tell()  # external read must not desync entry walking
                raw = _read_at(fh, value, nbytes)
                fh.seek(pos)
            tags[tag] = raw.decode("latin-1", "replace").rstrip("\x00")
        elif ftype in _TYPE_DECODED and nbytes <= inline:
            raw = struct.pack(endian + ("Q" if bigtiff else "I"), value)[:nbytes]
            tags[tag] = _unpack_array(raw, endian, ftype, num)
        elif ftype in _TYPE_DECODED:
            pos = fh.tell()
            tags[tag] = _unpack_array(_read_at(fh, value, nbytes), endian, ftype, num)
            fh.seek(pos)
        # other types: skipped (size known, value not needed)
    next_offset_fmt = endian + ("Q" if bigtiff else "I")
    (next_offset,) = struct.unpack(next_offset_fmt, fh.read(struct.calcsize(next_offset_fmt)))
    return tags, next_offset


def _read_at(fh, offset: int, nbytes: int) -> bytes:
    fh.seek(offset)
    return fh.read(nbytes)


def _unpack_array(raw: bytes, endian: str, ftype: int, num: int):
    if ftype in _TYPE_RATIONAL:
        vals = struct.unpack(endian + _TYPE_RATIONAL[ftype] * 2 * num, raw)
        out = [(vals[2 * i], vals[2 * i + 1]) for i in range(num)]
        return out[0] if num == 1 else out
    fmt = _TYPE_FMT[ftype]
    values = struct.unpack(endian + fmt * num, raw)
    return values[0] if num == 1 else list(values)


def _decode_tile(
    data: bytes, compression: int, jpeg_tables: bytes | None,
    reduction: int = 0, tile_size: tuple[int, int] | None = None,
) -> np.ndarray:
    """Decode one tile to an RGB ``uint8`` array.

    ``reduction`` (JPEG2000 only) skips DWT resolution levels: the returned
    array is roughly ``tile / 2**reduction`` pixels per side.
    """
    if compression in (COMPRESSION_DEFLATE, COMPRESSION_ADOBE_DEFLATE):
        import imagecodecs

        try:
            raw = np.frombuffer(imagecodecs.zlib_decode(data), dtype=np.uint8)
        except Exception:
            raw = np.frombuffer(imagecodecs.deflate_decode(data), dtype=np.uint8)
        th, tw = tile_size if tile_size else (0, 0)
        if th and tw and raw.size >= th * tw * 3:
            return raw[: th * tw * 3].reshape(th, tw, 3)
        raise ValueError("deflate tile size mismatch")
    if compression == COMPRESSION_JPEG:
        # Full streams decode as-is; only abbreviated tiles (shared
        # JPEGTables, e.g. Aperio) need the tables spliced in.
        rebuilt = None
        if jpeg_tables is not None:
            rebuilt = b"\xff\xd8" + jpeg_tables[2:-2] + data[2:]
        try:
            import imagecodecs

            try:
                return imagecodecs.jpeg_decode(data, colorspace="rgb")
            except Exception:
                if rebuilt is None:
                    raise
                return imagecodecs.jpeg_decode(rebuilt, colorspace="rgb")
        except ImportError:
            from PIL import Image

            import io

            for candidate in ((data, rebuilt) if rebuilt is not None else (data,)):
                try:
                    with Image.open(io.BytesIO(candidate)) as im:
                        # ask the decoder for YCbCr and convert ourselves:
                        # Pillow mislabels raw YCbCr as RGB on these streams
                        im.draft("YCbCr", im.size)
                        return np.asarray(im.convert("RGB"))
                except Exception:
                    continue
            raise ValueError("could not decode JPEG tile")
    if compression in COMPRESSIONS_JP2K:
        try:
            import imagecodecs

            return imagecodecs.jpeg2k_decode(data, skipres=reduction)
        except ImportError:
            if reduction:
                raise ValueError(
                    "reduced JPEG2000 reads require the imagecodecs package"
                )
            from PIL import Image

            import io

            with Image.open(io.BytesIO(data)) as im:
                return np.asarray(im.convert("RGB"))
    raise ValueError(f"unsupported tile compression {compression}")


class SvsSource(SlideSource):
    """Random-access reader over an Aperio SVS pyramid.

    Implements the :class:`slideviewer.sources.SlideSource` interface.
    Thread-safe for concurrent ``read_region`` calls: parsing state is
    read-only after construction and every thread reads tiles through its
    own file handle.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._local = threading.local()
        self._handles: list = []
        self._handles_lock = threading.Lock()
        self._closed = False
        try:
            import imagecodecs  # noqa: F401

            self._has_imagecodecs = True
        except Exception:
            self._has_imagecodecs = False

        with open(self._path, "rb") as fh:
            header = fh.read(16)
            if len(header) < 8 or header[:2] not in (b"II", b"MM"):
                raise ValueError(f"{self._path}: not a TIFF file")
            self._endian = "<" if header[:2] == b"II" else ">"
            (magic,) = struct.unpack(self._endian + "H", header[2:4])
            if magic == 42:
                bigtiff = False
                (first,) = struct.unpack(self._endian + "I", header[4:8])
            elif magic == 43:
                bigtiff = True
                (first,) = struct.unpack(self._endian + "Q", header[8:16])
            else:
                raise ValueError(f"{self._path}: not a TIFF file (magic {magic})")

            ifds = []
            offset = first
            seen_offsets: set[int] = set()
            while offset:
                if offset in seen_offsets:
                    raise ValueError(f"{self._path}: cyclic TIFF IFD chain")
                seen_offsets.add(offset)
                tags, offset = _read_ifd(fh, self._endian, bigtiff, offset)
                ifds.append(tags)

        self._levels: list[_Level] = []
        description = ""
        page0_tags: dict | None = None
        for tags in ifds:
            if page0_tags is None:
                page0_tags = tags
            if T_TILE_OFFSETS not in tags or T_IMAGE_WIDTH not in tags:
                continue  # thumbnails, label, macro: not pyramid levels
            level = _Level()
            level.width = int(tags[T_IMAGE_WIDTH])
            level.height = int(tags[T_IMAGE_LENGTH])
            level.tile_w = int(tags.get(T_TILE_WIDTH, 0))
            level.tile_h = int(tags.get(T_TILE_LENGTH, 0))
            if not (0 < level.tile_w <= _TILE_SIZE_MAX and 0 < level.tile_h <= _TILE_SIZE_MAX):
                continue
            if int(tags.get(T_SAMPLES_PER_PIXEL, 1)) != 3:
                continue
            if int(tags.get(T_PHOTOMETRIC, 2)) != 2:  # RGB
                continue
            if int(tags.get(T_PLANAR_CONFIG, 1)) != 1:  # chunky
                continue
            level.compression = int(tags.get(T_COMPRESSION, 1))
            if level.compression not in COMPRESSIONS_SUPPORTED:
                continue
            offsets = tags[T_TILE_OFFSETS]
            counts = tags[T_TILE_BYTE_COUNTS]
            level.offsets = [int(offsets)] if isinstance(offsets, int) else offsets
            level.bytecounts = [int(counts)] if isinstance(counts, int) else counts
            level.tiles_x = (level.width + level.tile_w - 1) // level.tile_w
            level.tiles_y = (level.height + level.tile_h - 1) // level.tile_h
            jt = tags.get(T_JPEG_TABLES)
            level.jpeg_tables = bytes(jt) if jt else None
            self._levels.append(level)
            if not description:
                description = str(tags.get(T_IMAGE_DESCRIPTION, ""))

        if not self._levels:
            raise ValueError(f"{self._path}: no supported tiled pyramid levels")
        self._levels.sort(key=lambda lv: lv.width * lv.height, reverse=True)

        dims: list[tuple[int, int]] = [(lv.width, lv.height) for lv in self._levels]
        self._dimensions = dims[0]
        downsamples: list[float] = [1.0]
        w0, h0 = dims[0]
        for w, h in dims[1:]:
            ds = ((w0 / w) + (h0 / h)) / 2.0 if w and h else 1.0
            downsamples.append(max(downsamples[-1], ds))
        self._downsamples = downsamples

        m = _MPP_RE.search(description)
        self._mpp = float(m.group(1)) if m else None
        if self._mpp is None and page0_tags is not None:
            self._mpp = _mpp_from_resolution_tags(page0_tags)

    # -- SlideSource interface ---------------------------------------------

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._dimensions

    @property
    def level_count(self) -> int:
        return len(self._levels)

    @property
    def level_dimensions(self):
        return [(lv.width, lv.height) for lv in self._levels]

    @property
    def level_downsamples(self):
        return list(self._downsamples)

    @property
    def mpp(self) -> float | None:
        return self._mpp

    @property
    def channel_count(self) -> int:
        return 3

    @property
    def channel_names(self):
        return ("Red", "Green", "Blue")

    # -- tile access ---------------------------------------------------------

    def _handle(self):
        fh = getattr(self._local, "fh", None)
        if fh is None:
            fh = open(self._path, "rb")
            self._local.fh = fh
            with self._handles_lock:
                self._handles.append(fh)
        return fh

    def _tile_bytes(self, level: _Level, tile_index: int) -> bytes:
        fh = self._handle()
        fh.seek(level.offsets[tile_index])
        return fh.read(level.bytecounts[tile_index])

    def supports_reduction(self, level: int) -> bool:
        """JPEG2000 tiles carry a DWT pyramid — readable at reduced
        resolution; JPEG tiles do not."""
        level = int(min(max(level, 0), len(self._levels) - 1))
        return (
            self._levels[level].compression in COMPRESSIONS_JP2K
            and self._has_imagecodecs
        )

    def read_region(
        self,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        reduction: int = 0,
    ) -> np.ndarray:
        level = int(min(max(level, 0), len(self._levels) - 1))
        w_req = max(1, int(size[0]))
        h_req = max(1, int(size[1]))
        lv = self._levels[level]
        ds = self._downsamples[level]
        x0 = int(location[0] / ds)
        y0 = int(location[1] / ds)
        if lv.compression not in COMPRESSIONS_JP2K:
            reduction = 0
        reduction = max(0, min(int(reduction), 6))

        # ``out`` is (h_req, w_req) REDUCED pixels; the native window it
        # covers is 2**reduction times larger on the level.  The reduced
        # grid is anchored at native (0, 0), so out[r] <-> reduced row
        # anchor_i + r where anchor_i = y0 >> reduction.
        out = np.zeros((h_req, w_req, 4), dtype=np.uint8)
        s = 1 << reduction
        w_n = w_req << reduction
        h_n = h_req << reduction
        xs, ys = max(x0, 0), max(y0, 0)
        xe, ye = min(x0 + w_n, lv.width), min(y0 + h_n, lv.height)
        if xe <= xs or ye <= ys:
            return out
        anchor_j = x0 >> reduction
        anchor_i = y0 >> reduction
        j_start = (xs + s - 1) >> reduction  # first reduced col in bounds
        j_end = min(anchor_j + w_req, ((xe - 1) >> reduction) + 1)
        i_start = (ys + s - 1) >> reduction
        i_end = min(anchor_i + h_req, ((ye - 1) >> reduction) + 1)
        if j_end > j_start and i_end > i_start:
            out[i_start - anchor_i : i_end - anchor_i,
                j_start - anchor_j : j_end - anchor_j, 3] = 255

        tx0, tx1 = xs // lv.tile_w, (xe - 1) // lv.tile_w
        ty0, ty1 = ys // lv.tile_h, (ye - 1) // lv.tile_h
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                idx = ty * lv.tiles_x + tx
                tile = _decode_tile(
                    self._tile_bytes(lv, idx),
                    lv.compression,
                    lv.jpeg_tables,
                    reduction,
                    (lv.tile_h, lv.tile_w),
                )
                if tile.ndim == 2:  # defensive: gray tile in an RGB file
                    tile = np.stack((tile,) * 3, axis=-1)
                # the tile's origin on the reduced grid
                gx0_r = (tx * lv.tile_w) >> reduction
                gy0_r = (ty * lv.tile_h) >> reduction
                ax0 = max(j_start - gx0_r, 0)
                ay0 = max(i_start - gy0_r, 0)
                ax1 = min(j_end - gx0_r, tile.shape[1])
                ay1 = min(i_end - gy0_r, tile.shape[0])
                if ax1 <= ax0 or ay1 <= ay0:
                    continue
                out[
                    gy0_r + ay0 - anchor_i : gy0_r + ay1 - anchor_i,
                    gx0_r + ax0 - anchor_j : gx0_r + ax1 - anchor_j,
                    :3,
                ] = tile[ay0:ay1, ax0:ax1]

        mode = int(channel_mode)
        if mode >= 0:
            plane = min(mode, 2)
            gray = out[..., plane].copy()
            out[..., 0] = gray
            out[..., 1] = gray
            out[..., 2] = gray
        return out

    def close(self) -> None:
        self._closed = True
        fh = getattr(self._local, "fh", None)
        if fh is not None:
            try:
                fh.close()
            finally:
                self._local.fh = None
        with self._handles_lock:
            handles, self._handles = self._handles, []
        for handle in handles:
            try:
                handle.close()
            except Exception:
                pass

    def __enter__(self) -> "SvsSource":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False
