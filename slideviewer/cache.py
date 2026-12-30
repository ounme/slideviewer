"""GUI-thread LRU cache of decoded tiles (QPixmap), with a byte budget.

:class:`TileCache` is deliberately only touched from the GUI thread; workers
only handle numpy arrays (see :mod:`slideviewer.loader` and the thread-shared
:class:`DecodedTileCache` below).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Hashable

import numpy as np
from PySide6.QtGui import QPixmap

#: Total decoded-tile memory budget. One constant, in one place.
DEFAULT_CACHE_BUDGET_BYTES = 512 * 1024 * 1024


class TileCache:
    """Least-recently-used cache of :class:`QPixmap` tiles keyed by tile key."""

    def __init__(self, budget_bytes: int = DEFAULT_CACHE_BUDGET_BYTES) -> None:
        self._budget = int(budget_bytes)
        self._items: "OrderedDict[Hashable, tuple[QPixmap, int]]" = OrderedDict()
        self._bytes = 0

    @property
    def budget(self) -> int:
        return self._budget

    def set_budget(self, budget_bytes: int) -> None:
        """Resize the budget and evict down to it (profile application)."""
        self._budget = int(budget_bytes)
        self._evict()

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._items)

    def keys(self):
        return self._items.keys()

    def get(self, key: Hashable) -> QPixmap | None:
        """Fetch a tile and mark it as recently used (``None`` if absent)."""
        entry = self._items.get(key)
        if entry is None:
            return None
        self._items.move_to_end(key)
        return entry[0]

    def peek(self, key: Hashable) -> QPixmap | None:
        """Fetch without affecting recency (used for placeholder probing)."""
        entry = self._items.get(key)
        return entry[0] if entry is not None else None

    def put(self, key: Hashable, pixmap: QPixmap) -> None:
        old = self._items.pop(key, None)
        if old is not None:
            self._bytes -= old[1]
        nbytes = int(pixmap.width()) * int(pixmap.height()) * 4
        self._items[key] = (pixmap, nbytes)
        self._bytes += nbytes
        self._evict()

    def _evict(self) -> None:
        while self._bytes > self._budget and self._items:
            _, (_, nbytes) = self._items.popitem(last=False)
            self._bytes -= nbytes

    def clear(self) -> None:
        self._items.clear()
        self._bytes = 0


#: Total decoded-array memory budget on the worker side.  Arrays are shared
#: between worker threads and the GUI thread (read-only), so this lives in
#: RAM next to the QPixmap cache above.
DEFAULT_DECODE_BUDGET_BYTES = 256 * 1024 * 1024


class DecodedTileCache:
    """Thread-safe LRU cache of decoded RGBA ``uint8`` ndarrays.

    Keyed exactly like :class:`TileCache`; workers hit it before touching the
    slide file, and the GUI thread probes it to materialize pixmaps on demand
    (recently decoded tiles render without a network round-trip).  One
    re-entrant lock covers every OrderedDict mutation and the byte
    accounting: workers and the GUI probe the same entries concurrently.
    """

    def __init__(self, budget_bytes: int = DEFAULT_DECODE_BUDGET_BYTES) -> None:
        self._budget = int(budget_bytes)
        self._items: "OrderedDict[Hashable, tuple[np.ndarray, int]]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()

    @property
    def budget(self) -> int:
        return self._budget

    def set_budget(self, budget_bytes: int) -> None:
        with self._lock:
            self._budget = int(budget_bytes)
            self._evict()

    @property
    def bytes_used(self) -> int:
        with self._lock:
            return self._bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def get(self, key: Hashable) -> "np.ndarray | None":
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            self._items.move_to_end(key)
            return entry[0]

    def peek(self, key: Hashable) -> "np.ndarray | None":
        with self._lock:
            entry = self._items.get(key)
            return entry[0] if entry is not None else None

    def put(self, key: Hashable, arr: "np.ndarray") -> None:
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= old[1]
            nbytes = int(arr.nbytes)
            self._items[key] = (arr, nbytes)
            self._bytes += nbytes
            self._evict()

    def _evict(self) -> None:
        while self._bytes > self._budget and self._items:
            _, (_, nbytes) = self._items.popitem(last=False)
            self._bytes -= nbytes

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0
