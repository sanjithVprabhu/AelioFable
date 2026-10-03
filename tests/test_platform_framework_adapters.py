"""Framework traces through the unified platform intake.

All three recorded framework fixtures go through `POST /v1/traces` -> spool ->
Parquet parts -> catalog assembly -> run/graph API, the path the console uses.
Sensitive markers planted in vendor fields must not reach any durable store,
API response or log line.
"""
import copy
import glob
import json
import logging
import os

import pytest
from fastapi.testclient import TestClient

from aelio.app import create_app

FIX = "testdata/frameworks"
H = {"Content-Type": "application/json"}
EXPECTED = {
    # fixture: (runs, model calls, tool labels in order, tokens, dialect, agent)
    "openinference_langchain": (1, 3, ["issue_refund", "close_ticket"], None,
                                "openinference", "support-agent"),
    "openllmetry_langchain": (1, 3, ["issue_refund", "close_ticket"], None,
                              "openllmetry", "support-agent"),
    "pydantic_ai_testmodel": (2, 2, ["lookup_order", "issue_refund"], 150,
                              "pydantic_ai", "agent"),
}


def load(name):
    with open(f"{FIX}/{name}.json") as f:
        return json.load(f)


def spans(doc):
    return [s for rs in doc["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        c.root = str(tmp_path / "ws")
        c.headers.update({"X-Aelio-CSRF": c.get("/api/v1/config").json()["data"]["csrf_token"]})
        yield c


def post(c, doc, ctype="application/json"):
    body = json.dumps(doc).encode() if ctype == "application/json" else doc
    r = c.post("/v1/traces", content=body, headers={"Content-Type": ctype})
    assert r.status_code == 200, r.text
    return r.json()["aelio"]


def runs(c):
    return sorted(c.get("/api/v1/runs").json()["data"], key=lambda r: r["run_id"])


def graph(c, rid):
    g = c.get(f"/api/v1/runs/{rid}/graph").json()["data"]["graph"]
    return [(n["kind"], n["label"]) for n in g["nodes"]]


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_golden_rows_through_the_real_intake(client, name):
    n_runs, n_model, tools, tokens, dialect, agent = EXPECTED[name]
    post(client, load(name))
    rs = runs(client)
    assert len(rs) == n_runs
    for r in rs:
        assert r["model_calls"] == n_model
        assert r["tool_attempts"] == len(tools)
        assert r["agent_id"] == agent
        assert r["tokens"]["value"] == tokens
        if tokens is None:
            assert r["tokens"]["status"] == "unknown", "missing usage stays unknown, not zero"
        assert any(a.endswith("+" + dialect) for a in r["adapters"]), r["adapters"]
        assert r["identity_source"] in ("legacy_trace",), "no explicit ids: trace is the run"
        labels = [lab for kind, lab in graph(client, r["run_id"]) if kind == "tool"]
        assert labels == [f"tool:{t}" for t in tools]
        assert r["session_id"], "session.id / gen_ai.conversation.id is kept"


def test_two_langchain_dialects_agree(client):
    post(client, load("openinference_langchain"))
    post(client, load("openllmetry_langchain"))
    a, b = runs(client)
    assert graph(client, a["run_id"]) == graph(client, b["run_id"])
    assert (a["model_calls"], a["tool_attempts"]) == (b["model_calls"], b["tool_attempts"])


def test_split_reordered_and_duplicate_batches(client, tmp_path):
    doc = load("pydantic_ai_testmodel")
    post(client, doc)
    whole = {r["run_id"]: (graph(client, r["run_id"]), r["exec_variant"], r["tokens"]["value"])
             for r in runs(client)}

    app = create_app(str(tmp_path / "ws2"), job_workers=1)
    with TestClient(app) as c2:
        rss = doc["resourceSpans"]
        for part in (rss[len(rss) // 2:], rss[:len(rss) // 2]):     # second half first
            post(c2, {"resourceSpans": part})
        again = post(c2, {"resourceSpans": rss[:len(rss) // 2]})
        assert again["duplicate"] is True
        split = {r["run_id"]: (graph(c2, r["run_id"]), r["exec_variant"], r["tokens"]["value"])
                 for r in runs(c2)}
    assert split == whole


def test_protobuf_matches_json(client, tmp_path):
    pytest.importorskip("opentelemetry.proto")
    from google.protobuf.json_format import ParseDict
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest)
    doc = load("openllmetry_langchain")
    post(client, doc)
    want = [(graph(client, r["run_id"]), r["model_calls"]) for r in runs(client)]
    pb_doc = copy.deepcopy(doc)
    import base64
    for s in spans(pb_doc):
        for k in ("traceId", "spanId", "parentSpanId"):
            if s.get(k):
                s[k] = base64.b64encode(bytes.fromhex(s[k])).decode()
    msg = ParseDict(pb_doc, ExportTraceServiceRequest(), ignore_unknown_fields=True)
    app = create_app(str(tmp_path / "pb"), job_workers=1)
    with TestClient(app) as c2:
        post(c2, msg.SerializeToString(), "application/x-protobuf")
        got = [(graph(c2, r["run_id"]), r["model_calls"]) for r in runs(c2)]
    assert got == want


def test_hierarchy_links_and_errors_survive(client):
    doc = load("pydantic_ai_testmodel")
    tool = next(s for s in spans(doc) if s["name"] == "execute_tool issue_refund")
    first = [s for s in spans(doc) if s["traceId"] == tool["traceId"]]
    agent = next(s for s in first if s["name"].startswith("invoke_agent"))
    last_chat = [s for s in first if s["name"].startswith("chat")][-1]
    tool["status"] = {"code": 2, "message": "refund service unavailable"}
    tool["attributes"].append({"key": "error.type", "value": {"stringValue": "Unavailable"}})
    last_chat["links"] = [{"traceId": tool["traceId"], "spanId": tool["spanId"]}]
    post(client, doc)
    from aelio.canonical import _hex as hexid
    tid, tsid, asid = hexid(tool["traceId"]), hexid(tool["spanId"]), hexid(agent["spanId"])
    run = next(r for r in runs(client)
               if client.svc.ingestor.events_for_runs([r["run_id"]])[r["run_id"]][0]["trace_id"]
               == tid)
    rows = client.svc.ingestor.events_for_runs([run["run_id"]])[run["run_id"]]
    t = next(r for r in rows if r["span_id"] == tsid)
    assert t["status"] == "error" and t["error_category"] == "Unavailable"
    assert t["parent_span_id"] == asid, "framework parent hierarchy is kept"
    c = next(r for r in rows if r["span_id"] == hexid(last_chat["spanId"]))
    assert json.loads(c["links"]) == [{"trace_id": tid, "span_id": tsid}]
    g = client.get(f"/api/v1/runs/{run['run_id']}/graph").json()["data"]["graph"]
    node = next(n for n in g["nodes"] if n["label"] == "tool:issue_refund")
    assert node["status"] == "error" and node["error"] == "Unavailable"
    assert run["tokens"]["value"] == 150, "usage on other spans is unaffected"


def test_explicit_identity_wins(client):
    doc = load("openllmetry_langchain")
    for s in spans(doc):
        s["attributes"] += [{"key": "aelio.run_id", "value": {"stringValue": "run-42"}},
                            {"key": "aelio.task_id", "value": {"stringValue": "ticket-7"}}]
    post(client, doc)
    (r,) = runs(client)
    assert r["run_id"] == "otlp:run-42" and r["task_id"] == "otlp:ticket-7"
    assert r["identity_source"] == "explicit"


# ----------------------------------------------------------------- privacy

MARK = "ZQXMARKER"


def _plant(doc):
    """Put a unique marker in every vendor content field, nested tool arguments,
    exception events and a credential/email in a structural field."""
    n = 0
    for s in spans(doc):
        for a in s["attributes"]:
            k, v = a["key"], a.get("value", {})
            if not isinstance(v, dict) or "stringValue" not in v:
                continue
            if k in ("input.value", "output.value", "metadata", "final_result", "logfire.msg",
                     "traceloop.entity.input", "traceloop.entity.output",
                     "gen_ai.input.messages", "gen_ai.output.messages",
                     "gen_ai.tool.call.result", "pydantic_ai.all_messages",
                     "llm.invocation_parameters") or k.startswith(("llm.input_messages.",
                                                                   "llm.output_messages.")):
                n += 1
                v["stringValue"] = f"{v['stringValue']} {MARK}-{k}"
        s["attributes"] += [
            {"key": "tool.parameters", "value": {"stringValue": json.dumps(
                {"order_id": "o1", "note": {"deep": f"{MARK}-args"}})}},
            {"key": "gen_ai.tool.call.arguments", "value": {"stringValue": json.dumps(
                {"category": "x", "customer": f"{MARK}-gen-args"})}},
            {"key": "vendor.debug", "value": {"stringValue":
                                              "token sk-abcdefghijklmnopqrstu mail a@b.example"}}]
        s.setdefault("events", []).append({"name": "exception", "attributes": [
            {"key": "exception.type", "value": {"stringValue": "ValueError"}},
            {"key": "exception.message", "value": {"stringValue": f"{MARK}-exc"}}]})
    return doc


def _durable_text(root):
    blobs = []
    for path in glob.glob(os.path.join(root, "**", "*"), recursive=True):
        if os.path.isfile(path):
            with open(path, "rb") as f:
                blobs.append((path, f.read()))
    parts = glob.glob(os.path.join(root, "parts", "**", "*.parquet"), recursive=True)
    import pyarrow.parquet as pq
    for p in parts:
        blobs.append((p + "#decoded", json.dumps(pq.read_table(p).to_pylist(),
                                                 default=str).encode()))
    return blobs


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_sensitive_vendor_content_never_persists(client, name, caplog):
    caplog.set_level(logging.DEBUG)
    post(client, _plant(load(name)))
    rs = runs(client)
    assert rs
    api = [json.dumps(client.get("/api/v1/runs").json())]
    for r in rs:
        for path in (f"/api/v1/runs/{r['run_id']}", f"/api/v1/runs/{r['run_id']}/graph",
                     f"/api/v1/runs/{r['run_id']}/spans", f"/api/v1/tasks/{r['task_id']}"):
            api.append(client.get(path).text)
    client.svc.catalog.conn().execute("PRAGMA wal_checkpoint(FULL)")
    leaks = [p for p, b in _durable_text(client.root)
             if MARK.encode() in b or b"sk-abcdefghijklmnop" in b or b"a@b.example" in b]
    assert not leaks, f"markers persisted in {leaks}"
    assert not [t for t in api if MARK in t or "sk-abcdefghijklmnop" in t]
    assert MARK not in caplog.text
    # structure survives: arguments keep allow-listed keys, others are masked
    spool = [b for p, b in _durable_text(client.root) if "/spool/" in p]
    assert spool and b"[redacted]" in spool[0]


def _set_profile(c, profile):
    r = c.patch("/api/v1/settings", json={"changes": {"retention.profile": profile}})
    assert r.status_code == 200, r.text


def _spool(c):
    return b"".join(b for p, b in _durable_text(c.root) if "/spool/" in p)


def test_full_profile_positive_control(client):
    """The scanner sees planted content when policy allows keeping it."""
    _set_profile(client, "full")
    post(client, _plant(load("pydantic_ai_testmodel")))
    blobs = _spool(client)
    assert f"{MARK}-final_result".encode() in blobs
    assert f"{MARK}-args".encode() in blobs
    assert b"sk-abcdefghijklmnop" not in blobs and b"a@b.example" not in blobs, \
        "credentials and addresses are scrubbed under every profile"


def test_messages_profile_keeps_messages_but_not_vendor_output(client):
    _set_profile(client, "messages")
    post(client, _plant(load("pydantic_ai_testmodel")))
    blobs = _spool(client)
    assert f"{MARK}-gen_ai.input.messages".encode() in blobs
    for k in ("final_result", "logfire.msg", "gen_ai.tool.call.result",
              "pydantic_ai.all_messages", "args", "gen-args", "exc"):
        assert f"{MARK}-{k}".encode() not in blobs, k
    assert b"sk-abcdefghijklmnop" not in blobs and b"a@b.example" not in blobs
