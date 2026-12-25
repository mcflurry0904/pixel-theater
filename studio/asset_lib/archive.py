"""Read and verify a complete Phase 3 export in memory before any library writes."""

import hashlib
import io
import json
import math
import re
import stat
import struct
import zlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from PIL import Image

from studio.pack_gen.planner import GRID_PRESETS
from studio.pixel_core.core import PALETTES, SCALE, inspect_output, load_palette

from .errors import LibraryError

MIB = 1024 * 1024
LEGACY = {
    "background": ("background", "背景", None),
    "character_idle": ("character", "角色 · 待机", "idle"),
    "character_reaction": ("character", "角色 · 反应", "reaction"),
    "prop_1": ("prop", "道具 01", None),
    "prop_2": ("prop", "道具 02", None),
}


def semantic_text(manifest: dict, slot_id: str, slot: dict) -> str:
    """Stable embedding input. Old exports only stored the generation prompt."""
    label = slot.get("label") or LEGACY.get(slot_id, (None, slot_id, None))[1]
    description = (slot.get("description") or "").strip() or slot.get("source", {}).get("prompt", "")
    return "\n".join(field.strip() for field in (
        label, slot_id, description, manifest["style"], manifest["prompt"]
    ) if field and field.strip())


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise LibraryError("套图 JSON 含重复字段或槽位")
    return result


def _check_metadata(value):
    """Reject values that cannot be stored as UTF-8 JSONB before any I/O downstream."""
    if isinstance(value, dict):
        for key, item in value.items():
            _check_metadata(key)
            _check_metadata(item)
    elif isinstance(value, list):
        for item in value:
            _check_metadata(item)
    elif isinstance(value, str) and b"\x00" in value.encode("utf-8"):
        raise LibraryError("套图元数据包含空字符")
    elif isinstance(value, float) and not math.isfinite(value):
        raise LibraryError("套图元数据包含非有限数值")


def _manifest(archive):
    entries = archive.infolist()
    if len(entries) > 128 or sum(e.file_size for e in entries) > 8 * MIB:
        raise LibraryError("套图 ZIP 项目过多或解压体积超限")
    names = set()
    for entry in entries:
        if (entry.filename in names or entry.orig_filename != entry.filename
                or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                or entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or entry.file_size > MIB):
            raise LibraryError("ZIP 包含重复、不安全或过大的成员")
        names.add(entry.filename)

    if not {"manifest.json", "palette.json"} <= names:
        raise LibraryError("ZIP 缺少 manifest.json 或 palette.json")
    manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=_unique_object)
    _check_metadata(manifest)
    required = ("pack_id", "prompt", "style", "perspective", "palette")
    if not isinstance(manifest, dict) or not all(
            isinstance(manifest.get(k), str) and manifest[k].strip() for k in required):
        raise LibraryError("manifest.json 套图元数据不完整")
    if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,254}", manifest["pack_id"]):
        raise LibraryError("无效的 pack_id")
    if manifest["perspective"] not in ("side_view", "top_down"):
        raise LibraryError("套图视角无效")
    slots = manifest.get("slots")
    if not isinstance(slots, dict) or not slots:
        raise LibraryError("manifest.json 缺少槽位")
    expected = {"manifest.json", "palette.json"}
    for key, slot in slots.items():
        path = f"assets/{key}.pixel.png"
        if (len(key) > 48 or not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", key)
                or not isinstance(slot, dict) or slot.get("path") != path):
            raise LibraryError("无效的槽位 ID 或 .pixel.png 路径")
        expected.add(path)
    if names != expected or manifest.get("palette_path") != "palette.json":
        raise LibraryError("ZIP 成员路径与 manifest.json 不符")
    return manifest


