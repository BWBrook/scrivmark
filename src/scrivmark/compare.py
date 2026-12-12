"""Compare manuscript versions (git refs or offline-edited files) and import
offline edits into a review round so they become live tracked changes."""

from __future__ import annotations

import hashlib
import json
import secrets
import subprocess
from difflib import SequenceMatcher
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory

from . import config, gitutil, latex, review, rounds, snapshots
from .errors import ScrivError, StaleRevision
from .state import revision
from .textdiff import diff_units

WORKTREE = "__WORKTREE__"


def _normalize(incoming: str, existing: str | None) -> str:
    """Match existing line endings and BOM so an offline edit saved on Windows
    (CRLF or UTF-8 BOM) does not create spurious whole-file diffs."""
    text = incoming.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return "\ufeff" + text if existing and existing.startswith("\ufeff") else text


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


def compatible_targets(ms: config.Manuscript, filename: str) -> list[str]:
    ext = Path(filename).suffix.lower()
    formats = [(".md", ".markdown", ".qmd", ".txt", ""), (".tex", ".ltx"),
               (".yaml", ".yml"), (".bib", ".bibtex", ".biblatex")]
    group = next((g for g in formats if ext in g), (ext,))
    return [rel for rel in ms.sources if Path(rel).suffix.lower() in group]


def match_target(ms: config.Manuscript, filename: str, explicit_target: str | None = None) -> str:
    norm = filename.strip().replace("\\", "/").removeprefix("./")
    compatible = compatible_targets(ms, norm)
    if explicit_target:
        target = explicit_target.strip().replace("\\", "/").removeprefix("./")
        if target not in compatible:
            raise ScrivError(f"{target!r} is not a compatible manuscript file for {filename!r}.")
        return target
    if norm in compatible:
        return norm
    matches = [f for f in compatible if Path(f).name == Path(norm).name]
    if len(matches) == 1:
        return matches[0]
    if len(compatible) == 1:
        return compatible[0]
    raise ScrivError(f"Could not match {filename!r} to a manuscript file; choose one of: "
                     f"{', '.join(compatible) or 'no compatible files'}")


