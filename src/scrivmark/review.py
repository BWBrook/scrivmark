"""Operations on one review round: the change catalogue, decisions, anchoring,
threads and drafts. Lifecycle transitions live in `rounds`."""

import hashlib
import json
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from difflib import unified_diff
from itertools import groupby, islice
from pathlib import Path

from . import config, draftplan, gitutil, latex, record, selection
from .errors import Conflict, ScrivError, StaleRevision
from .state import LOCAL, atomic_write, local_dir, read_json, revision, revision_of, transaction
from .textdiff import diff_units, projection

BRANCH_PREFIX = "review/"
CONTEXT = 32
NEIGHBOURHOOD = 40


def is_managed(path: str) -> bool:
    return path.startswith((record.REVIEWS + "/", ".scrivmark/")) or path in (".gitignore", config.CONFIG)


@dataclass
class Review:
    root: Path
    rec: dict
    ms: config.Manuscript
    after: str | None = None

    @property
    def id(self) -> str:
        return self.rec["round"]["id"]

    @property
    def status(self) -> str:
        return self.rec["round"]["status"]

    @property
    def record_rel(self) -> str:
        return f"{record.REVIEWS}/{self.id}.json"

    def watched(self) -> list[str]:
        files = (set(self.ms.sources) | {c["file"] for c in self.rec["changes"]}
                 | {c["old_file"] for c in self.rec["changes"] if c.get("old_file")} | {self.record_rel})
        return sorted(files)

    def guarded(self) -> list[str]:
        """Everything a human or agent sees before acting: the manuscript, the
        record, drafts, asks, and local open-round edit state. A revision of
        these is what `--expect` checks."""
        from . import links
        return [*self.watched(), *links.guard_files(self), config.CONFIG, str(config.AS_FILE), self.drafts_rel, self.asks_rel,
                self.accepted_rel, self.reverted_rel]

    def rev(self) -> str:
        return revision(self.root, self.guarded())

    @property
    def drafts_rel(self) -> str:
        return str((local_dir(self.root, self.id) / "drafts.json").relative_to(self.root))

    @property
    def asks_rel(self) -> str:
        return str((local_dir(self.root, self.id) / "asks.json").relative_to(self.root))

    @property
    def accepted_rel(self) -> str:
        return str((local_dir(self.root, self.id) / "accepted_edits.json").relative_to(self.root))

    @property
    def reverted_rel(self) -> str:
        return str((local_dir(self.root, self.id) / "reverted_edits.json").relative_to(self.root))

    def text(self, rel: str) -> str | None:
        p = self.root / rel
        return p.read_text() if p.exists() else None

    def reload(self) -> None:
        self.rec = record.load(self.root, self.id)


LIVE = ("open", "returned", "responded")
OPEN = ("open",)
RETURNED = ("returned",)
RESPONDED = ("responded",)


def acting(rec: dict) -> str | None:
    """Whose turn it is: the reviewer while the round is open or the authors
    have responded, the authors while it is returned. The phase decides the
    role, not the git identity: agents often run as their human's account."""
    return {"open": "reviewer", "responded": "reviewer", "returned": "author"}.get(rec["round"]["status"])


def handovers(rec: dict) -> list[dict]:
    """Each time the round changed hands after the review: to the authors at
    return, back to the reviewer at each response, and so on."""
    rnd = rec["round"]
    if "handovers" in rnd:
        return rnd["handovers"]
    return [{"to": "author", "at": rnd["returned_at"]}] if rnd.get("returned_at") else []


def news_window(rec: dict) -> tuple[str | None, str | None]:
    """The other side's last turn, [start, end): what is new to whoever's turn
    it is now. The whole review is new to the authors at the first return."""
    hs = handovers(rec)
    if not hs:
        return None, None
    return (hs[-2]["at"] if len(hs) > 1 else None), hs[-1]["at"]


def _ts(at: str) -> datetime:
    """A recorded time; one with no zone (a date from a signed source comment)
    is read as local time."""
    t = datetime.fromisoformat(at)
    return t if t.tzinfo else t.astimezone()


def _within(at: str | None, window: tuple[str | None, str | None]) -> bool:
    """In (start, end]: a turn ends at its handover, and anything recorded at
    the same instant as a handover belongs to the turn it ended (older records
    keep times to the second)."""
    start, end = window
    if not at or end is None:
        return False
    t = _ts(at)
    return (start is None or t > _ts(start)) and t <= _ts(end)


def _agent(agent: str | None) -> dict:
    return {"agent": agent} if agent else {}


def me(root: Path) -> str | None:
    try:
        return config.identity(root).name
    except ScrivError:
        return None


def other_side(rec: dict, name: str | None) -> bool:
    """Whether `name` is recognisably the side whose turn it is not: the
    reviewer while the authors hold the round, or the authors while the
    reviewer signs off. Nobody is when one person plays both sides."""
    rnd = rec["round"]
    role, author = acting(rec), (rnd.get("author") or {}).get("name")
    if role is None or name is None or author == rnd["reviewer"]["name"]:
        return False
    if role == "author":
        return name == rnd["reviewer"]["name"]
    return name == author


def require_turn(rv: "Review") -> None:
    """Refuse to act for the other side: a round's record and branch are
    shared, so an act by the side whose turn it is not would be recorded as
    the other side's."""
    if other_side(rv.rec, me(rv.root)):
        if acting(rv.rec) == "author":
            raise ScrivError(f"Round {rv.id} is with the authors, and you are its reviewer, so it is read-only for "
                             f"you until they respond. Acting for the authors? `scrivmark open {rv.id} --as \"Name\"`.")
        raise ScrivError(f"Round {rv.id} is with the reviewer to sign off, so it is read-only for you until it "
                         "comes back.")


def who(rv: "Review") -> str:
    """The initials of the side whose turn it is, which every act records."""
    rnd = rv.rec["round"]
    if acting(rv.rec) == "reviewer":
        return rnd["reviewer"]["initials"]
    return (rnd["author"] or {"initials": config.identity(rv.root).initials})["initials"]


PHASE_ERROR = {
    OPEN: "Drafts belong to the reviewer, before the round is returned.",
    RETURNED: "Changes are decided by the authors while the round is returned to them; signing off, contest a "
              "decision instead.",
    RESPONDED: "That is for the reviewer, once the authors have responded (`scrivmark respond`).",
}


def _source_text(path: Path, text: str) -> str:
    """All source offsets refer to LF text. Restore the working file's line endings on write."""
    data = path.read_bytes() if path.is_file() else b""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if b"\r" in data:
        if b"\n" not in data:
            return text.replace("\n", "\r")
        if data.count(b"\n") == data.count(b"\r\n"):
            return text.replace("\n", "\r\n")
    return text


@contextmanager
def _locked(rv: Review, expect: str | None, allowed: tuple[str, ...]):
    """Take the lock, check `expect`, reload the record and only then check
    the round's phase: a request that waited for the lock while the round was
    returned or closed must not act on what it saw before."""
    with transaction(rv.root, expect, rv.guarded()) as writes:
        rv.reload()
        if rv.status not in allowed:
            raise ScrivError("This round is closed." if rv.status == "closed" else
                             PHASE_ERROR.get(allowed, f"Round {rv.id} is {rv.status}; that needs it {' or '.join(allowed)}."))
        require_turn(rv)
        yield writes
        for rel in writes:
            if rel != rv.record_rel and not rel.startswith(f"{LOCAL}/"):
                writable(rv, rel)
                if isinstance(writes[rel], str):
                    writes[rel] = _source_text(rv.root / rel, writes[rel])
    rv.after = writes.rev


def writable(rv: Review, rel: str) -> None:
    """A manuscript file may be written only if it is inside the repository
    and tracked by git (or was in the round's base: a deleted file being put
    back), checked at the moment of writing: an edit to anything else would
    never reach the review's record."""
    config.inside(rv.root, rel)
    if not (gitutil.ok(rv.root, "ls-files", "--error-unmatch", "--", rel)
            or gitutil.ok(rv.root, "cat-file", "-e", f"{rv.rec['round']['base']}:{rel}")):
        raise ScrivError(f"{rel} is not tracked by git, so an edit to it would not be recorded. Commit it first.")


def active(root: Path, round_id: str | None = None) -> Review:
    ms = config.load(root)
    if round_id is None:
        branch = gitutil.current_branch(root)
        if not branch.startswith(BRANCH_PREFIX):
            raise ScrivError(
                f"You are on branch {branch!r}, not a review round. "
                "Use `scrivmark start`, or `scrivmark open <round>`."
            )
        round_id = branch[len(BRANCH_PREFIX) :]
    return Review(root, record.load(root, round_id), ms)


# ---------------------------------------------------------------- catalogue


def _summary(status: str, path: str, old: str | None, a: bytes | None, b: bytes | None) -> str:
    if status == "A":
        return f"added {path}"
    if status == "D":
        return f"deleted {path}"
    if status == "R":
        return f"renamed {old} to {path}"
    if a is not None and b is not None and not gitutil.is_binary(a) and not gitutil.is_binary(b):
        la, lb = a.decode(errors="replace").splitlines(), b.decode(errors="replace").splitlines()
        return f"edited {path} ({len(lb) - len(la):+d} lines)"
    return f"replaced {path}"


def catalogue(root: Path, ms: config.Manuscript, base: str, returned: str) -> list[dict]:
    order = {f: i for i, f in enumerate(ms.files)}
    entries = sorted(
        (e for e in gitutil.name_status(root, base, returned) if not is_managed(e[1])),
        key=lambda e: (order.get(e[1], len(order)), e[1]),
    )
    changes: list[dict] = []
    for status, path, old in entries:
        if status == "M" and ms.is_prose(path):
            a = gitutil.show(root, base, path) or ""
            b = gitutil.show(root, returned, path) or ""
            for u in diff_units(a, b, latex.is_tex(path)):
                changes.append(
                    {"type": u.type, "file": path, "old_file": None, "base": u.old_text,
                     "reviewer": u.new_text, "r_range": list(u.new), "b_range": list(u.old)}
                )
                if u.type == "move":
                    changes[-1].update({"from": {"r_range": list(u.left.new), "reviewer": u.left.new_text},
                                        "to": {"b_range": list(u.arrived.old), "base": u.arrived.old_text}})
        else:
            a = gitutil.show_bytes(root, base, old or path)
            b = gitutil.show_bytes(root, returned, path)
            changes.append(
                {"type": "file", "file": path, "old_file": old, "status": status,
                 "base": "", "reviewer": _summary(status, path, old, a, b), "r_range": None}
            )
    for i, c in enumerate(changes, 1):
        c.update({"id": f"c{i}", "decision": None, "by": None, "at": None})
    return changes


