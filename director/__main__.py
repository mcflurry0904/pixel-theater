"""Individual gates and resumable runs."""

import argparse
import sys
from pathlib import Path

from . import grill
from .pipeline import Pipeline
from .providers import Provider
from .workspace import Workspace, encode


def parse():
    cli = argparse.ArgumentParser(prog="python3 -m director", description="Pixel Theater 纯文本制片")
    commands = cli.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("init", "复制片源并挂载清单"), ("write", "编写初稿"),
        ("grill-script", "审剧本、裁决、修订或锁本"), ("cast", "选角或补料后重选"),
        ("grill-cast", "重选、覆写或确认映射"), ("direct", "排戏、自愈并编译"),
        ("grill-draft", "审片、锁拍返工或移交"), ("status", "显示断点与下一步"),
        ("run", "推进到下一个人工门禁"), ("eval", "离线闭环评测"),
    ):
        cmd = commands.add_parser(name, help=help_text, description=help_text)
        if name == "eval":
            continue
        cmd.add_argument("--work-dir", type=Path, required=True)
        cmd.add_argument("--provider", choices=("volc", "openai", "mock"))
        cmd.add_argument("--model", action="append", metavar="ROLE=MODEL")
        cmd.add_argument("--reasoning-effort", action="append", metavar="ROLE=EFFORT")
        if name in ("init", "run"):
            cmd.add_argument("--source", type=Path, required=name == "init")
        if name in ("init", "run", "cast"):
            cmd.add_argument("--manifest", action="append", default=[], help="可重复，按包 ID 替换")
        if name in ("run", "direct", "grill-draft"):
            cmd.add_argument("--max-heal-rounds", type=int, default=3)
        if name == "run":
            cmd.add_argument("--auto", action="store_true")
        if name.startswith("grill-"):
            cmd.add_argument("--approve", action="store_true", help="明确批准当前版本")
            cmd.add_argument("--accept-ai", action="store_true", help="采纳未驳回意见")
            cmd.add_argument("--human-notes", default="", help="审片票每行如 P1 s1 b3 留白")
            cmd.add_argument("--human-notes-file", type=Path)
            cmd.add_argument("--interactive", action="store_true", help="逐项终端裁决")
            if name == "grill-cast":
                cmd.add_argument("--map", action="append", metavar="NAME=PACK:ASSET")
            else:
                cmd.add_argument("--reject", action="append", type=int, default=[], help="驳回序号，从 1 开始")
    cli.set_defaults(max_heal_rounds=3, map=None, reject=())
    return cli.parse_args()


def pairs(values):
    result = {}
    for value in values or []:
        name, sep, data = value.partition("=")
        if not sep or not name.strip() or not data.strip():
            raise ValueError("参数需要 名称=值")
        result[name.strip()] = data.strip()
    return result


def adjudicate(flow, args):
    notes = args.human_notes
    if args.human_notes_file:
        notes += "\n" + args.human_notes_file.read_text(encoding="utf-8-sig")
    notes = notes.strip()
    overrides = pairs(args.map)
    explicit = args.approve or args.accept_ai or notes or args.reject or overrides
    if args.interactive and explicit:
        raise ValueError("交互模式不能同时提供裁决参数")
    interactive = args.interactive or (sys.stdin.isatty() and not explicit)
    if args.command == "grill-cast":
        flow.ws.require("CAST_REVIEW")
        print(flow.ws.text("casting.json"))
        if interactive:
            while line := input("覆写 名称=包:资产，回车结束 > ").strip():
                overrides.update(pairs([line]))
            if not overrides:
                notes = input("重选意见，回车跳过 > ").strip()
            if not (notes or overrides):
                args.approve = input("输入 approve 锁定，其余暂停 > ").strip() == "approve"
        if notes and (overrides or args.approve or args.accept_ai):
            raise ValueError("要求重选时不能同时覆写或批准")
        if overrides or notes:
            flow.cast(notes=notes, overrides=overrides)
        if args.approve or args.accept_ai:
            flow.approve_cast()
        return
    draft = args.command == "grill-draft"
    review = flow.review(draft)
    print(grill.render(review, draft))
    if interactive:
        decision = grill.interactive(review, draft)
    elif explicit:
        decision = grill.Decision(args.approve, args.accept_ai, tuple(args.reject), notes)
    else:
        return
    if decision:
        flow.decide(decision, draft)


def execute(args):
    command = args.command
    if command == "eval":
        from .evals import run
        return run()
    backend = args.provider or Workspace(args.work_dir).state.get("provider", "volc")
    provider = Provider(backend, pairs(args.model), pairs(args.reasoning_effort))
    flow = Pipeline(args.work_dir, provider, args.max_heal_rounds)
    if command == "init" or (command == "run" and not flow.state):
        if not args.source:
            raise ValueError("首次 run 需要 --source")
        flow.init(args.source, args.manifest)
        args.manifest = []
    elif not flow.state:
        raise ValueError("请先 init")
    if command == "run":
        flow.run(args.auto, args.manifest)
    elif command == "write":
        flow.write()
    elif command == "cast":
        flow.cast(args.manifest)
    elif command == "direct":
        flow.direct()
    elif command.startswith("grill-"):
        adjudicate(flow, args)
    print(encode(flow.state))
    return 0


def main():
    try:
        return execute(parse())
    except (ValueError, OSError, EOFError) as exc:
        print(f"制片失败 — {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
