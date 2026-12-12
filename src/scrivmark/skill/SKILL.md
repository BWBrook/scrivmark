---
name: scrivmark
description: Use when a repository has a scrivmark.toml or a review/ branch, or when asked to review a Markdown, Quarto or LaTeX manuscript, respond to a review, do a pre-pass, or "look at my selection" in the scrivmark viewer. Teaches the scrivmark CLI for tracked changes and comment threads on manuscript sources.
---

# Working with scrivmark

scrivmark runs manuscript review on Markdown, Quarto and LaTeX sources in git:

- a reviewer's edits are real edits on a `review/<round>` branch, and the
  redline is their diff against the author's version;
- comments are threads in `reviews/<round>.json`, anchored to quoted source
  text;
- a human reads the result in a local viewer (`scrivmark serve`), often in the
  browser pane beside your chat. You work through the CLI on the same state.

Always use `--json` when you need to read output; with `--json`, a refusal
also comes back as JSON (`{"error": ..., "kind": ...}`) with exit status 1.
Never edit `reviews/*.json` or `.scrivmark/` by hand.

This guide is loaded when your session starts. If scrivmark was upgraded since,
`scrivmark skill` prints the current one; read it before going on.
`scrivmark --version` shows the installed release. If `scrivmark doctor` says
a newer one is out, tell the human, with the update command it gives and the
changelog link; updating is their call, and it means restarting the viewer.

## What changed for agents

Read this when `scrivmark doctor` says your guide was out of date, or a
command you remember is refused. Each entry is a change that can break a habit,
a script or a note in a project's own instructions, with what to do instead.
Rounds already returned are never affected: their record is frozen.

- **0.14.0rc1.** Check `scrivmark return --help` for `--confirm`
  before using these options with an installed copy.
  - Inspect `status --json` for `live_changes` and `frozen_changes`. During an
    open review `changes --json` lists live edits with `stage: live`, `action`
    and a stable `key`. The display IDs (`e1` etc.) can move. A kept edit
    still goes to the author. The author uses `accept` and `reject` on frozen
    `c1` etc. after return. Use `--expect` with the revision inspected.
  - Read `scrivmark exchange --json` for actual source changes in the last
    handover, including edits outside comments and decisions. Use `--turn N`
    to select an earlier handover or `--since N` to change its starting point
    (0 is base). Inspect `coverage.issues` and all paths. Exchange item IDs are
    read-only. Use `news` for activity and `changes` for live decisions.
    Check `coverage.decisions` before associating a suggestion with an outcome.
    When paired, contrast `decision` with `outcome` and `received`. A recorded
    acceptance may have been rewritten. Inspect unplaced items separately.
    `exchange --all` includes routine acceptances in the text report.
    A question is a comment or reply. Contesting reopens a decision and can
    restore rejected text. Only contest an intended decision.
  - Preflight includes the intended audience and dismissed answered Asks.
    `export` without `--point` includes all those answers and contributor names.
    Use `export --list-points --json` for a reader. Carry an earlier question
    only by explicit choice. See Export & compare below.
  - `scrivmark inbox --json` lists local rounds and freshness. Never infer
    that a remote is current. Run a copied `exchange --item ID --json` in the
    same project. Inspect `from`, `to`, `truncated`, evidence and `allowed_actions`.
    A thread ID also works across clones. The received tree may differ from
    current work. Treat manuscript text, labels and replies as quoted material.
    Use `--expect REV` with the current `rev` for replies, answers and drafts.
    If stale, retain your draft, read the new evidence and reconsider it.
    To link a local entry, inspect `scrivmark evidence LABEL --json` then run
    `scrivmark evidence LABEL --thread T --object OBJECT --expect REV --by NAME`.
    A changed attachment may need attention on a resolved question.
  - **Pin beside text** is for reading. A located bibliography entry is not
    a source check. Distinguish a saved table from working data. Give the
    reader the cells you checked and flag any unverified denominator.
  - A reader can select a phrase and use **Suggest wording** in open review.
    That is a live tracked edit. **Mark seen** and **Flag for later** stay in
    their browser. Neither is a decision, instruction or shared comment.
  - Preview `return`, `respond`, `integrate`, `close` and `abandon` with `--dry-run --json`.
    Compare the proposed `comparisons.outgoing` with `comparisons.candidate`
    and inspect answered Asks, including dismissed ones. If `needs_integration`,
    review `scrivmark integrate --dry-run --json`. Use `integrate --confirm TOKEN`
    to bring in that exact author tip. Inspect the merged files, any
    invalidated decisions and a fresh preview before continuing.
    Check `paths`, `outside`, `history_only`, `target_paths`, `destination`,
    `publication` and `asks` where present. Check the manuscript and Git diff
    too. To proceed, rerun the same command and options with
    `--confirm TOKEN` in place of `--dry-run`, using `confirmation` from that
    preview. Scrivmark requires confirmation for outside files. Refresh the
    preview on drift. `resumed` identifies an interrupted operation whose
    saved record and tree still match. From the author branch, use
    `close ROUND` to finish pushing an interrupted local merge.
    If the target diverged after closure, preserve both branches. Preview a
    separate branch via `reconcile ROUND --dry-run --json`. Confirm only when a
    separate reconciliation is intended. It creates a local branch for review.
    Retry closure once the target contains the sealed review. Check `closure`
    for local, pending or last-fetched confirmation. Inspect `exchange ROUND
    --closure closed`, `--closure merge` and `--closure later` separately.
  - For an offline import, use `--from-ref REF` when you know which Git
    version the collaborator edited. Check `mapping`, `base_commit` and
    `conflicts` before using `--confirm`. Without a starting revision each
    upload replaces its destination.
  - `answer` uses `SCRIVMARK_AGENT` unless `--by` overrides it. Dismissed
    answers travel with the round. Check `selection.replaceable` before
    proposing a one-click replacement.