# ---------------------------------------------------------------- change status


def _r_text(rv: Review, path: str) -> str:
    return gitutil.show(rv.root, rv.rec["round"]["returned"], path) or ""


FROM = "<"


def _sites(c: dict) -> list[tuple[str, tuple[int, int], int, str, str]]:
    """The places a change touches, as (key, range in the returned text, start
    in the base text, the base text there, the reviewer's text there). A move
    touches two: where the passage now is (key: the change id) and where it
    was (the id + "<"). Records from before 0.10 have no base positions."""
    at = c.get("b_range", (0, 0))[0]
    if c["type"] != "move":
        return [(c["id"], tuple(c["r_range"]), at, c["base"], c["reviewer"])]
    return [(c["id"], tuple(c["r_range"]), c["to"]["b_range"][0], c["to"]["base"], c["reviewer"]),
            (c["id"] + FROM, tuple(c["from"]["r_range"]), at, c["base"], c["from"]["reviewer"])]


def expected(rv: Review, path: str) -> tuple[str, dict[str, tuple[int, int]]]:
    """The returned text with every recorded rejection applied: what the file
    would hold if the author had changed nothing else. Also each change's
    range within it (and under the id + "<", where a moved passage was)."""
    r = _r_text(rv, path)
    # two changes at one point of the returned text keep their base order
    sites = sorted(((rng, at, k, key, base, c["decision"] == "rejected")
                    for k, c in enumerate(rv.rec["changes"]) if c["file"] == path and c["type"] != "file"
                    for key, rng, at, base, _ in _sites(c)), key=lambda s: s[:3])
    parts, ranges, pos, length = [], {}, 0, 0
    for (s, e), _, _, key, base, rejected in sites:
        parts.append(r[pos:s])
        length += s - pos
        piece = base if rejected else r[s:e]
        parts.append(piece)
        ranges[key] = (length, length + len(piece))
        length += len(piece)
        pos = e
    parts.append(r[pos:])
    return "".join(parts), ranges


RANK = {"exact": 0, "ambiguous": 1, "shifted": 2, "gone": 3}


def target(rv: Review, change: dict) -> dict:
    """Where a text or block change now sits, and how sure scrivmark is:

    exact      the change and its surroundings are as scrivmark left them;
    shifted    the change is intact but the text around it was edited;
    ambiguous  the change is intact but its passage is repeated, so which
               copy is the original cannot be established;
    gone       the author has edited or deleted the change itself.

    A move is judged at both its places and takes the worse state; `range` is
    where the passage now is and `from` where it was."""
    cur = rv.text(change["file"])
    if cur is None:
        return {"state": "gone"}
    exp, ranges = expected(rv, change["file"])
    pr = None if cur == exp else projection(exp, cur)
    return _target(change, exp, cur, pr, ranges)


def targets(rv: Review, texts: dict[str, str | None] | None = None) -> dict[str, dict]:
    """Project the whole catalogue once per file against a single snapshot."""
    by_file = {}
    for c in rv.rec["changes"]:
        if c["type"] != "file":
            by_file.setdefault(c["file"], []).append(c)
    out = {}
    for path, group in by_file.items():
        cur = texts[path] if texts is not None else rv.text(path)
        if cur is None:
            out.update({c["id"]: {"state": "gone"} for c in group})
            continue
        exp, ranges = expected(rv, path)
        pr = None if cur == exp else projection(exp, cur)
        out.update({c["id"]: _target(c, exp, cur, pr, ranges) for c in group})
    return out


def _target(change: dict, exp: str, cur: str, pr, ranges: dict) -> dict:
    found = [_site_target(exp, cur, pr, ranges[key]) for key, *_ in _sites(change)]
    state = max((f["state"] for f in found), key=RANK.__getitem__)
    if state == "gone":
        return {"state": "gone"}
    return {"state": state, "range": found[0]["range"], **({"from": found[1]["range"]} if len(found) > 1 else {})}


def _site_target(exp: str, cur: str, pr, at: tuple[int, int]) -> dict:
    es, ee = at
    piece = exp[es:ee]
    if pr is None:
        return {"state": "exact", "range": (es, ee)}
    r = pr.range(es, ee) if es < ee else (lambda p: None if p is None else (p, p))(pr.point(es))
    if r is None or cur[r[0] : r[1]] != piece:
        return {"state": "gone"}
    left, right = min(NEIGHBOURHOOD, es, r[0]), min(NEIGHBOURHOOD, len(exp) - ee, len(cur) - r[1])
    window = exp[es - left : ee + right]
    if cur[r[0] - left : r[1] + right] != window:
        return {"state": "shifted", "range": r}
    in_exp, in_cur = _occurrences(exp, window), _occurrences(cur, window)
    if len(in_exp) > 1 and pr.range(min(in_exp), max(in_exp) + len(window)) is None:
        return {"state": "ambiguous", "range": r}
    if len(in_cur) > 1:
        return {"state": "ambiguous", "range": r}
    return {"state": "exact", "range": r}


def locate(rv: Review, change: dict) -> tuple[int, int] | None:
    """Where a change now sits in the working file, or None if the author has
    since changed it."""
    t = target(rv, change)
    return None if t["state"] == "gone" else t["range"]


def _file_live(rv: Review, c: dict) -> bool:
    returned = rv.rec["round"]["returned"]
    current = rv.root / c["file"]
    if current.is_symlink():
        return False
    if c["status"] == "D":
        return not current.exists()
    r_bytes = gitutil.show_bytes(rv.root, returned, c["file"])
    if c["status"] == "R":
        previous = rv.root / c["old_file"]
        if previous.exists() or previous.is_symlink():
            return False
    return r_bytes is not None and current.is_file() and current.read_bytes() == r_bytes


def _file_diff(a: bytes | None, b: bytes | None, old: str, new: str) -> str:
    a, b = a or b"", b or b""
    if gitutil.is_binary(a) or gitutil.is_binary(b):
        return f"Binary file ({len(a)} → {len(b)} bytes)"
    lines = unified_diff(a.decode(errors="replace").splitlines(), b.decode(errors="replace").splitlines(),
                         fromfile=old, tofile=new, lineterm="")
    preview = "\n".join(islice(lines, 80))
    return preview[:12000] + ("\n… (preview truncated)" if len(preview) > 12000 or next(lines, None) else "")


def _file_conflict(rv: Review, c: dict) -> str:
    path = rv.root / c["file"]
    if c["status"] == "R" and ((old := rv.root / c["old_file"]).exists() or old.is_symlink()):
        return f"{old.name} has been recreated. Restoring the original would overwrite it."
    if path.is_symlink() or not path.is_file():
        return f"{c['file']} is no longer a regular file."
    old = gitutil.show_bytes(rv.root, rv.rec["round"]["returned"], c["file"])
    return f"{c['file']} changed after return.\n" + _file_diff(old, path.read_bytes(), "Returned", "Current")


def change_status(rv: Review, c: dict) -> str:
    if c["decision"]:
        return c["decision"]
    live = _file_live(rv, c) if c["type"] == "file" else target(rv, c)["state"] != "gone"
    return "pending" if live else "superseded"


def changes(rv: Review, locations: dict[str, dict] | None = None) -> list[dict]:
    """Each change with its state and, for text, the sentence around it as the
    reviewer left it, the change marked «»."""
    out = []
    returned = rv.rec["round"].get("returned")
    locations = targets(rv) if locations is None else locations
    texts = {}
    for c in rv.rec["changes"]:
        whole = c["type"] == "file"
        if whole:
            live = exact = _file_live(rv, c)
        else:
            place = locations[c["id"]]["state"]
            live, exact = place != "gone", place == "exact"
        state = c["decision"] or ("pending" if live else "superseded")
        x = dict(c, state=state, can_reject=state in ("pending", "accepted") and exact,
                 can_undo=state == "accepted" or (state == "rejected" and not whole and exact))
        if whole:
            old = c.get("old_file") or c["file"]
            a = gitutil.show_bytes(rv.root, rv.rec["round"]["base"], old)
            b = gitutil.show_bytes(rv.root, returned, c["file"])
            x["diff"] = _file_diff(a, b, old, c["file"])
            if not live and state in ("accepted", "superseded"):
                x["conflict"] = _file_conflict(rv, c)
        if returned and c["type"] != "file" and c.get("r_range"):
            if c["file"] not in texts:
                texts[c["file"]] = _r_text(rv, c["file"])
            text = texts[c["file"]]
            s, e = c["r_range"]
            x["line"] = text.count("\n", 0, s) + 1
            if c["type"] == "move":
                x["from_line"] = text.count("\n", 0, c["from"]["r_range"][0]) + 1
            x["context"] = _context(text, s, e, None, span=70)["before"]
        out.append(x)
    return out


def _find_change(rv: Review, cid: str) -> dict:
    for c in rv.rec["changes"]:
        if c["id"] == cid:
            return c
    raise ScrivError(f"No change {cid} in round {rv.id}")


def _record_decision(c: dict, decision: str, who: str, at: str, because: str | None, agent: str | None) -> None:
    c.update({"decision": decision, "by": who, "at": at})
    c.pop("because", None)
    c.pop("agent", None)
    if because and because.strip():
        c["because"] = because.strip()
    c.update(_agent(agent))


def decide(rv: Review, cid: str, decision: str, who: str, expect: str | None = None,
           because: str | None = None, agent: str | None = None) -> dict:
    with _locked(rv, expect, RETURNED) as writes:
        c = _find_change(rv, cid)
        if c["decision"] and not (c["decision"] == "accepted" and decision == "rejected"):
            raise ScrivError(f"{cid} is already {c['decision']}")
        state = change_status(rv, c)
        if state == "superseded":
            if because and because.strip():
                c.update({"because": because.strip(), "by": who, "at": record.now(), **_agent(agent)})
                writes[rv.record_rel] = record.dumps(rv.rec)
                return c
            raise Conflict(f"{cid} has been edited since the review, so it needs no decision. "
                           "Add --because to record why you rewrote it.")
        if decision == "rejected":
            writes.update(_reject_writes(rv, c))
        _record_decision(c, decision, who, record.now(), because, agent)
        writes[rv.record_rel] = record.dumps(rv.rec)
    if decision == "rejected" and c["type"] == "file" and c["status"] in ("D", "R"):
        gitutil.git(rv.root, "add", "--", c["old_file"] or c["file"])
    return dict(c, can_undo=decision == "accepted" or c["type"] != "file")


