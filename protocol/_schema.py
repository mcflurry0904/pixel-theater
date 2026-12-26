"""Structural checks for the Draft 2020-12 subset in the two bundled schemas."""

import json
import math
import re
from functools import cache
from pathlib import Path

_TYPES = {"object": (dict,), "array": (list,), "string": (str,), "boolean": (bool,),
          "integer": (int,), "number": (int, float), "null": (type(None),)}


@cache
def _schema(kind):
    path = Path(__file__).with_name("schemas") / f"{kind}.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _issues(value, rule, defs, path):
    """Yield failures. Conditional tests stay local until a branch is selected."""
    if rule is False:  # entity.scale
        yield "E_PIXEL_ENTITY_SCALE", path, ""
        return
    while "$ref" in rule:
        base = defs[rule["$ref"].split("/")[-1]]
        if "unevaluatedProperties" in rule:
            # Exported packs and frames extend an open base with disjoint fields.
            rule = dict(type=base["type"], required=base["required"] + rule["required"],
                        properties=base["properties"] | rule["properties"],
                        additionalProperties=rule["unevaluatedProperties"])
        else:
            rule = base
    if "type" in rule and type(value) not in _TYPES[rule["type"]]:
        yield "E_STRUCTURE", path, f"需要 {rule['type']}"
        return
    if "enum" in rule or "const" in rule:
        options = rule["enum"] if "enum" in rule else [rule["const"]]
        if not any(type(value) is type(v) and value == v for v in options):
            yield "E_ENUM", path, f"允许值 {options}"
            return
    if "not" in rule and not any(_issues(value, rule["not"], defs, path)):
        field = rule["not"]["required"][0]
        yield "E_STRUCTURE", f"{path}.{field}", "字段互斥"
    if "anyOf" in rule:
        # Prefer a failure inside the matching shape, e.g. the exact bad
        # coordinate in a camera target that may also be an entity ID.
        failures = []
        for option in rule["anyOf"]:
            failure = next(_issues(value, option, defs, path), None)
            if failure is None:
                break
            failures.append(failure)
        else:
            if isinstance(value, dict) and value.get("type") == "cut_in":
                yield "E_CUT_IN_CROP", path + ".crop_scale", ""
            else:
                yield max(failures, key=lambda item: len(item[1]))
    if isinstance(value, dict):
        yield from _object_issues(value, rule, defs, path)
    elif isinstance(value, list):
        if not rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", math.inf):
            yield "E_STRUCTURE", path, "数组长度不符合约束"
        if "items" in rule:
            seen = set()
            for index, item in enumerate(value):
                # Both unique arrays contain channel names only.
                if rule.get("uniqueItems") and isinstance(item, str):
                    if item in seen:
                        yield "E_STRUCTURE", f"{path}[{index}]", "声道重复"
                    seen.add(item)
                yield from _issues(item, rule["items"], defs, f"{path}[{index}]")
    elif isinstance(value, str):
        if "pattern" in rule:
            pattern = rule["pattern"]
            matches = re.fullmatch if pattern.endswith("$") else re.search
            if not matches(pattern, value):
                yield "E_STRUCTURE", path, "字符串格式错误"
        if len(value) > rule.get("maxLength", math.inf):
            yield "E_STRUCTURE", path, "字符串过长"
    elif type(value) in (int, float):
        if "minimum" in rule and value < rule["minimum"]:
            code = "E_START_NEGATIVE" if path.endswith(".at_ms") else "E_STRUCTURE"
            yield code, path, f"最小值为 {rule['minimum']}"
        if "maximum" in rule and value > rule["maximum"]:
            yield "E_STRUCTURE", path, f"最大值为 {rule['maximum']}"
        if "multipleOf" in rule and type(value) is float and value % rule["multipleOf"]:
            yield "E_PIXEL_COORDINATE", path, "只允许半像素测量值"
    if "if" in rule:
        failed = any(_issues(value, rule["if"], defs, path))
        branch = rule.get("else" if failed else "then", {})
        yield from _issues(value, branch, defs, path)


