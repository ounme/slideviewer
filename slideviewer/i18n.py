"""Lightweight interface translations (English, Russian, Chinese, Spanish).

Strings in the UI are written in English and passed through :func:`tr`.
Translations live in plain Python dictionaries keyed by the English source
string, so missing entries safely fall back to English and the catalog needs
no external ``.qm``/``lrelease`` toolchain (and works inside the frozen exe).

The selected language is stored in ``QSettings`` under ``ui/language``.
"""

from __future__ import annotations

from PySide6.QtCore import QSettings

DEFAULT_LANGUAGE = "en"

#: (code, native display name) in menu order.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("ru", "Русский"),
    ("zh", "中文"),
    ("es", "Español"),
)

_CODES = {code for code, _label in LANGUAGES}
_current = DEFAULT_LANGUAGE


def language() -> str:
    """Return the active language code."""
    return _current


def normalize_language(code: str | None) -> str:
    code = (code or "").strip().lower()
    if code.startswith("zh"):
        return "zh"
    if code in _CODES:
        return code
    return DEFAULT_LANGUAGE


def load_language() -> str:
    """Load the saved language (called once after QApplication exists)."""
    global _current
    try:
        saved = QSettings().value("ui/language", DEFAULT_LANGUAGE, type=str)
    except Exception:
        saved = DEFAULT_LANGUAGE
    _current = normalize_language(saved)
    return _current


def set_language(code: str, persist: bool = True) -> str:
    """Set the active language and persist it in QSettings."""
    global _current
    new = normalize_language(code)
    _current = new
    if persist:
        try:
            QSettings().setValue("ui/language", new)
        except Exception:
            pass
    return new


def tr(text: str, **kwargs) -> str:
    """Translate *text* for the active language.

    ``kwargs`` are substituted with ``str.format`` when provided.  Unknown
    strings simply return the English source.
    """
    table = _CATALOG.get(_current)
    out = table.get(text, text) if table else text
    if kwargs:
        try:
            out = out.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            # A malformed translation must never crash the UI.
            pass
    return out


# ---------------------------------------------------------------------------
# Catalogs
# ---------------------------------------------------------------------------

