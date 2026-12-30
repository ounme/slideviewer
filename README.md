# SlideViewer

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)

**SlideViewer — lightweight open-source whole-slide image (WSI) viewer for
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

Лёгкий просмотрщик whole-slide изображений (WSI) для гистологии на Python +
PySide6. Читает пирамидные слайды собственными ридерами (без OpenSlide),
показывает миллионы клеток как интерактивный слой разметки и готовит
обучающие датасеты для ML.

## Возможности

- **Форматы:** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF,
  пирамидные TIFF HEST), `.qptiff` (многоканальная флуоресценция),
  `.png/.jpg/.bmp`, `.cloupe` (проекции 10x Loupe как сцена точек).
- **Рендер:** тайлы 256 px, LOD, плейсхолдеры из кэшированных уровней,
  префетч, DWT-reduction для JPEG2000, адаптивный профиль железа. LOD
  аннотаций — **второе тайловое изображение**: при первом открытии слайда с
  sidecar-аннотациями геометрия один раз растеризуется в постоянную
  пирамиду `<slide>.vectiles/` ровно по сетке базового изображения —
  каталог `L<n>` и PNG `<tx>_<ty>.png` на каждый тайл `256 × downsample`
  (плюс прозрачные поля 4 px, чтобы объекты на границе не обрезались).
  Тайл хранится в 2× разрешении (512 px), поэтому слой нигде не мягче самой
  картинки. `manifest.json` фиксирует слайд, sidecar, стиль, уровни, число
  файлов на уровень и готовые уровни; при повторном открытии PNG только
  читаются и декодируются в LRU-кэш — растеризации геометрии нет вовсе.
  Пропавший PNG готового уровня (удалён вручную, обрезан при копировании)
  замечается по счётчику и дособирается в фоне, а не остаётся дырой. Кэш
  пересобирается лишь при изменении содержимого аннотаций (хэш sidecar), а
  не его метаданных: no-op сохранение и повторное открытие `.cloupe` больше
  не обнуляют пирамиду. Пока она пишется, работают прежние пути (полосы 1024 px и
  детальный пояс), а сборка идёт в простое: видимый уровень, затем обзорная
  база, грубые уровни и только потом дорогой уровень 0. Каждый уровень
  растеризуется из геометрии с теми же правилами штриха, что и живой слой,
  поэтому переход с живых тайлов на диск не меняет вид. Если каталог
  рядом со слайдом недоступен для записи, кэш уходит в `CacheLocation`.
  Без sidecar (или до сохранения правок) слой рисуется живыми тайлами:
  обзор — 1024-px полосы на шаг зума ×2, деталь — та же сетка, что у
  изображения; точки штампуются покадрово с постоянным экранным радиусом.
  Правка не обнуляет слой: затронутые ячейки помечаются stale, старый
  битмап продолжает их закрывать, а фоновая сборка подменяет его новым —
  перехода между растром и вектором не видно. Геометрия остаётся
  источником истины: клик и наведение считаются по ней на любом масштабе,
  растр — только отображение. Плотный слой (10⁵ объектов) не подвешивает
  зум. `View → Overview annotations` переключает обзор: «Только векторы»
  (по умолчанию), «Карта фракций» и «Карта + векторы».
  Карта — опция: занятость считается по сетке ~2 экранных px, каждая
  ячейка достаётся доминирующему классу (цвета не смешиваются в грязь),
  а рисуются только тонкие контуры — там, где фракции соприкасаются, и по
  краю размеченной ткани. Заливки нет, поэтому ткань остаётся основным
  изображением; `clu:`-сеты (экспрессионные кластеры спотов) в карту не
  входят. Клик по области фракции выделяет её и открывает список локальных
  членов, пунктирная рамка держится по точным границам объектов, а при
  приближении внутри появляются сами фрагменты. В режиме карты выше её
  диапазона работают маркеры-группы: сетка ~96 px на экране (уровни ×2),
  маркер растёт с числом членов, без подписи. В «Только векторы»
  синтетической группировки нет: клик выбирает настоящий объект под
  курсором (или ничего), а переключение в этот режим снимает выделенную
  группу. Ссылка «zoom» у строки
  приближает к объекту; `View → Auto-zoom from group list` включает
  приближение по обычному клику (по умолчанию выключено). Карта и группы
  синтетические — в sidecar, undo и экспорт не попадают, а рисуются только
  у слоёв с пространственным индексом (>512 объектов).
