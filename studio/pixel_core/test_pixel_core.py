import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .core import grid_size, inspect_output, load_palette, normalize, uneven_runs


def preview(image):
    return image.resize((8 * image.width, 8 * image.height), Image.Resampling.NEAREST)


class PipelineTests(unittest.TestCase):
    def test_grid_size(self):
        self.assertEqual(grid_size((391, 233), max_side=48), (48, 29))
        self.assertEqual(grid_size((8, 64)), (4, 32))
        self.assertEqual(grid_size((100, 1), width=2), (2, 1))
        self.assertEqual(grid_size((5, 2), height=7), (18, 7))
        self.assertEqual(grid_size((5, 2), 32, 32), (32, 32))

    def test_hard_alpha_and_palette_tie(self):
        source = Image.new("RGBA", (6, 1))
        source.putdata([(1, 1, 1, a) for a in (0, 1, 127, 128, 254, 255)])
        palette = [(2, 2, 2), (0, 0, 0)]
        result = normalize(source, source.size, palette)
        self.assertEqual(list(result.tobytes()), [0] * 12 + [2, 2, 2, 255] * 3)
        self.assertEqual(inspect_output(result, preview(result), palette)["unique_colors"]["count"], 1)

    def test_resampling_never_retains_or_blends_rgb_from_transparent_pixels(self):
        source = Image.new("RGBA", (48, 32), (255, 0, 255, 127))
        source.paste((255, 255, 255, 128), (24, 0, 48, 32))
        expected = Image.new("RGBA", (6, 4))
        expected.paste("white", (3, 0, 6, 4))
        for mode in ("nearest", "center", "mode"):
            with self.subTest(mode=mode):
                result = normalize(source, expected.size, [(255, 0, 255), (255, 255, 255)], resample=mode)
                self.assertEqual(result.tobytes(), expected.tobytes())

    def test_matte_uses_connectivity_and_anchor_uses_visible_bounds(self):
        source = Image.new("RGB", (12, 10), "#ffffff")
        source.putpixel((1, 1), (252, 250, 248))
        ImageDraw.Draw(source).rectangle((2, 3, 6, 8), outline="black")
        palette = [(0, 0, 0), (255, 255, 255)]
        for trim, size, anchor in [(False, (12, 10), (4.5, 9)), (True, (5, 6), (2.5, 6))]:
            result = normalize(source, source.size, palette, remove_bg=True, trim=trim)
            self.assertEqual(result.size, size)
            self.assertEqual(result.getpixel((4, 5) if not trim else (2, 2)), (255, 255, 255, 255))
            self.assertEqual(np.count_nonzero(np.asarray(result)[:, :, 3]), 30)
            report = inspect_output(result, preview(result), palette)
            self.assertEqual(report["anchor"], dict(zip(("x", "y"), anchor)))

    def test_four_pixel_white_halo_preserves_enclosed_highlight(self):
        white, halo, ink = (255, 255, 255), (202, 200, 211), (29, 43, 83)
        source = Image.new("RGB", (48, 48), white)
        draw = ImageDraw.Draw(source)
        draw.rectangle((8, 8, 39, 39), fill=halo)
        draw.rectangle((12, 12, 35, 35), fill=ink)
        draw.rectangle((13, 13, 17, 17), fill=white)
        result = normalize(source, source.size, [white, halo, ink], remove_bg=True)
        expected = np.zeros((48, 48, 4), dtype=np.uint8)
        expected[12:36, 12:36] = (*ink, 255)
        expected[13:18, 13:18] = (*white, 255)
        np.testing.assert_array_equal(np.asarray(result), expected)

    def test_retained_edge_unmixed_before_quantization(self):
        ink, blend = (15, 15, 55), (87, 87, 115)  # 70% ink on white
        source = Image.new("RGBA", (16, 16), "white")
        draw = ImageDraw.Draw(source)
        draw.rectangle((3, 3, 12, 12), fill=(*blend, 191))
        draw.rectangle((4, 4, 11, 11), fill=ink)
        result = normalize(source, source.size, [ink, blend], remove_bg=True, trim=True)
        self.assertEqual(result.size, (10, 10))
        self.assertEqual(result.getcolors(), [(100, (*ink, 255))])

    def test_four_pixel_halo_on_diagonal_edges(self):
        white, halo, ink = (255, 255, 255), (198, 198, 198), (34, 28, 57)
        source = Image.new("RGB", (80, 80), white)
        draw = ImageDraw.Draw(source)
        draw.ellipse((8, 8, 71, 71), fill=halo)
        draw.ellipse((12, 12, 67, 67), fill=ink)
        original_ink = np.all(np.asarray(source) == ink, axis=2)
        result = normalize(source, source.size, [white, halo, ink], remove_bg=True)
        np.testing.assert_array_equal(np.asarray(result)[:, :, 3] == 255, original_ink)

    def test_failed_overwrite_invalidates_old_qa(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "sprite.png"
            Image.new("RGB", (8, 8), "black").save(source)
            cmd = [sys.executable, "-m", "studio.pixel_core", str(source)]
            report = source.with_suffix(".qa.json")
            for target in (".pixel.png", ".preview8x.png"):
                with self.subTest(target=target):
                    subprocess.run(cmd, check=True, capture_output=True)
                    self.assertTrue(json.loads(report.read_text())["passed"])
                    blocked = source.with_suffix(target)
                    blocked.unlink()
                    blocked.mkdir()
                    failure = subprocess.run(cmd, capture_output=True)
                    self.assertNotEqual(failure.returncode, 0)
                    self.assertFalse(report.exists())
                    blocked.rmdir()

    def test_invalid_palette(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom.json"
            for data in ([], {}, [123456], ["#f00"], ["#00zz00"], ["12345678"]):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    load_palette(str(path))

    def test_cli_reproducible_custom_palette_and_nearest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "test.v1.png"
            palette = folder / "colors.json"
            palette.write_text('["#ffffff", "000000"]')
            source = Image.new("RGB", (4, 2), "white")
            source.putpixel((1, 1), (0, 0, 0))
            source.save(path)
            out = folder / "results"
            command = [sys.executable, "-m", "studio.pixel_core", str(path), "--palette",
                       str(palette), "--width", "2", "-o", str(out)]
            def run():
                subprocess.run(command, check=True, capture_output=True)
                return {p.name: p.read_bytes() for p in out.iterdir()}

            files = run()
            self.assertEqual(files, run())
            self.assertEqual(set(files), {"test.v1.pixel.png", "test.v1.preview8x.png", "test.v1.qa.json"})
            self.assertTrue(json.loads(files["test.v1.qa.json"])["passed"])
            with Image.open(out / "test.v1.pixel.png") as image:
                self.assertEqual(image.tobytes(), bytes([0, 0, 0, 255] + [255] * 4))


class QualityTests(unittest.TestCase):
    palette = [(0, 0, 0), (255, 255, 255)]

    def test_empty_image(self):
        empty = Image.new("RGBA", (3, 3))
        result = normalize(empty, empty.size, self.palette, remove_bg=True, trim=True)
        report = inspect_output(result, preview(result), self.palette)
        self.assertIsNone(report["anchor"])
        self.assertFalse(report["passed"])

    def test_corrupt_preview(self):
        image = Image.new("RGBA", (4, 5), "black")
        broken = preview(image)
        broken.putpixel((31, 39), (255, 255, 255, 255))
        for invalid in (broken, image):
            report = inspect_output(image, invalid, self.palette)
            self.assertFalse(report["preview_exact_8x"])
            self.assertTrue(report["mixels_warning"])
            self.assertFalse(report["passed"])

    def test_palette_and_alpha_fail_independently(self):
        for color in [(255, 0, 0, 255), (0, 0, 0, 254)]:
            image = Image.new("RGBA", (2, 1), "black")
            image.putpixel((0, 0), color)
            report = inspect_output(image, preview(image), self.palette)
            self.assertEqual(report["semi_transparent_pixels"], int(color[3] == 254))
            self.assertEqual(report["unique_colors"]["all_in_palette"], color[0] == 0)
            self.assertFalse(report["passed"])

    def test_mixels_noninteger_vs_integer_upscale(self):
        source = Image.new("RGBA", (8, 8), "white")
        for i in range(8):
            source.putpixel((i, i), (0, 0, 0, 255))
        for size, warning in [((20, 8), True), ((8, 20), True), ((16, 16), False)]:
            image = source.resize(size, Image.Resampling.NEAREST)
            report = inspect_output(image, preview(image), self.palette)
            self.assertEqual(report["mixels_warning"], warning)
            self.assertNotEqual(report["passed"], warning)

    def test_local_mixels_and_uniform_grids_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "patches.png"
            for scales in ((1, 2, 3), (1, 1, 1), (2, 2, 2), (3, 3, 3)):
                with self.subTest(scales=scales):
                    image = Image.new("RGBA", (48, 24), "#1d2b53")
                    draw = ImageDraw.Draw(image)
                    for (x, y), pitch in zip(((1, 3), (18, 8), (34, 1)), scales):
                        for row in range(4):
                            for col in range(4):
                                left, top = x + col * pitch, y + row * pitch
                                draw.rectangle((left, top, left + pitch - 1, top + pitch - 1),
                                               fill="white" if (row + col) % 2 else "black")
                    pixels = np.asarray(image)
                    self.assertFalse(uneven_runs(pixels) or uneven_runs(pixels.swapaxes(0, 1)))
                    image.save(path)
                    proc = subprocess.run([sys.executable, "-m", "studio.pixel_core", str(path),
                                           "--max-side", "48"], capture_output=True)
                    report = json.loads(path.with_suffix(".qa.json").read_text())
                    mixed = len(set(scales)) > 1
                    self.assertEqual(report["mixels_warning"], mixed)
                    self.assertEqual(report["passed"], not mixed)
                    self.assertEqual(proc.returncode, 1 if mixed else 0)

    def test_separated_mixed_cells_on_common_background(self):
        image = Image.new("RGBA", (32, 32), "white")
        draw = ImageDraw.Draw(image)
        for i in (1, 2, 3):
            x = 6 * i
            draw.rectangle((x, x, x + i - 1, x + i - 1), fill="black")
        report = inspect_output(image, preview(image), self.palette)
        self.assertTrue(report["mixels_warning"])
        self.assertFalse(report["passed"])

    def test_saved_examples(self):
        directory = Path(__file__).with_name("examples")
        for name, spec, size in (("robot", "pico8", (32, 32)), ("fox", "endesga32", (34, 36)),
                                 ("lighthouse", "gameboy4", (48, 29))):
            with self.subTest(name=name), Image.open(directory / f"{name}.pixel.png") as image, \
                    Image.open(directory / f"{name}.preview8x.png") as enlarged:
                self.assertEqual(image.size, size)
                source = directory / (name + (".jpg" if name == "lighthouse" else ".png"))
                with Image.open(source) as raw:
                    grid = (40, 40) if name == "fox" else size
                    actual = normalize(raw, grid, load_palette(spec), remove_bg=name == "fox", trim=name == "fox")
                self.assertEqual(actual.tobytes(), image.tobytes())
                self.assertEqual(enlarged.tobytes(), preview(image).tobytes())
                report = inspect_output(image, enlarged, load_palette(spec))
                self.assertTrue(report["passed"])
                self.assertEqual(dict(report, palette=spec),
                                 json.loads((directory / f"{name}.qa.json").read_text()))


def load_tests(loader, tests, pattern):
    from . import craft_tests, cutout_tests
    for module in (craft_tests, cutout_tests):
        tests.addTests(loader.loadTestsFromModule(module))
    return tests


if __name__ == "__main__":
    unittest.main()
