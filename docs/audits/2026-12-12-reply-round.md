# Following a review through the reply

12 December 2026 · Scrivmark 0.14.0rc1 · Candidate evaluation

The most useful test was a paper in which the author accepted all 150
proposals, then changed a claim and a count. **Since you returned it**
opened on the two rewrites. All 148 exact acceptances remained available
in one group. A second fixture changed a number that no reviewer had
mentioned. It appeared even in the absence of discussion or decisions.

This is evidence from automated exercises on invented papers. It establishes
what the software displayed, wrote and recovered. I would keep explicit
Compare alongside the shortcut until readers have tried both.

## Complete rounds

[Browser exercises](../../tests/test_practice.py) use ordinary Hub and
viewer controls. They finish without shell commands by the participants.

- **Reviewer starts.** From a clean Hub, open the practice paper. In a
  repository with no user Git identity, suggest a word, question a count,
  dismiss an answered Ask and check its recipient in the preview. Return
  the paper. As the author, accept the word, reply and resolve, then
  rewrite the claim and change 120 to 132 without changing the table.
  The reviewer finds both changes and asks about the number. The author
  corrects the count, replies and resolves. The reviewer sees just the
  latest correction, closes and reopens the record on the author branch.
  The exercise checks the four recorded handovers and the merged text.
- **Author starts.** Request a review of a paper with an offline Git
  origin. As reviewer, fix a repeated word and return the round. As author,
  accept and close directly. A separate single-branch clone has the same
  manuscript bytes. This covers the short route without requiring a
  further sign-off.

The browser changes roles within one practice repository. Other tests use
independent clones and local bare remotes. GitHub merge outcomes are
controlled in tests. No manuscript was submitted to a live hosting service.

### Opening existing reviews

I also ran the command line from the archived `src` trees of `v0.12.0`
(`280fac0`) and `v0.13.0` (`d05ba7d`), using the same Python environment.
For each release I created the tutorial, returned a change from “proves”
to “suggests”, accepted it as the author, changed 120 to 132 and responded.
The isolated candidate wheel correctly paired both old replies. On a copy,
it closed each round and located the sealed source. On a second copy closed
by the original version, it exported the record with closure source marked
unverified and showed the 132 in the earlier reply. Manuscript and record
bytes, Git status, HEAD and refs were identical before and after read-only
operations. No user repository was used as a fixture.

On macOS I generated the app in a disposable home, checked its property
list, executable syntax and verified-URL command, started and reused the
Hub with `--ensure`, opened a new practice review in Chromium and confirmed
that the temporary service stopped. This check used the editable install's
Python 3.14.4 environment.

The locked macOS suite completed with 437 passes and no skips, including
Chromium. After a final wording change on the opening screen, all 14 practice
and Hub checks passed again. The separately built wheel passed the full
[installation smoke check](../../tests/smoke_wheel.py). All 55 packaged
source and resource files matched the checkout byte for byte.

## What could go wrong

| Failure to detect | Independent check |
|---|---|
| Miss a source change or assign a decision to the wrong turn | Compare authored texts and Git paths at the recorded commits, including a move, duplicate prose, adjacent edits, binary files, mode changes and tied clocks. Ambiguous recording commits withhold outcomes. [Exchange](../../tests/test_exchange.py) |
| Read the wrong evidence | Change an image in place, move a table, duplicate a label and remove a bibliography. Check each version independently and reject arithmetic with ambiguous units. [Evidence](../../tests/test_evidence.py) and [rendering](../../tests/test_render_fidelity.py) |
| Apply a draft because it arrived first | Reverse competing proposals, keep the disjoint ends of an overlap chain, try the double reversal in one sentence and interrupt the save. Compare source, retained drafts and attribution. [Alternatives](../../tests/test_draft_plan.py) |
| Finish on an obsolete target | Move the target before and after sealing, reject a push, interrupt local recording of a merge, simulate a queued remote merge and retry. Inspect exact parentage, retained work and publication state. [Round safety](../../tests/test_round_safety.py) |
| Lose a draft or alter the wrong source | Exercise a wrapped CRLF selection and undo, storage denial, role change, a moved paragraph, zoom, keyboard controls, dark appearance at 320 pixels and a disconnected save. [Phrase editing](../../tests/test_phrase_browser.py), [responses](../../tests/test_exchange_browser.py) and [reconnection](../../tests/test_practice.py) |
| Lose a question or expose private data | Follow a linked object across clones and reject a stale reply. Inspect both formats for planted markers. Open the exact downloaded HTML offline, including a re-encoded PNG, and check requests. Replace a local closed record and compare with the committed one. [Links](../../tests/test_links.py), [selection](../../tests/test_response.py) and [offline reader](../../tests/test_response_browser.py) |

