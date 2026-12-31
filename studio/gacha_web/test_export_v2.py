"""Offline export tests over real PNG, 8× preview, QA and ZIP files."""

import hashlib
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

from PIL import Image

from studio.pack_gen.media import certify
from studio.pack_gen.orders import compile_order
from studio.pack_gen.service import PackError

from .export import atlas, export_dir, pack


class ExportV2Tests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = root / "collection"
        (self.run / "raw").mkdir(parents=True)
        self.output = self.run / "export"
        self.spec = compile_order({
            "prompt": "蓝焰与地砖",
            "style_pack": {"palette": ["#123456", "#654321"]},
            "slots": [
                {"kind": "vfx", "id": "flame", "state": "burn", "frames": 2, "logical_size": [4, 3]},
                {"kind": "tile", "id": "paving", "logical_size": [3, 5]},
            ],
        })
        (self.run / "pack-spec.json").write_text(json.dumps(self.spec))
        self.meta = {"candidates": []}
        origins = ({"source_type": "imported", "filename": "flame.png"},
                   {"source_type": "edited", "parent_index": 1, "parent_sha256": "a" * 64},
                   {"source_type": "library", "asset_id": 19, "similarity": 0.94})
        for slot, source in zip(self.spec["slots"], origins):
            entry = dict(source, slot=slot["id"], index=1)
            buf = io.BytesIO()
            frame = Image.new("RGBA", slot["logical_size"], "#123456")
            if slot["kind"] == "vfx":
                frame.paste((0, 0, 0, 0), (0, 0, 4, 1))
            frame.save(buf, format="PNG")
            certify(self.run, slot, self.spec, entry, buf.getvalue(), slot["logical_size"])
            self.meta["candidates"].append(entry)
        self.meta_path = self.run / "run-meta.json"
        self.meta_path.write_text(json.dumps(self.meta))
        self.first = self.meta["candidates"][0]
        self.selected = dict.fromkeys((s["id"] for s in self.spec["slots"]), 1)

    def test_round_trip_custom_palette_animation_and_all_non_generated_sources(self):
        from studio.asset_lib import read_pack
        path = pack(self.run, self.selected, {})
        manifest, records = read_pack(path)
        self.assertEqual(manifest["order_version"], 2)
        self.assertEqual(manifest["style_pack"], self.spec["style_pack"])
        self.assertEqual(manifest["palette_id"], self.spec["palette_id"])
        self.assertIsNone(manifest["background"])
        slots = manifest["slots"]
        self.assertEqual(manifest["art_direction"], self.spec["art_direction"])
        self.assertEqual(manifest["scene_context"], self.spec["scene_context"])
        self.assertTrue(slots["flame_001"]["qa"]["require_cutout"])
        self.assertEqual(slots["flame_001"]["group"], "flame")
        self.assertEqual(slots["flame_001"]["source"]["filename"], "flame.png")
        self.assertEqual(slots["flame_002"]["state"], "burn")
        self.assertEqual(slots["flame_002"]["frame"], 2)
        self.assertEqual(slots["flame_002"]["frame_count"], 2)
        self.assertEqual(slots["flame_002"]["source"]["parent_sha256"], "a" * 64)
        self.assertEqual(slots["paving"]["source"]["source_asset_id"], 19)
        self.assertTrue(slots["paving"]["qa"]["tile"]["seamless"])
        for record in records:
            slot = slots[record["slot_id"]]
            self.assertEqual(record["sha256"], slot["sha256"])
            self.assertNotIn("provider", slot["source"])

    def test_atlas_exact_crops_anchors_names_and_repeat_exports(self):
        path = atlas(self.run, self.selected, {})
        self.assertEqual(atlas(self.run, self.selected, {}), path)
        self.assertEqual(list(self.output.glob("*.zip")), [path])
        with ZipFile(path) as z:
            self.assertEqual(set(z.namelist()), {"spritesheet.png", "atlas.json", "palette.json"})
            index = json.loads(z.read("atlas.json"))
            data = z.read(index["image"])
            self.assertEqual(index["image_sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual([f["name"] for f in index["frames"]], list(self.selected))
            with Image.open(io.BytesIO(data)) as sheet:
                for f, entry in zip(index["frames"], self.meta["candidates"]):
                    self.assertEqual(f["anchor"], entry["qa"]["anchor"])
                    self.assertEqual(f["source"]["source_type"], entry["source_type"])
                    x, y = f["x"], f["y"]
                    cropped = sheet.crop((x, y, x + f["w"], y + f["h"]))
                    with Image.open(self.run / entry["pixel_path"]) as original:
                        self.assertEqual(original.size, cropped.size)
                        self.assertEqual(original.tobytes(), cropped.tobytes())

    def test_concurrent_export_publishes_one_file_and_respects_changed_layout(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(lambda _: pack(self.run, self.selected, {}), range(8)))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(list(self.output.iterdir()), [paths[0]])
        original = paths[0].read_bytes()
        changed = pack(self.run, self.selected, {"paving": {"x": 0, "y": 4}})
        self.assertNotEqual(paths[0], changed)
        self.assertEqual(paths[0].read_bytes(), original)
        self.assertEqual(len(list(self.output.iterdir())), 2)

    def test_modified_destination_and_symlink_are_never_reused_or_replaced(self):
        path = pack(self.run, self.selected, {})
        path.write_bytes(b"tampered")
        with self.assertRaises(PackError):
            pack(self.run, self.selected, {})
        self.assertEqual(path.read_bytes(), b"tampered")
        path.unlink()
        path.symlink_to(self.meta_path)
        with self.assertRaises(PackError):
            pack(self.run, self.selected, {})
        self.assertTrue(path.is_symlink())
        self.assertEqual(json.loads(self.meta_path.read_text()), self.meta)

    def test_preview_symlink_and_directory_redirect_rejected(self):
        preview = self.run / self.first["preview_path"]
        target = preview.rename(self.run.parent / "outside.png")
        preview.symlink_to(target)
        with self.assertRaises(PackError):
            pack(self.run, self.selected, {})
        preview.unlink()
        target.rename(preview)
        self.output.rmdir()
        self.output.symlink_to(self.run.parent, target_is_directory=True)
        with self.assertRaises(PackError):
            atlas(self.run, self.selected, {})
        self.assertFalse(list(self.run.parent.glob("*.zip")))

    def test_false_or_forged_pass_is_rejected_even_if_metadata_matches_report(self):
        for changes in ({"passed": False}, {"passed": True, "anchor": {"x": 1, "y": 0}}):
            self.first["qa"].update(changes)
            (self.run / self.first["qa_path"]).write_text(json.dumps(self.first["qa"]))
            self.meta_path.write_text(json.dumps(self.meta))
            for method in (pack, atlas):
                with self.subTest(method=method.__name__, changes=changes), self.assertRaises(PackError):
                    method(self.run, self.selected, {})
        self.assertFalse(list(self.output.glob("*.zip")))

    def test_removing_cutout_fields_from_both_reports_cannot_bypass_export_qa(self):
        for key in ("require_cutout", "transparent_ratio", "cutout_warning", "border_touch_ratio"):
            del self.first["qa"][key]
        (self.run / self.first["qa_path"]).write_text(json.dumps(self.first["qa"]))
        self.meta_path.write_text(json.dumps(self.meta))
        for method in (pack, atlas):
            with self.subTest(method=method.__name__), self.assertRaises(PackError):
                method(self.run, self.selected, {})

    def test_legacy_preview_and_pixel_are_independently_rechecked_after_disk_change(self):
        del self.first["pixel_sha256"], self.first["preview_sha256"]
        self.meta_path.write_text(json.dumps(self.meta))
        for field in ("preview_path", "pixel_path"):
            path = self.run / self.first[field]
            original = path.read_bytes()
            with Image.open(path) as image:
                changed = image.copy()
            changed.putpixel((0, 0), (18, 52, 86, 127))
            changed.save(path)
            with self.subTest(field=field), self.assertRaises(PackError):
                pack(self.run, self.selected, {})
            path.write_bytes(original)
        self.assertFalse(list(self.output.glob("*.zip")))

    def test_digest_rejects_replacement_pair_even_when_qa_values_are_identical(self):
        for field in ("pixel_path", "preview_path"):
            path = self.run / self.first[field]
            with Image.open(path) as image:
                replacement = image.convert("RGBA")
                replacement.paste("#654321", replacement.getchannel("A").getbbox())
            replacement.save(path)
        with self.assertRaisesRegex(PackError, "SHA-256"):
            pack(self.run, self.selected, {})
        self.assertFalse(list(self.output.glob("*.zip")))

    def test_supplemental_pack_exports_preset_canvas_and_mounts_with_background(self):
        from protocol import simulator, validator

        out_dir = export_dir(self.run, self.run.parent / "supplemental_pack")
        manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertIsNone(manifest["background"])
        self.assertEqual(manifest["canvas_size"], {"width": 240, "height": 135})

        bg_manifest = {
            "run_id": "bg", "pack_id": "bg_pack", "prompt": "room", "style": "clean",
            "perspective": "side_view", "palette": "pico8", "palette_id": "pico8",
            "palette_colors": ["#000000"], "palette_path": "palette.json",
            "position_space": "bottom anchor", "canvas_size": {"width": 240, "height": 135},
            "background": "room", "draw_order": ["room"], "grid_preset": "crisp",
            "slots": {
                "room": {
                    "kind": "background", "label": "room", "description": "room",
                    "path": "assets/room.pixel.png", "sha256": "0" * 64,
                    "logical_size": {"width": 240, "height": 135},
                    "anchor": {"x": 120, "y": 135}, "position": {"x": 120, "y": 135},
                    "source": {"source_type": "imported"},
                    "qa": {"passed": True, "logical_size": {"width": 240, "height": 135},
                           "anchor": {"x": 120, "y": 135}},
                }
            },
        }
        bg_dir = self.run.parent / "bg_pack"
        bg_dir.mkdir()
        (bg_dir / "manifest.json").write_text(json.dumps(bg_manifest), encoding="utf-8")

        cartridge = {
            "version": "0.1.1",
            "asset_packs": [
                {"pack_id": "bg_pack", "manifest": "bg_pack/manifest.json"},
                {"pack_id": manifest["pack_id"], "manifest": "supplemental_pack/manifest.json"},
            ],
            "stage": {
                "grid_preset": "crisp", "logical_canvas": [240, 135],
                "perspective": "side_view", "pixel_snap": True,
            },
            "scenes": [{
                "id": "s1", "background": "bg_pack:room", "entities": [],
                "beats": [{"id": "b1", "channel": "live", "events": []}],
            }],
        }
        report = validator.validate(cartridge, base_dir=self.run.parent)
        self.assertTrue(report["ok"], report["errors"])
        timeline = simulator.compile(cartridge, base_dir=self.run.parent)
        self.assertIn(f"{manifest['pack_id']}:flame_001", timeline["assets"])


if __name__ == "__main__":
    unittest.main()
