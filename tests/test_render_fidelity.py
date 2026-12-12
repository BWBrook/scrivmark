import base64
import re

import pytest

from conftest import edit, git
from scrivmark import compare, config, latex, render, rounds
from scrivmark.server import Viewer

needs_tex = pytest.mark.skipif(latex.reader_problem() is not None, reason="LaTeX reader unavailable")


def tex(body, preamble=""):
    return f"\\documentclass{{article}}\n{preamble}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"


def read(root, sources):
    for rel, text in sources.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    coverage = {}
    html, warnings = render.render(root, config.Manuscript(root, list(sources)), coverage=coverage)
    return html, warnings, coverage


def test_historical_and_offline_references_use_their_own_year_and_figure(repo):
    graphic = repo / "figures/burrows.svg"
    initial = base64.b64encode(graphic.read_bytes()).decode()
    rv = rounds.start(repo)
    base = rv.rec["round"]["base"]
    changed = (repo / "refs.bib").read_text().replace("year={2002}", "year={2019}")
    preview = compare.compare_offline(repo, {"refs.bib": changed})
    assert "et al. 2019" in preview["html"]
    assert preview["files_changed"] == ["refs.bib"] and len(preview["changes"]) == 1
    change = preview["changes"][0]
    assert change["type"] == "file" and "year={2002}" in change["base"] and "year={2019}" in change["new"]
    assert "year={2002}" in preview["html"] and "year={2019}" in preview["html"]
    (repo / "refs.bib").write_text(changed)
    graphic.write_text("<svg xmlns='http://www.w3.org/2000/svg'><text>New figure</text></svg>")
    updated = base64.b64encode(graphic.read_bytes()).decode()
    original = Viewer(repo).original()
    comparison = compare.compare_refs(repo, base, base)
    for item in [original, comparison]:
        assert "et al. 2002" in item["html"] and "2019" not in item["html"]
        assert initial in item["html"] and updated not in item["html"]
    assert comparison["changes"] == []
    comparison = compare.compare_refs(repo, base)
    doc = compare.html_document(comparison)
    assert "figures/burrows.svg" in comparison["files_changed"]
    assert updated in doc and initial in doc and 'src="/files/' not in doc
    assert comparison["changes"] == compare.compare_refs(repo, base, include_html=False)["changes"]
    edit(repo, "[@mackenzie2002]", "")
    redline = compare.compare_refs(repo, base)["html"]
    assert "et al. 2002" in redline and "et al. 2019" not in redline


def test_historical_manifest_selects_the_old_style_and_sources(repo):
    csl = """<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">
    <info><title>Sample</title><id>https://example.org/sample</id><updated>2026-01-01T00:00:00Z</updated></info>
    <citation><layout><text value="OLD STYLE"/></layout></citation>
    <bibliography><layout><text variable="title"/></layout></bibliography></style>"""
    (repo / "style.csl").write_text(csl)
    config.write(repo, ["paper.md"], ["refs.bib"], "style.csl")
    git(repo, "add", "style.csl", "scrivmark.toml")
    git(repo, "commit", "-qm", "Earlier style")
    (repo / "style.csl").write_text(csl.replace("OLD STYLE", "NEW STYLE"))
    git(repo, "mv", "paper.md", "new.md")
    config.write(repo, ["new.md"], ["refs.bib"], "style.csl")
    old = compare.compare_refs(repo, "HEAD", "HEAD")
    assert "OLD STYLE" in old["html"] and "NEW STYLE" not in old["html"]
    assert "paper.md" in old["html"] and not old["warnings"]
    new = compare.compare_refs(repo, "HEAD")
    assert "NEW STYLE" in new["html"] and "style.csl" in new["files_changed"]
    assert {"paper.md", "new.md"} <= set(new["files_changed"])


def test_absent_dependencies_are_disclosed_without_substituting_live_files(repo):
    git(repo, "rm", "-q", "figures/burrows.svg", "refs.bib")
    git(repo, "commit", "-qm", "Missing dependencies")
    (repo / "figures").mkdir(exist_ok=True)
    (repo / "figures/burrows.svg").write_text("<svg/>")
    (repo / "refs.bib").write_text("@article{royle2003, year={2026}}")
    result = compare.compare_refs(repo, "HEAD", "HEAD")
    issues = result["coverage"]["issues"]
    assert {"missing", "citation", "figure"} <= {x["kind"] for x in issues}
    assert "data:image" not in result["html"] and "2026" not in result["html"]
    assert "Figure unavailable" in compare.html_document(result)


