"""Hardware-adaptive performance profile.

One short probe at slide open measures what actually limits this machine
on THIS slide (decode speed of the real codec, core count, RAM), and
derives every throughput-related knob in the viewer: worker count, cache
budgets, prefetch aggressiveness, gate strictness and the decode-quality
bias for weak CPUs.

The goal: powerful PCs never wait (speculative prefetch lands before the
animation does), weak PCs stay responsive within their means (tolerant
gating + softer-but-fluid decode) — without a single settings dialog.
"""

from __future__ import annotations

import ctypes
import os
import random
import sys
import time
from dataclasses import dataclass

#: Tile edge used for the decode benchmark (matches the viewport grid).
_PROBE_TILE = 256
#: Warm decode cost classes, seconds per tile (second read of each sample,
# so OS file-cache warmth does not decide the machine's class).
_STRONG_TILE_S = 0.006
_WEAK_TILE_S = 0.016

_GB = 1024 ** 3


@dataclass
class PerfProfile:
    """Every knob the pipeline needs, derived from the probe."""

    name: str = "balanced"
    worker_threads: int = 6
    pixmap_budget: int = 512 * 1024 * 1024
    decode_budget: int = 256 * 1024 * 1024
    #: prefetch ring thickness while interacting / while idle
    ring_tiles_active: int = 1
    ring_tiles_idle: int = 2
    finer_warm_cap: int = 128
    parent_depth: int = 2
    drip_ms: int = 160
    #: how many "frames" of pan velocity to prefetch ahead (0 = off)
    pan_lookahead: float = 0.25
    #: extra JPEG2000 DWT reduction on slow decoders (quality->speed)
    reduction_bias: int = 0
    goal_prefetch: bool = True
    #: strict = never paint under-decoded frames; tolerant = placeholders
    gate_mode: str = "strict"


def _total_ram() -> int:
    if sys.platform == "win32":
        try:

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MEMSTAT()
            st.dwLength = ctypes.sizeof(st)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return int(st.ullTotalPhys)
        except Exception:
            return 8 * _GB
    try:
        return int(os.sysconf("SC_PHYS_PAGES")) * int(os.sysconf("SC_PAGE_SIZE"))
    except (ValueError, OSError, AttributeError):
        return 8 * _GB


def probe(source, sample_tiles: int = 12, pump=None) -> PerfProfile:
    """Benchmark decode throughput on this slide and derive a profile.

    Runs synchronously during the (hidden) warmup, so its cost is paid
    inside the loading phase the user already expects.
    """
    cpu = os.cpu_count() or 4
    ram = _total_ram()
    threads = max(2, min(12, cpu - 1))

    # Cache budgets scale with RAM, clamped to sensible desktop bounds.
    if ram >= 24 * _GB:
        pixmap_budget, decode_budget = 1536 * 1024 * 1024, 512 * 1024 * 1024
    elif ram >= 12 * _GB:
        pixmap_budget, decode_budget = 768 * 1024 * 1024, 384 * 1024 * 1024
    else:
        pixmap_budget, decode_budget = 384 * 1024 * 1024, 192 * 1024 * 1024

    # Decode benchmark on real tiles of this slide: each sampled window is
    # read twice and only the second (warm) pass is timed, so a cold OS
    # file cache does not misclassify the machine.
    per_tile = 0.0
    try:
        w, h = source.level_dimensions[0]
        rng = random.Random(42)
        warm_total = 0.0
        n = 0
        for _ in range(sample_tiles):
            if w <= _PROBE_TILE or h <= _PROBE_TILE:
                break
            x = rng.randrange(0, w - _PROBE_TILE)
            y = rng.randrange(0, h - _PROBE_TILE)
            source.read_region((x, y), 0, (_PROBE_TILE, _PROBE_TILE), -1)
            if pump is not None:
                pump()  # keep the startup splash animating between samples
            t0 = time.perf_counter()
            source.read_region((x, y), 0, (_PROBE_TILE, _PROBE_TILE), -1)
            warm_total += time.perf_counter() - t0
            if pump is not None:
                pump()
            n += 1
        if n:
            per_tile = warm_total / n
    except Exception:
        per_tile = 0.0

    if per_tile and (per_tile > _WEAK_TILE_S or cpu <= 2):
        # Weak decoder (HDD-resident slide, slow codec, few cores):
        # favor fluidity — tolerant gating, softer decode, gentle prefetch.
        return PerfProfile(
            name="efficiency",
            worker_threads=max(2, min(4, threads)),
            pixmap_budget=min(pixmap_budget, 384 * 1024 * 1024),
            decode_budget=min(decode_budget, 192 * 1024 * 1024),
            ring_tiles_active=1,
            ring_tiles_idle=1,
            finer_warm_cap=64,
            parent_depth=2,
            drip_ms=220,
            pan_lookahead=0.15,
            reduction_bias=1,
            goal_prefetch=True,
            gate_mode="tolerant",
        )
    if per_tile and per_tile < _STRONG_TILE_S and cpu >= 8 and ram >= 16 * _GB:
        # Strong machine, fast storage: prefetch far and wide, never wait.
        return PerfProfile(
            name="performance",
            worker_threads=threads,
            pixmap_budget=pixmap_budget,
            decode_budget=decode_budget,
            ring_tiles_active=1,
            ring_tiles_idle=3,
            finer_warm_cap=256,
            parent_depth=3,
            drip_ms=110,
            pan_lookahead=0.5,
            reduction_bias=0,
            goal_prefetch=True,
            gate_mode="strict",
        )
    return PerfProfile(
        name="balanced",
        worker_threads=threads,
        pixmap_budget=pixmap_budget,
        decode_budget=decode_budget,
    )
