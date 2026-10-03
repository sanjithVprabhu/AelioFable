"""Kill a real process at checkpoint boundaries, restart on the same workspace, verify.

Each scenario runs the first part in a subprocess that is SIGKILLed (or exits
hard) at a known boundary, then a fresh `Services` opens the same workspace.
Assertions are about identities, receipts and outcomes, not just liveness.
"""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from aelio.services import Services
from repair_helpers import tool_receipts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRELUDE = f"""
import json, os, sys, time
sys.path.insert(0, {ROOT!r}); sys.path.insert(0, {os.path.join(ROOT, 'tests')!r})
from aelio import workflows as wfmod
from aelio.services import Services
from repair_helpers import install_active, ask_then_finish
ws, marker = sys.argv[1], sys.argv[2]
svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
def mark(info):
    with open(marker + ".tmp", "w") as f:
        json.dump(info, f)
    os.replace(marker + ".tmp", marker)
"""


def _two_reads():
    d = {"schema_version": 1, "id": "two_reads", "version": 1, "name": "two reads",
         "family": {"id": "product_recommendation", "version": 1},
         "input_schema": "recommendation_request_v1",
         "output_schema": "recommendation_result_v1",
         "compatibility": {"tool_schema_version": "demo_catalog_v1"},
         "eligibility": {"all": [{"fact": "category_known", "op": "eq", "value": True}]},
         "limits": {"deadline_ms": 60000, "max_model_calls": 2, "max_tool_attempts": 6,
                    "max_fallbacks": 1},
         "start": "prefs",
         "nodes": {
             "prefs": {"type": "tool", "tool": "get_preferences",
                       "arguments": {"customer_id": {"ref": "input.customer_id"}},
                       "next": "search", "on_error": "fallback"},
             "search": {"type": "tool", "tool": "search_catalog",
                        "arguments": {"category": {"ref": "input.category"}},
                        "retry": {"max": 0}, "next": "done", "on_error": "fallback"},
             "done": {"type": "finish", "result": {"ref": "nodes.search.output"}},
             "fallback": {"type": "fallback", "adapter": "default_agent"}}}
    return d


def _refund_flow():
    d = _two_reads()
    d["id"] = "refund_then_finish"
    d["start"] = "refund"
    d["nodes"] = {
        "refund": {"type": "tool", "tool": "issue_refund",
                   "arguments": {"order_id": {"value": "ord_1002"},
                                 "idempotency_key": {"value": "rk-restart"}},
                   "next": "done", "on_error": "fallback"},
        "done": {"type": "finish", "result": {"ref": "nodes.refund.output"}},
        "fallback": {"type": "fallback", "adapter": "default_agent"}}
    return d


