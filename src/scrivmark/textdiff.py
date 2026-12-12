"""Word-level diff units between two versions of a source file, and projection
of ranges from one version onto another."""

import re
from bisect import bisect_right
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache

from . import latex
from .blocks import HIDDEN, Segment, guarded_segments, pandoc_blocks

TOKEN = re.compile(
    r"""
    (?P<fnref>\[\^[^\]\s]+\](?!:))
   |(?P<cite>\[[^\[\]\n]*@[^\[\]\n]*\])
   |(?P<link>!?\[[^\[\]\n]*\]\([^()\s]*(?:\s+"[^"]*")?\)(?:\{[^{}\n]*\})?)
   |(?P<math>\$\$.+?\$\$|\$[^$\s](?:[^$\n]*[^$\s])?\$)
   |(?P<code>`[^`\n]*`)
   |(?P<attr>\{[#.][^{}\n]*\})
   |(?P<ref>@[A-Za-z][\w:.#$%&+?<>~/-]*\w)
   |(?P<word>\w+(?:['’\-]\w+)*)
   |(?P<space>\s+)
   |(?P<punct>.)
    """,
    re.X | re.S,
)
WORDS = re.compile(r"\s+|\w+|[^\w\s]")
ATOMIC = {"fnref", "cite", "link", "math", "code", "attr", "ref"}
TEXT_KINDS = {"para", "heading", "list", "footnote", "table", "div", "float", "merged"}


@dataclass
class Token:
    text: str
    start: int
    kind: str


def tokens(text: str, base: int = 0, tex: bool = False) -> list[Token]:
    rx = latex.TOKEN if tex else TOKEN
    return [Token(m.group(), base + m.start(), m.lastgroup) for m in rx.finditer(text)]


POWER = r"(?:\^\{?[+−-]?\d+\}?|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
LITERAL = (r"[+−-]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)"
           rf"(?:[eE][+−-]?\d+|[ \t]*[×·][ \t]*10{POWER})?")
UNIT = (r"(?:[fpnµμmcdhkMG]?(?:mol|Pa|Hz|J|W|N|L|g|m|s|V|A|K|pc|yr)|min|h|hr|ha|kcal|°[CF]|ppm|ppb)"
        rf"(?:{POWER}|[−-]\d+)?(?!\w)")
QUANTITY = rf"{LITERAL}(?:[ \t]*(?:\\?%|‰|{UNIT}(?:(?:[·/]|[ \t]+){UNIT})*))?"
MEASUREMENT = re.compile(
    rf"(?:(?:[<>!=]=|[<=>≤≥≠≈~])[ \t]*)?{QUANTITY}"
    rf"(?:[ \t]*(?:–|—|-{{1,2}}|±|to\b)[ \t]*{QUANTITY})?"
)


def _diff_tokens(text: str, seg: Segment, tex: bool) -> list[Token]:
    """Keep a measurement in one decision without splitting markup tokens."""
    ts = tokens(text[seg.b0 : seg.b1], seg.b0, tex)
    out, i = [], 0
    while i < len(ts):
        t = ts[i]
        i += 1
        m = MEASUREMENT.match(text, t.start, seg.b1) if t.kind in ("word", "punct") else None
        if m and m.end() >= t.start + len(t.text):
            j = i
            while j < len(ts) and ts[j].start < m.end():
                j += 1
            last = ts[j - 1]
            end = last.start + len(last.text)
            if end == m.end() or last.kind == "word":
                out.append(Token(text[t.start:end], t.start, "number"))
                i = j
                continue
        out.append(t)
    return out


