import argparse

import httpx

from .pipeline import run
from .planner import DEFAULT_GRID, GRID_PRESETS, VIEWS
from .providers import PROVIDERS
from .service import PackError


def source(value):
    key, sep, path = value.partition("=")
    if not key or not sep or not path:
        raise argparse.ArgumentTypeError("请使用 SLOT=图片.png 或 SLOT=素材.zip!成员.png")
    return key, path


def arguments():
    p = argparse.ArgumentParser(prog="python3 -m studio.pack_gen", description="真像素订单工厂")
    inputs = p.add_mutually_exclusive_group(required=True)
    inputs.add_argument("prompt", nargs="?", help="一句话提示词")
    inputs.add_argument("--order", help="直接执行订单 JSON")
    inputs.add_argument("--requests", "--asset-requests", help="导入 asset-requests.md")
    p.add_argument("--plan-only", action="store_true", help="只输出可编辑 order.json")
    p.add_argument("--style-pack", help="内置预设或 Style Pack JSON 路径")
    p.add_argument("--provider", choices=PROVIDERS, default="volc")
    p.add_argument("--candidates", type=int, choices=range(1, 9), help="每槽生图数，默认 2")
    p.add_argument("--budget", type=int, default=40, help="整单最多实际生图张数，默认 40")
    p.add_argument("--palette", help="内置色板名或 JSON 文件")
    p.add_argument("--outline", help="前景 1px 描边，auto 使用当前色板最暗色，也可传十六进制 RGB")
    p.add_argument("--segment", action="store_true",
                   help="为去背前景启用可选 rembg 主体分割，不可用时警告并回退色键")
    p.add_argument("--keep-main-component", action=argparse.BooleanOptionalAction,
                   help="清理孤立小块，角色、道具和图标默认启用")
    p.add_argument("--perspective", choices=VIEWS)
    p.add_argument("--grid-preset", choices=GRID_PRESETS)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--import", dest="imports", type=source, action="append", default=[], metavar="SLOT=PNG")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--import-only", action="store_true", help="空槽留给工作台，不生图")
    modes.add_argument("--reuse-library", action="store_true", help="仅未命中槽位生图")
    modes.add_argument("--reuse-only", action="store_true", help="未命中即停止，禁止生图")
    p.add_argument("--max-lookups", type=int, default=128, help="单笔订单的查库次数上限")
    p.add_argument("--reuse-threshold", type=float, default=.88)
    args = p.parse_args()
    if args.prompt is not None and not args.prompt.strip():
        p.error("提示词不能为空")
    if args.prompt and not args.style_pack and not args.grid_preset:
        args.grid_preset = DEFAULT_GRID
    if (args.timeout < 1 or not 0 <= args.seed < 2**31 or args.budget < 0 or args.max_lookups < 0
            or not 0 <= args.reuse_threshold <= 1):
        p.error("超时、种子、预算或检索阈值无效")
    return args


def main():
    args = arguments()
    try:
        with httpx.Client(timeout=httpx.Timeout(args.timeout, connect=min(args.timeout, 15))) as client:
            directory = run(args, client)
        print(directory / "order.json" if args.plan_only else directory)
    except (ValueError, PackError) as exc:
        raise SystemExit(f"pack_gen: {exc}") from None
    except OSError:
        raise SystemExit("pack_gen: 无法读写文件，请检查输入与目录权限") from None
    except Exception as exc:
        if args.reuse_only or args.reuse_library:
            from studio.asset_lib import LibraryError
            if isinstance(exc, LibraryError):
                raise SystemExit(f"pack_gen: {exc}") from None
        raise SystemExit("pack_gen: 处理失败，请检查输入与服务配置") from None


if __name__ == "__main__":
    main()
