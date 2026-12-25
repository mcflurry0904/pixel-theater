"""Compile an editable order into a safe, fully resolved production spec."""

import re

from studio.style_pack import GRID_PRESETS, KINDS, VIEWS, StylePack
from .service import PackError
from .slots import normalize_slots


def text(value, field, limit=1024):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise PackError(f"{field} 需要 1 到 {limit} 字符的文本")
    return value.strip()


def _prompt(slot, style, look):
    kind = slot["kind"]
    subject = slot["description"]
    if kind == "background":
        composition = (f"Empty environment, {subject}. Full bleed, no characters. Low to medium contrast, "
                       "clean composition, large flat color blocks. Leave an open walkable lower third.")
    elif kind == "tile":
        composition = (f"Single seamless repeating tile, {subject}. Full bleed. Match left/right and "
                       "top/bottom edges exactly. No borders, seams or isolated sprites.")
    elif kind == "overlay" and not slot["remove_bg"]:
        composition = f"Full bleed overlay texture, {subject}."
    else:
        if kind == "character":
            detail = (f"Full body of {slot['appearance']}, {subject}. Pose: {slot['state']}. "
                      "Head and feet visible, about 85% of the canvas height.")
        elif kind == "prop":
            detail = f"One small item: {subject}. Compact handheld scale, generous empty margin."
        else:
            detail = f"Single {kind} sprite, {subject}."
        composition = (detail + " Single isolated subject, centered on a flat pure white background "
                       "(#FFFFFF). Thick dark outline. No desk, table, chair, floor, shadow, furniture, "
                       "clutter, other objects, scenery or sprite sheet.")
    if "frame" in slot:
        composition += f" Frame {slot['frame']} of {slot['frame_count']} in a continuous animation."
    width, height = slot["logical_size"]
    return (f"Pixel art, {VIEWS[look.perspective]}. {composition} {style}. "
            f"Clean {width}x{height} logical pixel grid, hard edges, no gradients, no watermark. "
            f"{look.palette_id} palette: {', '.join(look.colors)}.")


def compile_order(order, *, candidates=None, max_slots=None):
    if not isinstance(order, dict) or not isinstance(order.get("slots"), list):
        raise PackError("订单必须含 slots 数组")
    if any(key in order for key in ("path", "imports", "import_only", "reuse_only", "reuse_library",
                                    "budget", "provider", "plan_only")):
        raise PackError("导入文件、通道与预算等执行参数应由 CLI 或工作台指定")
    config = order.get("style_pack")
    if config is None:
        config = {k: order[k] for k in ("palette", "perspective", "grid_preset") if k in order}
        if order.get("palette_colors") and str(config.get("palette", "")).endswith(".json"):
            config["palette"] = order["palette_colors"]
    look = StylePack.parse(config)
    style = text(order.get("style") or "Clean pixel art, consistent lighting", "style")
    count = order.get("candidates", 2) if candidates is None else candidates
    if type(count) is not int or not 1 <= count <= 8:
        raise PackError("每槽生图候选数必须为 1 到 8")
    sizes = GRID_PRESETS[look.grid_preset]
    result, appearances = [], {}
    for raw in order["slots"]:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            raise PackError("未知的槽位类型")
        key, kind = text(raw.get("id"), "id", 48), raw["kind"]
        if "imports" in raw or "path" in raw:
            raise PackError("订单不能读取服务器路径，导入请使用 --import 或上传 PNG")
        label = text(raw.get("label") or key, "label", 80)
        desc = text(raw.get("description") or raw.get("prompt") or label, "description", 4096)
        foreground = kind not in ("background", "tile")
        slot = dict(id=key, kind=kind, label=label, description=desc,
                    logical_size=raw.get("logical_size", list(sizes[kind])),
                    remove_bg=raw.get("remove_bg", foreground), trim=raw.get("trim", kind in ("character", "prop")))
        if any(type(slot[k]) is not bool for k in ("remove_bg", "trim")):
            raise PackError("remove_bg 和 trim 必须是布尔值")
        if kind in ("background", "tile") and slot["trim"]:
            raise PackError("背景和瓦片需要完整网格，不能自动裁边")
        if raw.get("group"):
            slot["group"] = text(raw["group"], "group", 80)
        if raw.get("state"):
            slot["state"] = text(raw["state"], "state", 80)
        if kind == "character":
            group = slot.setdefault("group", "character" if raw.get("state") else key)
            slot.setdefault("state", "idle")
            if group not in appearances:
                appearances[group] = text(raw.get("appearance") or order.get("appearance_anchor")
                                          or label, "appearance")
            slot["appearance"] = appearances[group]
        frames = raw.get("frames", 1)
        if type(frames) is not int or not 1 <= frames <= 1024:
            raise PackError("frames 必须是 1 到 1024 的整数，长序列可拆为多个槽位")
        if max_slots is not None and len(result) + frames > max_slots:
            raise PackError(f"展开后不能超过 {max_slots} 个槽位，请分批下单")
        for n in range(1, frames + 1):
            item = slot.copy()
            if frames > 1:
                item.update(id=f"{key}_{n:03}", label=f"{label} {n:02}", frame=n, frame_count=frames,
                            group=slot.get("group", key))
            result.append(item)

    slots = normalize_slots(result)
    for slot in slots:
        slot["prompt"] = _prompt(slot, style, look)
        if len(slot["prompt"]) > 8192:
            raise PackError("生图提示词过长，请缩短描述或调色板")
    return {
        "order_version": 2,
        "prompt": text(order.get("prompt") or slots[0]["label"], "prompt", 4096),
        "style": style, "style_pack": look.snapshot(),
        "palette": look.palette if isinstance(look.palette, str) else "palette.json",
        "palette_colors": look.colors, "palette_id": look.palette_id,
        "perspective": look.perspective, "grid_preset": look.grid_preset,
        "logical_sizes": {s["kind"]: sizes[s["kind"]] for s in slots},
        "candidates": count, "slots": slots,
    }


