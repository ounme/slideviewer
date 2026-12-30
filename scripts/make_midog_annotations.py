"""Generate annotation sidecars from the MIDOG++ COCO JSON.

Usage:
    python scripts/make_midog_annotations.py [midog_json] [tiff ...]

Defaults convert every *.tiff sitting next to test_data/midogpp/MIDOGpp.json
into ``<tiff>.annotations.json`` (SlideViewer loads it automatically).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

#: Per-category display colors (index by MIDOG category id).
CATEGORY_COLORS = {
    1: (220, 40, 40),    # mitotic figure — red
    2: (50, 120, 220),   # not mitotic figure — blue
}


def main(argv: list[str]) -> int:
    from slideviewer.annotations import AnnotationStore

    json_path = Path(argv[1]) if len(argv) > 1 else ROOT / "test_data" / "midogpp" / "MIDOGpp.json"
    if len(argv) > 2:
        tiffs = [Path(a) for a in argv[2:]]
    else:
        tiffs = sorted(json_path.parent.glob("*.tiff"))

    total = 0
    for tiff in tiffs:
        store = AnnotationStore.from_coco(json_path, tiff.name)
        for cat_id, color in CATEGORY_COLORS.items():
            s = store.sets.get(f"cat_{cat_id}")
            if s is not None:
                s.color = color
        sidecar = store.save_sidecar_for(tiff)
        print(f"{tiff.name}: {len(store.objects)} objects -> {sidecar}")
        total += len(store.objects)
    print(f"done, {total} objects total")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
