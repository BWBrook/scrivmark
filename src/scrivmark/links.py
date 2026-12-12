"""Evidence explicitly shared on a thread, separate from private reading marks."""

from pathlib import Path

from . import evidence, gitutil, record, review
from .errors import ScrivError, StaleRevision

WORKING = "working"


def all_links(rec: dict):
    for thread in rec["threads"]:
        for link in thread.get("links", []):
            yield thread, link


def guard_files(rv: review.Review) -> list[str]:
    """Include linked dependencies in the existing revision and second check.

    A label may now point at a different image. Check the current one. Reject
    symbolic links and do not read extra files named only by a record.
    """
    linked = [link for _, link in all_links(rv.rec)]
    if not linked or all(link["kind"] != "figure" and link["file"] in rv.ms.sources for link in linked):
        return []
    paths = set()
    try:
        book = evidence.Library(rv.root)
        for link in linked:
            if link["file"] in book.ms.sources:
                paths.add(link["file"])
            if link["kind"] == "figure":
                for item in _candidates(book, link):
                    image = book._image(item, False)
                    if image.get("asset"):
                        paths.add(image["asset"])
    except (OSError, ValueError, ScrivError):
        # A missing dependency changes the guarded set and its revision.
        pass
    return sorted(p for p in paths - set(rv.ms.sources) if (rv.root / p).resolve() == rv.root.resolve() / p)


def _candidates(book, link):
    name = link["identifier"]
    if name:
        return book.find({"identifier": name, "kind": link["kind"]})
    return [e for e in book.entries if e.kind == link["kind"] and e.file == link["file"] and not e.identifier]


def _passage(link, candidates):
    anchor = link["anchor"]
    exact, left, right = anchor["exact"], anchor["prefix"], anchor["suffix"]
    matches = []
    for item in candidates:
        text = item.text
        if not left and not right:
            if text == exact:
                matches.append(item.address)
            continue
        # The original flanks, including a block boundary when present,
        # take precedence over identical words elsewhere in the file.
        if (left and left not in text) or (right and right not in text):
            continue
        if (left and text.count(left) != 1) or (right and text.count(right) != 1):
            if text.count(left + exact + right) != 1:
                return None  # multiple plausible spans
            a = text.index(left + exact + right) + len(left)
            z = a + len(exact)
        else:
            a = text.index(left) + len(left) if left else 0
            z = text.index(right) if right else len(text)
        if a < z <= a + 480:
            matches.append(dict(item.address, span=[a, z]))
    return matches


def locate(book: evidence.Library, link: dict, *, images=False) -> dict:
    """Do not adopt a different passage merely because it is now on that line."""
    candidates = _candidates(book, link)
    if link["kind"] == "passage":
        hits = _passage(link, candidates)
    elif link["identifier"]:
        hits = [e.address for e in candidates]
    elif link.get("asset"):
        hits = [e.address for e in candidates if book._image(e, False).get("asset") == link["asset"]]
    else:
        # Unlabelled tables and equations can be recognised unchanged. A
        # changed one needs a new placement, even if the old line still exists.
        hits = [e.address for e in candidates if book.detail(e.address, include_image=False).get("object") == link["object"]]
    if hits is None or len(hits) != 1:
        return {"state": "missing" if hits == [] else "ambiguous", "revision": book.ref, "issues": book.issues}
    detail = book.detail(hits[0], include_image=images)
    if link.get("asset") and not detail.get("asset_blob"):
        detail["state"] = "ambiguous" if "Ambiguous" in detail.get("warning", "") else "missing"
    return detail


def status(link: dict, current: dict) -> str:
    if current["state"] != "located":
        return current["state"]
    return ("unchanged" if link["object"] == current["object"] and link["file"] == current["file"]
            else "changed")


class Reader:
    """Share one index per revision within a read. Never cache a live index across writes."""
    def __init__(self, root: Path):
        self.root = root
        self.books = {}

    def book(self, ref):
        if ref not in self.books:
            self.books[ref] = evidence.Library(self.root, ref)
        return self.books[ref]

    def read(self, link, ref, *, images=False):
        try:
            return locate(self.book(ref), link, images=images)
        except (OSError, ValueError, ScrivError):
            return {"state": "missing", "revision": ref, "issues": ["Evidence source unavailable in this version."]}

    def summary(self, link, ref=None):
        current = self.read(link, ref)
        return {**link, "state": status(link, current), "current_object": current.get("object"),
                "current_file": current.get("file"), "current_line": current.get("line")}

    def compare(self, link, ref=None, *, images=False):
        current = self.read(link, ref, images=images)
        before = None
        if link["revision"] != WORKING:
            original = self.read(link, link["revision"], images=images)
            if (status(link, original) == "unchanged" and original.get("blob") == link["blob"]
                    and original.get("asset_blob") == link.get("asset_blob")):
                before = original
        return {"id": link["id"], "state": status(link, current), "original": before, "current": current}