def decide_all(rv: Review, decision: str, who: str, expect: str | None = None,
               because: str | None = None, agent: str | None = None, stop_on_conflict: bool = False) -> dict:
    """Evaluate all pending changes against the same snapshot and write each file once."""
    if decision not in ("accepted", "rejected"):
        raise ScrivError(f"Unknown decision {decision!r}")
    done, skipped, restored = [], [], []
    with _locked(rv, expect, RETURNED) as writes:
        paths = {c["file"] for c in rv.rec["changes"] if c["type"] != "file"}
        texts = {path: rv.text(path) for path in paths}
        locations = targets(rv, texts)
        at, by_file = record.now(), {}
        for c in rv.rec["changes"]:
            if c["decision"]:
                continue
            whole = c["type"] == "file"
            t = locations.get(c["id"])
            if (whole and not _file_live(rv, c)) or (not whole and t["state"] == "gone"):
                continue
            if decision == "rejected":
                try:
                    if whole:
                        writes.update(_reject_writes(rv, c))
                        if c["status"] in ("D", "R"):
                            restored.append(c["old_file"] or c["file"])
                    else:
                        _require_exact(c, t)
                        by_file.setdefault(c["file"], []).append(c)
                except Conflict as e:
                    skipped.append({"id": c["id"], "reason": str(e)})
                    if stop_on_conflict:
                        break
                    continue
            _record_decision(c, decision, who, at, because, agent)
            done.append(c["id"])
        for path, group in by_file.items():
            writes[path] = _revert_text(texts[path], group, locations)
        if done:
            writes[rv.record_rel] = record.dumps(rv.rec)
    if restored:
        gitutil.git(rv.root, "add", "--", *restored)
    return {"done": done, "skipped": skipped}


def _reject_writes(rv: Review, c: dict) -> dict:
    if c["type"] == "file":
        if not _file_live(rv, c):
            raise Conflict(f"{c['id']} was not rejected. {_file_conflict(rv, c)}")
        base = rv.rec["round"]["base"]
        old = gitutil.show_bytes(rv.root, base, c["old_file"] or c["file"])
        if c["status"] == "A":
            return {c["file"]: None}
        if old is None:
            raise Conflict(f"The original of {c['old_file'] or c['file']} could not be read from git; nothing was changed.")
        if c["status"] == "R":
            return {c["file"]: None, c["old_file"]: old}
        return {c["file"]: old}
    t = target(rv, c)
    _require_exact(c, t)
    return {c["file"]: _put(rv.text(c["file"]), t, [s[3] for s in _sites(c)])}


def _require_exact(c: dict, t: dict) -> None:
    if t["state"] != "exact":
        why = {
            "gone": "it has been edited since the review",
            "shifted": "the text around it has been edited since the review",
            "ambiguous": "the passage is repeated, so scrivmark cannot be sure which copy is the reviewer's",
        }[t["state"]]
        raise Conflict(f"{c['id']} was not rejected because {why}. Nothing was changed. Edit the passage yourself "
                       f"instead; the change then becomes superseded, and `scrivmark reject {c['id']} --because \"...\"` "
                       "records your reason with it.")


def _put(cur: str, t: dict, texts: list[str]) -> str:
    """The text with each of a change's places (see `target`) replaced."""
    for (s, e), text in sorted(zip([t["range"], *([t["from"]] if "from" in t else [])], texts), reverse=True):
        cur = cur[:s] + text + cur[e:]
    return cur


def undo(rv: Review, cid: str, expect: str | None = None) -> dict:
    """Reopen a decision. Undoing a rejection puts the reviewer's text back,
    only where scrivmark's own restoration is still exactly in place."""
    with _locked(rv, expect, RETURNED) as writes:
        c = _find_change(rv, cid)
        if not c["decision"]:
            raise ScrivError(f"{cid} has no decision to undo.")
        _reopen(rv, c, writes)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return c


def _reopen(rv: Review, c: dict, writes: dict) -> None:
    """Make a decided change undecided again, putting the reviewer's text back
    after a rejection (only where scrivmark's restoration is exactly in place)."""
    if c["decision"] == "rejected":
        if c["type"] == "file":
            raise Conflict("Reopening a whole-file rejection is not supported; restore the file with git.")
        t = target(rv, c)
        if t["state"] != "exact":
            raise Conflict(f"The restored text for {c['id']} has been edited since, so the rejection cannot be reopened safely.")
        writes[c["file"]] = _put(rv.text(c["file"]), t, [s[4] for s in _sites(c)])
    undecide(c)


def undecide(c: dict) -> None:
    c.update({"decision": None, "by": None, "at": None})
    c.pop("because", None)
    c.pop("agent", None)


# ---------------------------------------------------------------- live (open) edits


def _live_key(rel: str, kind: str, start: tuple[int, int] | None, old: str | None,
              new: str | None, destination: tuple[int, int] | None = None) -> str:
    raw = json.dumps([rel, kind, start, old, new, destination]).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def live_changes(rv: Review) -> list[dict]:
    """Live tracked edits while a round is `open`, compared against `round.base`.
    Edits accepted locally in the viewer stay in the working files (and still go
    into the catalogue at `return`), while their redline is hidden during review."""
    if rv.status != "open":
        return []
    base_ref = rv.rec["round"]["base"]
    acc = {x["key"]: x for x in read_json(rv.root / LOCAL / rv.id / "accepted_edits.json", [])
           if isinstance(x, dict) and x.get("key")}
    out: list[dict] = []
    idx = 0
    for rel in rv.ms.files:
        cur = rv.text(rel)
        if cur is None:
            continue
        old = gitutil.show(rv.root, base_ref, rel) or ""
        if old == cur:
            continue
        for u in diff_units(old, cur, latex.is_tex(rel)):
            idx += 1
            key = _live_key(rel, u.type, u.old, u.old_text, u.new_text, u.arrived.old if u.arrived else None)
            entry = {
                "id": f"e{idx}", "key": key, "live": True, "type": u.type, "file": rel, "old_file": None,
                "base": u.old_text, "reviewer": u.new_text, "r_range": list(u.new), "b_range": list(u.old),
                "line": cur.count("\n", 0, u.new[0]) + 1,
                "context": _context(cur, u.new[0], u.new[1], None, span=70)["before"],
            }
            if u.type == "move":
                entry["from"] = {"r_range": list(u.left.new), "reviewer": u.left.new_text}
                entry["to"] = {"b_range": list(u.arrived.old), "base": u.arrived.old_text}
                entry["from_line"] = cur.count("\n", 0, u.left.new[0]) + 1
            out.append(entry)
    for rel in dict.fromkeys(rv.ms.bibliography):
        if rel in rv.ms.files:
            continue
        old, cur = gitutil.show(rv.root, base_ref, rel), rv.text(rel)
        if old == cur:
            continue
        idx += 1
        status = "A" if old is None else "D" if cur is None else "M"
        a = old.encode() if old is not None else None
        b = cur.encode() if cur is not None else None
        out.append({"id": f"e{idx}", "key": _live_key(rel, "file", None, old, cur),
                    "live": True, "type": "file", "file": rel, "old_file": None, "status": status,
                    "r_range": None, "base": "", "reviewer": _summary(status, rel, None, a, b),
                    "diff": _file_diff(a, b, rel, rel)})
    counts = Counter(c["key"] for c in out)
    for c in out:
        conflict = None
        if counts[c["key"]] > 1:
            conflict = "Several edits occupy the same base position. Edit the source directly."
        elif c.get("status") in ("A", "D"):
            conflict = "Use Git to restore an added or deleted bibliography file."
        hit = None if conflict else acc.get(c["key"])
        c.update(decision="accepted" if hit else None, state="unavailable" if conflict else "accepted" if hit else "pending",
                 by=hit.get("by") if hit else None, at=hit.get("at") if hit else None,
                 can_reject=not conflict, can_undo=bool(hit))
        if conflict:
            c["conflict"] = conflict
    for entry in reversed(read_json(rv.root / LOCAL / rv.id / "reverted_edits.json", [])):
        if not isinstance(entry, dict) or not entry.get("files") or not entry.get("meta"):
            continue
        valid = True
        for rel, info in entry["files"].items():
            cur = rv.text(rel)
            if cur is None or hashlib.sha256(cur.encode()).hexdigest() != info.get("after_hash"):
                valid = False
                break
        if not valid:
            continue
        meta = entry.get("meta")
        if meta:
            out.append({
                "id": entry["id"], "key": entry["id"], "undo_id": entry["id"], "live": True,
                "type": meta.get("type", "text"), "file": meta["file"], "old_file": None,
                "base": meta.get("base", ""), "reviewer": meta.get("reviewer", ""),
                "r_range": None, "line": meta.get("line"),
                "decision": "rejected", "state": "rejected",
                "can_reject": False, "can_undo": True,
                "by": meta.get("by"), "at": entry.get("at"),
            })
    return out


def _revert_text(cur: str, items: list[dict], locations: dict | None = None) -> str:
    """Restore disjoint sites in base order, including both ends of each move."""
    sites = []
    for k, c in enumerate(items):
        for key, rng, at, base, _ in _sites(c):
            if locations is not None:
                rng = locations[c["id"]]["range" if key == c["id"] else "from"]
            sites.append((rng, at, k, base))
    parts, pos = [], 0
    for (s, e), _, _, base in sorted(sites):
        if s < pos:
            raise Conflict("Overlapping edits could not be reverted together; revert one at a time.")
        parts.append(cur[pos:s])
        parts.append(base)
        pos = e
    parts.append(cur[pos:])
    return "".join(parts)


def _revert_live_file(rv: Review, cur: str, items: list[dict]) -> str:
    if items[0]["type"] == "file":
        old = gitutil.show(rv.root, rv.rec["round"]["base"], items[0]["file"])
        if old is None:
            raise Conflict("The original file is unavailable. Nothing was changed.")
        return old
    return _revert_text(cur, items)


def _record_revert(rv: Review, writes: dict, files: dict[str, tuple[str, str]],
                   meta: dict | None = None, *, source_context: dict | None = None) -> str:
    """Save a fail-closed undo snapshot for reverted live edit(s) in open mode."""
    uid = record.new_id("u")
    stack = read_json(rv.root / rv.reverted_rel, [])
    stack.append({
        "id": uid, "at": record.now(),
        **({"meta": meta} if meta else {}),
        **({"source_context": source_context} if source_context else {}),
        "files": {
            rel: {"after_hash": hashlib.sha256(after.encode()).hexdigest(), "prev_text": before}
            for rel, (before, after) in files.items()
        },
    })
    writes[rv.reverted_rel] = json.dumps(stack[-20:], indent=2, ensure_ascii=False)
    return uid


