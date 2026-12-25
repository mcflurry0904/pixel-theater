import argparse

import httpx

from .pipeline import run
from .planner import DEFAULT_GRID, GRID_PRESETS, VIEWS
from .providers import PROVIDERS
from .service import PackError


def arguments():
    parser = argparse.ArgumentParser(prog="python3 -m studio.pack_gen",
                                     description="规划、生图、逐图像素化并合成验收预览。")
    parser.add_argument("prompt", help="一句话场景提示词")
    parser.add_argument("--provider", choices=PROVIDERS, default="volc", help="生图通道（默认 volc）")
    parser.add_argument("--candidates", type=int, choices=range(1, 9), default=2,
                        help="每槽候选数，范围 1 到 8（默认 2）")
    parser.add_argument("--palette", default="endesga32", help="pixel_core 色板名或 JSON 路径")
    parser.add_argument("--perspective", choices=VIEWS, default="side_view")
    parser.add_argument("--grid-preset", choices=GRID_PRESETS, default=DEFAULT_GRID,
                        help="逻辑网格档位，crisp（默认）或 retro")
    parser.add_argument("--seed", type=int, default=42, help="支持种子时的起始值")
    parser.add_argument("--timeout", type=int, default=180, help="单次 HTTP 读写超时秒数")
    args = parser.parse_args()
    if not args.prompt.strip():
        parser.error("提示词不能为空")
    if args.timeout < 1 or not 0 <= args.seed < 2 ** 31:
        parser.error("超时须为正整数，种子范围 0 到 2147483647")
    return args


def main():
    args = arguments()
    try:
        with httpx.Client(timeout=httpx.Timeout(args.timeout, connect=min(args.timeout, 15))) as client:
            run(args, client)
    except (OSError, ValueError, PackError) as exc:
        raise SystemExit(f"pack_gen: {exc}") from None


if __name__ == "__main__":
    main()
