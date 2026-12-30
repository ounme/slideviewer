"""QPTIFF (QuPath / PerkinElmer-Akoya) reader with direct tile access.

QPTIFF is a TIFF variant where every channel owns its own pyramid: the
IFDs of channel *k* at all resolutions share the ``SampleIndex="k"`` from
the ``<PerkinElmer-QPI-ImageDescription>`` XML embedded in each IFD's
ImageDescription (inForm writes the full XML document into every IFD).
Grouping rules, in order of preference:

* if an IFD's description names exactly one sample index, assign directly;
* otherwise (full XML repeated per IFD) rank the tiled IFDs of each
  equal-size tier in file order and take ``rank % n_channels`` — this
  covers both level-major and channel-major layouts;
* with no XML at all, the file degenerates to a single-channel pyramid.

Tiles are fetched per-thread through private file handles and decoded
only when they intersect the requested window (LZW / Deflate via
imagecodecs, JPEG through the same helpers as the SVS reader).  Anything
outside the supported subset raises so ``open_slide`` can react.
"""

from __future__ import annotations

import re
import struct
import threading
from pathlib import Path

import numpy as np

from .sources import SlideSource
from .svs import (
    COMPRESSION_JPEG,
    _read_ifd,
)

COMPRESSION_LZW = 5
COMPRESSION_DEFLATE = 8
COMPRESSION_ADOBE_DEFLATE = 32946

