# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="SlideViewer startup splash" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | **中文** | [Español](README.es.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Português](README.pt.md) | [日本語](README.ja.md)

**SlideViewer 是一个轻量级开源全切片图像（WSI）查看器，面向组织学与数字病理，
使用 Python + PySide6 编写。**

如果你正在寻找 **Python 组织学查看器**、**Python 全切片图像查看器**、
**SVS / OME-TIFF / QPTIFF 查看器**，或 **不依赖 OpenSlide / 类似 QuPath 的替代方案**
来浏览和标注病理切片，SlideViewer 可以满足需求。它使用自己的原生读取器读取
金字塔切片（无需 OpenSlide），将数十万细胞标注预渲染为图像瓦片，支持
QuPath/GeoJSON sidecar，并内置 **Pixel Classifier**（按示例训练）工具。
支持 Windows 和 Linux，可打包为单个便携 `.exe`。

**关键词：** Python WSI 查看器、全切片图像、组织学查看器、病理学、数字病理、
病理图像查看器、生物图像查看器、显微镜、Aperio SVS、OME-TIFF、HEST、QPTIFF、
10x Genomics Loupe / cloupe、QuPath GeoJSON、OpenSlide 替代方案、PySide6、Qt、
矢量瓦片。

---

## 演示

![SlideViewer 启动：启动画面、加载与 GUI 工作流程](docs/images/demo-startup.gif)

*完整启动：动态启动画面 → 加载 → 平滑过渡到 GUI → 缩放、平移并选择细胞
（每一步矢量标注均已预加载）。*

> 演示图片显示的是 HEST-1k 样本 `INT10`（MahmoodLab，CC BY-NC-SA 4.0）；
> 署名与许可见 [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md)。
> 这些媒体文件属于非商业衍生作品，不适用源代码的 Apache-2.0 许可。

## 功能

- **界面语言：** 英语、俄语、中文和西班牙语 - 可在 **视图 → 语言** 中实时切换（选择保存在 QSettings 中）。
- **格式：** `.svs`（Aperio，JPEG/JPEG2000）、`.tif/.tiff`（OME-TIFF、HEST
  金字塔 TIFF）、`.qptiff`（多通道荧光）、`.png/.jpg/.bmp`、`.cloupe`
  （10x Loupe 投影，显示为点场景）。
- **渲染：** 256 px 瓦片、LOD、缓存层级占位图、预取、JPEG2000 DWT reduction、
  自适应硬件配置。标注 LOD 是**第二套瓦片图像**：首次打开带 sidecar 标注的切片时，
  几何图形只栅格化一次到持久金字塔 `<slide>.vectiles/`，与底图瓦片网格一致 —
  `L<n>` 目录和 `<tx>_<ty>.png`，每个 `256 × downsample` 瓦片对应一张 PNG
  （外加 4 px 透明边距，避免边界对象被裁剪）。瓦片以 2× 分辨率（512 px）存储，
  因此标注层不会比底图更模糊。`manifest.json` 记录切片、sidecar、样式、层级、
  每层文件数与已完成层级；再次打开时只读取 PNG 并解码到 LRU 缓存，不再栅格化
  几何图形。已完成层级中丢失的 PNG 会通过计数发现并在后台补齐。只有在标注
  *内容* 改变（sidecar 哈希变化）时才重建缓存；无修改保存或重新打开 `.cloupe`
  不会清零金字塔。若切片旁目录只读，缓存会放到 `CacheLocation`。没有 sidecar
  （或修改尚未保存）时使用实时瓦片绘制。编辑不会清空图层：受影响的单元标记为
  stale，旧位图继续覆盖，而后台构建完成后替换。几何始终是唯一数据源：点击和
  悬停在任何缩放级别都按几何测试，栅格仅用于显示。10⁵ 个对象的密集图层也不会
  卡住缩放。`View → Overview annotations` 可切换总览：「仅矢量」（默认）、
  「类别图」和「类别图 + 矢量」。类别图是可选功能：按约 2 个屏幕像素网格统计
  占用，每格归属主要类别，只绘制细边界；`clu:` 集合不进入类别图。超出类别图
  缩放范围时显示分组标记（屏幕网格约 96 px）。类别图和分组是合成显示，不写入
  sidecar、undo 或导出。
