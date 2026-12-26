"""Compile checked events at discrete time boundaries, without a frame clock."""

from collections import defaultdict, deque
from copy import deepcopy
from fractions import Fraction

from ._timing import schedule
from .validator import ValidationError, _process

_DEFAULT_MIX = {"gain": 100, "mute_channels": []}
_DEFAULTS = {
    "world": {"paused": False, "dim_mode": "none", "dim_level": 0},
    "camera": {"zoom": 1, "target": None, "pan_ms": 0, "clamp_to_bounds": True},
    "overlay": {"active": False, "layout": "center_card", "tracks": []},
}


def compile(source, base_dir=None):
    """Return a detached JSON timeline or raise ValidationError with the report."""
    report, timeline = _process(source, base_dir)
    if not report["ok"]:
        raise ValidationError(report)
    return timeline


def _facing(actor, target_x, mode="auto"):
    x = actor["position"][0]
    if x == target_x or mode == "keep":
        return actor["facing"]
    return "right" if (target_x > x) != (mode == "backward") else "left"


def _position(move, now):
    elapsed = now - move["start_ms"]
    duration = move["duration_ms"]
    return [round(Fraction(a * duration + (b - a) * elapsed, duration))
            for a, b in zip(move["from"], move["to"])]


class _Stage:
    def __init__(self, stage, assets, report):
        self.assets = assets
        self.report = report
        self.width, self.height = stage["logical_canvas"]
        box = stage["dialogue_box"]
        self.safe = box["safe_height"] if box["layout"] == "bottom_overlay_safe" else 0
        if self.safe >= self.height:
            report("E_DIALOGUE_SAFE", "$.stage.dialogue_box.safe_height")
        self.bgm = None
        self.bgm_offset = 0
        self.loops = {}
        self.cut_ins = 0

    def asset(self, ref, path, kind="visual"):
        item = self.assets.get(ref)
        if item is None:
            self.report("E_ASSET_UNKNOWN", path, ref)
        elif kind == "visual":
            if "logical_size" not in item:
                self.report("E_VISUAL_KIND", path, ref)
            else:
                return item
        elif item["kind"] == kind:
            return item
        else:
            codes = {"background": "E_BACKGROUND_KIND", "bgm": "E_BGM_KIND", "sfx": "E_SFX_KIND"}
            self.report(codes[kind], path, ref)
        return None

    def state(self, ref, name, path):
        if name is not None and name not in self.assets.get(ref, {}).get("states", {}):
            self.report("E_STATE_UNKNOWN", path, name)

    def place(self, actor, position, path, move=False):
        x, y = position
        if not (0 <= x < self.width and 0 <= y < self.height):
            self.report("E_MOVE_BOUNDS" if move else "E_POSITION_BOUNDS", path, position)
            return
        asset = self.assets.get(actor["asset"], {})
        if self.safe and "logical_size" in asset:
            # Trimmed frames of the same pose may have different bottom anchors.
            pose = asset.get("states", {}).get(actor["state"], {})
            pack = actor["asset"].split(":")[0]
            frames = [self.assets[f"{pack}:{slot}"] for slot in pose.get("slots", [])]
            for frame in frames or [asset]:
                h = frame["logical_size"][1]
                anchor = frame["anchor"]
                ay = anchor[1] if isinstance(anchor, list) else (0 if anchor == "top_left" else h)
                if y + h - ay >= self.height - self.safe:
                    self.report("E_DIALOGUE_SAFE", path, actor["id"])
                    break

    def stationary(self, actor, path):
        if actor["kind"] != "character" or actor["attached_to"] or actor["id"] in self.moves:
            return
        x, y = actor["position"]
        if min(x, self.width - 1 - x) < 4:
            self.report("W_CHARACTER_EDGE", path, actor["id"])
        for other in self.entities.values():
            if (other is actor or other["kind"] != "character" or other["attached_to"]
                    or other["id"] in self.moves):
                continue
            ox, oy = other["position"]
            if (ox - x) ** 2 + (oy - y) ** 2 < 8 ** 2:
                self.report("E_COLLISION", path, f'{actor["id"]} / {other["id"]}')

    def spawn(self, raw, path, initial=False):
        key = raw["id"]
        if key in self.entities:
            code = "E_ENTITY_DUPLICATE" if initial else "E_SPAWN_DUPLICATE"
            self.report(code, path + ".id", key)
            return
        asset = self.asset(raw["asset"], path + ".asset") or {}
        self.state(raw["asset"], raw.get("state"), path + ".state")
        if "portrait" in raw:
            self.asset(raw["portrait"], path + ".portrait")
        voice = raw.get("voice_blip", {})
        if "asset" in voice:
            self.asset(voice["asset"], path + ".voice_blip.asset", "sfx")
        default_state = asset.get("default_state")
        if "path" not in asset and asset.get("states"):
            default_state = "idle" if "idle" in asset["states"] else min(asset["states"])
        actor = dict(state=default_state, facing="right", filter="none", attached_to=None,
                     kind=asset.get("kind"))
        actor.update(raw)
        self.entities[key] = actor
        self.dead.discard(key)
        self.place(actor, actor["position"], path + ".position")
        if initial:
            self.stationary(actor, path + ".position")
        else:
            self.resting[key] = path + ".position"

    def live(self, key, path, unknown="E_ENTITY_UNKNOWN", dead="E_ENTITY_DEAD"):
        if key not in self.entities:
            self.report(dead if key in self.dead else unknown, path, key)
        return self.entities.get(key)

    def sync(self, origins):
        """Propagate in host-first order, independent of declaration order."""
        children = defaultdict(list)
        queue = deque()
        for actor in self.entities.values():
            if actor["attached_to"]:
                children[actor["attached_to"]].append(actor)
            elif actor["id"] in origins:
                queue.append((actor, origins[actor["id"]]))
        while queue:
            host, path = queue.popleft()
            for child in children.get(host["id"], ()):
                x, y = host["position"]
                dx, dy = child["offset"]
                child["facing"] = host["facing"]
                child["position"] = [x + (dx if host["facing"] == "right" else -dx), y + dy]
                self.place(child, child["position"], path)
                queue.append((child, path))

    def attach(self, actor, event, path):
        host = self.live(event["host"], path + ".host", "E_ATTACH_HOST_UNKNOWN", "E_ATTACH_HOST_DEAD")
        if not host:
            return
        while True:
            if host is actor:
                self.report("E_ATTACH_CYCLE", path + ".host", event["host"])
                return
            if not host["attached_to"]:
                break
            host = self.entities[host["attached_to"]]
        self.moves.pop(actor["id"], None)
        actor.update(attached_to=event["host"], offset=event.get("offset", [0, 0]))
        self.sync({host["id"]: path + ".host"})

    def detach(self, actor, path):
        actor["attached_to"] = None
        actor.pop("offset", None)
        self.resting[actor["id"]] = path

    def advance(self, now):
        origins = {}
        for key, (move, path) in list(self.moves.items()):
            origins[key] = path
            actor = self.entities[key]
            if now >= move["end_ms"]:
                actor["position"] = move["to"]
                del self.moves[key]
                self.place(actor, actor["position"], path, move=True)
                self.resting[key] = path
            else:
                actor["position"] = _position(move, now)
        if origins:
            self.sync(origins)

    def audio_time(self, elapsed):
        if self.bgm:
            asset = self.assets[self.bgm]
            self.bgm_offset += elapsed
            if asset["loop"]:
                self.bgm_offset %= asset["duration_ms"]
            elif self.bgm_offset >= asset["duration_ms"]:
                self.bgm, self.bgm_offset = None, 0
        for ref, track in self.loops.items():
            track["offset_ms"] = (track["offset_ms"] + elapsed) % self.assets[ref]["duration_ms"]

    def audio(self, event, path):
        kind = event["type"]
        if kind == "bgm_mix":
            for field in ("gain", "mute_channels"):
                if field in event:
                    self.bgm_mix[field] = event[field]
            return
        if kind == "bgm_stop":
            self.bgm, self.bgm_offset = None, 0
            return
        ref = event["asset"]
        asset = self.asset(ref, path + ".asset", "sfx" if kind == "sfx" else "bgm")
        if not asset:
            return
        if kind == "bgm_play":
            self.bgm, self.bgm_offset = ref, 0
        elif event.setdefault("loop", asset["loop"]):
            self.loops[ref] = dict(persist_across_scenes=event.get("persist_across_scenes", False),
                                   offset_ms=0)

    def apply(self, event, path):
        kind = event["type"]
        if kind in ("bgm_play", "bgm_stop", "bgm_mix", "sfx"):
            self.audio(event, path)
            return
        if kind == "spawn":
            self.spawn(event["entity"], path + ".entity")
            return
        if kind == "cut_in":
            self.cut_ins += 1
            if self.cut_ins == 3:
                self.report("W_CUT_IN_OVERUSE", path + ".type")
            if "portrait_asset" in event:
                self.asset(event["portrait_asset"], path + ".portrait_asset")
            if event["entity"] not in self.entities:
                self.report("E_CUT_IN_ENTITY", path + ".entity", event["entity"])
            return
        if "entity" not in event:
            return
        key = event["entity"]
        actor = self.live(key, path + ".entity")
        if not actor:
            return
        if ((actor["attached_to"] and kind in ("move", "face"))
                or (kind == "move" and key in self.moves)):
            self.report("E_MOTION_CONFLICT", path + ".entity", key)
            return
        if kind == "despawn":
            self.moves.pop(key, None)
            del self.entities[key]
            self.dead.add(key)
            for child in self.entities.values():
                if child["attached_to"] == key:
                    self.detach(child, path + ".entity")
        elif kind == "attach":
            self.attach(actor, event, path)
        elif kind == "detach":
            self.detach(actor, path + ".entity")
        elif kind == "set_state":
            self.state(actor["asset"], event["state"], path + ".state")
            actor["state"] = event["state"]
            self.place(actor, actor["position"], path + ".state")
        elif kind == "set_filter":
            actor["filter"] = event["filter"]
        elif kind == "say":
            self.state(actor.get("portrait"), event.get("portrait_state"), path + ".portrait_state")
        elif kind == "move":
            self.place(actor, event["to"], path + ".to", move=True)
            event["from"] = actor["position"]
            actor["facing"] = _facing(actor, event["to"][0], event.get("facing_mode", "auto"))
            event["resolved_facing"] = actor["facing"]
            self.moves[key] = (event, path + ".to")
            self.advance(event["start_ms"])
        elif kind == "face":
            facing = event["facing"]
            if facing.startswith("target:"):
                other = self.live(facing[7:], path + ".facing", "E_FACE_TARGET_UNKNOWN", "E_FACE_TARGET_DEAD")
                if not other:
                    return
                facing = _facing(actor, other["position"][0])
            actor["facing"] = event["resolved_facing"] = facing
            self.sync({key: path + ".facing"})

    def snapshot(self):
        return deepcopy(dict(entities=self.entities, bgm=self.bgm, bgm_offset_ms=self.bgm_offset,
                             bgm_mix=self.bgm_mix, looping_sfx=self.loops, **self.effects))

    def beat(self, beat, path):
        if beat["channel"] == "live":
            self.effects = deepcopy(_DEFAULTS)
            # An explicit mix takes effect at its scheduled time, never at beat entry.
            if not any(e["type"] == "bgm_mix" for e in beat["events"]):
                self.bgm_mix = deepcopy(_DEFAULT_MIX)
        elif beat["channel"] != "overlay":
            self.effects["overlay"] = deepcopy(_DEFAULTS["overlay"])
        for name in self.effects:
            self.effects[name].update(beat.get(name, {}))
        world, camera, overlay = (self.effects[k] for k in ("world", "camera", "overlay"))
        if isinstance(camera["target"], str):
            self.live(camera["target"], path + ".camera.target")
        if (beat["channel"] == "spotlight" and world["dim_level"] == 0
                and camera["zoom"] == 1 and camera["target"] is None):
            self.report("W_SPOTLIGHT_WEAK", path + ".channel")
        duration = camera["pan_ms"]
        for i, track in enumerate(overlay["tracks"]):
            loc = f"{path}.overlay.tracks[{i}]"
            if "asset" in track:
                self.asset(track["asset"], loc + ".asset")
                self.state(track["asset"], track.get("state"), loc + ".state")
            if overlay["active"]:
                duration = max(duration, track["at_ms"] + track["duration_ms"])

        initial = self.snapshot()
        commands = schedule(beat["events"], path + ".events", self.report)
        starts = defaultdict(list)
        times = set()
        for i, event in commands:
            starts[event["start_ms"]].append((event, f"{path}.events[{i}]"))
            times.update((event["start_ms"], event["end_ms"]))
        now = 0
        for at in sorted(times | {duration}):
            self.resting = {}
            self.audio_time(at - now)
            self.advance(at)
            for event, loc in starts[at]:
                self.apply(event, loc)
            # Two instantaneous moves can exchange places at exactly one time.
            for key, loc in self.resting.items():
                if key in self.entities:
                    self.stationary(self.entities[key], loc)
            now = at
        return dict(id=beat["id"], channel=beat["channel"], duration_ms=now,
                    initial=initial, events=[e for _, e in commands], final=self.snapshot())

    def scene(self, scene, path):
        self.entities, self.dead, self.moves = {}, set(), {}
        self.effects = deepcopy(_DEFAULTS)
        self.bgm_mix = deepcopy(_DEFAULT_MIX)
        self.loops = {key: s for key, s in self.loops.items() if s["persist_across_scenes"]}
        self.asset(scene["background"], path + ".background", "background")
        self.audio_time(scene.get("transition_in", {}).get("duration_ms", 0))
        for i, raw in enumerate(scene["entities"]):
            self.spawn(raw, f"{path}.entities[{i}]", initial=True)
        beats, seen = [], set()
        for i, beat in enumerate(scene["beats"]):
            location = f"{path}.beats[{i}]"
            if beat["id"] in seen:
                self.report("E_BEAT_DUPLICATE", location + ".id", beat["id"])
            seen.add(beat["id"])
            beats.append(self.beat(beat, location))
        self.audio_time(scene.get("transition_out", {}).get("duration_ms", 0))
        result = {k: v for k, v in scene.items() if k not in ("entities", "beats")}
        return dict(result, beats=beats)


def _simulate(data, assets, report):
    stage = deepcopy(data["stage"])
    stage["dialogue_box"] = {"layout": "bottom_dock", **stage.get("dialogue_box", {})}
    display = {"contact_shadow": True, **data.get("display", {})}
    player = _Stage(stage, assets, report)
    scenes, seen = [], set()
    for i, scene in enumerate(data["scenes"]):
        path = f"$.scenes[{i}]"
        if scene["id"] in seen:
            report("E_SCENE_DUPLICATE", path + ".id", scene["id"])
        seen.add(scene["id"])
        scenes.append(player.scene(scene, path))
    return deepcopy(dict(version=data["version"], asset_packs=data["asset_packs"], assets=assets,
                         stage=stage, display=display, scenes=scenes))