def pairs(src: str, tex: bool = False) -> list[tuple[int, int, str]]:
    """Matched source delimiters, excluding literal, escaped and generated material."""
    closing = {")": "(", "]": "[", "}": "{"}
    opened: dict[str, list[int]] = {}
    out = []
    skip = -1
    for t in tokens(src, tex=tex):
        i, mark = t.start, t.text
        if i < skip or t.kind not in ("punct", "word"):
            continue
        if not tex and mark == "\\":
            skip = i + 2
        elif mark in closing:
            left = closing[mark]
            if opened.get(left):
                out.append((opened[left].pop(), i + 1, left))
        elif mark in ("(", "[", "{"):
            opened.setdefault(mark, []).append(i)
        elif not tex and (mark in ("*", "~") or "_" in mark):
            for run in re.finditer(r"_+|[*~]", mark):
                a = i + run.start()
                if a < skip:
                    continue
                b = i + run.end()
                while b < len(src) and src[b] == src[a]:
                    b += 1
                skip = b
                key = src[a:b]
                if opened.get(key) and a and not src[a - 1].isspace():
                    out.append((opened[key].pop(), b, key))
                elif b < len(src) and not src[b].isspace():
                    opened.setdefault(key, []).append(a)
    return out


@dataclass
class Unit:
    type: str  # text | block | move
    old: tuple[int, int]
    new: tuple[int, int]
    old_text: str
    new_text: str
    # A move is two block units decided as one: `left` is the place the passage
    # was taken from and `arrived` the place it was put. The unit's own old
    # range and text are the passage where it was, its new ones where it is.
    left: "Unit | None" = None
    arrived: "Unit | None" = None


def _key(t: Token) -> str:
    return " " if t.kind == "space" else t.text


def _boundary(seq: list[Token], y: int) -> int:
    """How natural a place position y is for an edit to start or end."""
    if y <= 0 or y >= len(seq):
        return 6
    a, b = seq[y - 1], seq[y]
    space = next((t for t in (a, b) if t.kind == "space"), None)
    if space:
        return 4 if "\n" in space.text else 3
    return 1 if "punct" in (a.kind, b.kind) else 0


def _slide(ops: list[tuple], ot: list[Token], nt: list[Token]) -> list[tuple]:
    """Move each pure insertion or deletion to the equivalent position whose
    edges fall at spaces or line breaks, as diff-match-patch's semantic cleanup
    does, so "(0.40); ... between" is not reported as "0.40); ... between (" ."""
    ops = [list(o) for o in ops]
    for k in range(1, len(ops) - 1):
        tag = ops[k][0]
        if tag not in ("insert", "delete") or ops[k - 1][0] != "equal" or ops[k + 1][0] != "equal":
            continue
        seq, x1, x2 = (nt, ops[k][3], ops[k][4]) if tag == "insert" else (ot, ops[k][1], ops[k][2])
        before, after = ops[k - 1][2] - ops[k - 1][1], ops[k + 1][2] - ops[k + 1][1]
        best, top = 0, _boundary(seq, x1) + _boundary(seq, x2)
        s = 0
        while s < before and _key(seq[x1 - 1 - s]) == _key(seq[x2 - 1 - s]):
            s += 1
            score = _boundary(seq, x1 - s) + _boundary(seq, x2 - s)
            if score > top:
                best, top = -s, score
        s = 0
        while s < after and _key(seq[x1 + s]) == _key(seq[x2 + s]):
            s += 1
            score = _boundary(seq, x1 + s) + _boundary(seq, x2 + s)
            if score > top or (score == top and best != 0 and s < abs(best)):
                best, top = s, score
        if best:
            for idx in range(1, 5):
                ops[k][idx] += best
            ops[k - 1][2] += best
            ops[k - 1][4] += best
            ops[k + 1][1] += best
            ops[k + 1][3] += best
    return [tuple(o) for o in ops if o[0] != "equal" or o[2] > o[1]]


