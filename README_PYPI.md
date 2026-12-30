# SlideViewer

**Lightweight open-source whole-slide image (WSI) viewer for histology and digital pathology, written in Python + PySide6.**

SlideViewer is a desktop WSI viewer with its own native slide readers (no
OpenSlide), a pre-rendered tile pyramid for vector annotations, QuPath/GeoJSON
sidecar support and a built-in **Pixel Classifier** (train by example).
It supports SVS (Aperio), OME-TIFF, QPTIFF, pyramidal TIFF, PNG/JPG/BMP and
10x Genomics `.cloupe` projections on Windows and Linux.

## Install

Windows users can download the portable `SlideViewer.exe` from [GitHub Releases](https://github.com/ounme/slideviewer/releases/latest).

```bash
pip install slideviewer-wsi
# or isolated desktop install:
pipx install slideviewer-wsi
slideviewer /path/to/slide.svs
```

Dependencies include PySide6 (Qt 6), numpy, tifffile, zarr, imagecodecs,
Pillow and pyarrow. On Linux, Qt may need system xcb/OpenGL libraries
(e.g. `libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0` on Debian/Ubuntu).

## Run

```bash
slideviewer /path/to/slide.svs
# or
python -m slideviewer /path/to/slide.svs
```

You can also drag a slide into the window. Sidecar annotations
(`<slide>.annotations.json`) are loaded automatically when placed next to the
slide.

## Highlights

- **Interface languages:** English, Russian, Chinese and Spanish - switch live
  in **View → Language**.
- **Formats:** `.svs`, OME-TIFF/`.tif/.tiff`, `.qptiff`, `.png/.jpg/.bmp`,
  `.cloupe`; readers implemented directly on `tifffile`/`zarr`/`imagecodecs`.
- **Vector annotations at scale:** geometry is baked once into a persistent
  `<slide>.vectiles/` pyramid on the image tile grid; combined photo+vector
  tiles `<slide>.combtiles/` are used for display, with incremental patch
  editing and no geometry rasterization during pan/zoom.
- **Annotation tools:** Select / Move / Point / Rectangle / Ellipse / Line /
  Polygon, undo, inspector card, context menu, split-view, minimap, command
  palette, dark custom frameless GUI.
- **Pixel Classifier:** train-by-example classes/model stored next to the slide
  (`.pixelclassifier.json`), background training and predictions.
- **Interop:** QuPath-compatible GeoJSON sidecars, binary parquet/WKB cache,
  COCO/QuPath importers, dataset export scripts.

## Screenshots and full documentation

Splash, GUI demo GIF, architecture notes, keyboard shortcuts, scripts and
testing docs are in the repository:
**https://github.com/ounme/slideviewer**

![SlideViewer startup and GUI demo](https://raw.githubusercontent.com/ounme/slideviewer/main/docs/images/demo-startup.gif)

*(Demo uses HEST-1k sample INT10, CC BY-NC-SA 4.0 — see
[attribution](https://github.com/ounme/slideviewer/blob/main/docs/images/ATTRIBUTION.md).)*

## License

Apache-2.0 — see [LICENSE](https://github.com/ounme/slideviewer/blob/main/LICENSE)
and [NOTICE](https://github.com/ounme/slideviewer/blob/main/NOTICE).
Third-party notices and license texts:
[THIRD_PARTY_NOTICES.md](https://github.com/ounme/slideviewer/blob/main/THIRD_PARTY_NOTICES.md).