_RU = {
    # menus
    "&File": "&Файл",
    "&Edit": "&Правка",
    "&View": "&Вид",
    "&Overview annotations": "&Обзор аннотаций",
    "&Language": "&Язык",
    # actions + status tips
    "&Open…": "&Открыть…",
    "Open a whole-slide image": "Открыть изображение целого слайда",
    "Open Cloupe/&Projection…": "Открыть Cloupe/&проекцию…",
    "Open a 10x Loupe (.cloupe) file as a projection scene":
        "Открыть файл 10x Loupe (.cloupe) как сцену проекции",
    "&Close": "&Закрыть",
    "Close the current slide": "Закрыть текущий слайд",
    "E&xit": "В&ыход",
    "Zoom &In": "Прибли&зить",
    "Zoom &Out": "Отда&лить",
    "Zoom to &Fit": "Вписать в &окно",
    "Fit the whole slide in the window": "Вписать весь слайд в окно",
    "&100% (Actual Pixels)": "&100% (реальные пиксели)",
    "One level-0 slide pixel per screen pixel":
        "Один пиксель слайда уровня 0 на пиксель экрана",
    "A&nnotations": "А&ннотации",
    "Toggle the annotation overlay": "Показать или скрыть слой аннотаций",
    "Next &annotation": "Следующая &аннотация",
    "Center the view on the next annotated object":
        "Центрировать вид на следующем аннотированном объекте",
    "Pre&vious annotation": "&Предыдущая аннотация",
    "&Auto-zoom from group list": "&Автоприближение из списка группы",
    "Clicking a group member zooms to it (otherwise use its zoom link)":
        "Клик по элементу группы приближает к нему (иначе используйте ссылку «zoom»)",
    "&Vectors": "&Векторы",
    "Draw the annotations themselves (tiled, the default)":
        "Рисовать сами аннотации (плитками, по умолчанию)",
    "Faction &map": "&Карта фракций",
    "Synthetic tissue factions; individual vectors stay hidden":
        "Синтетические фракции ткани; отдельные векторы скрыты",
    "Map + &vectors": "Карта + &векторы",
    "Faction map plus the annotation vectors on top":
        "Карта фракций плюс векторы аннотаций поверх",
    "S&plit view": "&Разделить экран",
    "Second synchronized pane — compare slides or two labelings":
        "Вторая синхронизированная панель — сравнение слайдов или двух разметок",
    "&Link pan/zoom": "&Связать панораму/масштаб",
    "Synchronize pan and zoom between the panes":
        "Синхронизировать панораму и масштаб между панелями",
    "Open in second &pane…": "Открыть во &второй панели…",
    "Open another slide in the second pane (independent compare)":
        "Открыть другой слайд во второй панели (независимое сравнение)",
    "M&inimap": "&Миникарта",
    "Overview inset with the visible-area frame":
        "Врезка обзора с рамкой видимой области",
    "Command &palette": "Командная &палитра",
    "Fuzzy access to every command": "Быстрый нечёткий доступ ко всем командам",
    "Bright&ness / Contrast…": "Яр&кость / контраст…",
    "Display brightness/contrast/gamma": "Яркость/контраст/гамма отображения",
    "Export annotations (QuPath GeoJSON)…": "Экспорт аннотаций (QuPath GeoJSON)…",
    "GeoJSON with QuPath-style classification blocks":
        "GeoJSON с блоками классификации в стиле QuPath",
    "&Import annotations (GeoJSON)…": "&Импорт аннотаций (GeoJSON)…",
    "Import GeoJSON; QuPath classifications become sets":
        "Импорт GeoJSON; классификации QuPath становятся наборами",
    "&Save annotations": "&Сохранить аннотации",
    "Write the sidecar (JSON + binary cache)":
        "Записать sidecar (JSON + бинарный кэш)",
    "&Undo annotation": "&Отменить действие с аннотацией",
    "Remove the last drawn object": "Удалить последний нарисованный объект",
    "&Select": "&Выбор",
    "Navigate and inspect (Esc)": "Навигация и просмотр (Esc)",
    "&Move object": "&Перемещение объекта",
    "Drag an annotation to move it; drag empty space to pan; arrow keys nudge the selection":
        "Перетаскивайте аннотацию для перемещения; пустое место — панорама; стрелки сдвигают выделение",
    "&Rectangle": "&Прямоугольник",
    "Press-drag-release to draw": "Нажмите, перетащите и отпустите, чтобы нарисовать",
    "&Ellipse": "&Эллипс",
    "&Line": "&Линия",
    "&Polygon": "&Полигон",
    "Click vertices, Enter or double-click closes, Esc cancels":
        "Кликайте по вершинам; Enter или двойной клик замыкает; Esc отменяет",
    "P&oint": "&Точка",
    "Click to place a point object": "Кликните, чтобы поставить точечный объект",
    # toolbar / status labels
    "Channels": "Каналы",
    "Color by:": "Цвет по:",
    "Annotate": "Разметка",
    "Set:": "Набор:",
    "Select": "Выбор",
    "Move object": "Перемещение",
    "Point": "Точка",
    "Polygon": "Полигон",
    "Rectangle": "Прямоугольник",
    "Ellipse": "Эллипс",
    "Line": "Линия",
    "untitled": "без имени",
    # dialogs / messages
    "Open slide": "Открыть слайд",
    "Open cloupe projection": "Открыть проекцию cloupe",
    "Open slide in second pane": "Открыть слайд во второй панели",
    "All supported": "Все поддерживаемые",
    "Slide files": "Файлы слайдов",
    "Loupe": "Loupe",
    "Loupe files": "Файлы Loupe",
    "All files": "Все файлы",
    "GeoJSON files": "Файлы GeoJSON",
    "File not found: {path}": "Файл не найден: {path}",
    "Could not open slide": "Не удалось открыть слайд",
    "Could not open cloupe": "Не удалось открыть cloupe",
    "Reading slide": "Чтение слайда",
    "Loading annotations": "Загрузка аннотаций",
    "Decoding tiles": "Декодирование плиток",
    "Opening file": "Открытие файла",
    "Loading slide…": "Загрузка слайда…",
    "{name} (projection)": "{name} (проекция)",
    "{name} (proj)": "{name} (проекц.)",
    "{name} — {cells} cells, {sets} sets":
        "{name} — ячеек: {cells}, наборов: {sets}",
    "Annotation sidecar ignored: {error}": "Sidecar аннотаций пропущен: {error}",
    "Composite (first 3 channels)": "Композит (первые 3 канала)",
    "No annotations": "Нет аннотаций",
    "annotation {index}/{total}": "аннотация {index}/{total}",
    "Open a slide first": "Сначала откройте слайд",
    "Second pane: {error}": "Вторая панель: {error}",
    "No slide": "Нет слайда",
    "mpp n/a": "мкм/пикс н/д",
    "{w}×{h} px (level 0)": "{w}×{h} пикс (уровень 0)",
    "{mpp} µm/px (≈{mag}×)": "{mpp} мкм/пикс (≈{mag}×)",
    "zoom {percent}%": "масштаб {percent}%",
    "level {current}/{total} · {stats}": "уровень {current}/{total} · {stats}",
    "annotations: {n}": "аннотации: {n}",
    "Extension {name} failed: {error}": "Расширение {name}: ошибка — {error}",
    # window chrome
    "Minimize": "Свернуть",
    "Maximize": "Развернуть",
    "Restore": "Восстановить",
    "Close": "Закрыть",
    "Type a command…": "Введите команду…",
    "Color by: {track}": "Цвет по: {track}",
    "Brightness / Contrast": "Яркость / Контраст",
    "Brightness": "Яркость",
    "Contrast": "Контраст",
    "Gamma": "Гамма",
    "Reset": "Сброс",
    # splash
    "Initializing workspace": "Инициализация рабочей среды",
    "Opening slide": "Открытие слайда",
    "Ready": "Готово",
    "Whole-slide imaging studio": "Студия панорамных изображений",
    "STARTING UP": "ЗАПУСК",
    # documents
    "{n} tile(s) could not be decoded — showing placeholders (see Output for details)":
        "Не удалось декодировать плиток: {n} — показаны заглушки (подробности в панели «Вывод»)",
    "tile decode errors: {n}": "ошибки декодирования плиток: {n}",
    "Vector tiles ready: {total}": "Векторные плитки готовы: {total}",
    "Rendering vector tiles: {done}/{total}":
        "Рендеринг векторных плиток: {done}/{total}",
    # editing / undo / persistence
    "user set {n}": "набор пользователя {n}",
    "Tissue": "Ткань",
    "Background": "Фон",
    "class {n}": "класс {n}",
    "<new user set…>": "<новый пользовательский набор…>",
    "annotated {id} → {name}": "добавлена аннотация {id} → {name}",
    "undo belongs to another tab": "отмена относится к другой вкладке",
    "removed {id}": "удалено: {id}",
    "removed {count} classifier polygons":
        "удалено полигонов классификатора: {count}",
    "restored {id}": "восстановлено: {id}",
    "move of {id} undone": "перемещение {id} отменено",
    "Could not save annotations": "Не удалось сохранить аннотации",
    "saved {count} objects → {file}": "сохранено объектов: {count} → {file}",
    "No annotations to export": "Нет аннотаций для экспорта",
    "Export QuPath GeoJSON": "Экспорт QuPath GeoJSON",
    "Could not export GeoJSON": "Не удалось экспортировать GeoJSON",
    "exported {count} objects": "экспортировано объектов: {count}",
    "Import GeoJSON": "Импорт GeoJSON",
    "Could not import GeoJSON": "Не удалось импортировать GeoJSON",
    "imported {objects} objects, {sets} sets":
        "импортировано объектов: {objects}, наборов: {sets}",
    # object card
    "name (optional)": "имя (необязательно)",
    "comment…": "комментарий…",
    "Delete  (Del)": "Удалить  (Del)",
    "markers: {chips}": "маркеры: {chips}",
    "cells: {parts}": "клетки: {parts}",
    "{n} spots": "спотов: {n}",
    "mean counts {value}": "средн. счёт {value}",
    "top genes: {chips}": "топ-гены: {chips}",
    "annotation": "аннотация",
    "no details": "нет данных",
    "Group · {count} objects": "Группа · объектов: {count}",
    "Group · {name} · {count}": "Группа · {name} · {count}",
    "click a member to zoom in": "кликните по элементу, чтобы приблизить",
    'use the "zoom" link next to a member':
        "используйте ссылку «zoom» рядом с элементом",
    "overview cluster · {count} small objects · {hint}":
        "кластер обзора · мелких объектов: {count} · {hint}",
    "members": "элементы",
    "point": "точка",
    "zoom": "приблизить",
    "… and {count} more (zoom in and click a smaller cluster)":
        "… и ещё {count} (приблизьте и кликните по меньшему кластеру)",
    "deleted {id} (Ctrl+Z)": "удалено: {id} (Ctrl+Z)",
    "object": "объект",
    "Assign to set": "Назначить в набор",
    "Rename…": "Переименовать…",
    "Delete": "Удалить",
    "Rename annotation": "Переименовать аннотацию",
    "Name:": "Имя:",
    # sidebar
    "Annotation sets": "Наборы аннотаций",
    "Panel": "Панель",
    "Output": "Вывод",
    "&Output panel": "&Панель вывода",
    "SlideViewer ready": "SlideViewer готов к работе",
    "Sets": "Наборы",
    "Activity": "Активность",
    "Slides": "Слайды",
    "Annotations": "Аннотации",
    "Extensions": "Расширения",
    "Disable": "Отключить",
    "Enable": "Включить",
    # pixel classifier extension
    "Pixel Classifier": "Пиксельный классификатор",
    "Train-by-example tissue classification (QuPath-style): draw sample regions per class, train, watch the live overlay, convert to annotations. Classes and the trained model are saved next to the slide and restored on reopen.":
        "Классификация ткани по примерам (в стиле QuPath): рисуйте образцы для каждого класса, обучайте, смотрите живой оверлей и преобразуйте результат в аннотации. Классы и обученная модель сохраняются рядом со слайдом и восстанавливаются при повторном открытии.",
    "Pixel clf.": "Пикс. класс.",
    "Pixel Classifier enabled — add classes, draw samples, Train":
        "Пиксельный классификатор включён — добавьте классы, нарисуйте образцы, нажмите «Обучить»",
    "1) Add classes, activate one\n2) Draw rectangles on the slide as its samples\n3) Train, toggle the live overlay\n4) Create annotations from the classification\nClasses and the model are saved next to the slide.":
        "1) Добавьте классы и выберите нужный\n2) Нарисуйте прямоугольники на слайде как образцы\n3) Обучите и включите живой оверлей\n4) Создайте аннотации из классификации\nКлассы и модель сохраняются рядом со слайдом.",
    "Add class": "Добавить класс",
    "Capture: off": "Сбор: выкл",
    "Capture: on": "Сбор: вкл",
    "Train": "Обучить",
    "no model yet": "модели пока нет",
    "Live classification overlay": "Живой оверлей классификации",
    "Run on:": "Область:",
    "Visible view": "Видимая область",
    "Selected annotation": "Выделенная аннотация",
    "Whole level": "Весь уровень",
    "Level:": "Уровень:",
    "Min µm²:": "Мин. мкм²:",
    "Create annotations from classification":
        "Создать аннотации по классификации",
    "Point patch:": "Патч точки:",
    "Delete class": "Удалить класс",
    "Delete class '{name}' and its sample/result annotations?":
        "Удалить класс «{name}» и его образцы/результаты аннотаций?",
    "Pixel Classifier: keep at least one class":
        "Пиксельный классификатор: оставьте хотя бы один класс",
    "Pixel Classifier: deleted class '{name}'":
        "Пиксельный классификатор: класс «{name}» удалён",
    "restored model · {count} classes": "модель восстановлена · классов: {count}",
    "classes changed — retrain": "классы изменились — переобучите",
    "Draw regions for '{name}' (rectangle tool works best)":
        "Нарисуйте области для «{name}» (лучше всего подходит инструмент «Прямоугольник»)",
    "Pixel Classifier: open a slide first":
        "Пиксельный классификатор: сначала откройте слайд",
    "need samples for at least 2 classes (counts: {counts})":
        "нужны образцы минимум для 2 классов (количество: {counts})",
    "Pixel Classifier: not enough sample classes":
        "Пиксельный классификатор: недостаточно классов с образцами",
    "training on {pixels} pixels…": "обучение на {pixels} пикселях…",
    "training failed: {error}": "ошибка обучения: {error}",
    "classes changed during training — retrain":
        "классы изменились во время обучения — переобучите",
    "train acc {acc} · pixels/class {counts}":
        "точность {acc} · пикселей на класс {counts}",
    "Pixel Classifier trained ({acc} on samples)":
        "Пиксельный классификатор обучен ({acc} на образцах)",
    "Pixel Classifier: {text}": "Пиксельный классификатор: {text}",
    "Pixel Classifier: could not save state ({error})":
        "Пиксельный классификатор: не удалось сохранить состояние ({error})",
    "Pixel Classifier: no pyramid level available":
        "Пиксельный классификатор: нет доступного уровня пирамиды",
    "Pixel Classifier: mpp unknown — Min area is interpreted as px²":
        "Пиксельный классификатор: mpp неизвестен — минимальная площадь трактуется как px²",
    "Pixel Classifier: select an annotation first":
        "Пиксельный классификатор: сначала выделите аннотацию",
    "visible view": "видимая область",
    "selected annotation": "выделенная аннотация",
    "whole level": "весь уровень",
    "Pixel Classifier: {count} annotation polygons (level {level}, {where})":
        "Пиксельный классификатор: полигонов аннотаций — {count} (уровень {level}, {where})",
    # interop / wand / similar tissue / DZI / feature plot
    "&Wand": "&Волшебная палочка",
    "Click a tissue region to trace its outline":
        "Кликните по области ткани, чтобы обвести её контур",
    "Wand": "Палочка",
    "Wand: no tissue region found at click":
        "Палочка: в точке клика не найдена область ткани",
    "Export annotations (ASAP XML)…": "Экспорт аннотаций (ASAP XML)…",
    "ASAP XML with annotation groups": "ASAP XML с группами аннотаций",
    "Export annotations (Aperio ImageScope XML)…":
        "Экспорт аннотаций (Aperio ImageScope XML)…",
    "Aperio ImageScope XML with annotation groups":
        "Aperio ImageScope XML с группами аннотаций",
    "Export slide to Deep Zoom (DZI + viewer)…":
        "Экспорт слайда в Deep Zoom (DZI + просмотрщик)…",
    "Write a DZI pyramid and a browser viewer into a folder":
        "Записать пирамиду DZI и браузерный просмотрщик в папку",
    "&Import annotations (GeoJSON / XML)…": "&Импорт аннотаций (GeoJSON / XML)…",
    "Import GeoJSON or ASAP/Aperio XML annotations":
        "Импорт аннотаций GeoJSON или ASAP/Aperio XML",
    "Find similar &tissue": "Найти похожую &ткань",
    "Create an annotation set with regions matching the selected object or view centre":
        "Создать набор областей, похожих на выбранный объект или центр вида",
    "Import annotations (GeoJSON / XML)": "Импорт аннотаций (GeoJSON / XML)",
    "XML files": "Файлы XML",
    "Could not export XML": "Не удалось экспортировать XML",
    "Could not import annotations": "Не удалось импортировать аннотации",
    "Could not export DZI": "Не удалось экспортировать DZI",
    "Exporting DZI: {done}/{total}": "Экспорт DZI: {done}/{total}",
    "DZI exported to {path}": "DZI экспортирован в {path}",
    "Similar tissue: no matching regions found":
        "Похожая ткань: подходящие области не найдены",
    "Similar tissue {n}": "Похожая ткань {n}",
    "Similar tissue: added {count} regions in set '{name}'":
        "Похожая ткань: добавлено областей — {count} в набор «{name}»",
    "Feature plot": "График признаков",
    "Object-level morphometry scatter plot with rectangular gating: gate objects by area, perimeter, aspect ratio, vertex count or compactness and turn the gate into a new annotation set.":
        "Диаграмма рассеяния морфометрии объектов с прямоугольным гейтингом: отбирайте объекты по площади, периметру, соотношению сторон, числу вершин или компактности и превращайте гейт в новый набор аннотаций.",
    "Features": "Признаки",
    "Drag a rectangle on the plot to gate objects":
        "Нарисуйте прямоугольник на графике, чтобы отобрать объекты",
    "X axis:": "Ось X:",
    "Y axis:": "Ось Y:",
    "Area": "Площадь",
    "Perimeter": "Периметр",
    "Aspect ratio": "Соотношение сторон",
    "Vertices": "Вершины",
    "Compactness": "Компактность",
    "{n} objects in gate": "Объектов в гейте: {n}",
    "Create set from gate": "Создать набор из гейта",
    "Refresh": "Обновить",
    "Gate {n}": "Гейт {n}",
    "Feature plot: created set '{name}' ({count} objects)":
        "График признаков: создан набор «{name}» ({count} объектов)",
    "Computing features…": "Вычисление признаков…",
    "No annotation objects": "Нет объектов аннотаций",
    # minimap
    "no slide": "нет слайда",
}

