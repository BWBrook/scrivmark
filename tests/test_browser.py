"""The viewer driven in a real browser (Chromium through Playwright).

Locally these skip when Chromium is not installed (`uv run playwright install
chromium`); under CI a missing browser is a failure."""
from contextlib import ExitStack, contextmanager
import socket
import threading
import time

import pytest
import uvicorn

from conftest import edit, git
from scrivmark import hub, review, rounds
from scrivmark.server import Viewer, build_app

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

SELECT = """text => {
  const walk = document.createTreeWalker(document.querySelector('#doc'), NodeFilter.SHOW_TEXT);
  for (let n; (n = walk.nextNode());) {
    const i = n.data.indexOf(text);
    if (i < 0) continue;
    const r = document.createRange();
    r.setStart(n, i); r.setEnd(n, i + text.length);
    getSelection().removeAllRanges(); getSelection().addRange(r);
    return true;
  }
  return false;
}"""


@contextmanager
def served_page(repo, browser, width=1200, height=800, *, home=False):
    """Keep the loopback port reserved through startup, even with several viewers."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        viewer = Viewer(None if home else repo, port, hub_mode=home)
        server = uvicorn.Server(uvicorn.Config(build_app(viewer), host="127.0.0.1", port=port,
                                               log_level="error", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started, "Local viewer did not start"
            with browser.new_context(viewport={"width": width, "height": height}) as context:
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/?t={viewer.token}")
                page.wait_for_selector(".hub-search" if home else "#doc .scrv-b")
                yield page
        finally:
            server.should_exit = True
            thread.join(5)


@pytest.fixture
def view(repo, browser):
    """Call once the round is set up to open a browser on this repository."""
    with ExitStack() as opened:
        def open_page(*args, **kwargs):
            return opened.enter_context(served_page(repo, browser, *args, **kwargs))

        yield open_page


def select(page, text):
    assert page.evaluate(SELECT, text), text
    expect(page.locator("#tool")).to_be_visible()


def test_a_comment_is_made_from_a_selection(repo, view):
    rounds.start(repo)
    page = view()
    expect(page.locator("#mode")).to_have_text("Reviewing")
    select(page, "imperfect detection")
    page.click('#tool [data-act="comment"]')
    page.fill("#pop textarea", "Say what the detection rate was.")
    page.click("#pop button.primary")
    card = page.locator("#margin .card.open")
    expect(card.locator(".body")).to_have_text("Say what the detection rate was.")
    expect(page.locator("mark.scrv-hl")).to_have_text("imperfect detection")
    thread = review.active(repo).rec["threads"][0]
    assert thread["anchor"]["exact"] == "imperfect detection"


def test_a_comment_is_deleted_from_its_edit_box(repo, view):
    rv = rounds.start(repo)
    review.comment(rv, review.anchor_quote(rv, "paper.md", "imperfect detection"), "Wrong passage.", "BWB")
    page = view()
    card = page.locator("#margin .card.open")
    card.hover()
    card.get_by_role("button", name="Edit").click()
    page.once("dialog", lambda d: d.accept())
    card.get_by_role("button", name="Delete").click()
    expect(page.locator("#margin .card.open")).to_have_count(0)
    assert review.active(repo).rec["threads"] == []


def test_a_passage_is_edited_in_place_and_shows_as_a_tracked_change(repo, view):
    rounds.start(repo)
    page = view()
    block = page.locator("#doc .scrv-b", has_text="proves that")
    block.hover()
    block.locator("button.edit").click()
    box = page.locator(".editor textarea")
    box.fill(box.input_value().replace("proves that", "tests whether"))
    page.click(".editor button.primary")
    expect(page.locator("#doc .scrv-ins", has_text="tests whether")).to_be_visible()
    expect(page.locator("#doc .scrv-del", has_text="proves that")).to_be_visible()
    assert "tests whether wombats" in (repo / "paper.md").read_text()


def test_a_draft_arrives_live_and_is_kept_and_applied(repo, view):
    rv = rounds.start(repo)
    page = view()
    expect(page.locator(".card.draft")).to_have_count(0)
    review.add_draft(rv, review.anchor_quote(rv, "paper.md", "proves that"), "Too strong.", "tests whether", by="Agent")
    card = page.locator(".card.draft")
    expect(card.locator(".wording")).to_have_text("→ tests whether")
    expect(card.get_by_role("button", name="Keep & apply")).to_be_visible()
    card.get_by_role("button", name="Keep & apply").click()
    page.get_by_role("button", name="Apply selection", exact=True).click()
    expect(page.locator(".card.draft")).to_have_count(0)
    expect(page.locator("#margin .card.open .body")).to_have_text("Too strong.")
    assert "tests whether wombats" in (repo / "paper.md").read_text()


def test_a_draft_revised_during_an_edit_is_not_overwritten(repo, view):
    """F01 of the 0.7.0 review: the editor was redrawn with the reader's text
    and the new revision, so Keep stored the old wording over the agent's."""
    rv = rounds.start(repo)
    d = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "proves that"), "First version.", None, by="Agent")
    page = view()
    card = page.locator(".card.draft")
    card.get_by_role("button", name="Edit").click()
    card.locator("textarea").first.fill("The reader's wording.")
    review.revise_draft(review.active(repo), d["id"], body="Second version.", by="Agent")
    expect(page.locator(".card.draft")).to_contain_text("revised while you were editing")
    page.locator(".card.draft .acts").last.get_by_role("button", name="Keep", exact=True).click()
    expect(page.locator("#notice")).to_contain_text("changed while you were working")
    now = review.active(repo)
    assert [x["body"] for x in review.drafts(now)] == ["Second version."] and not now.rec["threads"]


