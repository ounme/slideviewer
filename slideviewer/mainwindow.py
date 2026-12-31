"""Main application window: menus, status bar, drag & drop, channel selector."""

from __future__ import annotations

import gc

from pathlib import Path

from PySide6.QtCore import Qt, QSettings
from PySide6.QtGui import QAction, QActionGroup, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QSplitter,
    QTabWidget,
    QToolBar,
)

from . import i18n
from .annotations import AnnotationStore
from .chrome import LoadingStrip, ScaleBar
from .i18n import tr
from .cloupe import read_cloupe, store_from_cloupe
from .icon import app_icon
from .minimap import MiniMap
from .palette import CommandPalette
from .sources import (
    BlankSource,
    SlideSource,
    is_supported,
    open_slide,
)
from .titlebar import TitleBar
from .ui.documents import DocumentsMixin, _Doc
from .ui.editing import AnnotationEditingMixin
from .ui.object_card import ObjectCardMixin
from .ui.sidebar import SidebarMixin
from .viewport import SlideView

FILE_DIALOG_FILTER = (
    "All supported (*.svs *.qptiff *.tif *.tiff *.ome.tif "
    "*.png *.jpg *.jpeg *.bmp *.cloupe);;"
    "Slide files (*.svs *.qptiff *.tif *.tiff *.ome.tif "
    "*.png *.jpg *.jpeg *.bmp);;Loupe (*.cloupe);;All files (*)"
)


def file_dialog_filter() -> str:
    """Translated file-dialog filter (patterns unchanged)."""
    return (
        f"{tr('All supported')} (*.svs *.qptiff *.tif *.tiff *.ome.tif "
        "*.png *.jpg *.jpeg *.bmp *.cloupe);;"
        f"{tr('Slide files')} (*.svs *.qptiff *.tif *.tiff *.ome.tif "
        "*.png *.jpg *.jpeg *.bmp);;"
        f"{tr('Loupe')} (*.cloupe);;{tr('All files')} (*)"
    )


