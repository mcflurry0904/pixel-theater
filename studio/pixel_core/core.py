"""Deterministic RGBA normalization and checks for logical pixel art."""

import json
import math
import re
import warnings
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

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
        if has_link(spec):
            raise ValueError("自定义色板不能是符号链接")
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
        y, x = np.nonzero(_adjacent(outside) & ~outside)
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


def _outside_mask(candidate):
    """Visit four-connected horizontal spans. A true ring links all borders."""
    # False sentinels on both sides keep find/rfind inside the current row.
    padded = np.pad(candidate, 2)
    padded[1:-1, 1] = padded[1:-1, -2] = True
    padded[1, 1:-1] = padded[-2, 1:-1] = True
    stride = padded.shape[1]
    data = bytearray(padded.tobytes())
    stack = [stride + 1]
    while stack:
        seed = stack.pop()
        if not data[seed]:
            continue
        left = data.rfind(0, 0, seed) + 1
        right = data.find(0, seed)
        data[left:right] = bytes(right - left)
        # Queue one seed per overlapping run in the rows above and below.
        for shift in (-stride, stride):
            stop = right + shift
            start = data.find(1, left + shift, stop)
            while start >= 0:
                stack.append(start)
                start = data.find(1, data.find(0, start), stop)
    interior = np.frombuffer(data, dtype=bool).reshape(padded.shape)[2:-2, 2:-2]
    return candidate & ~interior


def _adjacent(mask):
    """Four-connected dilation, without wrapping at image boundaries."""
    edge = np.zeros_like(mask)
    edge[1:] |= mask[:-1]
    edge[:-1] |= mask[1:]
    edge[:, 1:] |= mask[:, :-1]
    edge[:, :-1] |= mask[:, 1:]
    return edge


def _screen_excess(rgb, green):
    """Amount by which the green or magenta opponent exceeds the other channels."""
    r, g, b = np.moveaxis(rgb, -1, 0)
    if green:
        return g.astype(np.int16) - np.maximum(r, b)
    return np.minimum(r, b).astype(np.int16) - g


def _despill(rgba, green):
    # Only correct the inner contour band. Purple/green paint inside the sprite
    # and neutral whites remain intact. Recompute the fringe after matte peeling.
    band = rgba[:, :, 3] < 128
    for _ in range(4):
        band |= _adjacent(band)
    y, x = np.nonzero(band & (rgba[:, :, 3] >= 128))
    excess = _screen_excess(rgba[y, x, :3], green).clip(min=0).astype(np.uint8)
    for channel in ((1,) if green else (0, 2)):
        rgba[y, x, channel] -= excess


