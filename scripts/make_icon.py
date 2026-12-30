"""Regenerate slideviewer/assets/icon.png and icon.ico from icon.py."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image
from PySide6.QtGui import QGuiApplication

from slideviewer.icon import render_icon_image


def main() -> int:
    app = QGuiApplication.instance() or QGuiApplication([])
    out = ROOT / "slideviewer" / "assets"
    out.mkdir(parents=True, exist_ok=True)
    img = render_icon_image(256)
    png = out / "icon.png"
    if not img.save(str(png), "PNG"):
        raise SystemExit(f"could not write {png}")
    pil = Image.open(png).convert("RGBA")
    pil.save(out / "icon.ico", format="ICO",
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                    (64, 64), (128, 128), (256, 256)])
    print(f"wrote {png} and {out / 'icon.ico'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
