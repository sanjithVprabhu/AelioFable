"""Canonical shadow observations remain offline and fail unknown on drift."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from aelio.catalog import Catalog, dumps
from aelio.flow_ir_compiler import RecordedStep, TrainingTrace, compile_readonly
from aelio.flow_ir_shadow_evidence import CanonicalShadowEvidence
from aelio.flow_ir_shadow_journal import ShadowJournal, sign_shadow_event
from aelio.services import Services
from aelio.tools import Registry, ToolSpec


INPUT = {"type": "object", "properties": {"item": {"type": "string"}},
         "required": ["item"], "additionalProperties": False}
OUTPUT = {"type": "object", "properties": {"ready": {"type": "boolean"}},
          "required": ["ready"], "additionalProperties": False}
RULES = b"constraints:\n  - {id: R1, type: prohibition, after: read_item, never: write_item}\n"
COLLECTOR = b"collector-held-outside-the-repository-01"
REVIEWER = b"reviewer-held-outside-the-repository-02"


class Ingestor:
    def __init__(self, events):
        self.events = events

    def events_for_runs(self, run_ids):
        return {rid: self.events.get(rid, []) for rid in run_ids}


def _setup(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog = Catalog(str(path))
    registry = Registry("shadow-read@1")
    registry.add(ToolSpec("read_item", lambda _, args: {"ready": True}, INPUT,
                          OUTPUT, max_retries=0))
    training = [TrainingTrace(f"train-{n}", "Read item", {"item": f"i-{n}"},
                              (RecordedStep("read_item", {"item": f"i-{n}"},
                                            {"ready": True}),), "resolved")
                for n in (1, 2)]
    result = compile_readonly(training, registry, RULES, flow_id="read_flow",
                              version=1, ask="Read item", owner="test",
                              input_schema=INPUT)
    assert result.candidate_ready, result.to_dict()
    final = {"business_outcome": "resolved"}
    with catalog.tx() as db:
        db.execute("INSERT INTO runs(run_id,status,completeness,revision,"
                   "identity_source,entry_facts,result) VALUES (?,?,?,?,?,?,?)",
                   ("run-3", "completed", "complete", 1, "explicit",
                    json.dumps({"item": "i-3"}), json.dumps(final)))
    common = {"schema_version": 9, "run_id": "run-3", "trace_id": "trace-3",
              "identity_source": "explicit", "status": "ok"}
    events = {"run-3": [
        {**common, "event_id": "root-3", "kind": "run", "objective": "Read item",
         "run_status": "completed", "facts": json.dumps({"item": "i-3"}),
         "result": json.dumps(final)},
        {**common, "event_id": "tool-3", "kind": "tool", "name": "read_item",
         "ts_start_ns": 3, "arguments": json.dumps({"item": "i-3"}),
         "result": json.dumps({"ready": True})},
    ]}
    svc = SimpleNamespace(catalog=catalog, ingestor=Ingestor(events))
    journal = ShadowJournal(catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    bridge = CanonicalShadowEvidence(svc, journal, result.flow, registry, RULES)
    return svc, journal, bridge


def test_committed_request_and_review_bind_source_and_restart(tmp_path):
    path = tmp_path / "catalog.sqlite"
    svc, journal, bridge = _setup(path)
    request = bridge.observe(request_id="req-3", run_id="run-3")
    assert request["source_trace_id"] == "trace-3"
    assert len(request["source_evidence_digest"]) == 64
    review = bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                           expected_route="flow", flow_outcome="resolved")
    assert review["agent_outcome"] == "resolved"
    assert review["evidence_id"] == request["source_evidence_digest"]
    report = bridge.report()
    assert report["denominator"] == 1
    assert report["fixture_rows"] == 1
    assert sum(sum(row.values()) for row in report["matrix"].values()) == 1
    assert report["outcomes"]["match"] == 1
    assert report["cases"][0]["flow_outcome_source"] == "reviewer_attested"
    assert report["real_shadow_runs"] == 0 and report["promotion_ready"] is False
    svc.catalog.close()

    reopened = Catalog(str(path))
    svc.catalog = reopened
    journal = ShadowJournal(reopened, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    bridge = CanonicalShadowEvidence(svc, journal, bridge.flow, bridge.registry, RULES)
    assert bridge.report()["outcomes"]["match"] == 1
    with pytest.raises(ValueError, match="already observed"):
        bridge.observe(request_id="another-request", run_id="run-3")
    reopened.close()


def test_forged_identity_unknown_outcome_and_wrong_key_rejected(tmp_path):
    svc, journal, bridge = _setup(tmp_path / "catalog.sqlite")
    try:
        with pytest.raises(ValueError, match="exist"):
            bridge.observe(request_id="forged", run_id="not-a-run")
        svc.catalog.q1("SELECT 1")
        request = bridge.observe(request_id="req-3", run_id="run-3")
        forged = {**request, "source_trace_id": "invented"}
        with pytest.raises(ValueError, match="changed"):
            bridge._current(forged)
        with pytest.raises(ValueError, match="signature"):
            journal.append({**request, "request_id": "wrong-key"},
                           sign_shadow_event({**request, "request_id": "wrong-key"},
                                             REVIEWER))
        with svc.catalog.tx() as db:
            db.execute("UPDATE runs SET result=? WHERE run_id='run-3'",
                       (json.dumps({"business_outcome": "unknown"}),))
        with pytest.raises(ValueError, match="business outcome"):
            bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                          expected_route="flow", flow_outcome="resolved")
        report = bridge.report()
        assert report["denominator"] == report["outcomes"]["unknown"] == 1
        assert report["matrix"]["unknown"]["unknown"] == 1
        assert report["real_shadow_runs"] == 0
    finally:
        svc.catalog.close()


def test_result_or_root_drift_and_forged_review_fail_unknown(tmp_path):
    for mutation in ("result", "root", "review"):
        svc, journal, bridge = _setup(tmp_path / mutation / "catalog.sqlite")
        try:
            bridge.observe(request_id="req-3", run_id="run-3")
            bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                          expected_route="flow", flow_outcome="resolved")
            if mutation == "result":
                svc.ingestor.events["run-3"][1]["result"] = json.dumps({"ready": False})
            elif mutation == "root":
                svc.ingestor.events["run-3"][0]["result"] = json.dumps(
                    {"business_outcome": "not_resolved"})
            else:
                with svc.catalog.tx() as db:
                    db.execute("DROP TRIGGER flow_shadow_events_no_update")
                    db.execute("UPDATE flow_shadow_events SET signature=? "
                               "WHERE stage='review'", ("0" * 64,))
            report = bridge.report()
            assert report["denominator"] == 1
            assert report["outcomes"]["unknown"] == 1
            assert report["matrix"]["unknown"]["unknown"] == 1
            assert report["promotion_ready"] is False
        finally:
            svc.catalog.close()


@pytest.mark.parametrize("field", ("request_digest", "evidence_id", "agent_outcome"))
def test_correctly_signed_inconsistent_review_cannot_create_agreement(tmp_path, field):
    svc, journal, bridge = _setup(tmp_path / field / "catalog.sqlite")
    try:
        request = bridge.observe(request_id="req-3", run_id="run-3")
        review = {
            "stage": "review", "request_id": "req-3",
            "request_digest": hashlib.sha256(dumps(request).encode()).hexdigest(),
            "reviewer_id": "reviewer-a",
            "evidence_id": request["source_evidence_digest"],
            "expected_route": "flow", "agent_outcome": "resolved",
            "flow_outcome": "resolved",
        }
        review[field] = "f" * 64 if field != "agent_outcome" else "not_resolved"
        signature = sign_shadow_event(review, REVIEWER)
        if field == "request_digest":
            with pytest.raises(ValueError, match="changed"):
                journal.append(review, signature)
        else:
            journal.append(review, signature)
        report = bridge.report()
        assert report["denominator"] == 1
        assert report["outcomes"] == {"match": 0, "mismatch": 0, "unknown": 1}
        assert report["matrix"]["unknown"]["unknown"] == 1
        assert report["promotion_ready"] is False
    finally:
        svc.catalog.close()


def test_correctly_signed_forged_source_digest_is_unknown(tmp_path):
    source_svc, _, source_bridge = _setup(tmp_path / "source" / "catalog.sqlite")
    try:
        request = source_bridge.observe(request_id="req-3", run_id="run-3")
    finally:
        source_svc.catalog.close()

    svc, journal, bridge = _setup(tmp_path / "target" / "catalog.sqlite")
    try:
        forged = {**request, "source_evidence_digest": "f" * 64}
        assert forged["source_evidence_digest"] != request["source_evidence_digest"]
        journal.append(forged, sign_shadow_event(forged, COLLECTOR))
        report = bridge.report()
        assert report["denominator"] == 1
        assert report["matrix"]["unknown"]["unknown"] == 1
        assert report["outcomes"]["unknown"] == 1
        assert report["real_shadow_runs"] == 0
    finally:
        svc.catalog.close()


def test_post_observation_committed_catalog_change_is_unknown(tmp_path):
    svc, _, bridge = _setup(tmp_path / "catalog.sqlite")
    try:
        bridge.observe(request_id="req-3", run_id="run-3")
        revised = json.dumps({"business_outcome": "not_resolved"})
        with svc.catalog.tx() as db:
            db.execute("UPDATE runs SET result=? WHERE run_id='run-3'", (revised,))
        svc.ingestor.events["run-3"][0]["result"] = revised
        with pytest.raises(ValueError, match="changed"):
            bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                          expected_route="flow", flow_outcome="resolved")
        report = bridge.report()
        assert report["denominator"] == 1
        assert report["matrix"]["unknown"]["unknown"] == 1
        assert report["outcomes"]["unknown"] == 1
    finally:
        svc.catalog.close()


def test_matrix_counts_wrong_route_and_missing_review_in_denominator(tmp_path):
    svc, _, bridge = _setup(tmp_path / "catalog.sqlite")
    try:
        for number in (4, 5):
            run_id = f"run-{number}"
            trace_id = f"trace-{number}"
            facts = json.dumps({"item": f"i-{number}"})
            result = json.dumps({"business_outcome": "resolved"})
            with svc.catalog.tx() as db:
                db.execute("INSERT INTO runs(run_id,status,completeness,revision,"
                           "identity_source,entry_facts,result) VALUES (?,?,?,?,?,?,?)",
                           (run_id, "completed", "complete", 1, "explicit", facts, result))
            common = {"schema_version": 9, "run_id": run_id,
                      "trace_id": trace_id, "identity_source": "explicit",
                      "status": "ok"}
            svc.ingestor.events[run_id] = [
                {**common, "event_id": f"root-{number}", "kind": "run",
                 "objective": "Read item", "run_status": "completed",
                 "facts": facts, "result": result},
                {**common, "event_id": f"tool-{number}", "kind": "tool",
                 "name": "read_item", "ts_start_ns": number,
                 "arguments": facts, "result": json.dumps({"ready": True})},
            ]
        for number in (3, 4, 5):
            bridge.observe(request_id=f"req-{number}", run_id=f"run-{number}")
        bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                      expected_route="flow", flow_outcome="resolved")
        bridge.review(request_id="req-4", reviewer_id="reviewer-a",
                      expected_route="agent", flow_outcome="not_resolved")
        report = bridge.report()
        assert report["denominator"] == 3
        assert report["wrong_routes"] == 1
        assert report["matrix"]["unknown"]["unknown"] == 1
        assert report["outcomes"] == {"match": 1, "mismatch": 1, "unknown": 1}
        assert sum(sum(row.values()) for row in report["matrix"].values()) == 3
        assert sum(report["outcomes"].values()) == 3
        assert report["real_shadow_runs"] == 0
        assert report["promotion_ready"] is False
    finally:
        svc.catalog.close()


def test_retained_tool_change_after_restart_is_unknown(tmp_path):
    path = tmp_path / "catalog.sqlite"
    svc, journal, bridge = _setup(path)
    bridge.observe(request_id="req-3", run_id="run-3")
    bridge.review(request_id="req-3", reviewer_id="reviewer-a",
                  expected_route="flow", flow_outcome="resolved")
    svc.catalog.close()
    svc.catalog = Catalog(str(path))
    journal = ShadowJournal(svc.catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
    bridge = CanonicalShadowEvidence(svc, journal, bridge.flow, bridge.registry, RULES)
    svc.ingestor.events["run-3"][1]["result"] = json.dumps({"ready": False})
    report = bridge.report()
    assert report["denominator"] == report["outcomes"]["unknown"] == 1
    assert report["unknown_routes"] == 1
    assert report["real_shadow_runs"] == 0
    svc.catalog.close()


def test_observation_reads_committed_parquet_after_service_restart(tmp_path):
    source_svc, _, source_bridge = _setup(tmp_path / "candidate" / "catalog.sqlite")
    flow, registry = source_bridge.flow, source_bridge.registry
    source_svc.catalog.close()

    def attr(key, value):
        return {"key": key, "value": {"stringValue": value}}

    trace_id = "3" * 32
    common = [attr("aelio.run_id", "shadow-3"),
              attr("aelio.task_id", "shadow-task-3")]
    root = {"traceId": trace_id, "spanId": "1" * 16,
            "name": "invoke_agent reader", "startTimeUnixNano": "1000000000",
            "endTimeUnixNano": "3000000000",
            "attributes": common + [
                attr("gen_ai.operation.name", "invoke_agent"),
                attr("aelio.objective", "Read item"),
                attr("aelio.run.status", "completed"),
                attr("aelio.facts", json.dumps({"item": "i-3"})),
                attr("aelio.result", json.dumps({"business_outcome": "resolved"})),
            ]}
    tool = {"traceId": trace_id, "spanId": "2" * 16,
            "parentSpanId": root["spanId"], "name": "execute_tool read_item",
            "startTimeUnixNano": "1500000000", "endTimeUnixNano": "2500000000",
            "attributes": common + [
                attr("gen_ai.operation.name", "execute_tool"),
                attr("gen_ai.tool.name", "read_item"),
                attr("gen_ai.tool.call.arguments", json.dumps({"item": "i-3"})),
                attr("aelio.result", json.dumps({"ready": True})),
            ]}
    body = json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [root, tool]}]}]}).encode()
    workspace = str(tmp_path / "real-workspace")
    svc = Services(workspace, job_workers=1)
    try:
        svc.ingestor.accept(body, profile="full")
        run_id = svc.catalog.q1("SELECT run_id FROM runs")["run_id"]
        rows = svc.ingestor.events_for_runs([run_id])[run_id]
        assert len(rows) == 2
    finally:
        svc.shutdown()

    svc = Services(workspace, job_workers=1)
    try:
        journal = ShadowJournal(svc.catalog, collector_key=COLLECTOR, reviewer_key=REVIEWER)
        bridge = CanonicalShadowEvidence(svc, journal, flow, registry, RULES)
        observed = bridge.observe(request_id="real-parquet-3", run_id=run_id)
        assert observed["source_trace_id"] == trace_id
        bridge.review(request_id="real-parquet-3", reviewer_id="reviewer-a",
                      expected_route="flow", flow_outcome="resolved")
        report = bridge.report()
        assert report["denominator"] == report["outcomes"]["match"] == 1
        assert report["real_shadow_runs"] == 0
        assert report["promotion_ready"] is False
    finally:
        svc.shutdown()
