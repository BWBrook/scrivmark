"""Describe decisions at a saved point. None of these matches authorise writes."""
import json
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from . import blocks, latex, record, review
from .errors import ScrivError
from .exchange import OID, _context, _raw, _text, digest, inventory


@lru_cache(maxsize=32)
def _children(root: Path, start: str, tip: str) -> dict:
    if not all(OID.fullmatch(x) for x in (start, tip)):
        raise ScrivError("Missing review history.")
    lines = _raw(root, "rev-list", "--parents", "--ancestry-path", "--max-count=50001",
                 f"{start}..{tip}", "--").decode().splitlines()
    if len(lines) > 50000:
        raise ScrivError("The review history exceeds the lookup limit.")
    found = defaultdict(list)
    for line in lines:
        child, *parents = line.split()
        if len(parents) == 1:
            found[parents[0]].append(child)
    return dict(found)


@lru_cache(maxsize=32)
def paired(root: Path, tip: str, rid: str, base: str, returned: str, sha: str, prefix: str) -> tuple[str, dict]:
    """A handover is recorded by the direct, record-only child of its content."""
    rel = f"reviews/{rid}.json"
    candidates = []
    for child in _children(root, returned, tip).get(sha, []):
        paths = inventory(root, sha, child)
        if len(paths) != 1 or paths[0]["file"] != rel or paths[0]["mode"] != "100644":
            continue
        try:
            rec = record.validate(json.loads(_text(root, child, rel)))
        except (ScrivError, ValueError):
            continue
        r = rec["round"]
        if ((r["id"], r["base"], r.get("returned")) == (rid, base, returned)
                and r["status"] == ("returned" if len(review.handovers(rec)) % 2 else "responded")
                and digest(review.handovers(rec)) == prefix):
            candidates.append((child, rec))
    if len(candidates) != 1:
        raise ScrivError("Could not establish a unique decision record for this handover.")
    return candidates[0]


def at(rv: review.Review, tip: str, point: dict) -> dict | None:
    n = point["turn"]
    if n == 0:
        return None
    r = rv.rec["round"]
    commit, rec = paired(rv.root, tip, rv.id, r["base"], r["returned"], point["commit"],
                         digest(review.handovers(rv.rec)[:n]))
    point["record"] = commit
    return rec


def _unique_blocks(expected: str, actual: str, tex: bool) -> list[tuple[int, int, int]]:
    def spans(text):
        headings, rows = [], []
        for s in blocks.guarded_segments(text, tex):
            content = text[s.b0:s.b1]
            if s.kind == "heading":
                headings.append(content)
            rows.append((s, content, tuple(headings)))
        return rows

    a, b = spans(expected), spans(actual)
    counts = Counter(text for _, text, _ in a + b)
    lookup = {text: i for i, (_, text, _) in enumerate(b)}
    order = [lookup[text] for _, text, _ in a if counts[text] == 2 and text in lookup]
    if order != sorted(order):
        return []
    return [(s.b0, s.b1, t.b0) for (s, x, h), (t, y, k) in zip(a, b)
            if s.kind == t.kind == "para" and h == k and x == y and counts[x] == 2]


def _locations(rv: review.Review, texts: dict) -> dict:
    locations = review.targets(rv, texts)
    checked = {}
    for change in rv.rec["changes"]:
        key, path = change["id"], change["file"]
        if change["type"] != "text" or locations[key]["state"] != "ambiguous":
            continue
        if path not in checked:
            expected, ranges = review.expected(rv, path)
            checked[path] = ranges, _unique_blocks(expected, texts[path], latex.is_tex(path))
        ranges, blocks_ = checked[path]
        u, v = ranges[key]
        a, b = locations[key]["range"]
        if any(i < u < v < j and u - i == a - k and b - a == v - u for i, j, k in blocks_):
            locations[key] = {"state": "unchanged_passage", "range": (a, b)}
    return locations


def _entries(root: Path, ref: str, paths: set[str]) -> dict:
    if not paths:
        return {}
    raw = _raw(root, "--literal-pathspecs", "ls-tree", "-z", ref, "--", *sorted(paths))
    return {p.decode(): obj for obj, p in (line.split(b"\t", 1) for line in raw.split(b"\0") if line)}


