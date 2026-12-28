"""Offline held-out replay of fixture-only, read-only Flow IR v2 candidates.

This executes the candidate through the shared dispatcher and gate. It compares
the final typed tool result with a recorded, held-out result using exact JSON
equality. A replay result is evidence, never a lifecycle transition or a live
traffic authorization. Writes and uncertain outcomes are not replayable here.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Callable

from .control import RunContext
from .flow_ir_executor import execute_readonly
from .flow_ir_proof import prove_flow
from .tools import Registry


def flow_digest(flow: dict) -> str:
    """Digest the complete candidate, including its version and graph."""
    encoded = json.dumps(flow, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def registry_digest(registry: Registry) -> str:
    """Bind replay evidence to the tool schemas and execution declarations."""
    encoded = json.dumps({"version": registry.version, "tools": registry.public()},
                         sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ReplayCase:
    source_trace_id: str
    request_id: str
    ask: str
    inputs: dict
    expected_result: dict | None
    expected_outcome: str | None
    flow_digest: str
    rule_digest: str
    registry_digest: str


@dataclass
class ReplayResult:
    passed: bool = False
    evidence_digest: str | None = None
    flow_digest: str | None = None
    rule_digest: str | None = None
    registry_digest: str | None = None
    outcome_version: str | None = None
    held_out: int = 0
    executed: int = 0
    outcome_matched: int = 0
    result_matched: int = 0
    outcome_agreement: float | None = None
    result_agreement: float | None = None
    cases: list[dict] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    static_proof: dict | None = None
    promotion_ready: bool = False
    manifest_verified: bool = False
    selected_run_count: int | None = None
    evidence_stable: bool = False

    def to_dict(self) -> dict:
        return {"passed": self.passed, "evidence_digest": self.evidence_digest,
                "flow_digest": self.flow_digest,
                "rule_digest": self.rule_digest, "registry_digest": self.registry_digest,
                "outcome_version": self.outcome_version, "held_out": self.held_out,
                "executed": self.executed, "outcome_matched": self.outcome_matched,
                "result_matched": self.result_matched,
                "outcome_agreement": self.outcome_agreement,
                "result_agreement": self.result_agreement,
                "cases": self.cases, "blockers": self.blockers,
                "static_proof": self.static_proof, "promotion_ready": False,
                "manifest_verified": self.manifest_verified,
                "selected_run_count": self.selected_run_count,
                "evidence_stable": self.evidence_stable,
                "scope_note": "Offline read-only fixture replay only; shadow, canary, "
                              "approval and runtime promotion checks remain separate"}


def replay_readonly(flow: dict, registry: Registry, rule_file: bytes,
                    cases: list[ReplayCase],
                    context_factory: Callable[[ReplayCase], RunContext], *,
                    outcome_of: Callable[[dict], str | None],
                    outcome_version: str) -> ReplayResult:
    """Replay held-out cases; refuse all dispatch when provenance is invalid.

    `context_factory` supplies a fresh fixture RunContext per case. The caller
    owns its catalog and cleanup. No agent fallback is invoked by this harness.
    A missing recorded result or a failed/blocked preview is unknown evidence
    and prevents a passing result, even if the other cases agree.
    """
    result = ReplayResult()
    if not isinstance(outcome_version, str) or not outcome_version.strip() or \
            not callable(outcome_of):
        result.blockers.append("named outcome evaluator required")
        return result
    result.outcome_version = outcome_version
    if not isinstance(flow, dict) or not isinstance(rule_file, bytes):
        result.blockers.append("flow object and exact rule bytes required")
        return result
    try:
        result.flow_digest = flow_digest(flow)
    except (TypeError, ValueError):
        result.blockers.append("flow cannot be canonically encoded")
        return result
    result.rule_digest = hashlib.sha256(rule_file).hexdigest()
    try:
        result.registry_digest = registry_digest(registry)
    except (TypeError, ValueError, AttributeError):
        result.blockers.append("registry cannot be canonically encoded")
        return result
    result.static_proof = prove_flow(flow, registry, rule_file)
    if not result.static_proof["verified"]:
        result.blockers.append("static rule proof failed or is unproven")
        return result
    if flow.get("lifecycle") not in ("candidate", "shadow"):
        result.blockers.append("only candidate or shadow flows can be replayed")
    if flow.get("sage_facts") or any(
            not isinstance(node, dict) or node.get("type") not in ("tool", "decision", "exit") or
            (node.get("type") == "tool" and node.get("effect") != "read")
            for node in flow.get("nodes", {}).values()):
        result.blockers.append("read-only replay does not support Sage, writes or other nodes")
    if not isinstance(cases, list) or not cases:
        result.blockers.append("at least one held-out case required")
        return result
    result.held_out = len(cases)
    training = set(flow.get("source_trace_ids", []))
    trace_ids = []
    request_ids = []
    for case in cases:
        if not isinstance(case, ReplayCase):
            result.blockers.append("malformed replay case")
            return result
        trace_ids.append(case.source_trace_id)
        request_ids.append(case.request_id)
        if case.ask != flow["ask"]:
            result.blockers.append("case ask does not match this candidate")
        if case.flow_digest != result.flow_digest or case.rule_digest != result.rule_digest or \
                case.registry_digest != result.registry_digest:
            result.blockers.append("case flow, rule or registry digest mismatch")
        if not isinstance(case.inputs, dict):
            result.blockers.append("case inputs must be an object")
        if not isinstance(case.expected_result, dict):
            result.blockers.append("missing recorded outcome")
        else:
            try:
                json.dumps(case.expected_result, allow_nan=False)
            except (TypeError, ValueError):
                result.blockers.append("recorded outcome is not JSON")
        if not isinstance(case.expected_outcome, str) or not case.expected_outcome.strip() or \
                case.expected_outcome.strip().lower() == "unknown":
            result.blockers.append("missing recorded outcome label")
    if any(not isinstance(t, str) or not t.strip() for t in trace_ids) or \
            len(set(trace_ids)) != len(trace_ids) or training.intersection(trace_ids):
        result.blockers.append("held-out trace IDs missing, duplicated or used for compilation")
    if any(not isinstance(r, str) or not r.strip() for r in request_ids) or \
            len(set(request_ids)) != len(request_ids):
        result.blockers.append("request IDs missing or duplicated")
    if result.blockers:
        return result

    run_ids: set[str] = set()
    for case in cases:
        try:
            if flow_digest(flow) != result.flow_digest or \
                    registry_digest(registry) != result.registry_digest:
                result.blockers.append("flow or registry changed during replay")
                break
            ctx = context_factory(case)
            if not isinstance(ctx, RunContext) or ctx.registry is not registry or \
                    not ctx.run_id or ctx.run_id in run_ids or not ctx.fixture:
                result.blockers.append("fresh fixture context with exact registry required")
                break
            if flow_digest(flow) != result.flow_digest or \
                    registry_digest(registry) != result.registry_digest:
                result.blockers.append("flow or registry changed during replay")
                break
            run_ids.add(ctx.run_id)
            observed = execute_readonly(flow, case.inputs, ctx,
                                        request_id=case.request_id,
                                        rule_file=rule_file)
            result.executed += 1
            if flow_digest(flow) != result.flow_digest or \
                    registry_digest(registry) != result.registry_digest:
                result.blockers.append("flow or registry changed during replay")
                result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                     "reason": "flow or registry changed during replay",
                                     "receipt_ids": observed["receipt_ids"]})
                break
        except Exception as exc:  # noqa: BLE001 - replay evidence remains unknown
            result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                 "reason": f"replay error: {type(exc).__name__}"})
            result.blockers.append("replay execution failed")
            continue
        if observed["route"] != "flow" or observed["result"] is None:
            result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                 "route": observed["route"], "reason": observed["reason"],
                                 "receipt_ids": observed["receipt_ids"]})
            result.blockers.append("replay outcome unavailable or flow abstained")
            continue
        try:
            observed_json = json.dumps(observed["result"], sort_keys=True,
                                       separators=(",", ":"), allow_nan=False)
            expected_json = json.dumps(case.expected_result, sort_keys=True,
                                       separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError):
            result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                 "reason": "result is not JSON",
                                 "receipt_ids": observed["receipt_ids"]})
            result.blockers.append("replay outcome unavailable or flow abstained")
            continue
        try:
            observed_outcome = outcome_of(observed["result"])
        except Exception:  # noqa: BLE001 - evaluator failure is unknown evidence
            observed_outcome = None
        try:
            changed = (flow_digest(flow) != result.flow_digest or
                       registry_digest(registry) != result.registry_digest)
        except (TypeError, ValueError, AttributeError):
            changed = True
        if changed:
            result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                 "reason": "flow or registry changed during replay",
                                 "receipt_ids": observed["receipt_ids"]})
            result.blockers.append("flow or registry changed during replay")
            break
        if not isinstance(observed_outcome, str) or not observed_outcome.strip() or \
                observed_outcome.strip().lower() == "unknown":
            result.cases.append({"trace_id": case.source_trace_id, "status": "unknown",
                                 "reason": "outcome evaluator returned unknown",
                                 "receipt_ids": observed["receipt_ids"]})
            result.blockers.append("replay outcome unavailable or flow abstained")
            continue
        outcome_match = observed_outcome == case.expected_outcome
        result_match = observed_json == expected_json
        result.outcome_matched += outcome_match
        result.result_matched += result_match
        result.cases.append({"trace_id": case.source_trace_id,
                             "status": "match" if outcome_match and result_match else "mismatch",
                             "outcome_match": outcome_match, "result_match": result_match,
                             "route": "flow", "receipt_ids": observed["receipt_ids"]})
    result.outcome_agreement = result.outcome_matched / result.held_out
    result.result_agreement = result.result_matched / result.held_out
    if result.outcome_agreement < 0.99:
        result.blockers.append("read-only outcome agreement below 99%")
    if result.result_agreement < 0.99:
        result.blockers.append("read-only exact result agreement below 99%")
    result.blockers = list(dict.fromkeys(result.blockers))
    result.passed = not result.blockers and result.executed == result.held_out
    return result
