"""Aligned historical evidence produces only an offline read-only candidate."""
from dataclasses import replace

from aelio.catalog import Catalog
from aelio.control import PolicyGate, RunContext
from aelio.flow_ir_compiler import RecordedStep, TrainingTrace, compile_readonly
from aelio.flow_ir_executor import execute_readonly
from aelio.otlp import Tracer
from aelio.tools import Registry, ToolSpec


def _schema(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


INPUTS = _schema({"customer": {"type": "string"}})
RULES = b"constraints:\n  - {id: R1, type: precedence, require: find_account, before: read_balance}\n"


def _registry():
    tools = Registry("test-compiler-v1")
    tools.add(ToolSpec("find_account", lambda _, a: {"account": f"acct:{a['customer']}"},
                       _schema({"customer": {"type": "string"}}),
                       _schema({"account": {"type": "string"}}), max_retries=0))
    tools.add(ToolSpec("read_balance", lambda _, a: {"balance": 42},
                       _schema({"account": {"type": "string"},
                                "currency": {"type": "string"}}),
                       _schema({"balance": {"type": "integer"}}), max_retries=0))
    return tools


def _trace(n):
    customer = f"customer-{n}"
    account = f"acct:{customer}"
    return TrainingTrace(
        f"trace-{n}", "Read balance", {"customer": customer},
        (RecordedStep("find_account", {"customer": customer}, {"account": account}),
         RecordedStep("read_balance", {"account": account, "currency": "USD"},
                      {"balance": 42})), "resolved")


def _compile(traces=None, tools=None, rules=RULES, **kwargs):
    return compile_readonly(traces if traces is not None else [_trace(1), _trace(2)],
                            tools or _registry(), rules, flow_id="balance_lookup",
                            version=1, ask="Read balance", owner="support",
                            input_schema=INPUTS, **kwargs)


def test_compiles_typed_slots_and_prior_outputs_then_previews_through_gate(tmp_path):
    tools = _registry()
    result = _compile(tools=tools)
    assert result.candidate_ready and not result.promotion_ready, result.to_dict()
    assert result.proof["verified"] and result.proof["paths_checked"] == 3
    flow = result.flow
    assert flow["lifecycle"] == "candidate"
    assert flow["source_trace_ids"] == ["trace-1", "trace-2"]
    assert flow["nodes"]["step_1"]["arguments"]["customer"] == {
        "ref": "input.customer"}
    assert flow["nodes"]["step_2"]["arguments"]["account"] == {
        "ref": "nodes.step_1.output.account"}
    assert flow["nodes"]["step_2"]["arguments"]["currency"] == {"value": "USD"}
    assert _compile().flow == flow  # output does not depend on registry function identity

    cat = Catalog(str(tmp_path / "candidate.sqlite"))
    tracer = Tracer(lambda _: None, "compiler-test")
    ctx = RunContext(cat, tracer, None, tools, PolicyGate(cat, tools.version),
                     "a" * 32, None, "task-1", "run-1", latency_scale=0)
    ctx.root = tracer.start("preview", ctx.trace_id)
    preview = execute_readonly(flow, {"customer": "customer-3"}, ctx,
                               request_id="request-3", rule_file=RULES)
    assert preview["route"] == "flow" and preview["result"] == {"balance": 42}
    assert preview["promotion_ready"] is False
    assert cat.q1("SELECT COUNT(*) n FROM receipts WHERE run_id=? AND revoked_ns IS NOT NULL",
                  (ctx.run_id,))["n"] == 2
    cat.close()


def test_missing_outcome_failed_step_unstable_order_and_write_all_block():
    base = _trace(2)
    assert "explicit resolved outcome" in str(_compile([_trace(1), replace(base, outcome=None)]).blockers)
    failed = replace(base.steps[0], ok=False)
    assert "failed or untyped evidence" in str(_compile([
        _trace(1), replace(base, steps=(failed, base.steps[1]))]).blockers)
    assert "tool order differs" in str(_compile([
        _trace(1), replace(base, steps=tuple(reversed(base.steps)))]).blockers)
    tools = _registry()
    tools.add(ToolSpec("find_account", lambda *_: {},
                       _schema({"customer": {"type": "string"}}),
                       _schema({"account": {"type": "string"}}),
                       side_effect=True, idempotent=True, reconcile=lambda *_: None))
    assert "registered read tool" in str(_compile(tools=tools).blockers)


def test_changing_argument_without_unique_binding_abstains():
    base = _trace(2)
    changed = replace(base.steps[1], arguments={"account": "unseen-account", "currency": "USD"})
    assert "0 exact typed bindings" in str(_compile([
        _trace(1), replace(base, steps=(base.steps[0], changed))]).blockers)

    duplicate_inputs = _schema({"customer": {"type": "string"},
                                "duplicate": {"type": "string"}})
    traces = [replace(t, inputs={"customer": t.inputs["customer"],
                                  "duplicate": t.inputs["customer"]}) for t in (_trace(1), _trace(2))]
    ambiguous = compile_readonly(traces, _registry(), RULES, flow_id="balance_lookup",
                                 version=1, ask="Read balance", owner="support",
                                 input_schema=duplicate_inputs)
    assert "2 exact typed bindings" in str(ambiguous.blockers)
    assert ambiguous.flow is None


def test_invariant_argument_matching_a_slot_is_bound_to_that_slot():
    inputs = _schema({"customer": {"type": "string"},
                      "currency": {"type": "string"}})
    traces = [replace(t, inputs={"customer": t.inputs["customer"],
                                  "currency": "USD"}) for t in (_trace(1), _trace(2))]
    result = compile_readonly(traces, _registry(), RULES, flow_id="balance_lookup",
                              version=1, ask="Read balance", owner="support",
                              input_schema=inputs)
    assert result.candidate_ready, result.blockers
    assert result.flow["nodes"]["step_2"]["arguments"]["currency"] == {
        "ref": "input.currency"}


def test_rule_violation_or_missing_rules_never_makes_a_ready_candidate():
    violation = b"constraints:\n  - {id: P1, type: prohibition, never: read_balance, after: find_account}\n"
    result = _compile(rules=violation)
    assert result.flow and result.proof["violations"]
    assert not result.candidate_ready and not result.promotion_ready
    assert not _compile(rules=b"constraints: []\n").candidate_ready
    assert _compile(rules=b"").flow is None


def test_compiled_candidate_snapshots_evidence_and_rejects_malformed_schema():
    traces = [_trace(1), _trace(2)]
    input_schema = _schema({"customer": {"type": "string"}})
    result = compile_readonly(traces, _registry(), RULES, flow_id="balance_lookup",
                              version=1, ask="Read balance", owner="support",
                              input_schema=input_schema)
    assert result.candidate_ready
    input_schema["properties"]["customer"]["type"] = "number"
    traces[0].steps[1].arguments["currency"] = "EUR"
    assert result.flow["input_schema"]["properties"]["customer"]["type"] == "string"
    assert result.flow["nodes"]["step_2"]["arguments"]["currency"] == {"value": "USD"}

    malformed = _schema({"customer": {"type": "string"}}, required=[[]])
    rejected = compile_readonly([_trace(1), _trace(2)], _registry(), RULES,
                                flow_id="balance_lookup", version=1,
                                ask="Read balance", owner="support",
                                input_schema=malformed)
    assert rejected.flow is None and rejected.blockers
