# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="SlideViewer startup splash" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | [中文](README.zh.md) | **Español** | [Deutsch](README.de.md) | [Français](README.fr.md) | [Português](README.pt.md) | [日本語](README.ja.md)

**SlideViewer es un visor ligero de código abierto de imágenes de portaobjetos
completos (WSI) para histología y patología digital, escrito en Python + PySide6.**

¿Buscas un **visor de histología en Python**, un **visor de whole-slide images
en Python**, un **visor de SVS / OME-TIFF / QPTIFF** o una **alternativa sin
OpenSlide / estilo QuPath** para navegar y anotar portaobjetos de patología?
SlideViewer lee portaobjetos piramidales con sus propios lectores nativos (sin
OpenSlide), representa cientos de miles de anotaciones celulares como mosaicos
de imagen pregenerados, soporta sidecars QuPath/GeoJSON e incluye un
**Pixel Classifier** integrado (entrenamiento por ejemplos). Funciona en
Windows y Linux; puede empaquetarse como un único `.exe` portátil.

**Palabras clave:** visor WSI en Python, whole-slide imaging, visor de
histología, histopatología, patología digital, visor de imágenes de patología,
visor de bioimágenes, microscopía, Aperio SVS, OME-TIFF, HEST, QPTIFF,
10x Genomics Loupe / cloupe, QuPath GeoJSON, alternativa a OpenSlide, PySide6,
Qt, mosaicos vectoriales.

---

## Demostración

![SlideViewer — inicio: pantalla de bienvenida, carga y flujo de trabajo GUI](docs/images/demo-startup.gif)

*Inicio completo: pantalla animada → carga → disolución suave en la GUI →
zoom, desplazamiento y selección de una célula (vectores precargados en cada paso).*

> Las imágenes de demostración muestran la muestra `INT10` de HEST-1k
> (MahmoodLab, CC BY-NC-SA 4.0) — atribución y licencia en
> [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md). Estos medios son
> obras derivadas no comerciales y no están cubiertos por la licencia
> Apache-2.0 del código fuente.

## Funciones

- **Idiomas de la interfaz:** inglés, ruso, chino y español: cambie en vivo en
  **Ver → Idioma** (la elección se guarda en QSettings).
- **Formatos:** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF,
  TIFF piramidal HEST), `.qptiff` (fluorescencia multicanal), `.png/.jpg/.bmp`,
  `.cloupe` (proyecciones 10x Loupe como escenas de puntos).
- **Renderizado:** mosaicos de 256 px, LOD, placeholders de niveles cacheados,
  prefetch, reducción DWT para JPEG2000, perfil adaptativo del hardware. El LOD
  de anotaciones es una **segunda imagen de mosaicos**: la primera vez que se
  abre un portaobjetos con anotaciones sidecar, la geometría se rasteriza una
  vez en una pirámide persistente `<slide>.vectiles/` sobre la misma rejilla
  que la imagen base — carpetas `L<n>` y `<tx>_<ty>.png` para cada mosaico
  `256 × downsample` (más 4 px transparentes de margen para no recortar
  objetos en los bordes). Cada mosaico se guarda a 2× (512 px), así la capa
  nunca es más borrosa que la imagen. `manifest.json` guarda portaobjetos,
  sidecar, estilo, niveles, recuento de archivos por nivel y niveles completos;
  al reabrir los PNG solo se leen y decodifican a una caché LRU — sin
  rasterizar geometría. Un PNG perdido de un nivel terminado se detecta por el
  recuento y se regenera en segundo plano. La caché solo se reconstruye cuando
  cambia el contenido de las anotaciones (hash del sidecar), no sus metadatos:
  guardar sin cambios o reabrir `.cloupe` ya no borra la pirámide. Si la
  carpeta junto al portaobjetos no permite escritura, la caché va a
  `CacheLocation`. Sin sidecar (o antes de guardar cambios) la capa se dibuja
  con mosaicos en vivo. Editar no borra la capa: las celdas afectadas se marcan
  como stale, el bitmap antiguo las sigue cubriendo y una reconstrucción en
  segundo plano lo reemplaza. La geometría es la fuente de verdad: clic y hover
  se calculan sobre ella en cualquier zoom; el ráster solo se muestra. Una capa
  densa (10⁵ objetos) no congela el zoom. `View → Overview annotations`
  cambia la vista general: «Solo vectores» (por defecto), «Mapa de facciones»
  y «Mapa + vectores». El mapa es opcional: la ocupación se calcula en una
  rejilla de ~2 px de pantalla, cada celda pertenece a la clase dominante y
  solo se dibujan contornos finos; los conjuntos `clu:` quedan fuera. Por
  encima del rango del mapa funcionan marcadores de grupo (rejilla ~96 px).
  El mapa y los grupos son sintéticos: no van al sidecar, undo ni exportación.
