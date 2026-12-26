"""Read-only contract check against the visual pack exporter, without importing it."""

import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from . import simulator, validator

_HERE = Path(__file__).resolve().parent
_MAX_MANIFEST = 4 * 1024 * 1024


def _require(ok, message):
    if not ok:
        raise AssertionError(message)


def _fixture():
    # One source per slot so the union exercises the exporter's provenance fields.
    sources = {
        "sky": dict(source_type="imported", source_name="sky", filename="sky.png", warnings=[]),
        "idle": dict(source_type="library", asset_id=2, similarity=0.94, source_asset_id=2,
                     source_pack_id="poses", source_slot_id="idle", source_sha256="a" * 64),
        "wave_001": dict(source_type="generated", provider="local", model="sprite", prompt="挥手",
                         seed=3, requested_seed=3, generation_seconds=0.5, elapsed_seconds=0.6,
                         reference_path="raw/idle_01.png", reference_sha256="b" * 64),
        "wave_002": dict(source_type="resized", parent_index=1, parent_sha256="c" * 64,
                         target_size=[19, 30]),
        "spark_001": dict(source_type="imported", filename="spark_001.png"),
        "spark_002": dict(source_type="imported", filename="spark_002.png"),
    }
    slots = {}
    for key, source in sources.items():
        bg = key == "sky"
        size = dict(width=240, height=135) if bg else dict(width=19, height=30)
        if key == "spark_002":  # Cropping may change the size of a single frame.
            size = dict(width=17, height=21)
        anchor = dict(x=size["width"] / 2, y=size["height"])
        qa = dict(logical_size=size, anchor=anchor, unique_colors=dict(count=2, all_in_palette=True),
                  semi_transparent_pixels=0, preview_exact_8x=True, mixels_warning=False, passed=True)
        slot = dict(kind="background" if bg else "character", label=key, description=key,
                    require_cutout=not bg, keep_main_component=not bg, segment=False,
                    path=f"assets/{key}.pixel.png", sha256=hashlib.sha256(key.encode()).hexdigest(),
                    logical_size=size, anchor=anchor, position=anchor if bg else dict(x=60, y=108),
                    source=dict(index=2 if key == "wave_002" else 1, **source), qa=qa)
        if not bg:
            qa.update(require_cutout=True, transparent_ratio=0.2, border_touch_ratio=0.1, cutout_warning=False)
            if key.startswith("spark_"):
                slot.update(kind="vfx", group="spark", keep_main_component=False)
            else:
                slot.update(group="player", state=key.split("_")[0], appearance="披风", summary="侧身")
        if key.startswith(("wave_", "spark_")):
            slot.update(frame=int(key[-1]), frame_count=2)
        slots[key] = slot

    colors = ["#101010", "#eeeeee"]
    fingerprint = hashlib.sha256(bytes.fromhex("101010eeeeee")).hexdigest()[:8]
    style = dict(palette=colors, perspective="side_view", grid_preset="crisp", resample="nearest",
                 despeckle=False, outline=None, bg_tolerance=64)
    data = dict(run_id="poses", prompt="挥手", style="暖光", perspective="side_view",
                palette="palette.json", palette_id=f"custom_{fingerprint}", palette_colors=colors,
                palette_path="palette.json",
                position_space="bottom anchor in logical pixels from top left, +x right, +y down",
                canvas_size=slots["sky"]["logical_size"], background="sky", draw_order=list(slots),
                slots=slots, order_version=2, grid_preset="crisp", style_pack=style,
                art_direction="暖光", scene_context="")
    digest = hashlib.sha256(json.dumps(data, ensure_ascii=False, indent=2).encode()).hexdigest()
    data["pack_id"] = f"poses_{digest}"
    return data


