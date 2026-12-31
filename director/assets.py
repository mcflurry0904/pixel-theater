"""Read-only pack mounts, casting whitelist and visual requests."""

import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from protocol import _schema, validator

_APU = Path(validator.__file__).resolve().parent / "examples/builtin_apu/manifest.json"
_APU_REL = "packs/builtin_apu/manifest.json"
_VISUAL = ("background", "character", "prop", "vfx", "overlay", "icon", "ui", "tile")
# The Markdown importer detects a repeated header anywhere within a table.
_KIND_HEADERS = set("kind type asset_type 类型 类别 资产类型 素材类型".split())
_NAME_HEADERS = set("id slot_id asset_id asset_key 素材id 资产id 槽位id 编号 label name 名称 中文名 素材名称 资产名称".split())


def _builtin_pack():
    report = validator._Report()
    pack = validator._read(_APU, "manifest", report)
    if report.errors:
        raise validator.ValidationError(report.result())
    return pack


def _mount_path(path: Path, root: Path) -> str:
    resolved = path.resolve()
    try:
        return Path(os.path.relpath(resolved, root.resolve())).as_posix()
    except ValueError:
        return resolved.as_posix()


def _write_builtin(root: Path) -> None:
    target = root / _APU_REL
    data = _APU.read_bytes()
    if target.is_file() and target.read_bytes() == data:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, mode="wb", delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, target)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _manifest(path, *, allow_builtin=True):
    # validate_manifest returns diagnostics only. Use its reader so atlas and
    # slot groups expose exactly the same states as the protocol simulator.
    report = validator._Report()
    pack = validator._read(path, "manifest", report)
    if report.errors:
        raise validator.ValidationError(report.result())
    if pack["pack_id"] == "builtin_apu" and (not allow_builtin or pack != _builtin_pack()):
        raise ValueError("builtin_apu 为内置包，禁止替换")
    return pack


def _check_style(packs):
    style = None
    for key, pack in packs.items():
        if any(a["kind"] in _VISUAL for a in pack["assets"].values()):
            current = (pack["grid_preset"], pack["logical_canvas"], pack["perspective"])
            if style is not None and style != current:
                raise ValueError(f"视觉包网格、画布或视角不一致 {key}")
            style = current


def mounts(root: Path, paths: list[str], previous: list[dict]) -> list[dict]:
    """User paths are relative to the caller. Stored paths are relative to draft.json."""
    loaded = {}
    for raw in paths:
        path = Path(raw)
        pack = _manifest(path, allow_builtin=False)
        loaded[pack["pack_id"]] = (path, pack)
    existing = {}
    for mount in previous:
        if mount["pack_id"] == "builtin_apu":
            continue
        existing[mount["pack_id"]] = _manifest((root / mount["manifest"]).resolve(), allow_builtin=False)
    merged_packs = dict(existing)
    for key, (_, pack) in loaded.items():
        merged_packs[key] = pack
    _check_style(merged_packs)
    index = {m["pack_id"]: m["manifest"] for m in previous}
    for key, (path, _) in loaded.items():
        index[key] = _mount_path(path, root)
    _write_builtin(root)
    index["builtin_apu"] = _APU_REL
    result = [dict(pack_id=key, manifest=value) for key, value in index.items()]
    inventory(root, result)
    return result


