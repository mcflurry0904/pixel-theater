"""Offline contract tests. No external services, credentials or historical runs."""

import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import httpx
from PIL import Image

from studio import asset_lib as lib
from studio.pixel_core.core import inspect_output, load_palette
from studio.style_pack import KINDS, palette_id

from . import LibraryError, ValidationError, database, storage
from .__main__ import main
from .embeddings import get_provider, validate_vectors

SECRET = "private-test-only"
ENV = {
    "DATABASE_URL": f"postgresql://dev:{SECRET}@db.invalid/pixels",
    "S3_ENDPOINT_URL": "https://objects.invalid", "S3_BUCKET": "test",
    "S3_ACCESS_KEY_ID": "test", "S3_SECRET_ACCESS_KEY": SECRET,
    "EMBEDDING_DIMENSIONS": "2", "VOLCENGINE_API_KEY": SECRET,
    "VOLCENGINE_EMBEDDING_MODEL": "text-test",
}
FILTERS = dict(palette="endesga32", perspective="side_view", grid_preset="crisp")


def png_bytes(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class PackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pack.zip"
        palette = load_palette("endesga32")
        self.image = Image.new("RGBA", (5, 7), palette[1] + (255,))
        self.png = png_bytes(self.image)
        qa = inspect_output(self.image, self.image.resize((40, 56), Image.Resampling.NEAREST), palette)
        self.slot = {
            "kind": "prop", "label": "汽水罐", "description": "blue can",
            "path": "assets/prop_soda_can.pixel.png",
            "anchor": qa["anchor"], "logical_size": qa["logical_size"],
            "qa": qa, "source": {"prompt": "old generation prompt"},
        }
        self.manifest = {
            "pack_id": "new_pack", "style": "summer", "prompt": "午后的广场", **FILTERS,
            "palette_path": "palette.json", "palette_colors": ["#" + bytes(c).hex() for c in palette],
            "slots": {"prop_soda_can": self.slot},
        }

    def write(self, extra=None):
        with ZipFile(self.path, "w") as z:
            z.writestr("manifest.json", json.dumps(self.manifest))
            z.writestr("palette.json", json.dumps(self.manifest["palette_colors"]))
            for slot in self.manifest["slots"].values():
                z.writestr(slot["path"], self.png)
            if extra:
                z.writestr(extra, "not part of the pack")
        return self.path

    def test_semantic_text_and_digest(self):
        _, (asset,) = lib.read_pack(self.write())
        self.assertEqual(asset["semantic_text"], "汽水罐\nprop_soda_can\nblue can\nsummer\n午后的广场")
        self.assertEqual(asset["sha256"], hashlib.sha256(self.png).hexdigest())
        del self.slot["description"]
        self.assertIn("old generation prompt", lib.semantic_text(self.manifest, "prop_soda_can", self.slot))

    def test_version_two_all_kinds_custom_sizes_and_states(self):
        self.manifest["order_version"] = 2
        self.manifest["slots"] = {
            kind: dict(self.slot, kind=kind, path=f"assets/{kind}.pixel.png")
            for kind in KINDS
        }
        self.manifest["slots"]["character"].update(group="fox", state="jump_left")
        self.manifest["slots"]["vfx"].update(group="spark", frame=1, frame_count=3)
        manifest, assets = lib.read_pack(self.write())
        self.assertEqual(manifest["palette_id"], "endesga32")
        self.assertEqual({a["kind"] for a in assets}, set(KINDS))
        self.assertEqual(next(a["state"] for a in assets if a["kind"] == "character"), "jump_left")
        self.assertEqual(manifest["slots"]["vfx"]["frame_count"], 3)
        self.manifest["slots"]["vfx"]["kind"] = "bad"
        with self.assertRaises(ValidationError):
            lib.read_pack(self.write())

    def test_large_pack_validates_all_embedding_batches_before_upload(self):
        self.manifest["slots"] = {
            f"frame_{i}": dict(self.slot, kind="vfx", path=f"assets/frame_{i}.pixel.png")
            for i in range(130)
        }
        provider = Mock(model_id="m", dimensions=2)
        provider.embed.side_effect = lambda texts: [[1, 2]] * len(texts)
        with patch.object(lib, "get_provider", return_value=provider), \
             patch.object(database, "existing", return_value=None), \
             patch.object(database, "save", return_value=("new_pack", True)) as save, \
             patch.object(storage, "upload", return_value=1) as upload:
            self.assertEqual(lib.commit(self.write())["assets"], 130)
            self.assertEqual([len(c.args[0]) for c in provider.embed.call_args_list], [16] * 8 + [2])
            provider.embed.side_effect = [[[1, 2]] * 16, [[0, 0]] * 16]
            with self.assertRaisesRegex(LibraryError, "Embedding"):
                lib.commit(self.path)
            upload.assert_called_once()
            save.assert_called_once()

    def test_custom_palette_is_verified_by_content_and_legacy_digest_stays_stable(self):
        self.manifest.update(palette="palette.json", palette_colors=["#D77643", "#ffffff"])
        manifest, assets = lib.read_pack(self.write())
        identity = manifest["palette_id"]
        self.assertRegex(identity, "^custom_[0-9a-f]{8}$")
        original = {
            "manifest": {k: v for k, v in self.manifest.items() if k != "pack_id"},
            "files": {"prop_soda_can": hashlib.sha256(self.png).hexdigest()},
            "embedding_model": "model",
        }
        legacy_digest = hashlib.sha256(json.dumps(original, sort_keys=True, separators=(",", ":")).encode())
        self.assertEqual(legacy_digest.hexdigest(), lib._fingerprint(manifest, assets, "model"))
        self.manifest.update(palette="another_name", palette_colors=["ffffff", "d77643", "FFFFFF"])
        self.assertEqual(lib.read_pack(self.write())[0]["palette_id"], identity)
        self.manifest.update(palette="palette.json", palette_colors=["#d77643", "#000000"])
        self.assertNotEqual(lib.read_pack(self.write())[0]["palette_id"], identity)
        self.manifest["palette_id"] = identity
        with self.assertRaisesRegex(ValidationError, "palette_id"):
            lib.read_pack(self.write())

    def test_rejects_zip_symlinks(self):
        link = self.path.with_name("redirect.zip")
        link.symlink_to(self.write())
        with self.assertRaises(ValidationError):
            lib.read_pack(link)

    def test_read_asset_verifies_key_and_payload_and_sanitizes_storage_errors(self):
        digest = hashlib.sha256(self.png).hexdigest()
        key = f"sha256/{digest[:2]}/{digest}.pixel.png"
        record = {"asset_id": 1, "s3_key": key, "sha256": digest}
        with patch.object(database, "asset", return_value=record) as lookup, \
             patch.object(storage, "_client") as client:
            for asset_id in [0, -1, 2**63, True, "1"]:
                with self.assertRaises(ValidationError):
                    lib.read_asset(asset_id)
            lookup.assert_not_called()
            get = client.return_value.get_object
            body = io.BytesIO(self.png)
            get.return_value = {"Body": body}
            self.assertEqual(lib.read_asset(1), (record, self.png))
            get.assert_called_once_with(Bucket="test", Key=key)
            self.assertTrue(body.closed)
            get.return_value = {"Body": io.BytesIO(b"corrupt")}
            with self.assertRaisesRegex(LibraryError, "SHA-256"):
                lib.read_asset(1)
            get.side_effect = S3Failure(403)
            with self.assertRaisesRegex(LibraryError, "S3") as caught:
                lib.read_asset(1)
            self.assertNotIn(SECRET, str(caught.exception))
            record["s3_key"] = "../unsafe"
            with self.assertRaisesRegex(LibraryError, "SHA-256"):
                lib.read_asset(1)
            self.assertEqual(get.call_count, 3)

    def test_read_cli_refuses_existing_file(self):
        output = self.path.with_suffix(".pixel.png")
        args = ["read", "1", str(output)]
        with patch("studio.asset_lib.__main__.read_asset", return_value=({}, self.png)), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            main(args)
            self.assertEqual(output.read_bytes(), self.png)
            output.write_bytes(b"keep")
            with self.assertRaises(SystemExit):
                main(args)
            self.assertEqual(output.read_bytes(), b"keep")

    def test_legacy_zip_infers_grid_but_rejects_mislabeled_background(self):
        self.image = Image.new("RGBA", (160, 90), (215, 118, 67, 255))
        self.png = png_bytes(self.image)
        qa = inspect_output(self.image, self.image.resize((1280, 720)), load_palette("endesga32"))
        self.manifest["slots"] = {"background": {
            "path": "assets/background.pixel.png", "logical_size": qa["logical_size"],
            "anchor": qa["anchor"], "qa": qa, "source": {"prompt": "legacy plaza"},
        }}
        with self.assertRaisesRegex(LibraryError, "grid_preset"):
            lib.read_pack(self.write())
        del self.manifest["grid_preset"]
        manifest, (asset,) = lib.read_pack(self.write())
        self.assertEqual(manifest["grid_preset"], "retro")
        self.assertEqual(asset["label"], "背景")
        self.assertIn("legacy plaza", asset["semantic_text"])

    def test_rejects_unsafe_members_and_bad_manifest(self):
        for extra in ("../escape", "assets/unlisted.pixel.png"):
            with self.subTest(extra=extra), self.assertRaises(LibraryError):
                lib.read_pack(self.write(extra))
        self.slot["path"] = "../escape.pixel.png"
        with self.assertRaises(LibraryError):
            lib.read_pack(self.write())
        self.path.write_bytes(b"not a zip")
        with self.assertRaises(LibraryError):
            lib.read_pack(self.path)

    def test_rejects_failed_qa_before_any_io(self):
        self.slot["qa"]["passed"] = False
        with patch.object(lib, "get_provider") as provider, self.assertRaisesRegex(LibraryError, "QA"):
            lib.commit(self.write())
        provider.assert_not_called()

    def test_rejects_mismatching_manifest_digest(self):
        self.slot["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValidationError, "SHA-256"):
            lib.read_pack(self.write())

    def test_rejects_forged_tile_result(self):
        self.slot["kind"] = "tile"
        self.slot["qa"]["tile"] = {"seamless": False}
        with self.assertRaisesRegex(ValidationError, "QA"):
            lib.read_pack(self.write())

    def test_cutout_archive_rechecks_border_and_rejects_forged_pass(self):
        # A legacy opaque rectangle is legal unless declared as a cutout.
        lib.read_pack(self.write())
        for flag in ("require_cutout", "remove_bg"):
            self.slot[flag] = True
            with self.subTest(flag=flag), self.assertRaises(ValidationError):
                lib.read_pack(self.write())
            del self.slot[flag]
        self.slot["qa"].update(require_cutout=True, transparent_ratio=.5,
                               border_touch_ratio=.2, cutout_warning=False)
        with self.assertRaises(ValidationError):
            lib.read_pack(self.write())

    def test_png_is_independently_checked(self):
        for image in (Image.new("RGBA", (4, 7)), Image.new("RGBA", (5, 7), (0, 0, 0, 255)),
                      Image.new("RGBA", (5, 7), (215, 118, 67, 127))):
            self.png = png_bytes(image)
            with self.subTest(image=image), self.assertRaises(LibraryError):
                lib.read_pack(self.write())
        self.png = png_bytes(self.image)
        self.slot["anchor"] = {"x": 2, "y": 6}
        with self.assertRaises(LibraryError):
            lib.read_pack(self.write())

    def test_sha256_dedup_preserves_slot_records_and_repeated_export_skips_io(self):
        self.manifest["slots"]["prop_second_can"] = dict(
            self.slot, path="assets/prop_second_can.pixel.png", label="第二罐")
        client = Mock()
        client.head_object.side_effect = S3Failure(404)
        provider = Mock(dimensions=2, model_id="model")
        provider.embed.return_value = [[1, 2], [3, 4]]
        with patch.object(lib, "get_provider", return_value=provider), \
             patch.object(database, "existing", side_effect=[None, "new_pack"]) as existing, \
             patch.object(storage, "_client", return_value=client), \
             patch.object(database, "save", return_value=("new_pack", True)) as save:
            result = lib.commit(self.write())
            self.assertEqual(result, {"pack_id": "new_pack", "uploaded": 1, "created": True, "assets": 2})
            self.manifest["pack_id"] = "another_export"
            duplicate = lib.commit(self.write())
            self.assertEqual(duplicate, dict(result, uploaded=0, created=False))
            self.assertEqual(existing.call_args_list[0].args[1], existing.call_args_list[1].args[1])
        provider.embed.assert_called_once()
        save.assert_called_once()
        client.put_object.assert_called_once()
        digest = hashlib.sha256(self.png).hexdigest()
        key = f"sha256/{digest[:2]}/{digest}.pixel.png"
        self.assertEqual([r["s3_key"] for r in save.call_args.args[2]], [key, key])
        self.assertEqual(client.put_object.call_args.kwargs["IfNoneMatch"], "*")

    def test_existing_png_and_concurrent_upload_are_not_overwritten(self):
        _, assets = lib.read_pack(self.write())
        client = Mock()
        with patch.object(storage, "_client", return_value=client):
            self.assertEqual(storage.upload(assets), 0)
            client.put_object.assert_not_called()
            client.head_object.side_effect = S3Failure(404)
            client.put_object.side_effect = S3Failure(412)
            self.assertEqual(storage.upload(assets), 0)

    def test_embedding_and_storage_failures_prevent_publication(self):
        provider = Mock(model_id="model", dimensions=2)
        provider.embed.return_value = [[0, 0]]
        with patch.object(lib, "get_provider", return_value=provider), \
             patch.object(database, "existing", return_value=None), \
             patch.object(database, "save") as save, patch.object(storage, "_client") as s3:
            with self.assertRaisesRegex(LibraryError, "Embedding"):
                lib.commit(self.write())
            s3.assert_not_called()
            provider.embed.return_value = [[1, 2]]
            s3.return_value.head_object.side_effect = S3Failure(403)
            with self.assertRaisesRegex(LibraryError, "S3") as caught:
                lib.commit(self.path)
            self.assertNotIn(SECRET, str(caught.exception))
            s3.return_value.put_object.assert_not_called()
            save.assert_not_called()


class S3Failure(Exception):
    def __init__(self, status):
        super().__init__(SECRET)
        self.response = {"ResponseMetadata": {"HTTPStatusCode": status}}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))

    def test_missing_config_no_provider_no_connection(self):
        with patch.object(httpx.Client, "post") as post:
            self.assertTrue(lib.is_configured())
            del os.environ["VOLCENGINE_EMBEDDING_MODEL"]
            self.assertFalse(lib.is_configured())
            with self.assertRaisesRegex(LibraryError, "EMBEDDING_MODEL"):
                lib.search("夏日", **FILTERS)
            del os.environ["DATABASE_URL"]
            with self.assertRaisesRegex(LibraryError, "DATABASE_URL"):
                lib.init_db()
            post.assert_not_called()

    def test_ark_and_compatible_requests(self):
        calls = []

        def handle(request):
            calls.append((request.url.path, json.loads(request.content)))
            if request.url.path.endswith("/multimodal"):
                return httpx.Response(200, json={"data": {"embedding": [1, 2]}})
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

        for config in ({}, {"VOLCENGINE_EMBEDDING_MODEL": "doubao-embedding-vision-test"},
                       {"EMBEDDING_PROVIDER": "openai", "OPENAI_API_KEY": SECRET,
                        "OPENAI_BASE_URL": "https://test.invalid/v1", "OPENAI_EMBEDDING_MODEL": "compat"}):
            with patch.dict(os.environ, config):
                provider = get_provider(transport=httpx.MockTransport(handle))
                self.assertNotIn(SECRET, provider.model_id)
                self.assertEqual(provider.embed(["广场"]), [[1, 2]])
        self.assertEqual([c[0] for c in calls],
                         ["/api/v3/embeddings", "/api/v3/embeddings/multimodal", "/v1/embeddings"])
        self.assertEqual(calls[1][1]["input"], [{"type": "text", "text": "广场"}])

    def test_embedding_auth_and_timeout_no_fallback_or_leak(self):
        for error in (httpx.Response(401, text=SECRET), httpx.ReadTimeout(SECRET),
                      httpx.Response(200, json={"data": [{"index": 1, "embedding": [1, 2]}]})):
            def fail(request):
                if isinstance(error, Exception):
                    raise error
                return error
            provider = get_provider(transport=httpx.MockTransport(fail))
            with self.assertRaisesRegex(LibraryError, "Embedding") as caught:
                provider.embed(["夏日"])
            self.assertNotIn(SECRET, str(caught.exception))

    def test_bad_vectors_are_rejected(self):
        for v in ([], [[1]], [[0, 0]], [[1e-70, 0]], [[float("nan"), 1]],
                  [[1, float("inf")]], [[True, 1]], [["bad", 1]]):
            with self.subTest(v=v), self.assertRaises(LibraryError):
                validate_vectors(v, 1, 2)

    def test_db_errors_sanitized_in_cli(self):
        # Inject only the driver boundary. Offline tests do not need a running database.
        driver = SimpleNamespace(connect=Mock(side_effect=OSError(SECRET)), Error=RuntimeError)
        err = io.StringIO()
        with patch.dict(sys.modules, {"psycopg": driver, "psycopg.rows": SimpleNamespace(dict_row=None)}), \
             redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            main(["init-db"])
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("PostgreSQL", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())

    def test_pack_id_conflict_and_wrong_dimensions_are_rejected(self):
        conn = Mock()
        conn.execute.return_value.fetchone.return_value = {"pack_id": "one", "content_sha256": "old"}
        with self.assertRaisesRegex(LibraryError, "pack_id"):
            database._lookup(conn, "one", "new")
        conn.execute.return_value.fetchone.return_value = {"dimensions": 3}
        with self.assertRaisesRegex(LibraryError, "维度"):
            database._check_dimensions(conn, 2)

    def test_migration_uses_old_snapshot_and_rejects_corruption(self):
        conn, cursor = Mock(), Mock()
        conn.cursor.return_value = nullcontext(cursor)
        rows = [{"pack_id": "a", "palette": "palette.json", "colors": ["#ffffff"]},
                {"pack_id": "b", "palette": "palette.json", "colors": ["#000000"]}]
        conn.execute.return_value.fetchmany.side_effect = [rows, [], [], [dict(rows[0], colors=None)]]
        database._backfill_palettes(conn)
        database._backfill_palettes(conn)
        with self.assertRaisesRegex(LibraryError, "迁移"):
            database._backfill_palettes(conn)
        cursor.executemany.assert_called_once()
        self.assertEqual(cursor.executemany.call_args.args[1],
                         [(palette_id(r["palette"], r["colors"]), r["pack_id"]) for r in rows])

    def test_style_and_model_filters_exclude_cross_pack_hits_before_ranking(self):
        # Execute the production WHERE expression locally, changing only parameter syntax.
        expression = re.sub(r"%\((\w+)\)s", r":\1", database.STYLE_FILTER)
        self.assertIn(database.STYLE_FILTER, database.SEARCH_SQL)
        self.assertIn("AS MATERIALIZED", database.SEARCH_SQL)
        self.assertIn("embedding <=>", database.SEARCH_SQL)
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE assets(palette_id, perspective, grid_preset, kind, embedding_model)")
            db.executemany("INSERT INTO assets VALUES(?,?,?,?,?)", [
                ("endesga32", "side_view", "crisp", "prop", "m"),
                ("endesga32", "side_view", "crisp", "background", "m"),
                ("pico8", "side_view", "crisp", "prop", "m"),
                ("endesga32", "side_view", "retro", "prop", "m"),
                ("endesga32", "top_down", "crisp", "prop", "m"),
                ("endesga32", "side_view", "crisp", "prop", "other"),
                ("custom_00000001", "side_view", "crisp", "tile", "m"),
                ("custom_00000002", "side_view", "crisp", "tile", "m"),
            ])
            for kind, ids in (("prop", [1]), (None, [1, 2])):
                rows = db.execute("SELECT rowid FROM assets WHERE " + expression,
                                  dict(FILTERS, model="m", kind=kind))
                self.assertEqual([row[0] for row in rows], ids)
            rows = db.execute("SELECT rowid FROM assets WHERE " + expression,
                              dict(FILTERS, model="m", palette="custom_00000002", kind="tile"))
            self.assertEqual(rows.fetchall(), [(8,)])

    def test_query_validation_and_top_k(self):
        with patch.object(lib, "get_provider") as provider, patch.object(database, "nearest") as find:
            for k in (0, 101, True):
                with self.assertRaises(ValidationError):
                    lib.search("汽水", **FILTERS, top_k=k)
            for palette in ("palette.json", "custom_", "custom_DEADBEEF", "../endesga32", None):
                with self.assertRaises(ValidationError):
                    lib.search("汽水", **dict(FILTERS, palette=palette))
            provider.assert_not_called()
            provider.return_value = Mock(dimensions=2, model_id="m")
            provider.return_value.embed.return_value = [[1, 2]]
            lib.search("汽水", **FILTERS, kind="prop", top_k=3)
            find.assert_called_once_with([1, 2], "m", **FILTERS, kind="prop", top_k=3)
            lib.search("砖", **dict(FILTERS, palette="custom_1234abcd"), kind="tile")
            self.assertEqual(find.call_args.kwargs["palette"], "custom_1234abcd")


if __name__ == "__main__":
    unittest.main()
