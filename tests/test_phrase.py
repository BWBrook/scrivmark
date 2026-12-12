import shutil

import pytest
from starlette.testclient import TestClient

from conftest import git
from scrivmark import review, rounds, selection
from scrivmark.errors import ScrivError, StaleRevision
from scrivmark.server import Viewer, build_app


def manuscript(repo, data):
    (repo / "paper.md").write_bytes(data)
    git(repo, "commit", "-qam", "prepare source")
    return rounds.start(repo)


def client_for(repo):
    viewer = Viewer(repo)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    return client


def prepare(client, lines="3-4"):
    state = client.get("/api/state").json()
    body = {"file": "paper.md", "lines": lines, "before": "We ", "after": " act.",
            "rendered": "should should", "text": "should should", "key": state["key"], "rev": state["rev"]}
    response = client.post("/api/wording", json=body)
    assert response.status_code == 200, response.json()
    target = response.json()
    assert target["allowed"], target
    return {**body, "target": target, "proposal": "should"}


def test_direct_edit_and_undo_restore_each_byte(repo):
    original = "We should should act.\r\n\r\nWe should\r\nshould act.\n\nUntouched *é*".encode()
    manuscript(repo, original)
    client = client_for(repo)
    body = prepare(client)
    assert body["target"]["exact"] == "should\nshould"
    response = client.post("/api/suggest", json=body)
    assert response.status_code == 200, response.json()
    assert (repo / "paper.md").read_bytes() == original.replace(b"should\r\nshould", b"should")
    saved = response.json()
    assert client.post("/api/undo", json={"change": saved["undo_id"], "rev": saved["rev"]}).status_code == 200
    assert (repo / "paper.md").read_bytes() == original


def test_direct_edit_fails_closed_on_stale_context_and_misdirection(repo, monkeypatch):
    original = b"We should should act.\n\nWe should should act.\n"
    rv = manuscript(repo, original)
    client = client_for(repo)
    body = prepare(client, "3-3")
    for bad in ({"key": ""}, {"lines": "1-1"}, {"rendered": "should"}, {"before": "They "},
                {"target": {**body["target"], "file_rev": "wrong"}}, {"rev": "wrong"}):
        assert client.post("/api/suggest", json={**body, **bad}).status_code == 409
    for bad in ("text\n# heading", "*strong*", "change [link](x)", " "):
        assert client.post("/api/suggest", json={**body, "proposal": bad}).status_code == 400
    with monkeypatch.context() as mp:
        mp.setenv("SCRIVMARK_AS", "Other Reviewer")
        with pytest.raises(StaleRevision):
            review.suggest(rv, body)
    assert (repo / "paper.md").read_bytes() == original
    concurrent = original.replace(b"\n", b"\r\n")
    (repo / "paper.md").write_bytes(concurrent)
    assert client.post("/api/suggest", json=body).status_code == 409
    assert (repo / "paper.md").read_bytes() == concurrent


def test_strict_selection_and_structural_guard():
    def choose(src, before, text, after, tex=False):
        body = dict(before=before, text=text, rendered=text, after=after)
        return selection.wording(src, body, tex)
    assert choose("a a a", "a ", "a", " a")["range"] == [2, 3]
    assert choose("a a a", "", "a", " a a")["range"] == [0, 1]
    assert not choose("a a a", "", "a", "")["allowed"]
    assert not choose("The *old* words.", "The ", "old words", ".")["allowed"]
    assert not choose("The [link](abc).", "The ", "link", ".")["allowed"]
    assert not choose("The $x$.", "The ", selection.PLACEHOLDER, ".")["allowed"]
    assert choose(r"The \emph{bright} star.", "The ", "bright", " star.", True)["allowed"]
    with pytest.raises(ScrivError, match="structure"):
        selection.check_wording("We should act.", 0, 2, "1.", False)


def test_reading_scope_is_per_project_actor_and_turn(repo, monkeypatch):
    rv = rounds.start(repo)
    first = Viewer(repo)
    scope = first.state()["reading_scope"]
    assert scope == first.clean()["reading_scope"]
    second = shutil.copytree(repo, repo.parent / "another")
    assert Viewer(second).state()["reading_scope"] != scope
    with monkeypatch.context() as mp:
        mp.setenv("SCRIVMARK_AS", "Barry William Brook")
        assert first.clean()["reading_scope"] == first.state()["reading_scope"] != scope
    rv.rec["round"]["handovers"] = [{"to": "author", "at": "2026-01-01"}]
    assert first.reading_scope(rv) != scope
