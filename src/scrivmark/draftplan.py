"""Read-only draft preview on one snapshot, shared by the CLI and viewer."""

import re
from bisect import bisect_right
from itertools import groupby

from .errors import Conflict, ScrivError

_PARAGRAPH = re.compile(r"\n(?:[ \t]*\n)+")
# Treat doubtful boundaries (initials, abbreviations, markup) as one passage.
_SENTENCE = re.compile(r"(?:[?!]|\b(?!(?:approx|incl|excl|resp|supp|figs|refs|misc)\.)[a-z]{4,}\.)\s+(?=[A-Z])")


def overlap(s: int, e: int, x: int, y: int) -> bool:
    return (s < y and x < e) or s == e == x == y


def _groups(items: list[dict], edge: str) -> list[list[str]]:
    pending = {i["id"]: i[edge] for i in items if i[edge]}
    groups = []
    while pending:
        queue = [next(iter(pending))]
        group = []
        while queue:
            did = queue.pop()
            if did in pending:
                group.append(did)
                queue.extend(pending.pop(did))
        groups.append(group)
    return groups


def _passage(text, bounds, s, e):
    start = bounds[bisect_right(bounds, s) - 1]
    end = bounds[bisect_right(bounds, max(s, e - 1))]
    return start, max(e, start + len(text[start:end].rstrip("\n")))


def _describe(d, text, bounds):
    a, w = d["anchor"], d["where"]
    history = [dict(h, by=d["by"]) if d.get("by") and not h.get("by") else h for h in d.get("history", [])]
    item = {"id": d["id"], "by": d.get("revised_by") or d.get("by"), "file": a["file"], "exact": a["exact"],
            "body": d["body"], "wording": d["wording"], "history": history,
            "conflicts": [], "nearby": [], "reason": None}
    if w["state"] != "ok":
        item["reason"] = "The passage is missing or ambiguous."
        return item
    s, e = w["range"]
    p, q = _passage(text, bounds, s, e)
    item.update(range=[s, e], line=text.count("\n", 0, s) + 1, passage=[p, q], before=text[p:q])
    if d["wording"] is None and not d["body"].strip():
        item["reason"] = "There is no comment or wording to keep."
    if d["wording"] is not None:
        if not a.get("selection", {}).get("replaceable", True):
            item["reason"] = "This selection is for discussion only."
        elif w["how"] not in ("exact", "moved") or text[s:e] != a["exact"]:
            item["reason"] = "The quoted passage was edited."
        else:
            item["after"] = text[p:s] + d["wording"] + text[e:q]
    return item


def _relations(items, text):
    active = []
    for item in items:
        if "after" not in item:
            continue
        s, e = item["range"]
        active = [i for i in active if i["passage"][1] >= s]
        for other in active:
            x, y = other["range"]
            if overlap(s, e, x, y):
                edge = "conflicts"
            elif not _PARAGRAPH.search(text, y, s) and not _SENTENCE.search(text, y, s + 1):
                edge = "nearby"
            else:
                continue
            item[edge].append(other["id"])
            other[edge].append(item["id"])
        active.append(item)


def _selected(items, choices):
    if choices is None:
        return {i["id"]: {"action": "keep"} for i in items
                if not any(i[k] for k in ("reason", "conflicts", "nearby"))}
    if not isinstance(choices, list):
        raise ScrivError("Select drafts by ID.")
    selected = {}
    ids = {i["id"] for i in items}
    for choice in choices:
        if not isinstance(choice, dict) or set(choice) - {"id", "action", "body", "wording"} or not all(
                isinstance(v, str) for v in choice.values()):
            raise ScrivError("Invalid draft choice.")
        did = choice.get("id")
        if did not in ids or did in selected:
            raise Conflict(f"Unknown or repeated draft {did}.")
        action = choice.get("action")
        if (action not in ("keep", "comment", "separate", "drop")
                or ("wording" in choice and action != "keep")
                or ("body" in choice and action == "drop")):
            raise ScrivError(f"Invalid action for {did}.")
        selected[did] = choice
    return selected


def _shared(item, choice):
    action = choice["action"]
    separate = action == "separate"
    body = choice.get("body", "" if separate else item["body"])
    wording = choice.get("wording", item["wording"]) if action == "keep" else None
    if wording is not None:
        if "after" not in item:
            raise Conflict(f"{item['id']}: {item['reason'] or 'No wording to apply.'}")
        wording = wording.replace("\r\n", "\n").replace("\r", "\n")
    elif not body.strip():
        raise Conflict(f"{item['id']}: write a comment or choose another action.")
    return {"body": body, "wording": wording, "by": item["by"],
            "history": [] if separate else item["history"]}


