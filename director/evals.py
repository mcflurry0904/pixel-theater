"""Offline acceptance suite, including static checks on runtime boundaries."""

import ast
import re
import sys
import unittest
from pathlib import Path

from protocol._hygiene import _coupling
from protocol.validator import ERRORS, WARNINGS

ROOT = Path(__file__).resolve().parent
REQUIRED = {
    "writer": "manifest.json [Live] [Spotlight] [Overlay] [Cut-in] [并行] [打断] [道具+] [状态-] "
              "[静音] [BGM] [SFX] script-notes.md",
    "script_critic": "source.md script.md [Cut-in] question direction P0 P1",
    "casting": "script.md casting.json voice_blip builtin_apu:ping builtin_apu:skip "
               "fallbacks asset-requests.md 尺寸 帧数",
    "director": "bottom_overlay_safe 1:1 scale camera.zoom 1|2|3 禁用扫描线 dim_mode stepped dither "
                "cut_in slash_angle crop_scale voice_blip emotion_mod builtin_apu bgm_mix mute_channels "
                "synth_bgm synth_sfxr fix-tickets.md E_DIALOGUE_OVERLAP E_PIXEL_FRACTIONAL_ZOOM",
    "critic": "script.md draft.json storyboard-readout.md 只读 scene_id beat_id P0 P1 30 bgm_mix",
}


def check_imports(source, file):
    for node in ast.walk(ast.parse(source, filename=str(file))):
        if isinstance(node, ast.Import):
            packages = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 1:
                modules = [node.module] if node.module else [alias.name for alias in node.names]
                if all((ROOT / (mod.split(".")[0] + ".py")).is_file() for mod in modules):
                    continue
                raise AssertionError(f"{file}:{node.lineno} 未知本地模块")
            packages = [(node.module or "").split(".")[0]]
            if node.level > 1:
                raise AssertionError(f"{file}:{node.lineno} 越界相对导入")
        else:
            name = getattr(node, "id", None) or getattr(node, "attr", None)
            if name in ("__import__", "import_module", "exec", "eval"):
                raise AssertionError(f"{file}:{node.lineno} 动态加载")
            continue
        for package in packages:
            if package not in sys.stdlib_module_names and package not in {"director", "protocol"}:
                raise AssertionError(f"{file}:{node.lineno} 非许可依赖 {package}")


def hygiene():
    files = sorted(ROOT.rglob("*.py"))
    prompts = {p.stem: p for p in (ROOT / "prompts").glob("*.md")}
    if prompts.keys() != REQUIRED.keys():
        raise AssertionError("五个运行态角色不完整")
    blocked = _coupling(ROOT)
    for path in [*files, *prompts.values(), ROOT / "SPEC.md", ROOT / "examples/source.md"]:
        content = path.read_text(encoding="utf-8")
        if blocked.search(content):
            raise AssertionError(f"{path.name} 外部耦合")
        if path.suffix == ".py":
            check_imports(content, path)
        elif path.stem in prompts:
            required = REQUIRED[path.stem].split() + ["v0.1.1"]
            if path.stem in ("writer", "script_critic", "director"):
                required += "BBCode [gold] [red] [cyan] [muted] [shake] [wave] [p=<ms>] 3000 25".split()
            for word in required:
                if word not in content.replace(" ", ""):
                    raise AssertionError(f"{path.name} 缺少 {word}")
            if re.search(r"扫描线开启|气泡台词为主|1\.8\s*倍急推|crt_scanlines\s*[:=]", content):
                raise AssertionError(f"{path.name} 仍含旧约定")
            for code in re.findall(r"\b[EW]_[A-Z0-9_]+\b", content):
                if code not in ERRORS and code not in WARNINGS:
                    raise AssertionError(f"{path.name} 未知诊断码 {code}")
    return len(files)


def run():
    from . import test_director

    suite = unittest.defaultTestLoader.loadTestsFromModule(test_director)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped or not result.testsRun:
        return 1
    print(f"PASS · {result.testsRun} 项离线评测 · {hygiene()} 个 Python 文件 · 5 份角色规范")
    return 0
