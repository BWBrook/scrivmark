"""Round and publication safety across real Git checkouts, using only a local bare origin."""

import json
import os
import subprocess

import pytest

from conftest import edit, git
from scrivmark import export, gitutil, review, rounds
from scrivmark.errors import ScrivError, StaleRevision


@pytest.fixture
def origin(repo, tmp_path):
    bare = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-qu", "origin", "main")
    return bare


def _clone(origin, name):
    checkout = origin.parent / name
    git(origin.parent, "clone", "-q", str(origin), str(checkout))
    return checkout


def _rejection(repo, monkeypatch, push=False):
    rv = rounds.start(repo)
    edit(repo, "proves that", "suggests that")
    rounds.return_round(repo, push=push)
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    author = _clone(repo.parent / "origin.git", "author") if push else repo
    rounds.open_round(author, rv.id)
    current = review.active(author)
    review.decide(current, "c1", "rejected", "AS")
    return current


def test_mistaken_retry_cannot_publish_only_the_rejection(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch, push=True)
    tip = git(origin, "rev-parse", f"review/{rv.id}")
    assert rounds.preflight(rv.root, step="return")["transition"] != "return"
    with pytest.raises(ScrivError, match="already returned"):
        rounds.return_round(rv.root)
    assert git(origin, "rev-parse", f"review/{rv.id}") == tip
    rounds.respond(rv.root)
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    fresh = _clone(origin, "fresh")
    rounds.open_round(fresh, rv.id)
    assert "proves that" in (fresh / "paper.md").read_text()
    assert rounds.close_round(fresh)["decisions"]["rejected"] == 1
    assert "proves that" in git(origin, "show", "main:paper.md")
    assert "suggests that" not in git(origin, "show", "main:paper.md")


def test_pending_handover_requires_identical_files_and_decisions(repo, origin, monkeypatch, tmp_path):
    rv = _rejection(repo, monkeypatch)
    git(repo, "remote", "set-url", "--push", "origin", str(tmp_path / "unavailable.git"))
    with pytest.raises(ScrivError, match="push"):
        rounds.respond(repo)
    git(repo, "remote", "set-url", "--push", "origin", str(origin))
    assert rounds.retry_step(repo, rv.id) == "respond"
    pf = rounds.preflight(repo, step="respond")
    assert pf["ready"] and pf["resumed"]
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    review.contest(review.active(repo), "c1", "BWB", "Please reconsider.")
    assert rounds.retry_step(repo, rv.id) is None
    with pytest.raises(ScrivError, match="later work"):
        rounds.respond(repo)
    assert not gitutil.ok(origin, "rev-parse", "--verify", f"review/{rv.id}")


def test_target_push_can_be_retried_after_the_local_merge(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch)
    hook = origin / "hooks" / "update"
    hook.write_text('#!/bin/sh\ntest "$1" != refs/heads/main\n')
    hook.chmod(0o755)
    with pytest.raises(ScrivError, match="Merged locally"):
        rounds.close_round(repo)
    assert gitutil.current_branch(repo) == "main"
    before = gitutil.rev(repo, "HEAD")
    hook.unlink()
    pf = rounds.preflight(repo, rv.id, step="close")
    assert pf["resumed"] and pf["ready"]
    assert pf["closure"]["status"] == "merged_local"
    rounds.close_round(repo, round_id=rv.id, confirmation=pf["confirmation"])
    assert gitutil.rev(origin, "main") == before == gitutil.rev(repo, "HEAD")
    assert rounds.retry_step(repo, rv.id) is None


