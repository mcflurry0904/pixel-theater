"""Append one candidate to an existing pack without changing its selections."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

import httpx

from studio.pack_gen.pipeline import elapsed, pixel_core, save_raw, write_json
from studio.pack_gen.providers import PROVIDERS, ImageRequest
from studio.pack_gen.service import PackError
from studio.pixel_core.core import PALETTES, load_palette

from .runs import SLOTS, candidate, load_run, safe_file


_locks = {}
_REFERENCE_DIRECTIVE = "Preserve the reference character's exact identity and outfit. Change the pose. "


def _idle_reference(directory, meta, idle_index):
    if idle_index is not None:
        chosen = candidate(meta, "character_idle", idle_index)
    else:
        idle = [c for c in meta["candidates"] if c["slot"] == "character_idle"]
        selected = meta.get("selected", {}).get("character_idle")
        chosen = next((c for c in idle if selected and c.get("pixel_path") == selected), None)
        if not chosen:
            chosen = next((c for c in idle if c.get("qa", {}).get("passed")), None)
    return safe_file(directory, chosen.get("raw_path"), "raw") if chosen else None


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
        for key in ("raw_path", "pixel_path", "preview_path", "qa_path"):
            target = directory / entry[key]
            if target.parent.is_symlink():
                raise PackError("无法写入符号链接目录")
            target.hardlink_to(stage / entry[key])
            rollback.callback(target.unlink, missing_ok=True)
        (stage / "run-meta.json").replace(directory / "run-meta.json")
        rollback.pop_all()


def reroll(directory: Path, slot_id: str, prompt: str | None, idle_index: int | None,
           client: httpx.Client) -> dict:
    """Serialize one run's read/modify/write cycle in the local server."""
    if slot_id not in SLOTS:
        raise PackError("未知槽位")
    directory = directory.resolve()
    with _locks.setdefault(directory, Lock()):
        spec, meta = load_run(directory)
        if meta.get("status") == "running":
            raise PackError("该批次仍在生成，请稍后重试")
        slot = next((s for s in spec["slots"] if s["id"] == slot_id), None)
        if not slot or meta["provider"] not in PROVIDERS:
            raise PackError("该批次缺少槽位或生图通道配置")
        size = slot.get("logical_size")
        if not isinstance(size, list) or len(size) != 2 or not all(type(n) is int and n > 0 for n in size):
            raise PackError("该槽位的逻辑尺寸无效")
        text = (slot["prompt"] if prompt is None else prompt).strip()
        if not text:
            raise PackError("提示词不能为空")
        provider = PROVIDERS[meta["provider"]](client)
        reference = None
        if slot_id == "character_reaction" and provider.supports_reference:
            reference = _idle_reference(directory, meta, idle_index)
            if reference and not text.startswith(_REFERENCE_DIRECTIVE):
                text = _REFERENCE_DIRECTIVE + text

        existing = meta["candidates"]
        index = _next_index(directory, existing, slot_id)
        seed = (meta.get("base_seed", 42) + len(existing)) % (2 ** 31)
        request = ImageRequest(text, tuple(size), seed, reference)
        start = monotonic()
        try:
            with TemporaryDirectory(dir=directory, prefix=".reroll-") as temp:
                stage = Path(temp)
                (stage / "raw").mkdir()
                palette = spec["palette"]
                if palette not in PALETTES:
                    # Only use the original color snapshot. Never read an arbitrary
                    # path from the prompt, the browser, or an imported spec.
                    write_json(stage / "palette.json", spec["palette_colors"])
                    palette = str(stage / "palette.json")
                    load_palette(palette)

                result = provider.generate(request)
                generation_seconds = elapsed(start)
                raw = save_raw(stage, f"{slot_id}_{index:02d}", result.content)
                entry = {
                    "slot": slot_id, "index": index, "provider": meta["provider"],
                    "model": result.model, "prompt": text, "requested_seed": seed,
                    "seed": result.seed, "raw_path": raw.relative_to(stage).as_posix(),
                    "reference_path": reference.relative_to(directory).as_posix() if reference else None,
                    "generation_seconds": generation_seconds,
                    **pixel_core(stage, raw, slot, palette),
                    "elapsed_seconds": elapsed(start),
                }
                _publish(directory, stage, meta, entry)
                return entry
        except (OSError, ValueError, KeyError) as exc:
            raise PackError("重抽失败，请检查批次文件、色板和目录写入权限") from exc
