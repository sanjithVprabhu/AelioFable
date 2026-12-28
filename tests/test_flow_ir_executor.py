"""Read-only Flow IR v2 preview still passes every tool through the live gate."""
from copy import deepcopy
from hashlib import sha256
import time

import pytest

from aelio.catalog import Catalog, dumps, now_ns
from aelio.control import PolicyGate, RunContext
from aelio.executions import ExecutionBudget
from aelio.flow_ir_executor import execute_readonly
from aelio.otlp import Tracer
from aelio.tools import Registry, ToolSpec

RULES = b"constraints:\n  - {id: C1, type: cost, max_tool_repeats: 10}\n"


def _schema(properties, required=()):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


def _flow():
    return {
        "schema_version": 2, "flow_id": "read_preview", "version": 1,
        "ask": "Look up item", "owner": "test", "input_schema": _schema(
            {"item": {"type": "string"}}, ("item",)),
        "sage_facts": {}, "preconditions": {"fact": "input.item", "op": "known"},
        "source_trace_ids": ["source-1"], "rule_digest": sha256(RULES).hexdigest(),
        "lifecycle": "candidate", "approver": None,
        "limits": {"deadline_ms": 500, "max_model_tokens": 100},
        "start": "read", "nodes": {
            "read": {"type": "tool", "tool": "read_item", "effect": "read",
                     "arguments": {"item": {"ref": "input.item"}},
                     "timeout_ms": 100, "next": "choose", "on_error": "agent"},
            "choose": {"type": "decision",
                       "condition": {"fact": "nodes.read.output.ready", "op": "eq",
                                     "value": True},
                       "on_true": "done", "on_false": "agent", "on_unknown": "agent"},
            "done": {"type": "exit", "route": "success"},
            "agent": {"type": "exit", "route": "agent"},
        },
    }