def decide_live(rv: Review, eid: str, decision: str, who: str, expect: str | None = None) -> dict:
    """Accept (hide markup locally) or reject (revert to base) one live edit while `open`."""
    if decision not in ("accepted", "rejected"):
        raise ScrivError(f"Unknown decision {decision!r}")
    with _locked(rv, expect, OPEN) as writes:
        cs = live_changes(rv)
        c = next((x for x in cs if x["id"] == eid or x["key"] == eid), None)
        if c is None:
            raise ScrivError(f"No live edit {eid} in round {rv.id}")
        if not c["can_reject"]:
            raise Conflict(c.get("conflict") or "This edit was already rejected. Undo it first.")
        acc = read_json(rv.root / rv.accepted_rel, [])
        if decision == "accepted":
            if not any(x.get("key") == c["key"] for x in acc):
                acc.append({"key": c["key"], "file": c["file"], "base": c["base"], "reviewer": c["reviewer"],
                            "by": who, "at": record.now()})
                writes[rv.accepted_rel] = json.dumps(acc, indent=2, ensure_ascii=False)
            return {**c, "decision": "accepted", "state": "accepted", "by": who, "can_undo": True}
        cur = rv.text(c["file"])
        if cur is None:
            raise Conflict(f"{c['file']} does not exist.")
        new_text = _revert_live_file(rv, cur, [c])
        writes[c["file"]] = new_text
        cleaned = [x for x in acc if x.get("key") != c["key"]]
        if len(cleaned) != len(acc):
            writes[rv.accepted_rel] = json.dumps(cleaned, indent=2, ensure_ascii=False)
        uid = _record_revert(rv, writes, {c["file"]: (cur, new_text)},
                             {"type": c["type"], "file": c["file"], "line": c.get("line"),
                              "base": c["base"], "reviewer": c["reviewer"], "by": who})
        return {**c, "decision": "rejected", "state": "rejected", "by": who, "undo_id": uid,
                "can_undo": True, "can_reject": False}


def decide_all_live(rv: Review, decision: str, who: str, expect: str | None = None) -> dict:
    """Accept (hide markup locally) or reject (revert to base) all pending live edits while `open`."""
    if decision not in ("accepted", "rejected"):
        raise ScrivError(f"Unknown decision {decision!r}")
    with _locked(rv, expect, OPEN) as writes:
        pending = [c for c in live_changes(rv) if c["state"] == "pending"]
        if not pending:
            return {"done": [], "skipped": []}
        if decision == "accepted":
            acc = read_json(rv.root / rv.accepted_rel, [])
            have = {x.get("key") for x in acc}
            at = record.now()
            for c in pending:
                if c["key"] not in have:
                    acc.append({"key": c["key"], "file": c["file"], "base": c["base"], "reviewer": c["reviewer"],
                                "by": who, "at": at})
                    have.add(c["key"])
            writes[rv.accepted_rel] = json.dumps(acc, indent=2, ensure_ascii=False)
            return {"done": [c["id"] for c in pending], "skipped": []}
        by_file: dict[str, list[dict]] = {}
        for c in pending:
            by_file.setdefault(c["file"], []).append(c)
        snapshots: dict[str, tuple[str, str]] = {}
        for rel, items in by_file.items():
            cur = rv.text(rel)
            if cur is None:
                continue
            new_text = _revert_live_file(rv, cur, items)
            writes[rel] = new_text
            snapshots[rel] = (cur, new_text)
        uid = _record_revert(rv, writes, snapshots,
                             {"type": "block", "file": next(iter(snapshots)), "line": None,
                              "base": f"{len(pending)} edit(s)", "reviewer": "rejected in bulk", "by": who}) if snapshots else None
        return {"done": [c["id"] for c in pending], "skipped": [], **({"undo_id": uid} if uid else {})}


def undo_live(rv: Review, target_id: str, expect: str | None = None) -> dict:
    """Undo a locally accepted live edit (show redline again) or restore a reverted live edit."""
    with _locked(rv, expect, OPEN) as writes:
        if target_id == "all":
            writes[rv.accepted_rel] = "[]"
            return {"undone": "all"}
        if target_id.startswith("u-"):
            stack = read_json(rv.root / rv.reverted_rel, [])
            hit = next((x for x in stack if x.get("id") == target_id), None)
            if hit is None:
                raise ScrivError("That revert can no longer be undone.")
            context = hit.get("source_context")
            if context and (context != edit_context(rv) or gitutil.current_branch(rv.root) != BRANCH_PREFIX + rv.id):
                raise StaleRevision("This wording was saved in another review context.")
            for rel, info in hit["files"].items():
                if context:
                    if rel not in rv.ms.sources:
                        raise Conflict(f"{rel} is no longer a manuscript file.")
                    path = rv.root / rel
                    contents = path.read_bytes() if path.is_file() else None
                else:
                    cur = rv.text(rel)
                    contents = cur.encode() if cur is not None else None
                if contents is None or hashlib.sha256(contents).hexdigest() != info["after_hash"]:
                    raise Conflict(f"{rel} changed since that revert, so it cannot be undone automatically.")
            for rel, info in hit["files"].items():
                writes[rel] = info["prev_text"].encode() if context else info["prev_text"]
            writes[rv.reverted_rel] = json.dumps([x for x in stack if x.get("id") != target_id], indent=2, ensure_ascii=False)
            return {"undone": target_id}
        cs = live_changes(rv)
        hit_c = next((x for x in cs if x["id"] == target_id or x["key"] == target_id), None)
        key = hit_c["key"] if hit_c else target_id
        acc = read_json(rv.root / rv.accepted_rel, [])
        kept = [x for x in acc if x.get("key") != key]
        if len(kept) == len(acc):
            raise ScrivError(f"No accepted edit {target_id} to undo.")
        writes[rv.accepted_rel] = json.dumps(kept, indent=2, ensure_ascii=False)
        return {"undone": hit_c["id"] if hit_c else target_id}


def contest(rv: Review, cid: str, who: str, because: str, expect: str | None = None,
            agent: str | None = None) -> dict:
    """The reviewer, signing off, sends a decision back to the authors to
    reconsider, with a reason. The change is undecided again (a rejected edit
    is put back) and the contest stays in its history."""
    if not because or not because.strip():
        raise ScrivError("Say why the decision should be reconsidered (--because).")
    with _locked(rv, expect, RESPONDED) as writes:
        c = _find_change(rv, cid)
        if c["decision"] not in ("accepted", "rejected"):
            raise ScrivError(f"{cid} has no decision to contest.")
        was = {"decision": c["decision"], "by": c["by"], "at": c["at"],
               **({"because": c["because"]} if c.get("because") else {}), **_agent(c.get("agent"))}
        if c["decision"] == "rejected" and c["file"] in signoff_edits(rv):
            raise Conflict(f"{c['file']} has been edited by hand during sign-off, so the reviewer's text was not "
                           "put back. Undo that edit (`git restore`) first.")
        _reopen(rv, c, writes)
        if c["file"] in writes:
            base = _signoff_base(rv)
            put_back = read_json(rv.root / _put_back_rel(rv), {})
            files = put_back.get("files", {}) if put_back.get("commit") == base else {}
            restored = _source_text(rv.root / c["file"], writes[c["file"]])
            files[c["file"]] = hashlib.sha256(restored.encode()).hexdigest()
            writes[_put_back_rel(rv)] = json.dumps({"commit": base, "files": files})
        c.setdefault("contested", []).append({"by": who, "at": record.now(), "because": because.strip(),
                                              "was": was, **_agent(agent)})
        writes[rv.record_rel] = record.dumps(rv.rec)
    return c


def _put_back_rel(rv: Review) -> str:
    return str((local_dir(rv.root, rv.id) / "contested.json").relative_to(rv.root))


def _signoff_base(rv: Review) -> str:
    """The commit the authors handed over at their last response (HEAD for
    records from before handovers named their commit)."""
    if integrated := rv.rec["round"].get("signoff_integration"):
        return integrated
    hs = handovers(rv.rec)
    return hs[-1].get("commit", "HEAD") if hs and hs[-1]["to"] == "reviewer" else "HEAD"


def signoff_edits(rv: Review) -> list[str]:
    """Files changed since the authors handed the round over, committed or
    not, other than by a contest in this turn putting the reviewer's text
    back. While the reviewer signs off the text is the authors': such an
    edit would reach them, or the merge, untracked."""
    base = _signoff_base(rv)
    put_back = read_json(rv.root / _put_back_rel(rv), {})
    allowed = put_back.get("files", {}) if put_back.get("commit") == base else {}
    changed = gitutil._nul(gitutil.git(rv.root, "diff", "--name-only", "-z", "--no-renames", base)) + gitutil.untracked(rv.root)
    out = []
    for rel in dict.fromkeys(changed):
        f = rv.root / rel
        if not is_managed(rel) and (not f.exists() or allowed.get(rel) != hashlib.sha256(f.read_bytes()).hexdigest()):
            out.append(rel)
    return out


# ---------------------------------------------------------------- anchoring


def _snapshot(rv: Review, text: str) -> str:
    h = hashlib.sha256(text.encode()).hexdigest()[:16]
    p = local_dir(rv.root, rv.id) / "snapshots" / h
    if not p.exists():
        atomic_write(p, text)
    return f"snap:{h}"


def _rev_for(rv: Review, rel: str, text: str) -> str:
    head = gitutil.rev(rv.root, "HEAD")
    if gitutil.show(rv.root, head, rel) == text:
        return f"git:{head}"
    return _snapshot(rv, text)


def _text_at(rv: Review, rel: str, rev: str) -> str | None:
    kind, _, ref = rev.partition(":")
    if kind == "git":
        return gitutil.show(rv.root, ref, rel)
    p = local_dir(rv.root, rv.id) / "snapshots" / ref
    return p.read_text() if p.exists() else None


def anchor_at(rv: Review, rel: str, s: int, e: int) -> dict:
    text = rv.text(rel)
    if text is None:
        raise ScrivError(f"{rel} does not exist")
    if not (0 <= s <= e <= len(text)):
        raise ScrivError("Anchor range is outside the file")
    return {
        "file": rel, "rev": _rev_for(rv, rel, text), "range": [s, e], "exact": text[s:e],
        "prefix": text[max(0, s - CONTEXT) : s], "suffix": text[e : e + CONTEXT],
    }


def _ws_pattern(text: str) -> str:
    return r"\s+".join(re.escape(part) for part in text.split())


