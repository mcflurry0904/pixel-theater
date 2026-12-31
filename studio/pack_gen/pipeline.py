"""Production from an explicit order. Planning, inventory and generation are optional."""

import json
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw

from studio.pixel_core.core import SCALE
from . import inventory
from .media import certify, import_png, local_file, pixel_core, sha256
from .orders import colab_request_fields, compile_order
from .providers import PROVIDERS, ImageRequest
from .service import PackError
from .slots import layout_for, shadow_rows

STUDIO = Path(__file__).resolve().parents[1]
REFERENCE_DIRECTIVE = "Preserve the reference character's exact identity and outfit. Change the pose. "


def write_json(path, document):
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def elapsed(start):
    return round(monotonic() - start, 3)


def new_run(runs):
    runs = Path(runs).absolute()
    if any(p.is_symlink() for p in (runs, *runs.parents)):
        raise PackError("批次目录不能为符号链接")
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    directory = runs / name
    directory.mkdir(parents=True)
    return directory


def composite(directory, selected, layout, *, shadows=True):
    bg = layout["background"]
    if bg:
        with Image.open(directory / selected[bg]["pixel_path"]) as image:
            scene = image.convert("RGBA")
    else:
        scene = Image.new("RGBA", tuple(layout["size"]))
    if bg and shadows:
        # Paint all contact shadows beneath every sprite. The source files and
        # their binary alpha never contain this display-only translucent layer.
        shade = Image.new("RGBA", scene.size)
        draw = ImageDraw.Draw(shade)
        for key in layout.get("grounded", ()):
            foot = layout["positions"][key]
            for dx, dy, width in shadow_rows(selected[key]["qa"]):
                x, y = foot["x"] + dx, foot["y"] + dy
                draw.line((x, y, x + width - 1, y), fill="#14122850")
        scene.alpha_composite(shade)
    for key in layout["draw_order"]:
        if key == bg:
            continue
        entry = selected[key]
        point = layout["positions"][key]
        anchor = entry["qa"]["anchor"]
        x = round(point["x"] - anchor["x"])
        y = round(point["y"] - anchor["y"])
        with Image.open(directory / entry["pixel_path"]) as sprite:
            left, top = max(0, -x), max(0, -y)
            right, bottom = min(sprite.width, scene.width - x), min(sprite.height, scene.height - y)
            if left < right and top < bottom:
                scene.alpha_composite(sprite, dest=(x + left, y + top), source=(left, top, right, bottom))
    preview = scene.resize((scene.width * SCALE, scene.height * SCALE), Image.Resampling.NEAREST)
    with (directory / "composite_preview8x.png").open("xb") as out:
        preview.save(out, format="PNG")


def lock_master(meta, layout, entry):
    key = entry["slot"]
    if layout["masters"].get(key) == key and entry["qa"]["passed"]:
        meta.setdefault("master_references", {}).setdefault(key, {
            field: entry[field] for field in ("slot", "index", "raw_path", "source_sha256")
        })


def master_path(directory, meta, layout, key):
    master = layout["masters"].get(key)
    if not master or key == master:
        return None
    lock = meta.get("master_references", {}).get(master)
    if not lock:
        raise PackError(f"角色主槽 {master} 尚无合格基准图，已停止派生")
    raw = lock["raw_path"]
    if raw != "raw/" + Path(raw).name or Path(raw).suffix not in (".png", ".jpg", ".jpeg"):
        raise PackError("主参考图路径无效")
    path = local_file(directory / raw)
    if sha256(path.read_bytes()) != lock["source_sha256"]:
        raise PackError("主参考图校验失败，已停止派生")
    return path