class MainWindow(
    SidebarMixin,
    ObjectCardMixin,
    AnnotationEditingMixin,
    DocumentsMixin,
    QMainWindow,
):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        i18n.load_language()
        # Custom dark window chrome instead of the native (white on Windows
        # light theme) title bar; the menu bar lives inside the title row.
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self._extension_tabs: dict = {}
        self._slide_changed_hooks: list = []
        self._draw_target_provider = None
        from .extensions import BUILTINS, ExtensionManager

        self._extensions = ExtensionManager(self, BUILTINS)
        # VS Code-like document model: each open slide is a tab with its
        # own view/source/annotations; chrome follows the active tab.
        self._docs: list[_Doc] = []
        self._tabs_center = QTabWidget()
        self._tabs_center.setDocumentMode(True)
        self._tabs_center.setTabsClosable(True)
        self._tabs_center.setMovable(True)
        self._tabs_center.tabCloseRequested.connect(self._close_doc_at)
        self._tabs_center.currentChanged.connect(
            lambda _i: self._on_current_doc_changed())
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self._tabs_center)
        self.setCentralWidget(self._splitter)
        self._view2: SlideView | None = None
        self._source2: SlideSource | None = None
        self._path2: Path | None = None
        self._linked = True
        self._syncing = False
        self._minimap: MiniMap | None = None
        self._strip: LoadingStrip | None = None
        self._scalebar: ScaleBar | None = None
        self._palette: CommandPalette | None = None
        self._new_doc()  # the always-present empty editor
        self.setWindowIcon(app_icon())
        self._menubar = QMenuBar(self)
        self._titlebar = TitleBar(self, self._menubar)
        self.setMenuWidget(self._titlebar)
        self._pump()

        self._create_actions()
        self._pump()
        self._create_menus()
        self._pump()
        self._create_channel_toolbar()
        self._create_statusbar()
        self._pump()

        self._create_output_panel()
        self._pump()
        self.setAcceptDrops(True)
        self.resize(1100, 800)
        self.setWindowTitle("SlideViewer")
        self._update_status()
        self._extensions.activate_enabled()

    # -- frameless resize borders (Windows) --------------------------------

    def nativeEvent(self, eventType, message):  # noqa: N802 (Qt API)
        """Let the OS resize a frameless window from its thin outer edges."""
        import sys
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class _MSG(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", wintypes.HWND),
                        ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM),
                        ("time", wintypes.DWORD),
                        ("pt", wintypes.POINT),
                    ]

                msg = _MSG.from_address(int(message))
                if msg.message == 0x0084 and not self.isMaximized() \
                        and not self.isFullScreen():
                    x = ctypes.c_short(msg.lParam & 0xFFFF).value
                    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    rect = wintypes.RECT()
                    ctypes.windll.user32.GetWindowRect(
                        msg.hwnd, ctypes.byref(rect))
                    dpr = self.devicePixelRatioF() or 1.0
                    b = max(5, int(round(6 * dpr)))
                    left = x < rect.left + b
                    right = x >= rect.right - b
                    top = y < rect.top + b
                    bottom = y >= rect.bottom - b
                    code = 0
                    if left and top:
                        code = 13  # HTTOPLEFT
                    elif right and top:
                        code = 14  # HTTOPRIGHT
                    elif left and bottom:
                        code = 16  # HTBOTTOMLEFT
                    elif right and bottom:
                        code = 17  # HTBOTTOMRIGHT
                    elif left:
                        code = 10  # HTLEFT
                    elif right:
                        code = 11  # HTRIGHT
                    elif top:
                        code = 12  # HTTOP
                    elif bottom:
                        code = 15  # HTBOTTOM
                    if code:
                        return True, code
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    # -- construction ------------------------------------------------------

    def _new_action(self, text: str, tip: str | None = None) -> QAction:
        """Create a QAction carrying its i18n keys for live retranslation."""
        act = QAction(tr(text), self)
        act.setProperty("i18n_text", text)
        if tip is not None:
            act.setProperty("i18n_tip", tip)
            act.setStatusTip(tr(tip))
        return act

    def _new_menu(self, parent, text: str):
        menu = parent.addMenu(tr(text))
        menu.menuAction().setProperty("i18n_text", text)
        return menu

    def _create_actions(self) -> None:
        self._open_action = self._new_action(
            "&Open…", "Open a whole-slide image")
        self._open_action.setShortcut(QKeySequence.StandardKey.Open)
        self._open_action.triggered.connect(self.open_dialog)

        self._open_cloupe_action = self._new_action(
            "Open Cloupe/&Projection…",
            "Open a 10x Loupe (.cloupe) file as a projection scene")
        self._open_cloupe_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self._open_cloupe_action.triggered.connect(self.open_cloupe_dialog)

        self._close_action = self._new_action(
            "&Close", "Close the current slide")
        self._close_action.setShortcut(QKeySequence.StandardKey.Close)
        self._close_action.triggered.connect(self.close_slide)

        self._quit_action = self._new_action("E&xit")
        self._quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self._quit_action.triggered.connect(self.close)

        self._zoom_in_action = self._new_action("Zoom &In")
        self._zoom_in_action.setShortcut(QKeySequence.StandardKey.ZoomIn)
        self._zoom_in_action.triggered.connect(lambda: self._view.zoom_in())

        self._zoom_out_action = self._new_action("Zoom &Out")
        self._zoom_out_action.setShortcut(QKeySequence.StandardKey.ZoomOut)
        self._zoom_out_action.triggered.connect(lambda: self._view.zoom_out())

        self._fit_action = self._new_action(
            "Zoom to &Fit", "Fit the whole slide in the window")
        self._fit_action.setShortcut(QKeySequence("Ctrl+0"))
        self._fit_action.triggered.connect(lambda: self._view.zoom_to_fit())

        self._actual_action = self._new_action(
            "&100% (Actual Pixels)",
            "One level-0 slide pixel per screen pixel")
        self._actual_action.setShortcut(QKeySequence("Ctrl+1"))
        self._actual_action.triggered.connect(lambda: self._view.zoom_actual())

        self._annotations_action = self._new_action(
            "A&nnotations", "Toggle the annotation overlay")
        self._annotations_action.setCheckable(True)
        self._annotations_action.setChecked(True)
        self._annotations_action.setShortcut(QKeySequence("A"))
        # every tab owns its own view: route actions through the ACTIVE one
        # (binding the initial view froze zoom/annotations on the first tab)
        self._annotations_action.toggled.connect(
            lambda on: self._view.set_annotations_visible(on))

        self._ann_next_action = self._new_action(
            "Next &annotation",
            "Center the view on the next annotated object")
        self._ann_next_action.setShortcut(QKeySequence("F3"))
        self._ann_next_action.triggered.connect(lambda: self._jump_annotation(1))

        self._ann_prev_action = self._new_action("Pre&vious annotation")
        self._ann_prev_action.setShortcut(QKeySequence("Shift+F3"))
        self._ann_prev_action.triggered.connect(lambda: self._jump_annotation(-1))

        # Overview groups: by default a member row in the group inspector is
        # clicked explicitly ("zoom"); this setting makes a plain click zoom.
        self._group_auto_zoom_action = self._new_action(
            "&Auto-zoom from group list",
            "Clicking a group member zooms to it (otherwise use its zoom link)")
        self._group_auto_zoom_action.setCheckable(True)
        st = QSettings()
        self._group_auto_zoom_action.setChecked(
            st.value("ui/group_auto_zoom", False, type=bool))
        self._group_auto_zoom_action.toggled.connect(
            self._set_group_auto_zoom)

        # Overview presentation: the annotations themselves (default), the
        # synthetic faction map, or both.  Vectors are rasterized into cached
        # scene tiles at every zoom, so nothing is replaced by a dot.
        self._overview_mode_group = QActionGroup(self)
        self._overview_mode_group.setExclusive(True)
        self._overview_actions: dict = {}
        saved_mode = st.value("ui/overview_mode", "vectors", type=str)
        if saved_mode not in ("vectors", "map", "map+vectors"):
            saved_mode = "vectors"
        for mode, label, tip in (
                ("vectors", "&Vectors",
                 "Draw the annotations themselves (tiled, the default)"),
                ("map", "Faction &map",
                 "Synthetic tissue factions; individual vectors stay hidden"),
                ("map+vectors", "Map + &vectors",
                 "Faction map plus the annotation vectors on top")):
            act = self._new_action(label, tip)
            act.setCheckable(True)
            act.setData(mode)
            act.setChecked(mode == saved_mode)
            self._overview_mode_group.addAction(act)
            self._overview_actions[mode] = act
        self._overview_mode_group.triggered.connect(self._set_overview_mode)
        initial = getattr(self, "_view", None)
        if initial is not None:
            initial.set_overview_mode(saved_mode)

        self._split_action = self._new_action(
            "S&plit view",
            "Second synchronized pane — compare slides or two labelings")
        self._split_action.setCheckable(True)
        self._split_action.setShortcut(QKeySequence("Ctrl+2"))
        self._split_action.toggled.connect(self._set_split)

        self._link_action = self._new_action(
            "&Link pan/zoom",
            "Synchronize pan and zoom between the panes")
        self._link_action.setCheckable(True)
        self._link_action.setChecked(True)
        self._link_action.toggled.connect(self._set_linked)

        self._open_pane2_action = self._new_action(
            "Open in second &pane…",
            "Open another slide in the second pane (independent compare)")
        self._open_pane2_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        self._open_pane2_action.setEnabled(False)
        self._open_pane2_action.triggered.connect(self._open_dialog_pane2)

        self._minimap_action = self._new_action(
            "M&inimap", "Overview inset with the visible-area frame")
        self._minimap_action.setCheckable(True)
        self._minimap_action.setChecked(True)
        self._minimap_action.setShortcut(QKeySequence("M"))
        self._minimap_action.toggled.connect(self._toggle_minimap)

        self._palette_action = self._new_action(
            "Command &palette", "Fuzzy access to every command")
        self._palette_action.setShortcut(QKeySequence("Ctrl+K"))
        self._palette_action.triggered.connect(self._show_palette)

        self._bnc_action = self._new_action(
            "Bright&ness / Contrast…", "Display brightness/contrast/gamma")
        self._bnc_action.setShortcut(QKeySequence("Ctrl+Shift+B"))
        self._bnc_action.triggered.connect(self._toggle_bnc)
        self._bnc_dialog = None

        self._export_qpgeo_action = self._new_action(
            "Export annotations (QuPath GeoJSON)…",
            "GeoJSON with QuPath-style classification blocks")
        self._export_qpgeo_action.triggered.connect(self._export_qupath_geojson)

        self._export_asap_action = self._new_action(
            "Export annotations (ASAP XML)…",
            "ASAP XML with annotation groups")
        self._export_asap_action.triggered.connect(self._export_asap_xml)

        self._export_aperio_action = self._new_action(
            "Export annotations (Aperio ImageScope XML)…",
            "Aperio ImageScope XML with annotation groups")
        self._export_aperio_action.triggered.connect(self._export_aperio_xml)

        self._export_dzi_action = self._new_action(
            "Export slide to Deep Zoom (DZI + viewer)…",
            "Write a DZI pyramid and a browser viewer into a folder")
        self._export_dzi_action.triggered.connect(self._export_dzi)

        self._import_qpgeo_action = self._new_action(
            "&Import annotations (GeoJSON / XML)…",
            "Import GeoJSON or ASAP/Aperio XML annotations")
        self._import_qpgeo_action.triggered.connect(self._import_geojson)

        self._similar_action = self._new_action(
            "Find similar &tissue",
            "Create an annotation set with regions matching the selected object or view centre")
        self._similar_action.setShortcut(QKeySequence("Ctrl+Shift+F"))
        self._similar_action.triggered.connect(self._find_similar_tissue)

        self._save_ann_action = self._new_action(
            "&Save annotations", "Write the sidecar (JSON + binary cache)")
        self._save_ann_action.setShortcut(QKeySequence.StandardKey.Save)
        self._save_ann_action.setEnabled(False)
        self._save_ann_action.triggered.connect(self._save_annotations)

        self._undo_ann_action = self._new_action(
            "&Undo annotation", "Remove the last drawn object")
        self._undo_ann_action.setShortcut(QKeySequence.StandardKey.Undo)
        self._undo_ann_action.setEnabled(False)
        self._undo_ann_action.triggered.connect(self._undo_annotation)

        # Interface language (native names; persisted in QSettings).
        self._language_group = QActionGroup(self)
        self._language_group.setExclusive(True)
        self._language_actions: dict[str, QAction] = {}
        for code, label in i18n.LANGUAGES:
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(code == i18n.language())
            act.setData(code)
            self._language_group.addAction(act)
            self._language_actions[code] = act
        self._language_group.triggered.connect(self._on_language_selected)

        self._edit_group = QActionGroup(self)
        self._edit_group.setExclusive(True)
        # tool letters follow QuPath conventions so scientists feel at home
        self._tool_select_action = self._new_action(
            "&Select", "Navigate and inspect (Esc)")
        self._tool_select_action.setCheckable(True)
        self._tool_select_action.setChecked(True)
        self._tool_select_action.setShortcut(QKeySequence("V"))
        self._tool_group_add(self._tool_select_action, "off")
        self._tool_move_action = self._new_action(
            "&Move object",
            "Drag an annotation to move it; drag empty space to pan; "
            "arrow keys nudge the selection")
        self._tool_move_action.setCheckable(True)
        self._tool_move_action.setShortcut(QKeySequence("T"))
        self._tool_group_add(self._tool_move_action, "move")
        self._tool_rect_action = self._new_action(
            "&Rectangle", "Press-drag-release to draw")
        self._tool_rect_action.setCheckable(True)
        self._tool_rect_action.setShortcut(QKeySequence("R"))
        self._tool_group_add(self._tool_rect_action, "rect")
        self._tool_ellipse_action = self._new_action(
            "&Ellipse", "Press-drag-release to draw")
        self._tool_ellipse_action.setCheckable(True)
        self._tool_ellipse_action.setShortcut(QKeySequence("E"))
        self._tool_group_add(self._tool_ellipse_action, "ellipse")
        self._tool_line_action = self._new_action(
            "&Line", "Press-drag-release to draw")
        self._tool_line_action.setCheckable(True)
        self._tool_line_action.setShortcut(QKeySequence("L"))
        self._tool_group_add(self._tool_line_action, "line")
        self._tool_polygon_action = self._new_action(
            "&Polygon",
            "Click vertices, Enter or double-click closes, Esc cancels")
        self._tool_polygon_action.setCheckable(True)
        self._tool_polygon_action.setShortcut(QKeySequence("P"))
        self._tool_group_add(self._tool_polygon_action, "polygon")
        self._tool_point_action = self._new_action(
            "P&oint", "Click to place a point object")
        self._tool_point_action.setCheckable(True)
        self._tool_point_action.setShortcut(QKeySequence("Y"))
        self._tool_group_add(self._tool_point_action, "point")
        self._tool_wand_action = self._new_action(
            "&Wand", "Click a tissue region to trace its outline")
        self._tool_wand_action.setCheckable(True)
        self._tool_wand_action.setShortcut(QKeySequence("W"))
        self._tool_group_add(self._tool_wand_action, "wand")

    def _tool_group_add(self, action: QAction, mode: str) -> None:
        from .toolicons import tool_icon

        self._edit_group.addAction(action)
        action.setIcon(tool_icon(mode, action.isChecked()))
        action.toggled.connect(
            lambda checked, a=action, m=mode: a.setIcon(tool_icon(m, checked)))
        action.triggered.connect(lambda checked=False, m=mode:
                                 self._view.set_edit_mode(m))

    def menuBar(self):  # noqa: N802 (Qt API)
        """Return our title-bar menu bar (QMainWindow's own is unused)."""
        mb = getattr(self, "_menubar", None)
        if mb is not None:
            return mb
        return super().menuBar()

    def _create_menus(self) -> None:
        file_menu = self._new_menu(self._menubar, "&File")
        file_menu.addAction(self._open_action)
        file_menu.addAction(self._open_cloupe_action)
        file_menu.addAction(self._save_ann_action)
        file_menu.addAction(self._export_qpgeo_action)
        file_menu.addAction(self._export_asap_action)
        file_menu.addAction(self._export_aperio_action)
        file_menu.addAction(self._import_qpgeo_action)
        file_menu.addAction(self._export_dzi_action)
        file_menu.addSeparator()
        file_menu.addAction(self._close_action)
        file_menu.addAction(self._quit_action)

        edit_menu = self._new_menu(self._menubar, "&Edit")
        edit_menu.addAction(self._tool_select_action)
        edit_menu.addAction(self._tool_move_action)
        edit_menu.addAction(self._tool_rect_action)
        edit_menu.addAction(self._tool_ellipse_action)
        edit_menu.addAction(self._tool_line_action)
        edit_menu.addAction(self._tool_polygon_action)
        edit_menu.addAction(self._tool_point_action)
        edit_menu.addAction(self._tool_wand_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self._undo_ann_action)
        edit_menu.addAction(self._save_ann_action)
        edit_menu.addAction(self._bnc_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self._similar_action)

        view_menu = self._new_menu(self._menubar, "&View")
        # Keep the QMenu reference: looking it up later via
        # menuBar().actions()[2].menu() produced a deleted C++ object on
        # PySide6 6.7 when building the output panel action.
        self._view_menu = view_menu
        view_menu.addAction(self._zoom_in_action)
        view_menu.addAction(self._zoom_out_action)
        view_menu.addAction(self._fit_action)
        view_menu.addAction(self._actual_action)
        view_menu.addSeparator()
        view_menu.addAction(self._split_action)
        view_menu.addAction(self._link_action)
        view_menu.addAction(self._open_pane2_action)
        view_menu.addSeparator()
        view_menu.addAction(self._minimap_action)
        view_menu.addAction(self._palette_action)
        view_menu.addSeparator()
        view_menu.addAction(self._annotations_action)
        view_menu.addAction(self._ann_next_action)
        view_menu.addAction(self._ann_prev_action)
        view_menu.addAction(self._group_auto_zoom_action)
        overview_menu = self._new_menu(view_menu, "&Overview annotations")
        for mode in ("vectors", "map", "map+vectors"):
            overview_menu.addAction(self._overview_actions[mode])
        view_menu.addSeparator()
        language_menu = self._new_menu(view_menu, "&Language")
        for code, _label in i18n.LANGUAGES:
            language_menu.addAction(self._language_actions[code])

    # -- interface language -------------------------------------------------

    def _on_language_selected(self, action) -> None:
        code = action.data() if action is not None else "en"
        self._set_language(code)

    def _set_language(self, code: str) -> None:
        new = i18n.set_language(code)
        self._retranslate_ui()
        action = getattr(self, "_language_actions", {}).get(new)
        if action is not None and not action.isChecked():
            action.setChecked(True)

    def _refresh_window_title(self) -> None:
        doc = self._current()
        if doc.path is None:
            self.setWindowTitle("SlideViewer")
        elif getattr(doc, "projection", False):
            self.setWindowTitle(
                f"SlideViewer — {tr('{name} (projection)', name=doc.path.name)}")
        else:
            self.setWindowTitle(f"SlideViewer — {doc.path.name}")

    def _retranslate_ui(self) -> None:
        """Re-apply all interface strings after a language change."""
        # Actions and menus carry their source keys as dynamic properties.
        for act in self.findChildren(QAction):
            key = act.property("i18n_text")
            if isinstance(key, str) and key:
                act.setText(tr(key))
            tip = act.property("i18n_tip")
            if isinstance(tip, str) and tip:
                act.setStatusTip(tr(tip))
        for act in getattr(self, "_language_actions", {}).values():
            act.setChecked(act.data() == i18n.language())

        # Toolbars / inline labels.
        self._channel_toolbar.setWindowTitle(tr("Channels"))
        self._edit_toolbar.setWindowTitle(tr("Annotate"))
        self._colorby_label.setText(f" {tr('Color by:')} ")
        self._edit_set_label.setText(f" {tr('Set:')} ")
        self._refresh_tool_label()
        self._update_channel_selector()
        self._update_status()
        self._refresh_window_title()
        for i, doc in enumerate(self._docs):
            if doc.path is not None:
                text = (tr("{name} (proj)", name=doc.path.name)
                        if getattr(doc, "projection", False)
                        else doc.path.name)
                self._tabs_center.setTabText(i, text)

        # Shared chrome and panels.
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.retranslate()
        if getattr(self, "_palette", None) is not None:
            self._palette.retranslate()
        if getattr(self, "_bnc_dialog", None) is not None:
            self._bnc_dialog.retranslate()
        if hasattr(self, "_retranslate_sidebar"):
            self._retranslate_sidebar()
        if hasattr(self, "_retranslate_object_card"):
            self._retranslate_object_card()
        if getattr(self, "_extensions", None) is not None:
            self._extensions.retranslate()
            self._refresh_extensions_tab()

    def _set_group_auto_zoom(self, on: bool) -> None:
        QSettings().setValue("ui/group_auto_zoom", bool(on))

    def group_auto_zoom(self) -> bool:
        action = getattr(self, "_group_auto_zoom_action", None)
        return bool(action is not None and action.isChecked())

    def _set_overview_mode(self, action) -> None:
        mode = action.data() if action is not None else "vectors"
        QSettings().setValue("ui/overview_mode", mode)
        self._apply_overview_mode(mode)

    def _apply_overview_mode(self, mode: str | None = None) -> None:
        mode = mode or self.overview_mode()
        for view in (getattr(self, "_view", None),
                     getattr(self, "_view2", None)):
            if view is not None:
                view.set_overview_mode(mode)

    def overview_mode(self) -> str:
        group = getattr(self, "_overview_mode_group", None)
        action = group.checkedAction() if group is not None else None
        return action.data() if action is not None else "vectors"

    def _create_channel_toolbar(self) -> None:
        self._channel_toolbar = QToolBar(tr("Channels"), self)
        self._channel_toolbar.setObjectName("channel_toolbar")
        self._channel_combo = QComboBox(self)
        self._channel_combo.setMinimumWidth(180)
        self._channel_combo.currentIndexChanged.connect(self._on_channel_selected)
        self._channel_toolbar.addWidget(self._channel_combo)
        self._colorby_label = QLabel(f" {tr('Color by:')} ", self)
        self._colorby_combo = QComboBox(self)
        self._colorby_combo.setMinimumWidth(160)
        self._colorby_combo.currentIndexChanged.connect(self._on_colorby_selected)
        self._channel_toolbar.addWidget(self._colorby_label)
        self._channel_toolbar.addWidget(self._colorby_combo)
        self._channel_toolbar.setVisible(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._channel_toolbar)
        self._create_edit_toolbar()
        self._create_legend_dock()

    def _create_zoom_widgets(self) -> None:
        from PySide6.QtWidgets import QSlider

        self._zoom_readout = QLabel("100%")
        self._zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self._zoom_slider.setRange(0, 100)
        self._zoom_slider.setFixedWidth(140)
        self._zoom_slider.valueChanged.connect(self._on_zoom_slider)
        self._zoom_syncing = False

    @staticmethod
    def _slider_to_scale(v: int) -> float:
        from .viewport import MIN_ZOOM, MAX_ZOOM
        return MIN_ZOOM * (MAX_ZOOM / MIN_ZOOM) ** (v / 100.0)

    @staticmethod
    def _scale_to_slider(s: float) -> int:
        from .viewport import MIN_ZOOM, MAX_ZOOM
        import math as _m
        frac = _m.log(max(s, MIN_ZOOM) / MIN_ZOOM) / _m.log(MAX_ZOOM / MIN_ZOOM)
        return int(round(frac * 100))

    def _on_zoom_slider(self, v: int) -> None:
        if self._zoom_syncing:
            return
        self._view._set_zoom(self._slider_to_scale(v))

    def sync_zoom_widgets(self) -> None:
        if not hasattr(self, "_zoom_slider"):
            return
        scale = self._view.transform().m11()
        self._zoom_syncing = True
        self._zoom_slider.setValue(self._scale_to_slider(scale))
        self._zoom_syncing = False
        self._zoom_readout.setText(f"{scale * 100:.0f}%")

    def _create_edit_toolbar(self) -> None:
        self._edit_toolbar = QToolBar(tr("Annotate"), self)
        self._edit_toolbar.setObjectName("edit_toolbar")
        self._edit_toolbar.addAction(self._tool_select_action)
        self._edit_toolbar.addAction(self._tool_move_action)
        self._edit_toolbar.addAction(self._tool_rect_action)
        self._edit_toolbar.addAction(self._tool_ellipse_action)
        self._edit_toolbar.addAction(self._tool_line_action)
        self._edit_toolbar.addAction(self._tool_polygon_action)
        self._edit_toolbar.addAction(self._tool_point_action)
        self._edit_toolbar.addAction(self._tool_wand_action)
        self._edit_toolbar.addSeparator()
        self._edit_set_label = QLabel(f" {tr('Set:')} ", self)
        self._edit_set_combo = QComboBox(self)
        self._edit_set_combo.setMinimumWidth(150)
        self._edit_toolbar.addWidget(self._edit_set_label)
        self._edit_toolbar.addWidget(self._edit_set_combo)
        self._edit_toolbar.addAction(self._undo_ann_action)
        self._edit_toolbar.addAction(self._save_ann_action)
        self._create_zoom_widgets()
        self._edit_toolbar.addSeparator()
        self._edit_toolbar.addWidget(self._zoom_readout)
        self._edit_toolbar.addWidget(self._zoom_slider)
        self._edit_toolbar.setVisible(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self._edit_toolbar)
        # undo entries: ("add", id) | ("delete", obj) | ("move", id, old_geom)
        self._undo_stack: list[tuple] = []

    def _create_telemetry_label(self) -> None:
        self._tool_label = QLabel(tr("Select"))
        self._tool_label.setStyleSheet(
            "color: #cfd4da; background: #2f4a68; padding: 2px 8px;")
        self.statusBar().addPermanentWidget(self._tool_label)
        self._cursor_label = QLabel()
        self._cursor_label.setStyleSheet("color: #9aa0a8;")
        self.statusBar().addPermanentWidget(self._cursor_label)

    def _probe_pixel(self, x: float, y: float):
        source, view = self._source, self._view
        if source is None:
            return None
        try:
            level = view.slide_item._level
            ds = float(source.level_downsamples[level])
            from .viewport import TILE_SIZE
            span = TILE_SIZE * ds
            tx, ty = int(x // span), int(y // span)
            reduction = view.slide_item._reduction(level)
            key = (level, tx, ty, view.channel_mode, reduction)
            pix = view.tile_cache.get(key)
            if pix is None:
                return None
            img = pix.toImage()
            step = ds * (1 << int(reduction))
            lx = int((x - tx * span) / step)
            ly = int((y - ty * span) / step)
            if 0 <= lx < img.width() and 0 <= ly < img.height():
                return img.pixelColor(lx, ly)
        except (IndexError, AttributeError, TypeError):
            pass
        return None

    def _on_cursor_moved(self, x: float, y: float) -> None:
        source = self._source
        if source is None:
            return
        mpp = source.mpp
        pos = (f"{x * mpp:,.0f} × {y * mpp:,.0f} µm" if mpp
               else f"x {x:.0f}, y {y:.0f} px")
        px = self._probe_pixel(x, y)
        rgb = f"  ·  {px.red()}, {px.green()}, {px.blue()}" if px is not None else ""
        self._cursor_label.setText(pos + rgb)

























    # -- manual annotation editing ---------------------------------------------

    _USER_COLORS = [(80, 160, 255), (255, 120, 80), (90, 210, 130),
                    (230, 90, 160), (250, 200, 70), (150, 110, 240)]

    def _create_statusbar(self) -> None:
        status = self.statusBar()
        self._dims_label = QLabel()
        self._mpp_label = QLabel()
        self._zoom_label = QLabel()
        self._level_label = QLabel()
        self._ann_label = QLabel()
        for label in (self._dims_label, self._mpp_label, self._zoom_label,
                      self._level_label, self._ann_label):
            label.setMargin(6)
            status.addPermanentWidget(label)
        self._ann_index = -1

    # -- public API --------------------------------------------------------

    @property
    def view(self) -> SlideView:
        return self._view

    def open_dialog(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, tr("Open slide"), "", file_dialog_filter()
        )
        if path:
            self.open_path(path)

    def open_path(self, path: str | Path) -> bool:
        """Open *path*; show a message box (not a crash) on failure."""
        path = Path(path).resolve()
        if path.suffix.lower() == ".cloupe":
            return self.open_cloupe(path)
        for i, d in enumerate(self._docs):
            if d.path is not None and Path(d.path) == path and d.source is not None:
                self._tabs_center.setCurrentIndex(i)
                return True
        self._strip.begin(path.name)
        self._pump()
        try:
            if not path.is_file():
                raise FileNotFoundError(
                    tr("File not found: {path}", path=path))
            source = open_slide(path)
        except Exception as exc:
            self._strip.end()
            self._show_error(
                tr("Could not open slide"),
                f"{path}\n\n{type(exc).__name__}: {exc}",
            )
            return False

        self._save_view_state()
        doc = self._current()
        if doc.source is not None:
            doc = self._new_doc()  # open in a fresh tab, keep the old one
        self._source = source
        self._path = path
        doc.projection = False

        self._strip.set_stage("Reading slide")
        self._pump()
        gc_was_enabled = gc.isenabled()
        if gc_was_enabled:
            gc.disable()
        try:
            self._view.set_source(source)
            self._strip.set_stage("Loading annotations")
            self._pump()
            self._load_sidecar_annotations(path)
            self._pump()
            self._restore_view_state(path)
            if hasattr(self._view._annotations, "finalize_open"):
                self._view._annotations.finalize_open()
        finally:
            if gc_was_enabled:
                gc.enable()
        self._update_channel_selector()
        self._update_status()
        self._minimap.set_source(source)
        if self._minimap_action.isChecked():
            self._minimap.show()
            self._minimap.update_geometry()
        if self._source.mpp:
            self._scalebar.refresh(self._source.mpp)
            self._scalebar.move(12, self._view.viewport().height()
                                - self._scalebar.height() - 12)
        self._strip.set_stage("Decoding tiles")
        self._edit_toolbar.setVisible(True)
        self._remember_recent(path)
        self._undo_stack = []
        self._undo_ann_action.setEnabled(False)
        idx = self._tabs_center.currentIndex()
        self._tabs_center.setTabText(idx, path.name)
        self._tabs_center.setTabToolTip(idx, str(path))
        self._update_tab_visibility()
        self.statusBar().showMessage(str(path), 10000)
        self._refresh_window_title()
        return True

    def open_cloupe_dialog(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self, tr("Open cloupe projection"), "",
            f"{tr('Loupe files')} (*.cloupe);;{tr('All files')} (*)"
        )
        if path:
            self.open_cloupe(path)

    def open_cloupe(self, path: str | Path) -> bool:
        """Open a .cloupe file as a projection scene: cells as point objects
        at the chosen projection's coordinates, every cell track as a set
        tree (multi-resolution clusterings included)."""
        path = Path(path).resolve()
        self._strip.begin(path.name)
        self._pump()
        try:
            data = read_cloupe(path)
            store, (bx0, by0, bx1, by1) = store_from_cloupe(data)
        except Exception as exc:
            self._strip.end()
            self._show_error(
                tr("Could not open cloupe"),
                f"{path}\n\n{type(exc).__name__}: {exc}",
            )
            return False

        self._save_view_state()
        doc = self._current()
        if doc.source is not None:
            doc = self._new_doc()
        self._source = BlankSource(bx1 - bx0, by1 - by0)
        self._path = path
        doc.projection = True

        self._view.set_source(self._source)
        self._strip.set_stage("Loading annotations")
        self._pump()
        self._view.set_annotations(store)
        self._update_legend()
        try:
            store.save_sidecar_for(path)  # near-instant reload next time
        except OSError:
            pass
        self._update_channel_selector()
        self._update_status()
        self._minimap.set_source(self._source)
        if self._minimap_action.isChecked():
            self._minimap.show()
            self._minimap.update_geometry()
        self._view.zoom_to_fit()  # first fit ran before the window laid out
        self._restore_view_state(path)
        if hasattr(self._view._annotations, "finalize_open"):
            self._view._annotations.finalize_open()
        self._strip.set_stage("Decoding tiles")
        self._edit_toolbar.setVisible(True)
        self._remember_recent(path)
        self._undo_stack = []
        self._undo_ann_action.setEnabled(False)
        n = self._view.annotation_count
        tracks = len(store.sets)
        idx = self._tabs_center.currentIndex()
        self._tabs_center.setTabText(idx, tr("{name} (proj)", name=path.name))
        self._tabs_center.setTabToolTip(idx, str(path))
        self._update_tab_visibility()
        self.statusBar().showMessage(
            tr("{name} — {cells} cells, {sets} sets",
               name=path.name, cells=n, sets=tracks), 10000)
        self._refresh_window_title()
        return True

    def _load_sidecar_annotations(self, path: Path) -> None:
        """Load <slide>.annotations.json when present (never fatal)."""
        self._ann_index = -1
        try:
            store = AnnotationStore.load_sidecar_for(path, pump=self._pump)
        except Exception as exc:  # corrupt sidecar must not break opening
            self.statusBar().showMessage(
                tr("Annotation sidecar ignored: {error}", error=exc), 8000)
            return
        if store is not None:
            self._view.set_annotations(store)
            self._update_legend()

    def close_slide(self) -> None:
        idx = self._tabs_center.currentIndex()
        doc = self._docs[idx]
        if doc.source is None:
            if len(self._docs) > 1:
                self._remove_doc(idx)
            return
        self._save_view_state()
        self._strip.end()
        self._view.set_edit_mode("off")
        self._set_split(False)
        self._split_action.setChecked(False)
        self._undo_stack = []
        self._undo_ann_action.setEnabled(False)
        self._save_ann_action.setEnabled(False)
        self._remove_doc(idx)
        self.statusBar().clearMessage()

    def status_summary(self) -> str:
        """All status-bar text concatenated (used by the smoke test)."""
        parts = [self.statusBar().currentMessage()]
        for label in (
            self._dims_label,
            self._mpp_label,
            self._zoom_label,
            self._level_label,
            self._ann_label,
        ):
            parts.append(label.text())
        return " | ".join(p for p in parts if p)

    # -- internals ---------------------------------------------------------

    def _show_error(self, title: str, message: str) -> None:
        QMessageBox.critical(self, f"SlideViewer — {title}", message)

    def _update_channel_selector(self) -> None:
        combo = self._channel_combo
        combo.blockSignals(True)
        combo.clear()
        source = self._source
        show = source is not None and source.channel_count > 3
        if show and source is not None:
            combo.addItem(tr("Composite (first 3 channels)"), -1)
            for i, name in enumerate(source.channel_names):
                combo.addItem(name, i)
        combo.blockSignals(False)
        self._channel_combo.setVisible(show)
        self._channel_toolbar.setVisible(show)
        if show:
            # Each tab keeps its own channel.  The old code forced composite
            # on every tab switch and the combo never reflected the view.
            mode = self._view.channel_mode
            idx = combo.findData(mode)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        self._update_colorby_selector()
        self._channel_toolbar.setVisible(show or self._colorby_combo.count() > 0)

    def _on_ready_changed(self, ready: bool) -> None:
        if ready:
            self._strip.end()
            self._reposition_info_card()  # settle the card after zoom-gate frames
            if self._source is not None and self._source.mpp:
                self._scalebar.refresh(self._source.mpp)
            self.statusBar().clearMessage()
        else:
            self.statusBar().showMessage(tr("Loading slide…"))

    def _on_channel_selected(self, index: int) -> None:
        mode = self._channel_combo.itemData(index)
        if mode is not None:
            self._view.set_channel_mode(int(mode))

    def _on_colorby_selected(self, index: int) -> None:
        name = self._colorby_combo.itemData(index)
        self._view.set_annotation_color_key(name)

    def _update_colorby_selector(self) -> None:
        combo = self._colorby_combo
        combo.blockSignals(True)
        combo.clear()
        tracks = self._view.annotation_color_tracks()
        current = self._view.annotation_color_key()
        for i, t in enumerate(tracks):
            combo.addItem(t, t)
            if t == current:
                combo.setCurrentIndex(i)
        combo.blockSignals(False)
        show = len(tracks) > 0
        self._colorby_label.setVisible(show)
        self._colorby_combo.setVisible(show)

    def _jump_annotation(self, step: int) -> None:
        pts = self._view.annotation_points()
        if not pts:
            self.statusBar().showMessage(tr("No annotations"), 3000)
            return
        self._ann_index = (self._ann_index + step) % len(pts)
        self._view.center_on_annotation(self._ann_index)
        self.statusBar().showMessage(
            tr("annotation {index}/{total}",
               index=self._ann_index + 1, total=len(pts)), 3000)

    # -- split panes / synchronization ---------------------------------------

    def _set_linked(self, on: bool) -> None:
        self._linked = on
        if on:
            self._sync_views(self._view)

    def _set_split(self, on: bool) -> None:
        if on and self._view2 is None:
            if self._source is None:
                self._split_action.blockSignals(True)
                self._split_action.setChecked(False)
                self._split_action.blockSignals(False)
                self.statusBar().showMessage(tr("Open a slide first"), 4000)
                return
            self._view2 = SlideView(self)
            self._view2.set_overview_mode(self.overview_mode())
            self._splitter.addWidget(self._view2)
            w = max(self._splitter.width() // 2, 200)
            self._splitter.setSizes([w, w])
            self._view2.viewChanged.connect(lambda: self._sync_views(self._view2))
            self._open_pane2_action.setEnabled(True)
            self._fill_pane2(self._path)
            self._sync_views(self._view)
        elif not on and self._view2 is not None:
            pane = self._view2
            pane.close_source()  # stop the tile pool before closing its source
            if self._source2 is not None:
                self._source2.close()
            self._source2 = None
            self._path2 = None
            pane.hide()
            pane.setParent(None)
            pane.deleteLater()
            self._view2 = None
            self._open_pane2_action.setEnabled(False)

    def _fill_pane2(self, path: Path | None) -> None:
        """Open *path* in the second pane: its own source handle, same store."""
        if self._view2 is None or path is None:
            return
        try:
            if isinstance(self._source, BlankSource):
                src2: SlideSource = BlankSource(*self._source.dimensions)
            else:
                src2 = open_slide(path)
        except Exception as exc:
            self.statusBar().showMessage(
                tr("Second pane: {error}", error=exc), 8000)
            return
        self._source2 = src2
        self._path2 = path
        self._view2.set_source(src2)
        store = self._view.annotation_store
        if store is not None:
            self._view2.set_annotations(store)
        self._view2.zoom_to_fit()

    def _open_dialog_pane2(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Open slide in second pane"), "", file_dialog_filter())
        if path and self._view2 is not None:
            self._open_pane2_path(Path(path))

    def _open_pane2_path(self, path: Path) -> None:
        """Slide + its own sidecar in pane 2 — the ground-truth vs prediction
        comparison workflow runs on one screen."""
        try:
            src2 = open_slide(path)
        except Exception as exc:
            self._show_error(tr("Could not open slide"),
                             f"{path}\n\n{type(exc).__name__}: {exc}")
            return
        old_source = self._source2
        self._source2 = src2
        self._path2 = path
        self._view2.set_source(src2)  # stops the old loader first
        if old_source is not None:
            try:
                old_source.close()
            except (OSError, RuntimeError):
                pass
        try:
            store = AnnotationStore.load_sidecar_for(path)
        except Exception:
            store = None
        if store is not None:
            self._view2.set_annotations(store)
        self._view2.zoom_to_fit()
        self._sync_views(self._view)

    def _sync_views(self, src) -> None:
        """Mirror center (as scene fraction) and scale into the other pane.

        Fraction-based centering keeps the panes aligned even when they show
        slides of different sizes.
        """
        if self._syncing or not self._linked or self._view2 is None:
            return
        dst = self._view2 if src is self._view else self._view
        if src.slide_source is None or dst.slide_source is None:
            return
        self._syncing = True
        try:
            s = src.transform().m11()
            c = src.mapToScene(src.viewport().rect().center())
            srect = src.sceneRect()
            fx = (c.x() - srect.left()) / max(srect.width(), 1e-9)
            fy = (c.y() - srect.top()) / max(srect.height(), 1e-9)
            cur = dst.transform().m11()
            if abs(cur - s) > 1e-9:
                dst.scale(s / cur, s / cur)
            drect = dst.sceneRect()
            dst.centerOn(drect.left() + fx * drect.width(),
                         drect.top() + fy * drect.height())
        finally:
            self._syncing = False

    # -- minimap ---------------------------------------------------------------

    def _toggle_minimap(self, on: bool) -> None:
        if on and self._source is not None:
            self._minimap.set_source(self._source)
            self._minimap.show()
            self._minimap.update_geometry()
            self._minimap.update()
        else:
            self._minimap.hide()

    def _show_palette(self) -> None:
        if self._palette is None:
            self._palette = CommandPalette(self)
        self._palette.show()  # showEvent rebuilds and positions

    def _on_view_changed(self) -> None:
        if self._minimap.isVisible():
            self._minimap.update_geometry()
            self._minimap.update()
        self._strip.update_geometry()
        if self._scalebar.isVisible():
            if self._source is not None:
                self._scalebar.refresh(self._source.mpp)
            vp = self._view.viewport()
            self._scalebar.move(12, vp.height() - self._scalebar.height() - 12)

    # -- opening stages / view state ------------------------------------------

    @staticmethod
    def _pump() -> None:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def _save_view_state(self) -> None:
        """Remember where the user was on this slide (restored on reopen)."""
        source, path = self._source, self._path
        if source is None or path is None:
            return
        view = self._view
        c = view.mapToScene(view.viewport().rect().center())
        srect = view.sceneRect()
        st = QSettings()
        st.beginGroup("viewstate")
        st.beginGroup(str(path))
        if srect.width() > 0 and srect.height() > 0:
            st.setValue("fx", float((c.x() - srect.left()) / srect.width()))
            st.setValue("fy", float((c.y() - srect.top()) / srect.height()))
        st.setValue("scale", float(view.transform().m11()))
        st.setValue("color", view.annotation_color_key() or "")
        st.setValue("ann", bool(self._annotations_action.isChecked()))
        st.endGroup()
        st.endGroup()

    def _restore_view_state(self, path: Path) -> None:
        st = QSettings()
        st.beginGroup("viewstate")
        st.beginGroup(str(path))
        fx = st.value("fx", type=float)
        fy = st.value("fy", type=float)
        scale = st.value("scale", type=float)
        color = st.value("color", "") or ""
        # no saved state: a new slide follows the toggle as the user left it
        ann = st.value("ann", self._annotations_action.isChecked(), type=bool)
        st.endGroup()
        st.endGroup()
        view = self._view
        if scale:
            from .viewport import MIN_ZOOM, MAX_ZOOM
            scale = min(max(scale, MIN_ZOOM), MAX_ZOOM)
            cur = view.transform().m11()
            if abs(cur - scale) > 1e-9:
                view.scale(scale / cur, scale / cur)
            # a restored zoom must not be re-fit at the first real resize
            view.keep_current_view()
        srect = view.sceneRect()
        if fx is not None and fy is not None and srect.width() > 0:
            view.centerOn(srect.left() + fx * srect.width(),
                          srect.top() + fy * srect.height())
        view._schedule_load()
        if color and color in view.annotation_color_tracks():
            view.set_annotation_color_key(color)
        self._annotations_action.blockSignals(True)
        self._annotations_action.setChecked(ann)
        self._annotations_action.blockSignals(False)
        view.set_annotations_visible(ann)

    def _update_status(self) -> None:
        source = self._source
        if source is None:
            self._dims_label.setText(tr("No slide"))
            self._mpp_label.setText(tr("mpp n/a"))
            self._zoom_label.setText("—")
            self._level_label.setText("—")
            self._ann_label.setText("")
            return

        w, h = source.dimensions
        self._dims_label.setText(
            tr("{w}×{h} px (level 0)", w=w, h=h))
        if source.mpp is not None:
            obj_mag = 10.0 / source.mpp  # 0.5 µm/px ≈ 20x convention
            self._mpp_label.setText(
                tr("{mpp} µm/px (≈{mag}×)",
                   mpp=f"{source.mpp:.4g}", mag=f"{obj_mag:.0f}"))
        else:
            self._mpp_label.setText(tr("mpp n/a"))
        self._zoom_label.setText(
            tr("zoom {percent}%", percent=f"{self._view.zoom_percent():.0f}"))
        self._level_label.setText(
            tr("level {current}/{total} · {stats}",
               current=self._view.current_level + 1,
               total=source.level_count,
               stats=self._view.render_stats()))
        n = self._view.annotation_count
        self._ann_label.setText(
            tr("annotations: {n}", n=n) if n else "")

    # -- drag & drop -------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls()
        if any(url.isLocalFile() and
               (is_supported(url.toLocalFile()) or url.toLocalFile().lower().endswith(".cloupe"))
               for url in urls):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            local = url.toLocalFile()
            if local.lower().endswith(".cloupe"):
                self.open_cloupe(local)
                event.acceptProposedAction()
                return
            if is_supported(local):
                self.open_path(local)
                event.acceptProposedAction()
                return
        event.ignore()

    # -- window lifecycle --------------------------------------------------

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._minimap.isVisible():
            self._minimap.update_geometry()
        self._strip.update_geometry()
        if self._scalebar.isVisible():
            vp = self._view.viewport()
            self._scalebar.move(12, vp.height() - self._scalebar.height() - 12)

    def closeEvent(self, event) -> None:
        # Shut down every document explicitly: the old implementation closed
        # only the active tab, leaving other tile pools, sources and overlay
        # workers to be destroyed by Qt during interpreter teardown (where a
        # QThreadPool destructor can block until its runnables finish).
        self._save_view_state()
        if self._view2 is not None:
            self._set_split(False)
        for doc in list(self._docs):
            try:
                doc.view.close_source()
            except (RuntimeError, SystemError):
                pass
            if doc.source is not None:
                try:
                    doc.source.close()
                except (OSError, RuntimeError):
                    pass
        self._extensions.shutdown()
        super().closeEvent(event)
