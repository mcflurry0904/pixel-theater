"""Executable acceptance matrix. Each injected fault also goes through a fresh CLI."""

import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from . import simulator, validator
from ._contract import check_studio
from ._hygiene import check_hygiene

_ROOT = Path(__file__).resolve().parent
_EXAMPLES = _ROOT / "examples"
_COMEDY = _EXAMPLES / "office_comedy.json"
_ADVENTURE = _EXAMPLES / "multi_scene_adventure.json"
_WARNINGS = _EXAMPLES / "warnings_showcase.json"
_DELETE = object()


def _require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def _cli(file, success):
    result = subprocess.run([sys.executable, "-B", "-m", "protocol", "validate", str(file), "--json"],
                            cwd=_ROOT.parent, capture_output=True, encoding="utf-8", timeout=20)
    _require((result.returncode == 0) == success, f"退出码 {result.returncode} {result.stderr}")
    return json.loads(result.stdout)


def _golden(file):
    report = validator.validate(file)
    _require(report["ok"] and not report["errors"], report["errors"])
    expected = Counter(validator.WARNINGS.keys()) if file == _WARNINGS else Counter()
    found = Counter(w["code"] for w in report["warnings"])
    _require(found == expected, f"告警 {found} 预期 {expected}")
    _require(_cli(file, True) == report, "CLI 与接口结果不一致")
    return simulator.compile(file)


