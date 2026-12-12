"""Evidence reading in Chromium. No external paper or bibliography lookups."""
from test_browser import expect, view, select  # noqa: F401
from test_exchange import hand_back, respond, cli
from conftest import edit
from scrivmark import rounds


def test_pin_compare_and_return_to_selected_sentence(repo, view):
    rounds.start(repo)
    page = view()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    block = page.locator("#doc .scrv-b").filter(has_text="120 burrows")
    block.evaluate("b => b.scrollIntoView({block:'center'})")
    select(page, "120 burrows")
    pos = page.evaluate("getSelection().getRangeAt(0).getBoundingClientRect().top")
    page.locator('[data-act="pin"]').click()
    panel = page.locator("#evidence")
    expect(panel.locator(".ev-excerpt")).to_have_text("120 burrows")
    panel.get_by_text("Find evidence").click()
    panel.locator(".ev-options button").filter(has_text="tbl-occupancy").click()
    expect(panel.locator("table")).to_be_visible()
    expect(panel.locator(".ev-total")).not_to_contain_text("=")
    for button in panel.locator("tbody button").all():
        button.click()
    expect(panel.locator(".ev-total")).to_have_text("Burrows · 30 + 30 + 30 + 30 = 120")
    expect(panel.locator("tbody button")).to_have_count(4)
    page.select_option("#markup", "none")
    expect(panel.locator(".ev-total")).to_contain_text("= 120")
    page.select_option("#markup", "all")
    panel.get_by_text("Find evidence").click()
    search = panel.get_by_label("Search passages and evidence")
    search.fill("sunny aspects")
    search.press("Enter")
    panel.locator(".ev-options button").filter(has_text="sunny aspects").click()
    expect(panel.locator(".ev-excerpt").first).to_contain_text("north-west, the sunny aspects")
    expect(panel).to_contain_text("0.80")
    panel.get_by_text("Back to sentence").click()
    expect(panel).to_be_hidden()
    assert page.evaluate("getSelection().toString()") == "120 burrows"
    assert abs(page.evaluate("getSelection().getRangeAt(0).getBoundingClientRect().top") - pos) < 3
    assert not errors


def test_cross_reference_opens_correct_sheet_and_original(repo, view):
    rounds.start(repo)
    edit(repo, "30 |      0.40", "42 |      0.40")
    page = view(320, 680)
    xref = page.locator('#doc a[href="#tbl-occupancy"]').first
    xref.focus()
    page.keyboard.press("Enter")
    panel = page.locator("#evidence")
    expect(panel.locator("td button").first).to_have_text("42")
    expect(panel.get_by_text("Back to sentence")).to_be_focused()
    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth")
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    page.evaluate("setMarkup('original')")
    expect(page.locator("#notice")).to_contain_text("original manuscript")
    xref.click()
    expect(panel.locator("td button").first).to_have_text("30")
    panel.get_by_text("Back to sentence").click()
    page.locator('#doc a[href="#ref-mackenzie2002"]').first.click()
    expect(panel).to_contain_text("Entry located · source not inspected")
    expect(panel).to_contain_text("MacKenzie")
    panel.get_by_text("Back to sentence").click()
    page.locator('#doc a[href="#eq-detect"]').first.click()
    expect(panel).to_contain_text("Equation · eq-detect")
    expect(panel).to_contain_text("(1 - p)^K")


def test_exchange_compares_changed_image_even_when_caption_unchanged(repo, monkeypatch, view):
    rid = cli("start")["id"]
    hand_back(monkeypatch, rid)
    image = repo / "figures" / "burrows.svg"
    image.write_bytes(image.read_bytes() + b"\n")
    pf = cli("respond", "--no-push", "--dry-run")
    assert pf["outside"] == ["figures/burrows.svg"]
    respond(monkeypatch, "--confirm", pf["confirmation"])
    page = view()
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    box.get_by_text("Compare figure").click()
    expect(box.locator(".ev-status")).to_have_text("Image changed")
    images = box.locator(".ev-card img")
    expect(images).to_have_count(2)
    assert images.first.get_attribute("src") != images.last.get_attribute("src")
    assert all(img.evaluate("e => e.complete && e.naturalWidth > 0") for img in images.all())
    expect(box.locator(".ev-card").last).to_contain_text("Estimated burrow occupancy")


def test_exchange_compares_distinct_citation_keys_without_outside_requests(repo, monkeypatch, view):
    rid = cli("start")["id"]
    hand_back(monkeypatch, rid)
    edit(repo, "[@mackenzie2002]", "[@royle2003]")
    respond(monkeypatch)
    edit(repo, "Royle", "CURRENT-MUST-NOT-LEAK", "refs.bib")
    page = view()
    requests = []
    page.on("request", lambda r: requests.append(r.url))
    page.locator("#hint .ex-open").click()
    box = page.locator("#exchangebox")
    box.get_by_text("Compare references").click()
    expect(box.locator(".ev-card").first).to_contain_text("MacKenzie")
    expect(box.locator(".ev-card").last).to_contain_text("Royle")
    expect(box.locator(".ev-card").last).not_to_contain_text("CURRENT-MUST-NOT-LEAK")
    expect(box.locator(".ev-qualification")).to_have_count(2)
    assert all(url.startswith("http://127.0.0.1:") for url in requests)
