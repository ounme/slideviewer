# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="SlideViewer startup splash" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 **English** | [Русский](README.ru.md) | [中文](README.zh.md) | [Español](README.es.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Português](README.pt.md) | [日本語](README.ja.md)

**SlideViewer is a lightweight open-source whole-slide image (WSI) viewer for
histology and digital pathology, written in Python + PySide6.**

Looking for a **Python histology viewer**, **whole-slide image viewer in
Python**, **SVS / OME-TIFF / QPTIFF viewer**, or an **OpenSlide-free /
QuPath-style alternative** for browsing and annotating pathology slides?
SlideViewer reads pyramidal slides with its own native readers (no OpenSlide),
renders hundreds of thousands of cell annotations as pre-baked image tiles,
supports QuPath/GeoJSON sidecars and includes a built-in **Pixel Classifier**
train-by-example tool. Works on Windows and Linux; can be packaged as a single
portable `.exe`.

**Keywords:** Python WSI viewer, whole-slide imaging, histology viewer,
histopathology, digital pathology, pathology image viewer, bioimage viewer,
microscopy, Aperio SVS, OME-TIFF, HEST, QPTIFF, 10x Genomics Loupe / cloupe,
QuPath GeoJSON, OpenSlide alternative, PySide6, Qt, vector tiles.

---

## Demo

![SlideViewer startup splash, loading and GUI workflow](docs/images/demo-startup.gif)

*Full startup: animated splash → loading → smooth dissolve into the GUI →
zooming, panning and selecting a cell (vectors are pre-decoded at every step).*

> Demo images show HEST-1k sample `INT10` (MahmoodLab, CC BY-NC-SA 4.0) —
> attribution and license in [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md).
> These media are non-commercial derivatives and are not covered by the
> Apache-2.0 code license.

## Features

- **Interface languages:** English, Russian, Chinese and Spanish - switch live
  in **View → Language** (the choice is saved in QSettings).
- **Formats:** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF,
  pyramidal HEST TIFF), `.qptiff` (multi-channel fluorescence),
  `.png/.jpg/.bmp`, `.cloupe` (10x Loupe projections as point scenes).
- **Rendering:** 256 px tiles, LOD, placeholders from cached levels,
  prefetch, DWT reduction for JPEG2000, adaptive hardware profile. Annotation
  LOD is a **second tile image**: the first time a slide with sidecar
  annotations is opened, the geometry is rasterized once into a persistent
  pyramid `<slide>.vectiles/` on the base-image tile grid — `L<n>` folders and
  `<tx>_<ty>.png` for every `256 × downsample` tile (plus 4 px transparent
  padding so shapes on tile borders are not clipped). Tiles are stored at 2×
  resolution (512 px), so the layer is never blurrier than the image itself.
  `manifest.json` records the slide, sidecar, style, levels, per-level file
  counts and completed levels; on reopen, PNGs are only read and decoded into
  an LRU cache — no geometry rasterization at all. A missing PNG of a completed
  level (deleted manually or truncated while copying) is noticed via the count
  and rebuilt in the background instead of leaving a hole. The cache is rebuilt
  only when annotation *content* changes (sidecar hash), not its metadata:
  no-op saves and reopening `.cloupe` no longer wipe the pyramid. While it is
  being built, the previous paths (1024 px bands and the detail belt) keep
  working and the build runs while idle: visible level first, then the
  overview base, coarse levels, and only then the expensive level 0. Every
  level is rasterized from geometry with the same stroke rules as the live
  layer, so switching from live tiles to disk does not change the look. If the
  directory next to the slide is read-only, the cache goes to
  `CacheLocation`. Without a sidecar (or before unsaved edits are committed),
  the layer is drawn with live tiles: overview — 1024 px bands at ×2 zoom
  steps, detail — the same grid as the image; points are stamped per frame with
  a screen-constant radius. Editing does not wipe the layer: affected cells
  are marked stale, the old bitmap keeps covering them while a background build
  swaps in the new one — no raster/vector transition is visible. Geometry stays
  the source of truth: click and hover are tested against it at every zoom;
  the raster is display only. A dense layer (10⁵ objects) does not freeze
  zooming. `View → Overview annotations` switches the overview: “Vectors only”
  (default), “Faction map” and “Map + vectors”. The faction map is optional:
  occupancy is binned on a ~2 screen-px grid, each cell goes to the dominant
  class (colours never mix into mud) and only thin borders are drawn — where
  factions touch and along the edge of annotated tissue. There is no fill, so
  the tissue stays the main image; `clu:` sets (expression clusters of spots)
  are excluded from the map. Clicking a faction region selects it and lists
  its local members; a dashed frame follows exact object bounds, and zooming in
  reveals the individual shapes. Above the map's zoom range, group markers are
  used: a ~96 screen-px grid (×2 levels), marker size grows with member count,
  no label. In “Vectors only” there is no synthetic grouping: a click selects
  the real object under the cursor (or nothing), and switching to this mode
  clears the selected group. The “zoom” link next to a row zooms to the object;
  `View → Auto-zoom from group list` enables plain-click zooming (off by
  default). The map and groups are synthetic — they never go to the sidecar,
  undo or export, and are drawn only for layers with a spatial index (>512
  objects).