@pytest.mark.parametrize("mismatch", ["baseRefName", "headRefOid", None])
def test_github_close_requires_verified_pr_and_published_merge(repo, origin, monkeypatch, mismatch):
    rv = _rejection(repo, monkeypatch)
    main = gitutil.rev(origin, "main")
    branch = f"review/{rv.id}"
    calls = []
    run = subprocess.run

    def github(cmd, **kwargs):
        if cmd[0] != "gh":
            return run(cmd, **kwargs)
        calls.append(cmd)
        if cmd[2] == "list":
            pr = {"number": 123, "headRefName": branch, "headRefOid": gitutil.rev(origin, branch),
                  "baseRefName": "main", "isCrossRepository": False}
            if mismatch:
                pr[mismatch] = "elsewhere"
            return subprocess.CompletedProcess(cmd, 0, json.dumps([pr]), "")
        assert cmd[2] in ("ready", "merge")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(rounds, "_gh", lambda: True)
    monkeypatch.setattr(rounds, "_on_github", lambda root: True)
    monkeypatch.setattr(subprocess, "run", github)
    with pytest.raises(ScrivError, match="Expected one open" if mismatch else "queued"):
        rounds.close_round(repo)
    assert gitutil.current_branch(repo) == branch
    assert gitutil.rev(origin, "main") == gitutil.rev(repo, "main") == main
    assert rounds.retry_step(repo, rv.id) == "close"
    if mismatch:
        assert [cmd[2] for cmd in calls] == ["list"]
        return
    head = gitutil.rev(origin, branch)
    assert calls[-1] == ["gh", "pr", "merge", "123", "--merge", "--match-head-commit", head]
    assert rounds.closure_status(repo, review.active(repo).rec)["status"] == "awaiting_remote_merge"
    with pytest.raises(ScrivError, match="Awaiting remote"):
        rounds.close_round(repo)
    git(origin, "update-ref", "refs/heads/main", head, main)
    git(origin, "update-ref", "-d", f"refs/heads/{branch}")
    result = rounds.close_round(repo)
    assert result["merged_into"] == "main" and result["closure"]["status"] == "confirmed_origin"
    assert gitutil.current_branch(repo) == "main"
    assert gitutil.rev(repo, "main") == head
    assert rounds.retry_step(repo, rv.id) is None
    assert [cmd[2] for cmd in calls] == ["list", "ready", "merge"]
    assert not gitutil.ok(origin, "show-ref", "--verify", f"refs/heads/{branch}")


@pytest.mark.parametrize("step", ["return", "respond", "close"])
def test_commit_during_push_is_never_published(repo, origin, monkeypatch, step):
    if step == "return":
        rv = rounds.start(repo)
        edit(repo, "proves that", "suggests that")
    else:
        rv = _rejection(repo, monkeypatch)
    branch = "main" if step == "close" else f"review/{rv.id}"
    run = subprocess.run
    approved = []

    def race(cmd, **kwargs):
        if cmd[:2] == ["git", "push"] and gitutil.current_branch(repo) == branch:
            approved.append(gitutil.rev(repo, "HEAD"))
            edit(repo, "120 burrows", "unreviewed edits")
            git(repo, "commit", "-qam", "Concurrent edit")
        return run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", race)
    with pytest.raises(ScrivError, match="later work"):
        {"return": rounds.return_round, "respond": rounds.respond, "close": rounds.close_round}[step](repo)
    assert approved == [gitutil.rev(origin, branch)]
    assert "unreviewed edits" not in git(origin, "show", f"{branch}:paper.md")
    assert "unreviewed edits" in git(repo, "show", f"{branch}:paper.md")
    assert rounds._transition_file(rv).exists()


def test_stale_review_branch_is_not_closed_after_another_author_publishes(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch, push=True)
    git(rv.root, "commit", "-qam", "Local author rejected c1")
    other = _clone(origin, "concurrent")
    rounds.open_round(other, rv.id)
    review.decide(review.active(other), "c1", "accepted", "AS")
    pf = rounds.preflight(rv.root, step="close")
    rounds.respond(other)
    with pytest.raises(StaleRevision):
        rounds.close_round(rv.root, confirmation=pf["confirmation"])
    assert review.active(rv.root).status == "returned"
    stale = rounds.preflight(rv.root, step="close")
    assert not stale["ready"] and stale["review_status"] == "diverged"
    assert not gitutil.ok(origin, "cat-file", "-e", f"main:{rv.record_rel}")


