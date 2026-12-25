"""Local asset library API. No database or S3 client is created at import time."""

import hashlib
import json

from . import database, storage
from .archive import read_pack, semantic_text
from .embeddings import EmbeddingProvider, dimensions, get_provider, validate_vectors
from .errors import LibraryError

__all__ = ["EmbeddingProvider", "LibraryError", "commit", "init_db", "is_configured",
           "read_pack", "search", "semantic_text"]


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
    data = {
        "manifest": {k: v for k, v in manifest.items() if k != "pack_id"},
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

    texts = [a["semantic_text"] for a in assets]
    vectors = validate_vectors(provider.embed(texts), len(texts), provider.dimensions)
    for asset, vector in zip(assets, vectors):
        asset["embedding"] = vector
    uploaded = storage.upload(assets)
    pack_id, created = database.save(manifest, digest, assets, provider.model_id)
    return {"pack_id": pack_id, "assets": len(assets), "uploaded": uploaded, "created": created}


def search(query: str, *, palette: str, perspective: str, grid_preset: str,
           kind: str | None = None, top_k: int = 5) -> list[dict]:
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise LibraryError("检索文本不能为空或超过 4096 字符")
    if not isinstance(palette, str) or not palette.strip() or perspective not in ("side_view", "top_down"):
        raise LibraryError("请指定色板和有效视角")
    if grid_preset not in ("retro", "crisp") or kind not in (None, "background", "character", "prop"):
        raise LibraryError("无效的网格档位或资产类型")
    if type(top_k) is not int or not 1 <= top_k <= 100:
        raise LibraryError("top_k 必须在 1 到 100 之间")
    database.dsn()
    provider = get_provider()
    vector, = validate_vectors(provider.embed([query.strip()]), 1, provider.dimensions)
    return database.nearest(vector, provider.model_id, palette=palette.strip(), perspective=perspective,
                            grid_preset=grid_preset, kind=kind, top_k=top_k)
