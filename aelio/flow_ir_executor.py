"""Fixture-only read-only executor for a validated Flow IR v2 candidate.

This is an execution probe, not a live router. It never runs writes, model
steps, approvals, loops or Sage-dependent decisions. Every supported tool
goes through the existing Dispatcher and PolicyGate. Preview receipts are
published revoked so they cannot authorize another action.
"""
from __future__ import annotations

import json
from copy import deepcopy

from .catalog import now_ns
from .conditions import evaluate as evaluate_condition
from .control import Cancelled, Dispatcher, RunContext
from .executions import BudgetExceeded, DeadlineExceeded, ExecutionBudget
from .flow_ir_v2 import validate_flow
from .flow_ir_rule_gate import DeclaredRuleGuard
from .tools import validate as validate_value


def _schema_types(flow: dict, registry) -> dict[str, str]:
    types = {}
    for key, prop in flow["input_schema"]["properties"].items():
        if prop["type"] in ("string", "number", "integer", "boolean"):
            types[f"input.{key}"] = "number" if prop["type"] == "integer" else prop["type"]
    for nid, node in flow["nodes"].items():
        if node["type"] != "tool":
            continue
        spec = registry.get(node["tool"])
        for key, prop in spec.output_schema.get("properties", {}).items():
            if prop.get("type") in ("string", "number", "integer", "boolean"):
                types[f"nodes.{nid}.output.{key}"] = (
                    "number" if prop["type"] == "integer" else prop["type"])
    return types


def _resolve(binding: dict, inp: dict, outputs: dict, request_id: str):
    if "value" in binding:
        return binding["value"]
    ref = binding["ref"]
    if ref == "context.request_id":
        return request_id
    if ref == "input":
        return inp
    if ref.startswith("input."):
        return inp[ref[6:]]
    parts = ref.split(".")
    if len(parts) in (3, 4) and parts[0] == "nodes" and parts[2] == "output":
        out = outputs[parts[1]]
        return out[parts[3]] if len(parts) == 4 else out
    raise KeyError(f"unsupported reference {ref!r}")


def _facts(inp: dict, outputs: dict) -> dict:
    facts = {f"input.{k}": v for k, v in inp.items()}
    for nid, out in outputs.items():
        if isinstance(out, dict):
            facts.update({f"nodes.{nid}.output.{k}": v for k, v in out.items()})
    return facts


