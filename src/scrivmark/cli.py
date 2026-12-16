import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer

from . import config, gitutil, latex, review, rounds
from .errors import ScrivError, StaleRevision
from .state import ensure_ignored, local_dir, read_json, revision

app = typer.Typer(
    help="Manuscript review on Markdown, Quarto and LaTeX sources. Start with `scrivmark tutorial`.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

Json = Annotated[bool, typer.Option("--json", help="Machine-readable output for agents.")]
Confirm = Annotated[Optional[str], typer.Option("--confirm", help="Require this exact --dry-run confirmation.")]
Expect = Annotated[Optional[str], typer.Option("--expect", help="Refuse if the review has changed since this revision.")]


DryRun = Annotated[bool, typer.Option("--dry-run", help="Show what this would do and what blocks it, changing nothing.")]


def _show_version(value: bool) -> None:
    if value:
        from . import __version__
        typer.echo(f"scrivmark {__version__}")
        raise typer.Exit()


@app.callback()
def _options(version: Annotated[bool, typer.Option("--version", callback=_show_version, is_eager=True,
                                                   help="Show the version and exit.")] = False) -> None:
    pass


def _root() -> Path:
    return gitutil.root(Path.cwd())


def _emit(data, as_json: bool, human: str | None = None) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
    elif human is not None:
        typer.echo(human)


def _preview(command: str, pf: dict, as_json: bool) -> None:
    """Print the preflight for `command` and exit 0 if ready, else 1."""
    if pf["transition"] != command:
        hint = {"return": "`scrivmark return --dry-run` previews the next step",
                "close": "`scrivmark close --dry-run` previews the next step",
                "respond": "`scrivmark respond --dry-run` previews the next step",
                "integrate": "`scrivmark integrate --dry-run` previews the author changes",
                None: "nothing is left to do"}[pf["transition"]]
        raise ScrivError(f"Round {pf['round']} is {pf['status']}, so `scrivmark {command}` does not apply; {hint}.")
    lines = [f"Round {pf['round']}: preview of `scrivmark {command}` (nothing is changed)"]
    lines += [f"  {'✓' if c['ok'] else '✗'} {c['text']}" for c in pf["checks"]]
    if command == "return" and "files" in pf:
        lines.append(f"  Edits in {len(pf['files'])} file(s): {', '.join(pf['files']) or 'none'}; "
                     f"{pf['changes']} tracked change(s), {pf['threads']} comment thread(s)")
        lines.append(f"  Statement: {pf['statement']}")
    elif command == "close":
        d = pf["decisions"]
        lines.append(f"  Decided: {d['accepted']} accepted, {d['rejected']} rejected, {d['superseded']} superseded")
    if pf.get("target_branch"):
        lines.append(f"  Destination: {pf['destination']}")
        lines.append(f"  Author branch: {pf['target_branch']} · {pf.get('target_commit') or 'new branch'}")
    lines += [f"  {p}" + (" (outside manuscript)" if p in pf["outside"] else "") for p in pf["paths"]]
    lines += [f"  Incoming from author: {p}" for p in pf.get("target_paths", [])]
    if pf.get("closure"):
        lines.append("  " + pf["closure"]["label"])
    if pf.get("reconciliation"):
        lines += [f"  Sealed round versus current target: {p}" for p in pf["reconciliation"]["paths"]]
    if pf.get("audience"):
        lines.append("  " + pf["audience"])
    lines += [f"  Shared exchange with {a.get('answered_by') or 'unnamed agent'}"
              f"{' (dismissed)' if a.get('done') else ''}: {a['question']} → {a['answer']}"
              for a in pf.get("asks", [])]
    if pf.get("previews"):
        from . import exchange, previews

        rv = review.active(_root(), pf["round"])
        pf["comparisons"] = {}
        for option in pf["previews"]:
            scope = option["scope"]
            try:
                data = previews.preview(rv, pf, scope)
            except StaleRevision:
                raise
            except ScrivError as e:
                pf["notes"].append(f"{option['label']} unavailable. {e}")
                continue
            pf["comparisons"][scope] = data
            if not as_json:
                lines.append(exchange.describe(data))
    lines += [f"  Note: {n}" for n in pf["notes"]]
    lines.append("Ready. This will:" if pf["ready"] else "Not ready. Once cleared, this will:")
    lines += [f"  - {w}" for w in pf["will"]]
    if pf.get("confirmation"):
        lines.append(f"Use --confirm {pf['confirmation']} to require this preview.")
    _emit(pf, as_json, "\n".join(lines))
    raise typer.Exit(0 if pf["ready"] else 1)


_who = review.who


def _chain(rv: review.Review, expect: str | None, i: int) -> str | None:
    """An --expect covers a whole batch: each step after the first expects the
    revision the step before it left."""
    return expect if i == 0 or expect is None else rv.after


By = Annotated[Optional[str], typer.Option("--by", help="The agent acting, as 'Agent (model)', e.g. 'Codex', 'Claude (model)' or 'Gemini (model)'. "
                                            "Default: $SCRIVMARK_AGENT. Recorded beside the side's initials.")]


def _agent(by: str | None) -> str | None:
    return by or os.environ.get("SCRIVMARK_AGENT") or None


def main() -> None:
    try:
        app()
    except ScrivError as e:
        if "--json" in sys.argv:
            typer.echo(json.dumps({"error": str(e), "kind": type(e).__name__}, ensure_ascii=False))
        else:
            typer.secho(str(e), fg="red", err=True)
        sys.exit(1)


# ------------------------------------------------------------------ setup


@app.command()
def init(files: Annotated[Optional[list[str]], typer.Argument(help="Manuscript files in reading order.")] = None,
         yes: Annotated[bool, typer.Option("--yes", help="Accept the detected files without naming them.")] = False,
         as_json: Json = False):
    """Set up a repository for scrivmark: writes scrivmark.toml, which `start`
    commits on the round branch (the author's branch gets it when the round is merged).

    Name the manuscript files in reading order, e.g. `scrivmark init intro.md methods.md`.
    With no files, it shows what it would detect (reusing the config an earlier
    round's branch carries, if any); add --yes to accept that.
    """
    info = rounds.init(_root(), files, write=bool(files) or yes)
    bib = ", ".join(info["bibliography"]) or "none"
    if (inline := info.get("inline_references")) and inline["count"]:
        bib += (f" ({inline['count']} references written out in {', '.join(inline['files'])}, "
                f"{inline['doi']} with a DOI)")
    listing = (f"Manuscript: {', '.join(info['files'])}\nBibliography: {bib}"
               f"\nCitation style: {info['csl'] or 'pandoc default'}")
    if info.get("source"):
        listing = f"From {info['source']}:\n{listing}"
    if info.get("differs_from"):
        listing += (f"\nNote: {info['differs_from']} names other files. If both rounds are merged, their "
                    f"{config.CONFIG} files will conflict; `scrivmark init --yes` reuses that one instead.")
    if not info["written"]:
        _emit(info, as_json, listing + "\n\nNothing written yet. If that is right, run `scrivmark init --yes`; "
              "otherwise name the files in reading order: `scrivmark init intro.md methods.md results.md`.")
        return
    _emit(info, as_json, listing + f"\nWrote {config.CONFIG} (not committed: `scrivmark start` commits it on the round "
          "branch, so the author's branch gets it only when the round is merged). Edit it to change the file order.")


@app.command()
def whoami(name: Annotated[Optional[str], typer.Option()] = None,
           initials: Annotated[Optional[str], typer.Option()] = None,
           statement: Annotated[Optional[str], typer.Option(help="Default workflow statement for your rounds.")] = None,
           as_json: Json = False):
    """Show or set the name and initials scrivmark signs your work with."""
    if name:
        config.set_identity(name, initials or config.initials_of(name), statement)
    me = config.identity()
    _emit(me.__dict__, as_json, f"{me.name} ({me.initials})" + (f"\nStatement: {me.statement}" if me.statement else ""))


@app.command()
def doctor(as_json: Json = False):
    """Check tools, configuration and identity. Exits 1 if anything needed is
    missing (✗). Notes (·) include optional tools and manuscript setup advice."""
    checks = []

    def check(name, ok, detail="", note=False):
        checks.append({"check": name, "ok": bool(ok), "detail": detail, "note": note and not ok})

    from . import release, render

    current_release, detail = release.status()
    check("scrivmark", current_release, detail, note=True)
    check("git", shutil.which("git"))
    pandoc = shutil.which("pandoc")
    ver = subprocess.run(["pandoc", "--version"], capture_output=True, text=True).stdout.split("\n")[0] if pandoc else ""
    check("pandoc ≥ 3.1", pandoc and _ver(ver.split()[-1]) >= (3, 1), ver)
    check("gh (optional, for pull requests)", shutil.which("gh"), "" if shutil.which("gh") else "not installed", note=True)
    try:
        me = config.identity()
        check("identity", True, f"{me.name} ({me.initials})")
    except ScrivError as e:
        check("identity", False, str(e))
    from importlib.resources import files

    current = (files("scrivmark") / "skill" / "SKILL.md").read_text()
    for label, home in _agent_homes():
        guide = home / "skills" / "scrivmark" / "SKILL.md"
        if not home.exists():
            continue
        if not guide.exists():
            check(f"agent guide in {label}", False, "not installed; run `scrivmark skill --install`")
        elif guide.read_text() != current:
            check(f"agent guide in {label}", False, "out of date; run `scrivmark skill --install`")
        else:
            how = "linked" if guide.parent.is_symlink() else "copied; rerun `scrivmark skill --install` after upgrading"
            check(f"agent guide in {label}", True, how)
    try:
        root = _root()
        ms = config.load(root)
        check("scrivmark.toml", True, ", ".join(ms.files))
        for b in ms.bibliography:
            check(f"bibliography {b}", (root / b).exists())
        if note := render.layout_note(ms):
            check("manuscript layout", False, note, note=True)
        if any(latex.is_tex(f) for f in ms.files):
            problem = latex.reader_problem()
            check("pandoc ≥ 3.7 (LaTeX sources)", not problem, problem or "")
            for tool, why in (("pdftocairo", "shows PDF figures"), ("pdflatex", "draws TikZ pictures")):
                check(f"{tool} (optional, {why})", shutil.which(tool),
                      "" if shutil.which(tool) else "not found; those figures show as placeholders", note=True)
            if shutil.which("pdflatex"):
                from . import figures

                boxed = figures.sandbox(root) is not None
                check("TikZ sandbox", boxed, "" if boxed else
                      "none working, so TikZ pictures show as placeholders; install bubblewrap (bwrap)", note=True)
        if any(f.endswith(".qmd") for f in ms.files):
            check(".qmd rendering", True, "rendered with pandoc in this version; Quarto code outputs are not shown yet")
    except ScrivError as e:
        check("repository", False, f"not set up for scrivmark yet ({e})", note=True)
    mark = lambda c: "✓" if c["ok"] else "·" if c["note"] else "✗"  # noqa: E731
    _emit(checks, as_json, "\n".join(f"{mark(c)} {c['check']}  {c['detail']}" for c in checks))
    if any(not c["ok"] and not c["note"] for c in checks):
        raise typer.Exit(1)


def _ver(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.split(".")[:2])
    except ValueError:
        return (0,)


def _agent_homes() -> list[tuple[str, Path]]:
    return [
        (".claude", Path.home() / ".claude"),
        (".codex", Path.home() / ".codex"),
        (".gemini/config", Path.home() / ".gemini" / "config"),
    ]


@app.command()
def skill(install: Annotated[bool, typer.Option(help="Link the guide into ~/.claude/skills, ~/.codex/skills and ~/.gemini/config/skills.")] = False):
    """Show or install the agent guide that teaches Claude, Codex and Gemini to use scrivmark.

    Installing links to the guide inside this scrivmark installation, so it
    stays current when scrivmark is upgraded. On a Windows drive (a WSL path
    under /mnt/), Windows apps cannot follow the link, so the guide is copied.
    """
    from importlib.resources import as_file, files

    if not install:
        typer.echo((files("scrivmark") / "skill" / "SKILL.md").read_text(), nl=False)
        return
    with as_file(files("scrivmark") / "skill") as src:
        src = Path(src).resolve()
        done = []
        for _, home in _agent_homes():
            if not home.exists():
                continue
            skills = home.resolve() / "skills"
            dest = skills / "scrivmark"
            skills.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink() or dest.is_file():
                dest.unlink()
            elif dest.is_dir():
                shutil.rmtree(dest)
            if str(skills).startswith("/mnt/") and len(str(skills)) > 6 and str(skills)[6] == "/":
                shutil.copytree(src, dest)
                done.append(f"{dest} (copied: Windows apps cannot follow a WSL link; rerun after upgrading)")
            else:
                dest.symlink_to(src, target_is_directory=True)
                done.append(f"{dest} -> {src}")
    typer.echo("Installed:\n  " + "\n  ".join(done) if done else "Found none of ~/.claude, ~/.codex or ~/.gemini/config.")


@app.command()
def tutorial(target: Annotated[Path, typer.Argument(help="Folder to create.")] = Path("scrivmark-tutorial")):
    """Create a one-page practice manuscript in its own git repository."""
    from . import hub

    target = hub.create_tutorial(target)
    typer.echo(f"Practice manuscript ready in {target}\n\nNext:\n  cd {target}\n  scrivmark serve\n\n"
               "The walk-through is in TUTORIAL.md in that folder, and at\n"
               "https://github.com/BWBrook/scrivmark/blob/main/src/scrivmark/tutorial/TUTORIAL.md")


# ------------------------------------------------------------------ lifecycle


@app.command()
def start(author_branch: Annotated[Optional[str], typer.Option(help="Branch to review (default: current).")] = None,
          statement: Annotated[Optional[str], typer.Option(help="How this review was done, shown once to the author.")] = None,
          as_json: Json = False):
    """Start a review round (reviewer)."""
    rv = rounds.start(_root(), author_branch, statement)
    _emit(rv.rec["round"], as_json, f"Started round {rv.id} on branch review/{rv.id}.\n"
          f"Statement shown to the author: {rv.rec['round']['statement']}\n"
          + ("" if statement else "(your default from `scrivmark whoami`; if it names the wrong model or agent, "
             "`scrivmark return --statement '...'` replaces it)\n")
          + "Edit the manuscript and add comments; run `scrivmark serve` to see the rendered review.")


@app.command()
def abandon(force: Annotated[bool, typer.Option(help="Abandon it even with kept comments or edits.")] = False,
            dry_run: DryRun = False, confirm: Confirm = None, as_json: Json = False):
    """Give up a round you have not returned yet, to restart or drop the review
    (reviewer). Its last state stays under a git tag, so it can be recovered."""
    if dry_run:
        _preview("abandon", rounds.preflight(_root(), step="abandon", force=force), as_json)
    info = rounds.abandon(_root(), force, confirmation=confirm)
    msg = (f"Abandoned round {info['round']} and went back to {info['branch']}. Its last state is tagged "
           f"{info['tag']}" + (f" ({info['threads']} comment(s), {len(info['files'])} edited file(s))" if
                               info["threads"] or info["files"] else "")
           + f"; `git checkout -b review/{info['round']} {info['tag']}` brings it back.")
    if info["drafts"]:
        msg += f"\nIts {info['drafts']} draft(s) stay in .scrivmark/{info['round']}/ and come back with it."
    if info["on_origin"]:
        msg += (f"\nThe branch is still on origin; `git push origin --delete review/{info['round']}` removes it "
                "(and closes its pull request, if any).")
    _emit(info, as_json, msg)


@app.command()
def request(reviewer: Annotated[str, typer.Option(help="Reviewer's name.")],
            initials: Annotated[Optional[str], typer.Option()] = None,
            github: Annotated[Optional[str], typer.Option(help="Reviewer's GitHub user, to notify.")] = None,
            as_json: Json = False):
    """Ask someone to review the current version (author)."""
    rv = rounds.request(_root(), reviewer, initials or config.initials_of(reviewer), github)
    _emit(rv.rec["round"], as_json, f"Requested round {rv.id} from {reviewer}. They run `scrivmark open {rv.id}`.")


@app.command("return")
def return_(push: Annotated[bool, typer.Option(help="Push the round to origin if there is one.")] = True,
            statement: Annotated[Optional[str], typer.Option(
                help="Restate how this review was done (replaces the one set at start).")] = None,
            by: By = None, dry_run: DryRun = False, confirm: Confirm = None, as_json: Json = False):
    """Hand the review back to the author (reviewer). After the authors have
    responded, send the round back to them for another turn."""
    if dry_run:
        _preview("return", rounds.preflight(_root(), statement=statement, push=push, step="return", agent=_agent(by)),
                 as_json)
    info = rounds.return_round(_root(), push, statement, _agent(by), confirmation=confirm)
    if info.get("to") == "author":
        _emit(info, as_json, _handover_text(info))
        return
    msg = f"Returned round {info['round']}: {info['changes']} changes, {info['threads']} comments."
    if info["orphans"]:
        msg += f"\nWarning: {len(info['orphans'])} comment(s) lost their passage: {', '.join(info['orphans'])}"
    if info.get("resumed"):
        msg = f"Round {info['round']} was already returned; publishing it."
    msg += "\nPushed to origin." if info["pushed"] else "\nNot pushed (no remote, or --no-push)."
    if info.get("pr"):
        msg += "\nThe pull request is up to date."
    if info.get("pr_error"):
        msg += "\n" + info["pr_error"]
    _emit(info, as_json, msg)


def _handover_text(info: dict) -> str:
    d = info["decided"]
    if info["to"] == "reviewer":
        msg = (f"Round {info['round']} is back with the reviewer to sign off: {d['accepted']} accepted, "
               f"{d['rejected']} rejected, {d['superseded']} superseded; {len(info['open_threads'])} comment thread(s) open"
               + (f" ({', '.join(info['open_threads'])})" if info["open_threads"] else "") + ".")
    else:
        msg = (f"Round {info['round']} is back with the authors: {len(info['pending'])} change(s) to decide again, "
               f"{len(info['open_threads'])} comment thread(s) open.")
    msg += "\nPushed to origin." if info["pushed"] else "\nNot pushed (no remote, or --no-push)."
    return msg + ("\nNoted on the pull request." if info.get("pr") else "")


@app.command()
def reconcile(round_id: Annotated[Optional[str], typer.Argument()] = None,
              push: Annotated[bool, typer.Option(help="Check origin when preparing. Nothing is pushed.")] = True,
              dry_run: DryRun = False, confirm: Confirm = None, as_json: Json = False):
    """Preview or prepare a separate local branch after a sealed round's target has moved."""
    from . import exchange, previews

    rv = review.active(_root(), round_id)
    if dry_run:
        plan = previews.reconcile_preview(rv, rounds.preflight(rv.root, rv.id, step="close", push=push))
        _emit(plan, as_json, exchange.describe(plan) + f"\nCreate {plan['branch']} locally with --confirm {plan['confirmation']}")
    else:
        info = previews.prepare_reconciliation(rv, confirm, push)
        _emit(info, as_json, info["message"])


@app.command()
def recover(expect: Expect = None, as_json: Json = False):
    """Finish an interrupted local save without initiating a new change."""
    result = rounds.recover_round(review.active(_root()), expect)
    _emit(result, as_json, "Recovered the pending save. Review the paper again." if result["recovered"]
          else "There is no unfinished save.")


@app.command()
def integrate(dry_run: DryRun = False, confirm: Confirm = None, as_json: Json = False):
    """Preview new author work, then bring it into the round for review with --confirm TOKEN."""
    if dry_run:
        _preview("integrate", rounds.preflight(_root(), push=False, step="integrate"), as_json)
    info = rounds.integrate_round(_root(), confirmation=confirm)
    msg = f"Integrated {info['target_commit'][:12]} into round {info['round']} locally."
    if info["invalidated"]:
        msg += "\nDecide these changes again: " + ", ".join(info["invalidated"])
    _emit(info, as_json, msg + "\nReview the result and run a fresh preview before handing it over.")


@app.command()
def respond(push: Annotated[bool, typer.Option(help="Push the round to origin if there is one.")] = True,
            by: By = None, dry_run: DryRun = False, confirm: Confirm = None, as_json: Json = False):
    """Hand the round back to the reviewer to sign off (authors). Every change
    must be decided; threads you disagree on can stay open."""
    if dry_run:
        _preview("respond", rounds.preflight(_root(), push=push, step="respond", agent=_agent(by)), as_json)
    info = rounds.respond(_root(), push, _agent(by), confirmation=confirm)
    _emit(info, as_json, _handover_text(info))


@app.command()
def contest(change_id: str, because: Annotated[str, typer.Option("--because", help="Why the authors should reconsider.")],
            by: By = None, expect: Expect = None, as_json: Json = False):
    """Send a decision back to the authors to reconsider (reviewer, signing
    off). A rejected edit is put back; the change is undecided again."""
    rv = review.active(_root())
    c = review.contest(rv, change_id, _who(rv), because, expect, _agent(by))
    _emit(c, as_json, f"{c['id']} is undecided again, with your reason. Send the round back with `scrivmark return`.")


@app.command()
def news(as_json: Json = False):
    """What the other side did in its last turn: replies, new comments,
    decisions and their reasons, resolved threads, contested decisions."""
    rv = review.active(_root())
    n = review.news(rv)
    if n["until"] is None:
        _emit(n, as_json, "Nothing has changed hands yet in this round.")
        return
    lines = [f"Since the round last changed hands ({n['until']}), it is the {n['turn']}'s turn. "
             f"The other side's last turn:"]
    who = lambda x: x["by"] + (f" · {x['agent']}" if x.get("agent") else "")  # noqa: E731
    for d in n["decisions"]:
        lines.append(f"  {d['change']} {d['decision']} by {who(d)}" + (f": {d['because']}" if d.get("because") else ""))
    for k in n["contested"]:
        lines.append(f"  {k['change']} contested by {who(k)}: {k['because']}")
    for m in n["messages"]:
        lines.append(f"  {'new comment' if m['new_thread'] else 'reply'} on {m['thread']} (“{_short(m['quote'], 40)}”) "
                     f"by {who(m)}: {_short(m['body'], 120)}")
    for r in n["resolved"]:
        lines.append(f"  {r['thread']} resolved by {who(r)}")
    if len(lines) == 1:
        lines.append("  nothing")
    _emit(n, as_json, "\n".join(lines))


@app.command("evidence")
def evidence_(
    label: Annotated[Optional[str], typer.Argument(help="Figure, reference, equation or table identifier.")] = None,
    find: Annotated[str, typer.Option(help="Find a source passage or evidence by text.")] = "",
    file: Annotated[Optional[str], typer.Option(help="Choose a manuscript source by file and line.")] = None,
    line: Annotated[Optional[int], typer.Option(help="Source line, starting at 1.")] = None,
    turn: Annotated[Optional[int], typer.Option(help="Read the selected handover (0 for base).")] = None,
    thread: Annotated[Optional[str], typer.Option(help="Attach to an existing discussion. Requires --object and --expect.")] = None,
    object_id: Annotated[Optional[str], typer.Option("--object", help="Evidence identity returned by the earlier inspection.")] = None,
    remove: Annotated[Optional[str], typer.Option(help="Remove your unsent attachment from --thread.")] = None,
    by: By = None, expect: Expect = None, as_json: Json = False,
):
    """Locate evidence in this paper. No external retrievals or source edits."""
    from . import evidence, exchange, links

    root = _root()
    rv = review.active(root) if turn is not None or thread or gitutil.current_branch(root).startswith(review.BRANCH_PREFIX) else None
    if (file is None) != (line is None) or (remove or object_id) and not thread:
        raise ScrivError("Use --file and --line together. Use --thread to attach or remove evidence.")
    if thread and (turn is not None or not expect):
        raise ScrivError("Inspect current evidence first. Use --thread with --expect for this revision.")
    ref = exchange.endpoint(rv.rec, turn)["commit"] if turn is not None else None
    if turn is not None and not ref:
        raise ScrivError("That version is missing from the round history.")
    rev = rv.rev() if rv and ref is None else None
    book = evidence.Library(root, ref)
    addr = {"identifier": label, **({"file": file, "line": line} if file else {})}
    item = book.detail(addr, include_image=False) if label or file else None
    if thread:
        if item is None and not remove or item and (not object_id or item.get("object") != object_id):
            raise StaleRevision("Inspect the selected item again and use --object with its evidence identity.")
        data = links.attach(rv, expect, tid=thread, item=item, remove=remove, agent=_agent(by))
    else:
        data = dict(item or book.choices(find), rev=rev)
    _emit(data, as_json, json.dumps(data, indent=2, ensure_ascii=False))


@app.command("exchange")
def exchange_(
    round_id: Annotated[Optional[str], typer.Argument(help="Round to inspect (default: current round).")] = None,
    turn: Annotated[Optional[int], typer.Option(help="Handover number, starting at 1. Default: latest.")] = None,
    since: Annotated[Optional[int], typer.Option(help="Compare from this handover, or 0 for base.")] = None,
    item: Annotated[Optional[str], typer.Option(help="Focus on one exchange, discussion or proposal ID.")] = None,
    show_all: Annotated[bool, typer.Option("--all", help="Include all proposals and discussions in text output.")] = False,
    closure: Annotated[Optional[str], typer.Option(help="Inspect closed, merge or later for a sealed round.")] = None,
    as_json: Json = False,
):
    """Inspect actual changes between saved handovers, independent of local edits."""
    from . import exchange

    rv = _saved_review(round_id)
    if closure:
        from . import previews
        if turn is not None or (closure != "closed" and since is not None):
            raise ScrivError("Use --since only with --closure closed. Omit --turn when comparing closure.")
        result = previews.closure(rv, since, closure)
    else:
        result = exchange.read(rv, turn, since)
    if item:
        data = exchange.focused(rv, result, item)
        _emit(data, as_json, json.dumps(data, ensure_ascii=False, indent=2))
        return
    _emit(result, as_json, exchange.describe(result, show_all))


@app.command()
def inbox(as_json: Json = False):
    """List the local Hub's work by project and round, without fetching or switching."""
    from . import hub

    result = hub.inbox()
    _emit(result, as_json, "\n".join(
        f"{t['project']} · {t['id']} · {t['action']} · {t['freshness']}" for t in result) or "No active reviews.")


@app.command("open")
def open_(round_id: Annotated[str, typer.Argument(help="Round id, e.g. 2026-11-03-bwb.")],
          as_: Annotated[Optional[str], typer.Option("--as", help="Your name, if not your usual identity.")] = None,
          as_json: Json = False):
    """Check out a round to work on it (either side)."""
    root = _root()
    if as_:
        os.environ["SCRIVMARK_AS"] = as_
        config.acting_as(root, as_)
    info = rounds.open_round(root, round_id, claim=bool(as_))
    rnd = review.active(root).rec["round"]
    side = {"open": "the reviewer reviews", "returned": "the authors respond",
            "responded": "the reviewer signs off", "closed": "closed"}[info["status"]]
    msg = (f"Opened round {info['round']} ({info['status']}: {side})"
           + (f", as the authors ({rnd['author']['name']})" if info["status"] == "returned" and rnd.get("author") else "")
           + ".")
    if info["waiting"]:
        msg += ("\nIt is the other side's turn, so the round is read-only for you here until it comes back."
                + (f" Acting for the authors? `scrivmark open {info['round']} --as \"Name\"`."
                   if info["status"] == "returned" else ""))
    if info["needs_integration"]:
        msg += "\nThe author branch has changed. Run `scrivmark integrate --dry-run` to inspect it before merging."
    _emit(info, as_json, msg + "\nRun `scrivmark serve` to work through it.")


@app.command()
def close(round_id: Annotated[Optional[str], typer.Argument(help="Round to finish closing, if not checked out.")] = None,
          force: Annotated[bool, typer.Option(help="Close even with undecided changes or open comments.")] = False,
          push: Annotated[bool, typer.Option()] = True, dry_run: DryRun = False,
          confirm: Confirm = None, as_json: Json = False):
    """Finish the round and merge it into the author branch (author)."""
    if dry_run:
        _preview("close", rounds.preflight(_root(), round_id, push=push, force=force, step="close"), as_json)
    info = rounds.close_round(_root(), force, push, round_id, confirmation=confirm)
    d = info["decisions"]
    evidence = info["closure"]
    msg = (f"Closed round {info['round']} · {evidence['label']} · {info['merged_into']}. "
           f"{d['accepted']} accepted, {d['rejected']} rejected, {d['superseded']} superseded by your edits.\n"
           f"The review record stays in reviews/{info['round']}.json.")
    if evidence["merge_paths"]:
        msg += "\nThe merge differs from the sealed review in " + ", ".join(evidence["merge_paths"])
    if evidence["later_paths"]:
        msg += "\nLater target edits affect " + ", ".join(evidence["later_paths"])
    _emit(info, as_json, msg)


def _saved_review(round_id):
    from . import export
    root = _root()
    return export.named_round(root, round_id, require_closed=False) if round_id else review.active(root)


@app.command("carry")
def carry_(source: str, thread: str,
           file: Annotated[Optional[str], typer.Option(help="Current manuscript file.")] = None,
           quote: Annotated[Optional[str], typer.Option(help="A unique quote in the current manuscript.")] = None,
           body: Annotated[Optional[str], typer.Option(help="Question for the new discussion.")] = None,
           by: By = None, expect: Expect = None, confirm: Confirm = None, as_json: Json = False):
    """Check placement of an earlier question. Add it to this round only with --confirm and --expect."""
    from . import response
    result = response.carry(review.active(_root()), source, thread, file=file, quote=quote, body=body,
                            expect=expect, confirmation=confirm, agent=_agent(by))
    if confirm is not None:
        human = f"Created {result['id']} from {source} · {thread}."
    elif result.get("issue"):
        human = result["issue"] + " Supply --file and --quote."
    else:
        human = (f"{result['file']}:{result['line']} · {result['before']}[{result['quote']}]{result['after']}\n"
                 f"{result['question']}\nTo add this new thread, repeat with --expect {result['rev']} "
                 f"--confirm {result['confirmation']}")
    _emit(result, as_json, human)


@app.command("export")
def export_(round_id: Annotated[Optional[str], typer.Argument(help="Round to export, if not checked out.")] = None,
            list_points: Annotated[bool, typer.Option("--list-points", help="List selectable shared points.")] = False,
            point: Annotated[Optional[list[str]], typer.Option("--point", help="Include this saved point. Repeat as needed.")] = None,
            evidence: Annotated[Optional[list[str]], typer.Option("--evidence", help="Include this linked item. Figures use captions.")] = None,
            turn: Annotated[Optional[int], typer.Option(help="Use this saved handover instead of the latest or closure.")] = None,
            compact: Annotated[bool, typer.Option("--compact", help="Group simple acceptances in each section.")] = False,
            as_json: Json = False,
            html: Annotated[bool, typer.Option("--html", help="Standalone HTML instead of Markdown.")] = False,
            output: Annotated[Optional[Path], typer.Option("-o", "--output", help="Write to this file, not stdout.")] = None):
    """Export the full round record (includes answered Asks) or explicitly selected shared points."""
    from . import export, response
    rv = _saved_review(round_id)
    if list_points:
        if output or point or evidence or html or compact:
            raise ScrivError("Use --list-points alone or with --turn.")
        data = response.overview(rv, turn)
        _emit(data, as_json, "\n".join([data.get("issue") or data.get("label", ""),
            *(f"{p['id']} · {p['where']} · {p['title']}" +
              "".join(f"\n  {a['id']} · {a['kind']} · {a['label']}" for a in p["evidence"]) for p in data["points"])]))
        return
    if as_json:
        raise ScrivError("Use --json with --list-points.")
    if point:
        result = response.Response(rv, turn).render(point, evidence or [], compact=compact)
        text = result["html" if html else "markdown"]
    elif evidence or compact or turn is not None:
        raise ScrivError("Select shared points with --point ID first.")
    else:
        text = export.html(rv) if html else export.markdown(rv)
    if output:
        output.write_text(text)
        typer.echo(f"Wrote {output}", err=True)
    else:
        typer.echo(text, nl=False)


def _read_offline_path(p: Path) -> str:
    if not p.is_file():
        raise ScrivError(f"File not found: {p}")
    try:
        return p.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ScrivError(f"{p} is not UTF-8 text: {e}") from e


@app.command("compare")
def compare_(
    first: Annotated[str, typer.Argument(help="Git ref (e.g. main, HEAD~1, A..B) or path to an offline-edited file.")],
    second: Annotated[Optional[str], typer.Argument(help="Second git ref (default: working tree when first is a ref).")] = None,
    target: Annotated[Optional[str], typer.Option("--target", help="Manuscript file path when comparing a renamed offline file.")] = None,
    base: Annotated[Optional[str], typer.Option("--base", help="Git ref to compare an offline file against (default: working tree).")] = None,
    html: Annotated[bool, typer.Option("--html", help="Emit standalone redline HTML.")] = False,
    output: Annotated[Optional[Path], typer.Option("-o", "--output", help="Write HTML output to this file.")] = None,
    as_json: Json = False,
):
    """Compare two git versions, or preview an offline-edited file as a redline without changing anything."""
    from . import compare

    root = _root()
    ms = config.load(root)
    maybe_file = Path(first).expanduser()
    if second is None and maybe_file.is_file() and not gitutil.ok(root, "rev-parse", "--verify", "-q", f"{first}^{{commit}}"):
        rel = compare.match_target(ms, maybe_file.name, target)
        res = compare.compare_offline(root, {rel: _read_offline_path(maybe_file)},
                                      base_ref=base or compare.WORKTREE, include_html=html or bool(output))
    else:
        if second is None and ".." in first:
            a, _, b = first.partition("..")
            base_ref, target_ref = a or "HEAD", b or compare.WORKTREE
        else:
            base_ref, target_ref = first, second or compare.WORKTREE
        res = compare.compare_refs(root, base_ref, target_ref, include_html=html or bool(output))
    if html or output:
        doc = compare.html_document(res)
        if output:
            output.write_text(doc, encoding="utf-8")
            typer.echo(f"Wrote {output}", err=True)
        else:
            typer.echo(doc, nl=False)
        return
    out = {k: v for k, v in res.items() if k != "html"}
    lines = [f"Compare {res['base_label']} → {res.get('target_label') or ', '.join(res.get('files', []))}: "
             f"{len(res['changes'])} change(s) across {len(res['files_changed'])} file(s)"]
    for c in res["changes"]:
        if c["type"] == "move":
            lines.append(f"  {c['id']:>5}  {c['file']}:{c['line']}  moved from line {c.get('from_line', '?')}: {_short(c['new'])!r}")
        else:
            lines.append(f"  {c['id']:>5}  {c['file']}:{c['line']}  {_short(c['base'])!r} → {_short(c['new'])!r}")
    _emit(out, as_json, "\n".join(lines))


@app.command("import")
def import_(
    files: Annotated[list[Path], typer.Argument(help="Offline-edited manuscript file(s) to turn into tracked changes.")],
    target: Annotated[Optional[str], typer.Option("--target", help="Manuscript file path (when importing a single renamed file).")] = None,
    as_: Annotated[Optional[str], typer.Option("--as", help="Name of the collaborator who made the offline edits.")] = None,
    initials: Annotated[Optional[str], typer.Option(help="Collaborator initials (default: derived from --as).")] = None,
    branch: Annotated[Optional[str], typer.Option("--branch", help="Author branch to start the new round from.")] = None,
    statement: Annotated[Optional[str], typer.Option(help="Review statement for the new round.")] = None,
    into_current: Annotated[bool, typer.Option("--into-current", help="Import into the currently checked-out open review round.")] = False,
    source_ref: Annotated[Optional[str], typer.Option("--from-ref", help="Version the collaborator edited, for a three-way merge.")] = None,
    dry_run: DryRun = False,
    confirm: Confirm = None,
    as_json: Json = False,
):
    """Turn offline-edited manuscript file(s) into live tracked changes in a scrivmark review round."""
    from . import compare

    root = _root()
    if target and len(files) > 1:
        raise ScrivError("--target applies only when importing a single file.")
    incoming = [{"name": p.name, "target": target, "text": _read_offline_path(p.expanduser())} for p in files]
    if dry_run:
        res, _, _ = compare.import_plan(root, incoming, branch, into_current, source_ref, include_html=False)
        res.pop("html", None)
        lines = [f"Preview import into {res['base_label']} ({len(res['changes'])} changes)"]
        lines += [f"  {m['name']} → {m['target']}" for m in res["mapping"]]
        for key, label in (("offline_changes", "From collaborator"), ("author_changes", "Since the starting version"),
                           ("changes", "To import")):
            for c in res.get(key, []):
                lines.append(f"  {label} · {c['file']}:{c['line']}  {_short(c['base'])!r} → {_short(c['new'])!r}")
        lines.extend(f"Conflict in {rel}\n{text}" for rel, text in res["conflicts"].items())
        if not res["conflicts"]:
            lines.append(f"Use --confirm {res['confirmation']} to require this preview.")
        _emit(res, as_json, "\n".join(lines))
        if res["conflicts"]:
            raise typer.Exit(1)
        return
    res = compare.import_offline(
        root, incoming, author_branch=branch, reviewer_name=as_, reviewer_initials=initials,
        statement=statement, into_current=into_current, source_ref=source_ref, confirmation=confirm,
    )
    where = f"current round {res['round']}" if res["into_current"] else f"new round {res['round']} (branch {res['branch']})"
    _emit(res, as_json,
          f"Imported {', '.join(res['files'])} into {where}: {res['changes']} live tracked change(s).\n"
          "Open the viewer to keep or reject edits." + (f" Previous files saved in {res['backup']}." if res["backup"] else ""))


@app.command()
def status(as_json: Json = False):
    """Summarise the current round."""
    rv = review.active(_root())
    s = review.summary(rv)
    r, c, t = s["round"], s["changes"], s["threads"]
    turn = {"open": "the reviewer reviews", "returned": "the authors respond",
            "responded": "the reviewer signs off", "closed": "closed"}[r["status"]]
    live = s["live_changes"]
    label = (f"Live edits: {live['pending']} pending, {live['kept']} kept, {live['undoable_rejections']} rejected"
             if r["status"] == "open" else
             f"Author decisions: {c['pending']} pending, {c['accepted']} accepted, {c['rejected']} rejected, {c['superseded']} superseded")
    human = (f"Round {r['id']} ({r['status']}: {turn}), reviewer {r['reviewer']['name']}"
             + (f", authors {r['author']['name']}" if r.get("author") else "") + "\n"
             f"{label}\n"
             f"Comments: {t['open']} open, {t['resolved']} resolved, {t['orphaned']} orphaned\n"
             f"Drafts: {s['drafts']}\nRevision: {s['rev']}"
             + (f"\nNot yet committed: {', '.join(s['uncommitted'])} (`scrivmark {_commits(r['status'])}` commits the round)"
                if s["uncommitted"] else ""))
    _emit(s, as_json, human)


def _commits(status: str) -> str:
    return {"open": "return", "returned": "respond` or `scrivmark close", "responded": "return` or `scrivmark close"}.get(status, "close")


@app.command("rounds")
def rounds_(as_json: Json = False):
    """List review rounds in this repository and on origin."""
    rs = rounds.list_rounds(_root())
    _emit(rs, as_json, "\n".join(f"{r['id']}  {r['status']}  ({r['where']})" for r in rs) or "No rounds yet.")


# ------------------------------------------------------------------ changes


@app.command()
def changes(undecided: Annotated[bool, typer.Option(help="Only pending changes.")] = False, as_json: Json = False):
    """List the reviewer's changes and their state."""
    rv = review.active(_root())
    live = rv.status == "open"
    entries = review.live_changes(rv) if live else review.changes(rv)
    cs = [dict(c, stage="live" if live else "frozen",
               action="kept" if live and c["state"] == "accepted" else c["state"]) for c in entries if not undecided or c["state"] == "pending"]
    lines = ["Live reviewer edits (kept edits still go to the author)"] if live else []
    for c in cs:
        if c["type"] == "file":
            lines.append(f"{c['id']:>4}  {c['action']:<10} {c['reviewer']}")
        elif c["type"] == "move":
            where = f" from line {c['from_line']} to line {c['line']}" if "line" in c else ""
            edited = "" if " ".join(c["base"].split()) == " ".join(c["reviewer"].split()) else " and edited"
            lines.append(f"{c['id']:>4}  {c['action']:<10} {c['file']}: moved{where}{edited}: {_short(c['reviewer'])!r}")
        else:
            lines.append(f"{c['id']:>4}  {c['action']:<10} {c['file']}: {_short(c['base'])!r} → {_short(c['reviewer'])!r}")
    _emit(cs, as_json, "\n".join(lines) or "No changes.")


def _short(s: str, n: int = 60) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


All = Annotated[bool, typer.Option("--all", help="Every change still pending.")]


Because = Annotated[Optional[str], typer.Option("--because", help="The reason, kept with the decision.")]


@app.command()
def accept(change_ids: Annotated[Optional[list[str]], typer.Argument()] = None, all_: All = False,
           because: Because = None, by: By = None, expect: Expect = None, as_json: Json = False):
    """Accept changes (author)."""
    _decide(change_ids or [], all_, "accepted", expect, as_json, because, _agent(by))


@app.command()
def undo(change_id: str, expect: Expect = None, as_json: Json = False):
    """Reopen a decision (author). Undoing a rejection puts the reviewer's text back."""
    rv = review.active(_root())
    c = review.undo(rv, change_id, expect)
    _emit(c, as_json, f"{c['id']} is undecided again.")


@app.command()
def reject(change_ids: Annotated[Optional[list[str]], typer.Argument()] = None, all_: All = False,
           because: Because = None, by: By = None, expect: Expect = None, as_json: Json = False):
    """Reject changes, restoring your original text (author). Give the reason
    with --because; it is kept with the decision."""
    _decide(change_ids or [], all_, "rejected", expect, as_json, because, _agent(by))


def _each(ids: list[str], as_json: bool, verb: str, act) -> list:
    """Do `act(i, id)` for each id in turn. If one is refused after others
    succeeded, say which were done, which failed and why, which were not
    attempted and the new revision, and exit 1: the done ones stay done."""
    out = []
    for i, x in enumerate(ids):
        try:
            out.append(act(i, x))
        except ScrivError as e:
            if not i:
                raise
            report = {"done": ids[:i], "failed": {"id": x, "reason": str(e)}, "remaining": ids[i + 1 :],
                      "rev": review.active(_root()).rev()}
            _emit(report, as_json, f"{verb} {i}: {', '.join(ids[:i])}. Stopped at {x}: {e}"
                  + (f"\nNot attempted: {', '.join(report['remaining'])}" if report["remaining"] else ""))
            raise typer.Exit(1) from None
    return out


def _decide(ids: list[str], all_: bool, decision: str, expect: str | None, as_json: bool,
            because: str | None = None, agent: str | None = None) -> None:
    rv = review.active(_root())
    states = {c["id"]: c["state"] for c in review.changes(rv)}
    if all_:
        ids = [cid for cid, st in states.items() if st == "pending"]
    unknown = [cid for cid in ids if cid not in states]
    if unknown:
        raise ScrivError(f"No such change: {', '.join(unknown)}. `scrivmark changes` lists them.")
    if not ids:
        raise ScrivError("Name the changes, e.g. `scrivmark accept c1 c3`, or use --all.")
    done = []
    if all_:
        result = review.decide_all(rv, decision, _who(rv), expect, because, agent, stop_on_conflict=True)
        if result["skipped"]:
            failed = result["skipped"][0]
            out = {"done": result["done"], "failed": failed, "remaining": ids[ids.index(failed["id"]) + 1:],
                   "rev": rv.rev()}
            _emit(out, as_json, f"{decision.capitalize()} {len(out['done'])}. Stopped at {failed['id']}: {failed['reason']}")
            raise typer.Exit(1)
        done = [review._find_change(rv, cid) for cid in result["done"]]
        ids = []
    for i, cid in enumerate(ids):
        try:
            done.append(review.decide(rv, cid, decision, _who(rv), _chain(rv, expect, i), because, agent))
        except ScrivError as e:
            if not done:
                raise
            out = {"done": [c["id"] for c in done], "failed": {"id": cid, "reason": str(e)},
                   "remaining": ids[i + 1 :], "rev": review.active(_root()).rev()}
            _emit(out, as_json, f"{decision.capitalize()} {len(done)}: {', '.join(out['done'])}. Stopped at {cid}: {e}"
                  + (f"\nNot attempted: {', '.join(out['remaining'])}" if out["remaining"] else ""))
            raise typer.Exit(1) from None
    _emit(done, as_json, "\n".join(f"{c['id']} {c['decision'] or 'superseded; reason recorded'}"
                                    + (" (your original text is back in the file)" if c["decision"] == "rejected" else "")
                                    for c in done))


# ------------------------------------------------------------------ comments


@app.command("threads")
def threads_(open_only: Annotated[bool, typer.Option("--open", help="Only open threads.")] = False,
             as_json: Json = False):
    """List comment threads."""
    rv = review.active(_root())
    ts = [t for t in review.threads(rv) if not open_only or t["status"] == "open"]
    lines = []
    for t in ts:
        where = "ORPHANED " if t["where"]["state"] != "ok" else ""
        lines.append(f"{t['id']}  {t['status']}  {where}{t['anchor']['file']}: {_short(t['anchor']['exact'], 50)!r}")
        lines += [f"    {m['by']}: {m['body']}" for m in t["messages"]]
    _emit(ts, as_json, "\n".join(lines) or "No comments.")


def _anchor(rv, file: str, quote: str | None, prefix: str, suffix: str, lines: str | None) -> dict:
    if lines:
        a, _, b = lines.partition("-")
        text = rv.text(file)
        if text is None:
            raise ScrivError(f"{file} does not exist")
        ls = text.splitlines(keepends=True)
        if not (a.isdigit() and (b or a).isdigit() and 1 <= int(a) <= int(b or a) <= len(ls)):
            raise ScrivError(f"--lines takes A or A-B within 1-{len(ls)} for {file}, not {lines!r}.")
        first, last = int(a), int(b or a)
        s = sum(len(x) for x in ls[: first - 1])
        e = sum(len(x) for x in ls[:last]) - (1 if ls[last - 1].endswith("\n") else 0)
        if quote:
            return review.anchor_quote(rv, file, quote, prefix, suffix, within=(s, e))
        return review.anchor_at(rv, file, s, e)
    if not quote:
        raise ScrivError("Give --quote TEXT or --lines A-B to say where the comment goes.")
    return review.anchor_quote(rv, file, quote, prefix, suffix)


@app.command()
def comment(file: Annotated[Optional[str], typer.Argument()] = None,
            body: Annotated[Optional[str], typer.Option(help="The comment.")] = None,
            quote: Annotated[Optional[str], typer.Option(help="Exact source text the comment is about.")] = None,
            prefix: Annotated[str, typer.Option(help="Text just before the quote, to pick one occurrence.")] = "",
            suffix: Annotated[str, typer.Option(help="Text just after the quote.")] = "",
            lines: Annotated[Optional[str], typer.Option(help="Anchor to whole source lines, e.g. 12-14; with --quote, look for the quote only in those lines.")] = None,
            draft: Annotated[bool, typer.Option(help="A draft for the reviewer to keep or drop (agents).")] = False,
            wording: Annotated[Optional[str], typer.Option(help="With --draft: replacement text to apply if kept.")] = None,
            by: Annotated[Optional[str], typer.Option(help="With --draft: the agent and model drafting, as 'Agent (model)'. "
                                                      "Default: $SCRIVMARK_AGENT.")] = None,
            dry_run: Annotated[bool, typer.Option("--dry-run", help="Check where each would land, show wording in context and "
                                                  "overlaps with other items, drafts, threads and source comments; add nothing.")] = False,
            summary: Annotated[bool, typer.Option("--summary", help="With --json and --from: only the count, ids and authors.")] = False,
            from_: Annotated[Optional[str], typer.Option("--from", help="Add many at once from a JSON array or JSON Lines file ('-' for stdin): "
                             "objects with file, quote (or lines), optional prefix and suffix, body, and for drafts draft: true and optional wording. "
                             "All are added, or none.")] = None,
            expect: Expect = None, as_json: Json = False):
    """Add a comment anchored to source text."""
    rv = review.active(_root())
    if from_:
        raw = sys.stdin.read() if from_ == "-" else Path(from_).read_text()
        try:
            data = json.loads(raw) if raw.lstrip().startswith("[") else [json.loads(x) for x in raw.splitlines() if x.strip()]
        except json.JSONDecodeError as e:
            raise ScrivError(f"--from is not valid JSON or JSON Lines: {e}") from e
        items, errors = [], []
        for n, d in enumerate(data, 1):
            is_draft = bool(d.get("draft", draft)) if isinstance(d, dict) else False
            if not isinstance(d, dict) or not d.get("file") or not (d.get("body") or (is_draft and d.get("wording") is not None)):
                errors.append({"item": n, "error": "needs file and body (a draft with wording may leave body empty)"})
                continue
            if d.get("wording") is not None and not is_draft:
                errors.append({"item": n, "file": d["file"], "error": "wording applies to drafts"})
                continue
            try:
                anchor = _anchor(rv, d["file"], d.get("quote"), d.get("prefix", ""), d.get("suffix", ""), d.get("lines"))
            except ScrivError as e:
                errors.append({"item": n, "file": d["file"], "quote": d.get("quote"), "error": str(e)})
                continue
            items.append({"anchor": anchor, "body": d.get("body") or "", "draft": is_draft, "wording": d.get("wording"),
                          **({"by": d.get("by") or by or os.environ.get("SCRIVMARK_AGENT")} if is_draft
                             else {"agent": d.get("by") or _agent(by)})})
        if dry_run:
            checked = review.preflight(rv, items)
            report = {"ok": not errors, "items": len(data), "errors": errors, "checked": checked,
                      "overlapping": sum(1 for c in checked if c["overlaps"])}
            lines = [f"{len(data)} items: {len(errors)} would fail, {report['overlapping']} overlap something (advisory)."]
            lines += [f"✗ item {x['item']}: {x['error']}" for x in errors]
            for c in checked:
                lines.append(f"{c['item']}. {c['file']}:{c['line']}" + (f"  overlaps {', '.join(c['overlaps'])}" if c["overlaps"] else ""))
                lines.append(f"   {c['before']}")
                if "after" in c:
                    lines.append(f"   → {c['after']}")
            _emit(report, as_json, "\n".join(lines))
            if errors:
                raise typer.Exit(1)
            return
        if errors:
            first = errors[0]
            raise ScrivError(f"Item {first['item']}" + (f" ({first['file']})" if first.get("file") else "")
                             + f": {first['error'].rstrip('.')}. Nothing was added." + (f" ({len(errors)} items have problems; "
                             "--dry-run lists them all.)" if len(errors) > 1 else ""))
        out = review.add_many(rv, items, _who(rv), expect)
        if summary:
            out = {"count": len(out), "ids": [x["id"] for x in out],
                   "by": sorted({x.get("by") or x.get("messages", [{}])[0].get("by") or "" for x in out} - {""}),
                   "rev": review.active(_root()).rev()}
            _emit(out, as_json, f"Added {out['count']}: " + ", ".join(out["ids"]))
            return
        _emit(out, as_json, f"Added {len(out)}: " + ", ".join(x["id"] for x in out))
        return
    if dry_run:
        raise ScrivError("--dry-run checks a batch: use it with --from.")
    if not file or not (body or (draft and wording is not None)):
        raise ScrivError("Give FILE and --body (a draft with --wording may omit it), or --from a file of comments.")
    body = body or ""
    anchor = _anchor(rv, file, quote, prefix, suffix, lines)
    if draft:
        d = review.add_draft(rv, anchor, body, wording, expect, by or os.environ.get("SCRIVMARK_AGENT"))
        _emit(d, as_json, f"Draft {d['id']} added.")
    else:
        if wording is not None:
            raise ScrivError("--wording applies to drafts; to change the text, edit the file.")
        t = review.comment(rv, anchor, body, _who(rv), expect, _agent(by))
        _emit(t, as_json, f"Comment {t['id']} added.")


@app.command()
def revise(item_id: Annotated[str, typer.Argument(help="A draft id (d-…), or a message id (m-…) to edit a comment.")],
           body: Annotated[Optional[str], typer.Option(help="New comment text.")] = None,
           wording: Annotated[Optional[str], typer.Option(help="New replacement text.")] = None,
           clear_wording: Annotated[bool, typer.Option("--clear-wording", help="Make it a comment with no edit.")] = False,
           by: Annotated[Optional[str], typer.Option(help="Who is revising, if not the draft's author. Default: $SCRIVMARK_AGENT.")] = None,
           expect: Expect = None, as_json: Json = False):
    """Amend a draft's body or wording in place, keeping its author and its
    earlier versions. Given a message id, edit one of your own comments before
    the other side has seen it."""
    if item_id.startswith("m-"):
        if wording is not None or clear_wording or body is None:
            raise ScrivError("A comment has only text to change: give --body.")
        rv = review.active(_root())
        tid = next((t["id"] for t in rv.rec["threads"] for m in t["messages"] if m["id"] == item_id), None)
        if tid is None:
            raise ScrivError(f"No message {item_id} in this round.")
        t = review.edit_message(rv, tid, item_id, body, _who(rv), expect)
        _emit(t, as_json, f"Edited {item_id} in thread {tid}.")
        return
    draft_id = item_id
    if body is None and wording is None and not clear_wording:
        raise ScrivError("Give --body, --wording or --clear-wording.")
    rv = review.active(_root())
    d = review.revise_draft(rv, draft_id, body, wording, clear_wording, by or os.environ.get("SCRIVMARK_AGENT"), expect)
    _emit(d, as_json, f"Revised {d['id']} (version {len(d['history']) + 1}).")


@app.command()
def delete(item_ids: Annotated[list[str], typer.Argument(help="Thread ids (t-…) or message ids (m-…).")],
           expect: Expect = None, as_json: Json = False):
    """Delete your own comments or replies before the other side has seen them
    (until the round next changes hands). A thread id, or the id of the
    comment that opens a thread, deletes the thread. After that, resolve
    instead. An edit applied with a kept draft stays in the text."""
    def one(i: int, item: str) -> dict:
        rv = review.active(_root())
        t = next((t for t in rv.rec["threads"] if t["id"] == item or any(m["id"] == item for m in t["messages"])), None)
        if t is None:
            raise ScrivError(f"No thread or message {item} in this round.")
        mid = t["messages"][0]["id"] if t["id"] == item else item
        return review.delete_message(rv, t["id"], mid, _who(rv), _chain(rv, expect, i))

    done = _each(item_ids, as_json, "Deleted", one)
    _emit(done, as_json, "\n".join(f"Deleted thread {d['thread']}" if d["thread_deleted"]
                                   else f"Deleted {d['message']} from thread {d['thread']}" for d in done))


@app.command("import-comments")
def import_comments(dry_run: Annotated[bool, typer.Option("--dry-run", help="List what would be imported.")] = False,
                    expect: Expect = None, as_json: Json = False):
    """Turn HTML comments left in the Markdown (<!-- ... -->, say from an earlier
    review) into open threads anchored to them, signed by the name a comment
    opens with ("Name, YYYY-MM-DD ...") or else by you. The comments stay in
    the source."""
    rv = review.active(_root())
    found = review.source_comments(rv, _who(rv))
    if dry_run or not found:
        _emit([{"file": i["anchor"]["file"], "line": i["line"], "by": i["by"], "body": i["body"]} for i in found], as_json,
              "\n".join(f"{i['anchor']['file']}:{i['line']}  signed {i['by']}: {i['body'].splitlines()[0][:70]}" for i in found)
              or "No source comments to import.")
        return
    out = review.add_many(rv, found, _who(rv), expect)
    _emit(out, as_json, f"Imported {len(out)} source comments as threads.")


@app.command()
def reattach(thread_id: str, file: str,
             quote: Annotated[Optional[str], typer.Option(help="Exact source text the thread is now about.")] = None,
             prefix: Annotated[str, typer.Option(help="Text just before the quote, to pick one occurrence.")] = "",
             suffix: Annotated[str, typer.Option(help="Text just after the quote.")] = "",
             lines: Annotated[Optional[str], typer.Option(help="Anchor to whole source lines, e.g. 12-14; with --quote, look for the quote only in those lines.")] = None,
             expect: Expect = None, as_json: Json = False):
    """Move a thread that lost its place onto a passage."""
    rv = review.active(_root())
    t = review.reattach(rv, thread_id, _anchor(rv, file, quote, prefix, suffix, lines), expect)
    _emit(t, as_json, f"Re-attached {t['id']}.")


@app.command()
def reply(thread_id: str, body: Annotated[str, typer.Option()], by: By = None, expect: Expect = None,
          as_json: Json = False):
    """Reply to a thread."""
    rv = review.active(_root())
    t = review.reply(rv, thread_id, body, _who(rv), expect, _agent(by))
    _emit(t, as_json, f"Replied on {t['id']}.")


@app.command()
def resolve(thread_ids: list[str], by: By = None, expect: Expect = None, as_json: Json = False):
    """Mark threads resolved."""
    rv = review.active(_root())
    done = _each(thread_ids, as_json, "Resolved", lambda i, tid: review.set_thread(
        rv, tid, "resolved", _chain(rv, expect, i), _who(rv), _agent(by)))
    _emit(done, as_json, "\n".join(f"{t['id']} resolved" for t in done))


@app.command()
def reopen(thread_id: str, by: By = None, as_json: Json = False):
    """Reopen a resolved thread."""
    rv = review.active(_root())
    t = review.set_thread(rv, thread_id, "open", None, _who(rv), _agent(by))
    _emit(t, as_json, f"{t['id']} reopened")


@app.command("drafts")
def drafts_(as_json: Json = False):
    """List draft comments awaiting the reviewer's triage."""
    rv = review.active(_root())
    ds = review.drafts(rv)
    lines = []
    for d in ds:
        lines.append(f"{d['id']}  {d['anchor']['file']}: {_short(d['anchor']['exact'], 50)!r}\n    {d['body']}")
        if d["wording"] is not None:
            lines.append(f"    wording → {d['wording']!r}")
    _emit(ds, as_json, "\n".join(lines) or "No drafts.")


def _draft_preview(plan: dict) -> str:
    c = plan["counts"]
    lines = [f"{c['wordings']} text edits, {c['comments']} comments, {c['conflicts']} competing groups, "
             f"{c['same_sentence']} same-sentence groups, {c['stale']} stale targets."]
    for d in plan["items"]:
        lines.append(f"{d['id']}  {d['file']}:{d.get('line', '?')}  {d['by'] or 'unnamed'}  {d['action']}")
        lines.append(f"  {d.get('before', d['exact'])}")
        if "after" in d:
            lines.append(f"  → {d['after']}")
        if d["body"]:
            lines.append(f"  {d['body']}")
        if d.get("shared"):
            for v in [*d["shared"]["history"], d["shared"]]:
                wording = "" if v.get("wording") is None else f"  → {v['wording']!r}"
                lines.append(f"  Shared ({v.get('by') or 'unnamed'}): {v['body']}{wording}")
    for row in plan["combinations"]:
        lines.append(f"Possible combination ({', '.join(row['ids'])}): {row['after']}")
    for row in plan["paragraphs"]:
        lines.append(f"Result ({', '.join(row['ids'])}): {row['after']}")
    lines += [f"Left {x['id']}: {x['reason']}" for x in plan["left"]]
    lines.append(f"To apply this selection, repeat without --dry-run and add --confirm {plan['confirmation']}")
    return "\n".join(lines)


@app.command()
def keep(draft_ids: Annotated[Optional[list[str]], typer.Argument()] = None,
         all_: Annotated[bool, typer.Option("--all", help="Skip competing, same-sentence and stale proposals.")] = False,
         comment_only: Annotated[bool, typer.Option("--comment-only", help="Keep only comments and shared history.")] = False,
         separate_comment: Annotated[Optional[str], typer.Option(help="Post a separate comment and leave this draft private.")] = None,
         wording: Annotated[Optional[str], typer.Option(help="Supply your own wording for one proposed edit.")] = None,
         dry_run: DryRun = False, confirm: Confirm = None, expect: Expect = None, as_json: Json = False):
    """Preview or keep drafts as a single choice. Use --dry-run before confirming combined edits or sharing old versions."""
    rv = review.active(_root())
    if bool(draft_ids) == all_:
        raise ScrivError("Name the drafts to keep, or pass --all on its own.")
    if sum([comment_only, separate_comment is not None, wording is not None]) > 1:
        raise ScrivError("Choose one of --comment-only, --wording or --separate-comment.")
    if (all_ and comment_only) or (separate_comment is not None or wording is not None) and len(draft_ids or []) != 1:
        raise ScrivError("Name one draft for this action.")
    choices = None
    if draft_ids:
        choices = [{"id": did, "action": "comment" if comment_only else "keep"} for did in draft_ids]
        if separate_comment is not None:
            choices[0].update(action="separate", body=separate_comment)
        if wording is not None:
            choices[0]["wording"] = wording
    try:
        plan = review.draft_plan(rv, choices, expect)
        if dry_run or (plan["confirm_required"] and not confirm):
            _emit(plan, as_json, _draft_preview(plan))
            raise typer.Exit(0 if dry_run else 1)
        out = review.keep_drafts(rv, _who(rv), choices, plan["rev"], confirm or plan["confirmation"])
    except ScrivError as error:
        if not as_json:
            raise
        _emit({"error": str(error), "kind": type(error).__name__, "kept": [], "rev": rv.rev()}, True)
        raise typer.Exit(1)
    _emit(out, as_json, f"Kept {len(out['kept'])} drafts and posted {len(out['comments'])} comments." + "".join(
        f"\nLeft {x['id']}: {x['reason']}" for x in out["left"]))


@app.command()
def drop(draft_ids: list[str], as_json: Json = False):
    """Drop drafts."""
    rv = review.active(_root())
    _each(draft_ids, as_json, "Dropped", lambda i, did: review.triage(rv, did, False, _who(rv)))
    _emit(draft_ids, as_json, "\n".join(f"dropped {d}" for d in draft_ids))


# ------------------------------------------------------------------ viewer bridge


@app.command()
def selection(as_json: Json = False):
    """What the human has selected in the viewer."""
    rv = review.active(_root())
    sel = read_json(local_dir(rv.root, rv.id) / "selection.json", None)
    if sel is None:
        _emit(None, as_json, "Nothing is selected in the viewer.")
        return
    stale = rv.text(sel["file"]) is None or revision(rv.root, [sel["file"]]) != sel["file_rev"]
    sel["stale"] = stale
    _emit(sel, as_json, f"{sel['file']} lines {sel['lines'][0]}-{sel['lines'][1]}" + (" (STALE: file changed)" if stale else "")
          + (f"\nDiscussion only · selected {sel.get('rendered', sel.get('text', ''))!r}"
             if not sel.get("selection", {}).get("replaceable") else "")
          + f"\n{sel['exact']}")


@app.command()
def asks(done: Annotated[Optional[str], typer.Option(help="Dismiss an ask (the human usually does this).")] = None,
         all_: Annotated[bool, typer.Option("--all", help="Include dismissed asks.")] = False,
         as_json: Json = False):
    """Questions the human queued for you from the viewer's Ask button."""
    rv = review.active(_root())
    if done:
        if not any(a["id"] == done for a in review.asks(rv, include_done=True)):
            raise ScrivError(f"No ask {done}. `scrivmark asks --all` lists every ask, including dismissed ones.")
        review.update_ask(rv, done, done=True)
        left = len(review.asks(rv))
        _emit({"dismissed": done, "open": left}, as_json, f"Dismissed {done}; {left} ask{'s' if left != 1 else ''} still open.")
        return
    items = review.asks(rv, include_done=all_)
    lines = []
    for a in items:
        where = "" if a["where"]["state"] == "ok" else " (passage changed)"
        lines.append(f"{a['id']}  {a['anchor']['file']}{where}: {_short(a['anchor']['exact'], 50)!r}\n    Q: {a['question']}")
        if a["answer"]:
            lines.append(f"    A: {_short(a['answer'], 200)}")
    _emit(items, as_json, "\n".join(lines) or "No open asks.")


@app.command()
def answer(ask_id: str, body: Annotated[str, typer.Option(help="Your answer, shown on the ask's card.")],
           wording: Annotated[Optional[str], typer.Option(help="Replacement for the asked-about passage; the card offers to apply it.")] = None,
           by: Annotated[Optional[str], typer.Option(help="Who answered, e.g. your model name; kept in the round record.")] = None,
           expect: Expect = None, as_json: Json = False):
    """Answer an ask; the answer appears on its card in the viewer (agents).
    Answered asks are kept in the round record when the round is returned."""
    rv = review.active(_root())
    a = review.update_ask(rv, ask_id, answer=body, wording=wording, by=_agent(by), expect=expect)
    _emit(a, as_json, f"Answered {a['id']}.")


@app.command()
def url(as_json: Json = False):
    """Print the address of this repository's running viewer."""
    from .server import running_url

    u = running_url(_root())
    if u is None:
        raise ScrivError("No viewer is running for this repository. Start one with `scrivmark serve`.")
    _emit({"url": u}, as_json, u)


@app.command()
def stop():
    """Stop this repository's running viewer."""
    from .server import stop as stop_viewer

    typer.echo(f"Stopped the viewer on port {stop_viewer(_root())}.")


@app.command()
def serve(port: Annotated[int, typer.Option(help="Default: $PORT, else scrivmark.toml's [viewer] port, else 8765 or the next free one.")] = 0,
          open_browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open a browser too.")] = False):
    """Run the local viewer for the current repository and print its address."""
    from .server import run

    run(_root(), port, open_browser)


@app.command("hub")
def hub_(
    port: Annotated[int, typer.Option(help="Port for the multi-manuscript Hub (default: 8765).")] = 0,
    open_browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open in your default browser.")] = False,
    ensure: Annotated[bool, typer.Option("--ensure", help="Start in the background if not running, print URL, and exit.")] = False,
    stop_it: Annotated[bool, typer.Option("--stop", help="Stop the running Hub server.")] = False,
    path: Annotated[Optional[Path], typer.Option("--path", help="Open this repository immediately.")] = None,
    as_json: Json = False,
):
    """Run the lightweight multi-manuscript Hub (switch repos, init, review, and merge in the browser)."""
    from . import hub as hubmod
    from . import server

    if stop_it:
        stopped_port = server.stop_hub()
        _emit({"stopped": True, "port": stopped_port}, as_json, f"Stopped scrivmark hub on port {stopped_port}.")
        return
    if ensure:
        u = server.ensure_hub(port or server.DEFAULT_PORT)
        if path:
            target = hubmod.resolve_repo(str(path))
            hubmod.remember(target)
            u = u.replace("/?t=", server.project_url(target) + "?t=")
        if open_browser:
            import webbrowser
            if not webbrowser.open(u):
                raise ScrivError("Could not open the default browser. Run scrivmark hub --ensure for the address.")
        _emit({"url": u}, as_json, u)
        return
    initial = hubmod.resolve_repo(str(path)) if path else None
    server.run_hub(port, open_browser, initial_root=initial)


launcher_app = typer.Typer(help="Install or check the always-on background Hub service and desktop shortcut.", no_args_is_help=True)
app.add_typer(launcher_app, name="launcher")


@launcher_app.command("install")
def launcher_install(
    port: Annotated[int, typer.Option(help="Port for the local Hub (default: 8765).")] = 8765,
    service: Annotated[bool, typer.Option("--service/--no-service", help="Install lightweight systemd/launchd user service.")] = True,
    desktop: Annotated[bool, typer.Option("--desktop/--no-desktop", help="Install clickable Desktop / Start Menu / macOS App shortcut.")] = True,
    as_json: Json = False,
):
    """Install the background Hub service (systemd/launchd) and clickable Desktop shortcut."""
    from . import launcher

    res = launcher.install(port=port, service=service, desktop=desktop)
    lines = [f"scrivmark launcher ({res['platform']}) → {res['url']}"]
    if svc := res.get("service"):
        st = "enabled and running" if svc.get("enabled") else f"written ({svc.get('note', 'not started')})"
        lines.append(f"  Service ({svc['kind']}): {st} — {svc['path']}")
    if desk := res.get("desktop"):
        if desk.get("shortcuts"):
            lines.append("  Shortcuts: " + ", ".join(desk["shortcuts"]))
        else:
            lines.append(f"  Shortcuts: not created ({desk.get('note') or desk.get('errors') or 'unsupported'})")
    _emit(res, as_json, "\n".join(lines))


@launcher_app.command("status")
def launcher_status(as_json: Json = False):
    """Show whether the background Hub service is installed and running (with memory usage)."""
    from . import launcher

    res = launcher.status()
    rss = f" · {res['rss_mb']} MB RSS" if res.get("rss_mb") is not None else ""
    hub_line = f"running at {res['url']} (pid {res['pid']}{rss})" if res["running"] else "not running"
    lines = [
        f"Platform: {res['platform']}",
        f"Hub: {hub_line}",
        f"Service: {'active' if res['service_active'] else 'installed (inactive)' if res['service_installed'] else 'not installed'}"
        + (f" ({res['service_path']})" if res.get("service_path") else ""),
    ]
    _emit(res, as_json, "\n".join(lines))


@launcher_app.command("uninstall")
def launcher_uninstall(as_json: Json = False):
    """Stop and remove the background Hub service and desktop shortcuts."""
    from . import launcher

    res = launcher.uninstall()
    removed = (res.get("desktop") or {}).get("removed") or []
    lines = [
        f"Service removed: {bool((res.get('service') or {}).get('removed'))}",
        f"Shortcuts removed: {', '.join(removed) if removed else 'none'}",
    ]
    _emit(res, as_json, "\n".join(lines))


if __name__ == "__main__":
    main()
