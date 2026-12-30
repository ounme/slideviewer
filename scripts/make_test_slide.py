"""Generate a synthetic 3-channel pyramidal OME-TIFF test slide.

Writes ``test_data/sample.ome.tif`` next to the project root:

* 3 fluorescence channels (DAPI, FITC, TRITC), uint16
* 3 pyramid levels: 2048x2048, 1024x1024, 512x512
* zlib-compressed (a few MB on disk)

Run with the project venv:  python scripts/make_test_slide.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import tifffile

CHANNEL_NAMES = ("DAPI", "FITC", "TRITC")
BASE_SIZE = 2048
LEVELS = 3


def _base_channels(size: int) -> np.ndarray:
    """Synthetic but spatially structured image data: gradient + Gaussian blobs."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    channels = []
    for i in range(3):
        freq = 0.5 * (i + 1)
        gradient = 1500.0 + 1200.0 * np.sin(xx / size * freq * 2 * np.pi) * np.cos(
            yy / size * (3 - i) * 2 * np.pi
        )
        blobs = np.zeros((size, size))
        rng = np.random.default_rng(100 + i)
        for _ in range(24):
            cx, cy = rng.uniform(0, size, 2)
            sigma = rng.uniform(size / 60, size / 18)
            amp = rng.uniform(2000, 16000)
            blobs += amp * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * sigma**2))
        channels.append(np.clip(gradient + blobs, 0, 65535).astype(np.uint16))
    return np.stack(channels)  # (C, Y, X)


def _downsample2x(img: np.ndarray) -> np.ndarray:
    """2x box downsample of a (C, Y, X) array (drops odd tail rows/cols)."""
    c, h, w = img.shape
    h2, w2 = h // 2, w // 2
    return (
        img[:, : h2 * 2, : w2 * 2]
        .reshape(c, h2, 2, w2, 2)
        .mean(axis=(2, 4))
        .astype(img.dtype)
    )


def main() -> Path:
    root = Path(__file__).resolve().parent.parent
    out = root / "test_data" / "sample.ome.tif"
    out.parent.mkdir(parents=True, exist_ok=True)

    levels = [_base_channels(BASE_SIZE)]
    for _ in range(LEVELS - 1):
        levels.append(_downsample2x(levels[-1]))

    # Pyramidal OME-TIFF: level 0 reserves one SubIFD per additional level.
    with tifffile.TiffWriter(out, ome=True) as tif:
        tif.write(
            levels[0],
            subifds=len(levels) - 1,
            metadata={
                "axes": "CYX",
                "Channel": {"Name": list(CHANNEL_NAMES)},
                "PhysicalSizeX": 0.25,
                "PhysicalSizeY": 0.25,
                "PhysicalSizeXUnit": "µm",
                "PhysicalSizeYUnit": "µm",
            },
            compression="zlib",
        )
        for level in levels[1:]:
            tif.write(level, subfiletype=1, compression="zlib")
    print(f"wrote {out} ({out.stat().st_size / 1024 / 1024:.2f} MiB)")
    return out


if __name__ == "__main__":
    main()
