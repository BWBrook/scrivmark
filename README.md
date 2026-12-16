# scrivmark

> **Release candidate 0.14.0rc1** · Try the built-in
> [reply tutorial](src/scrivmark/tutorial/TUTORIAL.md) in a practice copy.
> Use the same version on both sides of a round that links evidence.
> See the [candidate checks](docs/audits/2026-12-12-reply-round.md)
> and [changelog](CHANGELOG.md).

**Track changes, margin comments, and document comparison for Markdown, Quarto,
and LaTeX manuscripts in git — without converting to Word.**

You suggested “suggests”. The author accepted it, then wrote “demonstrates”
and changed a sample size from 120 to 132. Open **Since you returned it**
and see both changes. Check the count against the table, read the answer
beside the passage and decide whether the question is settled.

Scrivmark renders the paper in a local browser. Read citations, figures,
equations and tables alongside the comments. Suggest wording, choose between
drafts, accept or reject edits, and preview exactly what will change hands.
The manuscript stays in plain text beside its code and data. Git preserves
the shared review history. Readers who do not use Git can open a selected
response offline.

![The scrivmark viewer: a rendered manuscript with tracked changes, comments, and drafts from two AI agents in the margin](docs/img/viewer.png)

---

## Start in 60 seconds

You need `git`, `pandoc` (3.1 or later; 3.7 or later for LaTeX), and
[`uv`](https://docs.astral.sh/uv/) on macOS, Linux, or Windows (via WSL2).

```bash
uv tool install git+https://github.com/BWBrook/scrivmark
scrivmark launcher install
```

That's the last terminal command you need for day-to-day reviewing:

1. **Open Scrivmark** from the Desktop / Start Menu shortcut (Windows WSL),
   `~/Applications/Scrivmark.app` (macOS), or simply bookmark
   **`http://localhost:8765`**.
2. **Set your name once** at the top of the **Manuscripts** home screen (or run
   `scrivmark whoami`).
3. **Click _Practice tutorial_** to try the wombat manuscript, or click
   **_Open folder…_** to pick any git repository (scrivmark detects its
   manuscript files and writes `scrivmark.toml` for you).

> **Using Claude Code, Codex, or Gemini?** Run `scrivmark skill --install` once
> so your agents know the scrivmark CLI (`~/.claude`, `~/.codex`, and
> `~/.gemini/config`). Run `scrivmark doctor` anytime to check your setup and
> check for newer releases.

### Check figure placement before commenting

Scrivmark displays Markdown files in the reading order in `scrivmark.toml`.
For example, with this setup, a final `## References` in `article.md` appears
**before** the figures. A project-specific `<div id="figures"></div>` cannot
place them. The generated bibliography can then add a second References heading.

```toml
[manuscript]
files = ["text/article.md", "text/figures.md"]
bibliography = ["references/refs.yaml"]
```

In a review copy, put each display block, such as
`![Trial counts](counts.svg){#fig-counts}`, near its `@fig-counts` callout.
Keep the image path relative to its new file. List each source once and omit
`text/figures.md` if all its figures moved. Keep the bibliography and any
manual list. Remove the source heading only if redundant.

Hub setup and `scrivmark doctor` look for an empty References heading followed
by a labelled figure in a later file and a citation matching the bibliography.
They skip a full render, so a custom citation style can change the outcome.
Check **§ → Source coverage** in the viewer for the rendered result and source
lines. The advisory changes no files and never blocks a round.

---

## How a review round works (in the browser)

You never need to type git or CLI commands during a review:

1. **Open a manuscript & start a round** — pick a repository from the
   **Manuscripts** hub (`⌂` or <kbd>m</kbd>), click the round pill at top-left
   (<kbd>r</kbd>), and click **Start review round**.
2. **Read, edit, and comment.** Select a phrase and choose **Suggest wording**
   during open review. Check it in context and press Enter to save. Use
   <kbd>Shift</kbd>+<kbd>F10</kbd> to open the selection menu by keyboard.
   For maths, links or formatting open the highlighted source, or use **✎**
   on the paragraph. Select any passage to leave a yellow margin
   **Comment** or a blue **Ask agent** card. Edit comment text or commenter
   attribution freely until handover.
3. **Review your edits.** Click a redline or open **Items** (<kbd>q</kbd>).
   **Keep edit** clears your local highlight and sends the edit to the author
   on return. **Reject** restores the original where safe. **Move to next**
   advances from your current passage and wraps at the end. Use **§**
   (<kbd>o</kbd>) to navigate by section and inspect rendering warnings.
4. **Hand back, respond, and merge.** Click **Return review…** to check the
   paper, destination, file list, answered questions and review statement.
   Choose whether to publish to origin. The authors **Accept** or **Reject**
   each proposal, reply to comments and either **Close & merge…** into the
   author branch or **Send back for sign-off…** for another turn.
5. **Check the reply.** From sign-off, open **Since you returned it**. Look
   for unmentioned changes and differences between accepted and received
   wording. Pin the relevant evidence, follow up or preview the merge.
   After closing, use **Rounds → View record** on the author branch to
   read a saved version or prepare a short response for a reader.
6. **Compare versions or import an offline edit** — click **Compare**
   (<kbd>c</kbd>) to inspect a read-only redline between any two git branches,
   tags, or commits — or drag-and-drop an offline-edited `.md`, `.qmd`, or
   `.tex` file from a collaborator to **Preview redline** and **Import as
   tracked changes** directly into a review round.

![The reviewer’s proposed “suggests” was accepted, but “demonstrates” came back. The next change is 120 to 132.](docs/img/reply.png)

*In the practice paper, the author accepted a grammar fix exactly as written.
It stays in the expandable group while you check the two rewrites.*

---

## Key capabilities

### Familiar Word "Review" workflow — over plain text

- **Manuscripts Hub.** Each project opens at its own local URL, so you can
  work on different papers in different tabs. Within one checkout, tabs and
  the CLI still share one Git branch and acting identity. The inbox shows who
  holds each round, activity in the last exchange and work outstanding. Click
  through to the next item or open the round. The inbox uses local records.
  At sign-off, **Review response** opens the saved changes even when the
  author added no comments. **Mark seen** and **Flag for later** are private
  to this browser and identity. They never change a decision. Return to the
  last passage or comparison after a reload. Use **Clear reading history**
  under **§** to remove those marks and positions without losing unsent work.
  If storage is blocked, save your work before closing or reloading the tab.
  **Fetch from origin** in the round menu (<kbd>r</kbd>) checks for updates.
- **Setup and recovery.** Arrange the source files in reading order and choose
  the bibliography. If `scrivmark.toml` is invalid, inspect the error and repair
  the original in the browser. Scrivmark keeps a backup under `.scrivmark/_/`.
  Shortcuts check the running Hub's address before opening the browser.
- **Markup and reading.** Switch between *All markup*, *Simple markup*,
  *No markup* and *Original*. Original uses the round's base commit. Compare
  and Original are read-only, including **Items**. Finish any source edit
  before switching. Open the linked **Reading view** for a second screen.
- **Pin beside text.** Follow an equation, figure, table or citation in the
  margin. Pin a sentence, then **Find evidence** by label, word or section.
  Select individual integer cells in one column to see the sum. **Back to
  sentence** returns to the selection. In a saved response **Check evidence**
  compares versions by identifier. **Compare figure** checks the image even
  if the caption stayed the same. Locating a citation verifies the local
  bibliography entry only. No external sources are fetched.
- **Attach to discussion.** On a live pin, choose a thread or start a
  question about the selected sentence. Check, replace or remove an unsent
  attachment before handover. A later change to the evidence appears in the
  response even if the question was resolved. Open its evidence label to
  compare the original and current versions. Resolution stays your call.
- **Items panel (<kbd>q</kbd>).** Filter changes, comments, agent drafts and
  questions by type or recent activity. Use <kbd>j</kbd>/<kbd>k</kbd> to move
  between unresolved items, **Show done** to revisit decisions and **Summary**
  to download the HTML record. On narrow screens, open the toolbar menu for
  secondary actions.
- **Compare and import (<kbd>c</kbd>).** Compare Git revisions or preview
  offline edits. Check each filename against its destination. Each target
  must be unique and of a compatible type. If you know which revision the
  collaborator edited, select it to see both sets of changes. Scrivmark merges
  independent edits and stops on conflicts. Without that revision, the upload
  replaces each selected file. Importing into an open round backs up replaced
  files under `.scrivmark/<round>/before-import/`.
- **Since you returned it.** Open the latest response at sign-off, or use
  **Items** to compare any two handovers. Read the changed passages, inspect
  the source or jump into the whole paper and back. This view uses the saved
  versions even if someone has since edited the local files. The CLI equivalent
  is `scrivmark exchange --json`. Open **All changes** for every proposal and
  discussion. A recorded acceptance can coexist with a later rewrite. Compare
  **Original**, **Proposed** and **Received** to see which words survived.
  **Ask about this** checks the current passage and adds a comment. **Contest
  decision** makes the choice pending again and restores a rejected proposal.
- **Record & response.** In **Items**, choose a saved handover. For an
  earlier round, use **Rounds → View record** on the branch containing it.
  Reopen the exact changes, see what merged and distinguish later edits.
  **Full round record** downloads names, history and answered Asks. Keep that
  file for the team.
- **Response for a reader.** Select the discussions, proposals or individual
  changed passages to share. Tick linked evidence separately. A selected
  reference includes its key and title when available. Check the original
  source yourself. Choose **Include
  picture** for a visible PNG copy of a figure. **Preview response** shows the
  file before download. Read the HTML offline or edit the Markdown before
  saving. These are separate files. Review your own wording and images for
  personal details. Nothing is sent. If a question needs another round,
  start it, reopen the closed record and choose **Carry this question forward**.
  Check the passage and the new message before creating the thread.
- **Recover unsent work.** The browser saves unsent comments, replies and
  source edits by project and round when local storage is available. A stale
  source edit can be copied for recovery. Live updates follow edits made by an
  agent or another editor.

| Items panel, filtered by type and grouped by section | Clean reading view (in-tab *No markup* or synced second tab) |
|---|---|
| ![The Items panel beside the review](docs/img/items.png) | ![The reading view: the same manuscript with every edit applied and nothing marked](docs/img/reading-view.png) |

### Human–AI collaboration (in both directions)

scrivmark treats AI agents (Claude Code, Codex, and Gemini) as first-class
collaborators using the same review state via structured `--json` CLI commands.
Set `SCRIVMARK_AGENT` to the system and model name, or supply `--by` on
individual commands, to record attribution.

**When a human is reviewing with an AI assistant:**

- **Pre-pass drafts.** Ask an agent to read the manuscript and leave private
  lavender **Agent drafts** (comment-only, line edit, or comment + proposed
  wording). **Compare alternatives** shows each suggestion in its paragraph,
  then previews the result and the versions entering the record. **Apply
  non-overlapping drafts** leaves competing proposals, changes to the same
  sentence and stale wording for your choice. Keeping just the comment still
  shares its history. **Write a separate comment** credits the contributor and
  leaves the original private until you keep or drop it. For the same preview
  in the terminal, run `scrivmark keep --all --dry-run --json`.
- **One question at a time.** Use **Copy agent command** in a response to
  copy just an invocation for the current project. The agent can inspect
  that item, the original evidence and any later changes. Ask what it checked,
  what remains unverified and what wording it proposes. When an attachment
  changes, check the new version before sending a saved reply.
- **Ask agent & live selections.** Select text and click **Ask agent** to queue
  blue margin questions, then tell your agent *"check my asks"* (or simply
  select text and say *"look at my selection"*). **Answered questions and
  answers enter the review record, including dismissed cards.** Unanswered
  questions stay local. You can make an answer a comment. **Apply wording**
  requires an exact source span with balanced markup. A broader selection
  remains available for discussion.

**When AI agents are the authors and a human is reviewing:**

1. Agents initialize the repo (`scrivmark init`) and keep the text steady while
   you review in the browser (`start` → edit/comment → `return`).
2. Agents open the round as authors (`scrivmark open <round> --as "Claude and
   Codex"`), set `SCRIVMARK_AGENT`, decide each change on its merits (giving
   `--because` reasons for rejections), reply to threads, and run `scrivmark
   respond`.
3. You sign off in the browser: inspect what is new, reply or reopen threads,
   contest any decision you disagree with, and either **Close & merge…** or
   **Send back to authors…** for another turn.

![Signing off on a round two agents responded to: their decisions with reasons, replies, and what is new, in the Items panel](docs/img/signoff.png)

### LaTeX and Quarto manuscripts

- **LaTeX** (requires `pandoc ≥ 3.7`, checked by `scrivmark doctor`):
  `scrivmark init` finds root `.tex` documents, follows `\input`/`\include`,
  and locates `\bibliography{...}`. Each root expands its own `\newcommand` macros while
  hiding boilerplate (preamble edits appear above the text); headings and their
  `\label` form one block; `\ref`/`\eqref`/`\cref`/`\autoref` are numbered;
  `%` comments display as toggleable grey source notes; PDF figures render via
  `pdftocairo` and `tikzpicture` environments compile in a sandbox (`pdflatex`
  + macOS sandbox / Linux `bubblewrap`).
- **Quarto (`.qmd`):** rendered directly via pandoc (prose, citations,
  equations, cross-references, and tracked changes work; executed Quarto code
  outputs are not rendered yet).

---

## See a finished round

[scrivmark-tutorial-example](https://github.com/BWBrook/scrivmark-tutorial-example)
is the wombat tutorial manuscript after a full round (3–4 November 2026):
Barry W. Brook reviewed it with Claude, then Claude played the fictional author
(17 accepted, 2 rejected with reasons, 11 comments answered). Clone it and open
it in the Hub to step through the completed record.

![The returned round in the author's view: tracked changes inline, the reviewer's comments in the margin](docs/img/example-round.png)

---

## CLI & launcher reference

The CLI supports structured `--json` output for agents and scripts.
Private pins, reading marks and position remain in your browser. Run `scrivmark --help` for the complete list.

| Area | Command | What it does |
|---|---|---|
| **Launch** | `scrivmark launcher install` | Installs the lightweight background Hub service (`systemd --user` / `launchd`) and clickable Desktop / Start Menu / macOS App shortcut. Check with `status`; remove with `uninstall`. |
| **Launch** | `scrivmark hub` | Runs the multi-manuscript Hub directly (`--ensure` starts it detached if needed; `--stop` stops it). |
| **Launch** | `scrivmark serve` / `stop` / `url` | Runs or controls a single-repository viewer in the current directory. |
| **Setup** | `scrivmark tutorial` | Creates a standalone copy of the wombat practice manuscript (`TUTORIAL.md` inside). |
| **Setup** | `scrivmark init [FILES...]` | Detects sources, bibliography, and CSL and writes `scrivmark.toml` (committed on the first round branch). |
| **Setup** | `scrivmark whoami` / `doctor` / `skill --install` | Configures your identity, checks dependencies/updates, and installs the agent guide for Claude, Codex, and Gemini. |
| **Round** | `scrivmark start` / `abandon` / `request` | Starts a round branch (`review/<id>`), abandons an unreturned round (tagged for recovery), or requests a review. |
| **Round** | `scrivmark return` / `open <id>` / `respond` / `close` | Hands the review to authors, checks out a round, sends responses for sign-off, or closes and merges into the author branch (`--dry-run` previews safely). |
| **Decisions** | `scrivmark status --json` / `changes --json` | Read live reviewer edits or the frozen author catalogue. Use `accept`, `reject` or `undo` on author decision IDs. |
| **Inbox** | `scrivmark inbox --json` | Local Hub actions and freshness without fetching or changing checkouts. |
| **Evidence** | `scrivmark evidence LABEL --json` | Read a labelled item, search with `--find` or choose a handover with `--turn`. Use the returned `--object` and `--expect` with `--thread` to attach. |
| **Exchange** | `scrivmark exchange --item ID --json` | Bounded passage, discussion, evidence and allowed actions. Use the live `rev` with `--expect` when replying. |
| **Compare** | `scrivmark compare OLD [NEW]` | Previews a redline between two git refs (e.g. `main..HEAD`) or an offline-edited file (`--html -o diff.html`). |
| **Compare** | `scrivmark import FILE...` | Import into a new round or use `--into-current`. Supply `--as "Name"` for the collaborator and `--from-ref REF` for a three-way merge. |
| **Export** | `scrivmark export [ROUND] [--html] [-o FILE]` | Full record, including names and answered Asks. |
| **Response** | `scrivmark export [ROUND] --list-points --json` | Choose saved IDs. Repeat `--point ID` and `--evidence ID` in place of `--list-points --json`. Use `--turn N` on both commands for an earlier handover. Figures use captions on the CLI. |
| **New thread** | `scrivmark carry OLD_ROUND THREAD --json` | Check placement. Supply `--quote` for a changed passage. Repeat with the returned `--confirm` and `--expect` to start a new thread. |

### Confirm exactly what you previewed

**See what they’ll receive** compares the previous handover with the exact
proposed files. At Close, inspect the author reply and the merge into the
author branch separately. If the author branch has moved, **Bring in author
changes and review** checkpoints the work you selected and integrates that
tip. Review the result before sending or closing. For a conflict at sign-off,
send the round back for the authors to resolve.

Use `--dry-run --json` on `return`, `respond`, `integrate`, `close`, `abandon` or `import`.
Inspect the paths, destination and proposed operation. Rerun with the same
options, replacing `--dry-run` with `--confirm TOKEN` using the preview's
`confirmation` value. The browser does this automatically. A handover that
includes files outside the manuscript requires confirmation. Set aside
unrelated changes before proceeding. Files reverted in earlier commits can
still travel in the branch history.

If publication is interrupted, reopen the round menu and retry that step
before doing more work. If a local merge succeeded and the push failed, use
**Finish closing** on the author branch or `scrivmark close ROUND`. A queued
GitHub merge must reach the target branch before Scrivmark reports success.
If the target diverged after closure, preview a separate reconciliation
with `scrivmark reconcile ROUND --dry-run`. Confirming creates a new local
branch for review. Merge that branch through your normal process and retry
close. If Git reports conflicts, resolve them on a separate branch. Leave
the sealed review intact. `scrivmark exchange ROUND --closure closed` compares
the last return with the closed paper. Use `--closure merge` or `--closure
later` to check subsequent differences.

### Ports, security, and IDE browser panes

- The viewer binds strictly to `127.0.0.1` (default port `8765`, configurable
  via `--port`, `$PORT`, or `[viewer] port` in `scrivmark.toml`), checks the
  `Host` and `Origin` headers, and uses an `HttpOnly` `SameSite=Strict` cookie
  so external websites cannot reach it.
- In Hub mode, file watching pauses automatically whenever no browser tab is
  open, keeping idle usage at 0% CPU and ~35–45 MB RAM.
- For desktop-app browser panes (e.g. Claude Desktop's `.claude/launch.json`),
  run `scrivmark serve` with `"port": 8765` and `"autoPort": false`.

---

## Updating

```bash
uv tool install --reinstall git+https://github.com/BWBrook/scrivmark
scrivmark skill --install
scrivmark launcher install   # refreshes the background Hub service if installed
```

---

## How it works & safety guarantees

The full architecture and design rationale live in
[`docs/DESIGN.md`](docs/DESIGN.md), and independent adversarial audits live in
[`docs/audits/`](docs/audits/). The core invariants:

- Each review round is a git branch (`review/<round>`); returning freezes
  every change into `reviews/<round>.json` with snapshot tags, and closing
  merges with `--no-ff` so the full review stays in git history.
- Comments anchor to exact source text plus surrounding context and track
  across edits; if a passage is rewritten past recognition or becomes
  ambiguous, scrivmark flags it for manual re-attachment rather than guessing.
- Rejecting a change restores original text only when the text and its
  neighbourhood match exactly; otherwise it fails closed without modifying the
  file.
- Browser decisions carry the revision displayed. For CLI decisions, supply
  `--expect` with the `rev` from `scrivmark status --json`. Whole-file rejection
  checks the returned bytes and both names of a rename. Author rejections of
  whole files require Git for recovery.

### Current limits

- `.qmd` files render via pandoc rather than Quarto, so executed Quarto code
  outputs are not shown yet.
- In LaTeX, body text on the same line as `\begin{document}` is not shown, and
  an `\input` sharing a line with text appears after its paragraph.
- One reviewer per round and no live multi-user co-editing (both out of scope).

---

## How this work is done

Barry W. Brook developed Scrivmark with AI collaborators.

- **Codex (GPT-6)** implemented and tested the review integrity updates,
  handover comparisons, evidence and reader responses in the 0.14 candidate.
- **Gemini (Gemini 4 Neon, in Antigravity)** built the December 2026 UX
  overhaul and Word-Review parity features: progressive and bulk
  Accept/Reject/Undo across Reviewing and Author modes, four Markup view modes
  (*All*, *Simple*, *No markup*, *Original*), display filters and section
  outline, zero-terminal browser round-lifecycle manager with preflight modals,
  Compare Documents and offline-edit import, the multi-manuscript Hub and
  `systemd`/`launchd`/desktop launcher, and Gemini skill parity.
- **Claude (Fable 5.2, in Claude Code)** developed and maintained scrivmark
  from version 0.8 on (14 November 2026 onward).
- **Claude (Opus 5.5, in Claude Code)** surveyed existing tools, ran the design
  interview with Barry, wrote the design and core implementation through 0.7,
  and adjudicated reviews (with Claude Sonnet 5.5 subagents assisting).
- **Codex (`gpt-6.1-sol`)** carried out independent adversarial reviews of the
  design, implementation, and fixes.
- **GPT-6 Pro** carried out an external full-repository audit commissioned by
  Barry.

## Citation & Licence

See [`CITATION.cff`](CITATION.cff) for citation metadata. Code is released
under the [MIT Licence](LICENSE); text, figures, and documentation are released
under [CC BY-SA 4.0](LICENSE-CONTENT). The tutorial cites two published
papers whose bibliographic details come from Crossref.