The tests found mistakes worth retaining as regressions. A refresh after a
lost save could clear a new selection. A working-tree symlink could interfere
with an earlier comparison. An unchanged missing bibliography could escape
the changed-path list. A local change to a round's status could redirect a
named export. Each now has a specific check.

## Measurements

These are diagnostic runs on one Apple M4 with 24 GB of memory, macOS arm64,
Python 3.12.13, Git 2.56.1 and Pandoc 3.14. The reference is the source tree
at `1571700508a6f98abaacd398d6cd28c3b6b06845`. The candidate is the working
tree for this evaluation, based on `8f451b8fda8d788aa3857bcfa5ba355d0877e373`
with the candidate changes applied. It includes the missing-file checks.
The reference has no handover comparison.

[The measurement driver](../../tests/measure_review.py) creates the same
input for both builds. For each operation it uses 20 fresh worker processes
and 20 more reads in one process after an initial warm-up. The reference
and candidate alternate order on cold trials. Cold describes the Python
process. The operating system file cache was left alone. Timings exclude
interpreter startup, imports, fixture preparation and restoration.

- **Reply** loads the active round, compares the selected saved versions and
  checks the two surfaced edits and the number of exact acceptances.
- **Render** recalculates the responding author's viewer state, including
  Pandoc. The final viewer cache is cleared each time.
- **Accept** loads the returned round, computes its revision and records all
  decisions in one transaction on a fresh copy of the input record.

Each time is the median followed by the nearest-rank 95th percentile in
milliseconds. Process counts give median Git and Pandoc invocations per
operation. These measurements include no browser or network time.

| Decisions | Operation | Build | Cold ms | Warm ms | Cold Git / Pandoc | Warm Git / Pandoc |
|---:|---|---|---:|---:|---:|---:|
| 150 | Reply | Candidate | 486.8 / 514.2 | 61.9 / 63.2 | 26 / 4 | 5 / 0 |
| 150 | Render | Reference | 620.8 / 636.0 | 449.4 / 455.3 | 5 / 5 | 3 / 2 |
| 150 | Render | Candidate | 598.1 / 613.6 | 426.8 / 434.1 | 5 / 5 | 3 / 2 |
| 150 | Accept | Reference | 72.9 / 76.6 | 65.8 / 67.7 | 3 / 0 | 2 / 0 |
| 150 | Accept | Candidate | 40.0 / 43.1 | 31.5 / 32.8 | 3 / 0 | 2 / 0 |
| 1,000 | Reply | Candidate | 1192.0 / 1230.1 | 170.6 / 175.4 | 52 / 8 | 5 / 0 |
| 1,000 | Render | Reference | 3507.6 / 3686.5 | 2744.1 / 2856.4 | 13 / 17 | 3 / 6 |
| 1,000 | Render | Candidate | 3492.5 / 3943.8 | 2760.4 / 2956.0 | 13 / 17 | 3 / 6 |
| 1,000 | Accept | Reference | 207.2 / 214.9 | 173.2 / 180.1 | 7 / 0 | 2 / 0 |
| 1,000 | Accept | Candidate | 173.3 / 176.9 | 137.7 / 151.5 | 7 / 0 | 2 / 0 |

The smaller reply met the one-second cold and 200 ms warm targets. In
the larger fixture 998 exact acceptances stayed folded. The median render
time changed by less than 1% in that case. Its 95th percentile increased
by about 7% cold and 3% warm. Neither crossed the 15% investigation threshold.
Both bulk-decision medians improved on both fixtures.