def _token_hunks(old: str, new: str, oseg: Segment, nseg: Segment, tex: bool = False) -> list[Unit]:
    ot, nt = _diff_tokens(old, oseg, tex), _diff_tokens(new, nseg, tex)
    sm = SequenceMatcher(None, [_key(t) for t in ot], [_key(t) for t in nt], autojunk=False)
    ops = _slide(sm.get_opcodes(), ot, nt)
    rewritten = _rewritten(ops, ot, nt, by_line=oseg.kind in ("list", "table"))
    groups: list[list[tuple]] = []
    cur: list[tuple] = []
    weight = 0
    for idx, op in enumerate(ops):
        tag, i1, i2, j1, j2 = op
        if tag != "equal":
            cur.append(op)
            weight += max(_words(ot[i1:i2]), _words(nt[j1:j2]))
        elif cur and idx < len(ops) - 1 and (idx in rewritten or _joins(ot[i1:i2], weight, ops[idx + 1], ot, nt)):
            cur.append(op)
        elif cur:
            groups.append(cur)
            cur, weight = [], 0
    if cur:
        groups.append(cur)
    units = []
    for g in groups:
        while g and g[-1][0] == "equal":
            g.pop()
        i1, j1 = g[0][1], g[0][3]
        i2, j2 = g[-1][2], g[-1][4]
        o0 = ot[i1].start if i1 < len(ot) else oseg.b1
        o1 = ot[i2 - 1].start + len(ot[i2 - 1].text) if i2 > i1 else o0
        n0 = nt[j1].start if j1 < len(nt) else nseg.b1
        n1 = nt[j2 - 1].start + len(nt[j2 - 1].text) if j2 > j1 else n0
        if i2 == i1 and i1 < len(ot):
            o0 = o1 = ot[i1].start
        if j2 == j1 and j1 < len(nt):
            n0 = n1 = nt[j1].start
        if old[o0:o1].strip() or new[n0:n1].strip():
            units.append(Unit("text", (o0, o1), (n0, n1), old[o0:o1], new[n0:n1]))
    if len(units) < 2:
        return units

    def boundaries(text, seg, offsets):
        points = list(offsets)
        contexts = [[] for _ in points]
        for a, b, mark in pairs(text[seg.b0:seg.b1], tex):
            for i in range(bisect_right(points, a + seg.b0), bisect_right(points, b + seg.b0 - 1)):
                contexts[i].append(mark)
        return contexts

    old_ctx = boundaries(old, oseg, (u.old[1] for u in units))
    new_ctx = boundaries(new, nseg, (u.new[1] for u in units))
    out, start = [], 0
    for k, u in enumerate(units):
        if k + 1 < len(units) and old_ctx[k] != new_ctx[k]:
            continue
        o, n = (units[start].old[0], u.old[1]), (units[start].new[0], u.new[1])
        out.append(Unit("text", o, n, old[slice(*o)], new[slice(*n)]))
        start = k + 1
    return out


def _words(ts: list[Token]) -> int:
    return sum(t.kind not in ("space", "punct") for t in ts)


def _joins(kept: list[Token], before: int, nxt: tuple, ot: list[Token], nt: list[Token]) -> bool:
    """Whether the unchanged stretch `kept` between two edits belongs to one
    rewrite: it is only whitespace, or it is a few words inside one clause
    (commas allowed, other punctuation not), fewer than the edits on both
    sides of it. "Wombats clearly prefer the
    sunniest aspect" rewritten around a surviving "the" is one change to
    decide, not two whose halves make no sense apart."""
    if all(t.kind == "space" for t in kept):
        return True
    n = _words(kept)
    if n > 3 or any(t.kind == "space" and "\n\n" in t.text for t in kept):
        return False
    if any(t.kind == "punct" and t.text != "," for t in kept):
        return False
    after = max(_words(ot[nxt[1] : nxt[2]]), _words(nt[nxt[3] : nxt[4]]))
    return n < min(before, after)


def _ends_sentence(ts: list[Token], by_line: bool) -> bool:
    for k, t in enumerate(ts):
        if t.kind == "space" and ("\n\n" in t.text or (by_line and "\n" in t.text)):
            return True
        if t.kind == "punct" and t.text in ".?!" and (k + 1 == len(ts) or ts[k + 1].kind == "space"):
            return True
    return False


def _rewritten(ops: list[tuple], ot: list[Token], nt: list[Token], by_line: bool) -> set[int]:
    """The unchanged stretches that lie inside a rewritten sentence: one with
    two or more edits that together change four words or more, and at least as
    many as they leave standing between them. Such a sentence is one change to
    decide; two word swaps in a short sentence stay two. In a list or table a
    line counts as a sentence."""
    spans: list[list[int]] = [[]]
    for idx, (tag, i1, i2, _, _) in enumerate(ops):
        if tag != "equal":
            spans[-1].append(idx)
        elif _ends_sentence(ot[i1:i2], by_line):
            spans.append([])
    out: set[int] = set()
    for edits in spans:
        if len(edits) < 2:
            continue
        between = [k for k in range(edits[0], edits[-1]) if ops[k][0] == "equal"]
        changed = sum(max(_words(ot[ops[k][1] : ops[k][2]]), _words(nt[ops[k][3] : ops[k][4]])) for k in edits)
        if changed >= max(4, sum(_words(ot[ops[k][1] : ops[k][2]]) for k in between)):
            out.update(between)
    return out


