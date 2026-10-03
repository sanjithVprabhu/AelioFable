"""Idempotent operations are reserved before dispatch: one logical operation, one effect."""
import multiprocessing as mp
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from aelio.catalog import Catalog, now_ns
from aelio.control import RunContext, reconcile_all
from aelio.operations import RETENTION_DAYS, Fenced, IdempotencyConflict, Operations
from aelio.services import Services


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def test_concurrent_same_key_executes_once(svc):
    original = svc._run_task
    calls = []
    barrier = threading.Barrier(2, timeout=5)

    def counted(*a, **kw):
        calls.append(a[2])
        return original(*a, **kw)
    svc._run_task = counted

    def send():
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return svc.send_message(None, "Recommend headphones under $150",
                                idempotency_key="same-logical-message")
    with ThreadPoolExecutor(2) as pool:
        results = [f.result(timeout=30) for f in [pool.submit(send) for _ in range(2)]]
    assert len(calls) == 1, calls
    assert results[0]["run_id"] == results[1]["run_id"]
    assert results[0].get("operation_id") == results[1].get("operation_id") is not None


def test_concurrent_same_key_refund_writes_once(svc):
    barrier = threading.Barrier(4, timeout=5)

    def send(_):
        barrier.wait()
        return svc.send_message(None, "I want a refund for ord_1002",
                                idempotency_key="same-refund-request")
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(send, range(4)))
    assert len({r["run_id"] for r in results}) == 1
    assert len({r["operation_id"] for r in results}) == 1
    assert results[0]["result"]["status"] == "refunded", results[0]
    assert len([x for x in svc.world.refunds() if x["order_id"] == "ord_1002"]) == 1
    rows = svc.catalog.q("SELECT status FROM receipts WHERE tool='issue_refund'")
    assert [r["status"] for r in rows] == ["succeeded"], rows


def _catalog_path(svc):
    return os.path.join(svc.ws.root, "catalog.sqlite")


def test_separate_connections_reserve_once(svc):
    path = _catalog_path(svc)
    barrier = threading.Barrier(8, timeout=5)

    def reserve(_):
        cat = Catalog(path, create=False)
        barrier.wait()
        op, won = Operations(cat).reserve("test.scope", "k-conn", {"a": 1})
        return op["operation_id"], won
    with ThreadPoolExecutor(8) as pool:
        out = list(pool.map(reserve, range(8)))
    assert sum(w for _, w in out) == 1, out
    assert len({o for o, _ in out}) == 1


def _proc_reserve(path, key, q):
    op, won = Operations(Catalog(path, create=False)).reserve("test.scope", key, {"a": 1})
    q.put((op["operation_id"], won))


