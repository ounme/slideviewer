"""Extension framework, VS Code style.

Extensions are self-contained modules with an activate/deactivate lifecycle.
The manager keeps an enable/disable switch per extension (persisted in
QSettings) and hands each activated extension an :class:`ExtensionAPI`
object to contribute UI and overlays — no server, no marketplace yet:
built-ins ship inside the package and are toggled from the Extensions tab.

A built-in extension lives in ``slideviewer/extensions/`` and subclasses
:class:`Extension`; the manager discovers :data:`BUILTINS`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from PySide6.QtCore import QObject, QSettings, Signal

from ..i18n import tr


class Extension(ABC):
    """Base class of an extension."""

    id: str = ""
    name: str = ""
    version: str = "0.1"
    description: str = ""

    def __init__(self) -> None:
        self.api: ExtensionAPI | None = None

    @abstractmethod
    def activate(self, api: "ExtensionAPI") -> None:
        ...

    @abstractmethod
    def deactivate(self) -> None:
        ...


class ExtensionAPI:
    """What an extension is allowed to touch.

    Deliberately small and stable: sidebar tabs, scene overlay items,
    status messages, a draw-target hook (which set freshly drawn objects
    join), and slide-changed notifications.
    """

    def __init__(self, window) -> None:
        self._window = window

    # -- read-only context -------------------------------------------------
    @property
    def window(self):
        return self._window

    @property
    def view(self):
        return self._window.view

    @property
    def source(self):
        return self._window.view.slide_source

    @property
    def store(self):
        return self._window.view.annotation_store

    # -- contributions -------------------------------------------------------
    def add_sidebar_tab(self, key: str, title: str, widget) -> None:
        # Idempotent: a failed re-activation used to leave two tabs with the
        # same key and leak the first widget.
        self._window.remove_extension_tab(key)
        self._window.add_extension_tab(key, title, widget)

    def set_sidebar_tab_title(self, key: str, title: str) -> None:
        self._window.set_extension_tab_title(key, title)

    def remove_sidebar_tab(self, key: str) -> None:
        self._window.remove_extension_tab(key)

    def add_overlay_item(self, item) -> None:
        item.setZValue(5.0)  # above the slide, below annotations
        self._window.view._scene.addItem(item)

    def remove_overlay_item(self, item) -> None:
        self._window.view._scene.removeItem(item)

    def status(self, message: str, timeout_ms: int = 5000) -> None:
        self._window.statusBar().showMessage(message, timeout_ms)

    def log(self, message: str) -> None:
        self._window.log(message)

    def set_draw_target(self, provider: Callable[[], str | None] | None) -> None:
        """While set, freshly drawn annotations join the returned set."""
        self._window._draw_target_provider = provider

    def on_slide_changed(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a slide/tab-change hook; returns an unsubscribe callable."""
        hooks = self._window._slide_changed_hooks
        hooks.append(callback)

        def unsubscribe() -> None:
            try:
                hooks.remove(callback)
            except ValueError:
                pass

        return unsubscribe


class ExtensionManager(QObject):
    """Discovers built-ins, owns enable/disable state, drives lifecycles."""

    changed = Signal()

    SETTINGS_GROUP = "extensions"

    def __init__(self, window, builtins: list[type[Extension]]) -> None:
        super().__init__(window)
        self._window = window
        self._api = ExtensionAPI(window)
        self._exts: dict[str, Extension] = {}
        for cls in builtins:
            ext = cls()
            if ext.id:
                self._exts[ext.id] = ext

    # -- state ---------------------------------------------------------------
    def extensions(self) -> list[Extension]:
        return list(self._exts.values())

    def is_enabled(self, ext_id: str) -> bool:
        st = QSettings()
        st.beginGroup(self.SETTINGS_GROUP)
        return bool(st.value(f"{ext_id}/enabled", False, type=bool))

    def set_enabled(self, ext_id: str, on: bool) -> None:
        ext = self._exts.get(ext_id)
        if ext is None:
            return
        st = QSettings()
        st.beginGroup(self.SETTINGS_GROUP)
        st.setValue(f"{ext_id}/enabled", bool(on))
        try:
            if on and ext.api is None:
                ext.activate(self._api)
                ext.api = self._api
            elif not on and ext.api is not None:
                ext.deactivate()
                ext.api = None
        except Exception as exc:  # a broken extension must not break the app
            # Undo partial activation (tab added, hooks registered) instead
            # of leaving a half-active extension that can never be disabled.
            try:
                ext.deactivate()
            except Exception:
                pass
            ext.api = None
            st.setValue(f"{ext_id}/enabled", False)
            self._window.statusBar().showMessage(
                tr("Extension {name} failed: {error}",
                   name=tr(ext.name), error=exc), 10000)
        self.changed.emit()

    def retranslate(self) -> None:
        for ext in self._exts.values():
            if ext.api is not None and hasattr(ext, "retranslate"):
                try:
                    ext.retranslate()
                except RuntimeError:
                    pass

    def activate_enabled(self) -> None:
        for ext in self._exts.values():
            if self.is_enabled(ext.id):
                self.set_enabled(ext.id, True)

    def shutdown(self) -> None:
        """Deactivate active extensions without changing their saved state."""
        for ext in self._exts.values():
            if ext.api is None:
                continue
            try:
                ext.deactivate()
            except Exception:
                pass
            ext.api = None


from .feature_plot import FeaturePlotExtension  # noqa: E402
from .pixel_classifier import PixelClassifierExtension  # noqa: E402

BUILTINS: list[type[Extension]] = [PixelClassifierExtension, FeaturePlotExtension]
