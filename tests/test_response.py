"""Keep the chosen extract and the archival record on their respective sides of the privacy boundary."""
import json

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from conftest import edit, git
from test_exchange import cli, hand_back, respond, two_edits
from test_links import attach, FIGURE
from scrivmark import export, review, response, server
from scrivmark.cli import app
from scrivmark.errors import ScrivError, StaleRevision


def session(repo):
    viewer = server.Viewer(repo)
    c = TestClient(server.build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    return c


def private_question(repo, monkeypatch, *, picture=False):
    rid = cli("start")["id"]
    t = attach(repo)
    if picture:
        t = attach(repo, FIGURE, t["id"])
    rv = review.active(repo)
    q = review.add_ask(rv, t["anchor"], "SECRETARCHIVEQUESTION", "BWB")
    review.update_ask(rv, q["id"], answer="SECRETARCHIVEANSWER", done=True, by="AGENTSECRET", expect=rv.rev())
    review.add_ask(rv, t["anchor"], "UNANSWEREDSECRET", "BWB")
    review.comment(rv, t["anchor"], "OTHERSECRET", "BWB")
    edit(repo, "The data was", "UNSELECTEDSECRET")
    hand_back(monkeypatch, rid)
    cli("accept", "--all")
    cli("reply", t["id"], "--body", "I rechecked these rows.", "--by", "ACCOUNTSECRET", "--expect", review.active(repo).rev())
    for hidden in ("<span hidden>HTMLSECRET</span>", "/Users/PATHSECRET/otherProject",
                   "[link](file:///private/LINKSECRET)", "EMAILSECRET@domain.org", "<!--COMMENTSECRET-->"):
        cli("reply", t["id"], "--body", hidden, "--expect", review.active(repo).rev())
    edit(repo, "30 |      0.40", "42 |      0.40")
    respond(monkeypatch)
    return rid, t


def test_selected_files_use_only_the_chosen_shared_points(repo, monkeypatch):
    rid, t = private_question(repo, monkeypatch)
    rv = review.active(repo)
    rv.rec["round"]["statement"] = "STATEMENTSECRET"
    (repo / rv.record_rel).write_text(json.dumps(rv.rec))
    (repo / rv.drafts_rel).write_text('[{"body":"DRAFTSECRET"}]')
    edit(repo, "42 |      0.40", "99 |      0.40")
    info = cli("export", "--list-points")
    link = t["links"][0]["id"]
    call = ["export", "--point", t["id"], "--evidence", link]
    selected = response.Response(rv)
    output = selected.render([t["id"]], [link])
    assert output["omissions"] == 5 and not output["images"]
    for name, flags in [("markdown", []), ("html", ["--html"])]:
        text = output[name]
        result = CliRunner().invoke(app, [*call, *flags])
        assert result.exit_code == 0 and result.output == text
        assert "SECRET" not in text and "Barry" not in text and "Student" not in text
        assert "t@example.org" not in text and str(repo) not in text and "paper.md" not in text
        assert "Is this total" in text and "I rechecked" in text and "42" in text and "0.40" in text
        assert "Discussion · open" in text and "Methods" in text and "changed since attachment" in text
        assert "revision " + info["revision"] in text and "Agent assistance" in text
    assert "http:" not in output["html"] and "https:" not in output["html"] and "<script" not in output["html"]
    assert "0.40" not in selected.render([t["id"]], [])["html"]
    client = session(repo)
    params = {"round": rid}
    assert client.get("/api/record", params=params).json() == info
    b = dict(params, selection=info["key"], points=[t["id"]], evidence=[link])
    assert client.post("/api/extract", json=b).json() == output
    assert client.post("/api/extract", json=dict(b, selection="other-project")).status_code == 409
    for edits in (dict(points=[]), dict(points=["*"]), dict(points=["c1"]), dict(pictures=[link]),
                  dict(evidence=["../private"]), dict(evidence=[link,link]), dict(points=None)):
        assert client.post("/api/extract", json=dict(b, **edits)).status_code == 400
    assert "SECRETARCHIVEANSWER" in export.markdown(rv)


def test_full_record_tracks_forced_closure_and_later_target_work(repo, monkeypatch, tmp_path):
    rid, t = private_question(repo, monkeypatch)
    cli("close", "--force", "--no-push")
    edit(repo, "120 burrows", "54321 burrows")
    git(repo, "commit", "-qam", "intervening work")
    clone = tmp_path / "later"
    git(repo, "clone", "--single-branch", "-q", str(repo), str(clone))
    archived = export.archived(clone, rid)
    full = export.markdown(archived)
    for word in ("As proposed", "As received", "At closure", "SECRETARCHIVEANSWER",
                 "forced", t["id"], "comment thread(s) open", "1 further changed"):
        assert word in full
    assert "54321" not in full and "UNANSWEREDSECRET" not in full
    c = session(clone)
    q = dict(archive=1, round=rid)
    assert c.get("/api/summary", params=dict(q, format="md")).text == full
    assert c.get("/api/record", params=q).json()["closure"]["closed_commit"]
    for turn in [1,2]:
        result = c.get("/api/exchange", params=dict(q, turn=turn)).json()
        assert result["to"]["turn"] == turn and "54321" not in json.dumps(result)
    assert c.get("/api/exchange", params=dict(q, closure="later")).json()["items"][0]["after"] == "54321"
    assert c.get("/api/record", params=dict(q, round="../outside")).status_code == 400
    assert git(clone, "status", "--porcelain") == "" and not (clone / ".scrivmark").exists()
    archived.rec["round"].pop("closed_source")
    assert "Closure source unverified" in export.markdown(archived)
    assert "unverified" in response.overview(archived)["issue"]


def test_a_rewrite_can_be_selected_without_the_next_unsent_change(repo, monkeypatch):
    two_edits(repo, monkeypatch, True)
    selected = response.Response(review.active(repo))
    edit(repo, "demonstrates that", "SHOULDNEVERAPPEAR")
    entry = next(p for p in selected.catalogue()["points"] if "suggests" in p["title"])
    assert "wording differs" in entry["status"] and "demonstrates" in entry["title"]
    text = selected.render([entry["id"]], [])["html"]
    assert "suggests" in text and "demonstrates" in text and "Agreed." in text and "SHOULDNEVERAPPEAR" not in text
    assert "Table 1" not in text and "132 burrows" not in text
    assert "demonstrates" not in response.Response(review.active(repo), 1).render([entry["id"]], [])["html"]


def test_carry_is_a_fresh_single_verified_question(repo, monkeypatch):
    tid = two_edits(repo, monkeypatch, False)
    rid = review.active(repo).id
    cli("close", "--no-push")
    old = repo / "reviews" / f"{rid}.json"
    before = old.read_bytes()
    new = cli("start")["id"]
    rv = review.active(repo)
    plan = cli("carry", rid, tid)
    assert plan["round"] == new and plan["quote"] == "120 burrows"
    assert not review.active(repo).rec["threads"]
    with pytest.raises(StaleRevision):
        response.carry(rv, rid, tid, body="New body", expect=plan["rev"], confirmation=plan["confirmation"])
    edit(repo, "120 burrows", "120 burrows and 120 burrows")
    with pytest.raises(StaleRevision):
        response.carry(rv, rid, tid, expect=plan["rev"], confirmation=plan["confirmation"])
    assert "Several" in cli("carry", rid, tid)["issue"]
    opts = [rid, tid, "--file", "paper.md", "--quote", "120 burrows and", "--body", "Check this again?"]
    plan = cli("carry", *opts)
    fresh = cli("carry", *opts, "--expect", plan["rev"], "--confirm", plan["confirmation"])
    assert fresh["id"] != tid and fresh["carried_from"] == plan["origin"]
    assert fresh["status"] == "open" and fresh["anchor"]["exact"] == "120 burrows and"
    assert [m["body"] for m in fresh["messages"]] == ["Check this again?"]
    assert "Carried from" in export.markdown(review.active(repo))
    assert old.read_bytes() == before
    with pytest.raises(ScrivError, match="already"):
        response.carry(review.active(repo), rid, tid)


def test_small_changes_cannot_extract_hidden_target_or_metadata(repo, monkeypatch):
    source = repo / "paper.md"
    source.write_text(source.read_text() + "\nObserve this. <!-- OLDCOMMENT -->\n\n"
                      "Here is a [label](OLDTARGET).\n\nCount 3/4 burrows at 3 kg/ha.\n")
    git(repo, "commit", "-qam", "hidden fields")
    rid = cli("start")["id"]
    edit(repo, "OLDCOMMENT", "COMMENTSECRET")
    edit(repo, "OLDTARGET", "TARGETSECRET")
    edit(repo, "Sam Student", "METASECRET")
    edit(repo, "The data was", "The data were")
    hand_back(monkeypatch, rid)
    cli("accept", "--all")
    respond(monkeypatch)
    for turn in (1, 2):
        selected = response.Response(review.active(repo), turn)
        catalogue = selected.catalogue()
        assert "SECRET" not in json.dumps(catalogue)
        rendered = selected.render([p["id"] for p in catalogue["points"]], [])
        assert "SECRET" not in json.dumps(rendered) and "were" in rendered["html"]
        assert "OLDTARGET" not in rendered["html"] and "OLDCOMMENT" not in rendered["html"]
        if turn == 2:
            assert "Routine edits" in selected.render([p["id"] for p in catalogue["points"]], [],
                                                       compact=True)["html"]
    assert response._plain("Count 3/4 burrows at 3 kg/ha.") == "Count 3/4 burrows at 3 kg/ha."


def test_named_archive_uses_the_committed_record_even_if_local_copy_differs(repo, monkeypatch, tmp_path):
    two_edits(repo, monkeypatch, True)
    rid = review.active(repo).id
    cli("close", "--no-push")
    path = repo / "reviews" / f"{rid}.json"
    original = CliRunner().invoke(app, ["export", rid])
    assert original.exit_code == 0 and "demonstrates" in original.output
    changed = json.loads(path.read_text())
    changed["round"].update(status="responded", statement="ONLYLOCAL")
    path.write_text(json.dumps(changed))
    local = CliRunner().invoke(app, ["export", rid])
    assert local.exit_code == 0 and local.output == original.output
    external = tmp_path / "outside.json"
    path.rename(external)
    path.symlink_to(external)
    archived = CliRunner().invoke(app, ["export", rid])
    assert archived.exit_code == 0 and archived.output == original.output
    client = session(repo)
    got = client.get("/api/summary", params=dict(archive=1, round=rid, format="md"))
    assert got.status_code == 200 and got.text == original.output
    assert path.is_symlink() and "ONLYLOCAL" in external.read_text()
    with pytest.raises(ScrivError, match="regular file"):
        review.active(repo, rid)


def test_only_the_title_of_a_selected_reference_travels(repo, monkeypatch):
    from test_evidence import REFERENCE
    rid = cli("start")["id"]
    (repo / "refs.bib").write_text(
        "@article{mackenzie2002, title={Occupancy of the western ridge}, "
        "note={PRIVATENOTE}, file={/local/PATHSECRET.pdf}, author={PRIVATEAUTHOR}}\n"
        "@article{other, title={OTHERSECRET}}\n")
    t = attach(repo, REFERENCE)
    hand_back(monkeypatch, rid)
    selected = response.Response(review.active(repo))
    point, link = t["id"], t["links"][0]["id"]
    assert "western ridge" not in selected.render([point], [])["html"]
    output = selected.render([point], [link])
    for text in [output["html"], output["markdown"]]:
        assert "Occupancy of the western ridge" in text and "source has not been checked" in text
        for private in ("PRIVATENOTE", "PRIVATEAUTHOR", "PATHSECRET", "OTHERSECRET", "refs.bib"):
            assert private not in text


def test_reference_title_requires_a_unique_saved_key_without_hidden_text():
    def read(rel, text, key="r"):
        return response._reference_title(dict(file=rel, text=text, identifier=key))

    assert read("b.json", '{"id":"r","title":"A","note":"PRIVATE"}') == "A"
    assert read("b.yaml", "  - id: r\n    title: A\n    note: PRIVATE") == "A"
    assert read("b.yaml", "- id: r\n  title: A\n- id: r\n  title: B") is None
    assert read("b.json", '{"id":"other","title":"PRIVATE"}') is None
    assert read("b.json", '{"id":"r","title":"<span hidden>PRIVATE</span>"}') == response.OMITTED
    assert response._plain("test@tbl-site.org") == response.OMITTED
    assert response._plain("See @tbl-burrows") == "See @tbl-burrows"