def test_preflight_covers_all_files_staging_options_and_target(repo, monkeypatch):
    (repo / "analysis.py").write_text("n = 100\n")
    git(repo, "add", "analysis.py")
    git(repo, "commit", "-qm", "Add calculation")
    rv = _rejection(repo, monkeypatch)
    token = rounds.preflight(repo, step="close", push=False)["confirmation"]
    assert rounds.preflight(repo, step="close", push=True)["confirmation"] == token
    head = git(repo, "rev-parse", "HEAD")
    (repo / "analysis.py").write_text("n = 75\n")
    with pytest.raises(StaleRevision):
        rounds.close_round(repo, push=False, confirmation=token)
    (repo / "table.csv").write_text("n\n75\n")
    git(repo, "add", "table.csv")
    with pytest.raises(ScrivError, match="outside"):
        rounds.close_round(repo, push=False)
    pf = rounds.preflight(repo, step="close", push=False)
    assert pf["outside"] == ["analysis.py", "table.csv"]
    assert set(pf["paths"]) == {rv.record_rel, "paper.md", "analysis.py", "table.csv"}
    assert pf["target_commit"] == git(repo, "rev-parse", "main").strip()
    with pytest.raises(StaleRevision):
        rounds.close_round(repo, force=True, push=False, confirmation=pf["confirmation"])
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "diff", "--cached", "--name-only").strip() == "table.csv"
    rounds.close_round(repo, push=False, confirmation=pf["confirmation"])
    assert git(repo, "show", "main:analysis.py") == "n = 75\n"
    assert git(repo, "show", "main:table.csv") == "n\n75\n"


def test_committed_outside_files_require_confirmation_only_for_their_handover(repo, monkeypatch):
    rv = rounds.start(repo)
    (repo / "analysis.csv").write_text("reviewer data\n")
    git(repo, "add", "analysis.csv")
    git(repo, "commit", "-qm", "Private reviewer calculation")
    pf = rounds.preflight(repo, step="return")
    assert pf["paths"] == pf["outside"] == ["analysis.csv"]
    with pytest.raises(ScrivError, match="outside"):
        rounds.return_round(repo)
    rounds.return_round(repo, confirmation=pf["confirmation"])
    git(repo, "checkout", "-q", "main")
    (repo / "other.csv").write_text("other work on main\n")
    git(repo, "add", "other.csv")
    git(repo, "commit", "-qm", "Independent author changes")
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    rounds.open_round(repo, rv.id)
    rounds.integrate_round(repo, confirmation=rounds.preflight(repo, step="integrate")["confirmation"])
    review.decide_all(review.active(repo), "accepted", "AS")
    git(repo, "commit", "-qam", "Accept reviewed data")
    assert not rounds.preflight(repo, step="close")["outside"]
    (repo / "results.csv").write_text("author data\n")
    git(repo, "add", "results.csv")
    git(repo, "commit", "-qm", "Private author calculation")
    pf = rounds.preflight(repo, step="close")
    assert pf["paths"] == pf["outside"] == ["results.csv"]
    for action in (rounds.close_round, rounds.respond):
        with pytest.raises(ScrivError, match="outside"):
            action(repo)
    assert not gitutil.ok(repo, "cat-file", "-e", "main:results.csv")
    rounds.close_round(repo, confirmation=pf["confirmation"])
    assert git(repo, "show", "main:results.csv") == "author data\n"


def test_preflight_discloses_outside_files_reverted_before_handover(repo):
    rounds.start(repo)
    (repo / "notes.txt").write_text("Private working notes")
    git(repo, "add", "notes.txt")
    git(repo, "commit", "-qm", "Add notes")
    (repo / "notes.txt").unlink()
    git(repo, "commit", "-qam", "Drop notes")
    pf = rounds.preflight(repo)
    assert pf["history_only"] == pf["outside"] == ["notes.txt"]
    with pytest.raises(ScrivError, match="outside"):
        rounds.return_round(repo)


def test_partial_staging_is_preserved_and_not_silently_collapsed(repo):
    rounds.start(repo)
    edit(repo, "proves that", "suggests that")
    git(repo, "add", "paper.md")
    edit(repo, "suggests that", "tests whether")
    pf = rounds.preflight(repo)
    assert not pf["ready"] and pf["partial"] == ["paper.md"]
    with pytest.raises(ScrivError, match="unstaged edits"):
        rounds.return_round(repo, confirmation=pf["confirmation"])
    assert "suggests that" in git(repo, "show", ":paper.md")
    assert "tests whether" in (repo / "paper.md").read_text()


