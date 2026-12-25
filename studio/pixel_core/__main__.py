"""Run from the repository root with python3 -m studio.pixel_core."""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageOps

from .core import (PALETTES, SCALE, grid_size, has_link, load_palette, normalize, tile_check,
                   tile_preview, verify_files)


def arguments():
    parser = argparse.ArgumentParser(prog="python3 -m studio.pixel_core", description="标准化 PNG/JPEG，生成像素图、8 倍预览和质检报告。")
    parser.add_argument("input", type=Path, help="输入图片")
    parser.add_argument("--output-dir", "-o", type=Path, help="输出目录，默认与输入图片相同")
    parser.add_argument("--width", type=int, help="逻辑宽度，单独指定时等比缩放")
    parser.add_argument("--height", type=int, help="逻辑高度，单独指定时等比缩放")
    parser.add_argument("--max-side", type=int, help="按最长边等比缩放，默认 32")
    parser.add_argument("--palette", default="pico8",
                        help=f"{', '.join(PALETTES)} 或十六进制色板 JSON 路径")
    parser.add_argument("--remove-bg", action="store_true", help="清除近纯色背景并抑制绿幕、品红幕溢色")
    parser.add_argument("--segment", action="store_true",
                        help="使用可选 rembg 主体分割去背，首次可能下载 u2netp，缺失时回退色键")
    parser.add_argument("--keep-main-component", action="store_true", help="清除逻辑网格中的孤立碎片")
    parser.add_argument("--require-cutout", action="store_true", help="前景质检，拒绝实心贴纸和边框残留")
    parser.add_argument("--bg-tolerance", type=int, default=32, help="每通道背景色容差，默认 32")
    parser.add_argument("--trim", action="store_true", help="缩放后裁去透明边缘")
    parser.add_argument("--resample", choices=("nearest", "center", "mode"), default="nearest",
                        help="最近邻（默认）、网格中心区域众数或全格众数")
    parser.add_argument("--despeckle", action="store_true", help="清理被单色八邻域包围的孤立像素")
    parser.add_argument("--outline", metavar="HEX|auto", help="在透明前景外添加一圈色板内的 1px 描边")
    parser.add_argument("--tile", action="store_true", help="额外检查接缝，生成 3×3 平铺预览")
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
    if has_link(args.input):
        raise ValueError("输入不能是符号链接")
    with Image.open(args.input, formats=["PNG", "JPEG"]) as source:
        image = ImageOps.exif_transpose(source)
        size = grid_size(image.size, args.width, args.height, args.max_side)
        if Image.MAX_IMAGE_PIXELS and size[0] * size[1] > Image.MAX_IMAGE_PIXELS:
            raise ValueError("逻辑尺寸过大")
        logical = normalize(image, size, palette, remove_bg=args.remove_bg,
                            tolerance=args.bg_tolerance, trim=args.trim,
                            segment=args.segment, keep_main_component=args.keep_main_component,
                            resample=args.resample, despeckle=args.despeckle, outline=args.outline)

    if Image.MAX_IMAGE_PIXELS and logical.width * logical.height * SCALE**2 > Image.MAX_IMAGE_PIXELS * 2:
        raise ValueError("8× 预览超过 Pillow 的安全读取尺寸，请减小逻辑网格")
    directory = args.output_dir or args.input.parent
    if has_link(directory):
        raise ValueError("输出目录不能是符号链接")
    directory.mkdir(parents=True, exist_ok=True)
    name = args.input.stem
    pixel_path = directory / f"{name}.pixel.png"
    preview_path = directory / f"{name}.preview8x.png"
    report_path = directory / f"{name}.qa.json"
    tiled_path = directory / f"{name}.tile3x3.png"
    if any(path.is_symlink() for path in (pixel_path, preview_path, report_path, tiled_path)):
        raise ValueError("输出文件不能是符号链接")
    # Once either PNG can change, the previous report no longer certifies the pair.
    report_path.unlink(missing_ok=True)
    logical.save(pixel_path)
    logical.resize((logical.width * SCALE, logical.height * SCALE),
                   Image.Resampling.NEAREST).save(preview_path)

    report = verify_files(pixel_path, preview_path, palette, require_cutout=args.require_cutout)
    if args.tile:
        with Image.open(pixel_path) as pixel:
            report["tile"] = tile_check(pixel)
            tile_preview(pixel).save(tiled_path)
    report["palette"] = args.palette if args.palette in PALETTES else Path(args.palette).name
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(report_path)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(run(arguments()))
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise SystemExit(f"pixel_core: {error}") from None
