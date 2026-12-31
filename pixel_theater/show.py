"""Show lifecycle commands: read-only status and non-interactive step."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path

from director import grill
from director.pipeline import Pipeline
from director.providers import Provider
from director.workspace import Workspace
from protocol import validator

from .config import ResolvedConfig, child_env, scrub
from .errors import CLIError, EXIT_CONFIG, EXIT_STATE, EXIT_UPSTREAM, EXIT_USAGE, EXIT_VALIDATION

_ARTIFACTS = (
    "source.md",
    "mounts.json",
    "script.md",
    "script-notes.md",
    "casting.json",
    "asset-requests.md",
    "draft.json",
    "timeline.json",
    "storyboard-readout.md",
    "fix-tickets.md",
    "handoff-desk.json",
    "state.json",
)


@contextmanager
def _scoped_env(env_map: dict[str, str]):
    previous = os.environ.copy()
    try:
        os.environ.clear()
        os.environ.update(env_map)
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def _pairs(values: list[str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in values or []:
        key, sep, value = item.partition("=")
        if not sep or not key.strip() or not value.strip():
            raise CLIError("E_USAGE", f"参数格式应为 名称=值：{item}", EXIT_USAGE)
        result[key.strip()] = value.strip()
    return result


def _artifacts(show_dir: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in _ARTIFACTS:
        p = show_dir / name
        if p.is_file():
            found[name] = str(p)
    return found


def _pending_premount(show_dir: Path, ws: Workspace) -> bool:
    if ws.state.get("phase") != "WAITING_ASSETS":
        return False
    cast_round = ws.state.get("cast", 0)
    if not cast_round:
        return False
    current_path = show_dir / "mounts.json"
    snapshot_path = show_dir / f"rounds/mounts_r{cast_round}.json"
    if not current_path.is_file() or not snapshot_path.is_file():
        return False
    try:
        return json.loads(current_path.read_text(encoding="utf-8")) != json.loads(
            snapshot_path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False


def _manual_edit_pending(show_dir: Path, ws: Workspace) -> bool:
    if ws.state.get("phase") != "SCRIPT_REVIEW":
        return False
    num = ws.state.get("script", 0)
    cur = show_dir / "script.md"
    snap = show_dir / f"rounds/script_r{num}.md"
    if not cur.is_file() or not snap.is_file():
        return False
    return cur.read_text(encoding="utf-8") != snap.read_text(encoding="utf-8")


def _load_review(show_dir: Path, ws: Workspace) -> dict | None:
    phase = ws.state.get("phase")
    if phase not in ("SCRIPT_REVIEW", "DRAFT_REVIEW") or not ws.state.get("reviewed"):
        return None
    draft = phase == "DRAFT_REVIEW"
    num = ws.state.get("draft" if draft else "script", 0)
    name = "tickets" if draft else "script-notes"
    path = show_dir / f"rounds/{name}_r{num}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _next_actions(show_dir: Path, ws: Workspace) -> list[dict]:
    s = str(show_dir)
    if not ws.state:
        return [{
            "command": ["pixel-theater", "step", s, "--source", "<source.md>"],
            "reason": "Initialize show and begin writing script",
            "mutates": True,
        }]
    phase = ws.state["phase"]
    if phase == "READY":
        return [{"command": ["pixel-theater", "step", s], "reason": "Write initial script", "mutates": True}]
    if phase == "SCRIPT_REVIEW":
        if _manual_edit_pending(show_dir, ws):
            return [{
                "command": ["pixel-theater", "step", s, "--sync-manual"],
                "reason": "Register manual edit to script.md",
                "mutates": True,
            }]
        return [
            {"command": ["pixel-theater", "step", s, "--approve"], "reason": "Lock script as-is", "mutates": True},
            {"command": ["pixel-theater", "step", s, "--accept-ai"], "reason": "Apply AI script notes and re-review", "mutates": True},
        ]
    if phase == "SCRIPT_LOCKED":
        return [{"command": ["pixel-theater", "step", s], "reason": "Cast assets against locked script", "mutates": True}]
    if phase == "WAITING_ASSETS":
        if _pending_premount(show_dir, ws):
            return [{
                "command": ["pixel-theater", "step", s],
                "reason": "Re-cast using newly mounted pack(s)",
                "mutates": True,
            }]
        return [{
            "command": ["pixel-theater", "asset", "fulfill", s],
            "reason": "Fulfill asset-requests.md and auto-mount back to show",
            "mutates": True,
        }]
    if phase == "CAST_REVIEW":
        return [
            {"command": ["pixel-theater", "step", s, "--approve"], "reason": "Approve casting and lock", "mutates": True},
            {"command": ["pixel-theater", "step", s, "--notes", "<reason>"], "reason": "Re-run casting with notes", "mutates": True},
        ]
    if phase == "CAST_LOCKED":
        return [{"command": ["pixel-theater", "step", s], "reason": "Direct, validate, and compile draft", "mutates": True}]
    if phase == "DRAFT_REVIEW":
        return [
            {"command": ["pixel-theater", "step", s, "--approve"], "reason": "Approve draft for rendering", "mutates": True},
            {"command": ["pixel-theater", "step", s, "--accept-ai"], "reason": "Fix flagged beats and re-review", "mutates": True},
        ]
    if phase == "DONE":
        return [
            {"command": ["pixel-theater", "render", s, "--format", "mp4"], "reason": "Render 4K MP4 video", "mutates": True},
            {"command": ["pixel-theater", "verify", s], "reason": "Verify cartridge integrity", "mutates": False},
        ]
    return []


def show_status(show_dir: Path, cfg: ResolvedConfig) -> tuple[str, dict, dict[str, str], list[dict]]:
    ws = Workspace(show_dir)
    arts = _artifacts(ws.root)
    if not ws.state:
        data = {
            "show_dir": str(ws.root),
            "phase": "UNINITIALIZED",
            "rounds": {"script": 0, "cast": 0, "draft": 0},
        }
        return "UNINITIALIZED", data, arts, _next_actions(ws.root, ws)

    phase = ws.state["phase"]
    data = {
        "show_dir": str(ws.root),
        "phase": phase,
        "provider": ws.state.get("provider"),
        "rounds": {
            "script": ws.state.get("script", 0),
            "cast": ws.state.get("cast", 0),
            "draft": ws.state.get("draft", 0),
        },
        "reviewed": ws.state.get("reviewed", False),
        "manual_edit_pending": _manual_edit_pending(ws.root, ws),
        "premounted_assets": _pending_premount(ws.root, ws),
        "validation": ws.state.get("validation"),
        "review": _load_review(ws.root, ws),
    }
    return phase, data, arts, _next_actions(ws.root, ws)


def _map_director_error(exc: Exception, cfg: ResolvedConfig) -> CLIError:
    msg = scrub(str(exc), cfg.secrets)
    if isinstance(exc, validator.ValidationError):
        return CLIError("E_VALIDATION", msg, EXIT_VALIDATION, details=exc.report)
    if "缺少 " in msg and ("_API_KEY" in msg or "_MODEL" in msg):
        return CLIError("E_CONFIG_MISSING", msg, EXIT_CONFIG, hint="请在 .env 配置密钥或在 theater.local.toml 配置模型")
    if "请求失败" in msg or "HTTP " in msg:
        return CLIError("E_UPSTREAM", msg, EXIT_UPSTREAM, retryable=True)
    if "需要 " in msg and "当前阶段" in msg:
        return CLIError("E_STATE", msg, EXIT_STATE)
    if "尚未初始化" in msg or "先 init" in msg:
        return CLIError("E_STATE", msg, EXIT_STATE)
    return CLIError("E_VALIDATION", msg, EXIT_VALIDATION)


def run_step(show_dir: Path, args, cfg: ResolvedConfig) -> tuple[str, dict, dict[str, str], list[dict]]:
    ws_probe = Workspace(show_dir)
    backend = args.provider or ws_probe.state.get("provider") or cfg.get("director.provider", "volc")
    max_heal = args.max_heal_rounds if args.max_heal_rounds is not None else cfg.get("director.max_heal_rounds", 3)
    models = _pairs(args.model)
    efforts = _pairs(args.reasoning_effort)
    manifests = list(args.manifest or [])
    notes = (args.notes or "").strip()
    if args.notes_file:
        extra = Path(args.notes_file).read_text(encoding="utf-8-sig").strip()
        notes = f"{notes}\n{extra}".strip() if notes else extra
    overrides = _pairs(args.map)

    env_map = child_env(cfg, include_secrets=True)
    with _scoped_env(env_map):
        try:
            provider = Provider(backend, models, efforts)
            flow = Pipeline(show_dir, provider, max_heal)

            if not flow.state:
                if not args.source:
                    raise CLIError(
                        "E_USAGE",
                        "首次初始化剧目必须提供 --source <source.md>",
                        EXIT_USAGE,
                    )
                flow.init(args.source, manifests)
                manifests = []
                if args.init_only:
                    return show_status(show_dir, cfg)
                flow.run(auto=args.auto)
                return show_status(show_dir, cfg)

            phase = flow.state["phase"]
            if phase in ("READY", "SCRIPT_LOCKED", "CAST_LOCKED"):
                flow.run(auto=args.auto, manifests=manifests)
            elif phase == "WAITING_ASSETS":
                if manifests:
                    flow.run(auto=args.auto, manifests=manifests)
                elif _pending_premount(flow.ws.root, flow.ws):
                    flow.cast(manifests=())
                    if args.auto:
                        flow.run(auto=True)
                # Otherwise pause cleanly and return next_actions pointing to asset fulfill
            elif phase == "CAST_REVIEW":
                if manifests:
                    flow.cast(manifests=manifests)
                elif overrides or notes:
                    if notes and (overrides or args.approve or args.accept_ai):
                        raise CLIError("E_USAGE", "要求重选时不能同时覆写或批准", EXIT_USAGE)
                    flow.cast(notes=notes, overrides=overrides or None)
                    if args.approve or args.accept_ai:
                        flow.approve_cast()
                        if args.auto:
                            flow.run(auto=True)
                elif args.approve or args.accept_ai:
                    flow.approve_cast()
                    if args.auto:
                        flow.run(auto=True)
                elif args.auto:
                    flow.run(auto=True)
            elif phase in ("SCRIPT_REVIEW", "DRAFT_REVIEW"):
                draft = phase == "DRAFT_REVIEW"
                if args.sync_manual:
                    if draft:
                        raise CLIError("E_USAGE", "--sync-manual 仅适用于 SCRIPT_REVIEW 阶段", EXIT_USAGE)
                    flow.sync_manual(args.approve)
                    if args.approve and args.auto:
                        flow.run(auto=True)
                else:
                    explicit = bool(args.approve or args.accept_ai or args.reject or notes)
                    if explicit:
                        decision = grill.Decision(args.approve, args.accept_ai, tuple(args.reject or ()), notes)
                        flow.decide(decision, draft=draft)
                        if args.auto:
                            flow.run(auto=True)
                    elif args.auto:
                        flow.run(auto=True)
                    elif args.interactive:
                        review = flow.review(draft)
                        decision = grill.interactive(review, draft)
                        if decision:
                            flow.decide(decision, draft=draft)
                    else:
                        flow.review(draft)
            elif phase == "DONE":
                pass
        except CLIError:
            raise
        except (ValueError, OSError, validator.ValidationError) as exc:
            raise _map_director_error(exc, cfg) from None

    return show_status(show_dir, cfg)