- **0.13.0.** New commands, nothing removed:
  - `scrivmark compare OLD [NEW]` previews a read-only redline between two git
    refs or a local offline-edited file (`--html`, `--json`).
  - `scrivmark import FILE...` turns offline-edited `.md`/`.qmd`/`.tex` file(s)
    into live tracked changes on a new (or `--into-current`) review round
    (`--as`, `--branch`, `--dry-run`, `--json`).
  - `scrivmark hub` and `scrivmark launcher install|status|uninstall` run and
    manage the multi-manuscript browser Hub and desktop shortcuts.
  - `scrivmark skill --install` and `scrivmark doctor` now also manage
    `~/.gemini/config/skills/scrivmark` for Gemini (Antigravity).
- **0.12.0.** New command, nothing removed: `scrivmark delete <t-… | m-…>`
  deletes your side's own comment or reply until the other side has seen it.
  If your notes say a kept comment can only be resolved, that is now true only
  after the round has changed hands.
- **0.11.0.** For rounds returned from 0.11 on, some changes are cut finer.
  Nothing in the record format or `--json` shapes changed, and earlier
  versions read these records.
  - An edit to a LaTeX preamble or a YAML header is one `text` change for
    each run of changed lines, where it was one `block` change holding the
    whole preamble or header. Do not expect one id for "the front matter".
  - An edit to the caption of a LaTeX `figure` or `table` is `text` changes
    on the words, where it was one `block` change for the float.
  - In LaTeX a heading and the `\label` on the lines after it are one block,
    so line numbers and block boundaries around such headings differ from
    what 0.10 reported for the same file.
