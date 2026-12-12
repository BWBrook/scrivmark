"""Tests for Tranche A: zero-terminal browser round lifecycle API and Original view."""

from starlette.testclient import TestClient

from scrivmark import gitutil, rounds
from scrivmark.server import Viewer, build_app

from conftest import edit


def _client(repo):
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    return c


def test_original_endpoint_returns_base_without_markup(repo):
    c = _client(repo)
    # Before any round: falls back to current clean rendering
    r0 = c.get("/api/original")
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["round"] is None and d0["base"] is None
    assert "proves that" in d0["html"]

    # During an open round with edits: /api/original shows pre-round base text with no redline
    rv = rounds.start(repo)
    edit(repo, "proves that", "tests whether")
    st = c.get("/api/state").json()
    assert "tests whether" in st["html"] and "scrv-del" in st["html"]

    orig = c.get("/api/original").json()
    assert orig["round"] == rv.id and orig["base"] == rv.rec["round"]["base"]
    assert "proves that" in orig["html"]
    assert "tests whether" not in orig["html"]
    assert "scrv-del" not in orig["html"] and "scrv-ins" not in orig["html"]


def test_full_browser_round_lifecycle_without_cli(repo, monkeypatch, tmp_path):
    from scrivmark import config
    from conftest import git

    monkeypatch.delenv("SCRIVMARK_AS", raising=False)
    monkeypatch.setattr(config, "IDENTITY", tmp_path / "no-identity.toml")
    git(repo, "config", "user.name", "Barry W. Brook")
    c = _client(repo)

    # 1. Reading mode on main
    info = c.get("/api/rounds").json()
    assert info["mode"] == "read" and info["branch"] == "main" and "main" in info["branches"]

    # 2. Start round via HTTP API
    r = c.post("/api/round/start", json={"author_branch": "main", "statement": "Reviewed by BWB."})
    assert r.status_code == 200
    rid = r.json()["round"]
    st = c.get("/api/state").json()
    assert st["mode"] == "reviewer" and st["round"]["id"] == rid

    # 3. Make an edit and a comment via HTTP API
    edit(repo, "proves that", "tests whether")
    st = c.get("/api/state").json()
    assert c.post("/api/comment", json={
        "file": "paper.md", "lines": "1-12", "text": "tests whether",
        "before": "", "body": "Tone down claim.", "rev": st["rev"],
    }).status_code == 200

    # 4. Preflight query params (empty statement blocks; valid statement passes)
    pf_bad = c.get("/api/preflight?step=return&push=0&statement=").json()
    assert not pf_bad["ready"] and any(b["kind"] == "statement" for b in pf_bad["blockers"])
    pf_ok = c.get("/api/preflight?step=return&push=0&statement=Reviewed+with+care.").json()
    assert pf_ok["ready"] and pf_ok["changes"] == 1 and pf_ok["threads"] == 1

    # 5. Stale rev is refused on return
    assert c.post("/api/round/return", json={"rev": "stale", "push": False}).status_code == 409

    # 6. Return round via HTTP API -> reviewer is now in waiting mode
    st = c.get("/api/state").json()
    ret = c.post("/api/round/return", json={"rev": st["rev"], "confirmation": pf_ok["confirmation"], "push": False, "statement": "Reviewed with care."})
    assert ret.status_code == 200 and ret.json()["changes"] == 1
    st = c.get("/api/state").json()
    assert st["mode"] == "waiting" and st["round"]["statement"] == "Reviewed with care."

    # 7. Mutating round transitions are refused while waiting
    assert c.post("/api/round/close", json={"rev": st["rev"], "push": False}).status_code == 403
    assert c.post("/api/round/respond", json={"rev": st["rev"], "push": False}).status_code == 403

    # 8. Switch persona to author -> auto-claims and switches to author mode
    sw = c.post("/api/round/act-as", json={"name": "Sam Student"})
    assert sw.status_code == 200 and sw.json()["acting_as"] == "Sam Student"
    st = c.get("/api/state").json()
    assert st["mode"] == "author" and st["round"]["author"]["name"] == "Sam Student"

    # 9. Close preflight shows forceable blockers before deciding; force=1 clears them
    pf_close = c.get("/api/preflight?step=close&push=0").json()
    assert not pf_close["ready"] and len(pf_close["blockers"]) == 2
    assert c.get("/api/preflight?step=close&push=0&force=1").json()["ready"]

    # 10. Decide change and respond for sign-off
    assert c.post("/api/decide", json={"change": "c1", "decision": "accept", "rev": st["rev"]}).status_code == 200
    st = c.get("/api/state").json()
    resp = c.post("/api/round/respond", json={"rev": st["rev"], "confirmation": c.get("/api/preflight?step=respond&push=0").json()["confirmation"], "push": False})
    assert resp.status_code == 200 and resp.json()["to"] == "reviewer"
    assert c.get("/api/state").json()["mode"] == "waiting"

    # 11. Reset persona back to default reviewer -> signoff mode -> resolve & close
    assert c.post("/api/round/act-as", json={"name": ""}).status_code == 200
    st = c.get("/api/state").json()
    assert st["mode"] == "signoff"
    tid = st["threads"][0]["id"]
    assert c.post("/api/thread", json={"thread": tid, "status": "resolved", "rev": st["rev"]}).status_code == 200
    st = c.get("/api/state").json()
    closed = c.post("/api/round/close", json={"rev": st["rev"], "confirmation": c.get("/api/preflight?step=close&push=0").json()["confirmation"], "push": False})
    assert closed.status_code == 200 and closed.json()["merged_into"] == "main"

    # Back on main with the accepted edit merged
    st_end = c.get("/api/state").json()
    assert st_end["mode"] == "read" and st_end["branch"] == "main"
    assert "tests whether" in (repo / "paper.md").read_text()


