"""Structured review, producer decisions and beat-level isolation."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass


def blind(text):
    # Apply to all untrusted text entering the writing room, including revisions.
    material = re.sub(r"\[(BGM|SFX|静音|状态[+-]|道具[+-]):", r"[\1：", text)
    if re.search(r'(?i)\b(?:pack_id|asset_id|logical_canvas|logical_size|at_ms|duration_ms|'
                 r'camera\.zoom|pixel_snap|safe_height|voice_blip|grid_preset)\b|manifest\.json|'
                 r'(?<![\w.-])[\w.-]+:[\w.-]+|\d+\s*(?:px|ms\b|毫秒|像素|[x×]\s*\d+)'
                 r'|镜头[^，。\n]{0,10}\d+(?:\.\d+)?\s*倍|[\[(（]\s*-?\d+(?:\.\d+)?\s*[,，]\s*-?\d+(?:\.\d+)?\s*[\])）]|'
                 r'(?:position|zoom|\b[xy])["\']?\s*[:=：]\s*[-\d\[]', material):
        raise ValueError("盲写材料含库存引用或工程参数，请移除后重试")
    return text


def check_script(text):
    if (not isinstance(text, str) or not text.startswith("# ")
            or not re.search(r"(?m)^### Beat .+\[(Live|Spotlight|Overlay)\]", text)):
        raise ValueError("编剧应返回含分拍通道的 Markdown 剧本")
    return blind(text)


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
        match = re.fullmatch(r"(P[01])\s+([^/\s]+)[/\s]([^\s]+)\s+(.+)", line.strip())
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

    def select(self, review, draft=None):
        items = review["items"]
        if any(i < 1 or i > len(items) for i in self.reject):
            raise ValueError("驳回编号越界")
        if self.approve and (self.notes or self.accept):
            raise ValueError("批准和返工不能同时指定")
        selected = [t for i, t in enumerate(items, 1) if i not in self.reject]
        if self.auto:
            if not any(t["priority"] == "P0" for t in selected):
                self.approve = True
            elif draft is not None:
                selected = [t for t in selected if t["priority"] == "P0"]
        if draft is not None and self.notes:
            selected.extend(human_tickets(self.notes))
        # The original summary can repeat rejected suggestions. Never pass it
        # back to a creative role when the producer has filtered the list.
        summary = review["summary"]
        if not self.approve and (self.reject or len(selected) != len(items)):
            summary = "仅落实下列有效意见。"
        return validate_review(dict(summary=summary, items=selected), draft)


def interactive(review, draft=False):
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
    action = input("输入 approve 批准、revise 返工，其他暂停 > ").strip()
    if action not in ("approve", "revise"):
        return None
    return Decision(approve=action == "approve", accept=action == "revise",
                    reject=tuple(rejected), notes="\n".join(notes))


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
