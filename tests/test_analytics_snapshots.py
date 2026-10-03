"""Snapshot-scoped analytics never silently read current data.

A snapshot is materialized: membership, frozen run rows (family, evaluation,
usage, cost, revision), task outcomes and variant records are copied in one
transaction. These tests change every one of those after capture and check the
old view does not move, that cursors are bound to their scope, and that
unknown, mismatched, expired and deleted snapshots fail explicitly.
"""
import json
import threading

import pytest
from fastapi.testclient import TestClient

from aelio.app import create_app
from aelio.catalog import dumps, now_ns
from aelio.services import Services
from test_durability import body, spans_for

H = {"Content-Type": "application/json"}


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _csrf(c):
    c.headers.update({"X-Aelio-CSRF": c.get("/api/v1/config").json()["data"]["csrf_token"]})
    return c


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as c:
        c.svc = app.state.svc
        yield _csrf(c)


def ingest(c, run, **kw):
    c.post("/v1/traces", content=body(spans_for(run, **kw)), headers=H).raise_for_status()


def snap(c, view="runs", filters=None, **kw):
    r = c.post("/api/v1/snapshots", json={"view": view, "filters": filters or {}, **kw})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def page(c, **params):
    r = c.get("/api/v1/runs", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def all_pages(c, **params):
    ids, cursor = [], None
    while True:
        p = page(c, **params, **({"cursor": cursor} if cursor else {}))
        ids += [x["run_id"] for x in p["data"]]
        cursor = p["meta"]["next_cursor"]
        if not cursor:
            return ids


def test_old_snapshot_is_not_answered_with_current_data(svc):
    """F08: the original audit counterexample, on the service API."""
    svc.send_message(None, "Recommend wireless headphones under $150")
    _, meta = svc.analytics.runs({})
    assert meta["snapshot_id"] is None, "a live read must not advertise an unredeemable id"
    assert meta["live"] is True and meta["revision"].startswith("rev-")
    s = svc.analytics.snapshots.create("runs", {})
    svc.send_message(None, "Recommend a laptop under $1500")
    rows, later = svc.analytics.runs({"snapshot": s["snapshot_id"]})
    assert later["total"] == 1 and len(rows) == 1
    assert later["snapshot_id"] == s["snapshot_id"] and later["live"] is False
    assert later["new_data_available"] is True
    assert svc.analytics.runs({})[1]["total"] == 2


def test_one_run_snapshot_stays_one_run(client):
    ingest(client, "r1")
    s = snap(client)
    assert s["member_count"] == 1
    ingest(client, "r2")
    frozen = page(client, snapshot=s["snapshot_id"])
    assert [x["run_id"] for x in frozen["data"]] == ["otlp:r1"]
    assert frozen["meta"]["total"] == 1 and frozen["meta"]["new_data_available"] is True
    assert page(client)["meta"]["total"] == 2


def test_late_spans_evaluation_reassignment_and_pricing_do_not_move_a_snapshot(client):
    sp = spans_for("r1")
    # no application family label, so an operator reassignment is permitted
    sp[0]["attributes"] = [a for a in sp[0]["attributes"] if a["key"] != "aelio.family"]
    client.post("/v1/traces", content=body(sp[:-1]), headers=H).raise_for_status()
    s = snap(client)
    sid = s["snapshot_id"]
    before = page(client, snapshot=sid)["data"][0]
    assert before["model_calls"] == 1

    # late span: a new run revision with more usage
    client.post("/v1/traces", content=body(sp[-1:]), headers=H).raise_for_status()
    # human evaluation, family reassignment and a pricing correction after capture
    svc = client.svc
    task = before["task_id"]
    r = client.post(f"/api/v1/tasks/{task}/evaluations", json={
        "result": "fail", "criteria": [{"id": "c1", "reason": "wrong order"}]})
    assert r.status_code == 201, r.text
    fams = [f["family_id"] for f in svc.catalog.q("SELECT family_id FROM families")
            if f["family_id"] != before["family_id"]]
    svc.assign_tasks(fams[0], [task], "reclassified after review", None)
    with svc.catalog.tx() as c:
        c.execute("UPDATE runs SET cost_usd=12.5, cost_status='known' WHERE run_id='otlp:r1'")
        svc.catalog.bump(c, "test repricing", ["otlp:r1"])

    live = page(client)["data"][0]
    assert live["model_calls"] == 2 and live["revision"] > before["revision"]
    assert live["family_id"] == fams[0] and live["cost"]["value"] == 12.5

    after = page(client, snapshot=sid)["data"][0]
    assert after == before, "every frozen field must be unchanged"

    d = client.get(f"/api/v1/runs/otlp:r1?snapshot={sid}").json()["data"]
    assert d["model_calls"] == 1 and d["revision"] == before["revision"]
    assert d["snapshot"]["historical_revision"] == before["revision"]
    assert d["snapshot"]["current"]["revision"] == live["revision"]
    assert sum(1 for n in d["graph"]["nodes"] if n["kind"] == "model") == 1
    assert d["shown_revision"] == before["revision"]


def test_pages_are_stable_under_insert_and_delete(client):
    for i in range(5):
        ingest(client, f"p{i}", t0=1_700_000_000_000_000_000 + i * 10**9)
    s = snap(client)
    sid = s["snapshot_id"]
    first = page(client, snapshot=sid, limit=2)
    ingest(client, "late-a", t0=1_800_000_000_000_000_000)
    with client.svc.catalog.tx() as c:
        c.execute("PRAGMA defer_foreign_keys=ON")
        for t in ("run_revisions", "evaluations", "gate_decisions"):
            c.execute(f"DELETE FROM {t} WHERE run_id='otlp:p2'")
        c.execute("DELETE FROM runs WHERE run_id='otlp:p2'")
    ids = [x["run_id"] for x in first["data"]]
    cursor = first["meta"]["next_cursor"]
    while cursor:
        p = page(client, snapshot=sid, limit=2, cursor=cursor)
        ids += [x["run_id"] for x in p["data"]]
        cursor = p["meta"]["next_cursor"]
    assert sorted(ids) == sorted(f"otlp:p{i}" for i in range(5))
    assert len(ids) == len(set(ids)) == 5
    live = all_pages(client, limit=2)
    assert "otlp:p2" not in live and "otlp:late-a" in live


def test_scope_cursor_and_token_errors(client):
    ingest(client, "a")
    ingest(client, "b", t0=1_700_000_100_000_000_000)
    s = snap(client, filters={"completeness": "comparable"})
    other = snap(client)
    sid = s["snapshot_id"]

    def err(r, status, code):
        assert r.status_code == status, r.text
        assert r.json()["error"]["code"] == code

    err(client.get("/api/v1/runs", params={"snapshot": sid}), 409, "snapshot_scope_mismatch")
    err(client.get("/api/v1/runs", params={"snapshot": sid, "completeness": "comparable",
                                           "sort": "cost"}), 409, "snapshot_scope_mismatch")
    cur = page(client, snapshot=other["snapshot_id"], limit=1)["meta"]["next_cursor"]
    err(client.get("/api/v1/runs", params={"snapshot": sid, "completeness": "comparable",
                                           "cursor": cur}), 409, "cursor_scope_mismatch")
    err(client.get("/api/v1/runs", params={"cursor": cur}), 409, "cursor_scope_mismatch")
    live_cur = page(client, limit=1)["meta"]["next_cursor"]
    err(client.get("/api/v1/runs", params={"cursor": live_cur, "sort": "cost"}), 409,
        "cursor_scope_mismatch")
    err(client.get("/api/v1/runs", params={"cursor": live_cur, "status": "failed"}), 409,
        "cursor_scope_mismatch")
    err(client.get("/api/v1/runs", params={"snapshot": "rev-3"}), 400, "invalid_snapshot")
    err(client.get("/api/v1/runs", params={"snapshot": "snp_" + "0" * 20}), 404,
        "snapshot_not_found")
    err(client.get("/api/v1/runs", params={"cursor": "%%%"}), 422, "invalid_filter")
    err(client.post("/api/v1/snapshots", json={"view": "nope"}), 422, "invalid_snapshot")
    err(client.post("/api/v1/snapshots", json={"filters": {"bogus": 1}}), 422,
        "invalid_filter")
    # same scope written differently is the same scope
    ok = client.get("/api/v1/runs", params={"snapshot": sid, "completeness": "comparable",
                                            "order": "desc", "sort": "start"})
    assert ok.status_code == 200


def test_expiry_deletion_pinning_and_capacity(client):
    ingest(client, "a")
    svc = client.svc
    s1 = snap(client, ttl_s=60)
    with svc.catalog.tx() as c:
        c.execute("UPDATE snapshots SET expires_ns=? WHERE snapshot_id=?",
                  (now_ns() - 1, s1["snapshot_id"]))
    r = client.get("/api/v1/runs", params={"snapshot": s1["snapshot_id"]})
    assert r.status_code == 410 and r.json()["error"]["code"] == "snapshot_gone"
    assert svc.catalog.q1("SELECT COUNT(*) n FROM snapshot_rows WHERE snapshot_id=?",
                          (s1["snapshot_id"],))["n"] == 0, "expired rows are collected"

    s2 = snap(client)
    assert client.delete(f"/api/v1/snapshots/{s2['snapshot_id']}").status_code == 200
    assert client.get(f"/api/v1/snapshots/{s2['snapshot_id']}").status_code == 410

    pinned = snap(client, pin=True)
    assert pinned["pinned"] and pinned["expires_ns"] is None
    r = client.delete(f"/api/v1/snapshots/{pinned['snapshot_id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "snapshot_pinned"

    with svc.catalog.tx() as c:
        c.execute("INSERT OR REPLACE INTO settings(key, value, revision, updated_ns) VALUES "
                  "('snapshots.max_unpinned', ?, 1, ?)", (dumps(2), now_ns()))
    made = [snap(client)["snapshot_id"] for _ in range(4)]
    svc.analytics.snapshots.gc()
    live = {m["snapshot_id"] for m in client.get("/api/v1/snapshots").json()["data"]
            if m["status"] == "published"}
    assert live == {pinned["snapshot_id"], *made[-2:]}, "oldest unpinned trimmed; pin kept"
    with pytest.raises(Exception):
        svc.analytics.snapshots.create("runs", {}, ttl_s=5)


def test_snapshot_survives_restart(tmp_path):
    root = str(tmp_path / "ws")
    app = create_app(root, job_workers=1)
    with TestClient(app) as c:
        _csrf(c)
        ingest(c, "a")
        sid = snap(c)["snapshot_id"]
        before = page(c, snapshot=sid)["data"]
    app = create_app(root, job_workers=1)
    with TestClient(app) as c:
        _csrf(c)
        ingest(c, "b", t0=1_700_000_100_000_000_000)
        assert page(c, snapshot=sid)["data"] == before
        assert page(c)["meta"]["total"] == 2


def test_capture_during_concurrent_ingest_is_consistent(client):
    stop = threading.Event()
    errors = []

    def writer():
        i = 0
        while not stop.is_set() and i < 40:
            try:
                ingest(client, f"w{i:02d}", t0=1_700_000_000_000_000_000 + i * 10**9)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    snaps = []
    try:
        for _ in range(8):
            snaps.append(snap(client))
    finally:
        stop.set()
        t.join(30)
    assert not errors
    svc = client.svc
    prev: set = set()
    for s in snaps:
        rows = svc.analytics.snapshots.rows(s["snapshot_id"])
        ids = [r["run_id"] for r in rows]
        assert len(ids) == len(set(ids)) == s["member_count"]
        assert prev <= set(ids), "a later snapshot never loses committed members"
        prev = set(ids)
        outs = svc.analytics.snapshots.outcomes(s["snapshot_id"])
        assert {r["task_id"] for r in rows} == set(outs)


def test_snapshot_copies_no_content_bodies(client):
    ingest(client, "a")
    sid = snap(client)["snapshot_id"]
    rows = client.svc.catalog.q("SELECT row FROM snapshot_rows WHERE snapshot_id=?", (sid,))
    for r in rows:
        d = json.loads(r["row"])
        assert "search_text" not in d and "result" not in d


def _with_message(run, text, **kw):
    sp = spans_for(run, **kw)
    chat = next(s for s in sp if s["name"].startswith("chat"))
    chat["attributes"].append({"key": "gen_ai.input.messages", "value": {
        "stringValue": json.dumps([{"role": "user", "content": text}])}})
    return sp


def test_retention_and_deletion_apply_through_snapshot_drilldowns(client):
    def profile(p):
        assert client.patch("/api/v1/settings", json={"changes": {"retention.profile": p}}
                            ).status_code == 200
    profile("redacted")
    client.post("/v1/traces", content=body(_with_message("red", "ZQXRED body")),
                headers=H).raise_for_status()
    profile("messages")
    client.post("/v1/traces", content=body(_with_message(
        "keep", "ZQXKEEP body", t0=1_700_000_100_000_000_000)), headers=H).raise_for_status()
    sid = snap(client)["snapshot_id"]
    frozen = client.svc.catalog.q("SELECT row FROM snapshot_rows WHERE snapshot_id=?", (sid,))
    assert not any("ZQX" in r["row"] for r in frozen), "no body is copied into a snapshot"

    red = client.get("/api/v1/runs/otlp:red", params={"snapshot": sid})
    assert red.status_code == 200 and "ZQXRED" not in red.text
    assert red.json()["data"]["content_availability"] == "redacted"
    keep = client.get("/api/v1/runs/otlp:keep", params={"snapshot": sid})
    assert keep.json()["data"]["content_availability"] == "retained" and "ZQXKEEP" in keep.text

    with client.svc.catalog.tx() as c:
        c.execute("PRAGMA defer_foreign_keys=ON")
        for t in ("run_revisions", "evaluations", "gate_decisions"):
            c.execute(f"DELETE FROM {t} WHERE run_id='otlp:keep'")
        c.execute("DELETE FROM runs WHERE run_id='otlp:keep'")
    gone = client.get("/api/v1/runs/otlp:keep", params={"snapshot": sid})
    assert gone.status_code == 410 and "ZQXKEEP" not in gone.text
    err = gone.json()["error"]
    assert err["code"] == "run_removed" and err["fields"]["availability"] == "deleted"
    rows = page(client, snapshot=sid)["data"]
    assert "otlp:keep" in [r["run_id"] for r in rows], "frozen aggregate row stays"
    assert "ZQXKEEP" not in json.dumps(rows)


def test_equal_sort_keys_page_by_run_id(client):
    for name in ("t3", "t1", "t5", "t2", "t4"):
        ingest(client, name, t0=1_700_000_000_000_000_000)
    sid = snap(client)["snapshot_id"]
    ingest(client, "t0", t0=1_700_000_000_000_000_000)
    ids, cursor = [], None
    while True:
        p = page(client, snapshot=sid, limit=2, **({"cursor": cursor} if cursor else {}))
        ids += [x["run_id"] for x in p["data"]]
        cursor = p["meta"]["next_cursor"]
        if not cursor:
            break
    want = sorted((f"otlp:t{i}" for i in range(1, 6)), reverse=True)
    assert ids == want, "ties on start time are broken by run id, with no gap or repeat"
    live = all_pages(client, limit=2)
    assert live == sorted((f"otlp:t{i}" for i in range(6)), reverse=True)
    asc = all_pages(client, limit=2, order="asc")
    assert asc == list(reversed(live))


def test_snapshot_publication_is_all_or_nothing(client):
    for i in range(3):
        ingest(client, f"x{i}", t0=1_700_000_000_000_000_000 + i * 10**9)
    an = client.svc.analytics
    real = an.task_outcomes
    inside, release, seen = threading.Event(), threading.Event(), {}

    def slow(*a, **kw):
        inside.set()
        release.wait(10)
        return real(*a, **kw)
    an.task_outcomes = slow
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", client.post(
        "/api/v1/snapshots", json={"view": "runs", "filters": {}})))
    t.start()
    try:
        assert inside.wait(10)
        import sqlite3
        ro = sqlite3.connect(f"file:{client.svc.catalog.path}?mode=ro", uri=True, timeout=5)
        seen["manifests"] = ro.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        seen["rows"] = ro.execute("SELECT COUNT(*) FROM snapshot_rows").fetchone()[0]
        ro.close()
    finally:
        release.set()
        t.join(10)
    assert seen == {"manifests": 0, "rows": 0}, "a half-built snapshot is never visible"
    assert out["r"].status_code == 201
    sid = out["r"].json()["data"]["snapshot_id"]
    assert len(page(client, snapshot=sid)["data"]) == 3

    def boom(*a, **kw):
        raise RuntimeError("crash after rows were written")
    an.task_outcomes = boom
    try:
        with pytest.raises(RuntimeError):
            an.snapshots.create("runs", {})
    finally:
        an.task_outcomes = real
    cat = client.svc.catalog
    assert cat.q1("SELECT COUNT(*) n FROM snapshots")["n"] == 1
    assert cat.q1("SELECT COUNT(*) n FROM snapshot_rows WHERE snapshot_id<>?", (sid,))["n"] == 0


