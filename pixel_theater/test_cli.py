"""Offline tests for pixel_theater unified CLI and 3-layer config isolation."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from . import cli, config
from .errors import CLIError, EXIT_CONFIG, EXIT_OK, EXIT_VALIDATION

REPO = Path(__file__).resolve().parent.parent
VISUAL = REPO / "protocol/examples/visual/manifest.json"
SOURCE = REPO / "director/examples/source.md"
FIXTURE_TIMELINE = REPO / "stage/fixtures/timeline.json"


def _run_cli(*args: str, cwd: Path | None = None) -> tuple[int, dict | None, str]:
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pixel_theater", *args],
        cwd=str(cwd or REPO),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    payload = None
    if proc.stdout.strip().startswith("{"):
        payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


class ConfigIsolationTests(unittest.TestCase):
    def test_precedence_and_migration_hints(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "theater.toml").write_text('[studio]\nbudget = 10\n[studio.volc]\nimage_model = "from-base"\n', encoding="utf-8")
            (root / "theater.local.toml").write_text('[studio]\nbudget = 20\n', encoding="utf-8")
            custom = root / "extra.toml"
            custom.write_text('[studio]\nbudget = 30\n', encoding="utf-8")
            dotenv = root / ".env"
            dotenv.write_text('VOLCENGINE_API_KEY="sk-test-123456"\nVOLCENGINE_IMAGE_MODEL="from-dotenv"\n', encoding="utf-8")

            cfg = config.load_config(
                repo_root=root,
                config_path=custom,
                dotenv_path=dotenv,
                env={"STUDIO_MAX_IMAGES": "7"},
            )
            self.assertEqual(cfg.get("studio.budget"), 30)
            self.assertEqual(cfg.sources["studio.budget"], "extra.toml")
            self.assertEqual(cfg.get("studio.volc.image_model"), "from-dotenv")
            self.assertEqual(cfg.sources["studio.volc.image_model"], ".env")
            self.assertEqual(cfg.get("studio.max_images"), 7)
            self.assertEqual(cfg.sources["studio.max_images"], "env")
            self.assertEqual(cfg.secrets["VOLCENGINE_API_KEY"], "sk-test-123456")
            self.assertEqual(cfg.secret_sources["VOLCENGINE_API_KEY"], ".env")
            self.assertTrue(any("VOLCENGINE_IMAGE_MODEL" in h for h in cfg.migration_hints))
            self.assertEqual(config.scrub("leak sk-test-123456 here", cfg.secrets), "leak [REDACTED] here")

    def test_secret_in_toml_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in (
                '[director.volc]\napi_key = "nope"\n',
                '[studio.colab]\nwebhook_token = "nope"\n',
                '[asset_lib]\ndatabase_url = "postgresql://x"\n',
            ):
                (root / "theater.local.toml").write_text(bad, encoding="utf-8")
                with self.subTest(bad=bad), self.assertRaises(CLIError) as ctx:
                    config.load_config(repo_root=root, dotenv_path=root / ".env", env={})
                self.assertEqual(ctx.exception.exit_code, EXIT_CONFIG)
                self.assertEqual(ctx.exception.code, "E_SECRET_IN_CONFIG")


class AgentCLITests(unittest.TestCase):
    def test_describe_and_json_flag_positions(self):
        rc, data, err = _run_cli("describe")
        self.assertEqual(rc, EXIT_OK, err)
        self.assertEqual(data["command_name"], "pixel-theater")
        for verb in ("doctor", "status", "step", "asset", "render", "verify", "describe"):
            self.assertIn(verb, data["commands"])

        rc1, d1, _ = _run_cli("--json", "doctor")
        rc2, d2, _ = _run_cli("doctor", "--json")
        self.assertEqual((rc1, rc2), (EXIT_OK, EXIT_OK))
        self.assertTrue(d1["ok"] and d2["ok"])
        self.assertIn("secrets", d1["data"])
        for info in d1["data"]["secrets"].values():
            self.assertEqual(set(info), {"present", "source"})

    def test_cross_cwd_wrapper_and_verify(self):
        import os

        wrapper = str(REPO / ("pixel-theater.cmd" if os.name == "nt" else "pixel-theater"))
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [wrapper, "verify", str(VISUAL), "--json"],
                cwd=str(Path(tmp)),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["data"]["kind"], "manifest")

            bad = Path(tmp) / "bad.json"
            bad.write_text('{"pack_id": "x"}', encoding="utf-8")
            rc_bad, d_bad, _ = _run_cli("verify", str(bad), "--json")
            self.assertEqual(rc_bad, EXIT_VALIDATION)
            self.assertFalse(d_bad["ok"])

    def test_offline_show_lifecycle_and_asset_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            show_dir = Path(tmp) / "demo_show"
            partial = json.loads(VISUAL.read_text(encoding="utf-8"))
            partial["assets"] = {"room": partial["assets"]["room"]}
            partial_path = Path(tmp) / "partial.json"
            partial_path.write_text(json.dumps(partial), encoding="utf-8")

            rc, st, err = _run_cli("status", str(show_dir), "--json")
            self.assertEqual(rc, EXIT_OK, err)
            self.assertEqual(st["phase"], "UNINITIALIZED")

            # Init + write (non-interactive)
            rc, st, err = _run_cli(
                "step", str(show_dir), "--provider", "mock",
                "--source", str(SOURCE), "--manifest", str(partial_path), "--json",
            )
            self.assertEqual(rc, EXIT_OK, err)
            self.assertEqual(st["phase"], "SCRIPT_REVIEW")
            self.assertTrue(st["next_actions"])

            # Accept AI notes, then approve script, then advance to WAITING_ASSETS
            rc, st, err = _run_cli("step", str(show_dir), "--accept-ai", "--notes", "先眨眼", "--json")
            self.assertEqual(rc, EXIT_OK, err)
            rc, st, err = _run_cli("step", str(show_dir), "--approve", "--auto", "--json")
            self.assertEqual(rc, EXIT_OK, err)
            self.assertEqual(st["phase"], "WAITING_ASSETS")
            self.assertEqual(st["next_actions"][0]["command"][:3], ["pixel-theater", "asset", "fulfill"])

            # Dry-run fulfill (0 cost)
            rc, dr, err = _run_cli("asset", "fulfill", str(show_dir), "--dry-run", "--json")
            self.assertEqual(rc, EXIT_OK, err)
            self.assertTrue(dr["data"]["dry_run"])
            self.assertGreaterEqual(dr["data"]["planned_images"], 1)

            # Mount full visual pack and auto-complete
            rc, st, err = _run_cli("step", str(show_dir), "--manifest", str(VISUAL), "--auto", "--json")
            self.assertEqual(rc, EXIT_OK, err)
            self.assertEqual(st["phase"], "DONE")

            rc, ver, err = _run_cli("verify", str(show_dir), "--json")
            self.assertEqual(rc, EXIT_OK, err)
            self.assertTrue(ver["ok"])

    def test_render_frame_via_stage_cli(self):
        stage_exe = REPO / "stage/target/release/stage-cli.exe"
        if not stage_exe.is_file():
            self.skipTest("stage-cli.exe not built")
        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "frame.png"
            rc, data, err = _run_cli(
                "render", str(FIXTURE_TIMELINE), "--format", "frame",
                "--at-ms", "800", "--scale", "2", "--out", str(out_png), "--json",
            )
            self.assertEqual(rc, EXIT_OK, err)
            self.assertTrue(data["ok"])
            self.assertTrue(out_png.is_file())
            self.assertGreater(data["data"]["size_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