def generate(provider, directory, entry, slot, prompt, seed, reference, *, spec=None):
    if reference and not provider.supports_reference:
        raise PackError("该通道不支持主参考图派生，请使用 volc 或 colab")
    if reference:
        entry["reference_sha256"] = sha256(reference.read_bytes())
    negative_prompt = None
    bg_color = None
    if getattr(provider, "compact_prompt", False):
        spec = spec or {}
        prompt, negative_prompt, bg_color = colab_request_fields(
            slot,
            art=spec.get("art_direction", ""),
            perspective=spec.get("perspective", "side_view"),
            scene=spec.get("scene_context", ""),
            custom_prompt=prompt if prompt != slot.get("prompt") else None,
            has_reference=reference is not None,
        )
    elif reference and not prompt.startswith(REFERENCE_DIRECTIVE):
        prompt = REFERENCE_DIRECTIVE + prompt
    entry.update(prompt=prompt, requested_seed=seed, source_type="generated",
                 reference_path=reference.relative_to(directory).as_posix() if reference else None)
    start = monotonic()
    result = provider.generate(ImageRequest(
        prompt, tuple(slot["logical_size"]), seed, reference,
        negative_prompt=negative_prompt, bg_color=bg_color,
    ))
    entry.update(model=result.model, seed=result.seed, generation_seconds=elapsed(start))
    return result.content


def schedule(spec, masters, imports, *, import_only, reuse_library, reuse_only, reuse_threshold,
             budget, max_lookups):
    """Resolve every source and enforce total cost before starting a single paid image."""
    tasks = {s["id"]: [] for s in spec["slots"]}
    for key, source in imports:
        if key not in tasks:
            raise PackError(f"未找到导入槽位 {key}")
        tasks[key].append(("imported", source))
    if (reuse_library or reuse_only) and sum(not todo for todo in tasks.values()) > max_lookups:
        raise PackError(f"查库次数超过上限 {max_lookups}，未调用检索或生图")
    count = 0
    for slot in spec["slots"]:
        key = slot["id"]
        if tasks[key] or import_only:
            continue
        if reuse_library or reuse_only:
            hits = inventory.lookup(spec, slot, reuse_threshold, spec["candidates"])
            master = masters.get(key)
            if master and key != master:
                # Do not silently substitute a similar actor from an unrelated pack.
                origin, first = tasks[master][0]
                same_pack = first.get("pack_id") if origin == "library" else None
                hits = [h for h in hits if same_pack and h.get("pack_id") == same_pack]
            tasks[key].extend(("library", hit) for hit in hits)
        if not tasks[key]:
            if reuse_only:
                raise PackError(f"{key} 没有达到阈值的库中素材，未调用生图")
            ImageRequest("", tuple(slot["logical_size"]), 0).render_size()
            tasks[key] = [("generated", None)] * spec["candidates"]
            count += spec["candidates"]
            if count > budget:
                raise PackError(f"订单至少需生成 {count} 张，超过预算上限 {budget}，未调用生图")
    return tasks, count