def test_competing_drafts_are_a_choice_and_history_is_visible_before_sharing(repo, view):
    rv = rounds.start(repo)
    anchor = review.anchor_quote(rv, "paper.md", "proves that")
    a, b = [review.add_draft(rv, anchor, "Reason " + agent, wording, by=agent)["id"]
            for agent, wording in (("A", "suggests that"), ("B", "asks whether"))]
    d = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "120 burrows"), "Verify.", "PRIVATE MARKER", by="C")
    review.revise_draft(rv, d["id"], body="Check denominator.", clear_wording=True)
    page = view()
    page.locator("#hint").get_by_text("Compare alternatives").click()
    box = page.get_by_role("dialog", name="Compare alternatives")
    expect(box.get_by_role("status")).to_contain_text("Selected edits 0 · Comments 1 · Competing groups 1")
    expect(box.locator(".shared-version").first).to_contain_text("PRIVATE MARKER")
    expect(box.locator(".draft-choice")).to_have_count(3)
    expect(box).to_contain_text("asks whether wombats prefer")
    box.get_by_label("Action for " + a).select_option("keep")
    box.get_by_label("Action for " + b).select_option("keep")
    box.get_by_text("Preview selection", exact=True).click()
    expect(box.get_by_role("alert")).to_contain_text("competing wording")
    assert "proves that" in rv.text("paper.md")
    box.get_by_label("Action for " + a).select_option("defer")
    box.get_by_label("Action for " + d["id"]).select_option("separate")
    box.get_by_label("Separate comment for " + d["id"]).fill("Which total?")
    box.get_by_text("Preview selection", exact=True).click()
    expect(box.locator(".draft-result")).to_contain_text("asks whether wombats")
    expect(box.locator(".draft-result")).not_to_contain_text("PRIVATE MARKER")
    page.set_viewport_size({"width": 320, "height": 640})
    assert box.evaluate("e => e.scrollWidth <= e.clientWidth")
    box.get_by_text("Apply selection", exact=True).click()
    expect(box).not_to_be_visible()
    assert "asks whether wombats" in rv.text("paper.md")
    assert "PRIVATE MARKER" not in (repo / rv.record_rel).read_text()
    assert {i["id"] for i in review.drafts(rv)} == {a, d["id"]}
    assert {t["messages"][0]["body"] for t in review.active(repo).rec["threads"]} == {"Reason B", "Which total?"}