def test_save_after_return_confirmation_does_not_enter_review(repo, monkeypatch):
    rounds.start(repo)
    edit(repo, "proves that", "suggests that")
    pf = rounds.preflight(repo, step="return")
    head = gitutil.rev(repo, "HEAD")
    original = rounds._commit_work

    def late_save(*args):
        edit(repo, "suggests that", "later wording")
        original(*args)

    monkeypatch.setattr(rounds, "_commit_work", late_save)
    with pytest.raises(StaleRevision):
        rounds.return_round(repo, confirmation=pf["confirmation"])
    assert review.active(repo).status == "open" and gitutil.rev(repo, "HEAD") == head
    assert "later wording" in (repo / "paper.md").read_text()


def test_preview_does_not_miss_a_same_size_edit_with_the_index_timestamp(repo):
    git(repo, "config", "core.trustctime", "false")
    git(repo, "config", "core.checkStat", "minimal")
    rounds.start(repo)
    times = (1680000000, 1680000000)
    os.utime(repo / "paper.md", times)
    git(repo, "add", "paper.md")
    git(repo, "write-tree")
    edit(repo, "120 burrows", "125 burrows")
    os.utime(repo / "paper.md", times)
    os.utime(repo / ".git/index", times)
    pf = rounds.preflight(repo, push=False)
    assert pf["paths"] == ["paper.md"] and pf["changes"] == 1
    rounds.return_round(repo, push=False, confirmation=pf["confirmation"])
    assert "125 burrows" in git(repo, "show", "HEAD:paper.md")


def test_signoff_blockers_precede_integration(repo, monkeypatch):
    rv = rounds.start(repo)
    t = review.comment(rv, review.anchor_quote(rv, "paper.md", "120 burrows"), "Check.", "BWB")
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    rounds.open_round(repo, rv.id)
    rounds.respond(repo, push=False)
    git(repo, "checkout", "-q", "main")
    edit(repo, "proves that", "suggests that")
    git(repo, "commit", "-qam", "More author work")
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    rounds.open_round(repo, rv.id)
    head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(ScrivError, match="still open"):
        rounds.close_round(repo, push=False)
    assert git(repo, "rev-parse", "HEAD") == head
    review.set_thread(review.active(repo), t["id"], "resolved", who="BWB")
    assert rounds.preflight(repo)["target_paths"] == ["paper.md"]
    with pytest.raises(ScrivError, match="integrate"):
        rounds.close_round(repo, push=False, force=True)
    edit(repo, "120 burrows", "128 burrows")
    pf = rounds.preflight(repo, step="integrate")
    assert not pf["ready"] and pf["blockers"][0]["kind"] == "signoff_edits"
    with pytest.raises(ScrivError, match="sign-off"):
        rounds.integrate_round(repo, confirmation=pf["confirmation"])
    edit(repo, "128 burrows", "120 burrows")
    rounds.integrate_round(repo, confirmation=rounds.preflight(repo, step="integrate")["confirmation"])
    pf = rounds.preflight(repo, step="close")
    assert pf["ready"] and pf["last_turn"] == 2 and pf["candidate_tree"] == pf["tree"]
    result = rounds.close_round(repo, push=False)
    assert result["closure"]["status"] == "merged_local"
    assert git(repo, "rev-parse", result["closure"]["closed_source"] + "^{tree}").strip() == pf["candidate_tree"]
    assert "suggests that" in git(repo, "show", "main:paper.md")


def test_start_validates_selected_tree_before_creating_round(repo):
    git(repo, "checkout", "-qb", "earlier")
    git(repo, "rm", "-q", "scrivmark.toml")
    git(repo, "commit", "-qm", "No config")
    git(repo, "checkout", "-qb", "missing")
    (repo / "scrivmark.toml").write_text('[manuscript]\nfiles = ["lost.md"]\n')
    git(repo, "add", "scrivmark.toml")
    git(repo, "commit", "-qm", "Missing source")
    git(repo, "checkout", "-q", "main")
    for branch, message in (("earlier", "No scrivmark.toml"), ("missing", "lost.md")):
        with pytest.raises(ScrivError, match=message):
            rounds.start(repo, author_branch=branch)
    assert gitutil.current_branch(repo) == "main"
    assert not git(repo, "branch", "--list", "review/*")


