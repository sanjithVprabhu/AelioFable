"""Fixture helpers shared by the Run 2 repair regressions."""
import secrets

from aelio import workflows as wfmod
from aelio.catalog import dumps, now_ns


def ask_then_finish(wid="ask_budget"):
    """search (no budget) -> wait for budget -> finish with the saved search output."""
    d = wfmod.template()
    d["id"], d["version"] = wid, 1
    d["eligibility"] = {"all": [{"fact": "category_known", "op": "eq", "value": True}]}
    d["start"] = "search"
    d["nodes"] = {
        "search": {"type": "tool", "tool": "search_catalog",
                   "arguments": {"category": {"ref": "input.category"}},
                   "retry": {"max": 0}, "next": "ask", "on_error": "fallback"},
        "ask": {"type": "wait_input", "fields": ["budget"], "resume": "done"},
        "done": {"type": "finish", "result": {"ref": "nodes.search.output"}},
        "fallback": {"type": "fallback", "adapter": "default_agent"}}
    return d


def install_active(svc, defn, percentage=100, contracts=None):
    """Insert a validated workflow and an active fixture-scope activation (test setup only).

    The activation cites a synthetic experiment row labelled as test setup whose
    report carries `contracts` (default: current), so restart-time staleness
    checks treat it like real qualifying evidence."""
    from aelio.services import evidence_contracts
    res = wfmod.validate(defn, svc.registry)
    assert res["valid"], res["errors"]
    res["content_hash"] = wfmod.content_hash(defn)
    svc._insert_workflow(defn, "validated", {"test": True}, validation=res)
    aid = f"act_{secrets.token_hex(6)}"
    eid = f"exp_test_{secrets.token_hex(6)}"
    report = {"contracts": evidence_contracts() if contracts is None else contracts,
              "candidate_content_hash": res["content_hash"],
              "quality_gate": {"passed": True, "reasons": []},
              "evidence_label": "TEST SETUP — synthetic qualifying evidence"}
    with svc.catalog.tx() as c:
        c.execute("INSERT INTO experiments(experiment_id, name, dataset_id, split, baseline, "
                  "candidate, evaluator, provider_mode, budget, thresholds, job_id, status, "
                  "report, created_ns, snapshot_revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid, "test setup", "recommendations-holdout", "holdout", "agent:sequential",
                   f"workflow:{defn['id']}@{defn['version']}", "recommendation_correctness_v1",
                   "fixture", "{}", "{}", None, "completed", dumps(report), now_ns(),
                   svc.catalog.revision()))
        c.execute("INSERT INTO activations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (aid, defn["id"], defn["version"],
                   dumps({"families": [defn["family"]["id"]], "agents": ["demo-shop-agent"],
                          "fixture_only": True, "mode": "controlled"}),
                   percentage, "salt", eid, "active", None, now_ns(), None, "test"))
    return aid


def tool_receipts(svc, task_id, tool):
    return svc.catalog.q1("SELECT COUNT(*) n FROM receipts WHERE task_id=? AND tool=? AND "
                          "status IN ('started','succeeded','failed','uncertain')",
                          (task_id, tool))["n"]