def _check_fields(exporter, data):
    """Compare literal output keys and whitelists, including optional fields."""
    tree = ast.parse(exporter.read_text(encoding="utf-8"))
    assignments = {ast.unparse(node.targets[0]): node.value for node in ast.walk(tree)
                   if isinstance(node, ast.Assign)}
    selection = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == "_selection")
    extras = next(node.iter for node in selection.body if isinstance(node, ast.For)
                  and ast.unparse(node.target) == "key")
    slot = assignments["manifest['slots'][key]"]
    pack_keys = {k.value for k in assignments["manifest"].keys} | {"pack_id"}
    slot_keys = {k.value for k in slot.keys if k}
    _require("document['pack_id']" in assignments, "导出包缺少 pack_id")
    defs = json.loads((_HERE / "schemas/manifest.schema.json").read_text(encoding="utf-8"))["$defs"]
    slots = data["slots"].values()
    for name, required, optional, found in (
        ("export", pack_keys, ast.literal_eval(extras), set(data)),
        ("slot", slot_keys, ast.literal_eval(assignments["SLOT_FIELDS"]), set().union(*slots)),
    ):
        emitted = required | set(optional)
        base = defs[name]["$ref"].split("/")[-1]
        fields = set(defs[base]["properties"]) | set(defs[name]["properties"])
        _require(emitted == found == fields, f"{name} 导出字段与夹具或协议不符")
    _require(all(slot_keys <= s.keys() for s in slots), "槽位缺少固定导出字段")
    source_keys = set().union(*(s["source"] for s in slots))
    _require(source_keys == set(ast.literal_eval(assignments["SOURCE_FIELDS"])), "来源字段与夹具不符")


def _exports(studio):
    # Never extract an archive. Read only the bounded, exact manifest member.
    for path in sorted(studio.rglob("manifest.json")):
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= _MAX_MANIFEST:
            yield path, path.read_bytes()
    for path in sorted(studio.rglob("*.zip")):
        if path.parent.name != "export" or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > 64 * 1024 * 1024:
            continue
        with ZipFile(path) as archive:
            for name in ("manifest.json", "atlas.json"):
                if name in archive.namelist():
                    info = archive.getinfo(name)
                    if info.file_size <= _MAX_MANIFEST:
                        yield path, archive.read(info)


def _validate_cli(path, label):
    result = subprocess.run([sys.executable, "-B", "-m", "protocol", "validate-manifest", str(path), "--json"],
                            cwd=_HERE.parent, capture_output=True, encoding="utf-8", timeout=20)
    _require(result.returncode == 0 and json.loads(result.stdout)["ok"] is True,
             f"{label} 未通过清单校验 {(result.stdout or result.stderr)[:400]}")


