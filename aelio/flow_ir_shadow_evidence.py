"""Bind offline shadow diagnostics to exact committed canonical read-only runs.

The catalog and fixture adapters remain local evidence, not an authenticated
production request tap. No observation in this module earns promotion credit.
"""
from __future__ import annotations

import hashlib
import json

from .catalog import dumps
from .flow_ir_evidence import _load_runs
from .flow_ir_replay import flow_digest, registry_digest
from .flow_ir_router import preview_route
from .flow_ir_shadow_journal import ShadowJournal, sign_shadow_event


class CanonicalShadowEvidence:
    """Observe and review a bounded read-only run with stable source evidence."""

    def __init__(self, svc, journal: ShadowJournal, flow: dict, registry,
                 rule_file: bytes):
        if journal.catalog is not svc.catalog:
            raise ValueError("journal and canonical runs must share a catalog")
        if not isinstance(flow, dict) or not isinstance(rule_file, bytes):
            raise ValueError("flow and exact rule bytes required")
        self.svc = svc
        self.journal = journal
        self.flow = flow
        self.registry = registry
        self.rule_file = rule_file

    def _identity(self) -> tuple[str, str, str]:
        return (flow_digest(self.flow), hashlib.sha256(self.rule_file).hexdigest(),
                registry_digest(self.registry))

    def _source(self, run_id: str):
        traces, evidence_digest = _load_runs(
            self.svc, [run_id], self.registry, ask=self.flow["ask"],
            input_schema=self.flow["input_schema"], min_runs=1,
            resolved_only=False)
        trace = traces[0]
        if trace.trace_id in self.flow.get("source_trace_ids", ()):
            raise ValueError("shadow source was used for compilation")
        return trace, evidence_digest

    def _request(self, request_id: str) -> dict:
        row = self.journal.catalog.q1(
            "SELECT payload,signature FROM flow_shadow_events "
            "WHERE request_id=? AND stage='request'", (request_id,))
        if row is None:
            raise ValueError("shadow request missing")
        request = json.loads(row["payload"])
        self.journal._verified(request, row["signature"])
        return request

    def _current(self, request: dict):
        if request.get("origin") != "fixture" or "source_evidence_digest" not in request:
            raise ValueError("canonical offline binding missing")
        if (request["flow_id"], request["flow_version"]) != (
                self.flow["flow_id"], self.flow["version"]):
            raise ValueError("flow identity changed")
        if (request["flow_digest"], request["rule_digest"],
                request["registry_digest"]) != self._identity():
            raise ValueError("flow, rule or registry changed")
        trace, digest = self._source(request["source_run_id"])
        if (trace.trace_id != request["source_trace_id"] or
                trace.ask != request["ask"] or
                digest != request["source_evidence_digest"]):
            raise ValueError("committed source evidence changed")
        decision = preview_route([self.flow], self.registry, self.rule_file,
                                 ask=trace.ask, inputs=trace.inputs)
        route = "flow" if decision["route"] == "flow_preview" else "agent"
        if route != request["preview_route"]:
            raise ValueError("route preview changed")
        return trace, digest

    def observe(self, *, request_id: str, run_id: str) -> dict:
        """Sign a fixture observation whose run, route and digest are derived."""
        trace, evidence_digest = self._source(run_id)
        flow_hash, rule_hash, registry_hash = self._identity()
        if self.flow.get("rule_digest") != rule_hash:
            raise ValueError("flow rule digest differs from exact rule bytes")
        decision = preview_route([self.flow], self.registry, self.rule_file,
                                 ask=trace.ask, inputs=trace.inputs)
        payload = {
            "stage": "request", "request_id": request_id,
            "source_run_id": run_id, "source_trace_id": trace.trace_id,
            "source_evidence_digest": evidence_digest, "origin": "fixture",
            "ask": trace.ask, "flow_id": self.flow["flow_id"],
            "flow_version": self.flow["version"], "flow_digest": flow_hash,
            "rule_digest": rule_hash, "registry_digest": registry_hash,
            "preview_route": "flow" if decision["route"] == "flow_preview" else "agent",
        }
        # The committed rows can change between reading and append.
        self._current(payload)
        self.journal.append(payload, sign_shadow_event(payload, self.journal.collector_key))
        return payload

    def review(self, *, request_id: str, reviewer_id: str,
               expected_route: str | None, flow_outcome: str | None) -> dict:
        """Bind a reviewer label to the derived agent outcome and source digest."""
        request = self._request(request_id)
        trace, digest = self._current(request)
        payload = {
            "stage": "review", "request_id": request_id,
            "request_digest": hashlib.sha256(dumps(request).encode()).hexdigest(),
            "reviewer_id": reviewer_id, "evidence_id": digest,
            "expected_route": expected_route,
            "agent_outcome": trace.outcome, "flow_outcome": flow_outcome,
        }
        self._current(request)
        self.journal.append(payload, sign_shadow_event(payload, self.journal.reviewer_key))
        return payload

    def report(self) -> dict:
        """Count every observed request; invalid or changed evidence is unknown."""
        matrix = {expected: {actual: 0 for actual in ("flow", "agent", "unknown")}
                  for expected in ("flow", "agent", "unknown")}
        outcomes = {label: 0 for label in ("match", "mismatch", "unknown")}
        cases = []
        rows = self.journal.catalog.q(
            "SELECT payload,signature FROM flow_shadow_events "
            "WHERE stage='request' ORDER BY created_ns,event_id")
        for row in rows:
            try:
                request = json.loads(row["payload"])
                if (request.get("flow_id"), request.get("flow_version")) != (
                        self.flow["flow_id"], self.flow["version"]):
                    continue
                request_id = request["request_id"]
                self.journal._verified(request, row["signature"])
                trace, digest = self._current(request)
                review_row = self.journal.catalog.q1(
                    "SELECT payload,signature FROM flow_shadow_events "
                    "WHERE request_id=? AND stage='review'", (request_id,))
                if review_row is None:
                    raise ValueError("review missing")
                review = json.loads(review_row["payload"])
                self.journal._verified(review, review_row["signature"])
                if (review["request_digest"] != hashlib.sha256(
                        row["payload"].encode()).hexdigest() or
                        review["evidence_id"] != digest or
                        review["agent_outcome"] != trace.outcome):
                    raise ValueError("review differs from committed evidence")
                expected = review["expected_route"] or "unknown"
                actual = request["preview_route"]
                flow_outcome = review["flow_outcome"]
                outcome = ("match" if review["agent_outcome"] ==
                           flow_outcome else "mismatch") if (
                               expected != "unknown" and actual == "flow" and
                               flow_outcome is not None and
                               flow_outcome.strip().lower() != "unknown") else "unknown"
                flow_outcome_source = "reviewer_attested" if flow_outcome is not None else None
                reason = None
            except (KeyError, TypeError, ValueError, AttributeError,
                    json.JSONDecodeError) as exc:
                expected, actual, outcome = "unknown", "unknown", "unknown"
                flow_outcome_source = None
                reason = str(exc)
                request_id = None
            matrix[expected][actual] += 1
            outcomes[outcome] += 1
            cases.append({"request_id": request_id, "expected": expected,
                          "actual": actual, "outcome": outcome, "reason": reason,
                          "flow_outcome_source": flow_outcome_source})
        return {
            "scope": "offline_committed_shadow_diagnostics",
            "flow_id": self.flow["flow_id"], "flow_version": self.flow["version"],
            "denominator": len(cases), "matrix": matrix, "outcomes": outcomes,
            "fixture_rows": len(cases), "unknown_routes": sum(matrix["unknown"].values()),
            "wrong_routes": matrix["agent"]["flow"],
            "abstentions": matrix["flow"]["agent"], "cases": cases,
            "real_shadow_runs": 0, "promotion_ready": False,
            "scope_note": "The agent outcome is derived from a committed local run. "
                          "Expected route and flow outcome are reviewer-attested labels, "
                          "not an executed shadow comparison. No row authenticates a "
                          "production request or qualifies for the 200-run shadow gate.",
        }