def test_open_tracks_remote_only_author_branch(repo, origin, monkeypatch):
    git(repo, "checkout", "-qb", "submission")
    git(repo, "push", "-qu", "origin", "submission")
    rv = rounds.start(repo)
    rounds.return_round(repo)
    author = _clone(origin, "author")
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    rounds.open_round(author, rv.id)
    assert git(author, "rev-parse", "--abbrev-ref", "submission@{upstream}").strip() == "origin/submission"
    rounds.close_round(author)
    assert json.loads(git(origin, "show", f"submission:{rv.record_rel}"))["round"]["status"] == "closed"
    assert not gitutil.ok(origin, "cat-file", "-e", f"main:{rv.record_rel}")


def test_published_close_refreshes_author_branch_before_finalising(repo, origin, monkeypatch):
    author = _clone(origin, "second")
    rv = _rejection(repo, monkeypatch)
    pf = rounds.preflight(repo, step="close")
    edit(author, "# Methods", "# New methods")
    git(author, "commit", "-qam", "Another author kept writing")
    git(author, "push", "-q", "origin", "main")
    with pytest.raises(StaleRevision):
        rounds.close_round(repo, confirmation=pf["confirmation"])
    assert review.active(repo).status == "returned"
    assert not gitutil.ok(origin, "cat-file", "-e", f"main:{rv.record_rel}")
    pf = rounds.preflight(repo, step="close")
    assert pf["target_status"] == "behind" and pf["target_paths"] == ["paper.md"]
    assert not pf["ready"] and pf["needs_integration"]
    with pytest.raises(ScrivError, match="integrate"):
        rounds.respond(repo)
    rounds.integrate_round(repo, confirmation=rounds.preflight(repo, step="integrate")["confirmation"])
    with pytest.raises(StaleRevision):
        rounds.close_round(repo, confirmation=pf["confirmation"])
    rounds.close_round(repo, confirmation=rounds.preflight(repo, step="close")["confirmation"])
    assert "# New methods" in git(origin, "show", "main:paper.md")
    assert "proves that" in git(origin, "show", "main:paper.md")


def test_closure_in_a_fresh_clone_distinguishes_the_merge_from_later_edits(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch)
    pf = rounds.preflight(repo, step="close")
    assert pf["last_content"] == rv.rec["round"]["returned"] and pf["last_turn"] == 1
    result = rounds.close_round(repo, confirmation=pf["confirmation"])["closure"]
    merged = gitutil.rev(repo, "main")
    assert result["merge_commit"] == merged
    assert gitutil.rev(repo, "main^2") == result["closed_commit"]
    assert gitutil.rev(repo, "main^2^") == result["closed_source"]
    assert git(repo, "rev-parse", "main^2^^{tree}").strip() == pf["candidate_tree"]
    git(origin, "update-ref", "-d", f"refs/heads/review/{rv.id}")
    edit(repo, "120 burrows", "146 burrows")
    git(repo, "commit", "-qam", "More work on main")
    git(repo, "push", "-q", "origin", "main")
    fresh = _clone(origin, "archive")
    rec = json.loads(git(fresh, "show", f"main:{rv.record_rel}"))
    evidence = rounds.closure_status(fresh, rec)
    assert evidence["status"] == "confirmed_origin" and evidence["merge_commit"] == merged
    assert evidence["merge_paths"] == [] and evidence["later_paths"] == ["paper.md"]
    assert "120 burrows" in git(fresh, "show", f"{evidence['closed_source']}:paper.md")
    assert not (fresh / ".scrivmark").exists()
    rec["round"]["closed_source"] = rec["round"]["base"]
    assert rounds.closure_status(fresh, rec)["status"] == "unverified"