def _mutations():
    """Each row replaces, deletes or inserts one value at one original path."""
    scene = "$.scenes[0]"
    entities = scene + ".entities"
    beats = scene + ".beats"
    intro = beats + "[0].events"
    focus = beats + "[1]"
    insert = beats + "[3].overlay"
    slash = focus + ".events[2]"
    reply = intro + "[4]"
    pick = intro + "[3]"
    voice = entities + "[1].voice_blip"
    mix = beats + "[3].events[0]"
    apu = "$.asset_packs[2].manifest.assets"
    # An added event reports the exact bad subfield, not just the new event's path.
    for code, path, value in (
        ("E_REQUIRED", "$.stage.pixel_snap", _DELETE),
        ("E_ENUM", beats + "[0].channel", "pause"),
        ("E_STRUCTURE", "$.display.unknown", True),
        ("E_SCANLINES_DISABLED", "$.display.crt_scanlines", True),
        ("E_RICH_TEXT_UNKNOWN_TAG", reply + ".text", "[flash]啊[/flash]"),
        ("E_RICH_TEXT_MISMATCH", reply + ".text", "[shake]啊"),
        ("E_RICH_TEXT_MISMATCH", reply + ".text", "[red][shake]啊[/red][/shake]"),
        ("E_RICH_TEXT_PAUSE", reply + ".text", "啊[p=0]"),
        ("E_RICH_TEXT_PAUSE", reply + ".text", "啊[p=3001]"),
        ("E_RICH_TEXT_PAUSE", reply + ".text", "啊[p=x]"),
        ("E_AUDIO_SOURCE", apu + ".ping.source_type", "auto"),
        ("E_AUDIO_FILE_PATH", "$.asset_packs[1].manifest.assets.bounce.path", _DELETE),
        ("E_SYNTH_SFXR", apu + ".ping.sfxr", _DELETE),
        ("E_SYNTH_SFXR", apu + ".ping.sfxr.frequency_hz", 0),
        ("E_SYNTH_SFXR", apu + ".ping.sfxr.decay_ms", 149),
        ("E_SYNTH_BGM", apu + ".skip.bgm", _DELETE),
        ("E_SYNTH_BGM", apu + ".skip.bgm.channels[1]", "lead"),
        ("E_SYNTH_BGM", apu + ".skip.bgm.track_id", " "),
        ("E_VOICE_BLIP", voice + ".waveform", "unknown"),
        ("E_VOICE_BLIP", voice + ".emotion_mod", 1),
        ("E_VOICE_BLIP", voice + ".base_midi", 64),
        ("E_BGM_MIX", mix + ".gain", 101),
        ("E_BGM_MIX", mix + ".gain", 50.0),
        ("E_BGM_MIX", mix + ".mute_channels[1]", "lead"),
        ("E_BGM_MIX", mix + ".mute_channels[0]", "auto"),
        ("E_BGM_MIX", mix + ".fade_ms", -1),
        ("E_PIXEL_COORDINATE", intro + "[1].to[1]", 80.5),
        ("E_PIXEL_COORDINATE", focus + ".events[6].amplitude", 1.0),
        ("E_PIXEL_SIZE", "$.stage.logical_canvas[0]", 240.5),
        ("E_PIXEL_FRACTIONAL_ZOOM", focus + ".camera.zoom", 1.8),
        ("E_PIXEL_ENTITY_SCALE", entities + "[0].scale", 2),
        ("E_DURATION", intro + "[1].duration_ms", -1),
        ("E_MANIFEST_MISSING", "$.asset_packs[0].manifest", "absent.json"),
        ("E_MANIFEST_INVALID", "$.asset_packs[1].manifest", "broken.json"),
        ("E_PACK_ID", "$.asset_packs[0].pack_id", "other"),
        ("E_ASSET_UNKNOWN", entities + "[1].asset", "art:absent"),
        ("E_ASSET_UNKNOWN", insert + ".tracks[0].asset", "absent:card"),
        ("E_STATE_UNKNOWN", focus + ".events[3].state", "missing"),
        ("E_STATE_UNKNOWN", intro + "[2].portrait_state", "missing"),
        ("E_BACKGROUND_KIND", scene + ".background", "art:table"),
        ("E_BGM_KIND", intro + "[0].asset", "chip:blip"),
        ("E_SFX_KIND", focus + ".events[4].asset", "chip:night"),
        ("E_SFX_KIND", entities + "[0].voice_blip.asset", "art:hare"),
        ("E_VISUAL_KIND", entities + "[0].portrait", "chip:blip"),
        ("E_GRID_MISMATCH", "$.stage.grid_preset", "retro"),
        ("E_CANVAS_MISMATCH", "$.stage.logical_canvas", [160, 90]),
        ("E_PERSPECTIVE_MISMATCH", "$.stage.perspective", "top_down"),
        ("E_BEAT_DUPLICATE", focus + ".id", "1.1"),
        ("E_ENTITY_UNKNOWN", intro + "[1].entity", "lost"),
        ("E_ENTITY_DUPLICATE", entities + "[1].id", "hare"),
        ("E_EVENT_DUPLICATE", intro + "[3].id", "walk"),
        ("E_TIMING", reply + ".at_ms", 100),
        ("E_AFTER_UNKNOWN", reply + ".after", "absent"),
        ("E_AFTER_CYCLE", intro + "[3].after", "doubt"),
        ("E_AFTER_CYCLE", focus + ".events[3].after", "crash"),
        ("E_START_NEGATIVE", reply + ".offset_ms", -5000),
        ("E_START_NEGATIVE", intro + "[0].at_ms", -1),
        ("E_INTERRUPT_UNKNOWN", reply + ".interrupts", "aside"),
        ("E_INTERRUPT_TYPE", reply + ".interrupts", "walk"),
        ("E_INTERRUPT_ORDER", reply + ".interrupts", "reply"),
        ("E_INTERRUPT_ORDER", intro + "[2].interrupts", "reply"),
        ("E_OVERLAY_INACTIVE", insert + ".active", False),
        ("E_OVERLAY_EMPTY", insert + ".tracks", []),
        ("E_CUT_IN_CROP", slash + ".crop_scale", _DELETE),
        ("E_CUT_IN_CROP", slash + ".crop_scale", 1.5),
        ("E_CUT_IN_ENTITY", slash + ".entity", "lost"),
        ("E_CUT_IN_ENTITY", slash + ".entity", _DELETE),
        ("E_POSITION_BOUNDS", entities + "[0].position", [-1, 100]),
        ("E_MOVE_BOUNDS", intro + "[1].to", [240, 110]),
        ("E_COLLISION", intro + "[1].to", [180, 112]),
        ("E_COLLISION", entities + "[1].position", [47, 112]),
    ):
        yield _COMEDY, code, path, value, path

    # Keep the negative offset but remove permission to cut off the earlier line.
    yield _COMEDY, "E_DIALOGUE_OVERLAP", reply + ".interrupts", _DELETE, reply

    second = focus + ".events"
    for code, path, value in (
        ("E_SCENE_DUPLICATE", "$.scenes[1].id", "bridge"),
        ("E_ENTITY_DEAD", second + "[3].entity", "spark"),
        ("E_SPAWN_DUPLICATE", second + "[0].entity.id", "lamp"),
        ("E_ATTACH_HOST_UNKNOWN", pick + ".host", "missing"),
        ("E_ATTACH_CYCLE", pick + ".host", "lamp"),
        ("E_MOTION_CONFLICT", intro + "[4].entity", "lamp"),
        ("E_FACE_TARGET_UNKNOWN", intro + "[5].facing", "target:missing"),
        ("E_DIALOGUE_SAFE", entities + "[1].position", [56, 111]),
        ("E_DIALOGUE_SAFE", intro + "[4].to", [132, 112]),
        ("E_ENTITY_UNKNOWN", "$.scenes[1].beats[0].events[1].entity", "guide"),
    ):
        yield _ADVENTURE, code, path, value, path

    path = second + "[4]"
    for code, field, payload in (
        ("E_ATTACH_HOST_DEAD", "host", dict(type="attach", entity="lamp", host="spark")),
        ("E_FACE_TARGET_DEAD", "facing", dict(type="face", entity="guide", facing="target:spark")),
        ("E_ATTACH_CYCLE", "host", dict(type="attach", entity="scout", host="lamp")),
    ):
        yield _ADVENTURE, code, path, dict(id="late", after="fade", **payload), path + "." + field


