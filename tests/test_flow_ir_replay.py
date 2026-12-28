"""Held-out replay is gated fixture evidence, not a live promotion shortcut."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256

from aelio.catalog import Catalog, dumps, now_ns
from aelio.control import PolicyGate, RunContext
from aelio.flow_ir_replay import ReplayCase, flow_digest, registry_digest, replay_readonly
from aelio.otlp import Tracer
from aelio.tools import Registry, ToolSpec


RULES = b"constraints:\n  - {id: R1, type: prohibition, after: read_item, never: write_item}\n"


def _schema(properties, required=()):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}


def _flow():
    return {
        "schema_version": 2, "flow_id": "read_replay", "version": 1,
        "ask": "Read item", "owner": "test", "input_schema": _schema(
            {"item": {"type": "string"}}, ("item",)),
        "sage_facts": {}, "preconditions": {"fact": "input.item", "op": "known"},
        "source_trace_ids": ["training-1"], "rule_digest": sha256(RULES).hexdigest(),
        "lifecycle": "candidate", "approver": None,
        "limits": {"deadline_ms": 2000, "max_model_tokens": 100},
        "start": "read", "nodes": {
            "read": {"type": "tool", "tool": "read_item", "effect": "read",
                     "arguments": {"item": {"ref": "input.item"}},
                     "timeout_ms": 500, "next": "done", "on_error": "agent"},
            "done": {"type": "exit", "route": "success"},
            "agent": {"type": "exit", "route": "agent"},
        },
    }


def _setup(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    calls = []
    tools = Registry("replay-registry@1")

    def read(_, args):
        calls.append(args["item"])
        return {"item": args["item"], "ready": True}

    tools.add(ToolSpec("read_item", read,
                       _schema({"item": {"type": "string"}}, ("item",)),
                       _schema({"item": {"type": "string"},
                                "ready": {"type": "boolean"}}, ("item", "ready")),
                       max_retries=0))
    catalog = Catalog(str(tmp_path / "replay.sqlite"))
    tracer = Tracer(lambda _: None, "replay-test")
    gate = PolicyGate(catalog, tools.version)

    def context(case):
        ctx = RunContext(catalog, tracer, None, tools, gate, "a" * 32, None,
                         "task-replay", "run-" + case.request_id, latency_scale=0)
        ctx.root = tracer.start("replay", ctx.trace_id)
        return ctx

    return catalog, tools, context, calls


def _cases(flow, tools, n=1):
    return [ReplayCase(f"heldout-{i}", f"request-{i}", flow["ask"],
                       {"item": f"item-{i}"}, {"item": f"item-{i}", "ready": True},
                       "ready", flow_digest(flow), sha256(RULES).hexdigest(),
                       registry_digest(tools)) for i in range(n)]


def _replay(flow, tools, cases, context, rules=RULES):
    return replay_readonly(flow, tools, rules, cases, context,
                           outcome_of=lambda payload: "ready" if payload["ready"] else "not_ready",
                           outcome_version="ready-outcome@1")


def test_replays_held_out_read_through_gate_and_reports_exact_agreement(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    result = _replay(flow, tools, _cases(flow, tools), context)
    assert result.passed and result.outcome_agreement == 1, result.to_dict()
    assert result.static_proof["verified"] and result.promotion_ready is False
    assert result.to_dict()["promotion_ready"] is False
    assert result.registry_digest == registry_digest(tools)
    assert result.outcome_version == "ready-outcome@1"
    assert calls == ["item-0"]
    assert catalog.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    assert catalog.q1("SELECT revoked_ns FROM receipts")["revoked_ns"] is not None
    catalog.close()


def test_leaked_duplicate_or_stale_provenance_prevents_all_dispatch(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    cases = _cases(flow, tools, 2)
    cases[0] = replace(cases[0], source_trace_id="training-1")
    cases[1] = replace(cases[1], source_trace_id="training-1")
    result = _replay(flow, tools, cases, context)
    assert not result.passed and "held-out trace IDs" in str(result.blockers)
    stale = _cases(flow, tools)
    stale[0] = replace(stale[0], flow_digest="stale")
    assert not _replay(flow, tools, stale, context).passed
    assert not calls and not catalog.q("SELECT receipt_id FROM receipts")
    catalog.close()


def test_missing_outcome_and_mismatched_rule_bytes_fail_closed(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    case = _cases(flow, tools)[0]
    unknown = replace(case, expected_result=None)
    result = _replay(flow, tools, [unknown], context)
    assert not result.passed and "missing recorded outcome" in result.blockers
    wrong_rules = _replay(flow, tools, _cases(flow, tools), context, RULES + b" ")
    assert not wrong_rules.passed and not wrong_rules.static_proof["verified"]
    assert not calls
    catalog.close()


def test_ask_registry_and_outcome_labels_are_bound_before_dispatch(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    case = _cases(flow, tools)[0]
    for changed in (replace(case, ask="Different ask"),
                    replace(case, registry_digest="old-registry"),
                    replace(case, expected_outcome="unknown")):
        result = _replay(flow, tools, [changed], context)
        assert not result.passed and result.executed == 0
    assert not calls
    catalog.close()


def test_unknown_outcome_evaluator_cannot_pass_on_matching_payload(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    result = replay_readonly(flow, tools, RULES, _cases(flow, tools), context,
                             outcome_of=lambda _payload: None,
                             outcome_version="unresolved@1")
    assert not result.passed and result.cases[0]["status"] == "unknown"
    assert result.outcome_agreement == 0 and calls == ["item-0"]
    catalog.close()


def test_context_or_tool_mutation_cannot_leave_stale_evidence_digest(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()

    def mutating_context(case):
        ctx = context(case)
        flow["owner"] = "changed during context creation"
        return ctx

    result = _replay(flow, tools, _cases(flow, tools), mutating_context)
    assert not result.passed and "flow or registry changed during replay" in result.blockers
    assert not calls
    catalog.close()

    catalog, tools, context, calls = _setup(tmp_path / "tool")
    flow = _flow()
    original = tools.get("read_item").fn

    def mutating_tool(world, args):
        tools.get("read_item").schema_version = "2"
        return original(world, args)

    tools.get("read_item").fn = mutating_tool
    result = _replay(flow, tools, _cases(flow, tools), context)
    assert not result.passed and "flow or registry changed during replay" in result.blockers
    assert result.cases[0]["status"] == "unknown" and calls == ["item-0"]
    catalog.close()


def test_outcome_evaluator_mutation_cannot_leave_stale_evidence_digest(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()

    def mutating_outcome(_payload):
        flow["owner"] = "changed during outcome evaluation"
        return "ready"

    result = replay_readonly(flow, tools, RULES, _cases(flow, tools), context,
                             outcome_of=mutating_outcome,
                             outcome_version="mutating-outcome@1")
    assert not result.passed and "flow or registry changed during replay" in result.blockers
    assert result.cases[0]["status"] == "unknown" and calls == ["item-0"]
    catalog.close()


def test_exact_result_comparison_has_inclusive_99_percent_threshold(tmp_path):
    catalog, tools, context, _ = _setup(tmp_path)
    flow = _flow()
    cases = _cases(flow, tools, 100)
    cases[0] = replace(cases[0], expected_result={"item": "different", "ready": True},
                       expected_outcome="not_ready")
    result = _replay(flow, tools, cases, context)
    assert result.passed and result.outcome_matched == 99
    assert result.result_matched == 99 and result.outcome_agreement == 0.99
    catalog.close()

    catalog, tools, context, _ = _setup(tmp_path / "two")
    cases[1] = replace(cases[1], expected_result={"item": "different", "ready": True},
                       expected_outcome="not_ready")
    result = _replay(flow, tools, cases, context)
    assert not result.passed and result.outcome_matched == 98
    assert "read-only outcome agreement below 99%" in result.blockers
    catalog.close()


def test_declared_rule_guard_refuses_path_changed_during_fixture_dispatch(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    rules = b"constraints:\n  - {id: C1, type: cost, max_tool_repeats: 1}\n"
    flow = _flow()
    flow["rule_digest"] = sha256(rules).hexdigest()
    flow["nodes"]["read"]["next"] = "second"
    flow["nodes"]["second"] = {
        "type": "tool", "tool": "read_other", "effect": "read",
        "arguments": {"item": {"ref": "input.item"}},
        "timeout_ms": 500, "next": "done", "on_error": "agent",
    }
    tools.add(ToolSpec("read_other", lambda _, a: {"item": a["item"], "ready": True},
                       _schema({"item": {"type": "string"}}, ("item",)),
                       _schema({"item": {"type": "string"},
                                "ready": {"type": "boolean"}}, ("item", "ready")),
                       max_retries=0))
    original = tools.get("read_item").fn

    def change_next_tool(world, args):
        result = original(world, args)
        flow["nodes"]["second"]["tool"] = "read_item"
        return result

    tools.get("read_item").fn = change_next_tool
    case = replace(_cases(flow, tools)[0], flow_digest=flow_digest(flow),
                   rule_digest=sha256(rules).hexdigest(),
                   registry_digest=registry_digest(tools))
    result = _replay(flow, tools, [case], context, rules)
    assert not result.passed and result.executed == 1
    assert calls == ["item-0"]
    assert catalog.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    assert result.cases[0]["status"] == "unknown"
    catalog.close()


def test_gate_block_and_bad_tool_result_are_unknown_not_agreement(tmp_path):
    catalog, tools, context, _ = _setup(tmp_path)
    with catalog.tx() as db:
        db.execute("INSERT INTO policies VALUES (?,?,?,?,?,?)",
                   ("deny", 1, dumps({"type": "deny_tool", "tool": "read_item"}),
                    "enforce", dumps({"agents": ["*"]}), now_ns()))
        db.execute("INSERT INTO policy_heads VALUES (?,?,?)", ("deny", 1, 1))
    flow = _flow()
    blocked = _replay(flow, tools, _cases(flow, tools), context)
    assert not blocked.passed and blocked.cases[0]["status"] == "unknown"
    assert blocked.outcome_agreement == 0
    catalog.close()


def test_write_or_nonfixture_context_is_never_replayed(tmp_path):
    catalog, tools, context, calls = _setup(tmp_path)
    flow = _flow()
    flow["nodes"]["read"]["effect"] = "write"
    assert not _replay(flow, tools, _cases(flow, tools), context).passed
    assert not calls

    flow = deepcopy(_flow())

    def nonfixture(case):
        ctx = context(case)
        ctx.fixture = False
        return ctx

    assert not _replay(flow, tools, _cases(flow, tools), nonfixture).passed
    assert not calls
    catalog.close()
