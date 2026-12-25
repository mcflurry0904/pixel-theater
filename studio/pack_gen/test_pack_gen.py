"""Offline contract tests. Mock HTTP only here, never in the production registry."""

import asyncio
import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
from PIL import Image

from .__main__ import arguments
from .colab_worker import create_app
from .pipeline import STUDIO, composite, pixel_core, run
from .planner import plan
from .providers import PROVIDERS, ImageRequest
from .service import PackError
from .slots import layout_for, normalize_slots

PARTS = {
    "style": "warm highlights", "appearance": "clerk in rust tie",
    "background": {"id": "background_office", "label": "复古办公室", "description": "office"},
    "idle": {"id": "character_clerk_idle", "label": "职员待机", "description": "standing"},
    "reaction": {"id": "character_clerk_reaction", "label": "职员惊呼", "description": "jumps"},
    "props": [
        {"id": "prop_soda_can", "label": "汽水罐", "description": "soda can"},
        {"id": "prop_red_popsicle", "label": "红豆冰棍", "description": "red popsicle"},
    ],
}
EXAMPLES = STUDIO / "pixel_core" / "examples"


def planning_response(parts=PARTS):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(parts)}}]})


def encoded(blob):
    return base64.b64encode(blob).decode("ascii")


class PackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "VOLCENGINE_API_KEY": "test-ark", "HF_TOKEN_FOR_CODEX": "test-hf",
            "COLAB_WEBHOOK_URL": "https://example.test/generate", "COLAB_WEBHOOK_TOKEN": "test-worker",
        }, clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = SimpleNamespace(provider="volc", prompt="office", candidates=2, seed=42,
                                    perspective="side_view", palette="endesga32")
        self.png = (EXAMPLES / "robot.png").read_bytes()

    def client(self, handler):
        return self.enterContext(httpx.Client(transport=httpx.MockTransport(handler)))

    def test_candidate_budget_before_network(self):
        for n in (-1, 0, 1, 8, 9, 1000000):
            with self.subTest(n=n), patch.object(sys, "argv", ["pack_gen", "office", "--candidates", str(n)]):
                if 1 <= n <= 8:
                    self.assertEqual(arguments().candidates, n)
                else:
                    with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                        arguments()
                    self.assertEqual(error.exception.code, 2)

    def test_grid_preset_cli(self):
        for flags, preset in (([], "crisp"), (["--grid-preset", "retro"], "retro"),
                              (["--grid-preset", "crisp"], "crisp")):
            with patch.object(sys, "argv", ["pack_gen", "office", *flags]):
                self.assertEqual(arguments().grid_preset, preset)
        with patch.object(sys, "argv", ["pack_gen", "office", "--grid-preset", "huge"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                arguments()
            self.assertEqual(error.exception.code, 2)

    def test_pale_contact_shadow_does_not_shift_anchor(self):
        source = self.folder / "sprite.png"
        image = Image.new("RGB", (48, 48), "white")
        image.paste("#cdcdcd", (3, 32, 45, 41))
        image.paste("black", (16, 4, 32, 34))
        image.paste("white", (19, 7, 23, 12))
        image.save(source)
        slot = {"kind": "character", "logical_size": [48, 48]}
        result = pixel_core(self.folder, source, slot, "endesga32")
        self.assertEqual(result["qa"]["anchor"], {"x": 8, "y": 30})
        with Image.open(self.folder / result["pixel_path"]) as sprite:
            self.assertEqual(sprite.size, (16, 30))
            self.assertEqual(sprite.getpixel((3, 3)), (255, 255, 255, 255))

    def test_composite_clips_large_sprites_and_skips_offscreen_anchors(self):
        Image.new("RGBA", (10, 8), "black").save(self.folder / "bg.png")
        sprite = Image.new("RGBA", (25, 20), "red")
        sprite.putpixel((9, 13), (255, 255, 255, 255))
        sprite.save(self.folder / "sprite.png")
        selected = {
            "office": {"pixel_path": "bg.png"},
            "clerk": {"pixel_path": "sprite.png", "qa": {"anchor": {"x": 13, "y": 20}}},
            "cup": {"pixel_path": "sprite.png", "qa": {"anchor": {"x": 100, "y": 200}}},
        }
        composite(self.folder, selected, {
            "background": "office", "draw_order": ["office", "clerk", "cup"],
            "positions": {"clerk": {"x": 4, "y": 7}, "cup": {"x": 1, "y": 7}},
        })
        with Image.open(self.folder / "composite_preview8x.png") as preview:
            self.assertEqual(preview.size, (80, 64))
            self.assertEqual(preview.getpixel((0, 0)), (255, 255, 255, 255))
            self.assertEqual(preview.getpixel((79, 55)), (255, 0, 0, 255))
            self.assertEqual(preview.getpixel((0, 56)), (0, 0, 0, 255))

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "Colab worker dependency")
    def test_colab_render_runs_off_event_loop(self):
        render_threads = []

        def render(prompt, w, h, seed, reference):
            render_threads.append(threading.get_ident())
            return Image.open(io.BytesIO(self.png))

        async def check():
            app = create_app(render, "worker-test-token")
            payload = {"prompt": "test", "width": 768, "height": 768, "seed": 721}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://localhost") as client:
                self.assertEqual((await client.post("/generate", json=payload)).status_code, 401)
                headers = {"Authorization": "Bearer worker-test-token"}
                response = await client.post("/generate", headers=headers, json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(render_threads), 1)
                self.assertNotEqual(render_threads[0], threading.get_ident())

        asyncio.run(check())

    def test_locked_plan_custom_palette_and_real_pixel_core(self):
        custom = self.folder / "my_colors.json"
        custom.write_text('["000000", "#ffffff", "#66AAFF"]')
        self.args.palette = str(custom)
        self.args.perspective = "top_down"
        self.args.grid_preset = "retro"
        calls = []
        os.environ["VOLCENGINE_PLANNER_MODEL"] = "test-plan"
        os.environ["VOLCENGINE_IMAGE_MODEL"] = "test-image"

        def handle(req):
            body = json.loads(req.content)
            self.assertEqual(req.headers["Authorization"], "Bearer test-ark")
            if req.url.path.endswith("/chat/completions"):
                self.assertEqual(body["model"], "test-plan")
                return planning_response(dict(PARTS, candidates=99, perspective="side_view", slots=[]))
            self.assertEqual(req.url.path, "/api/v3/images/generations")
            self.assertEqual(body["model"], "test-image")
            calls.append(body)
            raw = (EXAMPLES / "lighthouse.jpg").read_bytes() if len(calls) <= 2 else self.png
            return httpx.Response(200, json={"data": [{"b64_json": encoded(raw)}]})

        directory = run(self.args, self.client(handle), self.folder)
        self.assertEqual(len(calls), 10)
        spec = json.loads((directory / "pack-spec.json").read_text())
        self.assertEqual(spec["grid_preset"], "retro")
        self.assertEqual([s["logical_size"] for s in spec["slots"]],
                         [[160, 90], [48, 48], [48, 48], [12, 12], [12, 12]])
        self.assertEqual(json.loads((directory / "palette.json").read_text()), spec["palette_colors"])
        for i, body in enumerate(calls):
            self.assertIn("top-down", body["prompt"])
            if i < 2:
                self.assertIn("Low to medium contrast", body["prompt"])
                self.assertIn("large flat color blocks", body["prompt"])
            else:
                self.assertNotIn("pure white background", body["prompt"])
                for detail in ("isolated subject", "magenta #FF00FF", "untextured", "Thick dark outline",
                               "desk", "table", "chair", "floor", "shadow", "furniture", "clutter",
                               "stairs", "flower pots", "floating alone", "clear silhouette"):
                    self.assertIn(detail, body["prompt"])
                if i >= 6:
                    self.assertNotIn("85%", body["prompt"])
            self.assertEqual("image" in body, i in (4, 5))
            if i in (4, 5):
                self.assertEqual(body["image"], "data:image/png;base64," + encoded(self.png))
            if 2 <= i < 6:
                self.assertIn(PARTS["appearance"], body["prompt"])
        meta = json.loads((directory / "run-meta.json").read_text())
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(len(meta["selected"]), 5)
        self.assertTrue(all(name.endswith("_01.pixel.png") for name in meta["selected"].values()))
        for entry in meta["candidates"]:
            qa = json.loads((directory / entry["qa_path"]).read_text())
            self.assertEqual(qa, entry["qa"])
            self.assertTrue(qa["passed"])
            self.assertEqual(qa["palette"], "palette.json")
            with Image.open(directory / entry["pixel_path"]) as pixel:
                if entry["slot"] == "background_office":
                    self.assertFalse(qa.get("require_cutout", False))
                    self.assertEqual(pixel.size, (160, 90))
                    self.assertEqual(pixel.getchannel("A").getextrema(), (255, 255))
                else:
                    self.assertTrue(qa["require_cutout"])
                    self.assertFalse(qa["cutout_warning"])
                    self.assertGreaterEqual(qa["transparent_ratio"], .12)
                    self.assertEqual(pixel.getchannel("A").getbbox(), (0, 0, *pixel.size))
                    self.assertEqual(pixel.getchannel("A").getextrema(), (0, 255))
        with Image.open(directory / meta["composite_path"]) as preview:
            self.assertEqual(preview.size, (1280, 720))
            pixels = np.asarray(preview)
            np.testing.assert_array_equal(pixels, pixels[::8, ::8].repeat(8, 0).repeat(8, 1))

    def test_crisp_semantic_plan_through_composite(self):
        def handle(req):
            if req.url.path.endswith("/chat/completions"):
                return planning_response(dict(PARTS, grid_preset="retro", logical_sizes={}))
            return httpx.Response(200, json={"data": [{"b64_json": encoded(self.png)}]})

        self.args.candidates = 1
        directory = run(self.args, self.client(handle), self.folder)
        spec = json.loads((directory / "pack-spec.json").read_text())
        meta = json.loads((directory / "run-meta.json").read_text())
        self.assertEqual(spec["grid_preset"], "crisp")
        self.assertEqual(spec["logical_sizes"], {
            "background": [240, 135], "character": [64, 64], "prop": [20, 20],
        })
        subjects = [PARTS["background"], PARTS["idle"], PARTS["reaction"], *PARTS["props"]]
        self.assertEqual([s["id"] for s in spec["slots"]], [s["id"] for s in subjects])
        self.assertEqual([s["label"] for s in spec["slots"]], [s["label"] for s in subjects])
        for slot in spec["slots"]:
            key = slot["id"]
            self.assertEqual(slot["logical_size"], spec["logical_sizes"][slot["kind"]])
            w, h = slot["logical_size"]
            self.assertIn(f"{w}x{h} logical pixel grid", slot["prompt"])
            self.assertEqual(meta["selected"][key], f"candidates/{key}_01.pixel.png")
            with Image.open(directory / meta["selected"][key]) as pixel:
                self.assertLessEqual(pixel.width, w)
                self.assertLessEqual(pixel.height, h)
                if slot["kind"] == "background":
                    self.assertEqual(pixel.size, (w, h))
        with Image.open(directory / meta["composite_path"]) as preview:
            self.assertEqual(preview.size, (1920, 1080))
            pixels = np.asarray(preview)
            np.testing.assert_array_equal(pixels, pixels[::8, ::8].repeat(8, 0).repeat(8, 1))

    def test_explicit_state_survives_slot_reordering(self):
        spec = plan(self.client(lambda req: planning_response()), "office", "side_view", "pico8", [], 1)
        slots = spec["slots"]
        spec["slots"] = normalize_slots([slots[i] for i in (2, 3, 0, 1, 4)])
        layout = layout_for(spec)
        self.assertEqual(layout["draw_order"], ["background_office", "prop_soda_can",
                         "character_clerk_idle", "character_clerk_reaction", "prop_red_popsicle"])
        self.assertEqual(layout["idle"], "character_clerk_idle")
        self.assertEqual(layout["reaction"], "character_clerk_reaction")

    def test_first_qualified_candidate_and_missing_slot(self):
        def handle(req):
            if req.url.path.endswith("/chat/completions"):
                return planning_response()
            return httpx.Response(200, content=self.png, headers={"X-Model-Id": "test-model"})

        def checks(directory, raw, slot, palette):
            passed = raw.stem.endswith("_02") and slot["id"] != "prop_soda_can"
            return {"qa": {"passed": passed}, "pixel_path": raw.name}

        self.args.provider = "colab"
        with patch("studio.pack_gen.pipeline.pixel_core", checks):
            with self.assertRaisesRegex(PackError, "prop_soda_can"):
                run(self.args, self.client(handle), self.folder)
        directory = next(self.folder.iterdir())
        meta = json.loads((directory / "run-meta.json").read_text())
        self.assertEqual(meta["status"], "failed")
        self.assertEqual(len(meta["candidates"]), 10)
        for item in meta["candidates"][4:6]:
            self.assertEqual(item["reference_path"], "raw/character_clerk_idle_02.png")
        self.assertFalse((directory / "composite_preview8x.png").exists())

    def test_reject_invalid_plans(self):
        for changes in ({"props": []}, {"style": 1}, {"props": PARTS["props"][:1] * 2},
                        {"idle": ""}, {"reaction": dict(PARTS["reaction"], description="standing")}):
            with self.assertRaises(PackError):
                plan(self.client(lambda r: planning_response(dict(PARTS, **changes))),
                     "idea", "side_view", "pico8", [], 1)

    def test_invalid_names_fail_before_image_requests(self):
        first, second = PARTS["props"]
        for changes in ({"id": first["id"]}, {"id": "prop_2"}, {"id": "prop_cookie/../../bad"},
                        {"id": "prop_Can"}, {"id": "prop_x__y"}, {"id": "prop_x_"},
                        {"id": "prop_" + "z" * 44}, {"label": "   "}, {"label": "popsicle"},
                        {"label": None}):
            def handle(req):
                self.assertTrue(req.url.path.endswith("/chat/completions"))
                return planning_response(dict(PARTS, props=[first, dict(second, **changes)]))

            with self.subTest(changes=changes), self.assertRaises(PackError):
                run(self.args, self.client(handle), self.folder)

    def test_hf_and_colab_requests(self):
        def handle(req):
            body = json.loads(req.content)
            self.assertEqual(body["seed"], 721)
            if req.url.host == "router.huggingface.co":
                self.assertEqual(req.headers["Authorization"], "Bearer test-hf")
                self.assertEqual(body["image_size"], {"width": 1024, "height": 576})
                return httpx.Response(200, json={"images": [{"url": "data:image/png;base64," + encoded(self.png)}]})
            self.assertEqual(req.headers["Authorization"], "Bearer test-worker")
            self.assertEqual(body["reference_b64"], encoded(self.png))
            return httpx.Response(200, content=self.png, headers={"X-Model-Id": "test-model"})

        client = self.client(handle)
        for name in ("hf", "colab"):
            provider = PROVIDERS[name](client)
            ref = EXAMPLES / "robot.png" if provider.supports_reference else None
            result = provider.generate(ImageRequest("pixel art", (160, 90), 721, ref))
            self.assertEqual(result.content, self.png)
            self.assertEqual(result.seed, 721)

    def test_no_fallback_or_token_leak_on_failure(self):
        for provider, mode in (("volc", "403"), ("hf", "401"), ("colab", "timeout"),
                               ("volc", "bad base64"), ("colab", "not an image")):
            requests = []

            def handle(req):
                requests.append(req.url.host)
                if req.url.path.endswith("/chat/completions"):
                    return planning_response()
                if mode == "timeout":
                    raise httpx.ReadTimeout("test-worker")
                if mode == "bad base64":
                    return httpx.Response(200, json={"data": [{"b64_json": "!"}]})
                if mode == "not an image":
                    return httpx.Response(200, content=b"invalid", headers={"X-Model-Id": "test-model"})
                return httpx.Response(int(mode), json={"error": {"message": "test-ark", "code": "test-ark"}})

            self.args.provider = provider
            with self.subTest(provider=provider, mode=mode), self.assertRaises(PackError) as error:
                run(self.args, self.client(handle), self.folder / mode)
            if mode == "403":
                self.assertIn("生图模型", str(error.exception))
            self.assertEqual(len(requests), 2)
            directory = next((self.folder / mode).iterdir())
            self.assertFalse(list((directory / "raw").iterdir()))
            self.assertFalse((directory / "composite_preview8x.png").exists())
            text = (directory / "run-meta.json").read_text()
            self.assertEqual(json.loads(text)["status"], "failed")
            for token in ("test-ark", "test-worker", "test-hf"):
                self.assertNotIn(token, text)


def load_tests(loader, tests, pattern):
    # Keep the documented unittest module entry point as well as discovery.
    if pattern is None:
        from . import test_factory
        tests.addTests(loader.loadTestsFromModule(test_factory))
    return tests


if __name__ == "__main__":
    unittest.main()
