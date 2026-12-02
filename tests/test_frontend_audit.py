import pytest
from starlette.testclient import TestClient

from scrivmark import rounds
from scrivmark.server import Viewer, _highlight_spec, build_app

from conftest import git

CASES = [
    ("The rate is **low** while rate is low.", "rate is low", 1, 2),
    ("The *rate* is low and the rate is low.", "rate is low", 1, 2),
    ("See [rate is low](http://x.org/a) and rate is low.", "rate is low", 1, 2),
    ("Mark \\*star\\* b, star b.", "star b", 0, 1),
    ("A **b** x and b x.", "b x", 1, 2),
]


@pytest.mark.parametrize("source,quote,nth,count", CASES)
def test_highlight_spec_counts_in_the_plain_text_the_page_shows(source, quote, nth, count):
    s = source.rindex(quote) if source.count(quote) > 1 and nth else source.index(quote)
    spec = _highlight_spec(source, s, s + len(quote), False)
    assert spec["nth"] == nth and spec["count"] == count and spec["text"].endswith(quote.split()[-1])


def test_state_gives_second_occurrence_of_a_repeated_phrase(repo):
    (repo / "paper.md").write_text("# T\n\nThe rate is **low** while rate is low.\n")
    git(repo, "commit", "-qam", "fixture")
    rounds.start(repo)
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/comment", json={"file": "paper.md", "lines": "3-3", "text": "rate is low",
                                     "before": "The rate is low while ", "body": "x", "rev": rev})
    assert r.status_code == 200
    th = c.get("/api/state").json()["threads"][0]
    assert th["hl"] == {"text": "rate is low", "nth": 1, "count": 2}


def test_escaped_text_and_maths_count_as_the_page_shows_them():
    source = "The value N\\_e then $Ne$ and N\\_e again."
    s = source.index("N\\_e")
    assert _highlight_spec(source, s, s + 4, False) == {"text": "N_e", "nth": 0, "count": 2}


def test_highlight_spec_spans_citations_with_fallback():
    source = "Abundance was not estimated, although methods exist for it [@royle2003]."
    spec = _highlight_spec(source, 0, len(source), False)
    assert spec["text"] == "Abundance was not estimated, although methods exist for it \ufffc."
    assert spec["nth"] == 0 and spec["count"] == 1
    assert spec["fallback"] == {"text": "Abundance was not estimated, although methods exist for it", "nth": 0, "count": 1}


def test_bulk_decide_and_draft_triage_endpoints(repo, monkeypatch):
    from scrivmark import review

    rv = rounds.start(repo)
    d1 = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "proves that"), "Too strong.", "tests whether", by="Agent")
    d2 = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "three occasions each"), "Give interval.", None, by="Agent")
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    # Keep comment only on a wording draft via clear_wording
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/draft", json={"draft": d1["id"], "action": "keep", "clear_wording": True, "rev": rev})
    assert r.status_code == 200
    assert "proves that" in (repo / "paper.md").read_text()
    assert len(review.active(repo).rec["threads"]) == 1
    # Stale wording draft skipped by default keep_all, kept as comment when skip_stale_wording=True
    from conftest import edit
    d3 = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "Wombats clearly prefer the sunniest aspect"),
                          "Overstated.", "Burrow occupancy peaked on NW slopes", by="Agent")
    edit(repo, "Wombats clearly prefer", "Wombats prefer")
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/draft", json={"action": "keep_all", "rev": rev})
    assert r.status_code == 200 and r.json()["kept"] == [d2["id"]] and [x["id"] for x in r.json()["left"]] == [d3["id"]]
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/draft", json={"action": "keep_all", "skip_stale_wording": True, "rev": rev})
    assert r.status_code == 200 and r.json() == {"kept": [d3["id"]], "left": []}
    assert review.drafts(review.active(repo)) == []
    # Drop all on a fresh draft
    d4 = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "three occasions each"), "Another note.", None, by="Agent")
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/draft", json={"action": "drop_all", "rev": rev})
    assert r.status_code == 200 and r.json() == {"dropped": [d4["id"]]}
    assert review.drafts(review.active(repo)) == []
    # Return with two edits and test bulk accept / reject
    edit(repo, "proves that", "tests whether")
    edit(repo, "should should", "should")
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/decide", json={"all": True, "decision": "reject", "rev": rev})
    assert r.status_code == 200 and r.json() == {"done": ["c1", "c2", "c3"], "skipped": []}
    assert "proves that" in (repo / "paper.md").read_text() and "should should" in (repo / "paper.md").read_text()
    # Undo all then bulk accept
    for cid in ("c1", "c2", "c3"):
        rev = c.get("/api/state").json()["rev"]
        assert c.post("/api/undo", json={"change": cid, "rev": rev}).status_code == 200
    rev = c.get("/api/state").json()["rev"]
    r = c.post("/api/decide", json={"all": True, "decision": "accept", "rev": rev})
    assert r.status_code == 200 and r.json() == {"done": ["c1", "c2", "c3"], "skipped": []}
    assert all(x["state"] == "accepted" for x in review.changes(review.active(repo)))


