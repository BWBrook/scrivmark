"""Selective reader responses built exclusively from a saved, paired record.

Neither renderer accepts a record, arbitrary source path or HTML fragment. A
reader can see exactly one chosen point at a time and only its chosen evidence.
"""
import json
import re
import subprocess
import unicodedata
from functools import lru_cache
from html import escape

import yaml

from . import blocks, exchange, export, gitutil, latex, links, outcomes, previews, record, review, rounds
from .errors import ScrivError, StaleRevision

# Reject an entire field with hidden content, rather than leaking the contents
# of a removed or malformed tag, a destination, or an invisible annotation.
HIDDEN = re.compile(
    r"<(?:[a-z/!?][^\n>]*>|!--)|-->|!?\[[^]]*\]\s*[(\[]|^\s*\[[^]]+\]\s*:|"
    r"\\(?:input|include|href|url|label|comment|begin\{comment)|\{[.=#]|```|~~~|"
    r"\b(?:file|data|javascript|mailto|https?):|(?:^|\s)www\.|"
    r"\b[\w.+-]+@[\w.-]+|@(?!tbl-|fig-|eq-|sec-)[\w.-]+|[A-Z]:[\\/]|"
    r"(?:^|[\s=(\[\x22'])(?![0-9]+/[0-9]+\b|(?:kg|mg|g|km|m|cm|mm|µg|kJ)/(?:m[lL]|[lL]|s|h|day|ha|kg)\b)[\w.~+-]*[/\\][\w.~+-]+|"
    r"\.(?:scrivmark|git)\b|\b[\w.-]+\.(?:q?md|tex|bib|png|jpe?g|svg|pdf|json|toml|docx?)\b|"
    r"\b[a-z0-9+/]{120,}", re.I | re.M)
OMITTED = "[content omitted for privacy]"


def _plain(value: str) -> str:
    if HIDDEN.search(value) or any(unicodedata.category(ch).startswith("C") and ch not in "\t\r\n" for ch in value):
        return OMITTED
    return " ".join(value.split())


def _fragment(value: str, limit: int = 1600) -> str:
    if len(value) > limit:
        return "[long passage omitted]"
    return _plain(value) or "(empty)"


def _reference_title(item):
    """Read only the public title field from this one selected, saved entry."""
    if item.get("truncated"):
        return None
    text, rel = item["text"], item["file"]
    try:
        if rel.endswith(".json"):
            refs = [json.loads(text)]
        elif rel.endswith((".yaml", ".yml")):
            refs = yaml.safe_load(text)
        elif rel.endswith((".bib", ".bibtex", ".biblatex")):
            raw = subprocess.run(
                ["pandoc", "--sandbox", "-f", "biblatex", "-t", "csljson"],
                input=text, text=True, capture_output=True, check=True, timeout=4,
            )
            refs = json.loads(raw.stdout)
        else:
            return None
    except (OSError, subprocess.SubprocessError, ValueError, yaml.YAMLError, RecursionError):
        return None
    if not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], dict):
        return None
    ref = refs[0]
    title = ref.get("title")
    if ref.get("id") != item["identifier"] or not isinstance(title, str) or not title.strip():
        return None
    return _fragment(title, 500)


def _visible_source(root):
    """A word-sized edit can be the inside of a hidden block or link target.

    Check its original source, including delimiters outside the changed words.
    Keep this cache within the one response.
    """
    @lru_cache(maxsize=32)
    def spans(ref, file):
        try:
            source = exchange._text(root, ref, file).replace("\r\n", "\n").replace("\r", "\n")
            tex = latex.is_tex(file)
            segments = blocks.guarded_segments(source, tex)
        except (OSError, ValueError, RuntimeError, ScrivError):
            return "", []
        allowed = []
        for part in segments:
            if part.kind in blocks.HIDDEN or part.kind in ("fence", "comment"):
                continue
            body = source[part.b0:part.b1]
            if len(body) > 40000 or re.search(r"<[/!?a-zA-Z]|-->|\\(?:href|url|include|input)\b", body):
                continue
            if tex and re.search(r"(?<!\\)%", body):
                continue
            # Keep a citation or a label elsewhere in ordinary prose from
            # hiding a safe edit, but exclude paths, destinations and accounts.
            limits = [(part.b0 + m.start(), part.b0 + m.end()) for m in HIDDEN.finditer(body)]
            allowed.append((part.b0, part.b1, limits))
        return source, allowed

    def excerpt(value, ref, file, location):
        if not value:
            return value
        if not location or not ref or not exchange.OID.fullmatch(ref):
            return OMITTED
        start, end = location
        source, allowed = spans(ref, file)
        if source[start:end] != value or not any(lo <= start < end <= hi and
                not any(a < end and b > start for a, b in limits) for lo, hi, limits in allowed):
            return OMITTED
        return value
    return excerpt


