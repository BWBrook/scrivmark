"""Exercise both normal review routes with the same controls the reader sees."""
import json

import pytest

from conftest import git
from scrivmark import config, hub, review, rounds
from scrivmark.errors import ScrivError
from test_browser import view, expect, select  # noqa: F401


def identity(tmp_path, monkeypatch, name):
    monkeypatch.delenv("SCRIVMARK_AS")
    monkeypatch.setenv("SCRIVMARK_DATA_DIR", str(tmp_path / "practice"))
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "preferences"))
    monkeypatch.setattr(config, "IDENTITY", tmp_path / "identity.toml")
    config.set_identity(name, config.initials_of(name))


def no_git_identity(monkeypatch):
    for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")


def persona(page, name=None, mode="Waiting"):
    page.click("#roundbtn")
    dialog = page.locator("#roundbody")
    if name:
        dialog.get_by_placeholder("Name to act as", exact=False).fill(name)
        dialog.get_by_text("Switch persona", exact=True).click()
    else:
        dialog.get_by_text("Reset", exact=True).click()
    expect(page.locator("#mode")).to_have_text(mode, timeout=10000)
    page.locator("#roundbox [data-close]").click()


def suggest(page, old, new):
    select(page, old)
    page.locator('#tool [data-act="suggest"]').click()
    page.locator("#suggestion").fill(new)
    page.locator("#suggestion").press("Enter")
    expect(page.locator("#wording-undo")).to_contain_text("Wording saved")
    expect(page.locator("#doc .scrv-del").first).to_be_visible()


def edit_block(page, old, new):
    block = page.locator("#doc .scrv-b").filter(has_text=old).first
    block.hover()
    block.locator("button.edit").click()
    editor = page.locator(".editor textarea")
    assert old in editor.input_value()
    editor.fill(editor.input_value().replace(old, new, 1))
    page.locator(".editor button.primary").click()
    expect(editor).to_have_count(0)


def send(page, action):
    pf = page.locator("#pf-body")
    pf.get_by_role("button", name=action, exact=True).click()
    expect(page.locator("#preflightbox")).to_be_hidden(timeout=18000)


