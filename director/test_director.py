"""Exercise the production entry points, including the real protocol compiler."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from protocol import simulator, validator

from . import directing, evals, grill
from .pipeline import Pipeline
from .providers import Provider
from .checks_assets import AssetTests
from .checks_healing import HealingTests
from .checks_providers import ProviderTests

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "examples/source.md"
VISUAL = ROOT.parent / "protocol/examples/visual/manifest.json"


def hashes(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest()
            for p in root.rglob("*") if p.is_file()}


class Capture(Provider):
    def __init__(self, root):
        super().__init__("mock")
        self.root = root
        self.calls = []
        self.reads = []

    def complete(self, role, messages):
        self.calls.append((role, deepcopy(messages)))
        if role == "critic":
            before = hashes(self.root)
            response = super().complete(role, messages)
            self.reads.append((before, hashes(self.root)))
            return response
        return super().complete(role, messages)

    def contexts(self, role):
        return [json.loads(m[1]["content"]) for r, m in self.calls if r == role]


class ProductionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "play"
        self.provider = Capture(self.root)
        self.flow = Pipeline(self.root, self.provider)
        self.ws = self.flow.ws

    def prepare(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.flow.decide(grill.Decision(accept=True))
        self.flow.decide(grill.Decision(approve=True))
        self.flow.run()
        self.flow.approve_cast()

    def test_three_grills_and_real_compiler(self):
        flow, ws = self.flow, self.ws
        partial = json.loads(VISUAL.read_text(encoding="utf-8"))
        partial["assets"] = {"room": partial["assets"]["room"]}
        path = self.root.parent / "partial.json"
        path.write_text(json.dumps(partial))
        flow.init(SOURCE, [path])
        flow.run()
        self.assertEqual(flow.state["phase"], "SCRIPT_REVIEW")
        self.assertIn("一点也不害怕", ws.text("rounds/script_r1.md"))
        review = flow.review()
        self.assertEqual([q["priority"] for q in review["items"]], ["P0", "P1"])
        self.assertIn("35 字", review["items"][0]["question"])
        self.assertIn("戏眼", review["items"][1]["question"])
        flow.decide(grill.Decision(accept=True, notes="先眨眼再逞强"))
        for phrase in ("眨眼", "投降", "[p=180]"):
            self.assertIn(phrase, ws.text("rounds/script_r2.md"))
        self.assertNotIn("一点也不害怕", ws.text("script.md"))
        self.assertEqual(flow.review()["items"], [])
        self.assertEqual(flow.state["script"], 2)
        self.assertEqual(flow.state["phase"], "SCRIPT_REVIEW")
        flow.decide(grill.Decision(approve=True))
        flow.run(auto=True)
        self.assertEqual(flow.state["phase"], "WAITING_ASSETS")
        self.assertIn("| character | character |", ws.text("asset-requests.md"))
        self.assertEqual(ws.load("casting.json")["missing"][0]["logical_size"], [32, 40])
        with self.assertRaises(ValueError):
            flow.approve_cast()
        with self.assertRaises(ValueError):
            flow.direct()
        flow = Pipeline(self.root, self.provider)
        flow.run(manifests=[VISUAL])
        self.assertEqual(flow.state["phase"], "CAST_REVIEW")
        self.assertFalse((self.root / "asset-requests.md").exists())
        self.assertTrue((self.root / "rounds/asset-requests_r1.md").exists())
        self.assertEqual([m["pack_id"] for m in ws.load("mounts.json")], ["art", "builtin_apu"])
        flow.approve_cast()
        flow.direct()
        calls = self.provider.contexts("director")
        self.assertEqual(len(calls), 2)
        failure = validator.validate(calls[1]["draft.json"], base_dir=self.root)
        self.assertFalse(failure["ok"])
        self.assertEqual(failure["errors"], calls[1]["errors"])
        self.assertEqual(failure["errors"][0]["code"], "E_PIXEL_FRACTIONAL_ZOOM")
        self.assertEqual(failure["errors"][0]["location"], "$.scenes[0].beats[1].camera.zoom")
        self.assertEqual(flow.state["heal_rounds"], 1)
        self.assertEqual(flow.state["validation"]["errors"], [])
        old = ws.load("draft.json")
        self.assertEqual(simulator.compile(old, base_dir=self.root), ws.load("timeline.json"))
        self.assertEqual(flow.review(True)["items"][0]["priority"], "P0")
        self.assertIn("s1 / b2", ws.text("rounds/tickets_r1.md"))
        flow.decide(grill.Decision(accept=True, notes="P1 s1 b3 延长插播"), True)
        self.assertEqual(flow.state["phase"], "DRAFT_REVIEW")
        self.assertEqual(flow.state["draft"], 2)
        self.assertEqual(flow.state["intercepts"], [dict(step=0, scene_id="s1", beat_id="b1")])
        self.assertEqual(ws.load("rounds/draft_r1.json"), old)
        sabotage = ws.load("rounds/attempt_2_0.json")
        original = old["scenes"][0]["beats"]
        self.assertNotEqual(sabotage["scenes"][0]["beats"][0], original[0])
        beats = ws.load("draft.json")["scenes"][0]["beats"]
        self.assertEqual(beats[0], original[0])
        self.assertEqual(beats[1]["events"][1]["at_ms"], 300)
        self.assertEqual(beats[2]["overlay"]["tracks"][0]["duration_ms"], 1200)
        self.assertIn("延长插播", self.provider.contexts("director")[-1]["fix-tickets.md"])
        self.assertEqual(flow.review(True)["items"], [])
        flow.decide(grill.Decision(approve=True), True)
        self.assertEqual(flow.state["phase"], "DONE")
        self.assertEqual(ws.load("handoff-desk.json")["revision"], 2)
        self.assertEqual(validator.validate(self.root / "draft.json")["errors"], [])
        timeline = simulator.compile(self.root / "draft.json")
        self.assertEqual(timeline, ws.load("timeline.json"))
        self.assertEqual(timeline["version"], "0.1.1")
        self.assertNotIn("crt_scanlines", timeline["display"])
        self.assertEqual(timeline["scenes"][0]["beats"][0]["duration_ms"], 805)
        for word in ("b1", "b2", "b3", "站位", "朝向", "voice_blip", "bgm_mix", "mute_channels",
                     "rich_text_spans", "300 ms", "[red]", "synth_sfxr", "synth_bgm"):
            self.assertIn(word, ws.text("storyboard-readout.md"))

    def test_context_capture_and_read_only_critic(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run(auto=True)
        self.assertEqual(self.flow.state["phase"], "DONE")
        for role in ("writer", "script_critic", "critic"):
            self.assertEqual(len(self.provider.contexts(role)), 2)
        for role, messages in self.provider.calls:
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertTrue(all(type(m["content"]) is str for m in messages))
            context = json.loads(messages[1]["content"])
            raw = "\n".join(m["content"] for m in messages)
            if role in ("writer", "script_critic"):
                allowed = {"source.md", "script.md"}
                if role == "writer":
                    allowed.add("script-notes.md")
                self.assertLessEqual(context.keys(), allowed)
                self.assertIn("source.md", context)
                self.assertNotRegex(raw, r"pack_id|logical_canvas|grid_preset|logical_size|hare\.png|"
                                         r"\w+:[a-zA-Z_]|\[\d+,\s*\d+\]|\d+px|at_ms|position")
            if role == "critic":
                self.assertEqual(set(context), {"script.md", "draft.json", "storyboard-readout.md"})
                self.assertNotRegex(raw, r"E_PIXEL|attempt_|image_url|data:image|\x22image\x22|base64|"
                                         r"reasoning_content|1\.5|\x22errors\x22")
        self.assertEqual(len(self.provider.reads), 2)
        for before, after in self.provider.reads:
            self.assertIn(Path("draft.json"), before)
            self.assertEqual(before, after)

    def test_failed_heal_stops_before_compile_and_can_retry(self):
        self.prepare()
        flow = Pipeline(self.root, self.provider, 0)
        with self.assertRaisesRegex(validator.ValidationError, "E_PIXEL_FRACTIONAL_ZOOM"):
            flow.direct()
        self.assertEqual(flow.state["phase"], "CAST_LOCKED")
        for name in ("draft.json", "timeline.json", "storyboard-readout.md", "handoff-desk.json"):
            self.assertFalse((self.root / name).exists())
        Pipeline(self.root, self.provider).run(auto=True)
        self.assertEqual(self.ws.load("state.json")["phase"], "DONE")
        self.assertFalse(self.ws.load("rounds/attempt_1_0_validation.json")["ok"])

    def test_same_beat_id_in_two_scenes_and_breakout_during_heal(self):
        self.prepare()
        self.flow.direct()
        old = self.ws.load("draft.json")
        old["scenes"].append(dict(deepcopy(old["scenes"][0]), id="s2"))
        proposed = deepcopy(old)
        proposed["stage"]["pixel_snap"] = False
        for scene in proposed["scenes"]:
            scene["beats"][1]["events"].clear()
        proposed["scenes"].reverse()
        merged, blocked = grill.merge_locked(old, proposed, {("s2", "b2")})
        self.assertEqual(merged["stage"], old["stage"])
        self.assertEqual(merged["scenes"][0], old["scenes"][0])
        self.assertEqual(merged["scenes"][1]["beats"][1]["events"], [])
        self.assertIn({"scene_id":"s1","beat_id":"b2"}, blocked)
        real = self.provider.ask

        def sabotage(role, context):
            result = real(role, context)
            if role == "director":
                beats = result["scenes"][0]["beats"]
                if "errors" in context:
                    beats[2]["events"].clear()
                else:
                    beats[1]["camera"]["zoom"] = 1.5
            return result

        with patch.object(self.provider, "ask", sabotage):
            self.flow.decide(grill.Decision(accept=True), True)
        self.assertEqual(self.flow.state["heal_rounds"], 1)
        self.assertEqual([i["beat_id"] for i in self.flow.state["intercepts"]], ["b1","b3"])
        self.assertEqual(self.ws.load("draft.json")["scenes"][0]["beats"][2],
                         old["scenes"][0]["beats"][2])

    def test_rejection_and_additional_rounds(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.flow.decide(grill.Decision(reject=(2,), notes="眨眼"))
        self.assertNotIn("投降", self.ws.text("script.md"))
        self.assertIn("眨眼", self.ws.text("script.md"))
        self.flow.decide(grill.Decision(accept=True, notes="发抖"))
        self.assertEqual(self.flow.state["script"], 3)
        self.assertIn("投降", self.ws.text("script.md"))
        self.assertIn("发抖", self.ws.text("script.md"))
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        self.flow.cast(overrides={"布景":"art:shore"})
        self.flow.approve_cast()
        self.flow.direct()
        self.assertEqual(self.ws.load("draft.json")["scenes"][0]["background"], "art:shore")
        with self.assertRaises(ValueError):
            self.flow.decide(grill.Decision(notes="P1 s2 b3 留白"), True)
        self.flow.decide(grill.Decision(reject=(1,), notes="P1 s1 b3 留白"), True)
        self.assertEqual(self.ws.load("draft.json")["scenes"][0]["beats"][1]["events"][1]["at_ms"], 0)
        self.flow.decide(grill.Decision(approve=True, reject=(1,)), True)
        self.assertEqual(self.ws.load("handoff-desk.json")["notes"], [])

    def test_forbidden_inputs_and_stale_review(self):
        self.prepare()
        self.flow.direct()
        self.flow.review(True)
        candidate = self.ws.load("draft.json")
        candidate["scenes"][0]["background"] = "art:shore"
        context = self.flow._production()
        report = directing.validate(candidate, context["asset_packs"], context["casting.json"], self.root)
        self.assertFalse(report["ok"])
        candidate["asset_packs"][0]["manifest"] = "untrusted.json"
        with patch.object(validator, "validate", side_effect=AssertionError):
            self.assertFalse(directing.validate(candidate, context["asset_packs"],
                                               context["casting.json"], self.root)["ok"])
        self.ws.put("draft.json", candidate)
        with self.assertRaisesRegex(ValueError, "快照"):
            self.flow.decide(grill.Decision(approve=True), True)
        self.assertFalse((self.root / "handoff-desk.json").exists())

    def test_schema_error_can_hide_later_error_on_different_beat(self):
        self.prepare()
        real = self.provider.ask

        def two_errors(role, context):
            draft = real(role, context)
            beats = draft["scenes"][0]["beats"]
            if "errors" not in context:
                line = beats[0]["events"][1]
                beats[0]["events"].append(dict(line, id="overlap"))
            elif context["errors"][0]["code"] == "E_DIALOGUE_OVERLAP":
                beats[0]["events"].pop()
                beats[1]["camera"]["zoom"] = 3
            return draft

        with patch.object(self.provider, "ask", two_errors):
            self.flow.direct()
        self.assertEqual(self.flow.state["heal_rounds"], 2)
        self.assertEqual(self.flow.state["intercepts"], [])
        self.assertEqual(self.ws.load("draft.json")["scenes"][0]["beats"][1]["camera"]["zoom"], 3)

    def test_cast_override_and_voice_lock(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        with self.assertRaisesRegex(ValueError, "同类"):
            self.flow.cast(overrides={"主角": "art:lamp"})
        self.flow.approve_cast()
        self.flow.direct()
        cast = self.ws.load("casting.json")
        draft = self.ws.load("draft.json")
        draft["scenes"][0]["entities"][0]["voice_blip"]["base_hz"] += 1
        self.assertTrue(validator.validate(draft, self.root)["ok"])
        report = directing.validate(draft, self.ws.load("mounts.json"), cast, self.root)
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"][0]["code"], "E_VOICE_BLIP")

    def test_manual_override_is_not_a_clean_pass(self):
        self.prepare()
        self.flow.direct()
        self.flow.decide(grill.Decision(approve=True), True)
        handoff = self.ws.load("handoff-desk.json")
        self.assertEqual(handoff["waived_p0"][0]["beat_id"], "b2")
        self.assertEqual(handoff["notes"], [])
        self.assertIn("豁免", self.ws.text("fix-tickets.md"))

    def test_failed_rework_keeps_last_playable_revision(self):
        self.prepare()
        self.flow.direct()
        self.flow.review(True)
        self.flow.limit = 0
        real = self.provider.ask

        def defective(role, context):
            result = real(role, context)
            result["scenes"][0]["beats"][1]["camera"]["zoom"] = 0
            return result

        with patch.object(self.provider, "ask", defective), self.assertRaises(validator.ValidationError):
            self.flow.decide(grill.Decision(accept=True), True)
        self.assertEqual(self.flow.state["phase"], "DRAFT_REVIEW")
        self.assertFalse(self.flow.state["validation"]["ok"])
        self.assertEqual(self.ws.load("draft.json"), self.ws.load("rounds/draft_r1.json"))
        self.assertEqual(self.ws.text("fix-tickets.md"), self.ws.text("rounds/tickets_r1.md"))
        self.flow.decide(grill.Decision(approve=True, reject=(1,)), True)
        self.assertTrue(self.flow.state["validation"]["ok"])

    def test_cast_override_preserves_shared_actor_states(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        cast = self.ws.load("casting.json")
        cast["mapping"]["副角"] = cast["mapping"]["主角"]
        cast["states"]["主角眨眼"] = dict(asset="art:hare", state="blink")
        cast["states"]["副角眨眼"] = dict(asset="art:hare", state="blink")
        self.ws.snapshot("casting.json", self.flow.state["cast"], cast)
        with self.assertRaisesRegex(ValueError, "副角眨眼 → art:rook / blink"):
            self.flow.cast(overrides={"副角": "art:rook"})
        self.assertEqual(self.ws.load("casting.json")["states"]["主角眨眼"]["asset"], "art:hare")

    def test_cli_pauses_files_and_interactive_votes(self):
        def cli(*args, stdin=""):
            result = subprocess.run([sys.executable, "-m", "director", *args, "--work-dir",
                                     self.root], input=stdin, text=True,
                                    capture_output=True, cwd=ROOT.parent,
                                    env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(result.returncode, 0, result.stderr)
            return self.ws.load("state.json")["phase"]

        self.assertEqual(cli("run", "--source", SOURCE, "--manifest", VISUAL,
                             "--provider", "mock"), "SCRIPT_REVIEW")
        self.assertIn("--provider mock", self.ws.load("state.json")["next"])
        cli("grill-script", "--interactive", stdin="revise\ny\ny\n眨眼\n\n")
        self.assertIn("眨眼", self.ws.text("script.md"))
        cli("grill-script", "--approve")
        self.assertEqual(cli("run"), "CAST_REVIEW")
        cli("grill-cast", "--map", "布景=art:bridge", "--approve")
        self.assertEqual(cli("run"), "DRAFT_REVIEW")
        self.ws.put("notes.md", "P1 s1 b3 留白")
        cli("grill-draft", "--human-notes-file", self.root / "notes.md", "--accept-ai")
        self.assertEqual(cli("grill-draft", "--approve"), "DONE")
        self.assertEqual(cli("status"), "DONE")

    def test_source_facts_reach_both_writing_roles(self):
        facts = "凌晨 2:30 开场，12:00 结束，比分 3:2。主角:等等！声响有 200ms 延迟。"
        source = self.root.parent / "facts.md"
        source.write_text(facts, encoding="utf-8")
        self.flow.init(source, [])
        self.flow.run()
        for role in ("writer", "script_critic"):
            self.assertEqual(self.provider.contexts(role)[0]["source.md"], facts)
        self.assertEqual(self.flow.state["phase"], "SCRIPT_REVIEW")
        with self.assertRaises(ValueError):
            grill.check_script("# 测试\n### Beat b1 [Live]\n" + facts)

    def test_human_only_excludes_ai_and_its_summary(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.flow.decide(grill.Decision(notes="眨眼"))
        notes = self.provider.contexts("writer")[-1]["script-notes.md"]
        self.assertIn("眨眼", self.ws.text("script.md"))
        self.assertNotIn("压短", notes)
        self.assertNotIn("先减字", notes)
        self.assertEqual(len(self.flow.review()["items"]), 2)
        self.flow.decide(grill.Decision(accept=True))
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        self.flow.approve_cast()
        self.flow.direct()
        before = self.ws.load("draft.json")["scenes"][0]["beats"]
        self.flow.decide(grill.Decision(notes="P1 s1 / b3 延长停顿"), True)
        after = self.ws.load("draft.json")["scenes"][0]["beats"]
        self.assertEqual(after[:2], before[:2])
        self.assertNotEqual(after[2], before[2])
        last = self.provider.contexts("director")[-1]
        self.assertEqual([item["beat_id"] for item in last["tickets"]], ["b3"])
        self.assertNotIn("反转太急", last["fix-tickets.md"])
        self.assertEqual(self.flow.review(True)["items"][0]["beat_id"], "b2")

    def test_empty_rework_never_invokes_creative_roles(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.write()
        with patch.object(self.provider, "ask", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "无有效返工项"):
                self.flow.decide(grill.Decision(notes="  "))
        self.flow.review()
        calls = len(self.provider.calls)
        for decision in (grill.Decision(reject=(1, 2)), grill.Decision(notes="  \n")):
            with self.assertRaisesRegex(ValueError, "无有效返工项"):
                self.flow.decide(decision)
        self.assertEqual(len(self.provider.calls), calls)
        self.flow.decide(grill.Decision(accept=True))
        with patch.object(self.provider, "ask", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "无有效返工项"):
                self.flow.decide(grill.Decision(accept=True))
        self.assertEqual(self.flow.state["script"], 2)
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        self.flow.approve_cast()
        self.flow.direct()
        self.flow.review(True)
        with patch.object(self.provider, "ask", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "无有效返工项"):
                self.flow.decide(grill.Decision(reject=(1,)), True)
        self.assertEqual(self.flow.state["draft"], 1)

    def test_sync_manual_resets_review_and_rechecks_new_script(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        original = self.ws.text("script.md")
        self.ws.put("script.md", "  # 新稿\n### Beat b1 [live]\n主角:等等  ")
        with self.assertRaisesRegex(ValueError, "sync-manual"):
            self.flow.review()
        with patch.object(self.provider, "ask", side_effect=AssertionError):
            self.flow.sync_manual()
        self.assertEqual(self.flow.state["script"], 2)
        self.assertFalse(self.flow.state["reviewed"])
        self.assertFalse((self.root / "script-notes.md").exists())
        self.assertEqual(self.ws.text("rounds/script_r1.md"), original)
        revised = "# 新稿\n### Beat b1 [Live]\n主角:等等"
        self.assertEqual(self.ws.text("rounds/script_r2.md"), revised)
        self.assertEqual(self.ws.text("script.md"), revised)
        self.flow.run()
        self.assertEqual(self.provider.contexts("script_critic")[-1]["script.md"], revised)
        self.assertEqual(self.flow.review()["items"], [])
        self.assertTrue(self.ws.load("rounds/script-notes_r1.json")["items"])
        self.assertTrue(self.flow.state["reviewed"])

    def test_sync_rejects_bad_script_and_cli_can_lock_without_llm(self):
        self.flow.init(SOURCE, [VISUAL])
        self.flow.run()
        self.ws.put("script.md", "# 修改\n### Beat b1 [Live]\nart:hare")
        before = hashes(self.root)
        with self.assertRaisesRegex(ValueError, "库存"):
            self.flow.sync_manual(approve=True)
        self.assertEqual(hashes(self.root), before)
        self.ws.put("script.md", "# 修改\n### Beat b1 [overlay]\n主角:等等")
        result = subprocess.run(
            [sys.executable, "-m", "director", "grill-script", "--work-dir", self.root,
             "--sync-manual", "--approve", "--provider", "volc"], cwd=ROOT.parent,
            capture_output=True, text=True, env=dict(os.environ, VOLCENGINE_API_KEY="",
                                                    PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ws.load("state.json")["phase"], "SCRIPT_LOCKED")
        self.assertIn("[Overlay]", self.ws.text("rounds/script_r2.md"))
        self.assertTrue(self.ws.load("rounds/script_decision_r2.json")["decision"]["approve"])
        self.assertFalse((self.root / "rounds/script-notes_r2.json").exists())
        with self.assertRaisesRegex(ValueError, "SCRIPT_REVIEW"):
            Pipeline(self.root, self.provider).sync_manual()


class BoundaryTests(unittest.TestCase):
    def test_hygiene_and_prompts(self):
        self.assertGreater(evals.hygiene(), 0)
        for example in ("import stage", "from . import stage", "from .. import stage",
                        "import os, foreign_module", "from foreign_module import Client"):
            with self.assertRaises(AssertionError):
                evals.check_imports(example, "probe")

    def test_blind_inputs(self):
        for example in ('"pack_id": "art"', "art:hare", "builtin_apu:ping", "logical_canvas",
                        "position=[12,34]", "240x135", "at_ms=3", "x=72", "镜头 150ms",
                        "camera.zoom=2", "art:123", "123:abc", "引用art:hare。",
                        "(-5.2, 3)", "镜头急推2倍"):
            with self.subTest(example=example), self.assertRaises(ValueError):
                grill.blind(example)
        for example in ("凌晨 2:30", "12:00", "比分 3:2", "主角:等等", "画:角色", "[Cut-in: 怕！]",
                        "[Cut-in:喊词]", "[BGM:轻快][p=180]"):
            self.assertEqual(grill.blind(example), example)
        for example in ("art:hare", "builtin_apu:ping", "position=[12,34]", "logical_canvas"):
            with self.assertRaises(ValueError):
                grill.blind(example)
        for example in ("http://localhost:8080", "Redis:6379", "HTTP:502", "1024x768",
                        "(0, 0)", "y=2x", "Alice:hello world"):
            with self.subTest(source_allow=example):
                self.assertEqual(grill.blind(example, source=True), example)
        for example in ("manifest.json", "builtin_apu:ping", '"pack_id": "art"',
                        "logical_canvas", "grid_preset", "voice_blip"):
            with self.subTest(source_block=example), self.assertRaises(ValueError):
                grill.blind(example, source=True)

    def test_normalize_script_headings(self):
        script = " \n# 标题\n### Beat a [live]\n### Beat b [SPOTLIGHT]\n### Beat c [oVeRlAy]\n  "
        self.assertEqual(grill.check_script(script),
                         "# 标题\n### Beat a [Live]\n### Beat b [Spotlight]\n### Beat c [Overlay]")
        for text in ("### Beat 1 [live]", "# 标题", "# 标题\n### Beat 1 [other]",
                     "# 标题\n### Beat 1 [live]\n### Beat 2 [other]", "# 标题\n### Beat 1 [live] [overlay]"):
            with self.assertRaises(ValueError):
                grill.check_script(text)

    def test_ticket_separators(self):
        for target in ("s1 / b2", "s1/b2", "s1 b2"):
            ticket, = grill.human_tickets(f"P1 {target} 延长停顿")
            self.assertEqual(grill.ticket_key(ticket), ("s1", "b2"))
            self.assertEqual(ticket["direction"], "延长停顿")
        with self.assertRaises(ValueError):
            grill.human_tickets("P1 s1 / 延长停顿")

    def test_interactive_approve_or_pause_never_collects_notes(self):
        for action in ("approve", "pause"):
            with patch("builtins.input", side_effect=[action]) as read:
                decision = grill.interactive({"items": [{"priority": "P0"}]})
            self.assertEqual(read.call_count, 1)
            self.assertEqual(decision, grill.Decision(approve=True) if action == "approve" else None)
