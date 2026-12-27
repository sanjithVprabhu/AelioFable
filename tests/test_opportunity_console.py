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
