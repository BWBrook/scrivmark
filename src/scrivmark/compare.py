"""Compare manuscript versions (git refs or offline-edited files) and import
offline edits into a review round so they become live tracked changes."""

from __future__ import annotations

from html import escape
from pathlib import Path

from . import config, gitutil, latex, render, review, rounds
from .errors import ScrivError
from .textdiff import diff_units

WORKTREE = "__WORKTREE__"


def _normalize(incoming: str, existing: str | None) -> str:
    """Match existing line endings and BOM so an offline edit saved on Windows
    (CRLF or UTF-8 BOM) does not create spurious whole-file diffs."""
    text = incoming
    if existing is not None and not existing.startswith("\ufeff") and text.startswith("\ufeff"):
        text = text[1:]
    if existing is None or "\r\n" not in existing:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def list_refs(root: Path) -> dict:
    """Git refs and recent commits available as Compare targets."""
    ms = config.load(root)
    cur = gitutil.current_branch(root)
    all_heads = gitutil.git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    branches = [b for b in all_heads if b and not b.startswith(review.BRANCH_PREFIX)]
    review_branches = [b for b in all_heads if b and b.startswith(review.BRANCH_PREFIX)]
    tags = [t for t in gitutil.git(root, "for-each-ref", "--sort=-creatordate", "--format=%(refname:short)", "refs/tags/").splitlines() if t][:40]
    raw_log = gitutil.git(root, "log", "-n", "20", "--date=short", "--format=%H\x1f%h\x1f%ad\x1f%s")
    commits = []
    for line in raw_log.splitlines():
        parts = line.split("\x1f", 3)
        if len(parts) == 4:
            commits.append({"sha": parts[0], "short": parts[1], "date": parts[2], "subject": parts[3]})
    return {
        "current_branch": cur,
        "files": ms.files,
        "sources": ms.sources,
        "branches": branches,
        "review_branches": review_branches,
        "tags": tags,
        "commits": commits,
    }


def match_target(ms: config.Manuscript, filename: str, explicit_target: str | None = None) -> str:
    """Map an offline filename (e.g. `paper_edited_by_jane.md`) to a manuscript
    source path in `ms.sources`, failing closed if ambiguous."""
    if explicit_target:
        target = explicit_target.strip().replace("\\", "/").lstrip("./")
        if target not in ms.sources:
            raise ScrivError(f"{target!r} is not a manuscript file. Available: {', '.join(ms.sources)}")
        return target
    norm = filename.strip().replace("\\", "/").lstrip("./")
    if norm in ms.sources:
        return norm
    base = Path(norm).name
    exact_name = [f for f in ms.sources if Path(f).name == base]
    if len(exact_name) == 1:
        return exact_name[0]
    ext = Path(norm).suffix.lower()
    if len(ms.files) == 1 and (not ext or ext in (".md", ".qmd", ".markdown", ".tex", ".ltx", ".txt")):
        return ms.files[0]
    if len(ms.bibliography) == 1 and ext in (".bib", ".yaml", ".yml", ".json"):
        return ms.bibliography[0]
    raise ScrivError(f"Could not match {filename!r} to a manuscript file; choose one of: {', '.join(ms.sources)}")