def test_bulk_skips_a_draft_with_unsent_edits_in_the_margin(repo, view):
    rv = rounds.start(repo)
    d = review.add_draft(rv, review.anchor_quote(rv, "paper.md", "proves that"), "Observation.", None, by="A")
    review.add_draft(rv, review.anchor_quote(rv, "paper.md", "should should"), "", "should", by="B")
    page = view()
    card = page.locator(".card.draft").filter(has_text="Observation.")
    card.get_by_role("button", name="Edit").click()
    card.locator("textarea").first.fill("Unsent version.")
    page.locator("#hint").get_by_text("Compare alternatives").click()
    box = page.get_by_role("dialog", name="Compare alternatives")
    expect(box.get_by_label("Action for " + d["id"])).to_be_disabled()
    expect(box.get_by_role("status")).to_contain_text("Selected edits 1 · Comments 0")
    box.get_by_text("Apply selection", exact=True).click()
    expect(page.locator(".card.draft")).to_have_count(1)
    expect(card.locator("textarea").first).to_have_value("Unsent version.")
    assert not review.active(repo).rec["threads"]
    assert [x["id"] for x in review.drafts(rv)] == [d["id"]]


def returned(repo, monkeypatch):
    rv = rounds.start(repo)
    edit(repo, "proves that", "tests whether")
    review.comment(rv, review.anchor_quote(rv, "paper.md", "imperfect detection"), "How imperfect?", "BWB")
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")


def test_the_author_accepts_a_change_and_can_undo_it(repo, view, monkeypatch):
    returned(repo, monkeypatch)
    page = view()
    expect(page.locator("#mode")).to_have_text("Responding")
    expect(page.locator("#counts")).to_contain_text("1 change to decide")
    page.locator('#doc [data-c="c1"]').first.click()
    expect(page.locator("#pop .diff")).to_contain_text("proves that")
    page.locator("#pop").get_by_role("button", name="Accept").click()
    expect(page.locator("#counts")).to_contain_text("0 changes to decide")
    assert review.changes(review.active(repo))[0]["state"] == "accepted"
    page.locator("#notice").get_by_role("button", name="Undo").click()
    expect(page.locator("#counts")).to_contain_text("1 change to decide")
    assert review.changes(review.active(repo))[0]["state"] == "pending"


def test_j_stops_once_at_a_replacement(repo, view, monkeypatch):
    """A replacement is drawn as a deleted and an inserted span; 0.7.0 stopped at each."""
    returned(repo, monkeypatch)
    page = view()
    assert page.locator('#doc [data-c="c1"]').count() == 2
    assert page.evaluate("queue().length") == 2
    monkeypatch.setenv("SCRIVMARK_AS", "Barry W. Brook")
    page.reload()
    page.wait_for_selector("#doc .scrv-b")
    expect(page.locator("#mode")).to_have_text("Waiting")
    assert page.evaluate("queue().length") == 2


def test_an_open_decision_box_closes_when_the_round_goes(repo, view, monkeypatch):
    """F02 of the 0.7.0 review: the box outlived its round and its buttons
    acted on whichever change had that number in the next one."""
    returned(repo, monkeypatch)
    page = view()
    page.locator('#doc [data-c="c1"]').first.click()
    expect(page.locator("#pop")).to_be_visible()
    rounds.close_round(repo, force=True, push=False)
    expect(page.locator("#mode")).not_to_have_text("Responding")
    expect(page.locator("#pop")).to_be_hidden()


