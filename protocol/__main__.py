"""Command line interface for validation, compilation and evaluation."""

import argparse
import json
import sys
from pathlib import Path

from . import simulator, validator


def _arguments(argv):
    parser = argparse.ArgumentParser(prog="python3 -m protocol", description="卡带协议 v0.1.1")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("validate", "联合校验卡带与挂载清单"),
        ("validate-manifest", "校验单个资产清单"),
        ("eval", "运行协议评测"),
    ):
        command = commands.add_parser(name, help=help_text)
        if name != "eval":
            command.add_argument("path", type=Path, metavar="FILE")
        command.add_argument("--json", action="store_true", help="输出 JSON 报告")
    compile_command = commands.add_parser("compile", help="校验并编译卡带")
    compile_command.add_argument("path", type=Path, metavar="FILE")
    compile_command.add_argument("--out", type=Path, help="输出文件，缺省为标准输出")
    return parser.parse_args(argv)


def _diagnostics(report, stream):
    print(f"{len(report['errors'])} error(s), {len(report['warnings'])} warning(s)", file=stream)
    for group in ("errors", "warnings"):
        for issue in report[group]:
            print(f"{issue['code']}  {issue['location']}  {issue['message']}", file=stream)


def _compile(path, output):
    try:
        timeline = simulator.compile(path)
    except validator.ValidationError as exc:
        _diagnostics(exc.report, sys.stderr)
        return 1

    data = json.dumps(timeline, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if output is None:
        sys.stdout.write(data)
        return 0

    try:
        inputs = [path, *(path.parent / pack["manifest"] for pack in timeline["asset_packs"])]
        if output.exists() and any(output.samefile(source) for source in inputs):
            print(f"拒绝覆盖输入文件 {output}", file=sys.stderr)
            return 1
        output.write_text(data, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as exc:
        print(f"无法写入 {output}，{exc}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    args = _arguments(argv)
    if args.command == "compile":
        return _compile(args.path, args.out)
    if args.command == "eval":
        from . import evals

        report = evals.run()
    elif args.command == "validate-manifest":
        report = validator.validate_manifest(args.path)
    else:
        report = validator.validate(args.path)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    elif args.command == "eval":
        print("PASS" if report["ok"] else "FAIL")
        for name, count in report["counts"].items():
            print(f"{name}  {count}")
        if report.get("studio"):
            print(f"工坊  {report['studio']}")
        for failure in report["failures"]:
            print(f"FAIL  {failure}")
    else:
        _diagnostics(report, sys.stdout)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
