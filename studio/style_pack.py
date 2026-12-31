"""Style contract shared by the factory and inventory. No HTTP or DB imports."""

import hashlib
import re
from dataclasses import asdict, dataclass

from studio.pixel_core.palettes import PALETTES, load_palette

KINDS = ("background", "character", "prop", "vfx", "overlay", "icon", "ui", "tile")
VIEWS = {"side_view": "orthographic side view", "top_down": "orthographic top-down view"}
DEFAULT_GRID = "crisp"
GRID_PRESETS = {
    "retro": dict(zip(KINDS, [(160, 90), (28, 28), (12, 12), (32, 32), (160, 90),
                              (16, 16), (64, 24), (16, 16)])),
    "crisp": dict(zip(KINDS, [(240, 135), (40, 40), (16, 16), (48, 48), (240, 135),
                              (32, 32), (96, 32), (32, 32)])),
}


def colors_for(value):
    """Untrusted documents may name a built-in or embed colors, never a server file."""
    if isinstance(value, str) and value in PALETTES:
        return ["#" + bytes(rgb).hex() for rgb in load_palette(value)]
    if (not isinstance(value, list) or not value
            or any(not isinstance(c, str) or not re.fullmatch(r"#?[a-fA-F0-9]{6}", c) for c in value)):
        raise ValueError("色板须为内置名或十六进制 RGB 数组")
    return list(dict.fromkeys("#" + c.lstrip("#").lower() for c in value))


def palette_id(palette, colors):
    """Same RGB set yields the same id regardless of spelling, order or file name."""
    canonical = sorted(colors_for(colors))
    if isinstance(palette, str) and palette in PALETTES:
        if canonical != sorted(colors_for(palette)):
            raise ValueError("内置色板名与颜色快照不一致")
        return palette
    raw = b"".join(bytes.fromhex(c[1:]) for c in canonical)
    return "custom_" + hashlib.sha256(raw).hexdigest()[:8]


@dataclass(frozen=True)
class StylePack:
    palette: str | list[str] = "endesga32"
    perspective: str = "side_view"
    grid_preset: str = DEFAULT_GRID
    resample: str = "nearest"
    despeckle: bool = False
    outline: str | None = None
    bg_tolerance: int = 64

    def __post_init__(self):
        if len(colors_for(self.palette)) > 256:
            raise ValueError("新订单色板最多 256 色")
        if self.perspective not in tuple(VIEWS) or self.grid_preset not in tuple(GRID_PRESETS):
            raise ValueError("不支持的视角或网格档位")
        if self.resample not in ("nearest", "center", "mode") or type(self.despeckle) is not bool:
            raise ValueError("不支持的采样或去噪选项")
        if self.outline not in (None, "auto") and (not isinstance(self.outline, str)
                                                  or not re.fullmatch(r"#?[0-9a-fA-F]{6}", self.outline)):
            raise ValueError("描边颜色必须为 auto 或十六进制 RGB")
        if type(self.bg_tolerance) is not int or not 0 <= self.bg_tolerance <= 255:
            raise ValueError("去背容差应在 0 到 255 之间")

    @classmethod
    def parse(cls, data):
        if isinstance(data, cls):
            return data
        if isinstance(data, str):
            return cls(grid_preset=data)
        if not isinstance(data, dict):
            raise ValueError("Style Pack 必须是预设名或 JSON 对象")
        try:
            return cls(**data)
        except TypeError:
            raise ValueError("Style Pack 字段不正确") from None

    @property
    def colors(self):
        return colors_for(self.palette)

    @property
    def palette_id(self):
        return palette_id(self.palette if isinstance(self.palette, str) else "custom", self.colors)

    def snapshot(self):
        return asdict(self)