def _make(book, item, who):
    fields = ("file", "line", "end", "kind", "identifier", "span")
    address = {k: item[k] for k in fields if k in item}
    detail = book.detail(address, include_image=False)
    if (detail["state"] != "located" or item.get("revision") is not None or
            any(detail.get(k) != item.get(k) for k in ("object", "blob", "asset", "asset_blob"))):
        raise StaleRevision("The evidence changed. Pin the current version and check your question again.")
    if detail.get("truncated") or detail["kind"] == "figure" and not detail.get("asset_blob"):
        raise ScrivError("Choose a shorter passage or an available local figure.")
    link = {k: detail[k] for k in ("file", "line", "end", "kind", "identifier", "blob", "object", "asset",
                                    "asset_blob") if k in detail}
    link.update(id=record.new_id("l"), label=(detail["identifier"] or detail["caption"] or
                " ".join(detail["text"].split()))[:120], revision=WORKING, by=who, at=record.now())
    if detail["kind"] == "passage":
        if len(detail["text"]) > 480 or not detail["text"].strip():
            raise ScrivError("Select a shorter passage of up to 480 characters.")
        source = book.find(address)[0].text
        start, end = detail.get("span", [0, len(source)])
        link["anchor"] = {"exact": detail["text"], "range": [start, end], "prefix": source[max(0, start-32):start],
                          "suffix": source[end:end+32]}
    if status(link, locate(book, link)) != "unchanged":
        raise ScrivError("The evidence is missing or ambiguous. Choose a unique label or passage.")
    return link


def attach(rv, expect: str, *, item=None, tid=None, anchor=None, body="", remove=None, agent=None):
    """Add the link and optionally a new question as one guarded operation."""
    if not expect or not (tid or anchor and body.strip()):
        raise ScrivError("Choose a discussion or select a sentence and enter a question.")
    with review._locked(rv, expect, review.LIVE) as writes:
        if gitutil.current_branch(rv.root) != review.BRANCH_PREFIX + rv.id:
            raise StaleRevision("The active round changed.")
        who = review.who(rv)
        if tid:
            thread = review._thread(rv, tid)
        else:
            thread = {"id": record.new_id("t"), "status": "open", "anchor": anchor,
                      "messages": [{"id": record.new_id("m"), "by": who, "at": record.now(), "body": body.strip(),
                                    **review._agent(agent)}]}
            rv.rec["threads"].append(thread)
        items = thread.setdefault("links", [])
        if remove:
            match = next((x for x in items if x["id"] == remove), None)
            if not match or match["revision"] != WORKING or match["by"] != who:
                raise ScrivError("Only your unsent attachments can be removed. Original evidence stays with the thread.")
            items.remove(match)
        if item:
            link = _make(evidence.Library(rv.root), item, who)
            if any((x["file"], x["object"]) == (link["file"], link["object"]) for x in items):
                raise ScrivError("This evidence is already attached.")
            if agent:
                link["agent"] = agent
            items.append(link)
            # This image was not yet in the round's guarded set on entry.
            writes.verify = lambda: _make(evidence.Library(rv.root), item, who)
        elif not remove:
            raise ScrivError("Choose an item to attach.")
        if not items:
            thread.pop("links")
        writes[rv.record_rel] = record.dumps(rv.rec)
    return thread


def seal(rec: dict, root: Path, ref: str, *, inspect=False) -> list[str]:
    """Resolve unshared links against the exact proposed Git tree or content commit."""
    reader, problems = Reader(root), []
    for thread, link in all_links(rec):
        if link["revision"] != WORKING:
            continue
        current = reader.read(link, ref)
        state = status(link, current)
        if state != "unchanged":
            problems.append(f"{thread['id']} · {link['label']} is {state}. Pin the correct evidence or remove the "
                            "unsent attachment before sending.")
        elif not inspect:
            link.update(revision=ref, blob=current["blob"], line=current["line"], end=current["end"])
            if "span" in current:
                link["anchor"]["range"] = current["span"]
    if problems and not inspect:
        raise ScrivError(problems[0])
    return problems