- **Аннотации:** именованные сеты с DAG-иерархией, many-to-many,
  GeoJSON-sidecar + бинарный кэш (parquet/WKB), импорт COCO и QuPath.
- **Инструменты:** Select / Move / Point / Rectangle / Ellipse / Line /
  Polygon, undo, перенос объектов, карточка-инспектор, контекстное меню.
  Просмотр и правка разделены: в Select мышь только панорамирует и
  выделяет, двигает объекты только инструмент Move (клавиша `T`),
  стрелки в Move сдвигают выбранный объект на 1 px (Shift — на 10).
- **Рабочее место:** вкладки слайдов, activity bar, панель Output,
  миникарта, палитра команд, split-view, телеметрия курсора (µm, RGB),
  анимированная стартовая заставка.
- **Расширения:** встроенный фреймворк; Pixel Classifier (train-by-example:
  классы и обученная модель сохраняются рядом со слайдом и
  восстанавливаются при открытии; capture в набор `pc:`, live-overlay и
  обучение — в фоне, создание аннотаций на выбранном уровне / видимой
  области / выделенном объекте, повторный запуск заменяет прошлый
  результат и отменяется одним шагом).

## Установка

Нужен Python 3.10+ (проверено на 3.12).

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`requirements.txt` включает зависимости приложения и скриптов импорта.
Для установки как пакета:

```powershell
pip install -e ".[data,dev]"
```

## Запуск

```powershell
python SlideViewer.py [slide]
# или
python -m slideviewer [slide]
# или, после pip install -e .
slideviewer [slide]
```

Слайд можно перетащить в окно. Sidecar-аннотации
(`<slide>.annotations.json`) открываются автоматически, если лежат рядом.

## Горячие клавиши

| Клавиши | Действие |
|---|---|
| `Ctrl+O` | Открыть слайд |
| `Ctrl+Shift+O` | Открыть `.cloupe` / проекцию |
| `Ctrl+0` / `Ctrl+1` | Fit / 100% (1 px слайда = 1 px экрана) |
| `Ctrl+2` | Split-view (второй синхронизированный пан) |
| `Ctrl+Shift+P` | Открыть слайд во втором панe |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / двойной клик | Замкнуть полигон |
| `Esc` | Отменить черновик / вернуться в Select |
| `Ctrl+Z` | Undo (add / delete / move) |
| `Ctrl+S` | Сохранить sidecar (JSON + binary cache) |
| `A` | Показать/скрыть аннотации |
| `F3` / `Shift+F3` | Следующий / предыдущий объект |
| `M` | Миникарта |
| `Ctrl+K` | Палитра команд |
| `Ctrl+Shift+B` | Brightness / Contrast / Gamma |
| `` Ctrl+` `` | Панель Output |

## Аннотации

Канонический формат — `<slide>.annotations.json`:

- `sets` — реестр сетов: `id`, `name`, `color`, `parents` (DAG), `alpha`,
  `properties` (например, маркерные гены кластера);
- `features` — объекты GeoJSON с `properties.sets` (many-to-many),
  `properties.classification` (совместимость с QuPath), `source`,
  `confidence`;
- координаты всегда в пикселях level-0.

Рядом пишется кэш `<slide>.annotations.bin` (parquet: WKB-геометрия +
реестр сетов в метаданных) и `<slide>.annotations.props.json`. JSON остаётся
источником истины; кэш используется, пока он не старше JSON. Повреждённый
кэш игнорируется.

## Скрипты

| Скрипт | Назначение |
|---|---|
| `fetch_hest.py` | скачать сэмплы HEST-1k (нужен HF-токен) |
| `import_hest.py` | CellViT-полигоны + Visium-споты → sidecar |
| `import_hest_xenium.py` | Xenium-клетки → кластеры по экспрессии |
| `import_xenium.py` | 10x Xenium → sidecar по аффинному выравниванию |
| `import_monusac.py` | MoNuSAC parquet → PNG + sidecar (две оси сетов) |
| `annotate_clusters.py` | маркеры и состав кластеров в свойства сетов |
| `make_midog_annotations.py` | COCO (MIDOG++) → sidecar |
| `export_tiles.py` | датасет: тайлы, uint16-маски, COCO, manifest |
| `make_test_slide.py` | синтетический OME-TIFF для тестов |
| `bench_view.py` | бенчмарк рендера (offscreen) |

Методология обучения — в [TRAINING.md](TRAINING.md).

## Тесты

```powershell
python tests/smoke_test.py     # автономный раннер
python -m pytest               # то же самое через pytest
python -m pytest -m "not data" # только проверки без слайда
```

Тесты работают offscreen (`QT_QPA_PLATFORM=offscreen`). Часть проверок
требует файлов из `test_data/` и помечена маркером `data`: без файлов они
пропускаются; базовый набор создаёт `python scripts/make_test_slide.py`.
QSettings на время прогона перенаправляется в временный INI-файл и
очищается перед каждой проверкой, поэтому тесты не зависят от порядка.

## Сборка (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # один переносимый файл dist\SlideViewer.exe
.\scripts\build_exe.ps1            # папка dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # то же + dist\SlideViewer-win64.zip
```

