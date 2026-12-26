"""Flow IR v2 structure is typed, bounded and never a promotion certificate."""
from copy import deepcopy

from aelio.demo.tools import registry
from aelio.flow_ir_v2 import validate_flow
from aelio.tools import ToolSpec


def _schema(properties, required=()):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


def _flow():
    return {
        "schema_version": 2, "flow_id": "support_lookup", "version": 1,
        "ask": "Look up a support item", "owner": "support-team",
        "input_schema": _schema({"category": {"type": "string"},
                                 "request_id": {"type": "string"}},
                                ("category", "request_id")),
        "sage_facts": {"eligible": "boolean"},
        "preconditions": {"fact": "input.category", "op": "known", "value": True},
        "source_trace_ids": ["trace-1"], "rule_digest": "rules-v1-hash",
        "lifecycle": "candidate", "approver": None,
        "limits": {"deadline_ms": 10000, "max_model_tokens": 1000},
        "start": "choose",
        "nodes": {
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


def _errors(flow):
    return validate_flow(flow, registry())["errors"]


def test_serial_typed_candidate_is_structurally_valid_but_not_promoted():
    result = validate_flow(_flow(), registry())
    assert result["valid"], result
    assert result["promotion_ready"] is False
    assert set(result["order"]) == set(_flow()["nodes"])


def test_missing_unknown_branch_unbounded_back_edge_and_orphan_fail_closed():
    flow = _flow()
    del flow["nodes"]["choose"]["on_unknown"]
    assert any("on_unknown" in e for e in _errors(flow))

    flow = _flow()
    flow["nodes"]["lookup"]["next"] = "choose"
    assert any("unbounded back edge" in e for e in _errors(flow))

    flow = _flow()
    flow["nodes"]["orphan"] = {"type": "exit", "route": "human"}
    assert any("unreachable" in e for e in _errors(flow))


def test_write_requires_registry_capabilities_key_receipt_and_reconciliation():
    flow = _flow()
    flow["nodes"]["lookup"] = {
        "type": "tool", "tool": "issue_refund", "effect": "write",
        "arguments": {"order_id": {"value": "order-1"},
                      "idempotency_key": {"ref": "input.request_id"}},
        "timeout_ms": 1000, "idempotency_key": {"ref": "input.request_id"},
        "receipt": "refund-receipt-v1", "reconciliation": "lookup-refund-by-key-v1",
        "next": "success", "on_error": "agent",
    }
    assert not _errors(flow), _errors(flow)
    for field in ("idempotency_key", "receipt", "reconciliation"):
        bad = deepcopy(flow)
        del bad["nodes"]["lookup"][field]
        assert any(field in e for e in _errors(bad)), field


def test_typed_bindings_and_output_availability():
    flow = _flow()
    flow["nodes"]["lookup"]["arguments"]["category"] = {"ref": "input.request_id"}
    assert not _errors(flow)  # both declared string slots
    flow["input_schema"]["properties"]["request_id"] = {"type": "number"}
    assert any("does not match" in e for e in _errors(flow))

    flow = _flow()
    flow["nodes"]["choose"]["condition"] = {
        "fact": "nodes.lookup.output.item", "op": "eq", "value": "x"}
    assert any("not guaranteed" in e or "unknown fact" in e for e in _errors(flow))


def test_bounded_loop_and_model_step():
    flow = _flow()
    flow["nodes"]["retry"] = {
        "type": "loop", "max_iterations": 3,
        "body": [{"type": "tool", "tool": "search_catalog", "effect": "read",
                  "arguments": {"category": {"ref": "input.category"}},
                  "timeout_ms": 1000, "on_error": "agent"}],
        "until": {"fact": "sage.eligible", "op": "eq", "value": True},
        "next": "model", "on_unknown": "agent", "on_exhausted": "agent",
    }
    flow["nodes"]["model"] = {
        "type": "model", "prompt_version": "support-answer@1",
        "input_schema": _schema({"category": {"type": "string"}}, ("category",)),
        "inputs": {"category": {"ref": "input.category"}},
        "output_schema": _schema({"answer": {"type": "string"}}, ("answer",)),
        "max_tokens": 100, "timeout_ms": 1000, "validator": "answer-schema@1",
        "next": "success", "on_error": "agent",
    }
    flow["nodes"]["lookup"]["next"] = "retry"
    assert not _errors(flow), _errors(flow)
    flow["nodes"]["retry"]["max_iterations"] = 0
    assert any("max_iterations" in e for e in _errors(flow))


def test_approval_denies_by_default_and_live_state_is_not_certified():
    flow = _flow()
    flow["nodes"]["approve"] = {
        "type": "approval", "prompt": "Approve this action", "timeout_ms": 1000,
        "default": "deny", "on_approve": "success", "on_deny": "agent",
    }
    flow["nodes"]["lookup"]["next"] = "approve"
    assert not _errors(flow)
    flow["nodes"]["approve"]["default"] = "approve"
    assert any("default" in e for e in _errors(flow))
    flow["nodes"]["approve"]["default"] = "deny"
    flow["lifecycle"] = "live"
    assert any("cannot certify live" in e for e in _errors(flow))


def test_model_ceiling_counts_the_whole_path_and_schema_is_recursive():
    flow = _flow()
    model = {
        "type": "model", "prompt_version": "answer@1",
        "input_schema": _schema({}, ()), "inputs": {},
        "output_schema": _schema({"answer": {"type": "string"}}, ("answer",)),
        "max_tokens": 600, "timeout_ms": 1000, "validator": "answer@1",
        "next": "success", "on_error": "agent",
    }
    flow["nodes"]["first"] = deepcopy(model)
    flow["nodes"]["first"]["next"] = "second"
    flow["nodes"]["second"] = deepcopy(model)
    flow["nodes"]["lookup"]["next"] = "first"
    assert any("total ceiling" in e for e in _errors(flow))
    flow["nodes"]["second"]["max_tokens"] = 300
    assert not _errors(flow)
    flow["nodes"]["second"]["output_schema"]["properties"]["bad"] = {
        "type": "array"}
    assert any("items" in e for e in _errors(flow))


def test_malformed_condition_cannot_crash_validator():
    flow = _flow()
    flow["nodes"]["choose"]["condition"] = {"fact": [], "op": "eq", "value": True}
    assert not validate_flow(flow, registry())["valid"]


def test_write_without_registry_reconciliation_is_rejected():
    flow = _flow()
    flow["nodes"]["lookup"] = {
        "type": "tool", "tool": "unsafe_write", "effect": "write",
        "arguments": {}, "timeout_ms": 1000,
        "idempotency_key": {"ref": "input.request_id"},
        "receipt": "receipt@1", "reconciliation": "lookup@1",
        "next": "success", "on_error": "agent",
    }
    tools = registry()
    tools.add(ToolSpec("unsafe_write", lambda *_: {}, _schema({}), _schema({}),
                       side_effect=True, idempotent=False))
    assert any("needs idempotency and reconciliation" in e for e in
               validate_flow(flow, tools)["errors"])


def test_model_output_reference_requires_success_on_every_incoming_path():
    flow = _flow()
    flow["nodes"]["model"] = {
        "type": "model", "prompt_version": "answer@1",
        "input_schema": _schema({}), "inputs": {},
        "output_schema": _schema({"answer": {"type": "string"}}, ("answer",)),
        "max_tokens": 100, "timeout_ms": 1000, "validator": "answer@1",
        "next": "use", "on_error": "agent",
    }
    flow["nodes"]["use"] = {
        "type": "tool", "tool": "get_product_details", "effect": "read",
        "arguments": {"product_id": {"ref": "nodes.model.output.answer"}},
        "timeout_ms": 1000, "next": "success", "on_error": "agent",
    }
    flow["nodes"]["lookup"]["next"] = "model"
    assert not _errors(flow), _errors(flow)
    flow["nodes"]["model"]["on_error"] = "use"
    assert any("not guaranteed" in e for e in _errors(flow))


def test_inline_adapter_cannot_claim_bounded_tool_timeout():
    tools = registry()
    tools.add(ToolSpec("unbounded_read", lambda *_: {}, _schema({}), _schema({}),
                       isolation="inline"))
    flow = _flow()
    flow["nodes"]["lookup"] = {
        "type": "tool", "tool": "unbounded_read", "effect": "read", "arguments": {},
        "timeout_ms": 1000, "next": "success", "on_error": "agent",
    }
    assert any("inline adapter" in e for e in validate_flow(flow, tools)["errors"])


def test_write_inside_bounded_loop_remains_unproven():
    flow = _flow()
    flow["nodes"]["loop"] = {
        "type": "loop", "max_iterations": 2,
        "body": [{
            "type": "tool", "tool": "issue_refund", "effect": "write",
            "arguments": {"order_id": {"value": "order-1"},
                          "idempotency_key": {"ref": "input.request_id"}},
            "idempotency_key": {"ref": "input.request_id"},
            "receipt": "refund@1", "reconciliation": "lookup@1",
            "timeout_ms": 1000, "on_error": "agent",
        }],
        "until": {"fact": "sage.eligible", "op": "eq", "value": True},
        "next": "success", "on_unknown": "agent", "on_exhausted": "agent",
    }
    flow["nodes"]["lookup"]["next"] = "loop"
    assert any("write tools in bounded loops" in e for e in _errors(flow))


def test_unknown_schema_keywords_fail_closed_at_every_shape():
    flow = _flow()
    flow["input_schema"]["properties"]["category"]["unsafe"] = "x"
    assert any("unsupported schema fields" in e for e in _errors(flow))

    flow = _flow()
    flow["input_schema"]["unsafe"] = "x"
    assert any("unsupported schema fields" in e for e in _errors(flow))

    flow = _flow()
    flow["input_schema"]["properties"]["tags"] = {
        "type": "array", "items": {"type": "string", "unsafe": "x"}}
    assert any("unsupported schema fields" in e for e in _errors(flow))
