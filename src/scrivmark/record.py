import json
import secrets
from datetime import datetime
from pathlib import Path

import jsonschema

from .errors import ScrivError
from .state import atomic_write

REVIEWS = "reviews"

_person = {
    "type": "object",
    "required": ["name", "initials"],
    "properties": {"name": {"type": "string"}, "initials": {"type": "string"}},
}
_range = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}

_sha = {"type": "string", "pattern": "^[0-9a-f]{40}([0-9a-f]{24})?$"}
_file = {"type": "string", "minLength": 1, "maxLength": 1024}
_link = {
    "type": "object", "additionalProperties": False,
    "required": ["id", "kind", "file", "line", "end", "identifier", "revision", "object", "blob", "label", "by", "at"],
    "properties": {
        "id": {"type": "string", "pattern": "^l-[a-f0-9]{8}$"},
        "kind": {"enum": ["passage", "table", "figure", "reference", "equation"]},
        "file": _file, "identifier": {"type": "string", "maxLength": 256},
        "line": {"type": "integer", "minimum": 1}, "end": {"type": "integer", "minimum": 1},
        "revision": {"anyOf": [{"const": "working"}, _sha]},
        "object": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        "blob": _sha, "asset": _file, "asset_blob": _sha,
        "label": {"type": "string", "maxLength": 160},
        "anchor": {"type": "object", "additionalProperties": False,
                   "required": ["exact", "prefix", "suffix", "range"],
                   "properties": {"exact": {"type": "string", "minLength": 1, "maxLength": 480},
                                  "range": _range, "prefix": {"type": "string", "maxLength": 32},
                                  "suffix": {"type": "string", "maxLength": 32}}},
        "by": {"type": "string"}, "at": {"type": "string"}, "agent": {"type": "string"},
    },
}

SCHEMA = {
    "type": "object",
    "required": ["scrivmark", "round", "changes", "threads"],
    "properties": {
        "scrivmark": {"const": 1},
        "round": {
            "type": "object",
            "required": ["id", "reviewer", "author_branch", "base", "status", "statement"],
            "properties": {
                "id": {"type": "string"},
                "reviewer": _person,
                "author": {"anyOf": [_person, {"type": "null"}]},
                "author_branch": {"type": "string"},
                "base": {"type": "string"},
                "returned": {"type": ["string", "null"]},
                "returned_at": {"type": "string"},
                "integrated": {"type": ["string", "null"]},
                "closed": {"type": ["string", "null"]},
                "closed_source": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
                "status": {"enum": ["open", "returned", "responded", "closed"]},
                "responded_at": {"type": "string"},
                "handovers": {"type": "array", "items": {
                    "type": "object", "required": ["to", "at"],
                    "properties": {"to": {"enum": ["author", "reviewer"]}, "at": {"type": "string"},
                                   "by": {"type": "string"}, "agent": {"type": "string"},
                                   "commit": {"type": "string"}}}},
                "statement": {"type": "string"},
                "forced": {"type": "boolean"},
            },
        },
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "type", "file", "base", "reviewer", "decision"],
                "properties": {
                    "id": {"type": "string"},
                    "type": {"enum": ["text", "block", "move", "file"]},
                    "file": {"type": "string"},
                    "old_file": {"type": ["string", "null"]},
                    "status": {"type": "string"},
                    "base": {"type": "string"},
                    "reviewer": {"type": "string"},
                    "r_range": {"anyOf": [_range, {"type": "null"}]},
                    "b_range": _range,
                    "from": {"type": "object", "required": ["r_range", "reviewer"],
                             "properties": {"r_range": _range, "reviewer": {"type": "string"}}},
                    "to": {"type": "object", "required": ["b_range", "base"],
                           "properties": {"b_range": _range, "base": {"type": "string"}}},
                    "decision": {"enum": [None, "accepted", "rejected", "superseded"]},
                    "by": {"type": ["string", "null"]},
                    "at": {"type": ["string", "null"]},
                    "because": {"type": "string"},
                    "agent": {"type": "string"},
                    "invalidated": {"type": "array", "items": {
                        "type": "object", "required": ["integrated", "was"],
                        "properties": {"integrated": {"type": "string"}, "was": {"type":"object"}}}},
                    "contested": {"type": "array", "items": {
                        "type": "object", "required": ["by", "at", "because", "was"],
                        "properties": {"by": {"type": "string"}, "at": {"type": "string"},
                                       "because": {"type": "string"}, "was": {"type": "object"},
                                       "agent": {"type": "string"}}}},
                },
            },
        },
        "threads": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "status", "anchor", "messages"],
                "properties": {
                    "id": {"type": "string"},
                    "status": {"enum": ["open", "resolved"]},
                    "links": {"type": "array", "maxItems": 16, "items": _link},
                    "carried_from": {"type": "object", "additionalProperties": False,
                                     "required": ["round", "thread", "revision"],
                                     "properties": {"round": {"type": "string", "minLength": 1, "maxLength": 255},
                                                    "thread": {"type": "string", "pattern": "^t-[a-f0-9]{8}$"},
                                                    "revision": _sha}},
                    "resolved_by": {"type": "object", "required": ["by", "at"],
                                    "properties": {"by": {"type": "string"}, "at": {"type": "string"},
                                                   "agent": {"type": "string"}}},
                    "anchor": {
                        "type": "object",
                        "required": ["file", "rev", "range", "exact", "prefix", "suffix"],
                        "properties": {
                            "file": {"type": "string"},
                            "rev": {"type": "string"},
                            "range": _range,
                            "exact": {"type": "string"},
                            "prefix": {"type": "string"},
                            "suffix": {"type": "string"},
                        },
                    },
                    "messages": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "required": ["id", "by", "at", "body"],
                            "properties": {
                                "id": {"type": "string"},
                                "by": {"type": "string"},
                                "owner": {"type": "string"},
                                "at": {"type": "string"},
                                "body": {"type": "string"},
                                "imported_at": {"type": "string"},
                                "edited_at": {"type": "string"},
                                "agent": {"type": "string"},
                                "drafted_by": {"type": "string"},
                                "draft_history": {"type": "array", "items": {"type": "object", "properties": {
                    "body": {"type": "string"}, "wording": {"type": ["string", "null"]}, "at": {"type": "string"},
                    "by": {"type": "string"}}}},
                            },
                        },
                    },
                },
            },
        },
        "drafted_edits": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["by", "file", "was", "wording", "at"],
                "properties": {"by": {"type": "string"}, "file": {"type": "string"}, "was": {"type": "string"},
                               "wording": {"type": "string"}, "at": {"type": "string"},
                               "history": {"type": "array", "items": {"type": "object", "properties": {
                    "body": {"type": "string"}, "wording": {"type": ["string", "null"]}, "at": {"type": "string"},
                    "by": {"type": "string"}}}}},
            },
        },
        "asks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "anchor", "question", "answer", "at"],
                "properties": {
                    "id": {"type": "string"},
                    "anchor": {"type": "object", "required": ["file", "exact"]},
                    "question": {"type": "string"},
                    "by": {"type": ["string", "null"]},
                    "answer": {"type": "string"},
                    "answered_by": {"type": ["string", "null"]},
                    "wording": {"type": ["string", "null"]},
                    "applied": {"type": ["string", "null"]},
                    "done": {"type": "boolean"},
                },
            },
        },
    },
}


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def relative_path(round_id: str) -> str:
    if not isinstance(round_id, str) or round_id in ("", ".", "..") or Path(round_id).name != round_id or "\0" in round_id:
        raise ScrivError("Choose a round ID from this project's review history.")
    return f"{REVIEWS}/{round_id}.json"