Для передачи другому человеку удобнее `-OneFile`: получается один
`dist\SlideViewer.exe`, который запускается двойным кликом (при старте
распаковывается во временную папку). В onedir-варианте переносить нужно всю
папку `dist/SlideViewer` целиком. Промежуточная папка `build/` после сборки
удаляется — её `build/SlideViewer/SlideViewer.exe` не является готовым
приложением. PyInstaller ставится через
`.\.venv\Scripts\python.exe -m pip install pyinstaller`; Qt-плагины он
подхватывает автоматически.

## Архитектура

```
slideviewer/
  app.py          создание QApplication и тема
  splash.py       анимированная стартовая заставка
  icon.py         иконка приложения (QPainter-лэнс из заставки)
  titlebar.py     кастомный тёмный title bar + встроенное меню (frameless)
  mainwindow.py   окно: меню, тулбары, статус бар, drag & drop
  ui/             миксины окна: documents (табы), sidebar, object_card, editing
  viewport.py     рендер пирамиды, зум/пан, префетч
  overlay.py      слой аннотаций (вектор-тайлы, LOD, hit-test)
  vectortiles.py  постоянная пирамида PNG рядом со слайдом (manifest, LRU)
  sources.py      фабрика бэкендов, OME-TIFF через tifffile+zarr
  svs.py          собственный ридер Aperio SVS
  qptiff.py       собственный ридер QPTIFF (каналы = пирамиды)
  cloupe.py       ридер 10x Loupe (проекции и треки)
  annotations.py  модель сетов/объектов, GeoJSON, бинарный кэш
  wkbio.py        WKB ↔ GeoJSON-координаты для parquet-кэша
  loader.py       пул воркеров, доставка тайлов в GUI-поток
  cache.py        LRU: QPixmap (GUI) и decoded ndarray (воркеры)
  profile.py      замер железа → параметры пайплайна
  extensions/     фреймворк расширений + Pixel Classifier
```

Ключевой инвариант: воркеры работают только с `numpy`, все `QPixmap` и
любые обращения к виджетам — в GUI-потоке. Каждый запрос тайла несёт
`generation` (идентичность слайда/канала) и `epoch` (состояние вида), поэтому
устаревшие результаты отбрасываются до создания pixmap.

## Лицензия

Apache-2.0, см. [LICENSE](LICENSE).
