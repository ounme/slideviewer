# Third-party notices

SlideViewer's own source code is licensed under **Apache-2.0** (see
[LICENSE](LICENSE) and [NOTICE](NOTICE)). Files under `docs/images/` are demo
media under **CC BY-NC-SA 4.0** (see
[docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md)).

The viewer uses the following third-party components. Their license texts are
reproduced under [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/). Versions are
those used for the public release build (2026-12-31).

| Component | Version | License (SPDX) |
|---|---|---|
| PySide6 / shiboken6 / Qt 6 | 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only |
| tifffile | 2024.8.30 | BSD-3-Clause |
| zarr | 2.18.7 | MIT |
| numcodecs | 0.15.2 | MIT |
| numpy | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| imagecodecs (and bundled codecs) | 2026.11.11 | BSD-3-Clause + per-codec licenses |
| Pillow | 13.0.0 | MIT-CMU (HPND-style) |
| pyarrow | 26.0.1 | Apache-2.0 |
| fsspec | 2026.9.0 | BSD-3-Clause |
| h5py (optional data importers) | 3.16.0 | BSD-3-Clause |
| huggingface_hub (optional data importers) | 2.7.0 | Apache-2.0 |
| Python runtime (frozen build) | 3.12.3 | PSF-2.0 |
| PyInstaller (build tool only) | 6.22.3 | GPL-2.0-or-later with bootloader exception |

## Qt / PySide6 (LGPL-3.0-only)

SlideViewer uses the **LGPL-3.0-only** option for PySide6, shiboken6 and the
bundled Qt 6 libraries. They are dynamically linked in the frozen application.
License texts: [`THIRD_PARTY_LICENSES/PySide6_Qt/LGPL-3.0.txt`](THIRD_PARTY_LICENSES/PySide6_Qt/LGPL-3.0.txt),
[`GPL-3.0.txt`](THIRD_PARTY_LICENSES/PySide6_Qt/GPL-3.0.txt) and
[`NOTICE.txt`](THIRD_PARTY_LICENSES/PySide6_Qt/NOTICE.txt). Qt for Python source:
https://code.qt.io/cgit/pyside/pyside-setup.git/ ; Qt source:
https://code.qt.io/cgit/qt/ . You may replace the bundled Qt/PySide6 DLLs with
compatible builds or build/run SlideViewer from source to relink against a
modified Qt.

## Imagecodecs

`imagecodecs` bundles many independent codec libraries; their individual
licenses are included in `THIRD_PARTY_LICENSES/imagecodecs/` (the main license
is BSD-3-Clause).

## PyInstaller

PyInstaller is only a build tool. Its GPL-2.0-or-later license carries an
explicit bootloader exception: executables produced with PyInstaller are not
required to be GPL-licensed.

## Windows builds

If you share a built `SlideViewer.exe`, keep `LICENSE`, `NOTICE`,
`THIRD_PARTY_NOTICES.md` and `THIRD_PARTY_LICENSES/` together with it. The
`scripts/build_exe.ps1` script copies them into `dist/licenses/`.

## Demo data note

The demo screenshots and `docs/images/demo-startup.gif` display sample `INT10`
from **HEST-1k** (MahmoodLab), licensed **CC BY-NC-SA 4.0**; no raw HEST-1k
files are redistributed. See
[docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md).
