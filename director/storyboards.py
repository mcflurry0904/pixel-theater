"""Build a text-only continuity sheet from protocol.simulator.compile output."""

import json

_CHANNELS = {"live": "现场", "spotlight": "聚光", "overlay": "插播"}


def _fields(data, omit=()):
    return " ".join(f"{k}={json.dumps(v, ensure_ascii=False, separators=(',', ':'))}"
                    for k, v in data.items() if k not in omit)


def _source(ref, assets):
    if not ref:
        return "无"
    sound = assets[ref]
    source = sound["source_type"]
    details = sound.get("bgm") or sound.get("sfxr") or {}
    return f"{ref} {source} {_fields(details)}".strip()


def _actor(actor, assets):
    ref = actor["asset"]
    info = assets[ref]
    host = actor.get("attached_to")
    details = [
        f"{actor['id']} · {ref} · 站位 {actor['position']} 朝向 {actor.get('facing', 'right')}",
        f"尺寸 {info['logical_size']} 锚点 {info['anchor']}",
        f"状态 {actor.get('state') or '默认'} 滤镜 {actor.get('filter', 'none')}",
    ]
    if host:
        details.append(f"绑定 {host} 偏移 {actor['offset']}")
    if "portrait" in actor:
        details.append(f"头像 {actor['portrait']}")
    if "voice_blip" in actor:
        voice = actor["voice_blip"]
        details.append(f"声纹 voice_blip {_fields(voice)}")
    return " · ".join(details)


def _snapshot(title, state, assets):
    loops = state["looping_sfx"]
    yield f"**{title}**"
    yield ""
    for actor in state["entities"].values():
        yield "- " + _actor(actor, assets)
    if not state["entities"]:
        yield "- 空场"
    yield f"- 主轨 {_source(state['bgm'], assets)} · 播放位置 {state['bgm_offset_ms']} ms"
    yield f"- 混音 bgm_mix · {_fields(state['bgm_mix'])}"
    for ref, loop in loops.items():
        yield f"- 循环音效 {ref} · {_fields(loop)}"
    yield ""


def _dialogue(event):
    segments, count = [], 0
    for span in event["rich_text_spans"]:
        if span["type"] == "pause":
            segments.append(f"停顿 {span['duration_ms']} ms")
        else:
            count += len(span["text"])
            styles = list(filter(None, [span["color"], *span["effects"]]))
            segments.append(span["text"] + (f"（{'、'.join(styles)}）" if styles else ""))
    who = event["entity"]
    if "speaker_name" in event:
        who = f"{event['speaker_name']}（{who}）"
    portrait = f" · 头像 {event['portrait_state']}" if "portrait_state" in event else ""
    return (f"{who}“{event['text']}” · {event['box_style']} · {event['cps']} 字/秒"
            f"{portrait}  \n  rich_text_spans（原句 {count} 字） {' / '.join(segments)}")


def _events(beat, assets):
    overlay = beat["initial"]["overlay"]
    entries = []
    for event in beat["events"]:
        kind = event["type"]
        if kind == "say":
            text = _dialogue(event)
        elif kind == "spawn":
            text = _actor(event["entity"], assets)
        elif kind in ("bgm_play", "sfx"):
            text = _source(event["asset"], assets)
            text += " " + _fields(event, {"id", "type", "start_ms", "end_ms", "asset"})
        else:
            text = _fields(event, {"id", "type", "start_ms", "end_ms", "interrupts"})
        if "interrupts" in event:
            text += f" · 打断 {event['interrupts']}"
        entries.append((event["start_ms"], event["end_ms"], f"{event['id']} · {kind} · {text}"))
    if overlay["active"]:
        for i, track in enumerate(overlay["tracks"], 1):
            start = track["at_ms"]
            details = _fields(track, {"at_ms", "duration_ms"})
            entries.append((start, start + track["duration_ms"], f"插播轨 {i} · {details}"))
    # Stable sort leaves simultaneous commands in protocol execution order.
    for start, end, text in sorted(entries, key=lambda item: item[0]):
        window = str(start) if end == start else f"{start}–{end}"
        yield f"- **{window} ms** · {text.rstrip()}"
    if not entries:
        yield "- 本拍无事件"


def readout(timeline: dict) -> str:
    """Preserve compiled beat-local times. Include transitions in film offsets."""
    settings, assets = timeline["stage"], timeline["assets"]
    box = settings["dialogue_box"]
    lines = [
        "# 纯文本场记单",
        "",
        f"协议 {timeline['version']} · 画布 {settings['logical_canvas']} · {settings['perspective']}"
        f" · {settings['grid_preset']} · 扫描线禁用 · {_fields(timeline['display'])}",
        f"底部对话框 {_fields(box)}",
    ]
    if box["layout"] == "bottom_overlay_safe":
        lines.append(f"脚底须在 y < {settings['logical_canvas'][1] - box['safe_height']}。")
    lines += [
        "", "各拍标全片起点。事件以拍首为零点，同刻按编译顺序。对白保留原句与 BBCode，打断时按实际终点截断。",
        "主轨快照记录增益与静音目标。渐变见事件窗口，文件音频仅受增益影响。",
    ]
    offset = 0
    for scene in timeline["scenes"]:
        lines += ["", f"## Scene {scene['id']} · 背景 {scene['background']}", ""]
        if "transition_in" in scene:
            lines.append(f"入场 {offset} ms · {_fields(scene['transition_in'])}")
            offset += scene["transition_in"].get("duration_ms", 0)
        for beat in scene["beats"]:
            initial = beat["initial"]
            channel = beat["channel"]
            duration = beat["duration_ms"]
            lines += [
                "", f"### Beat {beat['id']} · {_CHANNELS[channel]} {channel} · 起点 {offset} ms · 时长 {duration} ms",
                "", f"- 世界 world · {_fields(initial['world'])}",
                f"- 镜头 camera · {_fields(initial['camera'])}",
                f"- 遮罩 overlay · {_fields(initial['overlay'], {'tracks'})}",
                "", *_snapshot("拍首", initial, assets),
                "**毫秒事件流**", "", *_events(beat, assets),
                "", *_snapshot("拍尾", beat["final"], assets),
            ]
            offset += duration
        if "transition_out" in scene:
            lines.append(f"出场 {offset} ms · {_fields(scene['transition_out'])}")
            offset += scene["transition_out"].get("duration_ms", 0)
    lines += ["", f"全片时长（含转场） {offset} ms"]
    return "\n".join(lines) + "\n"
