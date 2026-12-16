"""The setup check must explain the source order without fixing it for the author."""
import json
import re

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from conftest import git
from scrivmark import config, hub, release, render, review, rounds
from scrivmark.cli import app
from scrivmark.server import Viewer, build_app, project_url

ARTICLE, FIGURES, BIB = "text/article.md", "text/figures.md", "references/refs.yaml"
BODY = "# Trial\n\nEarlier work [@fixture]. See @fig-first and @fig-second.\n\n"
SLOT = '<div id="figures"></div>\n\n'
HEADING = "## References\n"
FIRST = "![First observation](first.svg){#fig-first}\n"
SECOND = "![Second observation](second.svg){#fig-second}\n"
PLATES = FIRST + "\n" + SECOND


@pytest.fixture
def paper(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SCRIVMARK_CONFIG_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("SCRIVMARK_AS", "Test Reader")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setattr(release, "latest", lambda: None)
    root = tmp_path / "draft"
    (root / "text").mkdir(parents=True)
    (root / "references").mkdir()
    (root / ARTICLE).write_text(BODY + SLOT + HEADING)
    (root / FIGURES).write_text(PLATES)
    (root / BIB).write_text("references:\n- id: fixture\n  type: book\n  title: A synthetic study\n")
    for name in ("first", "second"):
        (root / f"text/{name}.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>')
    config.write(root, [ARTICLE, FIGURES], [BIB], None)
    (root / ".gitignore").write_text(".scrivmark/\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.org")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Example manuscript")
    monkeypatch.chdir(root)
    return root


def contents(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if ".git" not in p.parts and p.is_file()}


def mapped(html, file, lines):
    # Pandoc can write the attributes of a source wrapper in either order.
    return any(f'data-file="{file}"' in tag and f'data-lines="{lines}"' in tag
               for tag in re.findall(r"<(?:section|div)\b[^>]*>", html))


@pytest.mark.parametrize("slot,line", [(SLOT, 7), ("", 5)])
def test_doctor_and_viewer_identify_the_layout_without_moving_blocks(paper, slot, line):
    (paper / ARTICLE).write_text(BODY + slot + HEADING)
    before = contents(paper)
    result = CliRunner().invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0, result.output
    note, = [c for c in json.loads(result.output) if c["check"] == "manuscript layout"]
    assert note["note"] and not note["ok"]
    for phrase in (f"{ARTICLE}:{line}", f"{FIGURES}:1", "reading order", "placeholder",
                   "generated bibliography", "review copy", "callouts", "only if redundant"):
        assert phrase in note["detail"]
    if slot:
        assert f"{ARTICLE}:5" in note["detail"]
    assert contents(paper) == before and not (paper / ".scrivmark").exists()

    state = Viewer(paper).state()
    item, = [i for i in state["coverage"]["issues"] if i["kind"] == "layout"]
    assert (item["file"], item["line"], item["excerpt"]) == (ARTICLE, line, HEADING.strip())
    assert item["message"] in note["detail"] and any(item["message"] in w for w in state["warnings"])
    html = state["html"]
    assert html.count(">References</h") == 2
    assert html.index(">References</h") < html.index('<figure id="fig-first"') < html.rindex(">References</h")
    assert mapped(html, ARTICLE, f"{line}-{line}")
    assert mapped(html, FIGURES, "1-1")
    assert mapped(html, BIB, "2-4")


def test_checks_leave_an_existing_review_and_its_anchors_alone(paper):
    rv = rounds.start(paper)
    review.comment(rv, review.anchor_quote(rv, FIGURES, "Second observation"), "Check caption.", "Test Reader")
    before = contents(paper), review.active(paper).rev(), git(paper, "show-ref")
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exit_code == 0 and "· manuscript layout" in result.output
    viewer = Viewer(paper, hub_mode=True)
    client = TestClient(build_app(viewer), base_url="http://127.0.0.1")
    client.cookies.set(viewer.cookie, viewer.token)
    body = {"files": [ARTICLE, FIGURES], "bibliography": [BIB]}
    check = client.post("/api/projects/layout", json=body)
    assert check.status_code == 200 and check.json()["note"] in result.output
    for change in ({"files": [FIGURES, ARTICLE]}, {"bibliography": []}):
        assert client.post("/api/projects/layout", json={**body, **change}).json() == {"note": None}
    unsafe = {**body, "files": ["../outside.md", FIGURES]}
    assert client.post("/api/projects/layout", json=unsafe).status_code == 400
    assert before == (contents(paper), review.active(paper).rev(), git(paper, "show-ref"))
    assert viewer.state()["threads"][0]["anchor"]["exact"] == "Second observation"
    assert all((paper / p).read_bytes() == data for p, data in before[0].items())


def test_setup_skips_pandoc_for_unrelated_layouts_and_tolerates_a_missing_reader(paper, monkeypatch):
    calls = []

    def unavailable(text):
        calls.append(text)
        raise FileNotFoundError("pandoc")

    monkeypatch.setattr(render, "pandoc_json", unavailable)
    ms = config.load(paper)
    (paper / ARTICLE).write_text(BODY)
    assert render.layout_note(ms) is None and not calls
    (paper / ARTICLE).write_text(BODY + HEADING)
    assert render.layout_note(ms) is None and len(calls) == 1
    assert not (paper / ".scrivmark").exists()


@pytest.mark.parametrize("article,figures", [
    (BODY + HEADING + "\n- Test. 2020. Manual entry.\n", PLATES),
    (BODY + HEADING, "Test. 2020. Manual entry.\n\n" + PLATES),
    (BODY, PLATES + "\n" + HEADING),
    (BODY + "~~~markdown\n" + SLOT + HEADING + "~~~\n", PLATES),
    (BODY + HEADING, "~~~markdown\n" + PLATES + "~~~\n"),
    (BODY + HEADING, "![Only text] with a label {#fig-first}\n"),
    (BODY.replace("@fixture", "@unknown") + HEADING, PLATES),
    ("~~~markdown\n" + BODY + "~~~\n\n" + HEADING, PLATES),
    (BODY + HEADING, "::: {#refs}\n:::\n\n" + PLATES),
    (BODY + HEADING, PLATES + "\n::: {#refs}\n:::\n"),
    ("---\nsuppress-bibliography: true\n---\n\n" + BODY + HEADING, PLATES),
    (BODY.replace("[@fixture]", "without a citation") + HEADING, PLATES),
    (BODY + PLATES, "## Appendix\n\nA paragraph.\n"),
])
def test_intentional_layouts_and_examples_are_quiet(paper, article, figures):
    (paper / ARTICLE).write_text(article)
    (paper / FIGURES).write_text(figures)
    assert render.layout_note(config.load(paper)) is None
    assert not any(i["kind"] == "layout" for i in Viewer(paper).state()["coverage"]["issues"])


@pytest.mark.parametrize("heading", ["## References ##", "References\n----------", "# References {.unnumbered}"])
def test_layout_recognises_heading_variants_and_front_matter_bibliography(paper, heading):
    config.write(paper, [ARTICLE, FIGURES], [], None)
    (paper / ARTICLE).write_text(f"---\nbibliography: {BIB}\n---\n" + BODY + heading + "\n")
    (paper / FIGURES).write_text("## Figures\n\n  " + PLATES)
    note = render.layout_note(config.load(paper))
    assert f"{ARTICLE}:8" in note and f"{FIGURES}:3" in note
    assert any(i["kind"] == "layout" for i in Viewer(paper).state()["coverage"]["issues"])


def test_corrected_review_copy_links_each_figure_once_before_the_final_bibliography(paper):
    (paper / ARTICLE).write_text("Earlier work [@fixture]. See @fig-first.\n\n" + FIRST +
                                 "\nA second trial appears in @fig-second.\n\n" + SECOND)
    config.write(paper, [ARTICLE], [BIB], None)
    assert render.layout_note(config.load(paper)) is None
    state = Viewer(paper).state()
    assert not state["warnings"]
    html = state["html"]
    assert len(re.findall(r"<h[1-6]\b[^>]*>References</h[1-6]>", html)) == 1
    for name in ("first", "second"):
        assert html.count(f'href="#fig-{name}"') == html.count(f'<figure id="fig-{name}"') == 1
        assert html.count(f'src="/files/text/{name}.svg"') == 1
        assert html.index(f'href="#fig-{name}"') < html.index(f'<figure id="fig-{name}"') < html.index(">References</h")
    assert html.index(">References</h") < html.index('id="refs"') < html.index('id="ref-fixture"')
    assert html.count('id="ref-fixture"') == html.count('href="#ref-fixture"') == 1
    assert mapped(html, ARTICLE, "7-7")


def test_hub_previews_the_selected_order_before_saving(paper, browser):
    from test_browser import expect, served_page

    (paper / config.CONFIG).unlink()
    hub.remember(paper)
    before = contents(paper)
    with served_page(paper, browser, home=True) as page:
        page.goto(page.url.rstrip("/") + project_url(paper))
        bib = page.get_by_role("checkbox", name=BIB)
        expect(bib).not_to_be_checked()
        note = page.locator("#hubhome [role=status]")
        bib.check()
        expect(note).to_contain_text(f"{ARTICLE}:7")
        page.get_by_role("button", name=f"Move {FIGURES} up").click()
        expect(note).to_be_empty()
        page.get_by_role("button", name=f"Move {FIGURES} down").click()
        expect(note).to_contain_text(f"{FIGURES}:1")
        bib.uncheck()
        expect(note).to_be_empty()
        assert contents(paper) == before
        bib.check()
        expect(note).to_contain_text("review copy")
        page.get_by_role("button", name="Save scrivmark.toml & open").click()
        expect(page.locator("#mode")).to_have_text("Reading")
        page.locator("#roundbtn").click()
        expect(page.locator("#roundbody")).to_contain_text(f"{ARTICLE}:7")
        expect(page.get_by_role("button", name="Start review round")).to_be_enabled()
        page.keyboard.press("Escape")
        page.locator("#outlinebtn").click()
        issue = page.locator("#coverage button").first
        expect(issue).to_contain_text("reading order")
        expect(issue).to_contain_text(f"{FIGURES}:1")
        issue.click()
        expect(page.locator('#doc .flash[data-file="text/article.md"][data-lines="7-7"]')).to_be_visible()
