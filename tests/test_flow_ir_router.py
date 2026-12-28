"""Offline admission must abstain whenever a route is uncertain."""
from copy import deepcopy

from aelio.flow_ir_router import RouteFixture, compare_route_fixtures, preview_route
from test_flow_ir_replay import RULES, _flow, _setup


def _route(flows, registry, ask="Read item", inputs=None, rules=RULES):
    return preview_route(flows, registry, rules, ask=ask,
                         inputs={"item": "item-1"} if inputs is None else inputs)


def test_exact_typed_proven_candidate_is_only_preview_selected(tmp_path):
    catalog, registry, _, calls = _setup(tmp_path)
    try:
        decision = _route([_flow()], registry)
        assert decision["route"] == "flow_preview"
        assert decision["flow_id"] == "read_replay"
        assert decision["promotion_ready"] is False
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()


def test_unknown_ask_slots_guards_and_ambiguous_candidates_fall_back(tmp_path):
    catalog, registry, _, calls = _setup(tmp_path)
    try:
        flow = _flow()
        assert _route([flow], registry, ask="Other")["reason"] == "no exact ask match"
        assert _route([flow], registry, inputs={})["reason"] == "typed slots missing or invalid"
        assert _route([flow], registry, inputs={"item": 3})["route"] == "agent"
        assert _route([flow, deepcopy(flow)], registry)["reason"] == "ambiguous ask candidates"
        guarded = deepcopy(flow)
        guarded["preconditions"] = {"fact": "input.item", "op": "eq", "value": "other"}
        assert _route([guarded], registry)["reason"] == "preconditions false or unknown"
        optional = deepcopy(flow)
        optional["input_schema"]["required"] = []
        assert _route([optional], registry, inputs={})["reason"] == (
            "preconditions false or unknown")
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()


def test_stale_rules_unproven_rules_and_unsupported_nodes_abstain(tmp_path):
    catalog, registry, _, calls = _setup(tmp_path)
    try:
        flow = _flow()
        assert _route([flow], registry, rules=RULES + b" ")["reason"] == (
            "static rule proof unavailable")
        assert _route([flow], registry, rules=b"constraints: []\n")["route"] == "agent"
        live = deepcopy(flow)
        live["lifecycle"] = "live"
        assert _route([live], registry)["route"] == "agent"
        sage = deepcopy(flow)
        sage["sage_facts"] = {"eligible": "boolean"}
        assert _route([sage], registry)["reason"] == "candidate needs unsupported execution"
        no_success = deepcopy(flow)
        no_success["nodes"]["done"]["route"] = "agent"
        assert _route([no_success], registry)["reason"] == "candidate has no success exit"
        assert _route([{"ask": "Read item"}], registry)["route"] == "agent"
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()


def test_fixture_matrix_counts_wrong_route_abstention_and_unknown_labels(tmp_path):
    catalog, registry, _, calls = _setup(tmp_path)
    try:
        report = compare_route_fixtures([_flow()], registry, RULES, [
            RouteFixture("Read item", {"item": "one"}, "flow"),
            RouteFixture("Read item", {"item": "two"}, "agent"),
            RouteFixture("Read item", {}, "flow"),
            RouteFixture("Read item", {"item": "three"}, None),
            RouteFixture("Other", {"item": "four"}, "agent"),
        ])
        assert report["denominator"] == 5 and report["labeled"] == 4
        assert report["wrong_routes"] == report["abstentions"] == 1
        assert report["unknown_labels"] == 1
        assert report["matrix"] == {
            "flow": {"flow": 1, "agent": 1},
            "agent": {"flow": 1, "agent": 1},
            "unknown": {"flow": 1, "agent": 0},
        }
        assert report["promotion_ready"] is False and report["real_shadow_runs"] == 0
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()
