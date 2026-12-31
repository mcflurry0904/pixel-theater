"""Compile an editable order into a safe, fully resolved production spec."""

import re

from studio.pixel_core.palettes import PALETTES
from studio.style_pack import GRID_PRESETS, KINDS, VIEWS, StylePack
from .service import PackError
from .slots import normalize_slots


def text(value, field, limit=1024):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\0" in value:
        raise PackError(f"{field} 需要 1 到 {limit} 字符的文本")
    return value.strip()


# Shared direction is copied into *every* image request. Allow only visual
# vocabulary here instead of trying to enumerate every possible location.
_ART_TERMS = set("""
pixel pixels art retro bit style clean crisp detailed simple classic consistent
light lighting lit lights key rim fill side back backlight glow moonlight sunlight highlights
top upper bottom lower left right front from above below directional overhead
soft warm cool cold neutral bright pastel dark deep pale muted rich high low
contrast saturation saturated desaturated gradient flat cel shaded shading tones
tone highlight shadow shadows ambient hard sharp bold thick thin chunky
single line lines ink contour contours outline outlines px solid edges color colors
black white gray grey navy blue teal cyan green yellow orange red pink purple violet
brown gold golden silver amber copper brass indigo cream turquoise lavender ochre ivory
chibi character proportions proportion head heads tall body ratio to and with a the
""".split())
_ZH_ART = re.compile(
    r"(?:像素|艺术|复古|质感|风格|干净|简洁|清晰|柔和|鲜明|低饱和|饱和|对比|度|"
    r"左|右|上|下|方|顶|侧|逆|主|冷|暖|明|暗|深|浅|月光|阳光|光照|光|高光|阴影|色|调|"
    r"黑|白|红|黄|蓝|绿|青|紫|灰|橙|金|棕|粉|粗|细|描边|轮廓|线|条|头身|比|例|高|等)"
)
_DEFAULT_ART = "top-left warm light, cool shadows, dark 1px outline, 4 heads tall"


def split_direction(order):
    """Keep descriptive scene clauses in the background channel, including old mixed styles."""
    raw = order.get("art_direction") or order.get("style") or _DEFAULT_ART
    raw = text(raw, "art_direction")
    scene = order.get("scene_context", "")
    if scene != "":
        scene = text(scene, "scene_context", 4096)
    visual, other = [], []
    for clause in re.split(r"[,;，；。\n]|(?<!\d)\.", raw):
        clause = clause.strip()
        if not clause:
            continue
        words = re.findall(r"[^\W\d_]+", clause.lower())
        # Consume one Chinese term at a time. Repeating a regex with overlapping
        # terms (高光 or 高 + 光) can otherwise backtrack exponentially.
        if words and all(w in _ART_TERMS or not _ZH_ART.sub("", w) for w in words):
            visual.append(clause)
        elif clause not in scene:
            other.append(clause)
    setting = ", ".join(filter(None, [scene, *other]))
    if len(setting) > 4096:
        raise PackError("场景描述过长，请缩短 scene_context")
    return ", ".join(visual) or _DEFAULT_ART, setting


def _sprite(slot, subject):
    kind = slot["kind"]
    if kind == "character":
        detail = (f"Full body of {slot['appearance']}, {subject}. Pose: {slot['state']}. "
                  "Head and feet visible, about 85% of the canvas height.")
    elif kind == "prop":
        detail = f"One small item: {subject}. Compact handheld scale, generous empty margin."
    else:
        detail = f"Single {kind} sprite, {subject}."
    if not slot["remove_bg"]:
        return detail + " Single isolated subject, clean silhouette. No extra objects."
    # Keep magenta subjects intact by switching their flat key color to green.
    pink = re.search(r"magenta|fuchsia|#ff00ff|品红|洋红", detail, re.I)
    key = "green #00FF00" if pink else "magenta #FF00FF"
    return (f"Game sprite cutout. {detail} Single isolated subject floating alone, centered, "
            f"clear silhouette with empty margin on all sides. Thick dark outline. "
            f"Use a solid pure {key} chroma key background, uniformly flat and untextured. "
            "Fill every empty pixel, including gaps, with this exact color. Never tint the subject. "
            "No desk, table, chair, floor, ground, stairs, flower pots, furniture, cast shadow, "
            "scenery, decorations, clutter, other objects, border or sprite sheet.")


