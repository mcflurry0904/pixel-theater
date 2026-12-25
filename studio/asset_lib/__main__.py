import argparse
import json
from pathlib import Path

from . import LibraryError, commit, init_db, search


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m studio.asset_lib", description="真像素资产库")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("init-db", help="初始化 PostgreSQL 和 pgvector").set_defaults(action=init_db)
    store = commands.add_parser("commit", help="校验并入库已导出的定稿套图")
    store.add_argument("path", type=Path, metavar="export.zip")
    store.set_defaults(action=commit)
    find = commands.add_parser("search", help="在指定画风和网格内按语义检索")
    find.add_argument("query")
    find.add_argument("--palette", required=True)
    find.add_argument("--perspective", choices=("side_view", "top_down"), required=True)
    find.add_argument("--grid-preset", choices=("retro", "crisp"), required=True)
    find.add_argument("--kind", choices=("background", "character", "prop"))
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
