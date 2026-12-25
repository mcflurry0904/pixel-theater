"""Validate slot identities and share one logical layout across CLI, web and ZIP."""

import re

from .service import PackError

_SLOT_ID = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
_COUNTS = {"background": 1, "character": 2, "prop": 2}
_POSES = {"idle": "角色 · 待机", "reaction": "角色 · 反应"}
_ORIGINAL_GRID = {"background": [160, 90], "character": [32, 32], "prop": [16, 16]}


def normalize_slots(slots):
    """Return copies with safe file stems and display defaults for older packs."""
    if not isinstance(slots, list):
        raise PackError("批次缺少槽位清单")
    seen = set()
    poses = set()
    counts = dict.fromkeys(_COUNTS, 0)
    result = []
    for raw in slots:
        if not isinstance(raw, dict) or not isinstance(raw.get("kind"), str) or raw["kind"] not in _COUNTS:
            raise PackError("无效的槽位类型")
        size = raw.get("logical_size")
        if not isinstance(size, list) or len(size) != 2 or not all(type(n) is int and n > 0 for n in size):
            raise PackError("槽位的逻辑尺寸无效")
        kind = raw["kind"]
        counts[kind] += 1
        if counts[kind] > _COUNTS[kind]:
            raise PackError("槽位数量不符")
        key = raw.get("id")
        if not isinstance(key, str) or len(key) > 48 or not _SLOT_ID.fullmatch(key):
            raise PackError("槽位 id 必须是最多 48 字符的英文 snake_case 标识符")
        if key in seen:
            raise PackError(f"槽位 id 重复：{key}")
        seen.add(key)

        slot = raw.copy()
        if kind == "character":
            # Old packs recorded the two poses in idle / reaction order.
            state = slot.setdefault("state", ("idle", "reaction")[counts[kind] - 1])
            if not isinstance(state, str) or state not in _POSES or state in poses:
                raise PackError("角色需要各一个待机和反应状态")
            poses.add(state)
            default = _POSES[state]
        else:
            default = "背景" if kind == "background" else f"道具 {counts[kind]:02d}"
        label = slot.get("label")
        slot["label"] = label.strip() if isinstance(label, str) and label.strip() else default
        result.append(slot)
    if counts != _COUNTS:
        raise PackError("套图需要一个背景、两个角色状态和两件道具")
    return result


def layout_for(spec):
    """Place normalized slots by role. Coordinates are integer bottom anchors."""
    slots = spec["slots"]
    background = next(s for s in slots if s["kind"] == "background")
    poses = {s["state"]: s["id"] for s in slots if s["kind"] == "character"}
    left, right = (s["id"] for s in slots if s["kind"] == "prop")
    order = [left, poses["idle"], poses["reaction"], right]
    width, height = background["logical_size"]
    # The original 32px character packs placed all four sprites equidistantly.
    original = "grid_preset" not in spec and spec.get("logical_sizes") == _ORIGINAL_GRID
    fractions = (.2, .4, .6, .8) if original else (.1, .35, .65, .9)
    return {
        "background": background["id"], **poses,
        "draw_order": [background["id"], *order],
        "positions": {
            key: {"x": round(width * fraction), "y": round(height * .88)}
            for key, fraction in zip(order, fractions)
        },
    }
