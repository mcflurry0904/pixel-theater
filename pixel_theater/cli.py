"""Unified agent-native CLI: pixel-theater <doctor|status|step|asset|render|verify|describe>."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import assets, describe, doctor, render, show, verify
from .config import ResolvedConfig, load_config, scrub
from .errors import CLIError, EXIT_OK, EXIT_USAGE


def _emit(
    *,
    as_json: bool,
    ok: bool,
    command: str,
    phase: str | None = None,
    data: dict | None = None,
    artifacts: dict | None = None,
    next_actions: list[dict] | None = None,
    error: dict | None = None,
) -> None:
    if as_json:
        envelope = {
            "ok": ok,
            "command": command,
            "phase": phase,
            "data": data,
            "artifacts": artifacts or {},
            "next_actions": next_actions or [],
            "error": error,
        }
        sys.stdout.write(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n")
        return

    if not ok and error:
        sys.stderr.write(f"[{error['code']}] {error['message']}\n")
        if error.get("hint"):
            sys.stderr.write(f"Hint: {error['hint']}\n")
        return

    header = f"OK · {command}"
    if phase:
        header += f" · {phase}"
    sys.stdout.write(header + "\n")
    if data:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    if next_actions:
        sys.stdout.write("Next:\n")
        for action in next_actions:
            sys.stdout.write("  " + " ".join(action["command"]) + f"  # {action['reason']}\n")


class _CLIParser(argparse.ArgumentParser):
    def error(self, message: str):
        raise CLIError("E_USAGE", message, EXIT_USAGE)


def _common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit JSON envelope")
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="Extra TOML config file")
    return common


def build_parser() -> _CLIParser:
    common = _common_parser()
    parser = _CLIParser(
        prog="pixel-theater",
        description="Pixel Theater unified CLI (agent-native, 3-layer config isolation)",
        parents=[common],
    )
    subs = parser.add_subparsers(dest="command", required=True)

    subs.add_parser("doctor", parents=[common], help="Check runtimes, GPU/NVENC, secrets, and config sources")
    subs.add_parser("describe", parents=[common], help="Emit machine-readable CLI schema")

    p_status = subs.add_parser("status", parents=[common], help="Read-only show status")
    p_status.add_argument("show", type=Path)

    p_step = subs.add_parser("step", parents=[common], help="Advance show state machine (non-interactive by default)")
    p_step.add_argument("show", type=Path)
    p_step.add_argument("--source", type=Path)
    p_step.add_argument("--manifest", action="append", default=[])
    p_step.add_argument("--provider", choices=("volc", "openai", "mock"))
    p_step.add_argument("--model", action="append", metavar="ROLE=MODEL")
    p_step.add_argument("--reasoning-effort", action="append", metavar="ROLE=EFFORT")
    p_step.add_argument("--max-heal-rounds", type=int)
    p_step.add_argument("--init-only", action="store_true")
    p_step.add_argument("--auto", action="store_true")
    p_step.add_argument("--approve", action="store_true")
    p_step.add_argument("--accept-ai", action="store_true")
    p_step.add_argument("--reject", action="append", type=int, default=[])
    p_step.add_argument("--notes")
    p_step.add_argument("--notes-file", type=Path)
    p_step.add_argument("--map", action="append", metavar="NAME=PACK:ASSET")
    p_step.add_argument("--sync-manual", action="store_true")
    p_step.add_argument("--interactive", action="store_true")

    p_asset = subs.add_parser("asset", parents=[common], help="Visual asset packs (studio/.venv)")
    asset_subs = p_asset.add_subparsers(dest="asset_command", required=True)

    p_fulfill = asset_subs.add_parser("fulfill", parents=[common], help="Fulfill asset-requests.md and auto-mount")
    p_fulfill.add_argument("target", type=Path, help="Show directory or asset-requests.md")
    p_fulfill.add_argument("--dry-run", action="store_true")
    p_fulfill.add_argument("--provider", choices=("volc", "hf", "colab"))
    p_fulfill.add_argument("--colab-url")
    p_fulfill.add_argument("--budget", type=int)
    p_fulfill.add_argument("--candidates", type=int)
    p_fulfill.add_argument("--seed", type=int)
    p_fulfill.add_argument("--import", dest="imports", action="append", default=[], metavar="SLOT=PNG")
    p_fulfill.add_argument("--import-only", action="store_true")
    p_fulfill.add_argument("--out-dir", type=Path)
    p_fulfill.add_argument("--atlas", action="store_true")
    p_fulfill.add_argument("--no-mount", action="store_true")
    p_fulfill.add_argument("--force", action="store_true")
    p_fulfill.add_argument("--outline")
    p_fulfill.add_argument("--segment", action="store_true")

    p_gen = asset_subs.add_parser("gen", parents=[common], help="Generate or import a pack")
    p_gen.add_argument("--prompt")
    p_gen.add_argument("--order", type=Path)
    p_gen.add_argument("--dry-run", action="store_true")
    p_gen.add_argument("--provider", choices=("volc", "hf", "colab"))
    p_gen.add_argument("--colab-url")
    p_gen.add_argument("--budget", type=int)
    p_gen.add_argument("--candidates", type=int)
    p_gen.add_argument("--seed", type=int)
    p_gen.add_argument("--palette")
    p_gen.add_argument("--grid-preset", choices=("crisp", "retro"))
    p_gen.add_argument("--perspective", choices=("side_view", "top_down"))
    p_gen.add_argument("--outline")
    p_gen.add_argument("--segment", action="store_true")
    p_gen.add_argument("--import", dest="imports", action="append", default=[], metavar="SLOT=PNG")
    p_gen.add_argument("--import-only", action="store_true")
    p_gen.add_argument("--out-dir", type=Path)
    p_gen.add_argument("--atlas", action="store_true")
    p_gen.add_argument("--force", action="store_true")

    p_export = asset_subs.add_parser("export", parents=[common], help="Headlessly export a studio run")
    p_export.add_argument("run")
    p_export.add_argument("--out-dir", type=Path)
    p_export.add_argument("--zip", action="store_true")
    p_export.add_argument("--atlas", action="store_true")
    p_export.add_argument("--select", action="append", default=[], metavar="SLOT=INDEX")
    p_export.add_argument("--force", action="store_true")

    p_ui = asset_subs.add_parser("ui", parents=[common], help="Start studio web workbench")
    p_ui.add_argument("--host")
    p_ui.add_argument("--port", type=int)
    p_ui.add_argument("--no-browser", action="store_true")

    p_render = subs.add_parser("render", parents=[common], help="Render show/draft/timeline via stage-cli")
    p_render.add_argument("target", type=Path)
    p_render.add_argument("--format", choices=("mp4", "gif", "frame", "wav"), default="mp4")
    p_render.add_argument("--out", type=Path)
    p_render.add_argument("--base-dir", type=Path)
    p_render.add_argument("--recompile", action="store_true")
    p_render.add_argument("--fps", type=int)
    p_render.add_argument("--scale", type=int)
    p_render.add_argument("--width", type=int)
    p_render.add_argument("--height", type=int)
    p_render.add_argument("--at-ms", type=int, default=0)
    p_render.add_argument("--start-ms", type=int, default=0)
    p_render.add_argument("--end-ms", type=int)
    p_render.add_argument("--encoder", choices=("auto", "hw", "software"))

    p_verify = subs.add_parser("verify", parents=[common], help="Validate show/cartridge/manifest")
    p_verify.add_argument("target", type=Path)
    p_verify.add_argument("--compile-out", type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw_argv or os.environ.get("PT_OUTPUT", "").lower() == "json"
    cfg: ResolvedConfig | None = None
    cmd_name = "unknown"

    try:
        parser = build_parser()
        args = parser.parse_args(raw_argv)
        as_json = bool(getattr(args, "json", False)) or os.environ.get("PT_OUTPUT", "").lower() == "json"
        cmd_name = args.command
        if cmd_name == "asset":
            cmd_name = f"asset {args.asset_command}"

        if args.command == "describe":
            data = describe.describe()
            if as_json:
                _emit(as_json=True, ok=True, command="describe", data=data)
            else:
                sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            return EXIT_OK

        cfg = load_config(config_path=getattr(args, "config", None))

        if args.command == "doctor":
            data = doctor.run_doctor(cfg)
            _emit(as_json=as_json, ok=True, command="doctor", data=data)
            return EXIT_OK

        if args.command == "verify":
            data = verify.verify_target(args.target, compile_out=args.compile_out)
            _emit(as_json=as_json, ok=True, command="verify", data=data)
            return EXIT_OK

        if args.command == "status":
            phase, data, arts, nxt = show.show_status(args.show, cfg)
            _emit(as_json=as_json, ok=True, command="status", phase=phase, data=data, artifacts=arts, next_actions=nxt)
            return EXIT_OK

        if args.command == "step":
            phase, data, arts, nxt = show.run_step(args.show, args, cfg)
            _emit(as_json=as_json, ok=True, command="step", phase=phase, data=data, artifacts=arts, next_actions=nxt)
            return EXIT_OK

        if args.command == "asset":
            if args.asset_command == "ui":
                return assets.launch_ui(args, cfg)
            if args.asset_command == "fulfill":
                data, arts, nxt = assets.fulfill(args.target, args, cfg)
            elif args.asset_command == "gen":
                data, arts, nxt = assets.gen(args, cfg)
            else:
                data, arts, nxt = assets.export_run(args, cfg)
            _emit(as_json=as_json, ok=True, command=cmd_name, data=data, artifacts=arts, next_actions=nxt)
            return EXIT_OK

        if args.command == "render":
            data, arts = render.render_target(args.target, args, cfg)
            _emit(as_json=as_json, ok=True, command="render", data=data, artifacts=arts)
            return EXIT_OK

        raise CLIError("E_USAGE", f"未知命令 {args.command}", EXIT_USAGE)
    except CLIError as exc:
        err = exc.to_dict()
        if cfg:
            err["message"] = scrub(err["message"], cfg.secrets)
            if err.get("hint"):
                err["hint"] = scrub(err["hint"], cfg.secrets)
        _emit(as_json=as_json, ok=False, command=cmd_name, error=err, next_actions=exc.next_actions)
        return exc.exit_code
    except Exception as exc:
        msg = scrub(str(exc), cfg.secrets if cfg else {})
        _emit(
            as_json=as_json,
            ok=False,
            command=cmd_name,
            error={"code": "E_INTERNAL", "message": msg, "retryable": False},
        )
        return 1
