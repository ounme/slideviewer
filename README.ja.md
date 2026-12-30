# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="SlideViewer 起動スプラッシュ" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | [中文](README.zh.md) | [Español](README.es.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Português](README.pt.md) | **日本語**

**SlideViewer は、組織学とデジタル病理のための軽量なオープンソース
Whole Slide Image（WSI）ビューアで、Python + PySide6 で書かれています。**

**Python 製の組織学ビューア**、**Python で動く Whole Slide Image ビューア**、
**SVS / OME-TIFF / QPTIFF ビューア**、あるいは病理スライドを閲覧・注釈する
**OpenSlide を使わない QuPath 風の代替ツール**をお探しですか？ SlideViewer は
独自のネイティブリーダー（OpenSlide 不使用）でピラミッド型スライドを読み込み、
数十万件の細胞アノテーションを事前生成した画像タイルとして描画し、
QuPath / GeoJSON サイドカーに対応し、例から学習する **Pixel Classifier** を
内蔵しています。Windows と Linux で動作し、単一のポータブル `.exe` として
パッケージ化できます。

**キーワード：** Python WSI ビューア、Whole Slide Imaging、組織学ビューア、
病理組織学、デジタル病理、病理画像ビューア、バイオイメージビューア、顕微鏡、
Aperio SVS、OME-TIFF、HEST、QPTIFF、10x Genomics Loupe / cloupe、QuPath GeoJSON、
OpenSlide 代替、PySide6、Qt、ベクタータイル。

---

## デモ

![SlideViewer の起動スプラッシュ、読み込み、GUI ワークフロー](docs/images/demo-startup.gif)

*起動の流れ：アニメーション付きスプラッシュ → 読み込み → GUI への滑らかな
クロスフェード → ズーム、パン、細胞の選択（各段階でベクターは事前デコード
済み）。*

> デモ画像には HEST-1k のサンプル `INT10`（MahmoodLab、CC BY-NC-SA 4.0）を
> 使用しています — 帰属とライセンスは
> [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md) を参照してください。
> これらのメディアは非商用の派生物であり、Apache-2.0 のコードライセンスには
> 含まれません。

## 機能

- **UI 言語：** 英語、ロシア語、中国語、スペイン語 — **View → Language** で
  即時に切り替え可能（選択は QSettings に保存されます）。
- **対応形式：** `.svs`（Aperio、JPEG/JPEG2000）、`.tif/.tiff`（OME-TIFF、
  ピラミッド型 HEST TIFF）、`.qptiff`（多チャンネル蛍光）、`.png/.jpg/.bmp`、
  `.cloupe`（10x Loupe の投影を点シーンとして表示）。
