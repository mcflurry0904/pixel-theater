"""Optional library boundary. No database dependencies on the local production path."""

from studio.style_pack import GRID_PRESETS, palette_id
from .media import sha256
from .service import PackError


def _library():
    try:
        from studio import asset_lib
    except ImportError:
        raise PackError("查库复用需要安装 studio.asset_lib 及其依赖") from None
    return asset_lib


def criteria(spec, slot):
    grid = spec.get("grid_preset")
    if not grid:
        sizes = {tuple(s["logical_size"]) for s in spec["slots"] if s["kind"] == "background"}
        grid = next((k for k, v in GRID_PRESETS.items() if sizes == {v["background"]}), "retro")
    return dict(palette=palette_id(spec["palette"], spec["palette_colors"]), kind=slot["kind"],
                perspective=spec["perspective"], grid_preset=grid)


def fits(slot, record):
    size = [record["logical_w"], record["logical_h"]]
    if slot.get("trim", slot["kind"] in ("character", "prop")):
        return all(n <= limit for n, limit in zip(size, slot["logical_size"]))
    return size == slot["logical_size"]


def lookup(spec, slot, threshold, limit):
    asset_lib = _library()
    if not asset_lib.is_configured():
        raise PackError("资产库未配置，无法启用先查库复用")
    # Matching the ingestion template also makes an identical reorder a strong hit.
    query = asset_lib.semantic_text(spec, slot["id"], slot)[:4096]
    results = asset_lib.search(query, **criteria(spec, slot), top_k=max(limit, 10))
    return [r for r in results if r["similarity"] >= threshold and fits(slot, r)
            and (slot.get("state") is None or slot["state"] == r.get("state"))][:limit]


def pull(spec, slot, asset_id):
    asset_lib = _library()
    record, data = asset_lib.read_asset(asset_id)
    wanted = criteria(spec, slot)
    fingerprint = wanted.pop("palette")
    if (record["palette_id"] != fingerprint or any(record[k] != v for k, v in wanted.items())
            or (slot.get("state") and slot["state"] != record.get("state"))
            or not fits(slot, record)):
        raise PackError("库中素材与当前槽位的色板、网格、视角、类型、状态或尺寸不匹配")
    if sha256(data) != record["sha256"]:
        raise asset_lib.LibraryError("资产 SHA-256 校验失败")
    return data, (record["logical_w"], record["logical_h"])