def test_the_bar_and_help_fit_a_narrow_pane(repo, view):
    rv = rounds.start(repo)
    for quote in ("proves that", "imperfect detection"):
        review.add_draft(rv, review.anchor_quote(rv, "paper.md", quote), "Note.", None, by="Agent")
    page = view(width=640, height=480)
    assert page.evaluate("document.querySelector('#bar').offsetHeight") < 60
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("?")
    expect(page.locator("#helpbox")).to_be_visible()
    box = page.evaluate("(r => [r.top, r.bottom])(document.querySelector('#helpbox').getBoundingClientRect())")
    assert box[0] >= 0 and box[1] <= 480
    button = page.locator("#helpbox button")
    button.scroll_into_view_if_needed()
    button.click()
    expect(page.locator("#helpbox")).to_be_hidden()


def test_a_moved_paragraph_is_one_stop_and_rejecting_it_puts_it_back(repo, view, monkeypatch):
    """Up to 0.9.0 a move was a removal and an insertion, each decided alone."""
    old = (repo / "paper.md").read_text()
    paras = old.split("\n\n")
    last = max(i for i, p in enumerate(paras) if p.startswith("Wombats clearly prefer"))
    paras.insert(2, paras.pop(last))
    rounds.start(repo)
    (repo / "paper.md").write_text("\n\n".join(paras))
    rounds.return_round(repo, push=False)
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    page = view()
    expect(page.locator("#counts")).to_contain_text("1 change to decide")
    expect(page.locator('#doc .scrv-to[data-c="c1"]')).to_have_count(1)
    assert page.evaluate("queue().length") == 1
    page.locator('#doc .scrv-from[data-c="c1"]').click()
    expect(page.locator("#pop")).to_contain_text("Moved from line")
    page.locator("#pop").get_by_role("button", name="Reject").click()
    expect(page.locator("#counts")).to_contain_text("0 changes to decide")
    assert (repo / "paper.md").read_text() == old


