# Read a paper through a reply

This practice manuscript asks whether wombats prefer sunny burrows. Its
observations are invented. Play the reviewer, then the author, then the
reviewer again. The aim is to catch a number that changes between versions
and to decide whether the conclusion follows from the table.

## Open your practice copy

Open Scrivmark and set your name in **Manuscripts**. Click **Practice
tutorial**. In **Practice a reply round**, choose **New practice copy** if
you have already marked this one up. Your earlier work stays where it is.

Prefer a separate folder? Run `scrivmark tutorial`, then `cd scrivmark-tutorial`
and `scrivmark serve`. Open the address it prints. The rest of the exercise
takes place in the browser. Leave `SCRIVMARK_AS` unset so you can switch
roles. You can do the whole exercise offline.

## 1. Read as a reviewer

Open **Rounds** with `r` and choose **Start review round**. The badge reads
**Reviewing**.

1. In the Introduction select *proves*. Choose **Suggest wording**, type
   `suggests` and press Enter. The redline shows what changed. Press
   Shift+F10 to reach the selection menu by keyboard.
2. In Methods select *120 burrows*. Choose **Pin beside text**. Use **Find
   evidence** to open `tbl-occupancy`. Click each of the four counts in
   **Burrows**. They add to 120. Which two aspects did the writer call
   sunny? Compare their occupancy estimates.
3. Choose **Back to sentence** and leave a **Comment** on *120 burrows*.
   Try “Do the rows add up?” You can also attach the table to your
   discussion from the pin. An **Ask agent** is a different kind of question.
4. Fix the doubled *should should* in Discussion if you like. **Keep edit**
   hides the local redline and still sends that proposal for a decision.
   **Reject** restores the old wording where safe.

### Before you send

In **Practice a reply round**, click **Add a sample answered Ask**. The
answer is prewritten. No agent runs. Find the blue card and **Dismiss** it.

Now open **Return review…**. Who will see the answer? Expand **1 answered
Ask in the record** and check the dismissed label. The author will receive
the question and answer in the review record. Anyone who later receives
the Git history can read them too. An unanswered Ask stays local.

Read **See what they’ll receive**. Check the paper, changes, comments,
statement and destination. Return to the checks and click **Return review**.
This practice copy has no remote. No message goes to anyone.

## 2. Answer as the author

Open **Rounds**. Under **Identity & persona**, enter `Sam Student` and
choose **Switch persona**. If that is your own name, choose another practice
name. Close Rounds. The badge reads **Responding**.

1. Click the proposed word *suggests* and **Accept** it. Decide any other
   pending changes. Reply to the question with “Four groups of 30 make
   120.” Choose **Resolve**.
2. Try two further edits using the pencil beside each paragraph. Replace
   `suggests that` with `tests whether`. In Methods deliberately change
   `120 burrows` to `132 burrows`. Leave the table unchanged. This second
   edit simulates an error introduced while answering the reviewer.
3. Choose **Send back for sign-off…** and open **See what they’ll receive**.
   Can you find both changes? In this exercise send the reply as it stands.
   On a real paper you would correct the number or explain the discrepancy.

For a simple copyedit the author can instead choose **Close & merge…**,
inspect **Preview author reply** and **Preview merge into main**, then close
directly.

## 3. Find the discrepancy

In **Rounds**, choose **Reset** under **Identity & persona** to resume your
original role. Open **Since you returned it**. Move between changes with `j`
and `k`. Compare the original, proposed and received words. The acceptance
stands even though the author used different wording.

Check *132* against the table again. **Flag for later** is private. To
communicate with the author choose **Ask about this** and add a comment
such as “The four rows still total 120. Which count is right?” Leave the
decision alone and choose **Send back to authors…**.

Switch to Sam Student again, restore `120 burrows`, reply to the question
and resolve it. Send back for sign-off. Reset your persona. Check that
**Since you returned it** now shows the correction. Older handovers are
still available from the version selectors.

## 4. Close and share a short response

Choose **Close & merge…**. Check the merge preview, then close. Use **Read
record**, or **Rounds → View record**, to see the saved paper and its history.

- **Full round record** includes names, decisions, discussions and the
  dismissed sample answer.
- **Response for a reader** starts empty. Select one discussion and any
  linked evidence you want the reader to see. Click **Preview response** and
  check the result before downloading the offline HTML or editing the
  Markdown. Both omit the Ask archive. Neither sends mail.

To revisit the question, start a new round and open the earlier record in
**Rounds**. **Carry this question forward** asks you to check its place in the
new paper before creating a separate thread.

## Try an agent

If you work beside a coding assistant, ask it to review the paper and leave
private drafts. Open **Compare alternatives** for overlapping wordings.
Choose the version you want or keep only the comment. Ask the assistant to
“check my asks” to answer any blue cards. Review its attribution and the
sharing preview before sending a round.

## Compare versions or import an offline edit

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

## On a real manuscript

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