def test_target_moves_after_sealing_then_separate_reconciliation_preserves_receipt(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch)
    other = _clone(origin, "concurrent")
    merge = rounds._merge_closed

    def moved(*args):
        edit(other, "# Methods", "# Revised methods")
        git(other, "commit", "-qam", "Independent work")
        git(other, "push", "-q", "origin", "main")
        return merge(*args)

    monkeypatch.setattr(rounds, "_merge_closed", moved)
    with pytest.raises(ScrivError, match="moved after closure"):
        rounds.close_round(repo)
    monkeypatch.setattr(rounds, "_merge_closed", merge)
    seal = gitutil.rev(repo, "HEAD")
    receipt = rounds._transition_file(rv).read_bytes()
    pf = rounds.preflight(repo, step="close", force=True)
    assert not pf["ready"] and pf["closure"]["status"] == "closed_local"
    assert pf["reconciliation"]["sealed"] == seal
    assert pf["reconciliation"]["target"] == gitutil.rev(origin, "main")
    assert pf["reconciliation"]["paths"] == ["paper.md"]
    with pytest.raises(ScrivError, match="separate branch"):
        rounds.close_round(repo, force=True, confirmation=pf["confirmation"])
    assert rounds._transition_file(rv).read_bytes() == receipt
    assert not gitutil.ok(origin, "show-ref", "--verify", f"refs/heads/review/{rv.id}")
    from scrivmark import previews
    retry = rounds.preflight(repo, step="close")
    review_refs = git(repo, "show-ref")
    proposed = previews.preview(review.active(repo), retry, "reconcile")
    assert proposed["from"]["commit"] == gitutil.rev(other, "main")
    assert git(repo, "show-ref") == review_refs
    with pytest.raises(StaleRevision):
        previews.prepare_reconciliation(review.active(repo), "wrong")
    prepared = previews.prepare_reconciliation(review.active(repo), proposed["confirmation"])
    assert not prepared["pushed"] and gitutil.rev(repo, "HEAD") == seal
    assert rounds._transition_file(rv).read_bytes() == receipt
    assert git(repo, "rev-parse", prepared["commit"] + "^{tree}").strip() == proposed["to"]["commit"]
    assert previews.prepare_reconciliation(review.active(repo), proposed["confirmation"]) == prepared
    git(other, "fetch", "-q", str(repo), prepared["branch"])
    git(other, "merge", "--ff-only", "-q", "FETCH_HEAD")
    git(other, "push", "-q", "origin", "main")
    result = rounds.close_round(repo)
    assert result["resumed"] and result["closure"]["status"] == "confirmed_origin"
    assert result["closure"]["merge_paths"] == ["paper.md"]
    assert result["closure"]["later_paths"] == []
    assert result["closure"]["closed_commit"] == gitutil.rev(repo, f"review/{rv.id}") == seal
    assert gitutil.rev(repo, "HEAD") == gitutil.rev(origin, "main")
    assert not rounds._transition_file(rv).exists()


def test_author_conflict_keeps_the_checkpoint_and_rechecks_after_manual_resolution(repo, monkeypatch):
    rv = rounds.start(repo)
    edit(repo, "proves that", "suggests that")
    rounds.return_round(repo, push=False)
    git(repo, "checkout", "-q", "main")
    edit(repo, "proves that", "indicates that")
    git(repo, "commit", "-qam", "Another author edits the sentence")
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    rounds.open_round(repo, rv.id)
    review.decide(review.active(repo), "c1", "accepted", "AS")
    edit(repo, "120 burrows", "130 burrows")
    pf = rounds.preflight(repo, step="integrate")
    with pytest.raises(ScrivError, match="conflicts"):
        rounds.integrate_round(repo, confirmation=pf["confirmation"])
    assert "130 burrows" in git(repo, "show", "HEAD:paper.md")
    assert gitutil.rev(repo, "MERGE_HEAD") == pf["target_commit"]
    merged = git(repo, "show", "HEAD:paper.md").replace("suggests that", "indicates that")
    (repo / "paper.md").write_text(merged)
    git(repo, "add", "paper.md")
    git(repo, "commit", "-qm", "Resolve in favour of the author")
    follow = rounds.preflight(repo, step="integrate")
    assert follow["needs_integration"]
    done = rounds.integrate_round(repo, confirmation=follow["confirmation"])
    assert not done["merged"] and done["invalidated"] == ["c1"]
    assert review.active(repo).rec["changes"][0]["decision"] is None
    assert review.active(repo).rec["changes"][0]["invalidated"][0]["was"]["decision"] == "accepted"
    assert not rounds.preflight(repo, step="close")["needs_integration"]