def _setup(tmp_path, fn=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    tools = Registry("test-v1")
    tools.add(ToolSpec("read_item", fn or (lambda _, a: {"ready": True, "item": a["item"]}),
                       _schema({"item": {"type": "string"}}, ("item",)),
                       _schema({"ready": {"type": "boolean"},
                                "item": {"type": "string"}}, ("ready", "item")),
                       max_retries=0))
    cat = Catalog(str(tmp_path / "catalog.sqlite"))
    tracer = Tracer(lambda _: None, "preview-test")
    ctx = RunContext(cat, tracer, None, tools, PolicyGate(cat, tools.version),
                     "a" * 32, None, "task-1", "run-1", latency_scale=0)
    ctx.root = tracer.start("preview", ctx.trace_id)
    return cat, tools, ctx


def test_readonly_preview_dispatches_and_revokes_authorizing_receipt(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    out = execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "flow", out
    assert out["result"] == {"ready": True, "item": "book"}
    assert out["promotion_ready"] is False
    receipt = cat.q1("SELECT status,revoked_ns FROM receipts WHERE receipt_id=?",
                     (out["receipt_ids"][0],))
    assert receipt["status"] == "succeeded" and receipt["revoked_ns"] is not None
    cat.close()


def test_enforcing_gate_blocks_the_preview_tool(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    with cat.tx() as db:
        db.execute("INSERT INTO policies VALUES (?,?,?,?,?,?)",
                   ("deny-read", 1, dumps({"type": "deny_tool", "tool": "read_item"}),
                    "enforce", dumps({"agents": ["*"]}), now_ns()))
        db.execute("INSERT INTO policy_heads VALUES (?,?,?)", ("deny-read", 1, 1))
    out = execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and out["receipt_ids"]
    decision = cat.q1("SELECT verdict FROM gate_decisions WHERE run_id=?", (ctx.run_id,))
    assert decision["verdict"] == "block"
    cat.close()


def test_unknown_sage_write_and_nonfixture_fail_before_dispatch(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    flow = _flow()
    flow["sage_facts"] = {"eligible": "boolean"}
    assert execute_readonly(flow, {"item": "book"}, ctx,
                            request_id="request-1", rule_file=RULES)["route"] == "agent"
    flow = _flow()
    flow["nodes"]["read"]["effect"] = "write"
    assert execute_readonly(flow, {"item": "book"}, ctx,
                            request_id="request-1", rule_file=RULES)["route"] == "agent"
    ctx.fixture = False
    assert execute_readonly(_flow(), {"item": "book"}, ctx,
                            request_id="request-1", rule_file=RULES)["route"] == "agent"
    assert not cat.q("SELECT receipt_id FROM receipts")
    cat.close()


def test_non_json_input_cannot_be_coerced_into_a_valid_slot(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    flow = _flow()
    flow["input_schema"]["properties"]["tags"] = {
        "type": "array", "items": {"type": "string"}}
    out = execute_readonly(flow, {"item": "book", "tags": ("a",)}, ctx,
                           request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and "exact JSON" in out["reason"]
    assert not cat.q("SELECT receipt_id FROM receipts")
    cat.close()


def test_malformed_tool_output_and_false_fact_fallback(tmp_path):
    cat, _, ctx = _setup(tmp_path, fn=lambda _, _a: {"ready": "yes", "item": "book"})
    out = execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent"
    assert "output failed" in out["reason"]
    cat.close()

    cat, _, ctx = _setup(tmp_path / "second", fn=lambda _, a: {"ready": False,
                                                                "item": a["item"]})
    flow = deepcopy(_flow())
    out = execute_readonly(flow, {"item": "book"}, ctx, request_id="request-2", rule_file=RULES)
    assert out["route"] == "agent"
    cat.close()


def test_unknown_decision_honors_direct_human_exit_only(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    flow = _flow()
    flow["input_schema"]["properties"]["approval_code"] = {"type": "string"}
    flow["nodes"]["choose"]["condition"] = {
        "fact": "input.approval_code", "op": "eq", "value": "yes"}
    flow["nodes"]["human"] = {"type": "exit", "route": "human"}
    flow["nodes"]["choose"]["on_unknown"] = "human"
    out = execute_readonly(flow, {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "human", out
    assert cat.q1("SELECT revoked_ns FROM receipts LIMIT 1")["revoked_ns"] is not None

    flow["nodes"]["read2"] = {"type": "tool", "tool": "read_item", "effect": "read",
                              "arguments": {"item": {"ref": "input.item"}},
                              "timeout_ms": 100, "next": "done", "on_error": "agent"}
    del flow["nodes"]["human"]
    flow["nodes"]["choose"]["on_unknown"] = "read2"
    out = execute_readonly(flow, {"item": "book"}, ctx, request_id="request-2", rule_file=RULES)
    assert out["route"] == "agent"
    assert "unknown decision" in out["reason"]
    assert cat.q1("SELECT COUNT(*) n FROM receipts")["n"] == 2
    cat.close()


def test_generic_adapter_error_is_audited_and_prior_budget_is_not_overridden(tmp_path):
    def broken(_, _args):
        raise RuntimeError("adapter failed")

    cat, _, ctx = _setup(tmp_path, fn=broken)
    existing = ExecutionBudget({"deadline_ms": 100, "max_tool_attempts": 1})
    ctx.budget = existing
    refused = execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert refused["route"] == "agent" and ctx.budget is existing
    assert not cat.q("SELECT receipt_id FROM receipts")
    ctx.budget = None
    out = execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and ctx.budget is None
    receipt = cat.q1("SELECT status,error FROM receipts WHERE receipt_id=?",
                     (out["receipt_ids"][0],))
    assert receipt["status"] == "failed" and receipt["error"] == "RuntimeError"
    cat.close()


def test_read_timeout_falls_back_and_restores_budget(tmp_path):
    def slow(_, args):
        time.sleep(0.05)
        return {"ready": True, "item": args["item"]}

    cat, _, ctx = _setup(tmp_path, fn=slow)
    flow = _flow()
    flow["nodes"]["read"]["timeout_ms"] = 1
    out = execute_readonly(flow, {"item": "book"}, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and ctx.budget is None
    assert out["receipt_ids"]
    receipt = cat.q1("SELECT status FROM receipts WHERE receipt_id=?",
                     (out["receipt_ids"][0],))
    assert receipt["status"] == "failed"
    cat.close()


def test_exact_declared_rule_bytes_are_required_before_any_dispatch(tmp_path):
    cat, _, ctx = _setup(tmp_path)
    with pytest.raises(TypeError, match="rule_file"):
        execute_readonly(_flow(), {"item": "book"}, ctx, request_id="request-1")
    for raw in (RULES + b" ", b"constraints: ["):
        out = execute_readonly(_flow(), {"item": "book"}, ctx,
                               request_id="request-1", rule_file=raw)
        assert out["route"] == "agent"
        assert out["reason"] == "exact declared rule guard unavailable"
    assert not cat.q("SELECT receipt_id FROM receipts")
    cat.close()


def test_declared_rule_blocks_changed_second_tool_before_catalog_gate(tmp_path):
    calls = []
    flow = _flow()
    rules = b"constraints:\n  - {id: C1, type: cost, max_tool_repeats: 1}\n"
    flow["rule_digest"] = sha256(rules).hexdigest()
    flow["nodes"]["read"]["next"] = "second"
    flow["nodes"]["second"] = {
        "type": "tool", "tool": "other_read", "effect": "read",
        "arguments": {"item": {"ref": "input.item"}},
        "timeout_ms": 100, "next": "choose", "on_error": "agent",
    }

    def first(_, args):
        calls.append("read_item")
        flow["nodes"]["second"]["tool"] = "read_item"
        return {"ready": True, "item": args["item"]}

    cat, tools, ctx = _setup(tmp_path, fn=first)
    tools.add(ToolSpec("other_read", lambda _, a: calls.append("other_read") or
                       {"ready": True, "item": a["item"]},
                       _schema({"item": {"type": "string"}}, ("item",)),
                       _schema({"ready": {"type": "boolean"},
                                "item": {"type": "string"}}, ("ready", "item")),
                       max_retries=0))
    out = execute_readonly(flow, {"item": "book"}, ctx,
                           request_id="request-1", rule_file=rules)
    assert out["route"] == "agent" and "candidate changed" in out["reason"]
    assert calls == ["read_item"]
    assert len(out["receipt_ids"]) == 1
    assert cat.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    assert cat.q1("SELECT COUNT(*) n FROM gate_decisions")["n"] == 0
    cat.close()


def test_mutated_binding_cannot_dispatch_an_unproved_second_read(tmp_path):
    calls = []
    flow = _flow()
    flow["nodes"]["read"]["next"] = "second"
    flow["nodes"]["second"] = {
        "type": "tool", "tool": "read_item", "effect": "read",
        "arguments": {"item": {"ref": "input.item"}},
        "timeout_ms": 100, "next": "choose", "on_error": "agent",
    }

    def first(_, args):
        calls.append(args["item"])
        flow["nodes"]["second"]["arguments"]["item"] = {"value": "unproved-item"}
        return {"ready": True, "item": args["item"]}

    cat, _, ctx = _setup(tmp_path, fn=first)
    out = execute_readonly(flow, {"item": "book"}, ctx,
                           request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and "candidate changed" in out["reason"]
    assert calls == ["book"]
    assert len(out["receipt_ids"]) == 1
    assert cat.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    cat.close()


def test_mutated_input_cannot_change_later_decision(tmp_path):
    inp = {"item": "book"}

    def first(_, args):
        inp["item"] = "other"
        return {"ready": True, "item": args["item"]}

    cat, _, ctx = _setup(tmp_path, fn=first)
    flow = _flow()
    flow["nodes"]["choose"]["condition"] = {
        "fact": "input.item", "op": "eq", "value": "other"}
    out = execute_readonly(flow, inp, ctx, request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and "input changed" in out["reason"]
    assert len(out["receipt_ids"]) == 1
    cat.close()


def test_changed_registry_contract_blocks_later_dispatch(tmp_path):
    calls = []
    flow = _flow()
    flow["nodes"]["read"]["next"] = "second"
    flow["nodes"]["second"] = {
        "type": "tool", "tool": "read_item", "effect": "read",
        "arguments": {"item": {"ref": "input.item"}},
        "timeout_ms": 100, "next": "choose", "on_error": "agent",
    }
    registry = None

    def first(_, args):
        calls.append(args["item"])
        registry.get("read_item").schema_version = "changed"
        return {"ready": True, "item": args["item"]}

    cat, registry, ctx = _setup(tmp_path, fn=first)
    out = execute_readonly(flow, {"item": "book"}, ctx,
                           request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and "registry changed" in out["reason"]
    assert calls == ["book"]
    assert len(out["receipt_ids"]) == 1
    cat.close()


def test_swapped_gate_context_blocks_later_dispatch(tmp_path):
    calls = []
    flow = _flow()
    flow["nodes"]["read"]["next"] = "second"
    flow["nodes"]["second"] = {
        "type": "tool", "tool": "read_item", "effect": "read",
        "arguments": {"item": {"ref": "input.item"}},
        "timeout_ms": 100, "next": "choose", "on_error": "agent",
    }
    ctx = None

    def first(_, args):
        calls.append(args["item"])
        ctx.gate = PolicyGate(ctx.catalog, ctx.registry.version)
        return {"ready": True, "item": args["item"]}

    cat, _, ctx = _setup(tmp_path, fn=first)
    out = execute_readonly(flow, {"item": "book"}, ctx,
                           request_id="request-1", rule_file=RULES)
    assert out["route"] == "agent" and "context changed" in out["reason"]
    assert calls == ["book"] and len(out["receipt_ids"]) == 1
    cat.close()
