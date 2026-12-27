"""The console opportunity snapshot stays bounded and never exports prompts."""
import json
from types import SimpleNamespace

from aelio.opportunity_console import MAX_EVENTS, snapshot


def _records(case_id, prompt):
    return [
        {"case_id": case_id, "kind": "prompt", "activity": "prompt:user",
         "ts": 1, "message": prompt},
        {"case_id": case_id, "kind": "execute_tool", "activity": "lookup_order",
         "ts": 2},
        {"case_id": case_id, "kind": "agent_finish", "activity": "agent_finish",
         "ts": 3, "outcome": "resolved"},
    ]


class Catalog:
    def __init__(self, ids, event_count=None):
        self.ids = ids
        self.event_count = event_count if event_count is not None else len(ids) * 3
        self.seen = []

    def q1(self, sql, params=()):
        self.seen.append((sql, list(params)))
        return {"n": self.event_count if "event_index" in sql else len(self.ids)}

    def q(self, sql, params=()):
        self.seen.append((sql, list(params)))
        return [{"run_id": rid} for rid in self.ids]


class Ingestor:
    def __init__(self, records):
        self.records = records
        self.calls = 0

    def events_for_runs(self, run_ids):
        self.calls += 1
        return {rid: self.records[rid] for rid in run_ids}


def test_snapshot_groups_recent_asks_without_leaking_prompt_or_hash():
    secret = "Refund alice@example.com for order 1234"
    ids = ["run-1", "run-2"]
    cat = Catalog(ids)
    ingest = Ingestor({rid: _records(rid, secret) for rid in ids})
    result = snapshot(SimpleNamespace(catalog=cat, ingestor=ingest), agent="support",
                      since_ns=123)
    text = json.dumps(result)
    assert result["available"]
    assert result["report"]["asks"][0]["observed_runs"] == 2
    assert result["report"]["asks"][0]["basis"] == "exact_prompt"
    assert result["report"]["asks"][0]["paths"][0]["status"] == "needs_evidence"
    assert secret not in text and "alice@example.com" not in text
    assert any(params == ["support", 123, 500] for _, params in cat.seen)


def test_large_window_is_rejected_before_loading_event_bodies():
    cat = Catalog(["run-1"], event_count=MAX_EVENTS + 1)
    ingest = Ingestor({"run-1": _records("run-1", "secret")})
    result = snapshot(SimpleNamespace(catalog=cat, ingestor=ingest))
    assert not result["available"]
    assert "exceeds" in result["reason"]
    assert ingest.calls == 0


def test_empty_workspace_has_explicit_empty_evidence():
    result = snapshot(SimpleNamespace(catalog=Catalog([]), ingestor=Ingestor({})))
    assert result["available"] and result["report"]["asks"] == []
    assert result["selection"]["selected_recent_runs"] == 0


def test_platform_canonical_rows_project_to_paths_without_claiming_success():
    secret = "Find item 42"
    rows = [
        {"schema_version": 9, "run_id": "r1", "kind": "run", "name": "agent",
         "content_availability": "retained", "content": json.dumps({"prompt": secret})},
        {"schema_version": 9, "run_id": "r1", "kind": "model", "name": "model",
         "ts_start_ns": 2, "input_tokens": 10, "output_tokens": 5,
         "provider": "unknown", "model": "unknown"},
        {"schema_version": 9, "run_id": "r1", "kind": "tool", "name": "lookup_item",
         "ts_start_ns": 3, "status": "ok"},
    ]
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    assert result["available"]
    assert result["report"]["asks"][0]["basis"] == "exact_prompt"
    path = result["report"]["asks"][0]["paths"][0]
    assert path["path"] == ["lookup_item"]
    assert path["resolved_runs"] == 0
    assert "missing explicit outcomes" in path["blockers"]
    assert secret not in json.dumps(result)


