"""Local file resolution lives strictly outside the untrusted order compiler."""

import json

from studio.pixel_core.palettes import PALETTES
from studio.style_pack import GRID_PRESETS, StylePack
from .media import local_file
from .orders import compile_order, markdown_order
from .planner import plan_order


def read_order(args, client):
    def read(path):
        return local_file(path).read_text(encoding="utf-8-sig")

    def load(path):
        return json.loads(read(path))

    if getattr(args, "order", None):
        order = load(args.order)
        if not isinstance(order, dict):
            raise ValueError("订单需要 JSON 对象")
    elif getattr(args, "requests", None):
        order = markdown_order(read(args.requests))
    else:
        order = {}
    preset = getattr(args, "style_pack", None)
    if preset:
        config = preset if preset in GRID_PRESETS else load(preset)
    else:
        config = order.get("style_pack", {k: order[k] for k in ("palette", "grid_preset", "perspective") if k in order})
        if isinstance(config, dict) and config.get("palette") == "palette.json":
            config["palette"] = order.get("palette_colors")
    style = StylePack.parse(config).snapshot()
    for key in ("palette", "grid_preset", "perspective", "outline"):
        value = getattr(args, key, None)
        if value is not None:
            style[key] = load(value) if key == "palette" and value not in PALETTES else value
    count = args.candidates if args.candidates is not None else order.get("candidates", 2)
    if args.prompt:
        order = plan_order(client, args.prompt, style, count)
    else:
        order.update(style_pack=style, candidates=count)
        compile_order(order)
    # Make overrides visible in --plan-only output as well as direct production.
    for slot in order["slots"]:
        if slot["kind"] in ("background", "tile") or not slot.get("remove_bg", True):
            continue
        if getattr(args, "segment", False):
            slot["segment"] = True
        if getattr(args, "keep_main_component", None) is not None:
            slot["keep_main_component"] = args.keep_main_component
    return order
