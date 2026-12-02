"""Multi-manuscript Hub state: fast repository discovery, recent project memory,
directory browsing, and one-click tutorial / init helpers for zero-terminal use."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from importlib.resources import files as pkg_files
from pathlib import Path

from . import config, gitutil, record, review, rounds
from .errors import ScrivError
from .state import atomic_write, ensure_ignored, read_json

CONFIG_DIR = Path.home() / ".config" / "scrivmark"
SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache",
    "node_modules", "__pycache__", "renv", "_site", "_freeze", "build", "dist", "target",
}
PROSE_EXTS = (".md", ".qmd", ".markdown", ".tex")
DEFAULT_ROOT_NAMES = ("work", "papers", "git", "Documents")


def config_dir() -> Path:
    return Path(os.environ.get("SCRIVMARK_CONFIG_DIR") or (Path.home() / ".config" / "scrivmark"))


def hub_file() -> Path:
    return config_dir() / "hub.json"


def projects_file() -> Path:
    return config_dir() / "projects.json"


def default_roots() -> list[str]:
    home = Path.home()
    out = []
    for name in DEFAULT_ROOT_NAMES:
        p = home / name
        if p.is_dir():
            out.append(str(p.resolve()))
    return out


def load_store() -> dict:
    data = read_json(projects_file(), {})
    if not isinstance(data, dict):
        data = {}
    recent = [str(Path(p)) for p in data.get("recent", []) if isinstance(p, str)]
    roots = [str(Path(p)) for p in data.get("roots", []) if isinstance(p, str)]
    if not roots:
        roots = default_roots()
    last = data.get("last") if isinstance(data.get("last"), str) else None
    return {"recent": recent, "roots": roots, "last": last}


def save_store(store: dict) -> None:
    p = projects_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, json.dumps(store, indent=2, ensure_ascii=False))


def remember(repo: Path) -> None:
    resolved = str(repo.resolve())
    st = load_store()
    st["recent"] = [resolved] + [p for p in st["recent"] if p != resolved][:29]
    st["last"] = resolved
    save_store(st)


def forget(path_str: str) -> None:
    resolved = str(Path(path_str).expanduser().resolve())
    st = load_store()
    st["recent"] = [p for p in st["recent"] if p != resolved]
    if st.get("last") == resolved:
        st["last"] = None
    save_store(st)


def set_roots(roots: list[str]) -> list[str]:
    clean: list[str] = []
    for raw in roots:
        p = Path(raw).expanduser().resolve()
        if p.is_dir() and str(p) not in clean:
            clean.append(str(p))
    st = load_store()
    st["roots"] = clean
    save_store(st)
    return clean


def _is_git_repo(p: Path) -> bool:
    return (p / ".git").exists()


def _fast_branch(p: Path) -> str | None:
    """Read HEAD directly without spawning git; handles worktrees (.git file)."""
    dotgit = p / ".git"
    if dotgit.is_file():
        try:
            line = dotgit.read_text(errors="replace").strip()
            if line.startswith("gitdir:"):
                raw = line.split(":", 1)[1].strip()
                dotgit = (p / raw).resolve() if not Path(raw).is_absolute() else Path(raw)
        except OSError:
            return None
    head = dotgit / "HEAD"
    if not head.is_file():
        return None
    try:
        ref = head.read_text(errors="replace").strip()
    except OSError:
        return None
    if ref.startswith("ref: refs/heads/"):
        return ref[len("ref: refs/heads/"):]
    return ref[:8] if ref else None


def _has_prose_candidates(p: Path) -> bool:
    """Fast heuristic (depth <= 2) for whether an uninitialized git repo holds a manuscript."""
    if any((p / "settings").glob("*.yaml")) or any((p / "settings").glob("*.yml")):
        return True
    try:
        entries = list(p.iterdir())
    except OSError:
        return False
    for child in entries:
        if child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        if child.is_file() and child.suffix.lower() in PROSE_EXTS and child.name not in config.SKIP:
            return True
    for child in entries:
        if not child.is_dir() or child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        try:
            for sub in child.iterdir():
                if sub.is_file() and sub.suffix.lower() in PROSE_EXTS and sub.name not in config.SKIP:
                    return True
        except OSError:
            continue
    return False


def summarize_repo(p: Path, recent_set: set[str]) -> dict:
    resolved = str(p.resolve())
    cfg_path = p / config.CONFIG
    initialized = cfg_path.is_file()
    title = p.name
    ms_files: list[str] = []
    if initialized:
        try:
            m = tomllib.loads(cfg_path.read_text()).get("manuscript", {})
            if m.get("title"):
                title = str(m["title"])
            if isinstance(m.get("files"), list):
                ms_files = [str(x) for x in m["files"]]
        except (OSError, tomllib.TOMLDecodeError):
            pass
    branch = _fast_branch(p)
    active_round = None
    if branch and branch.startswith(review.BRANCH_PREFIX):
        rid = branch[len(review.BRANCH_PREFIX):]
        rpath = p / record.REVIEWS / f"{rid}.json"
        if rpath.is_file():
            try:
                rnd = json.loads(rpath.read_text()).get("round", {})
                active_round = {
                    "id": rnd.get("id", rid),
                    "status": rnd.get("status", "open"),
                    "author_branch": rnd.get("author_branch"),
                    "reviewer": (rnd.get("reviewer") or {}).get("name"),
                }
            except (OSError, ValueError):
                active_round = {"id": rid, "status": "open"}
    reviews_dir = p / record.REVIEWS
    rounds_count = len(list(reviews_dir.glob("*.json"))) if reviews_dir.is_dir() else 0
    mtime = 0.0
    for probe in (cfg_path, reviews_dir, p / ".git" / "HEAD", p):
        try:
            if probe.exists():
                mtime = max(mtime, probe.stat().st_mtime)
        except OSError:
            pass
    return {
        "path": resolved,
        "name": p.name,
        "title": title,
        "initialized": initialized,
        "files": ms_files,
        "branch": branch,
        "active_round": active_round,
        "rounds_count": rounds_count,
        "recent": resolved in recent_set,
        "has_prose": initialized or _has_prose_candidates(p),
        "mtime": mtime,
    }


def _scan_root(root: Path, depth: int, out: dict[str, Path]) -> None:
    if depth < 0:
        return
    try:
        children = sorted(root.iterdir(), key=lambda x: x.name.lower())
    except OSError:
        return
    for child in children:
        if child.name.startswith(".") or child.name in SKIP_DIRS or child.is_symlink():
            continue
        if not child.is_dir():
            continue
        if _is_git_repo(child):
            out.setdefault(str(child.resolve()), child)
            continue
        if depth > 0:
            _scan_root(child, depth - 1, out)


def list_projects(current_root: Path | None = None) -> dict:
    st = load_store()
    recent_set = set(st["recent"])
    found: dict[str, Path] = {}
    for raw in st["recent"]:
        p = Path(raw).expanduser()
        if p.is_dir() and _is_git_repo(p):
            found[str(p.resolve())] = p
    if current_root is not None and current_root.is_dir() and _is_git_repo(current_root):
        found[str(current_root.resolve())] = current_root
    for raw_root in st["roots"]:
        r = Path(raw_root).expanduser()
        if r.is_dir():
            if _is_git_repo(r):
                found.setdefault(str(r.resolve()), r)
            else:
                _scan_root(r, 1, found)
    summaries = [summarize_repo(p, recent_set) for p in found.values()]
    cur_str = str(current_root.resolve()) if current_root else None
    recent_order = {p: i for i, p in enumerate(st["recent"])}
    summaries.sort(key=lambda x: (
        0 if x["path"] == cur_str else 1,
        0 if x["active_round"] else 1,
        0 if x["initialized"] else 1,
        recent_order.get(x["path"], 999),
        -x["mtime"],
        x["name"].lower(),
    ))
    configured = [s for s in summaries if s["initialized"] or s["recent"] or s["path"] == cur_str]
    candidates = [s for s in summaries if s not in configured and s["has_prose"]]
    return {
        "current": cur_str,
        "configured": configured,
        "candidates": candidates,
        "roots": st["roots"],
        "home": str(Path.home().resolve()),
    }


def resolve_repo(path_str: str) -> Path:
    if not path_str or not path_str.strip():
        raise ScrivError("Enter a repository folder path.")
    p = Path(path_str).expanduser().resolve()
    if not p.is_dir():
        raise ScrivError(f"Folder does not exist: {p}")
    return gitutil.root(p)


def browse(dir_str: str | None = None) -> dict:
    """Browse directories under $HOME to pick a manuscript repository without typing paths."""
    home = Path.home().resolve()
    target = Path(dir_str).expanduser().resolve() if dir_str else home
    if target != home and home not in target.parents:
        raise ScrivError(f"Folder browser is restricted to your home directory ({home}).")
    if not target.is_dir():
        raise ScrivError(f"Not a directory: {target}")
    dirs = []
    try:
        entries = sorted(target.iterdir(), key=lambda x: x.name.lower())
    except OSError as e:
        raise ScrivError(f"Cannot read {target}: {e}") from e
    for child in entries:
        if child.name.startswith(".") or child.name in SKIP_DIRS:
            continue
        if not child.is_dir():
            continue
        is_git = _is_git_repo(child)
        dirs.append({
            "name": child.name,
            "path": str(child.resolve()),
            "is_git": is_git,
            "initialized": is_git and (child / config.CONFIG).is_file(),
        })
    dirs.sort(key=lambda d: (0 if d["initialized"] else 1 if d["is_git"] else 2, d["name"].lower()))
    parent = str(target.parent) if target != home else None
    is_git = _is_git_repo(target)
    return {
        "path": str(target),
        "parent": parent,
        "home": str(home),
        "is_git": is_git,
        "initialized": is_git and (target / config.CONFIG).is_file(),
        "dirs": dirs[:200],
    }


def detect_project(path_str: str) -> dict:
    repo = resolve_repo(path_str)
    info = rounds.init(repo, write=False)
    all_prose = sorted(
        str(p.relative_to(repo))
        for p in repo.rglob("*")
        if p.is_file()
        and p.suffix.lower() in PROSE_EXTS
        and p.name not in config.SKIP
        and not config._skip(p.relative_to(repo))
    )
    return {**info, "path": str(repo), "name": repo.name, "candidates": all_prose[:100]}


def init_project(path_str: str, files: list[str] | None = None) -> dict:
    repo = resolve_repo(path_str)
    info = rounds.init(repo, files=files or None, write=True)
    remember(repo)
    return {**info, "path": str(repo), "name": repo.name}


def create_tutorial(target: Path) -> Path:
    """Create the wombat tutorial manuscript in `target` as a fresh git repo."""
    target = target.expanduser().resolve()
    if target.exists() and any(target.iterdir()):
        raise ScrivError(f"{target} already exists and is not empty.")
    src = pkg_files("scrivmark") / "tutorial"
    shutil.copytree(str(src), target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    g = lambda *a: subprocess.run(["git", *a], cwd=target, check=True, capture_output=True)  # noqa: E731
    ensure_ignored(target)
    g("init", "-q", "-b", "main")
    g("add", "-A")
    g("-c", "user.name=Sam Student", "-c", "user.email=sam@example.org", "-c", "commit.gpgsign=false",
      "commit", "-q", "--author", "Sam Student <sam@example.org>", "-m", "Draft of the wombat burrow note")
    return target


def open_tutorial() -> Path:
    """Return (creating if needed) the persistent practice tutorial repo for the Hub."""
    base = Path(os.environ.get("SCRIVMARK_DATA_DIR") or (Path.home() / ".local" / "share" / "scrivmark"))
    target = base / "tutorial"
    if not (target / ".git").exists():
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        create_tutorial(target)
    remember(target)
    return target
