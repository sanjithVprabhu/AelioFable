"""Versioned family definitions and auditable primary-family assignment.

Assignment priority (highest first): explicit application label, operator
assignment, versioned deterministic rule, semantic suggestion; otherwise the
task is `unclassified`. Assignment uses only information available at task
entry (the application label, the entry objective/metadata), never the path
taken or the eventual outcome. A task has exactly one non-superseded primary
assignment; optional tags never count as primary membership.
"""
from __future__ import annotations

import re

from .catalog import dumps, loads, new_id, now_ns

METHOD_PRIORITY = {"app_label": 4, "operator": 3, "rule": 2, "semantic": 1, "unclassified": 0}

SEED = [
    {"family_id": "product_recommendation", "name": "Product recommendation",
     "objective": "Recommend in-stock catalog products that satisfy the customer's explicit "
                  "category, budget and feature constraints, or honestly report no match.",
     "inclusion": "Requests to suggest, compare or pick products to buy.",
     "exclusion": "Order tracking, refunds, account questions; multi-objective requests stay "
                  "unclassified until split.",
     "completion_criteria": ["recommended products exist in the catalog snapshot",
                             "respect explicit category, budget and feature constraints",
                             "recommended products are available",
                             "displayed claims match catalog facts",
                             "a correct no-match answer passes",
                             "a clarification is a waiting state, not a finished success"],
     "starting_conditions": {"budget_known": "boolean", "category_known": "boolean",
                             "preferences_available": "boolean", "catalog_version": "string",
                             "locale": "string"},
     "examples": ["noise cancelling headphones under $200",
                  "a lightweight laptop under 1200 dollars"],
     "rules": {"keywords": ["recommend", "suggest", "looking for", "headphones", "laptop",
                            "shoes", "backpack", "coffee"]},
     "evaluator": "recommendation_correctness_v1"},
    {"family_id": "order_status", "name": "Order status",
     "objective": "Tell the customer the current status of a specific order.",
     "inclusion": "Where-is-my-order and shipping status questions naming or implying an order.",
     "exclusion": "Refund or return requests.",
     "completion_criteria": ["the status reported matches the order system"],
     "starting_conditions": {"order_id_known": "boolean"},
     "examples": ["where is my order ord_1001?"],
     "rules": {"keywords": ["order status", "where is my order", "tracking"]},
     "evaluator": None},
    {"family_id": "refund_eligibility", "name": "Refund eligibility",
     "objective": "Decide whether an order may be refunded and, if eligible and requested, "
                  "issue exactly one refund.",
     "inclusion": "Refund and return-for-money requests.",
     "exclusion": "Status-only questions.",
     "completion_criteria": ["eligibility checked for the same order before any refund",
                             "at most one refund per order and task"],
     "starting_conditions": {"order_id_known": "boolean"},
     "examples": ["I want a refund for ord_1002"],
     "rules": {"keywords": ["refund", "money back", "return"]},
     "evaluator": None},
]


def seed(catalog) -> int:
    n = 0
    with catalog.tx() as c:
        for f in SEED:
            if c.execute("SELECT 1 FROM family_heads WHERE family_id=?",
                         (f["family_id"],)).fetchone():
                continue
            _insert(c, f, 1, "seed")
            c.execute("INSERT INTO family_heads VALUES (?,?,?,0)", (f["family_id"], 1, 1))
            catalog.audit(c, "family.seed", "family", f["family_id"], after={"version": 1})
            n += 1
    return n


def _insert(c, f: dict, version: int, actor: str) -> None:
    c.execute("INSERT INTO families VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (f["family_id"], version, f["name"], f["objective"], f.get("inclusion", ""),
               f.get("exclusion", ""), dumps(f.get("completion_criteria", [])),
               dumps(f.get("starting_conditions", {})), dumps(f.get("examples", [])),
               dumps(f.get("rules", {})), f.get("evaluator"), now_ns(), actor))


def get(catalog, family_id: str, version: int | None = None) -> dict | None:
    if version is None:
        h = catalog.q1("SELECT version, revision, archived FROM family_heads WHERE family_id=?",
                       (family_id,))
        if not h:
            return None
        version, revision = h["version"], h["revision"]
    else:
        h = catalog.q1("SELECT revision FROM family_heads WHERE family_id=?", (family_id,))
        revision = h["revision"] if h else None
    r = catalog.q1("SELECT * FROM families WHERE family_id=? AND version=?", (family_id, version))
    if not r:
        return None
    return {"family_id": r["family_id"], "version": r["version"], "revision": revision,
            "name": r["name"], "objective": r["objective"], "inclusion": r["inclusion"],
            "exclusion": r["exclusion"], "completion_criteria": loads(r["completion_criteria"]),
            "starting_conditions": loads(r["starting_conditions"]),
            "examples": loads(r["examples"]), "rules": loads(r["rules"]),
            "evaluator": r["evaluator"], "created_ns": r["created_ns"],
            "created_by": r["created_by"]}


