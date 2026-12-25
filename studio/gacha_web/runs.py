"""Read Phase 2 files without modifying the stored selection."""

import json
import re
from pathlib import Path

from studio.style_pack import palette_id
from studio.pack_gen.service import PackError
from studio.pack_gen.slots import layout_for, normalize_slots, shadow_rows

SAFE_NAME = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")


def run_directory(runs: Path, run_id: str) -> Path:
    path = runs / run_id
    if runs.is_symlink() or not SAFE_NAME.fullmatch(run_id) or path.is_symlink() or not path.is_dir():
        raise FileNotFoundError
    return path


def safe_file(directory: Path, path: str, folder: str) -> Path:
    """Resolve only existing, direct children of the expected run subdirectory."""
    if not isinstance(path, str) or "\\" in path or "\0" in path:
        raise PackError("无效的批次文件路径")
    name = Path(path)
    if path != f"{folder}/{name.name}" or not SAFE_NAME.fullmatch(name.name):
        raise PackError("无效的批次文件路径")
    file = directory / name
    if file.parent.is_symlink() or file.is_symlink() or not file.is_file():
        raise PackError("批次文件缺失或路径无效")
    return file


def read_json(file):
    if file.is_symlink():
        raise PackError("批次文件不支持符号链接")
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PackError("批次数据格式错误")
    return data


def load_run(directory: Path) -> tuple[dict, dict]:
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        raise PackError("批次目录不支持符号链接")
    spec = read_json(directory / "pack-spec.json")
    meta = read_json(directory / "run-meta.json")
    if not isinstance(meta.get("candidates"), list):
        raise PackError("批次缺少候选记录")
    spec["slots"] = normalize_slots(spec.get("slots"))
    spec["layout"] = layout_for(spec)
    identity = palette_id(spec["palette"], spec["palette_colors"])
    if spec.get("palette_id", identity) != identity:
        raise PackError("批次色板指纹与颜色快照不符")
    spec["palette_id"] = identity
    return spec, meta


def candidates(spec, meta):
    """Expose only candidates belonging to this spec, without editing the run log."""
    ids = {slot["id"] for slot in spec["slots"]}
    return [e for e in meta["candidates"]
            if isinstance(e, dict) and isinstance(e.get("slot"), str) and e["slot"] in ids
            and type(e.get("index")) is int and e["index"] > 0]


def list_runs(runs):
    items = []
    if not runs.is_dir():
        return items
    for path in runs.iterdir():
        try:
            directory = run_directory(runs, path.name)
            spec, meta = load_run(directory)
            items.append({
                "run_id": path.name, "prompt": spec["prompt"],
                "started_at": meta.get("started_at"), "provider": meta["provider"],
                "count": len(candidates(spec, meta)), "status": meta.get("status", "completed"),
            })
        except (OSError, ValueError, KeyError, PackError):
            # An incomplete or damaged run should not hide the rest of the library.
            continue
    return sorted(items, key=lambda r: (r["started_at"] or "", r["run_id"]), reverse=True)


def candidate(spec, meta, slot, index):
    for entry in candidates(spec, meta):
        if entry["slot"] == slot and entry["index"] == index:
            return entry
    raise PackError("该槽位不存在指定的候选图")


def pixel_file(directory, entry):
    path = safe_file(directory, entry.get("pixel_path"), "candidates")
    if not path.name.endswith(".pixel.png"):
        raise PackError("候选文件类型无效")
    return path


def with_qa(directory, entry, *, grounded=False):
    pixel = pixel_file(directory, entry)
    report = safe_file(directory, entry.get("qa_path"), "candidates")
    if report.name != pixel.name.removesuffix(".pixel.png") + ".qa.json":
        raise PackError("候选图与质检报告不匹配")
    qa = read_json(report)
    if not isinstance(qa.get("passed"), bool) or not qa.get("logical_size"):
        raise PackError("质检报告不完整")
    url = f"/api/runs/{directory.name}/images/{entry['slot']}/{entry['index']}"
    return {"source_type": "generated", **entry, "qa": qa, "image_url": url,
            "shadow_rows": shadow_rows(qa) if grounded else []}


def detail(directory):
    spec, meta = load_run(directory)
    visible = []
    grounded = set(spec["layout"]["grounded"])
    for entry in candidates(spec, meta):
        try:
            visible.append(with_qa(directory, entry, grounded=entry["slot"] in grounded))
        except (PackError, OSError, ValueError, KeyError):
            visible.append({**entry, "qa": None, "image_url": None})
    if "grid_preset" not in spec and spec["layout"]["size"] == [240, 135]:
        spec["grid_preset"] = "crisp"
    return {"spec": spec, "meta": {**meta, "run_id": directory.name, "candidates": visible}}
