"""Read a proposed handover or a verified closure through the exchange engine."""
from copy import deepcopy

from . import exchange, gitutil, links, outcomes, review, rounds
from .errors import ScrivError, StaleRevision


def choices(pf: dict) -> list[dict]:
    step = pf.get("transition")
    if pf.get("reconciliation") and pf.get("resumed") and not pf.get("pending_write"):
        return [{"scope":"reconcile", "label":"Preview a separate reconciliation"}]
    if not step or pf.get("resumed") or step == "abandon":
        return []
    actions = []
    if step != "integrate":
        if pf["needs_integration"] and step != "return":
            label = "Work since receipt"
        elif step == "close":
            label = "Since the response" if pf["status"] == "responded" else "Preview author reply"
        else:
            label = "See what they’ll receive"
        actions.append({"scope": "outgoing", "label": label})
    if pf["needs_integration"] and step in ("respond", "integrate", "close"):
        actions.append({"scope": "incoming", "label": "Inspect incoming author changes"})
    if pf["candidate_tree"] and step == "close":
        actions.append({"scope": "candidate", "label": f"Preview merge into {pf['target_branch']}"})
    return actions


def _proposed(rv: review.Review, pf: dict) -> dict:
    """Prepare a private copy. Only the actual transition records a time, commit and receipt."""
    rec = deepcopy(rv.rec)
    proposed = review.Review(rv.root, rec, rv.ms)
    rnd = rec["round"]
    if pf["status"] == "open":
        rnd.update(returned=pf["tree"], statement=pf["statement"])
        rec["changes"] = review.catalogue(rv.root, rv.ms, rnd["base"], pf["tree"])
    if pf["transition"] == "close":
        for c, live in zip(rec["changes"], review.changes(proposed)):
            if c["decision"] is None and live["state"] == "superseded":
                c["decision"] = "superseded"
    links.seal(rec, rv.root, pf["tree"])
    review.rebase_anchors(proposed, pf["tree"], snapshots_only=pf["status"] != "open")
    rec["asks"] = pf["asks"]
    return rec


def _explain(rv: review.Review, result: dict, rec: dict, tip: str) -> None:
    try:
        previous = outcomes.at(rv, tip, result["from"])
        outcomes.explain(rv, result, previous, rec)
    except (ScrivError, ValueError, KeyError, IndexError, TypeError) as e:
        result.update(decisions=[], threads=[], answers=[])
        for item in result["items"]:
            item.update(decisions=[], threads=[])
            item.pop("restoration", None)
        result["coverage"]["issues"].append(f"Historical decisions unavailable. {e}")
        result["coverage"]["decisions"] = "unavailable"
    else:
        result["coverage"]["decisions"] = "proposed" if result.get("preview") else "paired"


def preview(rv: review.Review, pf: dict, scope: str) -> dict:
    option = next((p for p in choices(pf) if p["scope"] == scope), None)
    if not option:
        raise ScrivError("That comparison is unavailable. Refresh the transition preview.")
    if rv.id != pf["round"] or rv.rev() != pf["rev"]:
        raise StaleRevision("The paper changed. Refresh the preview.")
    if scope == "reconcile":
        return reconcile_preview(rv, pf)
    end = {"commit": pf["tree"], "turn": None, "tree": True}
    if scope == "incoming":
        start = {"commit": pf["integrated_commit"], "turn": None}
        end = {"commit": pf["target_commit"], "turn": None}
        title = "Incoming author changes"
    elif scope == "candidate":
        start = {"commit": pf["target_commit"], "turn": None}
        end["commit"] = pf["candidate_tree"]
        title = f"Proposed merge into {pf['target_branch']}"
    else:
        start = exchange.endpoint(rv.rec, pf["last_turn"])
        end["recipient"] = pf["recipient"]
        title = ("Work since receipt" if pf["needs_integration"] and pf["transition"] != "return"
                 else "Changes since the last handover" if pf["transition"] == "close"
                 else "What the reviewer will receive" if pf["recipient"] == "reviewer"
                 else "What the authors will receive")
    result = exchange.between(rv.root, rv.id, start, end)
    result.update(scope=scope, preview=True, title=title, turns=pf["last_turn"])
    if scope == "outgoing":
        _explain(rv, result, _proposed(rv, pf), pf["head"])
    if rv.rev() != pf["rev"]:
        raise StaleRevision("The paper changed while preparing the comparison. Refresh the preview.")
    return result


