"""Read-only checks for package boundaries and the diagnostic catalog."""

import ast
import json
import re
import sys
from pathlib import Path
from textwrap import dedent

from .validator import ERRORS, WARNINGS

_ROOT = Path(__file__).resolve().parent
_CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_CODES = re.compile(r"(?<![A-Za-z0-9_])[EW]_[A-Z0-9][A-Z0-9_]*(?![A-Za-z0-9_])")
_LOADERS = {"__import__", "import_module", "exec", "eval"}


def _coupling(root):
    # Construct markers from fragments so this source is scanned like every
    # other file. Also recognize installed titles, without depending on any.
    markers = ["软" + "件架构", "会" + "议记录", "会" + "议纪要", "订" + "单",
               "支" + "付", "电" + "商", "购" + "物车", "数" + "据库", "微" + "服务"]
    names = [p.name for p in (root.parent / "cartridges").glob("*")
             if p.is_dir() and not p.name.startswith(".")]
    patterns = [re.escape(term) for term in markers]
    patterns += [rf"(?<![\w-]){re.escape(name)}(?![\w-])" for name in names]
    patterns += [r"\b(?:project|business|tenant|payment|customer|order)[_-]?(?:id|name|service)\b",
                 r"(?:git@[^:\s]+:|https?://[^/\s]+/)[\w.-]+/[\w.-]+\.git\b"]
    return re.compile("|".join(patterns), re.I)


def _imports(source, file, root):
    try:
        tree = ast.parse(source, filename=str(file))
    except SyntaxError as exc:
        raise AssertionError(f"{file} 语法无效，行 {exc.lineno}") from exc
    for node in ast.walk(tree):
        name = getattr(node, "id", None) or getattr(node, "attr", None)
        if isinstance(node, ast.alias):
            name = node.name
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "getattr" and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)):
            name = node.args[1].value
        if name in _LOADERS:
            raise AssertionError(f"{file}:{node.lineno} 无法静态检查动态加载 {name}")
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = ["." * node.level + (node.module or "")]
        else:
            continue
        for module in modules:
            top, _, suffix = module.partition(".")
            if top in sys.stdlib_module_names:
                continue
            if top in ("", "protocol") and not module.startswith(".."):
                target = root.joinpath(*suffix.split("."))
                if target.with_suffix(".py").is_file() or (target / "__init__.py").is_file():
                    continue
            raise AssertionError(f"{file}:{node.lineno} 非标准库或包外导入 {module}")
    return tree


def _doc_imports(text, file, root):
    fences = re.compile(r"(?ms)^```(?:python|py)[ \t]*\n(.*?)^```")
    for block in fences.findall(text):
        _imports(dedent(block), file, root)
    # Also inspect simple examples outside code fences.
    for line in fences.sub("", text).splitlines():
        source = line.strip(" \t`")
        if re.match(r"(?:from [\w.]+ )?import [\w.]+", source):
            _imports(source, file, root)


def _fields(node):
    if isinstance(node, dict):
        yield from node.get("properties", {})
        for value in node.values():
            yield from _fields(value)
    elif isinstance(node, list):
        for value in node:
            yield from _fields(value)


def check_hygiene(root=_ROOT):
    """Check UTF-8 sources in a package tree. Return the number inspected."""
    root = Path(root)
    catalog = set(ERRORS) | set(WARNINGS)
    blocked = _coupling(root)
    used, fields = set(), set()
    count = 0
    for file in sorted(root.rglob("*")):
        rel = file.relative_to(root)
        if _CACHES.intersection(rel.parts) or not file.is_file():
            continue
        try:
            text = file.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            if file.suffix in {".py", ".pyi", ".json", ".md", ".txt"}:
                raise AssertionError(f"{rel} 需要 UTF-8") from None
            continue
        if not text:
            continue
        count += 1
        match = blocked.search(text)
        if match:
            raise AssertionError(f"{rel} 含外部耦合词 {match.group()}")
        unknown = set(_CODES.findall(text)) - catalog
        if unknown:
            raise AssertionError(f"{rel} 未登记诊断码 {sorted(unknown)}")
        if file.suffix in {".py", ".pyi", ".pyw"}:
            tree = _imports(text, rel, root)
            if file.name in {"validator.py", "simulator.py", "_timing.py", "_schema.py"}:
                for node in tree.body:
                    if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) in {"ERRORS", "WARNINGS"}:
                        continue
                    used.update(_CODES.findall(ast.unparse(node)))
        elif file.name.endswith(".schema.json"):
            schema = json.loads(text)
            fields.update(_fields(schema))
            if "event" in schema["$defs"]:
                fields.update(schema["$defs"]["event"]["properties"]["type"]["enum"])
        elif file.suffix in {".md", ".txt", ".rst"}:
            _doc_imports(text, rel, root)
    spec = (root / "SPEC.md").read_text(encoding="utf-8")
    rows = re.findall(r"(?m)^\|\s*([EW]_[A-Z0-9_]+)\s*\|", spec)
    if set(rows) != catalog or len(rows) != len(catalog):
        raise AssertionError(f"SPEC 诊断表重复或不一致 {sorted(set(rows) ^ catalog)}")
    if used != catalog:
        raise AssertionError(f"运行时代码与诊断表不一致 {sorted(used ^ catalog)}")
    missing = fields - set(re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*", spec))
    if missing:
        raise AssertionError(f"SPEC 缺少字段或事件 {sorted(missing)}")
    return count
