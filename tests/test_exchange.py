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
    assert cli("exchange")["items"] == []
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
    assert [item["line"] for item in cli("exchange")["items"]] == [23, 443]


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
