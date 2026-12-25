"""Build a portable, self-contained ZIP from a specific browser selection."""

import json
import tempfile
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from studio.pack_gen.service import PackError

from .runs import candidate, load_run, pixel_file, with_qa

SOURCE_FIELDS = ("index", "model", "prompt", "seed", "requested_seed",
                 "generation_seconds", "elapsed_seconds", "reference_path")


def pack(directory, selected, positions):
    spec, meta = load_run(directory)
    layout = spec["layout"]
    if set(selected) != set(layout["draw_order"]) or not set(positions).issubset(layout["positions"]):
        raise PackError("请为每个槽位各选一张候选图，并仅调整前景坐标")
    pack_id = f"{directory.name}_{uuid4().hex[:10]}"
    manifest = {
        "pack_id": pack_id, "run_id": directory.name, "prompt": spec["prompt"],
        "style": spec["style"], "perspective": spec["perspective"],
        "palette": spec["palette"], "palette_colors": spec["palette_colors"],
        "palette_path": "palette.json", "slots": {},
        "position_space": "bottom anchor in logical pixels from top left, +x right, +y down",
        "draw_order": layout["draw_order"],
    }
    if "grid_preset" in spec:
        manifest["grid_preset"] = spec["grid_preset"]
    output = directory / "export"
    if output.is_symlink():
        raise PackError("导出目录不能是符号链接")
    output.mkdir(exist_ok=True)
    destination = output / f"{pack_id}.zip"
    with tempfile.TemporaryDirectory(dir=output) as temp:
        archive = Path(temp) / destination.name
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as z:
            for slot in spec["slots"]:
                slot_id = slot["id"]
                entry = with_qa(directory, candidate(spec, meta, slot_id, selected[slot_id]))
                qa = entry["qa"]
                image = pixel_file(directory, entry)
                size = qa["logical_size"]
                with Image.open(image, formats=["PNG"]) as png:
                    if png.size != (size["width"], size["height"]):
                        raise PackError("候选尺寸与质检报告不符")
                    png.verify()
                if slot_id == layout["background"]:
                    position = qa["anchor"]
                else:
                    position = positions.get(slot_id, layout["positions"][slot_id])
                source = {k: entry.get(k) for k in SOURCE_FIELDS}
                source["provider"] = entry.get("provider", meta["provider"])
                path = f"assets/{slot_id}.pixel.png"
                manifest["slots"][slot_id] = {
                    "kind": slot["kind"], "label": slot["label"],
                    "description": slot.get("description", ""),
                    "path": path, "logical_size": size, "anchor": qa["anchor"],
                    "position": position, "source": source, "qa": qa,
                }
                if slot["kind"] == "character":
                    manifest["slots"][slot_id]["state"] = slot["state"]
                z.write(image, path)
            z.writestr("palette.json", json.dumps(spec["palette_colors"], indent=2))
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.replace(destination)
    return destination
