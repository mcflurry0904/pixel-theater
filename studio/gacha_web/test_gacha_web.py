"""Exercise the web API against a real Phase 2 file layout, without network access."""

import base64
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import httpx

from studio.pack_gen.pipeline import STUDIO, run

from .app import create_app

EXAMPLES = STUDIO / "pixel_core" / "examples"
SLOTS = ("background_harbor", "character_robot_idle", "character_robot_reaction", "prop_bell", "prop_flag")
BACKGROUND, IDLE, REACTION, BELL, FLAG = SLOTS
LABELS = ("海港", "机器人待机", "机器人起跳", "铜铃", "信号旗")
DRAW_ORDER = [BACKGROUND, BELL, IDLE, REACTION, FLAG]
LEGACY = ("background", "character_idle", "character_reaction", "prop_1", "prop_2")
LEGACY_LABELS = ("背景", "角色 · 待机", "角色 · 反应", "道具 01", "道具 02")
ENV = {"VOLCENGINE_API_KEY": "offline-test-key", "VOLCENGINE_IMAGE_MODEL": "offline-image-model"}


def image_response(name):
    encoded = base64.b64encode((EXAMPLES / name).read_bytes()).decode("ascii")
    return httpx.Response(200, json={"data": [{"b64_json": encoded}]})


def build_run(root):
    """Only HTTP is mocked. Use real planning, normalization, QA and compositing."""
    images = iter(["lighthouse.jpg"] * 2 + ["robot.png", "fox.png"] * 4)
    subjects = [
        {"id": name, "label": label, "description": description}
        for name, label, description in zip(SLOTS, LABELS, ("harbor", "stands", "jumps", "bell", "flag"))
    ]

    def provider(request):
        if request.url.path.endswith("/chat/completions"):
            parts = {"style": "warm light", "appearance": "blue robot", "background": subjects[0],
                     "idle": subjects[1], "reaction": subjects[2], "props": subjects[3:]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(parts)}}]})
        return image_response(next(images))

    args = SimpleNamespace(prompt="港口机器人", provider="volc", palette="endesga32",
                           perspective="side_view", seed=42, candidates=2)
    with patch.dict(os.environ, ENV), httpx.Client(transport=httpx.MockTransport(provider)) as client:
        with redirect_stdout(io.StringIO()):
            return run(args, client, root)


def make_legacy(folder):
    """Convert the private test copy to the original five-slot file layout."""
    aliases = dict(zip(SLOTS, LEGACY))
    spec_path = folder / "pack-spec.json"
    spec = json.loads(spec_path.read_bytes())
    spec.pop("layout", None)
    spec.pop("grid_preset")
    for slot in spec["slots"]:
        slot["id"] = aliases[slot["id"]]
        slot.pop("label")
        slot.pop("state", None)
    spec_path.write_text(json.dumps(spec))
    meta_path = folder / "run-meta.json"
    text = meta_path.read_text()
    for current, old in aliases.items():
        text = text.replace(current, old)
        for directory in ("raw", "candidates"):
            for path in (folder / directory).glob(f"{current}_*"):
                path.rename(path.with_name(path.name.replace(current, old, 1)))
    meta_path.write_text(text)


class GachaWebTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = build_run(Path(cls.enterClassContext(tempfile.TemporaryDirectory())))

    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, ENV))
        self.runs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = shutil.copytree(self.original, self.runs / self.original.name)
        self.url = f"/api/runs/{self.folder.name}"
        self.meta_path = self.folder / "run-meta.json"
        self.meta = json.loads(self.meta_path.read_bytes())
        self.spec = json.loads((self.folder / "pack-spec.json").read_bytes())
        self.calls = []
        self.reply = image_response("robot.png")

        def provider(request):
            self.calls.append(request)
            return self.reply

        app = create_app(runs=self.runs, transport=httpx.MockTransport(provider))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.ASGITransport(app=app)))

    async def test_list_detail_and_pixel_use_current_qa_files(self):
        (self.runs / "unfinished").mkdir()
        listing = await self.client.get("/api/runs")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual([(item["run_id"], item["prompt"]) for item in listing.json()],
                         [(self.folder.name, self.spec["prompt"])])
        first = self.meta["candidates"][0]
        changed = dict(first["qa"], passed=False, mixels_warning=True)
        (self.folder / first["qa_path"]).write_text(json.dumps(changed))
        detail = (await self.client.get(self.url)).json()
        self.assertEqual(detail["spec"]["prompt"], self.spec["prompt"])
        entries = detail["meta"]["candidates"]
        self.assertEqual(len(entries), 10)
        card = next(e for e in entries if e["pixel_path"] == first["pixel_path"])
        self.assertEqual(card["qa"], changed)
        response = await self.client.get(card["image_url"])
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, (self.folder / first["pixel_path"]).read_bytes())
        self.assertFalse(self.calls)

    async def test_semantic_layout_and_crisp_defaults(self):
        # Explicit states and kinds must still work when the background is last.
        by_id = {s["id"]: s for s in self.spec["slots"]}
        self.spec["slots"] = [by_id[k] for k in (REACTION, BELL, IDLE, FLAG, BACKGROUND)]
        (self.folder / "pack-spec.json").write_text(json.dumps(self.spec))
        detail = (await self.client.get(self.url)).json()
        spec = detail["spec"]
        self.assertEqual(spec["grid_preset"], "crisp")
        self.assertEqual({s["id"]: s["label"] for s in spec["slots"]}, dict(zip(SLOTS, LABELS)))
        self.assertEqual({c["slot"] for c in detail["meta"]["candidates"]}, set(SLOTS))
        layout = spec["layout"]
        self.assertEqual([layout[k] for k in ("background", "idle", "reaction")], list(SLOTS[:3]))
        self.assertEqual(layout["draw_order"], DRAW_ORDER)
        self.assertEqual(layout["positions"], {
            BELL: {"x": 24, "y": 119}, IDLE: {"x": 84, "y": 119},
            REACTION: {"x": 156, "y": 119}, FLAG: {"x": 216, "y": 119},
        })

    async def test_legacy_run_lists_rerolls_and_exports_without_migrating_files(self):
        make_legacy(self.folder)
        spec_path = self.folder / "pack-spec.json"
        before = spec_path.read_bytes()
        listing = (await self.client.get("/api/runs")).json()
        self.assertEqual([item["run_id"] for item in listing], [self.folder.name])
        detail = (await self.client.get(self.url)).json()
        expected = dict(zip(LEGACY, LEGACY_LABELS))
        self.assertEqual({s["id"]: s["label"] for s in detail["spec"]["slots"]}, expected)
        self.assertEqual(len(detail["meta"]["candidates"]), 10)
        self.assertEqual(detail["spec"]["layout"]["idle"], "character_idle")
        roll = await self.client.post(f"{self.url}/slots/character_reaction/reroll", json={"idle_index": 2})
        self.assertEqual(roll.status_code, 200, roll.text)
        self.assertEqual(roll.json()["reference_path"], "raw/character_idle_02.png")
        selected = dict.fromkeys(LEGACY, 1)
        selected["character_reaction"] = 3
        response = await self.client.post(f"{self.url}/export", json={"selected": selected})
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual({k: v["label"] for k, v in manifest["slots"].items()}, expected)
            self.assertEqual(manifest["draw_order"],
                             ["background", "prop_1", "character_idle", "character_reaction", "prop_2"])
            self.assertEqual(archive.read("assets/character_reaction.pixel.png"),
                             (self.folder / roll.json()["pixel_path"]).read_bytes())
        self.assertEqual(spec_path.read_bytes(), before)

    async def test_both_historical_grids_keep_their_original_spacing(self):
        make_legacy(self.folder)
        spec_path = self.folder / "pack-spec.json"
        spec = json.loads(spec_path.read_bytes())
        for char, prop, expected_x in ((32, 16, [32, 64, 96, 128]), (48, 12, [16, 56, 104, 144])):
            with self.subTest(character=char):
                sizes = {"background": [160, 90], "character": [char, char], "prop": [prop, prop]}
                spec["logical_sizes"] = sizes
                for slot in spec["slots"]:
                    slot["logical_size"] = sizes[slot["kind"]]
                spec_path.write_text(json.dumps(spec))
                layout = (await self.client.get(self.url)).json()["spec"]["layout"]
                self.assertEqual([layout["positions"][k] for k in layout["draw_order"][1:]],
                                 [{"x": x, "y": 79} for x in expected_x])

    async def test_prop_reroll_uses_spec_id_without_character_reference(self):
        response = await self.client.post(f"{self.url}/slots/{BELL}/reroll", json={"idle_index": 2})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("image", json.loads(self.calls[0].content))
        card = response.json()
        self.assertEqual(card["pixel_path"], "candidates/prop_bell_03.pixel.png")
        self.assertEqual((await self.client.get(card["image_url"])).content,
                         (self.folder / card["pixel_path"]).read_bytes())
        after = json.loads(self.meta_path.read_bytes())
        self.assertEqual(after["selected"], self.meta["selected"])
        self.assertEqual(after["candidates"][:-1], self.meta["candidates"])

    async def test_resize_historical_character_preserves_grid_selection_and_master(self):
        spec_path = self.folder / "pack-spec.json"
        for slot in self.spec["slots"]:
            if slot["kind"] == "character":
                slot["logical_size"] = [64, 64]
        self.spec["logical_sizes"]["character"] = [64, 64]
        spec_path.write_text(json.dumps(self.spec))
        old_spec = spec_path.read_bytes()
        endpoint = f"{self.url}/slots/{IDLE}/resize"
        response = await self.client.post(endpoint, json=dict(index=1, width=40, height=40))
        self.assertEqual(response.status_code, 200, response.text)
        entry = response.json()
        self.assertTrue(entry["qa"]["passed"])
        self.assertTrue(entry["qa"]["require_cutout"])
        self.assertTrue(entry["shadow_rows"])
        self.assertLessEqual(entry["qa"]["logical_size"]["height"], 40)
        after = json.loads(self.meta_path.read_bytes())
        self.assertEqual(after["candidates"][:-1], self.meta["candidates"])
        self.assertEqual(after["selected"], self.meta["selected"])
        self.assertEqual(after.get("master_references"), self.meta.get("master_references"))
        self.assertEqual(spec_path.read_bytes(), old_spec)
        detail = (await self.client.get(self.url)).json()
        self.assertEqual(detail["spec"]["slots"][1]["logical_size"], [64, 64])
        self.assertEqual(detail["meta"]["candidates"][-1], entry)
        self.assertFalse(self.calls)

    async def test_resize_old_jpeg_background_updates_export_grid_and_position_space(self):
        make_legacy(self.folder)
        spec_path = self.folder / "pack-spec.json"
        legacy = json.loads(spec_path.read_bytes())
        legacy.pop("order_version", None)
        spec_path.write_text(json.dumps(legacy))
        before = spec_path.read_bytes()
        meta = json.loads(self.meta_path.read_bytes())
        raw = meta["candidates"][0]
        self.assertTrue(raw["raw_path"].endswith(".jpg"))
        raw.pop("source_sha256")
        self.meta_path.write_text(json.dumps(meta))
        response = await self.client.post(f"{self.url}/slots/background/resize",
                                          json=dict(index=1, width=120, height=68))
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["raw_path"], raw["raw_path"])
        self.assertTrue(result["qa"]["passed"])
        choices = dict.fromkeys(LEGACY, 1)
        choices["background"] = result["index"]
        position = {"x": 31, "y": 42}
        for route, name in (("export", "manifest.json"), ("atlas", "atlas.json")):
            r = await self.client.post(f"{self.url}/{route}", json={
                "selected": choices, "positions": {"character_idle": position}})
            self.assertEqual(r.status_code, 200)
            with ZipFile(io.BytesIO(r.content)) as z:
                doc = json.loads(z.read(name))
                self.assertEqual(doc["canvas_size"], dict(width=120, height=68))
                slots = doc.get("slots") or {item["name"]: item for item in doc["frames"]}
                self.assertEqual(slots["background"]["source"]["source_type"], "resized")
                self.assertEqual(slots["background"]["source"]["target_size"], [120, 68])
                self.assertEqual(slots["background"]["source"]["parent_index"], 1)
                self.assertEqual(slots["character_idle"]["position"], position)
                self.assertEqual(slots["prop_1"]["position"], {"x": 12, "y": 60})
        from studio import asset_lib
        path = next(p for p in (self.folder/"export").glob("*.zip") if not p.name.endswith(".atlas.zip"))
        manifest, records = asset_lib.read_pack(path)
        self.assertEqual(manifest["grid_preset"], "crisp")
        self.assertEqual(len(records), 5)
        self.assertEqual(spec_path.read_bytes(), before)
        self.assertFalse(self.calls)

    async def test_unsafe_or_duplicate_spec_ids_rejected_before_generation(self):
        flag = next(slot for slot in self.spec["slots"] if slot["id"] == FLAG)
        for bad_id in ("../outside", "", BELL):
            with self.subTest(bad_id=bad_id):
                flag["id"] = bad_id
                (self.folder / "pack-spec.json").write_text(json.dumps(self.spec))
                self.assertGreaterEqual((await self.client.get(self.url)).status_code, 400)
                response = await self.client.post(f"{self.url}/slots/{BELL}/reroll", json={})
                self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(self.calls)
        self.assertEqual(self.meta_path.read_bytes(), (self.original / "run-meta.json").read_bytes())

    async def test_reroll_only_appends_to_reaction_using_chosen_idle(self):
        prompt = "blue robot jumps with both arms raised"
        response = await self.client.post(f"{self.url}/slots/{REACTION}/reroll",
                                          json={"prompt": prompt, "idle_index": 2})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].url.path, "/api/v3/images/generations")
        body = json.loads(self.calls[0].content)
        self.assertIn(prompt, body["prompt"])
        self.assertEqual(base64.b64decode(body["image"].split(",")[1]), (EXAMPLES / "fox.png").read_bytes())
        after = json.loads(self.meta_path.read_bytes())
        self.assertEqual(after["selected"], self.meta["selected"])
        self.assertEqual(after["candidates"][:-1], self.meta["candidates"])
        for folder in ("raw", "candidates"):
            for path in (self.original / folder).iterdir():
                self.assertEqual(path.read_bytes(), (self.folder / folder / path.name).read_bytes())
        new = after["candidates"][-1]
        self.assertEqual((new["slot"], new["index"]), (REACTION, 3))
        self.assertEqual(new["reference_path"], f"raw/{IDLE}_02.png")
        self.assertEqual(new["pixel_path"], f"candidates/{REACTION}_03.pixel.png")
        self.assertTrue(new["qa"]["passed"])
        self.assertEqual(json.loads((self.folder / new["qa_path"]).read_bytes()), new["qa"])
        self.assertEqual((self.folder / new["raw_path"]).read_bytes(), (EXAMPLES / "robot.png").read_bytes())
        self.assertEqual(response.json()["pixel_path"], new["pixel_path"])

    async def test_reroll_failure_keeps_original_metadata_and_assets(self):
        before = self.meta_path.read_bytes()
        for reply in (httpx.Response(403, text=ENV["VOLCENGINE_API_KEY"]),
                      httpx.Response(200, json={"data": [{"b64_json": "bm90LWltYWdl"}]})):
            self.reply = reply
            failure = await self.client.post(f"{self.url}/slots/{BELL}/reroll", json={"prompt": "bell"})
            self.assertGreaterEqual(failure.status_code, 400)
            self.assertNotIn(ENV["VOLCENGINE_API_KEY"], failure.text)
            self.assertEqual(self.meta_path.read_bytes(), before)
            for folder in ("raw", "candidates"):
                self.assertEqual(sorted(p.name for p in (self.folder / folder).iterdir()),
                                 sorted(p.name for p in (self.original / folder).iterdir()))
        self.assertEqual(len(self.calls), 2)

    async def test_reroll_and_resize_roll_back_when_metadata_cannot_be_published(self):
        replace = Path.replace

        def deny_metadata_commit(source, target):
            if Path(target) == self.meta_path:
                raise PermissionError("read-only metadata")
            return replace(source, target)

        for action, payload in (("reroll", {"prompt": "flag"}), ("resize", dict(index=1, width=16, height=16))):
            with self.subTest(action=action), patch.object(Path, "replace", deny_metadata_commit):
                response = await self.client.post(f"{self.url}/slots/{FLAG}/{action}", json=payload)
                self.assertGreaterEqual(response.status_code, 400)
                self.assertEqual(self.meta_path.read_bytes(), (self.original / "run-meta.json").read_bytes())
                self.assertFalse(list(self.folder.rglob(f"{FLAG}_03.*")))
                self.assertTrue((self.folder / "raw" / f"{FLAG}_01.png").is_file())
        self.assertEqual(len(self.calls), 1)

    async def test_export_zip_matches_selection_on_disk_and_in_manifest(self):
        selected = {slot: i % 2 + 1 for i, slot in enumerate(SLOTS)}
        position = {"x": 38, "y": 66}
        response = await self.client.post(f"{self.url}/export", json={
            "selected": selected, "positions": {IDLE: position}})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        exported, = (self.folder / "export").glob("*.zip")
        self.assertEqual(exported.read_bytes(), response.content)
        with ZipFile(io.BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertTrue(manifest["pack_id"])
            for field in ("prompt", "palette", "palette_colors", "style", "perspective", "grid_preset"):
                self.assertEqual(manifest[field], self.spec[field])
            self.assertEqual(json.loads(archive.read("palette.json")), self.spec["palette_colors"])
            self.assertEqual(set(manifest["slots"]), set(SLOTS))
            self.assertEqual(manifest["draw_order"], DRAW_ORDER)
            self.assertEqual(manifest["slots"][IDLE]["position"], position)
            self.assertEqual(manifest["slots"][REACTION]["position"], {"x": 156, "y": 119})
            slots = {s["id"]: s for s in self.spec["slots"]}
            for slot, index in selected.items():
                asset = manifest["slots"][slot]
                for field in ("kind", "label", "description"):
                    self.assertEqual(asset[field], slots[slot][field])
                source = next(e for e in self.meta["candidates"] if e["slot"] == slot and e["index"] == index)
                self.assertEqual(asset["path"], f"assets/{slot}.pixel.png")
                self.assertEqual(archive.read(asset["path"]), (self.folder / source["pixel_path"]).read_bytes())
                for field in ("logical_size", "anchor"):
                    self.assertEqual(asset[field], source["qa"][field])
                for field in ("index", "provider", "model", "prompt", "seed"):
                    self.assertEqual(asset["source"][field], source[field])
        self.assertFalse(self.calls)

    async def test_unconfigured_library_is_optional_and_commit_skips_export(self):
        from studio import asset_lib
        self.enterContext(patch.object(asset_lib, "is_configured", return_value=False))
        commit = self.enterContext(patch.object(asset_lib, "commit"))
        search = self.enterContext(patch.object(asset_lib, "search"))
        self.assertEqual((await self.client.get("/api/library/status")).json(), {"configured": False})
        body = {"selected": dict.fromkeys(SLOTS, 1)}
        self.assertEqual((await self.client.post(f"{self.url}/commit", json=body)).status_code, 503)
        self.assertFalse((self.folder / "export").exists())
        params = dict(query="铜铃", palette="endesga32", perspective="side_view", grid_preset="crisp")
        self.assertEqual((await self.client.get("/api/library/search", params=params)).status_code, 503)
        self.assertEqual((await self.client.post(f"{self.url}/export", json=body)).status_code, 200)
        commit.assert_not_called()
        search.assert_not_called()

    async def test_library_commit_receives_current_export_and_preserves_it_on_failure(self):
        from studio import asset_lib
        self.enterContext(patch.object(asset_lib, "is_configured", return_value=True))
        commit = self.enterContext(patch.object(asset_lib, "commit", return_value={"pack_id": "test"}))
        self.assertEqual((await self.client.get("/api/library/status")).json(), {"configured": True})
        body = {"selected": {**dict.fromkeys(SLOTS, 1), BELL: 2}, "positions": {BELL: {"x": 42, "y": 75}}}
        url = f"{self.url}/commit"
        denied = await self.client.post(url, json=body, headers={"Origin": "https://example.org"})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual((await self.client.post(url, json={"selected": {}})).status_code, 400)
        commit.assert_not_called()
        response = await self.client.post(url, json=body)
        self.assertEqual(response.json(), {"pack_id": "test"})
        exported, = (self.folder / "export").glob("*.zip")
        commit.assert_called_once_with(exported)
        with ZipFile(exported) as archive:
            slot = json.loads(archive.read("manifest.json"))["slots"][BELL]
            self.assertEqual(slot["source"]["index"], 2)
            self.assertEqual(slot["description"], "bell")
            self.assertEqual(slot["position"], body["positions"][BELL])
        commit.side_effect = RuntimeError("private storage credentials")
        failed = await self.client.post(url, json=body)
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("private storage credentials", failed.text)
        self.assertTrue(commit.call_args.args[0].is_file())
        self.assertEqual(self.meta_path.read_bytes(), (self.original / "run-meta.json").read_bytes())

    async def test_library_search_forwards_filters_and_bounds_top_k(self):
        from studio import asset_lib
        self.enterContext(patch.object(asset_lib, "is_configured", return_value=True))
        results = [{"slot_id": BELL}]
        search = self.enterContext(patch.object(asset_lib, "search", return_value=results))
        url = "/api/library/search"
        filters = dict(palette="endesga32", perspective="side_view", grid_preset="crisp")
        params = dict(query="铜铃", **filters)
        for invalid in (filters, dict(params, top_k=0), dict(params, top_k=101)):
            self.assertEqual((await self.client.get(url, params=invalid)).status_code, 422)
        denied = await self.client.get(url, params=params, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(denied.status_code, 403)
        search.assert_not_called()
        self.assertEqual((await self.client.get(url, params=params)).json(), results)
        search.assert_called_once_with("铜铃", **filters, kind=None, top_k=5)
        response = await self.client.get(url, params=dict(params, kind="prop", top_k=2))
        self.assertEqual(response.json(), results)
        search.assert_called_with("铜铃", **filters, kind="prop", top_k=2)

    async def test_invalid_slot_and_incomplete_export_have_no_side_effects(self):
        response = await self.client.post(f"{self.url}/slots/unknown/reroll", json={"prompt": "test"})
        self.assertGreaterEqual(response.status_code, 400)
        for selected in ({BELL: 1}, {**dict.fromkeys(SLOTS, 1), BELL: 999}, dict.fromkeys(LEGACY, 1)):
            response = await self.client.post(f"{self.url}/export", json={"selected": selected})
            self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(list((self.folder / "export").glob("*.zip")))
        self.assertFalse(self.calls)

    async def test_cross_origin_and_form_posts_cannot_trigger_generation(self):
        path = f"{self.url}/slots/{BELL}/reroll"
        payload = {"prompt": "bell"}
        external = await self.client.post(path, json=payload, headers={"Origin": "https://example.org"})
        form = await self.client.post(path, data=payload)
        self.assertEqual(external.status_code, 403)
        self.assertEqual(form.status_code, 415)
        self.assertFalse(self.calls)

    async def test_export_rejects_out_of_run_symlink(self):
        entry = self.meta["candidates"][0]
        path = self.folder / entry["pixel_path"]
        path.unlink()
        path.symlink_to(self.original / entry["pixel_path"])
        response = await self.client.post(f"{self.url}/export", json={"selected": dict.fromkeys(SLOTS, 1)})
        self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(list((self.folder / "export").glob("*.zip")))


def load_tests(loader, tests, pattern):
    if pattern is None:
        from . import test_export_v2, test_workshop
        for module in (test_export_v2, test_workshop):
            tests.addTests(loader.loadTestsFromModule(module))
    return tests


if __name__ == "__main__":
    unittest.main()
