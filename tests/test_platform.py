"""The application platform: workspace, intake, API, runtime and console shell.

Driven through the real HTTP app (FastAPI TestClient) against a real
workspace, because that boundary is what the console and external agents use.
"""
import json
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("pyarrow")

from fastapi.testclient import TestClient  # noqa: E402

from aelio.app import create_app  # noqa: E402
from aelio.catalog import CatalogError, Workspace  # noqa: E402
from aelio.demo import agent as demo_agent  # noqa: E402
from aelio.workflows import evaluate_condition  # noqa: E402


# -- pure units -----------------------------------------------------------------

@pytest.mark.parametrize("cond,facts,want", [
    ({"fact": "budget_known", "op": "eq", "value": True}, {"budget_known": True}, True),
    ({"fact": "budget_known", "op": "eq", "value": True}, {"budget_known": False}, False),
    ({"fact": "budget_known", "op": "eq", "value": True}, {}, None),
    ({"fact": "locale", "op": "in", "value": ["en-US"]}, {"locale": "en-US"}, True),
    ({"fact": "locale", "op": "gt", "value": 3}, {"locale": "en-US"}, None),
    ({"fact": "category_known", "op": "known"}, {"category_known": False}, True),
    ({"all": [{"fact": "budget_known", "op": "eq", "value": True},
              {"fact": "category_known", "op": "eq", "value": True}]},
     {"budget_known": True, "category_known": None}, None),
    ({"all": [{"fact": "budget_known", "op": "eq", "value": True},
              {"fact": "category_known", "op": "eq", "value": True}]},
     {"budget_known": False}, False),
    ({"any": [{"fact": "budget_known", "op": "eq", "value": True}]}, {"budget_known": True},
     True),
    ({"not": {"fact": "budget_known", "op": "eq", "value": True}}, {"budget_known": False},
     True),
    ({"fact": "undeclared", "op": "known"}, {"undeclared": True}, False),
])
def test_condition_is_three_valued(cond, facts, want):
    assert evaluate_condition(cond, facts) is want


@pytest.mark.parametrize("text,order", [
    ("where is order ORD-1001?", "ord_1001"),
    ("where is my order ord_1004", "ord_1004"),
    ("status of order number 1003 please", "ord_1003"),
    ("I want a refund for ord_1002", "ord_1002"),
])
def test_parser_recognises_order_ids(text, order):
    p = demo_agent.parse(text)
    assert p["order_id"] == order
    assert p["intent"] in ("order_status", "refund")


def test_parser_recommendation_has_no_order():
    p = demo_agent.parse("Recommend wireless headphones under $150")
    assert p["intent"] == "recommend" and p["order_id"] is None
    assert p["category"] == "headphones" and p["budget"] == 150


def test_workspace_refuses_to_adopt_a_non_empty_directory(tmp_path):
    (tmp_path / "notes.txt").write_text("user data")
    with pytest.raises(CatalogError):
        Workspace.open(str(tmp_path))
    assert (tmp_path / "notes.txt").read_text() == "user data"


# -- the HTTP app -----------------------------------------------------------------

@pytest.fixture(scope="module")
def client(tmp_path_factory):
    ws = tmp_path_factory.mktemp("platform") / "ws"
    app = create_app(str(ws), demo=True, latency_scale=0.0, job_workers=1)
    with TestClient(app) as c:
        cfg = c.get("/api/v1/config").json()["data"]
        c.headers.update({"X-Aelio-CSRF": cfg["csrf_token"]})
        c.svc = app.state.svc
        yield c


