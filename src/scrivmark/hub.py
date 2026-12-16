"""Multi-manuscript Hub state: fast repository discovery, recent project memory,
directory browsing, and one-click tutorial / init helpers for zero-terminal use."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import tomllib
from importlib.resources import files as pkg_files
from pathlib import Path

from . import config, gitutil, record, review, rounds
from .errors import ScrivError
from .state import LOCAL, atomic_write, ensure_ignored, read_json, revision, transaction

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


_store_lock = threading.Lock()


def remember(repo: Path) -> None:
    resolved = str(repo.resolve())
    with _store_lock:
        st = load_store()
        st["recent"] = [resolved] + [p for p in st["recent"] if p != resolved][:29]
        st["last"] = resolved
        save_store(st)


def forget(path_str: str) -> None:
    resolved = str(Path(path_str).expanduser().resolve())
    with _store_lock:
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
    with _store_lock:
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


def _attention(p: Path, rec: dict, checked_out: bool) -> dict:
    rnd = rec["round"]
    rv = review.Review(p, rec, config.load(p))
    role = review.acting(rec)
    me = review.me(p)
    waiting = review.other_side(rec, me)
    turn = (rnd.get(role) or {}).get("name") if role else None
    news = review.news(rv)
    threads = [t["id"] for t in rec["threads"] if t["status"] == "open"]
    conflict = checked_out and bool(gitutil.git(p, "ls-files", "--unmerged", "-z"))
    if checked_out and rv.status == "open" and not conflict:
        changes = review.live_changes(rv)
        pending = [c["key"] for c in changes if c["state"] == "pending"]
        conflict = any(c.get("conflict") for c in changes)
    elif rv.status == "returned":
        changes = review.changes(rv) if checked_out and not conflict else []
        pending = ([c["id"] for c in changes if c["state"] == "pending"] if changes else
                   [c["id"] for c in rec["changes"] if not c["decision"]])
        conflict = conflict or any(c.get("conflict") for c in changes)
    else:
        pending = []
    new = [c["change"] for c in news["contested"]] + [m["thread"] for m in news["messages"]]
    new += [c["change"] for c in news["decisions"]]
    drafts = read_json(p / ".scrivmark" / rv.id / "drafts.json", []) if rv.status == "open" and checked_out else []
    actions = [d["id"] for d in drafts] + pending + threads
    targets = [] if waiting else list(dict.fromkeys(actions + new))
    remote = gitutil.has_remote(p)
    receipt = read_json(p / ".scrivmark" / rv.id / "transition.json", {})
    interrupted = receipt.get("step") if checked_out and isinstance(receipt, dict) else None
    if interrupted not in ("close", "return", "respond"):
        interrupted = None
    intent = checked_out and (p / ".scrivmark" / "_" / "intent.json").exists()
    open_reply = rv.status == "responded" and checked_out
    jump = None
    if not checked_out:
        action = "Open round"
    elif intent:
        action, jump = "Check pending save", "recover"
    elif interrupted:
        action, jump = "Check interrupted " + interrupted, "retry-" + interrupted
    elif conflict:
        action, jump = "Review conflict", "conflict"
    elif waiting:
        action, jump = "Check for updates" if remote else "View round", "round"
    elif drafts:
        action, jump = "Review drafts", "drafts"
    elif pending:
        action = "Review edits" if rv.status == "open" else "Decide changes"
    elif threads:
        action = "Review threads"
    elif rv.status == "responded":
        action, jump = "Review response", "exchange"
    elif rv.status == "returned":
        action, jump = "Review handover", "exchange"
    else:
        action, jump = "Return review", "return"
    return {
        "id": rv.id, "status": rv.status, "role": role, "holder": turn or role,
        "mine": bool(interrupted or (role and me and not waiting and (not turn or me == turn))),
        "checked_out": checked_out,
        "author_branch": rnd.get("author_branch"), "reviewer": rnd["reviewer"]["name"],
        "pending": len(pending) if checked_out or rv.status != "open" else None,
        "threads": len(threads), "drafts": len(drafts),
        "replies": sum(not m["new_thread"] for m in news["messages"]),
        "comments": sum(m["new_thread"] for m in news["messages"]),
        "decisions": len(news["decisions"]), "contested": len(news["contested"]),
        "resolved": len(news["resolved"]), "targets": targets,
        "action": action, "jump": jump, "response": open_reply, "interrupted": interrupted,
        "conflict": conflict, "turn": len(review.handovers(rec)),
        "freshness": "Local copy · remote not checked" if remote else "Local only",
    }


def _inbox(p: Path, branch: str | None) -> list[dict]:
    refs = gitutil.git(p, "for-each-ref", "--sort=-committerdate", "--format=%(refname)",
                       "refs/heads/review/", "refs/remotes/origin/review/").splitlines()
    found = {}
    for ref in sorted(refs, key=lambda r: (r != f"refs/heads/{branch}", r.startswith("refs/remotes/"))):
        rid = ref.split("/review/", 1)[1]
        if rid in found:
            continue
        checked_out = branch == review.BRANCH_PREFIX + rid
        if checked_out:
            rec = record.load(p, rid)
        else:
            if (p / record.REVIEWS / f"{rid}.json").is_file():
                if read_json(p / record.REVIEWS / f"{rid}.json", {}).get("round", {}).get("status") == "closed":
                    continue
            text = gitutil.show(p, ref, f"{record.REVIEWS}/{rid}.json")
            if not text:
                continue
            rec = record.validate(json.loads(text))
        if rec["round"]["status"] != "closed" and rec["round"]["id"] == rid:
            found[rid] = _attention(p, rec, checked_out)
    # A failed target push can leave the checkout on the author's branch.
    # A receipt is a reason to inspect, not proof that a retry is safe.
    for path in (p / ".scrivmark").glob("*/transition.json"):
        rid = path.parent.name
        if rid in found or not (p / record.REVIEWS / f"{rid}.json").is_file():
            continue
        if read_json(path, {}).get("step") != "close":
            continue
        rec = record.load(p, rid)
        if rec["round"]["status"] == "closed":
            found[rid] = _attention(p, rec, branch in (rec["round"]["author_branch"], review.BRANCH_PREFIX + rid))
    return list(found.values())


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
        except (OSError, ValueError, AttributeError):
            pass
    branch = _fast_branch(p)
    inbox, problem = [], None
    if initialized:
        try:
            inbox = _inbox(p, branch)
        except (ScrivError, OSError, ValueError, KeyError, TypeError) as e:
            problem = str(e)
    active_round = next((r for r in inbox if r["checked_out"]), None)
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
        "active_round": active_round, "inbox": inbox, "problem": problem,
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


def inbox() -> list[dict]:
    """The same local readings as the Hub, without discovery metadata or settings."""
    return [dict(task, project=p["name"], path=p["path"])
            for p in list_projects()["configured"] for task in p.get("inbox", [])]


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
    cfg = repo / config.CONFIG
    if cfg.exists():
        try:
            text = cfg.read_bytes()
            config.load_text(repo, text.decode())
        except UnicodeDecodeError as e:
            raise ScrivError(f"{cfg} must be UTF-8. Repair its encoding in your editor.") from e
        except ScrivError as e:
            from .state import revision_of

            return {"manifest": text.decode(), "manifest_rev": revision_of({config.CONFIG: text}),
                    "error": str(e), "path": str(repo)}
        raise ScrivError(f"{config.CONFIG} already exists. Reload the manuscript.")
    found = config.from_rounds(repo) or config.detect(repo)
    candidates, bibs = [], []
    for path in repo.rglob("*"):
        if config._skip(path.relative_to(repo)) or path.name in config.SKIP or not path.is_file():
            continue
        rel = path.relative_to(repo).as_posix()
        if path.suffix.lower() in PROSE_EXTS:
            candidates.append(rel)
        # Offer conventional CSL filenames without selecting arbitrary YAML or JSON as a bibliography.
        if (path.suffix.lower() in (".bib", ".bibtex", ".biblatex") or
                (path.suffix.lower() in (".yaml", ".yml", ".json")
                 and path.stem.lower() in ("refs", "references", "bibliography"))):
            bibs.append(rel)
    return {**found, "path": str(repo), "name": repo.name, "candidates": sorted(candidates),
            "bib_candidates": sorted(bibs), "manifest_rev": revision(repo, [config.CONFIG])}


def init_project(path_str: str, files: list[str] | None = None, bibliography: list[str] | None = None,
                 manifest: str | None = None, manifest_rev: str | None = None) -> dict:
    repo = resolve_repo(path_str)
    cfg = repo / config.CONFIG
    backup = None
    with transaction(repo, manifest_rev, [config.CONFIG]) as writes:
        if cfg.exists():
            if not manifest_rev or not isinstance(manifest, str):
                raise ScrivError(f"{config.CONFIG} already exists. Repair the original text instead.")
            try:
                config.load(repo)
            except ScrivError:
                pass
            else:
                raise ScrivError(f"{config.CONFIG} is already valid. Reload the manuscript.")
            backup = f".scrivmark/_/{config.CONFIG}.{manifest_rev}.bak"
            writes[backup] = cfg.read_bytes()
            text = manifest
        else:
            if manifest is not None:
                raise ScrivError("The original configuration disappeared. Reload before setting up.")
            found = config.from_rounds(repo) or config.detect(repo)
            if bibliography is None:
                bibliography = found["bibliography"]
            if not isinstance(bibliography, list):
                raise ScrivError("Choose a list of bibliography files.")
            chosen = files if files is not None else found["files"]
            if found.get("text") and chosen == found["files"] and bibliography == found["bibliography"]:
                text = found["text"]
            else:
                text = config.manifest_text(chosen, bibliography, found["csl"])
        ms = config.load_text(repo, text)
        for rel in ms.sources + ([ms.csl] if ms.csl else []):
            if not (repo / rel).is_file():
                raise ScrivError(f"Missing manuscript dependency: {rel}")
        if len(ms.sources) != len(set(ms.sources)):
            raise ScrivError("Select each file only once.")
        ensure_ignored(repo)
        writes[config.CONFIG] = text
    remember(repo)
    return {"files": ms.files, "bibliography": ms.bibliography, "path": str(repo),
            "name": repo.name, "written": True, "backup": backup}


def is_tutorial(root: Path) -> bool:
    return (root / LOCAL / "_" / "practice").is_file()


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
    # A practice round must also work on a first installation where Git
    # cannot infer an identity. No account settings or real papers change.
    if not all(gitutil.git(target, "config", "--get", f"user.{key}", check=False).strip()
               for key in ("name", "email")):
        g("config", "--local", "user.name", "Practice Reader")
        g("config", "--local", "user.email", "practice@example.org")
    g("add", "-A")
    g("-c", "user.name=Sam Student", "-c", "user.email=sam@example.org", "-c", "commit.gpgsign=false",
      "commit", "-q", "--author", "Sam Student <sam@example.org>", "-m", "Draft of the wombat burrow note")
    atomic_write(target / LOCAL / "_" / "practice", "Wombat practice manuscript\n")
    return target


def open_tutorial(*, fresh: bool = False) -> Path:
    """Return (creating if needed) the persistent practice tutorial repo for the Hub."""
    base = Path(os.environ.get("SCRIVMARK_DATA_DIR") or (Path.home() / ".local" / "share" / "scrivmark"))
    target = base / "tutorial"
    index = 1
    while target.exists() or target.is_symlink():
        # Reuse only our own exercise. Preserve old tutorials and unrelated
        # repositories with the same name, including symlinks.
        if (not fresh and not target.is_symlink() and (target / ".git").is_dir()
                and is_tutorial(target) and not gitutil.has_remote(target)):
            break
        index += 1
        target = base / f"tutorial-{index}"
    if not (target / ".git").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        create_tutorial(target)
    remember(target)
    return target
