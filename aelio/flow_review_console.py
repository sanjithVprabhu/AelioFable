"""Safe historical view of local, offline Flow IR review artifacts.

The console has no fixture registry, exact rule bytes, or outcome evaluator for
these artifacts. It checks stored integrity on every read but never calls a
historical replay verdict a current verification or promotion authorization.
"""
from __future__ import annotations

import hashlib
import json
import re


_REVIEW_ID = re.compile(r"[0-9a-f]{64}\Z")
MAX_REVIEWS = 50


def _safe(row: dict, *, detail: bool) -> dict:
    review_id = row["review_id"]
    base = {"review_id": review_id, "created_ns": row["created_ns"],
            "artifact_integrity": False, "evidence_current": None,
            "promotion_ready": False, "scope": "offline_historical_review"}
    encoded = row["report"]
    if not isinstance(encoded, str) or hashlib.sha256(encoded.encode()).hexdigest() != review_id:
        return {**base, "reason": "stored artifact digest mismatch"}
    try:
        report = json.loads(encoded)
        candidate = report["candidate"]
        flow = candidate["flow"]
        replay = report["replay"]
        proof = candidate["proof"]
        if (report["scope"] != "offline_committed_readonly_review" or
                report["promotion_ready"] is not False or
                flow["lifecycle"] != "candidate" or
                candidate["promotion_ready"] is not False or
                replay["promotion_ready"] is not False or
                proof["promotion_ready"] is not False):
            raise ValueError("unsupported artifact scope")
        summary = {**base, "artifact_integrity": True,
                   "flow_id": flow["flow_id"], "flow_version": flow["version"],
                   "ask": flow["ask"], "owner": flow["owner"],
                   "review_passed_at_recording": report["review_passed"],
                   "training_run_count": report["training_run_count"],
                   "held_out_count": replay["held_out"],
                   "blockers_at_recording": report["blockers"],
                   "reason": "Exact rule bytes, registry, evaluator and source evidence "
                             "must be supplied to inspect_readonly_review for a current check."}
        if not detail:
            return summary
        nodes = [{"id": node_id, "type": node["type"],
                  "tool": node.get("tool"), "route": node.get("route")}
                 for node_id, node in flow["nodes"].items()]
        return {**summary, "training_run_ids": report["training_run_ids"],
                "held_out_run_ids": report["held_out_run_ids"],
                "source_trace_ids": flow["source_trace_ids"],
                "flow_digest": replay["flow_digest"],
                "rule_digest": replay["rule_digest"],
                "registry_digest": replay["registry_digest"],
                "outcome_version": replay["outcome_version"],
                "graph": {"start": flow["start"], "nodes": nodes},
                "static_proof": {"verified_at_recording": proof["verified"],
                                 "paths_checked": proof["paths_checked"],
                                 "violations": proof["violations"],
                                 "unproven": proof["unproven"]},
                "replay": {"passed_at_recording": replay["passed"],
                           "held_out": replay["held_out"],
                           "executed": replay["executed"],
                           "outcome_agreement": replay["outcome_agreement"],
                           "result_agreement": replay["result_agreement"],
                           "blockers": replay["blockers"]},
                "remaining_gates": report["remaining_gates"],
                "real_shadow_runs": 0}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {**base, "reason": "stored artifact format unavailable"}


def list_reviews(catalog) -> dict:
    total = catalog.q1("SELECT COUNT(*) n FROM flow_review_artifacts")["n"]
    rows = catalog.q("SELECT review_id,report,created_ns FROM flow_review_artifacts "
                     "ORDER BY created_ns DESC,review_id DESC LIMIT ?", (MAX_REVIEWS,))
    return {"items": [_safe(dict(row), detail=False) for row in rows],
            "total": total, "limit": MAX_REVIEWS, "truncated": total > len(rows),
            "promotion_ready": False}


def get_review(catalog, review_id: str) -> dict:
    if not isinstance(review_id, str) or not _REVIEW_ID.fullmatch(review_id):
        raise ValueError("review_id: expected 64 lowercase hex characters")
    row = catalog.q1("SELECT review_id,report,created_ns FROM flow_review_artifacts "
                     "WHERE review_id=?", (review_id,))
    if row is None:
        raise KeyError(review_id)
    return _safe(dict(row), detail=True)