def test_reviewer_led_practice_from_hub_to_offline_record(monkeypatch, tmp_path, view):
    identity(tmp_path, monkeypatch, "Terry Reader")
    no_git_identity(monkeypatch)
    page = view(home=True)
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.get_by_role("button", name="Practice tutorial").click()
    repo = tmp_path / "practice" / "tutorial"
    guide = page.locator(".practice-steps")
    expect(guide).to_contain_text("play the reviewer")
    page.click("#roundbtn")
    page.get_by_role("button", name="Start review round").click()
    expect(page.locator("#mode")).to_have_text("Reviewing")
    expect(page.locator("#hint")).to_contain_text("Select a phrase")
    if not guide.evaluate("e => e.open"):
        guide.locator("summary").click()
    guide.get_by_text("Add a sample answered Ask").click()
    sample = page.locator("#margin .card.ask")
    expect(sample).to_contain_text("visible sign")
    sample.get_by_text("Dismiss", exact=True).click()
    expect(sample).to_have_count(0)
    suggest(page, "proves", "suggests")
    select(page, "120 burrows")
    page.click('#tool [data-act="comment"]')
    page.locator("#pop textarea").fill("Do the rows add up?")
    page.locator("#pop button.primary").click()
    thread = page.locator("#margin .card.open")
    expect(thread).to_contain_text("Do the rows add up?")
    hint = page.locator("#hint")
    hint.get_by_text("Return review…", exact=True).click()
    pf = page.locator("#pf-body")
    expect(pf).to_contain_text("For the author. Saved locally.")
    pf.get_by_text("1 answered Ask in the record · 1 dismissed", exact=True).click()
    expect(pf.get_by_text("Dismissed", exact=True)).to_be_visible()
    expect(pf).to_contain_text("without leaving a visible sign")
    pf.get_by_text("See what they’ll receive").click()
    expect(page.locator("#exchangebox")).to_contain_text("1 answer")
    page.locator("#exchangebox [data-close]").click()
    send(page, "Return review")
    expect(page.locator("#mode")).to_have_text("Waiting")
    persona(page, "Sam Student", "Responding")
    page.locator('#doc [data-c="c1"]').first.click()
    page.locator("#pop").get_by_role("button", name="Accept", exact=True).click()
    expect(page.locator("#counts")).to_contain_text("0 changes to decide")
    thread.get_by_text("Reply", exact=True).click()
    thread.locator("textarea").fill("Four groups of 30 make 120.")
    thread.get_by_text("Send", exact=True).click()
    expect(thread).to_contain_text("Four groups of 30")
    thread.get_by_text("Resolve", exact=True).click()
    expect(thread).to_have_count(0)
    edit_block(page, "suggests that", "tests whether")
    edit_block(page, "120 burrows", "132 burrows")
    hint.get_by_text("Send back for sign-off…", exact=True).click()
    expect(pf).to_contain_text("For the reviewer · Terry Reader")
    send(page, "Send back for sign-off")
    expect(page.locator("#mode")).to_have_text("Waiting")
    persona(page, mode="Signing off")
    hint.get_by_text("Since you returned it", exact=True).click()
    exchange = page.locator("#exchangebox")
    expect(exchange).to_contain_text("132")
    expect(exchange).to_contain_text("tests whether")
    # The number disagrees with the evidence. Put the question back to the author.
    exchange.locator(".ex-list [data-index]").filter(has_text="132").first.click()
    exchange.get_by_text("Ask about this").click()
    exchange.get_by_label("Question for the other side").fill("Why 132 when the groups add to 120?")
    exchange.get_by_text("Add comment").click()
    expect(exchange).to_be_hidden()
    expect(thread).to_contain_text("Why 132")
    hint.get_by_text("Send back to authors…", exact=True).click()
    send(page, "Send back to authors")
    persona(page, "Sam Student", "Responding")
    expect(guide).to_contain_text("restore 120 burrows")
    edit_block(page, "132 burrows", "120 burrows")
    thread.get_by_text("Reply", exact=True).click()
    thread.locator("textarea").fill("I restored the total from the table.")
    thread.get_by_text("Send", exact=True).click()
    expect(thread).to_contain_text("I restored the total")
    thread.get_by_text("Resolve", exact=True).click()
    expect(thread).to_have_count(0)
    hint.get_by_text("Send back for sign-off…", exact=True).click()
    send(page, "Send back for sign-off")
    persona(page, mode="Signing off")
    expect(guide).to_contain_text("check the correction")
    hint.get_by_text("Since you returned it", exact=True).click()
    expect(exchange.locator(".ex-passage ins")).to_have_text("120")
    page.locator("#exchangebox [data-close]").click()
    hint.get_by_text("Close & merge…", exact=True).click()
    expect(pf).to_contain_text("Full record on main")
    send(page, "Close & merge")
    expect(page.locator("#mode")).to_have_text("Reading")
    page.locator("#notice").get_by_text("Read record").click()
    expect(page.locator("#recordbox")).to_contain_text("Merged locally")
    assert git(repo, "branch", "--show-current").strip() == "main"
    assert "120 burrows" in (repo / "paper.md").read_text() and "tests whether" in (repo / "paper.md").read_text()
    rec = json.loads(next((repo / "reviews").glob("*.json")).read_text())
    assert len(rec["round"]["handovers"]) == 4 and rec["round"]["status"] == "closed"
    assert rec["asks"][0]["done"] and rec["asks"][0]["question"] == review.PRACTICE_QUESTION
    assert not errors


def test_author_requests_review_then_closes_on_local_origin(repo, tmp_path, monkeypatch, view):
    identity(tmp_path, monkeypatch, "Sam Student")
    origin = tmp_path / "offline.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "fetch", "-q", "origin")
    page = view()
    page.set_default_timeout(8000)
    dialog = page.locator("#roundbody")
    page.click("#roundbtn")
    dialog.get_by_text("Request a review from someone else…").click()
    dialog.get_by_placeholder("Reviewer full name").fill("Terry Reader")
    dialog.get_by_text("Create review request").click()
    expect(page.locator("#roundbox")).to_be_hidden()
    persona(page, "Terry Reader", "Reading")
    page.click("#roundbtn")
    dialog.get_by_text("Open", exact=True).first.click()
    expect(page.locator("#mode")).to_have_text("Reviewing")
    assert page.locator(".practice-steps").count() == 0
    suggest(page, "should should", "should")
    page.locator("#hint").get_by_text("Return review…").click()
    expect(page.locator("#pf-body")).to_contain_text("publish to origin")
    send(page, "Return review")
    persona(page, mode="Responding")
    page.locator('#doc [data-c="c1"]').first.click()
    page.locator("#pop").get_by_role("button", name="Accept", exact=True).click()
    page.locator("#hint").get_by_text("Close & merge…", exact=True).click()
    send(page, "Close & merge")
    expect(page.locator("#mode")).to_have_text("Reading")
    expect(page.locator("#notice")).to_contain_text("Confirmed on origin")
    clone = tmp_path / "confirmed"
    git(repo, "clone", "--single-branch", "-q", str(origin), str(clone))
    assert (repo / "paper.md").read_bytes() == (clone / "paper.md").read_bytes()
    assert "should should" not in (clone / "paper.md").read_text()
    assert json.loads(next((clone / "reviews").glob("*.json")).read_text())["round"]["status"] == "closed"