_CJK_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]+")
_BASE_NEGATIVE = (
    "photograph, 3d render, blurry, anti-aliased, gradients, watermark, text, "
    "typography, labels, collage, sprite sheet, multiple views"
)
_CUTOUT_NEGATIVE = (
    "desk, table, chair, floor, ground, stairs, flower pots, furniture, "
    "cast shadow, scenery, room, background clutter, border, frame, cropped"
)


def chroma_key_color(slot) -> str | None:
    if not slot.get("remove_bg"):
        return None
    probe = " ".join(str(slot.get(k, "")) for k in ("appearance", "description", "label"))
    if re.search(r"magenta|fuchsia|#ff00ff|品红|洋红", probe, re.I):
        return "#00FF00"
    return "#FF00FF"


def _english_text(raw: str) -> str:
    cleaned = _CJK_RE.sub(" ", raw or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:-/|")
    return cleaned


def _trim_words(text: str, limit: int) -> str:
    words = text.split()
    return " ".join(words[:limit])


def colab_request_fields(slot, art="", perspective="side_view", scene="", *,
                         custom_prompt=None, has_reference=False) -> tuple[str, str, str | None]:
    """Build a compact English prompt (<77 CLIP tokens), negative_prompt and bg_color for SDXL."""
    kind = slot["kind"]
    bg_color = chroma_key_color(slot)
    negatives = [_BASE_NEGATIVE]
    if slot.get("remove_bg"):
        negatives.append(_CUTOUT_NEGATIVE)
    elif kind == "background":
        negatives.append("characters, people, sprites, deep perspective, vanishing point")
    elif kind == "tile":
        negatives.append("border, frame, seam, isolated sprite")
    negative_prompt = ", ".join(negatives)

    note = ""
    if custom_prompt:
        base_prompt = slot.get("prompt", "")
        if base_prompt and custom_prompt.startswith(base_prompt):
            note = _english_text(custom_prompt[len(base_prompt):])
        else:
            stripped = re.sub(r"\b(?:Subject only|Artwork)\s+in\s+\S+\s+palette:.*", "", custom_prompt, flags=re.I | re.S)
            stripped = _english_text(stripped)
            if bg_color:
                name = "green" if bg_color == "#00FF00" else "magenta"
                prefix = f"pixel art, single isolated sprite, solid {bg_color} {name} chroma key background"
                if has_reference:
                    prefix += ", same character new pose"
                if "chroma key" not in stripped.lower():
                    stripped = f"{prefix}, {stripped}" if stripped else prefix
            return _trim_words(stripped, 55), negative_prompt, bg_color

    view = "top-down view" if perspective == "top_down" else "side view"
    raw_desc = _english_text(slot.get("description", ""))
    subject = raw_desc or slot.get("id", "sprite").replace("_", " ")
    raw_art = _trim_words(_english_text(art), 8)

    parts = []
    if bg_color:
        name = "green" if bg_color == "#00FF00" else "magenta"
        parts.append(f"pixel art, single isolated sprite, solid {bg_color} {name} chroma key background")
        if has_reference:
            parts.append("same character new pose")
        parts.append(view)
        if kind == "character":
            raw_app = _english_text(slot.get("appearance", ""))
            if raw_app and raw_app != _english_text(slot.get("label", "")):
                subject = f"{raw_app}, {subject}"
            state = _english_text(slot.get("state", ""))
            if state:
                subject = f"{subject}, {state} pose"
        parts.append(_trim_words(subject, 16))
        parts.append("centered, thick dark outline")
    elif kind == "background":
        parts.append(f"pixel art, {view}, empty 2d background")
        raw_scene = _english_text(scene)
        if raw_scene:
            parts.append(_trim_words(raw_scene, 10))
        parts.append(_trim_words(subject, 14))
        parts.append("walkable lower third, flat color blocks")
    elif kind == "tile":
        parts.append(f"pixel art, {view}, seamless repeating tile")
        parts.append(_trim_words(subject, 16))
    else:
        parts.append(f"pixel art, {view}, full bleed overlay")
        parts.append(_trim_words(subject, 16))

    if note:
        parts.append(_trim_words(note, 10))
    if raw_art:
        parts.append(raw_art)
    return _trim_words(", ".join(parts), 55), negative_prompt, bg_color


def _prompt(slot, art, look, scene=""):
    kind = slot["kind"]
    subject = slot["description"]
    if kind == "background":
        setting = f"{scene}. " if scene else ""
        composition = (f"Empty environment, {setting}{subject}. Full bleed, no characters. "
                       "Low to medium contrast, clean composition, large flat color blocks. "
                       "Leave an open walkable lower third.")
        if look.perspective == "side_view":
            composition += (
                " Use a flat 2D side-scrolling stage parallel to the camera. "
                "Keep the ground line horizontal, with no deep one-point perspective receding road "
                "or vanishing point. Where buildings are present, doorframes and ground floors "
                "should be about 35% to 45% of the canvas height, scaled for a 25%-tall sprite "
                "to be added later. Draw only the empty stage."
            )
    elif kind == "tile":
        composition = (f"Single seamless repeating tile, {subject}. Full bleed. Match left/right and "
                       "top/bottom edges exactly. No borders, seams or isolated sprites.")
    elif kind == "overlay" and not slot["remove_bg"]:
        composition = f"Full bleed overlay texture, {subject}."
    else:
        composition = _sprite(slot, subject)
    if "frame" in slot:
        composition += f" Frame {slot['frame']} of {slot['frame_count']} in a continuous animation."
    width, height = slot["logical_size"]
    palette_target = "Subject only" if slot["remove_bg"] else "Artwork"
    return (f"Pixel art, {VIEWS[look.perspective]}. {composition} {art}. "
            f"Clean {width}x{height} logical pixel grid, hard edges, no gradients, no watermark. "
            f"{palette_target} in {look.palette_id} palette: {', '.join(look.colors)}.")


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
    art, scene = split_direction(order)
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
        if raw.get("summary"):
            slot["summary"] = text(raw["summary"], "summary", 160)
        # The compiler, not untrusted order JSON, sets the export QA contract.
        slot["require_cutout"] = foreground and slot["remove_bg"]
        isolate = slot["require_cutout"] and kind in ("character", "prop", "icon")
        slot["keep_main_component"] = raw.get("keep_main_component", isolate)
        slot["segment"] = raw.get("segment", False)
        for flag in ("remove_bg", "trim", "keep_main_component", "segment"):
            if type(slot[flag]) is not bool:
                raise PackError(f"{flag} 必须是布尔值")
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
    logical_sizes = {}
    for slot in slots:
        # Preserve recorded grids when replaying an older order. For mixed sizes
        # of the same kind, the summary remains the preset and each slot wins.
        kind, size = slot["kind"], tuple(slot["logical_size"])
        if logical_sizes.setdefault(kind, size) != size:
            logical_sizes[kind] = sizes[kind]
        slot["prompt"] = _prompt(slot, art, look, scene if slot["kind"] == "background" else "")
        if len(slot["prompt"]) > 8192:
            raise PackError("生图提示词过长，请缩短描述或调色板")
    return {
        "order_version": 2,
        "prompt": text(order.get("prompt") or slots[0]["label"], "prompt", 4096),
        "art_direction": art, "scene_context": scene,
        "style": art, "style_pack": look.snapshot(),
        "palette": look.palette if isinstance(look.palette, str) else "palette.json",
        "palette_colors": look.colors, "palette_id": look.palette_id,
        "perspective": look.perspective, "grid_preset": look.grid_preset,
        "logical_sizes": logical_sizes,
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


def _parse_style_meta(markdown):
    style = {}
    title = None
    for line in markdown.splitlines():
        if "|" in line:
            continue
        stripped = line.strip()
        if title is None and stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            match = re.search(r"·\s*(.+?)\s*·\s*风格\s+", heading)
            if match:
                title = match.group(1).strip()
        style_match = re.search(r"风格\s+([a-z0-9_]+)\s*/\s*([a-z0-9_]+)\s*/\s*([a-z0-9_]+)", stripped, re.I)
        if style_match:
            grid, view, palette = (s.lower() for s in style_match.groups())
            if grid in GRID_PRESETS:
                style.setdefault("grid_preset", grid)
            if view in VIEWS:
                style.setdefault("perspective", view)
            if palette in PALETTES:
                style.setdefault("palette", palette)
        for key, valid in (("grid_preset", GRID_PRESETS), ("perspective", VIEWS), ("palette", PALETTES)):
            m = re.search(rf"\b{key}\s*[:：]\s*([a-z0-9_]+)", stripped, re.I)
            if m and m.group(1).lower() in valid:
                style.setdefault(key, m.group(1).lower())
    return title, style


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
    title, style = _parse_style_meta(markdown)
    order = {"prompt": title or "剧场素材缺口单", "slots": rows}
    if style:
        order["style_pack"] = style
    return order
