"""The local viewer: a small Starlette app serving the rendered review and an
API that performs the same operations as the CLI."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
import hashlib
import json
import mimetypes
import os
import secrets
import socket
import sys
import threading
import time
import webbrowser
from importlib.resources import files
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from watchfiles import awatch

from . import compare, config, figures, gitutil, hub, latex, record, render, review, rounds, snapshots
from .blocks import guarded_segments, line_of
from .errors import Conflict, ScrivError, StaleRevision
from .selection import PLACEHOLDER, _plain, map_selection, details
from .state import LOCAL, atomic_write, local_dir, read_json, revision, revision_of

STATIC = files("scrivmark") / "static"
COOKIE = "scrivmark"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


def _highlight_spec(block: str, s: int, e: int, tex: bool | dict[str, str]) -> dict | None:
    """Where the page should mark source range [s, e) of `block`: the plain
    text the reader sees (with placeholders for generated tokens like citations
    and maths), which occurrence of it within the block, and how many
    occurrences there are. None when the range has no visible text, so the page
    marks the block."""
    plain, spans = _plain(block, tex)
    idx = [i for i, (a, z) in enumerate(spans) if a >= s and z <= e]
    if not idx:
        return None
    lo, hi = idx[0], idx[-1] + 1
    while lo < hi and plain[lo].isspace():
        lo += 1
    while hi > lo and plain[hi - 1].isspace():
        hi -= 1
    needle = plain[lo:hi]
    if not needle:
        return None
    starts = [m for m in range(len(plain)) if plain.startswith(needle, m)]
    spec: dict = {"text": needle, "nth": starts.index(lo), "count": len(starts)}
    if PLACEHOLDER in needle:
        i = lo
        while i < hi and (plain[i] == PLACEHOLDER or plain[i].isspace()):
            i += 1
        j = i
        while j < hi and plain[j] != PLACEHOLDER:
            j += 1
        while j > i and plain[j - 1].isspace():
            j -= 1
        fb = plain[i:j]
        if fb:
            fb_starts = [m for m in range(len(plain)) if plain.startswith(fb, m)]
            spec["fallback"] = {"text": fb, "nth": fb_starts.index(i), "count": len(fb_starts)}
    return spec


class Viewer:
    def __init__(self, root: Path | None = None, port: int = 0, hub_mode: bool = False):
        self.hub_mode = hub_mode
        self.root: Path | None = root.resolve() if root is not None else None
        self.port = port
        self.cookie = f"{COOKIE}-{port}"
        saved = read_json(hub.hub_file() if hub_mode else viewer_file(self.root, create=False), {})
        self.token = saved.get("token") or secrets.token_urlsafe(18)
        self.cache: tuple[str, dict] | None = None
        self.clean_cache: tuple[str, dict] | None = None
        self.original_cache: tuple[str, dict] | None = None
        self.figure_generation = 0
        self.evidence_refs = deque(maxlen=64)
        self.lock = threading.RLock()
        self.watcher: asyncio.Task | None = None
        self.listeners: set[asyncio.Queue] = set()
        self.server: uvicorn.Server | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._watch_wake: asyncio.Event | None = None
        self._watch_stop: asyncio.Event | None = None

    # ------------------------------------------------------------ state

    def need_root(self) -> Path:
        if self.root is None:
            raise ScrivError("No manuscript is open. Pick one from Manuscripts.")
        return self.root

    def wake_watch(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        def _signal():
            if self._watch_stop is not None:
                self._watch_stop.set()
            if self._watch_wake is not None:
                self._watch_wake.set()
        try:
            loop.call_soon_threadsafe(_signal)
        except RuntimeError:
            pass

    def current(self) -> review.Review | None:
        if self.root is None:
            return None
        try:
            return review.active(self.root)
        except ScrivError:
            return None

    def graphics_paths(self) -> list[tuple[str, str]]:
        if self.root is None:
            return []
        try:
            return latex.graphics_paths(self.root, config.load(self.root).files)
        except ScrivError:
            return []

    def mode(self, rv: review.Review | None) -> str:
        if self.root is None:
            return "home"
        if rv is None:
            return "read"
        if rv.status == "closed":
            return "closed"
        if review.other_side(rv.rec, review.me(self.root)):
            return "waiting"
        return {"open": "reviewer", "returned": "author", "responded": "signoff"}[rv.status]

    def state(self) -> dict:
        """Rendering runs in a worker thread; one at a time, so a burst of
        requests after a change renders once and the rest share the result."""
        with self.lock:
            return self._state()

    def _render_key(self, ms: config.Manuscript) -> str:
        first = self.root / ms.files[0]
        if first.is_file() and not latex.is_tex(ms.files[0]):
            ms = render.dependencies(ms, first.read_text())
        paths = [config.CONFIG, *ms.sources, *([ms.csl] if ms.csl else [])]
        return f"{revision(self.root, paths)}:{self.figure_generation}"

    def reading_scope(self, rv: review.Review | None) -> str:
        context = review.edit_context(rv) if rv else {
            "project": str(self.root.resolve()), "person": review.me(self.root),
            "branch": gitutil.current_branch(self.root),
        }
        def key(data):
            return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]
        family = {k:v for k,v in context.items() if k not in ("turn", "phase")}
        return key(family) + ":" + key(context)

    def _clean(self) -> dict:
        if self.root is None:
            return {"key": "home", "html": "", "title": "scrivmark", "round": None}
        ms = config.load(self.root)
        rv = self.current()
        scope = self.reading_scope(rv)
        key = f"clean:{scope}:{self._render_key(ms)}"
        if self.clean_cache and self.clean_cache[0] == key:
            return self.clean_cache[1]
        try:
            html, _ = render.render(self.root, ms)
        except RuntimeError as e:
            html = f"<pre class='scrv-error'>{_esc(str(e))}</pre>"
        data = {"key": key, "html": html, "title": ms.title, "round": rv.id if rv else None,
                "reading_scope": scope}
        self.clean_cache = (key, data)
        return data

    def clean(self) -> dict:
        """The manuscript as it now reads, every edit in and nothing marked:
        what the reading tab shows. It depends only on the sources."""
        with self.lock:
            return self._clean()

    def original(self) -> dict:
        """The manuscript as it stood before this review round began (at its
        base commit), with no tracked changes or comments."""
        with self.lock:
            if self.root is None:
                return {"key": "home", "html": "", "title": "scrivmark", "round": None, "base": None, "author_branch": None}
            rv = self.current()
            if rv is None:
                return {**self._clean(), "base": None, "author_branch": gitutil.current_branch(self.root)}
            ms = config.load(self.root)
            base = rv.rec["round"]["base"]
            key = f"orig:{self.root}:{rv.id}:{base}:{revision(self.root, [config.CONFIG])}"
            if self.original_cache and self.original_cache[0] == key:
                return self.original_cache[1]
            coverage = {}
            try:
                html, warnings = snapshots.original(self.root, ms, base, coverage=coverage)
            except RuntimeError as e:
                warnings = str(e)
                html = f"<pre class='scrv-error'>{_esc(str(e))}</pre>"
            data = {
                "key": key, "html": html, "title": coverage.get("title") or ms.title, "round": rv.id,
                "coverage": coverage, "warnings": warnings.splitlines(),
                "base": base, "author_branch": rv.rec["round"]["author_branch"],
            }
            self.original_cache = (key, data)
            return data

    def _state(self) -> dict:
        """The page and the revision it carries back with each edit. The
        revision is taken first and everything shown is read after it, so a
        page is never older than its revision: a change made meanwhile by the
        CLI makes the page's next edit stale rather than overwriting it."""
        if self.root is None:
            return {
                "key": "home", "mode": "home", "hub": self.hub_mode, "project": None,
                "branch": None, "html": "", "warnings": [], "round": None, "rev": None,
                "me": review.me(None), "threads": [], "drafts": [], "asks": [], "changes": [], "news": None,
            }
        try:
            ms = config.load(self.root)
        except ScrivError as e:
            if self.hub_mode:
                branch = gitutil.current_branch(self.root) if (self.root / ".git").exists() else None
                return {
                    "key": f"setup:{self.root}:{branch}", "mode": "setup", "hub": True,
                    "project": {"path": str(self.root), "name": self.root.name, "title": self.root.name, "initialized": False},
                    "branch": branch, "html": "", "warnings": [], "round": None, "rev": None,
                    "me": review.me(self.root), "threads": [], "drafts": [], "asks": [], "changes": [], "news": None,
                    "setup_reason": str(e),
                }
            raise
        rv = self.current()
        rev = rv.rev() if rv else None
        rv = self.current()
        branch = gitutil.current_branch(self.root)
        key = f"{self.root}:{branch}:{review.me(self.root)}:{rev}:{self._render_key(ms)}"
        if self.cache and self.cache[0] == key:
            return self.cache[1]
        mode = self.mode(rv)
        base, pending, live, locations = None, None, [], None
        if rv and rv.status in ("open", "returned", "responded"):
            base = rv.rec["round"]["base"]
        if rv and rv.status == "open":
            live = review.live_changes(rv)
            pending = {}
            for c in live:
                if c["state"] != "pending" or c["type"] == "file":
                    continue
                here = pending.setdefault(c["file"], [])
                if c["type"] == "move":
                    here += [(c["id"], *c["r_range"], "to", c["to"]["base"]),
                             (c["id"], *c["from"]["r_range"], "from", c["base"])]
                else:
                    here.append((c["id"], *c["r_range"], c["type"], c["base"]))
        elif rv and rv.status in ("returned", "responded"):
            pending = {}
            locations = review.targets(rv)
            for c in rv.rec["changes"]:
                if c["type"] == "file" or c["decision"]:
                    continue
                t = locations[c["id"]]
                if t["state"] == "gone":
                    continue
                here = pending.setdefault(c["file"], [])
                if c["type"] == "move":
                    here += [(c["id"], *t["range"], "to", c["to"]["base"]), (c["id"], *t["from"], "from", c["base"])]
                else:
                    here.append((c["id"], *t["range"], c["type"], c["base"]))
        coverage = {}
        try:
            html, warnings = render.render(self.root, ms, base, pending, coverage=coverage)
        except RuntimeError as e:
            html, warnings = f"<pre class='scrv-error'>{_esc(str(e))}</pre>", ""
        data = {
            "key": key, "mode": mode, "hub": self.hub_mode,
            "practice": hub.is_tutorial(self.root) and not gitutil.has_remote(self.root),
            "project": {"path": str(self.root), "name": self.root.name, "title": ms.title or self.root.name, "initialized": True},
            "branch": branch, "html": html, "reading_scope": self.reading_scope(rv),
            "warnings": [w for w in warnings.splitlines() if w.strip()], "coverage": coverage,
            "round": rv.rec["round"] if rv else None,
            "rev": rev,
            "me": review.who(rv) if rv else None,
            "threads": [], "drafts": [], "asks": [], "changes": [],
            "news": None,
        }
        if rv:
            me = review.who(rv)
            waiting = mode == "waiting"
            window = review.news_window(rv.rec)
            fresh = lambda at: review._within(at, window)  # noqa: E731
            data["news"] = {"since": window[0], "until": window[1]}
            data["threads"] = [dict(self._place(rv, t),
                                    editable=[] if waiting else [m["id"] for m in t["messages"] if review.can_edit(rv, m, me)],
                                    new=any(fresh(m["at"]) for m in t["messages"])
                                    or fresh((t.get("resolved_by") or {}).get("at")))
                               for t in review.threads(rv)]
            if rv.status == "open":
                data["drafts"] = [self._place(rv, d) for d in review.drafts(rv)]
                data["changes"] = live
                if data["practice"]:
                    data["sample_added"] = any(a["question"] == review.PRACTICE_QUESTION
                                                for a in review.asks(rv, include_done=True))
            if rv.status in ("open", "returned", "responded"):
                data["asks"] = [self._place(rv, a) for a in review.asks(rv)]
            if rv.status in ("returned", "responded", "closed"):
                data["changes"] = [dict(c, new=fresh(c.get("at")) or any(fresh(k["at"]) for k in c.get("contested", [])))
                                   for c in review.changes(rv, locations)]
        self.cache = (key, data)
        return data

    def _place(self, rv: review.Review, item: dict) -> dict:
        out = dict(item)
        where = item["where"]
        text = rv.text(item["anchor"]["file"]) or ""
        if where["state"] == "ok":
            s, e = where["range"]
            out["line"] = [line_of(text, s), line_of(text, max(s, e - 1))]
            out["current"] = text[s:e]
            tex = latex.is_tex(item["anchor"]["file"])
            seg = next((g for g in guarded_segments(text, tex) if g.a <= s < g.z), None)
            macros = latex.macro_text(text) if tex else False
            out["hl"] = _highlight_spec(text[seg.b0 : seg.b1], s - seg.b0, e - seg.b0, macros) if seg and e > s else None
        else:
            out["line"] = None
        return out

    # ------------------------------------------------------------ helpers

    def need(self) -> review.Review:
        rv = self.current()
        if rv is None:
            raise ScrivError("No review round is checked out. Run `scrivmark start` or `scrivmark open <round>`.")
        return rv

    def remember_versions(self, *refs):
        with self.lock:
            for sha in refs:
                if sha:
                    self.evidence_refs.append((self.need_root(), sha))

    def check_render(self, body: dict) -> None:
        if body.get("key") and body["key"] != self.state()["key"]:
            raise StaleRevision("The page was out of date when you selected that; it has refreshed, please select again.")

    def anchor_from(self, rv: review.Review, body: dict) -> dict:
        rel = body["file"]
        if rel not in rv.ms.sources:
            raise ScrivError(f"{rel} is not a manuscript file")
        first, last = (int(x) for x in body["lines"].split("-"))
        text = rv.text(rel)
        if text is None:
            raise ScrivError(f"{rel} does not exist")
        lines = text.splitlines(keepends=True)
        s0 = sum(len(x) for x in lines[: first - 1])
        e0 = sum(len(x) for x in lines[:last])
        block = text[s0:e0]
        tex = latex.macro_text(text) if latex.is_tex(rel) else False
        hit = (map_selection(block, body.get("text", ""), body.get("before", ""), tex)
               if body.get("text") else None)
        if hit:
            anchor = review.anchor_at(rv, rel, s0 + hit[0], s0 + hit[1])
        else:
            anchor = review.anchor_at(rv, rel, s0, e0 - int(block.endswith("\n")))
        anchor["selection"] = details(block, body.get("text", ""), hit, tex)
        if body.get("rendered"):
            anchor["selection"]["rendered"] = body["rendered"]
        return anchor

    async def notify(self) -> None:
        for q in list(self.listeners):
            q.put_nowait("changed")

    async def watch(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._watch_wake = asyncio.Event()

        def relevant(_, path: str) -> bool:
            p = Path(path)
            if ".git" in p.parts:
                return p.name in ("HEAD",) or "refs" in p.parts
            if ".scrivmark" in p.parts:
                return p.name in ("drafts.json", "asks.json", "as.json", "accepted_edits.json", "reverted_edits.json")
            return not p.name.startswith(".")

        while True:
            self._watch_wake.clear()
            watched = self.root
            active = watched is not None and watched.is_dir() and (not self.hub_mode or bool(self.listeners))
            if not active:
                await self._watch_wake.wait()
                continue
            stop = asyncio.Event()
            self._watch_stop = stop
            try:
                async for changes in awatch(watched, watch_filter=relevant, debounce=250, recursive=True, stop_event=stop):
                    if self.root != watched or (self.hub_mode and not self.listeners):
                        break
                    if any(Path(path).suffix.lower() in snapshots.IMAGE_TYPES for _, path in changes):
                        self.figure_generation += 1
                    await self.notify()
            except OSError:
                await asyncio.sleep(1.0)
            finally:
                self._watch_stop = None


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def viewer_file(root: Path, *, create: bool = True) -> Path:
    folder = local_dir(root) if create else root / LOCAL / "_"
    return folder / "viewer.json"


def project_url(path: Path) -> str:
    return "/p/" + hashlib.sha256(os.fsencode(path.resolve())).hexdigest()[:24] + "/"


def build_app(viewer: Viewer) -> Starlette:
    app = _routes(viewer)
    if not viewer.hub_mode:
        return app
    projects = {}

    async def dispatch(scope, receive, send):
        handle = scope["path_params"]["handle"]
        if handle not in projects:
            paths = hub.load_store()["recent"]
            root = next((Path(p) for p in paths if project_url(Path(p)) == f"/p/{handle}/"), None)
            if not root or not hub._is_git_repo(root):
                return await HTMLResponse('<p>Manuscript unavailable. <a href="/">Reopen from Hub</a></p>', 404)(
                    scope, receive, send)
            child = Viewer(root, viewer.port, hub_mode=True)
            child.token = viewer.token
            projects[handle] = _routes(child)
        await projects[handle](scope, receive, send)

    app.routes.append(Mount("/p/{handle}", app=dispatch))
    return app


def _routes(viewer: Viewer) -> Starlette:
    def local_host(request: Request) -> bool:
        """Refuse requests addressed to any other host name, so a web page that
        rebinds its own domain to 127.0.0.1 cannot reach the viewer."""
        host = request.headers.get("host", "")
        return host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost", "[::1]")

    def authorised(request: Request) -> bool:
        if not local_host(request):
            return False
        return request.cookies.get(viewer.cookie) == viewer.token or request.headers.get("x-scrivmark") == viewer.token

    def local_navigation(request: Request) -> bool:
        """A page load typed, bookmarked or opened by an app on this machine,
        rather than one triggered by another website. Browsers mark the latter
        with Sec-Fetch-Site; the frame-ancestors policy stops it being framed."""
        return local_host(request) and request.headers.get("sec-fetch-site", "none") in ("none", "same-origin")

    NO_REV_PATHS = (
        "/api/selection", "/api/source",
        "/api/round/start", "/api/round/open", "/api/round/request",
        "/api/round/act-as", "/api/round/checkout", "/api/round/fetch",
        "/api/compare/import",
        "/api/projects/select", "/api/projects/detect", "/api/projects/init",
        "/api/projects/tutorial", "/api/projects/forget", "/api/projects/roots",
        "/api/identity",
    )
    ALLOW_WAITING_PATHS = (
        "/api/selection",
        "/api/round/start", "/api/round/open", "/api/round/request",
        "/api/round/act-as", "/api/round/checkout", "/api/round/fetch",
        "/api/compare/import",
        "/api/projects/select", "/api/projects/detect", "/api/projects/init",
        "/api/projects/tutorial", "/api/projects/forget", "/api/projects/roots",
        "/api/identity",
    )

    def guard(handler, mutate: bool = False):
        async def inner(request: Request):
            if not authorised(request):
                return JSONResponse({"error": "Not authorised. Open the address scrivmark printed."}, status_code=403)
            path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
            if (viewer.root is None and path not in ("/api/state", "/api/identity", "/api/events", "/api/projects")
                    and not path.startswith("/api/projects/")):
                return JSONResponse({"error": "Open a manuscript from the Hub."}, status_code=400)
            if mutate and path not in NO_REV_PATHS:
                try:
                    sent = json.loads(await request.body() or b"{}")
                except ValueError:
                    sent = {}
                if not sent.get("rev"):
                    return JSONResponse({"error": "This page is out of date; it has refreshed, please try again.",
                                         "stale": True}, status_code=409)
            if mutate:
                origin = request.headers.get("origin")
                if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                    return JSONResponse({"error": "Cross-origin request refused."}, status_code=403)
            try:
                if asyncio.iscoroutinefunction(handler):
                    result = await handler(request)
                else:
                    b = await body_of(request) if request.method == "POST" else {}
                    def invoke():
                        with viewer.lock:
                            if mutate and path not in ALLOW_WAITING_PATHS:
                                rv = viewer.current()
                                if rv and viewer.mode(rv) == "waiting" and path != f"/api/round/{rounds.retry_step(viewer.root, rv.id)}":
                                    return JSONResponse({"error": "It is the other side's turn in this round, so this viewer is "
                                                         "read-only until the round comes back to you."}, status_code=403)
                            return handler(request, b)
                    result = await asyncio.to_thread(invoke)
            except StaleRevision as e:
                return JSONResponse({"error": str(e), "stale": True}, status_code=409)
            except Conflict as e:
                return JSONResponse({"error": str(e), "conflict": True}, status_code=409)
            except ScrivError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            if mutate:
                viewer.cache = None
                viewer.clean_cache = None
                viewer.original_cache = None
                await viewer.notify()
            return result
        return inner

    async def index(request: Request):
        return page(request, "index.html")

    async def reading(request: Request):
        return page(request, "read.html")

    def page(request: Request, name: str):
        if not local_host(request):
            return HTMLResponse("<p>scrivmark answers only on 127.0.0.1 or localhost.</p>", status_code=403)
        if request.query_params.get("t") != viewer.token and not authorised(request) and not local_navigation(request):
            return HTMLResponse("<p>Open the address that <code>scrivmark url</code> prints.</p>", status_code=403)
        resp = HTMLResponse((STATIC / name).read_text(), headers={"Content-Security-Policy": CSP, "Cache-Control": "no-cache"})
        resp.set_cookie(viewer.cookie, viewer.token, httponly=True, samesite="strict")
        return resp

    async def static(request: Request):
        name = request.path_params["name"]
        types = {
            "app.js": "text/javascript; charset=utf-8",
            "exchange.js": "text/javascript; charset=utf-8",
            "evidence.js": "text/javascript; charset=utf-8",
            "response.js": "text/javascript; charset=utf-8",
            "app.css": "text/css; charset=utf-8",
            "read.js": "text/javascript; charset=utf-8",
            "reading.js": "text/javascript; charset=utf-8",
            "icon.svg": "image/svg+xml",
            "icon.ico": "image/x-icon",
        }
        if name not in types:
            return Response(status_code=404)
        return Response((STATIC / name).read_bytes(), media_type=types[name],
                        headers={"Cache-Control": "no-cache"})

    async def favicon(request: Request):
        return Response((STATIC / "icon.ico").read_bytes(), media_type="image/x-icon",
                        headers={"Cache-Control": "no-cache"})

    async def repo_file(request: Request):
        if not authorised(request):
            return Response(status_code=403)
        if viewer.root is None:
            return Response(status_code=404)
        rel = figures.locate(viewer.root, request.path_params["path"], viewer.graphics_paths())
        p = (viewer.root / rel).resolve()
        if viewer.root.resolve() not in p.parents or ".git" in p.parts or ".scrivmark" in p.parts or not p.is_file():
            return Response(status_code=404)
        return FileResponse(p, headers={"Content-Security-Policy": "sandbox; script-src 'none'"})

    async def figure_png(request: Request):
        if not authorised(request):
            return Response(status_code=403)
        if viewer.root is None:
            return Response(status_code=404)
        rel = request.path_params["path"]
        if not rel.endswith(".png"):
            return Response(status_code=404)
        out = await asyncio.to_thread(figures.png, viewer.root, figures.locate(viewer.root, rel[:-4], viewer.graphics_paths()))
        if out is None:
            return Response(figures.placeholder("Figure could not be shown"), media_type="image/svg+xml",
                            headers={"Content-Security-Policy": "sandbox; script-src 'none'"})
        return FileResponse(out, headers={"Content-Security-Policy": "sandbox; script-src 'none'"})

    async def tikz_svg(request: Request):
        if not authorised(request):
            return Response(status_code=403)
        if viewer.root is None:
            return Response(status_code=404)
        name = request.path_params["name"]
        out, reason = await asyncio.to_thread(figures.tikz, viewer.root, name.removesuffix(".svg"))
        headers = {"Content-Security-Policy": "sandbox; script-src 'none'"}
        if out is None:
            return Response(figures.placeholder(reason), media_type="image/svg+xml", headers=headers)
        return FileResponse(out, media_type="image/svg+xml", headers=headers)

    def saved(params):
        from . import export
        if params.get("archive") in ("1", True):
            return export.archived(viewer.need_root(), params.get("round"))
        rv = viewer.need()
        if params.get("round", rv.id) != rv.id:
            raise StaleRevision("The active round changed. Refresh the page.")
        return rv

    def summary(request: Request, b: dict):
        from . import export
        from urllib.parse import quote

        rv = saved(request.query_params)
        name = "scrivmark-" + quote(rv.id)
        if request.query_params.get("format") == "md":
            return Response(export.markdown(rv), media_type="text/plain", headers={
                "Content-Disposition": f'attachment; filename="{name}.md"'})
        return HTMLResponse(export.html(rv), headers={
            "Content-Disposition": f'attachment; filename="{name}.html"',
            "Content-Security-Policy": "sandbox; script-src 'none'"})

    def record_view(request: Request, b: dict):
        from . import response

        q = request.query_params
        try:
            turn = int(q["turn"]) if "turn" in q else None
        except ValueError:
            raise ScrivError("Choose a saved handover.") from None
        return JSONResponse(response.overview(saved(q), turn))

    def extract(request: Request, b: dict):
        from . import response

        if b.get("turn") is not None and type(b["turn"]) is not int:
            raise ScrivError("Choose a saved handover.")
        selected = response.Response(saved(b), b.get("turn"))
        if selected.key != b.get("selection"):
            raise StaleRevision("This is a different version. Open its record again.")
        return JSONResponse(selected.render(b.get("points"), b.get("evidence", []), b.get("pictures"),
                                            compact=b.get("compact") is True))

    def carry(request: Request, b: dict):
        from . import response

        rv = viewer.need()
        if not b.get("rev") or b["rev"] != rv.rev() or rv.id != b.get("round"):
            raise StaleRevision("Open the current round and check placement again.")
        confirmation = b.get("confirmation") if request.url.path.endswith("/carry") else None
        if request.url.path.endswith("/carry") and not confirmation:
            raise ScrivError("Check the placement before creating a thread.")
        return JSONResponse(response.carry(rv, b.get("source"), b.get("thread"), file=b.get("file"),
                                           quote=b.get("quote"), body=b.get("body"), expect=b["rev"],
                                           confirmation=confirmation))

    def close_retry(rows):
        return next((r["id"] for r in rows if r["where"] == "this branch" and r["status"] == "closed"
                     and rounds.retry_step(viewer.root, r["id"]) == "close"), None)

    def handover_review(step, rid):
        if not rid:
            return viewer.need()
        if step != "close" or viewer.current() or rid != close_retry(rounds.list_rounds(viewer.need_root())):
            raise StaleRevision("That interrupted close is no longer available. Check the round again.")
        return review.active(viewer.root, rid)

    def preflight(request: Request, b: dict):
        qp = request.query_params
        step = qp.get("step") or None
        statement = qp.get("statement") if "statement" in qp else None
        push = qp.get("push", "1") not in ("0", "false", "False")
        force = qp.get("force", "0") in ("1", "true", "True")
        rv = handover_review(step, qp.get("round"))
        rev = rv.rev()
        pf = rounds.preflight(viewer.root, rv.id, statement=statement, push=push, force=force, step=step)
        if "preview" in qp:
            from . import exchange, previews

            if not pf.get("confirmation") or qp.get("confirmation") != pf["confirmation"] or rev != pf["rev"]:
                raise StaleRevision("The proposed files, target or options changed. Refresh the preview.")
            data = previews.preview(rv, pf, qp["preview"])
            viewer.remember_versions(data["from"]["commit"], data["to"]["commit"])
            if "source" in qp:
                return JSONResponse({"diff": exchange.source(rv.root, data, qp["source"])})
            return JSONResponse(data)
        return JSONResponse(dict(pf, rev=rev, project=viewer.root.name))

    def manuscript_response(request: Request, data: dict):
        prefix = request.scope.get("root_path", "")
        if prefix:
            html = data["html"]
            for route in ("files", "png", "scrv-tikz"):
                for attr in ('src="', 'href="'):
                    html = html.replace(f"{attr}/{route}/", f"{attr}{prefix}/{route}/")
            data = dict(data, html=html)
        return JSONResponse(data)

    def clean(request: Request, b: dict):
        return manuscript_response(request, viewer.clean())

    def original(request: Request, b: dict):
        data = viewer.original()
        viewer.remember_versions(data.get("base"))
        return manuscript_response(request, data)

    def rounds_info(request: Request, b: dict):
        root = viewer.need_root()
        rv = viewer.current()
        branch = gitutil.current_branch(root)
        has_remote = gitutil.has_remote(root)
        on_github = has_remote and rounds._on_github(root)
        gh = rounds._gh()
        cur_as = None
        if (root / config.AS_FILE).exists():
            try:
                cur_as = json.loads((root / config.AS_FILE).read_text()).get("name")
            except (OSError, ValueError):
                cur_as = None
        default_id = None
        try:
            me_default = config.identity(None)
            default_id = {
                "name": me_default.name,
                "initials": me_default.initials,
                "statement": config.default_statement(me_default),
            }
        except ScrivError:
            pass
        dirty = [p for p in gitutil.dirty_paths(root) if not review.is_managed(p)]
        rows = rounds.list_rounds(root)
        target = rounds.branch_status(root, rv.rec["round"]["author_branch"] if rv else branch)
        tip = target["remote"] if target["state"] == "behind" else target["local"]
        return JSONResponse({
            "branch": branch,
            "branches": rounds.branches(root),
            "branch_status": target,
            "needs_integration": bool(rv and rounds.needs_integration(rv, tip)),
            "closure": rounds.closure_status(root, rv.rec) if rv and rv.status == "closed" else None,
            "rounds": rows,
            "retry_close": close_retry(rows) if not rv else None,
            "current": rv.rec["round"] if rv else None,
            "retry": rounds.retry_step(root, rv.id) if rv else None,
            "mode": viewer.mode(rv),
            "rev": rv.rev() if rv else None,
            "has_remote": has_remote,
            "github": bool(on_github),
            "gh": gh,
            "identity": default_id,
            "acting_as": cur_as,
            "env_as": os.environ.get("SCRIVMARK_AS") or None,
            "dirty": dirty[:10],
            "dirty_count": len(dirty),
        })

    def round_start(request: Request, b: dict):
        root = viewer.need_root()
        author_branch = (b.get("author_branch") or "").strip() or None
        statement = (b.get("statement") or "").strip() or None
        rv = rounds.start(root, author_branch=author_branch, statement=statement)
        return JSONResponse({"round": rv.id, "branch": f"{review.BRANCH_PREFIX}{rv.id}", "status": rv.status})

    def round_open(request: Request, b: dict):
        root = viewer.need_root()
        rid = (b.get("round") or "").strip()
        if not rid:
            raise ScrivError("Name the round to open.")
        claim = bool(b.get("claim"))
        if "as_name" in b:
            name = (b.get("as_name") or "").strip()
            config.acting_as(root, name or None)
            if name:
                claim = True
        return JSONResponse(rounds.open_round(root, rid, claim=claim))

    def confirmation(b):
        if not b.get("confirmation"):
            raise StaleRevision("Preview this action again before confirming.")
        return b["confirmation"]

    def round_return(request: Request, b: dict):
        rv = viewer.need()
        if rv.rev() != b.get("rev"):
            raise StaleRevision("The round changed before you returned it; please review the updated state and try again.")
        push = bool(b.get("push", True))
        stmt = b.get("statement")
        if stmt is not None:
            stmt = str(stmt)
        return JSONResponse(rounds.return_round(viewer.root, push=push, statement=stmt, confirmation=confirmation(b)))

    def round_reconcile(request: Request, b: dict):
        from . import previews

        rv = handover_review("close", b.get("round"))
        if rv.rev() != b.get("rev"):
            raise StaleRevision("Refresh the reconciliation before preparing it.")
        return JSONResponse(previews.prepare_reconciliation(rv, confirmation(b), bool(b.get("push", True)),
                                                            bool(b.get("force", False))))

    def round_recover(request: Request, b: dict):
        return JSONResponse(rounds.recover_round(viewer.need(), b.get("rev")))

    def round_integrate(request: Request, b: dict):
        rv = viewer.need()
        if rv.rev() != b.get("rev"):
            raise StaleRevision("The round changed. Review the author changes again before integrating.")
        return JSONResponse(rounds.integrate_round(viewer.root, confirmation=confirmation(b)))

    def round_respond(request: Request, b: dict):
        rv = viewer.need()
        if rv.rev() != b.get("rev"):
            raise StaleRevision("The round changed before you responded; please review the updated state and try again.")
        push = bool(b.get("push", True))
        return JSONResponse(rounds.respond(viewer.root, push=push, confirmation=confirmation(b)))

    def round_close(request: Request, b: dict):
        rv = handover_review("close", b.get("round"))
        if rv.rev() != b.get("rev"):
            raise StaleRevision("The round changed before you closed it; please review the updated state and try again.")
        force = bool(b.get("force", False))
        push = bool(b.get("push", True))
        return JSONResponse(rounds.close_round(viewer.root, force=force, push=push, round_id=b.get("round"),
                                               confirmation=confirmation(b)))

    def round_abandon(request: Request, b: dict):
        rv = viewer.need()
        if rv.rev() != b.get("rev"):
            raise StaleRevision("The round changed before you abandoned it; please review the updated state and try again.")
        force = bool(b.get("force", False))
        return JSONResponse(rounds.abandon(viewer.root, force=force, confirmation=confirmation(b)))

    def round_request(request: Request, b: dict):
        root = viewer.need_root()
        name = (b.get("reviewer") or "").strip()
        if not name:
            raise ScrivError("Enter the reviewer's name.")
        initials = (b.get("initials") or "").strip() or config.initials_of(name)
        gh_user = (b.get("github") or "").strip() or None
        author_branch = (b.get("author_branch") or "").strip() or None
        rv = rounds.request(root, name, initials, gh_user, author_branch=author_branch)
        return JSONResponse({"round": rv.id, "reviewer": name, "initials": initials, "status": rv.status})

    def round_act_as(request: Request, b: dict):
        root = viewer.need_root()
        if env_as := os.environ.get("SCRIVMARK_AS"):
            raise ScrivError(f"SCRIVMARK_AS={env_as!r} is set in the environment and overrides switching persona here.")
        name = (b.get("name") or "").strip()
        config.acting_as(root, name or None)
        rv = viewer.current()
        if (rv and rv.status == "returned" and rv.rec["round"]["author"] is None
                and not review.other_side(rv.rec, review.me(root))
                and not [p for p in gitutil.dirty_paths(root) if not review.is_managed(p)]):
            rounds.open_round(root, rv.id)
        return JSONResponse({"acting_as": name or None, "me": review.me(root)})

    def round_checkout(request: Request, b: dict):
        root = viewer.need_root()
        branch = (b.get("branch") or "").strip()
        if not branch:
            raise ScrivError("Name the branch to switch to.")
        return JSONResponse(rounds.checkout_branch(root, branch))

    def round_fetch(request: Request, b: dict):
        return JSONResponse(rounds.fetch_round(viewer.need_root()))

    MAX_UPLOAD_BYTES = 10 * 1024 * 1024

    def _check_upload_files(raw) -> list[dict]:
        files = compare.uploads(raw)
        if sum(len(f["text"].encode()) for f in files) > MAX_UPLOAD_BYTES:
            raise ScrivError("Uploaded files exceed the 10 MB limit.")
        return files

    def refs_info(request: Request, b: dict):
        return JSONResponse(compare.list_refs(viewer.need_root()))

    def exchange_view(request: Request, b: dict):
        from . import exchange

        q = request.query_params
        rv = saved(q)
        try:
            turn = int(q["turn"]) if "turn" in q else None
            since = int(q["since"]) if "since" in q else None
        except ValueError:
            raise ScrivError("Handover numbers must be integers.") from None
        if "closure" in q:
            from . import previews
            result = previews.closure(rv, since, q["closure"])
        else:
            result = exchange.read(rv, turn, since)
        viewer.remember_versions(result["from"]["commit"], result["to"]["commit"])
        if "archive" in q and ("placement" in q or "item" in q):
            raise ScrivError("Open a saved version to read it without live placement.")
        if "item" in q:
            return JSONResponse(exchange.focused(rv, result, q["item"]))
        if "placement" in q:
            return JSONResponse(exchange.placement(rv, result, q["placement"]))
        if "source" in q:
            return JSONResponse({"diff": exchange.source(rv.root, result, q["source"])})
        return JSONResponse(result)

    def evidence_view(request: Request, b: dict):
        from . import evidence

        root, ref = viewer.need_root(), b.get("ref")
        if ref is not None:
            with viewer.lock:
                if (root, ref) not in viewer.evidence_refs:
                    raise StaleRevision("Open the comparison again to inspect that version.")
        elif not b.get("key"):
            raise StaleRevision("Reload the manuscript to check the selected evidence.")
        else:
            viewer.check_render(b)
        result = evidence.Library(root, ref).request(b)
        if ref is None:
            viewer.check_render(b)
        return JSONResponse(result)

    def compare_view(request: Request, b: dict):
        root = viewer.need_root()
        kind = b.get("kind") or ("offline" if b.get("files") else "refs")
        if kind == "import":
            plan, _, _ = compare.import_plan(root, _check_upload_files(b.get("files")), b.get("author_branch"),
                                             bool(b.get("into_current")), b.get("source_ref"))
            return JSONResponse(plan)
        if kind == "offline":
            files = _check_upload_files(b.get("files"))
            base = (b.get("base") or "").strip() or compare.WORKTREE
            return JSONResponse(compare.compare_offline(root, files, base_ref=base))
        base = (b.get("base") or "").strip()
        target = (b.get("target") or "").strip() or compare.WORKTREE
        if not base:
            raise ScrivError("Choose a base version to compare from.")
        result = compare.compare_refs(root, base, target)
        viewer.remember_versions(result.get("base_sha"), result.get("target_sha"))
        return JSONResponse(result)

    def compare_import(request: Request, b: dict):
        root = viewer.need_root()
        files = _check_upload_files(b.get("files"))
        into_current = bool(b.get("into_current", False))
        if into_current:
            rv = viewer.need()
            if viewer.mode(rv) == "waiting":
                raise ScrivError("It is the other side's turn in this round, so you cannot import into it.")
            if not b.get("rev") or rv.rev() != b.get("rev"):
                raise StaleRevision("The round changed before the import; please try again.")
        res = compare.import_offline(
            root,
            files,
            author_branch=(b.get("author_branch") or "").strip() or None,
            reviewer_name=(b.get("reviewer") or "").strip() or None,
            reviewer_initials=(b.get("initials") or "").strip() or None,
            statement=(b.get("statement") or "").strip() or None,
            into_current=into_current,
            expect=b.get("rev") if into_current else None,
            source_ref=b.get("source_ref"),
            confirmation=confirmation(b),
        )
        return JSONResponse(res)

    def _need_hub() -> None:
        if not viewer.hub_mode:
            raise ScrivError("Manuscript switching is available in Hub mode (`scrivmark hub`).")

    def identity_get(request: Request, b: dict):
        try:
            me = config.identity(None)
            return JSONResponse({"configured": True, "name": me.name, "initials": me.initials,
                                 "statement": config.default_statement(me), "custom_statement": me.statement})
        except ScrivError as e:
            return JSONResponse({"configured": False, "error": str(e), "name": "", "initials": "", "statement": ""})

    def identity_set(request: Request, b: dict):
        name = (b.get("name") or "").strip()
        if not name:
            raise ScrivError("Enter your name.")
        initials = (b.get("initials") or "").strip() or config.initials_of(name)
        stmt = (b.get("statement") or "").strip() or None
        config.set_identity(name, initials, stmt)
        me = config.identity(None)
        return JSONResponse({"configured": True, "name": me.name, "initials": me.initials,
                             "statement": config.default_statement(me)})

    def projects_list(request: Request, b: dict):
        _need_hub()
        data = hub.list_projects(viewer.root)
        try:
            me = config.identity(None)
            data["identity"] = {"configured": True, "name": me.name, "initials": me.initials,
                                "statement": config.default_statement(me)}
        except ScrivError:
            data["identity"] = {"configured": False, "name": "", "initials": "", "statement": ""}
        return JSONResponse(data)

    def projects_browse(request: Request, b: dict):
        _need_hub()
        return JSONResponse(hub.browse(request.query_params.get("dir") or None))

    def projects_select(request: Request, b: dict):
        _need_hub()
        raw = b.get("path")
        if not raw:
            return JSONResponse({"current": None, "url": "/"})
        repo = hub.resolve_repo(str(raw))
        hub.remember(repo)
        return JSONResponse({"current": str(repo), "url": project_url(repo), "name": repo.name, "initialized": (repo / config.CONFIG).is_file()})

    def projects_detect(request: Request, b: dict):
        _need_hub()
        return JSONResponse({**hub.detect_project(str(viewer.need_root())), "layout_check": "/api/projects/layout"})

    def projects_layout(request: Request, b: dict):
        _need_hub()
        root = viewer.need_root()
        files, bib = b.get("files"), b.get("bibliography")
        if not isinstance(files, list) or not isinstance(bib, list):
            raise ScrivError("Choose manuscript and bibliography files in this repository.")
        ms = config.load_text(root, config.manifest_text(files, bib, None))
        return JSONResponse({"note": render.layout_note(ms)})

    def projects_init(request: Request, b: dict):
        _need_hub()
        files = b.get("files")
        if files is not None and not isinstance(files, list):
            raise ScrivError("files must be a list of relative paths.")
        info = hub.init_project(str(viewer.need_root()), files, b.get("bibliography"),
                                b.get("manifest"), b.get("manifest_rev"))
        return JSONResponse(info)

    def projects_tutorial(request: Request, b: dict):
        _need_hub()
        repo = hub.open_tutorial(fresh=b.get("fresh") is True)
        return JSONResponse({"path": str(repo), "url": project_url(repo), "name": repo.name})

    def projects_forget(request: Request, b: dict):
        _need_hub()
        raw = str(b.get("path") or "").strip()
        if raw:
            hub.forget(raw)
        return JSONResponse({"ok": True})

    def projects_roots(request: Request, b: dict):
        _need_hub()
        roots = b.get("roots")
        if not isinstance(roots, list):
            raise ScrivError("roots must be a list of directory paths.")
        return JSONResponse({"roots": hub.set_roots([str(r) for r in roots if str(r).strip()])})

    def state(request: Request, b: dict):
        return manuscript_response(request, viewer.state())

    async def events(request: Request):
        q: asyncio.Queue = asyncio.Queue()
        if viewer.hub_mode and viewer.root and not viewer.listeners:
            viewer.watcher = asyncio.create_task(viewer.watch())
        viewer.listeners.add(q)
        viewer.wake_watch()

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        msg = await asyncio.wait_for(q.get(), 20)
                        while not q.empty():
                            q.get_nowait()
                        yield f"data: {msg}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                viewer.listeners.discard(q)
                if viewer.hub_mode and not viewer.listeners and viewer.watcher:
                    viewer.watcher.cancel()
                    viewer.watcher = None
                    viewer.cache = viewer.clean_cache = viewer.original_cache = None

        return StreamingResponse(stream(), media_type="text/event-stream")

    async def body_of(request: Request) -> dict:
        return json.loads(await request.body() or b"{}")

    def comment(request: Request, b: dict):
        rv = viewer.need()
        if "exchange" in b:
            from . import exchange
            return JSONResponse(exchange.comment(rv, b["exchange"], b.get("body", ""), b["rev"]))
        viewer.check_render(b)
        anchor = viewer.anchor_from(rv, b)
        t = review.comment(rv, anchor, b["body"], review.who(rv), b.get("rev"))
        return JSONResponse(t)

    def reply(request: Request, b: dict):
        rv = viewer.need()
        return JSONResponse(review.reply(rv, b["thread"], b["body"], review.who(rv), b.get("rev")))

    def message(request: Request, b: dict):
        rv = viewer.need()
        if b.get("delete"):
            return JSONResponse(review.delete_message(rv, b["thread"], b["message"], review.who(rv), b.get("rev")))
        kw = {}
        if "by" in b:
            kw["new_by"] = b["by"]
        if "agent" in b:
            kw["new_agent"] = b["agent"]
        return JSONResponse(review.edit_message(rv, b["thread"], b["message"], b["body"], review.who(rv), b.get("rev"), **kw))

    def attach(request: Request, b: dict):
        from . import links

        rv = viewer.need()
        viewer.check_render(b)
        anchor = viewer.anchor_from(rv, b["origin"]) if b.get("origin") and not b.get("thread") else None
        if b.get("item") is not None and not isinstance(b["item"], dict):
            raise ScrivError("Select the evidence to attach.")
        return JSONResponse(links.attach(rv, b["rev"], item=b.get("item"), tid=b.get("thread"),
                                         anchor=anchor, body=b.get("body", ""), remove=b.get("remove")))

    def linked(request: Request, b: dict):
        from . import links

        rv = saved(b)
        ref = b.get("ref")
        if b.get("saved"):
            from . import outcomes, exchange
            turn = b.get("turn")
            if turn is not None:
                if type(turn) is not int or turn < 1:
                    raise ScrivError("Choose a saved handover.")
                point = exchange.endpoint(rv.rec, turn)
                if point["commit"] != ref:
                    raise StaleRevision("Reopen that handover.")
                rec = outcomes.at(rv, gitutil.rev(rv.root, "HEAD"), point)
                rv = review.Review(rv.root, rec, rv.ms)
            elif rv.status != "closed" or ref != rv.rec["round"].get("closed_source"):
                raise ScrivError("Open the saved record again.")
        if ref:
            with viewer.lock:
                if (rv.root, ref) not in viewer.evidence_refs:
                    raise StaleRevision("Reopen the handover to see this evidence.")
        else:
            viewer.check_render(b)
        thread = review._thread(rv, b.get("thread"))
        link = next((item for item in thread.get("links", []) if item["id"] == b.get("link")), None)
        if not link:
            raise ScrivError("No such evidence on this discussion.")
        return JSONResponse(links.Reader(rv.root).compare(link, ref, images=True))

    def thread_status(request: Request, b: dict):
        rv = viewer.need()
        if b.get("reattach"):
            viewer.check_render(b)
            return JSONResponse(review.reattach(rv, b["thread"], viewer.anchor_from(rv, b), b.get("rev")))
        return JSONResponse(review.set_thread(rv, b["thread"], b["status"], b.get("rev"), review.who(rv)))

    def decide(request: Request, b: dict):
        rv = viewer.need()
        decision = {"accept": "accepted", "reject": "rejected"}[b["decision"]]
        if rv.status == "open":
            if b.get("all"):
                return JSONResponse(review.decide_all_live(rv, decision, review.who(rv), b.get("rev")))
            return JSONResponse(review.decide_live(rv, b["change"], decision, review.who(rv), b.get("rev")))
        if b.get("all"):
            return JSONResponse(review.decide_all(rv, decision, review.who(rv), b.get("rev"), b.get("because")))
        return JSONResponse(review.decide(rv, b["change"], decision, review.who(rv), b.get("rev"), b.get("because")))

    def contest(request: Request, b: dict):
        rv = viewer.need()
        return JSONResponse(review.contest(rv, b["change"], review.who(rv), b.get("because") or "", b.get("rev")))

    def undo(request: Request, b: dict):
        rv = viewer.need()
        if rv.status == "open":
            return JSONResponse(review.undo_live(rv, b["change"], b.get("rev")))
        return JSONResponse(review.undo(rv, b["change"], b.get("rev")))

    def draft_preview(request: Request, b: dict):
        if not b.get("rev"):
            raise StaleRevision("Reload the drafts before previewing them.")
        return JSONResponse(review.draft_plan(viewer.need(), b.get("choices"), b["rev"]))

    def triage(request: Request, b: dict):
        rv = viewer.need()
        if b.get("action") == "drop_all":
            return JSONResponse(review.drop_all(rv, b.get("rev")))
        if b.get("action") == "drop":
            review.triage(rv, b.get("draft"), False, review.who(rv), expect=b["rev"])
            return JSONResponse({})
        if b.get("action") != "apply" or not b.get("confirmation"):
            raise StaleRevision("Preview the selection before applying drafts.")
        return JSONResponse(review.keep_drafts(rv, review.who(rv), b.get("choices"), b["rev"], b["confirmation"]))

    def source_get(request: Request, b: dict):
        root = viewer.need_root()
        rel = request.query_params["file"]
        ms = config.load(root)
        if rel not in ms.sources:
            raise ScrivError(f"{rel} is not a manuscript file")
        first, last = (int(x) for x in request.query_params["lines"].split("-"))
        # one read gives both the text and its revision, so a save in between cannot pair old text with a new revision
        data = (root / rel).read_bytes()
        lines = data.decode().splitlines(keepends=True)
        text = "".join(lines[first - 1 : last]).replace("\r\n", "\n").removesuffix("\n")
        rv = viewer.current()
        return JSONResponse({"file": rel, "first": first, "last": last, "text": text,
                             "file_rev": revision_of({rel: data}), "round": rv.id if rv else None,
                             "context": review.edit_context(rv) if rv else None})

    def source_put(request: Request, b: dict):
        rv = viewer.need()
        if b.get("round") != rv.id or not b.get("context") or not b.get("file_rev"):
            raise StaleRevision("This edit was begun in another round. Your text is still in the box; copy it, "
                                "cancel, and edit again.")
        try:
            review.replace_lines(rv, b["file"], int(b["first"]), int(b["last"]), b["text"], b["file_rev"],
                                 context=b["context"])
        except StaleRevision:
            raise StaleRevision("The file, turn or identity changed while you were editing. Your text is still in the box; "
                                "copy it, cancel, and edit again.") from None
        return JSONResponse({"ok": True})

    def selection(request: Request, b: dict):
        rv = viewer.need()
        sel_path = local_dir(viewer.root, rv.id) / "selection.json"
        if not b.get("text") and not b.get("rendered"):
            atomic_write(sel_path, None)
            return JSONResponse({"ok": True})
        viewer.check_render(b)
        a = viewer.anchor_from(rv, b)
        sel = {"file": a["file"], "lines": [int(x) for x in b["lines"].split("-")], "range": a["range"],
               "exact": a["exact"], "selection": a["selection"], "rendered": a["selection"]["rendered"],
               "file_rev": revision(viewer.root, [a["file"]]),
               "at": record.now()}
        atomic_write(sel_path, json.dumps(sel, indent=2, ensure_ascii=False))
        return JSONResponse(sel)

    def wording(request: Request, b: dict):
        rv = viewer.need()
        if not b.get("key") or not b.get("rev") or b["rev"] != rv.rev():
            raise StaleRevision("Select the passage again on the updated page.")
        viewer.check_render(b)
        return JSONResponse(review.wording_preview(rv, b))

    def suggest(request: Request, b: dict):
        rv = viewer.need()
        viewer.check_render(b)
        return JSONResponse(review.suggest(rv, b))

    def ask(request: Request, b: dict):
        rv = viewer.need()
        viewer.check_render(b)
        return JSONResponse(review.add_ask(rv, viewer.anchor_from(rv, b), b["question"], review.who(rv), b.get("rev")))

    def example(request: Request, b: dict):
        return JSONResponse(review.practice_ask(viewer.need(), b["rev"]))

    def ask_update(request: Request, b: dict):
        rv = viewer.need()
        item = next((a for a in review.asks(rv, include_done=True) if a["id"] == b["ask"]), None)
        if item is None:
            raise ScrivError(f"No ask {b['ask']}")
        if b.get("comment"):
            if item["where"]["state"] != "ok":
                raise Conflict("The passage this ask was about has changed; comment on it afresh.")
            s, e = item["where"]["range"]
            t = review.comment(rv, review.anchor_at(rv, item["anchor"]["file"], s, e), b["comment"], review.who(rv), b.get("rev"))
            review.update_ask(rv, item["id"], done=True)
            return JSONResponse(t)
        if b.get("apply"):
            return JSONResponse(review.apply_ask(rv, item["id"], b.get("rev")))
        return JSONResponse(review.update_ask(rv, item["id"], done=bool(b.get("done")), expect=b.get("rev")))

    async def hub_identity(request: Request):
        if not viewer.hub_mode or not local_host(request):
            return Response(status_code=404)
        return Response(hashlib.sha256(viewer.token.encode()).hexdigest())

    async def stop(request: Request):
        """`scrivmark stop`: the token in a header, never the cookie, so only a
        caller that read viewer.json (not a page in a browser) can stop it."""
        if not (local_host(request) and request.headers.get("x-scrivmark") == viewer.token):
            return JSONResponse({"error": "Not authorised."}, status_code=403)
        if viewer.server:
            viewer.server.should_exit = True
        return JSONResponse({"stopping": True})

    routes = [
        Route("/", index),
        Route("/read", reading),
        Route("/favicon.ico", favicon),
        Route("/static/{name}", static),
        Route("/files/{path:path}", repo_file),
        Route("/png/{path:path}", figure_png),
        Route("/scrv-tikz/{name}", tikz_svg),
        Route("/api/state", guard(state)),
        Route("/api/clean", guard(clean)),
        Route("/api/original", guard(original)),
        Route("/api/exchange", guard(exchange_view)),
        Route("/api/evidence", guard(evidence_view), methods=["POST"]),
        Route("/api/projects", guard(projects_list)),
        Route("/api/projects/browse", guard(projects_browse)),
        Route("/api/projects/select", guard(projects_select, True), methods=["POST"]),
        Route("/api/projects/detect", guard(projects_detect, True), methods=["POST"]),
        Route("/api/projects/layout", guard(projects_layout), methods=["POST"]),
        Route("/api/projects/init", guard(projects_init, True), methods=["POST"]),
        Route("/api/projects/tutorial", guard(projects_tutorial, True), methods=["POST"]),
        Route("/api/projects/forget", guard(projects_forget, True), methods=["POST"]),
        Route("/api/projects/roots", guard(projects_roots, True), methods=["POST"]),
        Route("/api/identity", guard(identity_get)),
        Route("/api/identity", guard(identity_set, True), methods=["POST"]),
        Route("/api/rounds", guard(rounds_info)),
        Route("/api/refs", guard(refs_info)),
        Route("/api/compare", guard(compare_view), methods=["POST"]),
        Route("/api/compare/import", guard(compare_import, True), methods=["POST"]),
        Route("/api/preflight", guard(preflight)),
        Route("/api/summary", guard(summary)),
        Route("/api/record", guard(record_view)),
        Route("/api/extract", guard(extract), methods=["POST"]),
        Route("/api/placement", guard(carry), methods=["POST"]),
        Route("/api/carry", guard(carry, True), methods=["POST"]),
        Route("/api/events", guard(events)),
        Route("/api/round/start", guard(round_start, True), methods=["POST"]),
        Route("/api/round/open", guard(round_open, True), methods=["POST"]),
        Route("/api/round/return", guard(round_return, True), methods=["POST"]),
        Route("/api/round/reconcile", guard(round_reconcile, True), methods=["POST"]),
        Route("/api/round/recover", guard(round_recover, True), methods=["POST"]),
        Route("/api/round/integrate", guard(round_integrate, True), methods=["POST"]),
        Route("/api/round/respond", guard(round_respond, True), methods=["POST"]),
        Route("/api/round/close", guard(round_close, True), methods=["POST"]),
        Route("/api/round/abandon", guard(round_abandon, True), methods=["POST"]),
        Route("/api/round/request", guard(round_request, True), methods=["POST"]),
        Route("/api/round/act-as", guard(round_act_as, True), methods=["POST"]),
        Route("/api/round/checkout", guard(round_checkout, True), methods=["POST"]),
        Route("/api/round/fetch", guard(round_fetch, True), methods=["POST"]),
        Route("/api/source", guard(source_get)),
        Route("/api/source", guard(source_put, True), methods=["POST"]),
        Route("/api/comment", guard(comment, True), methods=["POST"]),
        Route("/api/reply", guard(reply, True), methods=["POST"]),
        Route("/api/thread", guard(thread_status, True), methods=["POST"]),
        Route("/api/attach", guard(attach, True), methods=["POST"]),
        Route("/api/linked", guard(linked), methods=["POST"]),
        Route("/api/message", guard(message, True), methods=["POST"]),
        Route("/api/decide", guard(decide, True), methods=["POST"]),
        Route("/api/contest", guard(contest, True), methods=["POST"]),
        Route("/api/draft/preview", guard(draft_preview), methods=["POST"]),
        Route("/api/draft", guard(triage, True), methods=["POST"]),
        Route("/api/undo", guard(undo, True), methods=["POST"]),
        Route("/api/selection", guard(selection, True), methods=["POST"]),
        Route("/api/wording", guard(wording), methods=["POST"]),
        Route("/api/suggest", guard(suggest, True), methods=["POST"]),
        Route("/api/ask", guard(ask, True), methods=["POST"]),
        Route("/api/ask/example", guard(example, True), methods=["POST"]),
        Route("/api/ask/update", guard(ask_update, True), methods=["POST"]),
        Route("/api/hub-identity", hub_identity),
        Route("/api/stop", stop, methods=["POST"]),
    ]

    @asynccontextmanager
    async def lifespan(app):
        if not viewer.hub_mode:
            viewer.watcher = asyncio.create_task(viewer.watch())
        yield
        if viewer.watcher:
            viewer.watcher.cancel()

    return Starlette(routes=routes, lifespan=lifespan)


DEFAULT_PORT = 8765


def _port_free(port: int) -> bool:
    """Free means nothing is listening and we could bind it. SO_REUSEADDR, as
    uvicorn sets, lets a port still closing a stopped viewer's connections count
    as free."""
    with socket.socket() as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def named_port(asked: int, configured: int | None) -> int:
    """--port, else $PORT (set by launchers such as the desktop apps'), else
    scrivmark.toml's; 0 when none is named."""
    env = os.environ.get("PORT", "")
    return asked or (int(env) if env.isdigit() else 0) or configured or 0


def choose_port(asked: int, configured: int | None) -> int:
    """The named port, else 8765. Only the default moves along to the next free
    port, and says so; a named port that is busy is an error."""
    port = named_port(asked, configured)
    if port:
        if not _port_free(port):
            raise ScrivError(f"Port {port} is in use by another program; free it or name another port with --port.")
        return port
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 40):
        if _port_free(port):
            if port != DEFAULT_PORT:
                print(f"scrivmark: port {DEFAULT_PORT} is in use by another program; using {port}.",
                      file=sys.stderr, flush=True)
            return port
    raise ScrivError("No free port between 8765 and 8804; pass --port.")


