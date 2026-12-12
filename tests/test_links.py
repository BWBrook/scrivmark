"""Shared evidence has an immutable origin, separate from the current wording."""
import copy
import json
from pathlib import Path

import pytest

from conftest import edit, git
from test_exchange import cli, hand_back, respond
from test_evidence import TABLE, FIGURE, REFERENCE
from scrivmark import evidence, exchange, links, review, rounds, record
from scrivmark.errors import ScrivError, StaleRevision


def attach(repo, addr=TABLE, tid=None):
    rv = review.active(repo)
    item = evidence.Library(repo).detail(addr)
    return links.attach(rv, rv.rev(), item=item, tid=tid,
                        anchor=review.anchor_quote(rv, "paper.md", "120 burrows"), body="Is this total consistent?")


def test_changed_evidence_is_news_even_if_resolved_and_without_new_messages(repo, monkeypatch, tmp_path):
    rid = cli("start")["id"]
    t = attach(repo)
    cli("resolve", t["id"])
    assert t["links"][0]["revision"] == "working"
    hand_back(monkeypatch, rid)
    first = review.active(repo).rec
    link = first["threads"][0]["links"][0]
    assert link["revision"] == first["round"]["returned"]
    assert link["blob"] == git(repo, "rev-parse", link["revision"] + ":paper.md").strip()
    edit(repo, "30 |      0.40", "42 |      0.40")
    rv = review.active(repo)
    assert review.threads(rv)[0]["links"][0]["state"] == "changed"
    preview = cli("respond", "--no-push", "--dry-run")["comparisons"]["outgoing"]
    assert preview["counts"]["evidence"] == 1
    respond(monkeypatch)
    result = cli("exchange")
    thread = result["threads"][0]
    assert thread["new"] and thread["links"][0]["new"] and thread["status"] == "resolved"
    assert result["counts"]["messages"] == 0 and result["counts"]["evidence"] == 1
    assert thread["links"][0]["state"] == "changed"
    assert thread["quote"] == thread["received"] == "120 burrows"
    assert review.active(repo).rec["threads"][0]["links"][0] == link
    clone = tmp_path / "clone"
    git(repo, "clone", "--single-branch", "-q", str(repo), str(clone))
    elsewhere = exchange.read(review.active(clone))
    assert elsewhere["threads"][0]["links"] == thread["links"]
    pair = links.Reader(clone).compare(link, elsewhere["to"]["commit"])
    assert pair["original"]["table"]["rows"][0][1] == "30"
    assert pair["current"]["table"]["rows"][0][1] == "42"
    assert not (clone / ".scrivmark").exists()
    hand_back(monkeypatch, rid)
    assert not cli("exchange")["threads"][0]["new"]
    assert cli("exchange")["counts"]["evidence"] == 0


def test_unsealed_changes_must_be_repaired_without_moving_the_thread(repo):
    rv = rounds.start(repo)
    t = attach(repo)
    edit(repo, "30 |      0.40", "42 |      0.40")
    before = git(repo, "rev-parse", "HEAD")
    pf = rounds.preflight(repo, push=False)
    assert not pf["ready"] and pf["link_problems"] and not any(b.get("forceable") for b in pf["blockers"])
    with pytest.raises(ScrivError, match="unsent attachment"):
        rounds.return_round(repo, push=False, confirmation=pf["confirmation"])
    assert git(repo, "rev-parse", "HEAD") == before
    rv = review.active(repo)
    item = evidence.Library(repo).detail(TABLE)
    new = links.attach(rv, rv.rev(), item=item, tid=t["id"], remove=t["links"][0]["id"])
    assert new["links"][0]["id"] != t["links"][0]["id"] and new["messages"] == t["messages"]
    assert rounds.preflight(repo, push=False)["ready"]
    rounds.return_round(repo, push=False)
    assert review.active(repo).rec["threads"][0]["links"][0]["object"] == item["object"]


