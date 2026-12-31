"""Asset pack bridge calling studio/.venv in isolation, with auto-validate & auto-mount."""

from __future__ import annotations

import json
from pathlib import Path

from director import assets as director_assets
from director.workspace import Workspace
from protocol import validator

from .config import ResolvedConfig, child_env, scrub
from .errors import CLIError, EXIT_CONFIG, EXIT_UPSTREAM, EXIT_USAGE, EXIT_VALIDATION
from .runtime import find_studio_python, run_subprocess

_WORKER = r"""
import json, sys
from pathlib import Path

req = json.loads(sys.stdin.read())
action = req["action"]

try:
    if action == "dry_run_fulfill":
        from studio.pack_gen.orders import compile_order, markdown_order
        from studio.style_pack import StylePack
        md = Path(req["requests_path"]).read_text(encoding="utf-8-sig")
        order = markdown_order(md)
        if req.get("style_overrides"):
            base = dict(order.get("style_pack") or {})
            base.update({k: v for k, v in req["style_overrides"].items() if v is not None})
            order["style_pack"] = StylePack.parse(base).snapshot()
        spec = compile_order(order, candidates=req.get("candidates"))
        imported = {pair[0] for pair in req.get("imports", [])}
        planned = 0 if req.get("import_only") else sum(
            spec["candidates"] for s in spec["slots"] if s["id"] not in imported
        )
        print(json.dumps({
            "ok": True,
            "prompt": spec["prompt"],
            "grid_preset": spec["grid_preset"],
            "perspective": spec["perspective"],
            "palette_id": spec["palette_id"],
            "slot_count": len(spec["slots"]),
            "slots": [s["id"] for s in spec["slots"]],
            "candidates_per_slot": spec["candidates"],
            "planned_images": planned,
        }, ensure_ascii=False))
    elif action == "dry_run_gen":
        from studio.pack_gen.orders import compile_order
        order = json.loads(Path(req["order_path"]).read_text(encoding="utf-8-sig"))
        spec = compile_order(order, candidates=req.get("candidates"))
        imported = {pair[0] for pair in req.get("imports", [])}
        planned = 0 if req.get("import_only") else sum(
            spec["candidates"] for s in spec["slots"] if s["id"] not in imported
        )
        print(json.dumps({
            "ok": True,
            "slot_count": len(spec["slots"]),
            "slots": [s["id"] for s in spec["slots"]],
            "planned_images": planned,
        }, ensure_ascii=False))
    elif action == "produce":
        import httpx
        from studio.pack_gen.orders import markdown_order
        from studio.pack_gen.pipeline import produce
        from studio.pack_gen.planner import plan_order
        from studio.style_pack import StylePack

        if req.get("requests_path"):
            md = Path(req["requests_path"]).read_text(encoding="utf-8-sig")
            order = markdown_order(md)
        elif req.get("order_path"):
            order = json.loads(Path(req["order_path"]).read_text(encoding="utf-8-sig"))
        elif req.get("prompt"):
            style = {k: v for k, v in (req.get("style_overrides") or {}).items() if v is not None}
            with httpx.Client(timeout=httpx.Timeout(req["timeout"], connect=min(req["timeout"], 15))) as c:
                order = plan_order(c, req["prompt"], style, req.get("candidates") or 2)
        else:
            raise ValueError("Missing order source")

        if req.get("style_overrides") and not req.get("prompt"):
            base = dict(order.get("style_pack") or {})
            base.update({k: v for k, v in req["style_overrides"].items() if v is not None})
            order["style_pack"] = StylePack.parse(base).snapshot()
        if req.get("outline") or req.get("segment"):
            for slot in order.get("slots", []):
                if slot.get("kind") in ("background", "tile") or not slot.get("remove_bg", True):
                    continue
                if req.get("segment"):
                    slot["segment"] = True

        imports = [tuple(pair) for pair in req.get("imports", [])]
        with httpx.Client(timeout=httpx.Timeout(req["timeout"], connect=min(req["timeout"], 15))) as c:
            run_dir = produce(
                order,
                runs=Path(req["runs_dir"]),
                provider=req["provider"],
                candidates=req.get("candidates"),
                seed=req["seed"],
                budget=req["budget"],
                imports=imports,
                import_only=req["import_only"],
                client=c,
            )
        meta = json.loads((run_dir / "run-meta.json").read_text(encoding="utf-8"))
        out = {"ok": True, "run_id": run_dir.name, "run_dir": str(run_dir), "status": meta.get("status")}
        if req.get("export_dir"):
            from studio.gacha_web.export import export_dir
            if meta.get("status") == "completed":
                exported = export_dir(run_dir, Path(req["export_dir"]), sheet=req.get("atlas", False), force=req.get("force", False))
                out["exported_dir"] = str(exported)
                out["manifest_path"] = str(exported / ("atlas.json" if req.get("atlas") else "manifest.json"))
        print(json.dumps(out, ensure_ascii=False))
    elif action == "export":
        from studio.gacha_web.export import default_selection, export_dir, _publish
        run_dir = Path(req["run_dir"])
        selected = default_selection(run_dir)
        for key, idx in (req.get("select") or {}).items():
            selected[key] = idx
        if req.get("zip"):
            dest = _publish(run_dir, selected, {}, sheet=req.get("atlas", False))
            print(json.dumps({"ok": True, "zip_path": str(dest)}, ensure_ascii=False))
        else:
            dest = export_dir(run_dir, Path(req["out_dir"]), selected, {}, sheet=req.get("atlas", False), force=req.get("force", False))
            index = "atlas.json" if req.get("atlas") else "manifest.json"
            print(json.dumps({"ok": True, "exported_dir": str(dest), "manifest_path": str(dest / index)}, ensure_ascii=False))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc), "error_type": type(exc).__name__}, ensure_ascii=False))
    sys.exit(1)
"""