def _resolve_ref(root: Path, ref: str) -> tuple[str | None, str]:
    if ref == WORKTREE:
        return None, "Working tree"
    if ref.startswith("-") or not gitutil.ok(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"):
        raise ScrivError(f"Unknown git ref: {ref!r}")
    sha = gitutil.rev(root, f"{ref}^{{commit}}")
    return sha, sha[:8] if ref == sha else ref


def _read_ref(root: Path, ms: config.Manuscript, ref: str) -> tuple[dict[str, str | None], str | None, str]:
    """Read the files of a specified manuscript for offline comparison and import."""
    sha, label = _resolve_ref(root, ref)
    if sha is None:
        files = {rel: (root / rel).read_text() if (root / rel).exists() else None for rel in ms.sources}
    else:
        files = {rel: gitutil.show(root, sha, rel) for rel in ms.sources}
    return files, sha, label


def _diff_summary(ms: config.Manuscript, old_map: dict[str, str | None],
                  new_map: dict[str, str | None]) -> tuple[list[str], list[dict]]:
    """Structured change list between `old_map` and `new_map`."""
    changed_files: list[str] = []
    changes: list[dict] = []
    idx = 0
    for rel in dict.fromkeys([*ms.sources, *old_map, *new_map]):
        old = old_map.get(rel)
        new = new_map.get(rel)
        if old == new:
            continue
        changed_files.append(rel)
        old_s, new_s = old or "", new or ""
        if rel not in ms.files or new is None:
            idx += 1
            before, after = old_s.splitlines(keepends=True), new_s.splitlines(keepends=True)
            hunks = [(i, j, a, b) for op, i, j, a, b in SequenceMatcher(None, before, after).get_opcodes()
                     if op != "equal"]
            changes.append({
                "id": f"cmp{idx}", "type": "file", "file": rel, "line": hunks[0][2] + 1 if hunks else 1,
                "base": "".join("".join(before[i:j]) for i, j, _, _ in hunks),
                "new": "".join("".join(after[a:b]) for _, _, a, b in hunks),
                "hunks": [{"before": i + 1, "after": a + 1, "base": "".join(before[i:j]), "new": "".join(after[a:b])}
                          for i, j, a, b in hunks],
            })
            continue
        for u in diff_units(old_s, new_s, latex.is_tex(rel)):
            idx += 1
            item = {
                "id": f"cmp{idx}", "type": u.type, "file": rel,
                "line": new_s.count("\n", 0, u.new[0]) + 1,
                "base": u.old_text, "new": u.new_text, "old_range": list(u.old), "new_range": list(u.new),
            }
            if u.type == "move":
                item["from_line"] = new_s.count("\n", 0, u.left.new[0]) + 1
                item["departed"] = list(u.left.new)
                item["arrived"] = list(u.arrived.old)
            changes.append(item)
    return changed_files, changes


def _comparison(before: snapshots.Version, after: snapshots.Version, include_html: bool) -> dict:
    changed_files, changes = _diff_summary(after.ms, before.files, after.files)
    html, warnings, coverage = "", "", {}
    images = snapshots.changed_images(before, after)
    if include_html or images:
        html, warnings = snapshots.preview(after, before, coverage=coverage, changed=images)
        for graphic in coverage.get("figures_changed", []):
            changed_files.append(graphic["file"])
            changes.append({"id": f"cmp{len(changes) + 1}", "type": "file", "line": 1, **graphic})
    if include_html:
        for change in changes:
            if "hunks" not in change:
                continue
            html += f'<section class="scrv-file-diff"><h3>{escape(change["file"])}</h3>'
            for h in change["hunks"]:
                html += f'<pre>@@ -{h["before"]} +{h["after"]} @@\n'
                if h["base"]:
                    html += f'<del class="scrv-del">{escape(h["base"].rstrip())}</del>\n'
                if h["new"]:
                    html += f'<ins class="scrv-ins">{escape(h["new"].rstrip())}</ins>'
                html += "</pre>"
            html += "</section>"
    return {"files_changed": changed_files, "changes": changes, "file_changes": sum(c["type"] == "file" for c in changes),
            "html": html if include_html else "", "coverage": coverage,
            "warnings": [w for w in warnings.splitlines() if w.strip()]}


def compare_refs(root: Path, base_ref: str, target_ref: str = WORKTREE, include_html: bool = True) -> dict:
    """Read-only redline comparison between two git refs (or a ref and the working tree)."""
    base_sha, base_label = _resolve_ref(root, base_ref)
    target_sha, target_label = _resolve_ref(root, target_ref)
    ms = config.load(root) if None in (base_sha, target_sha) else None
    before = snapshots.version(root, ms, base_sha)
    after = snapshots.version(root, ms, target_sha)
    return {
        "kind": "refs",
        "base_ref": base_ref,
        "target_ref": target_ref,
        "base_label": base_label,
        "target_label": target_label,
        "base_sha": base_sha,
        "target_sha": target_sha,
        **_comparison(before, after, include_html),
    }


def uploads(incoming: list[dict] | dict[str, str]) -> list[dict]:
    if isinstance(incoming, dict):
        incoming = [{"name": k, "text": v} for k, v in incoming.items()]
    if not isinstance(incoming, list) or not incoming:
        raise ScrivError("Provide at least one offline file to compare or import.")
    for item in incoming:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip()
                or not isinstance(item.get("text"), str) or "\0" in item["text"]
                or item.get("target") is not None and not isinstance(item["target"], str)):
            raise ScrivError("Each upload needs a filename and UTF-8 text.")
    return incoming


def _prepare_offline_files(root: Path, ms: config.Manuscript, incoming: list[dict] | dict[str, str],
                           base_map: dict[str, str | None]) -> dict[str, str]:
    out = {}
    seen = set()
    for item in uploads(incoming):
        target = match_target(ms, item["name"], item.get("target"))
        path = (root / target).resolve()
        if path in seen:
            raise ScrivError(f"More than one upload targets {target}. Choose a unique destination for each file.")
        seen.add(path)
        out[target] = _normalize(item["text"], base_map.get(target))
    return out


