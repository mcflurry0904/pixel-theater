"""Render wrapper resolving show/draft/timeline targets and invoking stage-cli."""

from __future__ import annotations

import json
import re
from pathlib import Path

from protocol import simulator, validator

from .config import ResolvedConfig
from .errors import CLIError, EXIT_CONFIG, EXIT_STATE, EXIT_UPSTREAM, EXIT_USAGE, EXIT_VALIDATION
from .runtime import find_stage_cli, find_tool, run_subprocess


def _resolve_timeline(target: Path, *, recompile: bool) -> tuple[Path, Path, bool]:
    if not target.exists():
        raise CLIError("E_NOT_FOUND", f"找不到渲染目标 {target}", EXIT_USAGE)

    if target.is_dir():
        draft = target / "draft.json"
        timeline = target / "timeline.json"
        if draft.is_file() and (
            recompile or not timeline.is_file() or draft.stat().st_mtime > timeline.stat().st_mtime
        ):
            _compile_draft(draft, timeline)
            return timeline, target, True
        if timeline.is_file():
            return timeline, target, False
        raise CLIError("E_STATE", f"目录 {target} 缺少 draft.json 或 timeline.json", EXIT_STATE)

    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CLIError("E_VALIDATION", f"无法解析 JSON {target}: {exc}", EXIT_VALIDATION) from None

    if isinstance(data, dict) and "scenes" in data and "assets" in data:
        return target, target.parent, False
    if isinstance(data, dict) and "scenes" in data:
        out = target.with_name("timeline.json")
        _compile_draft(target, out)
        return out, target.parent, True
    raise CLIError("E_USAGE", f"无法识别渲染输入 {target}", EXIT_USAGE)


def _compile_draft(draft: Path, out: Path) -> None:
    report = validator.validate(draft)
    if not report["ok"]:
        raise CLIError(
            "E_VALIDATION",
            f"卡带校验失败，无法编译（{len(report['errors'])} 个错误）",
            EXIT_VALIDATION,
            details=report,
        )
    compiled = simulator.compile(draft)
    out.write_text(
        json.dumps(compiled, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _probe_media(out_path: Path, cfg: ResolvedConfig) -> dict | None:
    ffprobe = find_tool("ffprobe")
    if not ffprobe or not out_path.is_file():
        return None
    proc = run_subprocess(
        [
            ffprobe, "-v", "error",
            "-show_entries", "stream=codec_name,width,height,avg_frame_rate,nb_frames,sample_rate,channels",
            "-of", "json", str(out_path),
        ],
        timeout=30,
        secrets=cfg.secrets,
    )
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return None


def render_target(target_path: Path, args, cfg: ResolvedConfig) -> tuple[dict, dict[str, str]]:
    stage_cli = find_stage_cli(cfg.repo_root)
    if not stage_cli:
        raise CLIError(
            "E_CONFIG_MISSING",
            "未找到 stage-cli 可执行文件",
            EXIT_CONFIG,
            hint="请在 stage/ 目录运行 cargo build --release -p stage-cli",
        )

    target = Path(target_path).resolve()
    timeline, base_dir, recompiled = _resolve_timeline(target, recompile=args.recompile)
    base = Path(args.base_dir).resolve() if args.base_dir else base_dir

    fmt = args.format
    ext = {"mp4": "mp4", "gif": "gif", "frame": "png", "wav": "wav"}[fmt]
    if args.out:
        out_path = Path(args.out).resolve()
    elif target.is_dir():
        out_path = target / "renders" / f"{target.name}.{ext}"
    else:
        out_path = target.parent / f"{target.stem}.{ext}"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    subcmd = {
        "mp4": "render-mp4",
        "gif": "render-gif",
        "frame": "render-frame",
        "wav": "render-audio",
    }[fmt]
    cmd = [str(stage_cli), subcmd, str(timeline), "--base-dir", str(base), "--out", str(out_path)]
    if fmt == "mp4":
        cmd += [
            "--fps", str(args.fps if args.fps is not None else cfg.get("stage.mp4_fps", 60)),
            "--encoder", args.encoder or cfg.get("stage.encoder", "auto"),
        ]
        if args.scale is not None:
            cmd += ["--scale", str(args.scale)]
        else:
            cmd += [
                "--width", str(args.width if args.width is not None else cfg.get("stage.mp4_width", 3840)),
                "--height", str(args.height if args.height is not None else cfg.get("stage.mp4_height", 2160)),
            ]
    elif fmt == "gif":
        cmd += [
            "--fps", str(args.fps if args.fps is not None else cfg.get("stage.gif_fps", 30)),
            "--scale", str(args.scale if args.scale is not None else cfg.get("stage.gif_scale", 4)),
            "--start-ms", str(args.start_ms),
        ]
        if args.end_ms is not None:
            cmd += ["--end-ms", str(args.end_ms)]
    elif fmt == "frame":
        cmd += [
            "--at-ms", str(args.at_ms),
            "--scale", str(args.scale if args.scale is not None else cfg.get("stage.frame_scale", 4)),
        ]

    proc = run_subprocess(cmd, timeout=600, secrets=cfg.secrets)
    if proc.returncode != 0:
        raise CLIError(
            "E_UPSTREAM",
            proc.stderr.strip() or proc.stdout.strip() or f"stage-cli exited {proc.returncode}",
            EXIT_UPSTREAM,
        )

    enc_match = re.search(r"encoder=(\S+)", proc.stderr)
    data: dict = {
        "format": fmt,
        "output": str(out_path),
        "size_bytes": out_path.stat().st_size if out_path.is_file() else 0,
        "recompiled": recompiled,
        "timeline": str(timeline),
        "base_dir": str(base),
    }
    if enc_match:
        data["encoder"] = enc_match.group(1)
    if fmt in ("mp4", "gif", "wav"):
        probe = _probe_media(out_path, cfg)
        if probe:
            data["probe"] = probe

    return data, {"output": str(out_path), "timeline": str(timeline)}