def test_abandon_checkout_open_and_request_endpoints(repo):
    c = _client(repo)
    # Start a round, make an edit, check abandon preflight & force abandon
    rid = c.post("/api/round/start", json={"author_branch": "main"}).json()["round"]
    edit(repo, "should should", "should")
    pf = c.get("/api/preflight?step=abandon").json()
    assert not pf["ready"] and pf["checks"][0]["forceable"]
    assert c.get("/api/preflight?step=abandon&force=1").json()["ready"]
    st = c.get("/api/state").json()
    ab = c.post("/api/round/abandon", json={"rev": st["rev"], "confirmation": c.get("/api/preflight?step=abandon&force=1").json()["confirmation"], "force": True})
    assert ab.status_code == 200 and ab.json()["branch"] == "main"
    assert gitutil.current_branch(repo) == "main"
    assert gitutil.ok(repo, "rev-parse", "--verify", f"refs/tags/scrivmark/{rid}/abandoned")

    # Request a review from a collaborator -> stays on main, round appears in /api/rounds
    req = c.post("/api/round/request", json={"reviewer": "Jane Reviewer", "author_branch": "main"})
    assert req.status_code == 200
    req_id = req.json()["round"]
    assert gitutil.current_branch(repo) == "main"
    info = c.get("/api/rounds").json()
    assert any(r["id"] == req_id for r in info["rounds"])

    # Open the requested round, then switch cleanly back to main via /api/round/checkout
    op = c.post("/api/round/open", json={"round": req_id})
    assert op.status_code == 200 and op.json()["round"] == req_id
    assert c.get("/api/state").json()["round"]["id"] == req_id
    co = c.post("/api/round/checkout", json={"branch": "main"})
    assert co.status_code == 200 and co.json()["switched"] is True
    assert gitutil.current_branch(repo) == "main"


