"""The same files and conversation reach the recipient and appear at closure."""
import json
from copy import deepcopy

import pytest
from starlette.testclient import TestClient

from conftest import git, edit
from test_exchange import cli, hand_back, two_edits
from scrivmark import exchange, gitutil, previews, review, rounds
from scrivmark.errors import ScrivError
from scrivmark.server import Viewer, build_app


def reviewed(repo, monkeypatch):
    rid = cli("start")["id"]
    edit(repo, "proves", "suggests")
    t = cli("comment", "paper.md", "--quote", "120 burrows", "--body", "Which quantity?")
    pf = cli("return", "--dry-run", "--no-push")
    first = pf["comparisons"]["outgoing"]
    assert first["from"]["turn"] == 0 and first["to"]["tree"]
    assert first["decisions"][0]["proposed"] == "suggests"
    assert first["threads"][0]["quote"] == "120 burrows"
    hand_back(monkeypatch, rid)
    cli("accept", "--all", "--because", "Agreed.")
    cli("reply", t["id"], "--body", "Counted again.")
    cli("resolve", t["id"])
    edit(repo, "120 burrows", "132 burrows")
    edit(repo, "suggests", "demonstrates")
    return rid


def equivalent(a, b):
    for key in ("items", "files", "threads", "decisions", "answers"):
        def content(d):
            return [{k: v for k, v in x.items() if k not in ("id", "item_id")} for x in d[key]]
        assert content(a) == content(b)
    assert a["counts"] == b["counts"]


@pytest.mark.parametrize("direct", [True, False])
def test_what_they_receive_matches_the_preview_and_the_sealed_paper(repo, monkeypatch, tmp_path, direct):
    rid = reviewed(repo, monkeypatch)
    before = (git(repo, "ls-files", "-s"), git(repo, "show-ref"), git(repo, "diff"))
    pf = cli("close" if direct else "respond", "--dry-run", "--no-push")
    sending = pf["comparisons"]["outgoing"]
    assert [i["before"] for i in sending["items"]] == ["suggests", "120"]
    assert sending["decisions"][0]["outcome"] == "different"
    assert sending["threads"][0]["messages"][-1]["body"] == "Counted again."
    assert before == (git(repo, "ls-files", "-s"), git(repo, "show-ref"), git(repo, "diff"))
    if not direct:
        cli("respond", "--no-push", "--confirm", pf["confirmation"])
        monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
        equivalent(sending, cli("exchange"))
        pf = cli("close", "--dry-run", "--no-push")
        assert not pf["comparisons"]["outgoing"]["items"]
    candidate = pf["comparisons"]["candidate"]
    assert candidate["from"]["commit"] == gitutil.rev(repo, "main")
    assert [i["before"] for i in candidate["items"]] == ["proves", "120"]
    done = cli("close", "--no-push", "--confirm", pf["confirmation"])
    assert done["closure"]["status"] == "merged_local"
    assert done["closure"]["merge_paths"] == []
    source = done["closure"]["closed_source"]
    assert git(repo, "rev-parse", source + "^{tree}").strip() == pf["tree"]
    edit(repo, "132", "142")
    git(repo, "commit", "-qam", "Later work")
    archive = tmp_path / "student"
    git(tmp_path, "clone", "-q", "--no-tags", "--single-branch", "--no-local", str(repo), str(archive))
    monkeypatch.chdir(archive)
    sealed = cli("exchange", rid, "--closure", "closed")
    assert sealed["to"]["commit"] == source and sealed["closure"]["later_paths"] == ["paper.md"]
    equivalent(sending, sealed)
    assert cli("exchange", rid, "--closure", "merge")["files"] == []
    assert cli("exchange", rid, "--closure", "later")["items"][0]["after"] == "142"
    assert not (archive / ".scrivmark").exists()


def test_refresh_before_responding_or_showing_changed_asset(repo, monkeypatch):
    rid = reviewed(repo, monkeypatch)
    viewer = Viewer(repo)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    q = {"step": "respond", "push": 0}
    pf = client.get("/api/preflight", params=q).json()
    query = dict(q, preview="outgoing", confirmation=pf["confirmation"])
    shown = client.get("/api/preflight", params=query).json()
    assert shown == cli("respond", "--dry-run", "--no-push")["comparisons"]["outgoing"]
    source = client.get("/api/preflight", params=dict(query, source=shown["items"][0]["id"])).json()
    assert "+We visited 132 burrows" in source["diff"]
    image = next(p for p in repo.rglob("*") if p.suffix in (".png", ".svg", ".jpg"))
    image.write_bytes(image.read_bytes()+b"\n")
    assert client.get("/api/preflight", params=query).status_code == 409
    assert client.post("/api/round/respond", json=dict(rev=pf["rev"], push=False,
                       confirmation=pf["confirmation"])).status_code == 409
    assert review.active(repo).id == rid and review.active(repo).status == "returned"


