"""Machine-readable CLI contract for external agents."""

from __future__ import annotations

from . import __version__
from .config import SECRET_KEYS
from .errors import EXIT_CODE_MAP


def describe() -> dict:
    return {
        "schema_version": "1",
        "cli_version": __version__,
        "protocol_version": "0.1.1",
        "command_name": "pixel-theater",
        "output_envelope": {
            "ok": "bool",
            "command": "str",
            "phase": "str | null",
            "data": "object | null",
            "artifacts": "object",
            "next_actions": "list[{command: list[str], reason: str, mutates: bool}]",
            "error": "null | {code: str, message: str, retryable: bool, hint?: str, details?: object}",
        },
        "exit_codes": EXIT_CODE_MAP,
        "config_layers": {
            "precedence": [
                "runtime_cli_flags",
                "os_env",
                "dotenv_secrets_and_legacy",
                "explicit_--config_toml",
                "theater.local.toml",
                "theater.toml",
                "built_in_defaults",
            ],
            "secret_keys": sorted(SECRET_KEYS),
            "rule": "Secrets are strictly forbidden in TOML files and CLI flags.",
        },
        "show_phases": [
            "UNINITIALIZED",
            "READY",
            "SCRIPT_REVIEW",
            "SCRIPT_LOCKED",
            "WAITING_ASSETS",
            "CAST_REVIEW",
            "CAST_LOCKED",
            "DRAFT_REVIEW",
            "DONE",
        ],
        "commands": {
            "doctor": {
                "summary": "Check runtimes, GPU/NVENC, secret presence (never values), and resolved config sources.",
                "mutates": False,
                "may_spend_credits": False,
            },
            "status": {
                "summary": "Read-only inspection of a show directory (phase, rounds, artifacts, pending review, next_actions).",
                "args": ["show"],
                "mutates": False,
                "may_spend_credits": False,
            },
            "step": {
                "summary": "Advance a show state machine (non-interactive by default). Supports init/write/cast/direct/decide/sync-manual/auto.",
                "args": ["show"],
                "flags": [
                    "--source", "--manifest", "--provider", "--model", "--reasoning-effort",
                    "--max-heal-rounds", "--init-only", "--auto", "--approve", "--accept-ai",
                    "--reject", "--notes", "--notes-file", "--map", "--sync-manual", "--interactive",
                ],
                "mutates": True,
                "may_spend_credits": True,
            },
            "asset": {
                "summary": "Manage visual asset packs via studio/.venv and protocol validation.",
                "subcommands": {
                    "fulfill": {
                        "summary": "Fulfill asset-requests.md (or show dir), export unpacked pack, validate, and auto-mount back to show.",
                        "flags": ["--dry-run", "--provider", "--colab-url", "--budget", "--candidates",
                                  "--seed", "--import", "--import-only", "--out-dir", "--atlas",
                                  "--no-mount", "--force", "--outline", "--segment"],
                        "mutates": True,
                        "may_spend_credits": True,
                    },
                    "gen": {
                        "summary": "Generate or import a pack from --prompt or --order JSON.",
                        "flags": ["--prompt", "--order", "--dry-run", "--provider", "--colab-url",
                                  "--budget", "--candidates", "--seed", "--palette", "--grid-preset",
                                  "--perspective", "--outline", "--segment", "--import", "--import-only",
                                  "--out-dir", "--atlas", "--force"],
                        "mutates": True,
                        "may_spend_credits": True,
                    },
                    "export": {
                        "summary": "Headlessly export an existing studio run to an unpacked pack dir or ZIP.",
                        "args": ["run"],
                        "flags": ["--out-dir", "--zip", "--atlas", "--select", "--force"],
                        "mutates": True,
                        "may_spend_credits": False,
                    },
                    "ui": {
                        "summary": "Launch the local studio web workbench.",
                        "flags": ["--host", "--port", "--no-browser"],
                        "mutates": False,
                        "may_spend_credits": False,
                    },
                },
            },
            "render": {
                "summary": "Render a show directory, draft.json, or timeline.json via stage-cli (auto-compiles draft if needed).",
                "args": ["target"],
                "flags": ["--format (mp4|gif|frame|wav)", "--out", "--base-dir", "--recompile",
                          "--fps", "--scale", "--width", "--height", "--at-ms",
                          "--start-ms", "--end-ms", "--encoder (auto|hw|software)"],
                "mutates": True,
                "may_spend_credits": False,
            },
            "verify": {
                "summary": "Read-only auto-detection and protocol validation of a show dir, cartridge, or manifest.",
                "args": ["target"],
                "flags": ["--compile-out"],
                "mutates": False,
                "may_spend_credits": False,
            },
            "describe": {
                "summary": "Emit this machine-readable CLI schema.",
                "mutates": False,
                "may_spend_credits": False,
            },
        },
    }
