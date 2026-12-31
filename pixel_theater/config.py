"""Three-layer configuration isolation: Secrets (.env/OS) < Config (TOML) < Runtime Flags."""

from __future__ import annotations

import copy
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .errors import CLIError, EXIT_CONFIG

REPO_ROOT = Path(__file__).resolve().parent.parent

SECRET_KEYS = frozenset({
    "VOLCENGINE_API_KEY",
    "OPENAI_API_KEY",
    "HF_TOKEN_FOR_CODEX",
    "COLAB_WEBHOOK_TOKEN",
    "DATABASE_URL",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
})

_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:api_key|token|secret|password|passwd|credential)(?:$|_)|^database_url$",
    re.I,
)

# Maps legacy non-secret env vars to dotted TOML config paths.
_NON_SECRET_ENV_MAP = {
    "VOLCENGINE_MODEL": ("director.volc.model", str),
    "VOLCENGINE_BASE_URL": ("director.volc.base_url", str),
    "VOLCENGINE_REASONING_EFFORT": ("director.volc.reasoning_effort", str),
    "OPENAI_MODEL": ("director.openai.model", str),
    "OPENAI_BASE_URL": ("director.openai.base_url", str),
    "OPENAI_REASONING_EFFORT": ("director.openai.reasoning_effort", str),
    "DIRECTOR_HTTP_TIMEOUT": ("director.http_timeout_s", float),
    "VOLCENGINE_PLANNER_MODEL": ("studio.volc.planner_model", str),
    "VOLCENGINE_IMAGE_MODEL": ("studio.volc.image_model", str),
    "COLAB_WEBHOOK_URL": ("studio.colab.webhook_url", str),
    "COLAB_MODEL": ("studio.colab.model", str),
    "STUDIO_MAX_IMAGES": ("studio.max_images", int),
    "STUDIO_MAX_LOOKUPS": ("studio.max_lookups", int),
}

_DIRECTOR_ROLES = ("WRITER", "SCRIPT_CRITIC", "CASTING", "DIRECTOR", "CRITIC")

DEFAULTS = {
    "director": {
        "provider": "volc",
        "max_heal_rounds": 3,
        "http_timeout_s": 240,
        "volc": {
            "base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "model": "",
            "reasoning_effort": "",
            "roles": {},
        },
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "model": "",
            "reasoning_effort": "",
            "roles": {},
        },
    },
    "studio": {
        "provider": "volc",
        "grid_preset": "crisp",
        "perspective": "side_view",
        "palette": "endesga32",
        "candidates": 2,
        "budget": 40,
        "max_images": 40,
        "max_lookups": 128,
        "http_timeout_s": 180,
        "web_host": "127.0.0.1",
        "web_port": 8765,
        "volc": {
            "planner_model": "doubao-seed-2-2-turbo-261215",
            "image_model": "doubao-seedream-4-0-20260415",
        },
        "colab": {
            "webhook_url": "",
            "model": "",
        },
    },
    "stage": {
        "encoder": "auto",
        "mp4_fps": 60,
        "mp4_width": 3840,
        "mp4_height": 2160,
        "gif_fps": 30,
        "gif_scale": 4,
        "frame_scale": 4,
    },
    "paths": {
        "cartridges_dir": "cartridges",
        "runs_dir": "studio/runs",
    },
}


@dataclass
class ResolvedConfig:
    settings: dict
    sources: dict[str, str]
    secrets: dict[str, str]
    secret_sources: dict[str, str | None]
    loaded_files: list[str] = field(default_factory=list)
    migration_hints: list[str] = field(default_factory=list)
    repo_root: Path = REPO_ROOT

    def get(self, dotted: str, default=None):
        node = self.settings
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def has_secret(self, name: str) -> bool:
        return bool(self.secrets.get(name, "").strip())


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines without executing shell syntax."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        entry = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*", line)
        if not entry:
            continue
        key, value = entry.group(1), entry.group(2)
        if value.startswith(("'", '"')):
            quoted = re.fullmatch(r"""(['"])(.*)\1\s*(?:#.*)?""", value)
            if not quoted:
                raise CLIError(
                    "E_CONFIG_INVALID",
                    f".env 中的 {key} 引号不匹配",
                    EXIT_CONFIG,
                    hint="请检查 .env 中的引号是否成对闭合",
                )
            value = quoted.group(2)
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0]
        result[key] = value
    return result


