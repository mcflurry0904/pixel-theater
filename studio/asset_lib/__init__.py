"""Local asset library API. No database or S3 client is created at import time."""

import hashlib
import json
import re

from studio.pixel_core.palettes import PALETTES
from studio.style_pack import GRID_PRESETS, KINDS, VIEWS

from . import database, storage
from .archive import read_pack, semantic_text
from .embeddings import EmbeddingProvider, dimensions, get_provider, validate_vectors
from .errors import LibraryError, ValidationError

__all__ = ["EmbeddingProvider", "LibraryError", "ValidationError", "commit", "init_db",
           "is_configured", "read_asset", "read_pack", "search", "semantic_text"]


def is_configured() -> bool:
    """Configuration only. This check never probes the network or runs inference."""
    try:
        database.dsn()
        storage.configuration()
        get_provider()
        return True
    except LibraryError:
        return False


def init_db() -> dict:
    size = dimensions()
    database.initialize(size)
    return {"initialized": True, "dimensions": size}


def _fingerprint(manifest, assets, model):
    # Phase 3 assigns a new pack_id to every export, even for unchanged selections.
    # The derived palette ID must not change an existing Phase 3 content hash.
    data = {
        "manifest": {k: v for k, v in manifest.items() if k not in ("pack_id", "palette_id")},
        "files": {a["slot_id"]: a["sha256"] for a in assets},
        "embedding_model": model,
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def commit(path) -> dict:
    manifest, assets = read_pack(path)
    database.dsn()
    storage.configuration()
    provider = get_provider()
    digest = _fingerprint(manifest, assets, provider.model_id)
    found = database.existing(manifest["pack_id"], digest, provider.dimensions)
    if found:
        return {"pack_id": found, "assets": len(assets), "uploaded": 0, "created": False}

    # Limit each inference request, while still publishing the entire order atomically.
    for start in range(0, len(assets), 16):
        batch = assets[start:start + 16]
        texts = [a["semantic_text"] for a in batch]
        vectors = validate_vectors(provider.embed(texts), len(texts), provider.dimensions)
        for asset, vector in zip(batch, vectors):
            asset["embedding"] = vector
    uploaded = storage.upload(assets)
    pack_id, created = database.save(manifest, digest, assets, provider.model_id)
    return {"pack_id": pack_id, "assets": len(assets), "uploaded": uploaded, "created": created}


def read_asset(asset_id: int) -> tuple[dict, bytes]:
    """Resolve only a database ID, then verify the immutable PNG from S3."""
    if type(asset_id) is not int or not 1 <= asset_id <= 2**63 - 1:
        raise ValidationError("资产 ID 必须是有效的正整数")
    record = database.asset(asset_id)
    png = storage.download(record["s3_key"], record["sha256"])
    return record, png


def search(query: str, *, palette: str, perspective: str, grid_preset: str,
           kind: str | None = None, top_k: int = 5) -> list[dict]:
    """Search with a built-in palette name or a custom content ID."""
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise ValidationError("检索文本不能为空或超过 4096 字符")
    if (not isinstance(palette, str) or
            (palette.strip() not in PALETTES and not re.fullmatch(r"custom_[0-9a-f]{8}", palette.strip()))):
        raise ValidationError("请指定内置色板名或 custom_ 开头的色板指纹")
    if perspective not in tuple(VIEWS) or grid_preset not in tuple(GRID_PRESETS):
        raise ValidationError("无效的视角或网格档位")
    if kind is not None and kind not in KINDS:
        raise ValidationError("无效的资产类型")
    if type(top_k) is not int or not 1 <= top_k <= 100:
        raise ValidationError("top_k 必须在 1 到 100 之间")
    database.dsn()
    provider = get_provider()
    vector, = validate_vectors(provider.embed([query.strip()]), 1, provider.dimensions)
    return database.nearest(vector, provider.model_id, palette=palette.strip(), perspective=perspective,
                            grid_preset=grid_preset, kind=kind, top_k=top_k)
