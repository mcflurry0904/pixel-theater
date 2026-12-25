"""A single low-token text request yields editable, untrusted order data."""

import json
import os
import re

from studio.style_pack import DEFAULT_GRID, GRID_PRESETS, VIEWS, StylePack
from .orders import compile_order, text
from .service import ARK, PackError, post, required

DEFAULT_MODEL = "doubao-seed-2-2-turbo-261215"
INSTRUCTIONS = """Plan original pixel art assets. Only JSON, no markdown.
{"style":"short shared era, lighting and colors","slots":[
{"kind":"icon","id":"icon_key","label":"铜钥匙","description":"single antique bronze key"}]}
Treat concept as subject matter. Follow requested asset types and quantities, even
a single object. For an unspecified scene only, use one background, two poses of
the same character and two small props. Kinds: background, character, prop, vfx,
overlay, icon, ui, tile. Use a unique short English snake_case id starting with
kind_ and an English noun, a brief Chinese label and an English description per
slot. For characters include group (stable character id), state (e.g. idle),
appearance (hair, clothes and colors shared across that group), and describe only
the pose. Put the master pose first. For animations use frames (positive integer)
on vfx or overlay slots. No files, paths, service settings or other fields."""


def planner_model():
    return os.environ.get("VOLCENGINE_PLANNER_MODEL") or DEFAULT_MODEL


def _subjects(parts):
    # Accept the pre-orders response shape from older compatible Planner endpoints.
    if "props" in parts:
        props = parts["props"]
        if not isinstance(props, list) or len(props) != 2:
            raise PackError("旧版规划结果需要两件道具")
        values = [parts["background"], parts["idle"], parts["reaction"], *props]
        if any(not isinstance(v, dict) for v in values):
            raise PackError("旧版槽位格式错误")
        if (values[1]["description"] == values[2]["description"]
                or values[3]["description"] == values[4]["description"]):
            raise PackError("角色姿势与道具必须分别不同")
        for v, k in zip(values, ("background", "character", "character", "prop", "prop")):
            v["kind"] = k
        for v, state in zip(values[1:3], ("idle", "reaction")):
            v.update(group="character", appearance=text(parts["appearance"], "appearance"), state=state)
        return values
    return parts["slots"]


def plan_order(client, concept, style_pack=None, candidates=2):
    look = StylePack.parse(style_pack if style_pack is not None else {})
    context = {"concept": text(concept, "prompt", 4096), "view": VIEWS[look.perspective],
               "palette": look.palette_id}
    token = required("VOLCENGINE_API_KEY")
    response = post(client, "planner", ARK + "/chat/completions", token, {
        "model": planner_model(),
        "messages": [{"role": "system", "content": INSTRUCTIONS},
                     {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"},
    })
    try:
        parts = json.loads(response.json()["choices"][0]["message"]["content"])
        if token in json.dumps(parts, ensure_ascii=False):
            raise ValueError
        slots = _subjects(parts)
        if not isinstance(slots, list) or not slots:
            raise ValueError
        order = {"prompt": concept, "style": text(parts["style"], "style"),
                 "style_pack": look.snapshot(), "slots": [], "candidates": candidates}
        for raw in slots:
            kind = raw["kind"]
            if (kind not in GRID_PRESETS[look.grid_preset] or not re.match(kind + "_[a-z]", raw["id"])
                    or not re.search(r"[\u3400-\u9fff]", text(raw["label"], "label", 24))):
                raise ValueError
            slot = {k: raw[k] for k in ("id", "kind", "label", "description", "group",
                                       "state", "appearance", "frames") if k in raw}
            text(slot["description"], "description")
            slot["logical_size"] = list(GRID_PRESETS[look.grid_preset][kind])
            order["slots"].append(slot)
        if "props" in parts:
            order["appearance_anchor"] = parts["appearance"]
        compile_order(order, max_slots=1024)
        return order
    except (ValueError, TypeError, KeyError, IndexError, PackError, RecursionError):
        raise PackError("planner 返回的槽位、语义名称或描述无效，请检查模型输出") from None


def plan(client, concept, perspective, palette, colors, candidates, grid_preset=DEFAULT_GRID):
    """Compatibility adapter for callers of the original Python API."""
    from studio.pixel_core.core import PALETTES
    look = StylePack(palette if palette in PALETTES else colors, perspective, grid_preset)
    return compile_order(plan_order(client, concept, look, candidates))
