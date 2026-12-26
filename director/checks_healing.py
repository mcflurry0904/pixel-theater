"""Initial repairs can span a scene. Review retries must retain the original lock."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from protocol import simulator, validator

from . import grill
from .pipeline import Pipeline
from .providers import Provider

ROOT = Path(__file__).resolve().parent


class HealingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.flow = Pipeline(temp.name, Provider("mock"))
        self.ws = self.flow.ws
        self.flow.init(ROOT / "examples/source.md", [ROOT.parent / "protocol/examples/visual/manifest.json"])
        self.flow.run()
        self.flow.decide(grill.Decision(accept=True))
        self.flow.decide(grill.Decision(approve=True))
        self.flow.cast()
        self.flow.approve_cast()

    def test_initial_heal_repairs_scene_entity_despite_beat_location(self):
        ask = self.flow.provider.ask

        def omit_actor(role, context):
            valid = ask(role, {k: v for k, v in context.items() if k not in ("draft.json", "errors")})
            scene = valid["scenes"][0]
            scene["beats"] = scene["beats"][:1]
            if "errors" not in context:
                scene["entities"].clear()
            else:
                errors = validator.validate(context["draft.json"], self.ws.root)["errors"]
                self.assertEqual(errors, context["errors"])
                self.assertEqual(errors[0]["code"], "E_ENTITY_UNKNOWN")
                self.assertEqual(errors[0]["location"], "$.scenes[0].beats[0].events[1].entity")
            return valid

        with patch.object(self.flow.provider, "ask", omit_actor), patch.object(grill, "merge_locked") as lock:
            self.flow.direct()
            lock.assert_not_called()
        self.assertEqual(self.flow.state["heal_rounds"], 1)
        self.assertEqual(self.ws.load("draft.json")["scenes"][0]["entities"][0]["id"], "hero")
        self.assertEqual(simulator.compile(self.ws.root / "draft.json"), self.ws.load("timeline.json"))

    def test_omitted_review_target_retries_against_original_lock(self):
        self.flow.direct()
        review = self.flow.review(True)
        old = self.ws.load("draft.json")

        def omit_target(role, context):
            self.assertEqual(context["draft.json"], old)
            self.assertEqual(context["tickets"], review["items"])
            candidate = deepcopy(old)
            scene = candidate["scenes"][0]
            scene["entities"].clear()
            scene["beats"][0]["events"].clear()
            if "errors" not in context:
                scene["beats"].pop(1)
            else:
                error, = context["errors"]
                self.assertEqual(error["code"], "E_STRUCTURE")
                self.assertEqual(error["location"], "$.scenes")
                self.assertIn("点名", error["message"])
                scene["beats"][1]["camera"]["zoom"] = 3
            return candidate

        with patch.object(self.flow.provider, "ask", omit_target):
            self.flow.direct(review)
        self.assertEqual(self.flow.state["heal_rounds"], 1)
        old["scenes"][0]["beats"][1]["camera"]["zoom"] = 3
        self.assertEqual(self.ws.load("draft.json"), old)
        self.assertEqual(simulator.compile(self.ws.root / "draft.json"), self.ws.load("timeline.json"))

    def test_malformed_review_exhausts_limit_without_publication(self):
        self.flow.direct()
        review = self.flow.review(True)
        self.flow.limit = 1
        saved = {name: self.ws.text(name) for name in ("draft.json", "timeline.json", "storyboard-readout.md")}
        with patch.object(self.flow.provider, "ask", return_value={"scenes": [None]}) as ask:
            with self.assertRaisesRegex(validator.ValidationError, "E_STRUCTURE"):
                self.flow.direct(review)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(self.flow.state["draft"], 1)
        self.assertEqual(self.flow.state["phase"], "DRAFT_REVIEW")
        for step in range(2):
            report = self.ws.load(f"rounds/attempt_2_{step}_validation.json")
            self.assertEqual(report["errors"][0]["code"], "E_STRUCTURE")
        for name, content in saved.items():
            self.assertEqual(self.ws.text(name), content)
        self.assertFalse((self.ws.root / "rounds/draft_r2.json").exists())
