"""Rebuild the original pixel art and compile the accompanying score."""
from pathlib import Path
import random
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
rng = random.Random(7)
ink, blue, light, gold = '#14132d', '#28244a', '#fff7ce', '#ffbc58'


def landscape():
    im = Image.new('RGB', (240, 135))
    d = ImageDraw.Draw(im)
    box = d.rectangle
    for y, color in [(0, '#211d4f'), (16, '#332963'), (29, '#4c387d'),
                     (40, '#81509a'), (49, '#bd6193'), (56, '#fd8c84'),
                     (62, '#ffc188'), (72, '#5a4888')]:
        box((0, y, 239, 134), color)
    for _ in range(84):
        x, y = rng.randrange(240), rng.randrange(41)
        d.point((x, y), rng.choice([light, '#9385d0', '#ffbbab']))
    for x, y in [(19, 25), (90, 12), (151, 34), (216, 10), (66, 35)]:
        box((x-1, y, x+1, y), light)
        box((x, y-2, x, y+2), light)
    d.ellipse((109, 12, 133, 36), light)
    d.ellipse((116, 8, 135, 29), '#332963')
    for x, y in [(12, 40), (83, 51), (184, 39), (211, 47)]:
        for dx, dy, w in [(0, 0, 22), (5, -3, 14), (9, -6, 7), (26, 1, 7)]:
            box((x+dx, y+dy, x+dx+w, y+2), '#ee889e')
        box((x-6, y+3, x+12, y+3), '#ffbd99')
    for j, col in enumerate(['#894b80', '#523974', '#322858']):
        for x in range(-20, 255, 25):
            top = rng.randrange(44, 61) + j*6
            d.polygon([(x-32, 73), (x, top), (x+27, 73)], col)
    for _ in range(85):
        x, y = rng.randrange(240), rng.randint(74, 96)
        box((x, y, x+rng.randint(1, 12), y), rng.choice(['#81509a', '#41396f', '#9878ad']))
    for y in range(75, 95, 3):
        x = rng.randrange(108, 123)
        box((x, y, x+rng.randint(6, 19), y), '#ffbc98')
    for x in [6, 26, 228, 242]:
        for k in range(5):
            dx = 4 + 3*k
            y = 34 + 8*k + x%13
            d.polygon([(x-dx, y+16), (x, y), (x+dx, y+16)], ink)
    for x in range(0, 241, 20):
        box((x, 85, x+3, 101), blue)
        box((x, 85, x, 101), '#b75e78')
    box((0, 84, 239, 87), ink)
    box((0, 84, 239, 84), '#f4a277')
    for x in (33, 206):
        box((x-2, 60, x+2, 100), ink)
        box((x-5, 56, x+5, 69), ink)
        box((x-4, 57, x+4, 66), '#f27b52')
        box((x-3, 58, x+3, 65), gold)
        box((x-1, 58, x+1, 64), light)
        d.polygon([(x-7, 56), (x, 51), (x+7, 56)], ink)
        box((x-1, 50, x+1, 51), gold)
    for i in range(5):
        y = 100 + 7*i
        box((0, y, 239, y+6), ink)
        for x in range(-16*(i%2), 240, 32):
            box((x, y, x+30, y+5), ['#9c6080', '#774c77', '#5c406b', '#43325b', blue][i])
            box((x+1, y, x+29, y), '#cf8086' if i < 2 else '#805179')
            box((x+8, y+3, x+13, y+3), '#543868')
    im.save(HERE / 'art/night.png')


def cat(second, blink):
    im = Image.new('RGBA', (32, 36))
    d = ImageDraw.Draw(im)
    box = d.rectangle
    fur, shadow, scarf, fold = (('#a4d8e8', '#5884b6', '#fa6474', '#aa385f') if second
                                 else ('#ffbd66', '#dc7155', '#54e4cb', '#238c9c'))
    for x, y in [(7, 29), (4, 28), (2, 24-blink), (1, 21-blink)]:
        box((x, y, x+4, y+4), ink)
        box((x+1, y+1, x+3, y+3), shadow)
    for x in [10, 18]:
        box((x, 29, x+5, 35), ink)
        box((x+1, 31, x+4, 34), light)
    box((8, 18, 24, 31), ink)
    box((9, 19, 23, 30), shadow)
    box((12, 19, 22, 30), fur)
    box((15, 23, 20, 30), light)
    box((6, 22, 11, 28), ink)
    box((7, 23, 10, 27), fur)
    for x in [5, 20]:
        d.polygon([(x, 10), (x+1, 0), (x+3, 0), (x+9, 10)], ink)
        d.polygon([(x+1, 10), (x+2, 1), (x+8, 10)], fur)
        d.polygon([(x+2, 8), (x+3, 4), (x+6, 8)], '#ed8091')
    for i, col in [(0, ink), (1, shadow), (2, fur)]:
        d.rounded_rectangle((4+i, 5+i, 29-i, 21-i), radius=5-i, fill=col)
    box((14, 6, 15, 9), shadow)
    box((18, 6, 19, 8), shadow)
    box((14, 16, 24, 19), light)
    for x in [13, 23]:
        box((x, 14 if blink else 11, x+2, 15), ink)
        if not blink:
            d.point((x+1, 12), light)
    box((9, 16, 12, 17), '#fc8075')
    box((18, 16, 20, 16), ink)
    d.point((19, 17), ink)
    for x in [1, 27]:
        box((x, 15, x+4, 15), ink)
        box((x+1, 18, x+3, 18), ink)
    box((8, 21, 24, 24), ink)
    box((9, 21, 23, 23), fold)
    box((9, 21, 22, 22), scarf)
    box((5, 20-blink, 10, 22-blink), scarf)
    box((1, 18-blink, 6, 20-blink), fold)
    box((18, 22, 20, 24), gold)
    return im


def figures():
    for second, folder in enumerate(['art', 'atlas']):
        strip = Image.new('RGBA', (72 if second else 64, 36))
        for i in range(2):
            sprite = cat(second, i)
            strip.paste(sprite, ((2+36*i) if second else i*32, 0))
        strip.save(HERE / folder / 'walk.png')
        portrait = cat(second, 0).crop((0, 0, 32, 32))
        portrait.save(HERE / 'art' / f'face{second}.png')
    star = Image.new('RGBA', (11, 11))
    d = ImageDraw.Draw(star)
    d.polygon([(5, 0), (7, 3), (10, 5), (7, 7), (5, 10), (3, 7), (0, 5), (3, 3)], gold)
    d.rectangle((4, 4, 6, 6), light)
    star.save(HERE / 'art/star.png')


if __name__ == '__main__':
    landscape()
    figures()
    shutil.copyfile(ROOT / 'protocol/examples/builtin_apu/manifest.json', HERE / 'sound/manifest.json')
    subprocess.run([sys.executable, '-B', '-m', 'protocol', 'compile',
                    HERE / 'show.json', '--out', HERE / 'timeline.json'], cwd=ROOT, check=True)