- **Annotations:** named sets with a DAG hierarchy, many-to-many membership,
  GeoJSON sidecar + binary cache (parquet/WKB), COCO and QuPath import.
- **Tools:** Select / Move / Point / Rectangle / Ellipse / Line / Polygon,
  undo, object dragging, inspector card, context menu. Viewing and editing are
  separated: in Select the mouse only pans and selects; only the Move tool
  (`T`) displaces objects; arrow keys in Move nudge the selection by 1 px
  (Shift — 10).
- **Workspace:** slide tabs, activity bar, Output panel, minimap, command
  palette, split-view, cursor telemetry (µm, RGB), animated startup splash.
- **Extensions:** built-in framework; Pixel Classifier (train-by-example:
  classes and the trained model are stored next to the slide and restored on
  reopen; capture into the `pc:` set, live overlay and training run in the
  background; predictions can be created for the selected level / visible
  area / selected object; re-running replaces the previous result and is
  undone in one step).

## Installation

Windows users can download the portable `SlideViewer.exe` from [GitHub Releases](https://github.com/ounme/slideviewer/releases/latest). Requires Python 3.10+ (tested on 3.12). Quick install from PyPI:

```bash
pip install slideviewer-wsi
# or isolated desktop install:
pipx install slideviewer-wsi
slideviewer [slide]
```

From source:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```bash
# Linux / macOS
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` includes the viewer dependencies and the import scripts.
To install as a package:

```powershell
pip install -e ".[data,dev]"
```

## Running

```powershell
python SlideViewer.py [slide]
# or
python -m slideviewer [slide]
# or, after pip install -e .
slideviewer [slide]
```

You can also drag a slide into the window. Sidecar annotations
(`<slide>.annotations.json`) are loaded automatically when they sit next to
the slide.

## Keyboard shortcuts

| Keys | Action |
|---|---|
| `Ctrl+O` | Open slide |
| `Ctrl+Shift+O` | Open `.cloupe` / projection |
| `Ctrl+0` / `Ctrl+1` | Fit / 100% (1 slide px = 1 screen px) |
| `Ctrl+2` | Split-view (second synchronised pane) |
| `Ctrl+Shift+P` | Open slide in the second pane |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / double click | Close polygon |
| `Esc` | Cancel draft / return to Select |
| `Ctrl+Z` | Undo (add / delete / move) |
| `Ctrl+S` | Save sidecar (JSON + binary cache) |
| `A` | Show/hide annotations |
| `F3` / `Shift+F3` | Next / previous object |
| `M` | Minimap |
| `Ctrl+K` | Command palette |
| `Ctrl+Shift+B` | Brightness / Contrast / Gamma |
| `` Ctrl+` `` | Output panel |

## Annotations

The canonical format is `<slide>.annotations.json`:

- `sets` — set registry: `id`, `name`, `color`, `parents` (DAG), `alpha`,
  `properties` (e.g. marker genes of a cluster);
- `features` — GeoJSON objects with `properties.sets` (many-to-many),
  `properties.classification` (QuPath compatibility), `source`, `confidence`;
- coordinates are always level-0 pixels.

Next to it are `<slide>.annotations.bin` (parquet: WKB geometry + set registry
in metadata) and `<slide>.annotations.props.json`. JSON remains the source of
truth; the cache is used while it is not older than the JSON. A corrupt cache
is ignored.

## Scripts

| Script | Purpose |
|---|---|
| `fetch_hest.py` | download HEST-1k samples (needs HF token) |
| `import_hest.py` | CellViT polygons + Visium spots → sidecar |
| `import_hest_xenium.py` | Xenium cells → expression clusters |
| `import_xenium.py` | 10x Xenium → sidecar via affine alignment |
| `import_monusac.py` | MoNuSAC parquet → PNG + sidecar (two set axes) |
| `annotate_clusters.py` | markers and cluster composition in set properties |
| `make_midog_annotations.py` | COCO (MIDOG++) → sidecar |
| `export_tiles.py` | dataset: tiles, uint16 masks, COCO, manifest |
| `make_test_slide.py` | synthetic OME-TIFF for tests |
| `bench_view.py` | rendering benchmark (offscreen) |

Training methodology is described in [TRAINING.md](TRAINING.md).

## Tests

```bash
python tests/smoke_test.py     # standalone runner
python -m pytest               # same checks through pytest
python -m pytest -m "not data" # checks that need no slide
```

Tests run offscreen (`QT_QPA_PLATFORM=offscreen`). Some checks need files in
`test_data/` and are marked `data`: without the files they are skipped; the
base set is generated by `python scripts/make_test_slide.py`. QSettings is
redirected to a temporary INI file during the run and cleared before each
check, so tests do not depend on order.

## Building (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # single portable dist\SlideViewer.exe
.\scripts\build_exe.ps1            # folder dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # folder build + dist\SlideViewer-win64.zip
```

`-OneFile` is the most convenient to share: it produces a single
`dist\SlideViewer.exe` launched with a double click (it unpacks to a temporary
folder at startup). With the onedir variant, copy the whole `dist/SlideViewer`
folder. The intermediate `build/` folder is removed after the build — its
`build/SlideViewer/SlideViewer.exe` is not a standalone application.
Install PyInstaller with `.\.venv\Scripts\python.exe -m pip install pyinstaller`;
Qt plugins are picked up automatically.

## Architecture

```
slideviewer/
  app.py          QApplication creation and theme
  splash.py       animated startup splash
  icon.py         application icon (QPainter lens from the splash)
  titlebar.py     custom dark frameless title bar with integrated menu
  mainwindow.py   window: menus, toolbars, status bar, drag & drop
  ui/             window mixins: documents (tabs), sidebar, object_card, editing
  viewport.py     pyramid rendering, zoom/pan, prefetch
  overlay.py      annotation layer (vector tiles, LOD, hit-test)
  vectortiles.py  persistent PNG pyramid next to the slide (manifest, LRU)
  sources.py      backend factory, OME-TIFF via tifffile+zarr
  svs.py          native Aperio SVS reader
  qptiff.py       native QPTIFF reader (channels = pyramids)
  cloupe.py       10x Loupe reader (projections and tracks)
  annotations.py  set/object model, GeoJSON, binary cache
  wkbio.py        WKB ↔ GeoJSON coordinates for the parquet cache
  loader.py       worker pool, tile delivery to the GUI thread
  cache.py        LRU: QPixmap (GUI) and decoded ndarray (workers)
  profile.py      hardware probe → pipeline parameters
  extensions/     extension framework + Pixel Classifier
```

Key invariant: workers operate only on `numpy`; every `QPixmap` and any widget
access happen on the GUI thread. Each tile request carries `generation`
(slide/channel identity) and `epoch` (view state), so stale results are
dropped before a pixmap is created.

## License & attribution

Apache-2.0, see [LICENSE](LICENSE).

Apache-2.0 requires keeping the copyright, `LICENSE` and [NOTICE](NOTICE)
notices when redistributing SlideViewer or derivative works in source or
binary form. If you use SlideViewer in research, a product or a public
project, please credit:

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

Citation metadata is available in [CITATION.cff](CITATION.cff).

Third-party components and their licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
