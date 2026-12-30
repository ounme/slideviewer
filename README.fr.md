# SlideViewer

<p align="center">
  <img src="docs/images/splash.png" alt="Écran de démarrage de SlideViewer" width="760">
</p>

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Qt / PySide6](https://img.shields.io/badge/Qt-PySide6-41cd52)
![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)
[![PyPI](https://img.shields.io/pypi/v/slideviewer-wsi.svg)](https://pypi.org/project/slideviewer-wsi/)
[![GitHub release](https://img.shields.io/github/v/release/ounme/slideviewer.svg)](https://github.com/ounme/slideviewer/releases/latest)

🌐 [English](README.md) | [Русский](README.ru.md) | [中文](README.zh.md) | [Español](README.es.md) | [Deutsch](README.de.md) | **Français** | [Português](README.pt.md) | [日本語](README.ja.md)

**SlideViewer est une visionneuse légère et open source d'images de lames
entières (WSI) pour l'histologie et la pathologie numérique, écrite en
Python + PySide6.**

Vous cherchez une **visionneuse d'histologie en Python**, une **visionneuse
d'images de lames entières en Python**, une **visionneuse SVS / OME-TIFF /
QPTIFF** ou une **alternative sans OpenSlide / de style QuPath** pour parcourir
et annoter des lames de pathologie ? SlideViewer lit les lames pyramidales avec
ses propres lecteurs natifs (sans OpenSlide), affiche des centaines de milliers
d'annotations cellulaires sous forme de tuiles d'image pré-calculées, prend en
charge les sidecars QuPath/GeoJSON et intègre un **Pixel Classifier** entraîné
par l'exemple. Fonctionne sous Windows et Linux ; peut être empaqueté en un seul
`.exe` portable.

**Mots-clés :** visionneuse WSI Python, imagerie de lame entière, visionneuse
d'histologie, histopathologie, pathologie numérique, visionneuse d'images de
pathologie, visionneuse de bio-images, microscopie, Aperio SVS, OME-TIFF, HEST,
QPTIFF, 10x Genomics Loupe / cloupe, QuPath GeoJSON, alternative OpenSlide,
PySide6, Qt, tuiles vectorielles.

---

## Démonstration

![Démarrage de SlideViewer, chargement et flux de travail GUI](docs/images/demo-startup.gif)

*Démarrage complet : splash animé → chargement → fondu enchaîné vers l'interface
→ zoom, déplacement et sélection d'une cellule (les vecteurs sont pré-décodés à
chaque étape).*

> Les images de démonstration utilisent l'échantillon HEST-1k `INT10`
> (MahmoodLab, CC BY-NC-SA 4.0) — attribution et licence dans
> [docs/images/ATTRIBUTION.md](docs/images/ATTRIBUTION.md).
> Ces médias sont des dérivés non commerciaux et ne relèvent pas de la licence
> de code Apache-2.0.

## Fonctionnalités

- **Langues de l'interface :** anglais, russe, chinois et espagnol — basculez à
  chaud dans **View → Language** (le choix est enregistré dans QSettings).
- **Formats :** `.svs` (Aperio, JPEG/JPEG2000), `.tif/.tiff` (OME-TIFF, TIFF
  pyramidaux HEST), `.qptiff` (fluorescence multicanal), `.png/.jpg/.bmp`,
  `.cloupe` (projections 10x Loupe sous forme de scènes de points).
- **Rendu :** tuiles de 256 px, LOD, placeholders issus des niveaux en cache,
  préchargement, réduction DWT pour JPEG2000, profil matériel adaptatif. Le LOD
  des annotations est une **seconde image de tuiles** : à la première ouverture
  d'une lame avec annotations sidecar, la géométrie est rastérisée une fois dans
  une pyramide persistante `<slide>.vectiles/` alignée sur la grille de tuiles
  de l'image de base — dossiers `L<n>` et `<tx>_<ty>.png` pour chaque tuile
  `256 × downsample` (avec 4 px de marge transparente pour ne pas couper les
  formes aux bords des tuiles). Les tuiles sont stockées à une résolution 2×
  (512 px), la couche n'est donc jamais plus floue que l'image elle-même.
  `manifest.json` enregistre la lame, le sidecar, le style, les niveaux, le
  nombre de fichiers par niveau et les niveaux terminés ; à la réouverture, les
  PNG sont uniquement lus et décodés dans un cache LRU — aucune rastérisation de
  géométrie. Un PNG manquant dans un niveau terminé (supprimé manuellement ou
  tronqué lors d'une copie) est détecté par le compteur et reconstruit en
  arrière-plan au lieu de laisser un trou. Le cache n'est reconstruit que lorsque
  le *contenu* des annotations change (hash du sidecar), pas ses métadonnées :
  les enregistrements sans modification et la réouverture de `.cloupe` n'effacent
  plus la pyramide. Pendant sa construction, les chemins précédents (bandes de
  1024 px et bande de détail) continuent de fonctionner et la construction se
  fait au repos : niveau visible d'abord, puis base de la vue d'ensemble,
  niveaux grossiers, et seulement ensuite le niveau 0 coûteux. Chaque niveau est
  rastérisé depuis la géométrie avec les mêmes règles de trait que la couche
  live, le passage des tuiles live au disque ne change donc pas l'aspect.
  L'édition n'efface pas la couche : les cellules concernées sont marquées
  obsolètes, l'ancienne bitmap continue de les couvrir pendant qu'une
  construction en arrière-plan la remplace — aucune transition raster/vecteur
  visible. La géométrie reste la source de vérité : le clic et le survol sont
  testés contre elle à chaque zoom ; le raster n'est qu'affichage. Une couche
  dense (10⁵ objets) ne gèle pas le zoom. **View → Overview annotations**
  change la vue d'ensemble : « Vectors only » (par défaut), « Faction map » et
  « Map + vectors ». La carte de factions est optionnelle : l'occupation est
  regroupée sur une grille d'environ 2 px écran, chaque cellule va à la classe
  dominante (les couleurs ne se mélangent jamais en bouillie) et seules de
  fines bordures sont tracées — là où les factions se touchent et le long du
  bord du tissu annoté. Il n'y a pas de remplissage, le tissu reste l'image
  principale ; les ensembles `clu:` (clusters d'expression de spots) sont
  exclus de la carte. Cliquer sur une région de faction la sélectionne et liste
  ses membres locaux ; un cadre pointillé suit les limites exactes de l'objet,
  et le zoom révèle les formes individuelles. Au-delà de la plage de zoom de la
  carte, des marqueurs de groupe sont utilisés : grille d'environ 96 px écran
  (×2 niveaux), taille du marqueur proportionnelle au nombre de membres, sans
  étiquette. En « Vectors only », pas de regroupement synthétique : un clic
  sélectionne l'objet réel sous le curseur (ou rien), et passer dans ce mode
  efface le groupe sélectionné. Le lien « zoom » à côté d'une ligne zoome sur
  l'objet ; **View → Auto-zoom from group list** active le zoom au simple clic
  (désactivé par défaut). La carte et les groupes sont synthétiques — ils ne
  vont jamais dans le sidecar, l'undo ou l'export, et ne sont dessinés que pour
  les couches dotées d'un index spatial (>512 objets).
- **Annotations :** ensembles nommés avec hiérarchie en DAG, appartenance
  plusieurs-à-plusieurs, sidecar GeoJSON + cache binaire (parquet/WKB), import
  COCO et QuPath.
- **Outils :** Select / Move / Point / Rectangle / Ellipse / Line / Polygon,
  undo, déplacement d'objets, carte d'inspection, menu contextuel. Consultation
  et édition sont séparées : en Select, la souris ne fait que déplacer la vue
  et sélectionner ; seul l'outil Move (`T`) déplace les objets ; les flèches en
  Move décalent la sélection de 1 px (Shift — 10).
- **Espace de travail :** onglets de lames, barre d'activité, panneau Output,
  minimap, palette de commandes, split-view, télémétrie du curseur (µm, RVB),
  splash de démarrage animé.
- **Extensions :** framework intégré ; Pixel Classifier (entraînement par
  l'exemple : les classes et le modèle entraîné sont stockés à côté de la lame
  et restaurés à la réouverture ; capture dans l'ensemble `pc:`, overlay live
  et entraînement en arrière-plan ; les prédictions peuvent être créées pour le
  niveau sélectionné / la zone visible / l'objet sélectionné ; relancer remplace
  le résultat précédent et s'annule en une seule étape).

## Installation

Les utilisateurs Windows peuvent télécharger le fichier portable
`SlideViewer.exe` depuis les [versions GitHub](https://github.com/ounme/slideviewer/releases/latest).
Nécessite Python 3.10+ (testé sur 3.12). Installation rapide depuis PyPI :

```bash
pip install slideviewer-wsi
# ou installation de bureau isolée :
pipx install slideviewer-wsi
slideviewer [slide]
```

Depuis les sources :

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

`requirements.txt` contient les dépendances de la visionneuse et les scripts
d'import. Pour installer en tant que package :

```powershell
pip install -e ".[data,dev]"
```

## Lancement

```powershell
python SlideViewer.py [slide]
# ou
python -m slideviewer [slide]
# ou, après pip install -e .
slideviewer [slide]
```

Vous pouvez aussi glisser-déposer une lame dans la fenêtre. Les annotations
sidecar (`<slide>.annotations.json`) sont chargées automatiquement lorsqu'elles
se trouvent à côté de la lame.

## Raccourcis clavier

| Touches | Action |
|---|---|
| `Ctrl+O` | Ouvrir une lame |
| `Ctrl+Shift+O` | Ouvrir un `.cloupe` / une projection |
| `Ctrl+0` / `Ctrl+1` | Ajuster / 100 % (1 px de lame = 1 px écran) |
| `Ctrl+2` | Split-view (second volet synchronisé) |
| `Ctrl+Shift+P` | Ouvrir une lame dans le second volet |
| `V T R E L P Y` | Select / Move / Rectangle / Ellipse / Line / Polygon / Point |
| `Enter` / double-clic | Fermer le polygone |
| `Esc` | Annuler le brouillon / revenir à Select |
| `Ctrl+Z` | Annuler (ajout / suppression / déplacement) |
| `Ctrl+S` | Enregistrer le sidecar (JSON + cache binaire) |
| `A` | Afficher/masquer les annotations |
| `F3` / `Shift+F3` | Objet suivant / précédent |
| `M` | Minimap |
| `Ctrl+K` | Palette de commandes |
| `Ctrl+Shift+B` | Luminosité / Contraste / Gamma |
| `` Ctrl+` `` | Panneau Output |

## Annotations

Le format canonique est `<slide>.annotations.json` :

- `sets` — registre des ensembles : `id`, `name`, `color`, `parents` (DAG),
  `alpha`, `properties` (par ex. gènes marqueurs d'un cluster) ;
- `features` — objets GeoJSON avec `properties.sets` (plusieurs-à-plusieurs),
  `properties.classification` (compatibilité QuPath), `source`, `confidence` ;
- les coordonnées sont toujours en pixels de niveau 0.

À côté se trouvent `<slide>.annotations.bin` (parquet : géométrie WKB + registre
des ensembles dans les métadonnées) et `<slide>.annotations.props.json`. Le JSON
reste la source de vérité ; le cache est utilisé tant qu'il n'est pas plus
ancien que le JSON. Un cache corrompu est ignoré.

## Scripts

| Script | Rôle |
|---|---|
| `fetch_hest.py` | télécharger les échantillons HEST-1k (jeton HF requis) |
| `import_hest.py` | polygones CellViT + spots Visium → sidecar |
| `import_hest_xenium.py` | cellules Xenium → clusters d'expression |
| `import_xenium.py` | 10x Xenium → sidecar par alignement affine |
| `import_monusac.py` | parquet MoNuSAC → PNG + sidecar (deux axes d'ensembles) |
| `annotate_clusters.py` | marqueurs et composition des clusters dans les propriétés d'ensemble |
| `make_midog_annotations.py` | COCO (MIDOG++) → sidecar |
| `export_tiles.py` | jeu de données : tuiles, masques uint16, COCO, manifest |
| `make_test_slide.py` | OME-TIFF synthétique pour les tests |
| `bench_view.py` | benchmark de rendu (offscreen) |

La méthodologie d'entraînement est décrite dans [TRAINING.md](TRAINING.md).

## Tests

```bash
python tests/smoke_test.py     # runner autonome
python -m pytest               # mêmes vérifications via pytest
python -m pytest -m "not data" # vérifications sans lame
```

Les tests s'exécutent en mode offscreen (`QT_QPA_PLATFORM=offscreen`). Certaines
vérifications nécessitent des fichiers dans `test_data/` et sont marquées
`data` : sans ces fichiers, elles sont ignorées ; l'ensemble de base est généré
par `python scripts/make_test_slide.py`. QSettings est redirigé vers un fichier
INI temporaire pendant l'exécution et vidé avant chaque vérification, les tests
ne dépendent donc pas de leur ordre.

## Compilation (PyInstaller)

```powershell
.\scripts\build_exe.ps1 -OneFile   # un seul dist\SlideViewer.exe portable
.\scripts\build_exe.ps1            # dossier dist\SlideViewer\SlideViewer.exe
.\scripts\build_exe.ps1 -Zip       # dossier + dist\SlideViewer-win64.zip
```

`-OneFile` est le plus pratique à partager : il produit un seul
`dist\SlideViewer.exe` qui se lance par double-clic (il se décompresse dans un
dossier temporaire au démarrage). Avec la variante onedir, copiez tout le
dossier `dist/SlideViewer`. Le dossier intermédiaire `build/` est supprimé après
la compilation — son `build/SlideViewer/SlideViewer.exe` n'est pas une
application autonome. Installez PyInstaller avec
`.\.venv\Scripts\python.exe -m pip install pyinstaller` ; les plugins Qt sont
détectés automatiquement.

## Architecture

```
slideviewer/
  app.py          création de QApplication et thème
  splash.py       splash de démarrage animé
  icon.py         icône de l'application (lentille QPainter du splash)
  titlebar.py     barre de titre sombre sans cadre avec menu intégré
  mainwindow.py   fenêtre : menus, barres d'outils, barre d'état, glisser-déposer
  ui/             mixins de fenêtre : documents (onglets), sidebar, object_card, editing
  viewport.py     rendu pyramidal, zoom/déplacement, préchargement
  overlay.py      couche d'annotations (tuiles vectorielles, LOD, hit-test)
  vectortiles.py  pyramide PNG persistante à côté de la lame (manifest, LRU)
  sources.py      fabrique de backends, OME-TIFF via tifffile+zarr
  svs.py          lecteur natif Aperio SVS
  qptiff.py       lecteur natif QPTIFF (canaux = pyramides)
  cloupe.py       lecteur 10x Loupe (projections et pistes)
  annotations.py  modèle ensemble/objet, GeoJSON, cache binaire
  wkbio.py        coordonnées WKB ↔ GeoJSON pour le cache parquet
  loader.py       pool de workers, livraison des tuiles au thread GUI
  cache.py        LRU : QPixmap (GUI) et ndarray décodé (workers)
  profile.py      sonde matérielle → paramètres du pipeline
  extensions/     framework d'extensions + Pixel Classifier
```

Invariant clé : les workers manipulent uniquement `numpy` ; tout `QPixmap` et
tout accès à un widget se font sur le thread GUI. Chaque requête de tuile porte
`generation` (identité lame/canal) et `epoch` (état de la vue), afin que les
résultats obsolètes soient écartés avant la création d'une pixmap.

## Licence et attribution

Apache-2.0, voir [LICENSE](LICENSE).

Apache-2.0 exige de conserver le copyright ainsi que les mentions `LICENSE` et
[NOTICE](NOTICE) lors de la redistribution de SlideViewer ou de travaux dérivés,
sous forme source ou binaire. Si vous utilisez SlideViewer dans des recherches,
un produit ou un projet public, merci de créditer :

> **SlideViewer** by Nickita Panin (ounme) — https://github.com/ounme/slideviewer

Les métadonnées de citation sont disponibles dans [CITATION.cff](CITATION.cff).

Les composants tiers et leurs licences sont listés dans
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
