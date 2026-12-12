"""Exercise the saved exchange and the boundary between reading and acting."""
from test_browser import browser, expect, view  # noqa: F401
from test_exchange import cli, edit, hand_back, respond, two_edits
from scrivmark import review


def test_response_outcomes_and_live_question_are_separate(repo, monkeypatch, view):
    two_edits(repo, monkeypatch, True)
    page = view(width=375)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    expect(box.get_by_text("Wording differs")).to_be_visible()
    expect(box.locator("dd")).to_have_text(["proves", "suggests", "demonstrates"])
    page.keyboard.press("j")
    expect(box.get_by_text("I checked the total.", exact=False).first).to_be_visible()
    box.get_by_text("Accepted as written (1)").click()
    box.locator(".ex-fold button").click()
    expect(box.locator("dd")).to_have_text(["was", "were", "were"])
    box.get_by_text("This exchange only").click()
    box.get_by_text("Ask about this").click()
    question = box.get_by_label("Question for the other side")
    question.fill("Is there causal evidence?")
    page.reload()
    page.locator("#hint .ex-open").click()
    box.get_by_text("Finish question").click()
    expect(question).to_have_value("Is there causal evidence?")
    expect(box.locator("mark")).to_have_text("demonstrates")
    box.get_by_text("Add comment").click()
    expect(box).to_be_hidden()
    expect(page.locator("#margin")).to_contain_text("Is there causal evidence?")
    rv = review.active(repo)
    assert rv.rec["changes"][0]["decision"] == "accepted"
    assert rv.rec["threads"][-1]["anchor"]["exact"] == "demonstrates"
    assert not errors


def test_contest_explicitly_previews_restore(repo, monkeypatch, view):
    rid = cli("start")["id"]
    edit(repo, "proves that", "suggests that")
    hand_back(monkeypatch, rid)
    cli("reject", "c1", "--because", "Strong evidence.")
    respond(monkeypatch)
    page = view()
    page.locator("#hint .ex-open").click()
    page.get_by_text("Contest decision…").click()
    expect(page.locator("#qlist .contesting")).to_contain_text("restores the proposed text “suggests”")
    page.get_by_label("Reason for contesting").fill("Observational evidence.")
    assert "It\nproves" in (repo / "paper.md").read_text()
    page.locator("#qlist .contesting").get_by_text("Send back").click()
    expect(page.locator("#qlist")).to_contain_text("Observational evidence.")
    assert "It\nsuggests" in (repo / "paper.md").read_text()
