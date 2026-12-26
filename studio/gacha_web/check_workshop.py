"""Optional offline browser check: python3 -m studio.gacha_web.check_workshop

Requires Playwright for Python and Chromium. Only the upstream model responses
are fixtures. The browser talks to the real local app with an empty runs folder.
"""

import base64
import io
import json
import os
import shutil
import socket
import tempfile
from contextlib import contextmanager
from threading import Thread
from unittest.mock import patch
from zipfile import ZipFile

import httpx
import uvicorn
from PIL import Image
from playwright.sync_api import sync_playwright

from .app import create_app


def upstream(request):
    if request.url.path.endswith("/chat/completions"):
        slot = dict(id="background_sea", kind="background", label="海边",
                    description="sunny coast", summary="晴天的海边")
        plan = {"art_direction": "warm light", "slots": [slot]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(plan)}}]})
    assert request.url.path.endswith("/images/generations")
    png = io.BytesIO()
    Image.new("RGB", (160, 90), "#29adff").save(png, "PNG")
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png.getvalue()).decode()}]})


@contextmanager
def workshop():
    with tempfile.TemporaryDirectory() as runs, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        app = create_app(runs, transport=httpx.MockTransport(upstream))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join()


def check(page, url):
    errors = []
    page.set_default_timeout(10000)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

    def layout():
        overflow = page.evaluate("""() => [...document.querySelectorAll(
            'html, dialog[open], .dialog-content, .dialog-foot, main, .tools, .appbar'
        )].filter(el=>el.scrollWidth > el.clientWidth + 1).map(el=>el.id || el.className || el.tagName)""")
        assert not overflow, overflow
        assert not errors, errors

    def download(selector):
        with page.expect_download() as result:
            page.click(selector)
        return result.value.path()

    page.goto(url)
    page.locator(".example-prompt").first.click()
    assert not page.is_visible("#library-open") and not page.is_visible("#commit")
    assert page.locator('#produce-mode option[value^="reuse"]').count() == 0
    assert page.locator("#order-palette .choice-colors i").count() >= 12
    assert page.locator("#order-grid canvas").count() == 2
    page.click('#order-palette [data-value="custom"]')
    page.fill("#order-colors", "bad")
    page.click("#plan")
    assert "颜色" in page.inner_text("#order-notice")
    page.click('#order-palette [data-value="pico8"]')
    page.click('#order-grid [data-value="retro"]')
    layout()
    with page.expect_request("**/api/orders/plan") as plan:
        page.click("#plan")
    style = plan.value.post_data_json["style_pack"]
    assert style["grid_preset"] == "retro" and style["palette"] == "pico8"
    assert page.input_value(".slot-description") == "晴天的海边"
    page.fill(".slot-description", "晚霞里的海边")
    layout()
    with page.expect_request("**/api/orders") as launch:
        page.click("#launch")
    body = launch.value.post_data_json
    assert not body["import_only"] and body["candidates"] == 2
    assert body["order"]["slots"][0]["description"] == "晚霞里的海边"

    page.click('.card[data-index="2"]')
    page.wait_for_selector('.card[data-index="2"][aria-pressed=true]')
    page.click("#history")
    assert page.locator("#records button").first.inner_text().strip()
    assert page.url.split("#")[-1] not in page.inner_text("body")
    for key in ("background_sea", "PASS", "FAIL", "Mixels", "pico8", "retro"):
        assert key not in page.inner_text("body")
    assert "街机亮彩" in page.inner_text("#palette-name")
    page.keyboard.press("Escape")
    layout()
    page.click(".reroll")
    assert not page.locator("#roll-advanced").evaluate("el=>el.open")
    assert not page.is_visible("#prompt")
    original = page.input_value("#prompt")
    note = "加一朵云"
    page.fill("#roll-note", note)
    layout()
    with page.expect_request("**/reroll") as reroll:
        page.click("#confirm")
    assert reroll.value.post_data_json["prompt"] == original + "\n\n" + note
    page.wait_for_selector('.card[data-index="3"]')
    page.click('.edit[data-index="2"]')
    page.click("#edit-canvas")
    layout()
    page.click("#undo")
    assert page.is_disabled("#save-edit")
    page.click("#redo")
    page.click("#save-edit")
    page.click('.resize[data-index="4"]')
    page.fill("#resize-width", "0")
    page.click("#resize-submit")
    assert "512" in page.inner_text("#resize-notice")
    page.fill("#resize-width", "128")
    page.fill("#resize-height", "72")
    layout()
    page.click("#resize-submit")
    page.wait_for_selector('.card[data-index="5"][aria-pressed=true]')
    layout()

    with ZipFile(download("#export")) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        slot = manifest["slots"]["background_sea"]
        assert slot["source"]["parent_index"] == 4 and slot["qa"]["passed"]
        assert slot["logical_size"] == {"width": 128, "height": 72}
        pixels = Image.open(io.BytesIO(bundle.read(slot["path"]))).convert("RGBA")
    page.click("#export-toggle")
    with ZipFile(download("#atlas")) as atlas:
        assert {"atlas.json", "spritesheet.png"} <= set(atlas.namelist())
    page.click('[data-zoom="4"]')
    page.click("#grid")
    with Image.open(download("#save-stage")) as png:
        assert png.format == "PNG" and png.size == (512, 288)
        expected = pixels.resize(png.size, Image.Resampling.NEAREST)
        assert png.convert("RGBA").tobytes() == expected.tobytes()
    page.click(".reroll")
    assert page.input_value("#roll-note") == ""
    original = page.input_value("#prompt")
    with page.expect_request("**/reroll") as reroll:
        page.click("#confirm")
    assert reroll.value.post_data_json["prompt"] == original
    page.wait_for_selector('.card[data-index="6"]')
    assert page.locator('.card[aria-pressed=true]').get_attribute("data-index") == "5"
    layout()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for width, height in [(1440, 960), (375, 812)]:
            mobile = width < 600
            page = browser.new_page(viewport=dict(width=width, height=height), has_touch=mobile, is_mobile=mobile)
            with patch.dict(os.environ, {"VOLCENGINE_API_KEY": "offline-only"}, clear=True), workshop() as url:
                check(page, url)
            page.close()
            print(f"Chromium {width}×{height} OK")
        browser.close()
