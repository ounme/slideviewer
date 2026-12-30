"""Annotation data model: named sets + annotated objects.

The canonical on-disk form is a GeoJSON sidecar next to the slide
(``<slide>.annotations.json``): a FeatureCollection of objects whose
properties carry the QuPath-compatible ``classification`` block plus our
extensions (``source``, ``confidence``, ``review`` and ``sets`` — set ids
the object belongs to, many-to-many).  Set definitions (including the
multi-parent hierarchy) live in a top-level ``"sets"`` member of the
collection.

Coordinates are always level-0 slide pixels — the same space the scene
and every exchange format (ASAP/QuPath/DSA) use.

Also provided: :meth:`AnnotationStore.from_coco` for COCO-format detection
datasets (e.g. MIDOG++), where bboxes become rectangle objects and
categories become flat sets.
"""

from __future__ import annotations

import hashlib
import json
import os
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

def geometry_centroid(geometry: dict | None) -> tuple[float, float] | None:
    """Centroid-ish anchor of a GeoJSON geometry (level-0 px)."""
    if not geometry:
        return None
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if coords is None:
        return None
    try:
        if gtype == "Point":
            return float(coords[0]), float(coords[1])
        if gtype == "LineString":
            ring = coords
        elif gtype == "Polygon":
            ring = coords[0]
        elif gtype == "MultiPolygon":
            ring = coords[0][0] if coords and coords[0] else None
        else:
            return None
        if not ring:
            return None
        return (sum(float(p[0]) for p in ring) / len(ring),
                sum(float(p[1]) for p in ring) / len(ring))
    except (TypeError, ValueError, IndexError):
        return None


#: Extension appended to a slide path to find/create its annotations.
SIDECAR_SUFFIX = ".annotations.json"
#: Binary cache of the sidecar (parquet + WKB): same data, ~20x faster load.
#: The JSON sidecar stays the source of truth and exchange format; the cache
#: is used only while it is at least as fresh as the JSON.  Geometry travels
#: in the parquet (WKB), all object properties as one JSON array file next to
#: it (one C-scanner pass instead of hundreds of thousands of json.loads).
BIN_SUFFIX = ".annotations.bin"
PROPS_SUFFIX = ".annotations.props.json"