PAIR = 0.3
REFLOW = 0.6
MOVED = 0.6
WORD = re.compile(r"\w+")


def _ratio(a: list[str], b: list[str]) -> float:
    """How alike two blocks are, by their words in order: 0 if below PAIR."""
    if not a or not b:
        return 0.0
    sm = SequenceMatcher(None, a, b, autojunk=False)
    if sm.real_quick_ratio() < PAIR or sm.quick_ratio() < PAIR:
        return 0.0
    r = sm.ratio()
    return r if r >= PAIR else 0.0


def _reflow(one: list[str], first: list[str], second: list[str]) -> float:
    """Whether one block was split into two (or two joined into one): most of
    each piece's words are found, in order, in the single block."""
    if not one or not first or not second:
        return 0.0
    sm = SequenceMatcher(None, one, first + second, autojunk=False)
    cut = len(first)
    in_first = sum(max(0, min(m.b + m.size, cut) - m.b) for m in sm.get_matching_blocks())
    in_second = sum(max(0, m.b + m.size - max(m.b, cut)) for m in sm.get_matching_blocks())
    if in_first < REFLOW * len(first) or in_second < REFLOW * len(second):
        return 0.0
    return sm.ratio()


def _long_pairs(old: list[list[str]], new: list[list[str]]) -> list[tuple[int, int]]:
    """Pair similar paragraphs identified by words unique to the same two rows.
    Use only increasing matches, leaving moves and ambiguous intervals to _match."""
    def unique(rows):
        index = {}
        for i, ws in enumerate(rows):
            for w in set(ws):
                index[w] = None if w in index else i
        return index

    a, b = unique(old), unique(new)
    candidates = [[] for _ in old]
    reverse = [set() for _ in new]
    for word, i in a.items():
        j = b.get(word)
        if i is not None and j is not None:
            candidates[i].append(j)
            reverse[j].add(i)
    # The longest increasing sequence keeps a paragraph moved from first to
    # last from displacing every good match in between.
    ends, rows, previous = [], [], {}
    for i, js in enumerate(candidates):
        if not js or min(js) != max(js):
            continue
        j = js[0]
        if len(reverse[j]) > 1 or _ratio(old[i], new[j]) < REFLOW:
            continue
        k = bisect_right(ends, j)
        previous[i] = rows[k - 1] if k else None
        ends[k:k + 1], rows[k:k + 1] = [j], [i]
    out = []
    i = rows[-1] if rows else None
    while i is not None:
        out.append((i, candidates[i][0]))
        i = previous[i]
    return out[::-1]