def closure(rv: review.Review, since: int | None = None, scope: str = "closed") -> dict:
    """A sealed round, separately from a differing merge or later edits on the target."""
    evidence = rounds.closure_status(rv.root, rv.rec)
    if not evidence["closed_commit"]:
        raise ScrivError("Closure source unverified. Fetch the complete history. Older rounds may lack a closure source.")
    n = len(review.handovers(rv.rec))
    start = exchange.endpoint(rv.rec, (n if n % 2 else n-1) if since is None else since)
    end = {"commit": evidence["closed_source"], "record": evidence["closed_commit"], "turn": None}
    title = "At closure"
    if scope in ("merge", "later"):
        if not evidence["merge_commit"]:
            raise ScrivError("No verified merge yet.")
        start = {"commit": evidence["closed_source" if scope == "merge" else "merge_commit"], "turn": None}
        end = {"commit": evidence["merge_commit" if scope == "merge" else "target_tip"], "turn": None}
        title = "Actual merge" if scope == "merge" else "Later changes"
    elif scope != "closed":
        raise ScrivError("Choose closed, merge or later.")
    if not gitutil.ok(rv.root, "merge-base", "--is-ancestor", start["commit"], end["commit"]):
        raise ScrivError("Fetch the complete history for this comparison.")
    result = exchange.between(rv.root, rv.id, start, end)
    result.update(closure=evidence, scope=scope, title=title, turns=n)
    if scope == "closed":
        _explain(rv, result, rv.rec, evidence["closed_commit"])
    return result


def reconcile_preview(rv: review.Review, pf: dict) -> dict:
    """Inspect a prospective merge on a separate branch. Never edit the sealed handover."""
    if not pf.get("resumed") or not pf.get("reconciliation") or pf.get("pending_write"):
        raise ScrivError("There is no interrupted closure requiring reconciliation.")
    receipt = rounds._verified_receipt(rv)
    target = pf["reconciliation"]["target"]
    sealed = receipt["commit"]
    if rounds._contains(rv.root, target, sealed):
        raise ScrivError("The target already contains the sealed review. Inspect that branch before retrying close.")
    parent = receipt.get("merged", sealed)
    if (not rounds._contains(rv.root, parent, sealed)
            or gitutil.git(rv.root, "rev-parse", f"{parent}^{{tree}}").strip() != receipt["tree"]):
        raise ScrivError("Check the local merge before reconciling.")
    try:
        tree = exchange._raw(rv.root, "merge-tree", "--write-tree", target, parent).decode().strip()
    except ScrivError:
        raise ScrivError("Git cannot combine these versions cleanly. Resolve conflicts on a separate branch. "
                         "The sealed review and the author branch are unchanged.") from None
    if not exchange.OID.fullmatch(tree) or gitutil.show(rv.root, tree, rv.record_rel) != gitutil.show(
            rv.root, sealed, rv.record_rel):
        raise ScrivError("A reconciliation must leave the sealed record intact. Inspect both versions.")
    result = exchange.between(rv.root, rv.id, {"commit":target, "turn":None},
                              {"commit":tree, "tree":True, "turn":None})
    if any(f["file"].startswith(".scrivmark/") for f in result["files"]):
        raise ScrivError("Private files cannot enter the reconciled branch.")
    branch = f"reconcile/{sealed[:12]}-{target[:12]}"
    key = exchange.digest(pf["confirmation"], tree, parent, target, branch)
    result.update(title="Separate reconciliation", preview=True, scope="reconcile",
                  branch=branch, confirmation=key, parent=parent, target_branch=pf["target_branch"])
    return result


def prepare_reconciliation(rv: review.Review, confirmation: str, push: bool = True, force: bool = False) -> dict:
    """Create one local Git ref. Review and publication of that ref are separate."""
    from .state import transaction

    if not confirmation:
        raise ScrivError("Preview with `scrivmark reconcile --dry-run` and confirm that exact comparison.")
    root = rv.root
    with transaction(root):
        if push and gitutil.has_remote(root):
            gitutil.git(root, "fetch", "-q", "origin")
        pf = rounds.preflight(root, rv.id, step="close", push=push, force=force)
        plan = reconcile_preview(review.active(root, rv.id), pf)
        if plan["confirmation"] != confirmation:
            raise StaleRevision("The target or reviewed files changed. Inspect the reconciliation again.")
        target, parent, tree = plan["from"]["commit"], plan["parent"], plan["to"]["commit"]
        ref = "refs/heads/" + plan["branch"]
        if gitutil.ok(root, "show-ref", "--verify", "--quiet", ref):
            commit = gitutil.rev(root, ref)
            if (gitutil.git(root, "show", "-s", "--format=%P %T", commit).strip()
                    != f"{target} {parent} {tree}"):
                raise ScrivError("The reconciliation branch already exists with other work. Inspect it in Git.")
        else:
            commit = gitutil.git(root, "commit-tree", tree, "-p", target, "-p", parent,
                                 "-m", f"Reconcile closed review {rv.id} with {pf['target_branch']}").strip()
            gitutil.git(root, "update-ref", ref, commit, "0" * len(commit))
    return {"round":rv.id, "branch":plan["branch"], "commit":commit, "target":plan["target_branch"],
            "pushed":False, "message":f"Review {plan['branch']} locally. Merge that branch into {pf['target_branch']} "
            "through the project’s normal process, then retry close. The sealed review is unchanged."}
