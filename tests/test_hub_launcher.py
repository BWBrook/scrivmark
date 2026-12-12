"""Tests for multi-manuscript Hub mode and cross-platform launcher generators."""

import plistlib
from pathlib import Path

from starlette.testclient import TestClient

from scrivmark import config, hub, launcher, rounds
from scrivmark.server import Viewer, build_app

from conftest import git


def _hub_client(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / ".config" / "scrivmark"))
    monkeypatch.setenv("SCRIVMARK_DATA_DIR", str(tmp_path / ".local" / "share" / "scrivmark"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.org")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.org")
    monkeypatch.setattr(config, "IDENTITY", tmp_path / ".config" / "scrivmark" / "config.toml")
    viewer = Viewer(None, port=8765, hub_mode=True)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1:8765")
    c.cookies.set(viewer.cookie, viewer.token)
    return c, viewer


def test_hub_discovery_browse_setup_switch_tutorial_and_identity(tmp_path, monkeypatch):
    c, _ = _hub_client(monkeypatch, tmp_path)
    work = tmp_path / "work"
    work.mkdir()

    # Repo 1: uninitialized git repo with a Markdown manuscript
    r1 = work / "alpha-paper"
    r1.mkdir()
    (r1 / "draft.md").write_text("# Alpha\n\nA short paper.\n")
    git(r1, "init", "-q", "-b", "main")
    git(r1, "add", "-A")
    git(r1, "-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-q", "-m", "init")

    # Repo 2: already initialized git repo with an active review round
    r2 = work / "beta-paper"
    hub.create_tutorial(r2)
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    rounds.start(r2)
    monkeypatch.delenv("SCRIVMARK_AS")

    # 1. Starts on Hub Home
    st = c.get("/api/state").json()
    assert st["mode"] == "home" and st["hub"] is True and st["project"] is None

    # 2. Identity can be set cleanly from browser API
    assert c.get("/api/identity").json()["configured"] is False
    id_res = c.post("/api/identity", json={"name": "Barry W. Brook", "statement": "Reviewed by BWB."})
    assert id_res.status_code == 200 and id_res.json()["initials"] == "BWB"
    assert c.get("/api/identity").json()["configured"] is True

    # 3. /api/projects discovers beta-paper (configured, active round) and alpha-paper (candidate)
    proj = c.get("/api/projects").json()
    assert any(p["name"] == "beta-paper" and p["active_round"] for p in proj["configured"])
    assert any(p["name"] == "alpha-paper" and not p["initialized"] for p in proj["candidates"])

    # 4. /api/projects/browse lists work/ and refuses escaping $HOME
    br = c.get(f"/api/projects/browse?dir={work}").json()
    assert {d["name"] for d in br["dirs"]} == {"alpha-paper", "beta-paper"}
    assert c.get("/api/projects/browse?dir=/").status_code == 400

    # 5. Select uninitialized repo -> setup mode -> detect -> init -> opens in read mode
    sel = c.post("/api/projects/select", json={"path": str(r1)})
    assert sel.status_code == 200 and sel.json()["initialized"] is False
    url = sel.json()["url"]
    assert c.get(url + "api/state").json()["mode"] == "setup"
    det = c.post(url + "api/projects/detect", json={"path": str(r1)}).json()
    assert det["files"] == ["draft.md"]
    ini = c.post(url + "api/projects/init", json={"path": str(r1), "files": ["draft.md"]})
    assert ini.status_code == 200 and (r1 / "scrivmark.toml").exists()
    st_r1 = c.get(url + "api/state").json()
    assert st_r1["mode"] == "read" and st_r1["project"]["name"] == "alpha-paper" and "A short paper." in st_r1["html"]

    # 6. Switch to beta-paper -> immediately shows active review round; back to Home -> mode == home
    other = c.post("/api/projects/select", json={"path": str(r2)}).json()["url"]
    st_r2 = c.get(other + "api/state").json()
    assert c.get(url + "api/state").json()["project"]["name"] == "alpha-paper"
    assert st_r2["mode"] == "reviewer" and st_r2["project"]["name"] == "beta-paper"
    assert c.post("/api/projects/select", json={"path": None}).status_code == 200
    assert c.get("/api/state").json()["mode"] == "home"

    # 7. One-click practice tutorial creates and opens tutorial repo
    tut = c.post("/api/projects/tutorial", json={})
    assert tut.status_code == 200 and Path(tut.json()["path"]).is_dir()
    st_tut = c.get(tut.json()["url"] + "api/state").json()
    assert st_tut["mode"] == "read" and "Do wombats prefer sunny burrows?" in st_tut["html"]


def test_single_repo_viewer_refuses_hub_project_switching(repo):
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    c.cookies.set(viewer.cookie, viewer.token)
    assert c.get("/api/state").json()["hub"] is False
    assert c.get("/api/projects").status_code == 400
    assert c.post("/api/projects/select", json={"path": None}).status_code == 400


def test_launcher_templates_and_desktop_install_uninstall(tmp_path, monkeypatch):
    unit = launcher.render_systemd_unit(8765, "/usr/bin/python3")
    assert "ExecStart=/usr/bin/python3 -m scrivmark hub --port 8765" in unit
    assert "Restart=on-failure" in unit

    plist_data = plistlib.loads(launcher.render_launchd_plist(8765, "/usr/bin/python3"))
    assert plist_data["Label"] == launcher.LABEL
    assert plist_data["ProgramArguments"] == ["/usr/bin/python3", "-m", "scrivmark", "hub", "--port", "8765"]
    assert plist_data["RunAtLoad"] is True

    vbs = launcher._wsl_vbs_script("Ubuntu-24.04", 8765, "/usr/bin/python3")
    assert 'wsl.exe -d ""Ubuntu-24.04""' in vbs and "--ensure --port 8765" in vbs
    assert "job.ExitCode" in vbs and "sh.Run url" in vbs and "localhost:8765" not in vbs

    # Native Linux desktop shortcut + custom SVG icon install & uninstall in mocked HOME
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(launcher, "platform_kind", lambda: "linux")
    (tmp_path / "Desktop").mkdir()
    res = launcher.install(port=8765, service=False, desktop=True)
    assert res["desktop"]["installed"] is True
    assert (tmp_path / ".local/share/applications/scrivmark.desktop").exists()
    assert (tmp_path / "Desktop/scrivmark.desktop").exists()
    assert (tmp_path / ".local/share/icons/hicolor/scalable/apps/scrivmark.svg").exists()
    un = launcher.uninstall()
    assert len(un["desktop"]["removed"]) == 3
    assert not (tmp_path / "Desktop/scrivmark.desktop").exists()

    # macOS .app bundle + custom .icns icon install & uninstall in mocked HOME
    monkeypatch.setattr(launcher, "platform_kind", lambda: "macos")
    res_mac = launcher.install(port=8765, service=False, desktop=True)
    app_dir = tmp_path / "Applications" / "Scrivmark.app"
    assert res_mac["desktop"]["installed"] is True and (app_dir / "Contents/MacOS/Scrivmark").exists()
    script = (app_dir / "Contents/MacOS/Scrivmark").read_text()
    assert 'open "$url"' in script and "exit 1" in script and "localhost:8765" not in script
    assert (app_dir / "Contents/Resources/Scrivmark.icns").read_bytes().startswith(b"icns")
    info_plist = plistlib.loads((app_dir / "Contents/Info.plist").read_bytes())
    assert info_plist["CFBundleIconFile"] == "Scrivmark"
    launcher.uninstall()
    assert not app_dir.exists()


def test_static_favicon_and_svg_icon_served(repo):
    viewer = Viewer(repo)
    c = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    r_svg = c.get("/static/icon.svg")
    assert r_svg.status_code == 200 and r_svg.headers["content-type"].startswith("image/svg+xml")
    r_fav = c.get("/favicon.ico")
    assert r_fav.status_code == 200 and r_fav.content.startswith(b"\x00\x00\x01\x00")


def test_repair_requires_original_revision_and_backs_up_the_exact_bytes(repo, tmp_path, monkeypatch):
    import pytest

    from scrivmark.errors import ScrivError

    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    path = repo / "scrivmark.toml"
    broken = '[manuscript]\ntitle = "Custom"\nfiles = ["paper.md"\n[viewer]\nport = 9876\n'
    path.write_text(broken)
    info = hub.detect_project(str(repo))
    assert info["manifest"] == broken and "not valid TOML" in info["error"]
    with pytest.raises(ScrivError):
        hub.init_project(str(repo), ["paper.md"])
    with pytest.raises(ScrivError):
        hub.init_project(str(repo), manifest="invalid", manifest_rev=info["manifest_rev"])
    assert path.read_text() == broken
    fixed = broken.replace('"paper.md"', '"paper.md"]')
    path.write_text(broken + "# changed\n")
    with pytest.raises(ScrivError):
        hub.init_project(str(repo), manifest=fixed, manifest_rev=info["manifest_rev"])
    path.write_text(broken)
    result = hub.init_project(str(repo), manifest=fixed, manifest_rev=info["manifest_rev"])
    ms = config.load(repo)
    assert ms.title == "Custom" and ms.viewer_port == 9876
    assert (repo / result["backup"]).read_bytes() == broken.encode()


def test_existing_tutorial_directory_is_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("SCRIVMARK_DATA_DIR", str(tmp_path))
    target = tmp_path / "tutorial"
    target.mkdir()
    note = target / "notes.md"
    note.write_text("Do not lose this note.")
    other = hub.open_tutorial()
    assert other != target and hub.open_tutorial() == other
    assert note.read_text() == "Do not lose this note."


def test_inbox_shows_live_kept_and_frozen_decisions_and_reports_the_turn(repo, monkeypatch):
    from conftest import edit
    from scrivmark import review

    rv = rounds.start(repo)
    edit(repo, "120 burrows", "132 burrows")
    review.comment(rv, review.anchor_quote(rv, "paper.md", "imperfect detection"), "Please quantify.", "BWB")
    inbox = lambda: hub.summarize_repo(repo, set())["inbox"][0]
    live = inbox()
    assert live["mine"] and live["role"] == "reviewer" and live["pending"] == live["threads"] == 1
    assert live["targets"][0] == review.live_changes(rv)[0]["key"]
    review.decide_live(rv, "e1", "accepted", "BWB")
    assert inbox()["pending"] == 0
    rounds.return_round(repo, push=False)
    assert inbox()["mine"] is False
    monkeypatch.setenv("SCRIVMARK_AS", "Author")
    returned = inbox()
    assert returned["mine"] and returned["role"] == "author" and returned["pending"] == 1
    assert returned["comments"] == 1 and "c1" in returned["targets"]


def test_inbox_prioritises_pending_work_and_preserves_signoff_shortcut(repo, monkeypatch):
    from conftest import edit, git
    from test_exchange import hand_back, respond, cli

    rv = rounds.start(repo)
    edit(repo, "120 burrows", "132 burrows")
    cli("comment", "paper.md", "--quote", "132 burrows", "--body", "Please check.")
    hand_back(monkeypatch, rv.id)
    inbox = lambda: hub.summarize_repo(repo, set())["inbox"][0]
    assert inbox()["action"] == "Decide changes"
    cli("accept", "--all")
    respond(monkeypatch)
    before = git(repo, "status", "--porcelain", "--branch")
    current = inbox()
    assert current["action"] == "Review threads" and current["response"]
    path = repo / ".scrivmark" / rv.id / "transition.json"
    path.write_text('{"step": "close"}')
    assert inbox()["jump"] == "retry-close" and inbox()["response"]
    assert git(repo, "status", "--porcelain", "--branch") == before
    assert path.read_text() == '{"step": "close"}'
    path.unlink()
    git(repo, "checkout", "-q", "main")
    assert inbox()["action"] == "Open round" and not inbox()["response"]
    assert git(repo, "branch", "--show-current").strip() == "main"