def anchor_quote(rv: Review, rel: str, quote: str, prefix: str = "", suffix: str = "",
                 within: tuple[int, int] | None = None) -> dict:
    """Anchor to quoted source text. Whitespace in the quote matches any run of
    whitespace, so a phrase quoted from rendered prose finds its wrapped source.
    `within` limits the search to that stretch of the file."""
    text = rv.text(rel)
    if text is None:
        raise ScrivError(f"{rel} does not exist")
    if not quote.strip():
        raise ScrivError("The quote is empty")
    pat = re.compile(f"(?=({_ws_pattern(quote)}))")
    hits = [m.span(1) for m in pat.finditer(text)]
    everywhere = hits
    if within:
        hits = [h for h in hits if within[0] <= h[0] and h[1] <= within[1]]
    if prefix.strip():
        pre = re.compile(_ws_pattern(prefix) + r"\s*$")
        hits = [h for h in hits if pre.search(text[max(0, h[0] - 4 * len(prefix) - 20) : h[0]])]
    if suffix.strip():
        suf = re.compile(r"^\s*" + _ws_pattern(suffix))
        hits = [h for h in hits if suf.match(text[h[1] :])]
    line = lambda h: text.count("\n", 0, h[0]) + 1  # noqa: E731
    if not hits:
        if within and everywhere:
            raise ScrivError(f"The quoted text is not in those lines of {rel}; it is on line "
                             + ", ".join(str(line(h)) for h in everywhere[:8]))
        raise ScrivError(f"The quoted text does not occur in {rel}")
    if len(hits) > 1:
        where = ", ".join(str(line(h)) for h in hits[:8]) + (" and more" if len(hits) > 8 else "")
        raise Conflict(f"The quote occurs {len(hits)} times in {rel} (on lines {where}); "
                       "add --lines N, or --prefix or --suffix, to choose one")
    return anchor_at(rv, rel, *hits[0])


def _occurrences(text: str, needle: str) -> list[int]:
    out, i = [], text.find(needle)
    while needle and i != -1:
        out.append(i)
        i = text.find(needle, i + 1)
    return out


def _context_score(text: str, i: int, a: dict) -> int:
    pre, suf = a["prefix"], a["suffix"]
    before, after = text[max(0, i - len(pre)) : i], text[i + len(a["exact"]) : i + len(a["exact"]) + len(suf)]
    left = next((k for k in range(len(pre), -1, -1) if before.endswith(pre[len(pre) - k :])), 0)
    right = next((k for k in range(len(suf), -1, -1) if after.startswith(suf[:k])), 0)
    return left + right


def _lost_twin(old: str, a: dict, pr) -> bool:
    """The passage had a twin when it was anchored (the same text with the
    same stored context, or the same whole lines) and some copy of it did not
    survive. Which copy is left is then the diff's guess, not evidence."""
    s, e = a["range"]
    full = len(a["prefix"]) + len(a["suffix"])
    twins = [i for i in _occurrences(old, a["exact"]) if i != s and _context_score(old, i, a) == full]
    if a["exact"] and twins and any(pr.range(i, i + e - s) is None for i in [s, *twins]):
        return True
    ls = old.rfind("\n", 0, s) + 1
    le = old.find("\n", e)
    le = len(old) if le < 0 else le
    block = old[ls:le]
    if not block.strip():
        return False
    i = old.find(block)
    while i >= 0:
        whole = (i == 0 or old[i - 1] == "\n") and (i + len(block) == len(old) or old[i + len(block)] == "\n")
        if i != ls and whole and pr.range(i + s - ls, i + e - ls) is None:
            return True
        i = old.find(block, i + 1)
    return False


def _rival_lost(old: str, a: dict, pr) -> bool:
    """Another copy of the passage, in the same changed stretch (no unchanged
    line between them), did not survive. With the passage's own context
    changed too, the diff matched the survivor to one copy by position alone:
    "North: high / South: high" cut to "East: high" could be either."""
    s, e = a["range"]
    for i in _occurrences(old, a["exact"]):
        if i == s or pr.range(i, i + e - s) is not None:
            continue
        lo, hi = sorted((s, i))
        between = old[old.find("\n", lo) + 1 : old.rfind("\n", 0, hi) + 1] if "\n" in old[lo:hi] else ""
        at = old.find("\n", lo) + 1
        kept = False
        for line in between.splitlines(keepends=True):
            if line.strip() and pr.range(at, at + len(line)) is not None:
                kept = True
            at += len(line)
        if not kept:
            return True
    return False


def resolve(rv: Review, a: dict, cur: str | None = None, *, origins: dict | None = None) -> dict:
    """Locate an anchor in the current text.

    ok, exact   the passage is where it was, unchanged;
    ok, edited  its surroundings are intact and the passage itself was edited,
                or it was rewritten and solid context survives close by on
                both sides (the thread follows the new text);
    ok, removed it was deleted outright where context survives on both sides;
                the range is the empty point where it was;
    ok, moved   it is no longer where it was, but occurs once elsewhere with
                its full original context;
    orphan      none of these holds. A lookalike passage elsewhere is listed
                as a candidate, never adopted.

    `cur` stands in for the file's current text, to ask what an edit would do.
    """
    cur = rv.text(a["file"]) if cur is None else cur
    if cur is None:
        return {"state": "orphan", "candidates": []}
    key = (a["file"], a["rev"])
    if origins is None:
        origins = {}
    if key not in origins:
        origins[key] = _text_at(rv, *key)
    old = origins[key]
    hits = _occurrences(cur, a["exact"])
    full = len(a["prefix"]) + len(a["suffix"])
    unsure = {"state": "orphan", "why": "ambiguous", "candidates": [[i, i + len(a["exact"])] for i in hits]}
    if old is not None:
        pr = projection(old, cur)
        s, e = a["range"]
        if _lost_twin(old, a, pr):
            return unsure
        r = pr.range(s, e)
        if r and cur[r[0] : r[1]] == a["exact"]:
            if _context_score(cur, r[0], a) < full and _rival_lost(old, a, pr):
                return unsure
            return {"state": "ok", "how": "exact", "range": list(r)}
        left = pr.range(max(0, s - 16), s)
        right = pr.range(e, min(len(old), e + 16))
        if left and right and left[1] <= right[0]:
            return {"state": "ok", "how": "edited", "edited": True, "range": [left[1], right[0]]}
        near = pr.around(s, e)
        if near and near[0] < near[1]:
            return {"state": "ok", "how": "edited", "edited": True, "range": list(near)}
    else:
        near = None
    whole = [i for i in hits if _context_score(cur, i, a) == full]
    twins = old is not None and sum(1 for i in _occurrences(old, a["exact"]) if _context_score(old, i, a) == full) > 1
    if len(whole) == 1 and a["exact"] and twins:
        return unsure
    if len(whole) == 1 and a["exact"]:
        i = whole[0]
        return {"state": "ok", "how": "moved", "range": [i, i + len(a["exact"])]}
    if near and a["exact"]:
        return {"state": "ok", "how": "removed", "edited": True, "range": list(near)}
    return {"state": "orphan", "candidates": [[i, i + len(a["exact"])] for i in hits]}


# ---------------------------------------------------------------- threads


def _thread(rv: Review, tid: str) -> dict:
    for t in rv.rec["threads"]:
        if t["id"] == tid:
            return t
    raise ScrivError(f"No thread {tid} in round {rv.id}")


def threads(rv: Review) -> list[dict]:
    from .links import Reader
    reader = Reader(rv.root)
    return [dict(t, where=resolve(rv, t["anchor"]),
                 **({"links": [reader.summary(link) for link in t["links"]]} if t.get("links") else {}))
            for t in rv.rec["threads"]]


def comment(rv: Review, anchor: dict, body: str, who: str, expect: str | None = None,
            agent: str | None = None) -> dict:
    if rv.status == "closed":
        raise ScrivError("This round is closed.")
    with _locked(rv, expect, LIVE) as writes:
        t = {
            "id": record.new_id("t"), "status": "open", "anchor": anchor,
            "messages": [{"id": record.new_id("m"), "by": who, "at": record.now(), "body": body, **_agent(agent)}],
        }
        rv.rec["threads"].append(t)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return t


def add_many(rv: Review, items: list[dict], who: str, expect: str | None = None) -> list[dict]:
    """Add several comments and drafts at once, all or none. Each item has an
    `anchor` and `body`, and for drafts `draft: true` and optional `wording`."""
    if rv.status == "closed":
        raise ScrivError("This round is closed.")
    if any(i.get("draft") for i in items) and rv.status != "open":
        raise ScrivError("Drafts belong to the reviewer, before the round is returned.")
    out = []
    phase = OPEN if any(i.get("draft") for i in items) else LIVE
    with _locked(rv, expect, phase) as writes:
        if (not expect and any(t.get("links") for t in rv.rec["threads"])
                and any(i.get("draft") and i.get("by") for i in items)):
            raise StaleRevision("Review linked evidence first and use --expect to submit drafts.")
        ds = read_json(rv.root / rv.drafts_rel, [])
        for i in items:
            if i.get("draft"):
                d = {"id": record.new_id("d"), "anchor": i["anchor"], "body": i["body"], "wording": i.get("wording"),
                     "at": record.now(), "by": i.get("by")}
                ds.append(d)
                out.append(d)
            else:
                t = {"id": record.new_id("t"), "status": "open", "anchor": i["anchor"],
                     "messages": [{"id": record.new_id("m"), "by": i.get("by", who), "at": i.get("at") or record.now(),
                                   "body": i["body"], **_agent(i.get("agent"))}]}
                if i.get("at"):
                    t["messages"][0]["imported_at"] = record.now()
                rv.rec["threads"].append(t)
                out.append(t)
        writes[rv.record_rel] = record.dumps(rv.rec)
        if any(i.get("draft") for i in items):
            writes[rv.drafts_rel] = json.dumps(ds, indent=2, ensure_ascii=False)
    return out


HTML_COMMENT = re.compile(r"<!--(.*?)-->", re.S)
SIGNED = re.compile(r"^\s*([A-Z][\w.' -]{0,40}?),\s*(\d{4}-\d{2}-\d{2})\b")


def source_comments(rv: Review, importer: str) -> list[dict]:
    """HTML comments in the Markdown sources that no thread is anchored to yet,
    as items for add_many. A comment that opens "Name, YYYY-MM-DD" is signed by
    that name; others by the importer."""
    taken = {(t["anchor"]["file"], t["anchor"]["exact"]) for t in rv.rec["threads"]}
    out = []
    for rel in rv.ms.files:
        if latex.is_tex(rel):
            continue
        text = rv.text(rel) or ""
        for m in HTML_COMMENT.finditer(text):
            body = m.group(1).strip()
            if body and (rel, m.group(0)) not in taken:
                signed = SIGNED.match(body)
                out.append({"anchor": anchor_at(rv, rel, m.start(), m.end()),
                            "by": signed.group(1).strip() if signed else importer,
                            "at": signed.group(2) if signed else None,
                            "body": f"{body}\n\n(Imported by {importer} from a comment in the source.)",
                            "line": text.count("\n", 0, m.start()) + 1})
    return out


