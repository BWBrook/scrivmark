import pytest

from conftest import edit, git
from scrivmark import latex, review, rounds, state, textdiff
from scrivmark.errors import Conflict
from scrivmark.server import Viewer


def start(repo, text):
    (repo / "paper.md").write_text(text)
    git(repo, "commit", "-qam", "Draft")
    return rounds.start(repo)


def handover(repo, monkeypatch):
    pf = rounds.preflight(repo, step="return", push=False)
    rid = rounds.return_round(repo, push=False, confirmation=pf["confirmation"])["round"]
    monkeypatch.setenv("SCRIVMARK_AS", "Sam Student")
    rounds.open_round(repo, rid)
    return review.active(repo)


def test_kept_edits_follow_base_placements_and_bibliography_changes_are_actionable(repo):
    text = "The northern count was high.\n\nThe southern count was high.\n"
    rv = start(repo, text)
    paper, bib = repo / "paper.md", repo / "refs.bib"
    paper.write_text(text.replace("high", "low"))
    a, b = review.live_changes(rv)
    review.decide_live(rv, a["key"], "accepted", "BWB")
    assert review.summary(rv)["live_changes"]["kept"] == 1
    edit(repo, "low", "high")
    orig = bib.read_text()
    edit(repo, "year={2003}", "year={2004}", "refs.bib")
    south, refs = review.live_changes(rv)
    assert south["state"] == "pending" and south["key"] == b["key"]
    assert refs["type"] == "file" and "year={2004}" in refs["diff"]
    assert review.summary(rv)["live_changes"]["pending"] == 2
    assert review.summary(rv)["frozen_changes"]["pending"] == 0
    uid = review.decide_all_live(rv, "rejected", "BWB", rv.rev())["undo_id"]
    assert paper.read_text() == text and bib.read_text() == orig
    review.undo_live(rv, uid, rv.rev())
    assert "southern count was low" in paper.read_text() and "year={2004}" in bib.read_text()


@pytest.mark.parametrize("status", ["M", "A", "D", "R", "R-original"])
def test_reversing_accepted_file_does_not_overwrite_author_work(repo, monkeypatch, status):
    original = repo / "refs.bib"
    other = repo / "other.bib"
    rounds.start(repo)
    if status == "M":
        edit(repo, "year={2003}", "year={2004}", "refs.bib")
    elif status == "A":
        other.write_text("@book{New, title={Example}}\n")
        git(repo, "add", "other.bib")
    elif status == "D":
        git(repo, "rm", "-q", "refs.bib")
    else:
        git(repo, "mv", "refs.bib", "other.bib")
    rv = handover(repo, monkeypatch)
    c, = review.changes(rv)
    assert c["status"] == status[0]
    review.decide(rv, c["id"], "accepted", "SS", rv.rev())
    path = other if status in ("R", "A") else original
    with path.open("a") as f:
        f.write("@book{Mine, title={Author revision}}\n")
    before = {p: p.read_bytes() if p.exists() else None for p in (original, other)}
    c, = review.changes(rv)
    assert not c["can_reject"] and c["conflict"]
    with pytest.raises(Conflict):
        review.decide(rv, c["id"], "rejected", "SS", rv.rev())
    assert review.active(repo).rec["changes"][0]["decision"] == "accepted"
    assert before == {p: p.read_bytes() if p.exists() else None for p in (original, other)}


@pytest.mark.parametrize("old,new", [
    ("-0.03", "0.42"), ("−4.2e-3", "3.5E+4"), ("1.2 × 10⁻³", "7.1 × 10⁻²"),
    ("< 5.2–7.3 kg", "≥ 6.9–8.4 g"), ("7.1 ± 0.3", "6.3 ± 0.2"),
    ("2.1% to 4.3%", "3.2% to 5.7%"), ("2.0 mg kg−1", "4.3 mg g−1"),
    ("1.2-cell", "2.7-cell"), ("−1.4e-5 kg", "+4.5e+3 g"),
    ("robust", "**robust**"), ("not significant", "_not significant_"),
    ("conclusive", "(conclusive)"),
])
def test_measurements_and_paired_syntax_form_one_decision(old, new):
    text = "We found the change was {} in this study.\n"
    u, = textdiff.diff_units(text.format(old), text.format(new))
    assert (u.old_text, u.new_text) == (old, new)


@pytest.mark.skipif(latex.reader_problem() is not None, reason="Needs the LaTeX reader")
def test_latex_command_and_braces_stay_together():
    src = "The robust result agrees with previous estimates at 3.2\\%.\n"
    new = src.replace("robust", r"\emph{robust}").replace("3.2", "2.7")
    units = textdiff.diff_units(src, new, tex=True)
    assert [(u.old_text, u.new_text) for u in units] == [
        ("robust", r"\emph{robust}"), (r"3.2\%", r"2.7\%")]