def run(root: Path, port: int = 0, open_browser: bool = False) -> bool:
    """Serve until stopped. If this repository's viewer is already running, say
    where and return False instead of starting a second one."""
    ms = config.load(root)
    if existing := running_url(root):
        named = named_port(port, ms.viewer_port)
        held = read_json(viewer_file(root, create=False), {}).get("port")
        if named and named != held:
            raise ScrivError(f"This repository's viewer is already running on port {held}, not {named}: {existing}\n"
                             "Use that address, or stop that viewer first.")
        print(f"scrivmark viewer already running: {existing}", flush=True)
        return False
    port = choose_port(port, ms.viewer_port)
    viewer = Viewer(root, port)
    url = f"http://127.0.0.1:{port}/?t={viewer.token}"
    atomic_write(viewer_file(root), json.dumps({"token": viewer.token, "port": port, "url": url, "pid": os.getpid()}))
    print(f"scrivmark viewer: {url}\n(on this machine, http://localhost:{port} also works)\n"
          "Open it in your browser or the app's browser pane. Ctrl-C stops it.", flush=True)
    if open_browser:
        webbrowser.open(url)
    # The live-update streams never end by themselves, so stopping waits for them only briefly.
    viewer.server = uvicorn.Server(uvicorn.Config(build_app(viewer), host="127.0.0.1", port=port, log_level="warning",
                                                  timeout_graceful_shutdown=1))
    viewer.server.run()
    return True


