# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="SlideViewer-Startbildschirm" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | [中文](README.zh.md) | [Español](README.es.md) | **Deutsch** | [Français](README.fr.md) | [Português](README.pt.md) | [日本語](README.ja.md)

**SlideViewer ist ein leichtgewichtiger Open-Source-Viewer für Whole-Slide-Images
(WSI) in Histologie und digitaler Pathologie, geschrieben in Python + PySide6.**

Sie suchen einen **Python-Histologie-Viewer**, einen **Whole-Slide-Image-Viewer
in Python**, einen **SVS-/OME-TIFF-/QPTIFF-Viewer** oder eine
**OpenSlide-freie / QuPath-ähnliche Alternative** zum Betrachten und
Annotationszeichnen auf Pathologie-Slides? SlideViewer liest pyramidale Slides
mit eigenen nativen Readern (kein OpenSlide), stellt Hunderttausende
Zellannotationen als vorgefertigte Bildkacheln dar, unterstützt
QuPath-/GeoJSON-Sidecars und enthält einen integrierten **Pixel Classifier**
zum Trainieren anhand von Beispielen. Läuft unter Windows und Linux und kann
als einzelne portable `.exe` verpackt werden.

**Schlagwörter:** Python-WSI-Viewer, Whole-Slide-Imaging, Histologie-Viewer,
Histopathologie, digitale Pathologie, Pathologie-Bildbetrachter, Bioimage-Viewer,
Mikroskopie, Aperio SVS, OME-TIFF, HEST, QPTIFF, 10x Genomics Loupe / cloupe,
QuPath GeoJSON, OpenSlide-Alternative, PySide6, Qt, Vektorkacheln.

---

## Demo

![SlideViewer-Startbildschirm, Laden und GUI-Workflow](docs/images/demo-startup.gif)

*Vollständiger Start: animierter Splash → Laden → sanfte Überblendung in die
GUI → Zoomen, Verschieben und Auswählen einer Zelle (Vektoren sind bei jedem
Schritt vorab dekodiert).*

> Die Demo-Bilder zeigen die HEST-1k-Probe `INT10` (MahmoodLab, CC BY-NC-SA 4.0)
> — Attribution und Lizenz in [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md).
> Diese Medien sind nicht-kommerzielle Derivate und fallen nicht unter die
> Apache-2.0-Codelizenz.

## Funktionen

- **Oberflächensprachen:** Englisch, Russisch, Chinesisch und Spanisch – live
  umschaltbar unter **View → Language** (die Auswahl wird in QSettings gespeichert).
- **Formate:** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF,
  pyramidale HEST-TIFFs), `.qptiff` (Mehrkanal-Fluoreszenz), `.png/.jpg/.bmp`,
  `.cloupe` (10x-Loupe-Projektionen als Punkt-Szenen).