def test_close_retry_never_publishes_local_work_added_after_a_separate_merge(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch)
    original = gitutil.rev(origin, "main")
    with monkeypatch.context() as stopped:
        def interrupt(*args):
            raise ScrivError("Stopped after sealing")
        stopped.setattr(rounds, "_merge_closed", interrupt)
        with pytest.raises(ScrivError, match="Stopped after sealing"):
            rounds.close_round(repo)
    branch = f"review/{rv.id}"
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--no-ff", "-qm", "Manual merge", branch)
    edit(repo, "120 burrows", "199 burrows")
    git(repo, "commit", "-qam", "Separate unpublished work")
    git(repo, "checkout", "-q", branch)
    pf = rounds.preflight(repo, step="close")
    assert not pf["ready"] and pf["reconciliation"]["paths"] == ["paper.md"]
    with pytest.raises(ScrivError, match="publish that branch separately"):
        rounds.close_round(repo)
    assert gitutil.rev(origin, "main") == original
    assert rounds.retry_step(repo, rv.id) == "close"


def test_fetch_reports_actual_branch_and_does_not_merge_divergence(repo, origin):
    other = _clone(origin, "other")
    edit(repo, "# Methods", "# New methods")
    git(repo, "commit", "-qam", "Changed heading")
    git(repo, "push", "-q", "origin", "main")
    update = rounds.fetch_round(other)
    assert update["updated"] and update["current"]["state"] == "current"
    assert rounds.start_base(other)[1] == gitutil.rev(repo, "HEAD")
    for checkout, replacement in ((repo, "A"), (other, "B")):
        edit(checkout, "# New methods", f"# {replacement}")
        git(checkout, "commit", "-qam", replacement)
    git(repo, "push", "-q", "origin", "main")
    update = rounds.fetch_round(other)
    assert not update["updated"] and update["current"]["state"] == "diverged"
    with pytest.raises(ScrivError, match="diverged"):
        rounds.start(other)
    assert "# B" in (other / "paper.md").read_text()


def test_dismissed_answers_are_visible_at_handover(repo, origin, monkeypatch):
    rv = rounds.start(repo)
    ask = review.add_ask(rv, review.anchor_quote(rv, "paper.md", "120 burrows"), "How many?", "BWB")
    review.update_ask(rv, ask["id"], answer="120", done=True, by="Example agent")
    pf = rounds.preflight(repo)
    assert [item["answered_by"] for item in pf["asks"]] == ["Example agent"]
    assert any("dismissed" in n for n in pf["notes"])
    assert any("does not name Example agent" in n for n in pf["notes"])
    rounds.return_round(repo, confirmation=pf["confirmation"])
    assert review.active(repo).rec["asks"] == pf["asks"]
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    author = _clone(origin, "author")
    rounds.open_round(author, rv.id)
    assert rounds.preflight(author, step="respond")["asks"] == pf["asks"]
    assert "Example agent" in export.markdown(review.active(author))


def test_interrupt_between_target_merge_and_receipt_does_not_duplicate_merge(repo, origin, monkeypatch):
    rv = _rejection(repo, monkeypatch)
    write = rounds.atomic_write

    def power_loss(path, data):
        if path.name == "transition.json" and json.loads(data).get("merged"):
            raise OSError("interrupted")
        write(path, data)

    with monkeypatch.context() as m:
        m.setattr(rounds, "atomic_write", power_loss)
        with pytest.raises(OSError, match="interrupted"):
            rounds.close_round(repo)
    merged = gitutil.rev(repo, "main")
    assert gitutil.current_branch(repo) == "main" and gitutil.rev(origin, "main") != merged
    assert rounds.retry_step(repo, rv.id) == "close"
    pf = rounds.preflight(repo, rv.id, step="close")
    result = rounds.close_round(repo, round_id=rv.id, confirmation=pf["confirmation"])
    assert result["resumed"] and result["closure"]["status"] == "confirmed_origin"
    assert gitutil.rev(repo, "HEAD") == gitutil.rev(origin, "main") == merged
