"""Evidence produced under older contracts cannot qualify or keep promotion."""
from aelio import workflows as wfmod
from aelio.services import Services, evidence_contracts
from repair_helpers import ask_then_finish, install_active


def _wf(wid):
    d = wfmod.template()
    d["id"] = wid
    return d


def test_restart_pauses_activation_backed_by_stale_evidence(tmp_path):
    root = str(tmp_path / "ws")
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    old = {**evidence_contracts(), "evaluator": "recommendation_correctness_v1@1"}
    stale = install_active(svc, _wf("stale_wf"), contracts=old)
    svc.shutdown()
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        assert stale in svc.recovery["paused_for_review"]
        row = svc.catalog.q1("SELECT status FROM activations WHERE activation_id=?", (stale,))
        assert row["status"] == "paused"
        audit = svc.catalog.q1("SELECT detail FROM audit WHERE action='workflow.pause_for_review'"
                               " AND entity_id=?", (stale,))
        assert "recommendation_correctness_v1@1" in audit["detail"]
        review = svc.activation_review("stale_wf", 1)
        assert not review["can_activate"]
        assert any("stale evidence" in p for p in review["problems"])
    finally:
        svc.shutdown()


def test_pause_keeps_existing_task_pins_and_history(tmp_path):
    root = str(tmp_path / "ws")
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    old = {**evidence_contracts(), "evaluator": "recommendation_correctness_v1@1"}
    d = ask_then_finish()
    d["id"] = "stale_ask"
    stale = install_active(svc, d, contracts=old)
    first = svc.send_message(None, "recommend headphones")
    assert first["status"] == "waiting_input" and first["mode"] == "controlled_workflow", first
    svc.shutdown()
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        assert stale in svc.recovery["paused_for_review"]
        hist = svc.catalog.q1("SELECT activation_id, workflow_id, workflow_version FROM runs "
                              "WHERE run_id=?", (first["run_id"],))
        assert (hist["activation_id"], hist["workflow_id"], hist["workflow_version"]) == (
            stale, "stale_ask", 1), "the historical run keeps its activation and version"
        second = svc.send_message(first["session_id"], "under $150")
        assert second["task_id"] == first["task_id"]
        assert second["execution_id"] == first["execution_id"], "the pinned task resumes"
        assert second["status"] == "completed" and second["mode"] == "controlled_workflow"
        ex = svc.runtime.execs.get(first["execution_id"])
        assert (ex["workflow_id"], ex["workflow_version"]) == ("stale_ask", 1)
        fresh = svc.send_message(None, "recommend a laptop under $1500")
        assert fresh["mode"] != "controlled_workflow", "new tasks are not routed while paused"
    finally:
        svc.shutdown()


def test_current_evidence_survives_restart(tmp_path):
    root = str(tmp_path / "ws")
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    ok = install_active(svc, _wf("fresh_wf"))
    svc.shutdown()
    svc = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        assert ok not in svc.recovery["paused_for_review"]
        assert svc.activation_review("fresh_wf", 1)["can_activate"]
    finally:
        svc.shutdown()


def test_experiment_gate_requires_verified_visible_answers(tmp_path):
    svc = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    try:
        res = svc.create_experiment({"split": "development", "baseline": "agent:sequential",
                                     "candidate": "agent:cheap_wrong"})
        import time
        jid = res["job"]["job_id"]
        deadline = time.time() + 120
        while svc.jobs.get(jid)["status"] in ("pending", "running"):
            assert time.time() < deadline
            time.sleep(0.1)
        exp = svc.experiment(res["experiment"]["experiment_id"])
        rep = exp["report"]
        assert rep["contracts"] == evidence_contracts()
        assert rep["quality_gate"]["passed"] is False
        cov = rep["totals"]["candidate"]["coverage"]
        assert sum(cov.values()) > 0
        assert (rep["baseline"], rep["candidate"], rep["split"]) == (
            "agent:sequential", "agent:cheap_wrong", "development")
        assert rep["dataset"] and rep["dataset_hash"]
        assert set(cov) >= {"verified", "partial", "unknown", "failed"}
        rows = [r for r in rep["cases"] if r.get("candidate")]
        settled = [r for r in rows if r["candidate"]["result"] != "waiting"]
        assert sum(cov.values()) == len(settled), "every settled case is in the coverage tally"
        assert all("fallback" in r["candidate"] for r in rows)
        assert set(rep["quality_gate"]["visible_answer_unverified"]) == {
            r["scenario_id"] for r in settled if r["candidate"]["coverage"] != "verified"}
    finally:
        svc.shutdown()
