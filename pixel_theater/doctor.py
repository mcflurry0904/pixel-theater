"""Environment, GPU/NVENC, secret presence, and config-layer diagnostics."""

from __future__ import annotations

import platform
import re
import sys

from .config import SECRET_KEYS, ResolvedConfig
from .runtime import find_stage_cli, find_studio_python, find_tool, run_subprocess


def _parse_stage_inspect(output: str) -> dict:
    info: dict = {}
    for line in output.splitlines():
        if line.startswith("adapter="):
            info["adapter"] = line.split("=", 1)[1].strip()
        elif "hardware (compiled)" in line:
            info["hw_compiled"] = re.findall(r'"([^"]+)"', line)
        elif "hardware (tested)" in line:
            info["hw_tested"] = re.findall(r'"([^"]+)"', line)
    return info


def run_doctor(cfg: ResolvedConfig) -> dict:
    studio_py = find_studio_python(cfg.repo_root)
    stage_cli = find_stage_cli(cfg.repo_root)
    ffmpeg = find_tool("ffmpeg")
    ffprobe = find_tool("ffprobe")

    stage_info: dict = {}
    fixture = cfg.repo_root / "stage" / "fixtures" / "timeline.json"
    if stage_cli and fixture.is_file():
        proc = run_subprocess([str(stage_cli), "inspect", str(fixture)], timeout=30, secrets=cfg.secrets)
        if proc.returncode == 0:
            stage_info = _parse_stage_inspect(proc.stdout)
        else:
            stage_info = {"error": proc.stderr.strip() or f"exit {proc.returncode}"}

    secrets_status = {
        key: {"present": cfg.has_secret(key), "source": cfg.secret_sources.get(key)}
        for key in sorted(SECRET_KEYS)
    }

    channels = {
        "director": {
            "mock": True,
            "volc": cfg.has_secret("VOLCENGINE_API_KEY") and bool(
                cfg.get("director.volc.model") or cfg.get("director.volc.roles")
            ),
            "openai": cfg.has_secret("OPENAI_API_KEY") and bool(
                cfg.get("director.openai.model") or cfg.get("director.openai.roles")
            ),
        },
        "studio": {
            "import_only": studio_py is not None,
            "volc": studio_py is not None and cfg.has_secret("VOLCENGINE_API_KEY"),
            "hf": studio_py is not None and cfg.has_secret("HF_TOKEN_FOR_CODEX"),
            "colab": (
                studio_py is not None
                and bool(cfg.get("studio.colab.webhook_url"))
                and cfg.has_secret("COLAB_WEBHOOK_TOKEN")
            ),
        },
        "dormant": {
            "asset_lib": all(
                cfg.has_secret(k) for k in ("DATABASE_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")
            ),
        },
    }

    return {
        "platform": platform.platform(),
        "repo_root": str(cfg.repo_root),
        "runtimes": {
            "python": sys.executable,
            "python_version": platform.python_version(),
            "studio_venv": str(studio_py) if studio_py else None,
            "stage_cli": str(stage_cli) if stage_cli else None,
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
        },
        "stage_probe": stage_info,
        "loaded_files": cfg.loaded_files,
        "secrets": secrets_status,
        "config": cfg.settings,
        "config_sources": cfg.sources,
        "channels": channels,
        "migration_hints": cfg.migration_hints,
    }