def _palette(archive, manifest):
    colors = json.loads(archive.read("palette.json"))
    if (not isinstance(colors, list) or not colors or colors != manifest.get("palette_colors")
            or not all(isinstance(c, str) and re.fullmatch(r"#?[a-fA-F0-9]{6}", c) for c in colors)):
        raise LibraryError("palette.json 色板格式错误或与清单不符")
    palette = [tuple(bytes.fromhex(c.lstrip("#"))) for c in colors]
    # Never pass an untrusted custom palette name to load_palette (it accepts file paths).
    name = manifest["palette"]
    if name in PALETTES and palette != load_palette(name):
        raise LibraryError("套图颜色与指定内置色板不符")
    return palette


def _asset(archive, manifest, key, slot, palette):
    old_kind, old_label, old_state = LEGACY.get(key, (None, None, None))
    kind = slot.get("kind", old_kind)
    label = slot.get("label", old_label)
    state = slot.get("state", old_state)
    if (kind not in ("background", "character", "prop")
            or state not in (("idle", "reaction") if kind == "character" else (None,))
            or not isinstance(label, str) or not label.strip()
            or not isinstance(slot.get("source"), dict)
            or not isinstance(slot.get("description", ""), str)):
        raise LibraryError("槽位类型、标签、状态或来源无效")

    qa = slot.get("qa")
    if not isinstance(qa, dict) or qa.get("passed") is not True:
        raise LibraryError("槽位缺少通过的 QA 报告")
    size, anchor = slot["logical_size"], slot["anchor"]
    w, h = size["width"], size["height"]
    if (not all(type(d) is int and 0 < d <= 512 for d in (w, h))
            or type(anchor["x"]) not in (int, float) or type(anchor["y"]) is not int
            or qa.get("logical_size") != size or qa.get("anchor") != anchor):
        raise LibraryError("槽位逻辑尺寸或锚点无效，与 QA 不符")

    png = archive.read(slot["path"])
    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
        if image.size != (w, h) or image.n_frames != 1:
            raise LibraryError("PNG 尺寸或帧数与清单不符")
        image.verify()
    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
        logical = image.convert("RGBA")
    preview = logical.resize((w * SCALE, h * SCALE), Image.Resampling.NEAREST)
    report = inspect_output(logical, preview, palette)
    if not report["passed"] or any(qa[k] != v for k, v in report.items() if k in qa):
        raise LibraryError("PNG 实际像素未通过 QA 复检或报告不符")

    return {
        "slot_id": key, "kind": kind, "label": label.strip(), "state": state,
        "logical_w": w, "logical_h": h, "anchor_x": anchor["x"], "anchor_y": anchor["y"],
        "sha256": hashlib.sha256(png).hexdigest(), "png": png,
        "semantic_text": semantic_text(manifest, key, slot),
        "source_json": slot["source"], "qa_json": qa,
    }


def read_pack(path) -> tuple[dict, list[dict]]:
    """Validate every member, including real pixel QA, without extracting the ZIP."""
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > 8 * MIB:
            raise LibraryError("套图 ZIP 不存在或超过 8 MiB")
        with ZipFile(path) as archive:
            manifest = _manifest(archive)
            palette = _palette(archive, manifest)
            assets = [_asset(archive, manifest, key, slot, palette)
                      for key, slot in manifest["slots"].items()]
        sizes = {(a["logical_w"], a["logical_h"]) for a in assets if a["kind"] == "background"}
        if "grid_preset" not in manifest:
            manifest["grid_preset"] = next((name for name, grid in GRID_PRESETS.items()
                                            if sizes == {grid["background"]}), None)
        if manifest["grid_preset"] not in GRID_PRESETS:
            raise LibraryError("缺少可识别的 grid_preset 或背景尺寸")
        if sizes and sizes != {GRID_PRESETS[manifest["grid_preset"]]["background"]}:
            raise LibraryError("背景尺寸与 grid_preset 不符")
        return manifest, assets
    except (OSError, BadZipFile, EOFError, RuntimeError, zlib.error, struct.error,
            Image.DecompressionBombError, SyntaxError, ValueError, TypeError,
            KeyError, IndexError, AttributeError, OverflowError):
        raise LibraryError("无法读取套图，请检查 ZIP、清单字段及 PNG 文件是否合法") from None