def versions(catalog, family_id: str) -> list[dict]:
    return [{"version": r["version"], "created_ns": r["created_ns"],
             "created_by": r["created_by"], "name": r["name"]}
            for r in catalog.q("SELECT version, created_ns, created_by, name FROM families "
                               "WHERE family_id=? ORDER BY version DESC", (family_id,))]


def create(catalog, f: dict, request_id=None) -> dict:
    fid = f["family_id"]
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,48}", fid or ""):
        raise ValueError("family_id: lowercase letters, digits and underscores (3-49 chars)")
    with catalog.tx() as c:
        if c.execute("SELECT 1 FROM family_heads WHERE family_id=?", (fid,)).fetchone():
            raise FileExistsError(fid)
        _insert(c, f, 1, "workspace-operator")
        c.execute("INSERT INTO family_heads VALUES (?,?,?,0)", (fid, 1, 1))
        aid = catalog.audit(c, "family.create", "family", fid, after={"version": 1},
                            request_id=request_id)
    return {"family": get(catalog, fid), "audit_id": aid}


def update(catalog, family_id: str, changes: dict, expected_revision: int,
           request_id=None) -> dict:
    """Edits create an immutable new version; old snapshots keep referencing the old one."""
    with catalog.tx() as c:
        h = c.execute("SELECT version, revision FROM family_heads WHERE family_id=?",
                      (family_id,)).fetchone()
        if not h:
            raise KeyError(family_id)
        if h["revision"] != expected_revision:
            raise RevisionConflict(h["revision"])
        cur = get(catalog, family_id)
        new = {**cur, **{k: v for k, v in changes.items() if k in (
            "name", "objective", "inclusion", "exclusion", "completion_criteria",
            "starting_conditions", "examples", "rules", "evaluator")}}
        v = h["version"] + 1
        _insert(c, new, v, "workspace-operator")
        c.execute("UPDATE family_heads SET version=?, revision=revision+1 WHERE family_id=?",
                  (v, family_id))
        aid = catalog.audit(c, "family.update", "family", family_id,
                            before={"version": h["version"]}, after={"version": v},
                            request_id=request_id)
    return {"family": get(catalog, family_id), "audit_id": aid}


class RevisionConflict(Exception):
    def __init__(self, current: int):
        super().__init__(f"revision conflict; current revision is {current}")
        self.current = current


def current_assignment(c, task_id: str):
    return c.execute("SELECT * FROM family_assignments WHERE task_id=? AND superseded_by IS NULL "
                     "AND primary_member=1", (task_id,)).fetchone()


def assign(c, catalog, task_id: str, family_id: str | None, method: str, evidence: dict,
           review_state: str = "accepted", request_id=None) -> str | None:
    """Assign a primary family if `method` outranks the current assignment."""
    cur = current_assignment(c, task_id)
    if cur is not None:
        if METHOD_PRIORITY[cur["method"]] > METHOD_PRIORITY[method]:
            return None
        if cur["method"] == method and cur["family_id"] == family_id and method != "operator":
            return None
    version = None
    if family_id:
        h = c.execute("SELECT version FROM family_heads WHERE family_id=?",
                      (family_id,)).fetchone()
        if not h:
            family_id, method = None, "unclassified"
        else:
            version = h["version"]
    aid = new_id("fa")
    c.execute("INSERT INTO family_assignments VALUES (?,?,?,?,?,?,?,?,?,?)",
              (aid, task_id, family_id, version, method, 1, dumps(evidence), review_state,
               now_ns(), None))
    if cur is not None:
        c.execute("UPDATE family_assignments SET superseded_by=? WHERE assignment_id=?",
                  (aid, cur["assignment_id"]))
    if method == "operator":
        catalog.audit(c, "family.assign", "task", task_id,
                      before={"family_id": cur["family_id"] if cur else None},
                      after={"family_id": family_id, "version": version},
                      request_id=request_id, detail=evidence)
    return aid


def rule_match(catalog, text: str) -> tuple[str | None, dict]:
    """Deterministic keyword rules over entry text/metadata. Ambiguity -> unclassified."""
    t = (text or "").lower()
    if not t.strip():
        return None, {}
    hits = []
    for r in catalog.q("SELECT f.family_id, f.version, f.rules FROM families f JOIN family_heads "
                       "h ON h.family_id=f.family_id AND h.version=f.version WHERE h.archived=0"):
        kws = (loads(r["rules"], {}) or {}).get("keywords") or []
        m = [k for k in kws if k in t]
        if m:
            hits.append((r["family_id"], r["version"], m))
    if len(hits) == 1:
        return hits[0][0], {"rule": "keywords", "family_version": hits[0][1],
                            "matched": hits[0][2]}
    if len(hits) > 1:
        return None, {"ambiguous": [h[0] for h in hits]}
    return None, {}