- **标注：** 命名的集合（DAG 层级、多对多）、GeoJSON sidecar + 二进制缓存
  （parquet/WKB）、COCO 和 QuPath 导入。
- **工具：** Select / Move / Point / Rectangle / Ellipse / Line / Polygon、
  undo、对象拖拽、属性检查卡片、右键菜单。浏览与编辑分离：Select 模式下鼠标
  只用于平移和选择，只有 Move 工具（`T`）移动对象，Move 模式下方向键移动
  1 px（Shift 为 10 px）。
- **工作区：** 切片标签页、activity bar、Output 面板、小地图、命令面板、
  split-view、光标遥测（µm、RGB）、动态启动画面。
- **扩展：** 内置扩展框架；Pixel Classifier（按示例训练：类别和训练模型保存在
  切片旁并在打开时恢复；捕获到 `pc:` 集合，实时覆盖和训练在后台运行，可在
  所选层级 / 可见区域 / 选中对象上生成标注；重新运行替换上次结果并可用一步
  撤销）。

## 安装

Windows 用户可以从 [GitHub Releases](https://github.com/ounme/slideviewer/releases/latest) 下载便携版 `SlideViewer.exe`。需要 Python 3.10+（已在 3.12 测试）。从 PyPI 快速安装：

```bash
pip install slideviewer-wsi
# 或隔离安装：
pipx install slideviewer-wsi
slideviewer [slide]
```

从源码安装：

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

`requirements.txt` 包含查看器依赖和导入脚本依赖。作为包安装：

```powershell
pip install -e ".[data,dev]"
```

## 运行

```powershell
python SlideViewer.py [slide]
# 或
python -m slideviewer [slide]
# 或 pip install -e . 之后
slideviewer [slide]
```

也可以把切片拖入窗口。若切片旁有 sidecar 标注
（`<slide>.annotations.json`），会自动加载。

## 快捷键

| 按键 | 操作 |
|---|---|
| `Ctrl+O` | 打开切片 |
| `Ctrl+Shift+O` | 打开 `.cloupe` / 投影 |
| `Ctrl+0` / `Ctrl+1` | 适应窗口 / 100%（1 个切片像素 = 1 个屏幕像素） |
| `Ctrl+2` | Split-view（同步的第二视图） |
| `Ctrl+Shift+P` | 在第二视图打开切片 |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / 双击 | 闭合多边形 |
| `Esc` | 取消草图 / 返回 Select |
| `Ctrl+Z` | Undo（添加 / 删除 / 移动） |
| `Ctrl+S` | 保存 sidecar（JSON + 二进制缓存） |
| `A` | 显示/隐藏标注 |
| `F3` / `Shift+F3` | 下一个 / 上一个对象 |
| `M` | 小地图 |
| `Ctrl+K` | 命令面板 |
| `Ctrl+Shift+B` | 亮度 / 对比度 / Gamma |
| `` Ctrl+` `` | Output 面板 |

## 标注

标准格式为 `<slide>.annotations.json`：

- `sets` — 集合注册表：`id`、`name`、`color`、`parents`（DAG）、`alpha`、
  `properties`（例如 cluster 的 marker 基因）；
- `features` — GeoJSON 对象，包含 `properties.sets`（多对多）、
  `properties.classification`（兼容 QuPath）、`source`、`confidence`；
- 坐标始终为 level-0 像素。

同时生成 `<slide>.annotations.bin`（parquet：WKB 几何 + 元数据中的集合注册表）
和 `<slide>.annotations.props.json`。JSON 是唯一数据源；缓存在不比 JSON 旧时
使用，损坏的缓存会被忽略。

## 脚本

| 脚本 | 作用 |
|---|---|
| `fetch_hest.py` | 下载 HEST-1k 样本（需要 HF token） |
| `import_hest.py` | CellViT 多边形 + Visium spots → sidecar |
| `import_hest_xenium.py` | Xenium 细胞 → 表达聚类 |
| `import_xenium.py` | 10x Xenium → 仿射对齐 sidecar |
| `import_monusac.py` | MoNuSAC parquet → PNG + sidecar |
| `annotate_clusters.py` | 将 marker 和 cluster 组成写入集合属性 |
| `make_midog_annotations.py` | COCO（MIDOG++）→ sidecar |
| `export_tiles.py` | 数据集：瓦片、uint16 mask、COCO、manifest |
| `make_test_slide.py` | 测试用合成 OME-TIFF |
| `bench_view.py` | 渲染基准测试（offscreen） |

训练方法见 [TRAINING.md](TRAINING.md)。

## 测试

```bash
python tests/smoke_test.py     # 独立运行器
python -m pytest               # 通过 pytest 运行同样的检查
python -m pytest -m "not data" # 不需要切片的检查
```

测试在 offscreen 下运行（`QT_QPA_PLATFORM=offscreen`）。部分检查需要
`test_data/` 中的文件并标记为 `data`；缺少文件时跳过，基础数据可用
`python scripts/make_test_slide.py` 生成。QSettings 在测试期间重定向到临时 INI
文件并在每个检查前清空。

## 构建（PyInstaller）

```powershell
.\scripts\build_exe.ps1 -OneFile   # 单个便携文件 dist\SlideViewer.exe
.\scripts\build_exe.ps1            # 文件夹 dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # 文件夹 + dist\SlideViewer-win64.zip
```

分享时推荐 `-OneFile`：生成单个 `dist\SlideViewer.exe`，双击即可运行（启动时
解压到临时目录）。onedir 版本需要复制整个 `dist/SlideViewer` 文件夹。
`build/` 是中间目录，构建完成后会删除。安装 PyInstaller：
`.\.venv\Scripts\python.exe -m pip install pyinstaller`。

## 架构

```
slideviewer/
  app.py          QApplication 创建与主题
  splash.py       动态启动画面
  icon.py         应用图标（来自启动画面的 QPainter 镜头）
  titlebar.py     自定义深色无边框标题栏 + 内嵌菜单
  mainwindow.py   主窗口：菜单、工具栏、状态栏、拖放
  ui/             窗口 mixins：documents（标签页）、sidebar、object_card、editing
  viewport.py     金字塔渲染、缩放/平移、预取
  overlay.py      标注图层（矢量瓦片、LOD、hit-test）
  vectortiles.py  切片旁的持久 PNG 金字塔（manifest、LRU）
  sources.py      后端工厂，OME-TIFF 通过 tifffile+zarr
  svs.py          原生 Aperio SVS 读取器
  qptiff.py       原生 QPTIFF 读取器（通道 = 金字塔）
  cloupe.py       10x Loupe 读取器（投影和轨迹）
  annotations.py  集合/对象模型、GeoJSON、二进制缓存
  wkbio.py        parquet 缓存用的 WKB ↔ GeoJSON 坐标
  loader.py       工作线程池、瓦片投递到 GUI 线程
  cache.py        LRU：QPixmap（GUI）与 decoded ndarray（工作线程）
  profile.py      硬件探针 → 管线参数
  extensions/     扩展框架 + Pixel Classifier
```

核心约束：工作线程只处理 `numpy`，所有 `QPixmap` 和控件访问都在 GUI 线程。
每个瓦片请求带有 `generation`（切片/通道标识）和 `epoch`（视图状态），因此
过期结果在创建 pixmap 前就被丢弃。

## 许可与署名

Apache-2.0，见 [LICENSE](LICENSE)。

Apache-2.0 要求在再分发 SlideViewer 或其衍生作品的源代码或二进制形式时保留
版权声明、`LICENSE` 和 [NOTICE](NOTICE) 文件。如果您在研究、产品或公开项目中
使用 SlideViewer，请注明：

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

引用元数据见 [CITATION.cff](CITATION.cff)。

第三方组件及其许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