def test_compare_and_variant_views_are_frozen(client):
    ingest(client, "a1")
    ingest(client, "b1", extra_turn=True, t0=1_700_000_100_000_000_000)
    rows = page(client)["data"]
    va = next(r for r in rows if r["run_id"] == "otlp:a1")["exec_variant"]
    vb = next(r for r in rows if r["run_id"] == "otlp:b1")["exec_variant"]
    assert va and vb and va != vb
    s = snap(client, view="compare")
    for i in range(3):
        ingest(client, f"a{i + 2}", t0=1_700_000_200_000_000_000 + i * 10**9)

    def compare(filters):
        r = client.post("/api/v1/comparisons", json={"variants": [va, vb], "filters": filters})
        assert r.status_code == 200, r.text
        return r.json()

    frozen = compare({"snapshot": s["snapshot_id"]})
    live = compare({})
    runs = lambda d: {v["variant_id"]: v["runs"] for v in d["data"]["variants"]}  # noqa: E731
    assert runs(frozen) == {va: 1, vb: 1}
    assert runs(live) == {va: 4, vb: 1}
    assert frozen["meta"]["snapshot_id"] == s["snapshot_id"]
    assert frozen["data"]["snapshot"]["new_data_available"] is True
    r = client.post("/api/v1/comparisons", json={
        "variants": [va, vb], "filters": {"snapshot": s["snapshot_id"], "agent": "x"}})
    assert r.status_code == 409

    fam = next(r for r in rows if r["run_id"] == "otlp:a1")["family_id"]
    if fam:
        vs = snap(client, view="variants", filters={"family": fam})
        ingest(client, "a9", t0=1_700_000_900_000_000_000)
        r = client.get(f"/api/v1/families/{fam}/variants",
                       params={"snapshot": vs["snapshot_id"]})
        assert r.status_code == 200, r.text
        assert sum(v["runs"] for v in r.json()["data"]) == vs["member_count"]


