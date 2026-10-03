"""Workflow validation, policy enforcement inside workflows, shadow mode and allocation."""
import copy
import json

import pytest

from aelio import workflows as wfmod
from aelio.catalog import dumps, loads
from aelio.runtime import allocate
from aelio.services import Services
from repair_helpers import ask_then_finish, install_active

PID = "refund_requires_eligibility"


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _messages(svc, defn):
    res = wfmod.validate(defn, svc.registry)
    assert not res["valid"]
    return [e["message"] for e in res["errors"]]


def test_validator_rejects_unsafe_workflows(svc):
    base = wfmod.template()
    assert wfmod.validate(base, svc.registry)["valid"]

    d = copy.deepcopy(base)
    d["nodes"]["rank"]["next"] = "gather"
    assert any("back edge" in m for m in _messages(svc, d))

    d = copy.deepcopy(base)
    d["nodes"]["catalog"]["tool"] = "no_such_tool"
    assert any("unknown tool 'no_such_tool'" in m for m in _messages(svc, d))

    d = copy.deepcopy(base)
    del d["nodes"]["catalog"]["arguments"]["category"]
    assert any("required by search_catalog" in m for m in _messages(svc, d))

    d = copy.deepcopy(base)
    refund = {"type": "tool", "tool": "issue_refund",
              "arguments": {"order_id": {"value": "ord_1002"},
                            "idempotency_key": {"value": "k"}},
              "on_error": "fallback"}
    d["nodes"]["catalog"] = copy.deepcopy(refund)
    d["nodes"]["preferences"] = copy.deepcopy(refund)
    assert any("conflicting parallel writers of 'refunds'" in m for m in _messages(svc, d))

    d = copy.deepcopy(base)
    d["nodes"]["catalog"] = dict(refund, retry={"max": 1})
    assert "side-effecting tools are never auto-retried" in _messages(svc, d)

    d = ask_then_finish()
    d["nodes"]["ask"] = {"type": "tool", "tool": "get_preferences",
                         "arguments": {"customer_id": {"ref": "input.customer_id"}},
                         "next": "search", "on_error": "search"}
    del d["nodes"]["done"], d["nodes"]["fallback"]
    d["nodes"]["search"]["on_error"] = "ask"
    msgs = _messages(svc, d)
    assert "no exit: add a finish or fallback node" in msgs


def _refund_workflow():
    d = ask_then_finish("refund_in_workflow")
    d["nodes"]["search"]["next"] = "refund"
    d["nodes"]["refund"] = {"type": "tool", "tool": "issue_refund",
                            "arguments": {"order_id": {"value": "ord_1002"},
                                          "idempotency_key": {"value": "wf-refund-1"}},
                            "next": "done", "on_error": "fallback"}
    del d["nodes"]["ask"]
    return d


def test_enforced_policy_blocks_a_workflow_tool_call(svc):
    p = svc.policy(PID)
    svc.update_policy(PID, {"mode": "enforce"}, p["revision"])
    install_active(svc, _refund_workflow())
    out = svc.send_message(None, "recommend headphones")
    assert out["mode"] == "fallback" and out["blocked"] == 1, out
    assert out["execution_id"]
    rows = svc.catalog.q("SELECT verdict, policy_id FROM gate_decisions WHERE task_id=? AND "
                         "tool='issue_refund'", (out["task_id"],))
    assert [(r["verdict"], r["policy_id"]) for r in rows] == [("block", PID)]
    assert svc.world.refunds() == []
    receipts = svc.catalog.q("SELECT status FROM receipts WHERE task_id=? AND "
                             "tool='issue_refund'", (out["task_id"],))
    assert all(r["status"] != "succeeded" for r in receipts)