def path(root: Path, round_id: str) -> Path:
    target = root / relative_path(round_id)
    if target.is_symlink() or target.parent.is_symlink():
        raise ScrivError("A review record must be a regular file in this repository.")
    return target


_validator = jsonschema.validators.validator_for(SCHEMA)(SCHEMA)


def validate(rec: dict) -> dict:
    if isinstance(rec, dict) and "scrivmark" in rec and rec["scrivmark"] != 1:
        raise ScrivError("Unsupported review record version. Use a compatible Scrivmark version before editing.")
    try:
        _validator.validate(rec)
    except jsonschema.ValidationError as e:
        raise ScrivError(f"Review record is invalid: {e.message} at {list(e.absolute_path)}") from e
    rnd = rec["round"]
    versions = {rnd.get(k) for k in ("base", "returned", "closed_source")} | {
        h.get("commit") for h in rnd.get("handovers", [])}
    if rnd["status"] != "closed":
        versions.add("working")
    for thread in rec["threads"]:
        seen = set()
        for link in thread.get("links", []):
            for field in ("file", "asset"):
                if field not in link:
                    continue
                name = link[field]
                p = Path(name)
                if (p.is_absolute() or p.as_posix() != name or name == "." or "\0" in name
                        or set(p.parts) & {"..", ".git", ".scrivmark", REVIEWS}):
                    raise ScrivError("An evidence link must name a repository-relative source.")
            if (link["revision"] not in versions or link["end"] < link["line"] or link["id"] in seen or ("asset" in link) != ("asset_blob" in link)
                    or (link["kind"] == "passage") != ("anchor" in link)):
                raise ScrivError("Invalid or duplicate evidence link. Check the source location and identity.")
            seen.add(link["id"])
    return rec


def load(root: Path, round_id: str) -> dict:
    p = path(root, round_id)
    if not p.exists():
        raise ScrivError(f"No review record {p.relative_to(root)}")
    rec = validate(json.loads(p.read_text()))
    if rec["round"]["id"] != round_id:
        raise ScrivError("The round ID does not match the selected record.")
    return rec


def save(root: Path, rec: dict) -> None:
    atomic_write(path(root, rec["round"]["id"]), dumps(rec))


def dumps(rec: dict) -> str:
    return json.dumps(validate(rec), indent=2, ensure_ascii=False) + "\n"


def blank(round_id: str, reviewer: dict, author_branch: str, base: str, statement: str) -> dict:
    return {
        "scrivmark": 1,
        "round": {
            "id": round_id,
            "reviewer": reviewer,
            "author": None,
            "author_branch": author_branch,
            "base": base,
            "returned": None,
            "integrated": None,
            "closed": None,
            "status": "open",
            "statement": statement,
        },
        "changes": [],
        "threads": [],
    }
