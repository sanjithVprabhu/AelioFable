"""Static proof must include error paths and refuse unsupported rules/graphs."""
from aelio.constraints import Rule
from aelio.demo.tools import registry
from aelio.static_rule_proof import prove
from aelio.workflows import template
from repair_helpers import ask_then_finish


def _serial():
    d = ask_then_finish()
    d["nodes"]["pre"] = {
        "type": "tool", "tool": "get_preferences",
        "arguments": {"customer_id": {"value": "cust_1"}},
        "next": "search", "on_error": "fallback",
    }
    d["start"] = "pre"
    return d


def test_precedence_proves_all_serial_exits():
    rule = Rule("R1", "precedence", {"require": "get_preferences",
                                        "before": "search_catalog"})
    proof = prove(_serial(), registry(), [rule])
    assert proof["verified"], proof
    assert proof["paths_checked"] >= 2


def test_missing_predecessor_fails_with_counterexample():
    rule = Rule("R1", "precedence", {"require": "get_preferences",
                                        "before": "search_catalog"})
    proof = prove(ask_then_finish(), registry(), [rule])
    assert not proof["verified"]
    assert proof["violations"][0]["path"] == ["search_catalog"]


def test_dynamic_rule_and_parallel_graph_remain_unproven():
    dynamic = Rule("R2", "value", {"assert": "issue_refund.amount <= order.total"})
    proof = prove(_serial(), registry(), [dynamic])
    assert not proof["verified"] and proof["unproven"]

    simple = Rule("R3", "prohibition", {"after": "search_catalog",
                                            "never": "issue_refund"})
    parallel = prove(template(), registry(), [simple])
    assert not parallel["verified"]
    assert "parallel execution order is not proven" in parallel["unproven"]


def test_path_limit_fails_closed():
    rule = Rule("R4", "prohibition", {"after": "search_catalog",
                                        "never": "issue_refund"})
    proof = prove(_serial(), registry(), [rule], max_paths=1)
    assert not proof["verified"]
    assert "path count exceeds 1" in proof["unproven"]
