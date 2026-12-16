"""Render the manuscript to HTML with source-mapped blocks and a redline.

Every block of current text is wrapped in a fenced div that names its file and
lines, so the page always knows which source a block came from. Changed blocks
carry `[old]{.scrv-del}` / `[new]{.scrv-ins}` spans, checked against pandoc:
removing the spans must give back exactly the current and the base text. Where
that fails, the old block is shown struck through above the new one.
"""

import json
import re
import secrets
import shutil
from dataclasses import dataclass, replace
from functools import lru_cache
from html import escape, unescape
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

import yaml

from . import blocks, config, figures, gitutil, latex, sanitize
from .blocks import HIDDEN, LATEX_LUA, PANDOC_FROM, fence_for, guarded_segments, line_of, pandoc_json, run_pandoc
from .config import Manuscript
from .errors import ScrivError
from .textdiff import Op, Unit, align

ASSETS = files("scrivmark") / "assets"
INLINE = {"Str", "Emph", "Underline", "Strong", "Strikeout", "Superscript", "Subscript", "SmallCaps",
          "Quoted", "Cite", "Code", "Space", "SoftBreak", "LineBreak", "Math", "RawInline", "Link",
          "Image", "Note", "Span"}


def _quoted(v) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _attrs(**kv) -> str:
    return " ".join(f'{k}="{_quoted(v)}"' for k, v in kv.items() if v not in (None, ""))


class _Builder:
    def __init__(self, fence: str, rel: str, cur: str, nonce: str, defs: str = "", includes=None, document=None):
        self.fence, self.rel, self.cur, self.nonce = fence, rel, cur, nonce
        self.tex = latex.is_tex(rel)
        self.defs = defs
        self.includes = includes
        self.document = document
        self.parts: list[str] = [self.defs + "\n\n"] if self.tex else []
        self.checks: list[tuple[int, str, str, str, str]] = []
        self.spans: dict[int, tuple[int, int, int]] = {}

    def wrap(self, body: str, cls: str, s: int, e: int, change: str | None = None) -> None:
        self.parts.extend(self._emit(body, cls, s, e, change))

    def _emit(self, body: str, cls: str, s: int, e: int, change: str | None = None) -> list[str]:
        """The wrapped block, cut at each \\input that stands on its own line,
        so the child's content comes at the include position. No cut is made
        for an include sharing its line with text (fragments would share a
        line range), inside a group or environment (say, within a tracked
        change), or after a macro defined earlier in the block (the later
        fragment, read separately, would lose it); that child follows the
        block."""
        classes = " ".join(f".{c}" for c in cls.split())
        exact = body == self.cur[s:e]

        def div(text: str, a: int, z: int) -> str:
            if exact:
                lead = len(text) - len(text.lstrip())
                a, z = s + a + lead, s + a + len(text.rstrip())
            else:
                a, z = s, e
            lines = f"{line_of(self.cur, a)}-{line_of(self.cur, max(a, z - 1))}"
            attrs = _attrs(file=self.rel, lines=lines, c=change, n=self.nonce, document=self.document)
            return f"{self.fence} {{{classes} {attrs}}}\n{self._src(text)}\n\n{self.fence}\n\n"

        out: list[str] = []
        if not (self.tex and self.includes) or re.match(r"^\s*\\begin\{(verbatim\*?|Verbatim|lstlisting|minted)\}", body):
            return [div(body, 0, len(body))]
        pos, late = 0, []
        for a, z, name in latex.input_spans(body):
            child = self.includes(self.rel, name)
            if not child:
                continue
            piece = "\n".join(latex.code_part(x) for x in body[pos:a].splitlines())
            before = body[body.rfind("\n", 0, a) + 1 : a]
            after = body[z : (body.find("\n", z) + 1 or len(body) + 1) - 1]
            alone = not before.strip() and not latex.code_part(after).strip()
            if alone and latex.balanced(piece) and not latex.DEFINES.search(latex.code_part(body[:a])):
                if body[pos:a].strip():
                    out.append(div(body[pos:a], pos, a))
                out.append(INCLUDE.format(child))
                pos = z
            else:
                late.append(child)
        if body[pos:].strip() or not out:
            out.append(div(body[pos:], pos, len(body)))
        return out + [INCLUDE.format(c) for c in late]

    def _src(self, body: str) -> str:
        return latex.code_block(body, self.nonce) if self.tex else body

    def old(self, body: str, change: str | None, moved: bool = False) -> None:
        if body.strip():
            attrs = _attrs(file=self.rel, c=change, n=self.nonce, document=self.document)
            self.parts.append(f"{self.fence} {{.scrv-old{' .scrv-from' if moved else ''} {attrs}}}\n{self._src(_historical(body, self.tex))}\n\n{self.fence}\n\n")

    def yaml(self, seg, first_file: bool) -> None:
        if first_file and seg.kind == "yaml":
            header = self.cur[seg.b0 : seg.b1]
            self.parts.append(header + "\n\n")
            try:
                fields = yaml.compose(header.rsplit("\n", 1)[0], Loader=yaml.SafeLoader)
            except yaml.YAMLError:
                return
            if isinstance(fields, yaml.MappingNode):
                for key, value in fields.value:
                    if key.value == "abstract":
                        first = key.start_mark.line + 1
                        last = max(first, value.end_mark.line + int(value.end_mark.column > 0))
                        attrs = _attrs(file=self.rel, lines=f"{first}-{last}", n=self.nonce)
                        self.parts.append(f"{self.fence} {{.scrv-b .scrv-abstract {attrs}}}\n\n{self.fence}\n\n")

    def inline(self, seg, marks: list[tuple[Unit, str | None]]) -> None:
        spliced, reverted = _splice(self.cur, seg.b0, seg.b1, marks, self.nonce, self.tex)
        cids = " ".join(sorted({c for _, c in marks if c}))
        pos = len(self.parts)
        self.checks.append((pos, spliced, self.cur[seg.b0 : seg.b1], reverted, cids))
        self.wrap(spliced, "scrv-b", seg.b0, seg.b1)
        self.spans[pos] = (len(self.parts) - pos, seg.b0, seg.b1)

    def finish(self) -> list[str]:
        for i in sorted(_verify(self.checks, self.fence, self.nonce, self.defs), reverse=True):
            pos, _, current, reverted, cids = self.checks[i]
            count, b0, b1 = self.spans[pos]
            old = _attrs(file=self.rel, c=cids, n=self.nonce, document=self.document)
            self.parts[pos : pos + count] = [
                f"{self.fence} {{.scrv-old {old}}}\n{self._src(_historical(reverted, self.tex))}\n\n{self.fence}\n\n",
                *self._emit(current, "scrv-b scrv-ins-block", b0, b1)]
        return self.parts


