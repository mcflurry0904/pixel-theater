"""PostgreSQL boundary. Keep all values parameterized and driver diagnostics private."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

from studio.style_pack import palette_id

from .embeddings import MAX_DIMENSIONS
from .errors import LibraryError, ValidationError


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


def _backfill_palettes(conn):
    # Never infer custom IDs from old names such as "palette.json". Use the
    # same canonicalization as new orders and leave the stored manifest intact.
    rows = conn.execute("""
        SELECT pack_id, palette, manifest_json -> 'palette_colors' AS colors
        FROM packs WHERE palette_id IS NULL
    """)
    with conn.cursor() as updates:
        while batch := rows.fetchmany(256):
            try:
                values = [(palette_id(r["palette"], r["colors"]), r["pack_id"]) for r in batch]
            except (TypeError, ValueError, AttributeError):
                raise LibraryError("历史套图色板快照损坏，已回滚迁移") from None
            updates.executemany("UPDATE packs SET palette_id = %s WHERE pack_id = %s", values)
    conn.execute("""
        UPDATE assets AS a SET palette_id = p.palette_id FROM packs AS p
        WHERE a.pack_id = p.pack_id AND a.palette_id IS NULL;
        ALTER TABLE packs ALTER COLUMN palette_id SET NOT NULL;
        ALTER TABLE assets ALTER COLUMN palette_id SET NOT NULL;
    """)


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
        _backfill_palettes(conn)


def _lookup(conn, pack_id, digest):
    row = conn.execute("""
        SELECT pack_id, content_sha256 FROM packs
        WHERE pack_id = %s OR content_sha256 = %s
        ORDER BY (pack_id = %s) DESC LIMIT 1
    """, (pack_id, digest, pack_id)).fetchone()
    if row and row["content_sha256"] != digest:
        raise ValidationError("pack_id 已存在，但套图内容或 Embedding 模型不同，已拒绝覆盖")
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
            INSERT INTO packs (pack_id, content_sha256, prompt, style, palette, palette_id,
                               perspective, grid_preset, manifest_json)
            VALUES (%(pack_id)s, %(digest)s, %(prompt)s, %(style)s, %(palette)s, %(palette_id)s,
                    %(perspective)s, %(grid_preset)s, %(manifest)s::jsonb)
            ON CONFLICT DO NOTHING RETURNING pack_id
        """, {**manifest, "digest": digest, "manifest": json.dumps(manifest)}).fetchone()
        if not row:
            return _lookup(conn, pack_id, digest), False
        for asset in assets:
            conn.execute("""
                INSERT INTO assets (
                    pack_id, slot_id, kind, label, state, palette, palette_id, perspective,
                    grid_preset, logical_w, logical_h, anchor_x, anchor_y, s3_key, sha256, semantic_text,
                    embedding_model, embedding, source_json, qa_json
                ) VALUES (
                    %(pack_id)s, %(slot_id)s, %(kind)s, %(label)s, %(state)s, %(palette)s,
                    %(palette_id)s, %(perspective)s, %(grid_preset)s, %(logical_w)s, %(logical_h)s, %(anchor_x)s,
                    %(anchor_y)s, %(s3_key)s, %(sha256)s, %(semantic_text)s, %(model)s,
                    %(embedding)s::vector, %(source)s::jsonb, %(qa)s::jsonb
                )
            """, {**manifest, **asset, "model": model_id, "embedding": json.dumps(asset["embedding"]),
                  "source": json.dumps(asset["source_json"]), "qa": json.dumps(asset["qa_json"])})
        return pack_id, True


ASSET_FIELDS = """
    asset_id, pack_id, slot_id, kind, label, state, palette, palette_id, perspective,
    grid_preset, logical_w, logical_h, anchor_x, anchor_y, s3_key, sha256
"""


def asset(asset_id):
    with connection() as conn:
        row = conn.execute(f"SELECT {ASSET_FIELDS} FROM assets WHERE asset_id = %s",
                           (asset_id,)).fetchone()
    if not row:
        raise ValidationError("找不到指定资产")
    return row


# An ANN scan can silently lose valid neighbors when filters remove most hits.
# Materialize the hard-filtered subset first, then rank its distinct PNGs exactly.
STYLE_FILTER = """
    palette_id = %(palette)s AND perspective = %(perspective)s
    AND grid_preset = %(grid_preset)s AND embedding_model = %(model)s
    AND kind = COALESCE(%(kind)s, kind)
"""
SEARCH_SQL = f"""
    WITH eligible AS MATERIALIZED (
        SELECT {ASSET_FIELDS}, embedding
        FROM assets
        WHERE {STYLE_FILTER}
    ), best AS (
        SELECT DISTINCT ON (sha256) {ASSET_FIELDS}, embedding <=> %(vector)s::vector AS distance
        FROM eligible ORDER BY sha256, distance, asset_id
    )
    SELECT {ASSET_FIELDS},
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