_COLUMNS = {
    "id": ("id", "slot_id", "asset_id", "asset_key", "素材id", "资产id", "槽位id", "编号"),
    "kind": ("kind", "type", "asset_type", "类型", "类别", "资产类型", "素材类型"),
    "label": ("label", "name", "名称", "中文名", "素材名称", "资产名称"),
    "description": ("description", "prompt", "描述", "需求描述", "视觉描述", "提示词", "资产描述"),
    "group": ("group", "角色", "分组", "角色组"),
    "state": ("state", "状态", "动作"),
    "frames": ("frames", "帧数"),
    "logical_size": ("logical_size", "size", "尺寸", "逻辑尺寸", "像素尺寸"),
}
_KINDS_BY_NAME = dict(zip(("背景", "角色", "道具", "特效", "遮罩", "图标", "界面", "瓦片"), KINDS))


def markdown_order(markdown):
    """Parse GFM request tables by column name, including escaped vertical bars."""
    rows, columns = [], None
    aliases = {name: key for key, names in _COLUMNS.items() for name in names}
    for line in markdown.splitlines():
        if "|" not in line:
            columns = None
            continue
        fields = [part.strip().strip(chr(96)).replace(r"\|", "|")
                  for part in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in fields):
            continue
        header = [aliases.get(c.lower().replace(" ", "")) for c in fields]
        if "kind" in header and ("id" in header or "label" in header):
            columns = header
            continue
        if not columns:
            continue
        if len(columns) != len(fields):
            raise PackError("缺口单表格列数与表头不一致")
        record = {k: v for k, v in zip(columns, fields) if k and v and v != "-"}
        kind = record.get("kind", "").lower()
        record["kind"] = _KINDS_BY_NAME.get(kind, kind)
        record.setdefault("id", f"{record['kind']}_{len(rows) + 1:03}")
        if "logical_size" in record:
            match = re.fullmatch(r"(\d+)\s*[xX×*]\s*(\d+)(?:px)?", record["logical_size"])
            if not match:
                raise PackError("缺口单尺寸应为 WxH")
            record["logical_size"] = list(map(int, match.groups()))
        if "frames" in record:
            if not re.fullmatch("[0-9]{1,4}", record["frames"]):
                raise PackError("缺口单帧数应为正整数")
            record["frames"] = int(record["frames"])
        rows.append(record)
    if not rows:
        raise PackError("未找到包含 id 或 label、kind 的 Markdown 需求表")
    return {"prompt": "剧场素材缺口单", "slots": rows}
