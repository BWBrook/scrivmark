# Five minutes with scrivmark

This folder holds a one-page practice manuscript, `paper.md`, about wombats
and sunny burrows. It has a few problems for you to fix and comment on. You
will play both parts: first the **reviewer**, then the **author** who
responds. Nothing here touches Word.

You need `git` and `pandoc`. Once the viewer is open, you can run the whole
round from the browser — no terminal commands needed after starting `scrivmark
serve`. If you are working with Claude Code, Codex or Gemini, it can run any of
the CLI equivalents for you too.

## 0. Open Scrivmark (no terminal needed once installed)

If you ran `scrivmark launcher install`, just click the **Scrivmark** desktop
shortcut (or open `http://localhost:8765`), set your name once at the top of
the **Manuscripts** home screen, and click **Practice tutorial**.

Prefer the terminal? Set your identity once and launch the viewer in this folder:

```bash
scrivmark whoami --name "Your Name" --statement "Reviewed by Your Name working with Claude."
scrivmark serve
```

## 1. Review it (about 3 minutes)

Open `http://localhost:8765` in your browser, or in the browser pane beside
your Claude, Codex or Gemini chat. Click the rounded pill at top-left (or press
`r`) and click **Start review round** — or run `scrivmark start` beforehand.

Now, in the viewer:

1. **Edit.** In the Introduction, the note "proves" its result. Hover over
   that paragraph, press ✎, and change `proves that` to `tests whether`.
   Save with Ctrl-Enter or ⌘-Enter. Your change appears as redline.
2. **Comment.** In the Results, select *Occupancy was highest for north-west
   burrows* and press **Comment**: "Give the estimates with their intervals."
   You can edit the comment text or commenter name/attribution until handover.
3. **Use your agent.** In the chat, say:

   > Do a scrivmark pre-pass on this manuscript: leave draft comments, with
   > suggested wording where it helps.

   Agent drafts appear in lavender in the margin (your live comments are warm
   yellow). **Keep & apply** or **Keep** the good ones, **Edit** if needed,
   **Drop** the rest, or approve/drop them in bulk.
4. **Review your edits.** Click a redline or open **Items** with `q`.
   Choose **Keep edit** to clear the redline and still send the edit to the
   author. **Reject** puts the original wording back. Try **Move to next** or
   the bulk controls. Switch **Markup view** between *All markup*, *Simple
   markup*, *No markup* and *Original*. Original is read-only. Press **§**
   (`o`) to inspect source coverage, jump by section or toggle resolved comments
   and source notes.
5. **Ask about a passage.** Select *thermal benefits drive the choice of
   burrow*, press **Ask agent**, and type "Is this overclaimed?". The question
   waits as a blue card in your margin. Queue as many as you like while you
   read, then tell the agent "check my asks": its answers appear on the cards.
   For an exact source selection, **Apply wording** makes a proposed change
   a real edit. **Comment from this** turns an answer into a comment for the
   author. Answered questions and answers travel with the review record,
   even if you dismiss them. Unanswered questions stay local.
   (For a quick question, select text and just say "look at my selection".)
   The reference list works the same way: select part of an entry to comment
   on it.

There's also a doubled word in the Discussion. Fix it or leave it for the
agent.

When you're done, hand the round back: click **Return review…** in the banner
or round menu (`r`). Inspect the paper, destination, files, answered questions
and statement before confirming. In the CLI, preview with `scrivmark return
--dry-run` and use `scrivmark return --confirm TOKEN` with the printed token.

## 2. Respond to it (about 2 minutes)

Now be the author — right in the same browser tab:

1. Click the round pill at top-left (`r`) to open **Review rounds**.
2. Under **Identity & persona**, type `Sam Student` and click **Switch
   persona** (CLI equivalent: `scrivmark open <round id> --as "Sam Student"`).

The viewer switches straight to **Responding** mode. Click a change to
**Accept** or **Reject** it (or press `j` to move to it and Enter to decide, or
use **Accept all** / **Reject all**). Rejecting puts the original text back,
and you can undo a text decision from the toast or **Items** (*Show done*).
Reply to the comments and **Resolve** them. Edit anything you like with ✎ as
well; your own edits never need deciding.

Then finish: click **Close & merge…** in the banner or round menu (`r`) — or
**Send back for sign-off…** to hand the round back to the reviewer first (CLI:
`scrivmark close` / `scrivmark respond`).

The round merges into `main`. Its full record, every change with its
decision and every comment thread, stays in `reviews/`. See it with:

```bash
cat reviews/*.json
git log --oneline --graph
```

## 3. Compare versions or import an offline edit

Have a collaborator who edited `paper.md` outside git (in an IDE, Overleaf, or
by email)? Click **Compare** (`c`) in the viewer:

- **Import offline edit.** Drop a copy of `paper.md`, check the destination
  and choose **Preview redline**. If you know the starting revision, select it
  to separate the collaborator's edits from changes since then. Resolve any
  overlap before importing. Without a starting revision the upload replaces
  the file. Click **Import as tracked changes** after checking the preview.
  To try the CLI preview for a copy made from `main`, run
  `scrivmark import edited.md --as "Jane Doe" --from-ref main --dry-run`.
- **Compare git versions:** pick any two branches, tags, commits or the working
  tree to inspect a read-only redline (CLI: `scrivmark compare main..HEAD`).

## 4. On a real manuscript

In the manuscript's repository:

```bash
scrivmark init paper.md
```

Name the manuscript files in reading order
(`scrivmark init intro.md methods.md results.md discussion.md`), so notes and
old drafts in the repository stay out of the review. `scrivmark init` on its
own shows what it would pick, without writing anything. After that, run
`scrivmark serve` and drive the whole review lifecycle from the browser (or use
the CLI: `start`, `return`, `open`, `respond`, `close`, `request`, `compare`,
`import`).

`scrivmark --help` lists everything, and `scrivmark doctor` checks your setup.
