"""Regress exact output and benchmark the original and scanline matte removers."""

import argparse
import json
from statistics import median
from time import perf_counter
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from . import core


def _legacy_mask(candidate):
    mask = ImageOps.expand(Image.fromarray(candidate.astype(np.uint8)), 1, fill=1)
    ImageDraw.floodfill(mask, (0, 0), 2)
    return np.asarray(mask)[1:-1, 1:-1] == 2


def benchmark(side=1024, repeat=3):
    # A connected white matte, colored fringe and an enclosed white highlight.
    image = Image.new("RGBA", (side, side), "white")
    draw = ImageDraw.Draw(image)
    r = side // 4
    for inset, color in ((r-4, "#ccccdd"), (r, "#1d2b53"), (r+r//2, "#ffffff")):
        draw.ellipse((inset, inset, side-inset-1, side-inset-1), fill=color)
    reference = np.asarray(image)
    elapsed = {}
    outputs = []
    for name, mask in (("legacy_ms", _legacy_mask), ("scanline_ms", core._outside_mask)):
        durations = []
        with patch.object(core, "_outside_mask", mask):
            for _ in range(repeat):
                rgba = reference.copy()
                start = perf_counter()
                core.clear_background(rgba, 32)
                durations.append(1000 * (perf_counter() - start))
        elapsed[name] = round(median(durations), 3)
        outputs.append(rgba)
    np.testing.assert_array_equal(*outputs)
    return {"side": side, "repeat": repeat, "identical": True, **elapsed,
            "speedup": round(elapsed["legacy_ms"] / elapsed["scanline_ms"], 2)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="比较去背完整耗时和逐像素输出")
    parser.add_argument("--side", type=int, default=1024)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.side < 32 or args.repeat < 1:
        parser.error("side must be at least 32, repeat must be positive")
    print(json.dumps(benchmark(args.side, args.repeat)))