def stop(root: Path, wait: float = 5.0) -> int:
    """Ask this repository's running viewer to stop, and wait until its port
    is free. Returns the port."""
    import urllib.request

    if running_url(root) is None:
        raise ScrivError("No viewer is running for this repository.")
    saved = read_json(viewer_file(root, create=False), {})
    req = urllib.request.Request(f"http://127.0.0.1:{saved['port']}/api/stop", method="POST", data=b"",
                                 headers={"x-scrivmark": saved["token"]})
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5).close()
    except OSError as e:
        raise ScrivError(f"The viewer on port {saved['port']} did not accept the request to stop ({e}). "
                         f"Stop it with Ctrl-C where it runs, or end process {saved.get('pid')}.") from e
    deadline = time.monotonic() + wait
    while not _port_free(saved["port"]):
        if time.monotonic() > deadline:
            raise ScrivError(f"The viewer on port {saved['port']} is still shutting down; check again shortly.")
        time.sleep(0.1)
    return saved["port"]


def running_url(root: Path) -> str | None:
    """The address of this repository's running viewer, if there is one."""
    saved = read_json(viewer_file(root, create=False), {})
    if not saved.get("port") or _port_free(saved["port"]):
        return None
    try:
        os.kill(saved["pid"], 0)
    except (OSError, KeyError, TypeError):
        return None
    return saved["url"]


