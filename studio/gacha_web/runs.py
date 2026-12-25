"""Read Phase 2 files without modifying the stored selection."""

import json
import re
from pathlib import Path

from studio.pack_gen.service import PackError

SLOTS = ("background", "character_idle", "character_reaction", "prop_1", "prop_2")
RUN_ID = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")


def run_directory(runs: Path, run_id: str) -> Path:
    path = runs / run_id
    if not RUN_ID.fullmatch(run_id) or path.is_symlink() or not path.is_dir():
        raise FileNotFoundError
    return path


def safe_file(directory: Path, path: str, folder: str) -> Path:
    """Resolve only existing, direct children of the expected run subdirectory."""
    if not isinstance(path, str) or "\\" in path or "\0" in path:
        raise PackError("无效的批次文件路径")
    name = Path(path)
    if len(name.parts) != 2 or name.parts[0] != folder or name.name == "..":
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
    spec = read_json(directory / "pack-spec.json")
    meta = read_json(directory / "run-meta.json")
    if not isinstance(meta.get("candidates"), list) or not isinstance(spec.get("slots"), list):
        raise PackError("批次缺少槽位或候选记录")
    return spec, meta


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
                "count": len(meta["candidates"]), "status": meta.get("status", "completed"),
            })
        except (OSError, ValueError, KeyError, PackError):
            # An incomplete or damaged run should not hide the rest of the library.
            continue
    return sorted(items, key=lambda r: (r["started_at"] or "", r["run_id"]), reverse=True)


def candidate(meta, slot, index):
    for entry in meta["candidates"]:
        if slot in SLOTS and entry.get("slot") == slot and entry.get("index") == index:
            return entry
    raise PackError("该槽位不存在指定的候选图")


def pixel_file(directory, entry):
    path = safe_file(directory, entry.get("pixel_path"), "candidates")
    if not path.name.endswith(".pixel.png"):
        raise PackError("候选文件类型无效")
    return path


def with_qa(directory, entry):
    pixel = pixel_file(directory, entry)
    report = safe_file(directory, entry.get("qa_path"), "candidates")
    if report.name != pixel.name.removesuffix(".pixel.png") + ".qa.json":
        raise PackError("候选图与质检报告不匹配")
    qa = read_json(report)
    if not isinstance(qa.get("passed"), bool) or not qa.get("logical_size"):
        raise PackError("质检报告不完整")
    url = f"/api/runs/{directory.name}/images/{entry['slot']}/{entry['index']}"
    return {**entry, "qa": qa, "image_url": url}


def detail(directory):
    spec, meta = load_run(directory)
    visible = []
    for entry in meta["candidates"]:
        if entry.get("slot") not in SLOTS:
            continue
        try:
            visible.append(with_qa(directory, entry))
        except (PackError, OSError, ValueError, KeyError):
            visible.append({**entry, "qa": None, "image_url": None})
    return {"spec": spec, "meta": {**meta, "run_id": directory.name, "candidates": visible}}