- **描画：** 256 px タイル、LOD、キャッシュ済みレベルのプレースホルダー、
  プリフェッチ、JPEG2000 の DWT 縮小、適応型ハードウェアプロファイル。
  アノテーションの LOD は**第 2 のタイル画像**です。サイドカー付きの
  アノテーションを初めて開いたとき、ジオメトリはベース画像のタイルグリッドに
  沿った永続ピラミッド `<slide>.vectiles/` に一度だけラスタライズされます —
  `L<n>` フォルダーと、各 `256 × downsample` タイルの `<tx>_<ty>.png`
  （タイル境界上の図形が切れないよう 4 px の透明パディング付き）。タイルは
  2× 解像度（512 px）で保存されるため、レイヤーが画像本体よりぼやけることは
  ありません。`manifest.json` にはスライド、サイドカー、スタイル、レベル、
  レベル別ファイル数、完了レベルが記録されます。再オープン時は PNG を読み込んで
  LRU キャッシュにデコードするだけで、ジオメトリのラスタライズは一切行いません。
  完了済みレベルで PNG が欠けている場合（手動削除やコピー途中での切断）は
  ファイル数から検出し、穴を残さずバックグラウンドで再構築します。キャッシュの
  再構築はアノテーションの*内容*（サイドカーのハッシュ）が変わったときだけで、
  メタデータの変更では行いません。変更のない保存や `.cloupe` の再オープンで
  ピラミッドが消えることはなくなりました。構築中も以前のパス（1024 px バンドと
  詳細ベルト）は動作し続け、構築はアイドル時に行われます：まず可視レベル、
  次に概要ベース、粗いレベル、最後に高コストなレベル 0。各レベルはライブ
  レイヤーと同じストローク規則でジオメトリからラスタライズされるため、
  ライブタイルからディスクへの切替で見た目は変わりません。編集してもレイヤーは
  消えません：影響を受けたセルは古いものとして印が付き、バックグラウンド構築が
  新しいビットマップに差し替えるまで旧ビットマップが覆います — ラスターと
  ベクターの切替は見えません。ジオメトリが常に真の情報源です：クリックと
  ホバーはどのズームでもジオメトリに対して判定され、ラスターは表示専用です。
  密なレイヤー（10⁵ オブジェクト）でもズームが固まりません。
  **View → Overview annotations** で概要表示を切替：「Vectors only」（既定）、
  「Faction map」、「Map + vectors」。ファクションマップは任意機能です：占有率を
  画面上約 2 px のグリッドにビン分けし、各セルを優勢クラスに割り当て（色が
  混ざって濁ることはありません）、細い境界線だけを描きます — ファクション同士が
  接する箇所と注釈済み組織の縁に沿って。塗りつぶしはないので組織が主役のまま
  です。`clu:` セット（スポットの発現クラスター）はマップから除外されます。
  ファクション領域をクリックすると選択され、ローカルメンバーが一覧表示されます。
  破線枠はオブジェクトの正確な境界に追従し、ズームインすると個々の図形が現れます。
  マップのズーム範囲外ではグループマーカーを使用します：画面上約 96 px のグリッド
  （×2 段階）、マーカーサイズはメンバー数に応じて拡大し、ラベルなし。
  「Vectors only」では合成グループ化はなく、クリックするとカーソル下の実オブジェクト
  （または何もない場合は何も選択しない）を選択し、このモードに切り替えると選択中の
  グループが解除されます。行の横の「zoom」リンクでオブジェクトにズームします。
  **View → Auto-zoom from group list** を有効にすると通常クリックでズームします
  （既定はオフ）。マップとグループは合成物であり、サイドカー、undo、エクスポートに
  は決して入らず、空間インデックスを持つレイヤー（>512 オブジェクト）にのみ
  描画されます。
- **アノテーション：** DAG 階層を持つ名前付きセット、多対多の所属、
  GeoJSON サイドカー + バイナリキャッシュ（parquet/WKB）、COCO と QuPath の
  インポート。
- **ツール：** Select / Move / Point / Rectangle / Ellipse / Line / Polygon、
  undo、オブジェクトのドラッグ、インスペクターカード、コンテキストメニュー。
  閲覧と編集は分離されています：Select ではマウスはパンと選択のみ、Move ツール
  （`T`）だけがオブジェクトを移動します。Move 中の矢印キーは選択を 1 px
  移動します（Shift で 10 px）。
- **ワークスペース：** スライドタブ、アクティビティバー、Output パネル、
  ミニマップ、コマンドパレット、分割ビュー、カーソル情報（µm、RGB）、
  アニメーション付き起動スプラッシュ。
- **拡張機能：** 内蔵フレームワーク。Pixel Classifier（例からの学習：クラスと
  学習済みモデルはスライドの隣に保存され、再オープン時に復元されます。`pc:`
  セットへのキャプチャ、ライブオーバーレイと学習はバックグラウンドで実行。
  選択レベル／可視領域／選択オブジェクトに対して予測を作成可能。再実行すると
  前回の結果を置き換え、1 ステップで undo できます）。

## インストール