def _poison(folder, file, code, path, value, expected):
    data = json.loads(file.read_text(encoding="utf-8"))
    # The scratch cartridge lives one directory away from the examples.
    for pack in data["asset_packs"]:
        pack["manifest"] = "../examples/" + pack["manifest"]
    keys = [int(k) if k.isdecimal() else k for k in re.findall(r"\w+", path)]
    root = data
    if ".manifest.assets." in path:
        # Edit one field of a private pack copy. Keep both diagnostics rooted
        # at the cartridge mount, including the original asset and field.
        pack = data["asset_packs"][keys[1]]
        root = json.loads((folder / pack["manifest"]).read_text(encoding="utf-8"))
        pack["manifest"] = "pack.json"
        keys = keys[3:]
    obj = root
    for key in keys[:-1]:
        obj = obj[key]
    key = keys[-1]
    if value is _DELETE:
        del obj[key]
    elif isinstance(obj, list) and key == len(obj):
        obj.append(value)
    else:
        obj[key] = value

    if root is not data:
        (folder / "pack.json").write_text(json.dumps(root), encoding="utf-8")
    source = folder / "fault.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    api = validator.validate(data, base_dir=folder)
    cli = _cli(source, False)
    for result in (api, cli):
        _require(result["ok"] is False, result)
        matches = [item for item in result["errors"]
                   if item["code"] == code and item["location"] == expected]
        _require(matches and matches[0]["severity"] == "error" and matches[0]["message"],
                 f"预期 {code} @ {expected}，实得 {result['errors']}")
    _require(api == cli, "两次诊断不同")


