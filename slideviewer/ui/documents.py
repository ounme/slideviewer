"""Document/tab model: one ``_Doc`` per open slide, plus the active view.

Each tab owns its :class:`~slideviewer.viewport.SlideView`, slide source and
annotation store; the window's ``_view`` / ``_source`` / ``_path`` accessors
delegate to the active tab so the rest of the window stays tab-agnostic.
"""

from __future__ import annotations

from pathlib import Path

from ..i18n import tr
from ..sources import SlideSource
from ..viewport import SlideView

#: status-bar wording per edit tool ("off" is the plain navigate/select tool)
_TOOL_LABELS = {
    "off": "Select",
    "move": "Move object",
    "point": "Point",
    "polygon": "Polygon",
    "rect": "Rectangle",
    "ellipse": "Ellipse",
    "line": "Line",
    "wand": "Wand",
}


class _Doc:
    """One open slide (a VS Code "editor tab"): view + source + path."""

    def __init__(self, view: "SlideView") -> None:
        self.view = view
        self.source: SlideSource | None = None
        self.path: Path | None = None
        self.projection = False


class DocumentsMixin:
    """Tabs, active-document delegation and close handling."""

    def _current(self) -> "_Doc":
        if not self._docs:
            raise RuntimeError("no document is open")
        index = self._tabs_center.currentIndex()
        if index < 0:
            index = 0
        return self._docs[min(index, len(self._docs) - 1)]

    @property
    def _view(self) -> SlideView:
        """The ACTIVE tab's view (delegates to the current document)."""
        return self._current().view

    @property
    def _source(self) -> SlideSource | None:
        return self._current().source

    @_source.setter
    def _source(self, v: SlideSource | None) -> None:
        self._current().source = v

    @property
    def _path(self) -> Path | None:
        return self._current().path

    @_path.setter
    def _path(self, v: Path | None) -> None:
        self._current().path = v

    def _new_doc(self) -> _Doc:
        view = SlideView(self)
        doc = _Doc(view)
        # a new tab inherits the overlay toggle as the user left it; this must
        # happen BEFORE the tab becomes current — switching tabs syncs the
        # menu action from the (still default) new view
        action = getattr(self, "_annotations_action", None)
        if action is not None:
            view.set_annotations_visible(action.isChecked())
        mode = getattr(self, "overview_mode", None)
        if callable(mode):
            view.set_overview_mode(mode())
        self._docs.append(doc)
        idx = self._tabs_center.addTab(view, tr("untitled"))
        self._tabs_center.setCurrentIndex(idx)
        v = view
        v.stateChanged.connect(lambda d=doc: self._doc_dispatch(d, "state"))
        v.readyChanged.connect(
            lambda ready, d=doc: self._doc_dispatch(d, "ready", ready))
        v.viewChanged.connect(lambda d=doc: self._doc_dispatch(d, "view"))
        v.cursorMoved.connect(
            lambda x, y, d=doc: self._doc_dispatch(d, "cursor", x, y))
        v.hoverAnnotation.connect(
            lambda o, d=doc: self._doc_dispatch(d, "hover", o))
        v.annotationSelected.connect(
            lambda o, d=doc: self._doc_dispatch(d, "selected", o))
        v.annotationDrawn.connect(self._on_annotation_drawn)
        v._annotations.on_pyramid_progress = self._on_pyramid_progress
        v.groupSelected.connect(
            lambda g, d=doc: self._doc_dispatch(d, "group", g))
        v.annotationDeleteRequested.connect(
            lambda d=doc: self._doc_dispatch(d, "delete"))
        v.annotationMoved.connect(
            lambda o, dx, dy, d=doc: self._doc_dispatch(d, "moved", o, dx, dy))
        v.annotationContextRequested.connect(
            lambda o, g, d=doc: self._doc_dispatch(d, "context", o, g))
        v.editModeChanged.connect(
            lambda m, d=doc: self._doc_dispatch(d, "editmode", m))
        v.tileErrors.connect(
            lambda n, d=doc: self._doc_dispatch(d, "tileerrors", n))
        self._update_tab_visibility()
        return doc

    @staticmethod
    def _tool_label_text(mode: str) -> str:
        return tr(_TOOL_LABELS.get(mode, "Select"))

    def _refresh_tool_label(self) -> None:
        label = getattr(self, "_tool_label", None)
        if label is None:
            return
        mode = getattr(getattr(self, "_view", None), "edit_mode", "off")
        label.setText(self._tool_label_text(mode))

    def _doc_dispatch(self, doc, kind: str, *args) -> None:
        if doc is not self._current():
            return
        if kind == "state":
            self._update_status()
        elif kind == "ready":
            self._on_ready_changed(*args)
        elif kind == "view":
            self._sync_views(doc.view)
            self._on_view_changed()
            self._reposition_info_card()
            self.sync_zoom_widgets()
        elif kind == "cursor":
            self._on_cursor_moved(*args)
        elif kind == "hover":
            self._on_hover_annotation(*args)
        elif kind == "selected":
            self._on_annotation_selected(*args)
        elif kind == "group":
            self._on_group_selected(*args)
        elif kind == "delete":
            self._delete_selected_annotation()
        elif kind == "moved":
            self._on_annotation_moved(*args)
        elif kind == "context":
            self._show_annotation_menu(*args)
        elif kind == "editmode":
            self._on_edit_mode_changed(*args)
            self._tool_label.setText(self._tool_label_text(args[0]))
        elif kind == "tileerrors":
            n = int(args[0]) if args else 0
            msg = tr("{n} tile(s) could not be decoded — showing placeholders "
                     "(see Output for details)", n=n)
            self.statusBar().showMessage(msg, 10000)
            self.log(tr("tile decode errors: {n}", n=n))

    def _on_pyramid_progress(self, done: int, total: int) -> None:
        """Status bar feedback while the vector pyramid is being written."""
        if total <= 0:
            return
        if done >= total:
            self.statusBar().showMessage(
                tr("Vector tiles ready: {total}", total=total), 5000)
        else:
            self.statusBar().showMessage(
                tr("Rendering vector tiles: {done}/{total}",
                   done=done, total=total), 2500)

    def _update_tab_visibility(self) -> None:
        any_open = any(d.source is not None for d in self._docs)
        self._tabs_center.tabBar().setVisible(any_open)

    def _on_current_doc_changed(self) -> None:
        if not self._docs or not hasattr(self, "_channel_combo"):
            return  # still constructing: chrome/toolbars not built yet
        doc = self._current()
        view = doc.view
        chrome = (getattr(self, "_minimap", None), getattr(self, "_strip", None),
                  getattr(self, "_scalebar", None), getattr(self, "_info_card", None))
        for w in chrome:
            if w is not None:
                w.setParent(view.viewport())
                if hasattr(w, "_view"):
                    # The chrome widgets are shared by all tabs; without this
                    # they keep painting the first (possibly deleted) view.
                    w._view = view
        if self._minimap is not None:
            action = getattr(self, "_minimap_action", None)
            if (action is None or action.isChecked()) and view.slide_source is not None:
                self._minimap.set_source(view.slide_source)
                self._minimap.show()
                self._minimap.update_geometry()
            else:
                self._minimap.hide()
        if self._scalebar is not None:
            if doc.source is not None and doc.source.mpp:
                self._scalebar.refresh(doc.source.mpp)
            else:
                self._scalebar.hide()
        if self._strip is not None:
            self._strip.end()
        if getattr(self, "_info_card", None) is not None:
            self._reposition_info_card()
        self._update_tab_visibility()
        self._update_channel_selector()
        self._update_legend()
        self._update_status()
        self.sync_zoom_widgets()
        if getattr(self, "_annotations_action", None) is not None:
            # each tab remembers its own overlay state: show it in the menu
            self._annotations_action.blockSignals(True)
            self._annotations_action.setChecked(view.annotations_visible)
            self._annotations_action.blockSignals(False)
        if getattr(self, "_tool_move_action", None) is not None:
            # ... and its own edit tool: the toolbar must not claim "Move"
            # while the tab that is on screen sits in Select
            self._on_edit_mode_changed(view.edit_mode)
            if getattr(self, "_tool_label", None) is not None:
                self._tool_label.setText(
                    self._tool_label_text(view.edit_mode))
        self._edit_toolbar.setVisible(doc.source is not None)
        self._refresh_window_title()
        for hook in self._slide_changed_hooks:
            hook()

    def _remove_doc(self, index: int) -> None:
        if not (0 <= index < len(self._docs)):
            return
        doc = self._docs[index]
        # Stop the loader BEFORE closing the source: in-flight reads must not
        # race a closed file handle.
        try:
            doc.view.close_source()
        except (RuntimeError, SystemError):
            pass
        if doc.source is not None:
            try:
                doc.source.close()
            except (OSError, RuntimeError):
                pass
        tabs = self._tabs_center
        tabs.blockSignals(True)
        try:
            del self._docs[index]
            tabs.removeTab(index)
            if not self._docs:
                # The window always owns one (empty) editor tab.  Creating the
                # replacement inside the blocked section keeps currentChanged
                # from resolving to the document we are deleting.
                self._new_doc()
            else:
                tabs.setCurrentIndex(min(index, len(self._docs) - 1))
        finally:
            tabs.blockSignals(False)
        # Drop undo entries that point at the deleted document's view.
        self._undo_stack = [
            entry for entry in self._undo_stack
            if not (len(entry) > 1 and entry[1] is doc.view)
        ]
        self._undo_ann_action.setEnabled(
            bool(self._undo_stack)
            and self._undo_stack[-1][1] is self._view)
        # Rebind the shared chrome (minimap/strip/scalebar/card) to the new
        # current view BEFORE the old view is destroyed; otherwise Qt deletes
        # those widgets together with the old viewport and every later
        # viewChanged raises "Internal C++ object already deleted".
        self._on_current_doc_changed()
        doc.view.setParent(None)
        doc.view.deleteLater()
        self._update_tab_visibility()

    def _close_doc_at(self, index: int) -> None:
        if index < 0 or index >= len(self._docs):
            return
        if self._docs[index].source is None:
            if len(self._docs) > 1:
                self._remove_doc(index)
            return
        if index != self._tabs_center.currentIndex():
            self._tabs_center.setCurrentIndex(index)
        self.close_slide()
