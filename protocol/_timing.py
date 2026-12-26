"""Resolve one beat's planned times, then apply dialogue interruptions."""

import re
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush

_COLORS = {"gold", "red", "cyan", "muted"}
_EFFECTS = {"shake", "wave"}
# Match a tag, a run of literal text (including doubled brackets), or a stray bracket.
_TOKEN = re.compile(r"\[([^\[\]]*)\]|(?:[^\[\]]+|\[\[|\]\])+|[\[\]]")


def _compile_say(event, path, report):
    """Build playback spans and round the total visible text time only once."""
    spans, stack = [], []
    color, effects = None, set()
    visible = pauses = 0
    for token in _TOKEN.finditer(event["text"]):
        tag = token[1]
        if tag is None:
            if token[0] in ("[", "]"):
                report("E_RICH_TEXT_MISMATCH", path, token[0])
                return None
            text = token[0].replace("[[", "[").replace("]]", "]")
            spans.append(dict(type="text", text=text, color=color, effects=sorted(effects)))
            visible += len(text)
            continue
        if re.match(r"/?p(?:=|\s|$)", tag):
            ms = int(tag[2:]) if re.fullmatch(r"p=[1-9][0-9]{0,3}", tag) else 0
            if not 1 <= ms <= 3000:
                report("E_RICH_TEXT_PAUSE", path, tag[:40])
                return None
            spans.append(dict(type="pause", duration_ms=ms))
            pauses += ms
            continue

        name = tag.removeprefix("/")
        if name not in _COLORS and name not in _EFFECTS:
            report("E_RICH_TEXT_UNKNOWN_TAG", path, tag[:40])
            return None
        if tag.startswith("/"):
            if not stack or stack[-1][0] != name:
                report("E_RICH_TEXT_MISMATCH", path, tag)
                return None
            _, color, effects = stack.pop()
        else:
            stack.append((name, color, effects))
            if name in _COLORS:
                color = name
            else:
                effects = effects | {name}
    if stack:
        report("E_RICH_TEXT_MISMATCH", path, stack[-1][0])
        return None
    if not any(span.get("text", "").strip() for span in spans):
        report("E_STRUCTURE", path, "对白须含非空白可见字符")
        return None
    if visible > 25:
        report("W_DIALOGUE_TOO_LONG", path)
    event["rich_text_spans"] = spans
    cps = event["cps"]
    return (visible * 1000 + cps - 1) // cps + pauses


def schedule(events, path, report):
    """Return (source index, compiled event) pairs for structurally valid input."""
    indices = {}
    for i, event in enumerate(events):
        name = event["id"]
        if name in indices:
            report("E_EVENT_DUPLICATE", f"{path}[{i}].id", name)
            return []
        indices[name] = i

    graph = TopologicalSorter()
    for i, event in enumerate(events):
        if "after" in event:
            parent = event["after"]
            if parent not in indices:
                report("E_AFTER_UNKNOWN", f"{path}[{i}].after", parent)
                return []
            graph.add(i, indices[parent])
        else:
            graph.add(i)

    # Negative offsets can put a child before its parent in playback order.
    # Only an exact tie needs an extra dependency when draining the time heap.
    planned = {}
    ready = []
    waiting = defaultdict(list)
    try:
        for i in graph.static_order():
            event = events[i].copy()
            if "after" in event:
                parent = indices[event.pop("after")]
                start = planned[parent]["end_ms"] + event.pop("offset_ms", 0)
                if start < 0:
                    report("E_START_NEGATIVE", f"{path}[{i}].offset_ms", str(start))
                    return []
                if start == planned[parent]["start_ms"]:
                    waiting[parent].append(i)
                else:
                    heappush(ready, (start, i))
            else:
                start = event.pop("at_ms")
                heappush(ready, (start, i))
            duration = event.get("duration_ms", 0)
            if event["type"] == "say":
                duration = _compile_say(event, f"{path}[{i}].text", report)
                if duration is None:
                    return []
            elif event["type"] == "bgm_mix":
                duration = event.setdefault("fade_ms", 0)
            event.update(start_ms=start, end_ms=start + duration)
            planned[i] = event
    except CycleError as exc:
        # The cycle repeats its first node at the end. Do not blame descendants.
        for i in exc.args[1][:-1]:
            report("E_AFTER_CYCLE", f"{path}[{i}].after", events[i]["after"])
        return []

    ordered = []
    while ready:
        start, i = heappop(ready)
        event = planned[i]
        if "interrupts" in event:
            name = event["interrupts"]
            location = f"{path}[{i}].interrupts"
            if name not in indices:
                report("E_INTERRUPT_UNKNOWN", location, name)
                return []
            target = planned[indices[name]]
            if target["type"] != "say" and target is not event:
                report("E_INTERRUPT_TYPE", location, name)
                return []
            if not target["start_ms"] < start < target["end_ms"]:
                report("E_INTERRUPT_ORDER", location, name)
                return []
            # All dependencies use the original end, even after a cutoff.
            target["end_ms"] = start
        ordered.append((i, event))
        for child in waiting.get(i, ()):
            heappush(ready, (start, child))

    # A cut-in at the same time as the next line may have just shortened the old one.
    previous_end = 0
    for i, event in ordered:
        if event["type"] == "say":
            if event["start_ms"] < previous_end:
                report("E_DIALOGUE_OVERLAP", f"{path}[{i}]", event["id"])
            previous_end = max(previous_end, event["end_ms"])
    return ordered