def _msg(c, text, **kw):
    r = c.post("/api/v1/playground/messages", json={"text": text, **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_health_config_and_security_headers(client):
    assert client.get("/healthz").json()["status"] == "ok"
    cfg = client.get("/api/v1/config").json()["data"]
    assert cfg["provider"]["mode"] == "fixture"
    page = client.get("/app/runs/anything")
    assert page.status_code == 200 and 'id="main"' in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert client.get("/", follow_redirects=False).headers["location"] == "/app/overview"


def test_mutations_need_csrf_and_same_origin(client):
    token = client.headers.pop("X-Aelio-CSRF")
    try:
        r = client.post("/api/v1/playground/sessions")
        assert r.status_code == 403 and r.json()["error"]["code"] == "csrf"
    finally:
        client.headers["X-Aelio-CSRF"] = token
    r = client.post("/api/v1/playground/sessions", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "cross_origin"


def test_unsafe_workflow_and_policy_ids_are_rejected(client):
    for body in ({"template": True, "id": "bad id!!"}, {"template": True, "id": "a/b"}):
        r = client.post("/api/v1/workflows", json=body, headers={"Idempotency-Key": body["id"]})
        assert r.status_code == 422, r.text
    r = client.post("/api/v1/policies", headers={"Idempotency-Key": "p-bad"},
                    json={"policy_id": "x y", "rule": {"type": "deny_tool", "tool": "issue_refund"}})
    assert r.status_code == 422, r.text
    ids = {w["workflow_id"] for w in client.get("/api/v1/workflows").json()["data"]}
    assert not {"bad id!!", "a/b"} & ids


def test_error_envelope(client):
    r = client.get("/api/v1/runs/demo:missing")
    e = r.json()["error"]
    assert r.status_code == 404 and e["code"] and e["request_id"] == r.headers["x-request-id"]
    r = client.get("/api/v1/runs?nonsense=1")
    assert r.status_code == 422 and "nonsense" in r.json()["error"]["fields"]
    r = client.post("/api/v1/playground/messages", json={"text": ""})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_input"


def test_recommendation_run_is_complete_and_evaluated(client):
    d = _msg(client, "Recommend wireless headphones under $150", new_task=True)
    assert d["status"] == "completed" and d["result"]["product_ids"]
    run = client.get(f"/api/v1/runs/{d['run_id']}").json()["data"]
    assert run["completeness"] == "complete" and run["evaluation"] == "pass"
    g = client.get(f"/api/v1/runs/{d['run_id']}/graph").json()["data"]["graph"]
    kinds = {n["kind"] for n in g["nodes"]}
    assert {"model", "tool"} <= kinds and g["edges"]
    assert all(e["provenance"] in ("declared", "observed", "inferred") for e in g["edges"])


def test_human_review_needs_criterion_reasons_and_supersedes_without_erasing(client):
    d = _msg(client, "Recommend wireless headphones under $150", new_task=True)
    url = f"/api/v1/tasks/{d['task_id']}/evaluations"
    before = client.get(f"/api/v1/tasks/{d['task_id']}").json()["data"]["evaluations"]
    for i, bad in enumerate(({"result": "fail", "criteria": []},
                             {"result": "fail", "criteria": [{"id": "objective_met"}]},
                             {"result": "fail", "criteria": [{"id": "objective_met",
                                                              "reason": ""}]})):
        r = client.post(url, json=bad, headers={"Idempotency-Key": f"review-bad-{i}"})
        assert r.status_code == 422, (bad, r.text)
    t = client.get(f"/api/v1/tasks/{d['task_id']}").json()["data"]
    assert t["evaluations"] == before and t["outcome"]["source_type"] != "human"

    r = client.post(url, headers={"Idempotency-Key": "review-ok"}, json={
        "result": "fail", "criteria": [{"id": "objective_met", "passed": False,
                                        "reason": "wrong product line"}]})
    assert r.status_code == 201, r.text
    t = client.get(f"/api/v1/tasks/{d['task_id']}").json()["data"]
    assert t["outcome"]["result"] == "fail" and t["outcome"]["source_type"] == "human"
    old = [e for e in t["evaluations"] if e["evaluation_id"] in
           {b["evaluation_id"] for b in before}]
    assert len(old) == len(before) and all(e["superseded_by"] for e in old)
    assert len(t["evaluations"]) == len(before) + 1


def test_clarification_continues_the_same_task(client):
    a = _msg(client, "I need a laptop", new_task=True)
    assert a["status"] == "waiting_input"
    b = _msg(client, "under $900, lightweight please", session_id=a["session_id"])
    assert b["task_id"] == a["task_id"] and b["status"] == "completed"
    c = _msg(client, "where is order ORD-1001?", session_id=a["session_id"])
    assert c["task_id"] != a["task_id"] and c["family"] == "order_status"
    assert "shipped" in c["answer_text"]


def test_refund_is_never_issued_twice_for_an_order(client):
    a = _msg(client, "I want a refund for ord_1002", new_task=True)
    assert a["result"]["status"] == "refunded"
    b = _msg(client, "I want a refund for ord_1002", new_task=True)
    assert b["result"]["status"] != "refunded"
    assert len([x for x in client.svc.world.refunds() if x["order_id"] == "ord_1002"]) == 1


def test_otlp_intake_split_duplicate_and_limits(client):
    tr, now = "9a" * 16, time.time_ns()

    def span(sid, name, attrs, parent=None, dur=1_000_000):
        s = {"traceId": tr, "spanId": sid, "name": name, "startTimeUnixNano": str(now),
             "endTimeUnixNano": str(now + dur),
             "attributes": [{"key": k, "value": {"intValue": str(v)} if isinstance(v, int)
                             else {"stringValue": v}} for k, v in attrs.items()]}
        if parent:
            s["parentSpanId"] = parent
        return s

    def doc(*spans):
        return json.dumps({"resourceSpans": [{"resource": {"attributes": []},
                                              "scopeSpans": [{"spans": list(spans)}]}]})
    rid = {"aelio.run_id": "t-run"}
    root = span("a" * 16, "invoke_agent", {"gen_ai.operation.name": "invoke_agent",
                                           "aelio.run.status": "completed", **rid}, dur=5_000_000)
    tool = span("b" * 16, "execute_tool s", {"gen_ai.operation.name": "execute_tool",
                                             "gen_ai.tool.name": "s", **rid}, parent="a" * 16)
    h = {"Content-Type": "application/json"}
    assert client.post("/v1/traces", content=doc(tool), headers=h).status_code == 200
    r = client.post("/v1/traces", content=doc(root), headers=h)
    assert r.status_code == 200 and not r.json()["aelio"]["duplicate"]
    assert client.post("/v1/traces", content=doc(root), headers=h).json()["aelio"]["duplicate"]
    run = client.get("/api/v1/runs/otlp:t-run").json()["data"]
    assert run["tool_attempts"] == 1
    assert client.post("/v1/traces", content=b"{", headers=h).status_code == 400
    big = b"x" * (client.svc.ingestor.max_body + 1)
    assert client.post("/v1/traces", content=big, headers=h).status_code == 413


def test_operator_cannot_override_an_application_label(client):
    d = _msg(client, "where is my order ord_1004", new_task=True)
    r = client.post("/api/v1/families/unclassified/assignments",
                    json={"task_ids": [d["task_id"]], "reason": "test"})
    body = r.json()["data"]
    assert body["assigned"] == [] and body["skipped"] == [d["task_id"]]
    assert "outranks" in body["changes"][0]["skipped"]


def test_runs_pagination_is_stable(client):
    seen, cursor = [], None
    for _ in range(20):
        q = "/api/v1/runs?limit=2" + (f"&cursor={cursor}" if cursor else "")
        r = client.get(q).json()
        seen += [x["run_id"] for x in r["data"]]
        cursor = r["meta"]["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) >= 4


def test_tools_registry_is_public_and_versioned(client):
    r = client.get("/api/v1/tools").json()
    assert r["meta"]["registry_version"]
    names = {t["name"] for t in r["data"]}
    assert {"search_catalog", "issue_refund"} <= names


def test_doctor_never_prints_secrets(tmp_path, monkeypatch):
    from aelio.cli_app import doctor
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-appear")
    rep = doctor(str(tmp_path / "new"), 0)
    assert "sk-should-not-appear" not in json.dumps(rep)
    assert any(c["check"] == "provider" for c in rep["checks"])


def test_intake_token_requirement_is_a_real_setting(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        c.headers.update({"X-Aelio-CSRF": c.get("/api/v1/config").json()["data"]["csrf_token"]})
        s = c.get("/api/v1/settings").json()["data"]["intake.require_token"]
        assert s["value"] is False and s["editable"]
        body = {"resourceSpans": []}
        assert c.post("/v1/traces", json=body).status_code == 200
        bad = c.patch("/api/v1/settings", json={"changes": {"intake.require_token": "yes"}})
        assert bad.status_code in (400, 422)
        c.patch("/api/v1/settings", json={"changes": {"intake.require_token": True},
                                          "expected_revisions": {"intake.require_token":
                                                                 s["revision"]}}
                ).raise_for_status()
        assert c.post("/v1/traces", json=body).status_code == 401
        tok = c.post("/api/v1/connections/token", json={}).json()["data"]["token"]
        assert c.post("/v1/traces", json=body,
                      headers={"Authorization": f"Bearer {tok}"}).status_code == 200
        assert any(a["action"] == "settings.update" and a["entity_id"] == "intake.require_token"
                   for a in c.get("/api/v1/audit").json()["data"])


def test_full_retention_still_scrubs_secrets_in_logs_and_events():
    from aelio.canonical import redact_doc
    key = "sk-" + "a" * 24
    doc = {"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": [], "events": [
        {"name": "e", "attributes": [{"key": "note", "value": {"stringValue": f"k={key}"}}]}]}]}]}],
        "resourceLogs": [{"scopeLogs": [{"logRecords": [
            {"body": {"stringValue": f"auth Bearer {key}"},
             "attributes": [{"key": "x", "value": {"stringValue": key}}]}]}]}]}
    redact_doc(doc, "full")
    assert key not in json.dumps(doc)
