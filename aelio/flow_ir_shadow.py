"""Offline comparison report for a signed, committed read-only fixture corpus.

This report describes replay evidence in shadow-style terms. It does not
observe live requests, route traffic, or count toward the real shadow gate.
"""
from __future__ import annotations

from .flow_ir_manifest import replay_readonly_from_manifest


def compare_readonly_fixture(svc, flow: dict, registry, rule_file: bytes,
                             manifest: bytes, context_factory, *, outcome_of,
                             outcome_version: str, authority_key: bytes) -> dict:
    """Compare a candidate with signed held-out runs, counting every unknown.

    The manifest verifier checks its external HMAC and committed rows before
    any fixture dispatch. A refused manifest has no trusted denominator.
    """
    replay = replay_readonly_from_manifest(
        svc, flow, registry, rule_file, manifest, context_factory,
        outcome_of=outcome_of, outcome_version=outcome_version,
        authority_key=authority_key)
    denominator = replay.selected_run_count if replay.manifest_verified else None
    evidence_valid = (replay.manifest_verified and replay.evidence_stable and
                      not any("flow or registry changed" in blocker or
                              "replay evidence differs" in blocker
                              for blocker in replay.blockers))
    cases = replay.cases if evidence_valid else [
        {"trace_id": case.get("trace_id"), "status": "unknown",
         "reason": "comparison evidence invalidated",
         "receipt_ids": case.get("receipt_ids", [])}
        for case in replay.cases]
    routes = {"flow": 0, "agent": 0, "human": 0, "unknown": 0}
    outcomes = {"match": 0, "mismatch": 0, "unknown": 0}
    results = {"match": 0, "mismatch": 0, "unknown": 0}
    unknown_cases = 0
    for case in cases:
        route = case.get("route")
        routes[route if route in ("flow", "agent", "human") else "unknown"] += 1
        if case.get("status") == "unknown":
            outcomes["unknown"] += 1
            results["unknown"] += 1
            unknown_cases += 1
        else:
            for counts, field in ((outcomes, "outcome_match"),
                                  (results, "result_match")):
                value = case.get(field)
                counts["match" if value is True else
                       "mismatch" if value is False else "unknown"] += 1
            if case.get("outcome_match") is None or case.get("result_match") is None:
                unknown_cases += 1
    # A replay can stop before reporting every selected case. Those cases are
    # unknown, never agreement or an implicit agent route.
    unreported = max(0, (denominator or 0) - len(cases))
    routes["unknown"] += unreported
    outcomes["unknown"] += unreported
    results["unknown"] += unreported
    unknown_cases += unreported
    ask = flow.get("ask") if isinstance(flow, dict) else None
    by_ask = {ask: {"denominator": denominator, "routes": routes.copy(),
                    "outcomes": outcomes.copy(), "results": results.copy(),
                    "abstentions": routes["agent"] + routes["human"],
                    "unknown_cases": unknown_cases}} if ask and denominator else {}
    return {
        "scope": "offline_signed_fixture_comparison",
        "ask": ask,
        "flow_id": flow.get("flow_id") if isinstance(flow, dict) else None,
        "flow_version": flow.get("version") if isinstance(flow, dict) else None,
        "denominator": denominator,
        "executed": replay.executed,
        "routes": routes,
        "outcomes": outcomes,
        "results": results,
        "abstentions": routes["agent"] + routes["human"],
        "unknown_cases": unknown_cases,
        "by_ask": by_ask,
        "outcome_agreement": replay.outcome_agreement if evidence_valid else None,
        "result_agreement": replay.result_agreement if evidence_valid else None,
        "comparison_passed": replay.passed and evidence_valid,
        "comparison_evidence_valid": evidence_valid,
        "promotion_ready": False,
        "provenance": {
            "evidence_digest": replay.evidence_digest,
            "flow_digest": replay.flow_digest,
            "rule_digest": replay.rule_digest,
            "registry_digest": replay.registry_digest,
            "outcome_version": replay.outcome_version,
            "signed_manifest_verified_pre_dispatch": replay.manifest_verified,
            "committed_evidence_stable_after_replay": replay.evidence_stable,
        },
        "cases": cases,
        "blockers": replay.blockers,
        "scope_note": "Fixture comparisons are offline evidence, not real shadow runs. "
                      "They count as zero of the required 200 real shadow runs and "
                      "cannot authorize promotion or live routing. No ineligible "
                      "requests were tested, so wrong-route rates are unavailable.",
        "expected_route_coverage": False,
    }
