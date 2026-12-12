"""Draft decisions must mean the same thing in a dry run, the viewer and the source."""

import json

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from conftest import git
from scrivmark import record, review, rounds, state
from scrivmark.cli import app
from scrivmark.errors import Conflict, ScrivError, StaleRevision
from scrivmark.server import Viewer, build_app


def start(repo, text):
    (repo / "paper.md").write_text(text)
    git(repo, "commit", "-qam", "Fixture")
    return rounds.start(repo)


def propose(rv, quote, replacement, by, comment=""):
    return review.add_draft(rv, review.anchor_quote(rv, "paper.md", quote), comment, replacement, by=by)["id"]


def cli(*args, code=0):
    r = CliRunner().invoke(app, ["keep", *args, "--json"])
    assert r.exit_code == code, (r.stdout, r.exception)
    return json.loads(r.stdout)


@pytest.mark.parametrize("reverse", [False, True])
def test_compare_skips_competitors_in_either_order_and_agrees_across_clients(repo, reverse):
    rv = rounds.start(repo)
    alternatives = [("suggests that", "A"), ("asks whether", "B")]
    if reverse:
        alternatives.reverse()
    ids = {by: propose(rv, "proves that", wording, by, f"Reason {by}.") for wording, by in alternatives}
    typo = propose(rv, "should should", "should", "C")
    note = propose(rv, "three occasions", None, "D", "List dates.")
    before = rv.rev()
    plan = cli("--all", "--dry-run")
    assert before == plan["rev"] == rv.rev()
    assert plan["counts"] == dict(wordings=1, comments=1, conflicts=1, same_sentence=0, stale=0, drop=0)
    assert set(plan["groups"][0]) == set(ids.values())
    assert {d["id"] for d in plan["left"]} == set(ids.values())
    viewer = Viewer(repo)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    assert client.post("/api/draft/preview", json={"rev": before}).json() == plan
    tamper = {"action": "apply", "rev": before, "confirmation": plan["confirmation"],
              "choices": [{"id": ids["A"], "action": "keep"}]}
    assert client.post("/api/draft", json=tamper).status_code == 409 and rv.rev() == before
    assert cli(typo, *ids.values(), code=1)["kept"] == [] and rv.rev() == before
    kept = cli("--all", "--confirm", plan["confirmation"])
    assert set(kept["kept"]) == {typo, note}
    assert "proves that" in rv.text("paper.md") and "should should" not in rv.text("paper.md")
    chosen = cli(ids["B"], "--dry-run")
    assert "asks whether wombats" in chosen["paragraphs"][0]["after"]
    cli(ids["B"], "--confirm", chosen["confirmation"])
    assert "asks whether wombats" in rv.text("paper.md")
    assert [d["id"] for d in review.drafts(rv)] == [ids["A"]]
    assert cli("--all", "--dry-run")["counts"]["stale"] == 1
    with pytest.raises(ScrivError, match="draft"):
        rounds.return_round(repo, push=False)


