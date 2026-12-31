"""Read-only auto-detecting protocol verifier and optional compiler."""

from __future__ import annotations

import json
from pathlib import Path

from protocol import simulator, validator

from .errors import CLIError, EXIT_USAGE, EXIT_VALIDATION


def _detect(target: Path) -> tuple[Path, str]:
    if not target.exists():
        raise CLIError("E_NOT_FOUND", f"找不到校验目标 {target}", EXIT_USAGE)
    if target.is_dir():
        for name, kind in (
            ("draft.json", "cartridge"),
            ("manifest.json", "manifest"),
            ("atlas.json", "manifest"),
        ):
            candidate = target / name
            if candidate.is_file():
                return candidate, kind
        raise CLIError(
            "E_UNKNOWN_TARGET",
            f"目录 {target} 中未找到 draft.json、manifest.json 或 atlas.json",
            EXIT_USAGE,
        )
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CLIError("E_VALIDATION", f"无法解析 JSON {target}: {exc}", EXIT_VALIDATION) from None
    if isinstance(data, dict) and "scenes" in data:
        return target, "cartridge"
    if isinstance(data, dict) and "pack_id" in data:
        return target, "manifest"
    raise CLIError("E_UNKNOWN_TARGET", f"无法识别文件类型 {target}（非卡带或资产清单）", EXIT_USAGE)


def verify_target(target_path: Path, *, compile_out: Path | None = None) -> dict:
    path, kind = _detect(Path(target_path))
    if kind == "manifest":
        if compile_out is not None:
            raise CLIError("E_USAGE", "资产清单不支持 --compile-out，请传入卡带或剧目目录", EXIT_USAGE)
        report = validator.validate_manifest(path)
        if not report["ok"]:
            raise CLIError(
                "E_VALIDATION",
                f"资产清单校验失败（{len(report['errors'])} 个错误）",
                EXIT_VALIDATION,
                details=report,
            )
        return {"kind": kind, "path": str(path), "report": report}

    report = validator.validate(path)
    if not report["ok"]:
        raise CLIError(
            "E_VALIDATION",
            f"卡带校验失败（{len(report['errors'])} 个错误）",
            EXIT_VALIDATION,
            details=report,
        )
    result: dict = {"kind": kind, "path": str(path), "report": report}
    if compile_out is not None:
        timeline = simulator.compile(path)
        out = Path(compile_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(timeline, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        result["compiled_to"] = str(out)
        result["total_duration_ms"] = timeline.get("total_duration_ms")
    return result
