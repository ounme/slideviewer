"""Command palette (Ctrl+K): fuzzy access to every command and color track.

The palette is built from the window's own QAction tree plus dynamic items
(color-by tracks), so it can never drift out of sync with the menus.  Filter
ranks prefix matches over substring matches; arrows navigate, Enter runs,
Esc dismisses.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

from .i18n import tr

MAX_VISIBLE = 12


class Command:
    __slots__ = ("title", "shortcut", "run")

    def __init__(self, title: str, shortcut: str, run) -> None:
        self.title = title
        self.shortcut = shortcut
        self.run = run


class CommandPalette(QDialog):
    """Modal-less overlay listing the window's commands, filter-as-you-type."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self.setObjectName("commandPalette")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setModal(True)
        self.setStyleSheet(
            "#commandPalette { background: #26272bee; border: 1px solid #3a3b40; "
            "border-radius: 6px; }"
        )
        self._window = window
        self._commands: list[Command] = []
        self._input = QLineEdit(self)
        self._input.setPlaceholderText(tr("Type a command…"))
        self._input.setClearButtonEnabled(True)
        self._list = QListWidget(self)
        self._list.setFrameShape(QFrame.Shape.NoFrame)
        self._list.setMaximumHeight(MAX_VISIBLE * 26 + 6)
        self._list.setStyleSheet(
            "QListWidget { background: transparent; outline: none; }"
            "QListWidget::item { padding: 4px 10px; border-radius: 3px; }"
            "QListWidget::item:selected { background: #40414a; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        lay.addWidget(self._input)
        lay.addWidget(self._list)
        self.setMinimumWidth(480)
        self._input.textChanged.connect(self._refilter)
        self._input.returnPressed.connect(self._run_current)

    # -- building ------------------------------------------------------------

    def rebuild(self) -> None:
        """Collect commands from the window's menus + dynamic tracks."""
        win = self._window
        cmds: list[Command] = []

        def walk(menu) -> None:
            for act in menu.actions():
                if act.menu() is not None:
                    walk(act.menu())
                    continue
                if not act.isEnabled() or not act.text():
                    continue
                title = act.text().replace("&", "")
                sc = act.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
                cmds.append(Command(title, sc, act.trigger))

        mb = getattr(win, "_menubar", None) or win.menuBar()
        for act in mb.actions():
            if act.menu() is not None:
                walk(act.menu())

        # dynamic: color-by tracks (faster than the toolbar combo for many sets)
        view = getattr(win, "view", None)
        if view is not None:
            for track in view.annotation_color_tracks():
                cmds.append(Command(
                    tr("Color by: {track}", track=track), "",
                    lambda t=track: view.set_annotation_color_key(t)))

        seen: set[str] = set()
        self._commands = []
        for c in cmds:
            key = c.title.lower()
            if key in seen:
                continue
            seen.add(key)
            self._commands.append(c)
        self._commands.sort(key=lambda c: c.title.lower())

    # -- filtering / running ---------------------------------------------------

    def _matches(self, query: str) -> list[tuple[int, Command]]:
        q = query.strip().lower()
        scored = []
        for c in self._commands:
            title = c.title.lower()
            if not q:
                scored.append((1, c))
            elif title.startswith(q):
                scored.append((0, c))
            elif q in title:
                scored.append((2, c))
        scored.sort(key=lambda t: (t[0], t[1].title.lower()))
        return scored[:60]

    def _refilter(self) -> None:
        self._list.clear()
        for _, c in self._matches(self._input.text()):
            label = c.title if not c.shortcut else f"{c.title}    {c.shortcut}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, c)
            self._list.addItem(item)
        if self._list.count():
            self._list.setCurrentRow(0)
        self._list.setVisible(self._list.count() > 0)
        self.adjustSize()

    def _run_current(self) -> None:
        item = self._list.currentItem()
        if item is None and self._list.count():
            item = self._list.item(0)
        if item is None:
            self.reject()
            return
        cmd: Command = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
        QTimer.singleShot(0, cmd.run)

    # -- events ------------------------------------------------------------------

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.reject()
            return
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_PageDown,
                   Qt.Key.Key_PageUp):
            self._list.keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def retranslate(self) -> None:
        self._input.setPlaceholderText(tr("Type a command…"))
        if self.isVisible():
            self.rebuild()

    def showEvent(self, event) -> None:  # noqa: N802
        self.retranslate()
        self.rebuild()
        self._input.clear()
        self._refilter()
        # center horizontally near the top, like editor palettes
        parent = self.parentWidget()
        if parent is not None:
            x = max(0, (parent.width() - self.width()) // 2)
            self.move(parent.mapToGlobal(QPoint(x, max(40, parent.height() // 6))))
        self._input.setFocus(Qt.FocusReason.PopupFocusReason)
        super().showEvent(event)