INCLUDE = "\x00scrv-include:{}\x00"
INCLUDE_RE = re.compile("\x00scrv-include:(.*)\x00")
FOOTNOTE_DEF = re.compile(r"^(\s{0,3})\[\^([^\]]+)\]:", re.M)


def _historical(body: str, tex: bool = False) -> str:
    """Old text shown for comparison must not define footnotes a second time."""
    return body if tex else FOOTNOTE_DEF.sub(r"\1\\[^\2]:", body)


def _edges(text: str) -> tuple[str, str, str]:
    core = text.strip()
    if not core:
        return text, "", ""
    i = text.index(core)
    return text[:i], core, text[i + len(core) :]


def _splice(cur: str, b0: int, b1: int, marked: list[tuple[Unit, str | None]], nonce: str,
            tex: bool = False) -> tuple[str, str]:
    spliced, reverted, pos = [], [], b0
    for u, cid in sorted(marked, key=lambda m: m[0].new):
        n0, n1 = u.new
        spliced.append(cur[pos:n0])
        reverted.append(cur[pos:n0])
        c = (f' c="{cid}"' if cid else "") + f' n="{nonce}"'
        o, n = _edges(u.old_text), _edges(u.new_text)
        spliced.append(o[0] or n[0])
        if o[1]:
            spliced.append(latex.mark("del", o[1], cid, nonce) if tex else f"[{o[1]}]{{.scrv-del{c}}}")
        if n[1]:
            spliced.append(latex.mark("ins", n[1], cid, nonce) if tex else f"[{n[1]}]{{.scrv-ins{c}}}")
        spliced.append(o[2] or n[2])
        reverted.append(u.old_text)
        pos = n1
    spliced.append(cur[pos:b1])
    reverted.append(cur[pos:b1])
    return "".join(spliced), "".join(reverted)


def _normal(node, mode: str):
    """Pandoc JSON with redline spans resolved for `mode` ('cur' or 'old').
    Inline spacing is ignored: the check guards markup structure, and pandoc
    trims spaces at span edges."""
    if isinstance(node, list):
        if node and all(isinstance(x, dict) and x.get("t") in INLINE for x in node):
            out = []
            for x in node:
                if x["t"] == "Span" and ("scrv-del" in x["c"][0][1] or "scrv-ins" in x["c"][0][1]):
                    keep = ("scrv-del" in x["c"][0][1]) == (mode == "old")
                    if keep:
                        out.extend(_normal(x["c"][1], mode))
                    continue
                out.append(_normal(x, mode))
            merged = []
            for x in out:
                if x["t"] in ("Space", "SoftBreak"):
                    continue
                if merged and x["t"] == "Str" and merged[-1]["t"] == "Str":
                    merged[-1] = {"t": "Str", "c": merged[-1]["c"] + x["c"]}
                    continue
                merged.append(x)
            return merged
        return [_normal(x, mode) for x in node]
    if isinstance(node, dict):
        return {k: (0 if k in ("citationHash", "citationNoteNum") else _normal(v, mode)) for k, v in node.items()}
    return node