def clear_background(rgba: np.ndarray, tolerance: int, *, mask=None):
    """Key a border-connected matte, including internal gaps on chroma screens."""
    border = np.concatenate((rgba[0], rgba[-1], rgba[1:-1, 0], rgba[1:-1, -1]))
    solid = border[border[:, 3] >= 128, :3]
    if mask is not None:
        rgba[:, :, 3] = np.minimum(rgba[:, :, 3], mask)
    if len(solid) * 2 <= len(border):
        return  # Already a transparent border, avoid keying out the subject.
    matte = np.median(solid, axis=0).astype(np.int16)
    r, g, b = matte
    green = g >= 160 and g - max(r, b) >= 96
    screen = green or (min(r, b) >= 160 and min(r, b) - g >= 96)
    if mask is not None and not screen:
        return  # A segmented scene has no single background color to remove.
    contrast = np.zeros(rgba.shape[:2], dtype=np.int16)
    for channel, value in enumerate(matte):
        np.maximum(contrast, np.abs(rgba[:, :, channel] - value), out=contrast)
    candidate = (contrast <= tolerance) | (rgba[:, :, 3] < 128)
    if screen:
        # Accommodate shaded/uneven screens without widening the ordinary
        # matte tolerance. Strong key-colored gaps between limbs can be closed.
        excess = _screen_excess(rgba[:, :, :3], green)
        candidate |= excess > max(80, _screen_excess(matte, green) // 2)
    outside = _outside_mask(candidate)
    if screen:
        outside |= contrast <= min(48, tolerance)
    rgba[outside, 3] = 0
    clean_matte_edge(rgba, outside, matte, contrast)
    if screen:
        _despill(rgba, green)


@lru_cache(maxsize=1)
def _segment_session():
    from rembg import new_session
    return new_session("u2netp", providers=["CPUExecutionProvider"])


def _subject_mask(image, segmenter, on_warning):
    """Use a supplied mask function or the optional, lazily loaded rembg model."""
    source = image.convert("RGB")
    if segmenter is not None:
        result = segmenter(source)
    else:
        try:
            from rembg import remove
            result = remove(source, session=_segment_session(), only_mask=True)
        except (Exception, SystemExit):
            # Some rembg releases call sys.exit when the ONNX runtime is absent.
            message = "主体分割不可用，已回退到增强色键去背。请检查 rembg、ONNX Runtime 和 u2netp 模型。"
            if on_warning is not None:
                on_warning(message)
            else:
                warnings.warn(message, RuntimeWarning, stacklevel=3)
            return None
    if not isinstance(result, Image.Image) or result.size != image.size or result.mode not in ("1", "L"):
        raise ValueError("主体分割器必须返回与原图同尺寸的单通道 PIL 掩码")
    return np.asarray(result.convert("L"))


def _nearest_indices(pixels, colors):
    """Nearest squared RGB distance. Ties go to the first palette entry."""
    indices = np.empty(len(pixels), dtype=np.int32)
    # Bound temporary distance matrices even for large custom palettes.
    chunk = max(1, 262144 // len(colors))
    for start in range(0, len(pixels), chunk):
        delta = pixels[start:start + chunk, None, :] - colors
        distances = np.einsum("ijk,ijk->ij", delta, delta)
        indices[start:start + chunk] = distances.argmin(axis=1)
    return indices


def quantize(rgba, palette):
    opaque = rgba[:, :, 3] == 255
    colors = np.asarray(palette, dtype=np.int32)
    rgba[opaque, :3] = colors[_nearest_indices(rgba[opaque, :3], colors)]


def _intervals(source, target, center):
    """Non-overlapping blocks when reducing, nearest pixel when enlarging."""
    if target >= source:
        start = (2 * np.arange(target) + 1) * source // (2 * target)
        return start, start + 1
    edges = np.arange(target + 1) * source // target
    inset = np.diff(edges) // 4 if center else 0
    return edges[:-1] + inset, edges[1:] - inset


def _sample_blocks(rgba, size, palette, center):
    """Vote on opacity first, then on palette colors, with no interpolated RGB."""
    w, h = size
    x0, x1 = _intervals(rgba.shape[1], w, center)
    y0, y1 = _intervals(rgba.shape[0], h, center)
    colors = np.asarray(palette, dtype=np.int32)
    # Index 0 is transparent. Limit the histogram width for large custom palettes.
    table = np.array([(0, 0, 0, 0)] + [(*c, 255) for c in palette], dtype=np.uint8)
    stride = len(table)
    result = np.zeros((h, w), dtype=np.int32)
    chunk = max(1, 262144 // stride)
    for start in range(0, w, chunk):
        widths = (x1 - x0)[start:start + chunk]
        cols = np.repeat(np.arange(len(widths)), widths)
        offsets = widths.cumsum() - widths
        x = x0[start:start + chunk][cols] + np.arange(len(cols)) - offsets[cols]
        for y, (top, bottom) in enumerate(zip(y0, y1)):
            samples = rgba[top:bottom, x]
            opaque = samples[:, :, 3] == 255
            votes = np.zeros(opaque.shape, dtype=np.int32)
            votes[opaque] = 1 + _nearest_indices(samples[opaque, :3], colors)
            counts = np.bincount((votes + cols * stride).ravel(),
                                 minlength=len(widths) * stride).reshape(-1, stride)
            winner = counts[:, 1:].argmax(axis=1) + 1
            middle = votes[(bottom - top) // 2, offsets + widths // 2]
            rows = np.arange(len(widths))
            tied = (middle != 0) & (counts[rows, middle] == counts[rows, winner])
            winner[tied] = middle[tied]
            balance = widths * (bottom - top) - 2 * counts[:, 0]
            winner[(balance < 0) | ((balance == 0) & (middle == 0))] = 0
            result[y, start:start + chunk] = winner
    return table[result]


def _despeckle(pixels):
    """Only replace opaque singletons strictly inside a uniform eight-pixel ring."""
    h, w = pixels.shape[:2]
    if min(h, w) < 3:
        return
    packed = pixels.view(np.uint32)[:, :, 0]
    ring = packed[:-2, :-2]
    isolated = (pixels[1:-1, 1:-1, 3] == 255) & (packed[1:-1, 1:-1] != ring)
    for y in range(3):
        for x in range(3):
            if (y, x) != (1, 1):
                isolated &= packed[y:y+h-2, x:x+w-2] == ring
    # Preserve sparse effects that consist entirely of individual particles.
    if isolated.sum() < np.count_nonzero(pixels[:, :, 3]):
        packed[1:-1, 1:-1][isolated] = ring[isolated]


def _keep_main_component(pixels):
    """Drop detached debris on the logical grid, using 8-connected silhouettes."""
    visible = np.pad(pixels[:, :, 3] == 255, 1)
    stride = visible.shape[1]
    offsets = (-stride-1, -stride, -stride+1, -1, 1, stride-1, stride, stride+1)
    remaining = bytearray(visible.tobytes())
    groups = []
    seed = remaining.find(1)
    while seed >= 0:
        group = [seed]
        remaining[seed] = 0
        for point in group:
            for delta in offsets:
                neighbor = point + delta
                if remaining[neighbor]:
                    remaining[neighbor] = 0
                    group.append(neighbor)
        groups.append(group)
        seed = remaining.find(1, seed + 1)
    if len(groups) <= 1:
        return

    main = max(groups, key=len)
    near = np.zeros_like(visible)
    near.flat[main] = True
    top = main[0] // stride
    for _ in range(3):
        near |= _adjacent(near)
    for part in groups:
        # Substantial floating parts survive, as do small parts close to the
        # body (e.g. a hovering hand), and a detached antenna just above it.
        if part is main or len(part) >= max(3, len(main) * .12):
            continue
        if near.flat[part].any() and (len(part) >= max(2, len(main) * .02) or part[0] // stride < top):
            continue
        visible.flat[part] = False
    pixels[~visible[1:-1, 1:-1]] = 0


def _outline(pixels, palette, outline):
    if outline == "auto":
        color = min(palette, key=lambda c: 299*c[0] + 587*c[1] + 114*c[2])
    elif isinstance(outline, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", outline):
        rgb = np.array([list(bytes.fromhex(outline.lstrip("#")))], dtype=np.int32)
        color = palette[_nearest_indices(rgb, np.asarray(palette, dtype=np.int32))[0]]
    else:
        raise ValueError("outline must be auto or #RRGGBB")
    opaque = pixels[:, :, 3] == 255
    pixels[_adjacent(opaque) & _outside_mask(~opaque)] = (*color, 255)


def normalize(image, size, palette, *, remove_bg=False, tolerance=32, trim=False,
              resample="nearest", despeckle=False, outline=None, keep_main_component=False,
              segment=False, segmenter=None, on_warning=None):
    """An optional segmenter takes RGB PIL input and returns a same-size L mask."""
    if resample not in ("nearest", "center", "mode"):
        raise ValueError("resample must be nearest, center or mode")
    rgba = np.array(image.convert("RGBA"))
    if remove_bg or segment or segmenter is not None:
        mask = _subject_mask(image, segmenter, on_warning) if segment or segmenter is not None else None
        clear_background(rgba, tolerance, mask=mask)
    rgba[:, :, 3] = (rgba[:, :, 3] >= 128) * np.uint8(255)
    if resample == "nearest" or (size[0] >= image.width and size[1] >= image.height):
        pixels = np.array(Image.fromarray(rgba).resize(size, Image.Resampling.NEAREST))
        # Nearest never blends hidden RGB. Clear it on the logical grid instead
        # of rewriting millions of background pixels on each re-pixelization.
        pixels[pixels[:, :, 3] == 0] = 0
        quantize(pixels, palette)
    else:
        pixels = _sample_blocks(rgba, size, palette, center=resample == "center")
    if despeckle:
        _despeckle(pixels)
    if keep_main_component:
        _keep_main_component(pixels)
    if outline is not None:
        _outline(pixels, palette, outline)
    grid = Image.fromarray(pixels)
    bounds = grid.getchannel("A").getbbox()
    return grid.crop(bounds) if trim and bounds else grid


def tile_check(image):
    """Strict exact-edge check in both directions, ignoring invisible RGB."""
    pixels = np.array(image.convert("RGBA"))
    pixels[pixels[:, :, 3] == 0] = 0
    x = int(np.any(pixels[:, 0] != pixels[:, -1], axis=1).sum())
    y = int(np.any(pixels[0] != pixels[-1], axis=1).sum())
    return {"seamless": x == y == 0, "horizontal_mismatches": x, "vertical_mismatches": y}


def tile_preview(image):
    tiled = Image.new("RGBA", (image.width * 3, image.height * 3))
    for row in range(3):
        for col in range(3):
            tiled.paste(image, (col * image.width, row * image.height))
    return tiled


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


def inspect_output(logical, preview, palette, *, require_cutout=False):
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
    report = {
        "logical_size": {"width": logical.width, "height": logical.height},
        "anchor": anchor,
        "unique_colors": {"count": len(used), "all_in_palette": in_palette},
        "semi_transparent_pixels": semi,
        "preview_exact_8x": exact,
        "mixels_warning": mixels,
        "passed": bool(used) and in_palette and semi == 0 and not mixels,
    }
    if require_cutout:
        # Count corner pixels exactly once, including on one-pixel-wide sprites.
        border = np.ones_like(alpha, dtype=bool)
        border[1:-1, 1:-1] = False
        transparent = float(np.mean(alpha == 0))
        touch = float(np.mean(alpha[border] == 255))
        warning = transparent < .12 or touch >= .80
        report.update(require_cutout=True, transparent_ratio=transparent,
                      border_touch_ratio=touch, cutout_warning=warning)
        report["passed"] &= not warning
    return report


def has_link(path):
    path = Path(path)
    return any(p.is_symlink() for p in (path, *path.parents))


def read_png(path, *, max_pixels=None):
    """Validate PNG chunks and decode the same regular file, including alpha."""
    path = Path(path)
    if has_link(path) or not path.is_file():
        raise ValueError("需要普通 PNG 文件，禁止符号链接")
    try:
        with path.open("rb") as stream:
            with Image.open(stream, formats=["PNG"]) as source:
                if source.n_frames != 1:
                    raise ValueError("每个输入必须是单帧 PNG")
                if max_pixels is not None and source.width * source.height > max_pixels:
                    raise ValueError("单帧超出质检尺寸限制")
                source.verify()
            stream.seek(0)
            with Image.open(stream, formats=["PNG"]) as source:
                return source.convert("RGBA")
    except (SyntaxError, OSError, Image.DecompressionBombError, OverflowError):
        raise ValueError("PNG 文件损坏或尺寸过大") from None


def verify_files(pixel_path, preview_path, palette, *, require_cutout=False):
    """Read both PNGs from disk and certify their actual RGBA pixels."""
    return inspect_output(read_png(pixel_path), read_png(preview_path), palette,
                          require_cutout=require_cutout)