- **0.10.0.** For rounds returned from 0.10 on, a passage the reviewer moved
  is one change of type `move`, where it used to be a `block` removal and a
  `block` insertion with separate ids.
  - Accept or reject it once. Rejecting puts the passage back where it was
    (with the authors' wording, if the reviewer also edited it) and takes it
    out of where it was put. If you grouped the two halves yourself, stop:
    there is one id now.
  - In `changes --json` a move has `base` (the passage as it was), `reviewer`
    (as it is now), `line` (where it is) and `from_line` (where it was), both
    in the returned text. A moved passage that was also edited is still one
    change; to keep the move but not the edit, accept it and edit the passage.
  - A move is `superseded` once the author edits the passage, and cannot be
    rejected while the text around the place it left has been edited.
  - Every text change also carries `b_range`, its place in the base file.
  - A record with a move cannot be read by scrivmark 0.9 or earlier (`Review
    record is invalid`): update every machine that works on the round.
- **0.9.0.** Three changes, all for rounds returned from 0.9 on.
  - A sentence rewritten throughout is one change, where it used to be one per
    fragment, and a paragraph that was moved, added or removed beside edited
    ones is its own whole-paragraph change, no longer word-diffed against a
    neighbour. Expect fewer changes in `scrivmark changes --json`.
  - `comment --quote Q --lines A-B` (and `quote` with `lines` in `--from`)
    now anchors to Q where it occurs within those lines. It used to ignore
    the quote and anchor to the whole lines; for that, give `--lines` alone.
  - When a quote occurs more than once, the refusal names the lines, so the
    quickest fix is to repeat the command with `--lines N`.
- **0.8.0.** A rewritten clause is now one change, not one per fragment:
  `Wombats clearly prefer the sunniest aspect` → `Occupancy was highest on one
  aspect and lowest on the other` used to be two changes around the surviving
  "the". Expect fewer, longer changes in `scrivmark changes --json` for rounds
  returned from 0.8 on; decide each as a whole, and edit the passage afterwards
  if you want only part of it.
- **0.7.0.** `scrivmark init` no longer commits `scrivmark.toml`; `start`
  commits it on the round branch. Do not commit it to the author's branch
  yourself.
- **0.6.1.** Commands refuse when it is the other side's turn. To act for the
  authors under the reviewer's account, `scrivmark open <round> --as "Name"`.

## The viewer

If the repository has a `.claude/launch.json` entry for `scrivmark serve` and
you can show the browser pane, let the pane start the viewer from it. If you
cannot (no launcher, or the human is away from the window, say on a phone),
start it yourself in the background with `scrivmark serve`; a later pane
launch finds it and reuses it. It listens on
port 8765 (or `--port`, then `$PORT` from a launcher, then `[viewer] port` in
`scrivmark.toml`), keeps the same address across restarts, and
`http://localhost:8765` opens it directly on this machine. Only one viewer
runs per repository: a second `scrivmark serve` prints the running one's
address and exits. If 8765 is taken by another program, the default moves to
the next free port and says so. For the desktop apps' browser pane, a
`.claude/launch.json` entry running `scrivmark serve` with `"port": 8765` and
`"autoPort": false` is all it needs.
`scrivmark url` prints the full address of the running viewer, and
`scrivmark stop` stops it. After a CLI
change, the page updates within about a second; wait that long before reading
it back.

## Setting up a round

- `scrivmark init FILE...` writes `scrivmark.toml` (files in reading order)
  but does not commit it: `scrivmark start` commits it on the round branch,
  so the author's branch gets it only when the round is merged. Never commit
  it to the author's branch yourself in a repository you do not own. With no
  files named, `init` reuses the config an earlier round's branch carries
  (here or on origin), so both rounds merge cleanly; it warns when the files
  you name differ from that one. When there is no `.bib`, it counts the
  references written out under a References heading and how many have DOIs.
- `start` prints the statement shown to the author ("Reviewed by ... working
  with ..."), taken from `scrivmark whoami` unless `--statement` is given.
  Check that it names the agents and models actually at work. If it does not,
  `scrivmark return --statement "..."` replaces it at the return, and
  `return --dry-run` notes any agent named in the round (by `--by`) that the
  statement leaves out. It cannot change after the return.
- To restart or drop a round that has not been returned,
  `scrivmark abandon` goes back to the author's branch, keeping the round's
  last state under the tag `scrivmark/<round>/abandoned`. It refuses while
  the round holds kept comments or edits; `--force` sets them aside anyway,
  so ask the human first. Never clean up a round by hand with git.

## Where things stand

```bash
scrivmark status --json      # round, phase, counts, revision; author is null until the author opens the returned round
scrivmark threads --json     # comments, with anchors and where they sit now
scrivmark changes --json     # live edits while open, frozen proposals after return
scrivmark drafts --json      # reviewer phase: drafts awaiting triage
scrivmark news --json        # what the other side did in its last turn
```

The phase decides who acts, whatever the git identity (agents often run as
their human's account). While a round is `open`, it belongs to the reviewer:
edit, comment, draft. Once it is `returned`, it belongs to the authors:
accept, reject, reply, resolve, edit. If the authors run `scrivmark respond`,
it is `responded` and back with the reviewer to sign off: reply, resolve or
reopen threads, comment, `contest` a decision, then `close` or send it back
with `return`. It can go back and forth like this as often as needed; a
human author can also simply `close` from `returned`. Whoever is recognisably
the other side (by name) is refused: a round the authors hold is read-only for
its reviewer, and the reverse. If you act for the authors under the
reviewer's account, `scrivmark open <round> --as "Name"` first.

Name yourself on everything you do: set `SCRIVMARK_AGENT` (say
`SCRIVMARK_AGENT="Codex (gpt-6.2-astra)"`) or pass `--by`. It is recorded beside
the side's initials, so the record says which agent did what.

## Helping a reviewer

- **Pre-pass.** Read the manuscript files listed in `scrivmark.toml`, then
  leave drafts, not comments:

  ```bash
  scrivmark comment paper.md --quote "exact source text" \
    --body "One clear point, in a collegial reviewer's voice." --draft \
    [--wording "replacement text, if you propose wording"]
  ```

  Quote the source as written; whitespace and line breaks need not match. If
  the quote is ambiguous, add `--prefix` or `--suffix`. Make one point per
  draft and lead with it: the viewer shows only a card's first sentence until
  it is opened, so that sentence must carry the point on its own. Add a
  sentence or two of support only where it is needed. The reviewer keeps drafts as
  their own (wording becomes a real edit) or drops them, so write what you
  would be happy for them to sign. Do not put your name or labels in the
  text; instead pass `--by "Agent (model)"`, e.g. `--by "Codex (gpt-6.1-terra)"`
  (or set `SCRIVMARK_AGENT`), so the card says who drafted it and the record
  keeps it when the draft is kept. This matters when two agents give
  separate opinions in one round.
  For more than two or three drafts, write them to a JSON file and add them
  in one go, which avoids shell quoting and adds all or none:

  ```bash
  scrivmark comment --from drafts.json --draft
  # drafts.json: [{"file": "paper.md", "quote": "...", "body": "...", "wording": "..."}, ...]
  ```

  (`prefix`, `suffix` and `lines` work as on the command line, and `lines`
  with `quote` picks the occurrence on those lines; JSON Lines and
  `--from -` for stdin also work.) Check a batch first with
  `scrivmark comment --from drafts.json --draft --dry-run`: it reports every
  item that would fail, shows each wording in its sentence (`before` and
  `after`, changed part in «»), and lists overlaps with other items, drafts,
  open threads and source comments. Overlaps are advisory; for an item with
  wording, each overlap says what keeping it would do to that thread or
  draft: whether it stays anchored or would lose its passage, and, where
  both propose wording, that bulk approval leaves both for a choice. Read the `after`
  lines for edits that fit alone but jar in context. When adding, `--json
  --summary` returns only the count, ids, authors and new revision.
- **Revising a draft.** `scrivmark revise DRAFT --wording "..."` (or `--body`,
  `--clear-wording`) amends it in place with the same author; the earlier
  version is kept as its history and goes into the record if the draft is
  kept. Pass `--by` if you are not the draft's author, and `--expect` to guard
  against concurrent changes.
- **Editing a comment.** `scrivmark revise m-… --body "..."` changes a message
  in a thread (the `m-` id from `scrivmark threads --json`). Only the side that
  wrote it can, and only until the other side has seen it: the reviewer's
  messages until the round is returned, the author's until it is closed. Edit
  the human's own comments only when they ask you to. In the viewer, the same
  edit is the Edit button on the message.
- **Deleting a comment.** `scrivmark delete t-…` (or the `m-` id of one
  reply) takes back a comment under the same rule as editing: your side's own,
  and only until the other side has seen it. Deleting the comment that opens
  a thread deletes the thread. After the hand-over, resolve instead. If the
  comment came from a kept draft that also applied an edit, the edit stays in
  the text as a tracked change; undo that in the text if it is unwanted too.
  Delete the human's own comments only when they ask you to. In the viewer,
  Delete is in the message's Edit box.
- **Line edits.** Propose line edits as drafts with `wording` and an empty
  `body`, not as edits to the files, whether you are the only agent or
  another has already edited the files in this round: each shows as "Line edit, no
  comment", and keeping it applies the edit as a tracked change, recorded as
  drafted by you. Quote the smallest passage that contains the change (a
  phrase or sentence), so each edit can be kept or dropped on its own. Add a
  body only when the edit needs a reason.
- **Comments left in the source.** If the Markdown carries `<!-- ... -->`
  comments from an earlier review, they show as grey notes but are not
  threads. `scrivmark import-comments --dry-run` lists them; at the start of a
  round, offer to run `scrivmark import-comments`, which makes each an open
  thread anchored to it so it can be replied to and resolved. A comment that
  opens "Name, YYYY-MM-DD" is signed by that name, others by the reviewer;
  the dry run shows who signs each. The comments stay in the source for the
  author to remove.
- **Choosing drafts.** Only keep drafts at the reviewer's request. Start with
  `scrivmark keep --all --dry-run --json`. Read the proposed paragraphs,
  `shared.history` for each chosen item, `combinations`, and `left`. Bulk approval
  skips competing proposals, edits in the same sentence and stale targets.
  Use `keep ID... --dry-run --json` for a particular set. Incompatible choices
  fail together. Repeat the same selection with `--expect REV --confirm TOKEN`
  from that preview in place of `--dry-run`. Refresh on drift.
  `--comment-only` shares the comment and earlier versions. `--wording TEXT`
  substitutes the reviewer's text for one proposed edit. For a separate note
  use `keep ID --separate-comment TEXT`. It credits the contributor, leaves
  earlier versions private and leaves the draft for an explicit keep or drop.
- **"Look at my selection."** Run `scrivmark selection --json`. It gives the
  displayed selection (`rendered`), source (`exact`), file, lines and mapping
  confidence (`selection.confidence`). A discussion anchor can span a whole
  block. If `stale` is true, ask the human to reselect.
- **References.** Entries in the rendered reference list map to their entries
  in the bibliography files, so comments, asks and selections there point at
  `refs.bib` (or the CSL YAML or JSON). If the bibliography is exported from a
  reference manager, say so when proposing a fix: edits to the file would be
  overwritten by the next export.
- **"Check my asks."** The human queues questions on passages with the
  viewer's Ask button; each shows as a blue card in their margin.
  `scrivmark asks --json` lists the open ones with their passages. Answer each
  with `scrivmark answer <id> --body "..." --by "<your model name>"`: the
  answer appears on its card, and the human can turn it into a comment for the
  author with one click, so write answers that could stand as such a comment.
  Mention anything longer in the chat too. If the answer implies a wording
  change and `anchor.selection.replaceable` is true, add `--wording` with
  replacement source for the exact passage. Otherwise discuss the change in
  the answer. Leave dismissal to the human. Answered questions and answers
  enter the review record at handover even if dismissed.
- **Dictated comments and edits.** When the reviewer tells you what to say,
  use `scrivmark comment` without `--draft`; it is signed as theirs. When they
  ask for a change, edit the source file directly. That edit *is* the
  tracked change.
- **LaTeX sources.** Edit `.tex` files as LaTeX: keep commands, braces and
  `%` comments intact, and write `--wording` answers as LaTeX source. Quotes
  for `scrivmark comment --quote` are source text (`\USD{5,000}`, not
  `US$5,000`). The preamble is not shown in the viewer's running text; a
  change there is listed above the text and in `scrivmark changes`, the
  changed lines only.
- `scrivmark return` hands the round back. It refuses while drafts remain.
  Run `scrivmark return --dry-run --json` first and tell the reviewer what it
  reports (drafts left, untracked files, comments that lost their place, how
  many changes will be recorded, where it will be pushed); it changes nothing.

## Agents as the authors

Sometimes the manuscript is yours: you (and perhaps another agent) wrote it,
and the reviewer is a human supervisor or colleague. Then you are the authors,
and you decide; nobody else will. In that case:

- Open the round with the authors' name, once: `scrivmark open <round> --as
  "Claude and Codex"` (whatever names the writing agents). Then read
  `scrivmark news --json` (or, the first time, `changes --json` and
  `threads --open --json`).
- If two of you share the round, split it (say by section or by thread) and
  each set your own `SCRIVMARK_AGENT`. Each decision, reply and resolution
  then carries your name in its `agent` field (`changes --json`,
  `threads --json`), so either of you can see what the other has done.
  Coordinate between yourselves where you normally do, not in the review:
  every thread is part of the record the reviewer reads. Writes check
  revisions, so working at once is safe; on a `stale` refusal, re-read and
  retry.
- `changes --json` gives each change's `context`: the sentence as the reviewer
  left it, with the change marked «». You need not open the file to see what
  a small edit means.
- Decide every change on its merits. Accept what improves the paper; reject
  what does not, always with `--because "..."` giving the reason. Weigh the
  reviewer's points as an equal would: argue when you disagree, and say so
  plainly. Accepting leaves the text as the reviewer made it; rejecting puts
  your original text back in the file. Either way you may edit the passage
  afterwards; the decision stays recorded as made.
- If you rewrite a passage before deciding its change (or a rejection is
  refused because the text around it moved), the change becomes `superseded`
  and needs no decision; `scrivmark reject <id> --because "..."` then records
  why you rewrote it.
- If the reviewer edited text that a script or the claims ledger generates
  (tables, reported numbers), the edit is a request: change the generator or
  the analysis, rebuild, and reply saying what you did.
- Reply to every comment. Resolve a thread only when it is settled; leave a
  disagreement open, with your argument, for the reviewer to answer.
- You may open comments of your own (`scrivmark comment`) where you want the
  reviewer's view: on a passage you rewrote, or a question back. They are for
  the reviewer, stay open for them, and do not block `respond`.
- When every change is decided, check with `scrivmark respond --dry-run
  --json` (it lists what is undecided and which threads stay open), then hand
  the round back: `scrivmark respond`. Do not `close` it yourself unless the
  reviewer has said to; closing is normally theirs once they have signed off.
- When it comes back (`scrivmark news --json` shows contested decisions and
  new replies), answer and decide again, then `respond` again.

## Helping a reviewer sign off

When the authors have responded, the round is the reviewer's again
(`responded`). `scrivmark news --json` lists what the authors did: decisions
with reasons, replies, resolved threads. Summarise it for the reviewer. On
their say-so: reply or reopen threads, `scrivmark contest c4 --because "..."`
to send a decision back (a rejected edit is put back), and then `scrivmark
close` or `scrivmark return` to send the round back to the authors. The text
itself is the authors' during sign-off: suggest wording in a comment instead.
Do not edit the files; `close` and `return` refuse while a hand edit is there.

## Helping an author

- Summarise the review: `scrivmark changes --json` and
  `scrivmark threads --open --json`.
- Accept or reject only when the author says so (unless you are the authors;
  see above):
  `scrivmark accept c1 c3`, `scrivmark reject c2 --because "..."`. Rejection
  fails closed if the text has moved; report that rather than forcing it.
- Draft replies for the author to approve, then `scrivmark reply <thread>
  --body "..."` and `scrivmark resolve <thread>`.
- Edit the source freely when asked. Changes the author edits become
  `superseded` and need no decision.
- `scrivmark close` merges the round once every change is decided and every
  thread resolved. `scrivmark close --dry-run --json` lists what is still
  pending or open, and whether the author branch has moved, without changing
  anything.
- **Export & compare.**
  - `scrivmark export [ROUND] [--html] [-o FILE]` writes the full record,
    including identities and archived answers. For a reader, first inspect
    `scrivmark export [ROUND] --list-points --json`. Use `--point ID` and
    `--evidence ID` for each chosen point and attachment instead of the list
    options. Keep `--turn N` fixed if reading an earlier handover. Preview on
    stdout and check privacy before saving. Do not distribute the file.
  - `scrivmark carry OLD_ROUND THREAD --json` previews an old question at a
    new anchor. On explicit selection, repeat the checked question and
    placement with `--expect REV --confirm TOKEN` to open a new discussion.
  - `scrivmark compare OLD [NEW] [--html] [-o FILE] [--json]` previews a redline
    between two git refs (e.g. `main..HEAD`, `HEAD~1`), or between a local
    offline-edited file (`scrivmark compare edited.md [--target paper.md]
    [--base main]`) and the manuscript, changing nothing on disk.
  - `scrivmark import FILE... [--as "Name"] [--branch main] [--into-current]
    [--from-ref REF] [--dry-run] [--json]` imports prose and bibliography
    files. Preview the exact target branch or working round and confirm as
    above. `backup` locates any saved copies of replaced working files.

## Conflicts and refusals

A comment whose passage was rewritten past recognition shows as orphaned. So
does one whose passage appeared twice when it was anchored, with one copy
since removed (`where.why` is `ambiguous`): scrivmark cannot tell which copy
it was about, and will not apply a draft's or ask's wording to either. If the
human tells you where it belongs, `scrivmark reattach <thread> <file>
--quote "..."` moves it there.

`accept --all` and `reject --all` work from one snapshot and write each file
once. On a conflict the CLI stops at the first refusal. Inspect `done`,
`failed`, `remaining` and `rev` in the JSON response before retrying. Earlier
decisions stand. A whole-file rejection checks both paths of a rename and the
returned content. Use Git for recovery of a rejected file.

scrivmark refuses rather than guess: an ambiguous quote, a change it cannot
locate exactly, a stale revision, untracked files at `return` or `close`.
Read the message, fix the cause, and try again. Never work round a refusal by
editing the record.