def test_only_a_fresh_tutorial_supplies_a_local_practice_identity(repo, tmp_path, monkeypatch):
    identity(tmp_path, monkeypatch, "Terry Reader")
    no_git_identity(monkeypatch)
    with pytest.raises(ScrivError, match="No branch was created"):
        rounds.start(repo)
    assert git(repo, "branch", "--show-current").strip() == "main"
    assert not (repo / "reviews").exists()
    assert git(repo, "status", "--porcelain") == ""
    path = tmp_path / "practice" / "tutorial"
    path.parent.mkdir()
    git(repo, "clone", "-q", str(repo), str(path))
    tip = git(path, "rev-parse", "HEAD")
    fresh = hub.open_tutorial()
    assert fresh != path and hub.is_tutorial(fresh) and not hub.is_tutorial(path)
    assert git(fresh, "config", "--local", "user.email").strip() == "practice@example.org"
    assert hub.open_tutorial(fresh=True) not in (fresh, path)
    assert git(path, "rev-parse", "HEAD") == tip and git(path, "status", "--porcelain") == ""


def test_a_candidate_is_older_than_its_release_and_unknown_records_stop(monkeypatch):
    from scrivmark import release, record
    assert release.parse("0.14.0rc1") < release.parse("0.14.0rc2") < release.parse("0.14.0")
    monkeypatch.setattr(release, "__version__", "0.14.0rc1")
    monkeypatch.setattr(release, "latest", lambda: "0.13.0")
    assert "development build" in release.status()[1]
    monkeypatch.setattr(release, "latest", lambda: "0.14.0")
    assert release.status()[0] is False
    with pytest.raises(ScrivError, match="Unsupported review record"):
        record.validate({"scrivmark": 2})


def test_dropped_write_keeps_wording_in_a_narrow_dark_view(repo, view):
    rounds.start(repo)
    page = view(320, 700)
    page.emulate_media(color_scheme="dark")
    page.set_default_timeout(6500)
    first = (repo / "paper.md").read_bytes()
    select(page, "proves")
    page.locator('#tool [data-act="suggest"]').click()
    field = page.locator("#suggestion")
    field.fill("suggests")
    save = page.get_by_text("Save wording", exact=True)
    expect(save).to_be_enabled()
    page.context.set_offline(True)
    try:
        field.press("Enter")
        expect(page.locator("#pop")).to_contain_text("Save not confirmed")
        expect(field).to_have_value("suggests")
    finally:
        page.context.set_offline(False)
    expect(page.locator("#conn")).to_be_hidden(timeout=10000)
    assert (repo / "paper.md").read_bytes() == first
    page.keyboard.press("Escape")
    select(page, "proves")
    page.locator('#tool [data-act="suggest"]').click()
    expect(field).to_have_value("suggests")
    expect(save).to_be_enabled()
    save.click()
    expect(page.locator("#wording-undo")).to_be_visible()
    assert (repo / "paper.md").read_bytes() == first.replace(b"proves", b"suggests", 1)


def test_cached_reading_tabs_fetch_a_missed_update_on_reconnection(repo, view):
    from conftest import edit
    rounds.start(repo)
    page = view()
    clean = page.context.new_page()
    clean.goto(page.url + "read")
    expect(clean.locator("#doc")).to_contain_text("120 burrows")
    # Simulate a watcher gap. No file event is delivered for the correction.
    for tab in (page, clean):
        tab.evaluate("es.close(); es.onerror()")
        expect(tab.locator("#conn")).to_be_visible()
    edit(repo, "120 burrows", "132 burrows")
    for tab in (page, clean):
        tab.evaluate("es.onopen()")
        expect(tab.locator("#doc")).to_contain_text("132")