def test_exports_and_experiments_keep_snapshot_context(client):
    ingest(client, "a")
    s = snap(client)
    ingest(client, "b", t0=1_700_000_100_000_000_000)
    r = client.get("/api/v1/exports", params={"snapshot": s["snapshot_id"]})
    assert r.status_code == 200
    doc = r.json()
    assert [x["run_id"] for x in doc["data"]] == ["otlp:a"]
    assert doc["meta"]["snapshot_id"] == s["snapshot_id"]
    csv = client.get("/api/v1/exports", params={"snapshot": s["snapshot_id"],
                                                "format": "csv"})
    assert s["snapshot_id"] in csv.headers["content-disposition"]
    lines = [ln for ln in csv.text.splitlines()[1:] if ln]
    assert len(lines) == 1 and lines[0].startswith("otlp:a,")

    cs = snap(client, view="compare")
    r = client.post("/api/v1/experiments", json={
        "split": "development", "max_model_calls": 1, "baseline": "agent:sequential",
        "candidate": "agent:cheap_wrong", "source": {"snapshot_id": cs["snapshot_id"], "variants": ["v1", "v2"]}})
    assert r.status_code in (200, 201, 202), r.text
    exp = r.json()["data"]["experiment"]
    assert exp["source"]["snapshot_id"] == cs["snapshot_id"]
    assert exp["source"]["variants"] == ["v1", "v2"]
    pinned = client.get(f"/api/v1/snapshots/{cs['snapshot_id']}").json()["data"]
    assert pinned["pinned"] and pinned["pinned_by"] == f"experiment:{exp['experiment_id']}"
    assert client.delete(f"/api/v1/snapshots/{cs['snapshot_id']}").status_code == 409
    bad = client.post("/api/v1/experiments", json={
        "baseline": "agent:sequential", "candidate": "agent:cheap_wrong",
        "source": {"snapshot_id": "rev-1"}})
    assert bad.status_code == 400
