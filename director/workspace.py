"""Single-writer workspaces. Publish state last, after the corresponding artifacts."""

import json
import os
import shlex
from pathlib import Path
from tempfile import NamedTemporaryFile


NEXT = {
    "READY": "write",
    "SCRIPT_REVIEW": "grill-script",
    "SCRIPT_LOCKED": "cast",
    "WAITING_ASSETS": "cast --manifest PATH",
    "CAST_REVIEW": "grill-cast",
    "CAST_LOCKED": "direct",
    "DRAFT_REVIEW": "grill-draft",
    "DONE": None,
}


def encode(value):
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _quote_arg(text: str) -> str:
    if os.name == "nt":
        if text and not any(ch in text for ch in ' \t"&()^|<>%;'):
            return text
        return '"' + text.replace('"', '\\"') + '"'
    return shlex.quote(text)


class Workspace:
    def __init__(self, root, provider=None):
        self.provider = provider
        self.root = Path(root).resolve()
        self.state = self.load("state.json") if (self.root / "state.json").exists() else {}

    def require(self, *phases):
        if not self.state:
            raise ValueError("工作区未初始化，请先 init")
        if self.state["phase"] not in phases:
            raise ValueError(f"当前阶段 {self.state['phase']}，需要 {' / '.join(phases)}")

    def text(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def load(self, name):
        return json.loads(self.text(name))

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                delete=False) as tmp:
            try:
                tmp.write(encode(data))
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def save(self, phase, **fields):
        self.state.update(fields, phase=phase, provider=self.provider)
        command = NEXT[phase]
        exe = "python" if os.name == "nt" else "python3"
        self.state["next"] = (f"{exe} -m director {command} --provider {self.provider} --work-dir {_quote_arg(str(self.root))}"
                              if command else None)
        self.put("state.json", self.state)

    def snapshot(self, name, number, data):
        path = Path(name)
        self.put(f"rounds/{path.stem}_r{number}{path.suffix}", data)
        self.put(name, data)

    def checked(self, name, number):
        path = Path(name)
        content = self.text(name)
        if self.text(f"rounds/{path.stem}_r{number}{path.suffix}") != content:
            if name == "script.md" and self.state["phase"] == "SCRIPT_REVIEW":
                raise ValueError("剧本与审阅快照不一致，请用 grill-script --sync-manual 登记手改稿")
            raise ValueError(f"{name} 与审阅版本不一致，请恢复快照后通过 grill 命令修改")
        return json.loads(content) if name.endswith(".json") else content
