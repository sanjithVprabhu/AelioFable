"""Declared retry, timeout and deadline limits change actual execution."""
import os
import threading
import time

import pytest

from aelio import workflows as wfmod
from aelio.control import RunContext
from aelio.executions import BudgetExceeded, DeadlineExceeded, ExecutionBudget
from aelio.runtime import WorkflowFallback
from aelio.services import Services
from aelio.tools import Registry, ToolSpec
from limits_tools import hang, quick
from repair_helpers import install_active


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _ctx(svc, run, task="limits-task"):
    tr = svc.tracer()
    c = RunContext(catalog=svc.catalog, tracer=tr, world=svc.world, registry=svc.registry,
                   gate=svc.gate, trace_id="f" * 32, session_id="limits-session",
                   task_id=task, run_id=run, latency_scale=0)
    c.root = tr.start("limits", c.trace_id)
    c.route_op = "op_route"
    c.provider = svc.runtime.provider
    return c


def _counted(svc, tool):
    spec = svc.registry.get(tool)
    real, calls = spec.fn, []

    def counted(world, args):
        calls.append(1)
        return real(world, args)
    spec.fn = counted
    return spec, real, calls


REQ = {"category": "headphones", "budget": 150, "customer_id": "cust_ada", "features": []}
FACTS = {"budget_known": True, "category_known": True, "preferences_available": True}


def test_tool_timeout_bounds_the_call(svc):
    calls = []

    def slow(world, args):
        calls.append(1)
        time.sleep(2.0)
        return {"ok": True}
    svc.registry.add(ToolSpec("limits_slow", slow, {"type": "object"}, {"type": "object"},
                              timeout_s=0.05, max_retries=0))
    t0 = time.monotonic()
    out = svc.dispatcher.dispatch(_ctx(svc, "timeout-1"), "limits_slow", {})
    elapsed = time.monotonic() - t0
    assert not out.ok and out.category == "timeout"
    assert "abandoned (not killed)" in out.error
    assert elapsed < 1.0
    assert len(calls) == 1


def test_process_isolated_tool_is_terminated_on_timeout(svc, tmp_path):
    svc.registry.add(ToolSpec("limits_hang", hang, {"type": "object"}, {"type": "object"},
                              timeout_s=1.5, max_retries=0, isolation="process"))
    pidfile = str(tmp_path / "pid")
    t0 = time.monotonic()
    out = svc.dispatcher.dispatch(_ctx(svc, "proc-1"), "limits_hang", {"pidfile": pidfile})
    assert time.monotonic() - t0 < 20
    assert not out.ok and out.category == "timeout" and "terminated" in out.error
    pid = int(open(pidfile).read())
    deadline = time.monotonic() + 10
    alive = True
    while time.monotonic() < deadline and alive:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    assert not alive, "the worker process must actually be gone"
    assert svc.registry.get("limits_hang").public()["hard_timeout"] is True


def test_process_isolated_tool_returns_results(svc):
    svc.registry.add(ToolSpec("limits_quick", quick, {"type": "object"}, {"type": "object"},
                              timeout_s=20, isolation="process"))
    out = svc.dispatcher.dispatch(_ctx(svc, "proc-2"), "limits_quick", {})
    assert out.ok and out.result["pid"] != os.getpid()


def test_registry_rejects_unsupported_hard_cancellation():
    r = Registry("t")
    with pytest.raises(ValueError, match="module-level"):
        r.add(ToolSpec("lam", lambda w, a: 1, {}, {}, isolation="process"))
    with pytest.raises(ValueError, match="side effects"):
        r.add(ToolSpec("wr", hang, {}, {}, side_effect=True, isolation="process"))
    with pytest.raises(ValueError):
        r.add(ToolSpec("zero", quick, {}, {}, timeout_s=0))
    # IV02: a write is no longer silently moved inline, where its timeout was
    # ignored. The default stays a bounded thread; an explicit inline write is
    # rejected before anything runs.
    r.add(ToolSpec("w2", quick, {}, {}, side_effect=True))
    pub = r.get("w2").public()
    assert r.get("w2").isolation == "thread" and pub["bounded_wait"] and not pub["hard_timeout"]
    with pytest.raises(ValueError, match="cannot run inline"):
        r.add(ToolSpec("w3", quick, {}, {}, side_effect=True, isolation="inline"))


