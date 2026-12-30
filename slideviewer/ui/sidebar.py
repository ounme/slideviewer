"""Sidebar, activity bar, project tab, extensions page and Output panel."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from ..chrome import LoadingStrip, ScaleBar
from ..i18n import tr
from ..minimap import MiniMap
from ..toolicons import activity_icon



class SidebarMixin:
    """Sidebar/activity-bar/Output panel construction."""

    def _create_legend_dock(self) -> None:
        self._legend_dock = QDockWidget(tr("Annotation sets"), self)
        self._legend_dock.setObjectName("legend_dock")
        self._legend_body = QWidget()
        self._legend_layout = QVBoxLayout(self._legend_body)
        self._legend_layout.setContentsMargins(8, 8, 8, 8)
        self._legend_layout.setSpacing(4)
        self._legend_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._legend_body)
        self._legend_dock.setWidget(scroll)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self._legend_dock)
        self._legend_dock.hide()
        self._create_chrome()
        self._create_info_card()
        self._create_telemetry_label()
        self._create_project_tab()

    def _create_chrome(self) -> None:
        vp = self._view.viewport()
        self._minimap = MiniMap(self._view, vp)
        self._minimap.hide()
        self._strip = LoadingStrip(self._view, vp)
        self._scalebar = ScaleBar(self._view, vp)

    def _create_output_panel(self) -> None:
        """Bottom panel: the Output log (loader/extension messages)."""

        self._output = QPlainTextEdit()
        self._output.setReadOnly(True)
        self._output.setMaximumBlockCount(5000)
        self._output.setStyleSheet(
            "QPlainTextEdit { background: #1e1f23; color: #b7bcc4;"
            " border: none; font-family: Consolas, monospace;"
            " font-size: 11px; }")
        self._panel_dock = QDockWidget(tr("Panel"), self)
        self._panel_dock.setObjectName("panel_dock")
        self._panel_tabs = QTabWidget()
        self._panel_tabs.addTab(self._output, tr("Output"))
        self._panel_dock.setWidget(self._panel_tabs)
        self._panel_dock.setVisible(False)
        self._panel_dock.setFeatures(
            QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea,
                           self._panel_dock)
        self._panel_action = self._new_action("&Output panel")
        self._panel_action.setShortcut(QKeySequence("Ctrl+`"))
        self._panel_action.setCheckable(True)
        self._panel_action.toggled.connect(self._panel_dock.setVisible)
        self._panel_dock.visibilityChanged.connect(
            self._panel_action.setChecked)
        self._view_menu.addAction(self._panel_action)
        self.log(tr("SlideViewer ready"))

    def log(self, message: str) -> None:
        from PySide6.QtCore import QTime

        if getattr(self, "_output", None) is not None:
            self._output.appendPlainText(
                f"[{QTime.currentTime().toString('HH:mm:ss')}] {message}")

    def _create_project_tab(self) -> None:
        """Project tab: recent slides, double-click to reopen."""
        self._tabs = QTabWidget()
        self._tabs.addTab(self._legend_dock.widget(), tr("Sets"))
        self._project_list = QListWidget()
        self._project_list.itemDoubleClicked.connect(self._open_recent_item)
        self._create_extensions_tab()
        self._build_activity_sidebar()
        self._refresh_recent()
        self._legend_dock.show()

    def _refresh_recent(self) -> None:
        st = QSettings()
        st.beginGroup("recent")
        files = st.value("slides", []) or []
        self._project_list.blockSignals(True)
        self._project_list.clear()
        from PySide6.QtCore import QFileInfo
        for f in reversed([str(v) for v in files][-15:]):
            item = QListWidgetItem(QFileInfo(f).fileName())
            item.setData(Qt.ItemDataRole.UserRole, f)
            item.setToolTip(f)
            self._project_list.addItem(item)
        self._project_list.blockSignals(False)

    def _open_recent_item(self, item) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self.open_path(path)

    def _remember_recent(self, path: Path) -> None:
        st = QSettings()
        st.beginGroup("recent")
        files = [str(v) for v in (st.value("slides", []) or [])]
        sp = str(path)
        files = [f for f in files if f != sp]
        files.append(sp)
        st.setValue("slides", files[-15:])
        self._refresh_recent()

    def _build_activity_sidebar(self) -> None:
        """VS Code layout: narrow activity bar switches sidebar views."""

        from ..toolicons import activity_icon

        self._activity_pages = QStackedWidget()
        # capture BOTH pages before reparenting: removing the first tab
        # shifts indices, so widget(1) afterwards would be None
        sets_widget = self._tabs.widget(0)
        ext_widget = self._tabs.widget(1)
        self._activity_pages.addWidget(self._project_list)
        if sets_widget is not None:
            self._activity_pages.addWidget(sets_widget)
        if ext_widget is not None:
            self._activity_pages.addWidget(ext_widget)

        self._activity = QToolBar(tr("Activity"), self)
        self._activity.setObjectName("activity_bar")
        self._activity.setOrientation(Qt.Orientation.Vertical)
        self._activity.setMovable(False)
        self._activity.setIconSize(QSize(24, 24))
        self._activity.setStyleSheet(
            "QToolButton { border: none; padding: 8px; }"
            "QToolButton:checked { background: #35363c; border-left: 2px solid #4aa0f0; }")
        self._activity_group = QActionGroup(self)
        self._activity_group.setExclusive(True)
        self._activity_kinds = ("slides", "annotations", "extensions")
        self._activity_actions: list[QAction] = []
        labels = ("Slides", "Annotations", "Extensions")
        for i, (kind, tip) in enumerate(zip(self._activity_kinds, labels)):
            act = self._new_action(tip)
            act.setCheckable(True)
            act.setChecked(i == 0)
            act.setIcon(activity_icon(kind, i == 0))
            act.setToolTip(tr(tip))
            act.toggled.connect(
                lambda on, idx=i: self._on_activity(idx, on))
            self._activity_group.addAction(act)
            self._activity.addAction(act)
            self._activity_actions.append(act)
        self._dock_wrap = QSplitter(Qt.Orientation.Horizontal)
        self._dock_wrap.addWidget(self._activity)
        self._dock_wrap.addWidget(self._activity_pages)
        self._dock_wrap.setCollapsible(0, False)
        self._dock_wrap.setCollapsible(1, False)
        self._dock_wrap.setSizes([46, 250])
        self._legend_dock.setWidget(self._dock_wrap)
        self._legend_dock.setWindowTitle("")

    def _on_activity(self, index: int, on: bool) -> None:

        if not on:
            return
        self._activity_pages.setCurrentIndex(index)
        for i, act in enumerate(self._activity.actions()):
            kind = self._activity_kinds[i] if i < len(self._activity_kinds) else "extensions"
            act.setIcon(activity_icon(kind, i == index))

    def _retranslate_sidebar(self) -> None:
        self._panel_dock.setWindowTitle(tr("Panel"))
        self._panel_tabs.setTabText(0, tr("Output"))
        self._activity.setWindowTitle(tr("Activity"))
        for act in getattr(self, "_activity_actions", []):
            key = act.property("i18n_text")
            if isinstance(key, str) and key:
                act.setToolTip(tr(key))
        if self._tabs.count() > 0:
            self._tabs.setTabText(0, tr("Sets"))
        if self._tabs.count() > 1:
            self._tabs.setTabText(1, tr("Extensions"))

    def add_extension_tab(self, key: str, title: str, widget) -> None:
        """Attach a contributed panel below the extension cards."""
        self._extension_tabs[key] = widget
        self._ext_tabs.addTab(widget, title)
        self._ext_tabs.setVisible(True)
        self._ext_tabs.setCurrentWidget(widget)

    def set_extension_tab_title(self, key: str, title: str) -> None:
        widget = self._extension_tabs.get(key)
        if widget is None:
            return
        idx = self._ext_tabs.indexOf(widget)
        if idx >= 0:
            self._ext_tabs.setTabText(idx, title)

    def remove_extension_tab(self, key: str) -> None:
        widget = self._extension_tabs.pop(key, None)
        if widget is None:
            return
        index = self._ext_tabs.indexOf(widget)
        if index >= 0:
            self._ext_tabs.removeTab(index)
        widget.deleteLater()
        self._ext_tabs.setVisible(self._ext_tabs.count() > 0)

    def _create_extensions_tab(self) -> None:
        """VS Code style: every installed extension with an enable switch,
        plus the panels contributed by active extensions."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)

        body = QWidget()
        self._ext_layout = QVBoxLayout(body)
        self._ext_layout.setContentsMargins(6, 6, 6, 6)
        self._ext_layout.setSpacing(6)
        self._ext_layout.addStretch(1)
        wrap = QScrollArea()
        wrap.setWidgetResizable(True)
        wrap.setWidget(body)

        #: Panels contributed through ExtensionAPI.add_sidebar_tab().  They
        #: live below the extension list; hidden while there are none.
        self._ext_tabs = QTabWidget()
        self._ext_tabs.setVisible(False)

        outer.addWidget(wrap, 1)
        outer.addWidget(self._ext_tabs, 2)
        self._tabs.addTab(page, tr("Extensions"))
        self._extensions.changed.connect(self._refresh_extensions_tab)
        self._refresh_extensions_tab()

    def _refresh_extensions_tab(self) -> None:
        while self._ext_layout.count() > 1:
            item = self._ext_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        for ext in self._extensions.extensions():
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(2, 2, 2, 2)
            text = QLabel(f"<b>{tr(ext.name)}</b> <span style='color:#888'>"
                          f"v{ext.version}</span><br>"
                          f"<span style='color:#9aa0a8'>{tr(ext.description)}</span>")
            text.setWordWrap(True)
            h.addWidget(text, 1)
            on = self._extensions.is_enabled(ext.id)
            btn = QPushButton(tr("Disable") if on else tr("Enable"))
            btn.setCheckable(True)
            btn.setChecked(on)
            btn.setFixedWidth(70)
            btn.toggled.connect(
                lambda checked, eid=ext.id: self._extensions.set_enabled(eid, checked))
            h.addWidget(btn, 0, Qt.AlignmentFlag.AlignTop)
            self._ext_layout.insertWidget(self._ext_layout.count() - 1, row)
