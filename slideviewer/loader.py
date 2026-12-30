"""Background tile loading on a bounded thread pool.

Workers only run :meth:`SlideSource.read_region` and return numpy arrays;
``QPixmap``/``QImage`` are created exclusively in the GUI thread slot that
receives the ``tile_ready`` signal.  Identical in-flight requests are
deduplicated, and every decoded array lands in a shared RAM LRU
(:class:`~slideviewer.cache.DecodedTileCache`) so revisiting a tile never
re-hits the slide file.

Every request carries a ``generation`` (slide/channel identity) and an
``epoch`` (view-state stamp assigned by the viewport).  The viewport drops
results whose epoch is stale, so tile storms from abandoned zoom states
never reach the GUI thread.
"""

from __future__ import annotations

import os
import threading
from typing import Hashable

import numpy as np
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .cache import DecodedTileCache
from .sources import SlideSource

#: Upper bound for concurrent tile-reading workers.  Tile reads are
#: decode-bound (JPEG/JPEG2000), not GIL-bound, so oversubscribing the core
#: count a little pays off on multi-core machines.
MAX_WORKER_THREADS = max(2, min(8, (os.cpu_count() or 2) + 1))


class _Signals(QObject):
    tile_ready = Signal(int, int, object, object)  # generation, epoch, key, ndarray | None


class _TileTask(QRunnable):
    def __init__(
        self,
        loader: "TileLoader",
        generation: int,
        epoch: int,
        key: Hashable,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int,
        reduction: int,
    ) -> None:
        super().__init__()
        self._loader = loader
        self._generation = generation
        self._epoch = epoch
        self._key = key
        self._location = location
        self._level = level
        self._size = size
        self._channel_mode = channel_mode
        self._reduction = reduction

    def run(self) -> None:
        try:
            arr = self._loader._read_cached(
                self._key, self._location, self._level, self._size,
                self._channel_mode, self._reduction,
            )
        except Exception:
            arr = None
        # Always report back: a lost task would pin its key in the
        # in-flight set forever and the pool would never drain.
        try:
            self._loader._task_finished(self._generation, self._epoch, self._key, arr)
        except Exception:
            pass  # loader/view already gone (shutdown race) — drop quietly


class TileLoader(QObject):
    """Schedules tile reads on a :class:`QThreadPool` of at most
    :data:`MAX_WORKER_THREADS` threads, fronted by a decoded-array LRU."""

    def __init__(
        self,
        source: SlideSource,
        parent: QObject | None = None,
        decode_cache: DecodedTileCache | None = None,
        max_threads: int | None = None,
    ) -> None:
        super().__init__(parent)
        self._source = source
        self._signals = _Signals()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max_threads or MAX_WORKER_THREADS)
        self._decode = decode_cache if decode_cache is not None else DecodedTileCache()
        self._lock = threading.Lock()
        self._inflight: set[Hashable] = set()
        self._closed = False

    @property
    def source(self) -> SlideSource:
        return self._source

    @property
    def decode_cache(self) -> DecodedTileCache:
        return self._decode

    @property
    def tile_ready(self) -> Signal:
        return self._signals.tile_ready

    def request(
        self,
        generation: int,
        epoch: int,
        key: Hashable,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int = -1,
        priority: int = 0,
        reduction: int = 0,
    ) -> bool:
        """Queue a tile read unless an identical request is already running.

        Lower ``priority`` values run earlier.  ``reduction`` (JPEG2000
        only) decodes the tile's DWT level directly — the result is
        ``size`` pixels covering a ``size * 2**reduction`` native window.
        On a decode-cache hit the result is delivered synchronously (the
        caller is the GUI thread).  Returns ``False`` when the request was
        deduplicated away.
        """
        with self._lock:
            if self._closed:
                return False
            if key in self._inflight:
                return False
            cached = self._decode.get(key)
            if cached is None:
                self._inflight.add(key)
        if cached is not None:
            self._signals.tile_ready.emit(generation, epoch, key, cached)
            return True
        task = _TileTask(
            self, generation, epoch, key, location, level, size, channel_mode, reduction
        )
        self._pool.start(task, priority)
        return True

    def is_inflight(self, key: Hashable) -> bool:
        with self._lock:
            return key in self._inflight

    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)

    def peek_decoded(self, key: Hashable) -> np.ndarray | None:
        """Materialize a tile the workers already decoded (bumps recency)."""
        return self._decode.get(key)

    def _read_cached(
        self,
        key: Hashable,
        location: tuple[float, float],
        level: int,
        size: tuple[int, int],
        channel_mode: int,
        reduction: int = 0,
    ) -> np.ndarray | None:
        arr = self._decode.get(key)
        if arr is None:
            try:
                arr = self._source.read_region(
                    location, level, size, channel_mode, reduction=reduction
                )
            except Exception:
                arr = None
            if arr is not None:
                self._decode.put(key, arr)
        return arr

    def _task_finished(self, generation: int, epoch: int, key: Hashable, arr) -> None:
        with self._lock:
            self._inflight.discard(key)
        try:
            self._signals.tile_ready.emit(generation, epoch, key, arr)
        except RuntimeError:
            pass  # signals object already destroyed (shutdown race)

    def shutdown(self, wait_ms: int = 2000) -> None:
        """Stop accepting work, drop the queue, briefly wait for the pool.

        Without the closed flag and ``clear()`` a closed document kept
        decoding queued tiles, and the old QThreadPool lingered as a child of
        the view; destroying it later blocked the GUI until every runnable
        finished.
        """
        with self._lock:
            self._closed = True
        try:
            self._pool.clear()
        except RuntimeError:
            pass
        self._pool.waitForDone(wait_ms)