def inventory(root: Path, mounts: list[dict]) -> dict:
    packs = {}
    for mount in mounts:
        pack = _manifest((root / mount["manifest"]).resolve(), allow_builtin=True)
        key = pack["pack_id"]
        if key != mount["pack_id"] or key in packs:
            raise ValueError(f"挂载 ID 重复或与清单不符 {key}")
        packs[key] = pack
    _check_style(packs)
    if "builtin_apu" not in packs:
        raise ValueError("缺少内置包 builtin_apu")
    return packs


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def check_cast(cast: dict, inventory: dict) -> None:
    fields = {"mapping", "states", "voice_blip", "fallbacks", "missing"}
    if not isinstance(cast, dict) or set(cast) != fields:
        raise ValueError("casting.json 需要 mapping、states、voice_blip、fallbacks、missing 五项")
    for field in ("mapping", "states", "voice_blip"):
        if not isinstance(cast[field], dict) or not all(map(_text, cast[field])):
            raise ValueError(f"{field} 需要名称非空的映射")
    if not isinstance(cast["fallbacks"], list) or not all(map(_text, cast["fallbacks"])):
        raise ValueError("fallbacks 需要非空文本组成的数组")
    list(_rows(cast["missing"]))

    assets = {f"{pack}:{key}": asset for pack, data in inventory.items()
              for key, asset in data["assets"].items()}
    mapping = cast["mapping"]
    for name, ref in mapping.items():
        if not _text(ref) or ref not in assets:
            raise ValueError(f"未挂载的资产 {name} → {ref}")
    selected = set(mapping.values())
    if not cast["missing"] and not any(assets[ref]["kind"] == "background" for ref in selected):
        raise ValueError("缺少布景，须映射 background 或列出 P0 缺口")
    for name, pose in cast["states"].items():
        if not isinstance(pose, dict) or set(pose) != {"asset", "state"}:
            raise ValueError(f"{name} 需要 asset 和 state")
        ref, state = pose["asset"], pose["state"]
        if not (_text(ref) and ref in selected and _text(state) and state in assets[ref].get("states", {})):
            raise ValueError(f"未选择的资产或未知状态 {name} → {ref} / {state}")

    defs = _schema._schema("cartridge")["$defs"]
    for name, voice in cast["voice_blip"].items():
        if name not in mapping or assets[mapping[name]]["kind"] != "character":
            raise ValueError(f"声纹未绑定已选角色 {name}")
        error = next(_schema._issues(voice, defs["voice"], defs, f"voice_blip.{name}"), None)
        if error:
            raise ValueError(f"声纹参数无效 {error[1]} {error[2]}")
        if "asset" in voice and assets.get(voice["asset"], {}).get("kind") != "sfx":
            raise ValueError(f"声纹需要真实 sfx 引用 {name}")


def _cell(value, limit):
    if (not _text(value) or len(value) > limit or len(value.splitlines()) != 1
            or value.strip() != value or value.strip("`") != value or value == "-"):
        raise ValueError(f"缺口单单元格应为 1 到 {limit} 字符的单行文本，避免边界空白、反引号和占位符")
    return value.replace("|", r"\|")


def _rows(missing):
    if not isinstance(missing, list):
        raise ValueError("missing 需要视觉缺口数组")
    seen, expanded = set(), set()
    required = {"id", "kind", "label", "description", "logical_size"}
    for item in missing:
        if (not isinstance(item, dict) or not required <= set(item)
                or set(item) - required - {"group", "state", "frames"}):
            raise ValueError("缺口须给出 id、kind、label、description、logical_size，可选 group、state、frames")
        key, kind = item["id"], item["kind"]
        if not _text(key) or not re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", key) or key in seen:
            raise ValueError(f"缺口 id 无效或重复 {key}")
        seen.add(key)
        if kind not in _VISUAL:
            raise ValueError(f"缺口类型无效 {kind}")
        frames = item.get("frames", 1)
        if type(frames) is not int or not 1 <= frames <= 1024:
            raise ValueError("帧数须为 1 到 1024 的整数")
        for n in range(1, frames + 1):
            slot = key if frames == 1 else f"{key}_{n:03}"
            if len(slot) > 48 or slot in expanded:
                raise ValueError(f"展开槽位超过 48 字符或重复 {slot}")
            expanded.add(slot)
        size = item["logical_size"]
        if (not isinstance(size, list) or len(size) != 2
                or any(type(n) is not int or not 1 <= n <= 512 for n in size)):
            raise ValueError("缺口尺寸须为 1 到 512 的整数宽高对")
        extra = [_cell(item[k], 80) if k in item else "-" for k in ("group", "state")]
        row = [key, kind, _cell(item["label"], 80), _cell(item["description"], 4096),
               f"{size[0]}x{size[1]}", *extra, str(frames)]
        cells = {c.lower().replace(" ", "") for c in row}
        if cells & _KIND_HEADERS and cells & _NAME_HEADERS:
            raise ValueError(f"缺口 {key} 的内容会被工坊识别为表头，请补充具体描述")
        yield row


def requests_markdown(missing: list, title: str, inventory: dict) -> str:
    if not missing:
        raise ValueError("缺口单至少需要一项")
    styles = [f'{pack["grid_preset"]} / {pack["perspective"]} / {pack["palette_id"]}'
              for pack in inventory.values() if "logical_canvas" in pack]
    style = "、".join(styles) or "复古像素"
    heading = " ".join(f"{title} · 风格 {style}".splitlines()).replace("|", "｜")
    lines = [f"# P0 视觉缺口单 · {heading}", "",
             "| id | kind | 名称 | 描述 | 尺寸 | 分组 | 状态 | 帧数 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    lines.extend("| " + " | ".join(row) + " |" for row in _rows(missing))
    return "\n".join(lines) + "\n"
