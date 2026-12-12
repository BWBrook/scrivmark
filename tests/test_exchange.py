"""Independent round fixtures. The reference result comes from Git and authored text."""
import json
import subprocess

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from conftest import edit, git
from scrivmark import exchange, review
from scrivmark.errors import ScrivError, StaleRevision
from scrivmark.server import Viewer, build_app
from scrivmark.cli import app


def cli(*args):
    result = CliRunner().invoke(app, [*args, "--json"])
    assert result.exit_code == 0, (result.output, result.exception)
    return json.loads(result.output)


def hand_back(monkeypatch, rid):
    cli("return", "--no-push")
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    cli("open", rid)


def respond(monkeypatch, *options):
    cli("respond", "--no-push", *options)
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")


def revisions(repo):
    rnd = review.active(repo).rec["round"]
    return [rnd["base"], rnd["returned"], *(h["commit"] for h in rnd["handovers"][1:])]


def contents(repo, ref, path="paper.md"):
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=repo)


def changed(repo, start, end):
    names = git(repo, "diff", "--name-only", "-z", "--no-renames", start, end).split("\0")
    return set(filter(None, names)) - {review.active(repo).record_rel}


def two_edits(repo, monkeypatch, rewrite):
    rid = cli("start")["id"]
    edit(repo, "proves that", "suggests that")
    edit(repo, "The data was", "The data were")
    t = cli("comment", "paper.md", "--quote", "120 burrows", "--body", "Does this total match Table 1?")
    hand_back(monkeypatch, rid)
    cli("accept", "--all", "--because", "Agreed.", "--by", "Writing assistant")
    cli("reply", t["id"], "--body", "I checked the total.")
    cli("resolve", t["id"])
    if rewrite:
        edit(repo, "suggests that", "demonstrates that")
        edit(repo, "120 burrows", "132 burrows")
    respond(monkeypatch)
    return t["id"]


@pytest.mark.parametrize("rewrite", [False, True])
def test_same_decisions_can_leave_different_words(repo, monkeypatch, rewrite):
    two_edits(repo, monkeypatch, rewrite)
    _, sent, received = revisions(repo)
    assert [e["decision"] for e in cli("news")["decisions"]] == ["accepted"] * 2
    expected = contents(repo, sent)
    if rewrite:
        expected = expected.replace(b"suggests that", b"demonstrates that").replace(b"120 burrows", b"132 burrows")
    assert contents(repo, received) == expected
    assert changed(repo, sent, received) == ({"paper.md"} if rewrite else set())
    d = cli("exchange")
    assert d["coverage"]["decisions"] == "paired"
    assert d["counts"]["reasons"] == 2 and d["counts"]["messages"] == 1
    assert d["counts"]["accepted_as_written"] == 2 - rewrite
    assert d["threads"][0]["messages"][-1]["new"] and not d["threads"][0]["messages"][0]["new"]
    assert d["threads"][0]["received"] == ("132 burrows" if rewrite else "120 burrows")
    assert [(x["before"], x["after"]) for x in d["items"]] == (
        [("suggests", "demonstrates"), ("120", "132")] if rewrite else [])


def number_only(repo, monkeypatch):
    rid = cli("start")["id"]
    hand_back(monkeypatch, rid)
    edit(repo, "120 burrows", "132 burrows")
    respond(monkeypatch)
    return rid


def test_response_without_review_events_and_following_reply(repo, monkeypatch):
    rid = number_only(repo, monkeypatch)
    _, sent, first = revisions(repo)
    assert contents(repo, first) == contents(repo, sent).replace(b"120 burrows", b"132 burrows")
    assert not any(cli("news")[key] for key in ("messages", "decisions", "contested", "resolved"))
    assert not cli("close", "--dry-run", "--no-push")["paths"]
    t = cli("comment", "paper.md", "--quote", "132 burrows", "--body", "How many were analysed?")
    hand_back(monkeypatch, rid)
    cli("reply", t["id"], "--body", "120 after exclusions.")
    cli("resolve", t["id"])
    respond(monkeypatch)
    _, sent, first, again, second = revisions(repo)
    assert not changed(repo, again, second)
    assert changed(repo, sent, second) == {"paper.md"}
    assert contents(repo, second) == contents(repo, first)
    latest = cli("exchange")
    assert latest["items"] == []
    assert latest["threads"][0]["messages"][-1]["body"] == "120 after exclusions."
    assert latest["counts"]["discussions"] == 1 and latest["counts"]["messages"] == 1
    assert cli("exchange", "--since", "1")["items"][0]["after"] == "132"
    original = cli("exchange", "--turn", "2")
    assert original["from"]["commit"] == sent and original["to"]["commit"] == first
    assert original["items"][0]["kind"] == "number"


