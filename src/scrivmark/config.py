import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ScrivError

CONFIG = "scrivmark.toml"
IDENTITY = Path.home() / ".config" / "scrivmark" / "config.toml"
PROSE = (".md", ".qmd", ".markdown")
SKIP = {"README.md", "LICENSE.md", "CHANGELOG.md", "CONTRIBUTING.md", "TUTORIAL.md"}


@dataclass
class Manuscript:
    root: Path
    files: list[str]
    bibliography: list[str] = field(default_factory=list)
    csl: str | None = None
    title: str | None = None
    viewer_port: int | None = None

    def is_prose(self, path: str) -> bool:
        return path in self.files

    @property
    def sources(self) -> list[str]:
        """Files a reader can comment on or edit from the viewer."""
        return self.files + [b for b in self.bibliography if b not in self.files]


RESERVED = (".git", ".scrivmark", "reviews")


def inside(root: Path, rel, what: str = "Manuscript file", *, snapshot: bool = False) -> str:
    """`rel` as a path inside the repository, or an error. Sources are edited
    on the review branch and recorded from git, so a file outside it (by path
    or through a symlink) would be changed with no record of the change."""
    if not isinstance(rel, str) or not rel.strip() or "\0" in rel:
        raise ScrivError(f"{what} {rel!r} in {CONFIG} is not a file path.")
    p = Path(rel)
    if not p.parts or p.is_absolute() or ".." in p.parts:
        raise ScrivError(f"{what} {rel!r} must be a path inside the repository, so its edits are recorded.")
    if p.parts[0] in RESERVED or p == Path(CONFIG):
        raise ScrivError(f"{what} {rel!r} is one of scrivmark's own files.")
    if snapshot:
        # The version reader checks entries against Git. Resolving a path
        # here would let a later checkout change what a past reader saw.
        return p.as_posix()
    base = root.resolve()
    full = (root / p).resolve()
    if base not in full.parents:
        raise ScrivError(f"{what} {rel!r} leads outside the repository (through a symlink), so its edits "
                         "would not be recorded. Use the file itself.")
    if full.relative_to(base).parts[0] in RESERVED or full == base / CONFIG:
        raise ScrivError(f"{what} {rel!r} is one of scrivmark's own files.")
    return p.as_posix()


def load(root: Path) -> Manuscript:
    path = root / CONFIG
    if not path.exists():
        raise ScrivError(f"No {CONFIG} in {root}. Run `scrivmark init` first.")
    try:
        return load_text(root, path.read_text())
    except UnicodeDecodeError as e:
        raise ScrivError(f"{CONFIG} must be UTF-8 text.") from e


def load_text(root: Path, text: str, *, snapshot: bool = False) -> Manuscript:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ScrivError(f"{CONFIG} is not valid TOML: {e}") from e
    m = data.get("manuscript", {})
    if not isinstance(m, dict) or not isinstance(data.get("viewer", {}), dict):
        raise ScrivError(f"{CONFIG} needs [manuscript] and optional [viewer] tables.")
    if "title" in m and not isinstance(m["title"], str):
        raise ScrivError(f"{CONFIG} needs a text title.")
    files = m.get("files") or []
    if not files:
        raise ScrivError(f"{CONFIG} lists no manuscript files")
    bib = m.get("bibliography") or []
    bib = [bib] if isinstance(bib, str) else bib
    if not isinstance(files, list) or not isinstance(bib, list):
        raise ScrivError(f"{CONFIG}: files and bibliography must be lists of paths.")
    files = [inside(root, f, snapshot=snapshot) for f in files]
    bib = [inside(root, b, "Bibliography", snapshot=snapshot) for b in bib]
    csl = inside(root, m["csl"], "CSL style", snapshot=snapshot) if m.get("csl") else None
    port = data.get("viewer", {}).get("port")
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ScrivError(f"{CONFIG} needs a viewer port between 1 and 65535.")
    return Manuscript(root, files, bib, csl, m.get("title"), port)


def _makedoc(root: Path) -> dict | None:
    """makedoc's settings/build.yaml names the default profile's sources,
    bibliography and CSL, relative to the settings file."""
    import yaml

    for cfg in sorted([*root.glob("settings/*.yaml"), *root.glob("settings/*.yml")]):
        try:
            data = yaml.safe_load(cfg.read_text())
        except yaml.YAMLError:
            continue
        profiles = data.get("profiles") if isinstance(data, dict) else None
        if not isinstance(profiles, dict):
            continue
        prof = profiles.get(data.get("default_profile")) or next(iter(profiles.values()), None)
        if not isinstance(prof, dict) or not prof.get("manuscript_sources"):
            continue
        rel = lambda p: os.path.relpath((cfg.parent / p).resolve(), root.resolve())  # noqa: E731
        bib = prof.get("bibliography")
        return {"files": [rel(p) for p in prof["manuscript_sources"]],
                "bibliography": [rel(b) for b in (bib if isinstance(bib, list) else [bib] if bib else [])],
                "csl": rel(prof["csl"]) if prof.get("csl") else None,
                "source": f"{cfg.relative_to(root)} (makedoc)"}
    return None


def _skip(rel: Path) -> bool:
    return any(part.startswith((".", "_")) or part in ("reviews", "node_modules") for part in rel.parts)


def detect(root: Path) -> dict:
    found = _makedoc(root)
    if found:
        return found
    from . import latex

    tex = latex.detect(root, _skip)
    if tex:
        csl = sorted(str(p.relative_to(root)) for p in root.rglob("*.csl") if ".git" not in p.parts)
        return {**tex, "csl": csl[0] if csl else None, "source": "LaTeX documents"}
    files = sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.suffix in PROSE
        and p.name not in SKIP
        and not _skip(p.relative_to(root))
    )
    bibs = sorted(str(p.relative_to(root)) for p in root.rglob("*.bib") if ".git" not in p.parts)
    csl = sorted(str(p.relative_to(root)) for p in root.rglob("*.csl") if ".git" not in p.parts)
    return {"files": files, "bibliography": bibs, "csl": csl[0] if csl else None, "source": None}


