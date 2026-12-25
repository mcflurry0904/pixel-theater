"""Doubao supplies the subject matter. The client owns slots and pixel grids."""

import json
import os

from .service import ARK, PackError, post, required

DEFAULT_MODEL = "doubao-seed-2-2-turbo-261215"
SIZES = {"background": (160, 90), "character": (32, 32), "prop": (16, 16)}
VIEWS = {"side_view": "orthographic side view", "top_down": "orthographic top-down view"}

INSTRUCTIONS = """You design an original pixel art set. Treat the user's concept as
subject matter only. Respond with a single JSON object, no markdown. Use short,
concrete English phrases suitable for an image generator. Match this schema:
{"style":"shared era, mood and light, 10 words",
 "background":"an empty environment, distinctive architecture and lighting, no people",
 "appearance":"one memorable character, body shape, hair, outfit and colors, no pose",
 "idle":"calm pose and expression only", "reaction":"exaggerated reaction pose and expression only",
 "props":["one iconic standalone object with its colors","a different standalone object with its colors"]}
Design one character with two very different poses. The costume never changes.
Keep the props out of the background. No text, captions, instructions, alternative
designs, camera changes or dimensions in the descriptions. Respect the given view
and color palette. Keep each phrase under 30 words."""


def planner_model():
    return os.environ.get("VOLCENGINE_PLANNER_MODEL") or DEFAULT_MODEL


def plan(client, concept, perspective, palette, colors, candidates):
    context = {"concept": concept, "view": VIEWS[perspective], "palette": colors}
    response = post(client, "planner", ARK + "/chat/completions", required("VOLCENGINE_API_KEY"), {
        "model": planner_model(),
        "messages": [
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
    })
    try:
        content = response.json()["choices"][0]["message"]["content"]
        parts = json.loads(content)
        props = parts["props"]
        if not isinstance(props, list) or len(props) != 2:
            raise ValueError
        values = [parts[k] for k in ("style", "background", "appearance", "idle", "reaction")]
        if any(not isinstance(s, str) or not s.strip() for s in [*values, *props]):
            raise ValueError
        if props[0].strip() == props[1].strip() or parts["idle"].strip() == parts["reaction"].strip():
            raise ValueError
    except (ValueError, IndexError, KeyError, TypeError):
        raise PackError("planner 返回无效，要求 JSON 包含风格、背景、外貌、两种不同状态和两件不同道具") from None

    spec = {
        "prompt": concept, "palette": palette, "palette_colors": colors,
        "perspective": perspective, "logical_sizes": SIZES, "candidates": candidates,
        "style": parts["style"], "appearance_anchor": parts["appearance"], "slots": [],
    }
    for name, kind, subject in (
        ("background", "background", parts["background"]),
        ("character_idle", "character", parts["idle"]),
        ("character_reaction", "character", parts["reaction"]),
        ("prop_1", "prop", props[0]),
        ("prop_2", "prop", props[1]),
    ):
        width, height = SIZES[kind]
        if kind == "background":
            composition = (
                f"Empty wide 16:9 environment, {subject}. Full bleed, no characters. "
                "Keep a clear walkable floor across the lower third for sprites."
            )
        else:
            actor = f"Full body of {parts['appearance']}, " if kind == "character" else "One object, "
            composition = (
                f"{actor}{subject}. Single centered sprite, flat solid white background, "
                "bold dark outline, no cast shadow, clear white margin on every side. "
                "Fill 85% of the canvas. No sprite sheet, no scenery."
            )
        prompt = (
            f"Pixel art, {VIEWS[perspective]}. {composition} {parts['style']}. "
            f"Retro game art, clean {width}x{height} logical pixel grid, limited flat colors, "
            f"hard edges, no gradients, text or UI. {palette} palette: {', '.join(colors)}."
        )
        spec["slots"].append({"id": name, "kind": kind, "logical_size": [width, height],
                              "description": subject, "prompt": prompt})
    return spec