_IMAGE_RE = re.compile(r"<Image\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_NAME_RE = re.compile(r"<Name>\s*([^<]+?)\s*</Name>", re.IGNORECASE)
_MPP_RE = re.compile(r"(?i)\bmpp\s*=\s*([0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?)")


class _Plane:
    """One pyramid level of one channel: a tiled IFD."""

    __slots__ = (
        "width", "height", "tile_w", "tile_h", "tiles_x", "tiles_y",
        "offsets", "bytecounts", "jpeg_tables", "compression", "spp",
    )


def _image_blocks(description: str) -> list[dict[str, str]]:
    blocks = []
    for match in _IMAGE_RE.finditer(description or ""):
        blocks.append({k: v for k, v in _ATTR_RE.findall(match.group(0))})
    return blocks


def _channel_name(description: str) -> str | None:
    """Top-level ``<Name>`` of a QPI description (Vectra/Polaris writes the
    channel there); ignores the duplicate inside ``<Filter>``."""
    match = _NAME_RE.search(description or "")
    return match.group(1) if match else None


def _decode_jpeg_any(data: bytes, jpeg_tables: bytes | None) -> np.ndarray:
    """Decode a JPEG tile; grayscale or RGB, full or abbreviated stream.

    Full streams (JFIF header included, e.g. Vectra/Polaris) are tried
    first; only abbreviated tiles (Aperio, shared JPEGTables) get the
    tables spliced in.  Unlike the SVS variant this must not assume color:
    fluorescence channels are single-component JPEGs, and
    ``colorspace="rgb"`` on those fails with "Bogus JPEG colorspace".
    """
    candidates = [data]
    if jpeg_tables is not None:
        candidates.append(b"\xff\xd8" + jpeg_tables[2:-2] + data[2:])
    try:
        import imagecodecs
    except ImportError:
        from PIL import Image

        import io

        for candidate in candidates:
            try:
                with Image.open(io.BytesIO(candidate)) as im:
                    im.draft("YCbCr", im.size)
                    return np.asarray(im.convert("RGB"))
            except Exception:
                continue
        raise ValueError("could not decode JPEG tile")
    tile = None
    used = None
    for candidate in candidates:
        try:
            tile = imagecodecs.jpeg_decode(candidate)
            used = candidate
            break
        except Exception:
            continue
    if tile is None:
        raise ValueError("could not decode JPEG tile")
    if tile.ndim == 3:
        # three-component stream: ensure proper YCbCr -> RGB conversion
        # (raw streams decode to YCbCr planes mislabeled as RGB)
        try:
            tile = imagecodecs.jpeg_decode(used, colorspace="rgb")
        except Exception:
            pass
    return tile


class QptiffSource(SlideSource):
    """Multi-channel pyramidal QPTIFF reader (see module docstring)."""

    def __init__(self, path: str | Path) -> None:
        self._path = str(path)
        self._local = threading.local()
        self._handles: list = []
        self._handles_lock = threading.Lock()
        self._closed = False

        ifds: list[tuple[dict, int]] = []  # (tags, file_order)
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
            offset, order = first, 0
            seen_offsets: set[int] = set()
            while offset:
                if offset in seen_offsets:
                    raise ValueError(f"{self._path}: cyclic TIFF IFD chain")
                seen_offsets.add(offset)
                tags, offset = _read_ifd(fh, self._endian, bigtiff, offset)
                ifds.append((tags, order))
                order += 1

        description = ""
        tiled: list[tuple[dict, int]] = []
        for tags, order in ifds:
            if 324 not in tags or 256 not in tags:
                continue  # thumbnails / labels are not pyramid levels
            if int(tags.get(277, 1)) not in (1, 3):  # SamplesPerPixel
                continue
            if int(tags.get(284, 1)) != 1:  # chunky only
                continue
            compression = int(tags.get(259, 1))
            if compression not in (
                COMPRESSION_LZW, COMPRESSION_DEFLATE, COMPRESSION_ADOBE_DEFLATE,
                COMPRESSION_JPEG,
            ):
                continue
            tiled.append((tags, order))
            if not description:
                description = str(tags.get(270, ""))
        if not tiled:
            raise ValueError(f"{self._path}: no supported tiled pyramid IFDs")

        # -- channel assignment ------------------------------------------------
        # Three signals, in order of preference:
        # 1. `<Image SampleIndex="k" ...>` attributes (inForm-style, either
        #    one block per IFD or the full XML repeated in every IFD);
        # 2. the top-level `<Name>` element of the IFD's own description —
        #    Vectra/Polaris writes the channel name there (no SampleIndex);
        # 3. rank within equal-size tiers (no metadata at all).
        names: dict[int, str] = {}
        per_ifd: list[set[int]] = []
        name_of_ifd: list[str | None] = []
        for tags, _ in tiled:
            desc = str(tags.get(270, ""))
            blocks = _image_blocks(desc)
            indices = set()
            for block in blocks:
                if "SampleIndex" in block:
                    idx = int(block["SampleIndex"])
                    indices.add(idx)
                    if block.get("Name"):
                        names[idx] = block["Name"]
            per_ifd.append(indices)
            name_of_ifd.append(_channel_name(desc))

        sample_of: list[int] | None = None
        n_channels = 1

        if any(per_ifd) and all(len(s) == 1 for s in per_ifd):
            sample_of = [next(iter(s)) for s in per_ifd]
            n_channels = (max(names) + 1) if names else (max(sample_of) + 1)

        if sample_of is None and any(name_of_ifd):
            key_to_sample: dict[str, int] = {}
            for name in name_of_ifd:
                if name and name not in key_to_sample:
                    key_to_sample[name] = len(key_to_sample)
            names = {i: n for n, i in key_to_sample.items()}
            n_channels = max(len(key_to_sample), 1)
            tiers: dict[tuple[int, int], int] = {}
            assigned: list[int] = []
            for (tags, _), name in zip(tiled, name_of_ifd):
                if name and name in key_to_sample:
                    assigned.append(key_to_sample[name])
                    continue
                size = (int(tags[256]), int(tags[257]))
                rank = tiers.get(size, 0)
                tiers[size] = rank + 1
                assigned.append(rank % n_channels)
            sample_of = assigned

        if sample_of is None:
            tiers = {}
            sample_of = []
            n_channels = (max(names) + 1) if names else 1
            for tags, _ in tiled:
                size = (int(tags[256]), int(tags[257]))
                rank = tiers.get(size, 0)
                tiers[size] = rank + 1
                sample_of.append(rank % n_channels)

        if max(sample_of, default=0) >= n_channels:
            n_channels = max(sample_of) + 1

        # -- build per-channel level lists --------------------------------------
        groups: list[list[_Plane]] = [[] for _ in range(n_channels)]
        for (tags, order), sample in zip(tiled, sample_of):
            plane = _Plane()
            plane.width = int(tags[256])
            plane.height = int(tags[257])
            plane.tile_w = int(tags.get(322, 0))
            plane.tile_h = int(tags.get(323, 0))
            if plane.tile_w <= 0 or plane.tile_h <= 0:
                continue
            plane.spp = int(tags.get(277, 1))
            plane.compression = int(tags.get(259, 1))
            offsets = tags[324]
            counts = tags[325]
            plane.offsets = [int(offsets)] if isinstance(offsets, int) else [int(v) for v in offsets]
            plane.bytecounts = [int(counts)] if isinstance(counts, int) else [int(v) for v in counts]
            plane.tiles_x = (plane.width + plane.tile_w - 1) // plane.tile_w
            plane.tiles_y = (plane.height + plane.tile_h - 1) // plane.tile_h
            if len(plane.offsets) < plane.tiles_x * plane.tiles_y \
                    or len(plane.bytecounts) < plane.tiles_x * plane.tiles_y:
                continue  # truncated/odd IFD: do not crash tile reads
            jt = tags.get(347)
            plane.jpeg_tables = bytes(jt) if jt else None
            groups[sample].append(plane)

        self._groups = [sorted(g, key=lambda p: p.width * p.height, reverse=True) for g in groups]
        self._groups = [g for g in self._groups if g]
        if not self._groups:
            raise ValueError(f"{self._path}: no pyramid levels after grouping")
        n_channels = len(self._groups)
        self._channel_names = tuple(
            names.get(i) or f"Channel {i}" for i in range(n_channels)
        )

        # All channels share one level geometry (verified loosely by taking
        # the finest group and the shortest level stack).
        base = self._groups[0]
        self._dimensions = (base[0].width, base[0].height)
        n_levels = min(len(g) for g in self._groups)
        dims = [(p.width, p.height) for p in base[:n_levels]]
        downsamples: list[float] = [1.0]
        w0, h0 = dims[0]
        for w, h in dims[1:]:
            ds = ((w0 / w) + (h0 / h)) / 2.0 if w and h else 1.0
            downsamples.append(max(downsamples[-1], ds))
        self._level_dimensions = dims
        self._downsamples = downsamples

        m = _MPP_RE.search(description)
        self._mpp = float(m.group(1)) if m else None

    # -- SlideSource interface ---------------------------------------------

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._dimensions

    @property
    def level_count(self) -> int:
        return len(self._level_dimensions)

    @property
    def level_dimensions(self):
        return list(self._level_dimensions)

    @property
    def level_downsamples(self):
        return list(self._downsamples)

    @property
    def mpp(self) -> float | None:
        return self._mpp

    @property
    def channel_count(self) -> int:
        return len(self._groups)

    @property
    def channel_names(self):
        return self._channel_names

    # -- tile access ---------------------------------------------------------

    def _handle(self):
        fh = getattr(self._local, "fh", None)
        if fh is None:
            fh = open(self._path, "rb")
            self._local.fh = fh
            with self._handles_lock:
                self._handles.append(fh)
        return fh

    def _tile_bytes(self, plane: _Plane, tile_index: int) -> bytes:
        fh = self._handle()
        fh.seek(plane.offsets[tile_index])
        return fh.read(plane.bytecounts[tile_index])

    def _decode_plane_tile(self, plane: _Plane, data: bytes) -> np.ndarray:
        spp = plane.spp
        if plane.compression == COMPRESSION_JPEG:
            return _decode_jpeg_any(data, plane.jpeg_tables)
        try:
            import imagecodecs
        except ImportError as exc:
            raise ValueError(
                f"{self._path}: {plane.compression} tiles need the imagecodecs package"
            ) from exc
        if plane.compression == COMPRESSION_LZW:
            raw = imagecodecs.lzw_decode(data)
        else:  # deflate / adobe deflate
            try:
                raw = imagecodecs.zlib_decode(data)
            except Exception:
                raw = imagecodecs.deflate_decode(data)
        if isinstance(raw, (bytes, bytearray, memoryview)):
            flat = np.frombuffer(raw, dtype=np.uint8)
        else:
            flat = np.asarray(raw, dtype=np.uint8).reshape(-1)
        pixels = plane.tile_w * plane.tile_h * spp
        if flat.size < pixels:
            raise ValueError("short tile data")
        tile = flat[:pixels].reshape(plane.tile_h, plane.tile_w, spp)
        if spp == 1:
            tile = tile[..., 0]
        return tile

    def _read_plane_window(
        self, plane: _Plane, x0: int, y0: int, w_req: int, h_req: int
    ) -> np.ndarray:
        """One channel plane as (h_req, w_req, spp) uint8, zero outside."""
        out = np.zeros((h_req, w_req, plane.spp), dtype=np.uint8)
        xs, ys = max(x0, 0), max(y0, 0)
        xe, ye = min(x0 + w_req, plane.width), min(y0 + h_req, plane.height)
        if xe <= xs or ye <= ys:
            return out
        ox, oy = xs - x0, ys - y0
        tx0, tx1 = xs // plane.tile_w, (xe - 1) // plane.tile_w
        ty0, ty1 = ys // plane.tile_h, (ye - 1) // plane.tile_h
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                idx = ty * plane.tiles_x + tx
                tile = self._decode_plane_tile(plane, self._tile_bytes(plane, idx))
                if tile.ndim == 2:
                    tile = tile[..., np.newaxis]
                gx0, gy0 = tx * plane.tile_w, ty * plane.tile_h
                ax0, ay0 = max(xs - gx0, 0), max(ys - gy0, 0)
                ax1 = min(xe - gx0, plane.tile_w, tile.shape[1])
                ay1 = min(ye - gy0, plane.tile_h, tile.shape[0])
                if ax1 <= ax0 or ay1 <= ay0:
                    continue
                out[oy + (gy0 + ay0) - ys : oy + (gy0 + ay1) - ys,
                    ox + (gx0 + ax0) - xs : ox + (gx0 + ax1) - xs] = tile[ay0:ay1, ax0:ax1]
        return out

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
        ds = self._downsamples[level]
        x0 = int(location[0] / ds)
        y0 = int(location[1] / ds)

        out = np.zeros((h_req, w_req, 4), dtype=np.uint8)
        planes = [g[level] for g in self._groups]
        base = planes[0]
        xs, ys = max(x0, 0), max(y0, 0)
        xe, ye = min(x0 + w_req, base.width), min(y0 + h_req, base.height)
        if xe <= xs or ye <= ys:
            return out
        ox, oy = xs - x0, ys - y0
        out[oy : oy + (ye - ys), ox : ox + (xe - xs), 3] = 255

        mode = int(channel_mode)
        if len(planes) == 1 and base.spp == 3:
            window = self._read_plane_window(base, x0, y0, w_req, h_req)
            if mode < 0:
                out[..., :3] = window
            else:
                gray = window[..., min(mode, 2)]
                out[..., 0] = gray
                out[..., 1] = gray
                out[..., 2] = gray
            return out

        n_ch = len(planes)
        if mode < 0:
            for i, plane in enumerate(planes[:3]):
                window = self._read_plane_window(plane, x0, y0, w_req, h_req)
                out[..., i] = window[..., 0]
            if n_ch == 1:
                out[..., 1] = out[..., 0]
                out[..., 2] = out[..., 0]
        else:
            plane = planes[min(mode, n_ch - 1)]
            window = self._read_plane_window(plane, x0, y0, w_req, h_req)
            gray = window[..., 0]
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

    def __enter__(self) -> "QptiffSource":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False
