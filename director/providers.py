"""Stateless, text-only role calls. No history, tools or implicit test backend."""

import json
import math
import os
import re
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from . import grill

_PROMPTS = Path(__file__).resolve().parent / "prompts"
_ENV = _PROMPTS.parents[1] / ".env"
_DEFAULT_TIMEOUT = 240
_ENDPOINTS = {
    "volc": ("VOLCENGINE", "https://ark.cn-beijing.volces.com/api/v3"),
    "openai": ("OPENAI", "https://api.openai.com/v1"),
}
ROLES = ("writer", "script_critic", "casting", "director", "critic")


def _settings(prefix):
    """Read simple KEY=value lines without executing or exporting anything."""
    settings = {}
    if _ENV.is_file():
        for line in _ENV.read_text(encoding="utf-8-sig").splitlines():
            entry = re.fullmatch(r"\s*(?:export\s+)?(\w+)\s*=\s*(.*?)\s*", line)
            if not entry or entry[1] in os.environ:
                continue
            if not entry[1].startswith(prefix + "_") and entry[1] != "DIRECTOR_HTTP_TIMEOUT":
                continue
            value = entry[2]
            if value.startswith(("'", '"')):
                quoted = re.fullmatch(r"""(['"])(.*)\1\s*(?:#.*)?""", value)
                if not quoted:
                    raise ValueError(f".env 中的 {entry[1]} 引号不匹配")
                value = quoted[2]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0]
            settings[entry[1]] = value
    settings.update({k: v for k, v in os.environ.items() if k.startswith(prefix + "_")})
    return settings


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("JSON 键重复")
    return result


def _finite(number):
    value = float(number)
    if not math.isfinite(value):
        raise ValueError("非法数字")
    return value


def _unwrap(content, role):
    """Remove only a single fence that encloses the entire response."""
    if not isinstance(content, str):
        raise ValueError(f"{role} 响应须为文本")
    text = content.strip()
    lines = text.split("\n")
    fences = [i for i, line in enumerate(lines) if line.lstrip().startswith("```")]
    if not fences:
        return text
    if (fences != [0, len(lines) - 1] or lines[-1].strip() != "```"
            or lines[0][3:].strip().lower() not in ("", "json", "markdown", "md")):
        raise ValueError(f"{role} 响应只能包含一个完整的外层代码围栏")
    return "\n".join(lines[1:-1]).strip()


def _object(raw, label):
    try:
        data = json.loads(raw, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
        if isinstance(data, dict):
            json.dumps(data, ensure_ascii=False).encode("utf-8")  # Reject unpaired surrogates.
            return data
    except (ValueError, RecursionError):
        pass
    raise ValueError(f"{label} 未返回有效的 JSON 对象")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(base, key, payload, label, default_timeout=_DEFAULT_TIMEOUT):
    try:
        timeout = float(os.environ.get("DIRECTOR_HTTP_TIMEOUT", default_timeout))
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError
    except ValueError:
        raise ValueError("DIRECTOR_HTTP_TIMEOUT 须为有限的正数秒") from None

    # Never include request headers, server response bodies or remote URLs in errors.
    try:
        base = base.strip().rstrip("/")
        parts = urlsplit(base)
        if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or any(c.isspace() for c in base)):
            raise ValueError
        url = base if base.endswith("/chat/completions") else base + "/chat/completions"
        request = urllib.request.Request(url, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                         {"Content-Type": "application/json"})
        request.add_unredirected_header("Authorization", "Bearer " + key)
        with urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"{label} 请求失败，HTTP {exc.code}") from None
    except (OSError, HTTPException, ValueError, OverflowError):
        raise ValueError(f"{label} 请求失败，请检查网络、端点配置与凭证") from None

    data = _object(raw, label)
    try:
        choice = data["choices"][0]
        message = choice["message"]
        content = message["content"]
        if (choice.get("finish_reason", "stop") == "stop" and not message.get("refusal")
                and isinstance(content, str) and content.strip() and key not in content):
            content.encode("utf-8")
            return content
    except (KeyError, IndexError, TypeError, UnicodeError):
        pass
    raise ValueError(f"{label} 响应结构非法、拒绝回答或输出不完整")


class Provider:
    def __init__(self, name: str, models: dict | None = None, efforts: dict | None = None):
        if name not in (*_ENDPOINTS, "mock"):
            raise ValueError("provider 只支持 volc、openai、mock")
        self.name = name
        self.models = dict(models or {})
        self.efforts = dict(efforts or {})
        if (self.models.keys() | self.efforts.keys()) - set(ROLES):
            raise ValueError("模型或推理强度指定了未知角色")

    def ask(self, role: str, context: dict) -> str | dict:
        if role not in ROLES:
            raise ValueError("未知角色")
        messages = [
            {"role": "system", "content": (_PROMPTS / f"{role}.md").read_text(encoding="utf-8")},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False, allow_nan=False)},
        ]
        content = _unwrap(self.complete(role, messages), role)
        if role == "writer":
            try:
                return grill.check_script(content)
            except ValueError as exc:
                raise ValueError(f"writer 剧本无效，{exc}") from None
        return _object(content, role)

    def complete(self, role: str, messages: list[dict]) -> str:
        if self.name == "mock":
            from .mock import respond

            result = respond(role, json.loads(messages[1]["content"]))
            return result if role == "writer" else json.dumps(result, ensure_ascii=False, allow_nan=False)

        prefix, default_url = _ENDPOINTS[self.name]
        settings = _settings(prefix)

        def setting(field):
            return settings.get(f"{prefix}_{role.upper()}_{field}", settings.get(f"{prefix}_{field}", ""))

        key = settings.get(prefix + "_API_KEY", "").strip()
        if not key:
            raise ValueError(f"{self.name} 缺少 {prefix}_API_KEY")
        if not re.fullmatch("[!-~]+", key):
            raise ValueError(f"{prefix}_API_KEY 格式非法")
        model = self.models.get(role, setting("MODEL")).strip()
        if not model:
            raise ValueError(f"{role} 缺少 {prefix}_MODEL 或 {prefix}_{role.upper()}_MODEL")
        effort = self.efforts.get(role, setting("REASONING_EFFORT")).strip()
        payload = {"messages": messages, "model": model}
        if effort:
            payload["reasoning_effort"] = effort
        base = settings.get(prefix + "_BASE_URL", default_url)
        timeout = settings.get("DIRECTOR_HTTP_TIMEOUT", _DEFAULT_TIMEOUT)
        return _post(base, key, payload, f"{self.name} {role}", timeout)
