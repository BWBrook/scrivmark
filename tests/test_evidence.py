"""Known sources, versions, missing dependencies and arithmetic boundaries."""
import base64
import json

import pytest
from starlette.testclient import TestClient

from conftest import git, edit
from test_exchange import number_only
from scrivmark import evidence, server
from scrivmark.errors import ScrivError

TABLE = {"identifier": "tbl-occupancy"}
FIGURE = {"identifier": "fig-burrows"}
REFERENCE = {"identifier": "mackenzie2002", "kind": "reference"}


def test_tutorial_objects_and_source_locations(repo):
    library = evidence.Library(repo)
    assert library.choices()["total"] == 5
    table = library.detail(TABLE)
    assert table["caption"] == "Burrows surveyed and estimated occupancy by aspect."
    assert table["text"] == "\n".join((repo / table["file"]).read_text().splitlines()[table["line"]-1:table["end"]])
    assert table["table"]["columns"] == [1]
    assert [row[2] for row in table["table"]["rows"]] == ["0.40", "0.50", "0.80", "0.55"]
    assert library.detail({"identifier": "eq-detect"})["text"].startswith("$$p^*")
    assert library.detail(REFERENCE)["notice"] == "Entry located · source not inspected"
    assert library.choices("sunny aspects")["options"][0]["section"] == "Methods"
    query = library.choices("practice note asks")["options"][0]
    p = library.detail(query)
    left, _, right = p["text"].partition("occupancy")
    assert "uncertain" in library.detail(query, selected={"text": "occupancy", "before": left, "after": right})["warning"]
    short = library.detail(query, selected={"text": "occupancy", "before": left,
                                            "after": right.replace("[^data]", "\ufffc")})
    assert short["text"] == "occupancy" and library.detail(short)["object"] == short["object"]
    assert "uncertain" in library.detail(query, selected={"text": "not here"})["warning"]
    assert library.detail({"file": "../paper.md", "line": 1})["state"] == "missing"
    with pytest.raises(ScrivError):
        evidence.Library(repo, "main")


@pytest.mark.parametrize("value", ["", "—", "1–3", "1-3", "1,000", "n=3", "**3**", "3.0", "5 kg", "03", "13%"])
def test_arithmetic_refuses_uncertain_cells(value):
    t = evidence.plain_table(f"|Site|Burrows|\n|---|---|\n|A|1|\n|B|{value}|\n")
    assert not t["columns"] and t["warning"]


def test_unknown_or_mixed_units_and_duplicate_headers():
    for header, units in [("Mass|Unit", "kg"), ("Mass|Mass", "g"), ("|Unit", "g"), ("Score or rank|Unit", "g")]:
        t = evidence.plain_table(f"|{header}|\n|---|---|\n|1|g|\n|2|{units}|\n")
        assert not t["columns"]
    t = evidence.plain_table("|Site|Mass (kg)|\n|---|---|\n|North|-1|\n|West|2|\n")
    assert t["columns"] == [1]


def test_history_uses_its_own_assets_caption_and_citation(repo):
    old = git(repo, "rev-parse", "HEAD").strip()
    original = evidence.Library(repo, old).detail(FIGURE)
    file = repo / original["asset"]
    assert base64.b64decode(original["image"].split(",")[1]) == file.read_bytes()
    assert original["asset_blob"] == git(repo, "rev-parse", old + ":" + original["asset"]).strip()
    edit(repo, "95% intervals.", "90% intervals.")
    new = evidence.Library(repo).detail(FIGURE)
    assert new["object"] != original["object"] and new["asset_blob"] == original["asset_blob"]
    file.write_bytes(file.read_bytes() + b"\n")
    edit(repo, "MacKenzie", "Example", "refs.bib")
    changed = evidence.Library(repo)
    assert changed.detail(FIGURE)["object"] != new["object"]
    assert "Example" in changed.detail(REFERENCE)["text"]
    file.unlink()
    (repo / "refs.bib").unlink()
    missing = evidence.Library(repo)
    assert "missing" in missing.detail(FIGURE)["warning"]
    assert missing.detail(REFERENCE)["state"] == "missing" and missing.issues
    assert evidence.Library(repo, old).detail(FIGURE) == original
    assert "Example" not in evidence.Library(repo, old).detail(REFERENCE)["text"]


def test_moved_and_ambiguous_tables_and_unsafe_assets(repo):
    book = evidence.Library(repo)
    t = book.detail(TABLE)
    file = repo / "paper.md"
    file.write_text(t["text"] + "\n\n" + file.read_text().replace(t["text"], ""))
    moved = evidence.Library(repo).detail(TABLE)
    assert moved["line"] != t["line"] and moved["object"] == t["object"]
    file.write_text(file.read_text() + "\n\n" + t["text"] + "\n")
    assert evidence.Library(repo).detail(TABLE)["state"] == "ambiguous"
    for url in ("https://invalid.test/burrows.svg", "../private.svg", ".git/test.svg", "reviews/secret.svg"):
        file.write_text(f"![Caption]({url}){{#fig-burrows}}\n")
        d = evidence.Library(repo).detail(FIGURE)
        assert "image" not in d and d["warning"]
    file.write_text("![Caption](fake.svg){#fig-burrows}\n")
    (repo / "fake.svg").symlink_to(repo / "figures/burrows.svg")
    assert "image" not in evidence.Library(repo).detail(FIGURE)


def test_compact_csl_json_returns_only_the_selected_entry(repo):
    edit(repo, "refs.bib", "refs.json", "scrivmark.toml")
    (repo / "refs.json").write_text(json.dumps([{"id": "one", "title": "A"}, {"id": "two", "title": "B"}]))
    details = evidence.Library(repo).detail({"identifier": "one"})
    assert json.loads(details["text"]) == {"id": "one", "title": "A"}


def test_viewer_scopes_access_to_the_reading_session_and_current_page(repo, monkeypatch):
    number_only(repo, monkeypatch)
    viewer = server.Viewer(repo)
    client = TestClient(server.build_app(viewer), base_url="http://127.0.0.1")
    assert client.post("/api/evidence", json={}).status_code == 403
    client.cookies.set(viewer.cookie, viewer.token)
    assert client.post("/api/evidence", json={"ref": "0"*40}).status_code == 409
    handover = client.get("/api/exchange").json()
    ref = handover["to"]["commit"]
    body = {"key": viewer.state()["key"], "item": TABLE}
    assert client.post("/api/evidence", json=body).json()["state"] == "located"
    edit(repo, "30 |      0.40", "42 |      0.40")
    assert client.post("/api/evidence", json=body).status_code == 409
    selected = client.post("/api/evidence", json={"ref": ref, "item": TABLE}).json()
    assert selected["table"]["rows"][0][1] == "30"
