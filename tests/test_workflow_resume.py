"""A waiting workflow resumes the same execution at its saved node."""
import copy
import threading
import time

import pytest

from aelio import catalog as catmod
from aelio.catalog import Catalog, now_ns
from aelio.executions import RevisionConflict
from aelio.services import Services
from repair_helpers import ask_then_finish, install_active, tool_receipts


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _wait(svc):
    install_active(svc, ask_then_finish())
    first = svc.send_message(None, "recommend headphones")
    assert first["status"] == "waiting_input", first
    return first


def test_clarification_resumes_and_reuses_saved_output(svc):
    install_active(svc, ask_then_finish())
    first = svc.send_message(None, "recommend headphones")
    assert first["status"] == "waiting_input", first
    assert first["mode"] == "controlled_workflow"
    second = svc.send_message(first["session_id"], "under $150")
    assert second["task_id"] == first["task_id"]
    assert second["run_id"] != first["run_id"]
    assert second["status"] == "completed", second
    assert tool_receipts(svc, first["task_id"], "search_catalog") == 1
    assert isinstance(second["result"], list) and second["result"]


def test_execution_pins_definition_hash_and_activation(svc):
    from aelio import workflows as wfmod
    defn = ask_then_finish()
    aid = install_active(svc, defn)
    first = svc.send_message(None, "recommend headphones")
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["content_hash"] == wfmod.content_hash(defn)
    assert ex["activation_id"] == aid
    assert (ex["workflow_id"], ex["workflow_version"]) == (defn["id"], defn["version"])
    route = svc.catalog.q1("SELECT * FROM task_routes WHERE task_id=?", (first["task_id"],))
    assert route["activation_id"] == aid and route["route"] == "workflow"
    with svc.catalog.tx() as c:
        c.execute("UPDATE activations SET status='paused' WHERE activation_id=?", (aid,))
    second = svc.send_message(first["session_id"], "under $150")
    assert second["execution_id"] == first["execution_id"]
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["content_hash"] == wfmod.content_hash(defn) and ex["activation_id"] == aid


def test_execution_identity_is_pinned_across_runs(svc):
    first = _wait(svc)
    assert first["execution_id"].startswith("wfx_") and first["execution_state"] == \
        "waiting_input"
    assert first["pending"]["fields"] == ["budget"] and first["pending"]["expires_ns"] > now_ns()
    second = svc.send_message(first["session_id"], "under $150")
    assert second["execution_id"] == first["execution_id"]
    assert second["resumed_at"] == "done"
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["state"] == "completed" and ex["run_count"] == 2
    assert ex["last_run_id"] == second["run_id"]
    assert ex["outputs"]["search"] and ex["node_states"]["search"] == "succeeded"
    assert ex["input"]["budget"] == 150
    rows = svc.catalog.q("SELECT DISTINCT execution_id FROM receipts WHERE task_id=?",
                         (first["task_id"],))
    assert [r["execution_id"] for r in rows] == [first["execution_id"]]


def test_identical_clarification_retry_replays(svc):
    first = _wait(svc)
    a = svc.send_message(first["session_id"], "under $150", idempotency_key="answer-1")
    b = svc.send_message(first["session_id"], "under $150", idempotency_key="answer-1")
    assert a["run_id"] == b["run_id"] and b.get("idempotent_replay")
    assert svc.runtime.execs.get(first["execution_id"])["run_count"] == 2