def survey(stage):
    paragraphs = []
    for site in range(1, 301):
        count = (120, 145, 132)[stage] if site == 222 else 120
        verb = "indicate" if not stage or site % 2 or site == 222 else "suggest"
        if site == 12 and stage == 2:
            verb = "demonstrate"
        paragraphs.append(f"At site {site:03} we surveyed {count} burrows on three occasions and the resulting data "
                          f"{verb} that occupancy differed among aspects after accounting for imperfect detection here.")
    return "\n\n".join(paragraphs) + "\n"


def test_150_decisions_and_two_changed_passages(repo, monkeypatch):
    paper = repo / "paper.md"
    paper.write_text(survey(0))
    git(repo, "commit", "-qam", "Survey")
    rid = cli("start")["id"]
    paper.write_text(survey(1))
    hand_back(monkeypatch, rid)
    cli("accept", "--all")
    paper.write_text(survey(2))
    respond(monkeypatch)
    _, sent, received = revisions(repo)
    assert len(cli("news")["decisions"]) == 150
    assert contents(repo, sent) == survey(1).encode() and contents(repo, received) == survey(2).encode()
    lines = git(repo, "diff", "-U0", sent, received, "--", "paper.md").splitlines()
    assert [line.split()[2] for line in lines if line.startswith("+At site")] == ["012", "222"]
    d = cli("exchange")
    assert [item["line"] for item in d["items"]] == [23, 443]
    assert d["counts"]["accepted_as_written"] == 148
    assert [c["received"] for c in d["decisions"] if c["outcome"] == "different"] == ["demonstrate", "132"]
    assert [x["decisions"] for x in d["items"]] == [["c6"], ["c111"]]
    assert len(d["decisions"]) == 150


def test_saved_exchange_is_independent_of_local_edits(repo, monkeypatch):
    number_only(repo, monkeypatch)
    edit(repo, "132 burrows", "155 burrows")
    git(repo, "add", "paper.md")
    before = (git(repo, "ls-files", "-s"), git(repo, "show-ref"), (repo / "paper.md").read_bytes())
    viewer = Viewer(repo)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    result = cli("exchange")
    assert result == client.get("/api/exchange").json()
    assert result["items"][0]["after"] == "132"
    item = result["items"][0]["id"]
    diff = client.get("/api/exchange", params={"source": item}).json()["diff"]
    assert "132 burrows" in diff and "155 burrows" not in diff
    assert client.get("/api/exchange?round=no-such-review").status_code == 409
    assert client.get("/api/exchange?turn=1&source=" + item).status_code == 409
    assert client.get("/api/exchange?turn=abcd").status_code == 400
    assert before == (git(repo, "ls-files", "-s"), git(repo, "show-ref"), (repo / "paper.md").read_bytes())


def test_all_paths_and_only_manuscript_sources_are_readable(repo, monkeypatch):
    hand_back(monkeypatch, cli("start")["id"])
    (repo / "extra\tfile").write_text("Other private data")
    (repo / "link").symlink_to("paper.md")
    git(repo, "add", "extra\tfile", "link")
    (repo / "refs.bib").write_bytes(b"\0binary")
    (repo / "paper.md").chmod(0o755)
    pf = cli("respond", "--dry-run", "--no-push")
    respond(monkeypatch, "--confirm", pf["confirmation"])
    rv = review.active(repo)
    d = exchange.read(rv)
    paths = {f["file"] for f in d["files"]}
    assert paths == changed(repo, *revisions(repo)[-2:]) == {"extra\tfile", "link", "paper.md", "refs.bib"}
    assert d["counts"]["manuscript_files"] == 1
    assert d["coverage"]["issues"] and "Other private data" not in json.dumps(d)
    for x in d["items"]:
        if x["file"] != "paper.md":
            with pytest.raises(ScrivError, match="unavailable"):
                exchange.source(repo, d, x["id"])
    with pytest.raises(StaleRevision):
        exchange.source(repo, d, "paper.md")


