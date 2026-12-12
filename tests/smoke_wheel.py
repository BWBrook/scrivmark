"""Smoke an isolated wheel install. Pass the absolute path to its scrivmark binary.

The parent process needs Playwright. The subprocess gets a clean home and
works outside the checkout with neither project imports nor a Git identity.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import expect, sync_playwright


def smoke(exe, home):
    repo = home / "paper"
    source = repo / "paper.md"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCRIVMARK_", "GIT_", "PYTHON", "XDG_"))}
    env.update(HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0="user.useConfigOnly", GIT_CONFIG_VALUE_0="true")
    reviewer = "Terry Reader"
    author = "Sam Student"

    def cli(*args, who=reviewer, cwd=repo):
        p = subprocess.run([exe, *args], cwd=cwd, env=dict(env, SCRIVMARK_AS=who),
                           text=True, capture_output=True, timeout=30)
        assert p.returncode == 0, (args, p.stderr, p.stdout)
        return json.loads(p.stdout) if "--json" in args else p.stdout

    print(cli("--version", cwd=home).strip())
    cli("tutorial", str(repo), cwd=home)
    assert ".scrivmark/" in (repo / ".gitignore").read_text()
    assert "132 burrows" in (repo / "TUTORIAL.md").read_text()
    assert "exchange" in cli("skill")
    rid = cli("start", "--json")["id"]
    source.write_text(source.read_text().replace("proves that", "suggests that"))
    cli("return", "--no-push")
    cli("open", rid, who=author)
    cli("accept", "--all", who=author)
    source.write_text(source.read_text().replace("120 burrows", "132 burrows"))
    cli("respond", "--no-push", who=author)
    assert "132" in cli("exchange")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([exe, "serve", "--port", str(port)], cwd=repo,
                               env=dict(env, SCRIVMARK_AS=reviewer), stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while process.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                assert time.monotonic() < deadline, "Viewer did not start"
                time.sleep(0.1)
        else:
            raise AssertionError("Viewer stopped during startup")
        receipt = json.loads((repo / ".scrivmark" / "_" / "viewer.json").read_text())
        assert receipt["pid"] == process.pid and receipt["port"] == port
        with sync_playwright() as engine:
            browser = engine.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(receipt["url"])
            page.locator("#hint .ex-open").click()
            expect(page.locator("#exchangebox .ex-passage ins")).to_have_text("132")
            assert not errors, errors
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
    cli("close", "--no-push")
    points = cli("export", rid, "--list-points", "--json")["points"]
    assert points and "suggests" in cli("export", rid, "--html", "--point", points[0]["id"])
    assert "132" in cli("exchange", rid, "--turn", "2")
    print("Fresh tutorial, browser response, close, selected export and historical comparison passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