def test_ambiguous_or_redacted_canonical_prompt_remains_unknown():
    rows = [
        {"schema_version": 9, "run_id": "r1", "kind": "run", "name": "agent",
         "content_availability": "retained", "content": json.dumps({"prompt": "Email [redacted]"})},
        {"schema_version": 9, "run_id": "r1", "kind": "message", "name": "user",
         "content_availability": "retained", "content": json.dumps({"prompt": "Other"})},
        {"schema_version": 9, "run_id": "r1", "kind": "tool", "name": "lookup_item",
         "ts_start_ns": 3, "status": "ok"},
    ]
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    assert result["report"]["asks"][0]["ask_id"] == "A0"
    rows[0]["content"] = json.dumps({"prompt": "Different"})
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    assert result["report"]["asks"][0]["ask_id"] == "A0"


def test_canonical_failed_run_is_a_blocker_and_empty_path_is_counted():
    rows = [{"schema_version": 9, "run_id": "r1", "kind": "run",
             "run_status": "failed", "ts_end_ns": 10}]
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    assert result["available"]
    assert result["selection"]["analyzed_request_runs"] == 1
    path = result["report"]["asks"][0]["paths"][0]
    assert "failed spans observed" in path["blockers"]
    assert path["path"] == []


def test_canonical_schema_or_identity_mismatch_is_explicitly_unavailable():
    rows = [{"schema_version": 9, "run_id": "wrong", "kind": "run"}]
    svc = SimpleNamespace(catalog=Catalog(["r1"]), ingestor=Ingestor({"r1": rows}))
    result = snapshot(svc)
    assert result["available"] is False
    assert "identity mismatch" in result["reason"]
    rows[0]["run_id"] = "r1"
    rows[0]["schema_version"] = 10
    result = snapshot(svc)
    assert result["available"] is False
    assert "schema" in result["reason"]


def test_canonical_exception_and_missing_rows_do_not_disappear():
    rows = [{"schema_version": 9, "run_id": "r1", "kind": "run"},
            {"schema_version": 9, "run_id": "r1", "kind": "exception",
             "ts_start_ns": 5, "error_category": "TimeoutError"}]
    svc = SimpleNamespace(catalog=Catalog(["r1"]), ingestor=Ingestor({"r1": rows}))
    result = snapshot(svc)
    assert result["available"]
    assert result["report"]["asks"][0]["paths"][0]["resolved_runs"] == 0
    assert "failed spans observed" in result["report"]["asks"][0]["paths"][0]["blockers"]
    svc.ingestor.records["r1"] = []
    result = snapshot(svc)
    assert result["available"] is False
    assert "no committed event rows" in result["reason"]


def test_non_tool_error_row_blocks_candidate_evidence():
    rows = [{"schema_version": 9, "run_id": "r1", "kind": "run",
             "ts_start_ns": 10, "run_status": "completed"},
            {"schema_version": 9, "run_id": "r1", "kind": "routing",
             "ts_start_ns": 11, "status": "error", "error_category": "route_error"}]
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    assert result["available"]
    assert "failed spans observed" in result["report"]["asks"][0]["paths"][0]["blockers"]


def test_missing_model_usage_does_not_publish_zero_spend():
    rows = [{"schema_version": 9, "run_id": "r1", "kind": "run"},
            {"schema_version": 9, "run_id": "r1", "kind": "model",
             "ts_start_ns": 1, "provider": "anthropic", "model": "claude-opus-4-6",
             "input_tokens": None, "output_tokens": 50},
            {"schema_version": 9, "run_id": "r1", "kind": "tool",
             "ts_start_ns": 2, "name": "lookup_item"}]
    result = snapshot(SimpleNamespace(catalog=Catalog(["r1"]),
                                      ingestor=Ingestor({"r1": rows})))
    path = result["report"]["asks"][0]["paths"][0]
    assert path["gross_model_spend_upper_bound_usd"] is None
    assert "model pricing incomplete" in path["blockers"]
    assert "observed runs only" in result["report"]["basis"]