def _source(rv, turn):
    if turn is None and rv.status == "closed":
        result = previews.closure(rv)
        label = "At closure"
    else:
        result = exchange.read(rv, turn)
        label = f"Handover {result['to']['turn']}"
    if result["coverage"].get("decisions") != "paired":
        raise ScrivError("The matching decision record is unavailable. Open the full record or fetch the missing history.")
    rec = record.validate(json.loads(gitutil.show(rv.root, result["to"]["record"], rv.record_rel)))
    return result, rec, label


def _unique(items):
    if len({x["id"] for x in items}) != len(items):
        raise ScrivError("Duplicate IDs in this record. A selective export would be ambiguous.")


class Response:
    """Keep a catalogue and an exact file preview on the same immutable revision."""

    def __init__(self, rv: review.Review, turn: int | None = None):
        data, rec, self.label = _source(rv, turn)
        self.ref = data["to"]["commit"]
        self.key = exchange.digest(data["key"], data["to"]["record"])
        self.reader = links.Reader(rv.root)
        book = self.reader.book(self.ref)
        self.points = {}
        self.messages = {t["id"]: t["messages"] for t in rec["threads"]}
        anchors = {t["id"]: t["anchor"] for t in rec["threads"]}
        catalogue = {c["id"]: c for c in rec["changes"]}
        visible = _visible_source(rv.root)
        self.rnd = rec["round"]
        self.roles = {side: (self.rnd.get(side) or {}).get("initials") for side in ("author", "reviewer")}
        self.omitted = 0
        order = {f: i + 1 for i, f in enumerate(book.ms.files)}
        sections = {(e.file, line): _plain(e.section[:100]) for e in book.entries
                    if e.section and e.file in order for line in range(e.line, e.end + 1)}
        entries = [("Discussion", t) for t in data["threads"]]
        entries.extend(("Proposal", c) for c in data["decisions"] if c["type"] != "file")
        # Never fill with the complete diff, context lines or extra files. An
        # unexplained passage can be added explicitly as an individual point.
        entries.extend(("Passage", x) for x in data["items"] if x["kind"] != "file" and not x["decisions"])
        _unique([x for _, x in entries])
        _unique([link for t in data["threads"] for link in t.get("links", [])])
        for kind, x in entries:
            file, line = x["file"], x.get("line")
            if "received" in x:
                x["received"] = visible(x["received"], self.ref, file, x.get("new_range"))
            if kind == "Discussion":
                anchor = anchors[x["id"]]
                x["quote"] = visible(x["quote"], anchor["rev"].removeprefix("git:"), file, anchor.get("range"))
                title = x["messages"][0]["body"]
                status = x["status"]
            elif kind == "Proposal":
                c = catalogue[x["id"]]
                x["original"] = visible(x["original"], self.rnd["base"], file, c.get("b_range"))
                x["proposed"] = visible(x["proposed"], self.rnd["returned"], file, c.get("r_range"))
                title = f"{_fragment(x['original'])} → {_fragment(x['proposed'])}"
                status = "open" if x["decision"] == "pending" else x["decision"]
                if x["decision"] in ("accepted", "rejected"):
                    goal = x["proposed"] if x["decision"] == "accepted" else x["original"]
                    if "received" not in x:
                        status += " · placement uncertain"
                    elif x["received"] != goal:
                        status += " · wording differs"
                        title = title[:78] + " · now " + _fragment(x["received"])[:52]
            else:
                x["before"] = visible(x["before"], data["from"]["commit"], file, x["old_range"])
                x["after"] = visible(x["after"], self.ref, file, x["new_range"])
                title = f"{_fragment(x['before'])} → {_fragment(x['after'])}"
                status = "changed"
            if kind == "Passage" and (OMITTED in (x["before"], x["after"]) or
                    max(len(x["before"]), len(x["after"])) > 1600 or file not in order):
                self.omitted += 1
                continue
            section = sections.get((file, line), "") or "Manuscript"
            pos = f"Part {order[file]}" if file in order else "Other source"
            where = f"{pos} · line {line}" if line else f"{pos} · placement uncertain"
            evidence = [{"id": a["id"], "kind": a["kind"], "state": a["state"],
                         "label": _plain(a["identifier"] or a["label"])} for a in x.get("links", [])]
            self.points[x["id"]] = (dict(id=x["id"], kind=kind, title=_fragment(title, 8192)[:140],
                                        status=status, section=section, where=where, evidence=evidence,
                                        routine=kind == "Proposal" and outcomes.foldable(x) and OMITTED not in (
                                            x["original"], x["proposed"], x.get("received")) and not any(
                                            x.get(k) for k in ("because", "contested", "invalidated"))),
                                    x, (order.get(file, len(order)+1), line or 10**9))

    def catalogue(self):
        return {"key": self.key, "revision": self.ref, "label": self.label, "omitted": self.omitted,
                "points": [p for p, _, _ in sorted(self.points.values(), key=lambda v: v[2])]}

    def _evidence(self, a, blocks, images, picture):
        d = self.reader.read(a, self.ref, images=picture)
        kind = a["kind"]
        label = kind.capitalize() + (" · " + _plain(a["identifier"]) if a["identifier"] else "")
        if d["state"] != "located":
            raise ScrivError(f"{label} is {d['state']} here. Remove the evidence or choose a different handover.")
        blocks.append(("h4", f"{label} · {a['state']} since attachment · line {d['line']}"))
        if d.get("caption"):
            blocks.append(("p", _fragment(d["caption"])))
        if kind == "reference":
            title = _reference_title(d)
            if title:
                blocks.append(("quote", title))
            blocks.append(("p", "Bibliography entry located. The source has not been checked by Scrivmark."))
        elif kind == "figure":
            if picture:
                if not d.get("image") or not d["image"].startswith("data:image/"):
                    raise ScrivError("The image is unavailable. Include the caption alone or choose another version.")
                images.append({"label": label, "data": d["image"]})
                if sum(len(i["data"]) for i in images) > 16_000_000:
                    raise ScrivError("Choose fewer pictures for one response.")
                blocks.append(("p", f"See picture {len(images)} below."))
            else:
                blocks.append(("p", "Caption only. Image omitted."))
        elif kind == "table":
            table = d.get("table")
            if not table or d.get("truncated") or len(table["rows"]) > 80:
                raise ScrivError("This table is too large or complex for a short response. Deselect the table.")
            blocks.append(("table", [[_fragment(c, 250) for c in row]
                                     for row in [table["headers"], *table["rows"]]]))
        elif d.get("truncated") or len(d["text"]) > 2400:
            raise ScrivError("Select a shorter passage of evidence.")
        else:
            blocks.append(("quote", _fragment(d["text"], 2400)))

    def _discussion(self, x, out):
        out.append(("p", "Passage discussed · " + _fragment(x["quote"])))
        agent = False
        for i, m in enumerate(self.messages[x["id"]]):
            role = [r for r, initials in self.roles.items() if initials and initials == m["by"]]
            who = "Question" if i == 0 else "Reply"
            if len(role) == 1:
                who += " from the " + role[0]
            out.append(("p", who + " · " + _fragment(m["body"], 5000)))
            agent |= bool(m.get("agent") or m.get("drafted_by"))
        return agent

    def _blocks(self, points, evidence, pictures, compact):
        selections = [points, evidence, pictures]
        if any(not isinstance(s, list) or not all(isinstance(i, str) for i in s) or len(s) != len(set(s))
               for s in selections):
            raise ScrivError("Choose distinct points and evidence from the list.")
        if not points or len(points) > 100 or not set(points) <= self.points.keys():
            raise ScrivError("Select between 1 and 100 shared points in this version.")
        choices = {a["id"]: a for key in points for a in self.points[key][1].get("links", [])}
        if not set(evidence) <= choices.keys() or not set(pictures) <= {
                k for k in evidence if choices[k]["kind"] == "figure"}:
            raise ScrivError("Choose only evidence attached to a selected point.")
        groups = {}
        for p, x, rank in sorted((self.points[k] for k in points), key=lambda v: v[2]):
            groups.setdefault((rank[0], p["section"]), []).append((p, x))
        out = [("h1", "Response to review"), ("p", f"Selected extract · {self.label} · revision {self.ref}"),
               ("p", "This extract includes only the shared points and evidence chosen for this reader.")]
        if self.rnd.get("forced"):
            out.append(("p", "This round closed with unresolved items."))
        images, agent = [], False
        for (_, section), group in groups.items():
            out.append(("h2", section))
            routine = [p for p, _ in group if compact and p["routine"]]
            if routine:
                out.append(("p", f"Routine edits accepted as written ({len(routine)}) · " +
                            ", ".join(dict.fromkeys(p["where"] for p in routine))))
            for p, x in group:
                agent |= bool(x.get("agent"))
                if compact and p["routine"]:
                    continue
                out.append(("h3", f"{p['kind']} · {p['status']} · {p['where']}"))
                if p["kind"] == "Discussion":
                    agent |= self._discussion(x, out)
                elif p["kind"] == "Proposal":
                    out.append(("p", "Proposed · " + _fragment(x["original"]) + " → " + _fragment(x["proposed"])))
                    if x.get("because"):
                        out.append(("p", "Reason · " + _fragment(x["because"], 5000)))
                    if x.get("contested"):
                        out.append(("p", "Contested earlier in this round."))
                else:
                    out.append(("p", "Previous wording · " + _fragment(x["before"])))
                actual = x.get("received", x.get("after"))
                out.append(("quote", "Wording here · " + (_fragment(actual) if actual is not None
                                                           else "placement uncertain, check the manuscript")))
                for a in x.get("links", []):
                    if a["id"] in evidence:
                        self._evidence(a, out, images, a["id"] in pictures)
        workflow = ("Agent assistance is recorded on selected points." if agent else
                    "This extract does not establish whether AI was used.")
        out.append(("p", "Prepared from a Scrivmark review. " + workflow))
        return out, images

    def render(self, points, evidence, pictures=None, compact=False):
        blocks, images = self._blocks(points, evidence, [] if pictures is None else pictures, compact)
        md = "\n\n".join(_markdown(k, v) for k, v in blocks) + "\n"
        if len(md) > 160_000:
            raise ScrivError("The response is too long. Choose fewer points.")
        return {"markdown": md, "html": _html(blocks), "images": images, "key": self.key,
                "omissions": md.count(export.esc(OMITTED)) + md.count(export.esc("[long passage omitted]"))}