def test_separate_processes_reserve_once(svc):
    path = _catalog_path(svc)
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    procs = [ctx.Process(target=_proc_reserve, args=(path, "k-proc", q)) for _ in range(4)]
    for p in procs:
        p.start()
    out = [q.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    assert sum(w for _, w in out) == 1, out
    assert len({o for o, _ in out}) == 1


def test_same_key_different_request_conflicts(svc):
    ops = Operations(svc.catalog)
    ops.reserve("test.scope", "k-diff", {"a": 1})
    with pytest.raises(IdempotencyConflict):
        ops.reserve("test.scope", "k-diff", {"a": 2})
    with pytest.raises(IdempotencyConflict):
        svc.send_message(None, "Recommend headphones under $150", idempotency_key="k-msg")
        svc.send_message(None, "Recommend a keyboard", idempotency_key="k-msg")


def test_request_hash_is_canonical_and_keys_are_scoped(svc):
    from aelio.operations import STATES, TRANSITIONS, request_hash
    assert request_hash("s", {"a": 1, "b": [1, 2]}) == request_hash("s", {"b": [1, 2], "a": 1})
    assert request_hash("s", {"a": 1}) != request_hash("t", {"a": 1})
    ops = Operations(svc.catalog)
    first, won = ops.reserve("scope.one", "k-canon", {"a": 1, "b": 2})
    again, won2 = ops.reserve("scope.one", "k-canon", {"b": 2, "a": 1})
    assert won and not won2 and again["operation_id"] == first["operation_id"]
    other, won3 = ops.reserve("scope.two", "k-canon", {"a": 1, "b": 2})
    assert won3 and other["operation_id"] != first["operation_id"]
    assert set(TRANSITIONS) <= set(STATES)
    assert all(set(v) <= set(STATES) for v in TRANSITIONS.values())
    states = {r["state"] for r in svc.catalog.q("SELECT state FROM operations")}
    assert states <= set(STATES)


def test_replay_after_completion_returns_original(svc):
    a = svc.send_message(None, "Recommend headphones under $150", idempotency_key="k-replay")
    runs = svc.catalog.q1("SELECT COUNT(*) n FROM live_runs")["n"]
    b = svc.send_message(None, "Recommend headphones under $150", idempotency_key="k-replay")
    assert a["run_id"] == b["run_id"] and a["operation_id"] == b["operation_id"]
    assert svc.catalog.q1("SELECT COUNT(*) n FROM live_runs")["n"] == runs
    assert svc.ops.get(a["operation_id"])["state"] == "succeeded"


def test_stale_claim_cannot_complete(svc):
    ops = Operations(svc.catalog)
    op, won = ops.reserve("test.scope", "k-fence", {"a": 1})
    token = ops.claim(op["operation_id"])
    assert won and token and ops.claim(op["operation_id"]) is None
    ops.recover()
    with pytest.raises(Fenced):
        ops.complete(op["operation_id"], token, {"late": True})
    assert ops.get(op["operation_id"])["state"] == "interrupted"


def test_unclaimed_reservation_is_retryable_after_restart(svc):
    ops = Operations(svc.catalog)
    op, _ = ops.reserve("test.scope", "k-undispatched", {"a": 1})
    ops.recover()
    again, won = ops.reserve("test.scope", "k-undispatched", {"a": 1})
    assert won and again["operation_id"] == op["operation_id"] and again["state"] == "pending"


def test_duplicate_job_with_same_key_runs_once(svc):
    kind = next(iter(svc.jobs.handlers))
    params = {}
    created = []
    barrier = threading.Barrier(4, timeout=5)

    def make(_):
        barrier.wait()
        try:
            return svc.jobs.create(kind, params, idempotency_key="k-job")
        except Exception as e:  # noqa: BLE001 - handler params may be rejected; still one row
            return e
    with ThreadPoolExecutor(4) as pool:
        created = list(pool.map(make, range(4)))
    n = svc.catalog.q1("SELECT COUNT(*) n FROM jobs WHERE idempotency_key='k-job'")["n"]
    assert n == 1, created


def test_retention_never_purges_in_flight(svc):
    ops = Operations(svc.catalog)
    done, _ = ops.reserve("test.scope", "k-old-done", {})
    t = ops.claim(done["operation_id"])
    ops.complete(done["operation_id"], t, {"ok": True})
    live, _ = ops.reserve("test.scope", "k-old-live", {})
    ops.claim(live["operation_id"])
    later = now_ns() + (RETENTION_DAYS + 1) * 86400 * 10**9
    assert ops.purge(later) >= 1
    assert ops.get(done["operation_id"]) is None
    assert ops.get(live["operation_id"])["state"] == "running"


# -- receipts --------------------------------------------------------------------

def _ctx(svc, run, task):
    tr = svc.tracer()
    c = RunContext(catalog=svc.catalog, tracer=tr, world=svc.world, registry=svc.registry,
                   gate=svc.gate, trace_id="e" * 32, session_id="receipts", task_id=task,
                   run_id=run, latency_scale=0)
    c.root = tr.start("receipts", c.trace_id)
    return c


def _refunds(svc, order):
    return [r for r in svc.world.refunds() if r["order_id"] == order]


def test_uncertain_refund_is_reconciled_not_repeated(svc):
    svc.world.faults["crash_after_refund_write"] = 1
    first = svc.dispatcher.dispatch(_ctx(svc, "demo:r1", "t1"), "issue_refund",
                                    {"order_id": "ord_1005", "idempotency_key": "rk-1"})
    assert first.uncertain
    row = svc.catalog.q1("SELECT * FROM receipts WHERE receipt_id=?", (first.receipt_id,))
    assert row["status"] == "uncertain" and row["effect"] == "write"
    assert row["downstream_key"] == "rk-1" and row["argument_hash"]
    second = svc.dispatcher.dispatch(_ctx(svc, "demo:r2", "t2"), "issue_refund",
                                     {"order_id": "ord_1005", "idempotency_key": "rk-2"})
    assert not second.ok and second.category == "conflict", second
    assert len(_refunds(svc, "ord_1005")) == 1
    row = svc.catalog.q1("SELECT * FROM receipts WHERE receipt_id=?", (first.receipt_id,))
    assert row["status"] == "succeeded" and row["reconciled"].startswith("applied")


def test_uncertain_write_without_effect_reconciles_to_not_applied(svc):
    c = _ctx(svc, "demo:r3", "t3")
    with svc.catalog.tx() as conn:
        conn.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, status, resource, "
                     "created_ns, updated_ns, effect, downstream_key) VALUES "
                     "('rcpt_lost','t0','demo:r0','issue_refund','uncertain','order_id:ord_1004',?,?,"
                     "'write','rk-never')", (now_ns(), now_ns()))
    out = svc.dispatcher.dispatch(c, "issue_refund",
                                  {"order_id": "ord_1004", "idempotency_key": "rk-3"})
    assert out.ok, out
    lost = svc.catalog.q1("SELECT * FROM receipts WHERE receipt_id='rcpt_lost'")
    assert lost["status"] == "failed" and lost["business_outcome"] == "not_applied"
    assert len(_refunds(svc, "ord_1004")) == 1


