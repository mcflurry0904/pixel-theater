"""Independent boundary checks and the end-to-end protocol evaluation."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from . import simulator, validator
from ._contract import _fixture

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE / "examples"


def example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def single_beat(*events):
    cart = example("office_comedy.json")
    cart["scenes"][0]["beats"] = [dict(id="b", channel="live", events=list(events))]
    return cart


def play(*events):
    return simulator.compile(single_beat(*events), EXAMPLES)["scenes"][0]["beats"][0]


def move(name, actor, x, duration=100, at=0, mode="auto"):
    return dict(id=name, type="move", entity=actor, to=[x, 112], facing_mode=mode,
                duration_ms=duration, at_ms=at)


def say(name, actor, at, **extra):
    return dict(id=name, type="say", entity=actor, at_ms=at, text="等等", cps=2,
                box_style="normal", **extra)


def cli(*args):
    return subprocess.run([sys.executable, "-B", "-m", "protocol", *args], cwd=HERE.parent,
                          capture_output=True, encoding="utf-8", timeout=20)


class SchedulingTests(unittest.TestCase):
    def test_nested_styles_restore_across_pauses_and_round_only_once(self):
        text = ("[red][wave][shake][shake][cyan]甲[/cyan][/shake][p=1]乙[/shake]丙[/wave][/red]"
                "[p=3000][[p=1]]")
        line = play(dict(say("a", "hare", 0), text=text, cps=3))["events"][0]
        self.assertEqual(line["text"], text)
        self.assertEqual(line["rich_text_spans"], [
            dict(type="text", text="甲", color="cyan", effects=["shake", "wave"]),
            dict(type="pause", duration_ms=1),
            dict(type="text", text="乙", color="red", effects=["shake", "wave"]),
            dict(type="text", text="丙", color="red", effects=["wave"]),
            dict(type="pause", duration_ms=3000),
            dict(type="text", text="[p=1]", color=None, effects=[]),
        ])
        self.assertEqual(line["end_ms"], 2667 + 3001)  # Eight visible characters at 3 cps.

    def test_malformed_or_invisible_dialogue_has_a_text_diagnostic(self):
        for code, cases in (
            ("E_RICH_TEXT_PAUSE", ("啊[p]", "啊[/p]", "啊[p=01]", "啊[p=１]", "啊[p=-1]",
                                   "啊[p=1.5]", "啊[p=" + "9" * 5000 + "]")),
            ("E_RICH_TEXT_MISMATCH", ("啊[", "啊]", "啊[/red]")),
            ("E_STRUCTURE", ("[p=1]", "[wave]  [/wave]")),
        ):
            for text in cases:
                with self.subTest(text=text[:20]):
                    cart = single_beat(dict(say("a", "hare", 0), text=text))
                    errors = validator.validate(cart, EXAMPLES)["errors"]
                    self.assertEqual([(e["code"], e["location"]) for e in errors],
                                     [(code, "$.scenes[0].beats[0].events[0].text")])

    def test_pause_occupies_the_box_until_explicitly_interrupted(self):
        long = dict(say("a", "hare", 0), text="等[p=3000]等")
        first, second = say("b", "rook", 1300), say("c", "rook", 2300)
        errors = validator.validate(single_beat(long, first, second), EXAMPLES)["errors"]
        self.assertEqual([(e["code"], e["location"]) for e in errors],
                         [("E_DIALOGUE_OVERLAP", f"$.scenes[0].beats[0].events[{i}]") for i in (1, 2)])
        cue = dict(id="cue", type="bgm_stop", after="a")
        events = play(long, dict(first, interrupts="a"), second, cue)["events"]
        self.assertEqual([e["end_ms"] for e in events], [1300, 2300, 3300, 4000])

    def test_simultaneous_lines_conflict_in_execution_order(self):
        cart = single_beat(say("a", "hare", 0), say("b", "rook", 0))
        errors = validator.validate(cart, EXAMPLES)["errors"]
        self.assertEqual([(e["code"], e["location"]) for e in errors],
                         [("E_DIALOGUE_OVERLAP", "$.scenes[0].beats[0].events[1]")])

    def test_overlap_reports_later_line_at_original_index(self):
        cart = single_beat(say("later", "rook", 999), dict(id="cue", type="bgm_stop", at_ms=500),
                           say("first", "hare", 0))
        errors = validator.validate(cart, EXAMPLES)["errors"]
        self.assertEqual([(e["code"], e["location"]) for e in errors],
                         [("E_DIALOGUE_OVERLAP", "$.scenes[0].beats[0].events[0]")])

    def test_interrupted_and_adjacent_lines_share_the_box(self):
        beat = play(say("a", "hare", 0), say("b", "rook", 200, interrupts="a"), say("c", "hare", 1200))
        self.assertEqual([(e["start_ms"], e["end_ms"]) for e in beat["events"]],
                         [(0, 200), (200, 1200), (1200, 2200)])

    def test_cut_in_frees_the_box_even_when_listed_after_the_next_line(self):
        cut = dict(id="cut", type="cut_in", entity="rook", crop_scale=2, shout_text="停",
                   slash_angle=20, palette_accent="#ffce42", at_ms=300, duration_ms=200,
                   hitstop_ms=40, interrupts="a")
        beat = play(say("a", "hare", 0), say("b", "rook", 300), cut)
        self.assertEqual(beat["events"][0]["end_ms"], 300)
        self.assertEqual(beat["events"][1]["start_ms"], 300)

    def test_forward_references_and_equal_start_order(self):
        beat = play(dict(id="child", type="bgm_stop", after="parent"),
                    dict(id="first", type="bgm_stop", at_ms=10),
                    dict(id="parent", type="bgm_play", at_ms=10, asset="chip:night"),
                    dict(id="earlier", type="bgm_stop", after="parent", offset_ms=-5))
        self.assertEqual([(e["id"], e["start_ms"]) for e in beat["events"]],
                         [("earlier", 5), ("first", 10), ("parent", 10), ("child", 10)])
        self.assertIsNone(beat["final"]["bgm"])

    def test_long_chain_does_not_depend_on_recursion_limit(self):
        count = 1500
        events = [dict(id=str(i), type="hitstop", after=str(i + 1), duration_ms=1)
                  for i in range(count)]
        events.append(dict(id=str(count), type="hitstop", at_ms=0, duration_ms=1))
        self.assertEqual(play(*events)["duration_ms"], count + 1)

    def test_cycle_does_not_blame_downstream_event(self):
        cart = single_beat(dict(id="tail", type="bgm_stop", after="a"),
                           dict(id="a", type="bgm_stop", after="b"),
                           dict(id="b", type="bgm_stop", after="a"))
        errors = validator.validate(cart, EXAMPLES)["errors"]
        locations = {e["location"] for e in errors if e["code"] == "E_AFTER_CYCLE"}
        self.assertEqual(locations, {f"$.scenes[0].beats[0].events[{i}].after" for i in (1, 2)})

    def test_cutoff_keeps_planned_cues_and_rounds_speech_up(self):
        beat = play(dict(id="line", type="say", entity="hare", at_ms=1, text="啊", cps=3,
                         box_style="normal"),
                    dict(id="cut", type="say", entity="rook", after="line", offset_ms=-300,
                         interrupts="line", text="停", cps=10, box_style="shout"),
                    dict(id="cue", type="bgm_stop", after="line"))
        self.assertEqual([(e["start_ms"], e["end_ms"]) for e in beat["events"]],
                         [(1, 35), (35, 135), (335, 335)])
        for event in beat["events"]:
            self.assertTrue({"after", "offset_ms", "at_ms"}.isdisjoint(event))

    def test_second_interrupt_cannot_cut_an_ended_line(self):
        line = dict(id="a", type="say", entity="hare", at_ms=0, text="慢点", cps=2, box_style="normal")
        cart = single_beat(line, dict(line, id="b", at_ms=10, interrupts="a"),
                           dict(line, id="c", at_ms=20, interrupts="a"))
        with self.assertRaises(validator.ValidationError) as raised:
            simulator.compile(cart, EXAMPLES)
        error = raised.exception.report["errors"][0]
        self.assertEqual(error["code"], "E_INTERRUPT_ORDER")
        self.assertTrue(error["location"].endswith("events[2].interrupts"))


class StageTests(unittest.TestCase):
    def test_overlay_to_spotlight_resets_only_overlay_before_overrides(self):
        cart = example("office_comedy.json")
        overlay, focus = cart["scenes"][0]["beats"][-2:]
        overlay["overlay"]["layout"] = "diagram"
        overlay.update(camera={"zoom": 2}, world={"paused": True})
        focus["channel"] = "spotlight"
        for override in ({}, {"layout": "split_top"}):
            with self.subTest(override=override):
                focus["overlay"] = override
                before, after = simulator.compile(cart, EXAMPLES)["scenes"][0]["beats"][-2:]
                self.assertEqual(before["duration_ms"], 1200)
                self.assertEqual(after["duration_ms"], 520)
                self.assertEqual(after["initial"]["overlay"],
                                 {"active": False, "layout": "center_card", "tracks": [], **override})
                self.assertEqual(after["initial"]["camera"]["zoom"], 2)
                self.assertTrue(after["initial"]["world"]["paused"])

    def test_snapshots_do_not_alias_input_or_each_other(self):
        cart = example("office_comedy.json")
        original = deepcopy(cart)
        timeline = simulator.compile(cart, EXAMPLES)
        self.assertEqual(cart, original)
        beats = timeline["scenes"][0]["beats"]
        beats[0]["final"]["entities"]["hare"]["position"][0] = 0
        self.assertEqual(beats[1]["initial"]["entities"]["hare"]["position"], [74, 112])
        beats[0]["events"][1]["to"][0] = 0
        self.assertEqual(cart, original)

    def test_defaults_and_partial_live_override(self):
        cart = example("office_comedy.json")
        del cart["display"], cart["stage"]["dialogue_box"]
        cart["scenes"][0]["beats"][2]["camera"] = {"clamp_to_bounds": False}
        timeline = simulator.compile(cart, EXAMPLES)
        self.assertEqual(timeline["display"], {"contact_shadow": True})
        self.assertEqual(timeline["stage"]["dialogue_box"]["layout"], "bottom_dock")
        camera = timeline["scenes"][0]["beats"][2]["initial"]["camera"]
        self.assertEqual(camera, dict(zoom=1, target=None, pan_ms=0, clamp_to_bounds=False))

    def test_detaching_mid_move_rounds_half_to_even(self):
        for x, expected in [(61, 50), (63, 52)]:
            with self.subTest(x=x):
                beat = play(dict(id="bind", type="attach", entity="table", host="hare", at_ms=0),
                            move("walk", "hare", x),
                            dict(id="drop", type="detach", entity="table", at_ms=50))
                actors = beat["final"]["entities"]
                self.assertEqual(actors["table"]["position"], [expected, 112])
                self.assertEqual(actors["hare"]["position"], [x, 112])

    def test_nested_attachment_mirrors_and_survives_root_despawn(self):
        beat = play(dict(id="join", type="attach", entity="table", host="rook", offset=[3, -1], at_ms=0),
                    dict(id="pair", type="attach", entity="rook", host="hare", offset=[10, -5], at_ms=1),
                    dict(id="turn", type="face", entity="hare", facing="left", at_ms=2),
                    dict(id="leave", type="despawn", entity="hare", at_ms=3))
        actors = beat["final"]["entities"]
        self.assertIsNone(actors["rook"]["attached_to"])
        self.assertEqual(actors["table"]["attached_to"], "rook")
        self.assertEqual(actors["table"]["position"], [27, 106])
        self.assertEqual(actors["table"]["facing"], "left")

    def test_simultaneous_swaps_have_no_intermediate_collision(self):
        for duration in (0, 100):
            with self.subTest(duration=duration):
                beat = play(move("a", "hare", 180, duration), move("b", "rook", 40, duration))
                actors = beat["final"]["entities"]
                self.assertEqual([actors[key]["position"][0] for key in ("hare", "rook")], [180, 40])

    def test_spacing_limit_checks_both_arrivals(self):
        for gap in (0, 7, 8):
            with self.subTest(gap=gap):
                cart = single_beat(move("a", "hare", 90), move("b", "rook", 90 + gap))
                errors = validator.validate(cart, EXAMPLES)["errors"]
                self.assertEqual({e["code"] for e in errors}, {"E_COLLISION"} if gap < 8 else set())

    def test_backward_and_keep_do_not_default_to_auto(self):
        beat = play(move("a", "hare", 50, mode="backward"),
                    move("b", "hare", 60, at=100, mode="keep"),
                    move("c", "hare", 60, at=200))
        self.assertEqual([e["resolved_facing"] for e in beat["events"]], ["left"] * 3)

    def test_conflicting_actions_cannot_diverge_from_snapshots(self):
        bind = dict(id="bind", type="attach", entity="table", host="hare", at_ms=0)
        for first, second in (
            (move("a", "hare", 80), move("b", "hare", 70, at=99)),
            (bind, move("b", "table", 80, at=1)),
            (bind, dict(id="b", type="face", entity="table", facing="left", at_ms=1)),
        ):
            with self.subTest(event=second):
                errors = validator.validate(single_beat(first, second), EXAMPLES)["errors"]
                self.assertTrue(any(e["code"] == "E_MOTION_CONFLICT" and "events[1]" in e["location"]
                                    for e in errors), errors)

    def test_respawn_does_not_inherit_filter_or_motion(self):
        beat = play(dict(id="fx", type="set_filter", entity="hare", filter="grayscale", at_ms=0),
                    move("walk", "hare", 80), dict(id="exit", type="despawn", entity="hare", at_ms=30),
                    dict(id="back", type="spawn", at_ms=31,
                         entity=dict(id="hare", asset="art:hare", position=[100, 112])))
        actor = beat["final"]["entities"]["hare"]
        self.assertEqual(actor["filter"], "none")
        self.assertEqual(actor["position"], [100, 112])

    def test_explicit_live_mix_inherits_until_its_cue_and_fades_in_beat_time(self):
        cart = example("office_comedy.json")
        beats = cart["scenes"][0]["beats"]
        beats[-1]["events"] = [
            dict(id="fade", type="bgm_mix", at_ms=40, gain=0, fade_ms=120),
            dict(id="end", type="sfx", asset="builtin_apu:ping", after="fade"),
        ]
        beats.append(dict(id="hold", channel="spotlight", camera={"zoom": 2}, events=[]))
        beats.append(dict(id="reset", channel="live", events=[]))
        before, change, hold, reset = simulator.compile(cart, EXAMPLES)["scenes"][0]["beats"][-4:]
        self.assertEqual(change["initial"]["bgm_mix"], before["final"]["bgm_mix"])
        self.assertEqual(change["duration_ms"], 160)
        self.assertEqual(change["events"][1]["start_ms"], 160)
        self.assertEqual(change["final"]["bgm_mix"], dict(gain=0, mute_channels=["lead", "noise"]))
        self.assertEqual(hold["initial"]["bgm_mix"], change["final"]["bgm_mix"])
        self.assertEqual(reset["initial"]["bgm_mix"], dict(gain=100, mute_channels=[]))
        self.assertEqual(reset["initial"]["bgm_offset_ms"], before["final"]["bgm_offset_ms"] + 160)

    def test_partial_mix_and_explicit_unmute(self):
        beat = play(dict(id="a", type="bgm_mix", gain=45, mute_channels=["bass"], at_ms=0),
                    dict(id="b", type="bgm_mix", mute_channels=[], after="a"))
        self.assertEqual(beat["duration_ms"], 0)
        self.assertEqual(beat["final"]["bgm_mix"], dict(gain=45, mute_channels=[]))
        self.assertEqual(beat["initial"]["bgm_mix"], dict(gain=100, mute_channels=[]))
        for fields in (dict(gain=True), dict(fade_ms=1), dict(mute_channels=[{}])):
            with self.subTest(fields=fields):
                report = validator.validate(single_beat(dict(id="m", type="bgm_mix", at_ms=0, **fields)), EXAMPLES)
                self.assertEqual([e["code"] for e in report["errors"]], ["E_BGM_MIX"])

    def test_audio_phase_includes_both_transitions(self):
        cart = example("multi_scene_adventure.json")
        first, second = simulator.compile(cart, EXAMPLES)["scenes"]
        before = first["beats"][-1]["final"]
        after = second["beats"][0]["initial"]
        elapsed = first["transition_out"]["duration_ms"] + second["transition_in"]["duration_ms"]
        self.assertEqual(after["bgm_offset_ms"], elapsed)
        phase = before["looping_sfx"]["chip:bell"]["offset_ms"]
        self.assertEqual(after["looping_sfx"]["chip:bell"]["offset_ms"], (phase + elapsed) % 900)


class ContractTests(unittest.TestCase):
    def test_stateless_frames_mount_as_default_animation_and_individual_slots(self):
        pack = _fixture()
        pack["slots"] = dict(reversed(pack["slots"].items()))
        keys = ["spark_001", "spark_002"]
        # Either frame marker alone is sufficient to join the sequence.
        del pack["slots"][keys[0]]["frame"], pack["slots"][keys[1]]["frame_count"]
        cart = single_beat()
        ref = pack["pack_id"]
        cart["asset_packs"] = [dict(pack_id=ref, manifest="manifest.json")]
        scene = cart["scenes"][0]
        scene.update(background=f"{ref}:sky", entities=[dict(id="fx", asset=f"{ref}:spark_002", position=[40, 50])])
        scene["beats"][0].update(channel="overlay", overlay=dict(active=True, tracks=[
            dict(asset=f"{ref}:spark_001", state="default", at_ms=0, duration_ms=200)]))
        with TemporaryDirectory(dir=HERE) as work:
            (Path(work) / "manifest.json").write_text(json.dumps(pack), encoding="utf-8")
            timeline = simulator.compile(cart, work)
        self.assertEqual(timeline["scenes"][0]["beats"][0]["initial"]["entities"]["fx"]["state"], "default")
        paths = [pack["slots"][key]["path"] for key in keys]
        for key, path in zip(keys, paths):
            asset = timeline["assets"][f"{ref}:{key}"]
            self.assertEqual(asset["path"], path)
            self.assertEqual(asset["states"]["default"], dict(slots=keys, paths=paths))

    def test_second_visual_pack_checked_even_when_unused(self):
        cart = single_beat()
        extra = example("visual/manifest.json")
        extra.update(pack_id="alt", palette_id="custom_11aa33dd")
        with TemporaryDirectory(dir=HERE) as work:
            manifest = Path(work) / "other.json"
            cart["asset_packs"].append(dict(pack_id="alt", manifest=str(manifest)))
            manifest.write_text(json.dumps(extra), encoding="utf-8")
            self.assertTrue(validator.validate(cart, EXAMPLES)["ok"])
            for field, value, code in (("grid_preset", "retro", "E_GRID_MISMATCH"),
                                       ("logical_canvas", [160, 90], "E_CANVAS_MISMATCH"),
                                       ("perspective", "top_down", "E_PERSPECTIVE_MISMATCH")):
                with self.subTest(field=field):
                    manifest.write_text(json.dumps({**extra, field: value}), encoding="utf-8")
                    errors = validator.validate(cart, EXAMPLES)["errors"]
                    self.assertEqual([(e["code"], e["location"]) for e in errors], [(code, "$.stage." + field)])
                    self.assertIn("alt", errors[0]["message"])

    def test_export_references_cannot_dangle(self):
        data = _fixture()
        data["draw_order"].append("sky")
        data["background"] = "idle"
        data["slots"]["wave_002"]["frame"] = 3
        issues = validator.validate_manifest(data)["errors"]
        self.assertEqual({(e["code"], e["location"]) for e in issues}, {
            ("E_MANIFEST_INVALID", "$.background"),
            ("E_MANIFEST_INVALID", "$.draw_order"),
            ("E_MANIFEST_INVALID", "$.slots.wave_002.frame"),
        })

    def test_numeric_lookalikes_are_not_integers(self):
        for value in (True, 1.0, 1.5):
            with self.subTest(value=value):
                cart = single_beat(move("walk", "hare", value))
                cart["scenes"][0]["beats"][0]["camera"] = {"zoom": value}
                errors = validator.validate(cart, EXAMPLES)["errors"]
                self.assertEqual({e["code"] for e in errors}, {"E_PIXEL_COORDINATE", "E_PIXEL_FRACTIONAL_ZOOM"})

    def test_audio_sources_are_exclusive_and_typed(self):
        pack = example("builtin_apu/manifest.json")
        pack["assets"]["old"] = example("audio/manifest.json")["assets"]["blip"]
        pack["assets"]["old"]["source_type"] = "file"
        self.assertTrue(validator.validate_manifest(pack)["ok"])
        for key, field, value, code in (
            ("old", "path", " ", "E_AUDIO_FILE_PATH"),
            ("old", "sfxr", {}, "E_AUDIO_SOURCE"),
            ("ping", "kind", "bgm", "E_SYNTH_SFXR"),
            ("skip", "kind", "sfx", "E_SYNTH_BGM"),
            ("ping", "path", "both.wav", "E_SYNTH_SFXR"),
            ("skip", "sfxr", {}, "E_SYNTH_BGM"),
        ):
            with self.subTest(key=key, field=field):
                bad = deepcopy(pack)
                bad["assets"][key][field] = value
                errors = validator.validate_manifest(bad)["errors"]
                self.assertEqual([(e["code"], e["location"]) for e in errors],
                                 [(code, f"$.assets.{key}.{field}")])

    def test_spawned_voice_pitch_and_reference_checks(self):
        voice = dict(waveform="pulse12", base_midi=0, attack_ms=0, decay_ms=10)
        actor = dict(id="a", asset="art:hare", position=[80, 112], voice_blip=voice)
        spawn = dict(id="join", type="spawn", at_ms=0, entity=actor)
        self.assertEqual(play(spawn)["final"]["entities"]["a"]["voice_blip"], voice)
        for bad, code in (
            (dict(voice, base_midi=128), "E_VOICE_BLIP"),
            (dict(voice, base_midi=True), "E_VOICE_BLIP"),
            (dict(voice, jitter_cents=-1), "E_VOICE_BLIP"),
            (dict(voice, asset="chip:blip"), "E_VOICE_BLIP"),
            (dict(asset="builtin_apu:missing"), "E_ASSET_UNKNOWN"),
            (dict(asset="builtin_apu:skip"), "E_SFX_KIND"),
        ):
            with self.subTest(voice=bad):
                actor["voice_blip"] = bad
                errors = validator.validate(single_beat(spawn), EXAMPLES)["errors"]
                self.assertEqual({e["code"] for e in errors}, {code})

    def test_strict_audio_and_mixed_style_requirements(self):
        pack = example("audio/manifest.json")
        self.assertTrue(validator.validate_manifest(pack)["ok"])
        pack["assets"]["sky"] = dict(kind="background", logical_size=[240, 135], path="sky.png")
        errors = validator.validate_manifest(pack)["errors"]
        self.assertEqual({e["location"] for e in errors},
                         {"$.grid_preset", "$.perspective", "$.logical_canvas", "$.palette_id"})
        pack.update(grid_preset="crisp", perspective="side_view", logical_canvas=[240, 135],
                    palette_id="custom_07ab")
        self.assertTrue(validator.validate_manifest(pack)["ok"])
        pack["assets"]["sky"]["logical_size"][1] = 135.0
        errors = validator.validate_manifest(pack)["errors"]
        self.assertIn("E_PIXEL_SIZE", {e["code"] for e in errors})

    def test_state_without_sheet_requires_its_own_path(self):
        pack = example("visual/manifest.json")
        del pack["assets"]["hare"]["path"]
        errors = validator.validate_manifest(pack)["errors"]
        self.assertIn("$.assets.hare.states.blink.path", {e["location"] for e in errors})

    def test_nonvisual_references_in_nested_fields(self):
        cart = example("office_comedy.json")
        scene = cart["scenes"][0]
        scene["entities"][0]["voice_blip"]["asset"] = "chip:night"
        scene["beats"][3]["overlay"]["tracks"][0]["asset"] = "chip:bell"
        errors = validator.validate(cart, EXAMPLES)["errors"]
        self.assertIn("E_SFX_KIND", {e["code"] for e in errors})
        self.assertIn("E_VISUAL_KIND", {e["code"] for e in errors})

    def test_safe_limit_accounts_for_every_exported_pose_frame(self):
        pack = _fixture()
        pack["slots"]["wave_002"]["anchor"]["y"] = 26
        key = pack["pack_id"]
        cart = single_beat(dict(id="wave", type="set_state", entity="actor", state="wave", at_ms=0))
        cart["stage"]["dialogue_box"] = dict(layout="bottom_overlay_safe", safe_height=24)
        cart["asset_packs"] = [dict(pack_id=key, manifest="manifest.json")]
        actor = dict(id="actor", asset=f"{key}:idle", position=[50, 106])
        cart["scenes"][0].update(background=f"{key}:sky", entities=[actor])
        with TemporaryDirectory(dir=HERE) as work:
            (Path(work) / "manifest.json").write_text(json.dumps(pack), encoding="utf-8")
            timeline = simulator.compile(cart, work)
            self.assertEqual(timeline["assets"][actor["asset"]]["anchor"], [10, 30])
            actor["position"][1] = 107
            errors = validator.validate(cart, work)["errors"]
            self.assertTrue(any(e["code"] == "E_DIALOGUE_SAFE" and "events[0]" in e["location"]
                                for e in errors), errors)

    def test_dialogue_warning_begins_at_character_26(self):
        for length in (25, 26):
            with self.subTest(length=length):
                cart = single_beat(dict(id="line", type="say", entity="rook", text="啊" * length,
                                        cps=10, at_ms=0, box_style="normal"))
                report = validator.validate(cart, EXAMPLES)
                self.assertTrue(report["ok"])
                self.assertEqual([w["code"] for w in report["warnings"]],
                                 [] if length == 25 else ["W_DIALOGUE_TOO_LONG"])


class CommandTests(unittest.TestCase):
    def test_compile_stdout_and_file_are_identical(self):
        source = EXAMPLES / "office_comedy.json"
        with TemporaryDirectory(dir=HERE) as work:
            target = Path(work) / "timeline.json"
            result = cli("compile", source, "--out", target)
            self.assertEqual(result.returncode, 0, result.stderr)
            direct = cli("compile", source)
            self.assertEqual(direct.returncode, 0, direct.stderr)
            self.assertEqual(target.read_bytes(), direct.stdout.encode())
            self.assertEqual(json.loads(direct.stdout), simulator.compile(source))

    def test_compile_refuses_to_overwrite_input_or_pack(self):
        with TemporaryDirectory(dir=HERE) as work:
            source = Path(work) / "cart.json"
            manifest = Path(work) / "visual.json"
            cart = example("warnings_showcase.json")
            cart["asset_packs"][0]["manifest"] = manifest.name
            source.write_text(json.dumps(cart), encoding="utf-8")
            manifest.write_text(json.dumps(example("visual/manifest.json")), encoding="utf-8")
            self.assertEqual(cli("validate", source).returncode, 0)
            for path in (source, manifest):
                before = path.read_bytes()
                self.assertNotEqual(cli("compile", source, "--out", path).returncode, 0)
                self.assertEqual(path.read_bytes(), before)

    def test_corrupt_json_and_duplicate_keys_are_diagnostics(self):
        with TemporaryDirectory(dir=HERE) as work:
            source = Path(work) / "invalid.json"
            for payload in (b'{"x":1,"x":2}', b'{', b'NaN', b'\xff'):
                with self.subTest(payload=payload):
                    source.write_bytes(payload)
                    result = cli("validate", source, "--json")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(json.loads(result.stdout)["errors"][0]["code"], "E_STRUCTURE")

    def test_warning_only_cli_reports_success(self):
        result = cli("validate", EXAMPLES / "warnings_showcase.json", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["errors"], [])
        self.assertCountEqual([w["code"] for w in report["warnings"]], validator.WARNINGS.keys())
        self.assertTrue(all(w["severity"] == "warning" and w["location"] and w["message"]
                            for w in report["warnings"]))


class EvaluationTests(unittest.TestCase):
    def test_hygiene_detects_injected_violations(self):
        from ._hygiene import check_hygiene

        with TemporaryDirectory(dir=HERE) as work:
            root = Path(work) / "protocol"
            shutil.copytree(HERE, root, ignore=shutil.ignore_patterns(Path(work).name, "__pycache__"))
            self.assertGreater(check_hygiene(root), 0)
            for filename, text in (("bad.py", "import outside_module"),
                                   ("bad.md", "E_" + "UNKNOWN_MARKER"),
                                   ("bad.txt", "订" + "单")):
                with self.subTest(filename=filename):
                    injected = root / filename
                    injected.write_text(text, encoding="utf-8")
                    with self.assertRaises(AssertionError):
                        check_hygiene(root)
                    injected.unlink()
            spec = root / "SPEC.md"
            spec.write_text(spec.read_text(encoding="utf-8").replace("W_CHARACTER_EDGE", ""), encoding="utf-8")
            with self.assertRaises(AssertionError):
                check_hygiene(root)

    def test_complete_matrix(self):
        from . import evals

        report = evals.run()
        self.assertTrue(report["ok"], report["failures"])
        self.assertEqual(report["failures"], [])
        counts = report["counts"]
        self.assertEqual(counts["golden"], 3)
        self.assertGreaterEqual(counts["mutations"], 85)
        self.assertEqual(counts["error_codes"], len(validator.ERRORS))
        self.assertGreaterEqual(counts["invariants"], 25)
        self.assertEqual((counts["studio"], counts["hygiene"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