- **Anotaciones:** conjuntos con jerarquía DAG, relación many-to-many, sidecar
  GeoJSON + caché binaria (parquet/WKB), importación COCO y QuPath.
- **Herramientas:** Select / Move / Point / Rectangle / Ellipse / Line /
  Polygon, undo, arrastre de objetos, tarjeta inspectora, menú contextual.
  Ver y editar están separados: en Select el ratón solo desplaza y selecciona;
  solo la herramienta Move (`T`) mueve objetos; las flechas en Move desplazan
  1 px (Shift: 10).
- **Espacio de trabajo:** pestañas de portaobjetos, activity bar, panel Output,
  minimapa, paleta de comandos, split-view, telemetría del cursor (µm, RGB),
  pantalla de inicio animada.
- **Extensiones:** framework integrado; Pixel Classifier (entrenamiento por
  ejemplos: clases y modelo se guardan junto al portaobjetos y se restauran al
  abrir; captura al conjunto `pc:`, superposición en vivo y entrenamiento en
  segundo plano; predicciones para el nivel seleccionado / área visible /
  objeto seleccionado; una nueva ejecución reemplaza el resultado anterior y se
  deshace en un paso).

## Instalación

Los usuarios de Windows pueden descargar el ejecutable portátil `SlideViewer.exe` desde [GitHub Releases](https://github.com/ounme/slideviewer/releases/latest). Requiere Python 3.10+ (probado en 3.12). Instalación rápida desde PyPI:

```bash
pip install slideviewer-wsi
# o instalación aislada:
pipx install slideviewer-wsi
slideviewer [slide]
```

Desde el código fuente:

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

`requirements.txt` incluye las dependencias del visor y de los scripts de
importación. Para instalar como paquete:

```powershell
pip install -e ".[data,dev]"
```

## Ejecución

```powershell
python SlideViewer.py [slide]
# o
python -m slideviewer [slide]
# o, tras pip install -e .
slideviewer [slide]
```

También puedes arrastrar un portaobjetos a la ventana. Las anotaciones sidecar
(`<slide>.annotations.json`) se cargan automáticamente si están junto al
portaobjetos.

## Atajos de teclado

| Teclas | Acción |
|---|---|
| `Ctrl+O` | Abrir portaobjetos |
| `Ctrl+Shift+O` | Abrir `.cloupe` / proyección |
| `Ctrl+0` / `Ctrl+1` | Ajustar / 100% (1 px del portaobjetos = 1 px de pantalla) |
| `Ctrl+2` | Split-view (segundo panel sincronizado) |
| `Ctrl+Shift+P` | Abrir portaobjetos en el segundo panel |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / doble clic | Cerrar polígono |
| `Esc` | Cancelar borrador / volver a Select |
| `Ctrl+Z` | Undo (añadir / borrar / mover) |
| `Ctrl+S` | Guardar sidecar (JSON + caché binaria) |
| `A` | Mostrar/ocultar anotaciones |
| `F3` / `Shift+F3` | Siguiente / anterior objeto |
| `M` | Minimapa |
| `Ctrl+K` | Paleta de comandos |
| `Ctrl+Shift+B` | Brillo / Contraste / Gamma |
| `` Ctrl+` `` | Panel Output |

## Anotaciones

El formato canónico es `<slide>.annotations.json`:

- `sets` — registro de conjuntos: `id`, `name`, `color`, `parents` (DAG),
  `alpha`, `properties` (p. ej. genes marcadores de un clúster);
- `features` — objetos GeoJSON con `properties.sets` (many-to-many),
  `properties.classification` (compatible con QuPath), `source`, `confidence`;
- las coordenadas siempre son píxeles level-0.

Junto a él se escriben `<slide>.annotations.bin` (parquet: geometría WKB +
registro de conjuntos en metadatos) y `<slide>.annotations.props.json`. El JSON
es la fuente de verdad; la caché se usa mientras no sea más antigua que el
JSON. Una caché corrupta se ignora.

## Scripts

| Script | Propósito |
|---|---|
| `fetch_hest.py` | descargar muestras HEST-1k (requiere token HF) |
| `import_hest.py` | polígonos CellViT + spots Visium → sidecar |
| `import_hest_xenium.py` | células Xenium → clústeres de expresión |
| `import_xenium.py` | 10x Xenium → sidecar por alineación afín |
| `import_monusac.py` | MoNuSAC parquet → PNG + sidecar |
| `annotate_clusters.py` | marcadores y composición de clústeres en propiedades |
| `make_midog_annotations.py` | COCO (MIDOG++) → sidecar |
| `export_tiles.py` | dataset: mosaicos, máscaras uint16, COCO, manifest |
| `make_test_slide.py` | OME-TIFF sintético para pruebas |
| `bench_view.py` | benchmark de renderizado (offscreen) |

La metodología de entrenamiento está en [TRAINING.md](TRAINING.md).

## Pruebas

```bash
python tests/smoke_test.py     # ejecutor independiente
python -m pytest               # las mismas comprobaciones con pytest
python -m pytest -m "not data" # comprobaciones que no necesitan portaobjetos
```

Las pruebas se ejecutan offscreen (`QT_QPA_PLATFORM=offscreen`). Algunas
comprobaciones necesitan archivos en `test_data/` y llevan la marca `data`; sin
archivos se omiten; el conjunto base se genera con
`python scripts/make_test_slide.py`. QSettings se redirige a un INI temporal
durante la ejecución y se limpia antes de cada comprobación.

## Compilación (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # un único archivo portátil dist\SlideViewer.exe
.\scripts\build_exe.ps1            # carpeta dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # carpeta + dist\SlideViewer-win64.zip
```

`-OneFile` es lo más cómodo para compartir: genera un solo
`dist\SlideViewer.exe` que se abre con doble clic (se descomprime a una carpeta
temporal al iniciar). En la variante onedir hay que copiar toda la carpeta
`dist/SlideViewer`. La carpeta intermedia `build/` se borra tras compilar.
Instala PyInstaller con
`.\.venv\Scripts\python.exe -m pip install pyinstaller`.

## Arquitectura

```
slideviewer/
  app.py          creación de QApplication y tema
  splash.py       pantalla de inicio animada
  icon.py         icono de la aplicación (lente QPainter del splash)
  titlebar.py     barra de título oscura sin marco + menú integrado
  mainwindow.py   ventana: menús, barras, barra de estado, drag & drop
  ui/             mixins de ventana: documents (pestañas), sidebar, object_card, editing
  viewport.py     render de pirámide, zoom/pan, prefetch
  overlay.py      capa de anotaciones (mosaicos vectoriales, LOD, hit-test)
  vectortiles.py  pirámide PNG persistente junto al portaobjetos (manifest, LRU)
  sources.py      fábrica de backends, OME-TIFF mediante tifffile+zarr
  svs.py          lector nativo Aperio SVS
  qptiff.py       lector nativo QPTIFF (canales = pirámides)
  cloupe.py       lector 10x Loupe (proyecciones y trazas)
  annotations.py  modelo de conjuntos/objetos, GeoJSON, caché binaria
  wkbio.py        coordenadas WKB ↔ GeoJSON para la caché parquet
  loader.py       pool de workers, entrega de mosaicos al hilo GUI
  cache.py        LRU: QPixmap (GUI) y ndarray decodificado (workers)
  profile.py      sondeo del hardware → parámetros del pipeline
  extensions/     framework de extensiones + Pixel Classifier
```

Invariante clave: los workers solo usan `numpy`; todos los `QPixmap` y accesos
a widgets ocurren en el hilo GUI. Cada petición de mosaico lleva `generation`
(identidad de portaobjetos/canal) y `epoch` (estado de vista), de modo que los
resultados obsoletos se descartan antes de crear el pixmap.

## Licencia y atribución

Apache-2.0, ver [LICENSE](LICENSE).

Apache-2.0 exige conservar los avisos de copyright, `LICENSE` y
[NOTICE](NOTICE) al redistribuir SlideViewer o trabajos derivados en forma de
código fuente o binaria. Si usas SlideViewer en investigación, un producto o un
proyecto público, por favor acredita:

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

Los metadatos de cita están en [CITATION.cff](CITATION.cff).

Los componentes de terceros y sus licencias se listan en [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
