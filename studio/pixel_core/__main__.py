"""Run from the repository root with python3 -m studio.pixel_core."""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageOps

from .core import PALETTES, SCALE, grid_size, inspect_output, load_palette, normalize


def arguments():
    parser = argparse.ArgumentParser(prog="python3 -m studio.pixel_core", description="标准化 PNG/JPEG，生成像素图、8 倍预览和质检报告。")
    parser.add_argument("input", type=Path, help="输入图片")
    parser.add_argument("--output-dir", "-o", type=Path, help="输出目录，默认与输入图片相同")
    parser.add_argument("--width", type=int, help="逻辑宽度，单独指定时等比缩放")
    parser.add_argument("--height", type=int, help="逻辑高度，单独指定时等比缩放")
    parser.add_argument("--max-side", type=int, help="按最长边等比缩放，默认 32")
    parser.add_argument("--palette", default="pico8",
                        help=f"{', '.join(PALETTES)} 或十六进制色板 JSON 路径")
    parser.add_argument("--remove-bg", action="store_true", help="移除与边缘连通的近纯色背景")
    parser.add_argument("--bg-tolerance", type=int, default=32, help="每通道背景色容差，默认 32")
    parser.add_argument("--trim", action="store_true", help="缩放后裁去透明边缘")
    args = parser.parse_args()
    if any(n is not None and n <= 0 for n in (args.width, args.height, args.max_side)):
        parser.error("尺寸必须为正整数")
    if args.max_side and (args.width or args.height):
        parser.error("--max-side 与 --width/--height 互斥")
    if not 0 <= args.bg_tolerance <= 255:
        parser.error("--bg-tolerance 必须在 0 到 255 之间")
    return args


def run(args):
    palette = load_palette(args.palette)
    with Image.open(args.input, formats=["PNG", "JPEG"]) as source:
        image = ImageOps.exif_transpose(source)
        size = grid_size(image.size, args.width, args.height, args.max_side)
        logical = normalize(image, size, palette, remove_bg=args.remove_bg,
                            tolerance=args.bg_tolerance, trim=args.trim)

    directory = args.output_dir or args.input.parent
    directory.mkdir(parents=True, exist_ok=True)
    name = args.input.stem
    pixel_path = directory / f"{name}.pixel.png"
    preview_path = directory / f"{name}.preview8x.png"
    report_path = directory / f"{name}.qa.json"
    # Once either PNG can change, the previous report no longer certifies the pair.
    report_path.unlink(missing_ok=True)
    logical.save(pixel_path)
    logical.resize((logical.width * SCALE, logical.height * SCALE),
                   Image.Resampling.NEAREST).save(preview_path)

    with Image.open(pixel_path) as pixel, Image.open(preview_path) as preview:
        report = inspect_output(pixel, preview, palette)
    report["palette"] = args.palette if args.palette in PALETTES else Path(args.palette).name
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(report_path)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(run(arguments()))
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise SystemExit(f"pixel_core: {error}") from None