def test_structured_byline_and_abstract_with_citation_have_source_locations(repo):
    front = """---
title: Field notes
author:
  - name: {given: Alex, family: Author}
    affiliation: Field Station
  - name: Sam Student
bibliography: refs.bib
abstract: |
  A **strong** result.
  Earlier work [@royle2003].
---

Methods.
"""
    html, warnings, report = read(repo, {"paper.qmd": front})
    assert "Alex Author" in html and "Sam Student" in html and ">true<" not in html
    assert re.search(r'<div class="scrv-b scrv-abstract"[^>]*data-lines="8-10"', html)
    assert "<strong>strong</strong>" in html and "Royle and Nichols 2003" in html
    assert not warnings and report["sources"][0]["blocks"] == 2


def test_coverage_reports_location_of_unresolved_citations_references_and_figures(tmp_path):
    text = "Heading.\n\nSee @fig-missing and\nfollow-up work [@absent].\n\n![Data](lost.png)\n"
    _, _, report = read(tmp_path, {"draft.md": text})
    assert {(x["kind"], x["file"], x["line"]) for x in report["issues"]} == {
        ("citation", "draft.md", 4), ("reference", "draft.md", 3), ("figure", "draft.md", 6)}
    assert all(x["excerpt"] == text.splitlines()[x["line"] - 1] for x in report["issues"])


@needs_tex
def test_abstract_and_adjacent_equations_survive_the_latex_reader(tmp_path):
    body = r"""\begin{abstract}
An important result.
\end{abstract}

See first \eqref{eq:a} and second \eqref{eq:b}.
\begin{equation}
x=y\label{eq:a}
\end{equation}
\begin{equation}
y=z\label{eq:b}
\end{equation}"""
    html, warnings, _ = read(tmp_path, {"main.tex": tex(body)})
    assert "An important result." in html and 'data-lines="4-6"' in html
    assert 'href="#eq-eq:a"' in html and 'href="#eq-eq:b"' in html
    assert 'class="scrv-xref">2</a>' in html and "??" not in html and "{#eq-" not in html and not warnings


@needs_tex
@pytest.mark.parametrize("first", ["positive", "negative"])
def test_shared_fragments_expand_in_the_including_document_with_its_preamble(tmp_path, first):
    second = "negative" if first == "positive" else "positive"
    docs = {"paper.tex": tex(r"\input{sections/results}", r"\input{defs}"),
            "defs.tex": rf"\newcommand{{\effect}}{{{first}}}",
            "sections/results.tex": r"\input{claim}",
            "claim.tex": r"The direction was \effect{}.",
            "sections/claim.tex": "Unrelated text.",
            "appendix.tex": tex(r"\input{sections/results}", rf"\newcommand{{\effect}}{{{second}}}")}
    html, _, report = read(tmp_path, docs)
    assert re.findall(r"The direction was (\w+)\.", html) == [first, second]
    assert html.index("Detached source") < html.index("Unrelated text")
    assert {x["file"] for x in report["sources"] if x["detached"]} == {"sections/claim.tex"}
    assert [x["kind"] for x in report["issues"]] == ["detached"]
    assert "claim.tex" in latex.detect(tmp_path, lambda _: False)["files"]
    assert "sections/claim.tex" not in latex.detect(tmp_path, lambda _: False)["files"]


@needs_tex
def test_removed_input_is_detached_and_an_unknown_macro_does_not_silently_vanish(tmp_path):
    main = tex("We observed \\unknown{99} samples.\n\n\\input{methods}")
    sources = {"main.tex": main, "methods.tex": "The method.\n"}
    html, warnings, report = read(tmp_path, sources)
    assert "The method." in html and "Detached source" not in html
    assert r"\unknown{99}" in html and "could not be expanded" in warnings
    assert report["issues"][0]["file"] == "main.tex" and report["issues"][0]["line"] == 4
    sources["main.tex"] = main.replace(r"\input{methods}", "")
    html, warnings, report = read(tmp_path, sources)
    assert html.index("Detached source") < html.index("The method.")
    assert report["sources"][1]["detached"] and "outside the assembled document" in warnings


def test_yaml_only_reference_changes_invalidate_both_live_viewer_caches(repo):
    from scrivmark.server import Viewer

    (repo / "scrivmark.toml").write_text('[manuscript]\nfiles = ["paper.md"]\n')
    (repo / "paper.md").write_text("---\nbibliography: refs.bib\n---\n\nCitation [@mackenzie2002].\n")
    v = Viewer(repo)
    assert "2002" in v.state()["html"] and "2002" in v.clean()["html"]
    path = repo / "refs.bib"
    path.write_text(path.read_text().replace("year={2002}", "year={2019}"))
    assert "2019" in v.state()["html"] and "2019" in v.clean()["html"]
