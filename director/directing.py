"""Protocol validation, bounded healing, and publication of a playable revision."""

import json
from copy import deepcopy
from pathlib import Path

from protocol import simulator, validator

from . import grill, storyboards

_SCHEMA = Path(validator.__file__).parent / "schemas/cartridge.schema.json"


def _references(value, path="$"):
    if isinstance(value, list):
        for i, element in enumerate(value):
            yield from _references(element, f"{path}[{i}]")
    elif isinstance(value, dict):
        for field, element in value.items():
            child = f"{path}.{field}"
            if field in ("background", "asset", "portrait", "portrait_asset"):
                yield child, element
            else:
                yield from _references(element, child)


def _entities(draft):
    for i, scene in enumerate(draft["scenes"]):
        for j, actor in enumerate(scene["entities"]):
            yield f"$.scenes[{i}].entities[{j}]", actor
        for j, beat in enumerate(scene["beats"]):
            for k, event in enumerate(beat["events"]):
                if event["type"] == "spawn":
                    yield f"$.scenes[{i}].beats[{j}].events[{k}].entity", event["entity"]


def validate(draft, mounts, cast, root):
    # Model-supplied paths must never be opened, even to diagnose a bad mount.
    if draft.get("asset_packs") != mounts:
        return dict(ok=False, warnings=[], errors=[dict(code="E_PACK_ID", severity="error",
                    location="$.asset_packs", message="必须原样复制当前挂载清单")])
    report = validator.validate(draft, base_dir=root)
    if report["ok"]:
        if draft["version"] != "0.1.1":
            report["errors"].append(dict(code="E_ENUM", severity="error",
                location="$.version", message="新卡带须使用 0.1.1"))
            report["ok"] = False
        allowed = set(cast["mapping"].values())
        allowed.update(v["asset"] for v in cast["voice_blip"].values() if "asset" in v)
        for location, ref in _references(draft):
            if ref not in allowed:
                report["errors"].append(dict(code="E_ASSET_UNKNOWN", severity="error",
                    location=location, message=f"选角白名单未授权 {ref}"))
                report["ok"] = False
        voices = {}
        for name, voice in cast["voice_blip"].items():
            voices.setdefault(cast["mapping"][name], []).append(voice)
        for location, actor in _entities(draft):
            approved = voices.get(actor["asset"], [None])
            if actor.get("voice_blip") not in approved:
                report["errors"].append(dict(code="E_VOICE_BLIP", severity="error",
                    location=location + ".voice_blip", message="声纹与选角分配不符"))
                report["ok"] = False
    return report


def rehearse(ws, provider, context, limit, review=None):
    number = ws.state["draft"] + 1
    context["schema"] = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    # An error at a beat may require a scene-level declaration. Only review
    # tickets impose a lock, always against the last published revision.
    locked = None
    if review is not None:
        locked = ws.checked("draft.json", number - 1)
        allowed = frozenset(grill.ticket_key(t) for t in review["items"])
        context.update({"draft.json": deepcopy(locked),
                        "fix-tickets.md": grill.render(review, True),
                        "tickets": review["items"]})

    # Keep failed attempts even if the user retries after the limit or a network failure.
    attempt = ws.state.get("attempts", 0) + 1
    ws.save(ws.state["phase"], attempts=attempt)
    log = []
    for step in range(limit + 1):
        draft = provider.ask("director", context)
        if not isinstance(draft, dict):
            raise ValueError("导演应返回 JSON 对象")
        prefix = f"rounds/attempt_{attempt}_{step}"
        ws.put(prefix + ".json", draft)
        report = None
        if locked is not None:
            try:
                draft, blocked = grill.merge_locked(locked, draft, allowed)
            except ValueError as exc:
                # Preserve the malformed response in rounds only. A retry starts
                # from the trusted revision and the same set of tickets.
                draft = deepcopy(locked)
                report = dict(ok=False, warnings=[], errors=[dict(
                    code="E_STRUCTURE", severity="error", location="$.scenes",
                    message=f"{exc}，请按原有场拍 ID 返回包含全部点名拍的完整卡带")])
            else:
                if blocked:
                    log.extend(dict(step=step, **entry) for entry in blocked)
                    ws.put(f"rounds/intercepts_{attempt}.json", log)
        if report is None:
            report = validate(draft, context["asset_packs"], context["casting.json"], ws.root)
        ws.put(prefix + "_validation.json", report)
        if report["ok"]:
            break
        ws.save(ws.state["phase"], validation=report)
        if step == limit:
            raise validator.ValidationError(report)
        context.update({"draft.json": draft, "errors": report["errors"]})

    timeline = simulator.compile(draft, base_dir=ws.root)
    readout = storyboards.readout(timeline)
    for name, data in (("draft.json", draft), ("timeline.json", timeline),
                       ("storyboard-readout.md", readout)):
        ws.snapshot(name, number, data)
    ws.save("DRAFT_REVIEW", draft=number, validation=report, heal_rounds=step,
            intercepts=log, reviewed=False)
