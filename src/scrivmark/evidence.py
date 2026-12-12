"""Read small, explicitly chosen pieces of evidence from a single manuscript version.

Discovery uses the very same source blocks and bibliography spans as the
renderer. Only a selected figure opens an image. An address supplied by a
client can select an indexed block, never an arbitrary file.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import blocks, config, exchange, figures, latex, render, selection, snapshots
from .errors import ScrivError

MAX_EXCERPT = 6000
MAX_IMAGE = 8 * 1024 * 1024
MAX_PAPER = 16 * 1024 * 1024
MAX_CHOICES = 80
MD_LABEL = re.compile(r"\{#([\w.:-]+)(?:\s[^{}]*)?\}")
TEX_LABEL = re.compile(r"\\label\s*\{([^{}]+)\}")
MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*(<[^>]+>|[^\s()]+)(?:\s+[\"'][^)]*[\"'])?\s*\)")
TEX_IMAGE = re.compile(r"\\includegraphics\*?(?:\s*\[[^\]]*])?\s*\{([^{}]+)\}")
PLAIN_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,14})")
SEPARATOR = re.compile(r":?-+:?")


def _read(root: Path, ref: str | None, rel: str, limit: int) -> tuple[bytes, str]:
    if not rel or rel == "." or Path(rel).is_absolute() or set(Path(rel).parts) & {"..", *config.RESERVED}:
        raise ScrivError("Choose a regular repository file.")
    if ref:
        entry = exchange._raw(root, "--literal-pathspecs", "ls-tree", "-lz", ref, "--", rel)
        if not entry:
            raise FileNotFoundError(rel)
        mode, kind, blob, size = entry.split(b"\t", 1)[0].split()
        if kind != b"blob" or not mode.startswith(b"100"):
            raise ScrivError(f"{rel} is not a regular file in this version.")
        if int(size) > limit:
            raise ScrivError(f"{rel} exceeds the {limit:,} byte evidence limit.")
        return exchange._raw(root, "cat-file", "blob", blob.decode()), blob.decode()
    p = root / rel
    if p.resolve() != p or not p.is_file():
        raise FileNotFoundError(rel)
    with p.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ScrivError(f"{rel} exceeds the {limit:,} byte evidence limit.")
    return data, hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def plain_table(text: str) -> dict | None:
    """Arithmetic is opt-in, within one unambiguous column of bare integers."""
    lines = [s.strip() for s in text.splitlines() if s.strip() and not s.lstrip().startswith(": ")]
    if len(lines) < 3 or len(lines) > 202 or any("\\|" in s or "|" not in s for s in lines):
        return None
    headers, separators, *rows = [[c.strip() for c in s.removeprefix("|").removesuffix("|").split("|")]
                                  for s in lines]
    if not (1 < len(headers) <= 24) or any(len(r) != len(headers) for r in [separators, *rows]):
        return None
    if not all(SEPARATOR.fullmatch(c) for c in separators):
        return None
    keys = [" ".join(h.lower().split()) for h in headers]
    units = [i for i, k in enumerate(keys) if re.search(r"\bunits?\b", k)]
    warnings = []
    if not all(keys) or len(set(keys)) != len(keys) or any(re.search(r"[<>*_^\[\\`]|(?:\bor\b|\bmixed\b)", k)
                                                           for k in keys):
        warnings.append("The headers are ambiguous.")
    if units and (len(units) != 1 or len({r[units[0]] for r in rows}) != 1 or
                  not re.fullmatch(r"[\w°µ]+", rows[0][units[0]])):
        warnings.append("The units differ or are unclear.")
    columns = []
    if not warnings:
        for i, key in enumerate(keys):
            if (i in units or re.search(r"[/%,;]|(?:\b(?:id|year|date|code|rank|index|ratio|percent)\b)", key)
                    or not all(PLAIN_INTEGER.fullmatch(r[i]) for r in rows)):
                continue
            columns.append(i)
    if not columns:
        warnings.append("Only complete columns of plain integers with a common header can be summed.")
    return {"headers": headers, "rows": rows, "columns": columns, "warning": " ".join(warnings)}


@dataclass
class Entry:
    kind: str
    file: str
    line: int
    end: int
    text: str
    identifier: str = ""
    caption: str = ""
    image: str = ""
    section: str = ""

    @property
    def address(self):
        return {"kind": self.kind, "file": self.file, "line": self.line, "end": self.end,
                "identifier": self.identifier}

    def option(self):
        human = self.caption or self.identifier or self.text
        label = " ".join(human.split())[:125]
        return dict(self.address, label=label, section=self.section[:100])


def _classify(rel: str, text: str, segment: str) -> tuple[str, str, str, str]:
    tex = latex.is_tex(rel)
    images = list((TEX_IMAGE if tex else MD_IMAGE).finditer(text))
    if segment == "table" or re.search(r"\\begin\s*\{(?:table|tabular|longtable)\*?\}", text):
        kind = "table"
    elif images or re.search(r"\\begin\s*\{figure\*?\}", text):
        kind = "figure"
    elif re.search(r"^\s*(?:\$\$|\\\[|\\begin\s*\{(?:equation|align|gather)\*?\})", text):
        kind = "equation"
    else:
        kind = "passage"
    ids = (TEX_LABEL if tex else MD_LABEL).findall(text)
    identifier = ids[0] if len(ids) == 1 else ""
    prefix = {"table": "tbl-", "figure": "fig-", "equation": "eq-", "passage": "sec-"}[kind]
    if tex and identifier and not identifier.startswith(prefix):
        identifier = prefix + identifier
    cap = re.search(r"\\caption(?:\s*\[[^\]]*])?\s*\{([^{}]+)\}" if tex else r"^:\s+(.+)", text, re.M)
    caption = MD_LABEL.sub("", cap[1]).strip() if cap else ""
    image = ""
    if len(images) == 1:
        if not tex and not caption:
            caption = images[0][1]
        url = images[0][1 if tex else 2].strip("<>")
        if not url.startswith(("/", "\\")) and not re.match(r"^[A-Za-z][\w+.-]*:", url):
            image = os.path.normpath(str(Path(rel).parent / unquote(urlsplit(url).path)))
    return kind, identifier, caption, image


class Library:
    """One immutable tree or the bounded working sources captured for this read."""

    def __init__(self, root: Path, ref: str | None = None):
        self.root = root.resolve()
        if ref is not None and (not isinstance(ref, str) or not exchange.OID.fullmatch(ref)):
            raise ScrivError("Use a saved version of this manuscript.")
        self.ref = ref
        self.texts, self.blobs = {}, {}
        self.issues = []
        self.entries: list[Entry] = []
        self.total = 0
        manifest = self._source(config.CONFIG)
        if manifest is None:
            raise ScrivError("No readable scrivmark.toml at this version. No live files were substituted.")
        ms = config.load_text(self.root, manifest, snapshot=ref is not None)
        for rel in ms.files:
            text = self._source(rel)
            if text is not None:
                self._index(rel, text)
        self.ms = render.dependencies(ms, self.texts.get(ms.files[0]), snapshot=ref is not None)
        for rel in self.ms.bibliography:
            text = self._source(rel)
            if text is not None:
                self._references(rel, text)

    def _source(self, rel):
        if rel in self.texts:
            return self.texts[rel]
        try:
            data, blob = _read(self.root, self.ref, rel, min(exchange.MAX_TEXT, MAX_PAPER - self.total))
            self.total += len(data)
            if b"\0" in data:
                raise ScrivError(f"Binary source unavailable · {rel}")
            text = data.decode().replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, ValueError, ScrivError) as e:
            self.issues.append(str(e) if isinstance(e, ScrivError) else f"Missing or unreadable source · {rel}")
            return None
        self.texts[rel], self.blobs[rel] = text, blob
        return text

    def _index(self, rel, text):
        ends = [m.start() for m in re.finditer("\n", text)]
        section = ""
        try:
            parts = blocks.guarded_segments(text, latex.is_tex(rel))
        except (RuntimeError, ValueError, ScrivError):
            self.issues.append(f"Block placement could not be checked in {rel}. Use source changes.")
            return
        for part in parts:
            if part.kind in blocks.HIDDEN or part.kind in ("comment", "fence"):
                continue
            body = text[part.b0:part.b1]
            if part.kind == "heading":
                section = MD_LABEL.sub("", body.lstrip("# ")).strip()
            first = bisect_left(ends, part.b0) + 1
            last = bisect_left(ends, part.b1) + 1
            kind, name, caption, image = _classify(rel, body, part.kind)
            self.entries.append(Entry(kind, rel, first, last, body, name, caption, image, section))

    def _references(self, rel, text):
        lines = text.splitlines()
        entries = render._bib_spans(rel, lines)
        # A compact JSON array can have many references on one source line.
        values = None
        if rel.endswith(".json"):
            try:
                values = json.loads(text)
            except ValueError:
                pass
            if not isinstance(values, list) or len(values) != len(entries):
                self.issues.append(f"Cannot separate individual references in {rel}.")
                return
        for i, (first, last, key) in enumerate(entries):
            if not key:
                continue
            while last > first and not lines[last].strip():
                last -= 1
            body = (json.dumps(values[i], ensure_ascii=False, indent=2) if values is not None
                    else "\n".join(lines[first:last + 1]))
            self.entries.append(Entry("reference", rel, first + 1, last + 1, body, key))

    def choices(self, query: str = "") -> dict:
        if not isinstance(query, str):
            raise ScrivError("Search evidence with a word or label.")
        term = " ".join(query.casefold().split())[:200]
        def selected(item):
            if term:
                return term in " ".join((item.identifier + " " + item.section + " " + item.text).casefold().split())
            return item.kind != "passage"
        matches = [e for e in self.entries if selected(e)]
        return {"revision": self.ref, "options": [e.option() for e in matches[:MAX_CHOICES]],
                "total": len(matches), "issues": self.issues}

    def find(self, addr: dict) -> list[Entry]:
        if not isinstance(addr, dict):
            raise ScrivError("Choose an evidence item.")
        if not (addr.get("identifier") or addr.get("file") and addr.get("line") or addr.get("asset")):
            raise ScrivError("Choose a label, a source location or a linked figure.")
        entries = self.entries
        for key in ("kind", "file", "identifier"):
            if addr.get(key):
                entries = [e for e in entries if getattr(e, key) == addr[key]]
        if addr.get("asset"):
            entries = [e for e in entries if e.image and e.image == addr["asset"]]
        line = addr.get("line")
        if line is not None:
            if type(line) is not int or type(addr.get("end", line)) is not int:
                raise ScrivError("Invalid source line.")
            entries = [e for e in entries if e.line <= line and addr.get("end", line) <= e.end]
        return entries

    def _image(self, item: Entry, include_image: bool) -> dict:
        """Only a path declared by this block in this version may be opened."""
        if not item.image:
            return {"warning": "No unique local image in this block. Inspect the source."}
        candidates = [item.image]
        if latex.is_tex(item.file):
            for rel in self.ms.files:
                if not latex.is_tex(rel) or rel not in self.texts:
                    continue
                parent = Path(rel).parent
                prefix = "\n".join(latex.code_part(x) for x in latex.preamble(self.texts[rel]).splitlines())
                for m in re.finditer(r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)\s*\}", prefix):
                    for d in re.findall(r"\{([^{}]*)\}", m[1]):
                        if parent in Path(item.image).parents:
                            candidates.append(os.path.normpath(parent / d / Path(item.image).relative_to(parent)))
        matches = {}
        for name in dict.fromkeys(candidates):
            for ext in (("",) if Path(name).suffix else figures.CANDIDATES):
                rel = name + ext
                if Path(rel).suffix.lower() not in snapshots.IMAGE_TYPES:
                    continue
                try:
                    raw, blob = _read(self.root, self.ref, rel, MAX_IMAGE)
                except FileNotFoundError:
                    continue
                except (OSError, ScrivError, ValueError):
                    return {"warning": "Image unreadable, outside the manuscript or above the preview limit."}
                matches[rel] = (raw, blob)
                break
            if name == item.image and matches:
                break
        if len(matches) != 1:
            return {"warning": "Ambiguous image path." if matches else "Figure missing in this version."}
        rel, (raw, blob) = next(iter(matches.items()))
        result = {"asset": rel, "asset_blob": blob}
        if include_image:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    name = "figure" + Path(rel).suffix
                    (Path(tmp) / name).write_bytes(raw)
                    image = figures.png(Path(tmp), name)
                    if image and image.stat().st_size <= MAX_IMAGE:
                        result["image"] = snapshots._uri(image)
                    else:
                        result["warning"] = "No image preview available here."
            except (OSError, ValueError, subprocess.TimeoutExpired):
                result["warning"] = "The figure could not be converted for display."
        return result

    def detail(self, addr: dict, *, include_image: bool = True, selected: dict | None = None) -> dict:
        entries = self.find(addr)
        if len(entries) != 1:
            return {"state": "missing" if not entries else "ambiguous", "revision": self.ref,
                    "options": [e.option() for e in entries[:MAX_CHOICES]], "issues": self.issues}
        e = entries[0]
        result = dict(e.option(), revision=self.ref, state="located", caption=e.caption[:500],
                      blob=self.blobs[e.file], issues=self.issues)
        text = e.text
        if selected and (not isinstance(selected, dict) or any(not isinstance(selected.get(k, ""), str)
                                                               for k in ("text", "before", "after"))):
            raise ScrivError("Select the passage again.")
        if selected and e.kind == "passage":
            tex = latex.macro_text(self.texts[e.file]) if latex.is_tex(e.file) else False
            hit = selection.map_selection(text, selected.get("text", ""), selected.get("before", ""), tex,
                                          after=selected.get("after", "")) if not selected.get("blocked") else None
            if not hit:
                result["warning"] = "The precise selection is uncertain. Showing this source block for discussion."
            else:
                result["span"] = list(hit)
                text = text[slice(*hit)]
        elif addr.get("span") is not None:
            span = addr["span"]
            if not (e.kind == "passage" and isinstance(span, list) and len(span) == 2
                    and all(type(x) is int for x in span) and 0 <= span[0] < span[1] <= len(text)):
                raise ScrivError("That passage moved. Select it again.")
            result["span"] = span
            text = text[slice(*span)]
        if e.kind == "figure":
            result.update(self._image(e, include_image))
        if e.kind == "table" and len(text) <= MAX_EXCERPT:
            result["table"] = plain_table(text)
            if not result["table"]:
                result["warning"] = "Complex table. Inspect the source. No arithmetic is available."
        if e.kind == "reference":
            result["notice"] = "Entry located · source not inspected"
        if len(text) > MAX_EXCERPT:
            result["warning"] = "Long source block. Only the beginning is shown."
            result["truncated"] = True
        result["text"] = text[:MAX_EXCERPT]
        result["object"] = hashlib.sha256(json.dumps([e.kind, text, result.get("asset"), result.get("asset_blob")],
                                                      ensure_ascii=False).encode()).hexdigest()
        return result

    def request(self, body: dict) -> dict:
        if "item" in body:
            return self.detail(body["item"], selected=body.get("selected"))
        return self.choices(body.get("query", ""))