def _match(okeys: list[str], nkeys: list[str], texty: list[bool], ntexty: list[bool],
           ofixed: list[bool], nfixed: list[bool]) -> list[tuple[str, int, int, int, int]]:
    """Pair the blocks of a changed region by likeness, in order, where a
    positional pairing would set a moved or inserted paragraph against an
    unrelated neighbour. Steps are ("same" | "pair" | "block" | "reflow", i1,
    i2, j1, j2); a block step covers what was removed or added, a reflow step
    a block split in two or two joined. A fixed
    block (one that moved) is paired with nothing."""
    n, m = len(okeys), len(nkeys)
    ow = [WORD.findall(k.lower()) if t and not f else [] for k, t, f in zip(okeys, texty, ofixed)]
    nw = [WORD.findall(k.lower()) if t and not f else [] for k, t, f in zip(nkeys, ntexty, nfixed)]
    if n * m > 900:
        out = []
        a = b = 0
        for i, j in [*_long_pairs(ow, nw), (n, m)]:
            if a < i or b < j:
                if a == i or b == j or (i - a) * (j - b) > 900:
                    out.append(("block", a, i, b, j))
                else:
                    gap = _match(okeys[a:i], nkeys[b:j], texty[a:i], ntexty[b:j], ofixed[a:i], nfixed[b:j])
                    out.extend((kind, a + i1, a + i2, b + j1, b + j2) for kind, i1, i2, j1, j2 in gap)
            if i < n:
                out.append(("pair", i, i + 1, j, j + 1))
            a, b = i + 1, j + 1
        return out
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    how: list[list[str]] = [[""] * (m + 1) for _ in range(n + 1)]
    for a in range(n + 1):
        for b in range(m + 1):
            if a == 0 and b == 0:
                continue
            options = []
            if a:
                options.append((best[a - 1][b], "del"))
            if b:
                options.append((best[a][b - 1], "ins"))
            if a and b:
                if ofixed[a - 1] or nfixed[b - 1]:
                    pass
                elif okeys[a - 1] == nkeys[b - 1]:
                    options.append((best[a - 1][b - 1] + 1.0, "same"))
                elif r := _ratio(ow[a - 1], nw[b - 1]):
                    options.append((best[a - 1][b - 1] + r, "pair"))
            if a and b >= 2 and (r := _reflow(ow[a - 1], nw[b - 2], nw[b - 1])):
                options.append((best[a - 1][b - 2] + 2 * r, "split"))
            if a >= 2 and b and (r := _reflow(nw[b - 1], ow[a - 2], ow[a - 1])):
                options.append((best[a - 2][b - 1] + 2 * r, "join"))
            best[a][b], how[a][b] = max(options, key=lambda o: o[0])
    steps: list[tuple[str, int, int, int, int]] = []
    a, b = n, m
    while a or b:
        da, db = {"del": (1, 0), "ins": (0, 1), "same": (1, 1), "pair": (1, 1), "split": (1, 2), "join": (2, 1)}[how[a][b]]
        kind = {"same": "same", "pair": "pair", "split": "reflow", "join": "reflow"}.get(how[a][b], "block")
        steps.append((kind, a - da, a, b - db, b))
        a, b = a - da, b - db
    steps.reverse()
    out: list[tuple[str, int, int, int, int]] = []
    for st in steps:
        loose = st[0] == "block" and (st[2] - st[1]) + (st[4] - st[3]) == 1
        if loose and out and out[-1][0] == "gap":
            out[-1] = ("gap", out[-1][1], st[2], out[-1][3], st[4])
        else:
            out.append(("gap" if loose else st[0], *st[1:]))
    return [("block" if k == "gap" else k, *rest) for k, *rest in out]


@dataclass
class Op:
    tag: str  # equal | pair | block
    old: list[Segment]
    new: list[Segment]
    units: list[Unit]
    move: int | None = None  # the same number on the two block ops of a move
    reflow: bool = False  # a block split in two, or two joined


def align(old: str, new: str, tex: bool = False) -> list[Op]:
    """Align the blocks of two texts. Paired prose blocks carry word-level
    units; everything else that differs is one block unit, except that a
    passage taken from one place and put in another is one move unit, carried
    by the op where it arrived."""
    os_, ns = guarded_segments(old, tex), guarded_segments(new, tex)
    ops = _align(old, new, os_, ns, tex, {}, {})
    was, now = _moves(old, new, os_, ns, ops)
    if not was:
        return ops
    moved = _align(old, new, os_, ns, tex, was, now)
    for g in set(was.values()):
        ends = [op for op in moved if op.move == g]
        if len(ends) != 2 or bool(ends[0].old) == bool(ends[1].old):
            return ops
        left, arrived = (ends[0], ends[1]) if ends[0].old else (ends[1], ends[0])
        a, b = left.units[0], arrived.units[0]
        arrived.units = [Unit("move", a.old, b.new, a.old_text, b.new_text, a, b)]
        left.units = []
    return moved