def test_asset_change_refuses_stale_attachment_reply_and_agent_draft(repo, monkeypatch):
    rv = rounds.start(repo)
    item = evidence.Library(repo).detail(FIGURE)
    marker = repo / item["asset"]
    data = marker.read_bytes()
    anchor = review.anchor_quote(rv, "paper.md", "120 burrows")
    rev = rv.rev()
    marker.write_bytes(data + b"\n")
    assert rv.rev() == rev  # this figure has no link yet
    with pytest.raises(StaleRevision):
        links.attach(rv, rev, item=item, anchor=anchor, body="Why?")
    assert not review.active(repo).rec["threads"]
    marker.write_bytes(data)
    t = attach(repo, FIGURE)
    rv = review.active(repo)
    rev = rv.rev()
    marker.write_bytes(data + b"\n")
    assert rv.rev() != rev
    with pytest.raises(StaleRevision):
        review.reply(rv, t["id"], "Fine", "BWB", rev, "Check agent")
    with pytest.raises(StaleRevision):
        review.add_draft(rv, anchor, "Fine", None, rev, by="Check agent")
    with pytest.raises(StaleRevision, match="--expect"):
        review.reply(rv, t["id"], "Fine", "BWB", agent="Check agent")
    assert len(review.active(repo).rec["threads"][0]["messages"]) == 1 and review.drafts(rv) == []
    marker.write_bytes(data)
    hand_back(monkeypatch, rv.id)
    rv = review.active(repo)
    with pytest.raises(ScrivError, match="unsent"):
        links.attach(rv, rv.rev(), tid=t["id"], remove=t["links"][0]["id"])
    marker.write_bytes(data + b"\n")
    confirm = cli("respond", "--no-push", "--dry-run")["confirmation"]
    respond(monkeypatch, "--confirm", confirm)
    assert cli("exchange")["threads"][0]["links"][0]["state"] == "changed"


def test_record_rejects_unbounded_or_external_link_fields_and_unresolved_labels(repo):
    rounds.start(repo)
    t = attach(repo)
    paper = repo / "paper.md"
    table = evidence.Library(repo).detail(TABLE)["text"]
    paper.write_text(paper.read_text() + "\n\n" + table + "\n")
    rec = review.active(repo).rec
    assert links.Reader(repo).summary(t["links"][0])["state"] == "ambiguous"
    paper.write_text(paper.read_text().replace(table, ""))
    assert links.Reader(repo).summary(t["links"][0])["state"] == "missing"
    for change in ({"file": "/tmp/image"}, {"file": "../foo"}, {"asset": "reviews/other.json"},
                   {"revision": "HEAD"}, {"text": "hidden material"}, {"label": "a"*300}):
        bad = copy.deepcopy(rec)
        bad["threads"][0]["links"][0].update(change)
        with pytest.raises(ScrivError):
            record.validate(bad)
    assert "North-west" not in json.dumps(t["links"])
    with pytest.raises(ScrivError):
        record.load(repo, "../paper")


def test_passage_anchor_and_reference_reappear_at_closure(repo, monkeypatch):
    rv = rounds.start(repo)
    book = evidence.Library(repo)
    address = book.choices("practice note asks")["options"][0]
    start = book.detail(address)["text"].index("occupancy")
    t = attach(repo, dict(address, span=[start, start+9]))
    attach(repo, REFERENCE, tid=t["id"])
    cli("resolve", t["id"])
    hand_back(monkeypatch, rv.id)
    edit(repo, "occupancy differs", "use differs")
    edit(repo, "MacKenzie", "Example", "refs.bib")
    cli("close", "--no-push")
    final = cli("exchange", rv.id, "--closure", "closed")
    assert [link["state"] for link in final["threads"][0]["links"]] == ["changed", "changed"]
    assert final["threads"][0]["status"] == "resolved"


