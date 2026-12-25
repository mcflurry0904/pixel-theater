CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS packs (
    pack_id text PRIMARY KEY,
    content_sha256 text NOT NULL UNIQUE,
    prompt text NOT NULL,
    style text NOT NULL,
    palette text NOT NULL,
    palette_id text NOT NULL,
    perspective text NOT NULL,
    grid_preset text NOT NULL,
    manifest_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Keep each slot's provenance, even when two different packs share one PNG.
CREATE TABLE IF NOT EXISTS assets (
    asset_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pack_id text NOT NULL REFERENCES packs(pack_id),
    slot_id text NOT NULL,
    kind text NOT NULL,
    label text NOT NULL,
    state text,
    palette text NOT NULL,
    palette_id text NOT NULL,
    perspective text NOT NULL,
    grid_preset text NOT NULL,
    logical_w integer NOT NULL CHECK (logical_w > 0),
    logical_h integer NOT NULL CHECK (logical_h > 0),
    anchor_x real NOT NULL,
    anchor_y real NOT NULL,
    s3_key text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    semantic_text text NOT NULL,
    embedding_model text NOT NULL,
    embedding vector({dimensions}) NOT NULL,
    source_json jsonb NOT NULL,
    qa_json jsonb NOT NULL,
    UNIQUE (pack_id, slot_id)
);

-- Upgrade the original schema in place. database.initialize() fills missing IDs
-- from the historical palette snapshots before enforcing NOT NULL at commit.
ALTER TABLE packs ADD COLUMN IF NOT EXISTS palette_id text;
ALTER TABLE assets ADD COLUMN IF NOT EXISTS palette_id text;
ALTER TABLE assets DROP CONSTRAINT IF EXISTS assets_kind_check;
DO $migration$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'assets'::regclass
                   AND conname = 'assets_kind_v2_check') THEN
        ALTER TABLE assets ADD CONSTRAINT assets_kind_v2_check
            CHECK (kind IN ('background', 'character', 'prop', 'vfx', 'overlay', 'icon', 'ui', 'tile'));
    END IF;
END;
$migration$;

CREATE INDEX IF NOT EXISTS assets_palette_id_idx
    ON assets (palette_id, perspective, grid_preset, embedding_model, kind);
CREATE INDEX IF NOT EXISTS assets_sha_idx ON assets (sha256);
CREATE INDEX IF NOT EXISTS assets_cosine_idx ON assets USING hnsw ({cosine_index});
