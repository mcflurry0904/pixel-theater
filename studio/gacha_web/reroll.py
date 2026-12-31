"""Append one candidate to an existing pack without changing its selections."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

import httpx

from studio.pack_gen import inventory
from studio.pack_gen.media import MAX_IMAGE_BYTES, certify, sha256
from studio.pack_gen.pipeline import elapsed, generate, lock_master, master_path, write_json
from studio.pack_gen.providers import PROVIDERS
from studio.pack_gen.service import PackError
from studio.pack_gen.slots import validate_size
from PIL import Image

from .runs import candidate, candidates, load_run, pixel_file, safe_file, with_qa


_locks = {}


def _idle_reference(directory, spec, meta, idle_index):
    idle_id = spec["layout"]["idle"]
    if idle_index is not None:
        chosen = candidate(spec, meta, idle_id, idle_index)
    else:
        idle = [c for c in candidates(spec, meta) if c["slot"] == idle_id]
        selected = meta.get("selected", {}).get(idle_id)
        chosen = next((c for c in idle if selected and c.get("pixel_path") == selected), None)
        if not chosen:
            chosen = next((c for c in idle if (c.get("qa") or {}).get("passed")), None)
    if not chosen:
        return None
    path = safe_file(directory, chosen.get("raw_path"), "raw")
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        raise PackError("待机原图必须是 PNG 或 JPEG")
    return path


def _next_index(directory, entries, slot_id):
    index = max((c["index"] for c in entries if c["slot"] == slot_id), default=0) + 1
    occupied = set()
    for folder in (directory / "raw", directory / "candidates"):
        if folder.is_symlink() or not folder.is_dir():
            raise PackError("批次原图或候选目录无效")
        occupied.update(p.name.partition(".")[0] for p in folder.glob(f"{slot_id}_*"))
    while f"{slot_id}_{index:02d}" in occupied:
        index += 1
    return index


def _publish(directory, stage, meta, entry):
    # Create fresh links only. Never overwrite assets, even if a previous
    # interrupted process left files behind without a metadata entry.
    meta["candidates"].append(entry)
    write_json(stage / "run-meta.json", meta)
    with ExitStack() as rollback:
        # Re-pixelized candidates share their parent's immutable raw file.
        keys = ("pixel_path", "preview_path", "qa_path")
        if entry["source_type"] != "resized":
            keys = ("raw_path", *keys)
        for key in keys:
            target = directory / entry[key]
            if target.parent.is_symlink():
                raise PackError("无法写入符号链接目录")
            target.hardlink_to(stage / entry[key])
            rollback.callback(target.unlink, missing_ok=True)
        (stage / "run-meta.json").replace(directory / "run-meta.json")
        rollback.pop_all()


def _raw_bytes(directory, parent):
    path = safe_file(directory, parent.get("raw_path"), "raw")
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        raise PackError("改尺寸需要 PNG 或 JPEG 原图")
    with path.open("rb") as stream:
        content = stream.read(MAX_IMAGE_BYTES + 1)
    if len(content) > MAX_IMAGE_BYTES:
        raise PackError("原图超过 24 MiB")
    # Early five-slot runs did not record a source digest.
    if "source_sha256" in parent and sha256(content) != parent["source_sha256"]:
        raise PackError("原图 SHA-256 与批次记录不符，已停止改尺寸")
    return content


def _master_override(directory, spec, meta, layout, slot_id, idle_index):
    master = layout["masters"].get(slot_id)
    if not master or slot_id == master:
        return None
    chosen = candidate(spec, meta, master, idle_index)
    if (chosen.get("qa") or {}).get("passed") is not True:
        raise PackError(f"主槽 {master} 的第 {idle_index} 张候选未通过质检")
    raw = chosen.get("raw_path")
    path = safe_file(directory, raw, "raw")
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        raise PackError("主参考图必须是 PNG 或 JPEG")
    if "source_sha256" in chosen and sha256(path.read_bytes()) != chosen["source_sha256"]:
        raise PackError("主参考图校验失败，已停止派生")
    return path


def append_candidate(directory, slot_id, source, *, png=None, index=None, asset_id=None, target_size=None,
                     client=None, prompt=None, idle_index=None, provider=None):
    """One serialization point for all append operations; originals stay immutable."""
    with _locks.setdefault(directory, Lock()):
        spec, meta = load_run(directory)
        if meta.get("status") == "running":
            raise PackError("该批次仍在生成，请稍后重试")
        slot = next((s for s in spec["slots"] if s["id"] == slot_id), None)
        if slot is None:
            raise PackError("未知槽位")
        number = _next_index(directory, candidates(spec, meta), slot_id)
        entry = dict(slot=slot_id, index=number, source_type=source)
        start = monotonic()
        size = None
        if source == "generated":
            chosen_provider = provider or meta.get("provider")
            if chosen_provider not in PROVIDERS:
                raise PackError("该批次缺少生图通道配置")
            text = (slot["prompt"] if prompt is None else prompt).strip()
            if not text:
                raise PackError("提示词不能为空")
            entry["provider"] = chosen_provider
            channel = PROVIDERS[chosen_provider](client)
            layout = spec["layout"]
            ref = None
            if spec.get("order_version") == 2 and spec.get("reference_mode") != "selection":
                if idle_index is not None:
                    ref = _master_override(directory, spec, meta, layout, slot_id, idle_index)
                else:
                    ref = master_path(directory, meta, layout, slot_id)
            elif slot_id == layout["reaction"] and channel.supports_reference:
                ref = _idle_reference(directory, spec, meta, idle_index)
            seed = (meta.get("base_seed", 42) + len(meta["candidates"])) % 2**31
            png = generate(channel, directory, entry, slot, text, seed, ref, spec=spec)
        elif source == "resized":
            parent = candidate(spec, meta, slot_id, index)
            slot = dict(slot, logical_size=validate_size(target_size))
            png = _raw_bytes(directory, parent)
            entry.update(parent_index=index, target_size=target_size)
            if parent.get("prompt"):
                entry["prompt"] = parent["prompt"]
        elif source == "edited":
            parent = candidate(spec, meta, slot_id, index)
            original = pixel_file(directory, parent)
            digest = sha256(original.read_bytes())
            if parent.get("pixel_sha256", digest) != digest:
                raise PackError("原候选图已变动，请检查批次")
            with Image.open(original, formats=["PNG"]) as image:
                size = image.size
            bounds = validate_size(parent.get("target_size", slot["logical_size"]))
            if any(n > bound for n, bound in zip(size, bounds)):
                raise PackError("原候选逻辑尺寸超出槽位范围")
            entry.update(parent_index=index, parent_sha256=digest)
            if "target_size" in parent:
                entry["target_size"] = bounds
        elif source == "library":
            png, size = inventory.pull(spec, slot, asset_id)
            entry["asset_id"] = asset_id
        elif source != "imported":
            raise PackError("未知候选来源")
        with TemporaryDirectory(dir=directory, prefix=".candidate-") as temp:
            stage = Path(temp)
            (stage / "raw").mkdir()
            certify(stage, slot, spec, entry, png, size)
            if source == "resized":
                # certify processed a validated snapshot in the temporary
                # directory. Publish only its pixel, preview and QA artifacts.
                entry.update(raw_path=parent["raw_path"], parent_sha256=entry["source_sha256"])
            entry["elapsed_seconds"] = elapsed(start)
            lock_master(meta, spec["layout"], entry)
            if meta.get("status") == "draft" and entry["qa"]["passed"]:
                ready = {e["slot"] for e in candidates(spec, meta) if (e.get("qa") or {}).get("passed")}
                if len(ready | {slot_id}) == len(spec["slots"]):
                    meta["status"] = "completed"
            _publish(directory, stage, meta, entry)
        return with_qa(directory, entry, grounded=slot_id in spec["layout"]["grounded"])


def reroll(directory: Path, slot_id: str, prompt: str | None, idle_index: int | None,
           client: httpx.Client, provider: str | None = None) -> dict:
    return append_candidate(directory, slot_id, "generated", client=client,
                            prompt=prompt, idle_index=idle_index, provider=provider)