Input SHA-256 covers the relative names and bytes at all three stages in
sorted order per stage, each separated by a zero byte.

| Fixture | SHA-256 |
|---|---|
| 7,800 words, 1 file, 150 decisions | `6b634ee54faf87ea65b7d9cbf938b4aff70cc12b68a4f34ff5d50ca0632a03e0` |
| 50,415 words, 5 files, 100 small generated figures, 1,000 decisions | `77268af06a838e956b82c614f36a89cc80132d04e07c109e92208ebc9677e11e` |

### In the browser

[The paired rehearsal](../../tests/measure_browser.py) used Chromium
156.0.8078.4 at 1320 × 860. Two variants of the wombat paper used different
numbers and verbs. Paper and interface order varied. Explicit Compare had
the correct Git revisions supplied. Each trial started in the loaded review
with browser reading history cleared. The clock stopped when both expected
insertions or both list entries were visible to Playwright. Service caches
can be warm. The result measures interface work, including Playwright's own
action timing. It cannot measure recognition or understanding.

| Route | Trials | Median ms | 95th percentile ms |
|---|---:|---:|---:|
| Open the reply | 20 | 113.3 | 219.1 |
| Open Compare and select both versions | 20 | 434.1 | 467.2 |
| Advance between the two surfaced passages | 60 | 33.3 | 34.8 |
| Advance with all 150 available | 60 | 33.2 | 34.7 |

Navigation used a scripted `j` event. The selected index had to change before
the next two animation frames. This includes the cost of waiting for frames
and excludes physical keyboard latency.

## Repeat the checks

From a clean checkout with Git and Pandoc available, use a disposable
directory for the reference. The wheel exercise launches an isolated binary
with its own temporary home and no Git identity.

```sh
uv sync --locked
uv run --locked playwright install chromium
CI=1 uv run --locked pytest -q -ra
scratch=$(mktemp -d)
mkdir -p "$scratch/ref"
git archive 1571700 src | tar -x -C "$scratch/ref"
uv run --locked python tests/measure_review.py --reference "$scratch/ref" --runs 20
uv run --locked python tests/measure_review.py --reference "$scratch/ref" --runs 20 --large
uv run --locked python tests/measure_browser.py
uv build --wheel --out-dir "$scratch/dist"
uv venv --python .venv/bin/python "$scratch/installed"
uv pip install --python "$scratch/installed/bin/python" "$scratch"/dist/*.whl
uv run --locked python tests/smoke_wheel.py "$scratch/installed/bin/scrivmark"
```

The [Linux matrix](../../.github/workflows/tests.yml) runs with Pandoc
3.1.3 and 3.7.0.2. Review skips explicitly, particularly the LaTeX reader
and optional figure-conversion tools. Run timings separately from the test
suite. The numbers above are observations, never fixed CI thresholds.

## What a human trial still needs to establish

No participants were recruited. A small trial could find usability mistakes.
It could not estimate how frequently those mistakes occur. Use consenting
readers, invented or approved papers and no recording by default. Include
a supervisor–student exchange, an agent-assisted draft and an unaided
author, with at least one reader unfamiliar with Git. Give one participant
Compare on paper A followed by the shortcut on B. Reverse the assignments
and order for the others. Keep the seeded changes out of the task wording.

1. Ask each reader to decide whether to sign. Record the first unexplained
   change they notice, elapsed time and any missed change. Every reader
   should notice both the number and the rewritten claim. The proposed
   time goal is half the median time to first discovery with explicit Compare.
2. Before sending, ask what the other party will see and where it goes.
   Check the dismissed answered Ask, unsent work and actual recipient.
3. Ask them to choose between two alternatives and fix an unrelated
   typo. Check the resulting text and that the deferred proposal survives.
4. Have them leave and return from Manuscripts. Aim for two actions or
   fewer to resume, then ask them to verify the total and return to the
   same discussion.
5. Finish a separate clean copyedit. Check for any extra required action
   or material delay compared with direct close.

Record the first wrong turn. A missed substantive edit, mistaken disclosure
or accidental write takes priority over timing. Keep any participant notes
private. Revisit the design if a simpler shortcut to Compare performs equally
well.
