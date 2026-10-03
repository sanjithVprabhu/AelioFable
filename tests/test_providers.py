"""Contract tests for the optional live provider, against a local fake server.

No network and no key: a stdlib HTTP server plays the OpenAI-compatible
endpoint, so request shape, grounding, error handling, budget and the
"interactive playground only" scope are all exercised for real.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from aelio.app import create_app
from aelio.providers import (OpenAICompatibleProvider, ProviderBudgetExceeded, ProviderError,
                             from_env)

SECRET = "sk-test-not-a-real-key-123"
PRODUCTS = [{"id": "p1", "name": "Quiet One", "category": "headphones", "price": 99.0,
             "in_stock": True, "features": ["wireless"], "rating": 4.5},
            {"id": "p2", "name": "Loud Two", "category": "headphones", "price": 140.0,
             "in_stock": True, "features": ["wireless", "anc"], "rating": 4.1}]


class Fake:
    def __init__(self):
        self.requests: list[dict] = []
        self.reply = lambda body: {"product_ids": [c["id"] for c in body["candidates"]][:1],
                                   "answer_text": "Try the first one."}
        self.status = 200
        self.raw = None
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                      "body": body})
                if fake.status != 200:
                    self.send_response(fake.status)
                    self.end_headers()
                    return
                user = json.loads(body["messages"][1]["content"])
                content = fake.raw if fake.raw is not None else json.dumps(fake.reply(user))
                out = json.dumps({"choices": [{"message": {"content": content}}],
                                  "usage": {"prompt_tokens": 321, "completion_tokens": 45}})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(out.encode())

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.srv.shutdown()


def provider(fake, **kw):
    return OpenAICompatibleProvider(SECRET, "test-model", fake.url, **kw)


def test_request_shape_and_grounded_result(fake):
    p = provider(fake)
    out = p.compose("grounded_recommendation_v1",
                    {"request": {"category": "headphones", "budget": 150, "features": []},
                     "products": PRODUCTS})
    req = fake.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["auth"] == f"Bearer {SECRET}"
    assert req["body"]["model"] == "test-model" and req["body"]["temperature"] == 0
    assert req["body"]["response_format"] == {"type": "json_object"}
    sent = json.loads(req["body"]["messages"][1]["content"])
    assert [c["id"] for c in sent["candidates"]] == ["p1", "p2"]
    assert out["product_ids"] == ["p1"] and out["status"] == "recommendation"
    assert {c["product"] for c in out["claims"]} == {"p1"}
    assert {"field": "price", "value": 99.0, "product": "p1"}.items() <= next(
        c for c in out["claims"] if c["field"] == "price").items()
    assert "Try the first one." not in out["answer_text"]
    assert out["provider_text_discarded"] is True
    assert "Quiet One" in out["answer_text"] and "$99.00" in out["answer_text"]
    assert out["renderer_version"] == "recommendation_renderer_v2"
    assert p.usage({}) == (321, 45)


def test_invented_product_is_rejected(fake):
    fake.reply = lambda body: {"product_ids": ["p999"], "answer_text": "Buy p999"}
    with pytest.raises(ProviderError, match="not a candidate"):
        provider(fake).compose("v1", {"request": {}, "products": PRODUCTS})


def test_empty_choice_is_an_honest_no_match(fake):
    fake.reply = lambda body: {"product_ids": [], "answer_text": "Nothing fits."}
    out = provider(fake).compose("v1", {"request": {}, "products": PRODUCTS})
    assert out["status"] == "no_match" and out["claims"] == []


@pytest.mark.parametrize("status,raw,match", [(500, None, "HTTP 500"),
                                              (200, "not json", "unparseable")])
def test_provider_failures_raise_provider_error(fake, status, raw, match):
    fake.status, fake.raw = status, raw
    with pytest.raises(ProviderError, match=match):
        provider(fake).compose("v1", {"request": {}, "products": PRODUCTS})


def test_unreachable_provider_is_a_provider_error():
    p = OpenAICompatibleProvider(SECRET, "m", "http://127.0.0.1:9/v1", timeout_s=1)
    with pytest.raises(ProviderError, match="unreachable"):
        p.compose("v1", {"request": {}, "products": PRODUCTS})


def test_call_budget_is_enforced(fake):
    p = provider(fake, max_calls=2)
    for _ in range(2):
        p.compose("v1", {"request": {}, "products": PRODUCTS})
    with pytest.raises(ProviderBudgetExceeded):
        p.compose("v1", {"request": {}, "products": PRODUCTS})
    assert len(fake.requests) == 2


def test_configuration_is_explicit_and_key_is_never_shown(fake):
    with pytest.raises(ValueError, match="AELIO_PROVIDER_API_KEY"):
        from_env({"AELIO_PROVIDER_MODEL": "m"})
    p = from_env({"AELIO_PROVIDER_API_KEY": SECRET, "AELIO_PROVIDER_MODEL": "m",
                  "AELIO_PROVIDER_BASE_URL": fake.url, "AELIO_PROVIDER_MAX_CALLS": "3"})
    assert p.max_calls == 3 and p.base_url == fake.url
    assert SECRET not in repr(p) and SECRET not in json.dumps(p.describe())


def _activate_template(c):
    c.post("/api/v1/workflows", json={"template": True, "id": "rec_live"}).raise_for_status()
    c.post("/api/v1/workflows/rec_live/validate", json={}).raise_for_status()
    eid = c.post("/api/v1/experiments", json={"baseline": "agent:sequential",
                                              "candidate": "workflow:rec_live@1",
                                              "split": "holdout"}).json()["data"]["experiment"][
        "experiment_id"]
    t0 = time.time()
    while c.get(f"/api/v1/experiments/{eid}").json()["data"]["status"] not in (
            "completed", "failed", "cancelled"):
        assert time.time() - t0 < 120
        time.sleep(0.3)
    c.post("/api/v1/workflows/rec_live/activate", json={"version": 1}).raise_for_status()


def test_live_provider_is_used_only_by_playground_workflow_runs(tmp_path, fake):
    p = provider(fake)
    app = create_app(str(tmp_path / "ws"), demo=True, latency_scale=0.0, job_workers=1,
                     provider=p)
    with TestClient(app) as c:
        cfg = c.get("/api/v1/config").json()["data"]
        c.headers.update({"X-Aelio-CSRF": cfg["csrf_token"]})
        assert cfg["provider"]["mode"] == "openai-compatible" and cfg["provider"]["live_configured"]
        assert SECRET not in json.dumps(cfg)

        _activate_template(c)
        assert fake.requests == [], "sandbox experiment must not call the live provider"

        r = c.post("/api/v1/playground/messages",
                   json={"text": "Recommend wireless headphones under $150", "new_task": True})
        d = r.json()["data"]
        assert len(fake.requests) == 1
        run = c.get(f"/api/v1/runs/{d['run_id']}").json()["data"]
        assert run["workflow_id"] == "rec_live" and run["status"] == "completed"
        spans = c.get(f"/api/v1/runs/{d['run_id']}/spans").json()["data"]
        model = [s for s in spans if s["kind"] == "model"]
        assert [(s["usage_source"], s["input_tokens"], s["output_tokens"]) for s in model] == [
            ("provider", 321, 45)]
        assert SECRET not in json.dumps(spans)

        fake.reply = lambda body: {"product_ids": ["invented"], "answer_text": "x"}
        d2 = c.post("/api/v1/playground/messages",
                    json={"text": "Recommend wireless headphones under $150",
                          "new_task": True}).json()["data"]
        run2 = c.get(f"/api/v1/runs/{d2['run_id']}").json()["data"]
        assert run2["mode"] == "fallback", run2["mode"]
        assert "provider" in json.dumps(run2).lower()


def test_serve_refuses_live_provider_without_configuration(tmp_path, monkeypatch, capsys):
    from aelio import cli
    for k in ("AELIO_PROVIDER_API_KEY", "AELIO_PROVIDER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["serve", "--workspace", str(tmp_path / "ws"),
                     "--provider", "openai-compatible"]) == 2
    assert "AELIO_PROVIDER_API_KEY" in capsys.readouterr().err
    assert not (tmp_path / "ws").exists()