def reply(rv: Review, tid: str, body: str, who: str, expect: str | None = None,
          agent: str | None = None) -> dict:
    with _locked(rv, expect, LIVE) as writes:
        t = _thread(rv, tid)
        if t.get("links") and not expect:
            raise StaleRevision("Check the linked evidence and use --expect with the current review revision.")
        t["messages"].append({"id": record.new_id("m"), "by": who, "at": record.now(), "body": body, **_agent(agent)})
        t["status"] = "open"
        t.pop("resolved_by", None)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return t


def can_edit(rv: Review, m: dict, who: str) -> bool:
    """A message can be changed by whoever wrote it until the other side has
    seen it: during the turn in which it was written, by the side whose turn
    it is. The reviewer's first comments until the return, the authors'
    replies until they respond or close, and so on, turn by turn."""
    rnd = rv.rec["round"]
    role = acting(rv.rec)
    owner = m.get("owner") or m.get("by")
    if role is None or owner != who:
        return False
    if who != (rnd["reviewer"]["initials"] if role == "reviewer" else (rnd["author"] or {}).get("initials")):
        return False
    hs = handovers(rv.rec)
    return not hs or _ts(m["at"]) > _ts(hs[-1]["at"])


_KEEP = object()


def edit_message(rv: Review, tid: str, mid: str, body: str, who: str, expect: str | None = None,
                 new_by: str | None = None, new_agent: object = _KEEP) -> dict:
    """Change the text (and optionally the displayed attribution) of one of
    your own messages before the other side has seen it. If an agent drafted
    it, the drafted text stays in its history."""
    if not body.strip():
        raise ScrivError("A comment needs some text.")
    if new_by is not None and not new_by.strip():
        raise ScrivError("Commenter name cannot be empty.")
    with _locked(rv, expect, LIVE) as writes:
        t = _thread(rv, tid)
        m = next((x for x in t["messages"] if x["id"] == mid), None)
        if m is None:
            raise ScrivError(f"No message {mid} in thread {tid}")
        if not can_edit(rv, m, who):
            raise ScrivError("Only your own messages can be edited, and only until the other side has seen them "
                             "(until the round next changes hands).")
        body_changed = body != m["body"]
        if body_changed and m.get("drafted_by"):
            m.setdefault("draft_history", []).append(
                {"body": m["body"], "at": m.get("edited_at") or m["at"], "by": who if m.get("edited_at") else m["drafted_by"]})
        m["body"] = body
        if new_by is not None:
            clean_by = new_by.strip()
            if clean_by != who and not m.get("owner"):
                m["owner"] = who
            elif clean_by == who:
                m.pop("owner", None)
            m["by"] = clean_by
        if new_agent is not _KEEP:
            if isinstance(new_agent, str) and new_agent.strip():
                m["agent"] = new_agent.strip()
            else:
                m.pop("agent", None)
        if body_changed:
            m["edited_at"] = record.now()
        writes[rv.record_rel] = record.dumps(rv.rec)
    return t


def delete_message(rv: Review, tid: str, mid: str, who: str, expect: str | None = None) -> dict:
    """Take back one of your own messages before the other side has seen it.
    Deleting the comment that opens a thread deletes the thread, which needs
    every message in it to be yours and unseen. An edit applied with a kept
    draft stays in the text: it is a change of its own."""
    late = ("Only your own messages can be deleted, and only until the other side has seen them "
            "(until the round next changes hands). Resolve the thread instead.")
    with _locked(rv, expect, LIVE) as writes:
        t = _thread(rv, tid)
        m = next((x for x in t["messages"] if x["id"] == mid), None)
        if m is None:
            raise ScrivError(f"No message {mid} in thread {tid}")
        whole = m is t["messages"][0]
        if not all(can_edit(rv, x, who) for x in (t["messages"] if whole else [m])):
            raise ScrivError(late)
        if whole:
            rv.rec["threads"].remove(t)
        else:
            t["messages"].remove(m)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return {"thread": tid, "message": mid, "thread_deleted": whole}


def set_thread(rv: Review, tid: str, status: str, expect: str | None = None, who: str | None = None,
               agent: str | None = None) -> dict:
    with _locked(rv, expect, LIVE) as writes:
        t = _thread(rv, tid)
        t["status"] = status
        if status == "resolved" and who:
            t["resolved_by"] = {"by": who, "at": record.now(), **_agent(agent)}
        elif status == "open":
            t.pop("resolved_by", None)
        writes[rv.record_rel] = record.dumps(rv.rec)
    return t


def news(rv: Review) -> dict:
    """What the other side did in its last turn, for whoever's turn it is."""
    window = news_window(rv.rec)
    out = {"turn": acting(rv.rec), "since": window[0], "until": window[1], "messages": [], "resolved": [],
           "decisions": [], "contested": []}
    if window[1] is None:
        return out
    for t in rv.rec["threads"]:
        for m in t["messages"]:
            if _within(m["at"], window):
                out["messages"].append({"thread": t["id"], "message": m["id"], "by": m["by"], **_agent(m.get("agent")),
                                        "at": m["at"], "body": m["body"], "quote": t["anchor"]["exact"],
                                        "new_thread": m is t["messages"][0]})
        rb = t.get("resolved_by")
        if rb and _within(rb["at"], window):
            out["resolved"].append({"thread": t["id"], **rb})
    for c in rv.rec["changes"]:
        if (c.get("decision") in ("accepted", "rejected") or c.get("because")) and _within(c.get("at"), window):
            out["decisions"].append({"change": c["id"], "decision": c.get("decision") or "superseded",
                                     "by": c["by"], "at": c["at"],
                                     **({"because": c["because"]} if c.get("because") else {}), **_agent(c.get("agent"))})
        for k in c.get("contested", []):
            if _within(k["at"], window):
                out["contested"].append({"change": c["id"], **k})
    return out


def reattach(rv: Review, tid: str, anchor: dict, expect: str | None = None) -> dict:
    """Give a thread a new passage, by hand, keeping what it was first about."""
    if rv.status == "closed":
        raise ScrivError("This round is closed.")
    with _locked(rv, expect, LIVE) as writes:
        t = _thread(rv, tid)
        t["anchor"] = dict(anchor, was=t["anchor"].get("was") or t["anchor"].get("removed") or t["anchor"]["exact"])
        writes[rv.record_rel] = record.dumps(rv.rec)
    return t


def rebase_anchors(rv: Review, commit: str, snapshots_only: bool = False) -> list[str]:
    """Re-express every resolvable anchor against `commit`; return orphan ids.
    With `snapshots_only`, only anchors to a local snapshot, which no other
    clone has; the rest keep the text they were written against."""
    orphans = []
    for t in rv.rec["threads"]:
        if snapshots_only and not t["anchor"]["rev"].startswith("snap:"):
            continue
        where = resolve(rv, t["anchor"])
        if where["state"] != "ok":
            orphans.append(t["id"])
            continue
        s, e = where["range"]
        text = rv.text(t["anchor"]["file"])
        if where["how"] == "removed":
            t["anchor"]["removed"] = t["anchor"].get("removed") or t["anchor"]["exact"]
        t["anchor"].update({
            "rev": f"git:{commit}", "range": [s, e], "exact": text[s:e],
            "prefix": text[max(0, s - CONTEXT) : s], "suffix": text[e : e + CONTEXT],
        })
    return orphans


# ---------------------------------------------------------------- drafts


def agents(rv: Review, also: str | None = None) -> list[str]:
    """Every agent named in the round so far: drafting, commenting, deciding
    or handing over (plus `also`), in order of first appearance."""
    rec = rv.rec
    names = [h.get("agent") for h in rec["round"].get("handovers") or []]
    names += [c.get("agent") for c in rec["changes"]]
    for e in rec.get("drafted_edits") or []:
        names += [h.get("by") for h in e.get("history", [])] + [e.get("by")]
    names += [a.get("answered_by") for a in answered_asks(rv)]
    for t in rec["threads"]:
        names.append((t.get("resolved_by") or {}).get("agent"))
        names += [link.get("agent") for link in t.get("links", [])]
        for m in t["messages"]:
            names += [h.get("by") for h in m.get("draft_history", []) if "wording" in h]
            names += [m.get("agent"), m.get("drafted_by")]
    for d in read_json(rv.root / rv.drafts_rel, []):
        names += [d.get("by"), d.get("revised_by")]
    names.append(also)
    return list(dict.fromkeys(n for n in names if n))


def unnamed_agents(rv: Review, statement: str, also: str | None = None) -> list[str]:
    """Agents in the round that the statement does not mention by name."""
    flat = " ".join(statement.split()).casefold()
    return [a for a in agents(rv, also) if " ".join(a.split()).casefold() not in flat]


def drafts(rv: Review) -> list[dict]:
    return [dict(d, where=resolve(rv, d["anchor"])) for d in read_json(rv.root / rv.drafts_rel, [])]


def add_draft(rv: Review, anchor: dict, body: str, wording: str | None, expect: str | None = None,
              by: str | None = None) -> dict:
    if rv.status != "open":
        raise ScrivError("Drafts belong to the reviewer, before the round is returned.")
    with _locked(rv, expect, OPEN) as writes:
        if by and not expect and any(t.get("links") for t in rv.rec["threads"]):
            raise StaleRevision("Review linked evidence first and use --expect to submit a draft.")
        ds = read_json(rv.root / rv.drafts_rel, [])
        d = {"id": record.new_id("d"), "anchor": anchor, "body": body, "wording": wording, "at": record.now(), "by": by}
        ds.append(d)
        writes[rv.drafts_rel] = json.dumps(ds, indent=2, ensure_ascii=False)
    return d


def _context(text: str, s: int, e: int, wording: str | None, span: int = 90) -> dict:
    """The passage in its surroundings, before and after the wording, with the
    changed part marked «»."""
    a = max(0, s - span)
    a = text.rfind(" ", 0, a + 1) + 1 if a else 0
    z = min(len(text), e + span)
    space = text.find(" ", z)
    z = len(text) if space < 0 else space
    pre, post = text[a:s], text[e:z]
    lead, tail = ("…" if a else ""), ("…" if z < len(text) else "")
    flat = lambda x: " ".join(x.split())  # noqa: E731
    out = {"before": flat(f"{lead}{pre}«{text[s:e]}»{post}{tail}")}
    if wording is not None:
        out["after"] = flat(f"{lead}{pre}«{wording}»{post}{tail}")
    return out


