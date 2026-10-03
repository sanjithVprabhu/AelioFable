"""IV04 and IV05: policy capacity is reserved before dispatch, and a fenced
attempt can never publish an authorising fact.

Every assertion counts real function executions; a helper returning the
right boolean is not enough.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from aelio import workflows
from aelio.control import BudgetExceeded, RunContext
from aelio.runtime import WorkflowFallback
from aelio.services import Services
from aelio.tools import ToolError, ToolSpec


@pytest.fixture
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def context(svc, run, task="cap-task"):
    tracer = svc.tracer()
    ctx = RunContext(catalog=svc.catalog, tracer=tracer, world=svc.world,
                     registry=svc.registry, gate=svc.gate, trace_id="b" * 32,
                     session_id="cap-session", task_id=task, run_id=run, latency_scale=0)
    ctx.root = tracer.start("cap", ctx.trace_id)
    ctx.route_op = "cap-route"
    ctx.provider = svc.runtime.provider
    return ctx


def counted_tool(svc, name, *, resource_arg=None, fail=None, max_retries=0):
    calls = []

    def fn(world, args):
        calls.append(dict(args))
        if fail:
            raise fail(len(calls))
        return {"ok": True}
    schema = {"type": "object"}
    if resource_arg:
        schema = {"type": "object", "properties": {resource_arg: {"type": "string"}}}
    svc.registry.add(ToolSpec(name, fn, schema, {"type": "object"}, max_retries=max_retries,
                              resource_arg=resource_arg))
    return calls


def cap(svc, tool, limit, mode="enforce", pid=None):
    return svc.create_policy({"policy_id": pid or f"cap_{tool}_{limit}", "mode": mode,
                              "rule": {"type": "max_calls", "tool": tool, "limit": limit}})


def race(svc, n=2):
    """Force n decisions to overlap before any of them dispatches."""
    original = svc.gate.decide
    barrier = threading.Barrier(n)

    def overlapping(*a, **kw):
        d = original(*a, **kw)
        barrier.wait(timeout=5)
        return d
    svc.gate.decide = overlapping


def parallel(svc, calls):
    with ThreadPoolExecutor(len(calls)) as ex:
        futs = [ex.submit(svc.dispatcher.dispatch, ctx, tool, args) for ctx, tool, args in calls]
        return [f.result(timeout=15) for f in futs]


def slots(svc, task, tool):
    return [dict(r) for r in svc.catalog.q(
        "SELECT state, attempt FROM tool_attempt_slots WHERE task_id=? AND tool=?",
        (task, tool))]


# -- IV04 ----------------------------------------------------------------------

def test_parallel_max_calls_policy_reserves_before_dispatch(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 1)
    race(svc)
    ctx = context(svc, "r1")
    outs = parallel(svc, [(ctx, "capped", {}), (ctx, "capped", {})])
    assert len(calls) == 1, outs
    assert sorted(o.blocked for o in outs) == [False, True]
    assert [s["state"] for s in slots(svc, "cap-task", "capped")] == ["consumed"]
    blocked = svc.catalog.q("SELECT verdict, reason FROM gate_decisions WHERE tool='capped' "
                            "AND verdict='block'")
    assert len(blocked) == 1 and "1 of 1" in blocked[0]["reason"]


def test_task_wide_cap_spans_resources_runs_and_contexts(svc):
    calls = counted_tool(svc, "per_order", resource_arg="order_id")
    cap(svc, "per_order", 2)
    race(svc, 3)
    outs = parallel(svc, [(context(svc, "r1"), "per_order", {"order_id": "a"}),
                          (context(svc, "r2"), "per_order", {"order_id": "b"}),
                          (context(svc, "r3"), "per_order", {})])
    assert len(calls) == 2 and sum(o.blocked for o in outs) == 1


def test_separate_tasks_have_separate_capacity(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 1)
    race(svc)
    parallel(svc, [(context(svc, "r1", "task-a"), "capped", {}),
                   (context(svc, "r2", "task-b"), "capped", {})])
    assert len(calls) == 2


def test_intersecting_caps_all_reserve_or_none_dispatch(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 3, pid="loose")
    cap(svc, "capped", 1, pid="tight")
    race(svc, 3)
    ctx = context(svc, "r1")
    parallel(svc, [(ctx, "capped", {})] * 3)
    assert len(calls) == 1
    s = svc.catalog.q1("SELECT policies FROM tool_attempt_slots WHERE tool='capped'")
    assert "loose" in s["policies"] and "tight" in s["policies"]


def test_each_retry_needs_its_own_slot(svc):
    calls = counted_tool(svc, "flaky", max_retries=2,
                         fail=lambda n: ToolError("transient", category="transient",
                                                   transient=True))
    cap(svc, "flaky", 2)
    out = svc.dispatcher.dispatch(context(svc, "r1"), "flaky", {}, max_retries=2)
    assert len(calls) == 2 and not out.ok, out
    assert "retry not dispatched" in out.error
    assert [s["state"] for s in slots(svc, "cap-task", "flaky")] == ["consumed", "consumed"]


def test_undispatched_attempt_releases_its_slot(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 1)
    ctx = context(svc, "r1")
    ctx.max_tool_attempts = 0
    with pytest.raises(BudgetExceeded):
        svc.dispatcher.dispatch(ctx, "capped", {})
    assert calls == [] and [s["state"] for s in slots(svc, "cap-task", "capped")] == [
        "released"]
    assert svc.dispatcher.dispatch(context(svc, "r2"), "capped", {}).ok
    assert len(calls) == 1


def test_dispatched_failure_stays_consumed(svc):
    calls = counted_tool(svc, "breaks", fail=lambda n: ToolError("boom"))
    cap(svc, "breaks", 1)
    assert not svc.dispatcher.dispatch(context(svc, "r1"), "breaks", {}).ok
    second = svc.dispatcher.dispatch(context(svc, "r2"), "breaks", {})
    assert second.blocked and len(calls) == 1


def test_unknown_task_cannot_bypass_a_scoped_cap(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 5)
    ctx = context(svc, "r1", task=None)
    out = svc.dispatcher.dispatch(ctx, "capped", {})
    assert out.blocked and "task identity unknown" in out.error and calls == []


def test_policy_edit_does_not_reset_consumption(svc):
    calls = counted_tool(svc, "capped")
    p = cap(svc, "capped", 1)
    assert svc.dispatcher.dispatch(context(svc, "r1"), "capped", {}).ok
    svc.update_policy(p["policy_id"], {"rule": {"type": "max_calls", "tool": "capped",
                                                "limit": 1}, "mode": "enforce"},
                      p["revision"])
    assert svc.dispatcher.dispatch(context(svc, "r2"), "capped", {}).blocked
    assert len(calls) == 1


def test_observe_cap_never_blocks_but_records(svc):
    calls = counted_tool(svc, "capped")
    cap(svc, "capped", 1, mode="observe")
    race(svc)
    ctx = context(svc, "r1")
    outs = parallel(svc, [(ctx, "capped", {}), (ctx, "capped", {})])
    assert len(calls) == 2 and not any(o.blocked for o in outs)
    assert slots(svc, "cap-task", "capped") == [], "observe never reserves or withholds"
    svc.gate.decide = type(svc.gate).decide.__get__(svc.gate)
    third = svc.dispatcher.dispatch(ctx, "capped", {})
    assert third.ok and len(calls) == 3
    assert svc.catalog.q1("SELECT COUNT(*) n FROM gate_decisions WHERE tool='capped' AND "
                          "verdict='would_block'")["n"] >= 1


def test_consumption_is_durable_across_restart(tmp_path):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        counted_tool(s, "capped")
        cap(s, "capped", 1)
        assert s.dispatcher.dispatch(context(s, "r1"), "capped", {}).ok
    finally:
        s.shutdown()
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        calls = counted_tool(s, "capped")
        assert s.dispatcher.dispatch(context(s, "r2"), "capped", {}).blocked
        assert calls == []
    finally:
        s.shutdown()


# -- IV05 ----------------------------------------------------------------------

def verify_and_refund(svc):
    """A slow verification establishing `refund_eligible`, and a protected refund."""
    gate = {"entered": threading.Event(), "release": threading.Event(),
            "finished": threading.Event(), "refunds": []}

    def verify(world, args):
        gate["entered"].set()
        assert gate["release"].wait(5)
        return {"eligible": True}

    def refund(world, args):
        gate["refunds"].append(args["order_id"])
        return {"refunded": args["order_id"]}

    svc.registry.add(ToolSpec("review_verify", verify, {"type": "object", "properties": {
                                  "order_id": {"type": "string"}}},
                              {"type": "object"}, resource_arg="order_id",
                              predicates={"refund_eligible": {"field": "eligible",
                                                               "op": "eq", "value": True}},
                              timeout_s=4, max_retries=0))
    svc.registry.add(ToolSpec("review_refund", refund, {"type": "object", "properties": {
                                  "order_id": {"type": "string"}}},
                              {"type": "object"}, resource_arg="order_id", side_effect=True,
                              max_retries=0))
    svc.create_policy({"policy_id": "refund_needs_eligibility", "mode": "enforce",
                       "rule": {"type": "requires_predicate", "tool": "review_refund",
                                "predicate": "refund_eligible"}})
    original = svc.dispatcher.dispatch

    def dispatch(*a, **kw):
        out = original(*a, **kw)
        if a[1] == "review_verify":
            gate["finished"].set()
        return out
    svc.dispatcher.dispatch = dispatch
    return gate


def late_fact_workflow(svc, fail_fn):
    svc.registry.add(ToolSpec("review_fail", fail_fn, {"type": "object"}, {"type": "object"},
                              max_retries=0))
    d = workflows.template()
    d["id"] = "review_late_fact"
    d["start"] = "parallel"
    d["nodes"] = {
        "parallel": {"type": "parallel", "branches": ["check", "fail"], "join": "join"},
        "check": {"type": "tool", "tool": "review_verify",
                  "arguments": {"order_id": {"value": "ord_1002"}}, "on_error": "fallback"},
        "fail": {"type": "tool", "tool": "review_fail", "arguments": {},
                 "on_error": "fallback"},
        "join": {"type": "join", "requires": ["check", "fail"], "next": "done"},
        "done": {"type": "finish", "result": {"ref": "nodes.check.output"}},
        "fallback": {"type": "fallback", "adapter": "default_agent"}}
    assert workflows.validate(d, svc.registry)["valid"]
    return d


def protected_refund(svc, task, order="ord_1002"):
    return svc.dispatcher.dispatch(context(svc, f"refund-{task}-{order}", task),
                                   "review_refund", {"order_id": order})


def test_failed_parallel_branch_cannot_publish_a_late_authorizing_fact(svc):
    g = verify_and_refund(svc)

    def fail(world, args):
        assert g["entered"].wait(5)
        raise ToolError("deliberate sibling failure")
    d = late_fact_workflow(svc, fail)
    ctx = context(svc, "late", "late-task")
    try:
        with pytest.raises(WorkflowFallback, match="deliberate sibling failure"):
            svc.runtime.run_workflow(ctx, d, {"category": "headphones", "budget": 150}, {})
    finally:
        g["release"].set()
    assert g["finished"].wait(5)
    assert not svc.gate.has_fact("late-task", "order_id:ord_1002", "refund_eligible", 60)
    out = protected_refund(svc, "late-task")
    assert out.blocked and g["refunds"] == [], "the real protected function never ran"
    late = svc.catalog.q1("SELECT status, predicate, revoked_reason, authority_id FROM "
                          "receipts WHERE task_id='late-task' AND tool='review_verify'")
    assert late["status"] == "succeeded" and '"refund_eligible":true' in late["predicate"]
    assert late["revoked_reason"].startswith("late:") and late["authority_id"]
    ex = svc.runtime.execs.for_task("late-task")
    assert ex["state"] != "completed", "the late result did not change the terminal state"


def test_on_time_verification_still_authorises_only_its_task_and_resource(svc):
    g = verify_and_refund(svc)

    def fail(world, args):
        assert g["finished"].wait(5), "fail only after the verification committed"
        raise ToolError("sibling fails after verification")
    d = late_fact_workflow(svc, fail)
    g["release"].set()
    ctx = context(svc, "ontime", "ontime-task")
    with pytest.raises(WorkflowFallback):
        svc.runtime.run_workflow(ctx, d, {"category": "headphones", "budget": 150}, {})
    assert svc.gate.has_fact("ontime-task", "order_id:ord_1002", "refund_eligible", 60)
    assert protected_refund(svc, "ontime-task").ok
    assert protected_refund(svc, "ontime-task", "ord_1003").blocked
    assert protected_refund(svc, "other-task").blocked
    assert g["refunds"] == ["ord_1002"]


def test_revoked_authority_publishes_a_non_authorising_receipt(svc):
    """Cancellation/finish revoke authority before a late publication."""
    g = verify_and_refund(svc)
    g["release"].set()
    auth = svc.runtime.execs.grant("exec-x", "check")
    svc.runtime.execs.revoke("exec-x", "run cancelled")
    out = svc.dispatcher.dispatch(context(svc, "c1", "cancel-task"), "review_verify",
                                  {"order_id": "ord_1002"}, authority=auth)
    assert out.ok
    assert not svc.gate.has_fact("cancel-task", "order_id:ord_1002", "refund_eligible", 60)
    assert protected_refund(svc, "cancel-task").blocked and g["refunds"] == []
    r = svc.catalog.q1("SELECT revoked_reason FROM receipts WHERE task_id='cancel-task' AND "
                       "tool='review_verify'")
    assert r["revoked_reason"] == "late: run cancelled"


def test_restart_revokes_authority_held_by_the_previous_process(tmp_path):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    auth = s.runtime.execs.grant("exec-y", "check")
    s.shutdown()
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        row = s.catalog.q1("SELECT state, reason FROM node_authority WHERE authority_id=?",
                           (auth,))
        assert row["state"] == "revoked" and row["reason"] == "process restarted"
    finally:
        s.shutdown()


def test_sibling_checkpoint_does_not_revoke_parallel_work(svc):
    """Authority is not the checkpoint revision: both on-time branches publish."""
    calls = []

    def ok(world, args):
        calls.append(1)
        time.sleep(0.05)
        return {"eligible": True}
    for name in ("pa", "pb"):
        svc.registry.add(ToolSpec(name, ok, {"type": "object", "properties": {
            "order_id": {"type": "string"}}}, {"type": "object"}, resource_arg="order_id",
            predicates={"refund_eligible": {"field": "eligible", "op": "eq", "value": True}},
            max_retries=0))
    d = workflows.template()
    d["id"] = "two_ok"
    d["start"] = "parallel"
    d["nodes"] = {
        "parallel": {"type": "parallel", "branches": ["a", "b"], "join": "join"},
        "a": {"type": "tool", "tool": "pa", "arguments": {"order_id": {"value": "o1"}},
              "on_error": "fallback"},
        "b": {"type": "tool", "tool": "pb", "arguments": {"order_id": {"value": "o2"}},
              "on_error": "fallback"},
        "join": {"type": "join", "requires": ["a", "b"], "next": "done"},
        "done": {"type": "finish", "result": {"ref": "nodes.a.output"}},
        "fallback": {"type": "fallback", "adapter": "default_agent"}}
    assert workflows.validate(d, svc.registry)["valid"]
    svc.runtime.run_workflow(context(svc, "two", "two-task"), d,
                             {"category": "headphones", "budget": 150}, {})
    assert len(calls) == 2
    for res in ("order_id:o1", "order_id:o2"):
        assert svc.gate.has_fact("two-task", res, "refund_eligible", 60)