def _markdown(kind, value):
    if kind == "table":
        rows = ["| " + " | ".join(map(export.esc, row)) + " |" for row in value]
        rows.insert(1, "|" + "---|" * len(value[0]))
        return "\n".join(rows)
    return {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### ", "quote": "> ", "p": ""}[kind] + export.esc(value)


def _html(blocks):
    style = export.STYLE.replace("default-src 'none'", "default-src 'none'; img-src data:")
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>Response to review</title>', style,
           '<style>body{overflow-wrap:anywhere;margin:1.25em auto}img{max-width:100%}table{display:block;overflow:auto}'
           'h1{font-size:1.5em}h2{font-size:1.25em;margin-top:1.3em}h3{margin-top:1em;font-size:1em}'
           'p{margin:.6em 0}h1+p,body>p:last-child{font:14px/1.5 system-ui,sans-serif;color:#4a5754}'
           'blockquote{border-color:#247263;background:#eff6f3;padding:.5em .75em;margin:.6em 0}'
           '@media(max-width:450px){body{font-size:16px}h1{font-size:1.35em}}</style>',
           '</head><body>']
    for kind, value in blocks:
        if kind == "table":
            out.append("<table>")
            for i, row in enumerate(value):
                tag = "th" if i == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{escape(c)}</{tag}>" for c in row) + "</tr>")
            out.append("</table>")
        else:
            tag = "blockquote" if kind == "quote" else kind
            out.append(f"<{tag}>{escape(value)}</{tag}>")
    return "\n".join([*out, "</body></html>", ""])