def _fate(rv: Review, anchor: dict, text: str, s: int, e: int, wording: str) -> str:
    """What applying `wording` over [s, e) would do to another anchor there."""
    w = resolve(rv, anchor, text[:s] + wording + text[e:])
    if w["state"] != "ok":
        return "would lose its passage"
    return {"exact": "stays anchored, unchanged", "moved": "stays anchored",
            "edited": "stays anchored, on the edited text", "removed": "stays anchored where the text was removed"}[w["how"]]


def preflight(rv: Review, items: list[dict]) -> list[dict]:
    """For a batch about to be added: where each item lands, its wording in
    context, and what it overlaps (other items, drafts, threads, comments in
    the source). Overlaps are advisory; for an item with wording, each overlap
    says what keeping it would do to that thread or draft."""
    taken = []
    for d in drafts(rv):
        if d["where"]["state"] == "ok":
            taken.append((d["anchor"]["file"], *d["where"]["range"],
                          f"draft {d['id']}" + (f" by {d['by']}" if d.get("by") else ""), d))
    for t in threads(rv):
        if t["where"]["state"] == "ok" and t["status"] == "open":
            taken.append((t["anchor"]["file"], *t["where"]["range"], f"thread {t['id']}", t))
    for rel in rv.ms.files:
        for m in HTML_COMMENT.finditer(rv.text(rel) or ""):
            taken.append((rel, m.start(), m.end(), "a comment in the source", None))
    out = []
    spans = []
    for n, i in enumerate(items, 1):
        a = i["anchor"]
        s, e = a["range"]
        text = rv.text(a["file"]) or ""
        wording = i.get("wording")
        hits = []
        for f, x, y, label, other in taken:
            if f != a["file"] or not draftplan.overlap(s, e, x, y):
                continue
            if wording is not None and other is not None:
                fate = ("both propose wording; keep all leaves both for a choice" if other.get("wording") is not None
                        else _fate(rv, other["anchor"], text, s, e, wording))
                label = f"{label} ({fate})"
            hits.append(label)
        for m, (f, x, y, w) in spans:
            if f == a["file"] and draftplan.overlap(s, e, x, y):
                hits.append(f"item {m}" + (" (both propose wording; keep all leaves both for a choice)"
                                           if wording is not None and w is not None else ""))
        spans.append((n, (a["file"], s, e, wording)))
        out.append({"item": n, "file": a["file"], "line": text.count("\n", 0, s) + 1, "exact": a["exact"],
                    "draft": bool(i.get("draft")), "by": i.get("by"), "wording": wording,
                    **_context(text, s, e, wording), "overlaps": hits})
    return out


def revise_draft(rv: Review, did: str, body: str | None = None, wording: str | None = None,
                 clear_wording: bool = False, by: str | None = None, expect: str | None = None) -> dict:
    """Change a draft's body or wording in place. It keeps its author; the
    earlier version goes to its history, which is kept in the record if the
    draft is kept."""
    if rv.status != "open":
        raise ScrivError("Drafts belong to the reviewer, before the round is returned.")
    with _locked(rv, expect, OPEN) as writes:
        ds = read_json(rv.root / rv.drafts_rel, [])
        d = next((x for x in ds if x["id"] == did), None)
        if d is None:
            raise ScrivError(f"No draft {did}")
        d.setdefault("history", []).append({"body": d["body"], "wording": d["wording"], "at": d.get("revised_at") or d["at"],
                                            **({"by": d["revised_by"]} if d.get("revised_by") else {})})
        if body is not None:
            d["body"] = body
        if clear_wording:
            d["wording"] = None
        elif wording is not None:
            d["wording"] = wording
        d["revised_at"] = record.now()
        if by:
            d["revised_by"] = by
        else:
            d.pop("revised_by", None)
        writes[rv.drafts_rel] = json.dumps(ds, indent=2, ensure_ascii=False)
    return d


def _draft_plan(rv: Review, choices: list[dict] | None, expect: str | None):
    if rv.status != "open":
        raise ScrivError(PHASE_ERROR[OPEN])
    require_turn(rv)
    rev = rv.rev()
    if expect is not None and rev != expect:
        raise StaleRevision("The drafts or manuscript changed. Preview them again.")
    ds = read_json(rv.root / rv.drafts_rel, [])
    order = {rel: n for n, rel in enumerate(rv.ms.sources)}
    texts, origins, placed = {}, {}, []
    for d in ds:
        a = d["anchor"]
        rel = a["file"]
        if rel not in texts:
            if rel in order:
                config.inside(rv.root, rel)
            texts[rel] = rv.text(rel) if rel in order else None
        cur = texts[rel]
        where = resolve(rv, a, cur, origins=origins) if cur is not None else {"state": "orphan"}
        if where["state"] == "ok" and not a["exact"]:
            point = where["range"][0]
            if _context_score(cur, point, a) != len(a["prefix"]) + len(a["suffix"]):
                where = {"state": "orphan"}
        placed.append(dict(d, where=where))
    placed.sort(key=lambda d: (order.get(d["anchor"]["file"], len(order)), d["anchor"]["file"],
                               d["where"].get("range", [0, 0]), d["id"]))
    plan = draftplan.build(placed, texts, choices)
    plan.update(rev=rev, round=rv.id)
    if rv.rev() != rev:
        raise StaleRevision("The drafts or manuscript changed. Preview them again.")
    proof = json.dumps([str(rv.root.resolve()), me(rv.root), plan], sort_keys=True)
    plan["confirmation"] = hashlib.sha256(proof.encode()).hexdigest()
    return plan, ds, texts


def draft_plan(rv: Review, choices: list[dict] | None = None, expect: str | None = None) -> dict:
    """None selects only non-competing drafts. An explicit empty list selects nothing."""
    return _draft_plan(rv, choices, expect)[0]


def keep_drafts(rv: Review, who: str, choices: list[dict] | None = None, expect: str | None = None,
                confirmation: str | None = None) -> dict:
    with _locked(rv, expect, OPEN) as writes:
        plan, ds, texts = _draft_plan(rv, choices, expect)
        if confirmation is None and plan["confirm_required"]:
            raise Conflict("Preview the shared history and combined wording, then confirm the selection.")
        if confirmation is not None and confirmation != plan["confirmation"]:
            raise StaleRevision("This selection no longer matches its preview. Preview the drafts again.")
        lookup = {d["id"]: d for d in ds}
        anchors = {}
        for rel, edits in groupby(plan["edits"], key=lambda e: e["file"]):
            new, spans = draftplan.changes(texts[rel], edits)
            writes[rel] = new
            snap = _snapshot(rv, new)
            for did, (s, e) in spans.items():
                anchors[did] = {"file": rel, "rev": snap, "range": [s, e], "exact": new[s:e],
                                "prefix": new[max(0, s - CONTEXT):s], "suffix": new[e:e + CONTEXT]}
        kept, dropped, comments = [], [], []
        for item in plan["items"]:
            did, action = item["id"], item["action"]
            if action == "drop":
                dropped.append(did)
            elif "shared" in item:
                anchor = lookup[did]["anchor"]
                was = anchor["exact"] if did in anchors else None
                t = _keep(rv, item["shared"], anchors.get(did, anchor), who, was)
                if t:
                    comments.append(t)
                if action != "separate":
                    kept.append(did)
        if kept or dropped:
            done = set(kept + dropped)
            writes[rv.drafts_rel] = json.dumps([d for d in ds if d["id"] not in done], indent=2, ensure_ascii=False)
        if kept or comments:
            writes[rv.record_rel] = record.dumps(rv.rec)
    return {"kept": kept, "dropped": dropped, "left": plan["left"], "comments": comments, "rev": rv.after}


def keep_all(rv: Review, who: str, expect: str | None = None) -> dict:
    return keep_drafts(rv, who, expect=expect)


def drop_all(rv: Review, expect: str | None = None, *, did: str | None = None) -> dict:
    """Discard one or all drafts even when their source files are unavailable."""
    with _locked(rv, expect, OPEN) as writes:
        ds = read_json(rv.root / rv.drafts_rel, [])
        dropped = [d["id"] for d in ds if did is None or d["id"] == did]
        if did is not None and not dropped:
            raise ScrivError(f"No draft {did}")
        if dropped:
            rest = [d for d in ds if d["id"] != did] if did else []
            writes[rv.drafts_rel] = json.dumps(rest, indent=2, ensure_ascii=False)
    return {"dropped": dropped}


def _keep(rv: Review, d: dict, anchor: dict, who: str, was: str | None) -> dict | None:
    body, wording = d["body"], d["wording"]
    if was is not None and (d.get("by") or d.get("history")):
        rv.rec.setdefault("drafted_edits", []).append(
            {"by": d["by"] or "", "file": anchor["file"], "was": was, "wording": wording, "at": record.now(),
             **({"history": d["history"]} if d.get("history") else {})})
    if not (body and body.strip()):
        return None
    t = {
        "id": record.new_id("t"), "status": "open", "anchor": anchor,
        "messages": [{"id": record.new_id("m"), "by": who, "at": record.now(), "body": body}],
    }
    if d.get("by"):
        t["messages"][0]["drafted_by"] = d["by"]
    if d.get("history"):
        t["messages"][0]["draft_history"] = d["history"]
    rv.rec["threads"].append(t)
    return t


def _apply_wording(rv: Review, anchor: dict, wording: str, writes: dict, refusal: str) -> dict:
    """Replace the anchored text with `wording` as a real edit, only while that
    text is exactly as quoted; returns the anchor of the new text."""
    where = resolve(rv, anchor)
    cur = rv.text(anchor["file"])
    if where["state"] != "ok" or where["how"] == "edited" or cur[where["range"][0] : where["range"][1]] != anchor["exact"]:
        raise Conflict(refusal)
    s, e = where["range"]
    new = cur[:s] + wording + cur[e:]
    writes[anchor["file"]] = new
    return {
        "file": anchor["file"], "rev": _snapshot(rv, new), "range": [s, s + len(wording)],
        "exact": wording, "prefix": new[max(0, s - CONTEXT) : s],
        "suffix": new[s + len(wording) : s + len(wording) + CONTEXT],
    }


def triage(rv: Review, did: str, keep: bool, who: str, body: str | None = None,
           wording: str | None = None, expect: str | None = None, clear_wording: bool = False) -> dict | None:
    """Keep a draft as the reviewer's own (applying any wording as a real edit),
    or drop it."""
    if not keep:
        if not did:
            raise ScrivError("Name the draft to drop.")
        drop_all(rv, expect, did=did)
        return None
    choice = {"id": did, "action": "comment" if clear_wording else "keep"}
    if body is not None:
        choice["body"] = body
    if wording is not None and not clear_wording:
        choice["wording"] = wording
    out = keep_drafts(rv, who, [choice], expect)
    return next(iter(out["comments"]), None)


# ---------------------------------------------------------------- asks


