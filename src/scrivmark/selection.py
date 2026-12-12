"""Map text selected in the rendered page back to a source range.

The block's source is reduced to plain text with a map back to source offsets:
emphasis markers and link targets drop out, and generated material (citations,
cross-references, maths) becomes one placeholder standing for its whole token.
The selection is then found by its start and end in that plain text. A
selection that cannot be placed exactly falls back to the whole block.
"""

import json
import re
import string

from . import latex
from .blocks import pandoc_blocks
from .errors import ScrivError
from .textdiff import pairs, tokens

GENERATED = {"fnref", "cite", "ref", "math"}
TYPOGRAPHY = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                            "\u2013": "-", "\u2014": "-", "\u00a0": " "})
PLACEHOLDER = "￼"


def _plain(src: str, tex: bool | dict[str, str] = False) -> tuple[str, list[tuple[int, int]]]:
    chars: list[str] = []
    spans: list[tuple[int, int]] = []

    def emit(ch: str, s: int, e: int) -> None:
        ch = ch.translate(TYPOGRAPHY)
        if ch.isspace():
            if chars and chars[-1] == " ":
                return
            ch = " "
        if ch == "-" and chars and chars[-1] == "-" and spans[-1][1] == s:
            spans[-1] = (spans[-1][0], e)
            return
        chars.append(ch)
        spans.append((s, e))

    if tex is not False:
        _plain_tex(src, emit, tex if isinstance(tex, dict) else {})
        return "".join(chars), spans
    escaped, k = set(), 0
    while k < len(src) - 1:
        if src[k] == "\\" and src[k + 1] in string.punctuation:
            escaped.add(k + 1)
            k += 2
        else:
            k += 1
    line_start = True
    for t in tokens(src):
        if t.kind in GENERATED:
            emit(PLACEHOLDER, t.start, t.start + len(t.text))
        elif t.kind == "link":
            m = re.match(r"!?\[([^\]]*)\]", t.text)
            inner = m.group(1) if m else ""
            off = t.text.index(inner) if inner else 0
            for i, ch in enumerate(inner):
                if ch not in "*_`":
                    emit(ch, t.start + off + i, t.start + off + i + 1)
        elif t.kind == "attr":
            continue
        elif t.kind == "code":
            for i, ch in enumerate(t.text.strip("`")):
                emit(ch, t.start + 1 + i, t.start + 2 + i)
        else:
            for i, ch in enumerate(t.text):
                if t.start + i in escaped:
                    emit(ch, t.start + i, t.start + i + 1)
                    continue
                if ch in "*_\\`" or (line_start and ch in "#>|-+"):
                    continue
                emit(ch, t.start + i, t.start + i + 1)
        line_start = t.kind == "space" and "\n" in t.text
    return "".join(chars), spans


def _plain_tex(src: str, emit, macros: dict[str, str]) -> None:
    """LaTeX source as the reader sees it: commands, braces and comments drop
    out, control symbols become their characters, TeX quotes and dashes their
    typographic forms."""
    skip = -1
    for t in tokens(src, tex=True):
        if t.start < skip:
            continue
        if src[t.start : t.start + 2] in ("``", "''"):
            emit('"', t.start, t.start + 2)
            skip = t.start + 2
            continue
        if t.kind in GENERATED:
            emit(PLACEHOLDER, t.start, t.start + len(t.text))
        elif t.kind in ("comment", "attr", "link"):
            continue
        elif t.kind == "cmd":
            if t.text in macros:
                inner: list[str] = []
                _plain_tex(macros[t.text], lambda ch, s, e: inner.append(ch), {})
                for ch in inner:
                    emit(ch, t.start, t.start + len(t.text))
            elif t.text in latex.SYMBOLS:
                for ch in latex.SYMBOLS[t.text] or "":
                    emit(ch, t.start, t.start + len(t.text))
        elif t.kind == "punct":
            if t.text in "{}":
                continue
            emit({"~": " ", "`": "'"}.get(t.text, t.text), t.start, t.start + 1)
        else:
            for i, ch in enumerate(t.text):
                emit(ch, t.start + i, t.start + i + 1)


def _norm(s: str) -> str:
    s = s.translate(TYPOGRAPHY).replace("\u2026", "...")
    return re.sub(r"\s+", " ", s).strip()


def _before_score(plain: str, i: int, before: str) -> int:
    pre, b = plain[:i].rstrip(), _norm(before)
    n = 0
    while n < min(len(pre), len(b)) and pre[len(pre) - 1 - n] == b[len(b) - 1 - n]:
        n += 1
    return n


