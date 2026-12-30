"""Fetch HEST-1k samples (H&E WSI + per-cell segmentation + ST) for viewing.

HEST (MahmoodLab) is gated on HuggingFace (CC BY-NC-SA 4.0): a free HF
account must accept the dataset terms once, then a token unlocks downloads.

Setup (one time, ~2 minutes):
    1. https://huggingface.co/datasets/MahmoodLab/hest -> "Agree and access"
    2. https://huggingface.co/settings/tokens -> New token (read)
    3. set HF_TOKEN=<token>  (or pass --token)

Usage:
    python scripts/fetch_hest.py INT10 INT12
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", default=["INT10"])
    ap.add_argument("--token", default=os.environ.get("HF_TOKEN", ""))
    ap.add_argument("--out", default=str(ROOT / "test_data" / "hest"))
    args = ap.parse_args()

    from huggingface_hub import hf_hub_download

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for sid in args.ids:
        for pattern in (f"wsis/{sid}.tif",
                        f"cellvit_seg/{sid}_cellvit_seg.parquet",
                        f"st/{sid}.h5ad",
                        f"metadata/{sid}.json"):
            try:
                p = hf_hub_download(
                    repo_id="MahmoodLab/hest",
                    repo_type="dataset",
                    filename=pattern,
                    token=args.token or None,
                    local_dir=out,
                )
                size = Path(p).stat().st_size
                print(f"  {pattern} -> {size / 1048576:.1f} MB")
            except Exception as exc:
                print(f"  {pattern} FAILED: {type(exc).__name__}: {str(exc)[:140]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
