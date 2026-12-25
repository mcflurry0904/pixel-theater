"""Deterministic RGBA normalization and checks for logical pixel art."""

import json
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

PALETTES = {
    "pico8": """
        000000 1d2b53 7e2553 008751 ab5236 5f574f c2c3c7 fff1e8
        ff004d ffa300 ffec27 00e436 29adff 83769c ff77a8 ffccaa
    """,
    "endesga32": """
        be4a2f d77643 ead4aa e4a672 b86f50 733e39 3e2731 a22633
        e43b44 f77622 feae34 fee761 63c74d 3e8948 265c42 193c3e
        124e89 0099db 2ce8f5 ffffff c0cbdc 8b9bb4 5a6988 3a4466
        262b44 181425 ff0044 68386c b55088 f6757a e8b796 c28569
    """,
    "gameboy4": "0f380f 306230 8bac0f 9bbc0f",
}
SCALE = 8


def load_palette(spec: str) -> list[tuple[int, int, int]]:
    if spec in PALETTES:
        colors = PALETTES[spec].split()
    else:
        colors = json.loads(Path(spec).read_text(encoding="utf-8"))
    if not isinstance(colors, list) or not colors:
        raise ValueError("palette must be a non-empty JSON array")
    result = []
    for color in colors:
        if not isinstance(color, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", color):
            raise ValueError(f"expected #RRGGBB, got {color!r}")
        result.append(tuple(bytes.fromhex(color.lstrip("#"))))
    return list(dict.fromkeys(result))


def grid_size(size, width=None, height=None, max_side=None):
    w, h = size
    if width and height:
        return width, height
    if not (width or height):
        if w >= h:
            width = max_side or 32
        else:
            height = max_side or 32
    if width:
        return width, max(1, (width * h + w // 2) // w)
    return max(1, (height * w + h // 2) // h), height


def clear_background(rgba: np.ndarray, tolerance: int):
    """Clear only border-connected near-matte pixels, preserving interior details."""
    border = np.concatenate((rgba[0], rgba[-1], rgba[1:-1, 0], rgba[1:-1, -1]))
    solid = border[border[:, 3] == 255, :3]
    if len(solid) * 2 <= len(border):
        return  # Already a transparent border, avoid keying out the subject.
    matte = np.median(solid, axis=0).astype(np.int16)
    candidate = np.ones(rgba.shape[:2], dtype=bool)
    for channel, value in enumerate(matte):
        candidate &= np.abs(rgba[:, :, channel] - value) <= tolerance
    candidate |= rgba[:, :, 3] == 0
    # Connect every edge to one exterior seed. Keep enclosed islands intact.
    mask = ImageOps.expand(Image.fromarray(candidate.astype(np.uint8)), 1, fill=1)
    ImageDraw.floodfill(mask, (0, 0), 2)
    rgba[np.asarray(mask)[1:-1, 1:-1] == 2, 3] = 0


def quantize(rgba, palette):
    """Nearest squared RGB distance. Ties go to the first palette entry."""
    opaque = rgba[:, :, 3] == 255
    colors = np.asarray(palette, dtype=np.int32)
    pixels = rgba[opaque, :3]
    # Bound temporary distance matrices even for large custom palettes.
    chunk = max(1, 262144 // len(colors))
    for start in range(0, len(pixels), chunk):
        batch = pixels[start:start + chunk]
        delta = batch[:, None, :] - colors
        distances = np.einsum("ijk,ijk->ij", delta, delta)
        batch[:] = colors[distances.argmin(axis=1)]
    rgba[opaque, :3] = pixels


def normalize(image, size, palette, *, remove_bg=False, tolerance=32, trim=False):
    rgba = np.array(image.convert("RGBA"))
    rgba[:, :, 3] = np.where(rgba[:, :, 3] >= 128, 255, 0)
    if remove_bg:
        clear_background(rgba, tolerance)
    rgba[rgba[:, :, 3] == 0] = 0
    grid = Image.fromarray(rgba).resize(size, Image.Resampling.NEAREST)
    bounds = grid.getchannel("A").getbbox()
    if trim and bounds:
        grid = grid.crop(bounds)
    pixels = np.array(grid)
    quantize(pixels, palette)
    return Image.fromarray(pixels)


def uneven_runs(lines):
    """Look for alternating duplicate lines from fractional nearest scaling."""
    transitions = np.any(lines[1:] != lines[:-1], axis=(1, 2))
    edges = np.flatnonzero(transitions) + 1
    runs = np.diff(np.r_[0, edges, len(lines)])
    if len(runs) < 6:
        return False
    # A fractional scale k.f repeats source rows/columns k or k+1 times.
    for k in np.unique(runs):
        if k == runs.max():
            break
        short, long = runs == k, runs == k + 1
        if min(short.sum(), long.sum()) < 2:
            continue
        switches = (short[:-1] & long[1:]) | (long[:-1] & short[1:])
        if (short | long).mean() >= 0.85 and switches.mean() >= 0.6:
            return True
    return False


def preview_matches(logical, preview):
    w, h = logical.size
    if preview.size != (w * SCALE, h * SCALE):
        return False
    pixels = np.asarray(logical)
    for y, row in enumerate(pixels):
        band = preview.crop((0, y * SCALE, w * SCALE, (y + 1) * SCALE))
        blocks = np.asarray(band).reshape(SCALE, w, SCALE, 4)
        if not np.all(blocks == row[None, :, None, :]):
            return False
    return True


def inspect_output(logical, preview, palette):
    rgba = np.asarray(logical)
    alpha = rgba[:, :, 3]
    semi = int(np.count_nonzero((alpha > 0) & (alpha < 255)))
    used = {tuple(rgb) for rgb in rgba[alpha == 255, :3]}
    in_palette = used.issubset(palette)
    exact = preview_matches(logical, preview)
    mixels = not exact or uneven_runs(rgba) or uneven_runs(rgba.swapaxes(0, 1))
    bounds = logical.getchannel("A").getbbox()
    anchor = None
    if bounds:
        left, _, right, bottom = bounds
        anchor = {"x": (left + right) / 2, "y": bottom}
    return {
        "logical_size": {"width": logical.width, "height": logical.height},
        "anchor": anchor,
        "unique_colors": {"count": len(used), "all_in_palette": in_palette},
        "semi_transparent_pixels": semi,
        "preview_exact_8x": exact,
        "mixels_warning": mixels,
        "passed": bool(used) and in_palette and semi == 0 and not mixels,
    }