def _asks_path(rv: Review) -> Path:
    return local_dir(rv.root, rv.id) / "asks.json"


def asks(rv: Review, include_done: bool = False) -> list[dict]:
    items = read_json(_asks_path(rv), [])
    return [dict(a, where=resolve(rv, a["anchor"])) for a in items if include_done or not a.get("done")]


def add_ask(rv: Review, anchor: dict, question: str, who: str, expect: str | None = None) -> dict:
    with _locked(rv, expect, LIVE) as writes:
        items = read_json(_asks_path(rv), [])
        item = {"id": record.new_id("q"), "anchor": anchor, "question": question, "by": who, "answer": None,
                "at": record.now(), "done": False}
        items.append(item)
        writes[str(_asks_path(rv).relative_to(rv.root))] = json.dumps(items, indent=2, ensure_ascii=False)
    return item


PRACTICE_QUESTION = "Does an empty burrow prove that no wombat uses it?"


def practice_ask(rv: Review, expect: str) -> dict:
    """A prewritten, optional exercise. Never run a model or generate a real attribution."""
    from . import hub

    with _locked(rv, expect, OPEN) as writes:
        if not hub.is_tutorial(rv.root) or "paper.md" not in rv.ms.files or gitutil.has_remote(rv.root):
            raise ScrivError("Use a local practice tutorial for the example.")
        items = read_json(_asks_path(rv), [])
        if any(x["question"] == PRACTICE_QUESTION for x in items):
            raise ScrivError("The sample answer is already in this round. Find it in the return preview.")
        item = {"id": record.new_id("q"), "anchor": anchor_quote(rv, "paper.md", "imperfect detection"),
                "question": PRACTICE_QUESTION, "by": who(rv), "at": record.now(), "done": False,
                "answer": "No. An animal can use a burrow without leaving a visible sign on every visit.",
                "answered_at": record.now(), "answered_by": "Tutorial example (prewritten)"}
        writes[rv.asks_rel] = json.dumps([*items, item], indent=2, ensure_ascii=False)
    return item


def update_ask(rv: Review, qid: str, answer: str | None = None, done: bool | None = None,
               wording: str | None = None, by: str | None = None, expect: str | None = None) -> dict:
    with _locked(rv, expect, LIVE) as writes:
        items = read_json(_asks_path(rv), [])
        item = next((a for a in items if a["id"] == qid), None)
        if item is None:
            raise ScrivError(f"No ask {qid}")
        if answer is not None:
            if not expect and any(t.get("links") for t in rv.rec["threads"]):
                raise StaleRevision("Review linked evidence first and use --expect to answer this question.")
            item.update({"answer": answer, "answered_at": record.now(), "answered_by": by, "wording": wording})
        if done is not None:
            item["done"] = done
        writes[str(_asks_path(rv).relative_to(rv.root))] = json.dumps(items, indent=2, ensure_ascii=False)
    return item


def apply_ask(rv: Review, qid: str, expect: str | None = None) -> dict:
    """Make an answer's proposed wording a real edit. The ask stays open, now
    anchored to the new text, so it can still become a comment."""
    if rv.status == "closed":
        raise ScrivError("This round is closed.")
    with _locked(rv, expect, ("open", "returned")) as writes:
        items = read_json(_asks_path(rv), [])
        item = next((a for a in items if a["id"] == qid), None)
        if item is None:
            raise ScrivError(f"No ask {qid}")
        if item.get("wording") is None or item.get("applied"):
            raise ScrivError(f"Ask {qid} has no wording to apply.")
        selection = item["anchor"].get("selection")
        if selection and not selection["replaceable"]:
            raise Conflict("This selection covers a wider source block or crosses markup. "
                           "Select the exact passage again, or edit the source directly.")
        anchor = _apply_wording(rv, item["anchor"], item["wording"], writes, "The passage has been edited since "
                                "the answer was written, so its wording was not applied. Edit the text yourself.")
        item.update({"applied": record.now(), "anchor": anchor, "asked_on": item["anchor"]["exact"]})
        if selection:
            item["asked_selection"] = selection
        writes[str(_asks_path(rv).relative_to(rv.root))] = json.dumps(items, indent=2, ensure_ascii=False)
    return item


def answered_asks(rv: Review) -> list[dict]:
    """The exchanges that travel with this round, including answers from other checkouts."""
    kept = {a["id"]: a for a in rv.rec.get("asks", [])}
    for a in read_json(rv.root / LOCAL / rv.id / "asks.json", []):
        if not a.get("answer"):
            continue
        old = kept.get(a["id"])
        # A clone may have answered the same Ask differently. Never erase an
        # answer the other side already received, or duplicate it on every turn.
        fields = ("question", "answer", "answered_by", "wording")
        if old and any(a.get(k) != old.get(k) for k in fields):
            key = json.dumps([a["id"], *(a.get(k) for k in fields)])
            a = dict(a, id="q-" + hashlib.sha256(key.encode()).hexdigest()[:16], alternative_to=a["id"])
        kept[a["id"]] = a
    return sorted(kept.values(), key=lambda a: a["at"])


def archive_asks(rv: Review) -> int:
    """Answered asks join the round record, apart from the comment threads, so
    the human-AI exchange behind a review is kept with it. Returns how many."""
    kept = answered_asks(rv)
    if kept:
        rv.rec["asks"] = kept
    return len(kept)


# ---------------------------------------------------------------- direct edits


def edit_context(rv: Review) -> dict:
    return {"project": str(rv.root.resolve()), "round": rv.id, "phase": rv.status, "person": me(rv.root),
            "turn": len(handovers(rv.rec)), "base": rv.rec["round"]["base"]}


def _wording_target(rv: Review, body: dict) -> tuple[dict, str, int, str]:
    rel = body.get("file")
    if rel not in rv.ms.sources:
        raise ScrivError(f"{rel} is not a manuscript file.")
    config.inside(rv.root, rel)
    raw = (rv.root / rel).read_bytes()
    original = raw.decode()
    lines = original.splitlines(keepends=True)
    match = re.fullmatch(r"(\d+)-(\d+)", body.get("lines", ""))
    if not match or not (1 <= (first := int(match[1])) <= (last := int(match[2])) <= len(lines)):
        raise StaleRevision("Select the passage again on the updated page.")
    offset = sum(map(len, lines[:first - 1]))
    block = "".join(lines[first - 1:last]).replace("\r\n", "\n").replace("\r", "\n")
    if rel not in rv.ms.files and not latex.is_tex(rel):
        body = {**body, "blocked": "generated"}
    tex = latex.macro_text(original) if latex.is_tex(rel) else False
    target = selection.wording(block, body, tex)
    target.update(file=rel, lines=body["lines"], file_rev=revision_of({rel: raw}), context=edit_context(rv))
    return target, original, offset, block


def wording_preview(rv: Review, body: dict) -> dict:
    if rv.status != "open":
        raise ScrivError("Suggest wording is available during open review.")
    require_turn(rv)
    return _wording_target(rv, body)[0]


def suggest(rv: Review, body: dict) -> dict:
    if not body.get("rev") or not body.get("key"):
        raise StaleRevision("Select the passage again on the updated page.")
    with _locked(rv, body["rev"], OPEN) as writes:
        target, original, offset, block = _wording_target(rv, body)
        if body.get("target") != target or gitutil.current_branch(rv.root) != BRANCH_PREFIX + rv.id:
            raise StaleRevision("The file, selection or review context changed. Select the passage again.")
        if not target["allowed"]:
            raise ScrivError(target["reason"])
        rel, proposal = target["file"], body.get("proposal")
        start, end = target["range"]
        selection.check_wording(block, start, end, proposal, latex.is_tex(rel))
        # Source offsets count normalized newlines. Preserve every byte
        # outside the selected range, even for mixed line endings.
        lines = original[offset:].splitlines(keepends=True)
        def raw_index(n):
            count = block.count("\n", 0, n)
            return offset + n + sum(line.endswith("\r\n") for line in lines[:count])
        changed = original[:raw_index(start)] + proposal + original[raw_index(end):]
        writes[rel] = changed.encode()
        uid = _record_revert(rv, writes, {rel: (original, changed)}, source_context=target["context"])
    return {"undo_id": uid, "rev": rv.after, "file": rel,
            "line": int(target["lines"].split("-")[0]) + block.count("\n", 0, start)}


def replace_lines(rv: Review, rel: str, first: int, last: int, new_text: str, file_rev: str | None = None,
                  *, context: dict | None = None) -> None:
    """Replace lines first..last (1-based, inclusive) of a manuscript file,
    if the file is still at `file_rev`."""
    if rv.status == "closed":
        raise ScrivError("This round is closed.")
    if rel not in rv.ms.sources:
        raise ScrivError(f"{rel} is not a manuscript file")
    with transaction(rv.root, file_rev, [rel]) as writes:
        rv.reload()
        if context is not None and (context != edit_context(rv)
                                    or gitutil.current_branch(rv.root) != BRANCH_PREFIX + rv.id):
            raise StaleRevision("The manuscript, round or acting identity changed during editing.")
        if rv.status not in ("open", "returned"):
            raise ScrivError("This round is closed." if rv.status == "closed" else
                             "The text is the authors' while you sign off; comment, or contest a decision, instead.")
        require_turn(rv)
        writable(rv, rel)
        lines = rv.text(rel).splitlines(keepends=True)
        if not (1 <= first <= last <= len(lines)):
            raise ScrivError("Those lines are no longer in the file; reload.")
        tail = "\n" if lines[last - 1].endswith("\n") and not new_text.endswith("\n") else ""
        lines[first - 1 : last] = [new_text + tail]
        writes[rel] = _source_text(rv.root / rel, "".join(lines))


def summary(rv: Review) -> dict:
    cs = changes(rv) if rv.status != "open" else []
    live = Counter(c["state"] for c in live_changes(rv))
    ts = threads(rv)
    count = lambda xs, k, v: sum(1 for x in xs if x[k] == v)  # noqa: E731
    frozen = {s: count(cs, "state", s) for s in ("pending", "accepted", "rejected", "superseded")}
    return {
        "round": rv.rec["round"],
        "rev": rv.rev(),
        "changes": frozen,
        "frozen_changes": frozen,
        "live_changes": {"pending": live["pending"], "kept": live["accepted"],
                         "undoable_rejections": live["rejected"], "unavailable": live["unavailable"]},
        "threads": {"open": count(ts, "status", "open"), "resolved": count(ts, "status", "resolved"),
                    "orphaned": sum(1 for t in ts if t["where"]["state"] != "ok")},
        "drafts": len(drafts(rv)) if rv.status == "open" else 0,
        "uncommitted": gitutil.dirty_paths(rv.root, (".scrivmark/",)),
    }