def _verify(checks: list[tuple[int, str, str, str, str]], fence: str, nonce: str, defs: str = "") -> set[int]:
    """Return the indices of checks whose spliced redline does not round-trip.
    `defs` is the LaTeX definitions block when the file is LaTeX."""
    if not checks:
        return set()
    doc = [defs + "\n"] if defs else []
    for i, (_, spliced, cur, rev, _) in enumerate(checks):
        for kind, body in (("s", spliced), ("c", cur), ("r", rev)):
            body = latex.code_block(body, nonce) if defs else body
            doc.append(f"{fence} {{.scrv-g k=\"{i}{kind}\"}}\n{body}\n\n{fence}\n")
    try:
        parsed = pandoc_json("\n".join(doc), bool(defs), nonce)
    except RuntimeError:
        return set(range(len(checks)))
    pieces = {}
    for b in parsed["blocks"]:
        if b["t"] == "Div" and "scrv-g" in b["c"][0][1]:
            pieces[dict(b["c"][0][2])["k"]] = b["c"][1]
    bad = set()
    for i in range(len(checks)):
        s, c, r = pieces.get(f"{i}s"), pieces.get(f"{i}c"), pieces.get(f"{i}r")
        if s is None or _normal(s, "cur") != _normal(c, "cur") or _normal(s, "old") != _normal(r, "old"):
            bad.add(i)
    return bad


# (change id, start, end, type, base text); a move is two: "to", where the
# passage is, and "from", where it was
Pending = list[tuple[str, int, int, str, str]]
INS = "scrv-b scrv-ins-block"


def _reviewer_view(b: _Builder, old: str | None, first: bool) -> None:
    """Open round: everything that differs from base is the reviewer's."""
    cur = b.cur
    ops = align(old, cur, b.tex) if old is not None and old != cur else [Op("equal", [], guarded_segments(cur, b.tex), [])]
    for op in ops:
        if op.tag == "equal" or (op.tag == "pair" and (not op.units or op.new[0].kind in HIDDEN)):
            for seg in op.new:
                b.yaml(seg, first) if seg.kind in HIDDEN else b.wrap(cur[seg.b0 : seg.b1], "scrv-b", seg.b0, seg.b1)
        elif op.tag == "pair":
            b.inline(op.new[0], [(u, None) for u in op.units])
        else:
            moved = op.move is not None
            b.old("\n\n".join(old[s.b0 : s.b1] for s in op.old if s.kind not in HIDDEN), None, moved)
            for seg in op.new:
                b.yaml(seg, first) if seg.kind in HIDDEN else b.wrap(cur[seg.b0 : seg.b1], INS + " scrv-to" * moved, seg.b0, seg.b1)


def _author_view(b: _Builder, pending: Pending, first: bool) -> None:
    """Returned round: show only the frozen catalogue's pending changes, each
    at its projected place in the current text."""
    cur = b.cur
    segs = guarded_segments(cur, b.tex)
    blocks = [p for p in pending if p[3] != "text"]
    # a change that holds no block of the current text (a removal) is shown
    # ahead of the first block that starts at or after it
    bare = [p for p in blocks if not any(p[1] <= s.b0 and s.b1 <= p[2] for s in segs)]
    shown: set[tuple] = set()

    def old_once(p) -> None:
        if p not in shown:
            shown.add(p)
            b.old(p[4].strip("\n"), p[0], p[3] == "from")

    for seg in segs:
        for p in bare:
            if p[1] <= seg.b0:
                old_once(p)
        if seg.kind in HIDDEN:
            b.yaml(seg, first)
            continue
        hit = next((p for p in blocks if p not in bare and p[1] <= seg.b0 and seg.b1 <= p[2]), None)
        if hit:
            old_once(hit)
            b.wrap(cur[seg.b0 : seg.b1], INS + " scrv-to" * (hit[3] == "to"), seg.b0, seg.b1, hit[0])
            continue
        inside = [p for p in pending if p[3] == "text" and seg.b0 <= p[1] and p[2] <= seg.b1]
        if not inside:
            b.wrap(cur[seg.b0 : seg.b1], "scrv-b", seg.b0, seg.b1)
            continue
        b.inline(seg, [(Unit("text", (0, 0), (s, e), base, cur[s:e]), cid) for cid, s, e, _, base in inside])
    for p in bare:
        old_once(p)