def test_two_hub_tabs_hold_distinct_rounds_edits_and_drafts(repo, view, tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    hub.set_roots([str(tmp_path)])
    other = hub.create_tutorial(tmp_path / "second")
    first = rounds.start(repo, statement="Read only manuscript A.")
    second = rounds.start(other, statement="Review of manuscript B.")
    assert first.id == second.id
    page = view(home=True)
    url = page.url
    task = page.locator(".inbox-row").filter(has_text="ms").first
    expect(task).to_be_visible()
    page.locator(".hub-card").filter(has_text=str(repo)).get_by_text("Open", exact=True).click()
    expect(page.locator("#hubname")).to_have_text(repo.name)
    expect(page.locator("#doc .scrv-b").first).to_be_visible()
    assert "/p/" in page.url
    assert page.locator("#doc img").first.get_attribute("src").startswith("/p/")
    select(page, "imperfect detection")
    page.click('#tool [data-act="comment"]')
    page.fill("#pop textarea", "Draft for manuscript A only")
    page.reload()
    expect(page.locator("#doc .scrv-b").first).to_be_visible()
    block = page.locator("#doc .scrv-b").filter(has_text="imperfect detection").first
    block.hover()
    block.locator(".edit").click()
    field = page.locator(".editor textarea")
    field.fill(field.input_value().replace("heat and cold", "heat and frost"))
    tab = page.context.new_page()
    tab.goto(url)
    tab.locator(".hub-card").filter(has_text=str(other)).get_by_text("Open", exact=True).click()
    expect(tab.locator("#hubname")).to_have_text(other.name)
    select(tab, "imperfect detection")
    tab.click('#tool [data-act="comment"]')
    expect(tab.locator("#pop textarea")).to_have_value("")
    page.locator(".editor button.primary").click()
    expect(page.locator("#doc .scrv-ins").first).to_contain_text("frost")
    assert "heat and frost" in (repo / "paper.md").read_text()
    assert "heat and frost" not in (other / "paper.md").read_text()
    page.locator("#hint").get_by_text("Return review…").click()
    expect(page.locator("#pf-body button.primary")).to_be_enabled()
    tab.reload()
    expect(tab.locator("#hubname")).to_have_text(other.name)
    expect(page.locator("#pf-title")).to_contain_text(repo.name)
    page.locator("#pf-body button.primary").click()
    expect(page.locator("#mode")).to_have_text("Waiting")
    assert review.active(repo).status == "returned"
    assert review.active(other).status == "open"


def test_popup_has_fixed_revision_and_next_wraps_in_reading_order(repo, view):
    rounds.start(repo)
    edit(repo, "120 burrows", "132 burrows")
    page = view()
    page.locator('#doc [data-c="e1"][tabindex]').first.click()
    expect(page.locator("#pop")).to_contain_text("132")
    edit(repo, "heat and cold", "heat and frost")
    edit(repo, "The data was", "The data were")
    expect(page.locator('#doc [data-c="e3"]').first).to_be_visible()
    expect(page.locator("#pop")).to_be_hidden()
    page.locator('#doc [data-c="e2"][tabindex]').first.click()
    page.locator("#pop input[type=checkbox]").check()
    page.locator("#pop").get_by_text("Keep edit").click()
    expect(page.locator("#pop")).to_contain_text("were")
    page.locator("#pop").get_by_text("Keep edit").click()
    expect(page.locator("#pop")).to_contain_text("frost")


def test_comparison_is_read_only_and_stale_import_cannot_run(repo, view):
    rounds.start(repo)
    edit(repo, "120 burrows", "132 burrows")
    page = view()
    page.click("#queuebtn")
    page.select_option("#markup", "original")
    expect(page.locator("#qlist")).to_contain_text("Original is read only")
    expect(page.locator("#queue button.danger")).to_have_count(0)
    page.click("#comparebtn")
    text = (repo / "paper.md").read_text().replace("132 burrows", "180 burrows")
    page.locator('#comparebody input[type=file]').set_input_files({
        "name": "offline.md", "mimeType": "text/plain", "buffer": text.encode()})
    page.locator('#comparebody input[value=cur]').check()
    page.locator('#comparebody').get_by_text("Preview redline").click()
    expect(page.locator("#comparebar button.primary")).to_be_visible()
    expect(page.locator("#qlist")).to_contain_text("180")
    expect(page.locator("#queue button.danger")).to_have_count(0)
    edit(repo, "heat and cold", "heat and frost")
    expect(page.locator("#comparebar")).to_contain_text("Preview again")
    expect(page.locator("#comparebar button.primary")).to_have_count(0)
    page.get_by_role("button", name="Exit compare").click()
    expect(page.locator("#doc")).to_contain_text("frost")
    assert "132 burrows" in (repo / "paper.md").read_text()


def test_narrow_toolbar_and_coverage_jump(repo, view):
    rounds.start(repo)
    edit(repo, "mackenzie2002", "missing2002")
    page = view(width=390, height=844)
    badge, next_btn = [page.locator(s).bounding_box() for s in ("#mode", "#prev")]
    assert badge["x"] + badge["width"] <= next_btn["x"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#morebtn")
    page.click("#outlinebtn")
    issue = page.locator("#coverage button").filter(has_text="missing2002")
    expect(issue.first).to_be_visible()
    issue.first.click()
    expect(page.locator("#doc .flash").first).to_contain_text("imperfect detection")


def test_hub_inbox_opens_a_live_decision_and_preflight_rechecks_unrelated_files(repo, view, tmp_path, monkeypatch):
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    hub.set_roots([str(tmp_path)])
    marker = repo / "analysis.py"
    marker.write_text("n = 100\n")
    git(repo, "add", marker.name)
    git(repo, "commit", "-qm", "Calculation")
    rounds.start(repo)
    edit(repo, "120 burrows", "132 burrows")
    page = view(home=True)
    page.locator(".inbox-row").get_by_text("Review edits", exact=True).click()
    expect(page.locator("#pop")).to_contain_text("132")
    page.keyboard.press("Escape")
    page.locator("#hint").get_by_text("Return review…").click()
    confirm = page.locator("#pf-body button.primary")
    expect(confirm).to_be_enabled()
    marker.write_text("n = 175\n")
    confirm.click()
    refresh = page.locator("#pf-body").get_by_text("Refresh preview")
    expect(refresh.first).to_be_visible()
    assert review.active(repo).status == "open"
    refresh.first.click()
    expect(page.locator("#pf-body")).to_contain_text("analysis.py · outside manuscript")
    expect(confirm).to_be_enabled()


def test_moved_author_branch_requires_its_own_confirmation_and_a_fresh_close(repo, view, monkeypatch):
    rv = rounds.start(repo)
    rounds.return_round(repo, push=False)
    git(repo, "checkout", "-q", "main")
    edit(repo, "120 burrows", "132 burrows")
    git(repo, "commit", "-qam", "Later census")
    monkeypatch.setenv("SCRIVMARK_AS", "Author Smith")
    rounds.open_round(repo, rv.id)
    page = view()
    page.locator("#roundbtn").click()
    page.locator("#roundbody").get_by_text("Close & merge…", exact=True).click()
    body = page.locator("#pf-body")
    expect(body.get_by_role("button", name="Close & merge", exact=True)).to_be_disabled()
    body.get_by_text("Bring in author changes and review…", exact=True).click()
    expect(body).to_contain_text("Incoming from author · paper.md")
    assert "120 burrows" in (repo / "paper.md").read_text()
    body.get_by_role("button", name="Bring in author changes and review", exact=True).click()
    expect(body.get_by_role("button", name="Close & merge", exact=True)).to_be_enabled(timeout=10000)
    assert "132 burrows" in (repo / "paper.md").read_text()
    assert review.active(repo).status == "returned"


def test_start_of_generated_citation_cannot_be_mistaken_for_source_digits(repo, view):
    rounds.start(repo)
    edit(repo, "heat and cold", "heat and cold since 2002")
    page = view()
    page.locator("#doc span.citation").first.evaluate("""citation => {
      const walker = document.createTreeWalker(citation, NodeFilter.SHOW_TEXT);
      for (let n; (n = walker.nextNode());) {
        const i = n.data.indexOf('2002');
        if (i < 0) continue;
        const r = document.createRange();
        r.setStart(n, i); r.setEnd(n, i + 4);
        getSelection().removeAllRanges(); getSelection().addRange(r);
        return;
      }
      throw Error('Citation year missing');
    }""")
    expect(page.locator("#tool")).to_be_visible()
    page.click('#tool [data-act="ask"]')
    page.fill("#pop textarea", "Is the citation correct?")
    page.locator("#pop button.primary").click()
    expect(page.locator("#margin")).to_contain_text("Is the citation correct?")
    question, = review.asks(review.active(repo))
    assert question["anchor"]["selection"]["rendered"] == "2002"
    assert not question["anchor"]["selection"]["replaceable"]


def test_exchange_reveals_unmentioned_number_without_local_edits(repo, view, monkeypatch):
    from test_exchange import number_only

    number_only(repo, monkeypatch)
    page = view()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    expect(box.locator("del")).to_have_text("120")
    expect(box.locator("ins")).to_have_text("132")
    box.get_by_text("Show clean text").click()
    expect(box.locator(".ex-passage")).not_to_contain_text("120")
    box.locator("summary").click()
    expect(box.locator("pre")).to_contain_text("+We visited 132")
    box.get_by_text("Whole paper").click()
    expect(page.locator("#doc .scrv-ins").filter(has_text="132")).to_be_visible()
    page.get_by_text("Back to handover").click()
    expect(box.locator("ins")).to_have_text("132")
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    page.click("#queuebtn")
    page.locator("#qbulk .ex-open").click()
    box.get_by_label("Compare to handover").select_option("1")
    expect(box).to_contain_text("No manuscript or other file changes")
    box.get_by_text("Back to review").click()
    assert not errors and not git(repo, "status", "--porcelain")
