"""Offline contracts for pack mounts, approved casting and visual requests."""

import json
from pathlib import Path
import re
import tempfile
import unittest

from . import assets, directing, mock

HERE = Path(__file__).resolve().parent
VISUAL = HERE.parent / "protocol/examples/visual/manifest.json"


class AssetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=HERE)))
        self.mounts = assets.mounts(self.root, [VISUAL], [])
        self.inventory = assets.inventory(self.root, self.mounts)

    def save(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_builtin_pack_is_unique_and_protected(self):
        mounted = assets.mounts(self.root, [VISUAL], self.mounts)
        self.assertEqual(mounted, self.mounts)
        self.assertEqual(len(mounted), 2)
        self.assertTrue(all(not Path(m["manifest"]).is_absolute() for m in mounted))
        audio = self.inventory["builtin_apu"]
        self.assertEqual(audio["assets"]["ping"]["source_type"], "synth_sfxr")
        self.assertEqual(audio["assets"]["skip"]["source_type"], "synth_bgm")
        with self.assertRaisesRegex(ValueError, "builtin_apu"):
            assets.mounts(self.root, [self.save("copy.json", audio)], mounted)
        with self.assertRaisesRegex(ValueError, "画布"):
            other = self.inventory["art"] | dict(pack_id="extra", logical_canvas=[32, 32])
            assets.mounts(self.root, [self.save("other.json", other)], mounted)

    def test_slot_and_atlas_normalization_on_replacement(self):
        size = dict(width=16, height=20)
        base = dict(pack_id="art", canvas_size=dict(width=240, height=135),
                    grid_preset="crisp", perspective="side_view", palette_id="retro")
        slots = {f"step_{n}": dict(kind="character", group="actor", state="walk",
                                  frame=n, frame_count=2, logical_size=size)
                 for n in (2, 1)}
        pack = base | dict(slots={k: v | dict(path=k + ".png") for k, v in slots.items()})
        frames = [v | dict(name=k, index=i, cell_x=16*i, cell_y=0, x=16*i, y=0, w=16, h=20)
                  for i, (k, v) in enumerate(slots.items())]
        atlas = base | dict(image="sheet.png", fps=8, frame_size=size, frames=frames)
        mounted = self.mounts
        for name, data in (("slots.json", pack), ("atlas.json", atlas)):
            with self.subTest(name=name):
                mounted = assets.mounts(self.root, [self.save(name, data)], mounted)
                self.assertEqual(len(mounted), 2)
                entries = assets.inventory(self.root, mounted)["art"]["assets"]
                self.assertEqual(set(entries), set(slots))
                pose = entries["step_1"]["states"]["walk"]
                self.assertEqual(pose["slots"], ["step_1", "step_2"])
                if data is atlas:
                    self.assertEqual(entries["step_1"]["crop"], [16, 0, 16, 20])
                    self.assertEqual(pose["fps"], 8)
                else:
                    self.assertEqual(pose["paths"], ["step_1.png", "step_2.png"])

    def test_cast_checks_reference_state_and_voice(self):
        voice = dict(waveform="pulse25", base_hz=220, attack_ms=3, decay_ms=40, emotion_mod=True)
        mapping = {"布景": "art:room", "角色": "art:hare"}
        cast = dict(mapping=mapping, states={"眨眼": dict(asset="art:hare", state="blink")},
                    voice_blip={"角色": voice}, fallbacks=[], missing=[])
        assets.check_cast(cast, self.inventory)
        ping = dict(asset="builtin_apu:ping", interval_ms=60)
        assets.check_cast(cast | dict(voice_blip={"角色": ping}), self.inventory)
        for change in (
            dict(mapping={"角色": "art:hare"}),
            dict(mapping=mapping | {"道具": "art:invented"}),
            dict(states={"动作": dict(asset="art:hare", state="invented")}),
            dict(states={"动作": dict(asset="art:rook", state="idle")}),
            dict(voice_blip={"布景": ping}),
            dict(voice_blip={"角色": dict(asset="builtin_apu:skip")}),
            dict(voice_blip={"角色": ping | voice}),
            dict(voice_blip={"角色": voice | dict(base_midi=70)}),
            dict(voice_blip={"角色": ping | dict(interval_ms=False)}),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                assets.check_cast(cast | change, self.inventory)

    def test_director_cannot_use_unselected_real_background(self):
        cast = dict(mapping={"场": "art:room"}, voice_blip={})
        scene = dict(id="s", background="art:bridge", entities=[],
                     beats=[dict(id="b", channel="live", events=[])])
        draft = dict(version="0.1.1", scenes=[scene], asset_packs=self.mounts,
                     stage=dict(logical_canvas=[240, 135], grid_preset="crisp",
                                perspective="side_view", pixel_snap=True))
        report = directing.validate(draft, self.mounts, cast, self.root)
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"][0]["location"], "$.scenes[0].background")
        scene["background"] = "art:room"
        self.assertTrue(directing.validate(draft, self.mounts, cast, self.root)["ok"])

    def test_request_table_exact_columns_escape_and_frames(self):
        audio = assets.inventory(self.root, assets.mounts(self.root, [], []))
        cast = mock.respond("casting", {"inventory": audio, "script.md": ""})
        missing = cast["missing"]
        missing.append(dict(id="flash", kind="vfx", label="闪烁", description="冷|暖",
                            group="light", state="glow", logical_size=[22, 18], frames=3))
        assets.check_cast(cast, audio)
        sheet = assets.requests_markdown(missing, "试演", audio)
        self.assertIn("P0", sheet.splitlines()[0])
        table = [line for line in sheet.splitlines() if "|" in line]
        self.assertEqual(table[0], "| id | kind | 名称 | 描述 | 尺寸 | 分组 | 状态 | 帧数 |")
        self.assertEqual(table[1], "| --- | --- | --- | --- | --- | --- | --- | --- |")
        # Check the named columns and escaped cell boundaries as the importer reads them.
        rows = [[v.strip().replace(r"\|", "|") for v in re.split(r"(?<!\\)\|", line.strip("|"))]
                for line in table[2:]]
        self.assertEqual(rows, [
            ["background", "background", "空场", "侧视像素空场，地面平坦", "240x135", "-", "-", "1"],
            ["character", "character", "胆王", "侧视像素小个子，挺胸站立", "32x40", "-", "-", "1"],
            ["flash", "vfx", "闪烁", "冷|暖", "22x18", "light", "glow", "3"],
        ])

    def test_reject_invalid_or_ambiguous_request_rows(self):
        item = dict(id="flash", kind="vfx", label="闪烁", description="暖光",
                    logical_size=[22, 18], frames=2)
        for invalid in (
            dict(id="a" * 45), dict(id="bad__id"), dict(kind="sfx"), dict(frames=0),
            dict(frames=1025), dict(logical_size=[513, 5]), dict(description="缺\n行"),
            dict(label="名称", description="类型"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                assets.requests_markdown([item | invalid], "试演", self.inventory)
        with self.assertRaisesRegex(ValueError, "重复"):
            collision = item | dict(id="flash_002", frames=1)
            assets.requests_markdown([item, collision], "试演", self.inventory)

    def test_builtin_apu_copied_into_workspace_and_portable(self):
        import shutil
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as outer:
            work = Path(outer) / "ws"
            work.mkdir()
            mounted = assets.mounts(work, [VISUAL], [])
            apu_mount = next(m for m in mounted if m["pack_id"] == "builtin_apu")
            self.assertEqual(apu_mount["manifest"], "packs/builtin_apu/manifest.json")
            self.assertTrue((work / apu_mount["manifest"]).is_file())
            self.assertNotIn("..", apu_mount["manifest"])

            moved = Path(outer) / "ws_moved"
            shutil.copytree(work, moved)
            inv = assets.inventory(moved, mounted)
            self.assertIn("builtin_apu", inv)

            tampered = moved / "packs/builtin_apu/manifest.json"
            data = json.loads(tampered.read_text(encoding="utf-8"))
            data["assets"]["ping"]["sfxr"]["frequency_hz"] = 440
            tampered.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "builtin_apu"):
                assets.inventory(moved, mounted)

            with patch("director.assets.os.path.relpath", side_effect=ValueError("different drives")):
                cross = assets.mounts(work, [VISUAL], [])
            self.assertEqual(len(cross), 2)
            self.assertEqual(
                next(m for m in cross if m["pack_id"] == "builtin_apu")["manifest"],
                "packs/builtin_apu/manifest.json",
            )