def _bounded(expected: str, actual: str, original, target) -> bool:
    """Both surrounding strings must survive and identify one passage on both sides."""
    a, b = original
    i, j = target
    # Neighbouring paragraphs must never disambiguate a copied site.
    block = expected[expected.rfind("\n\n", 0, a)+2 if "\n\n" in expected[:a] else 0:
                     (expected + "\n\n").find("\n\n", b)]
    if expected.count(block) != 1:
        return False
    pre = expected[max(0, a - 100):a]
    post = expected[b:b + 100]
    if len(pre.strip()) < 8 or len(post.strip()) < 8:
        return False
    old, new = pre + expected[a:b] + post, pre + actual[i:j] + post
    return (actual[max(i-len(pre), 0):i] == pre and actual[j:j+len(post)] == post
            and expected.count(old) == actual.count(new) == 1)


def _decision(c: dict) -> dict:
    return {key: c[key] for key in ("decision", "because", "at", "by", "agent", "contested", "invalidated") if c.get(key)}


def _decisions(rv, prior, result, old, new):
    previous = {c["id"]: c for c in prior.rec["changes"]} if prior else {}
    was = _locations(prior, old) if prior else {}
    now = _locations(rv, new)
    proposals = rv.rec["changes"]
    names = {p for c in proposals if c["type"] == "file" for p in (c["file"], c.get("old_file")) if p}
    base, returned, received = (_entries(rv.root, ref, names) for ref in
                                (rv.rec["round"]["base"], rv.rec["round"]["returned"], result["to"]["commit"]))
    by_range, files = {}, {}
    for x in result["items"]:
        if x["kind"] == "file":
            files[x["file"]] = x
        else:
            by_range[x["file"], tuple(x["old_range"])] = x
    expected = {}
    for c in proposals:
        cid, path = c["id"], c["file"]
        prev = previous.get(cid)
        decision = c.get("decision") or "pending"
        changed = prev is None or _decision(c) != _decision(prev)
        row = {"id": cid, "file": path, "original": c["base"], "proposed": c["reviewer"],
               "new": changed, "type": c["type"], **_decision(c), "decision": decision}
        result["decisions"].append(row)
        if c["type"] == "file":
            paths = {path, c.get("old_file") or path}
            goal = base if decision == "rejected" else returned
            match = all(received.get(p) == goal.get(p) for p in paths)
            row["outcome"] = "exact" if match else "different"
            for p in paths:
                if p in files and changed:
                    files[p]["decisions"].append(cid)
            continue
        place = now[cid]
        outcome = place["state"]
        if "range" in place and outcome != "ambiguous":
            site = place["from"] if c["type"] == "move" and decision == "rejected" else place["range"]
            row.update(**_context(new[path], *site), received=new[path][slice(*site)], new_range=list(site), line=new[path].count("\n", 0, site[0])+1)
        start = was[cid] if prev and cid in was else {"state": "exact", "range": c.get("b_range")}
        item = by_range.get((path, tuple(start.get("range") or ())))
        if c["type"] == "move":
            # Compare both ends, swapping them when a rejection undoes the move.
            if prev and prev.get("decision") == "rejected":
                item = by_range.get((path, tuple(start.get("from", ()))))
            if item and item["kind"] == "move" and outcome == start["state"] == "exact":
                dep, arr = ("range", "from") if decision == "rejected" else ("from", "range")
                old_arrival = (start["range"] if prev and prev.get("decision") == "rejected"
                               else start.get("from") if prev else c["to"]["b_range"])
                if (list(old_arrival) == list(item["arrived"]) and list(place[dep]) == list(item["departed"])
                        and list(place[arr]) == item["new_range"]):
                    item["decisions"].append(cid)
                    if decision == "rejected":
                        item["restoration"] = True
            row["outcome"] = outcome
            continue
        if item and start["state"] in ("exact", "unchanged_passage") and new[path] is not None:
            if outcome == "gone" and c["type"] == "text" and item["kind"] != "move":
                if path not in expected:
                    expected[path] = review.expected(rv, path)
                text, ranges = expected[path]
                if _bounded(text, new[path], ranges[cid], item["new_range"]):
                    row.update(prefix=item["prefix"], suffix=item["suffix"], received=item["after"], new_range=item["new_range"], line=item["line"])
                    outcome = "different"
            if outcome == "different" or (outcome in ("exact", "unchanged_passage", "shifted")
                                          and tuple(item["new_range"]) == place.get("range")):
                item["decisions"].append(cid)
                if (decision == "rejected" and outcome == "exact" and c["type"] != "move"
                        and item["before"] == c["reviewer"] and item["after"] == c["base"]):
                    item["restoration"] = True
        row["outcome"] = outcome


