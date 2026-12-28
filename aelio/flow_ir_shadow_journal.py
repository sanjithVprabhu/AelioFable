"""Append-only, signed observations for an offline Flow IR shadow review.

Keys identify a collector and an independent reviewer, not the truth of their
claims. In particular, this module has no live request tap and grants no
shadow-run credit toward promotion.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re

from .catalog import Catalog, dumps, new_id, now_ns

_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_REQUEST = {"stage", "request_id", "source_run_id", "source_trace_id", "origin",
            "ask", "flow_id", "flow_version", "flow_digest", "rule_digest",
            "registry_digest", "preview_route"}
_REVIEW = {"stage", "request_id", "request_digest", "reviewer_id", "evidence_id",
           "expected_route", "agent_outcome", "flow_outcome"}
_EXECUTED_REVIEW = _REVIEW | {"flow_outcome_source", "outcome_version",
                              "result_digest", "receipt_ids", "fixture_run_id",
                              "fixture_task_id"}


def _encoded(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def sign_shadow_event(payload: dict, key: bytes) -> str:
    """Sign one canonical event with a key held outside the workspace."""
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("shadow signing key must be at least 32 bytes")
    return hmac.new(key, b"aelio.flow-shadow.v1\0" + _encoded(payload),
                    hashlib.sha256).hexdigest()


def _identifier(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256 and bool(value.strip())


def _valid(payload: dict) -> None:
    if not isinstance(payload, dict):
        raise ValueError("shadow event must be an object")
    stage = payload.get("stage")
    fields = _REQUEST if stage == "request" else _REVIEW if stage == "review" else None
    allowed = ((fields, fields | {"source_evidence_digest"}) if stage == "request"
               else (fields, _EXECUTED_REVIEW))
    if fields is None or set(payload) not in allowed:
        raise ValueError("shadow event fields or stage invalid")
    if not _identifier(payload["request_id"]):
        raise ValueError("request identity required")
    if stage == "request":
        if any(not _identifier(payload[k]) for k in ("source_run_id", "source_trace_id",
                                                     "ask", "flow_id")):
            raise ValueError("source and flow identity required")
        if not isinstance(payload["flow_version"], int) or \
                isinstance(payload["flow_version"], bool) or payload["flow_version"] < 1:
            raise ValueError("positive flow version required")
        if any(not isinstance(payload[k], str) or not _DIGEST.fullmatch(payload[k])
               for k in ("flow_digest", "rule_digest", "registry_digest")):
            raise ValueError("exact flow, rule and registry digests required")
        if "source_evidence_digest" in payload and (not isinstance(
                payload["source_evidence_digest"], str) or not _DIGEST.fullmatch(
                    payload["source_evidence_digest"])):
            raise ValueError("exact source evidence digest required")
        if payload["origin"] not in ("request", "fixture") or \
                payload["preview_route"] not in ("flow", "agent"):
            raise ValueError("known origin and preview route required")
    else:
        if not isinstance(payload["request_digest"], str) or \
                not _DIGEST.fullmatch(payload["request_digest"]):
            raise ValueError("review must bind the exact request event")
        if not _identifier(payload["reviewer_id"]) or \
                not _identifier(payload["evidence_id"]):
            raise ValueError("named reviewer and evidence identity required")
        if payload["expected_route"] not in ("flow", "agent", None):
            raise ValueError("expected route must be flow, agent or unknown")
        for key in ("agent_outcome", "flow_outcome"):
            value = payload[key]
            if value is not None and not _identifier(value):
                raise ValueError("outcome must be a nonempty label or unknown")
        if set(payload) == _EXECUTED_REVIEW:
            if payload["flow_outcome_source"] != "executed_fixture" or \
                    not _identifier(payload["outcome_version"]):
                raise ValueError("named executed fixture evaluator required")
            if payload["result_digest"] is not None and (not isinstance(
                    payload["result_digest"], str) or not _DIGEST.fullmatch(
                        payload["result_digest"])):
                raise ValueError("executed result digest invalid")
            if not isinstance(payload["receipt_ids"], list) or any(
                    not _identifier(rid) for rid in payload["receipt_ids"]) or \
                    len(set(payload["receipt_ids"])) != len(payload["receipt_ids"]):
                raise ValueError("executed receipt IDs invalid")
            if any(payload[key] is not None and not _identifier(payload[key])
                   for key in ("fixture_run_id", "fixture_task_id")):
                raise ValueError("executed fixture identity invalid")
            if payload["flow_outcome"] is not None and \
                    payload["flow_outcome"].strip().lower() != "unknown" and (
                        payload["result_digest"] is None or
                        not payload["receipt_ids"] or
                        not payload["fixture_run_id"] or
                        not payload["fixture_task_id"]):
                raise ValueError("known executed outcome needs receipt evidence")


class ShadowJournal:
    """Store signed collector/reviewer events and produce a diagnostic matrix."""

    def __init__(self, catalog: Catalog, *, collector_key: bytes, reviewer_key: bytes):
        if not isinstance(catalog, Catalog):
            raise TypeError("a catalog is required")
        if not all(isinstance(k, bytes) and len(k) >= 32
                   for k in (collector_key, reviewer_key)) or collector_key == reviewer_key:
            raise ValueError("distinct 32-byte collector and reviewer keys required")
        self.catalog = catalog
        self.collector_key = collector_key
        self.reviewer_key = reviewer_key

    def _verified(self, payload: dict, signature: str) -> None:
        _valid(payload)
        key = self.collector_key if payload["stage"] == "request" else self.reviewer_key
        if not isinstance(signature, str) or not hmac.compare_digest(
                sign_shadow_event(payload, key), signature):
            raise ValueError("shadow event signature invalid")

    def append(self, payload: dict, signature: str) -> str:
        """Append one event. A conflicting retry cannot overwrite evidence."""
        self._verified(payload, signature)
        event_id = new_id("shd")
        with self.catalog.tx() as db:
            if payload["stage"] == "review":
                row = db.execute("SELECT payload FROM flow_shadow_events WHERE request_id=? "
                                 "AND stage='request'", (payload["request_id"],)).fetchone()
                if row is None or hashlib.sha256(row["payload"].encode()).hexdigest() != \
                        payload["request_digest"]:
                    raise ValueError("review request evidence missing or changed")
                request = json.loads(row["payload"])
                self._verified(request, db.execute(
                    "SELECT signature FROM flow_shadow_events WHERE request_id=? "
                    "AND stage='request'", (payload["request_id"],)).fetchone()[0])
            else:
                duplicate = db.execute("SELECT 1 FROM flow_shadow_events WHERE stage='request' "
                                       "AND (json_extract(payload, '$.source_run_id')=? OR "
                                       "json_extract(payload, '$.source_trace_id')=?)",
                                       (payload["source_run_id"], payload["source_trace_id"])
                                       ).fetchone()
                if duplicate:
                    raise ValueError("source run or trace already observed")
            db.execute("INSERT INTO flow_shadow_events VALUES (?,?,?,?,?,?)",
                       (event_id, payload["request_id"], payload["stage"],
                        dumps(payload), signature, now_ns()))
        return event_id

    def report(self, *, flow_id: str, flow_version: int, flow_digest: str,
               rule_digest: str, registry_digest: str) -> dict:
        """Count every observed request; incomplete or stale evidence is unknown."""
        matrix = {expected: {actual: 0 for actual in ("flow", "agent", "unknown")}
                  for expected in ("flow", "agent", "unknown")}
        outcomes = {"match": 0, "mismatch": 0, "unknown": 0}
        cases = []
        attested_requests = 0
        fixtures = 0
        rows = self.catalog.q("SELECT payload, signature FROM flow_shadow_events "
                              "WHERE stage='request' ORDER BY created_ns, event_id")
        for row in rows:
            try:
                request = json.loads(row["payload"])
                if request.get("flow_id") != flow_id or \
                        request.get("flow_version") != flow_version:
                    continue
                self._verified(request, row["signature"])
                current = (request["flow_digest"] == flow_digest and
                           request["rule_digest"] == rule_digest and
                           request["registry_digest"] == registry_digest)
                review_row = self.catalog.q1(
                    "SELECT payload, signature FROM flow_shadow_events "
                    "WHERE request_id=? AND stage='review'", (request["request_id"],))
                review = json.loads(review_row["payload"]) if review_row else None
                if review is not None:
                    self._verified(review, review_row["signature"])
                    if review["request_digest"] != hashlib.sha256(
                            row["payload"].encode()).hexdigest():
                        review = None
                expected = review["expected_route"] if review and current else None
                actual = request["preview_route"] if current else "unknown"
                if review and current and actual == "flow" and \
                        review["agent_outcome"] is not None and \
                        review["flow_outcome"] is not None:
                    outcome = ("match" if review["agent_outcome"] ==
                               review["flow_outcome"] else "mismatch")
                else:
                    outcome = "unknown"
                attested_requests += request["origin"] == "request"
                fixtures += request["origin"] == "fixture"
                reason = None if current else "flow, rule or registry digest changed"
                if review is None:
                    reason = "review missing or invalid"
                request_id = request["request_id"]
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                # A damaged row stays in the denominator; never invent agreement.
                expected, actual, outcome, reason = None, "unknown", "unknown", \
                    "observation evidence invalid"
                request_id = None
            expected = expected if expected in ("flow", "agent") else "unknown"
            matrix[expected][actual] += 1
            outcomes[outcome] += 1
            cases.append({"request_id": request_id, "expected": expected,
                          "actual": actual, "outcome": outcome, "reason": reason})
        denominator = len(cases)
        return {"scope": "signed_local_shadow_observation_diagnostics",
                "flow_id": flow_id, "flow_version": flow_version,
                "denominator": denominator, "attested_request_rows": attested_requests,
                "fixture_rows": fixtures, "real_shadow_runs": 0,
                "matrix": matrix, "wrong_routes": matrix["agent"]["flow"],
                "abstentions": matrix["flow"]["agent"],
                "unknown_routes": sum(matrix["unknown"].values()),
                "outcomes": outcomes, "cases": cases, "promotion_ready": False,
                "scope_note": "Signatures identify local event producers, not real traffic or "
                              "correct business labels. No rows qualify for the 200-run "
                              "shadow promotion gate without an independently verified "
                              "production request tap and outcome provenance."}