_ZH = {
    "&File": "文件(&F)",
    "&Edit": "编辑(&E)",
    "&View": "视图(&V)",
    "&Overview annotations": "标注概览(&O)",
    "&Language": "语言(&L)",
    "&Open…": "打开(&O)…",
    "Open a whole-slide image": "打开全切片图像",
    "Open Cloupe/&Projection…": "打开 Cloupe/投影(&P)…",
    "Open a 10x Loupe (.cloupe) file as a projection scene":
        "将 10x Loupe（.cloupe）文件作为投影场景打开",
    "&Close": "关闭(&C)",
    "Close the current slide": "关闭当前切片",
    "E&xit": "退出(&X)",
    "Zoom &In": "放大(&I)",
    "Zoom &Out": "缩小(&O)",
    "Zoom to &Fit": "适应窗口(&F)",
    "Fit the whole slide in the window": "将整张切片适应窗口",
    "&100% (Actual Pixels)": "&100%（实际像素）",
    "One level-0 slide pixel per screen pixel":
        "每个屏幕像素对应一个 0 级切片像素",
    "A&nnotations": "标注(&N)",
    "Toggle the annotation overlay": "切换标注叠加层显示",
    "Next &annotation": "下一个标注(&A)",
    "Center the view on the next annotated object":
        "将视图居中到下一个标注对象",
    "Pre&vious annotation": "上一个标注(&V)",
    "&Auto-zoom from group list": "从分组列表自动缩放(&A)",
    "Clicking a group member zooms to it (otherwise use its zoom link)":
        "点击分组成员会缩放至该成员（否则请使用其缩放链接）",
    "&Vectors": "矢量",
    "Draw the annotations themselves (tiled, the default)":
        "直接绘制标注（分块，默认）",
    "Faction &map": "派系地图",
    "Synthetic tissue factions; individual vectors stay hidden":
        "合成组织派系；单个矢量保持隐藏",
    "Map + &vectors": "地图 + 矢量",
    "Faction map plus the annotation vectors on top":
        "派系地图加上方的标注矢量",
    "S&plit view": "分屏视图(&P)",
    "Second synchronized pane — compare slides or two labelings":
        "第二个同步窗格 — 比较切片或两种标注",
    "&Link pan/zoom": "联动平移/缩放(&L)",
    "Synchronize pan and zoom between the panes":
        "同步各窗格之间的平移和缩放",
    "Open in second &pane…": "在第二窗格中打开(&P)…",
    "Open another slide in the second pane (independent compare)":
        "在第二个窗格中打开另一张切片（独立比较）",
    "M&inimap": "小地图(&M)",
    "Overview inset with the visible-area frame":
        "带可见区域框的概览小图",
    "Command &palette": "命令面板(&P)",
    "Fuzzy access to every command": "模糊搜索所有命令",
    "Bright&ness / Contrast…": "亮度/对比度(&N)…",
    "Display brightness/contrast/gamma": "显示亮度/对比度/伽马",
    "Export annotations (QuPath GeoJSON)…": "导出标注（QuPath GeoJSON）…",
    "GeoJSON with QuPath-style classification blocks":
        "带 QuPath 风格分类块的 GeoJSON",
    "&Import annotations (GeoJSON)…": "导入标注（GeoJSON）(&I)…",
    "Import GeoJSON; QuPath classifications become sets":
        "导入 GeoJSON；QuPath 分类将变为集合",
    "&Save annotations": "保存标注(&S)",
    "Write the sidecar (JSON + binary cache)":
        "写入附属文件（JSON + 二进制缓存）",
    "&Undo annotation": "撤销标注操作(&U)",
    "Remove the last drawn object": "移除最后绘制的对象",
    "&Select": "选择(&S)",
    "Navigate and inspect (Esc)": "导航并检查（Esc）",
    "&Move object": "移动对象(&M)",
    "Drag an annotation to move it; drag empty space to pan; arrow keys nudge the selection":
        "拖动标注以移动；拖动空白处平移；方向键微调选中对象",
    "&Rectangle": "矩形(&R)",
    "Press-drag-release to draw": "按下-拖动-释放以绘制",
    "&Ellipse": "椭圆(&E)",
    "&Line": "直线(&L)",
    "&Polygon": "多边形(&P)",
    "Click vertices, Enter or double-click closes, Esc cancels":
        "点击顶点，Enter 或双击闭合，Esc 取消",
    "P&oint": "点(&O)",
    "Click to place a point object": "点击放置点对象",
    "Channels": "通道",
    "Color by:": "着色依据：",
    "Annotate": "标注",
    "Set:": "集合：",
    "Select": "选择",
    "Move object": "移动对象",
    "Point": "点",
    "Polygon": "多边形",
    "Rectangle": "矩形",
    "Ellipse": "椭圆",
    "Line": "直线",
    "untitled": "未命名",
    "Open slide": "打开切片",
    "Open cloupe projection": "打开 cloupe 投影",
    "Open slide in second pane": "在第二窗格中打开切片",
    "All supported": "所有支持的格式",
    "Slide files": "切片文件",
    "Loupe": "Loupe",
    "Loupe files": "Loupe 文件",
    "All files": "所有文件",
    "GeoJSON files": "GeoJSON 文件",
    "File not found: {path}": "找不到文件：{path}",
    "Could not open slide": "无法打开切片",
    "Could not open cloupe": "无法打开 cloupe",
    "Reading slide": "正在读取切片",
    "Loading annotations": "正在加载标注",
    "Decoding tiles": "正在解码图块",
    "Opening file": "正在打开文件",
    "Loading slide…": "正在加载切片…",
    "{name} (projection)": "{name}（投影）",
    "{name} (proj)": "{name}（投影）",
    "{name} — {cells} cells, {sets} sets":
        "{name} — {cells} 个单元，{sets} 个集合",
    "Annotation sidecar ignored: {error}": "已忽略标注附属文件：{error}",
    "Composite (first 3 channels)": "合成（前 3 个通道）",
    "No annotations": "没有标注",
    "annotation {index}/{total}": "标注 {index}/{total}",
    "Open a slide first": "请先打开切片",
    "Second pane: {error}": "第二窗格：{error}",
    "No slide": "没有切片",
    "mpp n/a": "µm/px 不适用",
    "{w}×{h} px (level 0)": "{w}×{h} 像素（0 级）",
    "{mpp} µm/px (≈{mag}×)": "{mpp} µm/像素（≈{mag}×）",
    "zoom {percent}%": "缩放 {percent}%",
    "level {current}/{total} · {stats}": "级别 {current}/{total} · {stats}",
    "annotations: {n}": "标注：{n}",
    "Extension {name} failed: {error}": "扩展 {name} 失败：{error}",
    "Minimize": "最小化",
    "Maximize": "最大化",
    "Restore": "还原",
    "Close": "关闭",
    "Type a command…": "输入命令…",
    "Color by: {track}": "着色依据：{track}",
    "Brightness / Contrast": "亮度 / 对比度",
    "Brightness": "亮度",
    "Contrast": "对比度",
    "Gamma": "伽马",
    "Reset": "重置",
    "Initializing workspace": "正在初始化工作区",
    "Opening slide": "正在打开切片",
    "Ready": "就绪",
    "Whole-slide imaging studio": "全切片成像工作室",
    "STARTING UP": "正在启动",
    "{n} tile(s) could not be decoded — showing placeholders (see Output for details)":
        "有 {n} 个图块无法解码 — 显示占位符（详情见输出面板）",
    "tile decode errors: {n}": "图块解码错误：{n}",
    "Vector tiles ready: {total}": "矢量图块已就绪：{total}",
    "Rendering vector tiles: {done}/{total}":
        "正在渲染矢量图块：{done}/{total}",
    "user set {n}": "用户集合 {n}",
    "Tissue": "组织",
    "Background": "背景",
    "class {n}": "类别 {n}",
    "<new user set…>": "<新的用户集合…>",
    "annotated {id} → {name}": "已标注 {id} → {name}",
    "undo belongs to another tab": "撤销操作属于另一个标签页",
    "removed {id}": "已移除 {id}",
    "removed {count} classifier polygons": "已移除 {count} 个分类器多边形",
    "restored {id}": "已恢复 {id}",
    "move of {id} undone": "已撤销 {id} 的移动",
    "Could not save annotations": "无法保存标注",
    "saved {count} objects → {file}": "已保存 {count} 个对象 → {file}",
    "No annotations to export": "没有可导出的标注",
    "Export QuPath GeoJSON": "导出 QuPath GeoJSON",
    "Could not export GeoJSON": "无法导出 GeoJSON",
    "exported {count} objects": "已导出 {count} 个对象",
    "Import GeoJSON": "导入 GeoJSON",
    "Could not import GeoJSON": "无法导入 GeoJSON",
    "imported {objects} objects, {sets} sets":
        "已导入 {objects} 个对象、{sets} 个集合",
    "name (optional)": "名称（可选）",
    "comment…": "备注…",
    "Delete  (Del)": "删除  (Del)",
    "markers: {chips}": "标记物：{chips}",
    "cells: {parts}": "细胞：{parts}",
    "{n} spots": "{n} 个位点",
    "mean counts {value}": "平均计数 {value}",
    "top genes: {chips}": "主要基因：{chips}",
    "annotation": "标注",
    "no details": "无详细信息",
    "Group · {count} objects": "分组 · {count} 个对象",
    "Group · {name} · {count}": "分组 · {name} · {count}",
    "click a member to zoom in": "点击成员以放大",
    'use the "zoom" link next to a member': "使用成员旁的“zoom”链接",
    "overview cluster · {count} small objects · {hint}":
        "概览聚类 · {count} 个小对象 · {hint}",
    "members": "成员",
    "point": "点",
    "zoom": "缩放",
    "… and {count} more (zoom in and click a smaller cluster)":
        "… 还有 {count} 个（放大并点击更小的聚类）",
    "deleted {id} (Ctrl+Z)": "已删除 {id}（Ctrl+Z）",
    "object": "对象",
    "Assign to set": "分配到集合",
    "Rename…": "重命名…",
    "Delete": "删除",
    "Rename annotation": "重命名标注",
    "Name:": "名称：",
    "Annotation sets": "标注集合",
    "Panel": "面板",
    "Output": "输出",
    "&Output panel": "输出面板(&O)",
    "SlideViewer ready": "SlideViewer 已就绪",
    "Sets": "集合",
    "Activity": "活动栏",
    "Slides": "切片",
    "Annotations": "标注",
    "Extensions": "扩展",
    "Disable": "禁用",
    "Enable": "启用",
    "Pixel Classifier": "像素分类器",
    "Train-by-example tissue classification (QuPath-style): draw sample regions per class, train, watch the live overlay, convert to annotations. Classes and the trained model are saved next to the slide and restored on reopen.":
        "基于示例的组织分类（QuPath 风格）：为每个类别绘制样本区域，训练，查看实时叠加层，并转换为标注。类别和训练好的模型保存在切片旁，重新打开时恢复。",
    "Pixel clf.": "像素分类",
    "Pixel Classifier enabled — add classes, draw samples, Train":
        "像素分类器已启用 — 添加类别、绘制样本并训练",
    "1) Add classes, activate one\n2) Draw rectangles on the slide as its samples\n3) Train, toggle the live overlay\n4) Create annotations from the classification\nClasses and the model are saved next to the slide.":
        "1) 添加类别并激活一个\n2) 在切片上绘制矩形作为样本\n3) 训练并开启实时叠加层\n4) 根据分类创建标注\n类别和模型保存在切片旁。",
    "Add class": "添加类别",
    "Capture: off": "采集：关",
    "Capture: on": "采集：开",
    "Train": "训练",
    "no model yet": "尚无模型",
    "Live classification overlay": "实时分类叠加层",
    "Run on:": "运行范围：",
    "Visible view": "可见视图",
    "Selected annotation": "选中的标注",
    "Whole level": "整个级别",
    "Level:": "级别：",
    "Min µm²:": "最小 µm²：",
    "Create annotations from classification": "根据分类创建标注",
    "Point patch:": "点采样块：",
    "Delete class": "删除类别",
    "Delete class '{name}' and its sample/result annotations?":
        "删除类别“{name}”及其样本/结果标注？",
    "Pixel Classifier: keep at least one class":
        "像素分类器：至少保留一个类别",
    "Pixel Classifier: deleted class '{name}'":
        "像素分类器：已删除类别“{name}”",
    "restored model · {count} classes": "已恢复模型 · {count} 个类别",
    "classes changed — retrain": "类别已更改 — 请重新训练",
    "Draw regions for '{name}' (rectangle tool works best)":
        "为“{name}”绘制区域（矩形工具效果最佳）",
    "Pixel Classifier: open a slide first": "像素分类器：请先打开切片",
    "need samples for at least 2 classes (counts: {counts})":
        "至少需要 2 个类别的样本（计数：{counts}）",
    "Pixel Classifier: not enough sample classes": "像素分类器：样本类别不足",
    "training on {pixels} pixels…": "正在训练 {pixels} 个像素…",
    "training failed: {error}": "训练失败：{error}",
    "classes changed during training — retrain":
        "训练期间类别已更改 — 请重新训练",
    "train acc {acc} · pixels/class {counts}":
        "训练准确率 {acc} · 每类像素数 {counts}",
    "Pixel Classifier trained ({acc} on samples)":
        "像素分类器已训练（样本准确率 {acc}）",
    "Pixel Classifier: {text}": "像素分类器：{text}",
    "Pixel Classifier: could not save state ({error})":
        "像素分类器：无法保存状态（{error}）",
    "Pixel Classifier: no pyramid level available":
        "像素分类器：没有可用的金字塔级别",
    "Pixel Classifier: mpp unknown — Min area is interpreted as px²":
        "像素分类器：mpp 未知 — 最小面积按 px² 解释",
    "Pixel Classifier: select an annotation first":
        "像素分类器：请先选择一个标注",
    "visible view": "可见视图",
    "selected annotation": "选中的标注",
    "whole level": "整个级别",
    "Pixel Classifier: {count} annotation polygons (level {level}, {where})":
        "像素分类器：{count} 个标注多边形（级别 {level}，{where}）",
    "&Wand": "魔棒(&W)",
    "Click a tissue region to trace its outline":
        "点击组织区域以勾勒其轮廓",
    "Wand": "魔棒",
    "Wand: no tissue region found at click":
        "魔棒：点击处未找到组织区域",
    "Export annotations (ASAP XML)…": "导出标注（ASAP XML）…",
    "ASAP XML with annotation groups": "带标注组的 ASAP XML",
    "Export annotations (Aperio ImageScope XML)…":
        "导出标注（Aperio ImageScope XML）…",
    "Aperio ImageScope XML with annotation groups":
        "带标注组的 Aperio ImageScope XML",
    "Export slide to Deep Zoom (DZI + viewer)…":
        "将切片导出为 Deep Zoom（DZI + 查看器）…",
    "Write a DZI pyramid and a browser viewer into a folder":
        "将 DZI 金字塔和浏览器查看器写入文件夹",
    "&Import annotations (GeoJSON / XML)…": "导入标注（GeoJSON / XML）(&I)…",
    "Import GeoJSON or ASAP/Aperio XML annotations":
        "导入 GeoJSON 或 ASAP/Aperio XML 标注",
    "Find similar &tissue": "查找相似组织(&T)",
    "Create an annotation set with regions matching the selected object or view centre":
        "创建与所选对象或视图中心匹配的区域标注集",
    "Import annotations (GeoJSON / XML)": "导入标注（GeoJSON / XML）",
    "XML files": "XML 文件",
    "Could not export XML": "无法导出 XML",
    "Could not import annotations": "无法导入标注",
    "Could not export DZI": "无法导出 DZI",
    "Exporting DZI: {done}/{total}": "正在导出 DZI：{done}/{total}",
    "DZI exported to {path}": "DZI 已导出到 {path}",
    "Similar tissue: no matching regions found": "相似组织：未找到匹配区域",
    "Similar tissue {n}": "相似组织 {n}",
    "Similar tissue: added {count} regions in set '{name}'":
        "相似组织：已在集合“{name}”中添加 {count} 个区域",
    "Feature plot": "特征图",
    "Object-level morphometry scatter plot with rectangular gating: gate objects by area, perimeter, aspect ratio, vertex count or compactness and turn the gate into a new annotation set.":
        "带矩形门控的对象级形态学散点图：按面积、周长、长宽比、顶点数或紧凑度筛选对象，并将门控结果转换为新的标注集。",
    "Features": "特征",
    "Drag a rectangle on the plot to gate objects":
        "在图上拖动矩形以筛选对象",
    "X axis:": "X 轴：",
    "Y axis:": "Y 轴：",
    "Area": "面积",
    "Perimeter": "周长",
    "Aspect ratio": "长宽比",
    "Vertices": "顶点数",
    "Compactness": "紧凑度",
    "{n} objects in gate": "门控内对象：{n}",
    "Create set from gate": "从门控创建集合",
    "Refresh": "刷新",
    "Gate {n}": "门控 {n}",
    "Feature plot: created set '{name}' ({count} objects)":
        "特征图：已创建集合“{name}”（{count} 个对象）",
    "Computing features…": "正在计算特征…",
    "No annotation objects": "没有标注对象",
    "no slide": "无切片",
}