def compare_offline(root: Path, incoming: list[dict] | dict[str, str], base_ref: str = WORKTREE,
                    include_html: bool = True) -> dict:
    """Read-only redline preview of offline-edited file(s) against `base_ref`
    (defaults to the current working tree). Changes nothing on disk."""
    ms = config.load(root)
    old_map, base_sha, base_label = _read_ref(root, ms, base_ref)
    before = snapshots.version(root, ms, base_sha, old_map)
    prepared = _prepare_offline_files(root, before.ms, incoming, before.files)
    after = snapshots.version(root, ms, base_sha, {**before.files, **prepared})
    return {
        "kind": "offline",
        "base_ref": base_ref,
        "base_label": base_label,
        "base_sha": base_sha,
        "files": sorted(prepared),
        **_comparison(before, after, include_html),
    }


def _merge_text(ours: str, original: str, theirs: str) -> tuple[str, bool]:
    if ours == original or ours == theirs:
        return theirs, False
    if theirs == original:
        return ours, False
    with TemporaryDirectory() as tmp:
        for name, text in zip(("current", "original", "offline"), (ours, original, theirs)):
            (Path(tmp) / name).write_text(text)
        merged = subprocess.run(["git", "merge-file", "--stdout", "--diff3", "current", "original", "offline"],
                                cwd=tmp, capture_output=True, text=True)
    if not 0 <= merged.returncode <= 127:
        raise ScrivError(f"Could not compare the three versions. {merged.stderr.strip()}")
    return merged.stdout, merged.returncode > 0


def import_plan(root: Path, incoming: list[dict] | dict[str, str], author_branch: str | None = None,
                into_current: bool = False, source_ref: str | None = None, *, preview: bool = True,
                include_html: bool = True) -> tuple[dict, dict[str, str], dict[str, str | None]]:
    """Plan once against the actual destination. Nothing here changes the checkout."""
    current = gitutil.current_branch(root)
    if into_current:
        rv = review.active(root)
        if rv.status != "open":
            raise ScrivError("Only an open review can receive an offline edit.")
        review.require_turn(rv)
        ms, branch, sha, rev = rv.ms, current, gitutil.rev(root, "HEAD"), rv.rev()
        base = WORKTREE
    else:
        if not author_branch and current.startswith(review.BRANCH_PREFIX):
            author_branch = review.active(root).rec["round"]["author_branch"]
        branch, sha, ms = rounds.start_base(root, author_branch)
        base, rev = sha, None
    old, _, _ = _read_ref(root, ms, base)
    files = uploads(incoming)
    prepared = _prepare_offline_files(root, ms, files, old)
    result = {"branch": branch, "base_commit": sha, "rev": rev, "into_current": into_current,
              "mapping": [{"name": f["name"], "target": dest} for f, dest in zip(files, prepared)],
              "conflicts": {}}
    if source_ref:
        if source_ref == WORKTREE or source_ref.startswith("-"):
            raise ScrivError("Choose a Git revision as the collaborator's starting point.")
        ancestor, origin_sha, _ = _read_ref(root, ms, source_ref)
        result["source_sha"] = origin_sha
        initial = _prepare_offline_files(root, ms, files, ancestor)
        result["offline_changes"] = _diff_summary(ms, ancestor, {**ancestor, **initial})[1]
        result["author_changes"] = _diff_summary(ms, ancestor, old)[1]
        for rel in prepared:
            if old[rel] is None or ancestor[rel] is None:
                raise ScrivError(f"Cannot merge {rel} because one version lacks this file.")
            merged, conflict = _merge_text(old[rel], ancestor[rel], initial[rel])
            if conflict:
                result["conflicts"][rel] = merged
                prepared[rel] = old[rel]
            else:
                prepared[rel] = merged
    identity = json.dumps([str(root.resolve()), current, result, revision(root, [config.CONFIG]),
                           old, files, prepared], sort_keys=True)
    result["confirmation"] = hashlib.sha256(identity.encode()).hexdigest()
    if preview:
        selected = None if into_current else sha
        before = snapshots.version(root, ms, selected, old, selected_manifest=True)
        after = snapshots.version(root, ms, selected, {**old, **prepared}, selected_manifest=True)
        result.update(kind="offline", base_ref=base, base_sha=selected, files=sorted(prepared),
                      **_comparison(before, after, include_html))
        result["base_label"] = f"{branch} · {sha[:8]}" + (" + local edits" if into_current else "")
        if into_current and rv.rev() != rev:
            raise StaleRevision("The manuscript changed during comparison. Preview it again.")
    return result, prepared, old


