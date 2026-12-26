"""Resolve one beat's planned times, then apply dialogue interruptions."""

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from heapq import heappop, heappush


def _duration(event):
    if event["type"] == "say":
        cps = event["cps"]
        return (len(event["text"]) * 1000 + cps - 1) // cps
    return event.get("duration_ms", 0)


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
            event.update(start_ms=start, end_ms=start + _duration(event))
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
            previous_end = event["end_ms"]
    return ordered
