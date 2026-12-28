"""The local console presents offline Flow IR reviews without promotion claims."""
import hashlib
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("pyarrow")

from fastapi.testclient import TestClient  # noqa: E402

from aelio.app import create_app  # noqa: E402


def _artifact():
    report = {
        "scope": "offline_committed_readonly_review", "promotion_ready": False,
        "review_passed": True, "training_run_count": 2,
        "training_run_ids": ["train-1", "train-2"], "held_out_run_ids": ["hold-1"],
        "blockers": [], "remaining_gates": ["200 real shadow runs"],
        "candidate": {"promotion_ready": False, "proof": {
            "promotion_ready": False, "verified": True, "paths_checked": 2,
            "violations": [], "unproven": []}, "flow": {
                "flow_id": "fixture_flow", "version": 1, "ask": "Read item",
                "owner": "test", "lifecycle": "candidate", "start": "read",
                "source_trace_ids": ["trace-1", "trace-2"],
                "nodes": {"read": {"type": "tool", "tool": "read_item",
                                    "arguments": {"secret": {"value": "DO-NOT-EXPORT"}}},
                          "success": {"type": "exit", "route": "success"}}}},
        "replay": {"promotion_ready": False, "passed": True, "held_out": 1,
                   "executed": 1, "outcome_agreement": 1.0,
                   "result_agreement": 1.0, "blockers": [],
                   "flow_digest": "a" * 64, "rule_digest": "b" * 64,
                   "registry_digest": "c" * 64,
                   "outcome_version": "fixture-evaluator@1",
                   "cases": [{"result": "DO-NOT-EXPORT"}]},
    }
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest(), encoded


def test_flow_review_api_is_historical_bounded_and_redacted(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    review_id, encoded = _artifact()
    with TestClient(app) as client:
        with app.state.svc.catalog.tx() as db:
            db.execute("INSERT INTO flow_review_artifacts VALUES (?,?,?)",
                       (review_id, encoded, 123))
        revision = app.state.svc.catalog.revision()
        listed = client.get("/api/v1/flow-reviews")
        detail = client.get(f"/api/v1/flow-reviews/{review_id}")
        assert listed.status_code == detail.status_code == 200
        assert listed.json()["data"]["total"] == 1
        data = detail.json()["data"]
        assert data["artifact_integrity"] is True
        assert data["review_passed_at_recording"] is True
        assert data["evidence_current"] is None
        assert data["promotion_ready"] is False
        assert data["real_shadow_runs"] == 0
        assert data["replay"]["held_out"] == 1
        assert "DO-NOT-EXPORT" not in listed.text + detail.text
        assert app.state.svc.catalog.revision() == revision
        assert client.get("/api/v1/flow-reviews/invalid").status_code == 422
        assert client.get("/api/v1/flow-reviews/" + "0" * 64).status_code == 404


def test_damaged_or_unsupported_artifact_stays_unknown(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    review_id, encoded = _artifact()
    with TestClient(app) as client:
        with app.state.svc.catalog.tx() as db:
            db.execute("INSERT INTO flow_review_artifacts VALUES (?,?,?)",
                       (review_id, encoded + " ", 123))
        data = client.get(f"/api/v1/flow-reviews/{review_id}").json()["data"]
        assert data["artifact_integrity"] is False
        assert data["evidence_current"] is None
        assert data["promotion_ready"] is False
        assert "DO-NOT-EXPORT" not in json.dumps(data)