def test_choose_two_nonadjacent_vertices_and_recover_an_interrupted_save(repo, monkeypatch):
    rv = start(repo, "North east south west.\n")
    a = propose(rv, "North east", "The coast", "A", "Coast.")
    b = propose(rv, "east south", "central", "B", "Centre.")
    c = propose(rv, "south west", "was cooler", "C", "Temperature.")
    plan = review.draft_plan(rv)
    assert plan["counts"]["conflicts"] == 1 and set(plan["groups"][0]) == {a, b, c}
    assert {i["id"]: i["conflicts"] for i in plan["items"]} == {a: [b], b: [a, c], c: [b]}
    choices = [{"id": x, "action": "keep"} for x in (a, c)]
    preview = review.draft_plan(rv, choices)
    assert preview["paragraphs"][0]["after"] == "The coast was cooler."
    assert [i["id"] for i in preview["left"]] == [b]
    original = state.atomic_write
    saved = []

    def interrupted(path, body):
        if path == repo / rv.record_rel:
            raise OSError("interrupted")
        if path == repo / "paper.md":
            saved.append(body)
        original(path, body)

    with monkeypatch.context() as m:
        m.setattr(state, "atomic_write", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            review.keep_drafts(rv, "BWB", choices, preview["rev"], preview["confirmation"])
    assert saved == ["The coast was cooler.\n"]
    assert state.recover(repo) == [rv.record_rel] and state.recover(repo) == []
    rv = review.active(repo)
    assert rv.text("paper.md") == saved[0]
    assert [d["id"] for d in review.drafts(rv)] == [b]
    assert [(t["anchor"]["exact"], t["messages"][0]["drafted_by"]) for t in rv.rec["threads"]] == [
        ("The coast", "A"), ("was cooler", "C")]
    assert [e["by"] for e in rv.rec["drafted_edits"]] == ["A", "C"]
    record.validate(rv.rec)


def test_disjoint_changes_can_reverse_each_other(repo):
    rv = start(repo, "We did not exclude controls. The index was was low.\n")
    a = review.add_draft(rv, review.anchor_at(rv, "paper.md", 7, 11), "", "", by="A")["id"]
    b = propose(rv, "exclude", "include", "B")
    typo = propose(rv, "was was", "was", "C")
    plan = cli("--all", "--dry-run")
    assert plan["counts"]["same_sentence"] == 1 and plan["groups"] == []
    assert plan["combinations"][0]["after"] == "We did include controls. The index was was low."
    assert cli("--all")["kept"] == [typo]
    assert rv.text("paper.md") == "We did not exclude controls. The index was low.\n"
    both = cli(a, b, code=1)
    assert both["confirm_required"] and both["paragraphs"][0]["after"] == "We did include controls. The index was low."
    assert cli(a, "--confirm", both["confirmation"], code=1)["kept"] == []
    assert "did not exclude" in rv.text("paper.md")
    cli(b, a, "--confirm", both["confirmation"])
    assert rv.text("paper.md") == "We did include controls. The index was low.\n"


def test_same_point_insertions_compete_and_do_not_accumulate(repo):
    rv = start(repo, "Results differ.\n")
    anchor = review.anchor_at(rv, "paper.md", 8, 8)
    ids = [review.add_draft(rv, anchor, "", w, by="A")["id"] for w in ("may ", "could ")]
    plan = review.draft_plan(rv)
    assert plan["counts"]["conflicts"] == 1 and not plan["edits"]
    assert cli(*ids, code=1)["kept"] == []
    cli(ids[1])
    assert not review.keep_all(rv, "BWB")["kept"]
    assert rv.text("paper.md") == "Results could differ.\n"


def test_private_alternative_to_publishing_draft_history(repo):
    rv = rounds.start(repo)
    did = propose(rv, "proves that", "PRIVATE MARKER", "A", "First rationale.")
    review.revise_draft(rv, did, body="Caution.", clear_wording=True)
    plan = cli("--all", "--dry-run")
    assert plan["items"][0]["shared"]["history"][0]["wording"] == "PRIVATE MARKER"
    assert cli("--all", code=1)["confirm_required"]
    assert "PRIVATE MARKER" not in (repo / rv.record_rel).read_text()
    posted = cli(did, "--separate-comment", "Check directional inference.")
    assert not posted["kept"] and posted["comments"][0]["messages"][0]["drafted_by"] == "A"
    assert "PRIVATE MARKER" not in (repo / rv.record_rel).read_text()
    assert [d["id"] for d in review.drafts(rv)] == [did]
    assert cli("--all", "--confirm", plan["confirmation"], code=1)["kept"] == []
    refreshed = cli(did, "--comment-only", "--dry-run")
    out = cli(did, "--comment-only", "--confirm", refreshed["confirmation"])
    assert out["comments"][0]["messages"][0]["draft_history"] == refreshed["items"][0]["shared"]["history"]
    assert not review.drafts(rv) and "proves that" in rv.text("paper.md")


def test_apply_rechecks_exact_choices_and_source_including_editor_changes(repo):
    rv = rounds.start(repo)
    a = propose(rv, "proves that", "suggests", "A")
    b = propose(rv, "should should", "should", "B")
    choices = [{"id": a, "action": "keep", "wording": "asks whether"}, {"id": b, "action": "drop"}]
    p = review.draft_plan(rv, choices)
    with pytest.raises(StaleRevision):
        review.keep_drafts(rv, "BWB", [dict(choices[0], wording="claims"), choices[1]], p["rev"], p["confirmation"])
    (repo / "paper.md").write_text(rv.text("paper.md").replace("proves that", "suggests"))
    with pytest.raises(StaleRevision):
        review.keep_drafts(rv, "BWB", choices, p["rev"], p["confirmation"])
    with pytest.raises(Conflict):
        review.keep_drafts(rv, "BWB", choices)
    assert {d["id"] for d in review.drafts(rv)} == {a, b}
    assert "suggests" in rv.text("paper.md") and "should should" in rv.text("paper.md")


def test_uncertain_boundary_and_multiple_contributors(repo):
    rv = start(repo, "📊 The trials of Martin et al. Also found no difference.\n")
    a = propose(rv, "trials", "experiments", "A", "Study type.")
    propose(rv, "no difference", "a difference", "B")
    review.revise_draft(rv, a, wording="studies", by="C")
    assert cli("--all", "--dry-run")["counts"]["same_sentence"] == 1
    plan = cli(a, "--dry-run")
    out = cli(a, "--confirm", plan["confirmation"])
    msg = out["comments"][0]["messages"][0]
    assert msg["drafted_by"] == "C" and msg["draft_history"][0]["by"] == "A"
    assert set(review.agents(review.active(repo))) == {"A", "B", "C"}
    assert rv.text("paper.md").startswith("📊 The studies")


def test_draft_choice_survives_a_rewritten_response_and_clone(repo, monkeypatch, tmp_path):
    """One real round across all three surfaces, without sharing the losing draft."""
    rv = rounds.start(repo)
    a = propose(rv, "proves", "suggests", "A", "Limited replication.")
    b = propose(rv, "proves", "PRIVATE ALTERNATIVE", "B")
    plan = cli(a, "--dry-run")
    cli(a, "--confirm", plan["confirmation"])
    review.drop_all(review.active(repo), did=b)
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    rounds.open_round(repo, rv.id)
    author = review.active(repo)
    thread = author.rec["threads"][0]
    review.decide(author, "c1", "accepted", "SS")
    review.reply(author, thread["id"], "Reanalysed.", "SS")
    review.set_thread(author, thread["id"], "resolved", who="SS")
    source = repo / "paper.md"
    source.write_text(source.read_text().replace("suggests that", "demonstrates that"))
    rounds.respond(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    rounds.close_round(repo, push=False)
    checkout = tmp_path / "reader"
    git(tmp_path, "clone", "--no-local", "--single-branch", "--no-tags", "-q", str(repo), str(checkout))
    from scrivmark import exchange
    result = exchange.read(review.active(checkout, rv.id))
    decision, = result["decisions"]
    assert (decision["proposed"], decision["received"], decision["outcome"]) == ("suggests", "demonstrates", "different")
    assert result["threads"][0]["messages"][1]["body"] == "Reanalysed."
    assert result["items"][0]["threads"] == [thread["id"]]
    assert "PRIVATE ALTERNATIVE" not in json.dumps(result) + (checkout / rv.record_rel).read_text()
    assert not (checkout / ".scrivmark").exists()
