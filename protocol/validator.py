"""Read local documents and bind a checked, independent asset index."""

import json
from collections import defaultdict
from pathlib import Path

from ._schema import check

ERRORS = {
    "E_REQUIRED": "缺必填字段",
    "E_ENUM": "枚举值或常量错误",
    "E_STRUCTURE": "类型、格式、数量、额外字段或 JSON 非法",
    "E_SCANLINES_DISABLED": "扫描线已被协议永久禁用，请删除该字段",
    "E_RICH_TEXT_UNKNOWN_TAG": "未注册的对白标签",
    "E_RICH_TEXT_MISMATCH": "对白标签未闭合、交叉或方括号未转义",
    "E_RICH_TEXT_PAUSE": "气口必须为 [p=1] 至 [p=3000] 的十进制整数写法",
    "E_AUDIO_SOURCE": "音频来源无效或混用不同来源的字段",
    "E_AUDIO_FILE_PATH": "文件音频必须提供非空路径",
    "E_SYNTH_SFXR": "合成音效类型或配方无效",
    "E_SYNTH_BGM": "合成主轨类型或曲目声明无效",
    "E_VOICE_BLIP": "声纹须指定音效引用或合法的合成参数",
    "E_BGM_MIX": "混音增益、静音声道或渐变时间无效",
    "E_PIXEL_COORDINATE": "坐标、偏移或振幅非整数",
    "E_PIXEL_SIZE": "尺寸非正整数",
    "E_PIXEL_FRACTIONAL_ZOOM": "缩放非整数或不在 1 至 3",
    "E_PIXEL_ENTITY_SCALE": "单实体声明 scale",
    "E_DURATION": "时长负数、非整数或未达到相应下限",
    "E_MANIFEST_MISSING": "挂载文件不存在或不可读",
    "E_MANIFEST_INVALID": "清单结构或内容无效",
    "E_PACK_ID": "挂载 ID 重复或与清单不符",
    "E_ASSET_UNKNOWN": "包或资产不存在",
    "E_STATE_UNKNOWN": "资产缺少所指状态或未绑定所需头像",
    "E_BACKGROUND_KIND": "背景类型不符",
    "E_BGM_KIND": "主轨类型不符",
    "E_SFX_KIND": "音效或蹦字音色类型不符",
    "E_VISUAL_KIND": "实体、头像或插播引用了音频",
    "E_GRID_MISMATCH": "网格档位不符",
    "E_CANVAS_MISMATCH": "逻辑画布不符",
    "E_PERSPECTIVE_MISMATCH": "视角不符",
    "E_SCENE_DUPLICATE": "场 ID 重复",
    "E_BEAT_DUPLICATE": "拍 ID 重复",
    "E_ENTITY_UNKNOWN": "未声明或尚未登场",
    "E_ENTITY_DEAD": "驱动已退场实体",
    "E_ENTITY_DUPLICATE": "初始实体重复",
    "E_SPAWN_DUPLICATE": "重复生成存活实体",
    "E_ATTACH_HOST_UNKNOWN": "宿主不存在",
    "E_ATTACH_HOST_DEAD": "宿主已退场",
    "E_MOTION_CONFLICT": "绑定子件被独立驱动或同一实体有重叠位移",
    "E_ATTACH_CYCLE": "绑定成环或自挂",
    "E_FACE_TARGET_UNKNOWN": "转向目标不存在",
    "E_FACE_TARGET_DEAD": "转向目标已退场",
    "E_EVENT_DUPLICATE": "本拍事件 ID 重复",
    "E_TIMING": "绝对和相对时间写法冲突或缺失",
    "E_AFTER_UNKNOWN": "after 目标不在本拍",
    "E_AFTER_CYCLE": "after 依赖成环",
    "E_START_NEGATIVE": "起点为负",
    "E_INTERRUPT_UNKNOWN": "打断目标不在本拍",
    "E_INTERRUPT_TYPE": "打断目标不是 say",
    "E_INTERRUPT_ORDER": "打断自己、未来或已结束的对白",
    "E_DIALOGUE_OVERLAP": "底部对话框仍有未结束的对白",
    "E_OVERLAY_INACTIVE": "插播通道未显式开启",
    "E_OVERLAY_EMPTY": "插播通道缺轨道或轨道为空",
    "E_CUT_IN_CROP": "缺少所需裁切倍率或倍率非法",
    "E_CUT_IN_ENTITY": "切入角色缺失或不存活",
    "E_POSITION_BOUNDS": "初始、生成或绑定站位越界",
    "E_MOVE_BOUNDS": "移动落点越界",
    "E_DIALOGUE_SAFE": "脚底进入底部安全区或保留区超高",
    "E_COLLISION": "静止角色间距不足",
}

