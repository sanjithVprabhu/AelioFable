"""Sage cannot trust uncommitted claims or keep withdrawn facts authorized."""
from aelio.sage import Sage


def test_commit_then_source_withdrawal_revokes_decision(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    sage.add_source("crm", kind="system", trust=0.9, authoritative_for=["address"])
    sage.add_claim("crm", "customer:1", "address", "A", "run-1")
    assert sage.believe("customer:1", "address")["status"] == "unknown"
    assert sage.confirm("run-1") == 1
    belief = sage.believe("customer:1", "address")
    assert belief["value"] == "A" and belief["source_ids"] == ["crm"]
    audited = sage.audit("customer:1", "address")
    assert audited["policy_version"] == belief["policy_version"]
    assert audited["facts"][0]["support"][0]["source_id"] == "crm"
    decision = sage.record_decision("run-2", "flow@1", "ship", "rules@1",
                                    [belief["fact_id"]], "allow")
    assert sage.decision_valid(decision)
    sage.flag_source("crm")
    assert sage.believe("customer:1", "address")["status"] == "unknown"
    history = sage.audit("customer:1", "address")["facts"][0]
    assert history["status"] == "withdrawn"
    assert [e["to_status"] for e in history["transitions"]] == [
        "pending", "accepted", "withdrawn"]
    assert not sage.decision_valid(decision)
    sage.flag_source("crm")  # idempotent; do not accrue a second strike


def test_replacement_needs_stronger_independent_support(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    for source, trust in (("a", 0.7), ("b", 0.8), ("c", 0.8)):
        sage.add_source(source, kind="agent", trust=trust)
    sage.add_claim("a", "order:1", "status", "open", "run-a")
    sage.confirm("run-a")
    first = sage.believe("order:1", "status")
    sage.add_claim("b", "order:1", "status", "closed", "run-b")
    sage.confirm("run-b")
    assert sage.believe("order:1", "status")["fact_id"] == first["fact_id"]
    decision = sage.record_decision("run-ship", "flow@1", "ship", "rules@1",
                                    [first["fact_id"]], "allow")
    sage.add_claim("c", "order:1", "status", "closed", "run-c")
    sage.confirm("run-c")
    assert sage.believe("order:1", "status")["value"] == "closed"
    assert not sage.decision_valid(decision)


def test_latest_claim_per_source_counts_once_and_ties_are_unknown(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    sage.add_source("a", kind="agent", trust=0.7)
    sage.add_source("b", kind="agent", trust=0.7)
    sage.add_claim("a", "sku:1", "stock", 1, "run-a1")
    sage.confirm("run-a1")
    sage.add_claim("a", "sku:1", "stock", 1, "run-a2")
    sage.confirm("run-a2")
    belief = sage.believe("sku:1", "stock")
    assert belief["source_ids"] == ["a"]
    sage.add_claim("b", "sku:1", "stock", 0, "run-b")
    sage.confirm("run-b")
    assert sage.believe("sku:1", "stock")["value"] == 1  # not enough to overturn
    sage.flag_source("a")
    assert sage.believe("sku:1", "stock")["value"] == 0


def test_policy_revision_withdraws_insufficient_fact(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    sage.add_source("a", kind="agent", trust=0.7)
    sage.add_claim("a", "item:1", "safe", True, "run")
    sage.confirm("run")
    belief = sage.believe("item:1", "safe")
    decision = sage.record_decision("run2", "flow@1", "approve", "rules@1",
                                    [belief["fact_id"]], "allow")
    assert sage.set_policy(0.8, 1.4) == 2
    assert sage.believe("item:1", "safe")["status"] == "unknown"
    assert not sage.decision_valid(decision)


def test_owned_system_of_record_overrides_and_conflict_is_unknown(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    sage.add_source("agent", kind="agent", trust=0.9)
    sage.add_source("crm", kind="system", trust=0.5, authoritative_for=["status"])
    sage.add_source("erp", kind="system", trust=0.6, authoritative_for=["status"])
    sage.add_claim("agent", "order:1", "status", "pending", "run-a")
    sage.confirm("run-a")
    first = sage.believe("order:1", "status")
    sage.add_claim("crm", "order:1", "status", "shipped", "run-b")
    sage.confirm("run-b")
    assert sage.believe("order:1", "status")["value"] == "shipped"
    assert sage.audit("order:1", "status")["facts"][0]["fact_id"] == first["fact_id"]
    sage.add_claim("erp", "order:1", "status", "cancelled", "run-c")
    sage.confirm("run-c")
    assert sage.believe("order:1", "status")["status"] == "unknown"


def test_equal_strong_challengers_make_belief_unknown(tmp_path):
    sage = Sage(tmp_path / "sage.db")
    sage.add_source("old", kind="agent", trust=0.7)
    for source in ("a", "b", "c", "d"):
        sage.add_source(source, kind="agent", trust=0.8)
    sage.add_claim("old", "order:2", "status", "pending", "initial")
    sage.confirm("initial")
    for source, value in (("a", "one"), ("b", "one"),
                          ("c", "two"), ("d", "two")):
        sage.add_claim(source, "order:2", "status", value, "challengers")
    sage.confirm("challengers")
    assert sage.believe("order:2", "status")["status"] == "unknown"