def produce(order, *, runs=STUDIO / "runs", provider="volc", candidates=None, seed=42, budget=40,
            imports=(), import_only=False, reuse_library=False, reuse_only=False,
            reuse_threshold=.88, max_lookups=128, client=None, progress=None, planner_model=None):
    """Produce one immutable batch. imports accepts (slot_id, local path or ZIP!member) pairs."""
    spec = compile_order(order, candidates=candidates)
    if (not isinstance(provider, str) or provider not in PROVIDERS or type(budget) is not int or budget < 0
            or type(max_lookups) is not int or max_lookups < 0
            or type(seed) is not int or not 0 <= seed < 2**31
            or type(reuse_threshold) not in (int, float) or not 0 <= reuse_threshold <= 1
            or any(type(flag) is not bool for flag in (import_only, reuse_library, reuse_only))
            or (import_only and (reuse_library or reuse_only))):
        raise PackError("通道、预算、种子或复用参数无效")
    layout = layout_for(spec)
    tasks, count = schedule(spec, layout["masters"], imports, import_only=import_only,
                            reuse_library=reuse_library, reuse_only=reuse_only,
                            reuse_threshold=reuse_threshold, budget=budget, max_lookups=max_lookups)
    legacy = bool(planner_model and "appearance_anchor" in order)
    if legacy:
        spec["reference_mode"] = "selection"
    if not legacy and not PROVIDERS[provider].supports_reference and any(
            master != key and any(t == "generated" for t, _ in tasks[key])
            for key, master in layout["masters"].items()):
        raise PackError("多状态角色需要主参考图，请使用 volc 或 colab")
    start = monotonic()
    directory = new_run(runs)
    meta = dict(run_id=directory.name, started_at=datetime.now(timezone.utc).isoformat(),
                status="running", provider=provider, planner_model=planner_model,
                prompt=spec["prompt"], base_seed=seed, candidates=[], master_references={},
                budget=budget, planned_images=count)
    write_json(directory / "order.json", dict(order, candidates=spec["candidates"]))
    write_json(directory / "pack-spec.json", spec)
    if spec["palette"] == "palette.json":
        write_json(directory / "palette.json", spec["palette_colors"])
    (directory / "raw").mkdir()
    (directory / "candidates").mkdir()
    write_json(directory / "run-meta.json", meta)
    selected = {}
    checkpoint = monotonic()
    try:
        with (nullcontext(client) if client or not count else httpx.Client(timeout=180)) as http:
            channel = PROVIDERS[provider](http) if count else None
            for slot in spec["slots"]:
                key = slot["id"]
                todo = tasks[key]
                passed = 0
                if progress:
                    progress(directory.name, key, 0, len(todo), 0)
                for index, (source, value) in enumerate(todo, 1):
                    tick = monotonic()
                    entry = dict(slot=key, index=index, source_type=source)
                    meta["candidates"].append(entry)
                    size = None
                    if source == "generated":
                        entry["provider"] = provider
                        ref = master_path(directory, meta, layout, key) if channel.supports_reference else None
                        content = generate(channel, directory, entry, slot, slot["prompt"],
                                           (seed + len(meta["candidates"]) - 1) % 2**31, ref, spec=spec)
                    elif source == "imported":
                        entry["filename"] = Path(str(value).split("!")[-1]).name
                        content = import_png(value)
                    else:
                        entry.update(asset_id=value["asset_id"], similarity=value["similarity"],
                                     source_pack_id=value.get("pack_id"), source_slot_id=value.get("slot_id"))
                        content, size = inventory.pull(spec, slot, entry["asset_id"])
                    certify(directory, slot, spec, entry, content, size, processor=pixel_core)
                    entry["elapsed_seconds"] = elapsed(tick)
                    if entry["qa"]["passed"]:
                        selected.setdefault(key, entry)
                        passed += 1
                        lock_master(meta, layout, entry)
                    # Persist every paid result. Throttle full-log rewrites on bulk imports.
                    if source == "generated" or monotonic() - checkpoint >= 2:
                        write_json(directory / "run-meta.json", meta)
                        checkpoint = monotonic()
                    if progress:
                        progress(directory.name, key, index, len(todo), passed)
        missing = [k for k in tasks if k not in selected]
        meta["selected"] = {k: v["pixel_path"] for k, v in selected.items()}
        if missing and not import_only:
            message = "以下槽位无合格候选，无法合成预览：" + ", ".join(missing)
            if any(e["slot"] in missing and e["qa"].get("cutout_warning") for e in meta["candidates"]):
                message += "。前景透明区域不足或四边被占满，请检查幕布或开启主体分割后重试"
            raise PackError(message)
        if not missing:
            composite(directory, selected, layout)
            meta["composite_path"] = "composite_preview8x.png"
        meta["status"] = "completed" if not missing else "draft"
        return directory
    except Exception as exc:
        meta.update(status="failed", error=str(exc) if isinstance(exc, PackError) else "生产失败，请检查输入与服务")
        raise
    finally:
        meta["elapsed_seconds"] = elapsed(start)
        write_json(directory / "run-meta.json", meta)


def run(args, client, runs=STUDIO / "runs"):
    """Original command adapter; structured orders never call the planner."""
    from .inputs import read_order
    from .planner import planner_model as model
    order = read_order(args, client)
    if getattr(args, "plan_only", False):
        directory = new_run(runs)
        write_json(directory / "order.json", order)
        return directory
    options = {key: getattr(args, key) for key in (
        "provider", "seed", "budget", "imports", "import_only", "reuse_library",
        "reuse_only", "reuse_threshold", "max_lookups") if hasattr(args, key)}
    return produce(order, runs=runs, client=client, planner_model=model() if args.prompt else None, **options)