def _read_ref(root: Path, ms: config.Manuscript, ref: str) -> tuple[dict[str, str | None], str | None, str]:
    """Read every manuscript source at `ref` (or the current working tree)."""
    if ref == WORKTREE:
        files = {rel: (root / rel).read_text() if (root / rel).exists() else None for rel in ms.sources}
        return files, None, "Working tree"
    if not gitutil.ok(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"):
        raise ScrivError(f"Unknown git ref: {ref!r}")
    sha = gitutil.rev(root, f"{ref}^{{commit}}")
    files = {rel: gitutil.show(root, sha, rel) for rel in ms.sources}
    label = sha[:8] if ref == sha else ref
    return files, sha, label


def _diff_summary(ms: config.Manuscript, old_map: dict[str, str | None],
                  new_map: dict[str, str | None]) -> tuple[list[str], list[dict]]:
    """Structured change list between `old_map` and `new_map`."""
    changed_files: list[str] = []
    changes: list[dict] = []
    idx = 0
    for rel in ms.sources:
        old = old_map.get(rel)
        new = new_map.get(rel)
        if old == new:
            continue
        changed_files.append(rel)
        old_s, new_s = old or "", new or ""
        if rel not in ms.files:
            idx += 1
            changes.append({
                "id": f"cmp{idx}", "type": "text", "file": rel, "line": 1,
                "base": f"({len(old_s.splitlines())} lines)", "new": f"({len(new_s.splitlines())} lines)",
            })
            continue
        for u in diff_units(old_s, new_s, latex.is_tex(rel)):
            idx += 1
            item = {
                "id": f"cmp{idx}", "type": u.type, "file": rel,
                "line": new_s.count("\n", 0, u.new[0]) + 1,
                "base": u.old_text, "new": u.new_text,
            }
            if u.type == "move":
                item["from_line"] = new_s.count("\n", 0, u.left.new[0]) + 1
            changes.append(item)
    return changed_files, changes


def compare_refs(root: Path, base_ref: str, target_ref: str = WORKTREE, include_html: bool = True) -> dict:
    """Read-only redline comparison between two git refs (or a ref and the working tree)."""
    ms = config.load(root)
    old_map, base_sha, base_label = _read_ref(root, ms, base_ref)
    new_map, target_sha, target_label = _read_ref(root, ms, target_ref)
    changed_files, changes = _diff_summary(ms, old_map, new_map)
    html, warnings = "", ""
    if include_html:
        prose_new = {rel: new_map.get(rel) for rel in ms.files}
        prose_old = {rel: (old_map.get(rel) or "") if old_map.get(rel) != new_map.get(rel) else None for rel in ms.files}
        html, warnings = render.render(root, ms, overrides=prose_new, old_overrides=prose_old)
    return {
        "kind": "refs",
        "base_ref": base_ref,
        "target_ref": target_ref,
        "base_label": base_label,
        "target_label": target_label,
        "base_sha": base_sha,
        "target_sha": target_sha,
        "files_changed": changed_files,
        "changes": changes,
        "html": html,
        "warnings": [w for w in warnings.splitlines() if w.strip()][:20],
    }


def _prepare_offline_files(root: Path, ms: config.Manuscript, incoming: dict[str, str],
                           base_map: dict[str, str | None]) -> dict[str, str]:
    if not incoming:
        raise ScrivError("Provide at least one offline file to compare or import.")
    out: dict[str, str] = {}
    for raw_key, content in incoming.items():
        if not isinstance(content, str):
            raise ScrivError(f"File content for {raw_key!r} must be UTF-8 text.")
        target = match_target(ms, raw_key, raw_key if raw_key in ms.sources else None)
        out[target] = _normalize(content, base_map.get(target))
    return out


def compare_offline(root: Path, incoming: dict[str, str], base_ref: str = WORKTREE,
                    include_html: bool = True) -> dict:
    """Read-only redline preview of offline-edited file(s) against `base_ref`
    (defaults to the current working tree). Changes nothing on disk."""
    ms = config.load(root)
    old_map, base_sha, base_label = _read_ref(root, ms, base_ref)
    prepared = _prepare_offline_files(root, ms, incoming, old_map)
    new_map = dict(old_map)
    new_map.update(prepared)
    changed_files, changes = _diff_summary(ms, old_map, new_map)
    html, warnings = "", ""
    if include_html:
        prose_new = {rel: new_map.get(rel) for rel in ms.files}
        prose_old = {rel: (old_map.get(rel) or "") if old_map.get(rel) != new_map.get(rel) else None for rel in ms.files}
        html, warnings = render.render(root, ms, overrides=prose_new, old_overrides=prose_old)
    return {
        "kind": "offline",
        "base_ref": base_ref,
        "base_label": base_label,
        "base_sha": base_sha,
        "files": sorted(prepared),
        "files_changed": changed_files,
        "changes": changes,
        "html": html,
        "warnings": [w for w in warnings.splitlines() if w.strip()][:20],
    }


def import_offline(root: Path, incoming: dict[str, str], author_branch: str | None = None,
                   reviewer_name: str | None = None, reviewer_initials: str | None = None,
                   statement: str | None = None, into_current: bool = False,
                   expect: str | None = None) -> dict:
    """Import offline-edited file(s) into a scrivmark review round so every edit
    immediately becomes a live tracked change.

    When `into_current` is True, writes atomically into the checked-out open
    review round. Otherwise starts a new review round from `author_branch`
    (optionally attributed to `reviewer_name`), then writes the files atomically.
    """
    ms = config.load(root)
    if not incoming:
        raise ScrivError("Provide at least one offline file to import.")

    if into_current:
        rv = review.active(root)
        if rv.status != "open":
            raise ScrivError(f"Round {rv.id} is {rv.status}; offline edits can only be imported into an open round "
                             "or into a new review round.")
        review.require_turn(rv)
        base_map = {rel: rv.text(rel) for rel in ms.sources}
        prepared = _prepare_offline_files(root, ms, incoming, base_map)
        with review._locked(rv, expect, review.OPEN) as writes:
            for rel, text in prepared.items():
                writes[rel] = text
        rv.reload()
        live = review.live_changes(rv)
        return {
            "round": rv.id,
            "branch": f"{review.BRANCH_PREFIX}{rv.id}",
            "status": rv.status,
            "files": sorted(prepared),
            "changes": len(live),
            "into_current": True,
        }

    # Resolve target paths before creating a branch so invalid names fail cleanly
    branch = author_branch or gitutil.current_branch(root)
    if branch.startswith(review.BRANCH_PREFIX):
        try:
            branch = review.active(root).rec["round"]["author_branch"]
        except ScrivError:
            pass
    old_map, _, _ = _read_ref(root, ms, branch)
    prepared = _prepare_offline_files(root, ms, incoming, old_map)

    reviewer = None
    if reviewer_name and reviewer_name.strip():
        rname = reviewer_name.strip()
        rinit = (reviewer_initials or "").strip() or config.initials_of(rname)
        reviewer = config.Identity(rname, rinit)
    stmt = (statement or "").strip() or None
    if stmt is None and reviewer is not None:
        stmt = f"Offline edits from {reviewer.name} imported into scrivmark."

    rv = rounds.start(root, author_branch=branch, statement=stmt, reviewer=reviewer)
    with review._locked(rv, None, review.OPEN) as writes:
        for rel, text in prepared.items():
            writes[rel] = text
    rv.reload()
    live = review.live_changes(rv)
    return {
        "round": rv.id,
        "branch": f"{review.BRANCH_PREFIX}{rv.id}",
        "author_branch": rv.rec["round"]["author_branch"],
        "reviewer": rv.rec["round"]["reviewer"],
        "status": rv.status,
        "files": sorted(prepared),
        "changes": len(live),
        "into_current": False,
    }


def html_document(result: dict) -> str:
    """Wrap a Compare result's rendered redline into a self-contained HTML file."""
    title = (f"Compare {result['base_label']} → {result.get('target_label') or ', '.join(result.get('files', []))}")
    n = len(result["changes"])
    files = ", ".join(result["files_changed"]) or "no differences"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title>"
        "<style>"
        "body{font:17px/1.6 Charter,Georgia,serif;max-width:52em;margin:2em auto;padding:0 1.2em;color:#1f2328;background:#fbfaf7}"
        ".hdr{font:14px/1.4 system-ui,sans-serif;padding:10px 14px;margin-bottom:1.5em;background:#fff;border:1px solid #e4e1da;border-left:3px solid #2f6f5e;border-radius:8px}"
        ".scrv-del{color:#b3261e;text-decoration:line-through;background:#fbe9e7;border-radius:3px;padding:0 2px}"
        ".scrv-ins{color:#1b6e3a;text-decoration:underline;background:#e6f4ea;border-radius:3px;padding:0 2px}"
        ".scrv-del+.scrv-ins,.scrv-ins+.scrv-del{margin-left:4px}"
        ".scrv-old{color:#b3261e;text-decoration:line-through;background:#fbe9e7;border-radius:4px;padding:0 6px;opacity:.85}"
        ".scrv-ins-block{background:#e6f4ea;box-shadow:-3px 0 0 #1b6e3a}"
        ".scrv-from::before,.scrv-to::before{display:block;font:600 11px/1.6 system-ui,sans-serif;text-transform:uppercase;color:#6b6f76}"
        ".scrv-from::before{content:'Moved from here'}.scrv-to::before{content:'Moved here'}"
        "table{border-collapse:collapse;margin:1em auto}th,td{padding:3px 10px;border-bottom:1px solid #e4e1da}"
        "</style></head><body>"
        f"<div class='hdr'><b>{escape(title)}</b><br>{n} change{'s' if n != 1 else ''} ({escape(files)})</div>"
        f"<article>{result['html']}</article></body></html>\n"
    )