WARNINGS = {
    "W_DIALOGUE_TOO_LONG": "单句超过 25 个可见字符",
    "W_CUT_IN_OVERUSE": "全片切入超过两次",
    "W_SPOTLIGHT_WEAK": "特写压暗等级 0，镜头 1 倍且无聚焦",
    "W_CHARACTER_EDGE": "角色静止位置过于靠边",
}


class ValidationError(ValueError):
    def __init__(self, report):
        self.report = report
        first = report["errors"][0]
        super().__init__(f'{first["location"]} {first["code"]} {first["message"]}')


class _Report:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self._seen = set()

    def __call__(self, code, path, detail=""):
        key = (code, path, str(detail))
        if key in self._seen:
            return
        self._seen.add(key)
        warning = code in WARNINGS
        message = (WARNINGS if warning else ERRORS)[code]
        if detail:
            message += f"（{detail}）"
        items = self.warnings if warning else self.errors
        items.append(dict(code=code, severity="warning" if warning else "error",
                          message=message, location=path))

    def result(self):
        return dict(ok=not self.errors, errors=self.errors, warnings=self.warnings)


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("JSON 键重复")
    return value


def _invalid_number(value):
    raise ValueError(f"非法 JSON 数值 {value}")


def _read(source, kind, report, path="$"):
    before = len(report.errors)
    if isinstance(source, (str, Path)):
        try:
            source = json.loads(Path(source).read_text(encoding="utf-8-sig"),
                                object_pairs_hook=_unique, parse_constant=_invalid_number)
        except OSError as exc:
            report("E_MANIFEST_MISSING" if kind == "manifest" else "E_STRUCTURE", path, exc)
            return None
        except (ValueError, RecursionError) as exc:
            report("E_MANIFEST_INVALID" if kind == "manifest" else "E_STRUCTURE", path, exc)
            return None
    if not check(source, kind, report, path):
        return None
    if kind == "manifest" and ("slots" in source or "frames" in source):
        source = _from_slots(source, path, report)
    elif kind == "manifest":
        for key, asset in source["assets"].items():
            if asset.get("source_type") == "synth_sfxr":
                recipe = asset["sfxr"]
                if recipe["attack_ms"] + recipe["decay_ms"] > asset["duration_ms"]:
                    report("E_SYNTH_SFXR", f"{path}.assets.{key}.sfxr.decay_ms", "包络超过音效时长")
    return source if before == len(report.errors) else None


def _pair(size):
    return [size["width"], size["height"]]


def _atlas_slots(data, path, report):
    """The sheet's zero-based cell index is independent of a pose's frame number."""
    width, height = _pair(data["frame_size"])
    slots, locations, indices = {}, {}, set()
    for i, frame in enumerate(data["frames"]):
        loc = f"{path}.frames[{i}]"
        key, index = frame["name"], frame["index"]
        if key in slots:
            report("E_MANIFEST_INVALID", loc + ".name", "精灵表槽名重复")
        if index in indices or index >= len(data["frames"]):
            report("E_MANIFEST_INVALID", loc + ".index", "精灵表索引重复或越界")
        elif frame["cell_x"] != index * width:
            report("E_MANIFEST_INVALID", loc + ".cell_x", "单元位置与索引不符")
        indices.add(index)
        for field, size in zip(("w", "h"), _pair(frame["logical_size"])):
            if frame[field] != size:
                report("E_MANIFEST_INVALID", loc + "." + field, "裁切尺寸与逻辑尺寸不符")
        if not 0 <= frame["x"] - frame["cell_x"] <= width - frame["w"]:
            report("E_MANIFEST_INVALID", loc + ".x", "裁切区域超出单元宽度")
        if frame["y"] + frame["h"] > height:
            report("E_MANIFEST_INVALID", loc + ".y", "裁切区域超出单元高度")
        slots[key] = dict(frame, path=data["image"])
        locations[key] = loc
    return slots, locations