def issue(coverage: dict, kind: str, message: str, file: str, line: int = 1) -> None:
    item = {"kind": kind, "message": message, "file": file, "line": line}
    if item not in coverage.setdefault("issues", []):
        coverage["issues"].append(item)


def dependencies(ms: Manuscript, text: str | None, *, snapshot: bool = False) -> Manuscript:
    """Respect the manuscript's YAML when no bibliography or style was configured."""
    if not text or latex.is_tex(ms.files[0]) or not text.startswith("---"):
        return ms
    header = re.match(r"^---[ \t]*\n(.*?)^(?:---|\.\.\.)[ \t]*$", text, re.M | re.S)
    if not header:
        return ms
    try:
        data = yaml.compose(header[1], Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return ms
    if not isinstance(data, yaml.MappingNode):
        return ms
    bib = ms.bibliography
    csl = ms.csl
    for key, value in data.value:
        if key.value == "bibliography" and not bib:
            entries = value.value if isinstance(value, yaml.SequenceNode) else [value]
            bib = [config.inside(ms.root, item.value, "Bibliography", snapshot=snapshot) for item in entries
                   if isinstance(item, yaml.ScalarNode) and item.value]
        if key.value == "csl" and not csl and isinstance(value, yaml.ScalarNode) and value.value:
            csl = config.inside(ms.root, value.value, "CSL style", snapshot=snapshot)
    return replace(ms, bibliography=bib, csl=csl)


def _texts(root, ms, overrides):
    sources = {}
    for rel in ms.files:
        path = root / rel
        sources[rel] = (overrides[rel] if overrides and rel in overrides else
                        path.read_text() if path.is_file() else None)
    return sources


@dataclass(frozen=True)
class _Layout:
    file: str
    line: int
    figure_file: str
    figure_line: int
    label: str
    placeholder: str | None

    @property
    def message(self) -> str:
        slot = f"The project's #figures placeholder ({self.placeholder})" if self.placeholder else "Project-specific placeholders"
        return (f"Files appear in reading order. The figure at {self.figure_file}:{self.figure_line} follows References. "
                f"{slot} cannot move it. The generated bibliography can add a second References heading. "
                "In a review copy, put figures and captions near their callouts. Remove the source heading only if redundant.")


def _multi_markdown(ms: Manuscript) -> bool:
    return len(ms.files) > 1 and all(f.lower().endswith(config.PROSE) for f in ms.files)


def _layout_candidate(texts: dict[str, str | None]) -> _Layout | None:
    """An empty References heading followed by a figure in a later file.

    Use source blocks for line numbers. Any intervening body (including a
    manual reference list in the next file) ends the candidate.
    """
    heading = placeholder = None
    for rel, text in texts.items():
        if not text or (not heading and "references" not in text.lower()):
            continue
        if not heading:
            placeholder = None
        lines = text.splitlines()
        for start, end, kind in blocks.scan(text):
            if kind in ("yaml", "comment"):
                continue
            if kind not in ("heading", "para"):
                heading = None
                continue
            body = "\n".join(lines[start:end]).rstrip()
            if re.fullmatch(r""" {0,3}<div\s+id=["']figures["']\s*>\s*</div>""", body, re.I):
                placeholder = f"{rel}:{start + 1}"
                continue
            if heading and rel != heading[0]:
                if re.fullmatch(r" {0,3}#{1,6}\s+Figures?", body, re.I):
                    continue
                label = re.search(r"(?:\)|\])\{#(fig-[^\s}]+)[^}]*\}$", body)
                if label and re.match(r" {0,3}!\[", body):
                    return _Layout(*heading, rel, start + 1, label[1], placeholder)
            heading = None
            if (re.fullmatch(r" {0,3}#{1,6}\s+References\s*#*\s*(?:\{[^}]*\})?", body, re.I)
                    or re.fullmatch(r" {0,3}References[ \t]*\n {0,3}(?:=+|-+)", body, re.I)):
                heading = rel, start + 1
    return None


def layout_note(ms: Manuscript) -> str | None:
    """Read-only setup check. Only parse plausible layouts, never run the render
    filters or citeproc (which create and prune caches in the review directory).
    """
    if not _multi_markdown(ms):
        return None
    try:
        texts = _texts(ms.root, ms, None)
        if None in texts.values() or not (item := _layout_candidate(texts)):
            return None
        ms = dependencies(ms, texts[ms.files[0]])
        keys = bib_entries(ms.root, ms)
        if not keys:
            return None
        doc = pandoc_json("\n\n".join(texts.values()))
    except (OSError, UnicodeError, RuntimeError, ScrivError):
        return None  # Optional advice must not block setup or mask a missing dependency.
    if doc["meta"].get("suppress-bibliography", {}).get("c") or not any(
            b["t"] == "Figure" and b["c"][0][0] == item.label for b in doc["blocks"]):
        return None

    def nodes(obj):
        if isinstance(obj, dict):
            yield obj
            obj = obj.values()
        elif not isinstance(obj, list):
            return
        for value in obj:
            yield from nodes(value)

    cited = False
    for node in nodes(doc["blocks"]):
        if node.get("t") == "Div" and node["c"][0][0] == "refs":
            return None  # An explicit bibliography slot controls placement.
        if node.get("citationId") in keys:
            cited = True
    if cited:
        return f"{item.file}:{item.line} · {item.message}"
    return None


def manuscript_markdown(root: Path, ms: Manuscript, nonce: str, base: str | None = None,
                        pending: dict[str, Pending] | None = None,
                        overrides: dict[str, str | None] | None = None,
                        old_overrides: dict[str, str] | None = None, *, coverage: dict | None = None) -> str:
    """The wrapped Markdown for the whole manuscript. With `base` and no
    `pending`, the redline is everything changed since `base` (reviewer view);
    with `pending`, it is those frozen changes only (author view). `overrides`
    and `old_overrides` substitute file text for Original or Compare views."""
    report = coverage if coverage is not None else {}
    sources = _texts(root, ms, overrides)
    roots = {r for r, text in sources.items() if latex.is_tex(r) and text and latex.is_root(text)}
    rendered = set()
    detached = set()

    def child(document, parent, name):
        rel = latex.resolve_input(root, parent, name, document)
        if rel and sources.get(rel) is not None:
            return rel
        text = sources[parent]
        at = next((a for a, _, n in latex.input_spans(text) if n == name), 0)
        issue(report, "include", f"Cannot resolve included source {name}.", parent, line_of(text, at))

    def expand(document, parent, code, seen):
        parts, pos = [], 0
        for a, z, name in latex.input_spans(code):
            parts.append(code[pos:a])
            pos = z
            rel = child(document, parent, name)
            if rel in seen:
                issue(report, "include", f"Circular include of {rel}.", parent)
            elif rel:
                rendered.add(rel)
                parts.append(expand(document, rel, sources[rel], seen + (rel,)))
        return "".join(parts) + code[pos:]

    def emit(document, rel, defs, seen):
        rendered.add(rel)
        cur = sources[rel]
        if cur is None:
            issue(report, "missing", f"Cannot display missing source {rel}.", rel)
            return f"::: {{.scrv-missing}}\n*{rel} is not present in this version.*\n:::\n\n"
        old = (old_overrides or {}).get(rel)
        if base and (not old_overrides or rel not in old_overrides):
            old = gitutil.show(root, base, rel) or ""
        if latex.is_tex(rel) and not defs:
            header = expand(document, rel, latex.preamble(cur), seen)
            defs = latex.defs_block(header + "\n\\begin{document}\n", nonce)
        b = _Builder(fence_for(cur + (old or "")), rel, cur, nonce, defs,
                     lambda p, n: child(document, p, n), document if defs else None)
        if pending is not None:
            _author_view(b, pending.get(rel, []), rel == ms.files[0])
        else:
            _reviewer_view(b, old, rel == ms.files[0])
        out = []
        for part in b.finish():
            m = INCLUDE_RE.fullmatch(part)
            if not m:
                out.append(part)
            elif m.group(1) in seen:
                issue(report, "include", f"Circular include of {m.group(1)}.", rel)
            else:
                out.append(emit(document, m.group(1), defs, seen + (m.group(1),)))
                out.append(defs + "\n\n")
        return "".join(out)

    out = []
    for rel in ms.files:
        if rel in roots or not latex.is_tex(rel) or (not roots and rel not in rendered):
            out.append(emit(rel, rel, "", (rel,)))
    for rel in ms.files:
        if rel not in rendered:
            detached.add(rel)
            issue(report, "detached", "Source is outside the assembled document.", rel)
            out.append(f"::: {{.detached}}\n**Detached source** — {rel}\n:::\n\n")
            out.append(emit(rel, rel, "", (rel,)))
    report["sources"] = [{"file": rel, "blocks": 0, "detached": rel in detached} for rel in ms.sources]
    return "".join(out)


def render(root: Path, ms: Manuscript, base: str | None = None,
           pending: dict[str, Pending] | None = None,
           overrides: dict[str, str | None] | None = None,
           old_overrides: dict[str, str] | None = None, *, coverage: dict | None = None,
           previous: Manuscript | None = None, embed=None) -> tuple[str, str]:
    nonce = secrets.token_hex(8)
    report = coverage if coverage is not None else {}
    report.setdefault("issues", [])
    report["title"] = ms.title
    texts = _texts(root, ms, overrides)
    if not embed:
        ms = dependencies(ms, texts[ms.files[0]])
    md = manuscript_markdown(root, ms, nonce, base, pending, overrides=texts, old_overrides=old_overrides,
                             coverage=report)
    for dep in ms.bibliography + ([ms.csl] if ms.csl else []):
        if not (root / dep).is_file():
            issue(report, "missing", f"Missing reference dependency {dep}.", dep)
    available = replace(ms, bibliography=[b for b in ms.bibliography if (root / b).is_file()],
                        csl=ms.csl if ms.csl and (root / ms.csl).is_file() else None)
    html, warnings = to_html(root, available, md, nonce, previous)
    html = sanitize.clean(_tag_references(html, bib_entries(root, available)))
    check = _Coverage(ms, report, embed, warnings, texts)
    check.feed(html)
    check.close()
    for item in report["issues"]:
        lines = check.lines(item["file"])
        if 0 < item["line"] <= len(lines):
            item["excerpt"] = lines[item["line"] - 1][:240]
        if item["message"] not in warnings:
            warnings += f"{item['file']}:{item['line']} {item['message']}\n"
    return check.embedded(html), warnings


class _Coverage(HTMLParser):
    """Inspect the final, sanitised output, including citation and figure resolution."""
    def __init__(self, ms, report, embed, warnings, texts):
        super().__init__()
        self.ms, self.report, self.embed = ms, report, embed
        self.sources = {x["file"]: x for x in report["sources"]}
        self.unresolved = set(re.findall(r"citation (\S+) not found", warnings))
        self.images = []
        self.context = []
        self.block = None
        self.old = False
        self.paths = None
        self.texts, self.split = texts, {}
        self.layout = _layout_candidate(texts) if _multi_markdown(ms) else None
        self.saw_figure = False

    def lines(self, rel):
        if rel not in self.split:
            self.split[rel] = (self.texts.get(rel) or "").splitlines()
        return self.split[rel]

    def warn(self, kind, message, needle=None):
        rel, start = (self.block["file"], self.block["start"]) if self.block else (self.ms.files[0], 1)
        if self.block and needle and self.block["end"] > start:
            lines = self.lines(rel)[start - 1:self.block["end"]]
            start += next((i for i, line in enumerate(lines) if needle in line), 0)
        issue(self.report, kind, message, rel, start)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = a.get("class", "").split()
        if tag in ("div", "span", "section"):
            self.context.append((self.block, self.old))
            self.old |= "scrv-old" in classes or "scrv-del" in classes
            if "scrv-b" in classes and a.get("data-file") in self.sources:
                rel = a["data-file"]
                first, last = map(int, a["data-lines"].split("-"))
                self.sources[rel]["blocks"] += 1
                self.block = {"file": rel, "start": first, "end": last, "empty": True}
        if not self.old:
            if layout := self.layout:
                if (tag == "figure" and a.get("id") == layout.label and self.block
                        and self.block["file"] == layout.figure_file
                        and self.block["start"] <= layout.figure_line <= self.block["end"]):
                    self.saw_figure = True
                # A generated bibliography at the end sits outside all source wrappers.
                if (self.saw_figure and not self.block and tag == "div" and a.get("id") == "refs"
                        and "csl-bib-body" in classes):
                    issue(self.report, "layout", layout.message, layout.file, layout.line)
            if "scrv-unresolved" in classes:
                name = a.get("title", "")
                self.warn("reference", f"Unresolved cross-reference {name}.", name.removeprefix("sec-"))
            if "scrv-unexpanded" in classes:
                self.warn("macro", "LaTeX could not be expanded. Check the source shown here.")
            for key in a.get("data-cites", "").split():
                if key in self.unresolved:
                    self.warn("citation", f"citation {key} not found", key)
        if tag in ("img", "math", "hr", "table", "svg") and self.block:
            self.block["empty"] = False
        if tag == "img" and "src" in a:
            self.image(a["src"])

    def handle_data(self, data):
        if self.block and data.strip() and not self.old:
            self.block["empty"] = False

    def handle_endtag(self, tag):
        if tag in ("div", "span", "section") and self.context:
            parent, old = self.context.pop()
            if self.block and self.block is not parent and self.block["empty"]:
                src = self.lines(self.block["file"])[self.block["start"] - 1:self.block["end"]]
                text = "\n".join(src).strip()
                if text and not re.match(r"^(?:\[[^]]+\]:|\\(?:maketitle|label|bibliography\w*|printbibliography|"
                                          r"(?:re)?newcommand|providecommand|def|input|include|clearpage|newpage)\b)", text):
                    self.warn("empty", "A source block produced no visible text.")
            self.block, self.old = parent, old

    def image(self, url):
        if self.embed:
            src, error = self.embed(url, self.old)
            tag = self.get_starttag_text()
            self.images.append((self.getpos(), tag, tag.replace(f'src="{escape(url)}"', f'src="{src}"', 1)
                                if src else f'<span class="scrv-missing">{escape(error)}</span>'))
            if error:
                self.warn("figure", error, Path(url).name)
        elif not self.old and url.startswith(("/files/", "/png/")):
            rel = unquote(urlsplit(url).path).split("/", 2)[-1]
            if url.startswith("/png/"):
                rel = rel.removesuffix(".png")
            if self.paths is None:
                self.paths = latex.graphics_paths(self.ms.root, self.ms.files)
            path = figures.locate(self.ms.root, rel, self.paths)
            image = figures.resolve(self.ms.root, path)
            if image is None:
                self.warn("figure", f"Figure unavailable ({rel}).", Path(rel).name)
            elif image.suffix.lower() in (".pdf", ".eps"):
                tools = ["pdftocairo"] + (["epstopdf"] if image.suffix.lower() == ".eps" else [])
                for tool in tools:
                    if not shutil.which(tool):
                        self.warn("figure", f"Displaying {rel} requires {tool}.", Path(rel).name)
        elif not self.old and url.startswith("/scrv-tikz/"):
            failed = tikz_cache(self.ms.root) / (Path(url).stem + ".failed")
            if failed.is_file():
                self.warn("figure", failed.read_text())
            elif not shutil.which("pdflatex") or not shutil.which("pdftocairo"):
                self.warn("figure", "Displaying TikZ requires pdflatex and pdftocairo.")

    def embedded(self, html):
        if not self.images:
            return html
        offsets = [0, *(m.end() for m in re.finditer("\n", html))]
        out, start = [], 0
        for (row, col), tag, replacement in self.images:
            pos = offsets[row - 1] + col
            out.extend((html[start:pos], replacement))
            start = pos + len(tag)
        return "".join(out) + html[start:]


BIB_KEY = re.compile(r"\s*@(\w+)\s*[{(]\s*([^,\s]+)\s*,")
YAML_ID = re.compile(r"\s*(?:- )?id:\s*['\"]?([^'\"\s]+)")
JSON_ID = re.compile(r'"id"\s*:\s*"([^"]+)"')
REF_DIV = re.compile(r'<div id="ref-([^"]+)" class="csl-entry"')


def _json_id(entry: str) -> str | None:
    try:
        key = json.loads(entry).get("id")
    except (ValueError, AttributeError):
        return next(iter(JSON_ID.findall(entry)), None)
    return str(key) if key is not None else None


def _bib_spans(rel: str, lines: list[str]) -> list[tuple[int, int, str | None]]:
    """(first, last, key) for each entry of a BibTeX, CSL YAML or CSL JSON file, 0-based.
    Entries that share a line (compact CSL JSON) each get their own key but the same
    line range, since source ranges are whole lines."""
    if rel.endswith((".bib", ".bibtex", ".biblatex")):
        starts = [(i, m.group(2)) for i, line in enumerate(lines)
                  if (m := BIB_KEY.match(line)) and m.group(1).lower() not in ("comment", "string", "preamble")]
        ends = [s for s, _ in starts[1:]] + [len(lines)]
        return [(i, end - 1, key) for (i, key), end in zip(starts, ends)]
    if rel.endswith((".yaml", ".yml")):
        items = [i for i, line in enumerate(lines) if re.match(r"\s*- ", line)]
        if not items:
            return []
        indent = min(len(lines[i]) - len(lines[i].lstrip()) for i in items)
        tops = [i for i in items if len(lines[i]) - len(lines[i].lstrip()) == indent]
        out = []
        for i, end in zip(tops, tops[1:] + [len(lines)]):
            body = lines[i:end]
            stop = next((k for k, line in enumerate(body[1:], 1)
                         if line.strip() and len(line) - len(line.lstrip()) <= indent), len(body))
            key = next((m.group(1) for line in body[:stop] if (m := YAML_ID.match(line))), None)
            out.append((i, i + stop - 1, key))
        return out
    if rel.endswith(".json"):
        out, depth, start, in_str, esc, buf = [], 0, 0, False, False, []
        for i, line in enumerate(lines):
            for ch in line + "\n":
                if in_str:
                    in_str, esc = (not (ch == '"' and not esc)), (ch == "\\" and not esc)
                    if depth >= 2:
                        buf.append(ch)
                    continue
                if ch == '"':
                    in_str = True
                elif ch in "[{":
                    depth += 1
                    if depth == 2:
                        start, buf = i, []
                elif ch in "]}":
                    if depth == 2:
                        out.append((start, i, _json_id("".join(buf) + ch)))
                    depth -= 1
                if depth >= 2:
                    buf.append(ch)
        return out
    return []


def bib_entries(root: Path, ms: Manuscript) -> dict[str, tuple[str, int, int]]:
    """Each citation key's entry in the bibliography files, as (file, first line, last line)."""
    out: dict[str, tuple[str, int, int]] = {}
    for rel in ms.bibliography:
        p = root / rel
        if not p.is_file():
            continue
        lines = p.read_text().splitlines()
        for first, last, key in _bib_spans(rel, lines):
            while last > first and not lines[last].strip():
                last -= 1
            if key:
                out.setdefault(key, (rel, first + 1, last + 1))
    return out


def _tag_references(html: str, entries: dict[str, tuple[str, int, int]]) -> str:
    """Point each generated reference-list entry at its source, so it can be
    commented on and edited like a manuscript block."""
    def tag(m: re.Match) -> str:
        hit = entries.get(unescape(m.group(1)))
        if not hit:
            return m.group(0)
        rel, first, last = hit
        return (f'<div id="ref-{m.group(1)}" class="csl-entry scrv-b scrv-ref" '
                f'data-file="{escape(rel)}" data-lines="{first}-{last}"')
    return REF_DIV.sub(tag, html)


def tikz_cache(root: Path) -> Path:
    d = root / ".scrivmark" / "cache" / "tikz"
    d.mkdir(parents=True, exist_ok=True)
    return d


def cite_cache(root: Path, keep: int = 40) -> Path:
    """Processed citations (citecache.lua), newest `keep` results."""
    d = root / ".scrivmark" / "cache" / "cites"
    d.mkdir(parents=True, exist_ok=True)
    old = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[keep:]
    for p in old:
        p.unlink(missing_ok=True)
    return d


@lru_cache(maxsize=1)
def _math_flag() -> str:
    """--mathml became --math-method=mathml in later pandoc releases."""
    help_text = run_pandoc(["pandoc", "--help"]).stdout
    return "--math-method=mathml" if "--math-method" in help_text else "--mathml"


def to_html(root: Path, ms: Manuscript, markdown: str, nonce: str,
            previous: Manuscript | None = None) -> tuple[str, str]:
    if any(latex.is_tex(f) for f in ms.files):
        latex.require_reader()
    cmd = [
        "pandoc", "-f", PANDOC_FROM, "-t", "html5", _math_flag(), "--wrap=none", "--standalone",
        "--template", str(ASSETS / "template.html"),
        "--lua-filter", LATEX_LUA, "--metadata", f"scrv-cache={tikz_cache(root)}",
        "--lua-filter", str(ASSETS / "scrivmark.lua"),
        "--lua-filter", str(ASSETS / "citations.lua"), "--metadata", f"scrv-cites={cite_cache(root)}",
        "--metadata", "link-citations=true", "--metadata", "pagetitle=scrivmark",
        "--metadata", "reference-section-title=References", "--metadata", f"scrv-nonce={nonce}",
        "--metadata", f"scrv-bib={'provided' if ms.bibliography else 'none'}",
        "--metadata", f"scrv-style={'provided' if ms.csl else 'none'}",
    ]
    for bib in ms.bibliography:
        cmd += ["--bibliography", str(root / bib)]
    if ms.csl:
        cmd += ["--csl", str(root / ms.csl)]
    if previous:
        deps = {"bibliography": [str(previous.root / b) for b in previous.bibliography],
                "csl": str(previous.root / previous.csl) if previous.csl else None}
        with NamedTemporaryFile("w", suffix=".json") as metadata:
            json.dump({"scrv-previous-" + nonce: deps}, metadata)
            metadata.flush()
            proc = run_pandoc(cmd + ["--metadata-file", metadata.name], markdown, cwd=root)
    else:
        proc = run_pandoc(cmd, markdown, cwd=root)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr)
    return proc.stdout, proc.stderr
