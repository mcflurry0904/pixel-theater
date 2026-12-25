"""Deterministic RGBA normalization and checks for logical pixel art."""

import json
import math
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


def clean_matte_edge(rgba, outside, matte, contrast):
    """Estimate coverage along the exterior fringe using nearby foreground colors."""
    # A flattened antialiased pixel C is approximately B + coverage * (F - B).
    # Peel only the exposed fringe, never jump over a solid outline to a highlight.
    radius = 4
    height, width = outside.shape
    # Four-connected propagation takes up to sqrt(2) more steps on a diagonal.
    for _ in range(math.ceil(radius * math.sqrt(2))):
        edge = np.zeros_like(outside)
        edge[1:] |= outside[:-1]
        edge[:-1] |= outside[1:]
        edge[:, 1:] |= outside[:, :-1]
        edge[:, :-1] |= outside[:, 1:]
        y, x = np.nonzero(edge & ~outside)
        if not len(y):
            break

        # Look inward along eight rays for a stronger foreground sample.
        best = contrast[y, x]
        foreground = rgba[y, x, :3]
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1),
                       (-1, -1), (-1, 1), (1, -1), (1, 1)):
            for step in range(1, radius + 1):
                yy = np.clip(y + dy * step, 0, height - 1)
                xx = np.clip(x + dx * step, 0, width - 1)
                strength = contrast[yy, xx]
                better = (strength > best) & (rgba[yy, xx, 3] >= 128)
                best[better] = strength[better]
                foreground[better] = rgba[yy[better], xx[better], :3]

        observed = rgba[y, x, :3].astype(np.float32) - matte
        direction = foreground.astype(np.float32) - matte
        length_sq = (direction * direction).sum(axis=1)
        coverage = (observed * direction).sum(axis=1) / np.maximum(1, length_sq)
        error = np.abs(observed - coverage[:, None] * direction).max(axis=1)
        # Reject a color change unrelated to the matte, and weak contrast where
        # noise alone could account for the difference.
        mixed = (best >= 96) & (error <= 24) & (coverage >= 0) & (coverage < 0.9)
        yy, xx = y[mixed], x[mixed]
        rgba[yy, xx, :3] = foreground[mixed]
        rgba[yy, xx, 3] = np.minimum(rgba[yy, xx, 3], np.rint(255 * coverage[mixed]).clip(0, 255))
        removed = mixed & (rgba[y, x, 3] < 128)
        if not removed.any():
            break
        outside[y[removed], x[removed]] = True


def clear_background(rgba: np.ndarray, tolerance: int):
    """Clear only border-connected near-matte pixels, preserving interior details."""
    border = np.concatenate((rgba[0], rgba[-1], rgba[1:-1, 0], rgba[1:-1, -1]))
    solid = border[border[:, 3] >= 128, :3]
    if len(solid) * 2 <= len(border):
        return  # Already a transparent border, avoid keying out the subject.
    matte = np.median(solid, axis=0).astype(np.int16)
    contrast = np.zeros(rgba.shape[:2], dtype=np.int16)
    for channel, value in enumerate(matte):
        np.maximum(contrast, np.abs(rgba[:, :, channel] - value), out=contrast)
    candidate = (contrast <= tolerance) | (rgba[:, :, 3] < 128)
    # Connect every edge to one exterior seed. Keep enclosed islands intact.
    mask = ImageOps.expand(Image.fromarray(candidate.astype(np.uint8)), 1, fill=1)
    ImageDraw.floodfill(mask, (0, 0), 2)
    outside = np.asarray(mask)[1:-1, 1:-1] == 2
    rgba[outside, 3] = 0
    clean_matte_edge(rgba, outside, matte, contrast)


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
    if remove_bg:
        clear_background(rgba, tolerance)
    rgba[:, :, 3] = np.where(rgba[:, :, 3] >= 128, 255, 0)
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


def local_mixels(rgba):
    """Find incompatible grid pitches even when no two entire rows match."""
    # A cell must be flat and end on all four sides. A large solid region
    # therefore cannot be counted as many smaller cells.
    pixels = np.ascontiguousarray(rgba).view(np.uint32)[:, :, 0]
    padded = np.pad(pixels, 1)
    y, x = np.nonzero((rgba[:, :, 3] == 255) & (pixels != padded[:-2, 1:-1])
                      & (pixels != padded[1:-1, :-2]))
    y, x = y + 1, x + 1
    grids = 0
    backdrops = []
    for pitch in (1, 2, 3):
        fits = (y + pitch < padded.shape[0]) & (x + pitch < padded.shape[1])
        y, x = y[fits], x[fits]
        color = padded[y, x]
        surround = padded[y - 1, x]
        flat = np.ones(len(y), dtype=bool)
        plain = flat.copy()
        for i in range(pitch):
            for j in range(pitch):
                flat &= padded[y + i, x + j] == color
            for side in (padded[y - 1, x + i], padded[y + pitch, x + i],
                         padded[y + i, x - 1], padded[y + i, x + pitch]):
                flat &= side != color
                plain &= side == surround

        cells = np.zeros_like(pixels, dtype=bool)
        cells[y[flat] - 1, x[flat] - 1] = True
        # Four adjacent cells with this pitch constitute a local grid.
        if np.any(cells[:-pitch, :-pitch] & cells[pitch:, :-pitch]
                  & cells[:-pitch, pitch:] & cells[pitch:, pitch:]):
            grids += 1
        backdrops.append(set(surround[flat & plain]))

    # Sparse sprites can also have separated cells of all three sizes on
    # the same flat background, without any adjacent checkerboard patches.
    return grids >= 2 or bool(set.intersection(*backdrops))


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
    mixels = (not exact or uneven_runs(rgba) or uneven_runs(rgba.swapaxes(0, 1))
              or local_mixels(rgba))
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