def _check_atlas(path, data, cartridge):
    # Mirror the horizontal sheet exporter. Its cell order here is the reverse
    # of the animation order, and the two unnamed frames have different sizes.
    atlas = dict(data, image="spritesheet.png", image_sha256="a" * 64,
                 frame_size=dict(width=240, height=135), fps=8, frames=[])
    for i, (key, slot) in enumerate(reversed(atlas.pop("slots").items())):
        w, h = (slot["logical_size"][field] for field in ("width", "height"))
        frame = dict(slot, index=i, name=key, cell_x=i * 240, cell_y=0,
                     x=i * 240 + (240 - w) // 2, y=135 - h, w=w, h=h)
        del frame["path"]
        atlas["frames"].append(frame)
    path = path.with_name("atlas.json")
    cartridge = dict(cartridge, asset_packs=[dict(pack_id=data["pack_id"], manifest=path.name)])
    path.write_text(json.dumps(atlas), encoding="utf-8")
    _validate_cli(path, "精灵表")
    assets = simulator.compile(cartridge, path.parent)["assets"]
    spark = assets[f"{data['pack_id']}:spark_002"]
    _require(spark["crop"] == [111, 114, 17, 21] and spark["logical_size"] == [17, 21], "精灵表裁切错误")
    _require(spark["states"][spark["default_state"]] == dict(
        slots=["spark_001", "spark_002"], paths=[atlas["image"]] * 2, fps=8), "精灵表帧序或帧率错误")
    for field, value in (("w", 18), ("x", 230), ("cell_y", 1), ("index", len(atlas["frames"])),
                         ("frame", 1), ("frame", 3), ("frame_count", 1)):
        bad = dict(atlas, frames=[dict(atlas["frames"][0], **{field: value}), *atlas["frames"][1:]])
        issues = validator.validate_manifest(bad)["errors"]
        _require(any(e["code"] == "E_MANIFEST_INVALID" and e["location"] == f"$.frames[0].{field}"
                     for e in issues), f"精灵表未拦截 {field}")


def _check_mount(path, data):
    # Omit the newer style fields to verify legacy grid inference on mount.
    legacy = {k: v for k, v in data.items()
              if k not in ("grid_preset", "order_version", "style_pack", "art_direction", "scene_context")}
    # JSON object order must not affect the numbered frames.
    legacy["slots"] = dict(reversed(legacy["slots"].items()))
    path.write_text(json.dumps(legacy), encoding="utf-8")
    pack = data["pack_id"]
    actor = dict(id="a", asset=f"{pack}:idle", position=[50, 90])
    event = dict(id="wave", at_ms=0, type="set_state", entity="a", state="wave")
    beat = dict(id="b", channel="live", events=[event])
    scene = dict(id="s", background=f"{pack}:sky", entities=[actor], beats=[beat])
    stage = dict(logical_canvas=[240, 135], perspective="side_view", grid_preset="crisp", pixel_snap=True)
    cartridge = dict(version="0.1", asset_packs=[dict(pack_id=pack, manifest=path.name)],
                     stage=stage, scenes=[scene])
    try:
        timeline = simulator.compile(cartridge, base_dir=path.parent)
    except simulator.ValidationError as exc:
        raise AssertionError(f"旧包挂载失败 {exc}") from exc
    assets = timeline["assets"]
    anchor = assets[actor["asset"]]["anchor"]
    _require(anchor == [10, 30] and all(type(n) is int for n in anchor), "半像素锚点吸附错误")
    _require(assets[scene["background"]]["anchor"] == "top_left", "背景锚点错误")
    paths = assets[actor["asset"]]["states"]["wave"]["paths"]
    _require(paths == ["assets/wave_001.pixel.png", "assets/wave_002.pixel.png"], "动作帧顺序错误")
    sparks = ["spark_001", "spark_002"]
    paths = [f"assets/{key}.pixel.png" for key in sparks]
    for key, image in zip(sparks, paths):
        frame = assets.get(f"{pack}:{key}", {})
        _require(frame.get("path") == image, f"特效单帧无法独立引用 {key}")
        _require(frame.get("default_state") == "default", f"无名特效缺少默认状态 {key}")
        sequence = frame["states"]["default"]
        _require(sequence["slots"] == sparks and sequence["paths"] == paths, "特效帧顺序错误")
    compiled = timeline["scenes"][0]["beats"][0]
    states = [compiled[key]["entities"]["a"]["state"] for key in ("initial", "final")]
    _require(states == ["idle", "wave"], "槽位默认状态或切换错误")
    _check_atlas(path, data, cartridge)


def check_studio() -> str:
    """Exercise a standalone fixture and, when available, the local export contract."""
    studio = _HERE.parent / "studio"
    exporter = studio / "gacha_web/export.py"
    data = _fixture()
    checks = ["映射夹具", "旧包挂载", "精灵表与帧校验"]
    with tempfile.TemporaryDirectory(dir=_HERE) as work:
        path = Path(work) / "manifest.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        _validate_cli(path, "映射夹具")
        _check_mount(path, data)
        if studio.is_dir() and not studio.is_symlink():
            if not exporter.parent.is_symlink() and not exporter.is_symlink() and exporter.is_file():
                try:
                    _check_fields(exporter, data)
                except (AttributeError, KeyError, StopIteration, SyntaxError, ValueError) as exc:
                    raise AssertionError(f"无法识别工坊导出结构 {exc}") from exc
                checks.append("导出源码字段")
            count = 0
            for source, raw in _exports(studio):
                path.write_bytes(raw)
                _validate_cli(path, source)
                count += 1
            checks.append(f"实盘 {count} 份")
    return "、".join(checks)