def overview(rv, turn=None):
    """A broken comparison must never hide the archive download or the other handovers."""
    hs = review.handovers(rv.rec)
    item = {"round": rv.id, "status": rv.status,
            "turns": [{"turn": i, "to": h["to"], "date": h.get("at", "")[:10]} for i, h in enumerate(hs, 1)]}
    if rv.status == "closed":
        item["closure"] = rounds.closure_status(rv.root, rv.rec)
    try:
        item.update(Response(rv, turn).catalogue())
    except (ScrivError, OSError, ValueError) as e:
        item.update(points=[], issue=str(e))
    return item


def _place(rv, source, tid, file, quote, body):
    if rv.id == source or rv.status not in review.LIVE:
        raise ScrivError("Start or open a different round to carry this question forward.")
    review.require_turn(rv)
    previous = export.archived(rv.root, source)
    saved = previews.closure(previous)
    thread = next((t for t in saved["threads"] if t["id"] == tid), None)
    if not thread:
        raise ScrivError("No verified discussion with that ID at closure.")
    origin = {"round": source, "thread": tid, "revision": saved["to"]["commit"]}
    if any(t.get("carried_from") == origin for t in rv.rec["threads"]):
        raise ScrivError("This question has already been carried into this round.")
    if file is None:
        file = thread["file"]
    if quote is None:
        quote = thread.get("received", "")
    if body is None:
        body = thread["messages"][0]["body"]
    if not all(isinstance(x, str) for x in (file, body, quote)) or not body.strip():
        raise ScrivError("Enter a question and a passage.")
    preview = {"origin": origin, "round": rv.id, "file": file, "files": rv.ms.files, "quote": quote,
               "question": body.strip(), "rev": rv.rev()}
    if file not in rv.ms.files or not quote.strip():
        return dict(preview, issue="Choose a current file and paste a unique passage for this question.")
    text = rv.text(file) or ""
    hits = review._occurrences(text, quote)
    if len(hits) != 1:
        why = "Several passages match" if hits else "The passage has changed"
        return dict(preview, issue=why + ". Paste a longer or updated quote and check the placement.")
    s, e = hits[0], hits[0] + len(quote)
    preview.update(line=text.count("\n", 0, s) + 1, start=s, end=e,
                   before=text[max(0, s-80):s], after=text[e:e+80])
    preview["confirmation"] = exchange.digest(str(rv.root.resolve()), review.me(rv.root), preview)
    return preview


def carry(rv, source, tid, *, file=None, quote=None, body=None, expect=None, confirmation=None, agent=None):
    """A new, explicitly approved message. The old thread and all its replies stay intact."""
    if confirmation is None:
        return _place(rv, source, tid, file, quote, body)
    if not expect:
        raise ScrivError("Check the placement and supply its revision.")
    with review._locked(rv, expect, review.LIVE) as writes:
        plan = _place(rv, source, tid, file, quote, body)
        if not confirmation or plan.get("confirmation") != confirmation or plan["rev"] != expect:
            raise StaleRevision("The question or placement changed. Check it again.")
        anchor = review.anchor_at(rv, plan["file"], plan["start"], plan["end"])
        if anchor["exact"] != plan["quote"]:
            raise StaleRevision("The passage changed. Check it again.")
        thread = {"id": record.new_id("t"), "status": "open", "anchor": anchor, "carried_from": plan["origin"],
                  "messages": [{"id": record.new_id("m"), "by": review.who(rv), "at": record.now(),
                                "body": plan["question"], **review._agent(agent)}]}
        rv.rec["threads"].append(thread)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return thread
