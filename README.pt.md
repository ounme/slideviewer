# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="Tela de inicialização do SlideViewer" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | [中文](README.zh.md) | [Español](README.es.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | **Português** | [日本語](README.ja.md)

**SlideViewer é um visualizador leve e de código aberto de imagens de lâmina
inteira (WSI) para histologia e patologia digital, escrito em Python + PySide6.**

Procurando um **visualizador de histologia em Python**, um **visualizador de
imagens de lâmina inteira em Python**, um **visualizador de SVS / OME-TIFF /
QPTIFF** ou uma **alternativa sem OpenSlide / no estilo QuPath** para navegar e
anotar lâminas de patologia? O SlideViewer lê lâminas piramidais com seus
próprios leitores nativos (sem OpenSlide), renderiza centenas de milhares de
anotações celulares como blocos de imagem pré-gerados, oferece suporte a
sidecars QuPath/GeoJSON e inclui um **Pixel Classifier** integrado para
treinamento por exemplos. Funciona no Windows e no Linux e pode ser empacotado
como um único `.exe` portátil.

**Palavras-chave:** visualizador WSI Python, imagens de lâmina inteira,
visualizador de histologia, histopatologia, patologia digital, visualizador de
imagens de patologia, visualizador de bioimagens, microscopia, Aperio SVS,
OME-TIFF, HEST, QPTIFF, 10x Genomics Loupe / cloupe, QuPath GeoJSON, alternativa
ao OpenSlide, PySide6, Qt, blocos vetoriais.

---

## Demonstração

![Inicialização do SlideViewer, carregamento e fluxo da GUI](docs/images/demo-startup.gif)

*Inicialização completa: splash animado → carregamento → transição suave para a
GUI → zoom, deslocamento e seleção de uma célula (os vetores são pré-decodificados
em cada etapa).*

> As imagens de demonstração mostram a amostra HEST-1k `INT10` (MahmoodLab,
> CC BY-NC-SA 4.0) — atribuição e licença em
> [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md).
> Essas mídias são derivadas não comerciais e não são cobertas pela licença de
> código Apache-2.0.

## Recursos

- **Idiomas da interface:** inglês, russo, chinês e espanhol — alterne ao vivo
  em **View → Language** (a escolha fica salva em QSettings).
- **Formatos:** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF, TIFF
  piramidais HEST), `.qptiff` (fluorescência multicanal), `.png/.jpg/.bmp`,
  `.cloupe` (projeções 10x Loupe como cenas de pontos).
- **Renderização:** blocos de 256 px, LOD, placeholders de níveis em cache,
  prefetch, redução DWT para JPEG2000, perfil de hardware adaptativo. O LOD de
  anotações é um **segundo conjunto de blocos**: na primeira abertura de uma
  lâmina com anotações em sidecar, a geometria é rasterizada uma vez em uma
  pirâmide persistente `<slide>.vectiles/` na grade de blocos da imagem base —
  pastas `L<n>` e `<tx>_<ty>.png` para cada bloco `256 × downsample` (mais 4 px
  de margem transparente para não cortar formas nas bordas dos blocos). Os
  blocos são armazenados em resolução 2× (512 px), então a camada nunca fica
  mais borrada que a própria imagem. `manifest.json` registra a lâmina, o
  sidecar, o estilo, os níveis, a contagem de arquivos por nível e os níveis
  concluídos; ao reabrir, os PNGs são apenas lidos e decodificados em um cache
  LRU — nenhuma rasterização da geometria. Um PNG ausente em um nível concluído
  (excluído manualmente ou truncado durante uma cópia) é detectado pela contagem
  e reconstruído em segundo plano em vez de deixar um buraco. O cache só é
  reconstruído quando o *conteúdo* das anotações muda (hash do sidecar), não
  seus metadados: salvamentos sem alterações e a reabertura de `.cloupe` não
  apagam mais a pirâmide. Durante a construção, os caminhos anteriores (faixas
  de 1024 px e a faixa de detalhe) continuam funcionando, e a construção roda em
  ociosidade: nível visível primeiro, depois base da visão geral, níveis
  grosseiros e só então o caro nível 0. Cada nível é rasterizado da geometria
  com as mesmas regras de traço da camada ao vivo, então a troca dos blocos ao
  vivo para o disco não muda a aparência. A edição não apaga a camada: as
  células afetadas são marcadas como desatualizadas, o bitmap antigo continua
  cobrindo-as enquanto uma construção em segundo plano troca pelo novo — nenhuma
  transição raster/vetor fica visível. A geometria continua sendo a fonte da
  verdade: clique e hover são testados contra ela em todo zoom; o raster é
  apenas exibição. Uma camada densa (10⁵ objetos) não congela o zoom.
  **View → Overview annotations** alterna a visão geral: “Vectors only”
  (padrão), “Faction map” e “Map + vectors”. O mapa de facções é opcional: a
  ocupação é agrupada em uma grade de ~2 px de tela, cada célula vai para a
  classe dominante (as cores nunca se misturam em lama) e apenas bordas finas
  são desenhadas — onde as facções se tocam e ao longo da borda do tecido
  anotado. Não há preenchimento, o tecido continua sendo a imagem principal;
  conjuntos `clu:` (clusters de expressão de spots) são excluídos do mapa.
  Clicar em uma região de facção a seleciona e lista seus membros locais; uma
  moldura tracejada segue os limites exatos do objeto, e o zoom revela as formas
  individuais. Acima da faixa de zoom do mapa, são usados marcadores de grupo:
  grade de ~96 px de tela (×2 níveis), tamanho do marcador cresce com o número
  de membros, sem rótulo. Em “Vectors only” não há agrupamento sintético: um
  clique seleciona o objeto real sob o cursor (ou nada), e mudar para esse modo
  limpa o grupo selecionado. O link “zoom” ao lado de uma linha aproxima o
  objeto; **View → Auto-zoom from group list** ativa o zoom com clique simples
  (desligado por padrão). O mapa e os grupos são sintéticos — nunca vão para o
  sidecar, para o undo ou para a exportação, e só são desenhados para camadas
  com índice espacial (>512 objetos).