def hub_running_url() -> str | None:
    """The address of the running multi-manuscript Hub viewer, if any."""
    from http.client import HTTPConnection, HTTPException

    saved = read_json(hub.hub_file(), {})
    if not saved.get("port") or not saved.get("token"):
        return None
    conn = HTTPConnection("127.0.0.1", saved["port"], timeout=1)
    try:
        os.kill(saved["pid"], 0)
        conn.request("GET", "/api/hub-identity")
        response = conn.getresponse()
        expected = hashlib.sha256(saved["token"].encode()).hexdigest().encode()
        if response.status == 200 and response.read(65) == expected:
            return f"http://127.0.0.1:{saved['port']}/?t={saved['token']}"
    except (OSError, KeyError, TypeError, HTTPException):
        return None
    finally:
        conn.close()
    return None


def run_hub(port: int = 0, open_browser: bool = False, initial_root: Path | None = None) -> bool:
    """Run the lightweight multi-manuscript Hub server on 127.0.0.1."""
    if existing := hub_running_url():
        if initial_root:
            hub.remember(initial_root)
            existing = existing.replace("/?t=", project_url(initial_root) + "?t=")
        print(f"scrivmark hub already running: {existing}", flush=True)
        if open_browser:
            webbrowser.open(existing)
        return False
    port = choose_port(port, None)
    viewer = Viewer(None, port, hub_mode=True)
    if initial_root:
        hub.remember(initial_root)
    url = f"http://127.0.0.1:{port}{project_url(initial_root) if initial_root else '/'}?t={viewer.token}"
    hf = hub.hub_file()
    hf.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(hf, json.dumps({"token": viewer.token, "port": port, "url": url, "pid": os.getpid()}))
    try:
        os.chmod(hf, 0o600)
    except OSError:
        pass
    print(f"scrivmark hub: {url}\n(on this machine, http://localhost:{port} also works)\n"
          "Open it in your browser to browse and switch manuscripts. Ctrl-C stops it.", flush=True)
    if open_browser:
        webbrowser.open(url)
    viewer.server = uvicorn.Server(uvicorn.Config(build_app(viewer), host="127.0.0.1", port=port, log_level="warning",
                                                  timeout_graceful_shutdown=1))
    viewer.server.run()
    return True