def test_clarification_after_fallback_is_answered_and_task_totals_add_up(svc):
    p = svc.policy(PID)
    svc.update_policy(PID, {"mode": "enforce"}, p["revision"])
    install_active(svc, _refund_workflow())
    first = svc.send_message(None, "recommend headphones")
    assert first["mode"] == "fallback" and first["status"] == "waiting_input"
    assert first["execution_state"] == "failed"
    second = svc.send_message(first["session_id"], "under $150")
    assert second["task_id"] == first["task_id"]
    assert second["status"] == "completed" and second["answer_text"], second
    assert second.get("resumed_at") is None
    assert svc.world.refunds() == []

    t = svc.analytics.task_detail(first["task_id"])
    runs = svc.catalog.q("SELECT * FROM runs WHERE task_id=?", (first["task_id"],))
    s = t["summary"]
    assert s["runs"] == len(runs) == 2
    for k in ("model_calls", "tool_attempts", "blocked_calls"):
        assert s[k] == sum(r[k] for r in runs), k
    assert s["cost_usd"] == pytest.approx(sum(r["cost_usd"] or 0 for r in runs))
    assert s["input_tokens"] == sum(r["input_tokens"] or 0 for r in runs)
    for r in runs:
        attempts = svc.catalog.q1("SELECT COALESCE(SUM(attempts),0) n FROM receipts WHERE "
                                  "run_id=?", (r["run_id"],))["n"]
        assert r["tool_attempts"] == attempts, r["run_id"]


def test_shadow_activation_never_routes_or_pins(svc):
    aid = install_active(svc, ask_then_finish())
    row = svc.catalog.q1("SELECT scope FROM activations WHERE activation_id=?", (aid,))
    scope = dict(loads(row["scope"]), mode="shadow")
    with svc.catalog.tx() as c:
        c.execute("UPDATE activations SET scope=? WHERE activation_id=?", (dumps(scope), aid))
    out = svc.send_message(None, "recommend headphones")
    assert out["mode"] == "shadow_eligibility" and not out.get("execution_id"), out
    assert svc.catalog.q1("SELECT COUNT(*) n FROM task_routes WHERE task_id=?",
                          (out["task_id"],))["n"] == 0
    assert svc.catalog.q1("SELECT COUNT(*) n FROM receipts WHERE task_id=? AND "
                          "execution_id IS NOT NULL", (out["task_id"],))["n"] == 0


def test_allocation_is_stable_and_proportional():
    tasks = [f"task-{i}" for i in range(4000)]
    first = [allocate("salt-a", t, 50) for t in tasks]
    assert first == [allocate("salt-a", t, 50) for t in tasks]
    assert 0.46 < sum(first) / len(tasks) < 0.54
    assert first != [allocate("salt-b", t, 50) for t in tasks]
    assert not any(allocate("s", t, 0) for t in tasks[:50])
    assert all(allocate("s", t, 100) for t in tasks[:50])


def test_partial_allocation_pins_each_task_route(svc):
    install_active(svc, ask_then_finish(), percentage=50)
    modes = {}
    for _ in range(12):
        first = svc.send_message(None, "recommend headphones")
        pin = svc.catalog.q1("SELECT route FROM task_routes WHERE task_id=?",
                             (first["task_id"],))
        assert pin is not None
        expected = "controlled_workflow" if pin["route"] == "workflow" else "agent"
        assert first["mode"] == expected, first
        again = svc.send_message(first["session_id"], "under $150")
        assert again["task_id"] == first["task_id"] and again["mode"] == expected
        assert svc.catalog.q1("SELECT route FROM task_routes WHERE task_id=?",
                              (first["task_id"],))["route"] == pin["route"]
        modes[first["task_id"]] = pin["route"]
    assert set(modes.values()) == {"agent", "workflow"}


CRASH_MID_EXPERIMENT = r"""
import os, sys, time
from aelio.services import Services
svc = Services(sys.argv[1], demo=True, latency_scale=0, job_workers=1)
svc.validate_workflow("recommend_from_catalog", 1)
eid = svc.create_experiment({"split": "holdout"})["experiment"]["experiment_id"]
while True:
    job = svc.experiment(eid)["job"]
    if job and job["progress"]["done"] >= 2:
        print(eid, flush=True)
        os._exit(0)
    time.sleep(0.01)
"""