def _from_slots(data, path, report):
    """Keep each exported slot addressable, including individual animation frames."""
    if "frames" in data:
        slots, locations = _atlas_slots(data, path, report)
    else:
        slots = data["slots"]
        locations = {key: f"{path}.slots.{key}" for key in slots}
    bg = data.get("background")
    if bg is not None and slots.get(bg, {}).get("kind") != "background":
        report("E_MANIFEST_INVALID", path + ".background", "背景槽不存在或类型错误")
    if "draw_order" in data:
        order = data["draw_order"]
        if len(order) != len(slots) or set(order) != set(slots):
            report("E_MANIFEST_INVALID", path + ".draw_order", "绘制顺序须逐一覆盖全部槽位")
    sizes = {tuple(_pair(s["logical_size"])) for s in slots.values() if s["kind"] == "background"}
    grid = data.get("grid_preset", "crisp" if sizes == {(240, 135)} else "retro")
    assets = {}
    groups = defaultdict(list)
    for key, slot in slots.items():
        kind = slot["kind"]
        entry = {"kind": kind, "path": slot["path"], "logical_size": _pair(slot["logical_size"])}
        if "frames" in data:
            entry["crop"] = [slot[k] for k in ("x", "y", "w", "h")]
        anchor = slot.get("anchor")
        if anchor and kind != "background":
            entry["anchor"] = [round(anchor["x"]), anchor["y"]]
        if "state" in slot or "frame" in slot or "frame_count" in slot:
            state = slot.get("state", "default")
            entry["default_state"] = state
            group = (kind, slot.get("group", key))
            groups[group, state].append((slot.get("frame", 1), key))
        assets[key] = entry
    states = defaultdict(dict)
    for (group, name), frames in groups.items():
        keys = []
        for expected, (number, key) in enumerate(sorted(frames), 1):
            if number != expected:
                report("E_MANIFEST_INVALID", locations[key] + ".frame", "帧号应从 1 起连续且不重复")
            if slots[key].get("frame_count", len(frames)) != len(frames):
                report("E_MANIFEST_INVALID", locations[key] + ".frame_count", "帧数与同状态槽位数不符")
            keys.append(key)
        sequence = dict(slots=keys, paths=[assets[key]["path"] for key in keys])
        if "fps" in data:
            sequence["fps"] = data["fps"]
        states[group][name] = sequence
    for key, slot in slots.items():
        group = (slot["kind"], slot.get("group", key))
        if group in states:
            assets[key]["states"] = states[group]
    return dict(pack_id=data["pack_id"], assets=assets, logical_canvas=_pair(data["canvas_size"]),
                perspective=data["perspective"], palette_id=data["palette_id"], grid_preset=grid)


def _mounts(data, base, report):
    index = {}
    mounted = set()
    style_codes = {"grid_preset": "E_GRID_MISMATCH", "logical_canvas": "E_CANVAS_MISMATCH",
                   "perspective": "E_PERSPECTIVE_MISMATCH"}
    for i, mount in enumerate(data["asset_packs"]):
        loc = f"$.asset_packs[{i}]"
        pack = mount["pack_id"]
        if pack in mounted:
            report("E_PACK_ID", loc + ".pack_id", pack)
        mounted.add(pack)
        manifest = _read(base / mount["manifest"], "manifest", report, loc + ".manifest")
        if manifest is None:
            continue
        if manifest["pack_id"] != pack:
            report("E_PACK_ID", loc + ".pack_id", manifest["pack_id"])
            continue
        if any("logical_size" in item for item in manifest["assets"].values()):
            for field, code in style_codes.items():
                if manifest[field] != data["stage"][field]:
                    report(code, "$.stage." + field, f'{pack} / {manifest[field]}')
        for key, item in manifest["assets"].items():
            if "logical_size" in item:
                item.setdefault("anchor", "top_left" if item["kind"] == "background" else "bottom_center")
            else:
                item.setdefault("source_type", "file")
            index[f"{pack}:{key}"] = item
    return index


def validate_manifest(source):
    """Validate a path or an in-memory manifest."""
    report = _Report()
    _read(source, "manifest", report)
    return report.result()


def _process(source, base_dir=None):
    from .simulator import _simulate

    report = _Report()
    timeline = None
    data = _read(source, "cartridge", report)
    if data is not None:
        base = Path(source).parent if isinstance(source, (str, Path)) else Path(".")
        assets = _mounts(data, Path(base_dir) if base_dir is not None else base, report)
        if not report.errors:
            timeline = _simulate(data, assets, report)
    return report.result(), timeline


def validate(source, base_dir=None):
    """Use the same temporal checks as compile, discarding the timeline."""
    return _process(source, base_dir)[0]