def test_edit_message_attribution_and_stays_editable(repo):
    from scrivmark import review

    rv = rounds.start(repo)
    t = review.comment(rv, review.anchor_quote(rv, "paper.md", "imperfect detection"), "Check rate.", "BWB",
                       agent="Gemini (Gemini 4 Neon)")
    mid = t["messages"][0]["id"]
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    rev = c.get("/api/state").json()["rev"]
    # Change commenter name and clear agent tag without changing body: no edited_at breadcrumb
    r = c.post("/api/message", json={"thread": t["id"], "message": mid, "body": "Check rate.",
                                     "by": "Barry", "agent": "", "rev": rev})
    assert r.status_code == 200
    st = c.get("/api/state").json()
    m = st["threads"][0]["messages"][0]
    assert m["by"] == "Barry" and "agent" not in m and m["owner"] == "BWB" and "edited_at" not in m
    assert mid in st["threads"][0]["editable"]
    # Empty commenter name is refused
    r = c.post("/api/message", json={"thread": t["id"], "message": mid, "body": "Still here.",
                                     "by": "   ", "rev": st["rev"]})
    assert r.status_code == 400
    # Can still edit again and change back + set a different agent
    r = c.post("/api/message", json={"thread": t["id"], "message": mid, "body": "Updated.",
                                     "by": "BWB", "agent": "Codex", "rev": st["rev"]})
    assert r.status_code == 200
    m2 = c.get("/api/state").json()["threads"][0]["messages"][0]
    assert m2["by"] == "BWB" and m2["agent"] == "Codex" and "owner" not in m2 and m2["edited_at"]


def test_open_round_progressive_and_bulk_tracked_change_decisions(repo):
    from conftest import edit

    rounds.start(repo)
    edit(repo, "proves that", "tests whether")
    edit(repo, "should should", "should")
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    st = c.get("/api/state").json()
    assert [x["id"] for x in st["changes"]] == ["e1", "e2"]
    assert 'data-c="e1"' in st["html"] and 'data-c="e2"' in st["html"]
    # Accept e1 locally: redline vanishes for e1, edit stays in file
    r = c.post("/api/decide", json={"change": "e1", "decision": "accept", "rev": st["rev"]})
    assert r.status_code == 200 and r.json()["state"] == "accepted"
    st = c.get("/api/state").json()
    assert [x["state"] for x in st["changes"]] == ["accepted", "pending"]
    assert 'data-c="e1"' not in st["html"] and 'data-c="e2"' in st["html"]
    assert "tests whether" in (repo / "paper.md").read_text()
    # Revert e2: restores doubled word, stays visible as undoable rejected item, and supports fail-closed undo
    r = c.post("/api/decide", json={"change": "e2", "decision": "reject", "rev": st["rev"]})
    assert r.status_code == 200 and r.json()["undo_id"].startswith("u-")
    uid = r.json()["undo_id"]
    assert "should should" in (repo / "paper.md").read_text()
    st_rej = c.get("/api/state").json()
    assert any(x["state"] == "rejected" and x.get("undo_id") == uid for x in st_rej["changes"])
    assert c.post("/api/undo", json={"change": uid, "rev": st_rej["rev"]}).status_code == 200
    assert "should should" not in (repo / "paper.md").read_text()
    # Un-accept all accepted edits, then bulk accept all, then verify return still catalogues both
    rev = c.get("/api/state").json()["rev"]
    assert c.post("/api/undo", json={"change": "all", "rev": rev}).status_code == 200
    st = c.get("/api/state").json()
    assert all(x["state"] == "pending" for x in st["changes"])
    r = c.post("/api/decide", json={"all": True, "decision": "accept", "rev": st["rev"]})
    assert r.status_code == 200 and r.json() == {"done": ["e1", "e2"], "skipped": []}
    assert "data-c=" not in c.get("/api/state").json()["html"]
    info = rounds.return_round(repo, push=False)
    assert info["changes"] == 2
