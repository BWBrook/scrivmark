"""Exercise the saved exchange and the boundary between reading and acting."""
from test_browser import expect, view  # noqa: F401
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


def test_alternative_text_after_reload_needs_a_new_preview(repo, view):
    from scrivmark import rounds

    rv = rounds.start(repo)
    d = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "proves that"), "", "suggests that", by="A")
    page = view()
    page.locator("#hint").get_by_text("Preview draft").click()
    box = page.locator(".draft-dialog")
    box.get_by_text("Edit before keeping").click()
    box.get_by_label("Replacement for " + d["id"]).fill("asks whether")
    page.reload()
    page.locator("#hint").get_by_text("Preview draft").click()
    expect(box.get_by_label("Action for " + d["id"])).to_have_value("defer")
    box.get_by_text("Use saved text").click()
    box.get_by_text("Preview selection").click()
    expect(box.locator(".draft-result")).to_contain_text("asks whether")
    box.get_by_text("Apply selection").click()
    expect(box).not_to_be_visible()
    assert "asks whether wombats" in rv.text("paper.md")


def test_two_independent_edits_must_be_read_together(repo, view):
    from test_draft_plan import start, propose

    rv = start(repo, "We did not exclude controls. The index was was low.\n")
    review.add_draft(rv, review.anchor_at(rv, "paper.md", 7, 11), "", "", by="A")
    propose(rv, "exclude", "include", "B")
    propose(rv, "was was", "was", "C")
    page = view()
    page.locator("#hint").get_by_text("Compare alternatives").click()
    box = page.locator(".draft-dialog")
    expect(box.locator(".draft-passage.draft-warning")).to_contain_text("We did include controls")
    expect(box.locator(".draft-result")).to_contain_text("We did not exclude controls. The index was low.")
    box.get_by_text("Apply non-overlapping drafts").click()
    expect(box).not_to_be_visible()
    assert rv.text("paper.md") == "We did not exclude controls. The index was low.\n"
    assert len(review.drafts(rv)) == 2


def test_outgoing_reply_and_target_are_distinct_in_the_viewer(repo, monkeypatch, view):
    from test_receive import reviewed

    reviewed(repo, monkeypatch)
    page = view()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    checks, box = page.locator("#pf-body"), page.locator("#exchangebox")
    page.locator("#hint").get_by_text("Send back for sign-off…").click()
    checks.get_by_text("See what they’ll receive").click()
    expect(box.locator("h2")).to_have_text("What the reviewer will receive")
    expect(box.locator(".ex-passage del")).to_have_text("suggests")
    expect(box.get_by_text("Wording differs")).to_be_visible()
    expect(box.get_by_text("Ask about this")).to_have_count(0)
    page.keyboard.press("j")
    expect(box.locator(".ex-passage ins")).to_have_text("132")
    expect(box).to_contain_text("Counted again.")
    box.locator(".ex-source summary").click()
    expect(box.locator("pre")).to_contain_text("+We visited 132")
    box.get_by_text("Back to checks").click()
    checks.get_by_text("Cancel").click()
    page.locator("#hint").get_by_text("Close & merge…").click()
    checks.get_by_text("Preview author reply").click()
    expect(box.locator(".ex-passage del")).to_have_text("suggests")
    box.get_by_text("Back to checks").click()
    checks.get_by_text("Preview merge into main").click()
    expect(box.locator(".ex-passage del")).to_have_text("proves")
    expect(box.locator(".ex-passage ins")).to_have_text("demonstrates")
    box.get_by_text("Back to checks").click()
    checks.get_by_role("button", name="Close & merge", exact=True).click()
    expect(page.locator("#mode")).to_have_text("Reading", timeout=10000)
    assert not errors


def test_hub_finds_silent_response_and_resumes_with_private_marks(repo, monkeypatch, view, tmp_path):
    from scrivmark import hub
    from test_exchange import number_only

    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    hub.set_roots([str(tmp_path)])
    number_only(repo, monkeypatch)
    page = view(320, 710, home=True)
    home = page.url
    page.locator(".inbox-row").get_by_text("Review response").click()
    box = page.locator("#exchangebox")
    expect(box.locator(".ex-passage ins")).to_have_text("132")
    assert box.evaluate("e => e.scrollWidth <= e.clientWidth")
    box.get_by_text("Mark seen").click()
    expect(box.locator(".ex-seen")).to_be_focused()
    box.get_by_text("Flag for later").click()
    expect(box.locator(".ex-flag")).to_be_focused()
    keys = page.evaluate("""() => Object.entries(localStorage).filter(([k]) => /^scrivmark-(checks|position|current)/.test(k))""")
    assert len(keys) >= 2 and all("burrows" not in str(pair) and str(repo) not in str(pair) for pair in keys)
    page.goto(home)
    page.locator(".inbox-row").get_by_text("Review response").click()
    expect(box.locator(".ex-seen")).to_have_attribute("aria-pressed", "true")
    expect(box.locator(".ex-flag")).to_have_attribute("aria-pressed", "true")
    box.get_by_text("Ask about this").click()
    box.get_by_label("Question for the other side").fill("Is this count complete?")
    page.keyboard.press("Escape")
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    page.reload()
    page.locator("#hint .ex-open").click()
    expect(box.locator(".ex-flag")).to_have_attribute("aria-pressed", "false")
    expect(box).not_to_contain_text("Finish question")
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    page.reload()
    expect(page.locator("#hint .ex-open")).to_be_visible()
    page.keyboard.press("o")
    page.get_by_text("Clear reading history").click()
    page.locator("#hint .ex-open").click()
    expect(box.locator(".ex-flag")).to_have_attribute("aria-pressed", "false")
    box.get_by_text("Finish question").click()
    expect(box.get_by_label("Question for the other side")).to_have_value("Is this count complete?")


def test_resume_specific_item_and_recheck_live_replies(repo, monkeypatch, view):
    tid = two_edits(repo, monkeypatch, True)
    page = view()
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    expect(box.locator(".ex-passage ins")).to_have_text("demonstrates")
    page.keyboard.press("j")
    expect(box.locator(".ex-passage ins")).to_have_text("132")
    box.get_by_text("Mark seen").click()
    page.reload()
    page.locator("#hint .ex-open").click()
    expect(box.locator(".ex-passage ins")).to_have_text("132")
    expect(box.locator(".ex-seen")).to_have_attribute("aria-pressed", "true")
    cli("reply", tid, "--body", "Recheck the columns.")
    page.reload()
    page.locator("#hint .ex-open").click()
    expect(box.locator(".ex-seen")).to_have_attribute("aria-pressed", "false")
    expect(box).to_contain_text("Changed since you read it.")
    page.add_init_script("""Object.defineProperty(window,'localStorage',{get(){throw new Error('blocked')}})""")
    page.reload()
    page.locator("#hint .ex-open").click()
    box.get_by_text("Flag for later").click()
    expect(box).to_contain_text("Storage blocked")
    page.keyboard.press("Escape")
    page.locator("#hint .ex-open").click()
    expect(box.locator(".ex-flag")).to_have_attribute("aria-pressed", "true")
