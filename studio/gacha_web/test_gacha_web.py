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
SLOTS = ("background", "character_idle", "character_reaction", "prop_1", "prop_2")
ENV = {"VOLCENGINE_API_KEY": "offline-test-key", "VOLCENGINE_IMAGE_MODEL": "offline-image-model"}


def image_response(name):
    encoded = base64.b64encode((EXAMPLES / name).read_bytes()).decode("ascii")
    return httpx.Response(200, json={"data": [{"b64_json": encoded}]})


def build_run(root):
    """Only HTTP is mocked. Use real planning, normalization, QA and compositing."""
    images = iter(["lighthouse.jpg"] * 2 + ["robot.png", "fox.png"] * 4)

    def provider(request):
        if request.url.path.endswith("/chat/completions"):
            parts = {"style": "warm light", "background": "harbor", "appearance": "blue robot",
                     "idle": "stands", "reaction": "jumps", "props": ["bell", "flag"]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(parts)}}]})
        return image_response(next(images))

    args = SimpleNamespace(prompt="港口机器人", provider="volc", palette="endesga32",
                           perspective="side_view", seed=42, candidates=2)
    with patch.dict(os.environ, ENV), httpx.Client(transport=httpx.MockTransport(provider)) as client:
        with redirect_stdout(io.StringIO()):
            return run(args, client, root)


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

    async def test_reroll_only_appends_to_reaction_using_chosen_idle(self):
        prompt = "blue robot jumps with both arms raised"
        response = await self.client.post(f"{self.url}/slots/character_reaction/reroll",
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
        self.assertEqual((new["slot"], new["index"]), ("character_reaction", 3))
        self.assertEqual(new["reference_path"], "raw/character_idle_02.png")
        self.assertTrue(new["qa"]["passed"])
        self.assertEqual(json.loads((self.folder / new["qa_path"]).read_bytes()), new["qa"])
        self.assertEqual((self.folder / new["raw_path"]).read_bytes(), (EXAMPLES / "robot.png").read_bytes())
        self.assertEqual(response.json()["pixel_path"], new["pixel_path"])

    async def test_reroll_failure_keeps_original_metadata_and_assets(self):
        before = self.meta_path.read_bytes()
        for reply in (httpx.Response(403, text=ENV["VOLCENGINE_API_KEY"]),
                      httpx.Response(200, json={"data": [{"b64_json": "bm90LWltYWdl"}]})):
            self.reply = reply
            failure = await self.client.post(f"{self.url}/slots/prop_1/reroll", json={"prompt": "bell"})
            self.assertGreaterEqual(failure.status_code, 400)
            self.assertNotIn(ENV["VOLCENGINE_API_KEY"], failure.text)
            self.assertEqual(self.meta_path.read_bytes(), before)
            for folder in ("raw", "candidates"):
                self.assertEqual(sorted(p.name for p in (self.folder / folder).iterdir()),
                                 sorted(p.name for p in (self.original / folder).iterdir()))
        self.assertEqual(len(self.calls), 2)

    async def test_reroll_rolls_back_when_metadata_cannot_be_published(self):
        replace = Path.replace

        def deny_metadata_commit(source, target):
            if Path(target) == self.meta_path:
                raise PermissionError("read-only metadata")
            return replace(source, target)

        with patch.object(Path, "replace", deny_metadata_commit):
            response = await self.client.post(f"{self.url}/slots/prop_2/reroll", json={"prompt": "flag"})
        self.assertEqual(len(self.calls), 1)
        self.assertGreaterEqual(response.status_code, 400)
        self.assertEqual(self.meta_path.read_bytes(), (self.original / "run-meta.json").read_bytes())
        self.assertFalse(list(self.folder.rglob("prop_2_03.*")))

    async def test_export_zip_matches_selection_on_disk_and_in_manifest(self):
        selected = {slot: i % 2 + 1 for i, slot in enumerate(SLOTS)}
        position = {"x": 38, "y": 66}
        response = await self.client.post(f"{self.url}/export", json={
            "selected": selected, "positions": {"character_idle": position}})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["content-disposition"])
        exported, = (self.folder / "export").glob("*.zip")
        self.assertEqual(exported.read_bytes(), response.content)
        with ZipFile(io.BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertTrue(manifest["pack_id"])
            for field in ("prompt", "palette", "palette_colors", "style", "perspective"):
                self.assertEqual(manifest[field], self.spec[field])
            self.assertEqual(json.loads(archive.read("palette.json")), self.spec["palette_colors"])
            self.assertEqual(set(manifest["slots"]), set(SLOTS))
            self.assertEqual(manifest["slots"]["character_idle"]["position"], position)
            for slot, index in selected.items():
                asset = manifest["slots"][slot]
                source = next(e for e in self.meta["candidates"] if e["slot"] == slot and e["index"] == index)
                self.assertEqual(asset["path"], f"assets/{slot}.pixel.png")
                self.assertEqual(archive.read(asset["path"]), (self.folder / source["pixel_path"]).read_bytes())
                for field in ("logical_size", "anchor"):
                    self.assertEqual(asset[field], source["qa"][field])
                for field in ("index", "provider", "model", "prompt", "seed"):
                    self.assertEqual(asset["source"][field], source[field])
        self.assertFalse(self.calls)

    async def test_invalid_slot_and_incomplete_export_have_no_side_effects(self):
        response = await self.client.post(f"{self.url}/slots/unknown/reroll", json={"prompt": "test"})
        self.assertGreaterEqual(response.status_code, 400)
        for selected in ({"prop_1": 1}, dict(dict.fromkeys(SLOTS, 1), prop_1=999)):
            response = await self.client.post(f"{self.url}/export", json={"selected": selected})
            self.assertGreaterEqual(response.status_code, 400)
        self.assertFalse(list((self.folder / "export").glob("*.zip")))
        self.assertFalse(self.calls)

    async def test_cross_origin_and_form_posts_cannot_trigger_generation(self):
        path = f"{self.url}/slots/prop_1/reroll"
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


if __name__ == "__main__":
    unittest.main()