def test_archive_does_not_see_a_pending_intent_or_newer_local_answer(repo, monkeypatch):
    two_edits(repo, monkeypatch, False)
    rv = review.active(repo)
    a = review.add_ask(rv, review.anchor_quote(rv, "paper.md", "120 burrows"), "Verify?", "BWB")
    review.update_ask(rv, a["id"], answer="Verified at closure.", done=True, by="Named agent")
    review.add_ask(rv, a["anchor"], "PRIVATE UNANSWERED", "BWB")
    pf = cli("close", "--dry-run", "--no-push")
    assert pf["asks"][0]["done"] and "PRIVATE UNANSWERED" not in json.dumps(pf)
    cli("close", "--no-push", "--confirm", pf["confirmation"])
    private = deepcopy(pf["asks"])
    private[0]["answer"] = "PRIVATE LATER ANSWER"
    (repo / rv.asks_rel).write_text(json.dumps(private))
    intent = repo / ".scrivmark" / "_" / "intent.json"
    intent.write_text("DO NOT RECOVER")
    d = cli("exchange", rv.id, "--closure", "closed")
    assert "PRIVATE" not in json.dumps(d)
    assert d["answers"][0]["answer"] == "Verified at closure."
    assert intent.read_text() == "DO NOT RECOVER"
    assert not exchange.read(review.active(repo, rv.id))["answers"]
    old = review.active(repo, rv.id)
    old.rec["round"].pop("closed_source")
    with pytest.raises(ScrivError, match="unverified"):
        previews.closure(old)


def test_no_candidate_until_a_second_deliberate_preview(repo, monkeypatch):
    rid = reviewed(repo, monkeypatch)
    git(repo, "commit", "-qam", "Reply")
    git(repo, "checkout", "-q", "main")
    edit(repo, "# Methods", "# Methods and materials")
    git(repo, "commit", "-qam", "Independent target edit")
    git(repo, "checkout", "-q", f"review/{rid}")
    rv = review.active(repo)
    pf = rounds.preflight(repo, step="close")
    assert not pf["candidate_tree"] and not pf["ready"]
    with pytest.raises(ScrivError, match="unavailable"):
        previews.preview(rv, pf, "candidate")
    trial = cli("integrate", "--dry-run")
    assert "materials" in trial["comparisons"]["incoming"]["items"][0]["after"]
    assert "# Methods and materials" not in rv.text("paper.md")
    cli("integrate", "--confirm", trial["confirmation"])
    updated = cli("close", "--dry-run", "--no-push")
    assert review.active(repo).rec["changes"][0]["decision"] == "accepted"
    assert updated["candidate_tree"] and updated["target_commit"] == trial["target_commit"]
    assert "materials" not in json.dumps([x["after"] for x in updated["comparisons"]["candidate"]["items"]])


def test_recovery_is_deliberate_and_previews_never_apply_pending_writes(repo):
    from scrivmark import state
    rv = rounds.start(repo)
    original = rv.text("paper.md")
    pending = original.replace("120 burrows", "129 burrows")
    ip = state._intent_path(repo)
    ip.write_text(json.dumps({"head": state._head(repo), "files": {"paper.md": {
        "pre": state._digest(original), "post": state._digest(pending), "data": pending}}}))
    pf = rounds.preflight(repo)
    assert not pf["ready"] and pf["pending_write"] and ip.exists() and rv.text("paper.md") == original
    assert cli("recover", "--expect", rv.rev())["recovered"]
    assert not ip.exists() and rv.text("paper.md") == pending
    assert not cli("recover")["recovered"] and rounds.preflight(repo)["ready"]


def test_different_saved_answers_are_preserved_and_confirmed_once(repo, monkeypatch):
    rv = rounds.start(repo)
    q = review.add_ask(rv, review.anchor_quote(rv, "paper.md", "120 burrows"), "Verify?", "BWB")
    review.update_ask(rv, q["id"], answer="Original account.", by="A")
    hand_back(monkeypatch, rv.id)
    review.update_ask(review.active(repo), q["id"], answer="Other account.", by="B")
    pf = cli("respond", "--dry-run", "--no-push")
    assert [a["answer"] for a in pf["asks"]] == ["Original account.", "Other account."]
    assert any("different saved answers" in s for s in pf["notes"])
    cli("respond", "--no-push", "--confirm", pf["confirmation"])
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    assert cli("close", "--dry-run", "--no-push")["asks"] == pf["asks"]
    assert sum(a["new"] for a in cli("exchange")["answers"]) == 1