def _invariants(comedy, adventure):
    room = comedy["scenes"][0]["beats"]
    bridge, shore = [s["beats"] for s in adventure["scenes"]]
    a, b, c = [beat["final"] for beat in bridge]
    new = shore[0]["initial"]
    live = room[2]["initial"]
    focus = room[1]["initial"]
    first = {e["id"]: e for e in room[0]["events"]}
    yield "桌面跨拍", all(beat[s]["entities"]["table"]["state"] == "flipped"
                          for beat in room[2:4] for s in ("initial", "final"))
    yield "滤镜跨拍", live["entities"]["rook"]["filter"] == "grayscale"
    yield "特写生效", (focus["world"]["paused"] and focus["world"]["dim_level"] == 2
                       and focus["camera"]["zoom"] == 2 and focus["camera"]["target"] == "hare")
    yield "回到现场", (live["world"] == {"paused": False, "dim_mode": "none", "dim_level": 0}
                       and live["camera"]["zoom"] == 1 and live["camera"]["target"] is None)
    yield "插播复原", (room[3]["initial"]["overlay"]["active"] and room[3]["duration_ms"] == 1200
                       and not room[4]["initial"]["overlay"]["active"] and not room[4]["initial"]["overlay"]["tracks"])
    variant = json.loads(_COMEDY.read_text(encoding="utf-8"))
    variant["scenes"][0]["beats"][4].update(channel="spotlight", camera={"zoom": 2})
    spotlight = simulator.compile(variant, _EXAMPLES)["scenes"][0]["beats"][4]
    yield "插播直切特写", (spotlight["initial"]["overlay"] == dict(active=False, layout="center_card", tracks=[])
                           and spotlight["duration_ms"] == 520)
    yield "分轨复原", (room[3]["final"]["bgm_mix"] == dict(gain=55, mute_channels=["lead", "noise"])
                       and room[4]["initial"]["bgm_mix"] == dict(gain=100, mute_channels=[])
                       and room[3]["final"]["bgm"] == room[4]["initial"]["bgm"] == "builtin_apu:skip")
    yield "合成配方与声纹", (comedy["assets"]["builtin_apu:ping"]["sfxr"]["frequency_hz"] == 880
                             and comedy["assets"]["builtin_apu:skip"]["bgm"]["track_id"] == "skip"
                             and focus["entities"]["rook"]["voice_blip"]["emotion_mod"] is True)
    line = first["reply"]
    yield "高亮震字", line["rich_text_spans"][3] == dict(type="text", text="脚", color="red", effects=["shake"])
    yield "气口计时", (line["rich_text_spans"][1] == dict(type="pause", duration_ms=180)
                       and line["end_ms"] - line["start_ms"] == 800 + 180)
    events = variant["scenes"][0]["beats"][0]["events"]
    for n in (25, 26):
        events[4]["text"] = "[wave][gold]" + "啊" * n + "[/gold][p=1][/wave]"
        report = validator.validate(variant, _EXAMPLES)
        warnings = [w["code"] for w in report["warnings"]]
        yield f"可见字数 {n}", report["ok"] and warnings == ([] if n == 25 else ["W_DIALOGUE_TOO_LONG"])
    del events[4]["interrupts"]
    errors = validator.validate(variant, _EXAMPLES)["errors"]
    yield "未声明抢话", [(e["code"], e["location"]) for e in errors] == [
        ("E_DIALOGUE_OVERLAP", "$.scenes[0].beats[0].events[4]")]
    yield "负偏移抢话", first["promise"]["end_ms"] == first["reply"]["start_ms"] == 1015
    yield "并行与局部时钟", first["walk"]["start_ms"] == first["promise"]["start_ms"] == room[1]["events"][0]["start_ms"] == 0
    yield "切断主轨", focus["bgm"] == "chip:bounce" and room[1]["final"]["bgm"] is None
    yield "正向跟随", (a["entities"]["lamp"]["position"] == [141, 88] and
                       a["entities"]["lamp"]["attached_to"] == "scout" and a["entities"]["lamp"]["facing"] == "right")
    yield "镜像跟随", b["entities"]["lamp"]["position"] == [73, 88] and b["entities"]["lamp"]["facing"] == "left"
    yield "解绑停留", (c["entities"]["lamp"]["attached_to"] is None and c["entities"]["lamp"]["position"] == [73, 88]
                       and c["entities"]["scout"]["position"] == [160, 100])
    yield "自动朝向", a["entities"]["scout"]["facing"] == "right" and b["entities"]["scout"]["facing"] == "left"
    yield "目标朝向", a["entities"]["guide"]["facing"] == "left" and c["entities"]["scout"]["facing"] == "right"
    yield "换场隔离", set(new["entities"]) == {"lamp"} and new["entities"]["lamp"]["position"] == [190, 94]
    yield "主轨替换", b["bgm"] == "chip:night" and c["bgm"] == new["bgm"] == "chip:bounce"
    yield "循环音效清场", set(c["looping_sfx"]) == {"chip:wind", "chip:bell"} and set(new["looping_sfx"]) == {"chip:bell"}
    yield "字节确定性", all(
        json.dumps(timeline, ensure_ascii=False).encode() ==
        json.dumps(simulator.compile(file), ensure_ascii=False).encode()
        for file, timeline in ((_COMEDY, comedy), (_ADVENTURE, adventure)) for _ in range(2)
    )


def run():
    failures = []
    counts = dict(golden=0, mutations=0, error_codes=0, invariants=0, studio=0, hygiene=0)
    result = {"counts": counts, "failures": failures}

    def attempt(group, name, func, *args):
        try:
            value = func(*args)
        except Exception as exc:
            failures.append(f"{name} — {type(exc).__name__} {exc}")
            return False
        counts[group] += 1
        return value if value is not None else True

    timelines = {file: attempt("golden", file.name, _golden, file)
                 for file in (_COMEDY, _ADVENTURE, _WARNINGS)}
    covered = set()
    with tempfile.TemporaryDirectory(dir=_ROOT) as tmp:
        folder = Path(tmp)
        (folder / "broken.json").write_text("{", encoding="utf-8")
        for case in _mutations():
            _, code, path, _, _ = case
            if attempt("mutations", code + " " + path, _poison, folder, *case):
                covered.add(code)
    counts["error_codes"] = len(covered)
    if covered != set(validator.ERRORS) or counts["mutations"] < 22:
        failures.append(f"投毒覆盖不足 {sorted(set(validator.ERRORS) ^ covered)}")
    if timelines[_COMEDY] and timelines[_ADVENTURE]:
        try:
            for name, passed in _invariants(timelines[_COMEDY], timelines[_ADVENTURE]):
                if passed:
                    counts["invariants"] += 1
                else:
                    failures.append(name)
        except Exception as exc:
            failures.append(f"沙盘异常 {exc}")
    result["studio"] = attempt("studio", "工坊契约", check_studio)
    result["files_checked"] = attempt("hygiene", "目录边界", check_hygiene)
    result["ok"] = not failures
    return result
