"""Pytest adapter for the legacy smoke checks.

``tests/smoke_test.py`` keeps its own tiny runner (``python tests/smoke_test.py``
still works).  This module imports that file and exposes every registered
check as a separate pytest case, so failures are reported individually and
``-k`` / ``-x`` selection works.

Checks that call ``require_file()`` need the synthetic slide in ``test_data/``;
they are marked ``data`` and skipped by ``conftest.py`` when it is absent.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SMOKE_PATH = Path(__file__).with_name("smoke_test.py")


def _load_smoke() -> object:
    spec = importlib.util.spec_from_file_location("slideviewer_smoke_test", SMOKE_PATH)
    if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
        raise RuntimeError(f"cannot load {SMOKE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SMOKE = _load_smoke()
CHECKS = list(getattr(_SMOKE, "_checks"))


def _needs_data(fn) -> bool:
    """True when the check calls the module-level ``require_file`` guard."""
    code = getattr(fn, "__code__", None)
    return code is not None and "require_file" in code.co_names


def _param(name, fn):
    marks = pytest.mark.data if _needs_data(fn) else ()
    return pytest.param((name, fn), id=name, marks=marks)


@pytest.mark.parametrize("check", [_param(name, fn) for name, fn in CHECKS])
def test_smoke_check(check) -> None:
    _name, fn = check
    fn()
