"""Persistent raster pyramid of annotation geometry.

The base image is a pyramid of 256-px tiles; the annotations are rendered into
a *second* pyramid with exactly the same levels and tile grid (one PNG per
image tile), stored next to the slide as ``<slide>.vectiles``.  Opening the
slide then behaves like opening the image: the overlay tiles are read from
disk and cached, instead of re-rasterizing 10^5 polygons on every navigation.

Every level is rasterized from the vector geometry with the same stroke rules
as the live overlay at that level's native resolution, so the persisted layer
looks exactly like the live one (downsampling a coarser copy instead would
thin every outline and make the layer fade as it switches to disk).

The JSON sidecar stays the source of truth; the pyramid is a derived cache and
is invalidated when either the slide or the sidecar changes.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from PySide6.QtCore import QRectF, QStandardPaths
from PySide6.QtGui import QImage

from .annotations import SIDECAR_SUFFIX

#: Base image tile size.  Kept as a module constant (instead of importing
#: ``viewport``) because the viewport imports the overlay: a circular import.
TILE_SIZE = 256

#: Directory appended to the slide path (``INT10.tif.vectiles``).
VTILES_SUFFIX = ".vectiles"
MANIFEST_NAME = "manifest.json"
#: Bump when the rasterization rules change, so old caches are rebuilt.
FORMAT_VERSION = 2
#: Raster side of one stored tile.  It is 2x the image tile, so deep zooms
#: stay crisp while the file count stays exactly one per image tile.
TILE_PX = 512
#: Transparent border (raster px) around the tile core: polygons crossing a
#: tile border paint into it, and the blit reads only the core, so neighbouring
#: tiles join without a clipped seam.
PAD_PX = 4
#: Fallback when the slide directory is read-only (network shares, Program
#: Files): the cache still works, just not next to the slide.
_CACHE_SUBDIR = "vectiles"


def _stat_sig(path: Path) -> list | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return [int(st.st_size), int(st.st_mtime_ns)]


def _file_digest(path: Path) -> str | None:
    """Content digest, used to survive metadata-only sidecar rewrites."""
    digest = hashlib.blake2b(digest_size=16)
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _level_dir(level: int) -> str:
    return f"L{level}"


class VectorTilePyramid:
    """On-disk raster pyramid paired with one slide's image pyramid."""

    def __init__(self, slide_path: str | Path,
                 level_dimensions: list[tuple[int, int]],
                 level_downsamples: list[float],
                 tile_px: int = TILE_PX,
                 tile_size: int = TILE_SIZE,
                 style: str = "",
                 kind: str = "vectiles",
                 base_style: str | None = None) -> None:
        self.slide_path = Path(slide_path)
        self.kind = str(kind)
        self._suffix = ".vectiles" if self.kind == "vectiles" else f".{self.kind}"
        self.level_dimensions = [(int(w), int(h))
                                 for w, h in level_dimensions]
        self.level_downsamples = [float(v) for v in level_downsamples]
        self.tile_px = int(tile_px)
        self.tile_size = int(tile_size)
        self.style = str(style)
        # The canonical style keeps the historical root layout
        # (<slide>.vectiles/L0/...); additional colour tracks/styles are cached
        # side by side under styles/<hash>/ so switching back needs no rebuild.
        self._base_style = self.style if base_style is None else str(base_style)
        self.root = self._choose_root()
        self._manifest = self._read_manifest()
        self._digest_cache: tuple | None = None
        self._verify: dict[int, bool] = {}

    # -- location ---------------------------------------------------------

    def _choose_root(self) -> Path:
        beside = Path(str(self.slide_path) + self._suffix)
        non_default = self.style != self._base_style
        style_dir = ""
        if non_default:
            style_dir = hashlib.sha1(
                self.style.encode("utf-8")).hexdigest()[:16]
            beside = beside / "styles" / style_dir
        try:
            beside.mkdir(parents=True, exist_ok=True)
            probe = beside / ".write-test"
            probe.write_bytes(b"")
            probe.unlink()
            return beside
        except OSError:
            pass
        cache = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.CacheLocation)
        if not cache:
            cache = str(Path(os.environ.get("TEMP", ".")) / "SlideViewer")
        key = f"{self.kind}:{self.slide_path}"
        if non_default:
            key += f":{self.style}"
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        fallback = Path(cache) / self.kind / f"{digest}{self._suffix}"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    @property
    def manifest_path(self) -> Path:
        return self.root / MANIFEST_NAME

    # -- manifest ---------------------------------------------------------

    def signature(self) -> dict:
        """Everything that makes the cached rasters stale when it changes."""
        sidecar = Path(str(self.slide_path) + SIDECAR_SUFFIX)
        sig = {
            "format": FORMAT_VERSION,
            "tile_size": self.tile_size,
            "tile_px": self.tile_px,
            "pad_px": PAD_PX,
            "levels": [list(v) for v in self.level_dimensions],
            "downsamples": self.level_downsamples,
            "style": self.style,
            "slide": _stat_sig(self.slide_path),
            "annotations": _stat_sig(sidecar),
        }
        if self.kind != "vectiles":
            sig["kind"] = self.kind
        return sig

    def _read_manifest(self) -> dict | None:
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        # A malformed manifest must degrade to "no cache", not raise from
        # deep inside paint/open with `int("bad")` or a missing key.
        done = data.get("done_levels")
        clean: list[int] = []
        if isinstance(done, list):
            for value in done:
                try:
                    clean.append(int(value))
                except (TypeError, ValueError):
                    continue
        data["done_levels"] = clean
        if not isinstance(data.get("tiles"), dict):
            data["tiles"] = {}
        return data

    def _write_manifest(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._manifest or {}, ensure_ascii=False,
                                  indent=1), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def is_fresh(self) -> bool:
        return bool(self._manifest
                    and self._manifest.get("signature") == self.signature())

    def cached_style(self) -> str | None:
        """Colour track the existing cache was rendered with, if known."""
        if not self._manifest:
            return None
        sig = self._manifest.get("signature")
        if not isinstance(sig, dict):
            return None
        style = sig.get("style")
        return style if isinstance(style, str) else ""

    def _annotations_digest(self) -> str | None:
        """Content digest of the sidecar (cached per stat)."""
        sidecar = Path(str(self.slide_path) + SIDECAR_SUFFIX)
        sig = _stat_sig(sidecar)
        if sig is None:
            return None
        key = tuple(sig)
        if self._digest_cache is not None \
                and self._digest_cache[0] == key:
            return self._digest_cache[1]
        digest = _file_digest(sidecar)
        if digest is not None:
            self._digest_cache = (key, digest)
        return digest

    def _same_annotations(self) -> bool:
        """Only the sidecar's metadata changed, the data is identical.

        Saving identical content, restoring an identical backup or opening a
        .cloupe projection (which re-saves its sidecar on every open) must
        not throw away a 47 MB pyramid and spend minutes rebuilding it.
        """
        if not self._manifest:
            return False
        old = self._manifest.get("signature")
        if not isinstance(old, dict):
            return False
        new = self.signature()
        if {k: v for k, v in old.items() if k != "annotations"} \
                != {k: v for k, v in new.items() if k != "annotations"}:
            return False
        stored = self._manifest.get("annotations_hash")
        if not isinstance(stored, str):
            return False
        return stored == self._annotations_digest()

    def matches_except_style(self) -> bool:
        """True when only the colour track differs (slide+sidecar match).

        The window restores the saved colour track right after the store is
        loaded, so a complete cache rendered with that track must not be
        wiped in the brief default-colour window before the restore.
        """
        if not self._manifest:
            return False
        old = self._manifest.get("signature")
        if not isinstance(old, dict):
            return False
        new = self.signature()
        return {k: v for k, v in old.items() if k != "style"} \
            == {k: v for k, v in new.items() if k != "style"}

    def reset(self) -> None:
        """Drop every tile and start a manifest for the current signature."""
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self._verify.clear()
        self._manifest = {
            "signature": self.signature(),
            "annotations_hash": self._annotations_digest(),
            "tiles": {},
            "done_levels": [],
        }
        self._write_manifest()

    def begin_pending(self) -> None:
        """Mark the tiles as an in-memory edit not yet committed by Save.

        Tiles may be written eagerly (so navigation stays image-only), but a
        crash before Save must make the next open discard them instead of
        pairing them with the old sidecar.
        """
        if not self._manifest or self._manifest.get("pending"):
            return
        self._manifest["pending"] = True
        self._write_manifest()

    def _drain_done(self) -> None:
        done = self._manifest.get("done_levels")
        if isinstance(done, list):
            self._manifest["done_levels"] = [int(v) for v in done]
        else:
            self._manifest["done_levels"] = []

    def adopt(self) -> bool:
        """Keep an existing cache when fresh, otherwise start over.

        An identical sidecar saved with a new mtime (the .cloupe flow, a
        no-op "save", a restore from backup) refreshes the stat snapshot in
        the manifest instead of wiping the tiles.
        """
        if self._manifest and self._manifest.get("pending"):
            # Tiles written for unsaved edits: never pair them with the old
            # sidecar after a crash/restart.
            self.reset()
            return False
        if self.is_fresh():
            if not isinstance(self._manifest.get("annotations_hash"), str):
                # cache built before content digests: record one now so a
                # later metadata-only sidecar touch does not wipe it
                self._manifest["annotations_hash"] = self._annotations_digest()
                self._write_manifest()
            if not isinstance(self._manifest.get("tiles"), dict):
                # cache built before tile accounting: take the files on disk
                # as the baseline, so a later deletion is noticed
                self._manifest["tiles"] = self._count_levels()
                self._write_manifest()
            self._drain_done()
            return True
        if self._same_annotations():
            self._manifest["signature"] = self.signature()
            self._write_manifest()
            self._drain_done()
            return True
        self.reset()
        return False

    @property
    def done_levels(self) -> set[int]:
        if not self._manifest:
            return set()
        return {int(v) for v in self._manifest.get("done_levels") or ()}

    def level_done(self, level: int) -> bool:
        return level in self.done_levels

    def mark_level_done(self, level: int) -> None:
        if not self._manifest:
            self._manifest = {"signature": self.signature(),
                              "annotations_hash": self._annotations_digest(),
                              "tiles": {},
                              "done_levels": []}
        done = sorted(self.done_levels | {int(level)})
        self._manifest["done_levels"] = done
        counts = self._manifest.get("tiles")
        if not isinstance(counts, dict):
            counts = {}
            self._manifest["tiles"] = counts
        counts[str(int(level))] = self._count_level(int(level))
        self._verify.pop(int(level), None)
        self._write_manifest()

    def refresh_counts(self, level: int) -> None:
        """Re-count PNGs of a level after incremental tile edits."""
        if not self._manifest:
            return
        counts = self._manifest.get("tiles")
        if not isinstance(counts, dict):
            counts = {}
            self._manifest["tiles"] = counts
        counts[str(int(level))] = self._count_level(int(level))
        self._verify.pop(int(level), None)
        self._write_manifest()

    def commit_annotations(self) -> None:
        """Adopt the current sidecar stat/hash without rebuilding tiles.

        Called after Save has flushed the dirty tiles: the on-disk rasters
        now match the new sidecar, so the next open must keep them instead of
        treating the new mtime/hash as a full invalidation.
        """
        if not self._manifest:
            return
        self._manifest["signature"] = self.signature()
        self._manifest["annotations_hash"] = self._annotations_digest()
        self._manifest.pop("pending", None)
        self._write_manifest()

    # -- integrity --------------------------------------------------------

    def _count_level(self, level: int) -> int:
        try:
            return sum(1 for _ in self.root.joinpath(
                _level_dir(level)).glob("*.png"))
        except OSError:
            return 0

    def _count_levels(self) -> dict:
        return {str(level): self._count_level(level)
                for level in sorted(self.done_levels)}

    def verify_level(self, level: int) -> bool:
        """True unless tiles of a finished level disappeared from disk.

        A deleted (or externally pruned) PNG would be a permanent hole: the
        level is marked done, so nothing would rebuild it.  The manifest
        records how many tiles were written; a smaller count means the level
        must be rebuilt (the builder skips files that still exist).
        """
        level = int(level)
        if level in self._verify:
            return self._verify[level]
        if not self._manifest or not self.level_done(level):
            return False
        counts = self._manifest.get("tiles")
        expected = counts.get(str(level)) if isinstance(counts, dict) else None
        ok = True
        if isinstance(expected, int) and expected > 0:
            ok = self._count_level(level) >= expected
        self._verify[level] = ok
        return ok

    def drop_level(self, level: int) -> None:
        """Forget that a level is finished, so the builder revisits it."""
        level = int(level)
        if not self._manifest:
            return
        done = self.done_levels - {level}
        self._manifest["done_levels"] = sorted(done)
        self._verify.pop(level, None)
        self._write_manifest()

    def complete(self) -> bool:
        return self.done_levels >= set(range(len(self.level_dimensions)))

    def invalidate(self) -> None:
        """The derived cache no longer matches the sidecar (edit/save)."""
        self._manifest = None
        try:
            shutil.rmtree(self.root, ignore_errors=True)
        except OSError:
            pass

    # -- level helpers ----------------------------------------------------

    def base_level(self, poly_min_scale: float) -> int:
        """First level that is an overview at its native resolution.

        Finer levels are the detail belt; coarser ones are the cheap
        overview levels that finish last in the background build.
        """
        for i, ds in enumerate(self.level_downsamples):
            if ds > 1.0 / max(poly_min_scale, 1e-9):
                return i
        return max(0, len(self.level_dimensions) - 1)

    def include_points(self, level: int, poly_min_scale: float) -> bool:
        """Points are never baked into tiles (screen-constant live markers)."""
        return False

    def level_edge(self, level: int) -> float:
        return self.tile_size * self.level_downsamples[level]

    def level_tiles(self, level: int,
                    bounds: QRectF | None = None) -> list[tuple[int, int]]:
        """All tiles of ``level``, optionally clipped to a scene rectangle."""
        w, h = self.level_dimensions[level]
        nx = max(1, (w + self.tile_size - 1) // self.tile_size)
        ny = max(1, (h + self.tile_size - 1) // self.tile_size)
        edge = self.level_edge(level)
        if bounds is not None and not bounds.isEmpty():
            x0 = max(0, int(bounds.left() // edge))
            y0 = max(0, int(bounds.top() // edge))
            x1 = min(nx - 1, int(bounds.right() // edge))
            y1 = min(ny - 1, int(bounds.bottom() // edge))
        else:
            x0 = y0 = 0
            x1, y1 = nx - 1, ny - 1
        return [(tx, ty) for ty in range(y0, y1 + 1)
                for tx in range(x0, x1 + 1)]

    # -- tiles ------------------------------------------------------------

    def tile_path(self, level: int, tx: int, ty: int) -> Path:
        return self.root / _level_dir(level) / f"{tx}_{ty}.png"

    def has_tile(self, level: int, tx: int, ty: int) -> bool:
        return self.tile_path(level, tx, ty).is_file()

    def load_tile(self, level: int, tx: int, ty: int) -> QImage | None:
        img = QImage(str(self.tile_path(level, tx, ty)))
        return None if img.isNull() else img

    def save_tile(self, level: int, tx: int, ty: int,
                  img: QImage) -> None:
        path = self.tile_path(level, tx, ty)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        if not img.save(str(tmp), "PNG"):
            raise OSError(f"could not write {tmp}")
        os.replace(tmp, path)