def _touches(a, b):
    return max(a[0], b[0]) < min(a[1], b[1]) or a == b or (a[0] == a[1] and b[0] <= a[0] < b[1])


def _threads(rv, prior, result, new):
    from .links import Reader
    reader = Reader(rv.root)
    previous = {t["id"]: t for t in prior.rec["threads"]} if prior else {}
    for t in rv.rec["threads"]:
        a = t["anchor"]
        text = new.get(a["file"])
        point = {}
        if text is not None and a["rev"].startswith("git:") and OID.fullmatch(a["rev"][4:]):
            point = review.resolve(rv, a, text)
        prev = previous.get(t["id"], {})
        old_messages = {m["id"]: m for m in prev.get("messages", [])}
        messages = [{"new": m != old_messages.get(m["id"]),
                     **{k: m[k] for k in ("id", "body", "by", "agent", "drafted_by", "at") if k in m}} for m in t["messages"]]
        entry = {"id": t["id"], "status": t["status"], "file": a["file"], "quote": a["exact"],
                 "new": any(t.get(k) != prev.get(k) for k in ("messages", "status", "resolved_by", "links")),
                 "messages": messages, "placement": point.get("how", "unplaced")}
        if t.get("carried_from"):
            entry["carried_from"] = t["carried_from"]
        if t.get("links"):
            entry["links"] = []
            recorded = {v["id"]: v for v in prev.get("links", [])}
            for link in t["links"]:
                then = recorded.get(link["id"])
                before = reader.summary(then, result["from"]["commit"]) if then else {}
                after = reader.summary(link, result["to"]["commit"])
                after["new"] = any(before.get(k) != after.get(k) for k in ("state", "current_object", "current_file"))
                entry["new"] |= after["new"]
                entry["links"].append(after)
        result["threads"].append(entry)
        if point.get("state") == "ok":
            entry.update(received=text[slice(*point["range"])], new_range=point["range"],
                         line=text.count("\n", 0, point["range"][0])+1)
            for item in result["items"]:
                if item["file"] == a["file"] and "new_range" in item and _touches(item["new_range"], point["range"]):
                    item["threads"].append(t["id"])


def explain(rv, result, prior_rec, rec):
    current = review.Review(rv.root, rec, rv.ms)
    prior = review.Review(rv.root, prior_rec, rv.ms) if prior_rec else None
    paths = {c["file"] for c in rec["changes"] if c["type"] != "file"} | {t["anchor"]["file"] for t in rec["threads"]}
    old, new = {}, {}
    for p in paths:
        for dest, version in ((old, result["from"]), (new, result["to"])):
            try:
                dest[p] = _text(rv.root, version["commit"], p).replace("\r\n", "\n").replace("\r", "\n")
            except ScrivError:
                dest[p] = None
    result.update(decisions=[], threads=[], answers=[])
    _decisions(current, prior, result, old, new)
    _threads(current, prior, result, new)
    old_asks = {a["id"]: a for a in (prior.rec.get("asks", []) if prior else [])}
    for a in rec.get("asks", []):
        if a.get("answer"):
            result["answers"].append({"id": a["id"], "file": a["anchor"]["file"], "quote": a["anchor"]["exact"],
                                      "question": a["question"], "answer": a["answer"], "by": a.get("answered_by"),
                                      "new": a != old_asks.get(a["id"])})
    for entry in [*result["decisions"], *result["threads"], *result["answers"]]:
        entry["item_id"] = "x-" + digest(result["key"], result["to"].get("record"), entry)
    result["counts"].update(decisions=sum(c["new"] for c in result["decisions"]),
                            reasons=sum(bool(c.get("because")) and c["new"] for c in result["decisions"]),
                            accepted_as_written=sum(foldable(c) and c["new"] for c in result["decisions"]),
                            answers=sum(a["new"] for a in result["answers"]),
                            messages=sum(m["new"] for t in result["threads"] for m in t["messages"]),
                            discussions=sum(t["new"] for t in result["threads"]),
                            evidence=sum(link["new"] for t in result["threads"] for link in t.get("links", [])))


def foldable(c: dict) -> bool:
    return c["decision"] == "accepted" and c["outcome"] in ("exact", "unchanged_passage")
