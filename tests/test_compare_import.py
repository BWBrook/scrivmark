"""Tests for Tranche B: Compare Documents (git refs & offline files) and offline import."""

from starlette.testclient import TestClient
from typer.testing import CliRunner

from scrivmark import compare, config, gitutil, review, rounds
from scrivmark.cli import app as cli_app
from scrivmark.errors import ScrivError
from scrivmark.server import Viewer, build_app

from conftest import edit, git

runner = CliRunner()


def _client(repo):
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    return c


def test_match_target_single_and_multi_file(repo):
    ms = config.load(repo)
    assert compare.match_target(ms, "paper.md") == "paper.md"
    assert compare.match_target(ms, "wombat_edited_by_jane.md") == "paper.md"
    assert compare.match_target(ms, "refs.bib") == "refs.bib"

    # Multi-file manuscript refuses ambiguous renamed upload unless explicit target is passed
    (repo / "appendix.md").write_text("# Appendix\n\nExtra text.\n")
    config.write(repo, ["paper.md", "appendix.md"], ms.bibliography, ms.csl)
    ms2 = config.load(repo)
    assert compare.match_target(ms2, "sub/appendix.md") == "appendix.md"
    try:
        compare.match_target(ms2, "renamed_draft.md")
    except ScrivError as e:
        assert "choose one of" in str(e)
    else:
        raise AssertionError("expected ScrivError for ambiguous target")
    assert compare.match_target(ms2, "renamed_draft.md", "paper.md") == "paper.md"


def test_compare_refs_and_offline_preview_are_read_only(repo):
    orig = (repo / "paper.md").read_text()
    c = _client(repo)

    # /api/refs lists branches & commits
    refs = c.get("/api/refs").json()
    assert "main" in refs["branches"] and refs["files"] == ["paper.md"] and len(refs["commits"]) >= 1

    # Offline preview normalizes Windows CRLF + UTF-8 BOM and mutates nothing on disk
    offline_text = "\ufeff" + orig.replace("proves that", "tests whether").replace("should should", "should").replace("\n", "\r\n")
    r = c.post("/api/compare", json={"kind": "offline", "files": {"wombat_from_jane.md": offline_text}, "base": "main"})
    assert r.status_code == 200
    d = r.json()
    assert d["files"] == ["paper.md"] and d["files_changed"] == ["paper.md"]
    assert len(d["changes"]) == 2
    assert "scrv-del" in d["html"] and "tests whether" in d["html"]
    assert (repo / "paper.md").read_text() == orig
    assert gitutil.dirty_paths(repo) == []

    # Compare two git refs (main vs working tree after a commit)
    edit(repo, "proves that", "examines whether")
    git(repo, "commit", "-qam", "revise intro")
    r2 = c.post("/api/compare", json={"kind": "refs", "base": "HEAD~1", "target": "HEAD"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert len(d2["changes"]) == 1 and "examines whether" in d2["html"] and "scrv-del" in d2["html"]


def test_import_offline_new_round_and_into_current_over_http(repo):
    orig = (repo / "paper.md").read_text()
    c = _client(repo)

    # Import offline file as a new review round credited to Jane Doe
    edited = orig.replace("proves that", "tests whether").replace("should should", "should")
    r = c.post("/api/compare/import", json={
        "files": {"paper_jane.md": edited},
        "author_branch": "main",
        "reviewer": "Jane Doe",
    })
    assert r.status_code == 200
    res = r.json()
    assert res["into_current"] is False and res["changes"] == 2 and res["reviewer"]["initials"] == "JD"

    # Viewer immediately shows clickable live tracked edits e1, e2 that can be progressively decided
    st = c.get("/api/state").json()
    assert st["mode"] == "reviewer" and [x["id"] for x in st["changes"]] == ["e1", "e2"]
    assert 'data-c="e1"' in st["html"] and 'data-c="e2"' in st["html"]
    assert c.post("/api/decide", json={"change": "e1", "decision": "accept", "rev": st["rev"]}).status_code == 200

    # Import another offline update into the current open round: stale rev is refused (409)
    edited2 = edited.replace("three occasions each", "four occasions each")
    assert c.post("/api/compare/import", json={
        "files": {"paper.md": edited2}, "into_current": True, "rev": "stale",
    }).status_code == 409

    rev = c.get("/api/state").json()["rev"]
    r2 = c.post("/api/compare/import", json={
        "files": {"paper.md": edited2}, "into_current": True, "rev": rev,
    })
    assert r2.status_code == 200 and r2.json()["into_current"] is True and r2.json()["changes"] == 3
    assert "four occasions each" in (repo / "paper.md").read_text()


def test_cli_compare_and_import_commands(repo, tmp_path):
    orig = (repo / "paper.md").read_text()
    offline = tmp_path / "wombat_colleague.md"
    offline.write_text(orig.replace("proves that", "tests whether").replace("should should", "should"))
    out_html = tmp_path / "diff.html"

    # CLI compare offline file -> JSON and standalone HTML
    r_json = runner.invoke(cli_app, ["compare", str(offline), "--json"])
    assert r_json.exit_code == 0, r_json.output
    assert "tests whether" in r_json.output

    r_html = runner.invoke(cli_app, ["compare", str(offline), "--html", "-o", str(out_html)])
    assert r_html.exit_code == 0, r_html.output
    html = out_html.read_text()
    assert "scrv-del" in html and "tests whether" in html

    # CLI import --dry-run touches nothing
    r_dry = runner.invoke(cli_app, ["import", str(offline), "--dry-run", "--json"])
    assert r_dry.exit_code == 0, r_dry.output
    assert gitutil.current_branch(repo) == "main" and (repo / "paper.md").read_text() == orig

    # CLI import starts a round credited to the colleague with live tracked changes
    r_imp = runner.invoke(cli_app, ["import", str(offline), "--as", "Jane Doe", "--json"])
    assert r_imp.exit_code == 0, r_imp.output
    rv = review.active(repo)
    assert rv.rec["round"]["reviewer"]["name"] == "Jane Doe"
    assert len(review.live_changes(rv)) == 2
