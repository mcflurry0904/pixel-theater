"""Local run directories, Phase 1 invocation, and anchor-based composition."""

import io
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PIL import Image

from studio.pixel_core.core import PALETTES, SCALE, load_palette

from .planner import DEFAULT_GRID, plan, planner_model
from .providers import PROVIDERS, ImageRequest
from .service import PackError, required
from .slots import layout_for

STUDIO = Path(__file__).resolve().parents[1]


def write_json(path, document):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


def elapsed(start):
    return round(monotonic() - start, 3)


def save_raw(directory, name, content):
    try:
        with Image.open(io.BytesIO(content), formats=["PNG", "JPEG"]) as image:
            suffix = ".png" if image.format == "PNG" else ".jpg"
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PackError(f"{name} 生图接口没有返回可解码的 PNG/JPEG") from None
    path = directory / "raw" / (name + suffix)
    path.write_bytes(content)
    return path


def pixel_core(directory, raw, slot, palette):
    w, h = slot["logical_size"]
    command = [
        sys.executable, "-m", "studio.pixel_core", str(raw), "-o", str(directory / "candidates"),
        "--width", str(w), "--height", str(h), "--palette", palette,
    ]
    if slot["kind"] != "background":
        # The sprite prompts require white mattes and dark outlines. Include
        # pale, border-connected contact shadows so they don't shift the feet.
        command.extend(["--remove-bg", "--bg-tolerance", "64", "--trim"])
    proc = subprocess.run(command, cwd=STUDIO.parent, capture_output=True, text=True)
    prefix = Path("candidates") / raw.stem
    qa_path = prefix.with_suffix(".qa.json")
    # Phase 1 also exits 1 for a completed check that fails QA.
    if proc.returncode not in (0, 1) or not (directory / qa_path).is_file():
        raise PackError(f"pixel_core 处理 {raw.name} 失败，{proc.stderr.strip()}")
    qa = json.loads((directory / qa_path).read_text(encoding="utf-8"))
    if qa["passed"] != (proc.returncode == 0):
        raise PackError(f"{raw.name} 的 QA 与 pixel_core 退出码不符")
    return {"pixel_path": prefix.with_suffix(".pixel.png").as_posix(),
            "preview_path": prefix.with_suffix(".preview8x.png").as_posix(),
            "qa_path": qa_path.as_posix(), "qa": qa}


def composite(directory, selected, layout):
    """Show both poses at the same scale, keeping all four sprites on one baseline."""
    with Image.open(directory / selected[layout["background"]]["pixel_path"]) as image:
        scene = image.convert("RGBA")
    for key in layout["draw_order"][1:]:
        entry = selected[key]
        point = layout["positions"][key]
        anchor = entry["qa"]["anchor"]
        x = round(point["x"] - anchor["x"])
        y = round(point["y"] - anchor["y"])
        with Image.open(directory / entry["pixel_path"]) as sprite:
            left, top = max(0, -x), max(0, -y)
            right, bottom = min(sprite.width, scene.width - x), min(sprite.height, scene.height - y)
            if left < right and top < bottom:
                scene.alpha_composite(sprite, dest=(x + left, y + top),
                                      source=(left, top, right, bottom))
    preview = scene.resize((scene.width * SCALE, scene.height * SCALE), Image.Resampling.NEAREST)
    preview.save(directory / "composite_preview8x.png")


def generate_candidates(directory, spec, provider, palette, meta, layout):
    selected = {}
    for slot in spec["slots"]:
        key = slot["id"]
        reference = None
        prompt = slot["prompt"]
        if key == layout["reaction"] and provider.supports_reference and layout["idle"] in selected:
            reference = directory / selected[layout["idle"]]["raw_path"]
            prompt = "Preserve the reference character's exact identity and outfit. Change the pose. " + prompt
        for index in range(1, spec["candidates"] + 1):
            name = f"{key}_{index:02d}"
            seed = (meta["base_seed"] + len(meta["candidates"])) % (2 ** 31)
            entry = {
                "slot": key, "index": index, "provider": meta["provider"],
                "prompt": prompt, "requested_seed": seed,
                "reference_path": reference.relative_to(directory).as_posix() if reference else None,
            }
            meta["candidates"].append(entry)
            print(f"{name}  {meta['provider']}", flush=True)
            start = monotonic()
            try:
                result = provider.generate(ImageRequest(prompt, tuple(slot["logical_size"]), seed, reference))
                entry.update(model=result.model, seed=result.seed, generation_seconds=elapsed(start))
                raw = save_raw(directory, name, result.content)
                entry["raw_path"] = raw.relative_to(directory).as_posix()
                entry.update(pixel_core(directory, raw, slot, palette))
                if entry["qa"]["passed"]:
                    selected.setdefault(key, entry)
                print("  QA", "PASS" if entry["qa"]["passed"] else "FAIL", flush=True)
            finally:
                entry["elapsed_seconds"] = elapsed(start)
                write_json(directory / "run-meta.json", meta)
    missing = [slot["id"] for slot in spec["slots"] if slot["id"] not in selected]
    if missing:
        raise PackError("以下槽位无合格候选，无法合成预览：" + ", ".join(missing))
    return selected


def run(args, client, runs=STUDIO / "runs"):
    start = monotonic()
    required("VOLCENGINE_API_KEY")
    provider = PROVIDERS[args.provider](client)
    colors = ["#" + bytes(rgb).hex() for rgb in load_palette(args.palette)]
    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    directory = runs.resolve() / run_id
    directory.mkdir(parents=True)
    print(directory, flush=True)
    meta = {
        "run_id": run_id, "started_at": now.isoformat(), "status": "running",
        "provider": args.provider, "planner_model": planner_model(), "prompt": args.prompt,
        "base_seed": args.seed, "candidates": [],
    }
    try:
        palette = args.palette
        if palette not in PALETTES:
            write_json(directory / "palette.json", colors)
            palette = str(directory / "palette.json")
        planning = monotonic()
        spec = plan(client, args.prompt, args.perspective, Path(palette).name, colors,
                    args.candidates, getattr(args, "grid_preset", DEFAULT_GRID))
        meta["planning_seconds"] = elapsed(planning)
        write_json(directory / "pack-spec.json", spec)
        (directory / "raw").mkdir()
        (directory / "candidates").mkdir()
        layout = layout_for(spec)
        selected = generate_candidates(directory, spec, provider, palette, meta, layout)
        composite(directory, selected, layout)
        meta["selected"] = {k: v["pixel_path"] for k, v in selected.items()}
        meta["composite_path"] = "composite_preview8x.png"
        meta["status"] = "completed"
        print(directory / meta["composite_path"])
        return directory
    except (PackError, OSError, ValueError) as exc:
        meta.update(status="failed", error=str(exc))
        raise
    finally:
        meta["elapsed_seconds"] = elapsed(start)
        write_json(directory / "run-meta.json", meta)