def from_rounds(root: Path) -> dict | None:
    """The scrivmark.toml that the newest review branch (here or on origin)
    adds, when the current branch has none: `init` reuses it, so rounds that
    each carry the config merge cleanly."""
    from . import gitutil

    refs = gitutil.git(root, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)",
                       "refs/heads/review/", "refs/remotes/origin/review/").split()
    for ref in refs:
        text = gitutil.show(root, ref, CONFIG)
        if text is None:
            continue
        try:
            m = tomllib.loads(text).get("manuscript", {})
        except tomllib.TOMLDecodeError:
            continue
        bib = m.get("bibliography") or []
        return {"files": m.get("files") or [], "bibliography": [bib] if isinstance(bib, str) else bib,
                "csl": m.get("csl"), "source": f"{CONFIG} on {ref}", "text": text}
    return None


REFS_HEADING = re.compile(r"^(#{1,6})\s+(references|bibliography|literature cited|works cited|reference list)\s*(\{[^}]*\})?\s*$",
                          re.IGNORECASE | re.MULTILINE)
LIST_ITEM = re.compile(r"^(?=(?:[-*+]|\d+[.)])\s)", re.MULTILINE)
DOI = re.compile(r"\b10\.\d{4,9}/\S+")


def inline_references(root: Path, files: list[str]) -> dict:
    """References written out in the manuscript rather than in a .bib file:
    the paragraphs under a References heading (Markdown) or the \\bibitem
    entries (LaTeX), and how many carry a DOI."""
    entries: list[str] = []
    where = []
    for rel in files:
        p = root / rel
        if not p.exists():
            continue
        text = p.read_text(errors="replace")
        if rel.endswith(".tex"):
            items = re.split(r"\\bibitem\b", text)[1:]
        else:
            heads = list(REFS_HEADING.finditer(text))
            if not heads:
                continue
            h = heads[-1]
            end = re.compile(rf"^#{{1,{len(h.group(1))}}}\s", re.MULTILINE).search(text, h.end())
            body = text[h.end():end.start() if end else len(text)]
            items = [x for block in re.split(r"\n\s*\n", body) for x in LIST_ITEM.split(block)
                     if x.strip() and not x.strip().startswith(":::")]
        if items:
            entries += items
            where.append(rel)
    return {"count": len(entries), "doi": sum(1 for e in entries if DOI.search(e)), "files": where}


def _toml(s: str) -> str:
    """A TOML basic string. JSON's string escapes are valid TOML."""
    return json.dumps(s, ensure_ascii=False)


def manifest_text(files: list[str], bibliography: list[str], csl: str | None) -> str:
    lines = ["[manuscript]", "# Source files in reading order."]
    lines.append("files = [" + ", ".join(_toml(f) for f in files) + "]")
    lines.append("bibliography = [" + ", ".join(_toml(b) for b in bibliography) + "]")
    if csl:
        lines.append(f"csl = {_toml(csl)}")
    return "\n".join(lines) + "\n"


def write(root: Path, files: list[str], bibliography: list[str], csl: str | None) -> Path:
    path = root / CONFIG
    path.write_text(manifest_text(files, bibliography, csl))
    return path


@dataclass
class Identity:
    name: str
    initials: str
    statement: str | None = None


def initials_of(name: str) -> str:
    parts = [p for p in re.split(r"[\s.]+", name) if p and p.lower() not in ("and", "&")]
    return "".join(p[0] for p in parts).upper() or "ME"


AS_FILE = Path(".scrivmark") / "_" / "as.json"


def acting_as(root: Path, name: str | None) -> None:
    """Remember (or, with None, forget) who you are in this clone, as set by
    `scrivmark open --as`; the viewer and later commands here use it."""
    p = root / AS_FILE
    if name is None:
        p.unlink(missing_ok=True)
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"name": name}))


def identity(root: Path | None = None) -> Identity:
    if name := os.environ.get("SCRIVMARK_AS"):
        return Identity(name, initials_of(name))
    if root is not None and (root / AS_FILE).exists():
        try:
            name = json.loads((root / AS_FILE).read_text()).get("name")
        except (OSError, ValueError):
            name = None
        if name:
            return Identity(name, initials_of(name))
    if IDENTITY.exists():
        try:
            data = tomllib.loads(IDENTITY.read_text()).get("identity", {})
        except tomllib.TOMLDecodeError as e:
            raise ScrivError(f"{IDENTITY} is not valid TOML ({e}); fix it or rerun `scrivmark whoami`.") from e
        if data.get("name"):
            return Identity(data["name"], data.get("initials") or initials_of(data["name"]), data.get("statement"))
    proc = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True)
    name = proc.stdout.strip()
    if not name:
        raise ScrivError(
            "Who are you? Set `git config --global user.name`, or run "
            "`scrivmark whoami --name 'Your Name' --initials YN`."
        )
    return Identity(name, initials_of(name))


def set_identity(name: str, initials: str, statement: str | None = None) -> Path:
    IDENTITY.parent.mkdir(parents=True, exist_ok=True)
    lines = ["[identity]", f"name = {_toml(name)}", f"initials = {_toml(initials)}"]
    if statement:
        lines.append(f"statement = {_toml(statement)}")
    IDENTITY.write_text("\n".join(lines) + "\n")
    return IDENTITY


def default_statement(me: Identity) -> str:
    return me.statement or f"Reviewed by {me.name}."
