"""Fail-closed evidence gate for a candidate flow's shadow runs.

The caller supplies paired agent/flow observations, adjudicated route labels,
and canonical ordered effect descriptors (including their target and values).
This module checks reported evidence; it cannot authenticate trace provenance
or the flow manifest, route traffic, or promote a flow. Missing labels and
abstentions are never counted as agreement.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ShadowRun:
    request_id: str
    ask_id: str
    expected_route: bool | None
    flow_route: bool | None
    agent_outcome: str | None
    flow_outcome: str | None
    agent_effects: tuple[str, ...] | None = None
    flow_effects: tuple[str, ...] | None = None
    flow_abstained: bool = False
    gate_hit: bool = False
    source_trace_id: str | None = None
    flow_digest: str | None = None
    rule_digest: str | None = None
    observed_live: bool = False


@dataclass
class ShadowResult:
    passed: bool
    observed: int
    complete: int
    route_agreement: float | None
    outcome_agreement: float | None
    side_effect_agreement: float | None
    confusion_by_ask: dict[str, dict[str, int]] = field(default_factory=dict)
    blockers: list[str] = field(default_factory=list)
    promotion_ready: bool = False

    def to_dict(self) -> dict:
        return {"passed": self.passed, "observed": self.observed,
                "complete": self.complete, "route_agreement": self.route_agreement,
                "outcome_agreement": self.outcome_agreement,
                "side_effect_agreement": self.side_effect_agreement,
                "confusion_by_ask": self.confusion_by_ask, "blockers": self.blockers,
                "promotion_ready": False,
                "scope_note": "Evidence thresholds only; flow/rule provenance and live promotion "
                              "checks are separate"}


def assess(runs: list[ShadowRun], *, side_effecting: bool, flow_digest: str,
           rule_digest: str,
           min_runs: int = 200, min_agreement: float = 0.99) -> ShadowResult:
    if not isinstance(flow_digest, str) or not flow_digest.strip() or \
            not isinstance(rule_digest, str) or not rule_digest.strip():
        raise ValueError("flow and rule digests are required")
    if type(side_effecting) is not bool:
        raise ValueError("side_effecting must be a boolean from the flow manifest")
    if type(min_runs) is not int or min_runs < 200 or \
            type(min_agreement) not in (int, float) or not 0.99 <= min_agreement <= 1:
        raise ValueError("shadow gate requires at least 200 runs and 99% agreement")
    blockers = []
    ids = [r.request_id for r in runs]
    if any(not rid for rid in ids) or len(ids) != len(set(ids)):
        blockers.append("request IDs missing or duplicated")
    trace_ids = [r.source_trace_id for r in runs]
    if any(not isinstance(tid, str) or not tid.strip() for tid in trace_ids) or \
            len(trace_ids) != len(set(trace_ids)) or \
            any(type(r.observed_live) is not bool or not r.observed_live for r in runs):
        blockers.append("non-live or duplicate source trace evidence")
    if any(r.flow_digest != flow_digest or r.rule_digest != rule_digest for r in runs):
        blockers.append("flow or rule version mismatch")
    if len(runs) < min_runs:
        blockers.append(f"fewer than {min_runs} real shadow runs")
    def known(value: str | None) -> bool:
        return isinstance(value, str) and bool(value.strip()) and \
            value.strip().lower() != "unknown"

    def effects_shape(value) -> bool:
        return value is None or (isinstance(value, tuple) and
                                 all(known(item) for item in value))

    def valid_shape(r: ShadowRun) -> bool:
        return (isinstance(r.request_id, str) and bool(r.request_id.strip()) and
                isinstance(r.ask_id, str) and bool(r.ask_id.strip()) and
                type(r.expected_route) is bool and type(r.flow_route) is bool and
                type(r.flow_abstained) is bool and type(r.gate_hit) is bool and
                type(r.observed_live) is bool and
                effects_shape(r.agent_effects) and effects_shape(r.flow_effects))

    if any(not valid_shape(r) for r in runs):
        blockers.append("malformed shadow observation")

    complete = [r for r in runs if valid_shape(r) and known(r.agent_outcome) and
                (not r.flow_route or known(r.flow_outcome))]
    if len(complete) != len(runs):
        blockers.append("missing route, ask or outcome evidence")
    if any(r.flow_abstained and r.flow_route for r in runs):
        blockers.append("inconsistent flow route and abstention evidence")

    matrix: dict[str, dict[str, int]] = {}
    route_ok = outcome_ok = effect_ok = eligible = effect_cases = 0
    false_positives = 0
    for r in complete:
        ask = matrix.setdefault(r.ask_id, {"true_positive": 0, "true_negative": 0,
                                           "false_positive": 0, "false_negative": 0,
                                           "eligible": 0, "outcome_agree": 0,
                                           "effect_agree": 0})
        if r.expected_route and r.flow_route:
            ask["true_positive"] += 1
        elif not r.expected_route and not r.flow_route:
            ask["true_negative"] += 1
        elif r.flow_route:
            ask["false_positive"] += 1
            false_positives += 1
        else:
            ask["false_negative"] += 1
        route_ok += r.expected_route == r.flow_route
        if r.expected_route:
            eligible += 1
            ask["eligible"] += 1
            effect_cases += bool(r.agent_effects)
            outcome_match = (r.flow_route and not r.flow_abstained and
                             r.agent_outcome == r.flow_outcome)
            effect_match = (r.flow_route and not r.flow_abstained and
                            r.agent_effects is not None and r.flow_effects is not None and
                            r.agent_effects == r.flow_effects)
            outcome_ok += outcome_match
            effect_ok += effect_match
            ask["outcome_agree"] += outcome_match
            ask["effect_agree"] += effect_match
    route_ratio = route_ok / len(complete) if complete else None
    outcome_ratio = outcome_ok / eligible if eligible else None
    effect_ratio = effect_ok / eligible if eligible else None
    if eligible < min_runs:
        blockers.append(f"fewer than {min_runs} adjudicated eligible requests")
    if route_ratio is None or route_ratio < min_agreement:
        blockers.append(f"route agreement below {min_agreement:.0%}")
    if outcome_ratio is None or outcome_ratio < min_agreement:
        blockers.append(f"outcome agreement below {min_agreement:.0%}")
    for ask_id, counts in matrix.items():
        routed = sum(counts[key] for key in ("true_positive", "true_negative",
                                              "false_positive", "false_negative"))
        if ((counts["true_positive"] + counts["true_negative"]) / routed < min_agreement or
                (counts["eligible"] and
                 counts["outcome_agree"] / counts["eligible"] < min_agreement)):
            blockers.append(f"ask {ask_id} agreement below {min_agreement:.0%}")
    if side_effecting and any(r.agent_effects is None or r.flow_effects is None
                              for r in complete if r.expected_route or r.flow_route):
        blockers.append("ordered side-effect evidence missing")
    if side_effecting and not effect_cases:
        blockers.append("no observed side-effecting cases")
    if side_effecting and false_positives:
        blockers.append("side-effecting flow routed an ineligible request")
    if side_effecting and (effect_ratio is None or effect_ratio < 1):
        blockers.append("ordered side effects differ from the agent")
    if any(r.gate_hit for r in runs):
        blockers.append("runtime gate hit during shadow observation")
    return ShadowResult(not blockers, len(runs), len(complete), route_ratio,
                        outcome_ratio, effect_ratio, matrix, blockers)