def test_only_whole_values_and_balanced_wrappers_merge(repo, monkeypatch):
    text = ("The rate was 2.1% in our northern sample.\n\nA robust result followed.\n\n"
            "| Area | Estimate |\n| --- | --- |\n| South | -0.03 |\n")
    start(repo, text)
    revised = text.replace("2.1%", "3.5%").replace("robust", "**robust**").replace("-0.03", "0.42")
    (repo / "paper.md").write_text(revised)
    rv = handover(repo, monkeypatch)
    cs = review.changes(rv)
    assert [c["base"] for c in cs] == ["2.1%", "robust", "-0.03"]
    review.decide(rv, "c1", "accepted", "SS")
    assert review.decide_all(rv, "rejected", "SS")["done"] == ["c2", "c3"]
    review.undo(rv, "c2")
    review.decide(rv, "c2", "accepted", "SS")
    rounds.close_round(repo, push=False)
    assert git(repo, "show", "main:paper.md") == revised.replace("0.42", "-0.03")


def test_author_revision_of_numeric_unit_supersedes_the_whole_proposal(repo, monkeypatch):
    start(repo, "The estimate for the first site was > -1.4e-5 kg.\n")
    edit(repo, "> -1.4e-5 kg", "≤ 2.3e-6 g")
    rv = handover(repo, monkeypatch)
    edit(repo, "2.3e-6 g", "2.3e-6 mg")
    c, = review.changes(rv)
    assert c["state"] == "superseded" and not c["can_reject"]
    assert review.decide_all(rv, "rejected", "SS") == {"done": [], "skipped": []}
    rounds.close_round(repo, push=False)
    assert git(repo, "show", "main:paper.md").endswith("≤ 2.3e-6 mg.\n")


@pytest.mark.parametrize("selected,confidence", [
    ("2", "exact"), ("", "block"), ("not found", "block"), ("very strong effects", "unbalanced"),
])
def test_ask_replaces_only_exact_balanced_selection(repo, selected, confidence):
    text = "Our sample included 2 sites. We saw *very* strong effects.\n"
    rv = start(repo, text)
    a = Viewer(repo).anchor_from(rv, {"file": "paper.md", "lines": "1-1", "text": selected})
    assert a["selection"]["confidence"] == confidence
    q = review.add_ask(rv, a, "Check this.", "BWB")
    review.update_ask(rv, q["id"], "I recommend revising it.", wording="4", by="Reviewer agent", done=True)
    assert review.unnamed_agents(rv, "Reviewed by BWB.") == ["Reviewer agent"]
    assert review.answered_asks(rv)[0]["done"]
    if confidence == "exact":
        review.apply_ask(rv, q["id"])
        assert (repo / "paper.md").read_text() == text.replace("2", "4")
    else:
        with pytest.raises(Conflict, match="exact passage"):
            review.apply_ask(rv, q["id"])
        assert (repo / "paper.md").read_text() == text
    review.archive_asks(rv)
    assert review.agents(rv) == ["Reviewer agent"]


def test_overlapping_quote_requires_disambiguation(repo):
    rv = start(repo, "The index contains 1111 observations.\n")
    with pytest.raises(Conflict, match="2 times"):
        review.anchor_quote(rv, "paper.md", "111")
    assert review.anchor_quote(rv, "paper.md", "111", suffix="observations")["prefix"].endswith("1")


def test_crlf_worktree_and_git_share_coordinates_and_keep_line_endings(repo, monkeypatch):
    old = "# Summary\r\n\r\nThe rate was high.\r\n"
    new = old.replace("high", "low")
    rv = start(repo, old)
    paper = repo / "paper.md"
    review.replace_lines(rv, "paper.md", 3, 3, "The rate was low.")
    assert paper.read_bytes() == new.encode()
    live, = review.live_changes(rv)
    rv = handover(repo, monkeypatch)
    assert review.changes(rv)[0]["r_range"] == live["r_range"]
    assert review.decide_all(rv, "rejected", "SS") == {"done": ["c1"], "skipped": []}
    assert paper.read_bytes() == old.encode()
    review.undo(rv, "c1")
    assert paper.read_bytes() == new.encode()


def test_batched_rejection_projects_moves_and_reports_shifted_edits(repo, monkeypatch):
    parts = ["A robust finding emerged during the census on this first occasion.",
             "Detection estimates are sensitive to the number of sites visited.",
             "The investigators assembled their surveys of total native abundance.",
             "Conservation strategies require a decision about the budget."]
    original = "\n\n".join(parts) + "\n"
    start(repo, original)
    revised = "\n\n".join([parts[2], parts[0], parts[1], parts[3]]) + "\n"
    paper = repo / "paper.md"
    paper.write_text(revised.replace("robust", "reliable").replace("budget", "allocation"))
    rv = handover(repo, monkeypatch)
    edit(repo, "about the allocation", "about an allocation")
    cs = review.changes(rv)
    assert [c["type"] for c in cs] == ["move", "text", "text"]
    written = []
    save = state.atomic_write

    def counted(path, data):
        written.append(path)
        save(path, data)

    monkeypatch.setattr(state, "atomic_write", counted)
    result = review.decide_all(rv, "rejected", "SS", rv.rev())
    assert result["done"] == ["c1", "c2"] and [s["id"] for s in result["skipped"]] == ["c3"]
    assert written.count(paper) == 1
    assert paper.read_text() == original.replace("the budget", "an allocation")
    review.undo(rv, "c1")
    assert paper.read_text() == revised.replace("the budget", "an allocation")
