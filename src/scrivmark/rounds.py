"""Round lifecycle: start, return, open, close, over plain git, with GitHub
pull requests when `gh` is available."""

import hashlib
import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

from . import config, gitutil, links, record, review
from .errors import ScrivError, StaleRevision
from .review import (BRANCH_PREFIX, Review, active, archive_asks, catalogue, drafts, is_managed,
                     rebase_anchors, require_turn, signoff_edits, threads, undecide)
from .state import LOCAL, atomic_write, ensure_ignored, local_dir, read_json, revision, transaction

TAG = "scrivmark/{id}/{which}"


def _require_clean(root: Path, what: str) -> None:
    dirty = [p for p in gitutil.dirty_paths(root) if not is_managed(p)]
    if dirty:
        listing = "\n  ".join(dirty[:10])
        raise ScrivError(f"Commit or stash these changes before you {what}:\n  {listing}")


def _new_id(root: Path, initials: str) -> str:
    stem = f"{date.today().isoformat()}-{initials.lower()}"
    rid, n = stem, 1
    refs = set(gitutil.git(root, "for-each-ref", "--format=%(refname)").splitlines())
    while (f"refs/heads/{BRANCH_PREFIX}{rid}" in refs or f"refs/remotes/origin/{BRANCH_PREFIX}{rid}" in refs
           or record.path(root, rid).exists() or any(f"refs/tags/scrivmark/{rid}/{t}" in refs
                                                    for t in ("abandoned", "base", "returned"))):
        n += 1
        rid = f"{stem}-{n}"
    return rid


def _commit(root: Path, message: str, paths: list[str]) -> bool:
    """Commit exactly `paths`; anything else staged stays staged and out of it."""
    gitutil.git(root, "add", "-A", "--", *paths)
    if gitutil.ok(root, "diff", "--cached", "--quiet", "--", *paths):
        return False
    gitutil.git(root, "commit", "-q", "-m", message, "--only", "--", *paths)
    return True


def _commit_work(root: Path, message: str, snapshot: dict) -> None:
    """Stage the inspected blobs, never a later save made by another program."""
    stray = [p for p in gitutil.untracked(root) if not is_managed(p)]
    if stray:
        listing = "\n  ".join(stray[:10])
        raise ScrivError(
            "These new files are not part of the repository yet:\n  " + listing +
            "\nRun `git add <file>` for any that belong to the manuscript, and delete or ignore the rest."
        )
    tree = snapshot["tree"]
    if (gitutil.rev(root, "HEAD") != snapshot["head"] or _working_tree(root) != tree
            or gitutil.git(root, "write-tree").strip() != snapshot["index"]):
        raise StaleRevision("Files or staging changed after preflight. Check the round again.")
    if tree != snapshot["index"]:
        gitutil.git(root, "read-tree", tree)
    if tree != gitutil.git(root, "rev-parse", "HEAD^{tree}").strip():
        gitutil.git(root, "commit", "-q", "-m", message)
    if (gitutil.git(root, "rev-parse", "HEAD^{tree}").strip() != tree or not gitutil.ok(root, "diff", "--quiet", "HEAD")):
        raise StaleRevision("The tree changed during the commit. Inspect the changes before continuing.")


def _gh() -> bool:
    return shutil.which("gh") is not None


def _on_github(root: Path) -> bool:
    return gitutil.has_remote(root) and "github.com" in gitutil.git(root, "remote", "get-url", "origin")


def init(root: Path, files: list[str] | None = None, write: bool = True) -> dict:
    """Write scrivmark.toml (and the .gitignore line) without committing them:
    `start` commits them on the round branch, so the author's branch only gets
    them when a round is merged. With no files named, a config that an earlier
    round's branch already carries is reused as it is."""
    if gitutil.has_remote(root):
        gitutil.git(root, "fetch", "-q", "origin", check=False)
    earlier = None if (root / config.CONFIG).exists() else config.from_rounds(root)
    found = earlier if earlier and not files else config.detect(root)
    chosen = files or found["files"]
    if not chosen:
        raise ScrivError("No Markdown, Quarto or LaTeX files found; name them: `scrivmark init paper.md`")
    chosen = [config.inside(root, f) for f in chosen]
    for b in found["bibliography"]:
        config.inside(root, b, "Bibliography")
    if found["csl"]:
        config.inside(root, found["csl"], "CSL style")
    missing = [f for f in chosen if not (root / f).exists()]
    if missing:
        raise ScrivError(f"These files do not exist: {', '.join(missing)}")
    info = {"files": chosen, "bibliography": found["bibliography"], "csl": found["csl"], "source": found["source"],
            "inline_references": config.inline_references(root, chosen) if not found["bibliography"] else None,
            "written": False}
    if earlier and files and earlier["files"] != chosen:
        info["differs_from"] = earlier["source"]
    if not write:
        return info
    if found is earlier:
        (root / config.CONFIG).write_text(earlier["text"])
    else:
        config.write(root, chosen, found["bibliography"], found["csl"])
    ensure_ignored(root)
    return {**info, "written": True}


def _yield_config(root: Path, ref: str) -> None:
    """Make way for a round branch that carries scrivmark.toml: git will not
    check it out over an uncommitted copy, even an identical one."""
    local = root / config.CONFIG
    if not local.exists() or gitutil.ok(root, "ls-files", "--error-unmatch", "--", config.CONFIG):
        return
    theirs = gitutil.show(root, ref, config.CONFIG)
    if theirs is None:
        return
    if local.read_text() != theirs:
        raise ScrivError(f"Your uncommitted {config.CONFIG} differs from the one {ref} carries. Move it aside "
                         "(or delete it) and open the round again; the round brings its own.")
    local.unlink()


def _restore_config(root: Path, ref: str) -> None:
    """After leaving a round branch for one without the config, put the round's
    scrivmark.toml back (uncommitted), so the next round can start."""
    if not (root / config.CONFIG).exists() and (text := gitutil.show(root, ref, config.CONFIG)) is not None:
        (root / config.CONFIG).write_text(text)
    ensure_ignored(root)


def start_base(root: Path, author_branch: str | None = None) -> tuple[str, str, config.Manuscript]:
    """Validate the selected author's tree, even when a different branch is checked out."""
    current = gitutil.current_branch(root)
    branch = author_branch or current
    if branch == "HEAD" or not gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"):
        raise ScrivError(f"{branch!r} is not a local branch, so the reviewed work would have nowhere to merge. "
                         "Check out the author's branch (or name it with --author-branch) first.")
    if branch.startswith(BRANCH_PREFIX):
        raise ScrivError(f"{branch} is already a review branch; check out the author's branch first.")
    base = gitutil.rev(root, f"refs/heads/{branch}")
    if base != _author_tip(root, branch):
        raise ScrivError(f"{branch} is behind origin/{branch}. Switch to {branch} and fetch before starting a review.")
    if current == branch:
        ms = config.load(root)
    else:
        manifest = gitutil.show(root, base, config.CONFIG)
        if manifest is not None:
            ms = config.load_text(root, manifest)
        elif current.startswith(BRANCH_PREFIX) and active(root).rec["round"]["author_branch"] == branch:
            ms = config.load(root)
        else:
            raise ScrivError(f"No {config.CONFIG} on {branch}. Switch to that branch and run `scrivmark init` first.")
    paths = [*ms.sources, *([ms.csl] if ms.csl else [])]
    entries = gitutil.git(root, "--literal-pathspecs", "ls-tree", "-z", base, "--", *paths)
    tracked = {e.split("\t", 1)[1] for e in entries.split("\0") if e.startswith("100")}
    missing = [p for p in paths if p not in tracked]
    if missing:
        raise ScrivError(f"These sources are not tracked by git as regular files on {branch}: "
                         f"{', '.join(missing)}. Commit them on that branch first.")
    return branch, base, ms


def start(root: Path, author_branch: str | None = None, statement: str | None = None,
          reviewer: config.Identity | None = None, *, expect_base: str | None = None) -> Review:
    with transaction(root):
        return _start(root, author_branch, statement, reviewer, expect_base)