def _fallback(reason: str, receipts: list[str], steps: int) -> dict:
    return {"route": "agent", "reason": reason, "result": None,
            "receipt_ids": receipts, "steps": steps, "promotion_ready": False}


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def execute_readonly(flow: dict, inp: dict, ctx: RunContext, *,
                     request_id: str, rule_file: bytes,
                     dispatcher: Dispatcher | None = None) -> dict:
    """Probe a read-only candidate and return a route for the caller to handle.

    Exact declared rule bytes are required and checked at each tool attempt.
    On `route='agent'` the caller invokes its existing agent path. This method
    deliberately does not call an arbitrary fallback function that could
    bypass the gate. It is limited to fixture traffic until the full v2
    promotion and fact-revision contracts exist.
    """
    receipts: list[str] = []
    if not ctx.fixture or not ctx.task_id or not ctx.run_id or not request_id:
        return _fallback("fixture, task and request identity required", receipts, 0)
    if ctx.budget is not None or ctx.execution_id is not None:
        return _fallback("preview cannot replace an active execution budget", receipts, 0)
    if ctx.gate.catalog is not ctx.catalog or ctx.gate.registry_version != ctx.registry.version:
        return _fallback("preview gate is not bound to the active catalog and registry",
                         receipts, 0)
    original_registry, original_gate, original_catalog = ctx.registry, ctx.gate, ctx.catalog
    original_run, original_task = ctx.run_id, ctx.task_id
    # Validate and execute a private JSON snapshot. A fixture adapter may keep
    # references to the caller's graph or inputs and mutate them during a call.
    # Neither those mutations nor a changed registry declaration may become an
    # unproved later dispatch or a successful preview result.
    source_flow, source_input = flow, inp
    try:
        flow_bytes, input_bytes = _canonical(flow), _canonical(inp)
        registry_bytes = _canonical({"version": ctx.registry.version,
                                     "tools": ctx.registry.public()})
        planned_flow, planned_input = json.loads(flow_bytes), json.loads(input_bytes)
        if flow != planned_flow or inp != planned_input:
            return _fallback("candidate or input is not an exact JSON value", receipts, 0)
        flow, inp = planned_flow, planned_input
    except (TypeError, ValueError, AttributeError):
        return _fallback("candidate, input or registry cannot be snapshotted", receipts, 0)

    def drift() -> str | None:
        if (ctx.registry is not original_registry or ctx.gate is not original_gate or
                ctx.catalog is not original_catalog or ctx.run_id != original_run or
                ctx.task_id != original_task or not ctx.fixture or
                ctx.gate.catalog is not original_catalog or
                ctx.gate.registry_version != original_registry.version):
            return "preview context changed during execution"
        try:
            if _canonical(source_flow) != flow_bytes:
                return "candidate changed during preview"
            if _canonical(source_input) != input_bytes:
                return "input changed during preview"
            if _canonical({"version": ctx.registry.version,
                           "tools": ctx.registry.public()}) != registry_bytes:
                return "registry changed during preview"
        except (TypeError, ValueError, AttributeError):
            return "candidate, input or registry changed during preview"
        return None

    checked = validate_flow(flow, ctx.registry)
    if not checked["valid"] or flow["lifecycle"] not in ("candidate", "shadow"):
        return _fallback("flow candidate structure invalid or not in preview state", receipts, 0)
    if flow["sage_facts"]:
        return _fallback("Sage fact decisions are not connected to the runtime gate", receipts, 0)
    try:
        guard = DeclaredRuleGuard(flow, ctx.registry, rule_file)
    except (KeyError, TypeError, ValueError, AttributeError):
        return _fallback("exact declared rule guard unavailable", receipts, 0)
    if any(node["type"] not in ("tool", "decision", "exit") or
           (node["type"] == "tool" and ctx.registry.get(node["tool"]).side_effect)
           for node in flow["nodes"].values()):
        return _fallback("unsupported or side-effecting node in read-only preview", receipts, 0)
    if not isinstance(inp, dict) or validate_value(inp, flow["input_schema"]):
        return _fallback("input does not match the flow schema", receipts, 0)
    types = _schema_types(flow, ctx.registry)
    if evaluate_condition(flow["preconditions"], _facts(inp, {}), types) is not True:
        return _fallback("entry preconditions false or unknown", receipts, 0)
    changed = drift()
    if changed:
        return _fallback(changed, receipts, 0)

    budget = ExecutionBudget({"deadline_ms": flow["limits"]["deadline_ms"],
                              "max_model_calls": 0, "max_tool_attempts": len(flow["nodes"]),
                              "max_fallbacks": 0})
    budget.start_segment()
    prior_budget = ctx.budget
    ctx.budget = budget
    receipt_start = len(ctx.receipts)
    dispatch = dispatcher or Dispatcher()
    outputs: dict = {}
    current = flow["start"]
    steps = 0
    try:
        while True:
            ctx.check_cancel()
            budget.check_deadline()
            changed = drift()
            if changed:
                return _fallback(changed, receipts, steps)
            steps += 1
            node = flow["nodes"][current]
            if node["type"] == "exit":
                route = node["route"]
                if route != "success":
                    return {"route": route, "reason": "flow exit", "result": None,
                            "receipt_ids": receipts, "steps": steps,
                            "promotion_ready": False}
                last = outputs[next(reversed(outputs))] if outputs else None
                return {"route": "flow", "reason": "preview completed", "result": last,
                        "receipt_ids": receipts, "steps": steps,
                        "promotion_ready": False}
            if node["type"] == "decision":
                verdict = evaluate_condition(node["condition"], _facts(inp, outputs), types)
                if verdict is None:
                    unknown = flow["nodes"][node["on_unknown"]]
                    if unknown["type"] == "exit" and unknown["route"] in ("agent", "human"):
                        return {"route": unknown["route"],
                                "reason": "decision fact unavailable or invalid",
                                "result": None, "receipt_ids": receipts, "steps": steps,
                                "promotion_ready": False}
                    return _fallback("unknown decision requires further work", receipts, steps)
                current = node["on_true"] if verdict else node["on_false"]
                continue
            if node["type"] != "tool":
                return _fallback("unsupported node at dispatch", receipts, steps)
            tool_name = node["tool"]
            spec = ctx.registry.get(tool_name)
            if spec is None or spec.side_effect:
                return _fallback("tool contract changed before dispatch", receipts, steps)
            violated = guard.admit(tool_name)
            if violated is not None:
                return _fallback(f"declared rule {violated} blocked fixture dispatch",
                                 receipts, steps)
            try:
                args = {key: deepcopy(_resolve(binding, inp, outputs, request_id))
                        for key, binding in node["arguments"].items()}
            except (KeyError, TypeError):
                return _fallback("required tool input unavailable", receipts, steps)
            # An unknown authority publishes the receipt revoked, even if the
            # read succeeds. A preview cannot establish an authorizing fact.
            outcome = dispatch.dispatch(ctx, tool_name, args, workflow_node=current,
                                        max_retries=0, timeout_s=node["timeout_ms"] / 1000,
                                        authority=f"preview:{ctx.run_id}:{current}")
            if outcome.receipt_id:
                receipts.append(outcome.receipt_id)
            changed = drift()
            if changed:
                return _fallback(changed, receipts, steps)
            if not outcome.ok:
                return _fallback(f"tool call failed or gate blocked: {outcome.category}",
                                 receipts, steps)
            if validate_value(outcome.result, spec.output_schema):
                return _fallback("tool output failed its declared schema", receipts, steps)
            outputs[current] = outcome.result
            current = node["next"]
    except (BudgetExceeded, DeadlineExceeded, Cancelled):
        return _fallback("execution budget, deadline or cancellation", receipts, steps)
    except Exception as exc:  # noqa: BLE001 - preview never turns a tool error into success
        # Dispatcher currently returns structured ToolError but may propagate
        # a generic adapter exception. Read-only preview can safely mark that
        # dangling attempt failed rather than leaving a started receipt.
        for receipt in ctx.receipts[receipt_start:]:
            rid = receipt.get("receipt_id")
            if rid and receipt.get("status") in ("requested", "allowed", "started"):
                with ctx.catalog.tx() as db:
                    db.execute("UPDATE receipts SET status='failed',transport_outcome='error',"
                               "error=?,updated_ns=? "
                               "WHERE receipt_id=? AND status IN "
                               "('requested','allowed','started')",
                               (type(exc).__name__, now_ns(), rid))
                receipt["status"] = "failed"
                receipts.append(rid)
        return _fallback(f"preview dispatch failed: {type(exc).__name__}", receipts, steps)
    finally:
        ctx.budget = prior_budget
        budget.end_segment()