def test_explicit_zero_retry_means_one_attempt(svc):
    w = wfmod.template()
    w["nodes"]["catalog"]["retry"] = {"max": 0}
    assert wfmod.validate(w, svc.registry)["valid"]
    spec, real, calls = _counted(svc, "search_catalog")
    svc.world.faults["search_transient"] = 1
    try:
        with pytest.raises(WorkflowFallback):
            svc.runtime.run_workflow(_ctx(svc, "retry-1"), w, REQ, FACTS)
    finally:
        spec.fn = real
    assert len(calls) == 1


def test_omitted_retry_uses_registry_policy(svc):
    w = wfmod.template()
    w["nodes"]["catalog"].pop("retry")
    spec, real, calls = _counted(svc, "search_catalog")
    svc.world.faults["search_transient"] = 1
    try:
        out = svc.runtime.run_workflow(_ctx(svc, "retry-2"), w, REQ, FACTS)
    finally:
        spec.fn = real
    assert out["status"] == "completed"
    assert len(calls) == 1 + spec.max_retries


def test_node_retry_is_capped_by_registry_maximum(svc):
    w = wfmod.template()
    w["nodes"]["catalog"]["retry"] = {"max": 2}
    spec, real, calls = _counted(svc, "search_catalog")
    svc.world.faults["search_transient"] = 5
    try:
        with pytest.raises(WorkflowFallback):
            svc.runtime.run_workflow(_ctx(svc, "retry-3"), w, REQ, FACTS)
    finally:
        spec.fn = real
    assert len(calls) == 1 + min(2, spec.max_retries)


def test_non_retryable_failure_is_one_attempt(svc):
    spec, real, calls = _counted(svc, "get_preferences")
    try:
        out = svc.dispatcher.dispatch(_ctx(svc, "nr-1"), "get_preferences",
                                      {"customer_id": "nobody"}, max_retries=2)
    finally:
        spec.fn = real
    assert not out.ok and out.category == "not_found" and len(calls) == 1


