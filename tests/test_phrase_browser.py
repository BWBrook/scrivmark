import pytest

from test_browser import expect, select, view
from test_phrase import manuscript


def test_wording_from_keyboard_and_byte_exact_undo(repo, view):
    data = b"We should\r\nshould act.\r\n\r\nWe should should act."
    manuscript(repo, data)
    page = view(320, 680)
    # Pandoc can wrap a soft break in a literal newline in an HTML text node.
    page.locator("#doc p").first.evaluate("""p => {
      const text = p.firstChild, r = document.createRange();
      r.setStart(text, 3); r.setEnd(text, 16);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }""")
    page.keyboard.press("Shift+F10")
    action = page.get_by_role("button", name="Suggest wording")
    expect(action).to_be_focused()
    assert action.evaluate("b => b.getBoundingClientRect().right <= innerWidth && getComputedStyle(b).outlineStyle !== 'none'")
    page.keyboard.press("Enter")
    expect(page.locator("#suggestion")).to_be_focused()
    expect(page.locator(".wording-preview del")).to_have_text("should should")
    page.keyboard.type("should")
    page.keyboard.press("Enter")
    undo = page.locator("#wording-undo").get_by_text("Undo", exact=True)
    expect(undo).to_be_visible()
    assert (repo / "paper.md").read_bytes() == data.replace(b"should\r\nshould", b"should")
    expect(page.locator("#doc .scrv-b").first).to_be_focused()
    undo.click()
    expect(undo).to_have_count(0)
    assert (repo / "paper.md").read_bytes() == data


def test_source_editor_receives_link_and_structural_paste(repo, view):
    manuscript(repo, "🌿 See [those results](target) in detail.".encode())
    page = view(640, 620)
    select(page, "those results")
    page.click('[data-act="suggest"]')
    expect(page.locator("#pop")).to_contain_text("Links")
    page.get_by_role("button", name="Open source editor").click()
    source = page.locator(".editor textarea")
    expect(source).to_be_focused()
    assert source.evaluate("e => e.value.slice(e.selectionStart, e.selectionEnd)") == "those results"
    page.keyboard.press("Escape")
    select(page, "detail")
    page.click('[data-act="suggest"]')
    page.fill("#suggestion", "detail\n\n# Section")
    expect(page.locator("#pop")).to_contain_text("Line breaks")
    expect(page.get_by_role("button", name="Save wording")).to_be_disabled()
    page.get_by_role("button", name="Open source editor").click()
    expect(source).to_be_focused()
    assert source.evaluate("e => e.value.slice(e.selectionStart, e.selectionEnd)") == "detail"


def test_generated_selection_hands_off_to_the_exact_math_at_double_zoom(repo, view):
    manuscript(repo, b"See 42 observations, then $42$ again.")
    page = view(640, 800)
    page.evaluate("document.documentElement.style.zoom = '2'")
    page.locator("#doc math mn").first.evaluate("""node => {
      const r = document.createRange();
      r.selectNodeContents(node);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }""")
    expect(page.locator("#tool")).to_be_visible()
    page.click('[data-act="suggest"]')
    source = page.get_by_role("button", name="Open source editor")
    expect(source).to_be_visible()
    assert page.locator("#pop").evaluate("""b => {
      const r = b.getBoundingClientRect();
      return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight;
    }""")
    source.click()
    editor = page.locator(".editor textarea")
    expect(editor).to_be_focused()
    assert editor.evaluate("e => e.value.slice(e.selectionStart, e.selectionEnd)") == "$42$"


@pytest.mark.parametrize("multiple", [False, True])
def test_selection_across_markup_or_blocks_offers_only_source(repo, view, multiple):
    data = b"We *should* should act.\n\nThey agreed."
    manuscript(repo, data)
    page = view()
    page.evaluate("""multiple => {
      const [a, b] = document.querySelectorAll("#doc p");
      const r = document.createRange();
      r.setStart(a.querySelector("em").firstChild, 0);
      r.setEnd(multiple ? b.firstChild : a.lastChild, multiple ? 4 : 7);
      getSelection().removeAllRanges(); getSelection().addRange(r);
    }""", multiple)
    expect(page.locator("#tool")).to_be_visible()
    page.click('[data-act="suggest"]')
    expect(page.locator("#pop")).to_contain_text("several blocks" if multiple else "formatting")
    expect(page.get_by_role("button", name="Save wording")).to_be_hidden()
    page.get_by_role("button", name="Open source editor").click()
    editor = page.locator(".editor textarea")
    expect(editor).to_be_focused()
    selected = editor.evaluate("e => e.value.slice(e.selectionStart, e.selectionEnd)")
    assert selected == ("should* should act." if multiple else "should* should")
    assert (repo / "paper.md").read_bytes() == data


def test_stale_proposal_survives_refresh_and_history_clear(repo, view):
    manuscript(repo, b"We should should act.")
    page = view()
    select(page, "should should")
    page.click('[data-act="suggest"]')
    page.fill("#suggestion", "must")
    expect(page.get_by_role("button", name="Save wording")).to_be_enabled()
    updated = "We should should act.\n\nAdded elsewhere."
    (repo / "paper.md").write_text(updated)
    page.keyboard.press("Enter")
    expect(page.locator("#pop")).to_contain_text("changed")
    page.evaluate("ScrivmarkReading.clear(S.st.reading_scope)")
    page.reload()
    expect(page.locator("#doc")).to_contain_text("Added elsewhere")
    select(page, "should should")
    page.click('[data-act="suggest"]')
    expect(page.locator("#suggestion")).to_have_value("must")
    assert (repo / "paper.md").read_text() == updated


@pytest.mark.parametrize("reader", [False, True])
def test_resume_moved_passage_without_storing_text(repo, view, reader):
    paragraphs = [f"Unique paragraph number {i} with several words for a test." for i in range(80)]
    manuscript(repo, "\n\n".join(paragraphs).encode())
    page = view(640, 520)
    if reader:
        page.goto(page.url + "read")
    phrase = paragraphs[44]
    passage = page.locator("#doc .scrv-b").filter(has_text=phrase)
    expect(passage).to_be_visible()
    passage.evaluate("e => scrollBy(0, e.getBoundingClientRect().top - document.querySelector('#bar').offsetHeight)")
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => { ScrivmarkReading.flush(); done(); }))")
    stored = page.evaluate("localStorage[Object.keys(localStorage).find(k => k.startsWith('scrivmark-position:'))]")
    assert "Unique" not in stored and len(stored) < 250
    page.goto("about:blank")
    paragraphs.insert(19, paragraphs.pop(44))
    (repo / "paper.md").write_text("\n\n".join(paragraphs))
    page.go_back()
    page.reload()
    expect(passage).to_be_in_viewport()
    assert abs(passage.evaluate("e => e.getBoundingClientRect().top - document.querySelector('#bar').offsetHeight")) < 3


def test_blocked_storage_uses_memory_and_no_shortcuts_in_editor(repo, view):
    manuscript(repo, b"We should should act.")
    page = view()
    page.add_init_script("""Object.defineProperty(window, 'localStorage', {get() {throw new Error('blocked')}})""")
    page.reload()
    expect(page.locator(".reading-notice")).to_contain_text("only in this tab")
    select(page, "should should")
    page.click('[data-act="suggest"]')
    page.keyboard.type("qjk")
    expect(page.locator("#queue")).to_be_hidden()
    page.keyboard.press("Escape")
    select(page, "should should")
    page.click('[data-act="suggest"]')
    expect(page.locator("#suggestion")).to_have_value("qjk")
