"""Shadow promotion evidence is measured on real eligible runs, fail closed."""
from dataclasses import replace

import pytest

from aelio.shadow_evidence import ShadowRun, assess


def _runs(n=200):
    return [ShadowRun(f"request-{i}", "A1", True, True, "resolved", "resolved",
                      ("read_order", "close_ticket"),
                      ("read_order", "close_ticket"),
                      source_trace_id=f"trace-{i}", flow_digest="flow@1:abc",
                      rule_digest="rules@1:def", observed_live=True) for i in range(n)]


def _assess(runs, *, side_effecting, **kwargs):
    return assess(runs, side_effecting=side_effecting, flow_digest="flow@1:abc",
                  rule_digest="rules@1:def", **kwargs)


def test_two_hundred_agreeing_runs_pass_with_confusion_counts():
    result = _assess(_runs(), side_effecting=True)
    assert result.passed, result.blockers
    assert result.route_agreement == 1
    assert result.outcome_agreement == 1
    assert result.side_effect_agreement == 1
    assert result.confusion_by_ask["A1"]["true_positive"] == 200


def test_below_minimum_and_abstentions_cannot_inflate_agreement():
    assert not _assess(_runs(199), side_effecting=False).passed
    runs = _runs()
    runs[0] = replace(runs[0], flow_route=False, flow_outcome=None,
                      flow_abstained=True)
    result = _assess(runs, side_effecting=False)
    assert result.confusion_by_ask["A1"]["false_negative"] == 1
    assert result.outcome_agreement == 199 / 200
    assert not _assess(runs[:1] + [replace(r, expected_route=False, flow_route=False,
                                         flow_outcome=None) for r in runs[1:]],
                      side_effecting=False).passed


def test_side_effect_order_must_match_every_run():
    runs = _runs()
    runs[2] = replace(runs[2], flow_effects=("close_ticket", "read_order"))
    result = _assess(runs, side_effecting=True)
    assert not result.passed
    assert result.side_effect_agreement == 199 / 200
    assert "ordered side effects differ from the agent" in result.blockers


def test_one_ineligible_side_effecting_route_blocks_even_above_99_percent():
    runs = _runs()
    runs.append(ShadowRun("wrong-route", "A2", False, True, "denied", "refunded",
                          (), ("issue_refund",), source_trace_id="trace-wrong",
                          flow_digest="flow@1:abc", rule_digest="rules@1:def",
                          observed_live=True))
    result = _assess(runs, side_effecting=True)
    assert result.route_agreement > 0.99
    assert not result.passed
    assert "side-effecting flow routed an ineligible request" in result.blockers
    assert result.confusion_by_ask["A2"]["false_positive"] == 1


def test_side_effect_evidence_must_be_explicit_and_cover_an_effect():
    runs = [replace(r, agent_effects=None, flow_effects=None) for r in _runs()]
    result = _assess(runs, side_effecting=True)
    assert not result.passed
    assert "ordered side-effect evidence missing" in result.blockers
    runs = [replace(r, agent_effects=(), flow_effects=()) for r in _runs()]
    assert "no observed side-effecting cases" in _assess(runs, side_effecting=True).blockers


def test_missing_evidence_duplicate_ids_and_gate_hit_block():
    runs = _runs()
    runs[0] = replace(runs[0], agent_outcome=None, gate_hit=True)
    runs[1] = replace(runs[1], request_id=runs[2].request_id)
    result = _assess(runs, side_effecting=False)
    assert not result.passed
    assert "missing route, ask or outcome evidence" in result.blockers
    assert "request IDs missing or duplicated" in result.blockers
    assert "runtime gate hit during shadow observation" in result.blockers


def test_threshold_is_inclusive_and_three_disagreements_fail():
    runs = _runs()
    for i in (0, 1):
        runs[i] = replace(runs[i], flow_outcome="different")
    assert _assess(runs, side_effecting=False).passed
    runs[2] = replace(runs[2], flow_outcome="different")
    assert not _assess(runs, side_effecting=False).passed


def test_threshold_floor_unknown_and_malformed_labels_cannot_pass():
    with pytest.raises(ValueError):
        _assess(_runs(1), side_effecting=False, min_runs=1)
    with pytest.raises(ValueError):
        _assess(_runs(), side_effecting=False, min_agreement=0.9)
    runs = [replace(r, agent_outcome="unknown", flow_outcome="unknown") for r in _runs()]
    assert not _assess(runs, side_effecting=False).passed
    runs = [replace(r, expected_route="true", flow_route="true") for r in _runs()]
    assert "malformed shadow observation" in _assess(runs, side_effecting=False).blockers
    runs = _runs()
    runs[0] = replace(runs[0], flow_abstained=True)
    assert "inconsistent flow route and abstention evidence" in _assess(
        runs, side_effecting=False).blockers


def test_trace_and_version_provenance_is_required():
    runs = _runs()
    runs[0] = replace(runs[0], observed_live=False, flow_digest="other",
                      source_trace_id=runs[1].source_trace_id)
    result = _assess(runs, side_effecting=False)
    assert not result.passed
    assert "non-live or duplicate source trace evidence" in result.blockers
    assert "flow or rule version mismatch" in result.blockers
    assert result.to_dict()["promotion_ready"] is False


def test_rare_ask_failure_cannot_hide_in_total_agreement():
    runs = _runs()
    runs.append(replace(runs[0], request_id="rare-request", source_trace_id="rare-trace",
                        ask_id="A2", flow_outcome="wrong"))
    result = _assess(runs, side_effecting=False)
    assert result.outcome_agreement > 0.99
    assert not result.passed
    assert "ask A2 agreement below 99%" in result.blockers
