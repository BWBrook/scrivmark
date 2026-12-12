"""Render selected manuscript versions without checking them out or borrowing live dependencies."""

import base64
import hashlib
import mimetypes
import subprocess
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote, urlsplit

from . import config, figures, gitutil, latex, render
from .config import Manuscript

IMAGE_TYPES = (*figures.SHOWN, ".pdf", ".eps")


@dataclass
class Version:
    ms: Manuscript
    sha: str | None
    files: dict[str, str | None]
    manifest_missing: bool = False

    def materialize(self, dest: Path, coverage: dict, label: str) -> Manuscript:
        dest.mkdir()
        if self.manifest_missing:
            render.issue(coverage, "manifest", f"{label} has no {config.CONFIG}. Using the current file list.",
                         config.CONFIG)
        for rel, text in self.files.items():
            if text is not None:
                path = dest / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            else:
                render.issue(coverage, "missing", f"{label} does not contain {rel}.", rel)
        return replace(self.ms, root=dest,
                       bibliography=[r for r in self.ms.bibliography if self.files.get(r) is not None],
                       csl=self.ms.csl if self.files.get(self.ms.csl) is not None else None)


def version(root: Path, ms: Manuscript | None, sha: str | None,
            files: dict[str, str | None] | None = None, *, selected_manifest: bool = False) -> Version:
    manifest_missing = False
    if sha and not selected_manifest:
        text = gitutil.show(root, sha, config.CONFIG)
        if text is None:
            manifest_missing = True
        else:
            ms = config.load_text(root, text, snapshot=True)
    if ms is None:
        # Legacy revisions predating scrivmark.toml use the disclosed fallback.
        ms = config.load(root)

    def read(path):
        if files is not None and path in files:
            return files[path]
        if sha:
            return gitutil.show(root, sha, path)
        return (root / path).read_text() if (root / path).is_file() else None

    sources = {path: read(path) for path in ms.files}
    ms = render.dependencies(ms, sources[ms.files[0]], snapshot=sha is not None)
    for path in ms.bibliography + ([ms.csl] if ms.csl else []):
        sources[path] = read(path)
    return Version(ms, sha, sources, manifest_missing)


def original(root: Path, ms: Manuscript, base: str, *, coverage: dict) -> tuple[str, str]:
    return preview(version(root, ms, base), coverage=coverage)


def changed_images(before: Version, after: Version) -> set[str]:
    if before.sha == after.sha:
        return set()
    refs = [r for r in (before.sha, after.sha) if r]
    changed = gitutil.git(after.ms.root, "diff", "--no-renames", "--name-only", "-z", *refs, "--")
    return {p for p in changed.split("\0") if Path(p).suffix.lower() in IMAGE_TYPES}


def _uri(image: Path) -> str:
    kind = mimetypes.guess_type(image.name)[0]
    if not kind or not kind.startswith("image/"):
        raise ValueError("Unknown image format")
    return f"data:{kind};base64," + base64.b64encode(image.read_bytes()).decode("ascii")


def preview(target: Version, previous: Version | None = None, *, coverage: dict,
            changed: set[str] | None = None) -> tuple[str, str]:
    with TemporaryDirectory() as tmp:
        ms = target.materialize(Path(tmp) / "target", coverage, "Selected version")
        before = previous.materialize(Path(tmp) / "before", coverage, "Earlier version") if previous else None
        changes = {}
        if previous:
            changes = {rel: previous.files.get(rel) or "" for rel in ms.files
                       if target.files.get(rel) != previous.files.get(rel)}

        image_diffs = {}

        def figure_diff(rel: str):
            pair, record = [], {"file": rel}
            for key, label, side, src in (("base", "Earlier", before, previous), ("new", "Selected", ms, target)):
                image, _, error = _image(side, src, "/files/" + quote(rel))
                raw = side.root / rel
                record[key] = ("SHA-256 " + hashlib.sha256(raw.read_bytes()).hexdigest()
                               if raw.is_file() else "(missing)")
                body = f'<img src="{_uri(image)}" alt="{escape(rel)}">' if image else escape(error)
                pair.append(f"<figure><figcaption>{label}</figcaption>{body}</figure>")
            coverage.setdefault("figures_changed", []).append(record)
            image_diffs[rel] = "".join(pair)

        def embed(url: str, old: bool) -> tuple[str, str]:
            try:
                if url.startswith("/scrv-tikz/"):
                    image, error = figures.tikz(ms.root, Path(url).stem)
                else:
                    side, src = (before, previous) if old and before else (ms, target)
                    image, rel, error = _image(side, src, url)
                    if changed and rel in changed and rel not in image_diffs:
                        figure_diff(rel)
                if image is not None:
                    return _uri(image), ""
            except (OSError, ValueError, subprocess.TimeoutExpired):
                error = "Could not render figure"
            return "", error or "Unknown image format"

        html, warnings = render.render(ms.root, ms, old_overrides=changes, coverage=coverage, previous=before, embed=embed)
        for rel, markup in image_diffs.items():
            html += f'<details open class="scrv-file-diff"><summary>Changed figure — {escape(rel)}</summary>{markup}</details>'
        return html, warnings


def _image(ms: Manuscript, src: Version, url: str) -> tuple[Path | None, str, str]:
    path = unquote(urlsplit(url).path)
    if path.startswith("/png/"):
        rel = path[5:].removesuffix(".png")
    elif path.startswith("/files/"):
        rel = path[7:]
    else:
        return None, "", "External image was not embedded"
    paths = latex.graphics_paths(ms.root, ms.files)
    candidates = [rel]
    for doc, directory in paths:
        if doc == "." or rel.startswith(doc + "/"):
            candidates.append(directory + "/" + (rel if doc == "." else rel[len(doc) + 1:]))
    for name in candidates:
        for ext in ("",) if Path(name).suffix else figures.CANDIDATES:
            file = Path(name + ext)
            if (file.is_absolute() or ".." in file.parts or set(file.parts) & set(config.RESERVED)
                    or file.suffix.lower() not in IMAGE_TYPES):
                continue
            dest = ms.root / file
            if dest.exists():
                break
            if src.sha:
                data = gitutil.show_bytes(src.ms.root, src.sha, file.as_posix())
            else:
                p = figures.resolve(src.ms.root, file.as_posix())
                data = p.read_bytes() if p else None
            if data is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                break
    located = figures.locate(ms.root, rel, paths)
    image = figures.resolve(ms.root, located)
    if image and image.suffix.lower() in IMAGE_TYPES:
        return figures.png(ms.root, located), str(image.relative_to(ms.root.resolve())), f"Could not convert figure ({rel})"
    return None, rel, f"Figure unavailable in this version ({rel})"
