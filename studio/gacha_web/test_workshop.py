"""Real filesystem, local ASGI routes and isolated upstream transports."""

import asyncio
import base64
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from PIL import Image

from studio.pixel_core.core import verify_files
from studio.style_pack import StylePack
from .app import create_app


def encoded(png):
    return base64.b64encode(png).decode("ascii")


def sprite(size=(8, 8), color="#101010"):
    out = io.BytesIO()
    Image.new("RGBA", size, color).save(out, format="PNG")
    return out.getvalue()


class WorkshopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.runs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.calls = []
        self.image = sprite()
        self.slot = dict(id="icon_key", kind="icon", label="钥匙", logical_size=[8, 8], remove_bg=False)
        self.style = {"palette": ["#101010", "#e04050"]}
        self.order = {"style_pack": self.style, "slots": [self.slot], "candidates": 1}
        self.reply = httpx.Response(200, json={"data": [{"b64_json": encoded(self.image)}]})

        def handle(request):
            self.calls.append(json.loads(request.content))
            return self.reply

        app = create_app(self.runs, transport=httpx.MockTransport(handle))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.ASGITransport(app=app)))

    async def job(self, *, expected="completed", **kwargs):
        response = await self.http.post("/api/orders", json={"order": self.order, **kwargs})
        self.assertEqual(response.status_code, 202, response.text)
        url = "/api/jobs/" + response.json()["job_id"]
        for _ in range(300):
            status = (await self.http.get(url)).json()
            if status["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(.01)
        self.assertEqual(status["status"], expected, status)
        if status["run_id"]:
            self.directory = self.runs / status["run_id"]
            self.url = "/api/runs/" + status["run_id"]
            self.endpoint = self.url + "/slots/icon_key"
        return status

    async def upload(self, png=None, slot="icon_key"):
        response = await self.http.post(f"{self.url}/slots/{slot}/import",
                                        json={"png": "data:image/png;base64," + encoded(png or self.image)})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_local_order_upload_edit_archive_and_no_network(self):
        styles = (await self.http.get("/api/styles")).json()
        self.assertEqual(styles["presets"]["crisp"]["icon"], [32, 32])
        self.assertEqual(len(styles["kinds"]), 8)
        status = await self.job(import_only=True)
        self.assertEqual(status["progress"][0]["total"], 0)
        first = await self.upload()
        pixel = self.directory / first["pixel_path"]
        before = pixel.read_bytes()
        self.assertEqual(first["source_type"], "imported")
        edited = sprite(color="#e04050")
        res = await self.http.post(self.endpoint+"/edit", json={"png": encoded(edited), "index": 1})
        self.assertEqual(res.status_code, 200, res.text)
        entry = res.json()
        self.assertEqual(entry["source_type"], "edited")
        self.assertEqual((entry["parent_index"], entry["index"]), (1, 2))
        self.assertEqual(entry["parent_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(pixel.read_bytes(), before)
        self.assertEqual(entry["qa"], json.loads((self.directory / entry["qa_path"]).read_text()))
        self.assertTrue(entry["qa"]["passed"])
        self.assertEqual((await self.http.get(entry["image_url"])).content, edited)
        for kind, name in (("export", "manifest.json"), ("atlas", "atlas.json")):
            r = await self.http.post(self.url+"/"+kind, json={"selected": {"icon_key": 2}})
            self.assertEqual(r.status_code, 200)
            with ZipFile(io.BytesIO(r.content)) as z:
                info = json.loads(z.read(name))
                self.assertIsNone(z.testzip())
                self.assertEqual(info["palette_id"], StylePack.parse(self.style).palette_id)
                if kind == "export":
                    self.assertEqual(info["slots"]["icon_key"]["source"]["parent_index"], 1)
                else:
                    self.assertEqual(info["frames"][0]["name"], "icon_key")
        self.assertFalse(self.calls)

    async def test_invalid_edits_are_atomic_and_cannot_requantize(self):
        await self.job(import_only=True)
        await self.upload()
        logfile = self.directory / "run-meta.json"
        before = logfile.read_bytes()
        for png in (sprite((9, 8)), sprite(color="#102030"), sprite(color="#101010aa"),
                    sprite(color="#10101000"), b"invalid image"):
            result = await self.http.post(self.endpoint+"/edit", json=dict(png=encoded(png), index=1))
            self.assertEqual(result.status_code, 400, result.text)
            self.assertEqual(logfile.read_bytes(), before)
        self.assertFalse(list(self.directory.rglob("icon_key_02.*")))

    async def test_resize_reuses_raw_not_downsampled_pixels_and_keeps_originals(self):
        await self.job(import_only=True)
        # The upper-left detail is absent from the 8x8 candidate, but must
        # come back when restoring the 16x16 source resolution.
        image = Image.new("RGBA", (16, 16), "#101010")
        image.putpixel((0, 0), (224, 64, 80, 255))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        first = await self.upload(buf.getvalue())
        with Image.open(self.directory / first["pixel_path"]) as pixel:
            self.assertEqual(pixel.getpixel((0, 0)), (16, 16, 16, 255))
        original = {p: p.read_bytes() for p in self.directory.rglob("*")
                    if p.is_file() and p.name != "run-meta.json"}
        endpoint = self.endpoint + "/resize"
        for index, width, height in ((1, 6, 5), (2, 16, 16)):
            response = await self.http.post(endpoint, json=dict(index=index, width=width, height=height))
            self.assertEqual(response.status_code, 200, response.text)
            item = response.json()
            self.assertEqual(item["source_type"], "resized")
            self.assertEqual((item["parent_index"], item["index"]), (index, index+1))
            self.assertEqual(item["target_size"], [width, height])
            self.assertEqual(item["raw_path"], first["raw_path"])
            self.assertEqual(item["source_sha256"], hashlib.sha256(buf.getvalue()).hexdigest())
            self.assertEqual(item["qa"]["logical_size"], dict(width=width, height=height))
            actual = verify_files(self.directory/item["pixel_path"], self.directory/item["preview_path"],
                                  [(16, 16, 16), (224, 64, 80)])
            self.assertTrue(actual["passed"])
            self.assertEqual(item["qa"], dict(actual, palette="palette.json"))
            self.assertEqual(item["qa"], json.loads((self.directory/item["qa_path"]).read_bytes()))
        with Image.open(self.directory / item["pixel_path"]) as restored:
            self.assertEqual(restored.tobytes(), image.tobytes())
        self.assertEqual(list((self.directory/"raw").iterdir()), [self.directory/first["raw_path"]])
        # A larger logical candidate must remain editable, even after reload.
        result = await self.http.post(self.endpoint+"/edit", json={"png": encoded(buf.getvalue()), "index": 3})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["target_size"], [16, 16])
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        self.assertFalse(self.calls)

    async def test_resize_rejects_invalid_inputs_and_unsafe_or_changed_raw_atomically(self):
        await self.job(import_only=True)
        first = await self.upload()
        path = self.directory / first["raw_path"]
        log = self.directory / "run-meta.json"
        before = log.read_bytes()
        endpoint = self.endpoint + "/resize"
        body = dict(index=1, width=12, height=14)
        for changes in ({"width": 0}, {"height": 513}, {"width": 3.5}, {"height": "10"},
                        {"index": True}, {"index": 0}, {"raw_path": "../another.png"}):
            with self.subTest(changes=changes):
                self.assertEqual((await self.http.post(endpoint, json=body | changes)).status_code, 422)
        self.assertEqual((await self.http.post(endpoint, json=dict(body, index=999))).status_code, 400)
        foreign = {"Origin": "https://example.org"}
        self.assertEqual((await self.http.post(endpoint, json=body, headers=foreign)).status_code, 403)
        moved = path.rename(self.runs / "outside.png")
        self.assertEqual((await self.http.post(endpoint, json=body)).status_code, 400)
        path.symlink_to(moved)
        self.assertEqual((await self.http.post(endpoint, json=body)).status_code, 400)
        path.unlink()
        path.write_bytes(sprite(color="#e04050"))
        changed = await self.http.post(endpoint, json=body)
        self.assertEqual(changed.status_code, 400)
        self.assertIn("SHA-256", changed.text)
        self.assertEqual(log.read_bytes(), before)
        self.assertFalse(list(self.directory.rglob("icon_key_02.*")))
        self.assertFalse(self.calls)

    async def test_resize_still_checks_cutout_after_trimming_and_blocks_bad_export(self):
        self.slot.update(remove_bg=True, trim=True)
        await self.job(import_only=True)
        image = Image.new("RGBA", (8, 8), "#ff00ff")
        image.paste("#101010", (1, 1, 7, 7))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        await self.upload(buf.getvalue())
        response = await self.http.post(self.endpoint+"/resize", json=dict(index=1, width=16, height=16))
        self.assertEqual(response.status_code, 200)
        item = response.json()
        self.assertEqual(item["qa"]["logical_size"], dict(width=12, height=12))
        self.assertTrue(item["qa"]["cutout_warning"])
        self.assertFalse(item["qa"]["passed"])
        result = await self.http.post(self.url+"/export", json={"selected": {"icon_key": 2}})
        self.assertEqual(result.status_code, 400)
        self.assertFalse(self.calls)

    async def test_native_cropped_import_and_two_independent_master_groups(self):
        self.order["slots"] = [dict(self.slot, id=person+"_"+state, kind="character",
                                    state=state, group=person, logical_size=[64,64])
                               for person in ("blue", "red") for state in ("idle", "jump")]
        await self.job(import_only=True)
        os.environ["VOLCENGINE_API_KEY"] = "test-token"
        target = self.url + "/slots/red_jump/reroll"
        self.assertEqual((await self.http.post(target, json={})).status_code, 400)
        self.assertFalse(self.calls)
        await self.upload(slot="blue_idle")
        red = sprite((15,43), "#e04050")
        original = await self.upload(red, "red_idle")
        self.assertEqual(original["qa"]["logical_size"], {"width": 15, "height": 43})
        await self.upload(slot="red_idle")
        result = await self.http.post(target, json={"idle_index": 2})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(self.calls[0]["image"].endswith(encoded(self.image)))
        self.assertEqual(result.json()["reference_sha256"], hashlib.sha256(self.image).hexdigest())
        no_override = await self.http.post(target, json={})
        self.assertEqual(no_override.status_code, 200, no_override.text)
        self.assertTrue(self.calls[1]["image"].endswith(encoded(red)))
        self.assertEqual(no_override.json()["reference_sha256"], hashlib.sha256(red).hexdigest())
        (self.directory/original["raw_path"]).write_bytes(self.image)
        self.assertEqual((await self.http.post(target, json={})).status_code, 400)
        self.assertEqual(len(self.calls), 2)

    async def test_tile_and_frame_progress(self):
        self.order["slots"] = [dict(self.slot, kind="tile", id="sand"),
                               dict(self.slot, kind="vfx", id="fire", frames=2)]
        os.environ["VOLCENGINE_API_KEY"] = "test-token"
        status = await self.job(budget=3)
        self.assertEqual([r["slot"] for r in status["progress"]], ["sand", "fire_001", "fire_002"])
        self.assertTrue(all(r["done"] == r["total"] == r["passed"] == 1 for r in status["progress"]))
        detail = (await self.http.get(self.url)).json()
        self.assertTrue(detail["meta"]["candidates"][0]["qa"]["tile"]["seamless"])
        self.assertIsNone(detail["spec"]["layout"]["background"])
        self.assertEqual(len(self.calls), 3)

    async def test_plan_is_text_only_and_can_be_edited(self):
        os.environ["VOLCENGINE_API_KEY"] = "test"
        parts = {"style": "flat", "slots": [dict(self.slot, description="simple brass key")]}
        self.reply = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(parts)}}]})
        result = await self.http.post("/api/orders/plan", json={"prompt": "钥匙图标", "style_pack": "retro"})
        self.assertEqual(result.status_code, 200, result.text)
        self.order = result.json()
        self.assertEqual(self.order["slots"][0]["logical_size"], [16,16])
        self.order["slots"][0]["logical_size"] = [18,18]
        await self.job(import_only=True)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(list((self.directory/"raw").iterdir()))

    async def test_budget_expansion_and_extra_fields_rejected_before_requests(self):
        for body in (dict(order=self.order, budget=0), dict(order=self.order, candidates=9),
                     dict(order=self.order, import_onyl=True),
                     dict(order=dict(self.order, imports=["/etc/file"])),
                     dict(order={"slots":[dict(self.slot, frames=1024), dict(self.slot,id="key2")]}),
                     dict(order={"slots":[dict(self.slot, frames=41)]}, candidates=1, budget=1000)):
            result = await self.http.post("/api/orders", json=body)
            self.assertIn(result.status_code, (400,422), result.text)
        self.assertFalse(self.calls)
        self.assertFalse(list(self.runs.iterdir()))

    async def test_cross_origin_all_endpoints_and_upload_link(self):
        await self.job(import_only=True)
        for hdr in ({"Sec-Fetch-Site": "same-site"}, {"Origin": "null"}, {"Origin": "https://localhost"},
                    {"Referer": "http://bad.test/"}, {"Sec-Fetch-Site": "cross-site"}):
            for path in ("/api/runs", self.url, "/api/library/assets/7", "/api/jobs/missing"):
                self.assertEqual((await self.http.get(path, headers=hdr)).status_code, 403)
            self.assertEqual((await self.http.post(self.endpoint+"/import", json={}, headers=hdr)).status_code, 403)
        (self.directory/"raw").rmdir()
        (self.directory/"raw").symlink_to(self.runs)
        r = await self.http.post(self.endpoint+"/import", json={"png": encoded(self.image)})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(list(self.runs.glob("*.png")))

    async def test_errors_do_not_reflect_secrets(self):
        secret = "private-secret-123"
        os.environ["VOLCENGINE_API_KEY"] = secret
        for reply in (httpx.Response(403, json={"error": {"code": secret}}),
                      httpx.Response(200, json={"data": [{"b64_json":encoded(self.image)}],"model":secret})):
            self.reply = reply
            status = await self.job(expected="failed")
            self.assertNotIn(secret, str(status))
            self.assertNotIn(secret, (self.directory/"run-meta.json").read_text())
            self.assertFalse(list((self.directory/"raw").iterdir()))

    async def test_asset_status_read_integrity_pull_and_filter(self):
        from studio import asset_lib
        await self.job(import_only=True)
        self.enterContext(patch.object(asset_lib, "is_configured", return_value=True))
        record = dict(asset_id=9, kind="icon", perspective="side_view", grid_preset="crisp",
                      palette_id=StylePack.parse(self.style).palette_id, logical_w=8, logical_h=8,
                      sha256=hashlib.sha256(self.image).hexdigest())
        read = self.enterContext(patch.object(asset_lib, "read_asset", return_value=(record,self.image)))
        download = await self.http.get("/api/library/assets/9?download=true")
        self.assertIn("attachment", download.headers["content-disposition"])
        self.assertEqual(download.content, self.image)
        result = await self.http.post(self.endpoint+"/reuse", json={"asset_id":9})
        self.assertEqual(result.json()["source_type"], "library")
        self.assertTrue(result.json()["qa"]["passed"])
        for field, value, status in (("kind","tile",400), ("palette_id","pico8",400), ("sha256","f"*64,502)):
            read.return_value = dict(record, **{field:value}), self.image
            r = await self.http.post(self.endpoint+"/reuse", json={"asset_id":9})
            self.assertEqual(r.status_code, status)
        self.assertEqual(len((await self.http.get(self.url)).json()["meta"]["candidates"]),1)

    async def test_library_validation_and_service_failure_have_distinct_status(self):
        from studio import asset_lib
        self.enterContext(patch.object(asset_lib, "is_configured", return_value=True))
        params = dict(query="药瓶", palette="endesga32", grid_preset="crisp", perspective="side_view")
        url = "/api/library/search"
        r = await self.http.get(url, params=dict(params, kind="bad"))
        self.assertEqual(r.status_code, 400)
        with patch.object(asset_lib, "search", side_effect=RuntimeError("private key")):
            r = await self.http.get(url, params=params)
            self.assertEqual(r.status_code, 502)
            self.assertNotIn("private key", r.text)

    async def test_studio_vocabulary_and_downloads(self):
        html = (await self.http.get("/")).text
        self.assertIn('id="library-open" class="button" hidden', html)
        self.assertIn('id="commit" class="button" hidden', html)
        for label in ("新建创作", "我的作品", "画面元素", "再画一张",
                      "下载素材包", "导出游戏精灵图", "保存当前舞台 PNG"):
            self.assertIn(label, html)
        for old in ("订单", "槽位", "批次", "JSON", "PASS", "FAIL", "Mixels"):
            self.assertNotIn(old, html)
        orders = (await self.http.get("/static/orders.js")).text
        for element in ("json-tab", "order-json", "apply-json", "save-json"):
            self.assertNotIn(element, html + orders)
        self.assertIn("choice-colors", orders)
        self.assertIn("choice-grid", orders)
        self.assertEqual((await self.http.get("/static/dusk.svg")).status_code, 200)

    async def test_variation_prompt_is_optional_and_advanced_text_collapsed(self):
        html = (await self.http.get("/")).text
        roll = html.split('<dialog id="roll"', 1)[1].split("</dialog>", 1)[0]
        preview, more = roll.split('<details id="roll-advanced">', 1)
        self.assertIn('id="roll-note"', preview)
        self.assertNotIn("required", preview)
        self.assertIn("查看/编辑底层提示词", more)
        self.assertIn('id="prompt"', more.split("</details>", 1)[0])
        self.assertNotIn('id="prompt"', preview)
        # A client can still omit the prompt or send an exact replacement.
        os.environ["VOLCENGINE_API_KEY"] = "offline-only"
        await self.job(import_only=True)
        spec = (await self.http.get(self.url)).json()["spec"]
        original = spec["slots"][0]["prompt"]
        for payload in ({}, {"prompt": original + "\n\n换成红色"}):
            result = await self.http.post(self.endpoint + "/reroll", json=payload)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["prompt"], payload.get("prompt", original))

    async def test_first_visit_online_order_and_progressive_controls(self):
        self.assertEqual((await self.http.get("/api/runs")).json(), [])
        html = (await self.http.get("/")).text
        hero = html.split('id="hero"', 1)[1].split('id="order-slots"', 1)[0]
        self.assertIn('id="order-prompt"', hero)
        self.assertEqual(hero.count('class="example-prompt"'), 3)
        self.assertIn("预览素材", hero)
        self.assertIn("确认生成", html)
        self.assertRegex(html, r'id="produce-mode">\s*<option value="generate" selected>在线生成')
        before, details = html.split('<details id="advanced">', 1)
        advanced = details.split("</details>", 1)[0]
        self.assertIn("<summary>更多设置</summary>", advanced)
        self.assertRegex(advanced, r'id="candidates"[^>]*value="2"')
        for name in ("order-palette", "order-grid"):
            self.assertIn(f'id="{name}" role="group"', before)
        for name in ("provider", "order-sampling", "order-tolerance", "order-clean", "order-outline", "order-hex"):
            self.assertIn(f'id="{name}"', advanced)
            self.assertNotIn(f'id="{name}"', before)
        self.assertIn('id="shadows" aria-pressed="true"', html)
        app = (await self.http.get("/static/app.js")).text
        for label in ("画一张", "上传 PNG"):
            self.assertIn(label, app)
        # Even without explicit execution flags the API must fill the order.
        os.environ["VOLCENGINE_API_KEY"] = "offline-test-only"
        del self.order["candidates"]
        status = await self.job()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(status["progress"][0]["passed"], 2)
        self.assertTrue((self.directory / "composite_preview8x.png").is_file())

    async def test_cutout_import_edit_and_export_cannot_publish_a_filled_square(self):
        self.slot.update(remove_bg=True, trim=True)
        await self.job(import_only=True)
        image = Image.new("RGBA", (8, 8), "#ff00ff")
        image.paste("#101010", (1, 1, 7, 7))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        entry = await self.upload(buffer.getvalue())
        self.assertTrue(entry["qa"]["cutout_warning"])
        self.assertFalse(entry["qa"]["passed"])
        self.assertEqual(entry["qa"]["transparent_ratio"], 0)
        for route in ("/export", "/atlas"):
            response = await self.http.post(self.url + route, json={"selected": {"icon_key": 1}})
            self.assertEqual(response.status_code, 400)
        before = (self.directory / "run-meta.json").read_bytes()
        edit = await self.http.post(self.endpoint+"/edit", json={"png": encoded(sprite((6, 6))), "index": 1})
        self.assertEqual(edit.status_code, 400)
        self.assertIn("透明轮廓", edit.json()["detail"])
        self.assertEqual((self.directory / "run-meta.json").read_bytes(), before)

    async def test_web_and_cli_share_ground_shadows_but_keep_pngs_unmodified(self):
        from studio.pack_gen.pipeline import composite
        self.order["slots"] = [
            dict(id="sky", kind="background", logical_size=[48, 32]),
            dict(id="hero", kind="character", logical_size=[8, 8]),
            dict(id="bag", kind="prop", logical_size=[8, 8]),
            self.slot,
        ]
        await self.job(import_only=True)
        image = Image.new("RGBA", (8, 8))
        image.paste("#101010", (3, 0, 5, 8))
        image.paste("#101010", (0, 2, 8, 4))
        content = io.BytesIO()
        image.save(content, "PNG")
        entries = {"sky": await self.upload(sprite((48, 32), "#e04050"), "sky"),
                   "hero": await self.upload(content.getvalue(), "hero"),
                   "bag": await self.upload(content.getvalue(), "bag"),
                   "icon_key": await self.upload()}
        result = (await self.http.get(self.url)).json()
        layout = result["spec"]["layout"]
        self.assertEqual(set(layout["grounded"]), {"hero", "bag"})
        for item in result["meta"]["candidates"]:
            self.assertEqual(item["shadow_rows"], entries[item["slot"]]["shadow_rows"])
            self.assertEqual(bool(item["shadow_rows"]), item["slot"] in ("hero", "bag"))
        preview = self.directory / "composite_preview8x.png"
        composite(self.directory, entries, layout, shadows=False)
        with Image.open(preview) as frame:
            off = frame.copy()
        preview.unlink()
        composite(self.directory, entries, layout)
        with Image.open(preview) as on:
            for key in ("hero", "bag", "icon_key"):
                foot = layout["positions"][key]
                xy = (foot["x"] * 8, foot["y"] * 8)
                self.assertEqual(on.getpixel(xy) != off.getpixel(xy), key != "icon_key")
                self.assertEqual(on.getpixel(xy), on.getpixel((xy[0]+7, xy[1]+7)))
        for entry in entries.values():
            png = (self.directory / entry["pixel_path"]).read_bytes()
            self.assertEqual(hashlib.sha256(png).hexdigest(), entry["pixel_sha256"])