def import_offline(root: Path, incoming: list[dict] | dict[str, str], author_branch: str | None = None,
                   reviewer_name: str | None = None, reviewer_initials: str | None = None,
                   statement: str | None = None, into_current: bool = False, expect: str | None = None,
                   source_ref: str | None = None, confirmation: str | None = None) -> dict:
    plan, prepared, old = import_plan(root, incoming, author_branch, into_current, source_ref, preview=False)
    if confirmation is not None and plan["confirmation"] != confirmation:
        raise StaleRevision("The destination or upload changed. Preview the import again.")
    if plan["conflicts"]:
        raise ScrivError("Resolve overlapping offline and author edits before importing: " +
                         ", ".join(plan["conflicts"]))
    if into_current:
        rv = review.active(root)
        if expect is not None and expect != plan["rev"]:
            raise StaleRevision("The round changed. Preview the import again.")
    else:
        reviewer = None
        if reviewer_name and reviewer_name.strip():
            name = reviewer_name.strip()
            reviewer = config.Identity(name, (reviewer_initials or "").strip() or config.initials_of(name))
        stmt = (statement or "").strip() or None
        if not stmt and reviewer:
            stmt = f"Offline edits from {reviewer.name} imported into scrivmark."
        rv = rounds.start(root, author_branch=plan["branch"], statement=stmt, reviewer=reviewer,
                          expect_base=plan["base_commit"])
    backup = None
    with review._locked(rv, plan["rev"], review.OPEN) as writes:
        for rel, text in prepared.items():
            if rel not in rv.ms.sources or rv.text(rel) != old[rel]:
                raise StaleRevision(f"{rel} changed. Preview the import again.")
            if text == old[rel]:
                continue
            path = root / rel
            if into_current and path.exists():
                backup = backup or f".scrivmark/{rv.id}/before-import/{secrets.token_hex(6)}"
                writes[f"{backup}/{rel}"] = path.read_bytes()
            writes[rel] = text
    rv.reload()
    live = [c for c in review.live_changes(rv) if c["state"] != "rejected"]
    return {"round": rv.id, "branch": f"{review.BRANCH_PREFIX}{rv.id}",
            "author_branch": rv.rec["round"]["author_branch"], "reviewer": rv.rec["round"]["reviewer"],
            "status": rv.status, "files": sorted(prepared), "changes": len(live),
            "file_changes": sum(c["type"] == "file" for c in live),
            "backup": backup, "into_current": into_current}


def html_document(result: dict) -> str:
    """Wrap a Compare result's rendered redline into a self-contained HTML file."""
    title = (f"Compare {result['base_label']} → {result.get('target_label') or ', '.join(result.get('files', []))}")
    n = len(result["changes"])
    files = ", ".join(result["files_changed"]) or "no differences"
    warnings = "".join(f"<li>{escape(w)}</li>" for w in result.get("warnings", []))
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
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
        "img{max-width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere}"
        "table{border-collapse:collapse;margin:1em auto}th,td{padding:3px 10px;border-bottom:1px solid #e4e1da}"
        "</style></head><body>"
        f"<div class='hdr'><b>{escape(title)}</b><br>{n} change{'s' if n != 1 else ''} ({escape(files)})</div>"
        f"<ul>{warnings}</ul>"
        f"<article>{result['html']}</article></body></html>\n"
    )
