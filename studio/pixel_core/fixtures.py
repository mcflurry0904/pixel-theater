"""Generate three imperfect inputs and compare them with actual CLI outputs."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


EXAMPLES = Path(__file__).resolve().parent / "examples"


def robot():
    # A translucent glow and antialiased outline around a rounded enamel badge.
    ink = "#192346"
    art = Image.new("RGBA", (320, 320))
    d = ImageDraw.Draw(art)
    d.line((160, 91, 195, 45), ink, 13)
    d.ellipse((174, 18, 218, 62), "#ff3976", ink, 9)
    d.ellipse((186, 29, 196, 39), "#ffffec")
    d.rounded_rectangle((18, 129, 301, 216), 21, "#ff9c18", ink, 12)
    d.rounded_rectangle((47, 75, 272, 277), 55, "#2977e9", ink, 12)
    d.rounded_rectangle((59, 86, 260, 247), 43, "#59caff")
    d.rounded_rectangle((77, 114, 242, 222), 35, ink)
    d.arc((66, 93, 136, 159), 180, 269, "#fbffff", 10)
    for x in (115, 205):
        d.rounded_rectangle((x-13, 135, x+13, 175), 10, "#fff5ec")
        d.rounded_rectangle((x-15, 185, x+15, 197), 5, "#ff71a8")
    d.arc((137, 152, 182, 194), 5, 175, "#fff5ec", 11)
    d.rounded_rectangle((134, 239, 186, 259), 10, ink)
    d.rectangle((145, 245, 174, 253), "#ffe62a")
    glow = Image.new("RGBA", art.size, "#6297ff")
    glow.putalpha(art.getchannel("A").filter(ImageFilter.GaussianBlur(10)).point(lambda x: x * 0.65))
    return Image.alpha_composite(glow, art).resize((256, 256), Image.Resampling.LANCZOS)


def fox():
    # The gradient is clipped to a solid silhouette and flattened onto a matte.
    size = (400, 400)
    paper, ink, cream = "#bde5de", "#3c2434", "#ffebc8"
    image = Image.new("RGB", size, paper)
    d = ImageDraw.Draw(image)
    mask = Image.new("L", size)
    shape = ImageDraw.Draw(mask)
    shape.ellipse((148, 151, 321, 370), 255)
    shape.polygon([(80, 178), (103, 146), (94, 28), (180, 86), (254, 86),
                   (338, 28), (330, 143), (353, 178), (323, 175), (336, 200),
                   (217, 257), (96, 200), (110, 176)], 255)
    ramp = np.linspace([255, 194, 58], [180, 28, 66], size[1])
    gradient = Image.fromarray(np.repeat(ramp[:, None, :], size[0], axis=1).astype("uint8"))
    image.paste(ink, (0, 0, *size), mask.filter(ImageFilter.MaxFilter(17)))
    image.paste(gradient, mask=mask)
    d.ellipse((184, 206, 286, 361), cream)
    for sign in (-1, 1):
        def side(points):
            return [(217 + sign * x, y) for x, y in points]
        d.polygon(side([(68, 100), (111, 54), (104, 132)]), ink)
        d.polygon(side([(83, 106), (102, 81), (96, 120)]), "#f77579")
        d.polygon(side([(0, 251), (114, 198), (78, 191), (96, 178),
                        (41, 189), (0, 221)]), cream)
        d.line(side([(34, 170), (53, 153), (72, 165)]), ink, 11)
        d.line(side([(58, 274), (58, 356)]), ink, 9)
    d.polygon([(196, 204), (238, 204), (217, 225)], ink)
    d.polygon([(216, 114), (234, 136), (216, 158), (198, 136)], "#ffdf70")
    # Curved tail with a pointed, pale tip.
    tail = [(40, 169), (99, 226), (144, 265), (221, 289), (259, 318),
            (281, 361), (186, 376), (112, 365), (60, 331), (34, 284), (28, 222)]
    d.polygon(tail, "#f57825")
    d.polygon(tail[:3] + [(91, 246), (109, 282), (67, 262), (65, 300)] + tail[-3:], cream)
    d.line(tail + tail[:1], ink, 11, joint="curve")
    return image.resize((300, 300), Image.Resampling.LANCZOS)


def lighthouse():
    w, h = 391, 233
    rng = np.random.default_rng(721)
    sky = np.linspace([19, 46, 30], [144, 169, 66], 161)
    sea = np.linspace([85, 135, 61], [18, 52, 39], h - 161)
    scene = np.concatenate((sky, sea))
    image = Image.fromarray(np.repeat(scene[:, None, :], w, axis=1).astype("uint8"))
    d = ImageDraw.Draw(image)
    dark, medium, light = "#0b2520", "#396143", "#f7ed99"
    d.ellipse((256, 25, 356, 125), light)
    d.polygon([(0, 150), (54, 113), (118, 150), (180, 117), (229, 143),
               (313, 91), (390, 140), (390, 167), (0, 167)], medium)
    d.polygon([(0, 122), (36, 143), (90, 131), (128, 155), (205, 161),
               (250, 142), (298, 158), (390, 123), (390, 171), (0, 171)], dark)
    d.polygon([(113, 65), (240, 37), (240, 100), (113, 78)], "#e4db65")
    d.polygon([(70, 161), (84, 82), (118, 82), (132, 161)], dark)
    d.polygon([(80, 158), (91, 88), (111, 88), (122, 158)], light)
    d.polygon([(84, 113), (116, 98), (119, 119), (81, 134)], medium)
    d.rectangle((77, 56, 124, 88), dark)
    d.rectangle((88, 63, 116, 77), light)
    d.polygon([(67, 57), (101, 29), (135, 57)], dark)
    d.polygon([(0, 135), (44, 157), (129, 148), (186, 177),
               (125, 203), (0, 218)], dark)
    for _ in range(47):
        x, y = rng.integers([160, 173], [w, h])
        d.line((x, y, x + rng.integers(8, 47), y), light if 264 < x < 333 else medium, 4)
    noise = rng.normal(0, 9, (h, w, 3))
    return Image.fromarray(np.clip(np.asarray(image) + noise, 0, 255).astype("uint8"))


def compare(source, preview, report, path):
    width, height = 416, 336
    sheet = Image.new("RGB", (width * 2 + 48, height + 76), "#192134")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    size = report["logical_size"]
    palette = report["palette"]
    labels = [f"INPUT    {source.width} x {source.height}",
              f"8x    {size['width']} x {size['height']}    /    {palette.upper()}"]
    for x, art, label in zip((16, width + 32), (source, preview), labels):
        draw.text((x, 18), label, font=font, fill="#e9f3fc")
        for y in range(0, height, 16):
            for dx in range(0, width, 16):
                fill = "#dce2ed" if (dx + y) % 32 else "#cbd3e2"
                draw.rectangle((x + dx, y + 54, x + dx + 15, y + 69), fill)
        rgba = art.convert("RGBA")
        sheet.paste(rgba, (x + (width - art.width) // 2, 54 + (height - art.height) // 2), rgba)
    sheet.save(path)


def main():
    EXAMPLES.mkdir(exist_ok=True)
    robot().save(EXAMPLES / "robot.png")
    fox().save(EXAMPLES / "fox.png")
    lighthouse().save(EXAMPLES / "lighthouse.jpg", quality=67)
    for filename, options in [
        ("robot.png", ["--width", "32", "--height", "32", "--palette", "pico8"]),
        ("fox.png", ["--max-side", "40", "--palette", "endesga32", "--remove-bg", "--trim"]),
        ("lighthouse.jpg", ["--max-side", "48", "--palette", "gameboy4"]),
    ]:
        path = EXAMPLES / filename
        subprocess.run([sys.executable, "-m", "studio.pixel_core", str(path), *options],
                       check=True, cwd=EXAMPLES.parents[2])
        report = json.loads(path.with_suffix(".qa.json").read_text(encoding="utf-8"))
        with Image.open(path) as source, Image.open(path.with_suffix(".preview8x.png")) as preview:
            compare(source, preview, report, path.with_suffix(".compare.png"))


if __name__ == "__main__":
    main()
