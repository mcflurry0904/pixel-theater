"""Deterministic rehearsal fixture. Only the explicit mock provider calls this."""

from copy import deepcopy
import re

_LONG = "我今天特意来到这里就是为了让所有人都明白我真的一点也不害怕自己的[gold]回声[/gold]。"
_SHORT = "我才[p=180]不[red][shake]怕[/shake][/red]！"
_PLAIN = "主角试了试回声。"
_TWIST = "主角自封胆王，却被自己的回声吓得投降。"


def _writer(context):
    script = context.get("script.md", f"""# 胆王

## 总纲
{_PLAIN}

## Scene s1 空场

### Beat b1 [Live]
[BGM] 轻快鼓点。主角挺胸。
主角：“{_LONG}”

### Beat b2 [Spotlight]
[静音] [停顿] 主角竖起耳朵。
[Cut-in] 回声：“怕！” [SFX] 清脆一响。

### Beat b3 [Overlay]
脑内插播：回声测试结束。
""")
    notes = context.get("script-notes.md", "")
    if "压短" in notes:
        script = script.replace(_LONG, _SHORT)
    if "投降" in notes:
        script = script.replace(_PLAIN, _TWIST).replace("回声测试结束", "胆王举手投降")
    human = notes.partition("## 人类补刀")[2]
    if "眨眼" in human:
        script = script.replace("主角挺胸。", "主角眨眼，挺胸。")
    if "发抖" in human:
        script = script.replace("主角竖起耳朵。", "主角竖起耳朵，双腿发抖。")
    return script


def _opening_line(script):
    match = re.search(r"(?m)^主角[：:][ \t]*(.+)$", script)
    return match[1].strip().strip('“”"') if match else ""


def _script_critic(context):
    script = context["script.md"]
    items = []
    line = _opening_line(script)
    size = len(re.sub(r"\[.*?\]", "", line))
    if size > 25:
        items.append(dict(priority="P0", question=f"第一拍足足 {size} 字，谁还等得及听回声？",
                          direction="压短到 25 字以内，只留一句逞强。"))
    if _PLAIN in script:
        items.append(dict(priority="P1", question="测完就走，戏眼在哪里？",
                          direction="让胆王被自己的回声吓到投降，反转前面的豪言。"))
    return dict(summary="先减字，再找反差。" if items else "反转成立。", items=items)


def _casting(context):
    assets = {f"{pack}:{key}": asset for pack, doc in context["inventory"].items()
              for key, asset in doc["assets"].items()}
    mapping = {"配乐": "builtin_apu:skip", "提示音": "builtin_apu:ping"}
    missing = []
    for kind, name, label, desc, size in (
        ("background", "布景", "空场", "侧视像素空场，地面平坦", [240, 135]),
        ("character", "主角", "胆王", "侧视像素小个子，挺胸站立", [32, 40]),
    ):
        options = [ref for ref, asset in assets.items() if asset["kind"] == kind]
        if options:
            mapping[name] = options[0]
        else:
            missing.append(dict(id=kind, kind=kind, label=label, description=desc,
                                logical_size=size, frames=1))
    voices, states = {}, {}
    if "主角" in mapping:
        voices["主角"] = dict(waveform="pulse25", base_hz=220, attack_ms=3,
                             decay_ms=40, interval_ms=60, emotion_mod=True)
        hero = mapping["主角"]
        if "眨眼" in context["script.md"] and "blink" in assets[hero].get("states", {}):
            states["眨眼"] = dict(asset=hero, state="blink")
    return dict(mapping=mapping, states=states, voice_blip=voices, missing=missing,
                fallbacks=["第二拍用上身裁切代替专用切入肖像。"])