def test_skill_install_and_doctor_support_gemini_alongside_claude_and_codex(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from scrivmark import config, release
    from scrivmark.cli import app

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setattr(config, "IDENTITY", tmp_path / "none.toml")
    monkeypatch.setattr(release, "latest", lambda: None)
    monkeypatch.chdir(tmp_path)
    for rel in (".claude", ".codex", ".gemini/config"):
        (tmp_path / rel).mkdir(parents=True)

    res = CliRunner().invoke(app, ["skill", "--install"])
    assert res.exit_code == 0, res.output
    for rel in (".claude", ".codex", ".gemini/config"):
        assert (tmp_path / rel / "skills" / "scrivmark" / "SKILL.md").exists()

    doc = CliRunner().invoke(app, ["doctor"])
    assert doc.exit_code == 0, doc.output
    assert "✓ agent guide in .claude" in doc.output
    assert "✓ agent guide in .codex" in doc.output
    assert "✓ agent guide in .gemini/config" in doc.output



def test_same_bytes_in_the_next_turn_cannot_take_a_reviewers_source_edit(repo, monkeypatch):
    from scrivmark import rounds

    rv = rounds.start(repo)
    client = _client(repo)
    src = client.get("/api/source?file=paper.md&lines=8-8").json()
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Author")
    rounds.open_round(repo, rv.id)
    previous = (repo / "paper.md").read_bytes()
    assert client.post("/api/source", json={**src, "text": "Late revision."}).status_code == 409
    assert (repo / "paper.md").read_bytes() == previous


def test_viewer_requires_an_explicit_integration_and_rechecks_figures(repo, monkeypatch):
    from conftest import git
    figure = repo / "diagram.svg"
    figure.write_text("<svg></svg>")
    git(repo, "add", "diagram.svg")
    git(repo, "commit", "-qm", "Draft figure")
    rv = rounds.start(repo)
    rounds.return_round(repo, push=False)
    git(repo, "checkout", "-q", "main")
    edit(repo, "120 burrows", "132 burrows")
    git(repo, "commit", "-qam", "New census")
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    client = _client(repo)
    info = client.post("/api/round/open", json={"round": rv.id}).json()
    assert info["needs_integration"] and client.get("/api/rounds").json()["needs_integration"]
    assert "120 burrows" in (repo / "paper.md").read_text()
    before = gitutil.rev(repo, "HEAD")
    for step in ("respond", "close"):
        pf = client.get(f"/api/preflight?step={step}").json()
        assert not pf["ready"] and pf["candidate_tree"] is None
        assert pf["blockers"][0]["kind"] == "integration"
    preview = client.get("/api/preflight?step=integrate").json()
    assert preview["ready"] and preview["target_paths"] == ["paper.md"]
    figure.write_text("<svg><circle/></svg>")
    payload = {k: preview[k] for k in ("confirmation", "rev")}
    assert client.post("/api/round/integrate", json=payload).status_code == 409
    assert gitutil.rev(repo, "HEAD") == before
    preview = client.get("/api/preflight?step=integrate").json()
    assert preview["outside"] == ["diagram.svg"]
    payload = {k: preview[k] for k in ("confirmation", "rev")}
    done = client.post("/api/round/integrate", json=payload)
    assert done.status_code == 200 and done.json()["merged"]
    assert "132 burrows" in (repo / "paper.md").read_text()
    assert "circle" in git(repo, "show", "HEAD:diagram.svg")
    finish = client.get("/api/preflight?step=close").json()
    assert finish["ready"] and finish["candidate_tree"] == finish["tree"]
    assert not client.get("/api/rounds").json()["needs_integration"]


def test_finish_interrupted_close_from_the_author_branch_in_the_viewer(repo, monkeypatch, tmp_path):
    import pytest
    from conftest import git
    from scrivmark.errors import ScrivError

    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-qu", "origin", "main")
    rv = rounds.start(repo)
    rounds.return_round(repo)
    monkeypatch.setenv("SCRIVMARK_AS", "A. Author")
    hook = origin / "hooks" / "update"
    hook.write_text('#!/bin/sh\ntest "$1" != refs/heads/main\n')
    hook.chmod(0o755)
    with pytest.raises(ScrivError, match="Merged locally"):
        rounds.close_round(repo)
    hook.unlink()
    client = _client(repo)
    info = client.get("/api/rounds").json()
    assert info["retry_close"] == rv.id and info["current"] is None
    assert client.get("/api/preflight?step=close&round=other").status_code == 409
    pf = client.get(f"/api/preflight?step=close&round={rv.id}").json()
    assert pf["resumed"] and pf["ready"]
    result = client.post("/api/round/close", json={k: pf[k] for k in ("round", "rev", "confirmation")})
    assert result.json()["merged_into"] == "main"
    assert gitutil.rev(origin, "main") == gitutil.rev(repo, "HEAD")
    assert client.get("/api/rounds").json()["retry_close"] is None