def _moves(old: str, new: str, os_: list[Segment], ns: list[Segment], ops: list[Op]) -> tuple[dict[int, int], dict[int, int]]:
    """Blocks removed in one place and added in another, the same or nearly
    so: old and new block indices, each mapped to its move's number. Blocks
    that moved together, side by side, are one move."""
    at_o = {id(s): i for i, s in enumerate(os_)}
    at_n = {id(s): j for j, s in enumerate(ns)}
    loose = [(k, op) for k, op in enumerate(ops) if op.tag == "block" and not op.reflow]
    gone = [(at_o[id(s)], k) for k, op in loose for s in op.old]
    come = [(at_n[id(s)], k) for k, op in loose for s in op.new]
    flat = lambda text, seg: " ".join(text[seg.b0 : seg.b1].split())  # noqa: E731
    words = lambda text, seg: WORD.findall(text[seg.b0 : seg.b1].lower())  # noqa: E731
    found = []
    same: dict[str, list[tuple[int, int]]] = {}
    for j, kn in come:
        same.setdefault(flat(new, ns[j]), []).append((j, kn))
    for i, ko in gone:
        o = flat(old, os_[i])
        if WORD.search(o):
            found += [(2.0, i, j) for j, kn in same.get(o, [])[:30]
                      if ko != kn or len(ops[ko].old) + len(ops[ko].new) > 2]
    # Nearly the same: prose only, between two different changes (within one
    # the order is kept, so nothing moved), and for no more blocks than
    # _match itself compares.
    prose_o = [(i, ko, words(old, os_[i])) for i, ko in gone if os_[i].kind in TEXT_KINDS]
    prose_n = [(j, kn, words(new, ns[j])) for j, kn in come if ns[j].kind in TEXT_KINDS]
    prose_o = [x for x in prose_o if len(x[2]) >= 6]
    if len(prose_o) * len(prose_n) <= 900:
        for i, ko, ow in prose_o:
            for j, kn, nw in prose_n:
                if ko != kn and (r := _ratio(ow, nw)) >= MOVED:
                    found.append((r, i, j))
    to: dict[int, int] = {}
    for _, i, j in sorted(found, key=lambda f: (-f[0], f[1], f[2])):
        if i not in to and j not in to.values():
            to[i] = j
    was: dict[int, int] = {}
    now: dict[int, int] = {}
    for i in sorted(to):
        g = was[i - 1] if to.get(i - 1) == to[i] - 1 else i
        was[i], now[to[i]] = g, g
    return was, now


def _align(old: str, new: str, os_: list[Segment], ns: list[Segment], tex: bool,
           was: dict[int, int], now: dict[int, int]) -> list[Op]:
    okeys = [old[s.b0 : s.b1] for s in os_]
    nkeys = [new[s.b0 : s.b1] for s in ns]
    sm = SequenceMatcher(None, okeys, nkeys, autojunk=False)
    ops: list[Op] = []

    def block(i1: int, i2: int, j1: int, j2: int, move: int | None = None, reflow: bool = False) -> None:
        o = (os_[i1].a, os_[i2 - 1].z) if i2 > i1 else (_point(os_, i1, len(old)),) * 2
        n = (ns[j1].a, ns[j2 - 1].z) if j2 > j1 else (_point(ns, j1, len(new)),) * 2
        # The blank line before a block belongs to the block before it. Where
        # that differs between the versions (the file's last paragraph removed,
        # or one added after it), the change takes it in, or rejecting a
        # removed last paragraph would put it back joined to the one above.
        if i1 and j1 and ops and ops[-1].tag != "block":
            po, pn = os_[i1 - 1].b1, ns[j1 - 1].b1
            if old[po : o[0]] != new[pn : n[0]]:
                o, n = (po, o[1]), (pn, n[1])
        unit = Unit("block", o, n, old[o[0] : o[1]], new[n[0] : n[1]])
        ops.append(Op("block", os_[i1:i2], ns[j1:j2], [unit], move, reflow))

    def blocks(i1: int, i2: int, j1: int, j2: int) -> None:
        """One block, or with moved blocks among them each move on its own."""
        while i1 < i2 or j1 < j2:
            if i1 < i2 and i1 in was:
                e = i1 + 1
                while e < i2 and was.get(e) == was[i1]:
                    e += 1
                block(i1, e, j1, j1, was[i1])
                i1 = e
            elif j1 < j2 and j1 in now:
                e = j1 + 1
                while e < j2 and now.get(e) == now[j1]:
                    e += 1
                block(i1, i1, j1, e, now[j1])
                j1 = e
            else:
                ie = next((k for k in range(i1, i2) if k in was), i2)
                je = next((k for k in range(j1, j2) if k in now), j2)
                block(i1, ie, j1, je)
                i1, j1 = ie, je

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            ops.append(Op("equal", os_[i1:i2], ns[j1:j2], []))
        elif tag == "replace":
            steps = _match(okeys[i1:i2], nkeys[j1:j2], [s.kind in TEXT_KINDS for s in os_[i1:i2]],
                           [s.kind in TEXT_KINDS for s in ns[j1:j2]],
                           [i in was for i in range(i1, i2)], [j in now for j in range(j1, j2)])
            for kind, a1, a2, b1, b2 in steps:
                oi, nj = i1 + a1, j1 + b1
                if kind == "same":
                    ops.append(Op("equal", os_[oi : oi + 1], ns[nj : nj + 1], []))
                elif kind == "pair":
                    oseg, nseg = os_[oi], ns[nj]
                    units = _token_hunks(old, new, oseg, nseg, tex)
                    if any(_opens(u.old_text) or _opens(u.new_text) for u in units) or \
                            _structure_differs(okeys[oi], _undo(new, nseg, units), tex):
                        block(oi, oi + 1, nj, nj + 1)
                    else:
                        ops.append(Op("pair", [oseg], [nseg], units))
                elif kind == "reflow":
                    block(oi, i1 + a2, nj, j1 + b2, reflow=True)
                elif a2 - a1 == b2 - b1 == 1 and os_[oi].kind == ns[nj].kind and os_[oi].kind in HIDDEN:
                    ops.append(Op("pair", [os_[oi]], [ns[nj]], _line_hunks(old, new, os_[oi], ns[nj])))
                else:
                    blocks(oi, i1 + a2, nj, j1 + b2)
        else:
            blocks(i1, i2, j1, j2)
    return ops