_ES = {
    "&File": "&Archivo",
    "&Edit": "&Edición",
    "&View": "&Ver",
    "&Overview annotations": "&Resumen de anotaciones",
    "&Language": "&Idioma",
    "&Open…": "&Abrir…",
    "Open a whole-slide image": "Abrir una imagen de portaobjetos completo",
    "Open Cloupe/&Projection…": "Abrir Cloupe/&proyección…",
    "Open a 10x Loupe (.cloupe) file as a projection scene":
        "Abrir un archivo 10x Loupe (.cloupe) como escena de proyección",
    "&Close": "&Cerrar",
    "Close the current slide": "Cerrar el portaobjetos actual",
    "E&xit": "&Salir",
    "Zoom &In": "&Acercar",
    "Zoom &Out": "&Alejar",
    "Zoom to &Fit": "Ajustar a &ventana",
    "Fit the whole slide in the window": "Ajustar todo el portaobjetos a la ventana",
    "&100% (Actual Pixels)": "&100% (píxeles reales)",
    "One level-0 slide pixel per screen pixel":
        "Un píxel del nivel 0 del portaobjetos por píxel de pantalla",
    "A&nnotations": "A&notaciones",
    "Toggle the annotation overlay": "Mostrar u ocultar la capa de anotaciones",
    "Next &annotation": "Siguiente &anotación",
    "Center the view on the next annotated object":
        "Centrar la vista en el siguiente objeto anotado",
    "Pre&vious annotation": "Anotación &anterior",
    "&Auto-zoom from group list": "&Autoacercar desde la lista del grupo",
    "Clicking a group member zooms to it (otherwise use its zoom link)":
        "Al hacer clic en un miembro del grupo se acerca a él (si no, use su enlace de zoom)",
    "&Vectors": "&Vectores",
    "Draw the annotations themselves (tiled, the default)":
        "Dibujar las propias anotaciones (por mosaicos, predeterminado)",
    "Faction &map": "&Mapa de facciones",
    "Synthetic tissue factions; individual vectors stay hidden":
        "Facciones tisulares sintéticas; los vectores individuales permanecen ocultos",
    "Map + &vectors": "Mapa + &vectores",
    "Faction map plus the annotation vectors on top":
        "Mapa de facciones más los vectores de anotaciones encima",
    "S&plit view": "Vista di&vidida",
    "Second synchronized pane — compare slides or two labelings":
        "Segundo panel sincronizado: compare portaobjetos o dos etiquetados",
    "&Link pan/zoom": "&Vincular desplazamiento/zoom",
    "Synchronize pan and zoom between the panes":
        "Sincronizar el desplazamiento y el zoom entre los paneles",
    "Open in second &pane…": "Abrir en el segundo &panel…",
    "Open another slide in the second pane (independent compare)":
        "Abrir otro portaobjetos en el segundo panel (comparación independiente)",
    "M&inimap": "&Minimapa",
    "Overview inset with the visible-area frame":
        "Recuadro de vista general con el marco del área visible",
    "Command &palette": "&Paleta de comandos",
    "Fuzzy access to every command": "Acceso aproximado a todos los comandos",
    "Bright&ness / Contrast…": "Brillo &/ contraste…",
    "Display brightness/contrast/gamma":
        "Brillo/contraste/gamma de visualización",
    "Export annotations (QuPath GeoJSON)…":
        "Exportar anotaciones (QuPath GeoJSON)…",
    "GeoJSON with QuPath-style classification blocks":
        "GeoJSON con bloques de clasificación estilo QuPath",
    "&Import annotations (GeoJSON)…":
        "&Importar anotaciones (GeoJSON)…",
    "Import GeoJSON; QuPath classifications become sets":
        "Importar GeoJSON; las clasificaciones de QuPath se convierten en conjuntos",
    "&Save annotations": "&Guardar anotaciones",
    "Write the sidecar (JSON + binary cache)":
        "Escribir el sidecar (JSON + caché binaria)",
    "&Undo annotation": "&Deshacer anotación",
    "Remove the last drawn object": "Eliminar el último objeto dibujado",
    "&Select": "&Seleccionar",
    "Navigate and inspect (Esc)": "Navegar e inspeccionar (Esc)",
    "&Move object": "&Mover objeto",
    "Drag an annotation to move it; drag empty space to pan; arrow keys nudge the selection":
        "Arrastre una anotación para moverla; arrastre un espacio vacío para desplazar; las flechas ajustan la selección",
    "&Rectangle": "&Rectángulo",
    "Press-drag-release to draw": "Pulse, arrastre y suelte para dibujar",
    "&Ellipse": "&Elipse",
    "&Line": "&Línea",
    "&Polygon": "&Polígono",
    "Click vertices, Enter or double-click closes, Esc cancels":
        "Haga clic en los vértices; Enter o doble clic cierra; Esc cancela",
    "P&oint": "P&unto",
    "Click to place a point object": "Haga clic para colocar un objeto de punto",
    "Channels": "Canales",
    "Color by:": "Color por:",
    "Annotate": "Anotar",
    "Set:": "Conjunto:",
    "Select": "Seleccionar",
    "Move object": "Mover objeto",
    "Point": "Punto",
    "Polygon": "Polígono",
    "Rectangle": "Rectángulo",
    "Ellipse": "Elipse",
    "Line": "Línea",
    "untitled": "sin título",
    "Open slide": "Abrir portaobjetos",
    "Open cloupe projection": "Abrir proyección cloupe",
    "Open slide in second pane": "Abrir portaobjetos en el segundo panel",
    "All supported": "Todos los compatibles",
    "Slide files": "Archivos de portaobjetos",
    "Loupe": "Loupe",
    "Loupe files": "Archivos Loupe",
    "All files": "Todos los archivos",
    "GeoJSON files": "Archivos GeoJSON",
    "File not found: {path}": "Archivo no encontrado: {path}",
    "Could not open slide": "No se pudo abrir el portaobjetos",
    "Could not open cloupe": "No se pudo abrir cloupe",
    "Reading slide": "Leyendo portaobjetos",
    "Loading annotations": "Cargando anotaciones",
    "Decoding tiles": "Decodificando mosaicos",
    "Opening file": "Abriendo archivo",
    "Loading slide…": "Cargando portaobjetos…",
    "{name} (projection)": "{name} (proyección)",
    "{name} (proj)": "{name} (proy.)",
    "{name} — {cells} cells, {sets} sets":
        "{name} — {cells} celdas, {sets} conjuntos",
    "Annotation sidecar ignored: {error}":
        "Sidecar de anotaciones ignorado: {error}",
    "Composite (first 3 channels)": "Compuesto (primeros 3 canales)",
    "No annotations": "Sin anotaciones",
    "annotation {index}/{total}": "anotación {index}/{total}",
    "Open a slide first": "Abra primero un portaobjetos",
    "Second pane: {error}": "Segundo panel: {error}",
    "No slide": "Sin portaobjetos",
    "mpp n/a": "mpp n/d",
    "{w}×{h} px (level 0)": "{w}×{h} px (nivel 0)",
    "{mpp} µm/px (≈{mag}×)": "{mpp} µm/px (≈{mag}×)",
    "zoom {percent}%": "zoom {percent}%",
    "level {current}/{total} · {stats}": "nivel {current}/{total} · {stats}",
    "annotations: {n}": "anotaciones: {n}",
    "Extension {name} failed: {error}": "La extensión {name} falló: {error}",
    "Minimize": "Minimizar",
    "Maximize": "Maximizar",
    "Restore": "Restaurar",
    "Close": "Cerrar",
    "Type a command…": "Escriba un comando…",
    "Color by: {track}": "Color por: {track}",
    "Brightness / Contrast": "Brillo / Contraste",
    "Brightness": "Brillo",
    "Contrast": "Contraste",
    "Gamma": "Gamma",
    "Reset": "Restablecer",
    "Initializing workspace": "Inicializando el espacio de trabajo",
    "Opening slide": "Abriendo portaobjetos",
    "Ready": "Listo",
    "Whole-slide imaging studio": "Estudio de imagen de portaobjetos completo",
    "STARTING UP": "INICIANDO",
    "{n} tile(s) could not be decoded — showing placeholders (see Output for details)":
        "No se pudieron decodificar {n} mosaico(s): se muestran marcadores (consulte Salida)",
    "tile decode errors: {n}": "errores al decodificar mosaicos: {n}",
    "Vector tiles ready: {total}": "Mosaicos vectoriales listos: {total}",
    "Rendering vector tiles: {done}/{total}":
        "Renderizando mosaicos vectoriales: {done}/{total}",
    "user set {n}": "conjunto de usuario {n}",
    "Tissue": "Tejido",
    "Background": "Fondo",
    "class {n}": "clase {n}",
    "<new user set…>": "<nuevo conjunto de usuario…>",
    "annotated {id} → {name}": "anotado {id} → {name}",
    "undo belongs to another tab": "deshacer pertenece a otra pestaña",
    "removed {id}": "eliminado {id}",
    "removed {count} classifier polygons":
        "eliminados {count} polígonos del clasificador",
    "restored {id}": "restaurado {id}",
    "move of {id} undone": "movimiento de {id} deshecho",
    "Could not save annotations": "No se pudieron guardar las anotaciones",
    "saved {count} objects → {file}": "guardados {count} objetos → {file}",
    "No annotations to export": "No hay anotaciones para exportar",
    "Export QuPath GeoJSON": "Exportar QuPath GeoJSON",
    "Could not export GeoJSON": "No se pudo exportar GeoJSON",
    "exported {count} objects": "exportados {count} objetos",
    "Import GeoJSON": "Importar GeoJSON",
    "Could not import GeoJSON": "No se pudo importar GeoJSON",
    "imported {objects} objects, {sets} sets":
        "importados {objects} objetos, {sets} conjuntos",
    "name (optional)": "nombre (opcional)",
    "comment…": "comentario…",
    "Delete  (Del)": "Eliminar  (Del)",
    "markers: {chips}": "marcadores: {chips}",
    "cells: {parts}": "células: {parts}",
    "{n} spots": "{n} puntos",
    "mean counts {value}": "conteo medio {value}",
    "top genes: {chips}": "genes principales: {chips}",
    "annotation": "anotación",
    "no details": "sin detalles",
    "Group · {count} objects": "Grupo · {count} objetos",
    "Group · {name} · {count}": "Grupo · {name} · {count}",
    "click a member to zoom in": "haga clic en un miembro para acercar",
    'use the "zoom" link next to a member':
        'use el enlace "zoom" junto a un miembro',
    "overview cluster · {count} small objects · {hint}":
        "grupo de vista general · {count} objetos pequeños · {hint}",
    "members": "miembros",
    "point": "punto",
    "zoom": "zoom",
    "… and {count} more (zoom in and click a smaller cluster)":
        "… y {count} más (acérquese y haga clic en un grupo más pequeño)",
    "deleted {id} (Ctrl+Z)": "eliminado {id} (Ctrl+Z)",
    "object": "objeto",
    "Assign to set": "Asignar a conjunto",
    "Rename…": "Renombrar…",
    "Delete": "Eliminar",
    "Rename annotation": "Renombrar anotación",
    "Name:": "Nombre:",
    "Annotation sets": "Conjuntos de anotaciones",
    "Panel": "Panel",
    "Output": "Salida",
    "&Output panel": "&Panel de salida",
    "SlideViewer ready": "SlideViewer listo",
    "Sets": "Conjuntos",
    "Activity": "Actividad",
    "Slides": "Portaobjetos",
    "Annotations": "Anotaciones",
    "Extensions": "Extensiones",
    "Disable": "Desactivar",
    "Enable": "Activar",
    "Pixel Classifier": "Clasificador de píxeles",
    "Train-by-example tissue classification (QuPath-style): draw sample regions per class, train, watch the live overlay, convert to annotations. Classes and the trained model are saved next to the slide and restored on reopen.":
        "Clasificación de tejido por ejemplos (estilo QuPath): dibuje regiones de muestra por clase, entrene, vea la superposición en vivo y convierta el resultado en anotaciones. Las clases y el modelo entrenado se guardan junto al portaobjetos y se restauran al reabrirlo.",
    "Pixel clf.": "Clasif. píx.",
    "Pixel Classifier enabled — add classes, draw samples, Train":
        "Clasificador de píxeles activado: añada clases, dibuje muestras y entrene",
    "1) Add classes, activate one\n2) Draw rectangles on the slide as its samples\n3) Train, toggle the live overlay\n4) Create annotations from the classification\nClasses and the model are saved next to the slide.":
        "1) Añada clases y active una\n2) Dibuje rectángulos en el portaobjetos como muestras\n3) Entrene y active la superposición en vivo\n4) Cree anotaciones a partir de la clasificación\nLas clases y el modelo se guardan junto al portaobjetos.",
    "Add class": "Añadir clase",
    "Capture: off": "Captura: apagada",
    "Capture: on": "Captura: activada",
    "Train": "Entrenar",
    "no model yet": "aún no hay modelo",
    "Live classification overlay": "Superposición de clasificación en vivo",
    "Run on:": "Aplicar en:",
    "Visible view": "Vista visible",
    "Selected annotation": "Anotación seleccionada",
    "Whole level": "Nivel completo",
    "Level:": "Nivel:",
    "Min µm²:": "Mín. µm²:",
    "Create annotations from classification":
        "Crear anotaciones a partir de la clasificación",
    "Point patch:": "Bloque de punto:",
    "Delete class": "Eliminar clase",
    "Delete class '{name}' and its sample/result annotations?":
        "¿Eliminar la clase «{name}» y sus anotaciones de muestra/resultado?",
    "Pixel Classifier: keep at least one class":
        "Clasificador de píxeles: conserve al menos una clase",
    "Pixel Classifier: deleted class '{name}'":
        "Clasificador de píxeles: clase «{name}» eliminada",
    "restored model · {count} classes": "modelo restaurado · {count} clases",
    "classes changed — retrain": "las clases cambiaron: vuelva a entrenar",
    "Draw regions for '{name}' (rectangle tool works best)":
        "Dibuje regiones para «{name}» (la herramienta Rectángulo funciona mejor)",
    "Pixel Classifier: open a slide first":
        "Clasificador de píxeles: abra primero un portaobjetos",
    "need samples for at least 2 classes (counts: {counts})":
        "se necesitan muestras para al menos 2 clases (recuentos: {counts})",
    "Pixel Classifier: not enough sample classes":
        "Clasificador de píxeles: no hay suficientes clases de muestra",
    "training on {pixels} pixels…": "entrenando con {pixels} píxeles…",
    "training failed: {error}": "falló el entrenamiento: {error}",
    "classes changed during training — retrain":
        "las clases cambiaron durante el entrenamiento: vuelva a entrenar",
    "train acc {acc} · pixels/class {counts}":
        "prec. entrenamiento {acc} · píxeles/clase {counts}",
    "Pixel Classifier trained ({acc} on samples)":
        "Clasificador de píxeles entrenado ({acc} en las muestras)",
    "Pixel Classifier: {text}": "Clasificador de píxeles: {text}",
    "Pixel Classifier: could not save state ({error})":
        "Clasificador de píxeles: no se pudo guardar el estado ({error})",
    "Pixel Classifier: no pyramid level available":
        "Clasificador de píxeles: no hay nivel de pirámide disponible",
    "Pixel Classifier: mpp unknown — Min area is interpreted as px²":
        "Clasificador de píxeles: mpp desconocido; el área mínima se interpreta como px²",
    "Pixel Classifier: select an annotation first":
        "Clasificador de píxeles: seleccione primero una anotación",
    "visible view": "vista visible",
    "selected annotation": "anotación seleccionada",
    "whole level": "nivel completo",
    "Pixel Classifier: {count} annotation polygons (level {level}, {where})":
        "Clasificador de píxeles: {count} polígonos de anotación (nivel {level}, {where})",
    "&Wand": "&Varita mágica",
    "Click a tissue region to trace its outline":
        "Haga clic en una región de tejido para trazar su contorno",
    "Wand": "Varita",
    "Wand: no tissue region found at click":
        "Varita: no se encontró una región de tejido en el clic",
    "Export annotations (ASAP XML)…": "Exportar anotaciones (ASAP XML)…",
    "ASAP XML with annotation groups": "ASAP XML con grupos de anotación",
    "Export annotations (Aperio ImageScope XML)…":
        "Exportar anotaciones (Aperio ImageScope XML)…",
    "Aperio ImageScope XML with annotation groups":
        "Aperio ImageScope XML con grupos de anotación",
    "Export slide to Deep Zoom (DZI + viewer)…":
        "Exportar portaobjetos a Deep Zoom (DZI + visor)…",
    "Write a DZI pyramid and a browser viewer into a folder":
        "Escribir una pirámide DZI y un visor de navegador en una carpeta",
    "&Import annotations (GeoJSON / XML)…":
        "&Importar anotaciones (GeoJSON / XML)…",
    "Import GeoJSON or ASAP/Aperio XML annotations":
        "Importar anotaciones GeoJSON o ASAP/Aperio XML",
    "Find similar &tissue": "Buscar &tejido similar",
    "Create an annotation set with regions matching the selected object or view centre":
        "Crear un conjunto de anotaciones con regiones similares al objeto seleccionado o al centro de la vista",
    "Import annotations (GeoJSON / XML)": "Importar anotaciones (GeoJSON / XML)",
    "XML files": "Archivos XML",
    "Could not export XML": "No se pudo exportar XML",
    "Could not import annotations": "No se pudieron importar las anotaciones",
    "Could not export DZI": "No se pudo exportar DZI",
    "Exporting DZI: {done}/{total}": "Exportando DZI: {done}/{total}",
    "DZI exported to {path}": "DZI exportado a {path}",
    "Similar tissue: no matching regions found":
        "Tejido similar: no se encontraron regiones coincidentes",
    "Similar tissue {n}": "Tejido similar {n}",
    "Similar tissue: added {count} regions in set '{name}'":
        "Tejido similar: añadidas {count} regiones al conjunto «{name}»",
    "Feature plot": "Gráfico de características",
    "Object-level morphometry scatter plot with rectangular gating: gate objects by area, perimeter, aspect ratio, vertex count or compactness and turn the gate into a new annotation set.":
        "Diagrama de dispersión de morfometría de objetos con compuerta rectangular: filtre objetos por área, perímetro, relación de aspecto, número de vértices o compacidad y convierta la compuerta en un nuevo conjunto de anotaciones.",
    "Features": "Características",
    "Drag a rectangle on the plot to gate objects":
        "Arrastre un rectángulo en el gráfico para filtrar objetos",
    "X axis:": "Eje X:",
    "Y axis:": "Eje Y:",
    "Area": "Área",
    "Perimeter": "Perímetro",
    "Aspect ratio": "Relación de aspecto",
    "Vertices": "Vértices",
    "Compactness": "Compacidad",
    "{n} objects in gate": "Objetos en la compuerta: {n}",
    "Create set from gate": "Crear conjunto desde compuerta",
    "Refresh": "Actualizar",
    "Gate {n}": "Compuerta {n}",
    "Feature plot: created set '{name}' ({count} objects)":
        "Gráfico de características: conjunto «{name}» creado ({count} objetos)",
    "Computing features…": "Calculando características…",
    "No annotation objects": "Sin objetos de anotación",
    "no slide": "sin portaobjetos",
}

_CATALOG: dict[str, dict[str, str]] = {
    "ru": _RU,
    "zh": _ZH,
    "es": _ES,
}