- **Rendering:** 256-px-Kacheln, LOD, Platzhalter aus gecachten Ebenen,
  Prefetch, DWT-Reduktion für JPEG2000, adaptives Hardwareprofil. Das
  Annotations-LOD ist ein **zweites Kachelbild**: Beim ersten Öffnen eines
  Slides mit Sidecar-Annotationen wird die Geometrie einmal in eine persistente
  Pyramide `<slide>.vectiles/` auf dem Kachelraster des Basisbilds gerastert –
  `L<n>`-Ordner und `<tx>_<ty>.png` für jede `256 × downsample`-Kachel (plus
  4 px transparente Polsterung, damit Formen an Kachelrändern nicht abgeschnitten
  werden). Die Kacheln werden in 2×-Auflösung (512 px) gespeichert, sodass die
  Ebene nie unschärfer als das Bild selbst ist. `manifest.json` protokolliert
  Slide, Sidecar, Stil, Ebenen, Dateianzahlen pro Ebene und abgeschlossene
  Ebenen; beim erneuten Öffnen werden PNGs nur gelesen und in einen LRU-Cache
  dekodiert – keinerlei Rasterung der Geometrie. Ein fehlendes PNG einer
  abgeschlossenen Ebene (manuell gelöscht oder beim Kopieren abgeschnitten) wird
  an der Dateianzahl erkannt und im Hintergrund neu gebaut, statt ein Loch zu
  hinterlassen. Der Cache wird nur bei Änderung des Annotations-*Inhalts*
  (Sidecar-Hash) neu gebaut, nicht bei Metadaten: No-op-Speichern und erneutes
  Öffnen von `.cloupe` setzen die Pyramide nicht mehr zurück. Während des Baus
  bleiben die bisherigen Pfade (1024-px-Bänder und Detailgürtel) funktionsfähig;
  gebaut wird im Leerlauf: sichtbare Ebene zuerst, dann Übersichtsbasis, grobe
  Ebenen und erst zuletzt die teure Ebene 0. Jede Ebene wird aus der Geometrie
  mit denselben Strichregeln wie die Live-Ebene gerastert, sodass der Wechsel
  von Live-Kacheln auf die Platte das Aussehen nicht verändert. Ist der Ordner
  neben dem Slide schreibgeschützt, wandert der Cache nach `CacheLocation`. Ohne
  Sidecar (oder bevor ungespeicherte Änderungen übernommen sind) wird die Ebene
  mit Live-Kacheln gezeichnet: Übersicht – 1024-px-Bänder in ×2-Zoomschritten,
  Detail – dasselbe Raster wie das Bild; Punkte werden pro Frame mit
  bildschirmkonstantem Radius gestempelt. Bearbeiten setzt die Ebene nicht
  zurück: betroffene Zellen werden als veraltet markiert, die alte Bitmap deckt
  sie weiter ab, während ein Hintergrundbau die neue einblendet – kein
  sichtbarer Raster-/Vektor-Übergang. Die Geometrie bleibt die Quelle der
  Wahrheit: Klick und Hover werden bei jedem Zoom dagegen geprüft; das Raster
  dient nur der Anzeige. Eine dichte Ebene (10⁵ Objekte) friert das Zoomen nicht
  ein. **View → Overview annotations** schaltet die Übersicht um: „Vectors
  only“ (Standard), „Faction map“ und „Map + vectors“. Die Faction-Map ist
  optional: Die Belegung wird auf einem ~2-Bildschirm-px-Raster gebinnt, jede
  Zelle geht an die dominante Klasse (Farben mischen sich nie zu Matsch), und
  es werden nur dünne Grenzen gezeichnet – dort, wo Faktionen sich berühren,
  und am Rand annotierten Gewebes. Es gibt keine Füllung, das Gewebe bleibt das
  Hauptbild; `clu:`-Sets (Expressionscluster von Spots) werden von der Karte
  ausgeschlossen. Ein Klick auf eine Faktionsregion wählt sie aus und listet
  ihre lokalen Mitglieder; ein gestrichelter Rahmen folgt den exakten
  Objektgrenzen, und beim Hineinzoomen erscheinen die einzelnen Formen. Oberhalb
  des Zoombereichs der Karte werden Gruppenmarker verwendet: ein
  ~96-Bildschirm-px-Raster (×2-Stufen), Markergröße wächst mit der
  Mitgliederzahl, keine Beschriftung. Bei „Vectors only“ gibt es keine
  synthetische Gruppierung: Ein Klick wählt das echte Objekt unter dem Cursor
  (oder nichts), und der Wechsel in diesen Modus hebt die ausgewählte Gruppe
  auf. Der Link „zoom“ neben einer Zeile zoomt auf das Objekt; **View →
  Auto-zoom from group list** aktiviert Zoomen per einfachem Klick (standardmäßig
  aus). Karte und Gruppen sind synthetisch – sie gelangen nie ins Sidecar, in
  Undo oder Export und werden nur für Ebenen mit räumlichem Index (>512 Objekte)
  gezeichnet.
- **Annotationen:** benannte Sets mit DAG-Hierarchie, n:m-Mitgliedschaft,
  GeoJSON-Sidecar + binärer Cache (parquet/WKB), COCO- und QuPath-Import.
- **Werkzeuge:** Select / Move / Point / Rectangle / Ellipse / Line / Polygon,
  Undo, Objekt-Verschieben, Inspektor-Karte, Kontextmenü. Ansehen und Bearbeiten
  sind getrennt: Im Select-Modus verschiebt und wählt die Maus nur; nur das
  Move-Werkzeug (`T`) verschiebt Objekte; Pfeiltasten im Move-Modus bewegen die
  Auswahl um 1 px (Shift — 10).
- **Arbeitsbereich:** Slide-Tabs, Activity Bar, Output-Panel, Minimap,
  Befehlspalette, Split-View, Cursor-Telemetrie (µm, RGB), animierter
  Start-Splash.
