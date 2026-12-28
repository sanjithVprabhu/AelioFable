"""Bind offline shadow diagnostics to exact committed canonical read-only runs.

The catalog and fixture adapters remain local evidence, not an authenticated
production request tap. No observation in this module earns promotion credit.
"""
from __future__ import annotations

import hashlib
import json

from .catalog import dumps
from .control import RunContext
from .flow_ir_evidence import _load_runs
from .flow_ir_executor import execute_readonly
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

    def _receipts_current(self, review: dict) -> None:
        """Require the signed fixture result to match its complete revoked run."""
        run_id = review["fixture_run_id"]
        task_id = review["fixture_task_id"]
        ids = review["receipt_ids"]
        start_revision = self.journal.catalog.revision()
        rows = self.journal.catalog.q(
            "SELECT receipt_id,task_id,run_id,effect,status,revoked_ns,result_hash "
            "FROM receipts WHERE task_id=? ORDER BY rowid", (task_id,))
        if ([row["receipt_id"] for row in rows] != ids or
                any(row["task_id"] != task_id or row["run_id"] != run_id or
                    row["effect"] != "read" or row["status"] != "succeeded" or
                    row["revoked_ns"] is None for row in rows) or
                not rows or rows[-1]["result_hash"] != review["result_digest"] or
                self.journal.catalog.revision() != start_revision):
            raise ValueError("executed fixture receipts changed or incomplete")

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

    def review_executed(self, *, request_id: str, reviewer_id: str,
                        expected_route: str | None, context_factory,
                        outcome_of, outcome_version: str) -> dict:
        """Execute one offline read-only fixture and journal its derived label.

        The factory and evaluator are caller-controlled and must be isolated and
        versioned outside this bridge. A failed or unknown execution earns no
        outcome agreement. The request never routes live traffic.
        """
        if not callable(context_factory) or not callable(outcome_of) or \
                not isinstance(outcome_version, str) or not outcome_version.strip():
            raise ValueError("fixture context and named outcome evaluator required")
        if self.journal.catalog.q1(
                "SELECT 1 FROM flow_shadow_events WHERE request_id=? AND stage='review'",
                (request_id,)) is not None:
            raise ValueError("shadow request already reviewed")
        request = self._request(request_id)
        trace, digest = self._current(request)
        if request["preview_route"] != "flow":
            raise ValueError("only admitted read-only previews can execute")
        identity = self._identity()
        observed = {"route": "agent", "result": None, "receipt_ids": []}
        fixture_run_id = None
        fixture_task_id = None
        try:
            ctx = context_factory(request)
            if not isinstance(ctx, RunContext) or \
                    ctx.catalog is not self.journal.catalog or \
                    ctx.registry is not self.registry or not ctx.fixture or \
                    ctx.gate.catalog is not ctx.catalog or \
                    ctx.gate.registry_version != ctx.registry.version or \
                    not isinstance(ctx.run_id, str) or not ctx.run_id.strip() or \
                    not isinstance(ctx.task_id, str) or not ctx.task_id.strip() or \
                    ctx.run_id == request["source_run_id"] or \
                    ctx.receipts or ctx.tool_attempts or \
                    ctx.catalog.q1("SELECT 1 FROM runs WHERE run_id=?",
                                   (ctx.run_id,)) is not None or \
                    ctx.catalog.q1("SELECT 1 FROM tasks WHERE task_id=?",
                                   (ctx.task_id,)) is not None or \
                    ctx.catalog.q1("SELECT 1 FROM receipts WHERE run_id=? OR task_id=? "
                                   "LIMIT 1", (ctx.run_id, ctx.task_id)) is not None:
                raise ValueError("fresh fixture context with exact gate required")
            fixture_run_id, fixture_task_id = ctx.run_id, ctx.task_id
            observed = execute_readonly(self.flow, trace.inputs, ctx,
                                        request_id=request_id,
                                        rule_file=self.rule_file)
        except Exception:  # noqa: BLE001 - fixture failure is unknown evidence
            pass
        label = None
        result_digest = None
        if observed["route"] == "flow" and isinstance(observed["result"], dict):
            try:
                result_digest = hashlib.sha256(dumps(observed["result"]).encode()).hexdigest()
                evaluated = outcome_of(observed["result"])
                if isinstance(evaluated, str) and evaluated.strip() and \
                        evaluated.strip().lower() != "unknown":
                    label = evaluated
            except Exception:  # noqa: BLE001 - evaluator failure is unknown evidence
                pass
        # A concurrent edit to evidence, rule bytes, graph or registry must not
        # turn an executed fixture into a signed current comparison.
        self._current(request)
        if self._identity() != identity or digest != request["source_evidence_digest"]:
            raise ValueError("flow or source evidence changed during fixture execution")
        payload = {
            "stage": "review", "request_id": request_id,
            "request_digest": hashlib.sha256(dumps(request).encode()).hexdigest(),
            "reviewer_id": reviewer_id, "evidence_id": digest,
            "expected_route": expected_route, "agent_outcome": trace.outcome,
            "flow_outcome": label, "flow_outcome_source": "executed_fixture",
            "outcome_version": outcome_version, "result_digest": result_digest,
            "receipt_ids": observed.get("receipt_ids", []),
            "fixture_run_id": fixture_run_id, "fixture_task_id": fixture_task_id,
        }
        if label is not None:
            try:
                self._receipts_current(payload)
            except ValueError:
                payload["flow_outcome"] = None
                payload["result_digest"] = None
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
                if review.get("flow_outcome_source") == "executed_fixture" and \
                        review["flow_outcome"] is not None:
                    self._receipts_current(review)
                expected = review["expected_route"] or "unknown"
                actual = request["preview_route"]
                flow_outcome = review["flow_outcome"]
                outcome = ("match" if review["agent_outcome"] ==
                           flow_outcome else "mismatch") if (
                               expected != "unknown" and actual == "flow" and
                               flow_outcome is not None and
                               flow_outcome.strip().lower() != "unknown") else "unknown"
                flow_outcome_source = review.get("flow_outcome_source") or (
                    "reviewer_attested" if flow_outcome is not None else None)
                outcome_version = review.get("outcome_version")
                result_digest = review.get("result_digest")
                receipt_ids = review.get("receipt_ids", [])
                fixture_run_id = review.get("fixture_run_id")
                fixture_task_id = review.get("fixture_task_id")
                reason = None
            except (KeyError, TypeError, ValueError, AttributeError,
                    json.JSONDecodeError) as exc:
                expected, actual, outcome = "unknown", "unknown", "unknown"
                flow_outcome_source = None
                outcome_version = None
                result_digest = None
                receipt_ids = []
                fixture_run_id = None
                fixture_task_id = None
                reason = str(exc)
                request_id = None
            matrix[expected][actual] += 1
            outcomes[outcome] += 1
            cases.append({"request_id": request_id, "expected": expected,
                          "actual": actual, "outcome": outcome, "reason": reason,
                          "flow_outcome_source": flow_outcome_source,
                          "outcome_version": outcome_version,
                          "result_digest": result_digest,
                          "receipt_ids": receipt_ids,
                          "fixture_run_id": fixture_run_id,
                          "fixture_task_id": fixture_task_id})
        return {
            "scope": "offline_committed_shadow_diagnostics",
            "flow_id": self.flow["flow_id"], "flow_version": self.flow["version"],
            "denominator": len(cases), "matrix": matrix, "outcomes": outcomes,
            "fixture_rows": len(cases), "unknown_routes": sum(matrix["unknown"].values()),
            "wrong_routes": matrix["agent"]["flow"],
            "abstentions": matrix["flow"]["agent"], "cases": cases,
            "real_shadow_runs": 0, "promotion_ready": False,
            "scope_note": "The agent outcome is derived from a committed local run. "
                          "Some flow outcomes may come from an executed local read-only "
                          "fixture; route labels and fixture/evaluator integrity remain "
                          "caller-attested. No row authenticates a production request "
                          "or qualifies for the 200-run shadow gate.",
        }
