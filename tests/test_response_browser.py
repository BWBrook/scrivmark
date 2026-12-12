"""Real downloads, offline rendering, immutable history and explicit carry-forward."""
import base64
import re

from test_browser import expect, view  # noqa: F401
from test_exchange import cli, two_edits
from test_response import private_question
from conftest import edit, git
from scrivmark import review


def test_offline_response_is_explicit_and_matches_its_preview(repo, monkeypatch, view, tmp_path):
    graphic = repo / "figures" / "burrows.svg"
    graphic.write_text(graphic.read_text().replace("</svg>", "<!--SVGSECRET--><metadata>SVGSECRET</metadata></svg>"))
    git(repo, "commit", "-qam", "picture metadata")
    rid, t = private_question(repo, monkeypatch, picture=True)
    page = view()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(6000)
    page.click("#queuebtn")
    page.locator("#qbulk").get_by_text("Record & response").click()
    box = page.locator("#recordbox")
    preview = box.get_by_text("Preview response")
    expect(preview).to_be_disabled()
    row = box.locator(".rec-point").filter(has_text="Is this total")
    expect(row.locator("[data-picture]")).to_be_disabled()
    row.locator("[data-point]").check()
    for ev in row.locator("[data-link]").all():
        ev.check()
    row.locator("[data-picture]").check()
    preview.click()
    frame = page.frame_locator("#recordbox iframe")
    expect(frame.locator("table")).to_contain_text("0.40")
    expect(frame.locator("img")).to_be_visible()
    expected = box.locator("pre").text_content()
    with page.expect_download() as html:
        box.get_by_text("Download HTML").click()
    file = tmp_path / "for-reader.html"
    html.value.save_as(file)
    assert file.read_text() == expected
    box.get_by_label("File format").select_option("md")
    md = box.get_by_label("Markdown file")
    original = md.input_value()
    md.fill(original + "\nThe count is under review.\n")
    with page.expect_download() as download:
        box.get_by_text("Download Markdown").click()
    markdown = download.value.path().read_text()
    assert markdown == md.input_value() and "under review" not in expected
    for text in (markdown, expected):
        assert "SECRET" not in text and not re.search(r"https?:|<script|file:|/Users/", text)
        assert "Is this total" in text and "I rechecked" in text and "changed since attachment" in text
        assert rid not in text and "42" in text and "0.40" in text
    asset, = re.findall(r"data:image/png;base64,([a-zA-Z0-9+/=]+)", expected)
    png = base64.b64decode(asset)
    assert png.startswith(b"\x89PNG") and b"SECRET" not in png and asset in markdown
    # Load a real file with no Git working copy, viewer token, cookies or network.
    offline = page.context.browser.new_context(offline=True)
    try:
        reader = offline.new_page()
        requests = []
        reader.on("request", lambda r: requests.append(r.url))
        reader.goto(file.as_uri())
        assert requests == [file.as_uri()]
        assert reader.locator("img").evaluate("i => i.complete && i.naturalWidth > 0")
        expect(reader.locator("table td").nth(1)).to_have_text("42")
        expect(reader.locator("body")).to_contain_text("Discussion · open")
        expect(reader.locator("a,script,form,iframe")).to_have_count(0)
    finally:
        offline.close()
    box.get_by_text("Change selection").click()
    expect(row.locator("[data-point]")).to_be_checked()
    assert not errors


def test_reopen_and_carry_without_switching_branches(repo, monkeypatch, view):
    tid = two_edits(repo, monkeypatch, False)
    rid = review.active(repo).id
    cli("close", "--no-push")
    old = repo / "reviews" / f"{rid}.json"
    before = old.read_bytes()
    edit(repo, "120 burrows", "139 burrows")
    git(repo, "commit", "-qam", "later correction")
    new = cli("start")["id"]
    page = view(360,740)
    page.set_default_timeout(6500)
    page.click("#roundbtn")
    page.locator("#roundbody").get_by_text("View record", exact=True).click()
    box = page.locator("#recordbox")
    expect(box).to_contain_text("At closure")
    assert box.evaluate("e => e.scrollWidth <= e.clientWidth")
    box.get_by_text("Later edits", exact=False).click()
    expect(page.locator("#exchangebox .ex-passage").first).to_contain_text("139")
    page.locator("#exchangebox [data-close]").click()
    select = box.get_by_label("Saved version")
    select.select_option("1")
    box.get_by_text("Read changes").click()
    expect(page.locator("#exchangebox")).to_contain_text("Handover 1")
    expect(page.locator("#exchangebox")).not_to_contain_text("139 burrows")
    expect(page.locator("#exchangebox").get_by_text("Ask about this")).to_have_count(0)
    page.locator("#exchangebox [data-close]").click()
    select.select_option("closed")
    box.get_by_text("Carry this question forward").click()
    expect(box).to_contain_text("passage has changed")
    box.get_by_label("Passage in current manuscript").fill("139 burrows")
    box.get_by_label("Question for the new thread").fill("Does the corrected count agree?")
    expect(box.get_by_text("Create new thread")).to_be_hidden()
    box.get_by_text("Check placement").click()
    expect(box.locator("mark")).to_have_text("139 burrows")
    box.get_by_text("Create new thread").click()
    expect(box).to_contain_text("Added as")
    assert old.read_bytes() == before
    rv = review.active(repo)
    assert rv.id == new
    t, = rv.rec["threads"]
    assert t["carried_from"]["thread"] == tid and t["messages"][0]["body"] == "Does the corrected count agree?"