def _object_issues(value, rule, defs, path):
    """Keep source-specific errors at the exact field that failed validation."""
    for code, location, detail in _fields(value, rule, defs, path):
        if rule is defs.get("audio"):
            field = location[len(path) + 1:]
            source = value.get("source_type", "file")
            if field == "source_type":
                code = "E_AUDIO_SOURCE"
            elif field not in ("duration_ms", "loop") and not (field == "kind" and code == "E_REQUIRED"):
                if source == "synth_sfxr":
                    code = "E_SYNTH_SFXR"
                elif source == "synth_bgm":
                    code = "E_SYNTH_BGM"
                elif source == "file":
                    code = "E_AUDIO_FILE_PATH" if field == "path" else "E_AUDIO_SOURCE"
        elif rule is defs.get("event") and value.get("type") == "bgm_mix":
            if location[len(path) + 1:].split("[")[0] in ("gain", "mute_channels", "fade_ms"):
                code = "E_BGM_MIX"
        yield code, location, detail


def _fields(value, rule, defs, path):
    props = rule.get("properties", {})
    required = rule.get("required", [])
    extra = rule.get("additionalProperties", True)
    if "oneOf" in rule:
        # Disjoint payloads. Legacy audio without a discriminator is file-backed.
        field = "source_type" if "source_type" in props else "type"
        selected = value.get(field, props[field].get("default"))
        case = next((s for s in rule["oneOf"]
                     if s["properties"][field]["const"] == selected), None)
        if case:
            props = props | case["properties"]
            required = required + case.get("required", [])
            extra = rule["unevaluatedProperties"]
            if "anyOf" in case:
                yield from _issues(value, {"anyOf": case["anyOf"]}, defs, path)
    for name in required:
        if name not in value:
            cut = name == "entity" and value.get("type") == "cut_in"
            yield "E_CUT_IN_ENTITY" if cut else "E_REQUIRED", f"{path}.{name}", ""
    if len(value) < rule.get("minProperties", 0):
        yield "E_STRUCTURE", path, "映射不能为空"
    for key, item in value.items():
        child = f"{path}.{key}"
        if "propertyNames" in rule:
            yield from _issues(key, rule["propertyNames"], defs, child)
        if key not in props and extra is False:
            if child == "$.display.crt_scanlines" and item is True:
                yield "E_SCANLINES_DISABLED", child, ""
            else:
                yield "E_STRUCTURE", child, "未定义的字段"
        elif key in props or extra is not True:
            errors = _issues(item, props.get(key, extra), defs, child)
            for code, location, detail in errors:
                if key == "voice_blip" and key in props:
                    code = "E_VOICE_BLIP"
                elif key == "entity" and value.get("type") == "cut_in":
                    code = "E_CUT_IN_ENTITY"
                yield code, location, detail


def _specialize(code, path):
    """Translate shared primitive constraints to stable field diagnostics."""
    if code not in {"E_REQUIRED", "E_STRUCTURE", "E_ENUM"}:
        return code
    if path.endswith((".overlay", ".overlay.active")):
        return "E_OVERLAY_INACTIVE"
    if path.endswith(".overlay.tracks"):
        return "E_OVERLAY_EMPTY"
    if path.endswith(".at_ms"):
        return "E_TIMING"
    if code == "E_REQUIRED":
        return code
    if path.endswith((".after", ".offset_ms")):
        return "E_TIMING"
    if path.endswith(".zoom"):
        return "E_PIXEL_FRACTIONAL_ZOOM"
    if path.endswith(".crop_scale"):
        return "E_CUT_IN_CROP"
    if path.endswith((".duration_ms", ".frame_ms", ".pan_ms", ".hitstop_ms", ".interval_ms")):
        return "E_DURATION"
    if path.endswith((".facing", ".symbol")):
        return "E_ENUM"
    if re.search(r"\.(logical_canvas|logical_size|canvas_size|frame_size|safe_height)(\[\d+\]|\.width|\.height)?$", path):
        return "E_PIXEL_SIZE"
    if code != "E_ENUM" and re.search(r"\.(position|offset|to|target|anchor|amplitude)(\[\d+\]|\.[xy])?$", path):
        return "E_PIXEL_COORDINATE"
    return code


def check(document, kind, report, path="$"):
    """Validate a cartridge or manifest. Return True iff no issues were reported."""
    root = _schema(kind)
    valid = True
    for code, location, detail in _issues(document, root, root["$defs"], path):
        valid = False
        code = _specialize(code, location)
        if kind == "manifest" and code not in {"E_AUDIO_SOURCE", "E_AUDIO_FILE_PATH", "E_SYNTH_SFXR", "E_SYNTH_BGM"}:
            report("E_MANIFEST_INVALID", location, detail)
            if code not in {"E_PIXEL_SIZE", "E_PIXEL_COORDINATE", "E_DURATION"}:
                continue
        report(code, location, detail)
    return valid