ENV = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")


def _opens(text: str) -> bool:
    """Whether a piece of LaTeX opens an environment it does not close, or
    closes one it did not open. Such a piece cannot be a change of its own:
    rejecting it alone would leave \\begin{figure*} ... \\end{figure}."""
    depth: dict[str, int] = {}
    for m in ENV.finditer(text):
        depth[m.group(2)] = depth.get(m.group(2), 0) + (1 if m.group(1) == "begin" else -1)
    return any(depth.values())


def _line_hunks(old: str, new: str, oseg: Segment, nseg: Segment) -> list[Unit]:
    """The changed lines of a block that is never shown as running text (a
    LaTeX preamble, a YAML header): each run of them is one change, where the
    whole block as one change would hide a one-line edit in fifty lines."""
    ol, nl = old[oseg.b0 : oseg.b1].splitlines(keepends=True), new[nseg.b0 : nseg.b1].splitlines(keepends=True)
    oat, nat = [oseg.b0 + x for x in _offsets(ol)], [nseg.b0 + x for x in _offsets(nl)]
    units = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, ol, nl, autojunk=False).get_opcodes():
        if tag != "equal":
            o, n = (oat[i1], oat[i2]), (nat[j1], nat[j2])
            units.append(Unit("text", o, n, old[o[0] : o[1]], new[n[0] : n[1]]))
    return units


def _undo(new: str, seg: Segment, units: list[Unit]) -> str:
    """The new block with every unit reversed. If the catalogue is complete,
    this has the same meaning as the old block."""
    text = new[seg.b0 : seg.b1]
    for u in sorted(units, key=lambda u: u.new, reverse=True):
        a, b = u.new[0] - seg.b0, u.new[1] - seg.b0
        text = text[:a] + u.old_text + text[b:]
    return text


def _structure_differs(a: str, b: str, tex: bool = False) -> bool:
    """Whether two texts differ in meaning (beyond reflowed whitespace),
    judged by pandoc."""
    if a == b:
        return False
    soft = lambda j: j.replace('"t": "SoftBreak"', '"t": "Space"')  # noqa: E731
    try:
        return soft(pandoc_blocks(a, tex)) != soft(pandoc_blocks(b, tex))
    except (RuntimeError, FileNotFoundError):
        return True