def _edits(items):
    edits = []
    for item in items:
        wording = item.get("shared", {}).get("wording")
        if wording is None:
            continue
        s, e = item["range"]
        prev = edits[-1] if edits and edits[-1]["file"] == item["file"] else None
        if prev and overlap(s, e, *prev["range"]):
            if item["range"] != prev["range"] or wording != prev["wording"]:
                raise Conflict(f"{prev['ids'][0]} and {item['id']} propose competing wording. Choose one.")
            prev["ids"].append(item["id"])
            continue
        edits.append({"file": item["file"], "range": item["range"], "wording": wording, "ids": [item["id"]]})
    return edits


def changes(text, edits, start=0, end=None):
    parts, spans, pos, shift = [], {}, start, 0
    for edit in edits:
        s, e = edit["range"]
        wording = edit["wording"]
        parts.extend((text[pos:s], wording))
        for did in edit["ids"]:
            spans[did] = (s + shift, s + shift + len(wording))
        shift += len(wording) - (e - s)
        pos = e
    return "".join(parts) + text[pos:end], spans


def _paragraphs(edits, texts, lookup):
    result = []
    for edit in edits:
        item = lookup[edit["ids"][0]]
        p, q = item["passage"]
        if result and result[-1]["file"] == item["file"] and p <= result[-1]["end"]:
            result[-1]["end"] = max(result[-1]["end"], q)
        else:
            result.append({"file": item["file"], "start": p, "end": q, "edits": []})
        result[-1]["edits"].append(edit)
    for row in result:
        text, p, q = texts[row["file"]], row.pop("start"), row.pop("end")
        chunk = row.pop("edits")
        row.update(ids=[i for e in chunk for i in e["ids"]], before=text[p:q], after=changes(text, chunk, p, q)[0])
    return result


def build(drafts, texts, choices):
    items = []
    for rel, group in groupby(drafts, key=lambda d: d["anchor"]["file"]):
        text = texts[rel] or ""
        bounds = [0, *(m.end() for m in _PARAGRAPH.finditer(text)), len(text) + 1]
        here = [_describe(d, text, bounds) for d in group]
        _relations(here, text)
        items.extend(here)
    groups, nearby = _groups(items, "conflicts"), _groups(items, "nearby")
    selected = _selected(items, choices)
    left, lookup = [], {i["id"]: i for i in items}
    for item in items:
        did = item["id"]
        choice = selected.get(did, {"action": "defer"})
        item["action"] = choice["action"]
        if item["action"] in ("defer", "separate"):
            reason = item["reason"] or "Deferred."
            if item["action"] == "separate":
                reason = "A separate comment leaves this draft private."
            elif item["conflicts"]:
                reason = "Competing wording with " + ", ".join(item["conflicts"])
            elif item["nearby"]:
                reason = "Review the combined wording with " + ", ".join(item["nearby"])
            left.append({"id": did, "reason": reason})
        if item["action"] not in ("defer", "drop"):
            item["shared"] = _shared(item, choice)
    edits = _edits(items)
    applied = {did for edit in edits for did in edit["ids"]}
    confirm = any(i.get("shared", {}).get("history") or (
        i["id"] in applied and applied.intersection(i["nearby"] + i["conflicts"])) for i in items)
    combinations = []
    for group in nearby:
        ids = set(group)
        peers = [i for i in items if i["id"] in ids and not i["conflicts"]]
        if len(peers) > 1:
            trial = _edits([dict(i, shared={"wording": i["wording"]}) for i in peers])
            combinations.extend(_paragraphs(trial, texts, lookup))
    counts = {"wordings": len(edits), "comments": sum(bool(i.get("shared", {}).get("body", "").strip()) for i in items),
              "conflicts": len(groups), "same_sentence": len(nearby), "stale": sum(bool(i["reason"]) for i in items),
              "drop": sum(i["action"] == "drop" for i in items)}
    return {"items": items, "counts": counts, "groups": groups, "combinations": combinations, "confirm_required": confirm,
            "paragraphs": _paragraphs(edits, texts, lookup), "edits": edits, "left": left}