def test_competing_answers_only_one_advances(svc):
    first = _wait(svc)
    ex = svc.runtime.execs.get(first["execution_id"])
    barrier = threading.Barrier(2, timeout=5)
    results = []

    def claim(run):
        barrier.wait()
        try:
            results.append(svc.runtime.execs.claim_resume(ex["execution_id"], ex["revision"],
                                                          run)["last_run_id"])
        except RevisionConflict as e:
            results.append(e)
    ts = [threading.Thread(target=claim, args=(f"demo:run_c{i}",)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sum(isinstance(r, str) for r in results) == 1, results
    assert sum(isinstance(r, RevisionConflict) for r in results) == 1


def test_stale_expected_revision_is_a_conflict(svc):
    first = _wait(svc)
    with pytest.raises(RevisionConflict):
        svc.send_message(first["session_id"], "under $150",
                         {"task_id": first["task_id"],
                          "expected_revision": first["execution_revision"] - 1})
    still = svc.runtime.execs.get(first["execution_id"])
    assert still["state"] == "waiting_input"
    ok = svc.send_message(first["session_id"], "under $150",
                          {"task_id": first["task_id"],
                           "expected_revision": first["execution_revision"]})
    assert ok["status"] == "completed"


def test_invalid_answer_keeps_waiting_with_field_errors(svc):
    first = _wait(svc)
    bad = svc.send_message(first["session_id"], "not sure")
    assert bad["status"] == "waiting_input" and bad["field_errors"] == {"budget": "required"}
    assert bad["task_id"] == first["task_id"] and bad["run_id"] is None
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["state"] == "waiting_input" and ex["run_count"] == 1
    good = svc.send_message(first["session_id"], "under $150")
    assert good["status"] == "completed" and good["task_id"] == first["task_id"]


def test_unrelated_request_is_a_separate_task(svc):
    first = _wait(svc)
    other = svc.send_message(first["session_id"], "where is my order ord_1001")
    assert other["task_id"] != first["task_id"]
    assert svc.runtime.execs.get(first["execution_id"])["state"] == "waiting_input"
    later = svc.send_message(first["session_id"], "under $150")
    assert later["task_id"] == first["task_id"] and later["status"] == "completed"


def test_new_activation_does_not_change_in_flight_pin(svc):
    first = _wait(svc)
    v2 = ask_then_finish()
    v2["version"] = 2
    v2["nodes"]["done"] = {"type": "fallback", "adapter": "default_agent"}
    del v2["nodes"]["fallback"]
    v2["nodes"]["search"]["on_error"] = "done"
    install_active(svc, v2)
    second = svc.send_message(first["session_id"], "under $150")
    assert second["workflow_version"] == 1 and second["status"] == "completed"
    fresh = svc.send_message(None, "recommend a laptop", {"new_task": True})
    assert fresh["workflow_version"] == 2


def test_expired_clarification_starts_a_new_task(svc):
    first = _wait(svc)
    ex = svc.runtime.execs.get(first["execution_id"])
    pend = dict(ex["pending"], expires_ns=now_ns() - 1)
    svc.runtime.execs.save(ex, pending=pend)
    second = svc.send_message(first["session_id"], "under $150")
    assert second["task_id"] != first["task_id"]
    assert second["previous_execution"]["reason"] == "clarification expired"
    assert svc.runtime.execs.get(first["execution_id"])["state"] == "cancelled"


def test_retention_blocked_checkpoint_is_not_resumed(svc):
    first = _wait(svc)
    with svc.catalog.tx() as c:
        c.execute("UPDATE workflow_executions SET retention='names_only', outputs='{}' "
                  "WHERE execution_id=?", (first["execution_id"],))
    second = svc.send_message(first["session_id"], "under $150")
    assert second["task_id"] != first["task_id"]
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["state"] == "interrupted" and "retention" in ex["reason"]
    assert tool_receipts(svc, first["task_id"], "search_catalog") == 1


def test_non_fixture_execution_keeps_names_only(svc):
    from aelio import workflows as wfmod
    from aelio.control import RunContext
    defn = ask_then_finish()
    tr = svc.tracer()
    ctx = RunContext(catalog=svc.catalog, tracer=tr, world=svc.world, registry=svc.registry,
                     gate=svc.gate, trace_id="a" * 32, session_id="s", task_id="t-nf",
                     run_id="r-nf", latency_scale=0, fixture=False)
    ctx.root = tr.start("x", ctx.trace_id)
    ctx.route_op = "op_route"
    wfmod.validate(defn, svc.registry)
    svc._insert_workflow(defn, "validated", {"test": True},
                         validation=wfmod.validate(defn, svc.registry))
    out = svc.runtime.run_workflow(ctx, defn, {"category": "headphones"},
                                   {"category_known": True})
    assert out["status"] == "waiting_input"
    ex = svc.runtime.execs.get(ctx.execution_id)
    assert ex["retention"] == "names_only" and ex["outputs"] == {}
    assert svc.runtime.resume_problems(ex, svc.world)


def test_waiting_time_does_not_consume_active_deadline(svc):
    first = _wait(svc)
    time.sleep(0.4)
    svc.send_message(first["session_id"], "under $150")
    b = svc.runtime.execs.get(first["execution_id"])["budget"]
    assert b["active_ms"] < 350, b
    assert b["segment_wall_deadline_ns"] is None


def test_answer_cannot_forge_input_beyond_the_schema(svc):
    first = _wait(svc)
    svc.send_message(first["session_id"], "under $150")
    ex = svc.runtime.execs.get(first["execution_id"])
    assert set(ex["input"]) <= {"category", "budget", "features", "customer_id", "text"}


def test_legacy_names_only_checkpoint_migrates_to_interrupted(tmp_path, monkeypatch):
    path = str(tmp_path / "catalog.sqlite")
    monkeypatch.setattr(catmod, "MIGRATIONS", [m for m in catmod.MIGRATIONS if m[0] <= 6])
    old = Catalog(path)
    old.migrate()
    with old.tx() as c:
        c.execute("INSERT INTO checkpoints VALUES ('wfr_old','t','r','w',1,'waiting',"
                  "'[\"search\"]','done',1)")
    monkeypatch.setattr(catmod, "MIGRATIONS", copy.copy(catmod.MIGRATIONS))
    monkeypatch.undo()
    new = Catalog(path)
    new.migrate()
    row = new.q1("SELECT * FROM checkpoints WHERE wf_run_id='wfr_old'")
    assert row["status"] == "interrupted" and "legacy" in row["reason"]


def test_answered_wait_node_is_succeeded_after_resume(svc):
    first = _wait(svc)
    assert svc.runtime.execs.get(first["execution_id"])["node_states"]["ask"] == "running"
    svc.send_message(first["session_id"], "under $150")
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["state"] == "completed" and ex["node_states"]["ask"] == "succeeded"


def test_fallback_handoff_ends_the_execution_failed_not_completed(svc):
    d = ask_then_finish("ask_then_fail")
    d["nodes"]["done"] = {"type": "fallback", "adapter": "default_agent"}
    del d["nodes"]["fallback"]
    d["nodes"]["search"]["on_error"] = "done"
    install_active(svc, d)
    first = svc.send_message(None, "recommend headphones")
    assert first["status"] == "waiting_input"
    second = svc.send_message(first["session_id"], "under $150")
    assert second["mode"] == "fallback" and second["status"] == "completed"
    ex = svc.runtime.execs.get(first["execution_id"])
    assert ex["state"] == "failed" and ex["reason"].startswith("fallback:")
