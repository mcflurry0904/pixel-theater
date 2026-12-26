"""Stable slot identities and integer bottom anchors for any order."""

import math
import re

from studio.style_pack import KINDS
from .service import PackError

_SLOT_ID = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_NAMES = dict(zip(KINDS, ("背景", "角色", "道具", "特效", "遮罩", "图标", "界面", "瓦片")))
_POSES = {"idle": "角色 · 待机", "reaction": "角色 · 反应"}
_ORIGINAL_GRID = {"background": [160, 90], "character": [32, 32], "prop": [16, 16]}


def validate_size(size):
    if not isinstance(size, list) or len(size) != 2 or not all(type(n) is int and 1 <= n <= 512 for n in size):
        raise PackError("槽位的逻辑宽高须为 1 至 512 的整数")
    return size


def normalize_slots(slots):
    """Validate in one pass; legacy characters had two ordered, unnamed poses."""
    if not isinstance(slots, list) or not slots:
        raise PackError("订单至少需要一个槽位")
    seen = set()
    counts = dict.fromkeys(KINDS, 0)
    result = []
    for raw in slots:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            raise PackError("无效的槽位类型")
        validate_size(raw.get("logical_size"))
        key, kind = raw.get("id"), raw["kind"]
        if not isinstance(key, str) or len(key) > 48 or not _SLOT_ID.fullmatch(key):
            raise PackError("槽位 id 必须是最多 48 字符的英文 snake_case 标识符")
        if key in seen:
            raise PackError(f"槽位 id 重复：{key}")
        seen.add(key)
        counts[kind] += 1
        slot = raw.copy()
        for field in ("state", "group"):
            value = slot.get(field)
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 80):
                raise PackError("角色状态或分组无效")
        default = _NAMES[kind] + f" {counts[kind]:02d}"
        if kind == "character":
            n = counts[kind]
            state = slot.get("state") or ("idle" if n == 1 else "reaction" if n == 2 else key)
            slot.update(state=state, group=slot.get("group") or "character")
            default = _POSES.get(state, default)
        elif kind == "background" and counts[kind] == 1:
            default = "背景"
        label = slot.get("label")
        slot["label"] = label.strip() if isinstance(label, str) and label.strip() else default
        result.append(slot)
    return result


def layout_for(spec):
    slots = spec["slots"]
    bg = next((s for s in slots if s["kind"] == "background"), None)
    background = bg["id"] if bg else None
    actors = [s for s in slots if s["kind"] == "character"]
    masters, groups = {}, {}
    for slot in actors:
        masters[slot["id"]] = groups.setdefault(slot["group"], slot["id"])
    poses = {s["state"]: s["id"] for s in actors}
    props = [s["id"] for s in slots if s["kind"] == "prop"]
    order = [s["id"] for s in slots if s["id"] != background]
    if bg:
        width, height = bg["logical_size"]
    else:
        widths, heights = zip(*(s["logical_size"] for s in slots))
        cell_w, cell_h = max(widths), max(heights)
        # Bound the default contact sheet. Huge orders are inspected per slot.
        cols = min(math.ceil(math.sqrt(len(order))), max(1, 768 // cell_w))
        rows = min(math.ceil(len(order) / cols), max(1, 768 // cell_h))
        width, height = cell_w * cols, cell_h * rows

    if bg and len(order) == 4 and len(props) == 2 and poses.keys() == {"idle", "reaction"}:
        order = [props[0], poses["idle"], poses["reaction"], props[1]]
        original = "grid_preset" not in spec and spec.get("logical_sizes") == _ORIGINAL_GRID
        fractions = (.2, .4, .6, .8) if original else (.1, .35, .65, .9)
        positions = {k: {"x": round(width * f), "y": round(height * .88)}
                     for k, f in zip(order, fractions)}
    elif bg and len(order) == 2 and len(actors) == len(props) == 1:
        # A companion prop belongs within reach, with room for the full figure.
        gap = min(width // 4, round(actors[0]["logical_size"][0] * .55))
        positions = {key: {"x": round(width / 2 + offset), "y": round(height * .88)}
                     for key, offset in ((actors[0]["id"], -gap / 2), (props[0], gap / 2))}
    elif bg:
        positions = {}
        for i, slot in enumerate(s for s in slots if s["id"] != background):
            full = slot["kind"] in ("background", "overlay")
            positions[slot["id"]] = {
                "x": round(width * (.5 if full else (i + .5) / len(order))),
                "y": height if full else round(height * .88),
            }
    else:
        positions = {key: {"x": round((i % cols + .5) * cell_w),
                           "y": (i // cols % rows + 1) * cell_h}
                     for i, key in enumerate(order)}
    return {
        "size": [width, height], "background": background, "masters": masters,
        "grounded": [s["id"] for s in slots if bg and s["kind"] in ("character", "prop")],
        "idle": poses.get("idle", actors[0]["id"] if actors else None),
        "reaction": poses.get("reaction"), "positions": positions,
        "draw_order": ([background] if background else []) + order,
    }


def shadow_rows(qa):
    """Elliptical shadow as (dx, dy, width) scanlines relative to a foot anchor."""
    if not qa.get("anchor"):
        return []
    size = qa["logical_size"]
    # Bound the footprint of wide or untrimmed sprites. Use whole logical pixels
    # in both renderers so a browser zoom cannot antialias a shadow edge.
    width = min(size["width"], size["height"] * 2)
    rx = max(2, round(width * .46))
    ry = min(4, max(1, round(rx / 5)))
    rows = []
    for dy in range(-ry, ry + 1):
        span = max(1, round(rx * math.sqrt(1 - (dy / (ry + .25)) ** 2)))
        rows.append((-span, dy, 2 * span))
    return rows
