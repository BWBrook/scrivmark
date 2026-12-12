"""Questions and linked evidence on both sides of the same round."""
from test_browser import expect, view, select  # noqa: F401
from test_links import attach
from test_exchange import hand_back, respond, cli
from conftest import edit
from scrivmark import review, rounds


def test_attach_from_a_sentence_and_revisit_the_table_after_resolution(repo, monkeypatch, view):
    rv = rounds.start(repo)
    page = view()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    select(page, "120 burrows")
    page.locator("[data-act=pin]").click()
    pane = page.locator("#evidence")
    pane.get_by_text("Find evidence").click()
    pane.locator(".ev-options button").filter(has_text="tbl-occupancy").click()
    table = pane.locator(".ev-slot").filter(has_text="tbl-occupancy")
    table.get_by_text("Attach to discussion").click()
    table.get_by_label("Question with evidence").fill("Do these four rows agree?")
    table.get_by_text("Attach evidence", exact=True).click()
    margin = page.locator("#margin")
    expect(margin).to_contain_text("Do these four rows agree?")
    expect(margin).to_contain_text("Unsent · tbl-occupancy")
    t = review.active(repo).rec["threads"][0]
    assert t["anchor"]["exact"] == "120 burrows" and len(t["links"]) == 1
    cli("resolve", t["id"])
    hand_back(monkeypatch, rv.id)
    edit(repo, "30 |      0.40", "42 |      0.40")
    respond(monkeypatch)
    page.reload()
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    expect(box).to_contain_text("1 evidence update")
    box.locator(".ex-list button").filter(has_text="Do these four rows").click()
    expect(box).to_contain_text("Discussion · resolved")
    box.locator(".ev-link").click()
    pair = page.locator("#link-body")
    expect(pair.locator(".ev-card").first.locator("td button").first).to_have_text("30")
    expect(pair.locator(".ev-card").last.locator("td button").first).to_have_text("42")
    page.keyboard.press("Escape")
    expect(box).to_be_visible()
    page.evaluate("""() => Object.defineProperty(navigator,'clipboard',{value:{writeText:async x=>{window.copied=x}}})""")
    box.get_by_text("Copy agent command").click()
    expect(box.get_by_text("Command copied")).to_be_visible()
    captured = page.evaluate("window.copied")
    assert captured.startswith("scrivmark exchange --turn 2 --since 1 --item x-")
    assert "burrows" not in captured and captured.endswith(" --json")
    assert cli(*captured.split()[1:-1])["threads"][0]["id"] == t["id"]
    assert not errors


def test_unsent_reply_does_not_follow_changed_evidence_automatically(repo, view):
    rounds.start(repo)
    attach(repo)
    page = view()
    card = page.locator("#margin .card")
    card.get_by_text("Reply", exact=True).click()
    card.locator("textarea").fill("My earlier calculation.")
    edit(repo, "30 |      0.40", "42 |      0.40")
    page.reload()
    expect(card.locator("textarea")).to_have_value("My earlier calculation.")
    send = card.get_by_text("Send", exact=True)
    expect(send).to_be_disabled()
    expect(card).to_contain_text("Changed · tbl-occupancy")
    card.get_by_text("I checked the evidence").click()
    expect(send).to_be_enabled()
    card.get_by_text("Cancel", exact=True).click()
    card.get_by_text("Remove attachment").click()
    expect(card.locator(".ev-link")).to_have_count(0)
    assert not review.active(repo).rec["threads"][0].get("links")
