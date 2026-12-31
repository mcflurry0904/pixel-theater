"""Structured review, producer decisions and beat-level isolation."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass


_REFERENCE = re.compile(r"(?<![\w.-])\w[\w.-]*:\w[\w.-]*", re.ASCII)
_PARAMETERS = re.compile(
    r'\b(?:pack_id|asset_id|logical_canvas|logical_size|at_ms|duration_ms|'
    r'camera\.zoom|pixel_snap|safe_height|voice_blip|grid_preset)\b|manifest\.json|'
    r'\d+\s*(?:px|像素|[x×]\s*\d+)|镜头[^，。\n]{0,10}\d+(?:\.\d+)?\s*倍|'
    r'[\[(（]\s*-?\d+(?:\.\d+)?\s*[,，]\s*-?\d+(?:\.\d+)?\s*[\])）]|'
    r'(?:position|zoom|\b[xy])["\']?\s*[:=：]\s*[-\d\[]', re.ASCII | re.I)
_SOURCE_FORBIDDEN = re.compile(
    r'\b(?:pack_id|asset_id|asset_packs|logical_canvas|logical_size|at_ms|duration_ms|'
    r'camera\.zoom|pixel_snap|safe_height|voice_blip|grid_preset)\b|'
    r'manifest\.json|builtin_apu:[\w.-]+',
    re.ASCII | re.I,
)
_CHANNEL = re.compile(r"\[(live|spotlight|overlay)\]", re.I)


def blind(text, *, source=False):
    if source:
        if _SOURCE_FORBIDDEN.search(text):
            raise ValueError("盲写材料含库存引用或工程参数，请移除后重试")
        return text
    # Preserve numeric times and scores, and the colon introducing a dramatic cue.
    material = re.sub(r"\[(BGM|SFX|Cut-in|静音|状态[+-]|道具[+-]):", r"[\1：", text, flags=re.I)
    asset = any(re.search(r"[A-Za-z]", ref[0]) for ref in _REFERENCE.finditer(material))
    if asset or _PARAMETERS.search(material):
        raise ValueError("盲写材料含库存引用或工程参数，请移除后重试")
    if re.search(r"\d+\s*(?:ms\b|毫秒)", material, re.ASCII | re.I):
        raise ValueError("剧本及补刀禁写毫秒时间轴，句内停顿请使用 [p=<ms>]")
    return text


def check_script(text):
    text = text.strip() if isinstance(text, str) else ""
    if not re.match(r"# [ \t]*\S", text):
        raise ValueError("剧本缺少 # 标题")
    lines = text.splitlines()
    beats = [i for i, line in enumerate(lines) if re.match(r"^###\s+Beat\b", line, re.I)]
    if not beats:
        raise ValueError("编剧应返回含分拍通道的 Markdown 剧本")
    for i in beats:
        if len(_CHANNEL.findall(lines[i])) != 1:
            raise ValueError(f"第 {i + 1} 行 Beat 须有一个合法通道")
        lines[i] = _CHANNEL.sub(lambda m: f"[{m[1].capitalize()}]", lines[i])
    return blind("\n".join(lines))


def beat_map(draft):
    pairs = {}
    for scene in draft["scenes"]:
        for beat in scene["beats"]:
            pair = scene["id"], beat["id"]
            if not all(isinstance(part, str) and part for part in pair):
                raise ValueError("返工拍号无效")
            if pair in pairs:
                raise ValueError("返工拍号重复")
            pairs[pair] = beat
    return pairs


def ticket_key(item):
    return item["scene_id"], item["beat_id"]


def validate_review(result, draft=None):
    if (not isinstance(result, dict) or not isinstance(result.get("summary"), str)
            or not result["summary"].strip() or not isinstance(result.get("items"), list)):
        raise ValueError("审查结果需要 summary 和 items")
    fields = ["question"] if draft is None else ["scene_id", "beat_id", "issue"]
    pairs = beat_map(draft) if draft is not None else {}
    for item in result["items"]:
        if (not isinstance(item, dict) or item.get("priority") not in ("P0", "P1")
                or not all(isinstance(item.get(k), str) and item[k].strip()
                           for k in [*fields, "direction"])):
            raise ValueError("修改单条目字段或优先级无效")
        if draft is not None and ticket_key(item) not in pairs:
            raise ValueError(f"修改单指向未知场拍 {ticket_key(item)}")
    return result


def render(review, draft=False, notes=""):
    title = "审片修改单 · 给复核台的 30 秒摘要" if draft else "剧本拷打单"
    lines = ["# " + title, review["summary"]]
    for i, item in enumerate(review["items"], 1):
        target = " / ".join(ticket_key(item)) if draft else "追问"
        lines.append(f"## {i}. {item['priority']} · {target}\n\n"
                     f"{item['issue' if draft else 'question']}\n\n修改方向 — {item['direction']}")
    if notes:
        lines.extend(["## 人类补刀", notes])
    return "\n\n".join(lines) + "\n"


def human_tickets(text):
    text = text.strip()
    if text.startswith(("[", "{")):
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            data = data["items"]
        if not data:
            raise ValueError("人工修改单不能为空")
        return data if isinstance(data, list) else [data]
    items = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"(P[01])\s+([^/\s]+)(?:\s*/\s*|\s+)([^/\s]+)\s+(.+)", line.strip())
        if not match:
            raise ValueError("每行一张票，格式如 P1 s1 b3 延长停顿")
        priority, scene, beat, note = match.groups()
        items.append(dict(priority=priority, scene_id=scene, beat_id=beat,
                          issue="人类补刀", direction=note))
    return items


@dataclass
class Decision:
    approve: bool = False
    accept: bool = False
    reject: tuple = ()
    notes: str = ""
    auto: bool = False

    def __post_init__(self):
        self.notes = self.notes.strip()

    def check_intent(self):
        if self.approve and (self.notes or self.accept):
            raise ValueError("批准和返工不能同时指定")
        if not (self.approve or self.accept or self.reject or self.notes or self.auto):
            raise ValueError("无有效返工项，请补充意见、采纳 AI 条目或明确批准")

    def select(self, review, draft=None):
        self.check_intent()
        items = review["items"]
        if any(i < 1 or i > len(items) for i in self.reject):
            raise ValueError("驳回编号越界")
        selected = []
        if self.approve or self.auto or self.accept or self.reject:
            selected = [t for i, t in enumerate(items, 1) if i not in self.reject]
        if self.auto:
            if not any(t["priority"] == "P0" for t in selected):
                self.approve = True
            elif draft is not None:
                selected = [t for t in selected if t["priority"] == "P0"]
        # The original summary can repeat rejected suggestions. Never pass it
        # back to a creative role when the producer has filtered the list.
        summary = review["summary"]
        if not self.approve and (not selected or len(selected) != len(items)):
            summary = "仅落实下列有效意见。"
        if draft is not None and self.notes:
            selected.extend(human_tickets(self.notes))
        if not self.approve and not selected and not self.notes:
            raise ValueError("无有效返工项，请补充意见、采纳 AI 条目或明确批准")
        return validate_review(dict(summary=summary, items=selected), draft)


def interactive(review, draft=False):
    action = input("输入 approve 批准、revise 返工、pause 暂停 > ").strip()
    if action == "approve":
        return Decision(approve=True)
    if action != "revise":
        return None
    rejected = []
    for index, item in enumerate(review["items"], 1):
        print(encode_item(item))
        while (answer := input(f"第 {index} 条采纳 y / 驳回 n / 暂停 q > ").strip()) not in ("y", "n", "q"):
            print("请输入 y、n 或 q")
        if answer == "q":
            return None
        if answer == "n":
            rejected.append(index)
    prompt = "P1 场号 拍号 修改方向" if draft else "自由意见"
    notes = []
    while line := input(f"补刀（{prompt}，回车结束）> ").strip():
        notes.append(line)
    return Decision(accept=True, reject=tuple(rejected), notes="\n".join(notes))


def encode_item(item):
    return " · ".join(str(value) for value in item.values())


def merge_locked(original, candidate, allowed):
    """Never trust candidate order, scope or scene metadata, even during healing."""
    merged = deepcopy(original)
    before = beat_map(merged)
    try:
        proposed = beat_map(candidate)
    except (KeyError, TypeError):
        raise ValueError("返工稿缺少有效场拍") from None
    if not allowed <= proposed.keys() or not allowed <= before.keys():
        raise ValueError("返工稿缺少被点名的场拍")
    blocked = []

    def fingerprint(value):
        # Python compares 1 == True == 1.0, while the protocol distinguishes all three.
        return json.dumps(value, sort_keys=True, ensure_ascii=False)

    for pair in sorted(before.keys() | proposed.keys()):
        if pair in allowed:
            before[pair].clear()
            before[pair].update(deepcopy(proposed[pair]))
        elif fingerprint(before.get(pair)) != fingerprint(proposed.get(pair)):
            blocked.append(dict(scene_id=pair[0], beat_id=pair[1]))

    # Compare everything except beat bodies, including order and additions.
    def structure(doc):
        return dict(doc, scenes=[dict(s, beats=[b["id"] for b in s["beats"]])
                                 for s in doc["scenes"]])

    if fingerprint(structure(original)) != fingerprint(structure(candidate)):
        blocked.append({"scope": "场次、顺序或全局字段"})
    return merged, blocked
