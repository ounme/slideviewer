"""Annotation exchange formats: QuPath GeoJSON, ASAP XML, Aperio ImageScope XML."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .annotations import AnnotationObject, AnnotationStore


# ---------------------------------------------------------------------------
# QuPath-compatible GeoJSON
# ---------------------------------------------------------------------------

def store_to_qupath_dict(store: AnnotationStore) -> dict:
    """AnnotationStore -> GeoJSON FeatureCollection with QuPath blocks."""
    doc = store.to_dict()
    for feat in doc.get("features", []):
        props = feat.get("properties") or {}
        cls = props.get("classification")
        if not isinstance(cls, dict) or not cls.get("name"):
            sets_named = props.get("sets_named") or []
            if sets_named:
                props["classification"] = {"name": sets_named[0]}
        props["objectType"] = "annotation"
    return doc


def load_qupath_geojson(path: str | Path) -> AnnotationStore:
    return AnnotationStore.load(path)


# ---------------------------------------------------------------------------
# ASAP XML / Aperio ImageScope XML
# ---------------------------------------------------------------------------

def _color_hex(rgb) -> str:
    r, g, b = (max(0, min(255, int(v))) for v in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def _parse_color(text: str | None, fallback=(220, 60, 60)) -> tuple[int, int, int]:
    if not text:
        return fallback
    s = text.strip().lstrip("#")
    if len(s) == 8:  # AARRGGBB (Aperio sometimes writes alpha first)
        s = s[2:]
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except ValueError:
            pass
    return fallback


def _clean_xml_text(value: str) -> str:
    # ElementTree refuses XML 1.0 control characters in attributes.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))


def _write_xml(store: AnnotationStore, *, root_tag: str, point_type: str) -> str:
    root = ET.Element(root_tag)
    annotations = ET.SubElement(root, "Annotations")
    groups_el = ET.SubElement(root, "AnnotationGroups")
    set_groups: dict[str, str] = {}
    for sid, aset in store.sets.items():
        gname = _clean_xml_text(aset.name or sid)
        # XML IDs do not have to be unique here, but names are what viewers use.
        if gname in set_groups:
            gname = f"{gname} ({sid})"
        set_groups[sid] = gname
        grp = ET.SubElement(groups_el, "Group", {
            "Name": gname, "PartOfGroup": "None",
            "Color": _color_hex(aset.rgb()),
        })
        ET.SubElement(grp, "Attributes")

    def add_annotation(name: str, atype: str, part_of: str, color: str,
                       ring, props: dict) -> None:
        ann = ET.SubElement(annotations, "Annotation", {
            "Name": _clean_xml_text(name), "Type": atype,
            "PartOfGroup": _clean_xml_text(part_of), "Color": color,
        })
        coords = ET.SubElement(ann, "Coordinates")
        for i, (x, y) in enumerate(ring):
            ET.SubElement(coords, "Coordinate", {
                "Order": str(i), "X": f"{float(x):.3f}", "Y": f"{float(y):.3f}",
            })
        attrs = ET.SubElement(ann, "Attributes")
        for k, v in props.items():
            if v is None or k in ("classification", "sets", "sets_named"):
                continue
            ET.SubElement(attrs, "Attribute", {
                "Name": _clean_xml_text(k), "Value": _clean_xml_text(v),
            })

    for i, obj in enumerate(store.objects):
        geom = obj.geometry or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        primary = obj.sets[0] if obj.sets else None
        part_of = set_groups.get(primary, "None") if primary else "None"
        aset = store.sets.get(primary) if primary else None
        color = _color_hex(aset.rgb() if aset is not None else (220, 60, 60))
        name = str(obj.properties.get("name") or obj.classification_name()
                   or obj.id or f"annotation_{i}")
        props = {k: v for k, v in obj.properties.items()
                 if k not in ("classification", "source") and v is not None}
        if gtype == "Point" and coords:
            add_annotation(name, point_type, part_of, color,
                           [coords[:2]], props)
        elif gtype == "LineString" and coords:
            add_annotation(name, "Line", part_of, color, coords, props)
        elif gtype == "Polygon" and coords and coords[0]:
            add_annotation(name, "Polygon", part_of, color, coords[0], props)
        elif gtype == "MultiPolygon" and coords:
            for part in coords:
                if part and part[0]:
                    add_annotation(name, "Polygon", part_of, color,
                                   part[0], props)

    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"


def export_asap_xml(store: AnnotationStore) -> str:
    return _write_xml(store, root_tag="ASAP_Annotations", point_type="Point")


def export_aperio_xml(store: AnnotationStore) -> str:
    return _write_xml(store, root_tag="Annotations", point_type="Dot")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def import_xml_annotations(text: str) -> AnnotationStore:
    """Import ASAP XML or Aperio ImageScope XML into a fresh store."""
    root = ET.fromstring(text)
    store = AnnotationStore()
    group_colors: dict[str, tuple[int, int, int]] = {}
    group_ids: dict[str, str] = {}

    def ensure_group(name: str, color_text: str | None) -> str:
        name = (name or "").strip()
        if not name or name.lower() == "none":
            return ""
        if name not in group_ids:
            sid = f"xml:{name}"
            group_ids[name] = sid
            color = group_colors.get(name) or _parse_color(color_text)
            store.add_set(sid, name, color, alpha=160)
        return group_ids[name]

    for el in root.iter():
        if _local(el.tag) != "Group":
            continue
        gname = el.attrib.get("Name", "").strip()
        if gname:
            group_colors[gname] = _parse_color(el.attrib.get("Color"))
            ensure_group(gname, el.attrib.get("Color"))

    def coordinate_ring(ann) -> list[list[float]]:
        pts: list[tuple[float, float]] = []
        for coords in ann:
            if _local(coords.tag) != "Coordinates":
                continue
            for c in coords:
                if _local(c.tag) != "Coordinate":
                    continue
                try:
                    pts.append((float(c.attrib["X"]), float(c.attrib["Y"])))
                except (KeyError, TypeError, ValueError):
                    continue
        return [[x, y] for x, y in pts]

    idx = 0
    for ann in root.iter():
        if _local(ann.tag) != "Annotation":
            continue
        atype = ann.attrib.get("Type", "Polygon").strip()
        ring = coordinate_ring(ann)
        if not ring:
            continue
        gname = ann.attrib.get("PartOfGroup", "")
        sid = ensure_group(gname, ann.attrib.get("Color")) if gname.lower() != "none" else ""
        props: dict = {}
        for attrs in ann:
            if _local(attrs.tag) != "Attributes":
                continue
            for a in attrs:
                if _local(a.tag) == "Attribute":
                    key = a.attrib.get("Name", "").strip()
                    if key:
                        props[key] = a.attrib.get("Value", "")
        name = ann.attrib.get("Name")
        if name and "name" not in props:
            props["name"] = name
        props.setdefault("source", "xml-import")
        if atype in ("Dot", "Point"):
            geom = {"type": "Point", "coordinates": ring[0]}
        elif atype in ("Line", "LinearMeasurement", "Ruler"):
            geom = {"type": "LineString", "coordinates": ring}
        else:
            if len(ring) < 3:
                continue
            if ring[0] != ring[-1]:
                ring.append(list(ring[0]))
            geom = {"type": "Polygon", "coordinates": [ring]}
        store.add_object(AnnotationObject(
            id=f"xml_{idx}_{ann.attrib.get('Id', '')}".rstrip("_"),
            geometry=geom, properties=props,
            sets=[sid] if sid else [],
        ))
        idx += 1
    store.dirty = False
    return store


def load_annotation_file(path: str | Path) -> AnnotationStore:
    """Load GeoJSON (QuPath/our sidecar) or ASAP/Aperio XML by content."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    if text.startswith("<"):
        return import_xml_annotations(text)
    doc = json.loads(text)
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection":
        raise ValueError("not a GeoJSON FeatureCollection")
    return AnnotationStore.from_dict(doc)
