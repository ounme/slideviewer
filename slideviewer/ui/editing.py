"""Annotation tools, undo, sidecar save, B&C and GeoJSON exchange."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QWidget,
)

from ..annotations import (
    AnnotationObject,
    AnnotationStore,
    translate_geometry,
)
from ..dzi import export_dzi
from ..i18n import tr
from ..interop import (
    export_aperio_xml,
    export_asap_xml,
    load_annotation_file,
    store_to_qupath_dict,
)
from ..similar import find_similar_regions



class AnnotationEditingMixin:
    """Drawing, undo stack, persistence and QuPath exchange."""

    def _update_legend(self) -> None:
        store = self._view.annotation_store
        while self._legend_layout.count() > 1:
            item = self._legend_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._refresh_edit_set_combo()
        if store is None or not store.sets:
            # The dock also hosts the activity bar (Projects/Extensions), so
            # it must stay visible even when this document has no sets.
            self._save_ann_action.setEnabled(False)
            self._legend_dock.show()
            return
        self._save_ann_action.setEnabled(self._path is not None)
        counts: dict[str, int] = {}
        for obj in store.objects:
            for sid in obj.sets:
                counts[sid] = counts.get(sid, 0) + 1
        for sid, s in store.sets.items():
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            swatch = QLabel()
            swatch.setFixedSize(18, 14)
            r, g, b = s.rgb()
            swatch.setStyleSheet(f"background-color: rgb({r},{g},{b}); border: 1px solid #555;")
            h.addWidget(swatch)
            name = s.name if len(s.name) <= 40 else s.name[:37] + "…"
            h.addWidget(QLabel(f"{name} · {counts.get(sid, 0)}"))
            h.addStretch(1)
            self._legend_layout.insertWidget(self._legend_layout.count() - 1, row)
        self._legend_dock.show()

    def _refresh_edit_set_combo(self) -> None:
        combo = self._edit_set_combo
        store = self._view.annotation_store
        combo.blockSignals(True)
        prev = combo.currentData()
        combo.clear()
        if store is not None:
            for sid, s in store.sets.items():
                combo.addItem(s.name, sid)
        combo.addItem(tr("<new user set…>"), "__new__")
        idx = combo.findData(prev) if prev else -1
        if idx >= 0:
            combo.setCurrentIndex(idx)
        elif combo.count() > 1:
            combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _current_edit_set_id(self) -> str | None:
        store = self._view.annotation_store
        if store is None:
            return None
        data = self._edit_set_combo.currentData()
        if data == "__new__" or data is None:
            n = sum(1 for sid in store.sets if sid.startswith("user:")) + 1
            color = self._USER_COLORS[(n - 1) % len(self._USER_COLORS)]
            sid = f"user:{int(time.time())}_{n}"
            store.add_set(sid, tr("user set {n}", n=n), color, alpha=180)
            self._refresh_edit_set_combo()
            idx = self._edit_set_combo.findData(sid)
            if idx >= 0:
                self._edit_set_combo.setCurrentIndex(idx)
            self._update_legend()
            return sid
        return str(data)

    def _on_annotation_drawn(self, geom: dict) -> None:
        if self._path is None:
            return
        store = self._view.annotation_store
        if store is None:
            # drawing on a slide that had no annotations yet
            store = AnnotationStore()
            store.slide_path = str(self._path)
            self._view.set_annotations(store)
            self._update_legend()
            self._save_ann_action.setEnabled(True)
        sid = None
        provider = getattr(self, "_draw_target_provider", None)
        if provider is not None:
            sid = provider()
        if sid is not None and sid not in store.sets:
            sid = None  # a stale extension target must not break drawing
        if sid is None:
            sid = self._current_edit_set_id()
        if sid is None:
            return
        obj = AnnotationObject(
            id=f"user_{int(time.time() * 1000)}_{len(self._undo_stack)}",
            geometry=geom,
            properties={"source": "user"},
            sets=[sid],
        )
        store.add_object(obj)
        self._undo_stack.append(("add", self._view, obj.id))
        self._undo_ann_action.setEnabled(True)
        # QuPath habit: the freshly drawn object is selected and its card
        # is up, ready for inspection or measurement
        self._view._annotations.set_selected(obj.id)
        self._on_annotation_selected(obj)
        self.statusBar().showMessage(
            tr("annotated {id} → {name}", id=obj.id,
               name=store.sets[sid].name), 3000)

    def _on_edit_mode_changed(self, mode: str) -> None:
        action = {"off": self._tool_select_action,
                  "move": self._tool_move_action,
                  "point": self._tool_point_action,
                  "polygon": self._tool_polygon_action,
                  "rect": self._tool_rect_action,
                  "ellipse": self._tool_ellipse_action,
                  "line": self._tool_line_action,
                  "wand": self._tool_wand_action}[mode]
        if not action.isChecked():
            action.setChecked(True)

    def _undo_annotation(self) -> None:
        if not self._undo_stack:
            return
        top = self._undo_stack[-1]
        # Every entry carries the document it was created in.  Undoing an
        # edit from another tab used to remove nothing (add/move) or, worse,
        # inject the object into this tab's store (delete).
        if len(top) > 1 and top[1] is not self._view:
            self.statusBar().showMessage(
                tr("undo belongs to another tab"), 3000)
            return
        store = self._view.annotation_store
        kind, *rest = self._undo_stack.pop()
        if kind == "add":
            _view, oid = rest
            if store is not None:
                store.remove_object(oid)
            self._view._annotations.set_selected(None)
            self._on_annotation_selected(None)
            self.statusBar().showMessage(tr("removed {id}", id=oid), 3000)
        elif kind == "batch":
            _view, new_ids, old = rest
            if store is not None:
                store.remove_objects(new_ids)
                store.add_objects(old)
            self._view._annotations.set_selected(None)
            self._on_annotation_selected(None)
            self.statusBar().showMessage(
                tr("removed {count} classifier polygons",
                   count=len(new_ids)), 3000)
        elif kind == "delete":
            _view, obj = rest
            if store is not None:
                store.add_object(obj)
            self.statusBar().showMessage(
                tr("restored {id}", id=obj.id), 3000)
        elif kind == "move":
            _view, oid, old_geom = rest
            obj = next((o for o in (store.objects if store else [])
                        if o.id == oid), None)
            if obj is not None:
                obj.geometry = old_geom
                if store is not None:
                    store.touch(obj)
            self.statusBar().showMessage(
                tr("move of {id} undone", id=oid), 3000)
        self._undo_ann_action.setEnabled(bool(self._undo_stack))

    def _on_annotation_moved(self, obj, dx: float, dy: float) -> None:
        store = self._view.annotation_store
        if store is None:
            return

        old_geom = obj.geometry
        self._undo_stack.append(("move", self._view, obj.id, old_geom))
        self._undo_ann_action.setEnabled(True)
        obj.geometry = translate_geometry(obj.geometry, dx, dy)
        self._refresh_object(obj)

    def _save_annotations(self) -> None:
        store = self._view.annotation_store
        if store is None or self._path is None:
            return
        try:
            sidecar = store.save_sidecar_for(self._path)
        except OSError as exc:
            self._show_error(tr("Could not save annotations"), str(exc))
            return
        # the sidecar is the pyramid's freshness key: rebuild the vector
        # tiles from the saved data in the background
        annotations = self._view._annotations
        if hasattr(annotations, "after_save"):
            annotations.after_save()
        elif hasattr(annotations, "refresh_pyramid"):
            annotations.refresh_pyramid()
        self.statusBar().showMessage(
            tr("saved {count} objects → {file}",
               count=len(store.objects), file=sidecar.name), 5000)

    def _toggle_bnc(self) -> None:
        if self._bnc_dialog is None:
            from ..chrome import BrightnessContrastDialog

            self._bnc_dialog = BrightnessContrastDialog(self)
        if self._bnc_dialog.isVisible():
            self._bnc_dialog.hide()
        else:
            self._bnc_dialog.show()
            self._bnc_dialog.raise_()

    def _export_qupath_geojson(self) -> None:
        store = self._view.annotation_store
        if store is None or not store.objects:
            self.statusBar().showMessage(
                tr("No annotations to export"), 4000)
            return
        path, _ = QFileDialog.getSaveFileName(
            self, tr("Export QuPath GeoJSON"), "annotations.geojson",
            f"{tr('GeoJSON files')} (*.geojson *.json);;{tr('All files')} (*)")
        if not path:
            return
        import json as _json

        doc = store_to_qupath_dict(store)
        try:
            Path(path).write_text(_json.dumps(doc, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        except OSError as exc:
            self._show_error(tr("Could not export GeoJSON"), str(exc))
            return
        self.statusBar().showMessage(
            tr("exported {count} objects", count=len(doc["features"])), 5000)

    def _export_xml(self, kind: str) -> None:
        store = self._view.annotation_store
        if store is None or not store.objects:
            self.statusBar().showMessage(tr("No annotations to export"), 4000)
            return
        if kind == "asap":
            title = tr("Export annotations (ASAP XML)…")
            default = "annotations_asap.xml"
            producer = export_asap_xml
        else:
            title = tr("Export annotations (Aperio ImageScope XML)…")
            default = "annotations_aperio.xml"
            producer = export_aperio_xml
        path, _ = QFileDialog.getSaveFileName(
            self, title, default,
            f"{tr('XML files')} (*.xml);;{tr('All files')} (*)")
        if not path:
            return
        try:
            Path(path).write_text(producer(store), encoding="utf-8")
        except (OSError, ValueError) as exc:
            self._show_error(tr("Could not export XML"), str(exc))
            return
        self.statusBar().showMessage(
            tr("exported {count} objects", count=len(store.objects)), 5000)

    def _export_asap_xml(self) -> None:
        self._export_xml("asap")

    def _export_aperio_xml(self) -> None:
        self._export_xml("aperio")

    def _export_dzi(self) -> None:
        source = self._source
        path = self._path
        if source is None or path is None:
            self.statusBar().showMessage(tr("Open a slide first"), 4000)
            return
        chosen = QFileDialog.getExistingDirectory(
            self, tr("Export slide to Deep Zoom (DZI + viewer)…"))
        if not chosen:
            return
        out_dir = Path(chosen) / f"{path.stem}_dzi"
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        def progress(done: int, total: int) -> None:
            if done == total or done % 8 == 0:
                self.statusBar().showMessage(
                    tr("Exporting DZI: {done}/{total}",
                       done=done, total=total))
                app = QApplication.instance()
                if app is not None:
                    app.processEvents()

        app = QApplication.instance()
        if app is not None:
            app.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            export_dzi(source, out_dir, basename=path.stem,
                       tile_size=254, overlap=1, quality=82, progress=progress)
        except Exception as exc:
            self._show_error(tr("Could not export DZI"), str(exc))
            return
        finally:
            if app is not None:
                app.restoreOverrideCursor()
        self.statusBar().showMessage(
            tr("DZI exported to {path}", path=str(out_dir)), 7000)

    def _import_geojson(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Import annotations (GeoJSON / XML)"), "",
            f"{tr('GeoJSON files')} (*.geojson *.json);;"
            f"{tr('XML files')} (*.xml);;{tr('All files')} (*)")
        if not path:
            return
        try:
            store = load_annotation_file(path)
        except Exception as exc:
            self._show_error(tr("Could not import annotations"),
                             f"{path}\n\n{type(exc).__name__}: {exc}")
            return
        self._view.set_annotations(store)
        store.mark_dirty()  # imported data is not the sidecar on disk yet
        self._update_legend()
        self._save_ann_action.setEnabled(self._path is not None)
        self.statusBar().showMessage(
            tr("imported {objects} objects, {sets} sets",
               objects=len(store.objects), sets=len(store.sets)), 5000)

    def _find_similar_tissue(self) -> None:
        source = self._source
        view = self._view
        if source is None:
            self.statusBar().showMessage(tr("Open a slide first"), 4000)
            return
        entry = view._annotations.selected_entry()
        if entry is not None:
            r = entry.rect
            query = (r.left(), r.top(), max(r.width(), 2.0),
                     max(r.height(), 2.0))
        else:
            exposed = view.mapToScene(view.viewport().rect()).boundingRect()
            side = max(8.0, min(exposed.width(), exposed.height()) * 0.25)
            cx, cy = exposed.center().x(), exposed.center().y()
            query = (cx - side / 2.0, cy - side / 2.0, side, side)
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            regions = find_similar_regions(source, query, cols=12, top_k=10)
        except Exception:
            regions = []
        finally:
            if app is not None:
                app.restoreOverrideCursor()
        if not regions:
            self.statusBar().showMessage(
                tr("Similar tissue: no matching regions found"), 5000)
            return
        store = view.annotation_store
        if store is None:
            store = AnnotationStore()
            store.slide_path = str(self._path) if self._path else None
            view.set_annotations(store)
            self._update_legend()
            self._save_ann_action.setEnabled(self._path is not None)
        n = 1
        while f"similar:{n}" in store.sets:
            n += 1
        sid = f"similar:{n}"
        name = tr("Similar tissue {n}", n=n)
        store.add_set(sid, name, (255, 196, 64), alpha=80)
        new_objects = []
        for i, (x, y, w, h, score) in enumerate(regions):
            ring = [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]
            new_objects.append(AnnotationObject(
                id=f"similar_{n}_{i}_{len(store.objects)}",
                geometry={"type": "Polygon", "coordinates": [ring]},
                properties={"source": "similar", "score": round(score, 4)},
                sets=[sid]))
        store.add_objects(new_objects)
        store.mark_dirty()
        self._update_legend()
        self._save_ann_action.setEnabled(self._path is not None)
        self._view._annotations.set_selected(new_objects[0].id)
        self._on_annotation_selected(new_objects[0])
        self.statusBar().showMessage(
            tr("Similar tissue: added {count} regions in set '{name}'",
               count=len(new_objects), name=name), 6000)