def diff_units(old: str, new: str, tex: bool = False) -> list[Unit]:
    if old == new:
        return []
    return [u for op in align(old, new, tex) for u in op.units]


def _point(segs: list[Segment], i: int, end: int) -> int:
    return segs[i].a if i < len(segs) else end


class Projection:
    """Maps character offsets in `old` to `new` through their unchanged stretches."""

    def __init__(self, old: str, new: str):
        self.identity = old == new
        self.old_len = len(old)
        self.new_len = len(new)
        self.runs: list[tuple[int, int, int]] = []
        self.starts: list[int] = []
        if self.identity:
            return
        ol, nl = old.splitlines(keepends=True), new.splitlines(keepends=True)
        oo, no = _offsets(ol), _offsets(nl)
        sm = SequenceMatcher(None, ol, nl, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                self.runs.append((oo[i1], no[j1], oo[i2] - oo[i1]))
            elif tag == "replace":
                self._match(old, new, oo[i1], oo[i2], no[j1], no[j2])
        self.runs.sort()
        merged: list[tuple[int, int, int]] = []
        for oa, na, n in self.runs:
            if merged and merged[-1][0] + merged[-1][2] == oa and merged[-1][1] + merged[-1][2] == na:
                merged[-1] = (merged[-1][0], merged[-1][1], merged[-1][2] + n)
            else:
                merged.append((oa, na, n))
        self.runs = merged
        self.starts = [r[0] for r in self.runs]

    def _match(self, old: str, new: str, a0: int, a1: int, b0: int, b1: int) -> None:
        """Unchanged stretches within a replaced run of lines: words first, then
        characters within each changed gap. Character matching over a whole
        paragraph is quadratic and dominated anchor resolution."""
        ta, tb = WORDS.findall(old, a0, a1), WORDS.findall(new, b0, b1)
        ao, bo = _offsets(ta), _offsets(tb)
        for tag, x1, x2, y1, y2 in SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes():
            oa, na = a0 + ao[x1], b0 + bo[y1]
            if tag == "equal":
                self.runs.append((oa, na, ao[x2] - ao[x1]))
            elif tag == "replace":
                a, b = old[oa : a0 + ao[x2]], new[na : b0 + bo[y2]]
                for blk in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
                    if blk.size:
                        self.runs.append((oa + blk.a, na + blk.b, blk.size))

    def range(self, s: int, e: int) -> tuple[int, int] | None:
        """Project [s, e) if it lies wholly inside one unchanged stretch."""
        if self.identity:
            return s, e
        k = bisect_right(self.starts, s) - 1
        if k < 0:
            return None
        oa, na, n = self.runs[k]
        if oa <= s and e <= oa + n:
            return na + (s - oa), na + (e - oa)
        return None

    def around(self, s: int, e: int, solid: int = 12, slack: int = 80) -> tuple[int, int] | None:
        """Where [s, e) went if it was rewritten: the new text between the
        nearest unchanged stretches of at least `solid` characters on either
        side, provided each lies within `slack` characters of the passage. The
        start and end of the file count as unchanged. A passage deleted outright
        comes back as the empty range where it was."""
        if self.identity:
            return s, e
        left = 0 if s <= slack else None
        right = self.new_len if self.old_len - e <= slack else None
        for oa, na, n in self.runs:
            if n < solid:
                continue
            if oa < s and oa + n >= s - slack:
                left = na + min(n, s - oa)
            if oa + n > e and oa <= e + slack and (right is None or right == self.new_len):
                right = na + max(0, e - oa)
        if left is None or right is None or left > right:
            return None
        return left, right

    def point(self, p: int, margin: int = 8) -> int | None:
        """Project an insertion point whose surroundings are unchanged."""
        s, e = max(0, p - margin), min(self.old_len, p + margin)
        r = self.range(s, e)
        return None if r is None else r[0] + (p - s)


@lru_cache(maxsize=64)
def projection(old: str, new: str) -> Projection:
    return Projection(old, new)


def _offsets(lines: list[str]) -> list[int]:
    out, pos = [], 0
    for line in lines:
        out.append(pos)
        pos += len(line)
    out.append(pos)
    return out
