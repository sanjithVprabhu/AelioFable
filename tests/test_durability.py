"""Durable intake and execution-graph identity on the platform path.

Crash injection at every intake stage, overload, split/overlapping batches,
late spans and revisions, incomplete evidence, and variant stability under
id/value/timestamp changes, shuffling and independent processes.
"""
from __future__ import annotations

import hashlib
import json
import random
import threading

import pytest
from fastapi.testclient import TestClient

from aelio.app import create_app
from aelio.ingest import SimulatedCrash
from aelio.services import Services

MS = 1_000_000


def _a(k, v):
    if isinstance(v, int) and not isinstance(v, bool):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, (list, dict)):
        return {"key": k, "value": {"stringValue": json.dumps(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


def _h(*parts, n=16):
    return hashlib.sha256("/".join(map(str, parts)).encode()).hexdigest()[:n]


def spans_for(run, *, t0=1_700_000_000_000_000_000, tokens=(412, 38, 655, 71),
              model="gpt-4o-mini", extra_turn=False, root_end=True):
    trace = _h(run, "trace", n=32)
    ident = {"aelio.run_id": run, "aelio.task_id": f"task-{run}", "aelio.session_id": "s"}

    def s(key, name, start, end, attrs, parent=True):
        out = {"traceId": trace, "spanId": _h(run, key), "name": name,
               "startTimeUnixNano": str(t0 + start * MS),
               "attributes": [_a(k, v) for k, v in {**ident, **attrs}.items()]}
        if end is not None:
            out["endTimeUnixNano"] = str(t0 + end * MS)
        if parent:
            out["parentSpanId"] = _h(run, "root")
        return out

    turn = lambda op, start, end, it, ot, consumes=None: s(  # noqa: E731
        op, f"chat {model}", start, end,
        {"gen_ai.operation.name": "chat", "gen_ai.request.model": model,
         "gen_ai.usage.input_tokens": it, "gen_ai.usage.output_tokens": ot,
         "aelio.operation_id": f"{run}-{op}", **({"aelio.consumes": consumes} if consumes
                                                   else {})})
    tool = lambda op, name, start, end, t: s(  # noqa: E731
        op, f"execute_tool {name}", start, end,
        {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name,
         "aelio.operation_id": f"{run}-{op}", "aelio.model_turn_id": f"{run}-{t}",
         "aelio.tool_batch_id": f"{run}-{t}", "aelio.consumes": [f"{run}-{t}"]})
    out = [s("root", "invoke_agent bot", 0, 900 if root_end else None,
             {"gen_ai.operation.name": "invoke_agent", "aelio.family": "order_status",
              "aelio.run.status": "completed"}, parent=False),
           turn("m1", 5, 120, tokens[0], tokens[1]),
           tool("ta", "lookup_order", 125, 210, "m1"),
           tool("tb", "get_shipping", 126, 260, "m1")]
    last = [f"{run}-ta", f"{run}-tb"]
    if extra_turn:
        out.append(turn("mx", 265, 300, 100, 10, last))
        last = [f"{run}-mx"]
    out.append(turn("m2", 305, 415, tokens[2], tokens[3], last))
    return out


def doc(spans):
    return {"resourceSpans": [{"resource": {"attributes": [_a("service.name", "bot")]},
                               "scopeSpans": [{"spans": spans}]}]}


def body(spans) -> bytes:
    return json.dumps(doc(spans)).encode()


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        yield c


def tokens(svc, rid):
    r = svc.catalog.q1("SELECT input_tokens, output_tokens FROM runs WHERE run_id=?", (rid,))
    return r["input_tokens"], r["output_tokens"]


def run_of(c, rid):
    r = c.get(f"/api/v1/runs/{rid}")
    assert r.status_code == 200, r.text
    return r.json()["data"]


# -- crash injection ------------------------------------------------------------

@pytest.mark.parametrize("point", ["before_spool", "after_spool", "staged", "after_rename",
                                   "after_commit", "before_ack"])
def test_crash_at_any_intake_stage_recovers_without_loss_or_duplication(tmp_path, point):
    ws = str(tmp_path / "ws")
    payload = body(spans_for("r1"))
    svc = Services(ws, job_workers=1)
    svc.ingestor.crash_at = point
    with pytest.raises(SimulatedCrash):
        svc.ingestor.accept(payload)
    svc.shutdown()

    app = create_app(ws, job_workers=1)             # restart: recovery runs on start
    with TestClient(app) as c:
        c.post("/v1/traces", content=payload,       # the exporter retries an unacked batch
               headers={"Content-Type": "application/json"}).raise_for_status()
        svc2 = app.state.svc
        assert svc2.catalog.q1("SELECT COUNT(*) n FROM event_index")["n"] == 5
        run = run_of(c, "otlp:r1")
        assert run["model_calls"] == 2 and run["tool_attempts"] == 2
        assert tokens(svc2, "otlp:r1") == (412 + 655, 38 + 71)
        assert c.get("/api/v1/runs?limit=10").json()["meta"]["total"] == 1
        parts = svc2.catalog.q("SELECT path FROM parts")
        import os
        assert all(os.path.exists(svc2.ws.part_path(p["path"])) for p in parts)
        assert sorted(os.listdir(svc2.ws.parts_dir)) == sorted(
            os.path.basename(p["path"]) for p in parts)
        assert os.listdir(svc2.ws.staging_dir) == []


def test_overload_is_bounded_visible_and_retryable(client):
    ing = client.svc.ingestor
    ing._slots = threading.BoundedSemaphore(1)
    ing._slots.acquire()
    try:
        r = client.post("/v1/traces", content=body(spans_for("r1")),
                        headers={"Content-Type": "application/json"})
        assert r.status_code in (429, 503)
        assert r.headers.get("retry-after")
    finally:
        ing._slots.release()
    assert ing.stats()["rejected_overload"] == 1
    assert client.post("/v1/traces", content=body(spans_for("r1")),
                       headers={"Content-Type": "application/json"}).status_code == 200


# -- split, overlapping and late batches ------------------------------------------

def test_overlapping_batches_do_not_double_count(client):
    sp = spans_for("r1")
    ing = client.svc.ingestor
    ing.accept(body(sp[:3]))
    r = ing.accept(body(sp[2:]))
    assert r["events_duplicate"] == 1 and r["events_new"] == 2
    run = run_of(client, "otlp:r1")
    assert tokens(client.svc, "otlp:r1") == (412 + 655, 38 + 71)
    assert run["model_calls"] == 2
    assert client.get("/api/v1/runs?limit=10").json()["meta"]["total"] == 1


def _priced(spans):
    for s in spans:
        if s["name"].startswith("chat "):
            s["attributes"].append(_a("gen_ai.provider.name", "anthropic"))
    return spans


def test_overlapping_batches_do_not_double_count_cost(client):
    ing = client.svc.ingestor
    sp = _priced(spans_for("r1", model="claude-opus-5"))
    ing.accept(body(sp[:3]))
    ing.accept(body(sp[2:]))
    ing.accept(body(sp))
    ing.accept(body(_priced(spans_for("r2", model="claude-opus-5"))))
    rows = {r["run_id"]: r for r in client.svc.catalog.q(
        "SELECT run_id, cost_usd, cost_status FROM runs")}
    once, overlapped = rows["otlp:r2"], rows["otlp:r1"]
    assert once["cost_status"] == "known" and once["cost_usd"] > 0
    assert overlapped["cost_status"] == "known"
    assert overlapped["cost_usd"] == pytest.approx(once["cost_usd"])


def test_late_span_revises_the_run_and_keeps_the_old_revision(client):
    sp = spans_for("r1")
    h = {"Content-Type": "application/json"}
    client.post("/v1/traces", content=body(sp[:-1]), headers=h).raise_for_status()
    first = run_of(client, "otlp:r1")
    assert first["model_calls"] == 1
    client.post("/v1/traces", content=body(sp[-1:]), headers=h).raise_for_status()
    now = run_of(client, "otlp:r1")
    assert now["model_calls"] == 2 and now["revision"] > first["revision"]
    revs = [x["revision"] for x in now["revisions"]]
    assert first["revision"] in revs and now["revision"] in revs
    old = client.get(f"/api/v1/runs/otlp:r1?revision={first['revision']}").json()["data"]
    assert old["shown_revision"] == first["revision"]
    assert sum(1 for n in old["graph"]["nodes"] if n["kind"] == "model") == 1


def test_changed_payload_under_same_id_is_a_visible_conflict(client):
    ing = client.svc.ingestor
    ing.accept(body(spans_for("r1")))
    r = ing.accept(body(spans_for("r1", tokens=(999, 38, 655, 71))))
    assert r["events_revised"] == 1
    ov = client.get("/api/v1/overview").json()["data"]
    assert ov["data_quality"]["event_conflicts"] >= 1


def test_missing_end_marker_is_incomplete_with_a_reason(client):
    client.post("/v1/traces", content=body(spans_for("r1", root_end=False)),
                headers={"Content-Type": "application/json"}).raise_for_status()
    run = run_of(client, "otlp:r1")
    assert run["completeness"] != "complete"
    assert run["completeness_reasons"], run


# -- variant identity -------------------------------------------------------------

def _variants(c, rid):
    r = run_of(c, rid)
    return r["exec_variant"], r["tool_variant"]


def test_ids_values_timestamps_and_model_do_not_change_the_variant(client):
    h = {"Content-Type": "application/json"}
    client.post("/v1/traces", content=body(spans_for("a")), headers=h).raise_for_status()
    client.post("/v1/traces", content=body(spans_for(
        "b", t0=1_800_000_000_000_000_000, tokens=(1, 2, 3, 4), model="other-model")),
        headers=h).raise_for_status()
    assert _variants(client, "otlp:a") == _variants(client, "otlp:b")


def test_shuffled_spans_and_independent_processes_give_the_same_variant(tmp_path):
    h = {"Content-Type": "application/json"}
    ids = []
    for i, seed in enumerate((None, 1, 2)):
        sp = spans_for("r")
        if seed is not None:
            random.Random(seed).shuffle(sp)
        app = create_app(str(tmp_path / f"ws{i}"), job_workers=1)
        with TestClient(app) as c:
            c.post("/v1/traces", content=body(sp), headers=h).raise_for_status()
            ids.append(_variants(c, "otlp:r"))
    assert ids[0] == ids[1] == ids[2]


def test_extra_model_turn_splits_execution_but_not_tool_strategy(client):
    h = {"Content-Type": "application/json"}
    client.post("/v1/traces", content=body(spans_for("a")), headers=h).raise_for_status()
    client.post("/v1/traces", content=body(spans_for("b", extra_turn=True)),
                headers=h).raise_for_status()
    ea, ta = _variants(client, "otlp:a")
    eb, tb = _variants(client, "otlp:b")
    assert ea != eb and ta == tb


def test_equal_start_times_are_not_reported_as_concurrent(client):
    sp = spans_for("r1")
    for s in sp:
        if s["name"].startswith("execute_tool"):
            s["startTimeUnixNano"] = sp[2]["startTimeUnixNano"]
    client.post("/v1/traces", content=body(sp),
                headers={"Content-Type": "application/json"}).raise_for_status()
    g = client.get("/api/v1/runs/otlp:r1/graph").json()["data"]["graph"]
    overlaps = [grp.get("overlap") for grp in g["groups"]]
    assert "unknown" in overlaps and "concurrent" not in overlaps, overlaps


def test_copied_or_moved_workspace_keeps_and_reads_its_own_parts(tmp_path):
    import os
    import shutil
    import sqlite3

    first = str(tmp_path / "first")
    svc = Services(first, demo=True, latency_scale=0, job_workers=1)
    svc.send_message(None, "recommend headphones under $150")
    run = svc.catalog.q1("SELECT run_id FROM runs LIMIT 1")["run_id"]
    before = svc.ingestor.events_for_runs([run])[run]
    svc.shutdown()
    names = sorted(os.listdir(os.path.join(first, "parts")))
    assert names and before

    con = sqlite3.connect(os.path.join(first, "catalog.sqlite"))
    stored = [r[0] for r in con.execute("SELECT path FROM parts")]
    assert all(os.sep not in p for p in stored), "new rows store the file name only"
    with con:  # rows written by older versions carried an absolute path
        con.execute("UPDATE parts SET path = ? || '/parts/' || path", (first,))
    con.close()

    moved = str(tmp_path / "moved")
    shutil.copytree(first, moved)
    shutil.rmtree(first)
    svc = Services(moved, demo=True, latency_scale=0, job_workers=1)
    try:
        assert svc.recovery["ingest"]["orphan_parts_removed"] == []
        assert sorted(os.listdir(os.path.join(moved, "parts"))) == names
        after = svc.ingestor.events_for_runs([run])[run]
        assert sorted(e["event_id"] for e in after) == sorted(e["event_id"] for e in before)
    finally:
        svc.shutdown()