def _parse_imports(items: list[str] | None) -> list[list[str]]:
    pairs: list[list[str]] = []
    for item in items or []:
        key, sep, path = item.partition("=")
        if not sep or not key.strip() or not path.strip():
            raise CLIError("E_USAGE", f"--import 格式应为 SLOT=PNG：{item}", EXIT_USAGE)
        pairs.append([key.strip(), path.strip()])
    return pairs


def _parse_select(items: list[str] | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items or []:
        key, sep, idx = item.partition("=")
        if not sep or not key.strip() or not idx.isdigit() or int(idx) < 1:
            raise CLIError("E_USAGE", f"--select 格式应为 SLOT=INDEX：{item}", EXIT_USAGE)
        out[key.strip()] = int(idx)
    return out


def _call_studio(payload: dict, cfg: ResolvedConfig, *, extra_env: dict[str, str] | None = None, timeout: int = 300) -> dict:
    py = find_studio_python(cfg.repo_root)
    if not py:
        raise CLIError(
            "E_CONFIG_MISSING",
            "未找到 studio/.venv Python 环境",
            EXIT_CONFIG,
            hint="请先运行 studio\\start-studio.bat 或创建 studio/.venv 并安装 studio/gacha_web/requirements.txt",
        )
    env = child_env(cfg, extra=extra_env, include_secrets=True)
    proc = run_subprocess(
        [str(py), "-B", "-c", _WORKER],
        cwd=cfg.repo_root,
        env=env,
        input_text=json.dumps(payload, ensure_ascii=False),
        timeout=timeout,
        secrets=cfg.secrets,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        msg = scrub(proc.stderr.strip() or f"studio worker exit {proc.returncode}", cfg.secrets)
        raise CLIError("E_UPSTREAM", msg, EXIT_UPSTREAM, retryable=True)
    try:
        result = json.loads(lines[-1])
    except ValueError:
        msg = scrub(proc.stdout.strip() or proc.stderr.strip(), cfg.secrets)
        raise CLIError("E_UPSTREAM", f"无法解析 studio 输出: {msg}", EXIT_UPSTREAM) from None
    if not result.get("ok"):
        err = scrub(result.get("error", "studio execution failed"), cfg.secrets)
        if "环境变量" in err or "缺少" in err:
            raise CLIError("E_CONFIG_MISSING", err, EXIT_CONFIG)
        if "HTTP " in err or "超时" in err or "连接失败" in err:
            raise CLIError("E_UPSTREAM", err, EXIT_UPSTREAM, retryable=True)
        raise CLIError("E_VALIDATION", err, EXIT_VALIDATION)
    return result


def fulfill(target: Path, args, cfg: ResolvedConfig) -> tuple[dict, dict[str, str], list[dict]]:
    path = Path(target).resolve()
    show_dir = path if path.is_dir() else None
    req_path = path / "asset-requests.md" if show_dir else path
    if not req_path.is_file():
        raise CLIError("E_NOT_FOUND", f"找不到缺口单 {req_path}", EXIT_USAGE)

    provider = args.provider or cfg.get("studio.provider", "volc")
    candidates = args.candidates if args.candidates is not None else cfg.get("studio.candidates", 2)
    budget = args.budget if args.budget is not None else cfg.get("studio.budget", 40)
    seed = args.seed if args.seed is not None else 42
    timeout = cfg.get("studio.http_timeout_s", 180)
    runs_dir = cfg.repo_root / cfg.get("paths.runs_dir", "studio/runs")
    imports = _parse_imports(args.imports)
    extra_env = {"COLAB_WEBHOOK_URL": args.colab_url} if args.colab_url else None
    style_overrides = {"outline": args.outline} if args.outline else None

    if args.dry_run:
        res = _call_studio(
            {
                "action": "dry_run_fulfill",
                "requests_path": str(req_path),
                "candidates": candidates,
                "imports": imports,
                "import_only": args.import_only,
                "style_overrides": style_overrides,
            },
            cfg,
            extra_env=extra_env,
        )
        res.update(dry_run=True, provider=provider, budget=budget, requests_path=str(req_path))
        return res, {"asset-requests.md": str(req_path)}, []

    if args.out_dir:
        export_target = Path(args.out_dir).resolve()
    elif show_dir:
        export_target = show_dir / "packs" / "fulfill_pack"
    else:
        export_target = None

    res = _call_studio(
        {
            "action": "produce",
            "requests_path": str(req_path),
            "runs_dir": str(runs_dir),
            "provider": provider,
            "candidates": candidates,
            "seed": seed,
            "budget": budget,
            "imports": imports,
            "import_only": args.import_only,
            "outline": args.outline,
            "segment": args.segment,
            "style_overrides": style_overrides,
            "timeout": timeout,
            "export_dir": str(export_target) if export_target else None,
            "atlas": args.atlas,
            "force": args.force,
        },
        cfg,
        extra_env=extra_env,
        timeout=max(300, timeout * max(1, budget)),
    )

    artifacts: dict[str, str] = {"run_dir": res["run_dir"]}
    next_actions: list[dict] = []
    manifest_path = res.get("manifest_path")
    mounted = False

    if manifest_path:
        report = validator.validate_manifest(Path(manifest_path))
        if not report["ok"]:
            raise CLIError(
                "E_VALIDATION",
                f"导出清单未通过协议校验（{len(report['errors'])} 个错误）",
                EXIT_VALIDATION,
                details=report,
            )
        artifacts["manifest"] = manifest_path
        artifacts["exported_dir"] = res["exported_dir"]
        if show_dir and (show_dir / "state.json").is_file() and not args.no_mount:
            ws = Workspace(show_dir)
            new_mounts = director_assets.mounts(show_dir, [manifest_path], ws.load("mounts.json"))
            ws.put("mounts.json", new_mounts)
            mounted = True
            next_actions.append({
                "command": ["pixel-theater", "step", str(show_dir)],
                "reason": "Re-cast using the newly mounted pack",
                "mutates": True,
            })
        elif show_dir:
            next_actions.append({
                "command": ["pixel-theater", "step", str(show_dir), "--manifest", manifest_path],
                "reason": "Mount exported pack and re-cast",
                "mutates": True,
            })

    res["mounted"] = mounted
    return res, artifacts, next_actions


def gen(args, cfg: ResolvedConfig) -> tuple[dict, dict[str, str], list[dict]]:
    if not args.prompt and not args.order:
        raise CLIError("E_USAGE", "asset gen 需要 --prompt 或 --order", EXIT_USAGE)
    provider = args.provider or cfg.get("studio.provider", "volc")
    candidates = args.candidates if args.candidates is not None else cfg.get("studio.candidates", 2)
    budget = args.budget if args.budget is not None else cfg.get("studio.budget", 40)
    timeout = cfg.get("studio.http_timeout_s", 180)
    runs_dir = cfg.repo_root / cfg.get("paths.runs_dir", "studio/runs")
    imports = _parse_imports(args.imports)
    extra_env = {"COLAB_WEBHOOK_URL": args.colab_url} if args.colab_url else None
    style_overrides = {
        "palette": args.palette,
        "grid_preset": args.grid_preset,
        "perspective": args.perspective,
        "outline": args.outline,
    }
    style_overrides = {k: v for k, v in style_overrides.items() if v is not None}

    if args.dry_run and args.order:
        res = _call_studio(
            {
                "action": "dry_run_gen",
                "order_path": str(Path(args.order).resolve()),
                "candidates": candidates,
                "imports": imports,
                "import_only": args.import_only,
            },
            cfg,
            extra_env=extra_env,
        )
        res.update(dry_run=True, provider=provider, budget=budget)
        return res, {}, []
    if args.dry_run:
        return {
            "dry_run": True,
            "provider": provider,
            "budget": budget,
            "candidates": candidates,
            "note": "Prompt-based dry-run does not call planner LLM.",
        }, {}, []

    export_target = str(Path(args.out_dir).resolve()) if args.out_dir else None
    res = _call_studio(
        {
            "action": "produce",
            "prompt": args.prompt,
            "order_path": str(Path(args.order).resolve()) if args.order else None,
            "runs_dir": str(runs_dir),
            "provider": provider,
            "candidates": candidates,
            "seed": args.seed if args.seed is not None else 42,
            "budget": budget,
            "imports": imports,
            "import_only": args.import_only,
            "outline": args.outline,
            "segment": args.segment,
            "style_overrides": style_overrides or None,
            "timeout": timeout,
            "export_dir": export_target,
            "atlas": args.atlas,
            "force": args.force,
        },
        cfg,
        extra_env=extra_env,
        timeout=max(300, timeout * max(1, budget)),
    )
    artifacts = {"run_dir": res["run_dir"]}
    if res.get("manifest_path"):
        report = validator.validate_manifest(Path(res["manifest_path"]))
        if not report["ok"]:
            raise CLIError("E_VALIDATION", "导出清单未通过协议校验", EXIT_VALIDATION, details=report)
        artifacts["manifest"] = res["manifest_path"]
        artifacts["exported_dir"] = res["exported_dir"]
    return res, artifacts, []


def export_run(args, cfg: ResolvedConfig) -> tuple[dict, dict[str, str], list[dict]]:
    runs_dir = cfg.repo_root / cfg.get("paths.runs_dir", "studio/runs")
    run_path = Path(args.run)
    run_dir = run_path.resolve() if run_path.is_dir() else (runs_dir / args.run).resolve()
    if not run_dir.is_dir():
        raise CLIError("E_NOT_FOUND", f"找不到批次 {run_dir}", EXIT_USAGE)
    out_dir = (
        Path(args.out_dir).resolve()
        if args.out_dir
        else run_dir / "export" / ("atlas" if args.atlas else "pack")
    )
    res = _call_studio(
        {
            "action": "export",
            "run_dir": str(run_dir),
            "out_dir": str(out_dir),
            "zip": args.zip,
            "atlas": args.atlas,
            "select": _parse_select(args.select),
            "force": args.force,
        },
        cfg,
    )
    artifacts: dict[str, str] = {}
    if res.get("manifest_path"):
        report = validator.validate_manifest(Path(res["manifest_path"]))
        if not report["ok"]:
            raise CLIError("E_VALIDATION", "导出清单未通过协议校验", EXIT_VALIDATION, details=report)
        artifacts["manifest"] = res["manifest_path"]
        artifacts["exported_dir"] = res["exported_dir"]
    elif res.get("zip_path"):
        artifacts["zip"] = res["zip_path"]
    return res, artifacts, []


def launch_ui(args, cfg: ResolvedConfig) -> int:
    py = find_studio_python(cfg.repo_root)
    if not py:
        raise CLIError("E_CONFIG_MISSING", "未找到 studio/.venv Python 环境", EXIT_CONFIG)
    host = args.host or cfg.get("studio.web_host", "127.0.0.1")
    port = args.port if args.port is not None else cfg.get("studio.web_port", 8765)
    env = child_env(cfg, include_secrets=True)
    if args.no_browser:
        cmd = [str(py), "-m", "studio.gacha_web", "--host", host, "--port", str(port)]
    else:
        cmd = [str(py), "-m", "studio.launch"]
    import subprocess
    return subprocess.call(cmd, cwd=str(cfg.repo_root), env=env)