def test_budget_reservations_are_atomic():
    b = ExecutionBudget({"max_tool_attempts": 1, "deadline_ms": 10000})
    b.start_segment()
    barrier = threading.Barrier(8, timeout=5)
    wins = []

    def go():
        barrier.wait()
        try:
            b.reserve("tool")
            wins.append(1)
        except BudgetExceeded:
            pass
    ts = [threading.Thread(target=go) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(wins) == 1


def test_parallel_branches_cannot_exceed_a_one_call_budget(svc):
    w = wfmod.template()
    w["limits"]["max_tool_attempts"] = 1
    ctx = _ctx(svc, "par-1")
    with pytest.raises(WorkflowFallback) as e:
        svc.runtime.run_workflow(ctx, w, REQ, FACTS)
    assert "limit" in e.value.reason
    n = svc.catalog.q1("SELECT COUNT(*) n FROM receipts WHERE run_id='par-1' AND "
                       "status IN ('started','succeeded','failed','uncertain') AND "
                       "transport_outcome IS NOT 'not_dispatched'")["n"]
    assert ctx.tool_attempts == 1 and n == 1


def test_injected_clock_deadline_is_exact():
    now = [100.0]
    b = ExecutionBudget({"deadline_ms": 1000}, clock=lambda: now[0], wall_ns=lambda: 0)
    b.start_segment()
    now[0] += 0.999
    b.reserve("tool")
    now[0] += 0.002
    with pytest.raises(DeadlineExceeded):
        b.reserve("tool")
    assert b.timeout(5.0) == 0


def test_waiting_segment_is_not_charged_and_downtime_is():
    now = [0.0]
    b = ExecutionBudget({"deadline_ms": 10000}, clock=lambda: now[0], wall_ns=lambda: 0)
    b.start_segment()
    now[0] += 2.0
    b.end_segment()
    now[0] += 3600
    assert b.snapshot()["active_ms"] == 2000
    b.start_segment()
    snap = b.snapshot()
    assert snap["segment_wall_deadline_ns"] == 8000 * 1_000_000
    later = ExecutionBudget.charge_downtime({**snap, "active_ms": 2000}, 5000 * 1_000_000)
    assert later["active_ms"] == 7000


def test_clock_moving_backwards_never_adds_budget():
    saved = {"active_ms": 1000, "limits": {"active_ms": 10000},
             "segment_wall_deadline_ns": 50 * 10**9}
    back = ExecutionBudget.charge_downtime(saved, 10 * 10**9)
    assert back["active_ms"] == 1000
    past = ExecutionBudget.charge_downtime(saved, 60 * 10**9)
    assert past["active_ms"] == 10000


def test_exhausted_deadline_does_not_authorize_fallback(svc):
    w = wfmod.template()
    w["id"], w["limits"]["deadline_ms"] = "tight", 300
    install_active(svc, w)
    spec = svc.registry.get("search_catalog")
    real = spec.fn

    def slow(world, args):
        time.sleep(0.6)
        return real(world, args)
    spec.fn = slow
    try:
        out = svc.send_message(None, "recommend headphones under $150")
    finally:
        spec.fn = real
    assert out["status"] == "failed", out
    assert "fallback not permitted" in out["reason"] and "deadline" in out["reason"]
    assert out["execution_state"] == "failed"


def test_late_branch_result_cannot_satisfy_join(svc):
    w = wfmod.template()
    w["limits"]["deadline_ms"] = 400
    spec = svc.registry.get("get_preferences")
    real = spec.fn
    late = threading.Event()

    def slow(world, args):
        time.sleep(0.8)
        late.set()
        return real(world, args)
    spec.fn = slow
    ctx = _ctx(svc, "late-1")
    try:
        with pytest.raises(WorkflowFallback) as e:
            svc.runtime.run_workflow(ctx, w, REQ, FACTS)
        assert "deadline" in e.value.reason
        late.wait(5)
        time.sleep(0.1)
    finally:
        spec.fn = real
    ex = svc.runtime.execs.get(ctx.execution_id)
    assert "preferences" not in ex["outputs"]
    assert ex["node_states"]["preferences"] == "failed"


def test_cancellation_stops_the_run(svc):
    w = wfmod.template()
    ctx = _ctx(svc, "cancel-1")
    ctx.cancel.set()
    from aelio.control import Cancelled
    with pytest.raises(Cancelled):
        svc.runtime.run_workflow(ctx, w, REQ, FACTS)


def test_provider_timeout_is_bounded_by_remaining_deadline(svc):
    seen = {}

    class P:
        name, model, usage_source = "p", "p-1", "fixture"

        def compose(self, prompt_version, inputs, world=None, timeout_s=None):
            seen["timeout_s"] = timeout_s
            return svc.runtime.provider.compose(prompt_version, inputs, world)

        def usage(self, inputs):
            return (1, 1)
    w = wfmod.template()
    w["limits"]["deadline_ms"] = 5000
    w["nodes"]["compose"]["timeout_ms"] = 2000
    assert wfmod.validate(w, svc.registry)["valid"]
    ctx = _ctx(svc, "prov-1")
    ctx.provider = P()
    svc.runtime.run_workflow(ctx, w, REQ, FACTS)
    assert 0 < seen["timeout_s"] <= 2.0


def test_mixed_parallel_branches_execute_and_validate(svc):
    w = wfmod.template()
    w["nodes"]["gather"]["branches"] = ["catalog", "draft"]
    w["nodes"]["gathered"]["requires"] = ["catalog", "draft"]
    w["nodes"]["draft"] = {"type": "model", "prompt_version": "grounded_recommendation_v2",
                           "output_schema": "recommendation_result_v1",
                           "inputs": {"request": {"ref": "input"}}, "on_error": "fallback"}
    w["nodes"]["rank"]["arguments"].pop("preferences")
    w["nodes"]["compose"]["inputs"].pop("preferences")
    w["nodes"].pop("preferences")
    res = wfmod.validate(w, svc.registry)
    assert res["valid"], res["errors"]
    ctx = _ctx(svc, "mixed-1")
    out = svc.runtime.run_workflow(ctx, w, REQ, FACTS)
    assert out["status"] == "completed"
    ex = svc.runtime.execs.get(ctx.execution_id)
    assert ex["node_states"]["draft"] == "succeeded" and ex["node_states"]["catalog"] == \
        "succeeded"


def test_validator_rejects_refs_not_available_on_every_path(svc):
    w = wfmod.template()
    w["nodes"]["rank"]["on_error"] = "check"
    w["nodes"]["check"]["input"] = {"ref": "nodes.rank.output"}
    res = wfmod.validate(w, svc.registry)
    assert not res["valid"]
    assert any("has not definitely succeeded" in e["message"] for e in res["errors"])
    w2 = wfmod.template()
    w2["nodes"]["catalog"]["timeout_ms"] = 10**9
    assert not wfmod.validate(w2, svc.registry)["valid"]


# -- IV02: write timeouts are enforced honestly, waits and shutdown are bounded ---

def _wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_side_effect_timeout_is_not_silently_ignored(svc):
    """The independent review's probe: a 20 ms write that takes 150 ms."""
    effects = []

    def slow_write(world, args):
        time.sleep(0.15)
        effects.append("committed")
        return {"ok": True}
    svc.registry.add(ToolSpec("review_write", slow_write, {"type": "object"},
                              {"type": "object"}, side_effect=True, timeout_s=0.02,
                              max_retries=0))
    t0 = time.monotonic()
    out = svc.dispatcher.dispatch(_ctx(svc, "write"), "review_write", {})
    elapsed = time.monotonic() - t0
    assert not out.ok and out.uncertain and out.category == "uncertain", out
    assert elapsed < 0.12, elapsed
    assert out.attempts == 1, "a timed-out write is never retried"
    rid = out.receipt_id
    assert svc.catalog.q1("SELECT status FROM receipts WHERE receipt_id=?",
                          (rid,))["status"] == "uncertain"
    # The abandoned call commits later: recorded, never authorising, not undone.
    assert _wait_for(lambda: svc.catalog.q1("SELECT status FROM receipts WHERE receipt_id=?",
                                            (rid,))["status"] == "succeeded")
    r = svc.catalog.q1("SELECT reconciled, revoked_reason FROM receipts WHERE receipt_id=?",
                       (rid,))
    assert r["reconciled"].startswith("late:") and r["revoked_reason"].startswith("late:")
    assert effects == ["committed"]


def test_late_failure_of_a_timed_out_write_is_recorded(svc):
    def slow_fail(world, args):
        time.sleep(0.1)
        raise RuntimeError("downstream rejected")
    svc.registry.add(ToolSpec("late_fail", slow_fail, {"type": "object"},
                              {"type": "object"}, side_effect=True, timeout_s=0.02,
                              max_retries=0))
    out = svc.dispatcher.dispatch(_ctx(svc, "late-fail"), "late_fail", {})
    assert out.uncertain
    assert _wait_for(lambda: svc.catalog.q1("SELECT status FROM receipts WHERE receipt_id=?",
                                            (out.receipt_id,))["status"] == "failed")


def test_demo_refund_honours_a_deadline_shorter_than_its_tool_timeout(svc):
    """The shipped cooperative write: a held store lock is waited on only until the
    attempt's deadline, and the refund provably did not happen."""
    import sqlite3
    holder = sqlite3.connect(svc.world.path, isolation_level=None, timeout=1)
    holder.execute("BEGIN IMMEDIATE")
    try:
        before = svc.world.conn().execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
        t0 = time.monotonic()
        out = svc.dispatcher.dispatch(_ctx(svc, "refund-locked"), "issue_refund",
                                      {"order_id": "ord_1002", "idempotency_key": "k-locked"},
                                      timeout_s=0.3)
        elapsed = time.monotonic() - t0
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert svc.registry.get("issue_refund").timeout_s > 0.3
    assert not out.ok and not out.uncertain and out.category == "deadline", out
    assert elapsed < 1.5, elapsed
    after = svc.world.conn().execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
    assert after == before, "nothing was written"
    ok = svc.dispatcher.dispatch(_ctx(svc, "refund-free", task="limits-task-2"),
                                 "issue_refund",
                                 {"order_id": "ord_1002", "idempotency_key": "k-free"})
    assert ok.ok, "the supported demo write still works"


def test_cooperative_check_happens_before_the_effect():
    from aelio.tools import ToolError, check_deadline, set_deadline
    set_deadline(time.monotonic() - 1)
    try:
        with pytest.raises(ToolError) as e:
            check_deadline("the write")
        assert e.value.category == "deadline" and "nothing was executed" in str(e.value)
    finally:
        set_deadline(None)
    check_deadline()            # no deadline published: no-op


def test_queued_work_past_its_deadline_never_starts(svc):
    from aelio.control import _pool
    release = threading.Event()
    blockers = [_pool().submit(release.wait, 10) for _ in range(32)]
    calls = []
    svc.registry.add(ToolSpec("queued_read", lambda w, a: calls.append(1) or {},
                              {"type": "object"}, {"type": "object"}, timeout_s=0.1,
                              max_retries=0))
    try:
        out = svc.dispatcher.dispatch(_ctx(svc, "queued"), "queued_read", {})
    finally:
        release.set()
        for b in blockers:
            b.result(timeout=5)
    assert not out.ok and out.category == "not_started", out
    time.sleep(0.1)
    assert calls == [], "a cancelled queued call never runs"


def test_resource_lock_wait_is_bounded(svc):
    calls = []
    svc.registry.add(ToolSpec("locked_read", lambda w, a: calls.append(1) or {},
                              {"type": "object", "properties": {"order_id": {"type": "string"}}},
                              {"type": "object"}, resource_arg="order_id", timeout_s=0.2,
                              max_retries=0))
    lock = svc.gate.lock_for("limits-task|order_id:o9")
    lock.acquire()
    try:
        t0 = time.monotonic()
        out = svc.dispatcher.dispatch(_ctx(svc, "lockwait"), "locked_read", {"order_id": "o9"})
        elapsed = time.monotonic() - t0
    finally:
        lock.release()
    assert not out.ok and out.category == "lock_timeout" and calls == []
    assert elapsed < 1.0


def test_no_dispatch_after_cancellation(svc):
    from aelio.control import Cancelled
    calls = []
    svc.registry.add(ToolSpec("after_cancel", lambda w, a: calls.append(1) or {},
                              {"type": "object"}, {"type": "object"}, max_retries=0))
    ctx = _ctx(svc, "cancelled")
    ctx.cancel.set()
    with pytest.raises(Cancelled):
        svc.dispatcher.dispatch(ctx, "after_cancel", {})
    assert calls == []


def test_shutdown_is_bounded_and_fences_a_hung_job(tmp_path):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    release = threading.Event()
    started = threading.Event()

    def hung(ctx):
        started.set()
        release.wait(30)
        return {"late": True}
    s.jobs.register("hung", hung)
    job, _ = s.jobs.create("hung", {})
    assert started.wait(5)
    t0 = time.monotonic()
    report = s.shutdown(timeout_s=0.5)
    assert time.monotonic() - t0 < 3.0
    assert report["jobs"]["workers_still_running"], report
    release.set()
    time.sleep(0.2)
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert s.jobs.get(job["job_id"])["status"] == "interrupted"
    finally:
        s.shutdown()
