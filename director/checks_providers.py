"""Offline checks at the HTTP, role and command-line boundaries."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from . import providers

_ROOT = Path(__file__).resolve().parent
_REAL = (("volc", "VOLCENGINE"), ("openai", "OPENAI"))


def _reply(content, reason="stop"):
    return json.dumps({"choices": [{"message": {"content": content}, "finish_reason": reason}]}).encode()


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=_ROOT)))
        self.env = self.folder / ".env"
        self.enterContext(patch.object(providers, "_ENV", self.env))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.open = self.enterContext(patch("urllib.request.build_opener")).return_value.open
        self.read = self.open.return_value.__enter__.return_value.read

    def test_role_configuration_and_fresh_messages(self):
        self.env.write_text(
            'export VOLCENGINE_API_KEY="from-file"\n'
            'VOLCENGINE_BASE_URL="https://example.invalid/v3/" # local config\n'
            "VOLCENGINE_MODEL='base'\n"
            "VOLCENGINE_CRITIC_MODEL=deep\n"
            "VOLCENGINE_REASONING_EFFORT=low\n"
            "VOLCENGINE_CRITIC_REASONING_EFFORT=high\n", encoding="utf-8-sig")
        os.environ["VOLCENGINE_API_KEY"] = "from-process"
        provider = providers.Provider("volc", {"writer": "custom"}, {"writer": "medium"})
        for role, model, effort in (("writer", "custom", "medium"), ("critic", "deep", "high"),
                                    ("script_critic", "base", "low")):
            with self.subTest(role=role):
                content = "# 剧名\n### Beat b1 [Live]" if role == "writer" else '{"summary":"好","items":[]}'
                self.read.return_value = _reply(content)
                context = {"只读": role}
                result = provider.ask(role, context)
                self.assertEqual(result, content if role == "writer" else json.loads(content))
                request = self.open.call_args.args[0]
                self.assertEqual(request.full_url, "https://example.invalid/v3/chat/completions")
                self.assertEqual(request.get_header("Authorization"), "Bearer from-process")
                payload = json.loads(request.data)
                self.assertEqual((payload["model"], payload["reasoning_effort"]), (model, effort))
                self.assertEqual(payload["messages"], [
                    {"role": "system", "content": (_ROOT / "prompts" / f"{role}.md").read_text(encoding="utf-8")},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ])
        self.assertEqual(dict(os.environ), {"VOLCENGINE_API_KEY": "from-process"})

    def test_whole_response_fences(self):
        os.environ.update(OPENAI_API_KEY="private-key", OPENAI_MODEL="base")
        provider = providers.Provider("openai")
        for role, body, tags in (
            ("writer", "# 剧名\n### Beat b1 [live]\n主角挥手。", ("markdown", "MD", "")),
            ("critic", '{"summary":"好","items":[]}', ("json", "JSON", "")),
        ):
            expected = body.replace("[live]", "[Live]") if role == "writer" else json.loads(body)
            for tag in (*tags, None):
                with self.subTest(role=role, tag=tag):
                    text = body if tag is None else f"```{tag}\r\n\n{body}\r\n```"
                    self.read.return_value = _reply(f"   \n{text}\n   ")
                    self.assertEqual(provider.ask(role, {}), expected)

    def test_no_partial_extraction_or_invalid_fenced_json(self):
        os.environ.update(OPENAI_API_KEY="private-key", OPENAI_MODEL="base")
        provider = providers.Provider("openai")
        for role, body in (("writer", "# 剧名\n### Beat b1 [Live]"), ("critic", "{}")):
            block = f"```\n{body}\n```"
            for text in (f"序\n{block}", f"{block}\n尾", f"{block}\n{block}", block[:-1],
                         f"```unknown\n{body}\n```", f"```\n{block}\n```"):
                with self.subTest(role=role, text=text), self.assertRaises(ValueError):
                    self.read.return_value = _reply(text)
                    provider.ask(role, {})
        for raw in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}', "{}{}", "[]", "{"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.read.return_value = _reply(f"```json\n{raw}\n```")
                provider.ask("critic", {})

    def test_http_timeout_and_invalid_settings(self):
        os.environ.update(VOLCENGINE_API_KEY="private-key", VOLCENGINE_MODEL="base")
        provider = providers.Provider("volc")
        self.read.return_value = _reply("{}")
        provider.ask("critic", {})
        self.assertEqual(self.open.call_args.kwargs["timeout"], 240)
        self.env.write_text("DIRECTOR_HTTP_TIMEOUT=320\n", encoding="utf-8")
        provider.ask("critic", {})
        self.assertEqual(self.open.call_args.kwargs["timeout"], 320)
        os.environ["DIRECTOR_HTTP_TIMEOUT"] = "12.5"
        provider.ask("critic", {})
        self.assertEqual(self.open.call_args.kwargs["timeout"], 12.5)
        self.open.reset_mock()
        for value in ("", "bad", "0", "-1", "inf", "NaN"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "DIRECTOR_HTTP_TIMEOUT"):
                os.environ["DIRECTOR_HTTP_TIMEOUT"] = value
                provider.ask("critic", {})
        self.open.assert_not_called()

    def test_invalid_configuration_does_not_send(self):
        for name, prefix in _REAL:
            with self.subTest(provider=name):
                provider = providers.Provider(name)
                self.env.write_text(f"{prefix}_API_KEY=from-file\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, prefix + "_MODEL"):
                    provider.ask("critic", {})
                os.environ[prefix + "_MODEL"] = "base"
                os.environ[prefix + "_BASE_URL"] = "file:///invalid"
                with self.assertRaises(ValueError):
                    provider.ask("critic", {})
                os.environ[prefix + "_API_KEY"] = ""
                with self.assertRaisesRegex(ValueError, prefix + "_API_KEY"):
                    provider.ask("critic", {})
        self.open.assert_not_called()

    def test_invalid_response_rejected_without_content_leaks(self):
        os.environ.update(OPENAI_API_KEY="private-key", OPENAI_MODEL="base")
        for raw in (b"private-key", b'{"choices":[]}', _reply("private-key"), _reply({}),
                    _reply(""), _reply("{}", "length"), _reply("[]"), _reply("broken"),
                    _reply('{"a":1,"a":2}'), _reply('{"a":NaN}'), _reply('{"a":1e999}')):
            with self.subTest(response=raw):
                self.read.return_value = raw
                with self.assertRaises(ValueError) as error:
                    providers.Provider("openai").ask("critic", {})
                self.assertNotIn("private-key", str(error.exception))
        self.read.return_value = _reply("缺少分拍")
        with self.assertRaisesRegex(ValueError, "writer"):
            providers.Provider("openai").ask("writer", {})

    def test_network_failures_are_sanitized(self):
        for name, prefix in _REAL:
            os.environ.update({prefix + "_API_KEY": "private-key", prefix + "_MODEL": "base"})
            for exc in (URLError("private-key"), TimeoutError("private-key"),
                        HTTPError("https://example.invalid", 401, "private-key", {}, None)):
                with self.subTest(provider=name, failure=type(exc).__name__):
                    self.open.side_effect = exc
                    with self.assertRaisesRegex(ValueError, name) as error:
                        providers.Provider(name).ask("writer", {})
                    self.assertNotIn("private-key", str(error.exception))

    def test_missing_key_cli_exits_without_mock_output(self):
        for name, prefix in _REAL:
            with self.subTest(provider=name):
                workspace = self.folder / name
                result = subprocess.run(
                    [sys.executable, "-m", "director", "run", "--provider", name,
                     "--work-dir", str(workspace), "--source", "director/examples/source.md"],
                    cwd=_ROOT.parent, capture_output=True, encoding="utf-8", timeout=15,
                    env={prefix + "_API_KEY": "", prefix + "_MODEL": "base",
                         prefix + "_BASE_URL": "file:///invalid", "PYTHONDONTWRITEBYTECODE": "1",
                         "PYTHONUTF8": "1"})
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(prefix + "_API_KEY", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((workspace / "script.md").exists())
                state = json.loads((workspace / "state.json").read_text(encoding="utf-8"))
                self.assertEqual((state["phase"], state["script"]), ("READY", 0))
