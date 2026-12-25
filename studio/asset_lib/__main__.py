import argparse
import json
from pathlib import Path

from studio.style_pack import GRID_PRESETS, KINDS, VIEWS

from . import LibraryError, commit, init_db, read_asset, search


def download(asset_id, path):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise LibraryError("下载路径不支持符号链接")
    record, png = read_asset(asset_id)
    try:
        with path.open("xb") as stream:
            stream.write(png)
    except OSError:
        raise LibraryError("无法写入本地文件，目录须可写且目标文件不能已存在") from None
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m studio.asset_lib", description="真像素资产库")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("init-db", help="初始化 PostgreSQL 和 pgvector").set_defaults(action=init_db)
    store = commands.add_parser("commit", help="校验并入库已导出的定稿套图")
    store.add_argument("path", type=Path, metavar="export.zip")
    store.set_defaults(action=commit)
    fetch = commands.add_parser("read", help="按资产 ID 下载并校验真像素 PNG")
    fetch.add_argument("asset_id", type=int)
    fetch.add_argument("path", type=Path, metavar="output.pixel.png")
    fetch.set_defaults(action=download)
    find = commands.add_parser("search", help="在指定画风和网格内按语义检索")
    find.add_argument("query")
    find.add_argument("--palette", "--palette-id", required=True, help="内置色板名或 custom_ 指纹")
    find.add_argument("--perspective", choices=VIEWS, required=True)
    find.add_argument("--grid-preset", choices=GRID_PRESETS, required=True)
    find.add_argument("--kind", choices=KINDS)
    find.add_argument("--top-k", type=int, default=5)
    find.set_defaults(action=search)
    options = vars(parser.parse_args(argv))
    action = options.pop("action")
    try:
        result = action(**options)
    except LibraryError as exc:
        parser.exit(1, f"asset_lib: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
