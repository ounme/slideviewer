"""Pytest bootstrap for SlideViewer.

The suite paints through Qt, so it must run offscreen; the project root is
put on ``sys.path`` so ``import slideviewer`` works without installation.

QSettings is redirected to a throw-away INI file under the pytest temp dir
and cleared before every test.  Without this, checks share the persisted
zoom/view state and recent-files list: a test that zooms far out can leave
the next one at the minimum zoom, and a bare ``QSettings()`` write (empty
organization) silently goes to a volatile store.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
TEST_FILE = ROOT / "test_data" / "sample.ome.tif"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def _qt_settings(tmp_path_factory) -> object:
    """Stable Qt identity plus a private settings directory for the run."""
    from PySide6.QtCore import QCoreApplication, QSettings

    QCoreApplication.setOrganizationName("SlideViewerTest")
    QCoreApplication.setApplicationName("smoke")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path_factory.mktemp("qsettings")),
    )
    yield
    QSettings().clear()


@pytest.fixture(autouse=True)
def _clean_settings(_qt_settings) -> object:
    """Every check starts from an empty settings store."""
    from PySide6.QtCore import QSettings

    QSettings().clear()
    yield


def pytest_collection_modifyitems(config, items) -> None:
    """Skip slide-dependent checks when the synthetic slide is missing."""
    if TEST_FILE.is_file():
        return
    skip = pytest.mark.skip(
        reason=f"{TEST_FILE.name} missing - run scripts/make_test_slide.py"
    )
    for item in items:
        if item.get_closest_marker("data"):
            item.add_marker(skip)