- **Erweiterungen:** integriertes Framework; Pixel Classifier (Trainieren anhand
  von Beispielen: Klassen und trainiertes Modell liegen neben dem Slide und
  werden beim erneuten Öffnen wiederhergestellt; Capture in das `pc:`-Set,
  Live-Overlay und Training laufen im Hintergrund; Vorhersagen können für die
  gewählte Ebene / den sichtbaren Bereich / das ausgewählte Objekt erzeugt
  werden; erneutes Ausführen ersetzt das vorherige Ergebnis und wird in einem
  Schritt rückgängig gemacht).

## Installation

Windows-Nutzer können die portable `SlideViewer.exe` von den
[GitHub-Releases](https://github.com/ounme/slideviewer/releases/latest)
herunterladen. Erfordert Python 3.10+ (getestet mit 3.12). Schnellinstallation
über PyPI:

```bash
pip install slideviewer-wsi
# oder isolierte Desktop-Installation:
pipx install slideviewer-wsi
slideviewer [slide]
```

Aus dem Quellcode:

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

`requirements.txt` enthält die Viewer-Abhängigkeiten und die Import-Skripte.
Zur Installation als Paket:

```powershell
pip install -e ".[data,dev]"
```

## Starten

```powershell
python SlideViewer.py [slide]
# oder
python -m slideviewer [slide]
# oder nach pip install -e .
slideviewer [slide]
```

Sie können einen Slide auch per Drag & Drop ins Fenster ziehen.
Sidecar-Annotationen (`<slide>.annotations.json`) werden automatisch geladen,
wenn sie neben dem Slide liegen.

## Tastenkürzel

| Tasten | Aktion |
|---|---|
| `Ctrl+O` | Slide öffnen |
| `Ctrl+Shift+O` | `.cloupe` / Projektion öffnen |
| `Ctrl+0` / `Ctrl+1` | Einpassen / 100 % (1 Slide-px = 1 Bildschirm-px) |
| `Ctrl+2` | Split-View (zweiter synchronisierter Bereich) |
| `Ctrl+Shift+P` | Slide im zweiten Bereich öffnen |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / Doppelklick | Polygon schließen |
| `Esc` | Entwurf abbrechen / zu Select zurückkehren |
| `Ctrl+Z` | Rückgängig (Hinzufügen / Löschen / Verschieben) |
| `Ctrl+S` | Sidecar speichern (JSON + binärer Cache) |
| `A` | Annotationen ein-/ausblenden |
| `F3` / `Shift+F3` | Nächstes / vorheriges Objekt |
| `M` | Minimap |
| `Ctrl+K` | Befehlspalette |
| `Ctrl+Shift+B` | Helligkeit / Kontrast / Gamma |
| `` Ctrl+` `` | Output-Panel |

## Annotationen

Das kanonische Format ist `<slide>.annotations.json`:

- `sets` — Set-Registry: `id`, `name`, `color`, `parents` (DAG), `alpha`,
  `properties` (z. B. Marker-Gene eines Clusters);
- `features` — GeoJSON-Objekte mit `properties.sets` (n:m),
  `properties.classification` (QuPath-Kompatibilität), `source`, `confidence`;
- Koordinaten sind immer Level-0-Pixel.

Daneben liegen `<slide>.annotations.bin` (parquet: WKB-Geometrie + Set-Registry
in den Metadaten) und `<slide>.annotations.props.json`. JSON bleibt die Quelle
der Wahrheit; der Cache wird verwendet, solange er nicht älter als das JSON ist.
Ein beschädigter Cache wird ignoriert.

## Skripte

| Skript | Zweck |
|---|---|
| `fetch_hest.py` | HEST-1k-Proben herunterladen (benötigt HF-Token) |
| `import_hest.py` | CellViT-Polygone + Visium-Spots → Sidecar |
| `import_hest_xenium.py` | Xenium-Zellen → Expressionscluster |
| `import_xenium.py` | 10x Xenium → Sidecar per affiner Ausrichtung |
| `import_monusac.py` | MoNuSAC-parquet → PNG + Sidecar (zwei Set-Achsen) |
| `annotate_clusters.py` | Marker und Cluster-Zusammensetzung in Set-Properties |
| `make_midog_annotations.py` | COCO (MIDOG++) → Sidecar |
| `export_tiles.py` | Datensatz: Kacheln, uint16-Masken, COCO, Manifest |
| `make_test_slide.py` | synthetisches OME-TIFF für Tests |
| `bench_view.py` | Rendering-Benchmark (offscreen) |

Die Trainingsmethodik wird in [TRAINING.md](TRAINING.md) beschrieben.

## Tests

```bash
python tests/smoke_test.py     # eigenständiger Runner
python -m pytest               # dieselben Prüfungen über pytest
python -m pytest -m "not data" # Prüfungen ohne Slide
```

Tests laufen offscreen (`QT_QPA_PLATFORM=offscreen`). Einige Prüfungen benötigen
Dateien in `test_data/` und sind mit `data` markiert: Ohne die Dateien werden sie
übersprungen; das Basisset wird mit `python scripts/make_test_slide.py` erzeugt.
QSettings wird während des Laufs auf eine temporäre INI-Datei umgeleitet und vor
jeder Prüfung geleert, sodass die Tests nicht von der Reihenfolge abhängen.

## Bauen (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # einzelne portable dist\SlideViewer.exe
.\scripts\build_exe.ps1            # Ordner dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # Ordner + dist\SlideViewer-win64.zip
```

`-OneFile` ist am bequemsten zum Weitergeben: Es entsteht eine einzelne
`dist\SlideViewer.exe`, die per Doppelklick startet (beim Start entpackt sie
sich in einen temporären Ordner). Bei der Onedir-Variante den gesamten Ordner
`dist/SlideViewer` kopieren. Der Zwischenordner `build/` wird nach dem Build
gelöscht – seine `build/SlideViewer/SlideViewer.exe` ist keine eigenständige
Anwendung. Installieren Sie PyInstaller mit
`.\.venv\Scripts\python.exe -m pip install pyinstaller`; Qt-Plugins werden
automatisch erkannt.

## Architektur

```
slideviewer/
  app.py          QApplication-Erzeugung und Theme
  splash.py       animierter Start-Splash
  icon.py         Anwendungssymbol (QPainter-Linse aus dem Splash)
  titlebar.py     dunkle, rahmenlose Titelleiste mit integriertem Menü
  mainwindow.py   Fenster: Menüs, Toolbars, Statusleiste, Drag & Drop
  ui/             Fenster-Mixins: documents (Tabs), sidebar, object_card, editing
  viewport.py     Pyramiden-Rendering, Zoom/Pan, Prefetch
  overlay.py      Annotationsebene (Vektorkacheln, LOD, Hit-Test)
  vectortiles.py  persistente PNG-Pyramide neben dem Slide (Manifest, LRU)
  sources.py      Backend-Factory, OME-TIFF via tifffile+zarr
  svs.py          nativer Aperio-SVS-Reader
  qptiff.py       nativer QPTIFF-Reader (Kanäle = Pyramiden)
  cloupe.py       10x-Loupe-Reader (Projektionen und Tracks)
  annotations.py  Set-/Objektmodell, GeoJSON, binärer Cache
  wkbio.py        WKB ↔ GeoJSON-Koordinaten für den parquet-Cache
  loader.py       Worker-Pool, Kachelauslieferung an den GUI-Thread
  cache.py        LRU: QPixmap (GUI) und dekodiertes ndarray (Worker)
  profile.py      Hardware-Probe → Pipeline-Parameter
  extensions/     Erweiterungs-Framework + Pixel Classifier
```

Kerninvariante: Worker arbeiten ausschließlich mit `numpy`; jeder `QPixmap` und
jeder Widget-Zugriff erfolgen im GUI-Thread. Jede Kachelanfrage trägt
`generation` (Slide-/Kanal-Identität) und `epoch` (View-Zustand), sodass veraltete
Ergebnisse verworfen werden, bevor eine Pixmap erzeugt wird.

## Lizenz & Attribution

Apache-2.0, siehe [LICENSE](LICENSE).

Apache-2.0 verlangt die Beibehaltung des Copyrights sowie der `LICENSE`- und
[NOTICE](NOTICE)-Hinweise bei der Weitergabe von SlideViewer oder abgeleiteten
Werken in Quelltext- oder Binärform. Wenn Sie SlideViewer in Forschung, einem
Produkt oder einem öffentlichen Projekt nutzen, nennen Sie bitte:

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

Zitationsmetadaten stehen in [CITATION.cff](CITATION.cff).

Drittanbieter-Komponenten und ihre Lizenzen sind in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) aufgeführt.
