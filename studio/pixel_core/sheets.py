"""Horizontal sprite sheets, lossless atlas coordinates and optional 8x preview."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from .core import SCALE, has_link, inspect_output, load_palette, read_png


def _qa(frame, palette):
    enlarged = frame.resize((frame.width * SCALE, frame.height * SCALE), Image.Resampling.NEAREST)
    result = inspect_output(frame, enlarged, palette)
    if not result["passed"]:
        raise ValueError("精灵帧未通过质检，请检查透明度、色板和 Mixels")
    return result


def _read(path, palette):
    frame = read_png(path, max_pixels=Image.MAX_IMAGE_PIXELS // SCALE**2)
    return frame, _qa(frame, palette)


def _save_gif(cells, output, fps):
    # Reserve palette entry 0 for transparency. No adaptive quantization or dithering.
    colors = sorted({rgba[:3] for cell in cells for _, rgba in cell.getcolors(cell.width * cell.height)
                     if rgba[3] == 255})
    if len(colors) > 255:
        raise ValueError("透明 GIF 预览最多支持 255 种不透明颜色")
    indices = {color: i for i, color in enumerate(colors, 1)}
    table = bytes(channel for rgb in [(0, 0, 0), *colors] for channel in rgb)
    frames = []
    for cell in cells:
        rgba = np.asarray(cell)
        values = np.zeros((cell.height, cell.width), dtype=np.uint8)
        opaque = rgba[:, :, 3] == 255
        values[opaque] = [indices[tuple(p)] for p in rgba[opaque, :3]]
        indexed = Image.fromarray(values)
        indexed.putpalette(table)
        frames.append(indexed.resize((cell.width * SCALE, cell.height * SCALE),
                                     Image.Resampling.NEAREST))
    frames[0].save(output, save_all=True, append_images=frames[1:], transparency=0,
                   duration=round(100 / fps) * 10, loop=0, disposal=2, optimize=False)


def build_sheet(paths, output_dir, palette, *, fps=8, gif=False, names=None):
    """Bottom-center each original, unscaled frame inside a uniform grid cell."""
    paths = [Path(path) for path in paths]
    names = [path.name.removesuffix(".pixel.png") for path in paths] if names is None else list(names)
    if not paths or len(names) != len(paths) or not all(isinstance(s, str) and s for s in names):
        raise ValueError("至少需要一帧，名称必须与输入一一对应")
    if type(fps) is not int or not 1 <= fps <= 60:
        raise ValueError("fps 必须是 1 到 60 的整数")
    output = Path(output_dir)
    files = ["spritesheet.png", "preview.gif", "atlas.json"]
    if has_link(output) or any((output / name).is_symlink() for name in files):
        raise ValueError("输出目录和文件不能是符号链接")
    if any(path.resolve() == (output / "spritesheet.png").resolve() for path in paths):
        raise ValueError("不能用输出覆盖已有输入帧")
    sources = []
    width = height = 0
    for path in paths:
        frame, qa = _read(path, palette)
        width, height = max(width, frame.width), max(height, frame.height)
        if width * height * len(paths) * (SCALE**2 if gif else 1) > Image.MAX_IMAGE_PIXELS:
            raise ValueError("精灵表或 GIF 预览过大，请分批打包")
        sources.append((frame, qa))
    sheet = Image.new("RGBA", (width * len(paths), height))
    frames = []
    for i, (frame, qa) in enumerate(sources):
        x = i * width + (width - frame.width) // 2
        y = height - frame.height
        sheet.paste(frame, (x, y))
        frames.append({
            "index": i, "name": names[i], "cell_x": i * width, "cell_y": 0,
            "x": x, "y": y, "w": frame.width, "h": frame.height, "anchor": qa["anchor"],
        })

    atlas = {"image": files[0], "fps": fps, "frame_size": {"width": width, "height": height},
             "frames": frames}
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as scratch:
        stage = Path(scratch)
        expected = sheet.tobytes()
        sheet.save(stage / files[0])
        sheet.close()
        # Mixels are evaluated within each frame. Boundaries between unrelated
        # sprites are not part of any one sprite's grid.
        with Image.open(stage / files[0], formats=["PNG"]) as saved:
            if saved.mode != "RGBA" or saved.size != (width * len(paths), height) or saved.tobytes() != expected:
                raise ValueError("精灵表落盘后与原始帧不符")
            del expected
            for entry, (original, qa) in zip(frames, sources):
                x, y = entry["x"], entry["y"]
                crop = saved.crop((x, y, x + entry["w"], y + entry["h"]))
                if crop.tobytes() != original.tobytes() or _qa(crop, palette) != qa:
                    raise ValueError("精灵表帧索引复检失败")
            if gif:
                cells = [saved.crop((i*width, 0, (i+1)*width, height)) for i in range(len(paths))]
                _save_gif(cells, stage / files[1], fps)
        (stage / files[2]).write_text(json.dumps(atlas, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # Never publish stale metadata certifying a partially replaced sheet.
        (output / files[2]).unlink(missing_ok=True)
        (output / files[1]).unlink(missing_ok=True)
        for name in files:
            if (stage / name).exists():
                (stage / name).replace(output / name)
    return atlas


def main():
    parser = argparse.ArgumentParser(description="将逻辑 PNG 合成为水平精灵表和帧索引")
    parser.add_argument("frames", type=Path, nargs="+")
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument("--palette", default="pico8", help="内置色板名或自定义色板 JSON")
    parser.add_argument("--fps", type=int, default=8)
    parser.add_argument("--gif", action="store_true", help="同时导出最近邻 8× 预览 GIF")
    args = parser.parse_args()
    try:
        build_sheet(args.frames, args.output_dir, load_palette(args.palette), fps=args.fps, gif=args.gif)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        parser.exit(1, f"pixel_core.sheets: {exc}\n")
    print(args.output_dir / "atlas.json")


if __name__ == "__main__":
    main()
