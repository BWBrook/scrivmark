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
    payload = {"files": {"paper_jane.md": edited}, "author_branch": "main", "reviewer": "Jane Doe"}
    plan = c.post("/api/compare", json={"kind": "import", **payload}).json()
    r = c.post("/api/compare/import", json={**payload, "confirmation": plan["confirmation"]})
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
    plan = c.post("/api/compare", json={"kind": "import", "files": {"paper.md": edited2}, "into_current": True}).json()
    r2 = c.post("/api/compare/import", json={
        "confirmation": plan["confirmation"],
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


def test_refuses_duplicate_and_incompatible_targets_in_browser_and_cli(repo, tmp_path):
    c = _client(repo)
    for files in (
        [{"name": "revised.bib", "target": "paper.md", "text": "Bibliography"}],
        [{"name": "draft.md", "text": "A"}, {"name": "draft.md", "text": "B"}],
    ):
        r = c.post("/api/compare", json={"kind": "import", "files": files})
        assert r.status_code == 400, r.text
    paths = [tmp_path / "a.md", tmp_path / "b.md"]
    for path in paths:
        path.write_text(path.name)
    for flag in [[], ["--dry-run"]]:
        result = runner.invoke(cli_app, ["import", *(str(p) for p in paths), *flag, "--json"])
        assert result.exit_code == 1 and "unique destination" in str(result.exception)
    assert gitutil.current_branch(repo) == "main" and not gitutil.dirty_paths(repo)


def test_import_plan_binds_incoming_files_and_destination_and_keeps_backup(repo):
    rv = rounds.start(repo)
    c = _client(repo)
    paper = repo / "paper.md"
    text = paper.read_text()
    files = [{"name": "revised.md", "text": text.replace("120 burrows", "132 burrows")},
             {"name": "revised.bib", "text": (repo / "refs.bib").read_text().replace("2002", "2019")}]
    body = {"kind": "import", "into_current": True, "files": files}
    plan = c.post("/api/compare", json=body).json()
    assert [m["target"] for m in plan["mapping"]] == ["paper.md", "refs.bib"]
    edit(repo, "heat and cold", "heat and frost")
    newer = paper.read_bytes()
    stale = {**body, "rev": rv.rev(), "confirmation": plan["confirmation"]}
    assert c.post("/api/compare/import", json=stale).status_code == 409
    assert paper.read_bytes() == newer
    fresh = c.post("/api/compare", json=body).json()
    payload = {**body, "rev": fresh["rev"], "confirmation": fresh["confirmation"]}
    files[0]["text"] += "Tampering"
    assert c.post("/api/compare/import", json=payload).status_code == 409
    files[0]["text"] = files[0]["text"].removesuffix("Tampering")
    result = c.post("/api/compare/import", json=payload).json()
    assert (repo / result["backup"] / "paper.md").read_bytes() == newer
    assert result["file_changes"] == 1 and result["changes"] == 2
    assert "2019" in (repo / "refs.bib").read_text()


def test_import_from_review_branch_uses_the_author_version_in_both_paths(repo, tmp_path):
    import json

    rounds.start(repo)
    edit(repo, "120 burrows", "135 burrows")
    git(repo, "commit", "-qam", "Reviewer edit")
    path = tmp_path / "draft.md"
    path.write_text((repo / "paper.md").read_text())
    result = runner.invoke(cli_app, ["import", str(path), "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    preview = json.loads(result.output)
    assert preview["branch"] == "main" and len(preview["changes"]) == 1
    result = runner.invoke(cli_app, ["import", str(path), "--confirm", preview["confirmation"], "--json"])
    assert result.exit_code == 0 and json.loads(result.output)["changes"] == 1, result.output


def test_three_way_plan_separates_sides_and_blocks_overlapping_edits(repo):
    import pytest

    base = gitutil.rev(repo, "HEAD")
    paper = repo / "paper.md"
    original = paper.read_text()
    edit(repo, "heat and cold", "heat and frost")
    git(repo, "commit", "-qam", "Later author changes")
    overlap = {"edited.md": original.replace("heat and cold", "heat and snow")}
    plan, _, _ = compare.import_plan(repo, overlap, source_ref=base)
    assert "paper.md" in plan["conflicts"]
    with pytest.raises(ScrivError, match="overlapping"):
        compare.import_offline(repo, overlap, source_ref=base)
    assert gitutil.current_branch(repo) == "main" and not gitutil.dirty_paths(repo)
    clear = {"edited.md": original.replace("120 burrows", "135 burrows")}
    plan, _, _ = compare.import_plan(repo, clear, source_ref=base)
    assert len(plan["author_changes"]) == len(plan["offline_changes"]) == len(plan["changes"]) == 1
    assert not plan["conflicts"]
    result = compare.import_offline(repo, clear, source_ref=base, confirmation=plan["confirmation"])
    assert result["changes"] == 1 and "frost" in paper.read_text() and "135 burrows" in paper.read_text()


def test_import_preview_preserves_selected_manifest_after_repair(repo, tmp_path):
    path = repo / "TUTORIAL.md"
    config.write(repo, ["TUTORIAL.md"], [], None)
    incoming = {"renamed.md": path.read_text() + "\nMore detailed instructions.\n"}
    plan, _, _ = compare.import_plan(repo, incoming)
    assert plan["files_changed"] == ["TUTORIAL.md"]
    assert plan["mapping"] == [{"name": "renamed.md", "target": "TUTORIAL.md"}]
    result = compare.import_offline(repo, incoming, confirmation=plan["confirmation"])
    assert result["files"] == ["TUTORIAL.md"] and path.read_text() == incoming["renamed.md"]
