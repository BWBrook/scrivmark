"""Manual acceptance measurements. Run with uv run python tests/measure_review.py.

Use --reference PATH to compare with an earlier scrivmark source checkout.
Use --large for the five-part, 100-figure exercise. All writes are to
disposable copies. Timings are diagnostic, never CI pass/fail thresholds.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections import Counter
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]


def _git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def _source(stage, large):
    from test_exchange import survey
    if not large:
        return {"paper.md": survey(stage)}
    result = {}
    for i in range(5):
        paras = [f"# Chapter {i+1}"]
        for j in range(400):
            site = i * 400 + j + 1
            n = (120, 145, 132)[stage] if site == 1622 else 120
            verb = "suggest" if stage and site % 2 == 0 and site != 1622 else "indicate"
            if stage == 2 and site == 12:
                verb = "demonstrate"
            paras.append(f"At site {site:04} we surveyed {n} burrows on three occasions and the resulting data "
                         f"{verb} that occupancy differed among aspects after accounting for imperfect detection.")
            if site % 20 == 0:
                paras.append(f"![Occupancy for site {site}](fig{site}.svg){{#fig-site{site}}}")
                result[f"fig{site}.svg"] = ('<svg xmlns="http://www.w3.org/2000/svg" width="90" height="60">'
                                           f'<text x="5" y="30">Site {site}</text></svg>')
        result[f"part{i+1}.md"] = "\n\n".join(paras) + "\n"
    return result


def _fixture(dst, large):
    from scrivmark import review, rounds
    author, reviewer = dst / "returned", dst / "responded"
    reviewer.mkdir()
    _git(reviewer, "init", "-qb", "main")
    hash_input = hashlib.sha256()
    stages = [_source(n, large) for n in range(3)]
    files = [k for k in stages[0] if k.endswith(".md")]

    def write(stage):
        for name, data in sorted(stages[stage].items()):
            hash_input.update(name.encode() + b"\0" + data.encode() + b"\0")
            (reviewer / name).write_text(data)

    write(0)
    (reviewer / "scrivmark.toml").write_text("[manuscript]\nfiles = " + json.dumps(files) + "\n")
    (reviewer / ".gitignore").write_text(".scrivmark/\n")
    _git(reviewer, "add", "-A")
    _git(reviewer, "commit", "-qm", "Reference manuscript")
    os.environ["SCRIVMARK_AS"] = "Terry Reader"
    rv = rounds.start(reviewer)
    write(1)
    rounds.return_round(reviewer, push=False)
    os.environ["SCRIVMARK_AS"] = "Sam Student"
    rounds.open_round(reviewer, rv.id)
    shutil.copytree(reviewer, author)
    rv = review.active(reviewer)
    n = 1000 if large else 150
    assert len(rv.rec["changes"]) == n
    info = review.decide_all(rv, "accepted", "SS")
    assert len(info["done"]) == n
    write(2)
    rounds.respond(reviewer, push=False)
    os.environ["SCRIVMARK_AS"] = "Terry Reader"
    return {"words": sum(len(stages[0][f].split()) for f in files), "files": len(files),
            "figures": len(stages[0])-len(files), "decisions": n, "sha256": hash_input.hexdigest()}


def _worker(src, folder, op, runs, count):
    sys.path.insert(0, str(Path(src) / "src"))
    from scrivmark import review, server
    from scrivmark import __file__ as installed

    assert Path(installed).resolve().is_relative_to(Path(src).resolve())
    root = Path(folder) / ("responded" if op == "exchange" else "returned")
    if op == "exchange":
        from scrivmark import exchange
    os.environ["SCRIVMARK_AS"] = "Terry Reader" if op == "exchange" else "Sam Student"
    if op == "accept":
        # A private copy per worker. Restore only the disposable input between trials.
        scratch = tempfile.TemporaryDirectory()
        root = Path(shutil.copytree(root, Path(scratch.name) / "author"))
        record = next((root / "reviews").glob("*.json"))
        original = record.read_bytes()
    viewer = server.Viewer(root)
    calls = Counter()

    def audit(event, args):
        if event == "subprocess.Popen":
            calls[Path(args[0]).name] += 1
    sys.addaudithook(audit)
    results = []
    for _ in range(runs):
        if op == "accept":
            record.write_bytes(original)
        viewer.cache = None
        calls.clear()
        start = perf_counter()
        if op == "exchange":
            result = exchange.read(review.active(root))
            assert result["counts"]["accepted_as_written"] == count - 2, result["counts"]
            assert [x["after"] for x in result["items"]] == ["demonstrate", "132"]
        elif op == "render":
            result = viewer.state()
            assert len(result["changes"]) == count and "scrv-ins" in result["html"]
        elif op == "accept":
            rv = review.active(root)
            result = review.decide_all(rv, "accepted", "SS", expect=rv.rev())
            assert len(result["done"]) == count
        else:
            raise ValueError(op)
        results.append([round(1000*(perf_counter()-start), 2), calls["git"], calls["pandoc"]])
    print(json.dumps(results))
    if op == "accept":
        scratch.cleanup()


def _stats(samples):
    output = {}
    for kind, index in (("ms", 0), ("git", 1), ("pandoc", 2)):
        values = sorted(s[index] for s in samples)
        output[kind] = {"median": round(statistics.median(values), 2), "p95": values[math.ceil(.95*len(values))-1]}
    return output


def measure(root, args):
    print(json.dumps(dict(os=platform.system(), cpu=platform.machine(), python=platform.python_version(),
          pandoc=subprocess.check_output(["pandoc","--version"], text=True).splitlines()[0],
          git=_git(ROOT, "--version"), commit=_git(ROOT, "rev-parse", "HEAD"), runs=args.runs)), flush=True)
    info = _fixture(root, args.large)
    print(json.dumps(info), flush=True)
    builds = [(ROOT, "candidate")]
    if args.reference:
        builds.insert(0, (args.reference.resolve(), "reference"))
    for op in ("exchange", "render", "accept"):
        sources = [x for x in builds if op != "exchange" or x[1] == "candidate"]
        trials = {name: [] for _, name in sources}

        def run(src, runs):
            out = subprocess.check_output([sys.executable, str(Path(__file__).resolve()), "_worker", str(src),
                                           str(root), op, str(runs), str(info["decisions"])], text=True)
            return json.loads(out)

        for i in range(args.runs):
            for src, name in (sources if i % 2 == 0 else sources[::-1]):
                trials[name].extend(run(src, 1))
        for src, name in sources:
            warm = run(src, args.runs + 1)[1:]
            print(json.dumps(dict(build=name, operation=op, cold=_stats(trials[name]), warm=_stats(warm))),
                  flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "_worker":
        _worker(*sys.argv[2:5], int(sys.argv[5]), int(sys.argv[6]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--reference", type=Path)
        parser.add_argument("--runs", type=int, default=20)
        parser.add_argument("--large", action="store_true")
        options = parser.parse_args()
        if options.runs <= 0:
            parser.error("Choose at least one trial.")
        with tempfile.TemporaryDirectory() as scratch:
            os.environ.update(HOME=scratch, SCRIVMARK_CONFIG_DIR=scratch, GIT_CONFIG_GLOBAL=os.devnull,
                              GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                              GIT_AUTHOR_EMAIL="test@example.org", GIT_COMMITTER_EMAIL="test@example.org")
            os.environ.pop("SCRIVMARK_AGENT", None)
            measure(Path(scratch), options)