def test_unreconcilable_uncertain_write_blocks_next_write(svc):
    spec = svc.registry.get("issue_refund")
    saved, spec.reconcile = spec.reconcile, None
    try:
        svc.world.faults["crash_after_refund_write"] = 1
        first = svc.dispatcher.dispatch(_ctx(svc, "demo:r4", "t4"), "issue_refund",
                                        {"order_id": "ord_1005", "idempotency_key": "rk-4"})
        assert first.uncertain
        second = svc.dispatcher.dispatch(_ctx(svc, "demo:r5", "t5"), "issue_refund",
                                         {"order_id": "ord_1005", "idempotency_key": "rk-5"})
        assert second.blocked and second.category == "uncertain_prior"
    finally:
        spec.reconcile = saved
    assert len(_refunds(svc, "ord_1005")) == 1


def test_startup_reconciles_writes_left_started(tmp_path):
    root = str(tmp_path / "ws")
    s = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        s.world.conn().execute("INSERT INTO refunds(order_id, amount, idempotency_key) "
                               "VALUES ('ord_1002', 1.0, 'rk-crash')")
        s.world.conn().commit()
        with s.catalog.tx() as c:
            for rid, key, order in (("rcpt_a", "rk-crash", "ord_1002"),
                                    ("rcpt_b", "rk-none", "ord_1003")):
                c.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, status, "
                          "resource, created_ns, updated_ns, effect, downstream_key) VALUES "
                          "(?, 't', 'demo:crash', 'issue_refund', 'started', ?, ?, ?, 'write', ?)",
                          (rid, order, now_ns(), now_ns(), key))
            c.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, status, resource,"
                      " created_ns, updated_ns, effect, downstream_key) VALUES ('rcpt_c', 't', "
                      "'eval:x', 'issue_refund', 'started', 'ord_1001', ?, ?, 'write', 'rk-x')",
                      (now_ns(), now_ns()))
    finally:
        s.shutdown()
    s2 = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        st = {r["receipt_id"]: r for r in s2.catalog.q(
            "SELECT * FROM receipts WHERE receipt_id IN ('rcpt_a','rcpt_b','rcpt_c')")}
        assert st["rcpt_a"]["status"] == "succeeded"
        assert st["rcpt_b"]["status"] == "failed"
        assert st["rcpt_b"]["business_outcome"] == "not_applied"
        assert st["rcpt_c"]["status"] == "uncertain"
        assert s2.recovery["receipts"] == {"applied": 1, "not_applied": 1, "unknown": 1}
        assert reconcile_all(s2.catalog, s2.world, s2.registry)["unknown"] == 1
    finally:
        s2.shutdown()


# -- IV03: an error after dispatch is not permission to dispatch again ------------
#
# Crash/failure windows around one playground message, each with an
# independent count of real runtime executions.

MSG = "Recommend headphones under $150"


def _count_runtime(svc, fail_after=None, fail_before=False):
    """Wrap the real runtime: count completed executions; optionally raise."""
    original = svc.runtime.execute_or_fallback
    done = []

    def wrapped(*a, **kw):
        if fail_before and not done:
            raise RuntimeError("injected failure before dispatch completed")
        out = original(*a, **kw)
        done.append(out["status"])
        if fail_after is not None and len(done) == fail_after:
            raise RuntimeError("injected failure after execution completed")
        return out
    svc.runtime.execute_or_fallback = wrapped
    return done


def test_retry_after_post_execution_failure_does_not_execute_again(svc):
    done = _count_runtime(svc, fail_after=1)
    with pytest.raises(RuntimeError, match="injected failure"):
        svc.send_message(None, MSG, idempotency_key="same-request")
    first = svc.catalog.q1("SELECT * FROM operations WHERE idempotency_key='same-request'")
    assert first["state"] == "uncertain" and first["recovery"].startswith("dispatched")
    out = svc.send_message(None, MSG, idempotency_key="same-request")
    assert len(done) == 1, done
    assert out["status"] == "completed" and out.get("recovered") is True, out
    reserved = svc.ops.get(first["operation_id"])["reserved"]
    assert out["run_id"] == reserved["run_id"] and out["task_id"] == reserved["task_id"]
    assert out["session_id"] == reserved["session_id"]
    assert svc.catalog.q1("SELECT COUNT(*) n FROM runs WHERE task_id=?",
                          (out["task_id"],))["n"] == 1
    again = svc.send_message(None, MSG, idempotency_key="same-request")
    assert again.get("idempotent_replay") and len(done) == 1