def map_selection(src: str, text: str, before: str = "", tex: bool | dict[str, str] = False,
                  *, after: str | None = None) -> tuple[int, int] | None:
    """Offsets within `src` of the rendered selection, or None when it cannot
    be placed exactly (the caller then anchors to the whole block). For LaTeX,
    `tex` is True or the document's macro_text().

    The page sends the selection with generated material (citations,
    cross-references, maths, footnote marks) already replaced by the
    placeholder, so a faithful selection matches the plain source exactly.
    """
    plain, spans = _plain(src, tex)
    sel = _norm(text)
    if not sel:
        return None
    hits = [m.start() for m in re.finditer(f"(?={re.escape(sel)})", plain)]  # overlapping occurrences too
    if after is not None:
        # A direct edit supplies both complete sides. A nearest match can
        # anchor a discussion but must never choose which words to overwrite.
        prefix, suffix = _norm(before), _norm(after)
        hits = [i for i in hits if _norm(plain[:i]) == prefix and _norm(plain[i + len(sel):]) == suffix]
    elif len(hits) > 1 and before:
        ranked = sorted(hits, key=lambda i: _before_score(plain, i, before), reverse=True)
        if _before_score(plain, ranked[0], before) > _before_score(plain, ranked[1], before):
            hits = ranked[:1]
    if len(hits) != 1:
        return None
    i = hits[0]
    return spans[i][0], spans[i + len(sel) - 1][1]


def details(src: str, text: str, hit: tuple[int, int] | None, tex: bool | dict[str, str] = False) -> dict:
    """A discussion can point at a block, but an edit needs exact source boundaries."""
    confidence = "block"
    if hit:
        s, e = hit
        crosses = any((s <= a < e) != (s < b <= e) for a, b, _ in pairs(src, tex is not False))
        plain, _ = _plain(src[s:e], tex)
        confidence = "unbalanced" if crosses or _norm(plain) != _norm(text) else "exact"
    return {"rendered": text, "confidence": confidence,
            "replaceable": confidence == "exact" and PLACEHOLDER not in text}


def wording(src: str, body: dict, tex: bool | dict[str, str]) -> dict:
    text, before = body.get("text", ""), body.get("before", "")
    after = body.get("after")
    hit = map_selection(src, text, before, tex, after=after) if isinstance(after, str) else None
    reason = {
        "multiple": "The selection spans several blocks. Edit the first block in source.",
        "generated": "Maths, citations and generated text need a source edit.",
        "markup": "Links, code and deleted text need a source edit.",
    }.get(body.get("blocked"))
    if not reason:
        if not hit or _norm(body.get("rendered", "")) != _norm(text):
            reason = "The selected words cannot be located exactly in this block."
        elif PLACEHOLDER in text:
            reason = "Maths, citations and generated text need a source edit."
        elif not details(src, text, hit, tex)["replaceable"] or _norm(src[slice(*hit)]) != _norm(text):
            reason = "The selection crosses formatting or an unmatched delimiter."
        elif any(t.kind not in ("word", "space", "punct") and t.start < hit[1] and hit[0] < t.start + len(t.text)
                 for t in tokens(src, tex=tex is not False)):
            reason = "Links, code and generated text need a source edit."
    hint = hit or (0, len(src.rstrip("\n")))
    return {"allowed": not reason, "reason": reason, "range": list(hint), "exact": src[slice(*hint)]}


def _structure(value):
    if isinstance(value, list):
        return [_structure(x) for x in value if not (isinstance(x, dict) and
                x.get("t") in ("Str", "Space", "SoftBreak"))]
    if isinstance(value, dict):
        return {k: _structure(v) for k, v in value.items()}
    return value


def check_wording(src: str, start: int, end: int, proposal: str, tex: bool) -> None:
    """Even plain words can turn a paragraph into a list or a code block."""
    if not isinstance(proposal, str) or not proposal.strip() or _norm(proposal) == _norm(src[start:end]):
        raise ScrivError("Enter different wording for the selected text.")
    if re.search(r"[\x00-\x1f\x7f\u2028\u2029\\{}$*_\x60\[\]<>#|~^@]", proposal) or (tex and re.search("[%&]", proposal)):
        raise ScrivError("Line breaks or markup need a source edit.")
    changed = src[:start] + proposal + src[end:]
    try:
        before, after = (_structure(json.loads(pandoc_blocks(part, tex))) for part in (src, changed))
    except RuntimeError:
        raise ScrivError("The block structure could not be verified. Edit the source instead.") from None
    if not before or before != after:
        raise ScrivError("This wording changes the structure of the block. Edit the source instead.")