Windows ユーザーは [GitHub Releases](https://github.com/ounme/slideviewer/releases/latest)
からポータブルな `SlideViewer.exe` をダウンロードできます。Python 3.10 以上が
必要です（3.12 でテスト済み）。PyPI からのクイックインストール：

```bash
pip install slideviewer-wsi
# または分離したデスクトップインストール：
pipx install slideviewer-wsi
slideviewer [slide]
```

ソースから：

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

`requirements.txt` にはビューアの依存関係とインポートスクリプトが含まれます。
パッケージとしてインストールするには：

```powershell
pip install -e ".[data,dev]"
```

## 実行

```powershell
python SlideViewer.py [slide]
# または
python -m slideviewer [slide]
# または pip install -e . の後
slideviewer [slide]
```

スライドをウィンドウにドラッグ＆ドロップすることもできます。サイドカーの
アノテーション（`<slide>.annotations.json`）はスライドの隣にある場合、自動的に
読み込まれます。

## キーボードショートカット

| キー | 操作 |
|---|---|
| `Ctrl+O` | スライドを開く |
| `Ctrl+Shift+O` | `.cloupe` / 投影を開く |
| `Ctrl+0` / `Ctrl+1` | 全体表示 / 100%（スライド 1 px = 画面 1 px） |
| `Ctrl+2` | 分割ビュー（同期された第 2 ペイン） |
| `Ctrl+Shift+P` | 第 2 ペインでスライドを開く |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / ダブルクリック | ポリゴンを閉じる |
| `Esc` | 下書きをキャンセル / Select に戻る |
| `Ctrl+Z` | 元に戻す（追加 / 削除 / 移動） |
| `Ctrl+S` | サイドカーを保存（JSON + バイナリキャッシュ） |
| `A` | アノテーションの表示/非表示 |
| `F3` / `Shift+F3` | 次 / 前のオブジェクト |
| `M` | ミニマップ |
| `Ctrl+K` | コマンドパレット |
| `Ctrl+Shift+B` | 明るさ / コントラスト / ガンマ |
| `` Ctrl+` `` | Output パネル |

## アノテーション

標準形式は `<slide>.annotations.json` です：

- `sets` — セット登録：`id`、`name`、`color`、`parents`（DAG）、`alpha`、
  `properties`（クラスターのマーカー遺伝子など）；
- `features` — GeoJSON オブジェクト。`properties.sets`（多対多）、
  `properties.classification`（QuPath 互換）、`source`、`confidence` を持つ；
- 座標は常にレベル 0 のピクセルです。

その隣に `<slide>.annotations.bin`（parquet：WKB ジオメトリ + メタデータ内の
セット登録）と `<slide>.annotations.props.json` があります。JSON が真の情報源で、
キャッシュは JSON より古くない間だけ使用されます。壊れたキャッシュは無視されます。

## スクリプト

| スクリプト | 目的 |
|---|---|
| `fetch_hest.py` | HEST-1k サンプルのダウンロード（HF トークンが必要） |
| `import_hest.py` | CellViT ポリゴン + Visium スポット → サイドカー |
| `import_hest_xenium.py` | Xenium 細胞 → 発現クラスター |
| `import_xenium.py` | 10x Xenium → アフィン整列によるサイドカー生成 |
| `import_monusac.py` | MoNuSAC parquet → PNG + サイドカー（2 つのセット軸） |
| `annotate_clusters.py` | セットのプロパティにマーカーとクラスター構成を付与 |
| `make_midog_annotations.py` | COCO（MIDOG++）→ サイドカー |
| `export_tiles.py` | データセット：タイル、uint16 マスク、COCO、マニフェスト |
| `make_test_slide.py` | テスト用の合成 OME-TIFF |
| `bench_view.py` | レンダリングベンチマーク（オフスクリーン） |

学習方法は [TRAINING.md](TRAINING.md) に記載されています。

## テスト

```bash
python tests/smoke_test.py     # スタンドアロン実行
python -m pytest               # 同じチェックを pytest で実行
python -m pytest -m "not data" # スライド不要のチェック
```

テストはオフスクリーンで実行されます（`QT_QPA_PLATFORM=offscreen`）。一部の
チェックは `test_data/` のファイルを必要とし、`data` とマークされています：
ファイルがない場合はスキップされ、基本セットは
`python scripts/make_test_slide.py` で生成されます。実行中は QSettings が一時
INI ファイルにリダイレクトされ、各チェックの前にクリアされるため、テストは
実行順序に依存しません。

## ビルド（PyInstaller）

```powershell
.\scripts\build_exe.ps1 -OneFile   # 単一のポータブル dist\SlideViewer.exe
.\scripts\build_exe.ps1            # フォルダー dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # フォルダー + dist\SlideViewer-win64.zip
```

共有には `-OneFile` が最も便利です：単一の `dist\SlideViewer.exe` を生成し、
ダブルクリックで起動します（起動時に一時フォルダーへ展開されます）。onedir
版では `dist/SlideViewer` フォルダー全体をコピーしてください。中間の `build/`
フォルダーはビルド後に削除されます — その中の
`build/SlideViewer/SlideViewer.exe` は単体で動作するアプリではありません。
PyInstaller は `.\.venv\Scripts\python.exe -m pip install pyinstaller` で
インストールします。Qt プラグインは自動的に検出されます。

## アーキテクチャ

```
slideviewer/
  app.py          QApplication の作成とテーマ
  splash.py       アニメーション付き起動スプラッシュ
  icon.py         アプリケーションアイコン（スプラッシュの QPainter レンズ）
  titlebar.py     メニュー統合型のダークでフレームレスのタイトルバー
  mainwindow.py   ウィンドウ：メニュー、ツールバー、ステータスバー、ドラッグ＆ドロップ
  ui/             ウィンドウ用ミックスイン：documents（タブ）、sidebar、object_card、editing
  viewport.py     ピラミッド描画、ズーム/パン、プリフェッチ
  overlay.py      アノテーションレイヤー（ベクタータイル、LOD、ヒットテスト）
  vectortiles.py  スライド隣に保存する永続 PNG ピラミッド（マニフェスト、LRU）
  sources.py      バックエンドファクトリー、tifffile+zarr による OME-TIFF
  svs.py          ネイティブ Aperio SVS リーダー
  qptiff.py       ネイティブ QPTIFF リーダー（チャンネル = ピラミッド）
  cloupe.py       10x Loupe リーダー（投影とトラック）
  annotations.py  セット/オブジェクトモデル、GeoJSON、バイナリキャッシュ
  wkbio.py        parquet キャッシュ用の WKB ↔ GeoJSON 座標変換
  loader.py       ワーカープール、GUI スレッドへのタイル配信
  cache.py        LRU：QPixmap（GUI）とデコード済み ndarray（ワーカー）
  profile.py      ハードウェア検出 → パイプラインパラメーター
  extensions/     拡張フレームワーク + Pixel Classifier
```

重要な不変条件：ワーカーは `numpy` のみを扱い、すべての `QPixmap` とウィジェット
へのアクセスは GUI スレッドで行います。各タイルリクエストは `generation`
（スライド/チャンネルの同一性）と `epoch`（ビュー状態）を持ち、古い結果は
ピックスマップを作成する前に破棄されます。

## ライセンスと帰属

Apache-2.0、[LICENSE](LICENSE) を参照してください。

Apache-2.0 は、SlideViewer または派生物をソース形式・バイナリ形式で再配布する
際に、著作権表示、`LICENSE`、[NOTICE](NOTICE) を保持することを要求します。
研究、製品、公開プロジェクトで SlideViewer を使用する場合は、以下をクレジット
してください：

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

引用メタデータは [CITATION.cff](CITATION.cff) にあります。

サードパーティ製コンポーネントとそのライセンスは
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) に記載されています。
