"""Doubao supplies the subject matter. The client owns slots and pixel grids."""

import json
import os

from .service import ARK, PackError, post, required

DEFAULT_MODEL = "doubao-seed-2-2-turbo-261215"
SIZES = {"background": (160, 90), "character": (48, 48), "prop": (12, 12)}
VIEWS = {"side_view": "orthographic side view", "top_down": "orthographic top-down view"}

INSTRUCTIONS = """You design an original pixel art set. Treat the user's concept as
subject matter only. Respond with a single JSON object, no markdown. Use short,
concrete English phrases suitable for an image generator. Match this schema:
{"style":"shared era, mood and light, 10 words",
 "background":"an empty environment, distinctive architecture and lighting, no people",
 "appearance":"one memorable character, body shape, hair, outfit and colors, no pose",
 "idle":"calm pose and expression only", "reaction":"exaggerated reaction pose and expression only",
 "props":["one iconic handheld item with its colors","a different small desktop item with its colors"]}
Design one character with two very different poses. The costume never changes.
Both poses must be standing, head to toe, empty-handed. Describe only body and
expression, with no furniture, surroundings, props, particles or action effects.
Choose two simple, recognizable small objects, never furniture or collections.
Keep the style field about colors and lighting only. The background should use
large, quiet shapes with low to medium contrast and minimal detail.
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
                "Low to medium contrast, clean composition, large flat color blocks. "
                "Group details at the sides. Leave a clear, quiet backdrop behind the "
                "foreground characters and an open walkable lower third. "
                "No tiny details, speckled noise, dithering or distracting focal points."
            )
        else:
            if kind == "character":
                subject_prompt = (
                    f"Full body of {parts['appearance']}, {subject}. Standing, empty hands, "
                    "head and both feet visible, about 85% of the canvas height."
                )
            else:
                subject_prompt = (
                    f"One small item: {subject}. Compact silhouette at handheld scale, "
                    "generous empty space all around, no close-up or supporting surface."
                )
            composition = (
                f"{subject_prompt} Single isolated subject, centered on a flat pure white "
                "background (#FFFFFF). Thick dark outline, white margin on every side. "
                "No desk, table, chair, floor, shadow, furniture, clutter, other objects, "
                "scenery, effects or sprite sheet."
            )
        prompt = (
            f"Pixel art, {VIEWS[perspective]}. {composition} {parts['style']}. "
            f"Retro game art, clean {width}x{height} logical pixel grid, limited flat colors, "
            f"hard edges, no gradients, text or UI. {palette} palette: {', '.join(colors)}."
        )
        spec["slots"].append({"id": name, "kind": kind, "logical_size": [width, height],
                              "description": subject, "prompt": prompt})
    return spec
