"""Annotation inspector card, selection/hover handling, context menu."""

from __future__ import annotations


from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..annotations import (
    geometry_centroid,
)
from ..i18n import tr



class ObjectCardMixin:
    """Floating object inspector and per-object actions."""

    def _create_info_card(self) -> None:
        """Floating inspector next to a selected annotation: editable name
        and comment, set-membership checkboxes (our multi-set model made
        tangible), measurements, Delete.  Interacts like a small panel."""

        self._info_card = QFrame(self._view.viewport())
        self._info_card.setObjectName("annotationCard")
        self._info_card.setStyleSheet(
            "#annotationCard { background: rgba(30, 30, 34, 245);"
            " border: 1px solid #666; border-radius: 6px; }"
            "QLabel { color: #ddd; background: transparent; }"
            "QLabel#cardTitle { color: #fff; font-weight: bold; }"
            "QLineEdit { background: #232428; border: 1px solid #3a3b40;"
            " border-radius: 3px; padding: 1px 6px; color: #eee; }"
            "QCheckBox { color: #bbb; background: transparent; spacing: 4px; }"
            "QPushButton { background: #3a3b40; border: 1px solid #4a4b52;"
            " border-radius: 3px; padding: 2px 10px; color: #ddd; }"
            "QPushButton:hover { background: #7a3038; border-color: #a04048; }"
        )
        lay = QVBoxLayout(self._info_card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(3)
        self._card_title = QLabel()
        self._card_title.setObjectName("cardTitle")
        self._card_sub = QLabel()
        self._card_sub.setStyleSheet("color: #999;")
        self._card_name = QLineEdit()
        self._card_name.setPlaceholderText(tr("name (optional)"))
        self._card_name.textEdited.connect(self._card_name_edited)
        self._card_comment = QLineEdit()
        self._card_comment.setPlaceholderText(tr("comment…"))
        self._card_comment.textEdited.connect(self._card_comment_edited)
        self._card_body = QLabel()
        self._card_body.setTextFormat(Qt.TextFormat.RichText)
        self._card_body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self._card_body.setWordWrap(True)
        self._card_body.linkActivated.connect(self._on_card_link)
        self._info_card.setMaximumWidth(360)
        lay.addWidget(self._card_title)
        lay.addWidget(self._card_sub)
        lay.addWidget(self._card_name)
        lay.addWidget(self._card_comment)
        self._card_sets = QWidget()
        self._card_sets_layout = QVBoxLayout(self._card_sets)
        self._card_sets_layout.setContentsMargins(0, 2, 0, 2)
        self._card_sets_layout.setSpacing(1)
        lay.addWidget(self._card_sets)
        lay.addWidget(self._card_body)
        self._card_delete = QPushButton(tr("Delete  (Del)"))
        self._card_delete.clicked.connect(self._delete_selected_annotation)
        lay.addWidget(self._card_delete, alignment=Qt.AlignmentFlag.AlignLeft)
        self._info_card.hide()
        self._selected_obj = None
        self._selected_group = None
        self._object_only_widgets = (self._card_name, self._card_comment,
                                     self._card_sets, self._card_delete)

    def _set_object_widgets_visible(self, visible: bool) -> None:
        for w in self._object_only_widgets:
            w.setVisible(visible)

    def _retranslate_object_card(self) -> None:
        self._card_name.setPlaceholderText(tr("name (optional)"))
        self._card_comment.setPlaceholderText(tr("comment…"))
        self._card_delete.setText(tr("Delete  (Del)"))
        if getattr(self, "_selected_obj", None) is not None:
            self._on_annotation_selected(self._selected_obj)
        elif getattr(self, "_selected_group", None) is not None:
            self._on_group_selected(self._selected_group)

    @staticmethod
    def _set_description_rows(aset) -> list[str]:
        """Rich-text rows describing a set from its properties (cluster etc.)."""
        p = aset.properties
        if not p:
            return []
        rows = []
        markers = p.get("markers")
        if isinstance(markers, list) and markers:
            chips = " ".join(
                f'<span style="background-color:#3a3a40; border-radius:3px; '
                f'padding:0 4px;">{name}</span> +{float(l2fc):g}'
                for name, l2fc in (m[:2] for m in markers[:5]))
            rows.append("<div style='color:#8fd3a8;'>"
                        + tr("markers: {chips}", chips=chips) + "</div>")
        comp = p.get("composition")
        if isinstance(comp, list) and comp:
            parts = " · ".join(f"{name} {float(pct):g}%" for name, pct in (c[:2] for c in comp[:4]))
            rows.append("<div style='color:#bbb;'>"
                        + tr("cells: {parts}", parts=parts) + "</div>")
        stats = []
        if p.get("n_spots"):
            stats.append(tr("{n} spots", n=p["n_spots"]))
        if p.get("mean_counts"):
            stats.append(tr("mean counts {value}",
                            value=f"{float(p['mean_counts']):g}"))
        if stats:
            rows.append(
                f"<div style='color:#999; font-size:smaller;'>{' · '.join(stats)}</div>")
        return rows

    def _on_annotation_selected(self, obj) -> None:
        if obj is None:
            self._selected_obj = None
            self._selected_group = None
            self._info_card.hide()
            return
        self._selected_obj = obj
        self._selected_group = None
        self._set_object_widgets_visible(True)
        store = self._view.annotation_store
        names = []
        rows = []
        for sid in obj.sets:
            s = store.sets.get(sid) if store else None
            if s is None:
                continue
            names.append(s.name)
            r, g, b = s.rgb()
            rows.append(
                f'<div><span style="background-color: rgb({r},{g},{b});'
                f' color: rgb({r},{g},{b}); border-radius: 3px;">&#9679;</span> {s.name}</div>'
            )
            rows.extend(self._set_description_rows(s))
        title = (" + ".join(names) if names
                 else (obj.classification_name() or tr("annotation")))
        self._card_title.setText(title)
        # subtitle: id + position (px and µm when available)
        c = geometry_centroid(obj.geometry)
        pos = f"x {c[0]:.0f}, y {c[1]:.0f} px" if c else ""
        src = self._source
        if c is not None and src is not None and src.mpp is not None:
            pos += f"  ·  {c[0] * src.mpp:.0f} × {c[1] * src.mpp:.0f} µm"
        self._card_sub.setText(f"{obj.id}   {pos}")
        skip = ("classification", "source")
        for k, v in obj.properties.items():
            if k in skip or v is None or k == "barcode":
                continue
            if k == "top_genes" and isinstance(v, list):
                chips = " ".join(
                    f'<span style="background-color:#3a3a40; border-radius:3px; '
                    f'padding:0 4px;">{g}</span> {float(val):g}'
                    for g, val in (x[:2] for x in v))
                rows.append("<div style='color:#bbb;'>"
                            + tr("top genes: {chips}", chips=chips) + "</div>")
                continue
            rows.append(f"<div style='color:#bbb;'>{k}: {v}</div>")
        self._card_body.setText(
            "".join(rows) or f"<i>{tr('no details')}</i>")
        self._populate_card_fields(obj)
        self._info_card.adjustSize()
        # reposition decides show/hide from the selection and visibility
        self._reposition_info_card()

    def _on_group_selected(self, group) -> None:
        """Inspector for an overview cluster: members with a zoom action."""
        if group is None:
            if self._selected_obj is None:
                self._info_card.hide()
            return
        self._selected_obj = None
        self._selected_group = group
        self._set_object_widgets_visible(False)
        store = self._view.annotation_store
        name = ""
        if store is not None and group.set_id in store.sets:
            name = store.sets[group.set_id].name
        title = tr("Group · {count} objects", count=group.count)
        if name:
            title = tr("Group · {name} · {count}",
                       name=name, count=group.count)
        self._card_title.setText(title)
        auto = self.group_auto_zoom()
        hint = (tr("click a member to zoom in") if auto
                else tr('use the "zoom" link next to a member'))
        self._card_sub.setText(
            tr("overview cluster · {count} small objects · {hint}",
               count=group.count, hint=hint))
        self._card_body.setText(self._group_card_html(group))
        self._info_card.adjustSize()
        self._reposition_info_card()

    def _group_card_html(self, group) -> str:
        from html import escape

        store = self._view.annotation_store
        entries = self._view._annotations.group_entries(group)
        auto = self.group_auto_zoom()
        c = group.color
        rows = [
            (f'<div><span style="background-color: rgb({c.red()},{c.green()},'
             f'{c.blue()}); color: rgb({c.red()},{c.green()},{c.blue()}); '
             f'border-radius: 3px;">&#9679;</span> '
             f'<span style="color:#bbb;">{tr("members")}</span></div>')
        ]
        # A cell at the coarsest zoom can hold thousands: show a useful head,
        # the count above already says how many there are in total.
        limit = 30
        for i, entry in enumerate(entries[:limit]):
            obj = entry.obj
            w = entry.rect.width()
            h = entry.rect.height()
            dim = tr("point") if max(w, h) <= 0 else f"{w:.1f}×{h:.1f} px"
            label = escape(str(obj.id))
            if auto:
                label = (f'<a href="select:{i}" style="color:#eee; '
                         f'text-decoration:none;">{label}</a>')
            sets = ""
            if store is not None:
                names = [store.sets[s].name for s in obj.sets
                         if s in store.sets]
                if names:
                    sets = " · " + escape(" + ".join(names))
            rows.append(
                f'<div>{label}{sets} · {dim} · {entry.cx:.0f},{entry.cy:.0f} '
                f'<a href="zoom:{i}" style="color:#8fc7ff;">{tr("zoom")}</a></div>')
        if len(entries) > limit:
            rows.append(
                '<div style="color:#888;">'
                + tr("… and {count} more (zoom in and click a smaller cluster)",
                     count=len(entries) - limit)
                + '</div>')
        return "".join(rows)

    def _on_card_link(self, ref: str) -> None:
        """Drill-down link in the group inspector ("zoom:<i>", "select:<i>")."""
        group = self._selected_group
        if group is None:
            return
        kind, _, idx = ref.partition(":")
        if kind == "noop":
            return
        try:
            index = int(idx)
            entry = self._view._annotations.group_entries(group)[index]
        except (ValueError, IndexError):
            return
        auto = self.group_auto_zoom()
        if kind == "zoom" or (kind == "select" and auto):
            self._view.zoom_to_annotation(entry.obj.id)
            self._view.viewport().update()

    def _populate_card_fields(self, obj) -> None:

        self._selected_obj = obj
        self._card_name.blockSignals(True)
        self._card_name.setText(str(obj.properties.get("name", "")))
        self._card_name.blockSignals(False)
        self._card_comment.blockSignals(True)
        self._card_comment.setText(str(obj.properties.get("comment", "")))
        self._card_comment.blockSignals(False)
        while self._card_sets_layout.count():
            item = self._card_sets_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        store = self._view.annotation_store
        if store is not None:
            for sid, aset in store.sets.items():
                if True:
                    cb = QCheckBox(aset.name)
                    cb.setChecked(sid in obj.sets)
                    cb.toggled.connect(
                        lambda on, s=sid, o=obj: self._assign_to_set(o, s, on))
                    self._card_sets_layout.addWidget(cb)

    def _card_name_edited(self, text: str) -> None:
        if self._selected_obj is not None:
            self._selected_obj.properties["name"] = text
            store = self._view.annotation_store
            if store is not None:
                store.mark_dirty()

    def _card_comment_edited(self, text: str) -> None:
        if self._selected_obj is not None:
            self._selected_obj.properties["comment"] = text
            store = self._view.annotation_store
            if store is not None:
                store.mark_dirty()

    def _assign_to_set(self, obj, sid: str, on: bool) -> None:
        store = self._view.annotation_store
        if store is None:
            return
        if on and sid not in obj.sets:
            obj.sets.append(sid)
        elif not on and sid in obj.sets:
            obj.sets.remove(sid)
        else:
            return
        self._refresh_object(obj)

    def _refresh_object(self, obj) -> None:
        store = self._view.annotation_store
        if store is not None:
            store.touch(obj)  # overlays of every pane sharing the store react
        self._view._annotations.set_selected(obj.id)
        self._on_annotation_selected(obj)
        self._view.viewport().update()

    def _delete_selected_annotation(self) -> None:
        store = self._view.annotation_store
        entry = self._view._annotations.selected_entry()
        if store is None or entry is None:
            return
        obj = entry.obj
        self._undo_stack.append(("delete", self._view, obj))
        self._undo_ann_action.setEnabled(True)
        store.remove_object(obj.id)
        self._view._annotations.set_selected(None)
        self._on_annotation_selected(None)
        self.statusBar().showMessage(
            tr("deleted {id} (Ctrl+Z)", id=obj.id), 3000)

    def _reposition_info_card(self) -> None:
        scene_pos = self._view.selected_annotation_scene_pos()
        if scene_pos is None:
            self._info_card.hide()
            return
        vp = self._view.mapFromScene(scene_pos)
        vw = self._view.viewport().width()
        vh = self._view.viewport().height()
        if not (0 <= vp.x() <= vw and 0 <= vp.y() <= vh):
            self._info_card.hide()
            return
        card = self._info_card
        x = vp.x() + 16
        y = vp.y() - card.height() - 10
        if x + card.width() > vw - 4:
            x = vp.x() - card.width() - 16
        if y < 4:
            y = vp.y() + 18
        card.move(int(x), int(y))
        # (re)show whenever a valid selection is on screen: the card may
        # have been hidden by a resize that briefly pushed the object out
        if (getattr(self, "_selected_obj", None) is not None
                or getattr(self, "_selected_group", None) is not None):
            card.show()

    def _on_hover_annotation(self, obj) -> None:
        if obj is None:
            self.statusBar().clearMessage()
            return
        store = self._view.annotation_store
        names = []
        for sid in obj.sets:
            s = store.sets.get(sid) if store else None
            if s is not None:
                names.append(s.name)
        parts = [" + ".join(names) if names
                 else obj.classification_name() or tr("object")]
        props = obj.properties
        extras = [f"{k}={v}" for k, v in props.items()
                  if k not in ("classification", "source") and v is not None][:4]
        if extras:
            parts.append(", ".join(extras))
        self.statusBar().showMessage("  |  ".join(parts), 4000)

    def _show_annotation_menu(self, obj, global_pos) -> None:

        store = self._view.annotation_store
        menu = QMenu(self)
        assign = menu.addMenu(tr("Assign to set"))
        if store is not None:
            for sid, aset in store.sets.items():
                act = assign.addAction(aset.name)
                act.setCheckable(True)
                act.setChecked(sid in obj.sets)
                act.triggered.connect(
                    lambda checked, s=sid, o=obj: self._assign_to_set(o, s, checked))
        menu.addSeparator()
        rename = menu.addAction(tr("Rename…"))
        delete = menu.addAction(tr("Delete"))
        chosen = menu.exec(global_pos.toPoint())
        if chosen is rename:
            current = str(obj.properties.get("name", ""))
            text, ok = QInputDialog.getText(
                self, tr("Rename annotation"), tr("Name:"), text=current)
            if ok:
                obj.properties["name"] = text
                self._refresh_object(obj)
        elif chosen is delete:
            self._view._annotations.set_selected(obj.id)
            self._delete_selected_annotation()
