"""Offline admission preview for read-only Flow IR v2 candidates.

This module chooses no live route and dispatches no tools. Its fixture labels
are caller-attested, so its counts are diagnostic rather than shadow evidence.
"""
from __future__ import annotations

from dataclasses import dataclass

from .conditions import evaluate as evaluate_condition
from .flow_ir_proof import prove_flow
from .flow_ir_v2 import validate_flow
from .tools import Registry, validate as validate_value


def preview_route(flows: list[dict], registry: Registry, rule_file: bytes,
                  *, ask: str, inputs: dict) -> dict:
    """Select exactly one statically proven candidate or abstain to the agent.

    An exact ask match is the only intent signal. An unknown or invalid matching
    candidate prevents selecting another candidate for the same ask.
    """
    fallback = {"route": "agent", "flow_id": None, "flow_version": None,
                "promotion_ready": False, "scope": "offline_admission_preview"}
    if not isinstance(flows, list) or not flows or not isinstance(ask, str) or \
            not ask.strip() or not isinstance(inputs, dict) or \
            not isinstance(rule_file, bytes):
        return {**fallback, "reason": "request or candidate set unavailable"}
    if any(not isinstance(flow, dict) or not isinstance(flow.get("ask"), str)
           for flow in flows):
        return {**fallback, "reason": "candidate identity unavailable"}
    matches = [flow for flow in flows if flow["ask"] == ask]
    if not matches:
        return {**fallback, "reason": "no exact ask match"}
    if len(matches) != 1:
        return {**fallback, "reason": "ambiguous ask candidates"}
    flow = matches[0]
    try:
        structure = validate_flow(flow, registry)
        if not structure["valid"] or flow["lifecycle"] not in ("candidate", "shadow"):
            return {**fallback, "reason": "candidate structure or state unavailable"}
        if flow["sage_facts"] or any(
                node["type"] not in ("tool", "decision", "exit") or
                (node["type"] == "tool" and (
                    node["effect"] != "read" or
                    registry.get(node["tool"]).side_effect))
                for node in flow["nodes"].values()):
            return {**fallback, "reason": "candidate needs unsupported execution"}
        if not any(node["type"] == "exit" and node["route"] == "success"
                   for node in flow["nodes"].values()):
            return {**fallback, "reason": "candidate has no success exit"}
        if not prove_flow(flow, registry, rule_file)["verified"]:
            return {**fallback, "reason": "static rule proof unavailable"}
        if validate_value(inputs, flow["input_schema"]):
            return {**fallback, "reason": "typed slots missing or invalid"}
        types = {f"input.{key}": "number" if prop["type"] == "integer" else prop["type"]
                 for key, prop in flow["input_schema"]["properties"].items()
                 if prop["type"] in ("string", "number", "integer", "boolean")}
        facts = {f"input.{key}": value for key, value in inputs.items()}
        if evaluate_condition(flow["preconditions"], facts, types) is not True:
            return {**fallback, "reason": "preconditions false or unknown"}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {**fallback, "reason": "candidate contract unavailable"}
    return {"route": "flow_preview", "flow_id": flow["flow_id"],
            "flow_version": flow["version"], "reason": "exact ask and guards passed",
            "promotion_ready": False, "scope": "offline_admission_preview"}


@dataclass(frozen=True)
class RouteFixture:
    ask: str
    inputs: dict
    expected_route: str | None


def compare_route_fixtures(flows: list[dict], registry: Registry,
                           rule_file: bytes, fixtures: list[RouteFixture]) -> dict:
    """Count wrong routes and abstentions without treating labels as trusted."""
    if not isinstance(fixtures, list) or any(not isinstance(case, RouteFixture)
                                             for case in fixtures):
        raise ValueError("route fixtures must be a list of RouteFixture values")
    matrix = {expected: {actual: 0 for actual in ("flow", "agent")}
              for expected in ("flow", "agent", "unknown")}
    cases = []
    for case in fixtures:
        decision = preview_route(flows, registry, rule_file,
                                 ask=case.ask, inputs=case.inputs)
        expected = case.expected_route if case.expected_route in ("flow", "agent") else "unknown"
        actual = "flow" if decision["route"] == "flow_preview" else "agent"
        matrix[expected][actual] += 1
        cases.append({"ask": case.ask, "expected": expected, "actual": actual,
                      "flow_id": decision["flow_id"], "reason": decision["reason"]})
    labeled = sum(matrix[expected][actual] for expected in ("flow", "agent")
                  for actual in ("flow", "agent"))
    return {"scope": "caller_attested_offline_route_fixtures",
            "denominator": len(fixtures), "labeled": labeled,
            "unknown_labels": sum(matrix["unknown"].values()),
            "wrong_routes": matrix["agent"]["flow"],
            "abstentions": matrix["flow"]["agent"],
            "matrix": matrix, "cases": cases, "promotion_ready": False,
            "real_shadow_runs": 0,
            "scope_note": "Caller-attested fixture labels are not real shadow requests "
                          "and cannot establish a production wrong-route rate."}