def _run_child(tmp_path, body, kill_on_marker=True, timeout=60):
    script = tmp_path / "child.py"
    script.write_text(PRELUDE + textwrap.dedent(body))
    ws = str(tmp_path / "ws")
    marker = str(tmp_path / "marker.json")
    env = {**os.environ, "PYTHONPATH": ROOT}
    p = subprocess.Popen([sys.executable, str(script), ws, marker], env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(marker) or p.poll() is not None:
            break
        time.sleep(0.05)
    info = json.load(open(marker)) if os.path.exists(marker) else None
    if p.poll() is None:
        if kill_on_marker:
            p.send_signal(signal.SIGKILL)
        p.wait(timeout=30)
    out, err = p.communicate()
    assert info is not None, err.decode()[-3000:]
    return ws, info


def _wait_state(svc, eid, states, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ex = svc.runtime.execs.get(eid)
        if ex["state"] in states:
            return ex
        time.sleep(0.05)
    raise AssertionError(svc.runtime.execs.get(eid))


def test_crash_during_read_resumes_without_repeating_completed_work(tmp_path):
    ws, info = _run_child(tmp_path, f"""
        import json as _j
        defn = _j.loads({json.dumps(json.dumps(_two_reads()))})
        install_active(svc, defn)
        spec = svc.registry.get("search_catalog")
        def hang(world, args):
            ex = svc.catalog.q1("SELECT execution_id, task_id FROM workflow_executions")
            mark({{"execution_id": ex["execution_id"], "task_id": ex["task_id"]}})
            time.sleep(120)
        spec.fn = hang
        spec.timeout_s = 300
        svc.send_message(None, "recommend headphones under $150", wait_s=300)
    """)
    svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        rec = {d["execution_id"]: d for d in svc.recovery["executions"]}
        assert rec[info["execution_id"]]["decision"] == "resume"
        ex = _wait_state(svc, info["execution_id"], ("completed",))
        assert ex["run_count"] == 2 and ex["task_id"] == info["task_id"]
        assert tool_receipts(svc, info["task_id"], "get_preferences") == 1
        runs = svc.catalog.q("SELECT DISTINCT run_id FROM receipts WHERE execution_id=?",
                             (info["execution_id"],))
        assert len(runs) == 2
        searches = svc.catalog.q("SELECT status, transport_outcome FROM receipts WHERE "
                                 "execution_id=? AND tool='search_catalog' ORDER BY created_ns",
                                 (info["execution_id"],))
        assert [r["status"] for r in searches] == ["failed", "succeeded"]
        assert searches[0]["transport_outcome"] == "interrupted"
        live = None
        for _ in range(200):
            live = svc.catalog.q1("SELECT status FROM live_tasks WHERE task_id=?",
                                  (info["task_id"],))
            if live:
                break
            time.sleep(0.05)
        assert live and live["status"] == "completed"
    finally:
        svc.shutdown()


def test_crash_after_a_write_never_repeats_it(tmp_path):
    ws, info = _run_child(tmp_path, f"""
        import json as _j
        defn = _j.loads({json.dumps(json.dumps(_refund_flow()))})
        install_active(svc, defn)
        spec = svc.registry.get("issue_refund")
        real = spec.fn
        def write_then_hang(world, args):
            r = real(world, args)
            ex = svc.catalog.q1("SELECT execution_id, task_id FROM workflow_executions")
            mark({{"execution_id": ex["execution_id"], "task_id": ex["task_id"]}})
            time.sleep(120)
            return r
        spec.fn = write_then_hang
        svc.send_message(None, "recommend headphones under $150", wait_s=300)
    """)
    svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert svc.recovery["receipts"]["applied"] == 1
        rec = {d["execution_id"]: d for d in svc.recovery["executions"]}
        d = rec[info["execution_id"]]
        assert d["decision"] != "resume" and "not repeated" in d["decision"], d
        time.sleep(0.5)
        refunds = [r for r in svc.world.refunds() if r["idempotency_key"] == "rk-restart"]
        assert len(refunds) == 1
        rows = svc.catalog.q("SELECT status, reconciled FROM receipts WHERE tool='issue_refund'")
        assert [r["status"] for r in rows] == ["succeeded"]
        assert rows[0]["reconciled"].startswith("applied")
        assert svc.runtime.execs.get(info["execution_id"])["state"] == "interrupted"
    finally:
        svc.shutdown()


def test_restart_while_waiting_then_answer_resumes(tmp_path):
    ws, info = _run_child(tmp_path, """
        install_active(svc, ask_then_finish())
        first = svc.send_message(None, "recommend headphones")
        mark({"execution_id": first["execution_id"], "task_id": first["task_id"],
              "session_id": first["session_id"], "status": first["status"]})
        os._exit(0)
    """, kill_on_marker=False)
    assert info["status"] == "waiting_input"
    svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert svc.runtime.execs.get(info["execution_id"])["state"] == "waiting_input"
        out = svc.send_message(info["session_id"], "under $150")
        assert out["status"] == "completed" and out["task_id"] == info["task_id"]
        assert out["execution_id"] == info["execution_id"]
        assert tool_receipts(svc, info["task_id"], "search_catalog") == 1
    finally:
        svc.shutdown()


def test_crash_after_answer_claim_resumes_automatically(tmp_path):
    ws, info = _run_child(tmp_path, """
        install_active(svc, ask_then_finish())
        first = svc.send_message(None, "recommend headphones")
        ex = svc.runtime.execs.get(first["execution_id"])
        claimed = svc.runtime.execs.claim_resume(ex["execution_id"], ex["revision"],
                                                 "demo:run_claimed")
        svc.runtime.execs.save(claimed, input={**claimed["input"], "budget": 150})
        mark({"execution_id": first["execution_id"], "task_id": first["task_id"]})
        os._exit(0)
    """, kill_on_marker=False)
    svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        ex = _wait_state(svc, info["execution_id"], ("completed",))
        assert ex["run_count"] == 3 and ex["input"]["budget"] == 150
        assert tool_receipts(svc, info["task_id"], "search_catalog") == 1
    finally:
        svc.shutdown()


def test_downtime_past_the_deadline_fails_without_fallback(tmp_path):
    ws, info = _run_child(tmp_path, f"""
        import json as _j
        defn = _j.loads({json.dumps(json.dumps(_two_reads()))})
        defn["limits"]["deadline_ms"] = 1500
        install_active(svc, defn)
        spec = svc.registry.get("search_catalog")
        def hang(world, args):
            ex = svc.catalog.q1("SELECT execution_id FROM workflow_executions")
            mark({{"execution_id": ex["execution_id"]}})
            time.sleep(120)
        spec.fn = hang
        svc.send_message(None, "recommend headphones under $150", wait_s=300)
    """)
    time.sleep(1.6)
    svc = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        ex = svc.runtime.execs.get(info["execution_id"])
        assert ex["state"] == "failed" and "deadline" in ex["reason"], ex
        assert ex["budget"]["active_ms"] == ex["budget"]["limits"]["active_ms"]
    finally:
        svc.shutdown()


@pytest.mark.parametrize("n", [1])
def test_restart_with_nothing_in_flight_changes_nothing(tmp_path, n):
    ws = str(tmp_path / "ws")
    s = Services(ws, demo=True, latency_scale=0, job_workers=1)
    s.shutdown()
    s2 = Services(ws, demo=True, latency_scale=0, job_workers=1)
    try:
        assert s2.recovery["executions"] == [] and s2.resume_jobs == []
    finally:
        s2.shutdown()