def _start(root: Path, author_branch: str | None, statement: str | None, reviewer: config.Identity | None,
           expect_base: str | None = None) -> Review:
    _require_clean(root, "start a review")
    branch, base, ms = start_base(root, author_branch)
    if expect_base is not None and expect_base != base:
        raise StaleRevision(f"{branch} changed after the preview. Compare the documents again.")
    me = reviewer or config.identity()
    if not all(gitutil.ok(root, "var", key) for key in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")):
        raise ScrivError("Git needs an author and committer identity. Configure user.name and user.email "
                         "in this repository before starting a review. No branch was created.")
    cur_branch = gitutil.current_branch(root)
    cur_tip = gitutil.rev(root, "HEAD") if cur_branch.startswith(BRANCH_PREFIX) else None
    rid = _new_id(root, me.initials)
    gitutil.git(root, "checkout", "-q", "-b", f"{BRANCH_PREFIX}{rid}", base)
    if cur_tip:
        _restore_config(root, cur_tip)
    config.acting_as(root, None)
    stmt = statement or config.default_statement(me)
    rec = record.blank(rid, {"name": me.name, "initials": me.initials}, branch, base, stmt)
    record.save(root, rec)
    _commit(root, f"scrivmark: start review round {rid}",
            [str(record.path(root, rid).relative_to(root)), *(f for f in (config.CONFIG, ".gitignore")
                                                              if (root / f).exists())])
    return Review(root, rec, ms)


def request(root: Path, reviewer_name: str, reviewer_initials: str, github_user: str | None = None,
            author_branch: str | None = None) -> Review:
    with transaction(root):
        return _request(root, reviewer_name, reviewer_initials, github_user, author_branch)


def _request(root: Path, reviewer_name: str, reviewer_initials: str, github_user: str | None,
             author_branch: str | None) -> Review:
    rv = _start(root, author_branch, f"Review requested from {reviewer_name}.",
                config.Identity(reviewer_name, reviewer_initials))
    if gitutil.has_remote(root):
        gitutil.git(root, "push", "-q", "-u", "origin", f"{BRANCH_PREFIX}{rv.id}")
        if github_user and _gh() and _on_github(root):
            subprocess.run(
                ["gh", "pr", "create", "--draft", "--base", rv.rec["round"]["author_branch"],
                 "--head", f"{BRANCH_PREFIX}{rv.id}", "--title", f"Review request: {rv.id}",
                 "--reviewer", github_user,
                 "--body", f"Review requested. Open it with `scrivmark open {rv.id}`."],
                cwd=root, check=False,
            )
    gitutil.git(root, "checkout", "-q", rv.rec["round"]["author_branch"])
    _restore_config(root, f"{BRANCH_PREFIX}{rv.id}")
    return rv


def abandon(root: Path, force: bool = False, *, confirmation: str | None = None) -> dict:
    """Give up a round that has not been returned, and go back to the author
    branch. Its last state is committed and tagged scrivmark/<id>/abandoned,
    so nothing is lost; kept comments or edits need `force`."""
    with transaction(root):
        rv = active(root)
        if rv.status != "open":
            raise ScrivError(f"Round {rv.id} is {rv.status}: the authors have it, so abandoning it here would leave "
                             "them a round nobody finishes. Close it instead (`scrivmark close --force` is recorded).")
        require_turn(rv)
        rnd = rv.rec["round"]
        snapshot = _confirm(rv, "abandon", confirmation, force=force)
        edited = sorted({e[1] for e in gitutil.name_status(root, rnd["base"], snapshot["tree"])
                         if not is_managed(e[1])})
        kept, left = len(rv.rec["threads"]), len(drafts(rv))
        if (kept or edited) and not force:
            raise ScrivError(f"Round {rv.id} holds {kept} kept comment(s) and edits to {len(edited)} file(s). "
                             "`scrivmark abandon --force` sets them aside (tagged, so git can bring them back).")
        _commit_work(root, f"scrivmark: abandon review round {rv.id}", snapshot)
        tag = TAG.format(id=rv.id, which="abandoned")
        tip = gitutil.rev(root, "HEAD")
        if not gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/tags/{tag}"):
            gitutil.git(root, "tag", tag, tip)
        elif gitutil.rev(root, f"refs/tags/{tag}^{{commit}}") != tip:
            raise ScrivError(f"Tag {tag} already names another commit; check it with git before abandoning again.")
        gitutil.git(root, "checkout", "-q", rnd["author_branch"])
        _restore_config(root, tip)
        gitutil.git(root, "branch", "-q", "-D", f"{BRANCH_PREFIX}{rv.id}")
    return {"round": rv.id, "tag": tag, "commit": tip, "branch": rnd["author_branch"], "threads": kept,
            "drafts": left, "files": edited,
            "on_origin": gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{BRANCH_PREFIX}{rv.id}")}


def recover_round(rv: Review, expect: str | None = None) -> dict:
    """Run just the usual recovery under lock without initiating another edit."""
    require_turn(rv)
    if expect is not None and rv.rev() != expect:
        raise StaleRevision("The round changed. Refresh before recovering the save.")
    pending = (rv.root / LOCAL / "_" / "intent.json").is_file()
    with transaction(rv.root):
        pass
    return {"recovered": pending, "round": rv.id, "rev": active(rv.root, rv.id).rev()}


def _transition_file(rv: Review) -> Path:
    return local_dir(rv.root, rv.id) / "transition.json"


def _local_revision(rv: Review) -> str:
    return revision(rv.root, [rv.drafts_rel, rv.asks_rel, rv.accepted_rel, rv.reverted_rel])


def _record_transition(rv: Review, step: str, message: str, *, closing: dict | None = None) -> None:
    """Keep a receipt through the final record commit, tags, merge and publication.
    A round phase alone is never evidence that a previous attempt failed."""
    root = rv.root
    parent = gitutil.rev(root, "HEAD")
    payload = record.dumps(rv.rec)
    blob = gitutil.git(root, "hash-object", "-w", "--stdin", "--path", rv.record_rel, input=payload).strip()
    _, tree = _index_trees(root, record_change=(rv.record_rel, blob))
    receipt = {"step": step, "source": parent, "tree": tree, "message": message,
               "record": hashlib.sha256(payload.encode()).hexdigest(), "local": _local_revision(rv)}
    if closing:
        if (parent != rv.rec["round"]["closed_source"]
                or gitutil.git(root, "rev-parse", f"{parent}^{{tree}}").strip() != closing["candidate_tree"]):
            raise StaleRevision("The reviewed content changed before closing. Check the round again.")
        receipt["target_local"] = closing["target_local"]
        receipt["target_remote"] = closing["target_remote"]
    if not gitutil.ok(root, "diff", "--quiet", "HEAD") or not gitutil.ok(root, "diff", "--cached", "--quiet"):
        raise StaleRevision("Files changed while preparing the handover. Check the round again.")
    atomic_write(_transition_file(rv), json.dumps(receipt))
    record.save(root, rv.rec)
    _finish_record(rv, receipt)


def _check_receipt(rv: Review, receipt: dict, tree: str) -> None:
    root = rv.root
    branch = f"{BRANCH_PREFIX}{rv.id}"
    review_tip = gitutil.rev(root, f"refs/heads/{branch}")
    current = gitutil.current_branch(root)
    on_merge = (receipt["step"] == "close" and current == rv.rec["round"]["author_branch"]
                and gitutil.rev(root, "HEAD") == receipt.get("merged"))
    if ("commit" not in receipt and review_tip != receipt["source"]
            and gitutil.git(root, "show", "-s", "--format=%P", review_tip).strip() == receipt["source"]
            and gitutil.git(root, "rev-parse", f"{review_tip}^{{tree}}").strip() == receipt["tree"]):
        # An interruption between committing the metadata and saving the new tip.
        receipt["commit"] = review_tip
    # Power loss can leave the new target merge on disk before the receipt update.
    # Accept only the precise two-parent merge we would have created.
    if (not on_merge and receipt["step"] == "close" and not receipt.get("merged")
            and current == rv.rec["round"]["author_branch"] and receipt.get("commit") == review_tip
            and gitutil.git(root, "show", "-s", "--format=%P", "HEAD").strip()
            == f"{receipt.get('target_local')} {review_tip}"
            and gitutil.git(root, "rev-parse", "HEAD^{tree}").strip() == receipt["tree"]):
        receipt["merged"] = gitutil.rev(root, "HEAD")
        on_merge = True
    expected = (gitutil.git(root, "rev-parse", "HEAD^{tree}").strip()
                if on_merge and receipt.get("published") else receipt["tree"])
    if (tree != expected or _local_revision(rv) != receipt["local"]
            or hashlib.sha256(record.dumps(rv.rec).encode()).hexdigest() != receipt["record"]
            or (current != branch and not on_merge)
            or review_tip != receipt.get("commit", receipt["source"])):
        raise ScrivError("There is later work on this round. Cannot retry an earlier handover with different "
                         "files, history or decisions. Inspect the current round first.")


def _finish_record(rv: Review, receipt: dict) -> None:
    if "commit" not in receipt:
        _commit(rv.root, receipt["message"], [rv.record_rel])
        commit = gitutil.rev(rv.root, "HEAD")
        if (gitutil.git(rv.root, "rev-parse", "HEAD^{tree}").strip() != receipt["tree"]
                or gitutil.git(rv.root, "show", "-s", "--format=%P", "HEAD").strip() != receipt["source"]):
            raise ScrivError("The commit differs from the intended handover. Check the branch before publishing.")
        receipt["commit"] = commit
    atomic_write(_transition_file(rv), json.dumps(receipt))


def retry_step(root: Path, round_id: str) -> str | None:
    """Which interrupted action, if any, can still be resumed in this checkout?"""
    receipt = read_json(root / LOCAL / round_id / "transition.json", None)
    if not receipt:
        return None
    try:
        _check_receipt(active(root, round_id), receipt, _working_tree(root))
    except ScrivError:
        return None
    return receipt["step"]


def _retry(rv: Review, step: str, snapshot: dict) -> None:
    receipt = read_json(_transition_file(rv), None)
    if not receipt or receipt["step"] != step:
        raise ScrivError(f"This round is already {rv.status}. There is no interrupted {step} to retry.")
    _check_receipt(rv, receipt, snapshot["tree"])
    _finish_record(rv, receipt)


def return_round(root: Path, push: bool = True, statement: str | None = None, agent: str | None = None, *,
                 confirmation: str | None = None) -> dict:
    """Return a round, or finish publishing one already returned. From a round
    the authors have responded to, send it back to them."""
    with transaction(root):
        rv = active(root)
        snapshot = _confirm(rv, "return", confirmation, push=push, statement=statement, agent=agent)
        if rv.status == "responded":
            require_turn(rv)
            if statement is not None:
                raise ScrivError("The statement was set when the round was first returned.")
            _refuse_signoff_edits(rv)
            _commit_work(root, f"scrivmark: contested changes for {rv.id}", snapshot)
            info = _hand_over(root, rv, "author", agent)
        elif rv.status == "returned":
            if statement is not None and statement.strip() != rv.rec["round"]["statement"]:
                raise ScrivError("This round is already returned; its statement can no longer change.")
            _retry(rv, "return", snapshot)
            if len(rv.rec["round"].get("handovers", [])) > 1:
                info = _handover_info(rv, "author")
            else:
                _seal_return(root, rv)
                info = {"round": rv.id, "returned": rv.rec["round"]["returned"], "changes": len(rv.rec["changes"]),
                        "threads": len(rv.rec["threads"]), "orphans": []}
            info["resumed"] = True
        else:
            info = _return_locked(rv, statement, agent, snapshot)
        result = (_publish_handover if info.get("to") else _publish_return)(root, info, push)
        if not result.get("pr_error"):
            _transition_file(rv).unlink()
        return result


def _return_locked(rv: Review, statement: str | None, agent: str | None, snapshot: dict) -> dict:
    root = rv.root
    if rv.status != "open":
        raise ScrivError(f"Round {rv.id} is {rv.status}, not open.")
    require_turn(rv)
    if statement is not None and not statement.strip():
        raise ScrivError("The statement needs some text.")
    left = drafts(rv)
    if left:
        raise ScrivError(f"{len(left)} draft comment(s) still need keeping or dropping before you return the round.")
    _commit_work(root, f"scrivmark: reviewer edits for {rv.id}", snapshot)
    returned = gitutil.rev(root, "HEAD")
    rv.rec["changes"] = catalogue(root, rv.ms, rv.rec["round"]["base"], returned)
    links.seal(rv.rec, root, returned)
    orphans = rebase_anchors(rv, returned)
    at = record.now()
    rv.rec["round"].update({"status": "returned", "returned": returned, "returned_at": at,
                           "integrated": rv.rec["round"]["base"],
                           "handovers": [{"to": "author", "at": at, "by": rv.rec["round"]["reviewer"]["initials"],
                                          **({"agent": agent} if agent else {})}]})
    if statement is not None:
        rv.rec["round"]["statement"] = statement.strip()
    archive_asks(rv)
    _record_transition(rv, "return", f"scrivmark: return review round {rv.id}")
    _seal_return(root, rv)
    return {"round": rv.id, "returned": returned, "changes": len(rv.rec["changes"]),
            "threads": len(rv.rec["threads"]), "orphans": orphans, "pushed": False, "pr": False}


def _seal_return(root: Path, rv: Review) -> None:
    """Ensure both immutable snapshot tags name exactly the recorded commits."""
    for which in ("base", "returned"):
        tag, sha = TAG.format(id=rv.id, which=which), rv.rec["round"][which]
        if gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/tags/{tag}"):
            if gitutil.rev(root, tag) != sha:
                raise ScrivError(f"Tag {tag} points at another commit than this round records ({sha[:10]}); "
                                 "check it with git before returning again.")
        else:
            gitutil.git(root, "tag", tag, sha)


def respond(root: Path, push: bool = True, agent: str | None = None, *, confirmation: str | None = None) -> dict:
    """The authors hand the round back to the reviewer to sign off: every
    change decided, their replies made, their own edits committed."""
    with transaction(root):
        rv = active(root)
        if push and gitutil.has_remote(root):
            gitutil.git(root, "fetch", "-q", "origin")
        snapshot = _confirm(rv, "respond", confirmation, push=push, agent=agent)
        if rv.status == "responded":
            _retry(rv, "respond", snapshot)
            info = _handover_info(rv, "reviewer")
            info["resumed"] = True
        elif rv.status == "returned":
            require_turn(rv)
            _check_decisions(rv, closing=False)
            _commit_work(root, f"scrivmark: author responses for {rv.id}", snapshot)
            _check_candidate(rv, snapshot)
            info = _hand_over(root, rv, "reviewer", agent)
        else:
            raise ScrivError(f"Round {rv.id} is {rv.status}; the authors respond to a returned round.")
        result = _publish_handover(root, info, push)
        _transition_file(rv).unlink()
        return result


def _hand_over(root: Path, rv: Review, to: str, agent: str | None) -> dict:
    """Pass a returned round between the authors and the reviewer, recorded."""

    rnd = rv.rec["round"]
    by = rnd["author"]["initials"] if to == "reviewer" and rnd["author"] else rnd["reviewer"]["initials"]
    rnd.pop("signoff_integration", None)
    head = gitutil.rev(root, "HEAD")
    links.seal(rv.rec, root, head)
    rebase_anchors(rv, head, snapshots_only=True)
    at = record.now()
    hs = list(rnd.get("handovers") or ([{"to": "author", "at": rnd["returned_at"]}] if rnd.get("returned_at") else []))
    hs.append({"to": to, "at": at, "by": by, "commit": head, **({"agent": agent} if agent else {})})
    rnd.update({"status": "responded" if to == "reviewer" else "returned", "handovers": hs})
    if to == "reviewer":
        rnd["responded_at"] = at
    archive_asks(rv)
    _record_transition(rv, "respond" if to == "reviewer" else "return",
                       f"scrivmark: {rv.id} {'back to the reviewer' if to == 'reviewer' else 'back to the authors'}")
    return _handover_info(rv, to)


def _refuse_signoff_edits(rv: Review) -> None:
    edits = signoff_edits(rv)
    if edits:
        raise ScrivError("These files were edited during sign-off:\n  " + "\n  ".join(edits[:10]) +
                         "\nWhile you sign off the text is the authors', so these edits would reach them (or the "
                         "merge) untracked. Undo them (`git restore <file>`) and comment instead; an edit of your own "
                         "belongs in a new round.")


def _handover_info(rv: Review, to: str) -> dict:
    from .review import changes as list_changes

    cs = list_changes(rv)
    ts = threads(rv)
    return {"round": rv.id, "to": to, "turn": len(rv.rec["round"].get("handovers") or []),
            "decided": {k: sum(1 for c in cs if c["state"] == k) for k in ("accepted", "rejected", "superseded")},
            "pending": [c["id"] for c in cs if c["state"] == "pending"],
            "open_threads": [t["id"] for t in ts if t["status"] == "open"]}


def _verified_receipt(rv: Review) -> dict:
    receipt = read_json(_transition_file(rv), None)
    if not receipt or not receipt.get("commit"):
        raise ScrivError("Missing handover commit. Check the round before publishing.")
    _check_receipt(rv, receipt, _working_tree(rv.root))
    return receipt


def _push_review(rv: Review, receipt: dict, *, tags: bool = False) -> None:
    root = rv.root
    branch = f"{BRANCH_PREFIX}{rv.id}"
    refs = [f"{receipt['commit']}:refs/heads/{branch}"]
    if tags:
        refs.extend(f"{rv.rec['round'][w]}:refs/tags/{TAG.format(id=rv.id, which=w)}"
                    for w in ("base", "returned"))
    gitutil.git(root, "push", "-q", *(["--atomic"] if tags else []), "origin", *refs)
    _check_receipt(rv, receipt, _working_tree(root))
    if gitutil.ok(root, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{branch}"):
        gitutil.git(root, "branch", "-q", "--set-upstream-to", f"origin/{branch}", branch)


def _publish_handover(root: Path, info: dict, push: bool) -> dict:
    rv = active(root, info["round"])
    branch = f"{BRANCH_PREFIX}{rv.id}"
    out = dict(info, pushed=False, pr=False)
    if not (push and gitutil.has_remote(root)):
        return out
    _push_review(rv, _verified_receipt(rv))
    out["pushed"] = True
    if _gh() and _on_github(root) and _run(root, "gh", "pr", "view", branch):
        d = info["decided"]
        note = (f"Back to the reviewer: {d['accepted']} accepted, {d['rejected']} rejected, "
                f"{len(info['open_threads'])} comment thread(s) still open. `scrivmark open {rv.id}` to sign off."
                if info["to"] == "reviewer" else
                f"Back to the authors: {len(info['pending'])} change(s) to decide again, "
                f"{len(info['open_threads'])} comment thread(s) open. `scrivmark open {rv.id}` to continue.")
        out["pr"] = _run(root, "gh", "pr", "comment", branch, "--body", note)
    return out


def _run(root: Path, *cmd: str) -> bool:
    return subprocess.run(list(cmd), cwd=root, capture_output=True).returncode == 0


def _publish_return(root: Path, info: dict, push: bool) -> dict:
    rv = active(root, info["round"])
    branch = f"{BRANCH_PREFIX}{rv.id}"
    out = dict(info, pushed=False, pr=False, pr_error=None)
    if not (push and gitutil.has_remote(root)):
        return out
    _push_review(rv, _verified_receipt(rv), tags=True)
    out["pushed"] = True
    if _gh() and _on_github(root):
        body = (
            f"{rv.rec['round']['statement']}\n\n"
            f"{len(rv.rec['changes'])} changes and {len(rv.rec['threads'])} comments.\n\n"
            f"To work through them:\n\n```bash\nscrivmark open {rv.id}\n```\n"
        )
        if _run(root, "gh", "pr", "view", branch):
            _run(root, "gh", "pr", "ready", branch)
            out["pr"] = _run(root, "gh", "pr", "edit", branch, "--body", body)
        else:
            out["pr"] = _run(root, "gh", "pr", "create", "--base", rv.rec["round"]["author_branch"], "--head",
                             branch, "--title", f"Review round {rv.id}", "--body", body)
        if not out["pr"]:
            out["pr_error"] = "The branch is pushed, but the pull request could not be created or updated; run `scrivmark return` again, or open it on GitHub."
    return out


def branch_status(root: Path, branch: str) -> dict:
    """Local and last-fetched tips. This does not assert origin is still at that tip."""
    refs = [f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"]
    tips = dict(line.split(" ", 1) for line in gitutil.git(
        root, "for-each-ref", "--format=%(refname) %(objectname)", *refs).splitlines())
    local, remote = (tips.get(ref) for ref in refs)
    if local is None:
        state = "remote-only" if remote else "missing"
    elif not remote:
        state = "local-only"
    elif remote == local:
        state = "current"
    elif gitutil.ok(root, "merge-base", "--is-ancestor", local, remote):
        state = "behind"
    elif gitutil.ok(root, "merge-base", "--is-ancestor", remote, local):
        state = "ahead"
    else:
        state = "diverged"
    return {"branch": branch, "local": local, "remote": remote, "state": state}


def _author_tip(root: Path, branch: str) -> str:
    refs = branch_status(root, branch)
    if not refs["local"]:
        raise ScrivError(f"Author branch {branch} does not exist locally. Fetch and open this round again.")
    if refs["state"] == "diverged":
        raise ScrivError(f"{branch} and origin/{branch} have diverged. Reconcile the author branch with git first.")
    return refs["remote"] if refs["state"] == "behind" else refs["local"]


def _contains(root: Path, tip: str | None, commit: str | None) -> bool:
    return bool(tip and commit and gitutil.ok(root, "merge-base", "--is-ancestor", commit, tip))


def needs_integration(rv: Review, tip: str | None, head: str = "HEAD") -> bool:
    return bool(tip and rv.status in ("returned", "responded")
                and (tip != rv.rec["round"]["integrated"] or not _contains(rv.root, head, tip)))


def _check_candidate(rv: Review, snapshot: dict) -> str:
    root, rnd = rv.root, rv.rec["round"]
    tip, head = _author_tip(root, rnd["author_branch"]), gitutil.rev(root, "HEAD")
    if (tip != snapshot["target_commit"] or tip != rnd["integrated"] or not _contains(root, head, tip)
            or gitutil.git(root, "rev-parse", f"{head}^{{tree}}").strip() != snapshot["candidate_tree"]):
        raise StaleRevision("The candidate or author branch changed. Preview the round again.")
    return head


def integrate_round(root: Path, *, confirmation: str | None = None) -> dict:
    """Checkpoint the inspected work and bring the selected author tip into this round only."""
    with transaction(root):
        rv = active(root)
        if rv.status not in ("returned", "responded"):
            raise ScrivError("Only a returned round or one awaiting sign-off can bring in author changes.")
        require_turn(rv)
        if not confirmation:
            raise ScrivError("Inspect `scrivmark integrate --dry-run`, then use `--confirm TOKEN`.")
        if gitutil.has_remote(root):
            gitutil.git(root, "fetch", "-q", "origin")
        snapshot = _confirm(rv, "integrate", confirmation, push=False)
        if rv.status == "responded":
            _refuse_signoff_edits(rv)
        _commit_work(root, f"scrivmark: checkpoint before integrating author work for {rv.id}", snapshot)
        info = _integrate(rv, snapshot["target_commit"])
        return {"round": rv.id, "target_commit": snapshot["target_commit"], "head": gitutil.rev(root, "HEAD"),
                **info}


def _integrate(rv: Review, expect_tip: str) -> dict:
    """Bring in the author branch if it has moved (merging it, or noting a merge
    already completed by hand), then clear decisions on accepted changes that
    the merge disturbed."""
    rnd = rv.rec["round"]
    tip = _author_tip(rv.root, rnd["author_branch"])
    if tip != expect_tip:
        raise StaleRevision("The author branch moved after preflight. Check the round again.")
    merged = False
    previous = gitutil.rev(rv.root, "HEAD")
    if not _contains(rv.root, previous, tip):
        if rv.status == "responded" and not gitutil.ok(rv.root, "merge-tree", "--write-tree", "HEAD", tip):
            raise ScrivError("The author branch cannot merge cleanly during sign-off. Return the round so "
                             "the authors can resolve the changes.")
        proc = subprocess.run(["git", "merge", "--no-edit", "-q", tip], cwd=rv.root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ScrivError(
                f"Merging {rnd['author_branch']} into the round hit conflicts. Resolve them in the source, "
                f"commit, then preview `scrivmark integrate --dry-run` again.\n{proc.stdout}{proc.stderr}"
            )
        merged = True
    else:
        # A manually resolved conflict has already changed HEAD. The first
        # parent of that merge still shows exactly what the reviewer accepted.
        history = gitutil.git(rv.root, "log", "--first-parent", "--merges", "--format=%P",
                              f"{rnd['integrated']}..HEAD", "--")
        previous = next((ps[0] for ps in map(str.split, history.splitlines()) if tip in ps[1:]), None)
    if not _contains(rv.root, "HEAD", tip):
        raise ScrivError("The author commit is missing from the merge. Inspect the review branch before continuing.")
    rv.reload()
    invalidated = _invalidate_merged(rv, previous, tip)
    rv.rec["round"]["integrated"] = tip
    if rv.status == "responded" and merged:
        rv.rec["round"]["signoff_integration"] = gitutil.rev(rv.root, "HEAD")
    record.save(rv.root, rv.rec)
    _commit(rv.root, f"scrivmark: record integrated author branch for {rv.id}", [rv.record_rel])
    return {"merged": merged, "invalidated": invalidated}


def _invalidate_merged(rv: Review, previous: str | None, tip: str) -> list[str]:
    """Keep an existing author rewrite separate from changes introduced in a merge."""
    from .outcomes import _entries

    accepted = [c for c in rv.rec["changes"] if c["decision"] == "accepted"]
    if not accepted:
        return []
    texts = {c["file"] for c in rv.rec["changes"] if c["type"] != "file"}
    files = {p for c in accepted if c["type"] == "file" for p in (c["file"], c.get("old_file")) if p}
    old = review.targets(rv, {p:gitutil.show(rv.root, previous, p) for p in texts}) if previous else {}
    new = review.targets(rv)
    here = _entries(rv.root, gitutil.rev(rv.root, "HEAD"), files)
    earlier = _entries(rv.root, previous or rv.rec["round"]["returned"], files)
    returned = _entries(rv.root, rv.rec["round"]["returned"], files)
    invalidated = []
    for c in accepted:
        key = c["id"]
        if c["type"] == "file":
            names = (c["file"], c.get("old_file") or c["file"])
            lost = (all(earlier.get(p) == returned.get(p) for p in names)
                    and any(here.get(p) != returned.get(p) for p in names))
        else:
            lost = (new[key]["state"] == "gone" and (not old or old[key]["state"] != "gone"))
        if lost:
            was = {k: c[k] for k in ("decision", "by", "at", "agent", "because") if c.get(k)}
            c.setdefault("invalidated", []).append({"integrated":tip, "was":was})
            undecide(c)
            invalidated.append(key)
    return invalidated


def open_round(root: Path, round_id: str, claim: bool = False) -> dict:
    """Check out a round, up to date with origin. The side whose turn it is
    takes it up (the first author to open a returned round is recorded as its
    author, and newer author-branch work is flagged); the other side only
    looks, and nothing is committed. `claim` takes the authors' part even as
    the reviewer, for one person playing both sides."""
    with transaction(root):
        return _open_round(root, round_id, claim)


def _open_round(root: Path, round_id: str, claim: bool) -> dict:
    branch = f"{BRANCH_PREFIX}{round_id}"
    if gitutil.has_remote(root):
        gitutil.git(root, "fetch", "-q", "--tags", "origin")
    if gitutil.current_branch(root) != branch:
        _require_clean(root, "open a round")
        _yield_config(root, branch if gitutil.ok(root, "rev-parse", "--verify", f"refs/heads/{branch}")
                      else f"origin/{branch}")
        if gitutil.ok(root, "rev-parse", "--verify", f"refs/heads/{branch}"):
            gitutil.git(root, "checkout", "-q", branch)
        elif gitutil.ok(root, "rev-parse", "--verify", f"origin/{branch}"):
            gitutil.git(root, "checkout", "-q", "-b", branch, "--track", f"origin/{branch}")
        else:
            raise ScrivError(f"No round {round_id} here or on origin.")
    remote = f"origin/{branch}"
    if gitutil.has_remote(root) and gitutil.ok(root, "rev-parse", "--verify", remote) \
            and not gitutil.ok(root, "merge-base", "--is-ancestor", remote, "HEAD"):
        _require_clean(root, "update the round from origin")
        proc = subprocess.run(["git", "merge", "-q", "--ff-only", remote], cwd=root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ScrivError(f"The round here and on origin have diverged; settle it with git first.\n{proc.stderr}")
    rv = active(root)
    target = rv.rec["round"]["author_branch"]
    if branch_status(root, target)["state"] == "remote-only":
        gitutil.git(root, "branch", "-q", "--track", target, f"refs/remotes/origin/{target}")
    result = {"round": rv.id, "status": rv.status, "needs_integration": False,
              "waiting": review.other_side(rv.rec, review.me(root)) and not claim}
    if rv.status == "returned" and not result["waiting"]:
        if rv.rec["round"]["author"] is None:
            _require_clean(root, "take up the round as its author")
            me = config.identity(root)
            rv.rec["round"]["author"] = {"name": me.name, "initials": me.initials}
            record.save(root, rv.rec)
            _commit(root, f"scrivmark: {me.initials} opens review round {rv.id}", [rv.record_rel])
    if rv.status in ("returned", "responded") and not result["waiting"]:
        refs = branch_status(root, target)
        tip = refs["remote"] if refs["state"] == "behind" else refs["local"]
        result["needs_integration"] = needs_integration(rv, tip)
    return result


def close_round(root: Path, force: bool = False, push: bool = True, round_id: str | None = None, *,
                confirmation: str | None = None) -> dict:
    """Close a returned round and merge it. Rerun after any failure, from the
    round branch or (naming the round) from the author branch, to finish."""
    with transaction(root):
        rv = active(root, round_id)
        if rv.status in ("returned", "responded"):
            require_turn(rv)
            if rv.status == "responded":
                _refuse_signoff_edits(rv)
            _check_decisions(rv, closing=True, force=force)
        elif rv.status != "closed":
            raise ScrivError(f"Round {rv.id} is {rv.status}; only a returned round can be closed.")
        if push and gitutil.has_remote(root):
            gitutil.git(root, "fetch", "-q", "origin")
        snapshot = _confirm(rv, "close", confirmation, push=push, force=force)
        if rv.status == "closed":
            _retry(rv, "close", snapshot)
            info = {"round": rv.id, "forced": bool(rv.rec["round"].get("forced")), "invalidated": [], "resumed": True}
        else:
            info = _close_record(root, rv, force, snapshot)
        info["merged_into"] = _merge_closed(root, rv, push)
        info["closure"] = closure_status(root, rv.rec)
        info["decisions"] = {k: sum(1 for c in rv.rec["changes"] if c["decision"] == k)
                             for k in ("accepted", "rejected", "superseded")}
        _transition_file(rv).unlink()
        return info


def _check_decisions(rv: Review, *, closing: bool, force: bool = False) -> tuple[list[dict], bool]:
    cs = review.changes(rv)
    pending = [c["id"] for c in cs if c["state"] == "pending"]
    open_threads = [t["id"] for t in rv.rec["threads"] if closing and t["status"] == "open"]
    if (pending or open_threads) and not force:
        parts = []
        if pending:
            parts.append(f"{len(pending)} change(s) still need accepting or rejecting: {', '.join(pending)}")
        if open_threads:
            parts.append(f"{len(open_threads)} comment thread(s) are still open: {', '.join(open_threads)}")
        if not closing:
            raise ScrivError("\n".join(parts))
        raise ScrivError("Not ready to close.\n" + "\n".join(parts) + "\nUse --force to close anyway (recorded).")
    return cs, bool(pending or open_threads)


def _close_record(root: Path, rv: Review, force: bool, snapshot: dict) -> dict:
    label = "author responses" if rv.status == "returned" else "contested changes"
    _commit_work(root, f"scrivmark: {label} for {rv.id}", snapshot)
    source = _check_candidate(rv, snapshot)
    cs, forced = _check_decisions(rv, closing=True, force=force)
    for c, live in zip(rv.rec["changes"], cs):
        if not c["decision"] and live["state"] == "superseded":
            c["decision"] = "superseded"
    rv.rec["round"].update({"status": "closed", "closed": record.now(), "closed_source": source})
    if forced:
        rv.rec["round"]["forced"] = True
    links.seal(rv.rec, root, source)
    rebase_anchors(rv, source, snapshots_only=True)
    archive_asks(rv)
    _record_transition(rv, "close", f"scrivmark: close review round {rv.id}", closing=snapshot)
    return {"round": rv.id, "forced": bool(rv.rec["round"].get("forced")), "invalidated": []}


def closure_status(root: Path, rec: dict) -> dict:
    """Find the sealed record and the first target revision containing it, even after branch deletion."""
    rnd = rec["round"]
    source, rid = rnd.get("closed_source"), rnd["id"]
    out = {"status": "unverified", "label": "Closure unverified", "closed_source": source,
           "closed_commit": None, "merge_commit": None, "merge_paths": [], "later_paths": []}
    if (rnd["status"] != "closed" or not source or not gitutil.SHA.fullmatch(source)
            or not gitutil.ok(root, "cat-file", "-e", f"{source}^{{commit}}")):
        return out
    target = branch_status(root, rnd["author_branch"])
    branch = branch_status(root, f"{BRANCH_PREFIX}{rid}")
    tips = {refs[side] for refs in (branch, target) for side in ("local", "remote") if refs[side]}
    if not tips:
        return out
    history = gitutil.git(root, "rev-list", "--parents", "--ancestry-path", "--topo-order", "--reverse",
                          f"^{source}", *tips, "--")
    parents = {node: ps for node, *ps in (line.split() for line in history.splitlines())}
    rel = f"{record.REVIEWS}/{rid}.json"
    matches = [node for node, ps in parents.items() if ps == [source]
               and _changed_paths(root, source, node) == [rel] and gitutil.show(root, node, rel) == record.dumps(rec)]
    if len(matches) != 1:
        return out
    sealed = matches[0]
    out.update(closed_commit=sealed, status="closed_local", label="Closed locally")
    contains = {sealed}
    for node, ps in parents.items():
        if contains.intersection(ps):
            contains.add(node)
    if target["remote"] in contains and gitutil.has_remote(root):
        tip = target["remote"]
        out.update(status="confirmed_origin", label="Confirmed on origin")
    elif target["local"] in contains:
        tip = target["local"]
        out.update(status="merged_local", label="Merged locally")
    else:
        receipt = read_json(root / LOCAL / rid / "transition.json", {})
        if receipt.get("commit") == sealed and receipt.get("submitted"):
            out.update(status="awaiting_remote_merge", label="Awaiting remote merge")
        return out
    merge = tip
    while parents[merge][0] in contains:
        merge = parents[merge][0]
    out.update(merge_commit=merge, target_tip=tip, basis="last_fetched" if out["status"] == "confirmed_origin" else "local",
               merge_paths=[p for p in _changed_paths(root, sealed, merge) if p != rel],
               later_paths=[p for p in _changed_paths(root, merge, tip) if p != rel])
    return out


def _merge_pr(rv: Review, receipt: dict) -> bool:
    root, branch = rv.root, f"{BRANCH_PREFIX}{rv.id}"
    target, head = rv.rec["round"]["author_branch"], receipt["commit"]
    proc = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                           "number,baseRefName,headRefName,headRefOid,isCrossRepository"],
                          cwd=root, capture_output=True, text=True)
    if proc.returncode:
        raise ScrivError(f"Cannot verify the GitHub pull request. Retry closing after checking GitHub.\n{proc.stderr}")
    try:
        matches = json.loads(proc.stdout)
    except ValueError:
        raise ScrivError("Cannot verify the GitHub pull request. Check GitHub and retry closing.") from None
    if matches == [] and not receipt.get("pr"):
        return False
    pr = matches[0] if isinstance(matches, list) and len(matches) == 1 else {}
    if (not isinstance(pr, dict) or not isinstance(pr.get("number"), int)
            or pr.get("isCrossRepository") is not False or pr.get("baseRefName") != target
            or pr.get("headRefName") != branch or pr.get("headRefOid") != head
            or receipt.get("pr", pr["number"]) != pr["number"]):
        raise ScrivError(f"Expected one open GitHub pull request from {branch} at {head[:10]} into {target}. "
                         "Check the pull request and retry closing.")
    receipt["pr"] = pr["number"]
    atomic_write(_transition_file(rv), json.dumps(receipt))
    number = str(pr["number"])
    _run(root, "gh", "pr", "ready", number)
    proc = subprocess.run(["gh", "pr", "merge", number, "--merge", "--match-head-commit", head],
                          cwd=root, capture_output=True, text=True)
    if proc.returncode:
        raise ScrivError(f"GitHub refused the merge. Fix the cause, then run `scrivmark close` again.\n{proc.stderr}")
    receipt["submitted"] = True
    atomic_write(_transition_file(rv), json.dumps(receipt))
    return True


def _finish_remote_merge(rv: Review, receipt: dict) -> None:
    root, target = rv.root, rv.rec["round"]["author_branch"]
    remote_ref = f"refs/remotes/origin/{target}"
    gitutil.git(root, "fetch", "-q", "origin", f"refs/heads/{target}:{remote_ref}")
    tip = gitutil.rev(root, remote_ref)
    if not gitutil.ok(root, "merge-base", "--is-ancestor", receipt["commit"], tip):
        raise ScrivError(f"origin/{target} does not yet contain the closed round. The merge may be queued. "
                         "Check GitHub and retry `scrivmark close` when the merge is complete.")
    if not gitutil.ok(root, "merge-base", "--is-ancestor", f"refs/heads/{target}", tip):
        raise ScrivError(f"Cannot fast-forward {target} to the published merge. Reconcile the branches first.")
    _check_receipt(rv, receipt, _working_tree(root))
    receipt["merged"] = tip
    receipt["published"] = True
    atomic_write(_transition_file(rv), json.dumps(receipt))
    gitutil.git(root, "checkout", "-q", target)
    gitutil.git(root, "merge", "-q", "--ff-only", tip)


def _merge_closed(root: Path, rv: Review, push: bool) -> str:
    """Merge a closed round into its author branch and publish it. Each step
    checks whether it has already happened, so a rerun finishes the job."""
    target = rv.rec["round"]["author_branch"]
    receipt = _verified_receipt(rv)
    head = receipt["commit"]
    target_ref = f"refs/heads/{target}"
    remote = push and gitutil.has_remote(root)
    if remote:
        gitutil.git(root, "fetch", "-q", "origin")
    refs = branch_status(root, target)
    if remote and _contains(root, refs["remote"], head):
        _finish_remote_merge(rv, receipt)
        return target
    if reconcile := _reconciliation(rv, receipt, refs, publishing=remote):
        raise ScrivError(reconcile["text"])
    if receipt.get("submitted"):
        raise ScrivError("Awaiting remote merge. Check GitHub and retry close once it completes.")
    if not _contains(root, refs["local"], head):
        if not _contains(root, head, _author_tip(root, target)):
            raise ScrivError(f"{target} is no longer part of the sealed review. Review the new target separately.")
        if remote:
            _push_review(rv, receipt)
            if _gh() and _on_github(root) and _merge_pr(rv, receipt):
                _finish_remote_merge(rv, receipt)
                return target
        if receipt.get("pr"):
            raise ScrivError("A pull request is pending. Verify its merge on GitHub before retrying close.")
        if gitutil.rev(root, target_ref) != refs["local"]:
            raise StaleRevision("The author branch moved. Inspect the updated target before finishing close.")
        gitutil.git(root, "checkout", "-q", target)
        gitutil.git(root, "merge", "-q", "--no-ff", head, "-m", f"Merge review round {rv.id}")
        merged = gitutil.rev(root, target_ref)
        if (gitutil.git(root, "rev-parse", f"{merged}^{{tree}}").strip() != receipt["tree"]
                or gitutil.git(root, "show", "-s", "--format=%P", merged).strip() != f"{refs['local']} {head}"):
            raise ScrivError("The local merge differs from the sealed review. Inspect the merge before publishing.")
        receipt["merged"] = merged
    elif gitutil.current_branch(root) != target:
        gitutil.git(root, "checkout", "-q", target)
    if remote:
        _check_receipt(rv, receipt, _working_tree(root))
        atomic_write(_transition_file(rv), json.dumps(receipt))
        proc = subprocess.run(["git", "push", "-q", "origin", f"{receipt['merged']}:{target_ref}"],
                              cwd=root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise ScrivError(f"Merged locally, but pushing {target} failed. Fix the cause, then run "
                             f"`scrivmark close {rv.id}` again.\n{proc.stderr}")
        _check_receipt(rv, receipt, _working_tree(root))
    return target


def list_rounds(root: Path) -> list[dict]:
    out = []
    for p in sorted((root / record.REVIEWS).glob("*.json")):
        try:
            rec = record.load(root, p.stem)
            out.append({"id": rec["round"]["id"], "status": rec["round"]["status"], "where": "this branch"})
        except ScrivError:
            continue
    seen = {r["id"] for r in out}
    for line in gitutil.git(root, "branch", "-a", "--format=%(refname:short)").splitlines():
        name = line.split("/", 1)[1] if line.startswith("origin/") else line
        if name.startswith(BRANCH_PREFIX) and name[len(BRANCH_PREFIX):] not in seen:
            rid = name[len(BRANCH_PREFIX):]
            rec_text = gitutil.show(root, line, f"{record.REVIEWS}/{rid}.json")
            status = "unknown"
            if rec_text:
                import json
                status = json.loads(rec_text)["round"]["status"]
            out.append({"id": rid, "status": status, "where": line})
            seen.add(rid)
    return out


def branches(root: Path) -> list[str]:
    """Local non-review branches that a new review round can start from."""
    all_b = gitutil.git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
    return [b for b in all_b if b and not b.startswith(BRANCH_PREFIX)]


def checkout_branch(root: Path, branch: str) -> dict:
    """Switch to a local non-review branch cleanly (refuses with uncommitted work)."""
    with transaction(root):
        return _checkout_branch(root, branch)


def _checkout_branch(root: Path, branch: str) -> dict:
    if branch.startswith(BRANCH_PREFIX) or not gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"):
        raise ScrivError(f"{branch!r} is not a local author branch.")
    cur = gitutil.current_branch(root)
    if cur == branch:
        return {"branch": branch, "switched": False}
    _require_clean(root, f"switch to {branch}")
    tip = gitutil.rev(root, "HEAD")
    gitutil.git(root, "checkout", "-q", branch)
    if cur.startswith(BRANCH_PREFIX):
        _restore_config(root, tip)
    return {"branch": branch, "switched": True}


def fetch_round(root: Path) -> dict:
    """Fetch, fast-forward a clean current branch, and report the separate author tip."""
    with transaction(root):
        if not gitutil.has_remote(root):
            return {"fetched": False, "updated": False, "message": "No git remote named origin is configured."}
        gitutil.git(root, "fetch", "-q", "--tags", "origin")
        cur = gitutil.current_branch(root)
        refs = branch_status(root, cur)
        updated = refs["state"] == "behind"
        if updated:
            _require_clean(root, "pull updates from origin")
            gitutil.git(root, "merge", "-q", "--ff-only", refs["remote"])
            refs = branch_status(root, cur)
        message = f"Fast-forwarded {cur}." if updated else f"Fetched from origin. {cur} is {refs['state']}."
        author = None
        if cur.startswith(BRANCH_PREFIX):
            author = branch_status(root, active(root).rec["round"]["author_branch"])
            message += f" Author branch {author['branch']} is {author['state']}."
        if "diverged" in (refs["state"], (author or {}).get("state")):
            message += " Reconcile the divergent branches with git."
        return {"fetched": True, "updated": updated, "current": refs, "author": author, "message": message}


# ---------------------------------------------------------------- preview


def _check(kind: str, ok: bool, text: str, **extra) -> dict:
    return {"kind": kind, "ok": ok, "text": text, **extra}


def _index_trees(root: Path, record_change: tuple[str, str] | None = None) -> tuple[str, str]:
    """Original and prospective trees, built in a throwaway copy of the index."""
    import os
    import tempfile

    real = Path(gitutil.git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    with tempfile.TemporaryDirectory() as tmp:
        idx = Path(tmp) / "index"
        env = dict(os.environ, GIT_INDEX_FILE=str(idx))

        def run(*args: str) -> str:
            proc = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, env=env)
            if proc.returncode != 0:
                raise ScrivError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
            return proc.stdout.strip()

        if real.exists() and record_change is None:
            # Git rehashes same-size files as new as the index. A fresh mtime
            # on the copy (or from write-tree) can hide a same-second edit.
            shutil.copy2(real, idx)
            stamp = idx.stat()
            before = run("write-tree")
            os.utime(idx, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        else:
            run("read-tree", "HEAD")
            before = run("write-tree")
        if record_change:
            path, blob = record_change
            run("update-index", "--cacheinfo", "100644", blob, path)
        else:
            run("add", "-u")
        return before, run("write-tree")


def _working_tree(root: Path) -> str:
    return _index_trees(root)[1]


def _changed_paths(root: Path, before: str, after: str) -> list[str]:
    if before == after:
        return []
    return gitutil._nul(gitutil.git(root, "diff", "--name-only", "--no-renames", "-z", before, after, "--"))


def _reconciliation(rv: Review, receipt: dict, target: dict, *, publishing: bool) -> dict | None:
    """A changed base can finish an existing close only if it already contains the sealed commit."""
    sealed = receipt.get("commit")
    base = rv.rec["round"]["integrated"]
    if _contains(rv.root, target["remote"], sealed):
        return None
    for side in ("remote", "local"):
        tip = target[side]
        if not tip or tip in (receipt.get("target_" + side), base, receipt.get("merged")):
            continue
        local_merge = side == "local" and _contains(rv.root, tip, sealed)
        if local_merge and not publishing:
            continue
        source = sealed or receipt["source"]
        remedy = ("The local branch already contains the closed review. Check and publish that branch separately, "
                  "then retry close." if local_merge else
                  "Reconcile in a separate branch, keeping the sealed review unchanged. "
                  "Retry close after the author branch contains the sealed commit.")
        return {"sealed": source, "target": tip, "previous_target": base,
                "paths": [p for p in _changed_paths(rv.root, source, tip) if p != rv.record_rel],
                "text": f"{target['branch']} moved after closure. The round and its receipt are preserved. "
                        f"Review the difference with `scrivmark compare {source} {tip}`. "
                        + remedy}
    return None


def _snapshot(rv: Review, step: str, *, push: bool = True, force: bool = False,
              statement: str | None = None, agent: str | None = None) -> dict:
    root = rv.root
    rnd = rv.rec["round"]
    head = gitutil.rev(root, "HEAD")
    index, tree = _index_trees(root)
    paths = _changed_paths(root, head, tree)
    partial = set(_changed_paths(root, head, index)) & set(_changed_paths(root, index, tree))
    covered = {*rv.watched(), rv.ms.csl}
    target_branch = rnd["author_branch"]
    target = branch_status(root, target_branch)
    tip = target["remote"] if target["state"] == "behind" else target["local"]
    integrated = rnd.get("integrated") or rnd["base"]
    hs = review.handovers(rv.rec)
    last = hs[-1].get("commit") if len(hs) > 1 else rnd.get("returned") or rnd["base"]
    moved = needs_integration(rv, tip, head)
    candidate = (tree if tip and rv.status in ("returned", "responded") and not moved
                 and target["state"] != "diverged" else None)
    receipt = read_json(_transition_file(rv), {}) if rv.status == "closed" else {}
    if receipt and not receipt.get("merged") and gitutil.current_branch(root) == target_branch:
        _check_receipt(rv, receipt, tree)
    publishing = step not in ("abandon", "integrate") and push and gitutil.has_remote(root)
    reconcile = _reconciliation(rv, receipt, target, publishing=publishing) if receipt else None
    history_only = []
    if rv.status != "closed" and step != "abandon":
        baseline = last or rnd["base"]
        managed = {rv.record_rel, config.CONFIG, ".gitignore"}
        committed = set(_changed_paths(root, baseline, head)) - managed
        if committed and integrated != baseline:
            committed.intersection_update(_changed_paths(root, integrated, head))
        # Even files reverted before handover travel with the branch's history.
        history = gitutil.git(root, "log", "--format=", "--name-only", "--no-renames", "-z",
                              head, "--not", baseline, integrated, "--")
        touched = set(gitutil._nul(history)) - managed
        history_only = sorted(touched - committed - set(paths))
        paths = sorted(committed.union(paths, touched))
    target_paths = (_changed_paths(root, integrated, reconcile["target"]) if reconcile else
                    _changed_paths(root, integrated, tip)
                    if moved and step in ("respond", "close", "integrate") else [])
    review_branch = f"{BRANCH_PREFIX}{rv.id}"
    destination = target_branch if step in ("close", "abandon") else review_branch
    state = {"tree": tree, "head": head, "index": index, "paths": paths, "history_only": history_only,
             "last_content": last, "last_turn": len(hs), "integrated_commit": integrated,
             "recipient": {"respond": "reviewer", "return": "author", "close": "author"}.get(step),
             "needs_integration": moved, "candidate_tree": candidate, "reconciliation": reconcile,
             "target_local": target["local"], "target_remote": target["remote"],
             "destination": destination,
             "outside": sorted(set(paths) - covered), "partial": sorted(partial),
             "target_branch": target_branch, "target_commit": tip, "target_paths": target_paths,
             "target_status": target["state"]}
    current = gitutil.current_branch(root)
    if rv.status != "closed" and current != review_branch:
        raise ScrivError(f"Open round {rv.id} before changing it.")
    remote = gitutil.git(root, "remote", "get-url", "--push", "origin").strip() if publishing else None
    if step == "integrate" and gitutil.has_remote(root):
        remote = gitutil.git(root, "remote", "get-url", "origin").strip()
    review_refs = branch_status(root, review_branch) if remote else {}
    state["review_status"] = review_refs.get("state")
    state["link_problems"] = (links.seal(rv.rec, root, tree, inspect=True)
                              if step in ("return", "respond", "close") and rv.status != "closed" else [])
    state["rev"] = rv.rev()
    state["pending_write"] = (root / LOCAL / "_" / "intent.json").is_file()
    identity = [str(root.resolve()), rv.id, review.me(root), current,
                step, state, target, review_refs, remote, force if step in ("close", "abandon") else False,
                rnd["statement"] if statement is None else statement.strip(), agent]
    state["confirmation"] = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return state


def _constraints(snapshot: dict, step: str) -> list[dict]:
    issues = []
    for reason in snapshot.get("link_problems", []):
        issues.append(_check("evidence", False, reason))
    if snapshot["pending_write"]:
        issues.append(_check("recovery", False, "A local write is unfinished. Recover the save here or run `scrivmark recover`, then preview again."))
    if snapshot["partial"]:
        issues.append(_check("partial", False, "Staged and unstaged edits overlap. Finish staging or unstage "
                             f"these files before continuing: {_ids(snapshot['partial'])}"))
    if step in ("close", "respond", "abandon", "integrate") and snapshot["target_commit"] is None:
        issues.append(_check("target", False, f"Author branch {snapshot['target_branch']} is missing locally. "
                             "Fetch and reopen the round first."))
    if snapshot["reconciliation"]:
        issues.append(_check("reconciliation", False, snapshot["reconciliation"]["text"]))
    elif step in ("close", "respond", "integrate") and snapshot["target_status"] == "diverged":
        issues.append(_check("target", False, f"{snapshot['target_branch']} and its origin branch have diverged. "
                             "Reconcile them with git first."))
    elif step in ("respond", "close") and snapshot["needs_integration"]:
        issues.append(_check("integration", False, f"Bring in the changes from {snapshot['target_branch']} first. "
                             "Preview `scrivmark integrate --dry-run`, then review the result."))
    elif step == "integrate" and not snapshot["needs_integration"]:
        issues.append(_check("integration", False, "There are no new author changes to integrate."))
    private = [p for p in snapshot["paths"] if p.startswith(f"{LOCAL}/")]
    if private and step != "abandon":
        issues.append(_check("private", False, "Private review files are tracked in this round. Remove them "
                             f"from its unpublished history before continuing: {_ids(private)}"))
    if snapshot["review_status"] in ("behind", "diverged"):
        issues.append(_check("review", False, "The review on origin contains work missing here. "
                             "Fetch and reconcile the review before publishing."))
    return issues


def _confirm(rv: Review, step: str, confirmation: str | None, **options) -> dict:
    snapshot = _snapshot(rv, step, **options)
    if confirmation is not None and snapshot["confirmation"] != confirmation:
        raise StaleRevision("The round, files, target or options changed after preflight. Check the round again.")
    if issues := _constraints(snapshot, step):
        raise ScrivError(issues[0]["text"])
    if snapshot["outside"] and not confirmation:
        raise ScrivError(f"These paths are outside the manuscript: {_ids(snapshot['outside'])}. "
                         f"Inspect `scrivmark {step} --dry-run` and use --confirm with its confirmation "
                         "to include them, or set them aside.")
    return snapshot


def _publication(rv: Review, push: bool) -> dict:
    root, branch = rv.root, f"{BRANCH_PREFIX}{rv.id}"
    remote = gitutil.has_remote(root)
    on_github = remote and _on_github(root)
    pub = {"has_remote": bool(remote),
           "remote": gitutil.git(root, "remote", "get-url", "--push", "origin").strip() if remote and push else None,
           "branch": branch, "github": bool(on_github), "gh": _gh(), "pr": None}
    if push and on_github and pub["gh"]:
        try:
            pub["pr"] = subprocess.run(["gh", "pr", "view", branch], cwd=root, capture_output=True,
                                       timeout=20).returncode == 0
        except subprocess.TimeoutExpired:
            pub["pr"] = None
    return pub


def _stray(root: Path) -> list[str]:
    return [p for p in gitutil.untracked(root) if not is_managed(p)]


def _ids(xs: list[str]) -> str:
    return ", ".join(xs[:8]) + (f" and {len(xs) - 8} more" if len(xs) > 8 else "")


def preflight(root: Path, round_id: str | None = None, statement: str | None = None, push: bool = True,
              force: bool = False, step: str | None = None, agent: str | None = None) -> dict:
    """What the next transition of the round would do, with the options the
    command would be given. It changes no file, ref, tag or index; computing
    the change count may leave a few unreferenced git objects, which git
    prunes in its own time.

    Returns {"transition": "return"|"close"|None, "ready": bool, "round",
    "checks": [{kind, ok, text}], "blockers": [{kind, text, ...}],
    "notes": [...], "will": [...], ...} plus transition-specific fields."""
    rv = active(root, round_id)
    base = {"round": rv.id, "status": rv.status}
    retry = retry_step(root, rv.id)
    resuming = bool(retry and (step == retry or step is None))
    if rv.status == "closed" and not resuming:
        return {**base, "transition": None, "ready": False, "checks": [], "blockers": [],
                "notes": ["closed"], "will": [], "closure": closure_status(root, rv.rec)}
    action = step or (retry if resuming else "return" if rv.status == "open" else "close")
    snapshot = _snapshot(rv, action, push=push, force=force, statement=statement, agent=agent)
    if resuming:
        pub = _publication(rv, push)
        out = {"transition": retry, "checks": [], "notes": [], "publication": pub,
               "will": [f"Finish the interrupted {retry} with its original record and files",
                        f"Push to origin ({pub['remote']})" if pub["remote"] else "Nothing is pushed"]}
        if retry == "close":
            out["closure"] = closure_status(root, rv.rec)
            if out["closure"]["status"] in ("awaiting_remote_merge", "confirmed_origin"):
                out["will"] = ["Check origin for the sealed commit and fast-forward the local author branch "
                               "once the merge is confirmed"]
            elif snapshot["reconciliation"]:
                out["will"] = ["Leave both branches and the receipt intact until the target is reconciled"]
            out["decisions"] = {k: sum(c["decision"] == k for c in rv.rec["changes"])
                                for k in ("accepted", "rejected", "superseded")}
        if retry == "return" and statement is not None and statement.strip() != rv.rec["round"]["statement"]:
            out["checks"].append(_check("statement", False, "The statement is fixed on the returned round."))
    elif rv.status == "open" and step == "abandon":
        out = _preflight_abandon(root, rv, snapshot["tree"])
        if force:
            for c in out["checks"]:
                if not c["ok"] and c.get("forceable"):
                    c["ok"] = True
                    out["notes"].append(f"--force sets them aside anyway (tagged so git can recover them): {c['text']}")
    elif rv.status == "open":
        out = _preflight_return(root, rv, statement, push, agent, snapshot["tree"])
    elif step == "integrate":
        out = _preflight_integrate(rv, snapshot)
    elif rv.status == "returned" and step == "respond":
        out = _preflight_respond(root, rv, push)
    elif rv.status == "responded" and step == "return":
        out = _preflight_send_back(root, rv, push)
    else:
        out = _preflight_close(root, rv, push, snapshot)
        if force:
            for c in out["checks"]:
                if not c["ok"] and c.get("forceable"):
                    c["ok"] = True
                    out["notes"].append(f"--force closes anyway, and the record says so: {c['text']}")
    if step is not None and step != out["transition"]:
        out["checks"].append(_check("phase", False, f"Cannot {step} a {rv.status} round."))
    if not resuming and review.other_side(rv.rec, review.me(root)):
        out["checks"].insert(0, _check("turn", False, "It is the other side's turn; this is read-only for you"))
    out["checks"].extend(_constraints(snapshot, action))
    out["resumed"] = resuming
    out["asks"] = ([] if action in ("abandon", "integrate") else
                   rv.rec.get("asks", []) if resuming else review.answered_asks(rv))
    if any(a.get("alternative_to") for a in out["asks"]):
        out["notes"].append("The same Ask has different saved answers. Both will be included in the record.")
    if out["asks"]:
        out["notes"].append(f"{len(out['asks'])} answered Ask(s), including dismissed exchanges, "
                            "go into the review record.")
    if snapshot["outside"]:
        out["notes"].append("This includes changes outside the manuscript: " + ", ".join(snapshot["outside"]))
    if snapshot["history_only"]:
        out["notes"].append("These files changed only in intermediate commits and travel with the Git history: "
                            + ", ".join(snapshot["history_only"]))
    out["blockers"] = [{k: v for k, v in c.items() if k != "ok"} for c in out["checks"] if not c["ok"]]
    out["ready"] = not out["blockers"]
    from . import previews

    pf = {**base, **snapshot, **out}
    if action in ("return", "respond", "close"):
        who = {"return": "author", "respond": "reviewer"}.get(action)
        person = rv.rec["round"].get(who) if who else None
        audience = (f"For the {who}" + (f" · {person['name']}" if person else "")
                    if who else f"Full record on {rv.rec['round']['author_branch']}")
        if (pf.get("publication") or {}).get("remote"):
            audience += ". People with access to the published Git history can also read the record."
        else:
            audience += ". Saved locally. Anyone who later receives this Git history can read the record."
        pf["audience"] = audience
    pf["previews"] = previews.choices(pf)
    return pf


def _preflight_abandon(root: Path, rv: Review, tree: str) -> dict:
    rnd = rv.rec["round"]
    edited = sorted({e[1] for e in gitutil.name_status(root, rnd["base"], tree)
                     if not is_managed(e[1])})
    kept, left = len(rv.rec["threads"]), len(drafts(rv))
    checks = [
        _check("work", not (kept or edited),
               f"Round holds {kept} kept comment(s) and edits to {len(edited)} file(s)"
               if (kept or edited) else "No kept comments or manuscript edits",
               forceable=True, threads=kept, files=edited),
    ]
    if stray := _stray(root):
        checks.append(_check("untracked", False, f"Untracked files to set aside or add: {_ids(stray)}", files=stray))
    notes = []
    if left:
        notes.append(f"{left} pending agent draft(s) stay local if the round is recovered")
    if gitutil.ok(root, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{BRANCH_PREFIX}{rv.id}"):
        notes.append(f"origin/{BRANCH_PREFIX}{rv.id} exists on origin and will not be deleted automatically")
    will = [
        f"Commit current state and tag scrivmark/{rv.id}/abandoned (recoverable via git)",
        f"Switch back to {rnd['author_branch']} and delete local branch {BRANCH_PREFIX}{rv.id}",
    ]
    return {"transition": "abandon", "checks": checks, "notes": notes, "will": will,
            "threads": kept, "drafts": left, "files": edited}


def _preflight_return(root: Path, rv: Review, restated: str | None, push: bool,
                      agent: str | None, tree: str) -> dict:
    rnd = rv.rec["round"]
    ms = rv.ms
    checks, notes = [], []
    left = drafts(rv)
    ids = [d["id"] for d in left]
    checks.append(_check("drafts", not left,
                         f"{len(left)} draft comment(s) still to keep or drop: {_ids(ids)}" if left
                         else "No drafts waiting", count=len(left), ids=ids))
    stray = _stray(root)
    checks.append(_check("untracked", not stray,
                         f"{len(stray)} new file(s) not in git (`git add` or delete them): {_ids(stray)}" if stray
                         else "No stray untracked files", files=stray))
    statement = rnd["statement"] if restated is None else restated
    checks.append(_check("statement", bool(statement.strip()), "Statement is set" if statement.strip()
                         else "The statement is empty"))
    if unnamed := review.unnamed_agents(rv, statement, agent):
        notes.append(f"The statement does not name {', '.join(unnamed)}, who worked on this round. If it should, "
                     "add --statement '...' to restate it (it cannot change after the return)")
    entries = [e for e in gitutil.name_status(root, rnd["base"], tree) if not is_managed(e[1])]
    files = sorted({e[1] for e in entries})
    cs = catalogue(root, ms, rnd["base"], tree)
    ts = threads(rv)
    lost = [t["id"] for t in ts if t["where"]["state"] != "ok"]
    ambiguous = [t["id"] for t in ts if t["where"]["state"] != "ok" and t["where"].get("why") == "ambiguous"]
    if lost:
        notes.append(f"{len(lost)} comment(s) have lost their passage ({len(ambiguous)} ambiguous): {_ids(lost)}")
    if not cs:
        notes.append("No manuscript edits will be recorded")
    pub = _publication(rv, push)
    will = [f"Commit reviewer edits ({len(files)} file(s)) to {pub['branch']} and record {len(cs)} change(s), "
            f"{len(ts)} comment thread(s)",
            f"Tag scrivmark/{rv.id}/base and /returned"]
    if pub["remote"]:
        will.append(f"Push {pub['branch']} to origin ({pub['remote']})")
        if pub["github"] and pub["gh"]:
            will.append("Update the pull request" if pub["pr"] else "Open a pull request")
        elif pub["github"]:
            notes.append("`gh` is not installed, so no pull request will be made")
    else:
        will.append("Nothing is pushed" + (" (--no-push)" if not push else " (no remote)"))
    return {"transition": "return", "checks": checks, "notes": notes, "will": will,
            "files": files, "changes": len(cs), "threads": len(ts), "lost_comments": lost,
            "statement": statement, "publication": pub}


def _preflight_send_back(root: Path, rv: Review, push: bool = True) -> dict:
    from .review import changes as list_changes
    cs = list_changes(rv)
    pending = [c["id"] for c in cs if c["state"] == "pending"]
    open_threads = [t["id"] for t in threads(rv) if t["status"] == "open"]
    notes = []
    if pending:
        notes.append(f"{len(pending)} contested change(s) go back for the authors to decide again: {_ids(pending)}")
    if open_threads:
        notes.append(f"{len(open_threads)} comment thread(s) open: {_ids(open_threads)}")
    edits = signoff_edits(rv)
    checks = [_check("signoff_edits", not edits, f"{len(edits)} file(s) edited by hand during sign-off, which would "
                     f"reach the authors untracked (`git restore` them): {_ids(edits)}" if edits
                     else "No untracked edits", files=edits)]
    pub = _publication(rv, push)
    will = [f"Hand {pub['branch']} back to the authors",
            f"Push to origin ({pub['remote']}) and note it on the pull request" if pub["remote"]
            else "Nothing is pushed" + (" (--no-push)" if not push else " (no remote)")]
    return {"transition": "return", "checks": checks, "notes": notes, "will": will, "pending": pending,
            "open_threads": open_threads, "publication": pub}


def _preflight_integrate(rv: Review, snapshot: dict) -> dict:
    checks = []
    if stray := _stray(rv.root):
        checks.append(_check("untracked", False, f"New files to set aside or add: {_ids(stray)}", files=stray))
    if rv.status == "responded" and (edits := signoff_edits(rv)):
        checks.append(_check("signoff_edits", False, f"Untracked sign-off edits: {_ids(edits)}", files=edits))
    tip = snapshot["target_commit"]
    will = ["Fetch origin and recheck the preview"] if gitutil.has_remote(rv.root) else []
    if snapshot["needs_integration"]:
        will += ["Commit pending round work locally before merging",
                 f"Bring {snapshot['target_branch']} at {tip[:12]} into this review branch",
                 "Clear any accepted decisions disturbed by the merge. Review the updated round before handing it over."]
    return {"transition": "integrate", "checks": checks, "notes": ["Nothing is pushed or shared."], "will": will}


def _preflight_respond(root: Path, rv: Review, push: bool = True) -> dict:
    from .review import changes as list_changes
    cs = list_changes(rv)
    pending = [c["id"] for c in cs if c["state"] == "pending"]
    open_threads = [t["id"] for t in threads(rv) if t["status"] == "open"]
    stray = _stray(root)
    checks = [
        _check("pending", not pending, f"{len(pending)} change(s) still need accepting or rejecting: {_ids(pending)}"
               if pending else "Every change is decided", ids=pending),
        _check("untracked", not stray, f"{len(stray)} new file(s) not in git (`git add` or delete them): {_ids(stray)}"
               if stray else "No stray untracked files", files=stray),
    ]
    notes = []
    if open_threads:
        notes.append(f"{len(open_threads)} comment thread(s) will stay open for the reviewer: {_ids(open_threads)}")
    uncommitted = [p for p in gitutil.dirty_paths(root) if not is_managed(p)]
    if uncommitted:
        notes.append(f"{len(uncommitted)} uncommitted edit(s) will be committed as author responses")
    pub = _publication(rv, push)
    will = [f"Commit your edits as author responses on {pub['branch']}", "Hand the round to the reviewer to sign off"]
    will.append(f"Push to origin ({pub['remote']}) and note it on the pull request" if pub["remote"]
                else "Nothing is pushed" + (" (--no-push)" if not push else " (no remote)"))
    return {"transition": "respond", "checks": checks, "notes": notes, "will": will,
            "open_threads": open_threads, "publication": pub}


def _preflight_close(root: Path, rv: Review, push: bool, snapshot: dict) -> dict:
    rnd = rv.rec["round"]
    from .review import changes as list_changes
    checks, notes = [], []
    cs = list_changes(rv)
    pending = [c["id"] for c in cs if c["state"] == "pending"]
    open_threads = [t["id"] for t in threads(rv) if t["status"] == "open"]
    checks.append(_check("pending", not pending,
                         f"{len(pending)} change(s) still need accepting or rejecting: {_ids(pending)}" if pending
                         else "Every change is decided", ids=pending, forceable=True))
    checks.append(_check("open_threads", not open_threads,
                         f"{len(open_threads)} comment thread(s) still open: {_ids(open_threads)}" if open_threads
                         else "Every comment thread is settled", ids=open_threads, forceable=True))
    stray = _stray(root)
    checks.append(_check("untracked", not stray,
                         f"{len(stray)} new file(s) not in git (`git add` or delete them): {_ids(stray)}" if stray
                         else "No stray untracked files", files=stray))
    target = rnd["author_branch"]
    moved = snapshot["needs_integration"]
    if pending or open_threads:
        notes.append("`scrivmark close --force` closes anyway and records that it was forced")
    if rv.status == "returned":
        notes.append("Or hand it back to the reviewer to sign off: `scrivmark respond`"
                     + (f" (once {len(pending)} change(s) are decided)" if pending else ""))
    else:
        notes.append("You are signing off. Close it, or send it back to the authors with `scrivmark return`"
                     + (f" ({len(pending)} contested change(s) are theirs to decide again)" if pending else ""))
    decisions = {k: sum(1 for c in cs if c["state"] == k) for k in ("accepted", "rejected", "superseded")}
    if rv.status == "responded":
        edits = signoff_edits(rv)
        checks.append(_check("signoff_edits", not edits, f"{len(edits)} file(s) edited by hand during sign-off, "
                             f"which would be merged untracked (`git restore` them): {_ids(edits)}" if edits
                             else "No untracked edits", files=edits))
    else:
        uncommitted = [p for p in gitutil.dirty_paths(root) if not is_managed(p)]
        if uncommitted:
            notes.append(f"{len(uncommitted)} uncommitted edit(s) will be committed as author responses")
    pub = _publication(rv, push)
    will = ["Record the decisions and close the round",
            f"Merge {BRANCH_PREFIX}{rv.id} into {target}"]
    if pub["remote"]:
        will.append(f"Push to origin ({pub['remote']})" + (" and merge the pull request"
                    if pub["github"] and pub["gh"] and pub["pr"] else ""))
    else:
        will.append("Nothing is pushed" + (" (--no-push)" if not push else " (no remote)"))
    return {"transition": "close", "checks": checks, "notes": notes, "will": will,
            "decisions": decisions, "pending": pending, "open_threads": open_threads,
            "author_moved": moved, "merge_target": target,
            "push_target": f"origin/{target}" if pub["remote"] else None, "publication": pub}