def _atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` via a sibling temp file + os.replace.

    The sidecar is the canonical annotation document (up to hundreds of MB
    on dense datasets); a crash or a full disk in the middle of a direct
    write used to leave truncated JSON with no backup.
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass



def translate_geometry(geom: dict, dx: float, dy: float) -> dict:
    """Return a copy of a GeoJSON geometry translated by (dx, dy) scene px."""
    def shift(x, y):
        return [float(x) + dx, float(y) + dy]

    if not geom:
        return geom
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point" and coords:
        return {"type": "Point", "coordinates": shift(coords[0], coords[1])}
    if gtype == "LineString":
        return {"type": "LineString",
                "coordinates": [shift(x, y) for x, y in coords]}
    if gtype == "Polygon":
        return {"type": "Polygon",
                "coordinates": [[[x + dx, y + dy] for x, y in ring]
                                for ring in coords]}
    if gtype == "MultiPolygon":
        return {"type": "MultiPolygon",
                "coordinates": [[[[x + dx, y + dy] for x, y in ring]
                                 for ring in poly] for poly in coords]}
    return geom


def _color_for(name: str) -> tuple[int, int, int]:
    """Deterministic pleasant-ish color for a set without an explicit one."""
    digest = hashlib.md5(name.encode("utf-8")).digest()
    return (96 + digest[0] % 160, 96 + digest[1] % 160, 96 + digest[2] % 160)


def douglas_peucker(points: list[tuple[float, float]], eps: float,
                    max_points: int | None = None) -> list[tuple[float, float]]:
    """Simplify a polyline/poly ring keeping shape within ``eps`` (level-0 px).

    Iterative DP with a max-point cap: if the result is still longer than
    ``max_points``, eps is doubled and the simplification re-runs — so the
    cap is honoured without falling back to blind stride decimation.
    """
    if len(points) <= (3 if _is_closed(points) else 2):
        return points
    ring = _is_closed(points)
    work = points[:-1] if ring else points
    cur_eps = eps
    while True:
        keep = _dp_mask(work, cur_eps)
        n_kept = int(keep.sum()) + (1 if ring else 0)
        if max_points is None or n_kept <= max_points or cur_eps > eps * 64:
            break
        cur_eps *= 2.0
    out = [p for p, k in zip(work, keep) if k]
    # the eps ceiling may still leave too many points on very wiggly rings:
    # thin the SIMPLIFIED set (shape-aware) instead of the raw stride.
    # Budget accounts for ring closure, and thinning must trigger on the
    # FINAL length (pre-close length == max_points would overflow by one).
    if max_points is not None:
        budget = max(max_points - (1 if ring else 0), 2)
        if len(out) > budget:
            stride = (len(out) - 1) // budget + 1
            thinned = out[::stride]
            if thinned[-1] != out[-1] and len(thinned) < budget:
                thinned = thinned + [out[-1]]
            out = thinned
    if ring:
        out.append(out[0])
    return out


def _is_closed(points) -> bool:
    return (len(points) > 2 and points[0] == points[-1])


def _dp_mask(work, eps) -> "np.ndarray":
    import numpy as np

    pts = np.asarray(work, dtype=np.float64)
    n = len(pts)
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        pa, pb = pts[a], pts[b]
        seg = pb - pa
        seg_len_sq = float(seg @ seg)
        mid = pts[a + 1:b]
        if seg_len_sq == 0.0:
            d = np.hypot(mid[:, 0] - pa[0], mid[:, 1] - pa[1])
        else:
            t = np.clip((mid - pa) @ seg / seg_len_sq, 0.0, 1.0)
            proj = pa[None, :] + t[:, None] * seg[None, :]
            d = np.hypot(mid[:, 0] - proj[:, 0], mid[:, 1] - proj[:, 1])
        i = int(d.argmax())
        if d[i] > eps:
            m = a + 1 + i
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return keep


@dataclass
class AnnotationSet:
    """A named group of objects; ``parents`` make the set graph a DAG."""

    id: str
    name: str
    color: tuple[int, int, int] | None = None
    parents: list[str] = field(default_factory=list)
    alpha: int | None = None  # fill opacity override (0-255); None = default
    # Set-level description, e.g. marker genes + cell composition for a
    # transcriptomic cluster: {"markers": [["GNLY", 3.2], ...], ...}
    properties: dict[str, Any] = field(default_factory=dict)

    def rgb(self) -> tuple[int, int, int]:
        return self.color if self.color is not None else _color_for(self.id)


@dataclass
class AnnotationObject:
    """One annotated object (cell, region, point of interest)."""

    id: str
    geometry: dict  # GeoJSON geometry, level-0 slide px
    properties: dict[str, Any] = field(default_factory=dict)
    sets: list[str] = field(default_factory=list)

    def classification_name(self) -> str:
        cls = self.properties.get("classification")
        if isinstance(cls, dict) and cls.get("name"):
            return str(cls["name"])
        return ""


class AnnotationStore:
    """In-memory annotation document: sets registry + objects.

    Mutations are observable: every overlay bound to the same store (the
    split-view second pane is the important case) is told what changed, so it
    never keeps a stale copy of the geometry.  Listeners are weak references,
    so a closed document does not keep its overlay alive.
    """

    def __init__(self) -> None:
        self.sets: dict[str, AnnotationSet] = {}
        self.objects: list[AnnotationObject] = []
        self.slide_path: str | None = None
        self._listeners: list = []
        self._revision = 0
        #: False right after load/save; every mutation flips it.  A no-op
        #: Save must not rewrite the sidecar (which would invalidate the
        #: persistent vector pyramid).
        self.dirty = False

    # -- change notification -------------------------------------------------

    def subscribe(self, callback) -> None:
        """Register ``callback(kind, objects, ids)``; the store keeps it weak.

        ``kind`` is ``"add"``, ``"remove"`` or ``"update"``.  All calls happen
        on the GUI thread, the same thread that mutates the store.
        """
        try:
            ref = weakref.WeakMethod(callback)
        except TypeError:  # plain function without an owning instance
            ref = weakref.ref(callback)
        self._listeners.append(ref)

    def unsubscribe(self, callback) -> None:
        alive = []
        for ref in self._listeners:
            fn = ref()
            if fn is None or fn == callback:
                continue
            alive.append(ref)
        self._listeners = alive

    @property
    def revision(self) -> int:
        return self._revision

    def mark_dirty(self) -> None:
        """Flag a mutation that does not go through add/remove/touch."""
        self.dirty = True

    def _notify(self, kind: str, objects=(), ids=()) -> None:
        self._revision += 1
        self.dirty = True
        if not self._listeners:
            return
        alive = []
        for ref in self._listeners:
            fn = ref()
            if fn is None:
                continue
            alive.append(ref)
            fn(kind, tuple(objects), tuple(ids))
        self._listeners = alive

    # -- construction ------------------------------------------------------

    def add_set(self, set_id: str, name: str | None = None,
                color: tuple[int, int, int] | None = None,
                parents: Iterable[str] = (),
                alpha: int | None = None,
                properties: dict | None = None) -> AnnotationSet:
        existing = self.sets.get(set_id)
        if existing is not None:
            return existing
        s = AnnotationSet(id=set_id, name=name or set_id, color=color,
                          parents=list(parents), alpha=alpha,
                          properties=dict(properties or {}))
        self.sets[set_id] = s
        self.dirty = True
        return s

    def add_object(self, obj: AnnotationObject) -> None:
        self.objects.append(obj)
        self._notify("add", (obj,))

    def add_objects(self, objects: Iterable[AnnotationObject]) -> None:
        """Append a batch with a single notification."""
        added = list(objects)
        if not added:
            return
        self.objects.extend(added)
        self._notify("add", added)

    def touch(self, obj: AnnotationObject) -> None:
        """Geometry/properties of ``obj`` changed in place (move, sets, name)."""
        self._notify("update", (obj,))

    # -- serialization -----------------------------------------------------

    def to_dict(self) -> dict:
        features = []
        for obj in self.objects:
            props = dict(obj.properties)
            cls_name = obj.classification_name()
            sets_named = [self.sets[s].name for s in obj.sets if s in self.sets]
            if cls_name and not props.get("classification"):
                props["classification"] = {"name": cls_name}
            features.append({
                "type": "Feature",
                "id": obj.id,
                "geometry": obj.geometry,
                "properties": {**props, "sets": obj.sets, "sets_named": sets_named},
            })
        return {
            "type": "FeatureCollection",
            "slide": self.slide_path,
            "sets": [
                {"id": s.id, "name": s.name, "color": list(s.rgb()),
                 "parents": s.parents, **({"alpha": s.alpha} if s.alpha is not None else {}),
                 **({"properties": s.properties} if s.properties else {})}
                for s in self.sets.values()
            ],
            "features": features,
        }

    @classmethod
    def from_dict(cls, doc: dict, pump=None) -> "AnnotationStore":
        store = cls()
        store.slide_path = doc.get("slide")
        for s in doc.get("sets", []):
            color = s.get("color")
            store.add_set(s["id"], s.get("name"),
                          tuple(color) if color else None,
                          s.get("parents", ()),
                          s.get("alpha"),
                          s.get("properties"))
        for i, f in enumerate(doc.get("features", [])):
            props = dict(f.get("properties") or {})
            sets = props.pop("sets", None) or []
            props.pop("sets_named", None)
            if not sets:
                # QuPath-style GeoJSON: no multi-set extension, but a
                # classification block — map the class onto a set of ours
                cls = props.get("classification")
                if isinstance(cls, dict) and cls.get("name"):
                    sid = f"qp:{cls['name']}"
                    if sid not in store.sets:
                        store.add_set(sid, str(cls["name"]))
                    sets = [sid]
            store.add_object(AnnotationObject(
                id=str(f.get("id") or f"ann_{i}"),
                geometry=f.get("geometry"),
                properties=props,
                sets=list(sets),
            ))
            if pump is not None and (i & 511) == 511:
                pump()
        store.dirty = False
        return store

    def remove_object(self, obj_id: str) -> bool:
        for i, o in enumerate(self.objects):
            if o.id == obj_id:
                del self.objects[i]
                self._notify("remove", ids=(obj_id,))
                return True
        return False

    def remove_objects(self, obj_ids: Iterable[str]) -> int:
        """Remove a batch in one list pass, with a single notification.

        The classifier replaces thousands of ``cls:`` objects and undo
        restores them; removing one by one was O(k*n) and froze the GUI on
        dense slides.
        """
        ids = set(obj_ids)
        if not ids:
            return 0
        keep: list[AnnotationObject] = []
        removed: list[str] = []
        for obj in self.objects:
            if obj.id in ids:
                removed.append(obj.id)
            else:
                keep.append(obj)
        if not removed:
            return 0
        self.objects = keep
        self._notify("remove", ids=removed)
        return len(removed)

    def save(self, path: str | Path) -> None:
        _atomic_write(Path(path), json.dumps(
            self.to_dict(), ensure_ascii=False, indent=1).encode("utf-8"))

    # -- binary cache (parquet + WKB) -----------------------------------------

    def save_binary(self, path: str | Path) -> None:
        """Write the binary sidecar cache: parquet (geometry as WKB, the
        sets registry in file metadata) plus one JSON array of all object
        properties next to it.  The props file is written FIRST so the
        parquet's mtime is the freshness marker for both."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        from .wkbio import write_wkb

        ids, wkbs, setss = [], [], []
        props_list = []
        for obj in self.objects:
            props_dict = dict(obj.properties)
            props_dict.pop("sets", None)
            props_dict.pop("sets_named", None)
            ids.append(obj.id)
            wkbs.append(write_wkb(obj.geometry))
            setss.append(list(obj.sets))
            props_list.append(props_dict)
        props_path = Path(str(path)[: -len(BIN_SUFFIX)] + PROPS_SUFFIX) \
            if str(path).endswith(BIN_SUFFIX) else Path(str(path) + PROPS_SUFFIX)
        _atomic_write(props_path, json.dumps(props_list, ensure_ascii=False)
                      .encode("utf-8"))
        table = pa.table({
            "id": pa.array(ids, type=pa.string()),
            "wkb": pa.array(wkbs, type=pa.binary()),
            "sets": pa.array(setss, type=pa.list_(pa.string())),
        })
        meta = {
            "slideviewer_format": "annotations/1",
            "slide": self.slide_path or "",
            "sets": json.dumps(
                [
                    {"id": s.id, "name": s.name, "color": list(s.rgb()),
                     "parents": s.parents,
                     **({"alpha": s.alpha} if s.alpha is not None else {}),
                     **({"properties": s.properties} if s.properties else {})}
                    for s in self.sets.values()
                ],
                ensure_ascii=False),
        }
        table = table.replace_schema_metadata(
            {**(table.schema.metadata or {}),
             **{k: v.encode("utf-8") for k, v in meta.items()}})
        tmp = Path(str(path) + ".tmp")
        try:
            pq.write_table(table, str(tmp))
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    @classmethod
    def load_binary(cls, path: str | Path, pump=None) -> "AnnotationStore":
        import pyarrow.parquet as pq

        from .wkbio import read_wkb

        # Stream row batches instead of decoding the whole parquet at once:
        # read_table() blocked the GUI thread while the startup splash froze;
        # batches keep each slice tiny and let the caller pump in between.
        pf = pq.ParquetFile(str(path))
        meta = pf.schema_arrow.metadata or {}
        store = cls()
        slide = meta.get(b"slide")
        store.slide_path = slide.decode("utf-8") if slide else None
        sets_raw = meta.get(b"sets")
        if sets_raw:
            for s in json.loads(sets_raw.decode("utf-8")):
                color = s.get("color")
                store.add_set(s["id"], s.get("name"),
                              tuple(color) if color else None,
                              s.get("parents", ()),
                              s.get("alpha"),
                              s.get("properties"))
        props_path = Path(str(path)[: -len(BIN_SUFFIX)] + PROPS_SUFFIX) \
            if str(path).endswith(BIN_SUFFIX) else Path(str(path) + PROPS_SUFFIX)
        all_props = json.loads(props_path.read_text(encoding="utf-8"))
        n_rows = int(pf.metadata.num_rows)
        if not isinstance(all_props, list) or len(all_props) != n_rows:
            # Partial/foreign cache: never silently drop the tail of objects.
            raise ValueError("annotations binary cache is inconsistent")
        if pump is not None:
            pump()
        # Build the object list directly: per-object add_object() notified
        # observers (none exist yet on a fresh store) and bumped the revision
        # 77k times during open.
        objects = []
        append = objects.append
        gi = 0
        for batch in pf.iter_batches(batch_size=4096,
                                     columns=["id", "wkb", "sets"]):
            ids = batch.column(0).to_pylist()
            wkbs = batch.column(1).to_pylist()
            setss = batch.column(2).to_pylist()
            if not (len(ids) == len(wkbs) == len(setss)):
                raise ValueError("annotations binary cache is inconsistent")
            for oid, wkb, sets in zip(ids, wkbs, setss):
                if gi >= len(all_props):
                    raise ValueError("annotations binary cache is inconsistent")
                prop = all_props[gi]
                gi += 1
                append(AnnotationObject(
                    id=oid,
                    geometry=read_wkb(wkb),
                    properties=prop if isinstance(prop, dict) else {},
                    sets=list(sets or []),
                ))
                if pump is not None and (gi & 511) == 0:
                    pump()
            if pump is not None:
                pump()
        if gi != len(all_props):
            raise ValueError("annotations binary cache is inconsistent")
        store.objects = objects
        store.dirty = False
        return store

    @classmethod
    def load(cls, path: str | Path, pump=None) -> "AnnotationStore":
        text = Path(path).read_text(encoding="utf-8")
        if pump is not None:
            pump()
        return cls.from_dict(json.loads(text), pump=pump)

    @classmethod
    def load_sidecar_for(cls, slide_path: str | Path,
                         pump=None) -> "AnnotationStore | None":
        sidecar = Path(str(slide_path) + SIDECAR_SUFFIX)
        if not sidecar.is_file():
            return None
        bin_path = Path(str(slide_path) + BIN_SUFFIX)
        try:
            if (bin_path.is_file()
                    and bin_path.stat().st_mtime >= sidecar.stat().st_mtime):
                store = cls.load_binary(bin_path, pump=pump)
                store.slide_path = str(slide_path)
                return store
        except Exception:
            pass  # corrupt cache must not break loading — fall through to JSON
        store = cls.load(sidecar, pump=pump)
        store.slide_path = str(slide_path)
        try:
            store.save_binary(bin_path)  # warm the cache for the next open
        except Exception:
            # A cache that cannot represent this document (e.g. a QuPath
            # GeometryCollection) must never hide the valid JSON sidecar.
            pass
        return store

    def save_sidecar_for(self, slide_path: str | Path) -> Path:
        self.slide_path = str(slide_path)
        sidecar = Path(str(slide_path) + SIDECAR_SUFFIX)
        if not self.dirty and sidecar.is_file():
            # Nothing changed since load/save: rewriting identical content
            # would bump mtime and force the vector pyramid to rebuild.
            return sidecar
        text = json.dumps(self.to_dict(), ensure_ascii=False, indent=1)
        data = text.encode("utf-8")
        try:
            # Compare bytes, not DecodedText: Path.write_text translates \n to
            # the platform newline, so normalize CRLF before the comparison.
            raw = sidecar.read_bytes() if sidecar.is_file() else b""
            unchanged = raw.replace(b"\r\n", b"\n") == data
        except OSError:
            unchanged = False
        bin_path = Path(str(slide_path) + BIN_SUFFIX)
        # Rewriting identical content would bump the mtime and make every
        # derived cache (the persistent vector tile pyramid) look stale, so a
        # no-op save must not touch the file.  Opening a .cloupe re-saves the
        # projection on every open — that used to force a full rebuild.
        if unchanged:
            try:
                bin_stale = (not bin_path.is_file()
                             or bin_path.stat().st_mtime
                             < sidecar.stat().st_mtime)
            except OSError:
                bin_stale = True
            if bin_stale:
                try:
                    self.save_binary(bin_path)
                except Exception:
                    pass
            self.dirty = False
            return sidecar
        _atomic_write(sidecar, data)
        try:
            self.save_binary(bin_path)
        except Exception:
            # JSON is canonical; a binary cache failure (unsupported
            # geometry, non-JSON property) must not fail the save or crash
            # the Save slot.
            pass
        self.dirty = False
        return sidecar

    # -- importers -----------------------------------------------------------

    @classmethod
    def from_coco(cls, path: str | Path, image_name: str) -> "AnnotationStore":
        """Import one image's objects from a COCO detection file (MIDOG++)."""
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        images = {img["id"]: img for img in doc.get("images", [])}
        target = None
        for img in images.values():
            if img.get("file_name") == image_name:
                target = img
                break
        if target is None:
            raise ValueError(f"{image_name} not found in {path}")
        categories = {c["id"]: c for c in doc.get("categories", [])}
        store = cls()
        store.slide_path = image_name
        for cat in categories.values():
            store.add_set(f"cat_{cat['id']}", cat.get("name", str(cat["id"])))
        count = 0
        for ann in doc.get("annotations", []):
            if ann.get("image_id") != target["id"]:
                continue
            cat = categories.get(ann.get("category_id"))
            cat_name = cat.get("name", "unknown") if cat else "unknown"
            set_id = f"cat_{ann['category_id']}"
            x1, y1, x2, y2 = [float(v) for v in ann.get("bbox", (0, 0, 0, 0))]
            if x2 <= x1 or y2 <= y1:  # tolerate xywh-style boxes too
                x2, y2 = x1 + x2, y1 + y2
            store.add_object(AnnotationObject(
                id=f"ann_{ann.get('id', count)}",
                geometry={
                    "type": "Polygon",
                    "coordinates": [[
                        [x1, y1], [x2, y1], [x2, y2], [x1, y2], [x1, y1],
                    ]],
                },
                properties={
                    "classification": {"name": cat_name},
                    "source": "dataset",
                },
                sets=[set_id],
            ))
            count += 1
        return store