def test_missing_turn_is_explicit(repo, monkeypatch):
    number_only(repo, monkeypatch)
    rv = review.active(repo)
    with pytest.raises(ScrivError, match="ordered"):
        exchange.read(rv, 2, 2)
    rv.rec["round"]["handovers"][-1].pop("commit")
    with pytest.raises(ScrivError, match="Missing content"):
        exchange.read(rv)


def test_rejection_is_a_single_restoration_and_contest_keeps_its_reason(repo, monkeypatch):
    rid = cli("start")["id"]
    edit(repo, "proves that", "suggests that")
    hand_back(monkeypatch, rid)
    cli("reject", "c1", "--because", "Use the stronger verb.")
    respond(monkeypatch)
    d = cli("exchange")
    item, = d["items"]
    assert item["decisions"] == ["c1"] and item["restoration"]
    assert d["decisions"][0]["received"] == "proves"
    assert d["decisions"][0]["because"] == "Use the stronger verb."
    cli("contest", "c1", "--because", "This is observational.")
    hand_back(monkeypatch, rid)
    assert cli("exchange", "--turn", "2")["decisions"] == d["decisions"]
    later = cli("exchange")
    assert later["decisions"][0]["decision"] == "pending"
    assert later["decisions"][0]["contested"][0]["was"]["decision"] == "rejected"
    assert later["items"][0]["after"] == "suggests"
    assert "This is observational." in exchange.describe(later)


def test_move_reversal_accounts_for_both_sites(repo, monkeypatch):
    from test_moves import doc, returned
    rv = returned(repo, monkeypatch, doc(0, 1, 2, 3, 4), doc(0, 3, 1, 2, 4))
    review.decide(rv, "c1", "rejected", "SS")
    respond(monkeypatch)
    d = cli("exchange")
    assert len(d["items"]) == 1
    assert d["items"][0]["kind"] == "move"
    assert d["items"][0]["decisions"] == ["c1"] and d["items"][0]["restoration"]
    assert d["decisions"][0]["received"] == d["decisions"][0]["original"]


def test_duplicate_site_not_creditable_when_one_copy_is_changed(repo, monkeypatch):
    paper = repo / "paper.md"
    para = survey(0).split("\n\n")[0]
    paper.write_text(para + "\n\n" + para + "\n")
    git(repo, "commit", "-qam", "Two copies")
    rid = cli("start")["id"]
    paper.write_text(paper.read_text().replace("indicate", "suggest"))
    hand_back(monkeypatch, rid)
    cli("accept", "--all")
    edit(repo, "suggest", "demonstrate")
    respond(monkeypatch)
    d = cli("exchange")
    assert len(d["items"]) == 1 and "demonstrate" in d["items"][0]["after"]
    assert d["items"][0]["kind"] != "move"
    assert d["items"][0]["decisions"] == []
    assert d["counts"]["accepted_as_written"] == 0
    assert {c["outcome"] for c in d["decisions"]} <= {"ambiguous", "gone"}


def test_recognised_text_never_absorbs_adjacent_source_changes(repo, monkeypatch):
    rid = cli("start")["id"]
    edit(repo, "120 burrows", "134 burrows")
    hand_back(monkeypatch, rid)
    cli("reject", "c1")
    edit(repo, "three occasions", "four occasions")
    respond(monkeypatch)
    d = cli("exchange")
    assert [x["after"] for x in d["items"]] == ["120", "four"]
    assert d["items"][1]["decisions"] == []
    assert "four occasions" in exchange.source(repo, d, d["items"][0]["id"])


