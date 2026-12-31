"""Built-in pixel palettes and JSON palette loading (stdlib only)."""

import json
import re
from pathlib import Path

PALETTES = {
    "pico8": """
        000000 1d2b53 7e2553 008751 ab5236 5f574f c2c3c7 fff1e8
        ff004d ffa300 ffec27 00e436 29adff 83769c ff77a8 ffccaa
    """,
    "endesga32": """
        be4a2f d77643 ead4aa e4a672 b86f50 733e39 3e2731 a22633
        e43b44 f77622 feae34 fee761 63c74d 3e8948 265c42 193c3e
        124e89 0099db 2ce8f5 ffffff c0cbdc 8b9bb4 5a6988 3a4466
        262b44 181425 ff0044 68386c b55088 f6757a e8b796 c28569
    """,
    "gameboy4": "0f380f 306230 8bac0f 9bbc0f",
}


def has_link(path):
    path = Path(path)
    return any(p.is_symlink() for p in (path, *path.parents))


def load_palette(spec: str) -> list[tuple[int, int, int]]:
    if spec in PALETTES:
        colors = PALETTES[spec].split()
    else:
        if has_link(spec):
            raise ValueError("自定义色板不能是符号链接")
        colors = json.loads(Path(spec).read_text(encoding="utf-8"))
    if not isinstance(colors, list) or not colors:
        raise ValueError("palette must be a non-empty JSON array")
    result = []
    for color in colors:
        if not isinstance(color, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", color):
            raise ValueError(f"expected #RRGGBB, got {color!r}")
        result.append(tuple(bytes.fromhex(color.lstrip("#"))))
    return list(dict.fromkeys(result))
