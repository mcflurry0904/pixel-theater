"""Immutable selection snapshots, portable packs and engine sprite atlases."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

from studio.pack_gen.inventory import criteria
from studio.pack_gen.media import rgb_palette
from studio.pack_gen.service import PackError
from studio.pack_gen.slots import validate_size
from studio.pixel_core.core import SCALE, tile_check, verify_files
from studio.pixel_core.sheets import build_sheet
from studio.style_pack import GRID_PRESETS

from .runs import SAFE_NAME, candidates, load_run, pixel_file, safe_file, with_qa

SOURCE_FIELDS = (
    "index", "provider", "model", "prompt", "seed", "requested_seed",
    "generation_seconds", "elapsed_seconds", "source_type", "source_name",
    "filename", "asset_id", "similarity", "warnings",
    "source_asset_id", "source_pack_id", "source_slot_id", "source_sha256",
    "parent_index", "parent_sha256", "target_size", "reference_path", "reference_sha256",
)
SLOT_FIELDS = ("kind", "label", "description", "group", "state", "frame", "frame_count", "appearance",
               "summary", "require_cutout", "keep_main_component", "segment")


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _snapshot(directory, raw, slot, assets, palette):
    """Certify the exact bytes to be archived, independently of mutable run paths."""
    if not raw:
        raise PackError("该槽位不存在指定的候选图")
    entry = with_qa(directory, raw)
    qa = entry["qa"]
    if qa["passed"] is not True or raw.get("qa", qa) != qa:
        raise PackError("候选图质检失败或批次报告不一致")
    pixel = pixel_file(directory, entry)
    preview = safe_file(directory, entry.get("preview_path"), "candidates")
    if preview.name != pixel.name.removesuffix(".pixel.png") + ".preview8x.png":
        raise PackError("候选与预览路径不匹配")
    saved = assets / f"{slot['id']}.pixel.png"
    enlarged = assets / "preview8x.png"
    try:
        for path, target, scale, field in ((pixel, saved, 1, "pixel_sha256"),
                                           (preview, enlarged, SCALE, "preview_sha256")):
            if path.stat().st_size > scale**2 * 2 * 1024**2:
                raise PackError("候选图或预览超出大小限制")
            target.write_bytes(path.read_bytes())
            if field in entry and entry[field] != _digest(target):
                raise PackError("候选图或预览的 SHA-256 与批次记录不符")
            with Image.open(target, formats=["PNG"]) as image:
                if max(image.size) > 512 * scale:
                    raise PackError("候选图或预览超出逻辑尺寸限制")
        # Old batches do not require cutouts retroactively, but their new
        # rerolls carry the stricter contract on the individual QA report.
        cutout = slot.get("require_cutout") is True or qa.get("require_cutout") is True
        actual = verify_files(saved, enlarged, palette, require_cutout=cutout)
        if slot["kind"] == "tile":
            with Image.open(saved) as frame:
                actual["tile"] = tile_check(frame)
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise PackError("无法复检候选图或预览") from None
    enlarged.unlink()
    if not actual["passed"] or any(qa.get(k) != v for k, v in actual.items()):
        raise PackError("候选图或预览未通过落盘 QA 复检")
    if "target_size" in entry:
        grid = validate_size(entry["target_size"])
        size = [actual["logical_size"][k] for k in ("width", "height")]
        if any(n > limit for n, limit in zip(size, grid)) or (slot["kind"] == "background" and size != grid):
            raise PackError("重设的网格尺寸与候选图不一致")
    return saved, qa


def _selection(directory, selected, positions, stage):
    spec, meta = load_run(directory)
    layout = spec["layout"]
    if (not isinstance(selected, dict) or not isinstance(positions, dict)
            or set(selected) != set(layout["draw_order"])
            or not set(positions).issubset(layout["positions"])
            or any(type(i) is not int or i < 1 for i in selected.values())
            or any(not isinstance(p, dict) or set(p) != {"x", "y"}
                   or any(type(v) is not int for v in p.values()) for p in positions.values())):
        raise PackError("请为每个槽位各选一张候选图，并仅调整前景整数坐标")
    palette = rgb_palette(spec)
    canvas = layout["size"]
    if layout["background"] is None and spec.get("grid_preset") in GRID_PRESETS:
        canvas = GRID_PRESETS[spec["grid_preset"]]["background"]
    manifest = {
        "run_id": directory.name, "prompt": spec["prompt"], "style": spec["style"],
        "perspective": spec["perspective"], "palette": spec["palette"], "palette_id": spec["palette_id"],
        "palette_colors": spec["palette_colors"], "palette_path": "palette.json",
        "position_space": "bottom anchor in logical pixels from top left, +x right, +y down",
        "canvas_size": dict(zip(("width", "height"), canvas)),
        "background": layout["background"], "draw_order": layout["draw_order"], "slots": {},
    }
    for key in ("order_version", "grid_preset", "style_pack", "art_direction", "scene_context"):
        if key in spec:
            manifest[key] = spec[key]
    assets = stage / "assets"
    assets.mkdir()
    choices = {(e["slot"], e["index"]): e for e in candidates(spec, meta)}
    for slot in spec["slots"]:
        key = slot["id"]
        entry = choices.get((key, selected[key]))
        image, qa = _snapshot(directory, entry, slot, assets, palette)
        source = {k: entry[k] for k in SOURCE_FIELDS if k in entry}
        if "asset_id" in source:
            source.setdefault("source_asset_id", source["asset_id"])
        if source.setdefault("source_type", "generated") == "generated" and "provider" in meta:
            source.setdefault("provider", meta["provider"])
        position = (qa["anchor"] if key == layout["background"]
                    else positions.get(key, layout["positions"][key]))
        manifest["slots"][key] = {
            **{k: slot[k] for k in SLOT_FIELDS if k in slot},
            "path": f"assets/{image.name}", "sha256": _digest(image),
            "logical_size": qa["logical_size"], "anchor": qa["anchor"],
            "position": {"x": position["x"], "y": position["y"]}, "source": source, "qa": qa,
        }
    bg = layout["background"]
    if bg and "target_size" in manifest["slots"][bg]["source"]:
        # The selected background is the canvas. Only default positions move
        # with it; explicit coordinates already belong to the new grid.
        canvas = manifest["slots"][bg]["logical_size"]
        manifest["canvas_size"] = canvas
        width, height = layout["size"]
        for key, point in layout["positions"].items():
            if key not in positions:
                manifest["slots"][key]["position"] = {
                    "x": round(point["x"] * canvas["width"] / width),
                    "y": round(point["y"] * canvas["height"] / height),
                }
        # Legacy orders had fixed background grids. Export a v2 custom
        # dimension without migrating the original run or changing its style.
        manifest["order_version"] = 2
        if "grid_preset" not in manifest:
            background = next(s for s in spec["slots"] if s["id"] == bg)
            manifest["grid_preset"] = criteria(spec, background)["grid_preset"]
    return manifest, palette


def _atlas(stage, manifest, palette):
    slots = manifest.pop("slots")
    paths = [stage / slot["path"] for slot in slots.values()]
    result = build_sheet(paths, stage, palette, names=list(slots))
    for frame in result["frames"]:
        slot = slots[frame["name"]]
        frame.update({k: v for k, v in slot.items() if k != "path"})
    manifest.update(result, image_sha256=_digest(stage / "spritesheet.png"))


def _publish(directory, selected, positions, *, sheet):
    directory = Path(directory)
    output = directory / "export"
    if not SAFE_NAME.fullmatch(directory.name) or any(p.is_symlink() for p in (output, *output.parents)):
        raise PackError("批次或导出目录不安全")
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        document, palette = _selection(directory, selected, positions, stage)
        if sheet:
            _atlas(stage, document, palette)
            members = ["spritesheet.png"]
            index = "atlas.json"
        else:
            members = [v["path"] for v in document["slots"].values()]
            index = "manifest.json"
        # Every image digest is in the document. Same selection, layout and
        # provenance produce identical IDs and byte-for-byte deterministic ZIPs.
        digest = hashlib.sha256(_json(document)).hexdigest()
        document["pack_id"] = f"{directory.name[:128]}_{digest}"
        (stage / index).write_bytes(_json(document))
        (stage / "palette.json").write_bytes(_json(document["palette_colors"]))
        archive = stage / "bundle.zip"
        with ZipFile(archive, "x") as z:
            for name in [*members, "palette.json", index]:
                z.writestr(ZipInfo(name), (stage / name).read_bytes(), compress_type=ZIP_DEFLATED)
        suffix = ".atlas.zip" if sheet else ".zip"
        destination = output / (document["pack_id"] + suffix)
        # Atomic no-replace publication even across workers. Compare every byte,
        # including the manifest and images, before serving an existing archive.
        try:
            os.link(archive, destination)
        except FileExistsError:
            if destination.is_symlink() or not destination.is_file() or _digest(archive) != _digest(destination):
                raise PackError("已有导出文件被修改或不安全，已拒绝覆盖") from None
        return destination


def pack(directory, selected, positions):
    return _publish(directory, selected, positions, sheet=False)


def atlas(directory, selected, positions):
    return _publish(directory, selected, positions, sheet=True)


def default_selection(directory):
    spec, meta = load_run(Path(directory))
    by_slot = {}
    for entry in candidates(spec, meta):
        by_slot.setdefault(entry["slot"], []).append(entry)
    recorded = meta.get("selected") or {}
    chosen = {}
    for slot in spec["slots"]:
        key = slot["id"]
        entries = by_slot.get(key, [])
        pick = next((e for e in entries if e.get("pixel_path") == recorded.get(key)), None)
        if pick is None:
            pick = next((e for e in entries if (e.get("qa") or {}).get("passed")), None)
        if pick is None:
            raise PackError(f"槽位 {key} 没有合格候选图")
        chosen[key] = pick["index"]
    return chosen


def export_dir(directory, out_dir, selected=None, positions=None, *, sheet=False, force=False):
    import shutil

    directory = Path(directory)
    target = Path(out_dir)
    if any(p.is_symlink() for p in (target, *target.parents)):
        raise PackError("导出目标目录不能为符号链接")
    if target.exists() and any(target.iterdir()) and not force:
        raise PackError("导出目标目录非空，请另选目录或指定 --force")
    if selected is None:
        selected = default_selection(directory)
    positions = {} if positions is None else positions
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)
        document, palette = _selection(directory, selected, positions, stage)
        if sheet:
            _atlas(stage, document, palette)
            members = ["spritesheet.png"]
            index = "atlas.json"
        else:
            members = [v["path"] for v in document["slots"].values()]
            index = "manifest.json"
        digest = hashlib.sha256(_json(document)).hexdigest()
        document["pack_id"] = f"{directory.name[:128]}_{digest}"
        (stage / index).write_bytes(_json(document))
        (stage / "palette.json").write_bytes(_json(document["palette_colors"]))
        target.mkdir(parents=True, exist_ok=True)
        for name in [*members, "palette.json", index]:
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(stage / name, dest)
    return target


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(prog="python -m studio.gacha_web.export", description="无头导出素材包")
    parser.add_argument("run", help="批次 ID 或批次目录路径")
    parser.add_argument("--runs", type=Path, default=Path(__file__).resolve().parents[1] / "runs")
    parser.add_argument("--out-dir", type=Path, help="解包导出目标目录")
    parser.add_argument("--zip", action="store_true", help="输出 ZIP 压缩包")
    parser.add_argument("--atlas", action="store_true", help="导出精灵图集")
    parser.add_argument("--select", action="append", default=[], metavar="SLOT=INDEX")
    parser.add_argument("--force", action="store_true", help="允许写入非空目标目录")
    args = parser.parse_args(argv)

    run_path = Path(args.run)
    directory = run_path if run_path.is_dir() else args.runs / args.run
    if not directory.is_dir():
        raise SystemExit(f"export: 找不到批次 {directory}")
    selected = default_selection(directory)
    for item in args.select:
        key, sep, idx = item.partition("=")
        if not sep or not key or not idx.isdigit() or int(idx) < 1:
            raise SystemExit("export: --select 格式应为 SLOT=INDEX（正整数）")
        selected[key] = int(idx)
    if args.zip:
        result = _publish(directory, selected, {}, sheet=args.atlas)
    else:
        dest = args.out_dir or (directory / "export" / ("atlas" if args.atlas else "pack"))
        result = export_dir(directory, dest, selected, {}, sheet=args.atlas, force=args.force)
    print(result)


if __name__ == "__main__":
    main()
