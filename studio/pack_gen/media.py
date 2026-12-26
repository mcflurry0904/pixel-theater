"""One disk-backed pixel certification path for generated, imported and exact PNGs."""

import hashlib
import io
import json
import re
import stat
import warnings
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageOps

from studio.pixel_core.core import PALETTES, SCALE, load_palette, normalize, tile_check, verify_files
from studio.style_pack import colors_for
from .service import PackError

MAX_IMAGE_BYTES = 24 * 1024 * 1024


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def local_file(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)) or not path.is_file():
        raise PackError("请使用普通本地文件，禁止符号链接")
    return path


def import_png(source):
    """Accept file.png or pack.zip!relative/path.png without extracting archives."""
    filename, sep, member = str(source).partition("!")
    path = local_file(filename)
    if not sep:
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise PackError("导入图片超过 24 MiB")
        return path.read_bytes()
    if ("\\" in member or any(p in ("", ".", "..") for p in member.split("/"))
            or not member.lower().endswith(".png")):
        raise PackError("素材包中的 PNG 路径不安全")
    try:
        with ZipFile(path) as z:
            entries = [e for e in z.infolist() if e.filename == member]
            if (len(entries) != 1 or entries[0].file_size > MAX_IMAGE_BYTES
                    or stat.S_IFMT(entries[0].external_attr >> 16) not in (0, stat.S_IFREG)):
                raise PackError("素材包内图片不存在、过大或不安全")
            return z.read(entries[0])
    except (BadZipFile, RuntimeError, OSError):
        raise PackError("无法读取素材 ZIP") from None


def save_raw(directory, name, content, *, only_png=False):
    if not re.fullmatch("[a-z0-9_]+", name) or (directory / "raw").is_symlink():
        raise PackError("不安全的原图路径")
    if len(content) > MAX_IMAGE_BYTES:
        raise PackError("原图超过 24 MiB")
    try:
        formats = ["PNG"] if only_png else ["PNG", "JPEG"]
        with Image.open(io.BytesIO(content), formats=formats) as image:
            if getattr(image, "n_frames", 1) != 1 or image.width * image.height > 16_777_216:
                raise ValueError
            suffix = ".png" if image.format == "PNG" else ".jpg"
            image.verify()
        with Image.open(io.BytesIO(content), formats=formats) as image:
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError, OverflowError):
        raise PackError("需要有效的单帧 PNG" if only_png else "原图必须是有效的单帧 PNG/JPEG") from None
    path = directory / "raw" / (name + suffix)
    with path.open("xb") as dest:
        dest.write(content)
    return path


def rgb_palette(spec):
    return [tuple(bytes.fromhex(c[1:])) for c in colors_for(spec["palette_colors"])]


def pixel_core(directory, raw, slot, palette):
    """Normalize ordinary inputs. Exact sources must pass as-is, including their alpha."""
    spec = palette if isinstance(palette, dict) else None
    colors = rgb_palette(spec) if spec else load_palette(palette)
    look = spec.get("style_pack", {}) if spec else {}
    name = spec["palette"] if spec else str(palette)
    size = tuple(slot["logical_size"])
    foreground = slot["kind"] not in ("background", "tile")
    remove_bg = slot.get("remove_bg", foreground)
    cutout = foreground and remove_bg
    notices = []

    def notify(message):
        notices.append(message)
        warnings.warn(message, RuntimeWarning, stacklevel=2)

    with Image.open(raw, formats=["PNG", "JPEG"]) as source:
        if slot.get("exact"):
            logical = source.convert("RGBA")
            if logical.size != size:
                raise PackError("逻辑图尺寸与来源不一致")
        else:
            # Pasting a trimmed, already small PNG should never stretch a 15×43
            # actor to 64×64. Retain native pixel density and still normalize it.
            if slot.get("imported") and slot.get("trim", foreground):
                ratio = min(1, size[0] / source.width, size[1] / source.height)
                size = tuple(max(1, round(n * ratio)) for n in source.size)
            logical = normalize(
                ImageOps.exif_transpose(source), size, colors,
                remove_bg=remove_bg, trim=slot.get("trim", foreground),
                keep_main_component=cutout and slot.get("keep_main_component", slot["kind"] in ("character", "prop", "icon")),
                segment=cutout and slot.get("segment", False), on_warning=notify,
                tolerance=look.get("bg_tolerance", 64), resample=look.get("resample", "nearest"),
                despeckle=look.get("despeckle", False), outline=look.get("outline") if foreground else None,
            )
    dest = directory / "candidates"
    if dest.is_symlink():
        raise PackError("候选目录不能为符号链接")
    dest.mkdir(exist_ok=True)
    paths = {k: dest / (raw.stem + suffix) for k, suffix in (
        ("pixel_path", ".pixel.png"), ("preview_path", ".preview8x.png"), ("qa_path", ".qa.json"))}
    with paths["pixel_path"].open("xb") as out:
        logical.save(out, format="PNG")
    preview = logical.resize((logical.width * SCALE, logical.height * SCALE), Image.Resampling.NEAREST)
    with paths["preview_path"].open("xb") as out:
        preview.save(out, format="PNG")
    del preview
    qa = verify_files(paths["pixel_path"], paths["preview_path"], colors, require_cutout=cutout)
    qa["palette"] = name if name in PALETTES else "palette.json"
    if slot["kind"] == "tile":
        qa["tile"] = tile_check(logical)
    with paths["qa_path"].open("x", encoding="utf-8") as out:
        json.dump(qa, out, ensure_ascii=False, indent=2)
    return {**{k: p.relative_to(directory).as_posix() for k, p in paths.items()},
            **({"warnings": notices} if notices else {}),
            "pixel_sha256": sha256(paths["pixel_path"].read_bytes()),
            "preview_sha256": sha256(paths["preview_path"].read_bytes()), "qa": qa}


def certify(directory, slot, spec, entry, content, exact_size=None, *, processor=pixel_core):
    raw = save_raw(directory, f"{slot['id']}_{entry['index']:02}", content,
                   only_png=entry["source_type"] not in ("generated", "resized"))
    entry.update(raw_path=raw.relative_to(directory).as_posix(), source_sha256=sha256(content))
    if entry["source_type"] == "imported":
        slot = dict(slot, imported=True)
    if exact_size is not None:
        slot = dict(slot, logical_size=exact_size, exact=True)
    entry.update(processor(directory, raw, slot, spec))
    if exact_size is not None and not entry["qa"]["passed"]:
        if entry["qa"].get("cutout_warning"):
            raise PackError("前景缺少透明轮廓或四边被占满，请先去背再保存")
        raise PackError("逻辑像素复检失败，请检查透明度、色板、Mixels 和空图")
    return entry