def test_publication_failure_with_recorded_result_does_not_execute_again(svc):
    done = _count_runtime(svc)
    original = svc._publish_message
    calls = []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("injected failure while publishing the response")
        return original(*a, **kw)
    svc._publish_message = flaky
    with pytest.raises(RuntimeError, match="publishing"):
        svc.send_message(None, MSG, idempotency_key="publish-fails")
    row = svc.catalog.q1("SELECT * FROM operations WHERE idempotency_key='publish-fails'")
    assert row["state"] == "uncertain" and "result recorded" in row["recovery"]
    out = svc.send_message(None, MSG, idempotency_key="publish-fails")
    assert len(done) == 1 and out["status"] == "completed" and out["recovered"]
    assert svc.catalog.q1("SELECT status FROM live_tasks WHERE task_id=?",
                          (out["task_id"],))["status"] == "completed"


def test_failure_before_dispatch_is_retried_with_the_same_identities(svc):
    original = svc.resolve_task
    calls = []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("injected failure before dispatch")
        return original(*a, **kw)
    svc.resolve_task = flaky
    done = _count_runtime(svc)
    sess = svc.new_session()["session_id"]
    with pytest.raises(RuntimeError, match="before dispatch"):
        svc.send_message(sess, MSG, idempotency_key="pre-dispatch")
    row = svc.catalog.q1("SELECT * FROM operations WHERE idempotency_key='pre-dispatch'")
    assert row["state"] == "interrupted" and row["recovery"] == "not_dispatched"
    out = svc.send_message(sess, MSG, idempotency_key="pre-dispatch")
    assert len(done) == 1 and out["status"] == "completed"
    assert out["session_id"] == sess


def test_dispatched_without_durable_outcome_stays_uncertain(svc):
    """No result recorded and no terminal run: report it, never re-dispatch."""
    op, won = svc.ops.reserve("playground.message", "lost", {"session_id": None,
                                                             "text": MSG, "options": {}},
                              reserved={"run_id": "demo:run_missing"}, ref="demo:run_missing")
    token = svc.ops.claim(op["operation_id"])
    svc.ops.update_reserved(op["operation_id"], token, {"dispatched_ns": now_ns(),
                                                        "task_id": "demo:task_missing"})
    svc.ops.fail(op["operation_id"], token, {"message": "boom"}, 500, state="uncertain",
                 recovery="dispatched: runtime raised before a result was recorded")
    done = _count_runtime(svc)
    out = svc.send_message(None, MSG, idempotency_key="lost", wait_s=0.3)
    assert out["status"] == "uncertain" and "not re-executed" in out["reason"], out
    assert done == []


def test_restart_after_dispatch_recovers_from_the_run_record(tmp_path):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        out = s.send_message(None, MSG, idempotency_key="crashy")
        oid = out["operation_id"]
        # Simulate a process that died after the run but before publication.
        with s.catalog.tx() as c:
            c.execute("UPDATE operations SET state='running', response=NULL, "
                      "reserved=json_remove(reserved, '$.outcome'), finished_ns=NULL "
                      "WHERE operation_id=?", (oid,))
    finally:
        s.shutdown()
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert s.ops.get(oid)["state"] == "uncertain"
        done = _count_runtime(s)
        again = s.send_message(None, MSG, idempotency_key="crashy")
        assert done == [] and again["recovered"] and again["run_id"] == out["run_id"]
        assert again["status"] == out["status"]
    finally:
        s.shutdown()


def test_api_metadata_rollback_is_retryable(svc):
    """A metadata-only mutation whose transaction rolled back may run again."""
    from aelio.operations import ROLLED_BACK
    op, won = svc.ops.reserve("families.create", "k1", {"x": 1})
    token = svc.ops.claim(op["operation_id"])
    svc.ops.fail(op["operation_id"], token, {"message": "db busy"}, 500, recovery=ROLLED_BACK)
    again, won = svc.ops.reserve("families.create", "k1", {"x": 1})
    assert won and again["operation_id"] == op["operation_id"] and again["state"] == "pending"
    op2, _ = svc.ops.reserve("families.create", "k2", {"x": 1})
    t2 = svc.ops.claim(op2["operation_id"])
    svc.ops.fail(op2["operation_id"], t2, {"message": "?"}, 500)   # no recovery proof
    same, won = svc.ops.reserve("families.create", "k2", {"x": 1})
    assert not won and same["state"] == "failed", "an error status alone never reopens"