def stop_hub(wait: float = 5.0) -> int:
    """Ask the running Hub server to stop, waiting until its port is free."""
    import urllib.request

    if hub_running_url() is None:
        raise ScrivError("No scrivmark hub is running.")
    saved = read_json(hub.hub_file(), {})
    req = urllib.request.Request(f"http://127.0.0.1:{saved['port']}/api/stop", method="POST", data=b"",
                                 headers={"x-scrivmark": saved["token"]})
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5).close()
    except OSError as e:
        raise ScrivError(f"The hub on port {saved['port']} did not accept the request to stop ({e}).") from e
    deadline = time.monotonic() + wait
    while not _port_free(saved["port"]):
        if time.monotonic() > deadline:
            raise ScrivError(f"The hub on port {saved['port']} is still shutting down.")
        time.sleep(0.1)
    return saved["port"]


def ensure_hub(port: int = DEFAULT_PORT, wait: float = 6.0) -> str:
    """Return the URL of the running Hub, spawning it in the background if needed."""
    import subprocess

    if url := hub_running_url():
        return url
    log_dir = Path.home() / ".local" / "state" / "scrivmark"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "hub.log"
    with open(log_file, "ab") as lf:
        subprocess.Popen(
            [sys.executable, "-m", "scrivmark", "hub", "--port", str(port)],
            stdin=subprocess.DEVNULL, stdout=lf, stderr=lf, start_new_session=True,
        )
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if url := hub_running_url():
            return url
        time.sleep(0.15)
    raise ScrivError(f"Could not start scrivmark hub on port {port}; see {log_file}.")
