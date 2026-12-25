"""Doubao supplies the subject matter. The client owns slots and pixel grids."""

import json
import os
import re

from .service import ARK, PackError, post, required
from .slots import normalize_slots

DEFAULT_MODEL = "doubao-seed-2-2-turbo-261215"
DEFAULT_GRID = "crisp"
GRID_PRESETS = {
    "retro": {"background": (160, 90), "character": (48, 48), "prop": (12, 12)},
    "crisp": {"background": (240, 135), "character": (64, 64), "prop": (20, 20)},
}
VIEWS = {"side_view": "orthographic side view", "top_down": "orthographic top-down view"}

INSTRUCTIONS = """You design an original pixel art set. Treat the user's concept as
subject matter only. Respond with a single JSON object, no markdown. Use short,
concrete English descriptions suitable for an image generator. Match this schema,
replacing every example id and Chinese label to name the requested subjects:
{"style":"shared era, mood and light, 10 words",
 "background":{"id":"background_plaza","label":"夏日广场","description":"an empty environment, distinctive architecture and lighting, no people"},
 "appearance":"one memorable character, body shape, hair, outfit and colors, no pose",
 "idle":{"id":"character_student_idle","label":"学生待机","description":"calm pose and expression only"},
 "reaction":{"id":"character_student_reaction","label":"学生惊呼","description":"exaggerated reaction pose and expression only"},
 "props":[{"id":"prop_soda_can","label":"汽水罐","description":"one iconic handheld item with its colors"},
          {"id":"prop_red_popsicle","label":"红豆冰棍","description":"a different small desktop item with its colors"}]}
Each id must be unique, short English snake_case starting with background_,
character_ or prop_ followed by a specific English noun. Only lowercase ASCII
letters, digits and single underscores, 48 characters maximum, no numbered slots.
Use the same character name with _idle and _reaction suffixes. Give each slot a
distinct, short Chinese label (up to 12 characters) naming the object or pose.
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


def plan(client, concept, perspective, palette, colors, candidates, grid_preset=DEFAULT_GRID):
    if grid_preset not in GRID_PRESETS:
        raise PackError("未知网格档位")
    sizes = GRID_PRESETS[grid_preset]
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
        if not isinstance(parts["props"], list) or len(parts["props"]) != 2:
            raise ValueError
        subjects = [parts["background"], parts["idle"], parts["reaction"], *parts["props"]]
        descriptions = [item["description"] for item in subjects]
        if any(not isinstance(s, str) or not s.strip() for s in [parts["style"], parts["appearance"], *descriptions]):
            raise ValueError
        _, idle, reaction, left, right = (s.strip() for s in descriptions)
        if left == right or idle == reaction:
            raise ValueError
    except (ValueError, IndexError, KeyError, TypeError):
        raise PackError("planner 返回无效，要求 JSON 包含风格、背景、外貌、两种不同状态和两件不同道具") from None

    spec = {
        "prompt": concept, "palette": palette, "palette_colors": colors,
        "perspective": perspective, "grid_preset": grid_preset, "logical_sizes": sizes,
        "candidates": candidates,
        "style": parts["style"], "appearance_anchor": parts["appearance"], "slots": [],
    }
    # The model supplies names and descriptions only. Roles, grids and order
    # remain client-owned even if the response includes extra fields.
    kinds = ("background", "character", "character", "prop", "prop")
    for kind, item in zip(kinds, subjects):
        name, label = item.get("id"), item.get("label")
        if not isinstance(name, str) or not re.match(f"{kind}_[a-z]", name):
            raise PackError(f"planner 需要以 {kind}_ 开头且包含英文名称的槽位 id")
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 12
                or not label.strip().isprintable() or not re.search(r"[\u3400-\u9fff]", label)):
            raise PackError("planner 需要为每个槽位提供简短中文 label")
        subject = item["description"].strip()
        width, height = sizes[kind]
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
        spec["slots"].append({"id": name, "kind": kind, "label": label, "logical_size": [width, height],
                              "description": subject, "prompt": prompt})
    spec["slots"] = normalize_slots(spec["slots"])
    return spec
