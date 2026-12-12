"""Repeat the paired browser rehearsal with uv run python tests/measure_browser.py.

The clock stops when the two expected changes are visible in the DOM.
Only a reader can tell whether they make sense. These timings have no CI gate.
"""
from collections import defaultdict
from contextlib import ExitStack
import hashlib
import math
import os
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import sync_playwright

from scrivmark import gitutil, hub, review, rounds
from test_browser import served_page
from test_exchange import survey

PAPERS = {
    "A": (120, 132, "proves", "suggests", "demonstrates"),
    "B": (168, 146, "implies", "suggests", "establishes"),
}


def build(root):
    hub.create_tutorial(root)
    (root / ".scrivmark" / "_" / "practice").unlink()
    paper = root / "paper.md"
    template = paper.read_text()

    def manuscript(stage):
        if root.name == "survey":
            return survey(stage)
        initial, final, *verbs = PAPERS[root.name]
        return (template.replace("120 burrows", f"{final if stage == 2 else initial} burrows")
                .replace("proves that", f"{verbs[stage]} that")
                .replace("The data was", "The data were" if stage else "The data was"))

    if manuscript(0) != template:
        paper.write_text(manuscript(0))
        gitutil.git(root, "commit", "-qam", "Test paper")
    rv = rounds.start(root)
    paper.write_text(manuscript(1))
    rounds.return_round(root, push=False)
    os.environ["SCRIVMARK_AS"] = "S. Author"
    rounds.open_round(root, rv.id)
    review.decide_all(review.active(root), "accepted", "SA", because="I agree.")
    paper.write_text(manuscript(2))
    rounds.respond(root, push=False)
    os.environ["SCRIVMARK_AS"] = "T. Reader"
    print(root.name, hashlib.sha256("".join(manuscript(i) for i in range(3)).encode()).hexdigest())
    return review.active(root).rec["round"]


def trial(page, record, pair, mode):
    page.evaluate("localStorage.clear()")
    page.reload()
    page.locator("#hint .ex-open").wait_for()
    start = time.perf_counter()
    if mode == "compare":
        page.click("#comparebtn")
        page.get_by_text("Compare git versions", exact=True).click()
        page.get_by_label("Base version").select_option(record["returned"])
        page.get_by_label("Target version").select_option(record["handovers"][-1]["commit"])
        page.click("#comparebody .primary")
        results = page.locator("#doc .scrv-ins")
    else:
        page.click("#hint .ex-open")
        results = page.locator("#exchangebox [data-index]")
    for text in pair:
        results.filter(has_text=text).first.wait_for()
    return 1000 * (time.perf_counter() - start)


def moves(page):
    return page.evaluate("""async () => {
      const box = document.querySelector('#exchangebox'), times = [];
      const active = () => box.querySelector('[data-index][aria-current=true]').dataset.index;
      for (let i = 0; i < 60; i++) {
        const old = active(), start = performance.now();
        box.dispatchEvent(new KeyboardEvent('keydown', {key:'j', bubbles:true}));
        if (old === active()) throw new Error('Cursor did not advance');
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        times.push(performance.now() - start);
      }
      return times;
    }""")


def measure(base, browser):
    print("Chromium", browser.version)
    records = {key: build(base / key) for key in [*PAPERS, "survey"]}
    samples = defaultdict(list)
    with ExitStack() as stack:
        pages = {key: stack.enter_context(served_page(base / key, browser, 1320, 860)) for key in PAPERS}
        for n in range(10):
            keys = ("B", "A") if n % 2 else ("A", "B")
            for i, key in enumerate(keys):
                pair = str(PAPERS[key][1]), PAPERS[key][-1]
                modes = ("compare", "direct") if (n // 2 + i) % 2 else ("direct", "compare")
                for mode in modes:
                    samples[mode].append(trial(pages[key], records[key], pair, mode))

    with served_page(base / "survey", browser, 1320, 860) as page:
        page.locator("#hint .ex-open").click()
        box = page.locator("#exchangebox")
        box.get_by_text("Accepted as written (148)", exact=True).wait_for()
        for text in ("132", "demonstrate"):
            box.locator("[data-index]").filter(has_text=text).wait_for()
        samples["two targets"] = moves(page)
        box.get_by_text("All changes", exact=True).click()
        assert box.locator(".ex-list [data-index]").count() == 150
        samples["full list"] = moves(page)

    for label, times in samples.items():
        p95 = sorted(times)[math.ceil(len(times) * .95) - 1]
        print(label, len(times), f"median {statistics.median(times):.1f} ms, p95 {p95:.1f} ms")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as engine, engine.chromium.launch() as browser:
        os.environ.update(HOME=tmp, GIT_CONFIG_GLOBAL=os.devnull, SCRIVMARK_AS="T. Reader",
                          SCRIVMARK_CONFIG_DIR=tmp, GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                          GIT_AUTHOR_EMAIL="test@example.org", GIT_COMMITTER_EMAIL="test@example.org")
        os.environ.pop("SCRIVMARK_AGENT", None)
        measure(Path(tmp), browser)