- **Anotações:** conjuntos nomeados com hierarquia em DAG, associação
  muitos-para-muitos, sidecar GeoJSON + cache binário (parquet/WKB), importação
  COCO e QuPath.
- **Ferramentas:** Select / Move / Point / Rectangle / Ellipse / Line / Polygon,
  undo, arrasto de objetos, cartão de inspeção, menu de contexto. Visualização e
  edição são separadas: no Select o mouse apenas desloca a vista e seleciona;
  apenas a ferramenta Move (`T`) desloca objetos; as setas no Move ajustam a
  seleção em 1 px (Shift — 10).
- **Área de trabalho:** abas de lâminas, barra de atividades, painel Output,
  minimapa, paleta de comandos, split-view, telemetria do cursor (µm, RGB),
  splash de inicialização animado.
- **Extensões:** framework integrado; Pixel Classifier (treinamento por
  exemplos: classes e modelo treinado ficam salvos ao lado da lâmina e são
  restaurados ao reabrir; captura no conjunto `pc:`, overlay ao vivo e
  treinamento em segundo plano; previsões podem ser criadas para o nível
  selecionado / área visível / objeto selecionado; executar novamente substitui
  o resultado anterior e é desfeito em uma única etapa).

## Instalação

Usuários do Windows podem baixar o `SlideViewer.exe` portátil nas
[versões do GitHub](https://github.com/ounme/slideviewer/releases/latest).
Requer Python 3.10+ (testado em 3.12). Instalação rápida via PyPI:

```bash
pip install slideviewer-wsi
# ou instalação de desktop isolada:
pipx install slideviewer-wsi
slideviewer [slide]
```

A partir do código-fonte:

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

`requirements.txt` inclui as dependências do visualizador e os scripts de
importação. Para instalar como pacote:

```powershell
pip install -e ".[data,dev]"
```

## Execução

```powershell
python SlideViewer.py [slide]
# ou
python -m slideviewer [slide]
# ou, após pip install -e .
slideviewer [slide]
```

Você também pode arrastar uma lâmina para a janela. Anotações em sidecar
(`<slide>.annotations.json`) são carregadas automaticamente quando estão ao lado
da lâmina.

## Atalhos de teclado

| Teclas | Ação |
|---|---|
| `Ctrl+O` | Abrir lâmina |
| `Ctrl+Shift+O` | Abrir `.cloupe` / projeção |
| `Ctrl+0` / `Ctrl+1` | Ajustar / 100% (1 px da lâmina = 1 px da tela) |
| `Ctrl+2` | Split-view (segundo painel sincronizado) |
| `Ctrl+Shift+P` | Abrir lâmina no segundo painel |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / clique duplo | Fechar polígono |
| `Esc` | Cancelar rascunho / voltar para Select |
| `Ctrl+Z` | Desfazer (adicionar / excluir / mover) |
| `Ctrl+S` | Salvar sidecar (JSON + cache binário) |
| `A` | Mostrar/ocultar anotações |
| `F3` / `Shift+F3` | Próximo / anterior objeto |
| `M` | Minimapa |
| `Ctrl+K` | Paleta de comandos |
| `Ctrl+Shift+B` | Brilho / Contraste / Gama |
| `` Ctrl+` `` | Painel Output |

## Anotações

O formato canônico é `<slide>.annotations.json`:

- `sets` — registro de conjuntos: `id`, `name`, `color`, `parents` (DAG),
  `alpha`, `properties` (ex.: genes marcadores de um cluster);
- `features` — objetos GeoJSON com `properties.sets` (muitos-para-muitos),
  `properties.classification` (compatibilidade QuPath), `source`, `confidence`;
- as coordenadas são sempre pixels do nível 0.

Ao lado ficam `<slide>.annotations.bin` (parquet: geometria WKB + registro de
conjuntos nos metadados) e `<slide>.annotations.props.json`. O JSON continua
sendo a fonte da verdade; o cache é usado enquanto não estiver mais antigo que o
JSON. Um cache corrompido é ignorado.

## Scripts

| Script | Finalidade |
|---|---|
| `fetch_hest.py` | baixar amostras HEST-1k (requer token HF) |
| `import_hest.py` | polígonos CellViT + spots Visium → sidecar |
| `import_hest_xenium.py` | células Xenium → clusters de expressão |
| `import_xenium.py` | 10x Xenium → sidecar via alinhamento afim |
| `import_monusac.py` | parquet MoNuSAC → PNG + sidecar (dois eixos de conjuntos) |
| `annotate_clusters.py` | marcadores e composição de clusters nas propriedades do conjunto |
| `make_midog_annotations.py` | COCO (MIDOG++) → sidecar |
| `export_tiles.py` | conjunto de dados: blocos, máscaras uint16, COCO, manifesto |
| `make_test_slide.py` | OME-TIFF sintético para testes |
| `bench_view.py` | benchmark de renderização (offscreen) |

A metodologia de treinamento é descrita em [TRAINING.md](TRAINING.md).

## Testes

```bash
python tests/smoke_test.py     # executor autônomo
python -m pytest               # mesmas verificações via pytest
python -m pytest -m "not data" # verificações que não precisam de lâmina
```

Os testes rodam em modo offscreen (`QT_QPA_PLATFORM=offscreen`). Algumas
verificações precisam de arquivos em `test_data/` e são marcadas como `data`:
sem os arquivos, são ignoradas; o conjunto base é gerado por
`python scripts/make_test_slide.py`. O QSettings é redirecionado para um arquivo
INI temporário durante a execução e limpo antes de cada verificação, então os
testes não dependem da ordem.

## Compilação (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # único dist\SlideViewer.exe portátil
.\scripts\build_exe.ps1            # pasta dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # pasta + dist\SlideViewer-win64.zip
```

`-OneFile` é o mais prático para compartilhar: gera um único
`dist\SlideViewer.exe` aberto com duplo clique (ele se descompacta em uma pasta
temporária na inicialização). Na variante onedir, copie a pasta inteira
`dist/SlideViewer`. A pasta intermediária `build/` é removida após a compilação
— seu `build/SlideViewer/SlideViewer.exe` não é uma aplicação independente.
Instale o PyInstaller com
`.\.venv\Scripts\python.exe -m pip install pyinstaller`; os plugins Qt são
detectados automaticamente.

## Arquitetura

```
slideviewer/
  app.py          criação do QApplication e tema
  splash.py       splash de inicialização animado
  icon.py         ícone do aplicativo (lente QPainter do splash)
  titlebar.py     barra de título escura sem moldura com menu integrado
  mainwindow.py   janela: menus, barras de ferramentas, barra de status, arrastar e soltar
  ui/             mixins da janela: documents (abas), sidebar, object_card, editing
  viewport.py     renderização em pirâmide, zoom/deslocamento, prefetch
  overlay.py      camada de anotações (blocos vetoriais, LOD, hit-test)
  vectortiles.py  pirâmide PNG persistente ao lado da lâmina (manifesto, LRU)
  sources.py      fábrica de backends, OME-TIFF via tifffile+zarr
  svs.py          leitor nativo Aperio SVS
  qptiff.py       leitor nativo QPTIFF (canais = pirâmides)
  cloupe.py       leitor 10x Loupe (projeções e trilhas)
  annotations.py  modelo conjunto/objeto, GeoJSON, cache binário
  wkbio.py        coordenadas WKB ↔ GeoJSON para o cache parquet
  loader.py       pool de workers, entrega de blocos para a thread da GUI
  cache.py        LRU: QPixmap (GUI) e ndarray decodificado (workers)
  profile.py      sondagem de hardware → parâmetros do pipeline
  extensions/     framework de extensões + Pixel Classifier
```

Invariante principal: os workers operam apenas com `numpy`; todo `QPixmap` e
qualquer acesso a widget acontecem na thread da GUI. Cada solicitação de bloco
carrega `generation` (identidade da lâmina/canal) e `epoch` (estado da vista),
para que resultados antigos sejam descartados antes de criar um pixmap.

## Licença e atribuição

Apache-2.0, consulte [LICENSE](LICENSE).

A Apache-2.0 exige manter os avisos de copyright, `LICENSE` e [NOTICE](NOTICE)
ao redistribuir o SlideViewer ou obras derivadas em formato de código-fonte ou
binário. Se você usar o SlideViewer em pesquisa, um produto ou um projeto
público, por favor credite:

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

Os metadados de citação estão em [CITATION.cff](CITATION.cff).

Componentes de terceiros e suas licenças estão listados em
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
