"""PostgreSQL boundary. Keep all values parameterized and driver diagnostics private."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

from .embeddings import MAX_DIMENSIONS
from .errors import LibraryError


def dsn():
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise LibraryError("缺少环境变量 DATABASE_URL")
    return url


@contextmanager
def connection():
    url = dsn()
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError:
        raise LibraryError("缺少 PostgreSQL 驱动，请安装 studio/asset_lib/requirements.txt") from None
    try:
        with psycopg.connect(url, connect_timeout=10, row_factory=dict_row) as conn:
            yield conn
    except (psycopg.Error, OSError, ValueError):
        raise LibraryError("PostgreSQL 操作失败，请检查 DATABASE_URL、权限、pgvector 和 init-db 初始化状态") from None


def _check_dimensions(conn, dimensions):
    row = conn.execute("""
        SELECT atttypmod AS dimensions FROM pg_attribute
        WHERE attrelid = 'assets'::regclass AND attname = 'embedding' AND NOT attisdropped
    """).fetchone()
    if not row or row["dimensions"] != dimensions:
        raise LibraryError("数据库 embedding 维度与 EMBEDDING_DIMENSIONS 不一致，请切换到匹配的数据库或迁移向量")


def initialize(dimensions):
    if type(dimensions) is not int or not 1 <= dimensions <= MAX_DIMENSIONS:
        raise LibraryError("无效的 embedding 维度")
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    # Keep full-precision vectors for exact search, including 3072-d models.
    index = ("embedding vector_cosine_ops" if dimensions <= 2000
             else f"(embedding::halfvec({dimensions})) halfvec_cosine_ops")
    with connection() as conn:
        conn.execute(schema.replace("{dimensions}", str(dimensions)).replace("{cosine_index}", index))
        _check_dimensions(conn, dimensions)


def _lookup(conn, pack_id, digest):
    row = conn.execute("""
        SELECT pack_id, content_sha256 FROM packs
        WHERE pack_id = %s OR content_sha256 = %s
        ORDER BY (pack_id = %s) DESC LIMIT 1
    """, (pack_id, digest, pack_id)).fetchone()
    if row and row["content_sha256"] != digest:
        raise LibraryError("pack_id 已存在，但套图内容或 Embedding 模型不同，已拒绝覆盖")
    return row["pack_id"] if row else None


def existing(pack_id, digest, dimensions):
    with connection() as conn:
        _check_dimensions(conn, dimensions)
        return _lookup(conn, pack_id, digest)


def save(manifest, digest, assets, model_id):
    """Publish all rows in one transaction. Concurrent submissions share the winner."""
    pack_id = manifest["pack_id"]
    with connection() as conn:
        row = conn.execute("""
            INSERT INTO packs (pack_id, content_sha256, prompt, style, palette, perspective,
                               grid_preset, manifest_json)
            VALUES (%(pack_id)s, %(digest)s, %(prompt)s, %(style)s, %(palette)s, %(perspective)s,
                    %(grid_preset)s, %(manifest)s::jsonb)
            ON CONFLICT DO NOTHING RETURNING pack_id
        """, {**manifest, "digest": digest, "manifest": json.dumps(manifest)}).fetchone()
        if not row:
            return _lookup(conn, pack_id, digest), False
        for asset in assets:
            conn.execute("""
                INSERT INTO assets (
                    pack_id, slot_id, kind, label, state, palette, perspective, grid_preset,
                    logical_w, logical_h, anchor_x, anchor_y, s3_key, sha256, semantic_text,
                    embedding_model, embedding, source_json, qa_json
                ) VALUES (
                    %(pack_id)s, %(slot_id)s, %(kind)s, %(label)s, %(state)s, %(palette)s,
                    %(perspective)s, %(grid_preset)s, %(logical_w)s, %(logical_h)s, %(anchor_x)s,
                    %(anchor_y)s, %(s3_key)s, %(sha256)s, %(semantic_text)s, %(model)s,
                    %(embedding)s::vector, %(source)s::jsonb, %(qa)s::jsonb
                )
            """, {**manifest, **asset, "model": model_id, "embedding": json.dumps(asset["embedding"]),
                  "source": json.dumps(asset["source_json"]), "qa": json.dumps(asset["qa_json"])})
        return pack_id, True


# An ANN scan can silently lose valid neighbors when filters remove most hits.
# Materialize the hard-filtered subset first, then rank its distinct PNGs exactly.
STYLE_FILTER = """
    palette = %(palette)s AND perspective = %(perspective)s
    AND grid_preset = %(grid_preset)s AND embedding_model = %(model)s
    AND kind = COALESCE(%(kind)s, kind)
"""
SEARCH_SQL = f"""
    WITH eligible AS MATERIALIZED (
        SELECT asset_id, pack_id, slot_id, kind, label, state, s3_key, sha256,
               logical_w, logical_h, embedding
        FROM assets
        WHERE {STYLE_FILTER}
    ), best AS (
        SELECT DISTINCT ON (sha256) asset_id, pack_id, slot_id, kind, label, state,
               s3_key, sha256, logical_w, logical_h, embedding <=> %(vector)s::vector AS distance
        FROM eligible ORDER BY sha256, distance, asset_id
    )
    SELECT asset_id, pack_id, slot_id, kind, label, state, s3_key, sha256,
           jsonb_build_object('width', logical_w, 'height', logical_h) AS logical_size,
           1 - distance AS similarity
    FROM best ORDER BY distance, asset_id LIMIT %(top_k)s
"""


def nearest(vector, model_id, **filters):
    with connection() as conn:
        _check_dimensions(conn, len(vector))
        return conn.execute(SEARCH_SQL, {
            **filters, "model": model_id, "vector": json.dumps(vector),
        }).fetchall()