def check_no_secrets_in_toml(data: dict, path: Path, prefix: str = "") -> None:
    """Block secrets from ever being stored in TOML config files."""
    for key, value in data.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if _SECRET_KEY_RE.search(key):
            raise CLIError(
                "E_SECRET_IN_CONFIG",
                f"{path.name} 包含机密字段 {full_key}，机密仅允许放在 .env 或系统环境变量",
                EXIT_CONFIG,
                hint="请移除 TOML 中的机密字段并改写到根目录 .env",
            )
        if isinstance(value, dict):
            check_no_secrets_in_toml(value, path, full_key)


def _merge(target: dict, sources: dict[str, str], patch: dict, label: str, prefix: str = "") -> None:
    for key, value in patch.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            _merge(target[key], sources, value, label, dotted)
        else:
            target[key] = value
            sources[dotted] = label


def _set_dotted(target: dict, sources: dict[str, str], dotted: str, value, label: str) -> None:
    parts = dotted.split(".")
    node = target
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    sources[dotted] = label


def _flatten_sources(data: dict, label: str, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        dotted = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_flatten_sources(value, label, dotted))
        else:
            out[dotted] = label
    return out


def _coerce(key: str, raw: str, caster):
    text = raw.strip()
    if not text:
        return None
    try:
        return caster(text)
    except ValueError:
        raise CLIError(
            "E_CONFIG_INVALID",
            f"环境变量 {key} 的值无法解析为 {caster.__name__}",
            EXIT_CONFIG,
        ) from None


def load_config(
    *,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    env: dict[str, str] | None = None,
    dotenv_path: Path | None = None,
) -> ResolvedConfig:
    root = Path(repo_root).resolve() if repo_root else REPO_ROOT
    proc_env = os.environ if env is None else env
    settings = copy.deepcopy(DEFAULTS)
    sources = _flatten_sources(settings, "default")
    loaded_files: list[str] = []

    toml_files = [
        (root / "theater.toml", "theater.toml"),
        (root / "theater.local.toml", "theater.local.toml"),
    ]
    if config_path is not None:
        cp = Path(config_path)
        if not cp.is_file():
            raise CLIError("E_CONFIG_MISSING", f"找不到配置文件 {cp}", EXIT_CONFIG)
        toml_files.append((cp, cp.name))

    for path, label in toml_files:
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise CLIError("E_CONFIG_INVALID", f"无法解析配置文件 {path}: {exc}", EXIT_CONFIG) from None
        check_no_secrets_in_toml(data, path)
        _merge(settings, sources, data, label)
        loaded_files.append(str(path))

    env_file = Path(dotenv_path) if dotenv_path else root / ".env"
    dotenv = parse_dotenv(env_file)
    if env_file.is_file():
        loaded_files.append(str(env_file))

    secrets: dict[str, str] = {}
    secret_sources: dict[str, str | None] = {}
    for key in sorted(SECRET_KEYS):
        if proc_env.get(key, "").strip():
            secrets[key] = proc_env[key].strip()
            secret_sources[key] = "env"
        elif dotenv.get(key, "").strip():
            secrets[key] = dotenv[key].strip()
            secret_sources[key] = ".env"
        else:
            secret_sources[key] = None

    migration_hints: list[str] = []
    for source_map, label in ((dotenv, ".env"), (proc_env, "env")):
        for env_key, (dotted, caster) in _NON_SECRET_ENV_MAP.items():
            if env_key not in source_map:
                continue
            val = _coerce(env_key, source_map[env_key], caster)
            if val is not None:
                _set_dotted(settings, sources, dotted, val, label)
                if label == ".env":
                    migration_hints.append(f"{env_key} 可迁移至 theater.local.toml ({dotted})")
        for provider, prefix in (("volc", "VOLCENGINE"), ("openai", "OPENAI")):
            for role in _DIRECTOR_ROLES:
                for field_name, suffix in (("model", "MODEL"), ("reasoning_effort", "REASONING_EFFORT")):
                    env_key = f"{prefix}_{role}_{suffix}"
                    if env_key in source_map and source_map[env_key].strip():
                        key_name = role.lower()
                        dotted = f"director.{provider}.roles.{key_name}.{field_name}"
                        _set_dotted(settings, sources, dotted, source_map[env_key].strip(), label)

    return ResolvedConfig(
        settings=settings,
        sources=sources,
        secrets=secrets,
        secret_sources=secret_sources,
        loaded_files=loaded_files,
        migration_hints=migration_hints,
        repo_root=root,
    )