def _first_draft(context):
    cast, script = context["casting.json"], context["script.md"]
    line = _opening_line(script)
    if not line:
        raise ValueError("离线 mock 的固定三拍排戏需要保留主角对白")
    refs = cast["mapping"]
    pack = context["inventory"][refs["布景"].split(":")[0]]
    stage = {key: pack[key] for key in ("grid_preset", "logical_canvas", "perspective")}
    stage.update(pixel_snap=True, dialogue_box=dict(layout="bottom_dock", font_preset="pixel_8"))
    w, h = stage["logical_canvas"]
    actor = dict(id="hero", asset=refs["主角"], position=[w // 2, h * 4 // 5],
                 facing="right", voice_blip=cast["voice_blip"]["主角"])
    if "眨眼" in cast["states"]:
        actor["state"] = cast["states"]["眨眼"]["state"]
    opening = dict(id="b1", channel="live", events=[
        dict(id="play", type="bgm_play", asset=refs["配乐"], at_ms=0),
        dict(id="boast", type="say", entity="hero", at_ms=0, cps=8, box_style="shout",
             text=line),
    ])
    # Deliberately fail validation first, then leave a timing defect for the critic.
    echo = dict(id="b2", channel="spotlight", camera=dict(target="hero", zoom=1.5),
                world=dict(paused=True, dim_mode="dither", dim_level=2), events=[
                    dict(id="hush", type="bgm_mix", at_ms=0, gain=0, mute_channels=["lead"]),
                    dict(id="echo", type="cut_in", at_ms=0, entity="hero", crop_scale=2,
                         shout_text="怕！", slash_angle=-20, palette_accent="#ffce42",
                         duration_ms=600, hitstop_ms=80),
                    dict(id="ping", type="sfx", at_ms=0, asset=refs["提示音"]),
                ])
    if "发抖" in script:
        echo["events"].append(dict(id="fear", type="jitter", entity="hero", amplitude=1,
                                   at_ms=0, duration_ms=300))
    final = dict(id="b3", channel="overlay", overlay=dict(active=True, tracks=[
        dict(at_ms=0, duration_ms=800, text=script.split("脑内插播：")[-1].strip())
    ]), events=[dict(id="resume", type="bgm_mix", at_ms=0, gain=80,
                    mute_channels=[], fade_ms=180)])
    scene = dict(id="s1", background=refs["布景"], entities=[actor], beats=[opening, echo, final])
    return dict(version="0.1.1", stage=stage, scenes=[scene], asset_packs=context["asset_packs"])


def _director(context):
    if "draft.json" not in context:
        return _first_draft(context)
    draft = deepcopy(context["draft.json"])
    opening, echo, final = draft["scenes"][0]["beats"]
    if context.get("errors"):
        for error in context["errors"]:
            if (error["code"] == "E_PIXEL_FRACTIONAL_ZOOM"
                    and error["location"] == "$.scenes[0].beats[1].camera.zoom"
                    and error["message"]):
                echo["camera"]["zoom"] = 2
        return draft
    # Simulate an overreaching edit. The orchestrator must discard it unless b1 is named.
    opening["events"][1]["cps"] += 1
    for ticket in context["tickets"]:
        if ticket["beat_id"] == "b2":
            for event in echo["events"]:
                if event["id"] in ("echo", "ping"):
                    event["at_ms"] += 300
        if ticket["beat_id"] == "b3":
            final["overlay"]["tracks"][0]["duration_ms"] += 400
    return draft


def _critic(context):
    beat = context["draft.json"]["scenes"][0]["beats"][1]
    cut = next(e for e in beat["events"] if e["type"] == "cut_in")
    if cut["at_ms"] == 0:
        return dict(summary="反转太急，复核第二拍。", items=[
            dict(priority="P0", scene_id="s1", beat_id="b2", issue="回声紧贴豪言，吃掉静默。",
                 direction="切入与音效同步延后，先留一口气。")
        ])
    return dict(summary="胆王反转成立，第二拍裁切与音效同步。", items=[])


def respond(role: str, context: dict):
    return {"writer": _writer, "script_critic": _script_critic, "casting": _casting,
            "director": _director, "critic": _critic}[role](context)
