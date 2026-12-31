"""Runtime discovery for studio/.venv, stage-cli binary, and system media tools."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .config import REPO_ROOT, scrub


def find_studio_python(repo_root: Path = REPO_ROOT) -> Path | None:
    candidates = [
        repo_root / "studio" / ".venv" / "Scripts" / "python.exe",
        repo_root / "studio" / ".venv" / "bin" / "python",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_stage_cli(repo_root: Path = REPO_ROOT) -> Path | None:
    exe = "stage-cli.exe" if os.name == "nt" else "stage-cli"
    candidates = [
        repo_root / "stage" / "target" / "release" / exe,
        repo_root / "stage" / "target" / "debug" / exe,
    ]
    for path in candidates:
        if path.is_file():
            return path
    found = shutil.which("stage-cli")
    return Path(found) if found else None


def find_tool(name: str) -> str | None:
    return shutil.which(name)


def run_subprocess(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout: float | None = None,
    secrets: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if secrets:
        proc.stdout = scrub(proc.stdout, secrets)
        proc.stderr = scrub(proc.stderr, secrets)
    return proc
