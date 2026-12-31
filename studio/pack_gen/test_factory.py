"""Offline factory contract tests. No credentials or image generation required."""

import asyncio
import base64
import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

import httpx
from PIL import Image

from studio.style_pack import StylePack, palette_id
from .__main__ import arguments
from .colab_worker import create_app
from .media import import_png
from .orders import colab_request_fields, compile_order, markdown_order
from .pipeline import master_path, produce, run
from .planner import plan_order
from .providers import ImageRequest
from .service import PackError
from .slots import layout_for, normalize_slots


class OrderTests(unittest.TestCase):
    def test_palette_identity_and_style_roundtrip(self):
        style = StylePack(palette=["#00ffCC", "101010", "101010"], perspective="top_down",
                          grid_preset="retro", outline="auto", despeckle=True, resample="center")
        self.assertEqual(StylePack.parse(json.loads(json.dumps(style.snapshot()))), style)
        self.assertRegex(style.palette_id, r"^custom_[0-9a-f]{8}$")
        self.assertEqual(style.palette_id, StylePack(palette=["#101010", "00FFcc"]).palette_id)
        self.assertNotEqual(style.palette_id, StylePack(palette=["101010", "00ffcd"]).palette_id)
        self.assertEqual(StylePack(palette="pico8").palette_id, "pico8")
        with self.assertRaises(ValueError):
            palette_id("pico8", style.colors)

    def test_invalid_style_fields_rejected(self):
        for fields in ({"palette": []}, {"palette": ["#abc"]}, {"palette": [None]},
                       {"outline": "blue"}, {"resample": "bilinear"}, {"despeckle": "false"},
                       {"bg_tolerance": True}, {"bg_tolerance": 256}, {"perspective": "unknown"},
                       {"grid_preset": "unsupported"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                StylePack.parse(fields)

    def test_all_kinds_and_one_slot_without_backdrop(self):
        kinds = ["background", "character", "prop", "vfx", "overlay", "icon", "ui", "tile"]
        slots = [{"kind": k, "id": k + "_scene"} for k in kinds]
        spec = compile_order({"slots": slots, "style_pack": "retro"})
        self.assertEqual([s["kind"] for s in spec["slots"]], kinds)
        self.assertEqual(spec["slots"][0]["logical_size"], [160, 90])
        for slot in spec["slots"][0], spec["slots"][-1]:
            self.assertFalse(slot["trim"] or slot["remove_bg"])
        icon = compile_order({"slots": [dict(slots[5], logical_size=[11, 17])]}, candidates=1)
        layout = layout_for(icon)
        self.assertIsNone(layout["background"])
        self.assertEqual(layout["size"], [11, 17])
        self.assertEqual(layout["draw_order"], ["icon_scene"])
        self.assertEqual(icon["candidates"], 1)

    def test_scene_grids_and_replaying_explicit_historical_sizes(self):
        slots = [{"kind": kind, "id": kind} for kind in ("background", "character", "prop")]
        for preset, stage, actor, prop, old_actor, old_prop in (
                ("crisp", [240, 135], 40, 16, 64, 20), ("retro", [160, 90], 28, 12, 48, 12)):
            with self.subTest(preset=preset):
                spec = compile_order({"style_pack": preset, "slots": slots})
                self.assertEqual([s["logical_size"] for s in spec["slots"]],
                                 [stage, [actor, actor], [prop, prop]])
                # A full-body sprite fills about 85% of its own grid.
                self.assertAlmostEqual(.85 * actor / stage[1], .25, delta=.02)
                historical = {"background": stage, "character": [old_actor] * 2, "prop": [old_prop] * 2}
                old = {"grid_preset": preset, "logical_sizes": historical, "slots": [
                    dict(s, logical_size=historical[s["kind"]]) for s in slots]}
                replay = compile_order(old)
                self.assertEqual(json.loads(json.dumps(replay["logical_sizes"])), historical)
                for slot in replay["slots"]:
                    w, h = historical[slot["kind"]]
                    self.assertEqual(slot["logical_size"], [w, h])
                    self.assertIn(f"{w}x{h} logical pixel grid", slot["prompt"])
                old["slots"].append({"id": "guest", "kind": "character"})
                mixed = compile_order(old)
                self.assertEqual(mixed["slots"][1]["logical_size"], historical["character"])
                self.assertEqual(mixed["slots"][-1]["logical_size"], [actor, actor])
                self.assertEqual(mixed["logical_sizes"]["character"], (actor, actor))

    def test_side_scrolling_camera_and_building_scale_only_for_side_view_backgrounds(self):
        slots = [{"kind": k, "id": k} for k in ("background", "character", "prop", "tile")]
        for perspective in ("side_view", "top_down"):
            spec = compile_order({"perspective": perspective, "slots": slots})
            for slot in spec["slots"]:
                side_stage = perspective == "side_view" and slot["kind"] == "background"
                with self.subTest(view=perspective, kind=slot["kind"]):
                    for phrase in ("flat 2D side-scrolling stage parallel to the camera",
                                   "no deep one-point perspective receding road or vanishing point",
                                   "doorframes", "ground floors", "35%", "45%", "25%"):
                        self.assertEqual(phrase in slot["prompt"], side_stage, phrase)

    def test_shared_art_and_scene_are_isolated_for_every_non_background_kind(self):
        kinds = ("background", "character", "prop", "icon", "vfx", "ui", "overlay", "tile")
        art = "top-left warm moonlight, cool blue shadows, dark 1px outline, 4 heads tall"
        scene = "courtyard with old apartment blocks and hanging vines"
        spec = compile_order({"prompt": "a hidden place", "art_direction": art, "scene_context": scene,
                              "style": "never copy this office", "slots": [
                                  {"kind": k, "id": k+"_sample", "description": "brass key"} for k in kinds]})
        self.assertEqual(spec["art_direction"], art)
        self.assertEqual(spec["style"], art)
        self.assertEqual(spec["scene_context"], scene)
        for slot in spec["slots"]:
            self.assertIn(art, slot["prompt"])
            self.assertNotIn("hidden place", slot["prompt"])
            self.assertNotIn("office", slot["prompt"])
            self.assertEqual(scene in slot["prompt"], slot["kind"] == "background")
            self.assertEqual(slot["keep_main_component"], slot["kind"] in ("character", "prop", "icon"))
            self.assertFalse(slot["segment"])
            if slot["kind"] in ("character", "prop", "icon"):
                self.assertIn("pure magenta #FF00FF", slot["prompt"])
                self.assertIn("floating alone", slot["prompt"])
            elif slot["kind"] in ("background", "tile"):
                self.assertNotIn("chroma key", slot["prompt"])

    def test_legacy_or_contaminated_direction_moves_scene_terms_out_of_shared_art(self):
        for field in ("art_direction", "style"):
            order = {field: "warm highlights, apartment windows, 深色木桌和盆栽, 左上方暖光",
                     "slots": [{"kind": "background", "id": "bg"},
                               {"kind": "character", "id": "actor", "appearance": "white shirt"},
                               {"kind": "prop", "id": "tin", "description": "small red tin"}]}
            spec = compile_order(order)
            self.assertEqual(spec["art_direction"], "warm highlights, 左上方暖光")
            background, actor, thing = spec["slots"]
            self.assertIn("white shirt", actor["prompt"])
            self.assertIn("small red tin", thing["prompt"])
            for forbidden in ("apartment windows", "木桌", "盆栽"):
                self.assertIn(forbidden, spec["scene_context"])
                self.assertIn(forbidden, background["prompt"])
                self.assertNotIn(forbidden, actor["prompt"])
                self.assertNotIn(forbidden, thing["prompt"])

    def test_long_chinese_art_clauses_exclude_non_visual_suffixes(self):
        clause = "高光" * 400 + "灯塔"
        order = {"art_direction": "暖色调，" + clause, "slots": [{"kind": "icon", "id": "sun"}]}
        spec = compile_order(order)
        self.assertEqual(spec["art_direction"], "暖色调")
        self.assertEqual(spec["scene_context"], clause)
        self.assertNotIn("灯塔", spec["slots"][0]["prompt"])

    def test_green_key_for_magenta_sprite_and_explicit_cutout_overrides(self):
        slot = {"kind": "icon", "description": "fuchsia ruby", "id": "icon_ruby"}
        spec = compile_order({"slots": [dict(slot, keep_main_component=False, segment=True),
                                        dict(slot, id="icon_square", remove_bg=False)]})
        isolated, solid = spec["slots"]
        self.assertIn("green #00FF00", isolated["prompt"])
        self.assertNotIn("#FF00FF", isolated["prompt"])
        self.assertTrue(isolated["segment"])
        self.assertFalse(isolated["keep_main_component"])
        self.assertFalse(solid["keep_main_component"])
        self.assertNotIn("chroma key", solid["prompt"])
        for flag in ("segment", "keep_main_component"):
            with self.assertRaises(PackError):
                compile_order({"slots": [dict(slot, **{flag: "false"})]})

    def test_character_groups_keep_independent_masters(self):
        slots = [{"kind": "character", "id": f"{group}_{pose}", "appearance": look,
                  "state": pose, "group": group}
                 for group, pose, look in (("a", "idle", "red coat"), ("b", "idle", "green hat"),
                                           ("a", "jump", "wrong"), ("b", "sit", "wrong"))]
        spec = compile_order({"slots": slots})
        masters = layout_for(spec)["masters"]
        for slot in spec["slots"]:
            self.assertEqual(masters[slot["id"]], slot["group"] + "_idle")
            self.assertIn("red coat" if slot["group"] == "a" else "green hat", slot["prompt"])
            self.assertNotIn("wrong", slot["prompt"])

    def test_markdown_chinese_english_tables_and_animation(self):
        text = r"""
# 素材
| 素材ID | 类型 | 名称 | 描述 | 逻辑尺寸 | 帧数 |
| :--- | --- | --- | --- | ---: | ---: |
| `spark` | 特效 | 火花 | red \| blue | 16×24 | 3 |

slot_id | kind | label | size
--- | --- | --- | ---
stone | tile | 石砖 | 32x32
"""
        spec = compile_order(markdown_order(text))
        *frames, tile = spec["slots"]
        self.assertEqual([s["frame"] for s in frames], [1, 2, 3])
        self.assertEqual(len({s["id"] for s in frames}), 3)
        self.assertEqual(len({s["group"] for s in frames}), 1)
        for s in frames:
            self.assertEqual(s["description"], "red | blue")
            self.assertEqual(s["logical_size"], [16, 24])
            self.assertEqual(s["frame_count"], 3)
        self.assertEqual(tile["kind"], "tile")
        self.assertEqual(tile["logical_size"], [32, 32])

    def test_malformed_markdown_rows_and_counts(self):
        head = "id | kind | frames | size\n--- | --- | --- | ---\n"
        for row in ("", "a | icon", "a | tile | 1 | 32", "a | vfx | 2.5 | 32x32",
                    "a | vfx | 0 | 32x32", "a | vfx | 999999999 | 32x32"):
            with self.subTest(row=row), self.assertRaises(PackError):
                compile_order(markdown_order(head + row))

    def test_unsafe_ids_collisions_and_invalid_values(self):
        base = {"kind": "vfx", "id": "smoke"}
        frames = compile_order({"slots": [dict(base, frames=2)]})["slots"]
        for slots in ([], [base, base], [dict(base, frames=2), dict(base, id=frames[-1]["id"])],
                      [dict(base, kind="tile", trim=True)], [dict(base, remove_bg="yes")]):
            with self.subTest(slots=slots), self.assertRaises(PackError):
                compile_order({"slots": slots})
        for field, values in (("id", ["../x", "/tmp/file", "A", "bad__id", "a.b", "x"*49]),
                              ("kind", ["bogus", None, []]),
                              ("logical_size", [[], [1, 0], [513, 1], [True, 16], "32x32"]),
                              ("frames", [0, -1, True, 1.5, "3", None, 10**9])):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(PackError):
                    compile_order({"slots": [dict(base, **{field: value})]})
        for count in (True, 0, 9, 1.5, "2"):
            with self.subTest(count=count), self.assertRaises(PackError):
                compile_order({"slots": [base], "candidates": count})

    def test_untrusted_order_cannot_read_local_files(self):
        slot = {"kind": "icon", "id": "key"}
        filename = "../local.json"
        with patch("pathlib.Path.open", side_effect=AssertionError("unexpected file read")):
            for order in ({"style_pack": {"palette": filename}, "slots": [slot]},
                          {"palette": filename, "slots": [slot]},
                          {"slots": [dict(slot, path=filename)]},
                          {"slots": [dict(slot, imports=[filename])]}):
                with self.subTest(order=order), self.assertRaises((ValueError, PackError)):
                    compile_order(order)
            # Older manifests stored both a palette filename and its complete snapshot.
            spec = compile_order({"slots": [slot], "palette": "palette.json",
                                  "palette_colors": ["#010203", "ffffff"]})
            self.assertEqual(spec["palette_id"], StylePack(palette=["010203", "ffffff"]).palette_id)

    def test_original_layout_is_inferred_without_mutating_legacy_slots(self):
        sizes = {"background": [160, 90], "character": [32, 32], "prop": [16, 16]}
        keys = ["background", "character_idle", "character_reaction", "prop_1", "prop_2"]
        old = [{"kind": key.split("_")[0], "id": key, "logical_size": sizes[key.split("_")[0]]}
               for key in keys]
        slots = normalize_slots(old)
        self.assertNotIn("state", old[1])
        self.assertEqual([s["id"] for s in slots], keys)
        self.assertEqual([s["label"] for s in slots[-2:]], ["道具 01", "道具 02"])
        layout = layout_for({"slots": slots, "logical_sizes": sizes})
        self.assertEqual(layout["masters"]["character_reaction"], "character_idle")
        self.assertEqual([layout["positions"][k]["x"] for k in layout["draw_order"][1:]],
                         [32, 64, 96, 128])


class PlannerContractTests(unittest.TestCase):
    def plan(self, slots, **fields):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            self.assertTrue(request.url.path.endswith("/chat/completions"))
            message = json.loads(request.content)["messages"][0]["content"]
            self.assertIn("scene_context", message)
            self.assertIn("art_direction", message)
            answer = {"slots": slots, "candidates": 99, "palette": "pico8", **(fields or {"style": "warm"})}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        with patch.dict(os.environ, VOLCENGINE_API_KEY="unused-test-value"), \
                httpx.Client(transport=httpx.MockTransport(respond)) as client:
            order = plan_order(client, "一组火花", {"palette": "gameboy4", "grid_preset": "retro"}, 1)
        self.assertEqual(len(calls), 1)
        return order

    def test_plan_is_editable_and_does_not_copy_scene_into_character(self):
        actor = {"kind": "character", "id": "character_singer", "label": "歌手",
                 "summary": "白衬衫歌手挥手", "description": "waves", "appearance": "wearing a white shirt"}
        room = {"kind": "background", "id": "background_stage", "label": "舞台", "description": "empty stage"}
        order = self.plan([room, actor], art_direction="cool shadows, backstage curtains",
                          scene_context="concert hall")
        self.assertEqual(order["art_direction"], "cool shadows")
        self.assertIn("concert hall", order["scene_context"])
        self.assertIn("backstage curtains", order["scene_context"])
        self.assertEqual(order["slots"][1]["summary"], actor["summary"])
        order["scene_context"] = "neon skyline"
        spec = compile_order(order)
        bg, sprite = spec["slots"]
        self.assertIn("neon skyline", bg["prompt"])
        self.assertNotIn("neon skyline", sprite["prompt"])
        self.assertIn("white shirt", sprite["prompt"])
        self.assertIn("waves", sprite["prompt"])

    def test_planner_returns_editable_order_and_keeps_local_constraints(self):
        order = self.plan([{"kind": "vfx", "id": "vfx_spark", "label": "闪光", "description": "spark",
                            "frames": 2, "path": "/bad", "logical_size": [9999, 1]}])
        self.assertEqual(len(order["slots"]), 1)
        self.assertNotIn("path", order["slots"][0])
        self.assertEqual(order["slots"][0]["logical_size"], [32, 32])
        order["slots"][0]["logical_size"] = [24, 24]
        spec = compile_order(order)
        self.assertEqual(spec["palette_id"], "gameboy4")
        self.assertEqual(spec["candidates"], 1)
        self.assertEqual([s["logical_size"] for s in spec["slots"]], [[24, 24], [24, 24]])

    def test_planner_rejects_invalid_frame_count_and_duplicates(self):
        slot = {"kind": "vfx", "id": "vfx_spark", "label": "火花", "description": "orange spark"}
        for slots in ([slot, slot], [dict(slot, frames=False)], [dict(slot, id="vfx_x/../bad")]):
            with self.assertRaises(PackError):
                self.plan(slots)


class ColabSizeTests(unittest.TestCase):
    def test_ark_rendering_rounds_up_to_minimum_area(self):
        for wh in ((7, 2), (110, 213), (4, 1), (16, 9), (1, 1)):
            w, h = ImageRequest("test", wh, 1).render_size(2560)
            self.assertGreaterEqual(w * h, 3686400)
            self.assertEqual((w % 8, h % 8), (0, 0))

    def test_render_sizes_preserve_aspect_within_one_worker_step(self):
        for w, h in ((96, 32), (16, 64), (3, 2), (24, 29), (13, 13)):
            width, height = ImageRequest("test", (w, h), 1).render_size()
            self.assertEqual((width % 8, height % 8), (0, 0))
            self.assertLessEqual(abs(width * h - height * w), max(w, h) * 4)
        with self.assertRaises(PackError):
            ImageRequest("test", (17, 4), 1).render_size()

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "Colab worker dependency")
    def test_worker_pads_reference_and_rejects_unsafe_sizes(self):
        reference = Image.new("RGBA", (4, 4), (255, 0, 0, 255))
        reference.putpixel((0, 0), (0, 0, 0, 0))
        buf = io.BytesIO()
        reference.save(buf, format="PNG")
        payload = {"prompt": "pixel art", "width": 768, "height": 256, "seed": 9,
                   "reference_b64": base64.b64encode(buf.getvalue()).decode()}
        calls = []

        def render(prompt, width, height, seed, ref):
            calls.append(ref)
            return ref

        async def check():
            app = create_app(render, "worker-test-token")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         headers={"Authorization": "Bearer worker-test-token"},
                                         base_url="http://localhost") as client:
                response = await client.post("/generate", json=payload)
                self.assertEqual(response.status_code, 200)
                for override in ({"width": 767}, {"width": 1280}, {"height": True},
                                 {"width": 1536, "height": 1536}, {"reference_b64": "!"}):
                    bad = await client.post("/generate", json={**payload, **override})
                    self.assertEqual(bad.status_code, 422)

        asyncio.run(check())
        self.assertEqual(len(calls), 1)
        frame = calls[0]
        self.assertEqual(frame.size, (768, 256))
        # All corners of the 4x4 reference are opaque red except (0,0) which is transparent,
        # so corner median RGB is (255, 0, 0) instead of hardcoded white.
        self.assertEqual(frame.getpixel((10, 120)), (255, 0, 0))
        self.assertEqual(frame.getpixel((260, 5)), (255, 0, 0))
        self.assertEqual(frame.getpixel((384, 128)), (255, 0, 0))

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "Colab worker dependency")
    def test_worker_uses_bg_color_negative_prompt_and_returns_503_on_oom(self):
        from .colab_worker import OOMError

        transparent = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
        transparent.putpixel((4, 4), (10, 20, 30, 255))
        buf = io.BytesIO()
        transparent.save(buf, format="PNG")
        seen = {}

        def render(prompt, width, height, seed, ref, negative_prompt=None):
            seen["ref"] = ref
            seen["negative_prompt"] = negative_prompt
            if "trigger_oom" in prompt:
                raise OOMError("oom")
            return ref

        async def check():
            app = create_app(render, "worker-test-token")
            payload = {
                "prompt": "pixel art", "negative_prompt": "desk, floor",
                "bg_color": "#FF00FF", "width": 512, "height": 512, "seed": 1,
                "reference_b64": base64.b64encode(buf.getvalue()).decode(),
            }
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         headers={"Authorization": "Bearer worker-test-token"},
                                         base_url="http://localhost") as client:
                ok = await client.post("/generate", json=payload)
                self.assertEqual(ok.status_code, 200)
                bad_bg = await client.post("/generate", json={**payload, "bg_color": "magenta"})
                self.assertEqual(bad_bg.status_code, 422)
                oom = await client.post("/generate", json={**payload, "prompt": "trigger_oom"})
                self.assertEqual(oom.status_code, 503)

        asyncio.run(check())
        self.assertEqual(seen["negative_prompt"], "desk, floor")
        self.assertEqual(seen["ref"].getpixel((0, 0)), (255, 0, 255))

    def test_colab_compact_prompt_and_markdown_style_inheritance(self):
        from director import assets as director_assets

        slot = {"id": "hero_idle", "kind": "character", "label": "小勇者",
                "appearance": "小勇者", "description": "hero standing with sword",
                "state": "idle", "remove_bg": True}
        prompt, negative, bg = colab_request_fields(slot, art="warm light", perspective="side_view")
        self.assertEqual(bg, "#FF00FF")
        self.assertLessEqual(prompt.split().index("chroma"), 20)
        self.assertIn("#FF00FF", prompt)
        self.assertNotIn("小勇者", prompt)
        self.assertNotRegex(prompt, r"#[0-9a-fA-F]{6}.*#[0-9a-fA-F]{6}")
        self.assertIn("desk", negative)
        self.assertIn("furniture", negative)

        # Missing token & 401 guidance
        with patch.dict(os.environ, {"COLAB_WEBHOOK_URL": "https://worker.test/generate"}, clear=True):
            with self.assertRaisesRegex(PackError, "COLAB_WEBHOOK_TOKEN"):
                from .providers import Colab
                with httpx.Client() as c:
                    Colab(c)

        # director -> studio markdown style inheritance
        inv = {"art": {"grid_preset": "retro", "perspective": "top_down",
                       "palette_id": "pico8", "logical_canvas": [160, 90], "assets": {}}}
        md = director_assets.requests_markdown(
            [{"id": "key", "kind": "prop", "label": "钥匙", "description": "gold key", "logical_size": [12, 12]}],
            "试演", inv,
        )
        order = markdown_order(md)
        self.assertEqual(order["style_pack"], {"grid_preset": "retro", "perspective": "top_down", "palette": "pico8"})
        self.assertEqual(order["prompt"], "试演")
        spec = compile_order(order)
        self.assertEqual(spec["grid_preset"], "retro")
        self.assertEqual(spec["palette_id"], "pico8")


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, clear=True))
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runs = self.folder / "runs"
        self.red = self.folder / "red.png"
        self.ink = self.folder / "ink.png"
        Image.new("RGBA", (8, 8), "#f00000").save(self.red)
        Image.new("RGBA", (8, 8), "#101010").save(self.ink)
        self.style = {"palette": ["#101010", "#f00000"], "perspective": "top_down", "grid_preset": "retro"}
        self.slot = {"kind": "icon", "id": "icon_flame", "label": "火苗",
                     "logical_size": [8, 8], "remove_bg": False}
        self.order = {"style_pack": self.style, "slots": [self.slot], "candidates": 1}
        self.client = self.enterContext(httpx.Client(transport=httpx.MockTransport(
            lambda req: self.fail("unexpected HTTP request"))))

    @staticmethod
    def args(*argv):
        with patch.object(sys, "argv", ["pack_gen", *map(str, argv)]):
            return arguments()

    def test_plan_only_writes_editable_json_then_import_uses_no_planner(self):
        def answer(req):
            self.assertTrue(req.url.path.endswith("/chat/completions"))
            content = json.dumps({"style": "dark", "slots": [dict(self.slot, description="red flame")]})
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

        style = self.folder / "style.json"
        style.write_text(json.dumps(self.style), encoding="utf-8-sig")
        args = self.args("火苗图标", "--style-pack", style, "--candidates", 1, "--plan-only")
        with patch.dict(os.environ, VOLCENGINE_API_KEY="test"), \
                httpx.Client(transport=httpx.MockTransport(answer)) as planner:
            plan = run(args, planner, self.runs)
        self.assertEqual([p.name for p in plan.iterdir()], ["order.json"])
        path = plan / "order.json"
        order = json.loads(path.read_text())
        self.assertEqual(order["style_pack"]["palette"], self.style["palette"])
        order["slots"][0].update(self.slot)
        path.write_text(json.dumps(order))
        args = self.args("--order", path, "--import", f"icon_flame={self.red}", "--budget", 0)
        output = run(args, self.client, self.runs)
        meta = json.loads((output / "run-meta.json").read_text())
        self.assertEqual(meta["status"], "completed")
        self.assertEqual(meta["planned_images"], 0)
        self.assertEqual(meta["candidates"][0]["source_type"], "imported")
        self.assertEqual(json.loads((output / "palette.json").read_text()), self.style["palette"])

    def test_cutout_cli_overrides_are_replayable_and_only_apply_to_cutouts(self):
        path = self.folder / "input.json"
        path.write_text(json.dumps({"slots": [
            {"kind": "background", "id": "bg"}, {"kind": "prop", "id": "bag"}, self.slot]}))
        args = self.args("--order", path, "--plan-only", "--outline", "auto",
                         "--segment", "--no-keep-main-component")
        folder = run(args, self.client, self.runs)
        order = json.loads((folder / "order.json").read_text())
        self.assertEqual(order["style_pack"]["outline"], "auto")
        bg, bag, opaque = order["slots"]
        self.assertTrue(bag["segment"])
        self.assertFalse(bag["keep_main_component"])
        for other in (bg, opaque):
            self.assertNotIn("segment", other)
            self.assertNotIn("keep_main_component", other)
        self.assertEqual(compile_order(order)["slots"][1]["prompt"].count("#FF00FF"), 1)

    def test_requests_zip_import_preserves_source_and_empty_slots(self):
        table = self.folder / "asset-requests.md"
        table.write_text("id|kind|size\n---|---|---\ncoal|tile|8x8\nwater|tile|8x8")
        archive = self.folder / "tiles.zip"
        with ZipFile(archive, "w") as z:
            z.write(self.ink, "assets/coal.png")
        args = self.args("--asset-requests", table, "--import-only", "--palette", "pico8",
                         "--import", f"coal={archive}!assets/coal.png", "--budget", 0)
        output = run(args, self.client, self.runs)
        meta = json.loads((output / "run-meta.json").read_text())
        self.assertEqual(meta["status"], "draft")
        self.assertEqual(list(meta["selected"]), ["coal"])
        item, = meta["candidates"]
        self.assertEqual(item["source_type"], "imported")
        self.assertEqual((output / item["raw_path"]).read_bytes(), self.ink.read_bytes())
        self.assertTrue(item["qa"]["passed"])
        self.assertTrue(json.loads((output / item["qa_path"]).read_text())["tile"]["seamless"])
        self.assertFalse((self.folder / "assets").exists())

    def test_bad_cli_combinations(self):
        for flags in (("--order", "a", "prompt"), ("--requests", "a", "--order", "b"),
                      ("--order", "a", "--import", "no-slot"), ("prompt", "--budget", -1),
                      ("prompt", "--reuse-threshold", "nan"), ("prompt", "--seed", 2**31),
                      ("prompt", "--import-only", "--reuse-library")):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.args(*flags)

    def test_zip_traversal_links_duplicates_and_unsafe_directories(self):
        archive = self.folder / "bad.zip"
        link = ZipInfo("symlink.png")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(archive, "w") as z, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            z.writestr(link, b"red.png")
            for name in ("../red.png", "/red.png", r"dir\red.png", "dup.png", "dup.png"):
                z.write(self.red, name)
        for member in ("symlink.png", "../red.png", "/red.png", r"dir\red.png", "dup.png", "missing.png"):
            with self.subTest(member=member), self.assertRaises(PackError):
                import_png(f"{archive}!{member}")
        alias = self.folder / "alias"
        alias.symlink_to(self.folder, target_is_directory=True)
        with self.assertRaises(PackError):
            import_png(alias / self.red.name)
        with self.assertRaises(PackError):
            produce(self.order, runs=alias / "runs", import_only=True)
        with self.assertRaises(PackError):
            run(self.args("--order", alias / "order.json"), self.client, self.runs)
        self.assertFalse(self.runs.exists())

    def test_multiple_master_groups_lock_first_approved_image_and_detect_tampering(self):
        slots = [dict(self.slot, id=f"{group}_{pose}", group=group, kind="character", state=pose)
                 for pose in ("idle", "jump") for group in ("cat", "dog")]
        order = dict(self.order, slots=slots)
        imports = [("cat_idle", self.red), ("cat_idle", self.ink), ("dog_idle", self.ink)]
        references, events = [], []

        def respond(req):
            body = json.loads(req.content)
            references.append(base64.b64decode(body["reference_b64"]))
            return httpx.Response(200, content=self.red.read_bytes(), headers={"X-Model-Id": "test"})

        with patch.dict(os.environ, {"COLAB_WEBHOOK_URL": "https://worker.test/generate",
                                     "COLAB_WEBHOOK_TOKEN": "test-worker"}), \
                httpx.Client(transport=httpx.MockTransport(respond)) as channel:
            directory = produce(order, imports=imports, runs=self.runs, provider="colab", budget=2,
                                client=channel, progress=lambda *args: events.append(args))
        self.assertEqual(references, [self.red.read_bytes(), self.ink.read_bytes()])
        self.assertEqual(events[-1], (directory.name, "dog_jump", 1, 1, 1))
        meta = json.loads((directory / "run-meta.json").read_text())
        self.assertEqual(meta["planned_images"], 2)
        lock = meta["master_references"]["cat_idle"]
        self.assertEqual(lock["index"], 1)
        layout = layout_for(compile_order(order))
        target = directory / lock["raw_path"]
        target.write_bytes(self.ink.read_bytes())
        with self.assertRaises(PackError):
            master_path(directory, meta, layout, "cat_jump")
        lock["raw_path"] = "../red.png"
        with self.assertRaises(PackError):
            master_path(directory, meta, layout, "cat_jump")

    def test_cost_and_reference_checks_precede_generation(self):
        slots = [dict(self.slot, kind="character", group="cat", id="cat_" + pose, state=pose)
                 for pose in ("idle", "jump")]
        order = dict(self.order, slots=slots, candidates=2)
        for options in (dict(budget=3), dict(provider="hf"), dict(budget=True),
                        dict(imports=[("cat_idle", self.red)], budget=1),
                        dict(imports=[("unknown", self.red)])):
            with self.subTest(options=options), self.assertRaises(PackError):
                produce(order, client=self.client, runs=self.runs, **options)
            self.assertFalse(self.runs.exists())
        with self.assertRaises(PackError):
            produce(self.order, client=self.client, runs=self.runs, reuse_library=True)
        self.assertFalse(self.runs.exists())

    def library(self):
        record = {"asset_id": 7, "similarity": .95, "palette_id": StylePack.parse(self.style).palette_id,
                  "kind": "icon", "perspective": "top_down", "grid_preset": "retro",
                  "logical_w": 8, "logical_h": 8, "sha256": hashlib.sha256(self.red.read_bytes()).hexdigest()}
        self.enterContext(patch("studio.asset_lib.is_configured", return_value=True))
        search = self.enterContext(patch("studio.asset_lib.search", return_value=[record]))
        read = self.enterContext(patch("studio.asset_lib.read_asset", return_value=(record, self.red.read_bytes())))
        return record, search, read

    def test_inventory_hit_filters_size_and_similarity_without_generation(self):
        record, search, read = self.library()
        search.return_value = [dict(record, asset_id=1, similarity=.5),
                               dict(record, asset_id=2, logical_w=7), record]
        directory = produce(self.order, runs=self.runs, client=self.client, reuse_library=True,
                            reuse_threshold=.95, budget=0)
        query, = search.call_args.args
        self.assertIn("火苗", query)
        for field in ("kind", "perspective", "grid_preset"):
            self.assertEqual(search.call_args.kwargs[field], record[field])
        self.assertEqual(search.call_args.kwargs["palette"], record["palette_id"])
        read.assert_called_once_with(7)
        meta = json.loads((directory / "run-meta.json").read_text())
        self.assertEqual(meta["planned_images"], 0)
        item, = meta["candidates"]
        self.assertEqual((item["source_type"], item["asset_id"]), ("library", 7))
        self.assertTrue(item["qa"]["passed"])
        self.assertEqual(item["pixel_sha256"], record["sha256"])

    def test_inventory_miss_and_cross_style_or_corrupt_hit_fail_closed(self):
        from studio.asset_lib import LibraryError

        record, search, read = self.library()
        with self.assertRaises(PackError):
            produce(self.order, runs=self.runs, client=self.client, reuse_only=True, reuse_threshold=.99)
        read.assert_not_called()
        for overrides, error in (({"palette_id": "pico8"}, PackError), ({"kind": "prop"}, PackError),
                                 ({"logical_h": 3}, PackError), ({"sha256": "a"*64}, LibraryError)):
            read.return_value = (dict(record, **overrides), self.red.read_bytes())
            with self.subTest(overrides=overrides), self.assertRaises(error):
                produce(self.order, runs=self.runs, client=self.client, reuse_library=True)
        # An authentic hash alone cannot certify malformed pixels.
        stream = io.BytesIO()
        Image.new("RGBA", (8, 8), (240, 0, 0, 127)).save(stream, format="PNG")
        data = stream.getvalue()
        read.return_value = (dict(record, sha256=hashlib.sha256(data).hexdigest()), data)
        with self.assertRaises(PackError):
            produce(self.order, runs=self.runs, client=self.client, reuse_library=True)
        for run_dir in self.runs.iterdir():
            self.assertEqual(json.loads((run_dir / "run-meta.json").read_text())["status"], "failed")
            self.assertFalse((run_dir / "composite_preview8x.png").exists())


    def test_reuse_preflights_embedding_budget_and_keeps_character_groups_together(self):
        record, search, read = self.library()
        with self.assertRaises(PackError):
            produce(self.order, runs=self.runs, reuse_library=True, max_lookups=0)
        search.assert_not_called()
        order = dict(self.order, slots=[dict(self.slot, id="cat_"+pose, state=pose,
                                             kind="character", group="cat") for pose in ("idle", "jump")])
        search.side_effect = [[dict(record, kind="character", state=pose, pack_id=origin)]
                              for pose, origin in (("idle", "a"), ("jump", "b"))]
        with self.assertRaises(PackError):
            produce(order, runs=self.runs, reuse_only=True)
        self.assertEqual(search.call_count, 2)
        read.assert_not_called()
        self.assertFalse(self.runs.exists())