def test_missing_or_ambiguous_pair_shows_source_without_claiming_decisions(repo, monkeypatch):
    two_edits(repo, monkeypatch, True)
    rv = review.active(repo)
    _, _, end = revisions(repo)
    actual = exchange.read(rv)
    target = actual["to"]["record"]
    tree = git(repo, "rev-parse", f"{target}^{{tree}}").strip()
    twin = git(repo, "commit-tree", tree, "-p", end, "-m", "another recording").strip()
    both = git(repo, "commit-tree", tree, "-p", target, "-p", twin, "-m", "merge").strip()
    git(repo, "update-ref", "HEAD", both)
    d = exchange.read(rv)
    assert d["items"][1]["after"] == "132"
    assert d["decisions"] == [] and "unique" in d["coverage"]["issues"][0]
    assert d["coverage"]["decisions"] == "unavailable"


def test_latest_question_requires_the_same_paper_and_cannot_contest(repo, monkeypatch):
    two_edits(repo, monkeypatch, True)
    rv = review.active(repo)
    latest = exchange.read(rv)
    item = latest["items"][0]["id"]
    target = exchange.placement(rv, latest, item)
    assert target["quote"] == "demonstrates"
    with pytest.raises(ScrivError, match="latest"):
        exchange.placement(rv, exchange.read(rv, 1), item)
    edit(repo, "132", "140")
    with pytest.raises(StaleRevision):
        exchange.comment(rv, item, "Still correct?", target["rev"])
    t = exchange.comment(rv, item, "Still correct?", rv.rev())
    assert t["anchor"]["exact"] == target["quote"]
    assert rv.rec["changes"][0]["decision"] == "accepted"
    edit(repo, "demonstrates", "negates")
    with pytest.raises(ScrivError, match="changed"):
        exchange.placement(rv, latest, item)


def test_unchanged_missing_dependency_is_visible_in_both_versions(repo):
    git(repo, "rm", "refs.bib")
    git(repo, "commit", "-qm", "Missing bibliography in the received manuscript")
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "commit", "-q", "--allow-empty", "-m", "No edit")
    second = git(repo, "rev-parse", "HEAD").strip()
    result = exchange.between(repo, "exercise", {"commit": first, "turn": 1}, {"commit": second, "turn": 2})
    assert not result["files"]
    for sha in (first, second):
        assert any(sha[:10] in issue and "refs.bib" in issue for issue in result["coverage"]["issues"])
    assert "refs.bib" in exchange.describe(result)


def test_snapshot_paths_are_checked_in_git_and_live_paths_on_disk(repo, tmp_path):
    from scrivmark import compare, config, evidence

    first = git(repo, "rev-parse", "HEAD").strip()
    edit(repo, "120 burrows", "132 burrows")
    git(repo, "commit", "-qam", "Correct the count")
    second = git(repo, "rev-parse", "HEAD").strip()
    # A later working copy points elsewhere. A saved comparison still has
    # both regular files and must neither use nor reject the old one.
    outside = tmp_path / "unrelated.md"
    outside.write_text("private placeholder outside the repository")
    (repo / "paper.md").unlink()
    (repo / "paper.md").symlink_to(outside)
    with pytest.raises(ScrivError, match="outside"):
        config.load(repo)
    result = exchange.between(repo, "exercise", {"commit": first, "turn": 1}, {"commit": second, "turn": 2})
    assert result["coverage"]["issues"] == []
    assert [(x["before"], x["after"]) for x in result["items"]] == [("120", "132")]
    assert "120 burrows" in evidence.Library(repo, first).texts["paper.md"]
    assert "132 burrows" in evidence.Library(repo, second).texts["paper.md"]
    whole = compare.compare_refs(repo, first, second)
    assert "132" in whole["html"] and whole["files_changed"] == ["paper.md"]
    assert "private placeholder" not in json.dumps([result, whole])
    for bad in ("../x", "/x", ".git/config", "./", "reviews/private.json", ".scrivmark/cache", "scrivmark.toml"):
        with pytest.raises(ScrivError):
            config.load_text(repo, "[manuscript]\nfiles = " + json.dumps([bad]), snapshot=True)
