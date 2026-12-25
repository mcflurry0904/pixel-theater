"""Offline regression tests for the optional pixel craft and atlas tools."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from .benchmark import _legacy_mask
from .core import _outside_mask, load_palette, normalize, tile_check, verify_files
from .sheets import build_sheet


class CraftTests(unittest.TestCase):
    palette = [(8, 8, 8), (197, 0, 0), (254, 254, 254)]

    def test_scanline_matches_floodfill_including_thin_and_disjoint_edges(self):
        rng = np.random.default_rng(9)
        for shape in ((1, 1), (17, 1), (1, 11), (19, 23), (64, 47)):
            for density in (0.0, .1, .4, .6, .95, 1.0):
                with self.subTest(shape=shape, density=density):
                    mask = rng.random(shape) < density
                    np.testing.assert_array_equal(_outside_mask(mask), _legacy_mask(mask))

    def test_center_and_mode_filter_isolated_noise_without_blurring(self):
        # One bad center sample on a dark square inside a light cell.
        src = Image.new("RGB", (8, 8), "white")
        ImageDraw.Draw(src).rectangle((2, 2, 5, 5), fill="black")
        src.putpixel((4, 4), (197, 0, 0))
        for sampler, expected in (("nearest", 1), ("center", 0), ("mode", 2)):
            result = normalize(src, (1, 1), self.palette, resample=sampler)
            self.assertEqual(result.getpixel((0, 0)), (*self.palette[expected], 255))
        with self.assertRaises(ValueError):
            normalize(src, (1, 1), self.palette, resample="bilinear")

    def test_mode_votes_on_alpha_separately_and_breaks_ties_at_center(self):
        src = Image.new("RGBA", (5, 3))
        src.putpixel((0, 0), (*self.palette[0], 255))
        src.putpixel((0, 1), (*self.palette[2], 255))
        src.putpixel((1, 0), (*self.palette[1], 255))
        src.putpixel((1, 1), (*self.palette[2], 255))
        src.putpixel((3, 1), (*self.palette[1], 255))
        result = normalize(src, (2, 1), self.palette, resample="mode")
        self.assertEqual(result.getpixel((0, 0)), (*self.palette[2], 255))
        self.assertEqual(result.getpixel((1, 0)), (0, 0, 0, 0))
        # Split 4x1 equally between two colors: keep the center sample.
        img = Image.new("RGB", (4, 1), self.palette[0])
        img.paste(self.palette[1], (2, 0, 4, 1))
        up = normalize(img, (1, 3), self.palette, resample="mode")
        self.assertEqual(up.getcolors(), [(3, (*self.palette[1], 255))])

    def test_despeckle_keeps_lines_holes_and_single_particle(self):
        src = Image.new("RGBA", (11, 11), "white")
        src.putpixel((3, 3), (8, 8, 8, 255))
        src.putpixel((8, 8), (0, 0, 0, 0))
        ImageDraw.Draw(src).line((5, 0, 5, 10), fill="black")
        result = normalize(src, src.size, self.palette, despeckle=True)
        self.assertEqual(result.getpixel((3, 3)), (*self.palette[2], 255))
        self.assertEqual(result.getpixel((8, 8)), (0, 0, 0, 0))
        self.assertEqual(result.getpixel((5, 5)), (*self.palette[0], 255))
        particle = Image.new("RGBA", (5, 5))
        particle.putpixel((2, 2), (*self.palette[2], 255))
        self.assertEqual(normalize(particle, particle.size, self.palette, despeckle=True).tobytes(),
                         particle.tobytes())

    def test_outline_precedes_trim_and_preserves_interior(self):
        src = Image.new("RGBA", (9, 9))
        ImageDraw.Draw(src).rectangle((3, 3, 5, 5), outline="white")
        for outline, expected in (("auto", 0), ("#FF1010", 1)):
            result = normalize(src, src.size, self.palette, trim=True, outline=outline)
            self.assertEqual(result.size, (5, 5))
            self.assertEqual(result.getpixel((2, 0)), (*self.palette[expected], 255))
            self.assertEqual(result.getpixel((2, 2)), (0, 0, 0, 0))
            self.assertEqual(result.getpixel((2, 1)), (*self.palette[2], 255))
        with self.assertRaises(ValueError):
            normalize(src, src.size, self.palette, outline="blue")

    def test_tile_check_visible_edges_only(self):
        im = Image.new("RGBA", (7, 9), "white")
        im.putpixel((6, 4), (1, 2, 3, 0))
        im.putpixel((0, 4), (0, 0, 0, 0))
        self.assertTrue(tile_check(im)["seamless"])
        im.putpixel((2, 0), (1, 2, 3, 255))
        im.putpixel((6, 3), (7, 8, 9, 255))
        self.assertEqual(tile_check(im), {"seamless": False, "horizontal_mismatches": 1,
                                          "vertical_mismatches": 1})

    def test_cli_optional_passes_and_disk_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sprite.png"
            src = Image.new("RGBA", (48, 48))
            ImageDraw.Draw(src).rectangle((12, 12, 35, 35), fill="white")
            src.save(path)
            subprocess.run([sys.executable, "-m", "studio.pixel_core", str(path), "--width", "12",
                            "--resample", "mode", "--despeckle", "--outline", "auto", "--tile"],
                           capture_output=True, check=True)
            report = json.loads(path.with_suffix(".qa.json").read_text())
            self.assertTrue(report["passed"])
            self.assertTrue(report["tile"]["seamless"])
            pixel, preview = path.with_suffix(".pixel.png"), path.with_suffix(".preview8x.png")
            with Image.open(pixel) as frame, Image.open(path.with_suffix(".tile3x3.png")) as sheet:
                self.assertEqual(sheet.size, (36, 36))
                for x in range(3):
                    for y in range(3):
                        box = (x * 12, y * 12, (x + 1) * 12, (y + 1) * 12)
                        self.assertEqual(sheet.crop(box).tobytes(), frame.tobytes())
            Image.new("RGBA", (96, 96), "black").save(preview)
            self.assertFalse(verify_files(pixel, preview, load_palette("pico8"))["passed"])

    def test_verify_files_rejects_corrupt_animated_or_linked_png(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / "frames"
            disk.mkdir()
            link = Path(folder) / "alias"
            link.symlink_to(disk, target_is_directory=True)
            pixel, preview = disk / "frame.png", disk / "preview.png"
            frame = Image.new("RGBA", (4, 4), self.palette[0])
            frame.resize((32, 32)).save(preview)
            frame.save(pixel)
            with self.assertRaises(ValueError):
                verify_files(link / pixel.name, preview, self.palette)
            payload = bytearray(pixel.read_bytes())
            payload[payload.index(b"IDAT") + 4] ^= 1
            pixel.write_bytes(payload)
            with self.assertRaises(ValueError):
                verify_files(pixel, preview, self.palette)
            frame.save(pixel, save_all=True, append_images=[Image.new("RGBA", (4, 4), self.palette[1])])
            with self.assertRaises(ValueError):
                verify_files(pixel, preview, self.palette)


class SheetTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.folder / "sheet"
        self.palette = load_palette("pico8")
        self.paths = [self.folder / f"sprite_{i}.pixel.png" for i in (1, 2)]
        for i, path in enumerate(self.paths):
            Image.new("RGBA", (5 + i, 7 + i), self.palette[i]).save(path)

    def test_exact_atlas_unequal_frames_and_gif(self):
        result = build_sheet(self.paths, self.out, self.palette, fps=10, names=["blink", "rest"], gif=True)
        self.assertEqual(result, json.loads((self.out / "atlas.json").read_text()))
        self.assertEqual(result["frame_size"], {"width": 6, "height": 8})
        self.assertEqual(result["frames"][0]["anchor"], {"x": 2.5, "y": 7})
        self.assertEqual(result["frames"][1]["name"], "rest")
        with Image.open(self.out / "spritesheet.png") as image, Image.open(self.out / "preview.gif") as gif:
            self.assertEqual(image.size, (12, 8))
            self.assertEqual(gif.n_frames, 2)
            self.assertEqual(gif.size, (48, 64))
            self.assertEqual(gif.info["duration"], 100)
            for i, item in enumerate(result["frames"]):
                with Image.open(self.paths[i]) as original:
                    x, y = item["x"], item["y"]
                    box = (x, y, x + item["w"], y + item["h"])
                    self.assertEqual(image.crop(box).tobytes(), original.tobytes())
                gif.seek(i)
                cell = image.crop((i*6, 0, i*6+6, 8))
                expected = cell.resize(gif.size, Image.Resampling.NEAREST)
                self.assertEqual(gif.convert("RGBA").tobytes(), expected.tobytes())

    def test_frame_qa_and_link_rejection_leave_previous_sheet_intact(self):
        build_sheet(self.paths, self.out, self.palette)
        previous = {p.name: p.read_bytes() for p in self.out.iterdir()}
        for color in ((0, 0, 0, 127), (2, 3, 4, 255), (0, 0, 0, 0)):
            Image.new("RGBA", (5, 7), color).save(self.paths[0])
            with self.assertRaises(ValueError):
                build_sheet(self.paths, self.out, self.palette)
        self.paths[0].unlink()
        self.paths[0].symlink_to(self.paths[1])
        with self.assertRaises(ValueError):
            build_sheet(self.paths, self.out, self.palette)
        self.assertEqual(previous, {p.name: p.read_bytes() for p in self.out.iterdir()})

    def test_bad_sheet_on_disk_does_not_publish_atlas(self):
        save = Image.Image.save

        def altered_save(image, target, *args, **kwargs):
            image.putpixel((0, 0), (255, 0, 0, 127))
            save(image, target, *args, **kwargs)

        with patch.object(Image.Image, "save", altered_save), self.assertRaises(ValueError):
            build_sheet(self.paths, self.out, self.palette)
        self.assertFalse((self.out / "atlas.json").exists())

    def test_cli_equal_size_slots(self):
        subprocess.run([sys.executable, "-m", "studio.pixel_core.sheets",
                        str(self.paths[1]), str(self.paths[1]), "-o", str(self.out)], check=True,
                       capture_output=True)
        with Image.open(self.out / "spritesheet.png") as sheet:
            self.assertEqual(sheet.size, (12, 8))
            self.assertEqual(sheet.crop((0, 0, 6, 8)).tobytes(), sheet.crop((6, 0, 12, 8)).tobytes())
