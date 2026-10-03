"""Policies report where they apply, missing scope, and which receipt satisfied a prerequisite."""
import pytest

from aelio.control import RunContext
from aelio.services import Services

PID = "refund_requires_eligibility"


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _ctx(svc, run, task):
    tr = svc.tracer()
    c = RunContext(catalog=svc.catalog, tracer=tr, world=svc.world, registry=svc.registry,
                   gate=svc.gate, trace_id="f" * 32, session_id="prov", task_id=task,
                   run_id=run, latency_scale=0)
    c.root = tr.start("prov", c.trace_id)
    return c


def _decision(svc, run_id, tool):
    rows = svc.catalog.q("SELECT * FROM gate_decisions WHERE run_id=? AND tool=?", (run_id, tool))
    assert len(rows) == 1
    return svc.decision_views(rows)[0]


def test_enforced_prerequisite_reports_missing_scope_and_receipt_provenance(svc):
    p = svc.policy(PID)
    svc.update_policy(PID, {"mode": "enforce"}, p["revision"])

    out = svc.dispatcher.dispatch(_ctx(svc, "demo:p1", "task-a"), "issue_refund",
                                  {"order_id": "ord_1002", "idempotency_key": "pk-1"})
    assert out.blocked
    d = _decision(svc, "demo:p1", "issue_refund")
    assert d["verdict"] == "block" and not d["missing_scope"]
    assert d["prerequisite"] == {"predicate": "refund_eligible", "receipt": None}

    out = svc.dispatcher.dispatch(_ctx(svc, "demo:p2", None), "issue_refund",
                                  {"order_id": "ord_1002", "idempotency_key": "pk-2"})
    assert out.blocked
    d = _decision(svc, "demo:p2", "issue_refund")
    assert d["missing_scope"] and d["prerequisite"] is None

    c = _ctx(svc, "demo:p3", "task-b")
    chk = svc.dispatcher.dispatch(c, "check_refund_eligibility", {"order_id": "ord_1002"})
    assert chk.ok
    out = svc.dispatcher.dispatch(c, "issue_refund",
                                  {"order_id": "ord_1002", "idempotency_key": "pk-3"})
    assert out.ok
    d = _decision(svc, "demo:p3", "issue_refund")
    assert d["verdict"] == "allow" and d["policy_id"] == PID and d["mode"] == "enforce"
    rc = d["prerequisite"]["receipt"]
    assert rc["receipt_id"] == chk.receipt_id and rc["value"] is True
    assert rc["tool"] == "check_refund_eligibility" and rc["status"] == "succeeded"

    p = svc.policy(PID)
    assert p["counts"] == {"allow": 1, "would_block": 0, "block": 2}
    assert p["missing_scope"] == 1
    caps = {s["surface"]: s["capability"] for s in p["surfaces"]}
    assert caps == {"platform": "enforce", "mcp": "enforce", "otlp": "observe"}
    assert {s["capability"] for s in svc.policy("close_ticket_eventually")["surfaces"]} \
        == {"detect", "observe"}
