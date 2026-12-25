"""Deterministic cutout, optional segmentation and on-disk foreground checks."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from .core import SCALE, inspect_output, normalize, verify_files

INK = (30, 30, 30)
WHITE = (255, 255, 255)
KEYS = [(255, 0, 255), (0, 255, 0)]


def preview(image):
    return image.resize((image.width * SCALE, image.height * SCALE), Image.Resampling.NEAREST)


class CutoutTests(unittest.TestCase):
    def test_green_and_magenta_mattes_and_spill_keep_white_subject_and_holes(self):
        for key in KEYS:
            with self.subTest(key=key):
                src = Image.new("RGB", (40, 40), key)
                # Include the fringe colors in the palette: quantization alone
                # would keep a colored halo and pass the usual color checks.
                faint = tuple(195 if ch else 12 for ch in key)
                spill = tuple(110 if ch else 30 for ch in key)
                palette = [key, faint, spill, INK, WHITE]
                src.paste(faint, (5, 5, 35, 35))
                src.paste(spill, (6, 6, 34, 34))
                src.paste(INK, (9, 9, 31, 31))
                src.paste(WHITE, (12, 12, 28, 28))
                src.paste(key, (14, 14, 18, 18))
                result = normalize(src, src.size, palette, remove_bg=True)
                self.assertEqual(result.getpixel((5, 20)), (0, 0, 0, 0))
                self.assertEqual(result.getpixel((7, 20)), (*INK, 255))
                self.assertEqual(result.getpixel((15, 15)), (0, 0, 0, 0))
                self.assertEqual(result.getpixel((20, 20)), (*WHITE, 255))
                self.assertEqual({color for _, color in result.getcolors()},
                                 {(0, 0, 0, 0), (*INK, 255), (*WHITE, 255)})

    def test_remove_only_contour_spill_on_shaded_screens(self):
        for key, fringe in zip(KEYS, ((124, 30, 124), (30, 124, 30))):
            with self.subTest(key=key):
                src = Image.new("RGB", (64, 64), key)
                src.paste(tuple(178 if ch else 16 for ch in key), (0, 12, 10, 26))
                src.paste(fringe, (8, 8, 56, 56))
                src.paste(INK, (12, 12, 52, 52))
                src.paste(fringe, (20, 20, 30, 30))
                result = normalize(src, src.size, [key, fringe, INK], remove_bg=True)
                self.assertEqual(result.getpixel((0, 20)), (0, 0, 0, 0))
                self.assertEqual(result.getpixel((10, 30)), (*INK, 255))
                self.assertEqual(result.getpixel((26, 26)), (*fringe, 255))

    def test_islands_after_resampling_preserve_diagonals_antenna_and_floating_object(self):
        src = Image.new("RGBA", (48, 40))
        src.paste(WHITE, (12, 9, 26, 30))
        src.paste(WHITE, (35, 6, 42, 13))
        src.putpixel((18, 7), (*WHITE, 255))   # separated antenna
        src.putpixel((11, 10), (*WHITE, 255))
        src.putpixel((10, 9), (*WHITE, 255))  # one diagonal join
        expected = src.copy()
        src.putpixel((3, 1), (*WHITE, 255))
        src.putpixel((26, 31), (*WHITE, 255))
        src.paste(WHITE, (5, 31, 7, 33))
        src.paste(WHITE, (16, 31, 18, 33))
        large = src.resize((144, 120), Image.Resampling.NEAREST)
        cleaned = normalize(large, src.size, [WHITE], keep_main_component=True)
        self.assertEqual(cleaned.tobytes(), expected.tobytes())
        self.assertEqual(normalize(large, src.size, [WHITE]).tobytes(), src.tobytes())

    def test_empty_and_single_component_safe_and_clean_before_dark_outline(self):
        src = Image.new("RGBA", (12, 12))
        self.assertEqual(normalize(src, src.size, [WHITE], keep_main_component=True).tobytes(), src.tobytes())
        src.paste(WHITE, (4, 3, 8, 9))
        src.putpixel((1, 1), (*WHITE, 255))
        dark = (43, 19, 48)
        palette = [WHITE, (0, 180, 0), dark, (140, 40, 90)]
        result = normalize(src, src.size, palette, keep_main_component=True, outline="auto", trim=True)
        self.assertEqual(result.size, (6, 8))
        self.assertEqual(result.getpixel((0, 2)), (*dark, 255))
        self.assertEqual(result.getpixel((1, 2)), (*WHITE, 255))
        self.assertEqual(result.getpixel((0, 0)), (0, 0, 0, 0))

    def test_mask_plugin_handles_complex_background_and_preserves_existing_transparency(self):
        src = Image.new("RGBA", (26, 20), "white")
        src.paste(INK, (0, 0, 10, 20))
        src.putpixel((16, 10), (0, 0, 0, 0))
        mask = Image.new("L", src.size)
        ImageDraw.Draw(mask).ellipse((10, 2, 22, 18), fill=255)
        mask.putpixel((16, 2), 120)

        def segmenter(image):
            self.assertEqual((image.mode, image.size), ("RGB", src.size))
            return mask

        result = normalize(src, src.size, [WHITE, INK], segmenter=segmenter, remove_bg=True)
        expected = np.asarray(mask) >= 128
        expected[10, 16] = False
        np.testing.assert_array_equal(np.asarray(result)[:, :, 3], expected * 255)
        self.assertEqual(result.getpixel((16, 4)), (*WHITE, 255))
        for bad in (Image.new("RGB", src.size), Image.new("L", (8, 8)), None):
            with self.assertRaises(ValueError):
                normalize(src, src.size, [INK], segmenter=lambda image: bad)

    def test_optional_segmenter_unavailable_falls_back_explicitly(self):
        src = Image.new("RGB", (32, 32), KEYS[0])
        ImageDraw.Draw(src).ellipse((8, 2, 24, 30), fill=WHITE)
        expected = normalize(src, src.size, [WHITE], remove_bg=True)
        warnings = []
        with patch.dict(sys.modules, {"rembg": None}):
            with self.assertWarnsRegex(RuntimeWarning, "回退"):
                result = normalize(src, src.size, [WHITE], segment=True)
            fallback = normalize(src, src.size, [WHITE], segment=True, on_warning=warnings.append)
        self.assertEqual(result.tobytes(), expected.tobytes())
        self.assertEqual(fallback.tobytes(), expected.tobytes())
        self.assertEqual(len(warnings), 1)
        self.assertIn("回退", warnings[0])

    def test_solid_square_and_hollow_frame_fail_only_for_foreground(self):
        for hollow in (False, True):
            src = Image.new("RGBA", (32, 32), "white")
            if hollow:
                src.paste((0, 0, 0, 0), (1, 1, 31, 31))
            normal = inspect_output(src, preview(src), [WHITE])
            self.assertTrue(normal["passed"])
            self.assertNotIn("cutout_warning", normal)
            qa = inspect_output(src, preview(src), [WHITE], require_cutout=True)
            self.assertTrue(qa["require_cutout"])
            self.assertTrue(qa["cutout_warning"])
            self.assertFalse(qa["passed"])
            self.assertEqual(qa["border_touch_ratio"], 1.0)
            self.assertEqual(qa["transparent_ratio"], 900 / 1024 if hollow else 0.0)

    def test_area_and_border_thresholds(self):
        src = Image.new("RGBA", (10, 10), "white")
        src.paste((0, 0, 0, 0), (0, 0, 10, 1))
        for n in (1, 2):
            src.putpixel((n, 1), (0, 0, 0, 0))
            qa = inspect_output(src, preview(src), [WHITE], require_cutout=True)
            self.assertEqual(qa["transparent_ratio"], (10+n)/100)
            self.assertEqual(qa["border_touch_ratio"], 26/36)
            self.assertEqual(qa["cutout_warning"], n == 1)
            self.assertEqual(qa["passed"], n == 2)

    def test_cli_flags_and_on_disk_recheck(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cut.png"
            palette = [(255, 255, 255)]
            src = Image.new("RGB", (32, 32), KEYS[1])
            ImageDraw.Draw(src).ellipse((7, 4, 24, 27), fill=WHITE)
            src.putpixel((1, 31), WHITE)
            cmd = [sys.executable, "-m", "studio.pixel_core", str(path), "--palette", "endesga32",
                   "--remove-bg", "--keep-main-component", "--require-cutout", "--trim"]
            for rc in (0, 1):
                if rc:
                    src.paste(WHITE, (6, 3, 26, 28))
                src.save(path)
                proc = subprocess.run(cmd, capture_output=True)
                self.assertEqual(proc.returncode, rc, proc.stderr)
                report = json.loads(path.with_suffix(".qa.json").read_text())
                qa = verify_files(path.with_suffix(".pixel.png"), path.with_suffix(".preview8x.png"),
                                  palette, require_cutout=True)
                self.assertEqual(report, dict(qa, palette="endesga32"))
                self.assertEqual(report["cutout_warning"], rc == 1)
                self.assertEqual(report["passed"], rc == 0)
