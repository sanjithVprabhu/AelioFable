"""Durable operations over HTTP: replay, conflict, 202 + polling."""
import time

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from aelio.app import create_app  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "ws"), demo=True, latency_scale=0.0, job_workers=1)
    with TestClient(app) as c:
        cfg = c.get("/api/v1/config").json()["data"]
        c.headers.update({"X-Aelio-CSRF": cfg["csrf_token"]})
        c.svc = app.state.svc
        yield c


FAM = {"family_id": "ops_cancel", "name": "Order cancellation",
       "objective": "Cancel an order on request", "rules": {"keywords": ["cancel"]}}


def test_mutation_replays_and_conflicts(client):
    h = {"Idempotency-Key": "fam-1"}
    a = client.post("/api/v1/families", json=FAM, headers=h)
    assert a.status_code == 201, a.text
    b = client.post("/api/v1/families", json=FAM, headers=h)
    assert b.status_code == 201 and b.json()["meta"]["idempotent_replay"] is True
    assert b.json()["data"] == a.json()["data"]
    n = client.svc.catalog.q1("SELECT COUNT(*) n FROM families WHERE family_id='ops_cancel'")
    assert n["n"] == 1
    c = client.post("/api/v1/families", json={**FAM, "name": "Different"}, headers=h)
    assert c.status_code == 409 and c.json()["error"]["code"] == "idempotency_conflict"
    oid = a.json()["meta"]["operation_id"]
    op = client.get(f"/api/v1/operations/{oid}").json()["data"]
    assert op["state"] == "succeeded" and op["http_status"] == 201


def test_rejected_request_replays_its_error(client):
    h = {"Idempotency-Key": "pol-bad"}
    body = {"policy_id": "x y", "rule": {"type": "deny_tool", "tool": "issue_refund"}}
    a = client.post("/api/v1/policies", json=body, headers=h)
    b = client.post("/api/v1/policies", json=body, headers=h)
    assert a.status_code == b.status_code == 422


def test_slow_message_returns_202_and_polls_to_completion(client):
    h = {"Idempotency-Key": "msg-slow"}
    body = {"text": "Recommend headphones under $150", "latency_scale": 3}
    r = client.post("/api/v1/playground/messages?wait=0", json=body, headers=h)
    assert r.status_code == 202, r.text
    d = r.json()["data"]
    assert d["status"] == "running" and d["operation_id"] and d["poll"]
    again = client.post("/api/v1/playground/messages?wait=0", json=body, headers=h)
    assert again.json()["data"]["operation_id"] == d["operation_id"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        op = client.get(d["poll"]).json()["data"]
        if op["state"] not in ("pending", "running"):
            break
        time.sleep(0.1)
    assert op["state"] == "succeeded", op
    done = client.post("/api/v1/playground/messages", json=body, headers=h).json()["data"]
    assert done["run_id"] == d["run_id"] and done["status"] != "running"
    assert client.svc.catalog.q1("SELECT COUNT(*) n FROM live_runs WHERE run_id=?",
                                 (d["run_id"],))["n"] == 1


def test_message_key_with_different_text_is_409(client):
    h = {"Idempotency-Key": "msg-x"}
    assert client.post("/api/v1/playground/messages", json={"text": "Recommend a mouse"},
                       headers=h).status_code == 200
    r = client.post("/api/v1/playground/messages", json={"text": "Recommend a desk"}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_conflict"


def test_bad_wait_is_rejected(client):
    r = client.post("/api/v1/playground/messages?wait=soon", json={"text": "hi"})
    assert r.status_code == 422