def test_experiment_interrupted_by_a_crash_cannot_qualify_activation(tmp_path):
    import os
    import subprocess
    import sys
    ws = str(tmp_path / "ws")
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    out = subprocess.run([sys.executable, "-c", CRASH_MID_EXPERIMENT, ws], env=env,
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    eid = out.stdout.split()[-1]
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert eid in s.recovery["experiments"]
        exp = s.experiment(eid)
        assert exp["status"] == "interrupted" and exp["report"] is None
        assert exp["job"]["status"] == "interrupted"
        assert "cannot qualify" in exp["job"]["error"]
        review = s.activation_review("recommend_from_catalog", 1)
        assert not review["can_activate"]
        assert eid not in [e["experiment_id"] for e in review["evidence"]]
        with pytest.raises(PermissionError):
            s.activate("recommend_from_catalog", {"version": 1, "experiment_id": eid})
    finally:
        s.shutdown()


def _wait_done(s, eid, timeout=300):
    import time
    t0 = time.time()
    while s.experiment(eid)["status"] in ("pending", "running"):
        assert time.time() - t0 < timeout
        time.sleep(0.1)
    return s.experiment(eid)


def test_lifecycle_audit_and_pause_persist_across_restart(tmp_path):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    wid = "life_cycle"
    try:
        w = s.create_workflow({"template": True, "id": wid})
        d = wfmod.template()
        d["limits"]["deadline_ms"] = 12000
        s.update_workflow(wid, {"definition": d}, w["revision"])
        assert s.validate_workflow(wid, 1)["valid"]
        eid = s.create_experiment({"split": "holdout", "candidate": f"workflow:{wid}@1"}
                                  )["experiment"]["experiment_id"]
        exp = _wait_done(s, eid)
        assert exp["report"]["quality_gate"]["passed"], exp["report"]["quality_gate"]
        act = s.activate(wid, {"version": 1, "experiment_id": eid})
        paused = s.pause(wid)
        assert paused["activation_id"] == act["activation_id"]
    finally:
        s.shutdown()

    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        row = s.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? AND version=1", (wid,))
        assert loads(row["definition"])["limits"]["deadline_ms"] == 12000
        assert loads(row["validation"])["valid"] and row["status"] == "validated"
        assert s.experiment(eid)["report"]["quality_gate"]["passed"]
        assert s.catalog.q1("SELECT status FROM activations WHERE activation_id=?",
                            (act["activation_id"],))["status"] == "paused"
        assert s.runtime.active_activation("product_recommendation", "demo-shop-agent",
                                           True) is None
        acts = [r["action"] for r in s.catalog.q(
            "SELECT action FROM audit WHERE entity_id IN (?,?) ORDER BY created_ns",
            (f"{wid}@1", act["activation_id"]))]
        for a in ("workflow.create", "workflow.save_draft", "workflow.validate",
                  "workflow.activate", "workflow.pause"):
            assert a in acts, (a, acts)
        assert acts.index("workflow.activate") < acts.index("workflow.pause")
        out = s.send_message(None, "Recommend noise cancelling headphones under $200")
        assert out["mode"] == "agent"
    finally:
        s.shutdown()


def test_diagnostics_report_pipeline_state_without_content(svc):
    secret = "my private note 7731 about headphones"
    svc.send_message(None, f"Recommend headphones under $150 {secret}")
    d = svc.diagnostics()
    for k in ("ingest_lag_ms", "failed_batches", "jobs", "active_jobs", "ingest", "recovery",
              "provider"):
        assert k in d, k
    assert isinstance(d["jobs"], dict) and isinstance(d["failed_batches"], int)
    assert d["provider"]["paid_requests"] == 0
    blob = json.dumps(d, default=str)
    assert secret not in blob and "7731" not in blob
    assert "sk-" not in blob and "token" not in blob.lower().replace("tokens", "")


def test_activation_scope_excludes_other_agents_families_and_live_traffic(svc):
    aid = install_active(svc, ask_then_finish())
    rt = svc.runtime
    assert rt.active_activation("product_recommendation", "demo-shop-agent",
                                True)["activation_id"] == aid
    assert rt.active_activation("product_recommendation", "other-agent", True) is None
    assert rt.active_activation("refund_request", "demo-shop-agent", True) is None
    assert rt.active_activation("product_recommendation", "demo-shop-agent", False) is None
