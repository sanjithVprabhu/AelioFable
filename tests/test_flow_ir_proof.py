"""Every v2 control path, including post-dispatch errors, must satisfy rules."""
from copy import deepcopy
from hashlib import sha256

from aelio.demo.tools import registry
from aelio.flow_ir_proof import prove_flow


def _schema(properties, required=()):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


def _rules(body):
    return ("constraints:\n" + body).encode("utf-8")


def _flow(rule_file):
    return {
        "schema_version": 2, "flow_id": "verify_support", "version": 1,
        "ask": "Verify a support request", "owner": "support",
        "input_schema": _schema({"category": {"type": "string"},
                                 "request_id": {"type": "string"}},
                                ("category", "request_id")),
        "sage_facts": {"eligible": "boolean"},
        "preconditions": {"fact": "input.category", "op": "known", "value": True},
        "source_trace_ids": ["trace-1"], "rule_digest": sha256(rule_file).hexdigest(),
        "lifecycle": "candidate", "approver": None,
        "limits": {"deadline_ms": 10000, "max_model_tokens": 1000},
        "start": "verify",
        "nodes": {
            "verify": {"type": "tool", "tool": "get_preferences", "effect": "read",
                       "arguments": {"customer_id": {"ref": "input.request_id"}},
                       "timeout_ms": 1000, "next": "choose", "on_error": "agent"},
            "choose": {"type": "decision",
                       "condition": {"fact": "sage.eligible", "op": "eq", "value": True},
                       "on_true": "lookup", "on_false": "agent", "on_unknown": "agent"},
            "lookup": {"type": "tool", "tool": "search_catalog", "effect": "read",
                       "arguments": {"category": {"ref": "input.category"}},
                       "timeout_ms": 1000, "next": "success", "on_error": "agent"},
            "success": {"type": "exit", "route": "success"},
            "agent": {"type": "exit", "route": "agent"},
        },
    }


def _write(next_node, on_error):
    return {"type": "tool", "tool": "issue_refund", "effect": "write",
            "arguments": {"order_id": {"value": "order-1"},
                          "idempotency_key": {"ref": "input.request_id"}},
            "idempotency_key": {"ref": "input.request_id"},
            "receipt": "refund-receipt-v1", "reconciliation": "lookup-refund-v1",
            "timeout_ms": 1000, "next": next_node, "on_error": on_error}


def test_proves_every_serial_branch_and_error_exit_without_promotion():
    raw = _rules("  - {id: R1, type: precedence, require: get_preferences, "
                 "before: search_catalog}\n")
    proof = prove_flow(_flow(raw), registry(), raw)
    assert proof["verified"], proof
    assert proof["paths_checked"] >= 3
    assert proof["promotion_ready"] is False


def test_exact_rule_bytes_are_bound_by_digest():
    raw = _rules("  - {id: R1, type: precedence, require: get_preferences, "
                 "before: search_catalog}\n")
    flow = _flow(raw)
    proof = prove_flow(flow, registry(), raw + b" ")
    assert not proof["verified"]
    assert "digest" in str(proof["unproven"])


def test_side_effect_is_counted_even_when_tool_returns_error():
    raw = _rules("  - {id: C1, type: cost, max_tool_repeats: 1}\n")
    flow = _flow(raw)
    flow["nodes"]["verify"] = _write("choose", "second_refund")
    flow["nodes"]["second_refund"] = _write("agent", "agent")
    proof = prove_flow(flow, registry(), raw)
    assert not proof["verified"]
    assert any(v["path"] == ["issue_refund", "issue_refund"] for v in proof["violations"])


def test_bounded_loop_counts_repeated_tool_attempts_and_body_error():
    raw = _rules("  - {id: C1, type: cost, max_tool_repeats: 2}\n")
    flow = _flow(raw)
    flow["nodes"] = {
        "loop": {"type": "loop", "max_iterations": 3,
                 "body": [{"type": "tool", "tool": "search_catalog", "effect": "read",
                           "arguments": {"category": {"ref": "input.category"}},
                           "timeout_ms": 1000, "on_error": "agent"}],
                 "until": {"fact": "sage.eligible", "op": "eq", "value": True},
                 "next": "success", "on_unknown": "agent", "on_exhausted": "agent"},
        "success": {"type": "exit", "route": "success"},
        "agent": {"type": "exit", "route": "agent"},
    }
    flow["start"] = "loop"
    proof = prove_flow(flow, registry(), raw)
    assert not proof["verified"]
    assert any(v["path"] == ["search_catalog"] * 3 for v in proof["violations"])


def test_unsupported_rules_invalid_graph_and_path_explosion_fail_closed():
    raw = _rules("  - {id: V1, type: value, "
                 "assert: 'issue_refund.amount <= order.total'}\n")
    assert "richer proof" in str(prove_flow(_flow(raw), registry(), raw)["unproven"])

    raw = _rules("  - {id: R1, type: prohibition, never: issue_refund, "
                 "after: search_catalog}\n")
    broken = deepcopy(_flow(raw))
    broken["nodes"]["lookup"]["next"] = "choose"
    assert "invalid Flow IR" in str(prove_flow(broken, registry(), raw)["unproven"])

    capped = prove_flow(_flow(raw), registry(), raw, max_paths=1)
    assert not capped["verified"]
    assert "path count exceeds" in str(capped["unproven"])


def test_malformed_rule_file_is_unproven_instead_of_crashing():
    raw = _rules("  - {id: V1, type: value, assert: 123}\n")
    proof = prove_flow(_flow(raw), registry(), raw)
    assert not proof["verified"]
    assert "invalid declared rule file" in str(proof["unproven"])


def test_zero_iteration_loop_cannot_fake_a_required_predecessor():
    raw = _rules("  - {id: R1, type: precedence, require: search_catalog, "
                 "before: issue_refund}\n")
    flow = _flow(raw)
    flow["nodes"] = {
        "loop": {"type": "loop", "max_iterations": 2,
                 "body": [{"type": "tool", "tool": "search_catalog", "effect": "read",
                           "arguments": {"category": {"ref": "input.category"}},
                           "timeout_ms": 1000, "on_error": "agent"}],
                 "until": {"fact": "sage.eligible", "op": "eq", "value": True},
                 "next": "refund", "on_unknown": "agent", "on_exhausted": "agent"},
        "refund": _write("success", "agent"),
        "success": {"type": "exit", "route": "success"},
        "agent": {"type": "exit", "route": "agent"},
    }
    flow["start"] = "loop"
    proof = prove_flow(flow, registry(), raw)
    assert not proof["verified"]
    assert any(v["path"] == ["issue_refund"] for v in proof["violations"])