def scrub(text: str, secrets: dict[str, str]) -> str:
    """Redact any loaded secret value from user-facing output or errors."""
    if not text or not secrets:
        return text
    result = text
    for value in sorted((v for v in secrets.values() if len(v) >= 6), key=len, reverse=True):
        result = result.replace(value, "[REDACTED]")
    return result


def child_env(
    cfg: ResolvedConfig,
    *,
    extra: dict[str, str] | None = None,
    include_secrets: bool = True,
) -> dict[str, str]:
    """Build an isolated subprocess environment from resolved config and optional secrets."""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    mapping = {
        "DIRECTOR_HTTP_TIMEOUT": str(cfg.get("director.http_timeout_s", 240)),
        "VOLCENGINE_BASE_URL": str(cfg.get("director.volc.base_url", "")),
        "VOLCENGINE_MODEL": str(cfg.get("director.volc.model", "")),
        "VOLCENGINE_REASONING_EFFORT": str(cfg.get("director.volc.reasoning_effort", "")),
        "OPENAI_BASE_URL": str(cfg.get("director.openai.base_url", "")),
        "OPENAI_MODEL": str(cfg.get("director.openai.model", "")),
        "OPENAI_REASONING_EFFORT": str(cfg.get("director.openai.reasoning_effort", "")),
        "VOLCENGINE_PLANNER_MODEL": str(cfg.get("studio.volc.planner_model", "")),
        "VOLCENGINE_IMAGE_MODEL": str(cfg.get("studio.volc.image_model", "")),
        "COLAB_WEBHOOK_URL": str(cfg.get("studio.colab.webhook_url", "")),
        "COLAB_MODEL": str(cfg.get("studio.colab.model", "")),
        "STUDIO_MAX_IMAGES": str(cfg.get("studio.max_images", 40)),
        "STUDIO_MAX_LOOKUPS": str(cfg.get("studio.max_lookups", 128)),
    }
    for k, v in mapping.items():
        if v:
            env[k] = v

    for provider, prefix in (("volc", "VOLCENGINE"), ("openai", "OPENAI")):
        roles = cfg.get(f"director.{provider}.roles", {}) or {}
        for role_name, role_cfg in roles.items():
            if not isinstance(role_cfg, dict):
                continue
            if role_cfg.get("model"):
                env[f"{prefix}_{role_name.upper()}_MODEL"] = str(role_cfg["model"])
            if role_cfg.get("reasoning_effort"):
                env[f"{prefix}_{role_name.upper()}_REASONING_EFFORT"] = str(role_cfg["reasoning_effort"])

    if include_secrets:
        for k, v in cfg.secrets.items():
            env[k] = v
    else:
        for k in SECRET_KEYS:
            env.pop(k, None)

    if extra:
        for k, v in extra.items():
            if v is not None:
                env[k] = str(v)
    return env