def test_focused_item_cli_matches_api_and_live_role_and_inbox(repo, monkeypatch, tmp_path):
    from scrivmark import hub
    from scrivmark.server import Viewer, build_app
    from starlette.testclient import TestClient

    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "isolated"))
    hub.set_roots([str(tmp_path)])
    rv = rounds.start(repo)
    thread = attach(repo)
    cli("comment", "paper.md", "--quote", "imperfect detection", "--body", "OTHER-QUESTION")
    hand_back(monkeypatch, rv.id)
    action = cli("inbox")[0]
    assert action["project"] == repo.name and action["role"] == "author"
    assert action["action"] == "Review threads" and not action["response"]
    data = cli("exchange")
    entry = data["threads"][0]["item_id"]
    packet = cli("exchange", "--item", entry)
    assert len(packet["threads"]) == 1 and "OTHER-QUESTION" not in json.dumps(packet)
    assert "The numbers in this note" not in json.dumps(packet)
    assert packet["evidence"][0]["original"]["line"] > 0
    assert "reply" in packet["allowed_actions"] and packet["role"] == "author"
    viewer = Viewer(repo)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    assert packet == client.get("/api/exchange", params={"item": entry}).json()
    assert client.get("/api/exchange", params={"item": "no-such-item"}).status_code == 409
    cli("reply", thread["id"], "--body", "Four rows of thirty.", "--by", "Verifier", "--expect", packet["rev"])
    respond(monkeypatch)
    historical = cli("exchange", "--turn", "1", "--item", thread["id"])
    assert historical["allowed_actions"] == ["inspect"] and historical["rev"] is None
    assert "Four rows" not in json.dumps(historical)
    assert cli("inbox")[0]["response"]
    assert cli("exchange", "--item", thread["id"])["threads"][0]["messages"][-1]["agent"] == "Verifier"


def test_image_replaced_during_attachment_never_becomes_thread(repo, monkeypatch):
    rv = rounds.start(repo)
    image = repo / "figures/burrows.svg"
    marker = image.read_bytes()
    item = evidence.Library(repo).detail(FIGURE)
    anchor = review.anchor_quote(rv, "paper.md", "120 burrows")
    saved = record.dumps
    def external_write(rec):
        image.write_bytes(marker + b"\n")
        return saved(rec)
    monkeypatch.setattr(record, "dumps", external_write)
    with pytest.raises(StaleRevision):
        links.attach(rv, rv.rev(), item=item, anchor=anchor, body="Has the interval moved?")
    assert review.active(repo).rec["threads"] == []


def test_agent_can_inspect_and_share_just_an_evidence_identity(repo, monkeypatch):
    rv = rounds.start(repo)
    tid = cli("comment", "paper.md", "--quote", "120 burrows", "--body", "Add a source.")["id"]
    table = cli("evidence", "tbl-occupancy")
    assert table["table"]["columns"] == [1]
    assert "image" not in cli("evidence", "fig-burrows")
    assert cli("evidence", "--find", "sunny aspects")["options"][0]["section"] == "Methods"
    shared = cli("evidence", "tbl-occupancy", "--object", table["object"], "--expect", table["rev"],
                 "--thread", tid, "--by", "Checker")
    assert "table" not in shared["links"][0] and "Checker" in review.agents(review.active(repo))
    link = shared["links"][0]
    cli("evidence", "--thread", tid, "--remove", link["id"], "--expect", review.active(repo).rev())
    assert not review.active(repo).rec["threads"][0].get("links")
    hand_back(monkeypatch, rv.id)
    edit(repo, "30 |      0.40", "42 |      0.40")
    assert cli("evidence", "tbl-occupancy", "--turn", "1")["object"] == table["object"]
    assert cli("evidence", "tbl-occupancy")["object"] != table["object"]


def test_focus_bounds_long_shared_discussions_and_marks_omissions(repo, monkeypatch):
    rid = cli("start")["id"]
    tid = cli("comment", "paper.md", "--quote", "120 burrows", "--body", "Question.")["id"]
    rv = review.active(repo)
    for i in range(30):
        review.reply(rv, tid, "🌿"*2000 if i < 29 else "Last reply.", "BWB")
    hand_back(monkeypatch, rid)
    packet = cli("exchange", "--item", tid)
    assert packet["truncated"] and len(json.dumps(packet)) < 65000
    assert packet["threads"][0]["messages"][-1]["body"] == "Last reply."
