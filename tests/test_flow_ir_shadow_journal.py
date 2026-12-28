"""Signed shadow observations remain diagnostic until real provenance exists."""
from __future__ import annotations

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from aelio.catalog import Catalog
from aelio.flow_ir_shadow_journal import ShadowJournal, sign_shadow_event

COLLECTOR = b"collector-controlled-outside-workspace-key-01"
REVIEWER = b"reviewer-controlled-outside-workspace-key-02"
FLOW = "a" * 64
RULE = "b" * 64
REGISTRY = "c" * 64


def _request(n, *, origin="request", route="flow", rule=RULE):
    return {"stage": "request", "request_id": f"req-{n}",
            "source_run_id": f"run-{n}", "source_trace_id": f"trace-{n}",
            "origin": origin, "ask": "Read item", "flow_id": "read_item",
            "flow_version": 1, "flow_digest": FLOW, "rule_digest": rule,
            "registry_digest": REGISTRY, "preview_route": route}


def _review(request, *, expected="flow", agent="resolved", flow="resolved"):
    from aelio.catalog import dumps

    return {"stage": "review", "request_id": request["request_id"],
            "request_digest": hashlib.sha256(dumps(request).encode()).hexdigest(),
            "reviewer_id": "independent-reviewer", "evidence_id": "committed-run-1",
            "expected_route": expected, "agent_outcome": agent, "flow_outcome": flow}


def _append(journal, payload):
    key = COLLECTOR if payload["stage"] == "request" else REVIEWER
    return journal.append(payload, sign_shadow_event(payload, key))


def _report(journal, rule=RULE):
    return journal.report(flow_id="read_item", flow_version=1, flow_digest=FLOW,
                          rule_digest=rule, registry_digest=REGISTRY)


def test_restart_matrix_keeps_unknowns_abstentions_and_fixtures_out_of_gate(tmp_path):
    path = str(tmp_path / "catalog.sqlite")
    catalog = Catalog(path)
    journal = ShadowJournal(catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    one = _request(1)
    two = _request(2, route="agent")
    three = _request(3, origin="fixture")
    four = _request(4)
    for request in (one, two, three, four):
        _append(journal, request)
    _append(journal, _review(one))
    _append(journal, _review(two, expected="flow", flow=None))
    _append(journal, _review(three, expected="agent", flow="different"))
    catalog.close()

    catalog = Catalog(path)
    journal = ShadowJournal(catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    report = _report(journal)
    assert report["denominator"] == 4
    assert report["attested_request_rows"] == 3 and report["fixture_rows"] == 1
    assert report["matrix"]["flow"]["flow"] == 1
    assert report["matrix"]["flow"]["agent"] == report["abstentions"] == 1
    assert report["matrix"]["agent"]["flow"] == report["wrong_routes"] == 1
    assert report["matrix"]["unknown"]["flow"] == 1
    assert report["outcomes"] == {"match": 1, "mismatch": 1, "unknown": 2}
    assert report["real_shadow_runs"] == 0 and report["promotion_ready"] is False
    catalog.close()


def test_signature_review_binding_and_rule_drift_fail_unknown(tmp_path):
    catalog = Catalog(str(tmp_path / "catalog.sqlite"))
    journal = ShadowJournal(catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    request = _request(1)
    with pytest.raises(ValueError, match="signature"):
        journal.append(request, sign_shadow_event(request, REVIEWER))
    assert _report(journal)["denominator"] == 0
    _append(journal, request)
    review = _review(request)
    review["request_digest"] = "f" * 64
    with pytest.raises(ValueError, match="changed"):
        _append(journal, review)
    assert _report(journal)["outcomes"]["unknown"] == 1
    _append(journal, _review(request))
    stale = _report(journal, rule="d" * 64)
    assert stale["denominator"] == 1 and stale["matrix"]["unknown"]["unknown"] == 1
    assert stale["outcomes"]["unknown"] == 1
    assert stale["promotion_ready"] is False
    catalog.close()


def test_append_only_conflicting_retry_and_concurrent_source_reuse(tmp_path):
    catalog = Catalog(str(tmp_path / "catalog.sqlite"))
    journal = ShadowJournal(catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    request = _request(1)
    _append(journal, request)
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        _append(journal, request)
    same_source = _request(2)
    same_source["source_run_id"] = request["source_run_id"]
    with pytest.raises(ValueError, match="already observed"):
        _append(journal, same_source)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with catalog.tx() as db:
            db.execute("DELETE FROM flow_shadow_events")

    contenders = [_request(i) for i in range(3, 13)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda payload: _append(journal, payload), contenders))
    assert _report(journal)["denominator"] == 11
    assert _report(journal)["outcomes"]["unknown"] == 11
    catalog.close()


def test_existing_v10_catalog_migrates_without_losing_runs(tmp_path):
    path = str(tmp_path / "existing.sqlite")
    catalog = Catalog(path)
    with catalog.tx() as db:
        db.execute("INSERT INTO runs(run_id, status, completeness, revision, "
                   "identity_source) VALUES ('existing-run', 'completed', 'complete', 1, 'test')")
        # Recreate an actual v10 schema: later migrations add both tables and
        # their append-only triggers. Merely changing meta leaves a hybrid DB.
        db.execute("DROP TRIGGER flow_review_artifacts_no_update")
        db.execute("DROP TRIGGER flow_review_artifacts_no_delete")
        db.execute("DROP TABLE flow_review_artifacts")
        db.execute("DROP TRIGGER flow_shadow_events_no_update")
        db.execute("DROP TRIGGER flow_shadow_events_no_delete")
        db.execute("DROP TABLE flow_shadow_events")
        db.execute("UPDATE meta SET value='10' WHERE key='schema_version'")
    catalog.close()

    upgraded = Catalog(path)
    assert upgraded.version() == 12
    assert upgraded.q1("SELECT run_id FROM runs WHERE run_id='existing-run'")[0] == "existing-run"
    assert upgraded.q1("SELECT name FROM sqlite_master WHERE name='flow_review_artifacts'")
    journal = ShadowJournal(upgraded, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    _append(journal, _request(1))
    assert _report(journal)["denominator"] == 1
    upgraded.close()
