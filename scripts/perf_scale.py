"""Scale measurement: 10,000 runs / 200,000 events through the real intake and API.

    python scripts/perf_scale.py --workspace ./out/perf --runs 10000 --spans 20 \
        --report ./out/acceptance/perf.json

Each run is one OTLP trace: an agent root span, model turns and tool calls with
explicit batch/turn/dependency attributes (20 spans by default). Runs are spread
over three families and several tool topologies so variant grouping has real
work to do. Documents are posted through the HTTP intake (FastAPI TestClient,
in-process: transport cost is excluded, parsing/validation/spooling/commit/
assembly are included). Afterwards the primary API reads are timed cold (first
call after a fresh process) and warm (median of repeated calls).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAMILIES = ["product_recommendation", "order_status", "refund_eligibility"]
TOOLS = ["search_catalog", "get_preferences", "lookup_order", "check_refund_eligibility",
         "get_shipping", "close_ticket"]


def a(k, v):
    if isinstance(v, int) and not isinstance(v, bool):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, list):
        return {"key": k, "value": {"stringValue": json.dumps(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


ASKS = ["recommend wireless headphones under $150", "where is my order and when will it ship",
        "am I eligible for a refund on a damaged item"]


def MESSAGE(i: int, turn_no: int) -> list[dict]:
    if turn_no != 1:
        return []
    text = f"{ASKS[i % 3]} (case {i})"
    return [a("gen_ai.input.messages", [{"role": "user", "content": text}])]


def run_spans(i: int, spans_per_run: int, t0: int) -> list[dict]:
    trace = f"{i:032x}"
    rid = f"perf-{i}"
    ident = [a("aelio.run_id", rid), a("aelio.task_id", f"task-{i}"),
             a("aelio.session_id", f"ses-{i // 3}")]
    start = t0 + i * 50_000_000
    root = f"{i:012x}0000"
    out = [{"traceId": trace, "spanId": root, "name": "invoke_agent perf",
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 40_000_000),
            "attributes": ident + [a("gen_ai.operation.name", "invoke_agent"),
                                   a("aelio.family", FAMILIES[i % 3]),
                                   a("aelio.run.status", "completed")]}]
    width = 1 + (i % 4)                   # tools per model turn: topology variety
    n, turn_no, t = 1, 0, start + 1_000_000
    prev_ops: list[str] = []
    while n < spans_per_run:
        turn_no += 1
        turn = f"{rid}-t{turn_no}"
        out.append({"traceId": trace, "spanId": f"{i:012x}{n:04x}", "parentSpanId": root,
                    "name": "chat m", "startTimeUnixNano": str(t),
                    "endTimeUnixNano": str(t + 900_000),
                    "attributes": ident + MESSAGE(i, turn_no) + [
                                           a("gen_ai.operation.name", "chat"),
                                           a("gen_ai.request.model", "fixture-model"),
                                           a("gen_ai.usage.input_tokens", 200 + n),
                                           a("gen_ai.usage.output_tokens", 30),
                                           a("aelio.operation_id", turn),
                                           a("aelio.consumes", prev_ops)]})
        n += 1
        t += 1_000_000
        prev_ops = []
        for k in range(width):
            if n >= spans_per_run:
                break
            op = f"{turn}-{k}"
            out.append({"traceId": trace, "spanId": f"{i:012x}{n:04x}", "parentSpanId": root,
                        "name": f"execute_tool {TOOLS[(i + k) % len(TOOLS)]}",
                        "startTimeUnixNano": str(t), "endTimeUnixNano": str(t + 600_000),
                        "attributes": ident + [a("gen_ai.operation.name", "execute_tool"),
                                               a("gen_ai.tool.name", TOOLS[(i + k) % len(TOOLS)]),
                                               a("aelio.operation_id", op),
                                               a("aelio.model_turn_id", turn),
                                               a("aelio.tool_batch_id", turn),
                                               a("aelio.consumes", [turn])]})
            prev_ops.append(op)
            n += 1
        t += 700_000
    return out


def timed(fn, repeat=1):
    xs = []
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t) * 1e3)
    return xs


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--workspace", default="./out/perf")
    p.add_argument("--runs", type=int, default=10_000)
    p.add_argument("--spans", type=int, default=20)
    p.add_argument("--per-doc", type=int, default=100)
    p.add_argument("--report", default="./out/acceptance/perf.json")
    p.add_argument("--skip-ingest", action="store_true",
                   help="reuse an already-ingested workspace and its report's ingest section")
    p.add_argument("--evidence", help="release evidence directory for perf.json")
    p.add_argument("--large-ops", type=int, default=400,
                   help="operations in the collapsed large-graph run (must exceed 200)")
    args = p.parse_args()

    from fastapi.testclient import TestClient

    from aelio.app import create_app
    from aelio.catalog import MARKER
    root = os.path.abspath(args.workspace)
    if args.skip_ingest:
        with open(args.report) as f:
            rep = json.load(f)
        return measure(args, root, rep)
    if os.path.exists(os.path.join(root, MARKER)):
        shutil.rmtree(root)                 # perf workspaces are disposable by construction
    elif os.path.exists(root) and os.listdir(root):
        print(f"refusing to use non-empty {root}", file=sys.stderr)
        return 2

    rep = {"hardware": {"cpu": platform.processor() or platform.machine(),
                        "cores": os.cpu_count(), "python": platform.python_version(),
                        "platform": platform.platform()},
           "workload": {"runs": args.runs, "spans_per_run": args.spans,
                        "runs_per_document": args.per_doc},
           "assumptions": "single process; SQLite catalog + Parquet parts on local SSD; "
                          "in-process HTTP (no network); fixture data; cold = first call "
                          "after restart, warm = 20 repeated calls (median and p95)"}
    t0 = time.time_ns() - args.runs * 50_000_000
    app = create_app(root, job_workers=1)
    with TestClient(app) as c:
        svc = app.state.svc
        svc.patch_settings({"retention.profile": "messages"}, {})
        rep["workload"]["retention_profile"] = "messages (one user message per run)"
        lat, sent_events = [], 0
        start = time.perf_counter()
        for d0 in range(0, args.runs, args.per_doc):
            spans = []
            for i in range(d0, min(args.runs, d0 + args.per_doc)):
                spans += run_spans(i, args.spans, t0)
            body = json.dumps({"resourceSpans": [{"resource": {"attributes": [
                a("service.name", "perf-agent")]}, "scopeSpans": [{"spans": spans}]}]})
            t = time.perf_counter()
            r = c.post("/v1/traces", content=body, headers={"Content-Type": "application/json"})
            lat.append((time.perf_counter() - t) * 1e3)
            assert r.status_code == 200, r.text[:300]
            sent_events += len(spans)
            if (d0 // args.per_doc) % 10 == 0:
                print(f"\r  ingested {d0 + args.per_doc}/{args.runs} runs", end="", flush=True)
        ingest_s = time.perf_counter() - start
        print()
        runs_total = c.get("/api/v1/runs?limit=1").json()["meta"]["total"]
        events = svc.catalog.q1("SELECT COUNT(*) n FROM event_index")["n"]
        rep["ingest"] = {"source_digest": _digest(), "documents": len(lat),
                         "events_sent": sent_events,
                         "events_indexed": events, "runs_visible": runs_total,
                         "seconds": round(ingest_s, 1),
                         "events_per_s": round(sent_events / ingest_s),
                         "visible_after_ack": "yes — each POST returns after commit and "
                                              "assembly; runs are queryable immediately",
                         "doc_latency_ms": {"p50": round(statistics.median(lat), 1),
                                            "p95": round(sorted(lat)[int(len(lat) * .95) - 1], 1),
                                            "max": round(max(lat), 1)}}
    return measure(args, root, rep)


def _digest() -> str | None:
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from release_evidence import source_manifest
        return source_manifest()["digest"]
    except Exception:  # noqa: BLE001 - outside a git checkout there is no manifest
        return None


def supported_limits() -> dict:
    from aelio import ingest, search, snapshots
    return {"ingest_max_body_bytes": ingest.MAX_BODY,
            "ingest_max_inflight_batches": ingest.MAX_INFLIGHT,
            "snapshot_max_rows": snapshots.MAX_ROWS,
            "snapshot_max_unpinned": snapshots.MAX_UNPINNED,
            "snapshot_max_ttl_s": snapshots.MAX_TTL_S,
            "search_max_doc_chars": search.MAX_DOC_CHARS,
            "search_batch": search.BATCH,
            "graph_visible_node_limit": 200,
            "measured_runs": None}


def pct(xs, q):
    xs = sorted(xs)
    return xs[max(0, int(round(len(xs) * q)) - 1)]


def measure(args, root, rep) -> int:
    from fastapi.testclient import TestClient

    from aelio.app import create_app
    sample = min(4242, args.runs - 1)
    reads = {
        "overview": "/api/v1/overview",
        "runs_page": "/api/v1/runs?limit=50",
        "runs_filtered": "/api/v1/runs?limit=50&family=order_status&sort=cost",
        "families": "/api/v1/families",
        "variants": "/api/v1/families/product_recommendation/variants",
        "family_map": "/api/v1/families/product_recommendation/map",
        "run_detail": f"/api/v1/runs/otlp:perf-{sample}",
        "run_graph": f"/api/v1/runs/otlp:perf-{sample}/graph",
    }
    steps = rep["steps"] = []        # a reused report's old steps are never carried over
    current = _digest()

    def step(sid, ok, detail):
        steps.append({"id": sid, "ok": bool(ok), "detail": detail})
        print(f"  [{'ok' if ok else 'FAIL'}] {sid}: {json.dumps(detail)[:200]}")

    ing = rep.get("ingest", {})
    step("ingest_scale", ing.get("runs_visible") == args.runs and
         ing.get("events_indexed", 0) >= args.runs * args.spans * 0.99
         and current is not None and ing.get("source_digest") == current,
         {"runs_visible": ing.get("runs_visible"), "events_indexed": ing.get("events_indexed"),
          "events_per_s": ing.get("events_per_s"), "doc_p95_ms":
          (ing.get("doc_latency_ms") or {}).get("p95"),
          "measured_for_current_source": ing.get("source_digest") == current})
    rep["limits"] = {**supported_limits(), "measured_runs": args.runs}
    step("supported_limits_recorded", all(v is not None for v in rep["limits"].values()),
         rep["limits"])
    app2 = create_app(root, job_workers=1)
    with TestClient(app2) as c:
        hdr = {"X-Aelio-CSRF": app2.state.csrf}
        api = {}
        for name, path in reads.items():
            cold = timed(lambda: c.get(path).raise_for_status())[0]
            xs = timed(lambda: c.get(path).raise_for_status(), 20)
            api[name] = {"cold_ms": round(cold, 1), "warm_median_ms": round(statistics.median(xs), 1),
                         "warm_p95_ms": round(pct(xs, .95), 1)}
            print(f"  {name:<14} cold {cold:8.1f} ms   warm p50 {statistics.median(xs):7.1f} ms"
                  f"   p95 {pct(xs, .95):7.1f} ms")
        rep["api"] = api
        listed = ("overview", "runs_page", "runs_filtered", "families", "variants")
        rep["api_target"] = {"paginated_list_and_overview_p95_under_ms": 1000,
                             "met": all(api[k]["warm_p95_ms"] < 1000 for k in listed)}
        step("api_warm_p95_under_1s", rep["api_target"]["met"],
             {k: api[k]["warm_p95_ms"] for k in listed})
        tot = c.get("/api/v1/runs?limit=1").json()["meta"]["total"]
        rep["restart"] = {"runs_after_restart": tot}
        step("restart_preserves_runs", tot >= args.runs, {"runs_after_restart": tot})

        # frozen snapshot at scale
        t = time.perf_counter()
        r = c.post("/api/v1/snapshots", json={"view": "runs", "filters": {}}, headers=hdr)
        cap_ms = (time.perf_counter() - t) * 1e3
        sid = r.json()["data"]["snapshot_id"] if r.status_code == 201 else None
        snap_q = f"/api/v1/runs?limit=50&snapshot={sid}"
        first = c.get(snap_q).json() if sid else {}
        xs = timed(lambda: c.get(snap_q).raise_for_status(), 20) if sid else [float("inf")]
        cur = (first.get("meta") or {}).get("next_cursor")
        p2 = c.get(snap_q + f"&cursor={cur}") if cur else None
        snap_total = (first.get("meta") or {}).get("total")
        rep["snapshot"] = {"snapshot_id": sid, "capture_ms": round(cap_ms, 1),
                           "members": snap_total, "page_warm_p95_ms": round(pct(xs, .95), 1),
                           "second_page": p2.status_code if p2 is not None else None}

        t0 = time.time_ns()
        fresh = 1_000_000 + (int(time.time()) % 100_000) * 20
        vis = []
        for k in range(10):
            i = fresh + k
            body = json.dumps({"resourceSpans": [{"resource": {"attributes": [
                a("service.name", "perf-agent")]}, "scopeSpans": [{"spans": run_spans(i, 20, t0)}]}]})
            t = time.perf_counter()
            c.post("/v1/traces", content=body, headers={"Content-Type": "application/json"})
            while c.get(f"/api/v1/runs/otlp:perf-{i}").status_code != 200:
                time.sleep(0.01)
            vis.append((time.perf_counter() - t) * 1e3)
        rep["fresh_run_visibility_ms"] = {"n": 10, "median": round(statistics.median(vis), 1),
                                          "max": round(max(vis), 1), "target_ms": 3000,
                                          "met": max(vis) < 3000}
        step("fresh_run_visible_under_3s", max(vis) < 3000, rep["fresh_run_visibility_ms"])
        later = (c.get(snap_q).json().get("meta") or {}).get("total") if sid else None
        now_total = c.get("/api/v1/runs?limit=1").json()["meta"]["total"]
        rep["snapshot"].update(members_after_new_ingest=later, current_total=now_total)
        step("snapshot_frozen_at_scale",
             sid and snap_total == tot and later == snap_total and now_total == tot + 10
             and pct(xs, .95) < 1000 and p2 is not None and p2.status_code == 200,
             rep["snapshot"])

        # explicit lexical content index over the retained corpus
        t = time.perf_counter()
        r = c.post("/api/v1/search/indexes", json={"backend": "lexical"},
                   headers={**hdr, "Idempotency-Key": f"perf-index-{fresh}"})
        job = r.json()["data"]["job"]["job_id"] if r.status_code == 202 else None
        jst = None
        while job:
            jst = c.get(f"/api/v1/jobs/{job}").json()["data"]
            if jst["status"] not in ("pending", "running"):
                break
            time.sleep(0.2)
        idx_s = time.perf_counter() - t
        idx = c.get("/api/v1/search/indexes").json()["data"]
        q = "/api/v1/search?q=refund%20damaged%20item"
        hits = c.get(q).json()
        qx = timed(lambda: c.get(q).raise_for_status(), 20)
        rep["search"] = {"backend": "lexical (offline hashing; no semantic-quality claim)",
                         "job_status": (jst or {}).get("status"), "seconds": round(idx_s, 1),
                         "indexes": idx[:1] if isinstance(idx, list) else idx,
                         "hits": len(hits.get("data") or []),
                         "query_warm_p95_ms": round(pct(qx, .95), 1)}
        step("content_index_and_query", (jst or {}).get("status") == "succeeded"
             and rep["search"]["hits"] > 0 and pct(qx, .95) < 1000,
             {k: rep["search"][k] for k in ("job_status", "seconds", "hits",
                                            "query_warm_p95_ms")})

        big = fresh + 15
        body = json.dumps({"resourceSpans": [{"resource": {"attributes": [
            a("service.name", "perf-agent")]}, "scopeSpans": [{"spans": run_spans(big, 200, t0)}]}]})
        c.post("/v1/traces", content=body, headers={"Content-Type": "application/json"})
        g = c.get(f"/api/v1/runs/otlp:perf-{big}/graph").json()["data"]["graph"]
        rep["big_graph"] = {"run_id": f"otlp:perf-{big}", "spans": 200,
                            "nodes": len(g["nodes"]), "edges": len(g["edges"])}
        large = fresh + 16
        body = json.dumps({"resourceSpans": [{"resource": {"attributes": [
            a("service.name", "perf-agent")]}, "scopeSpans": [{"spans": run_spans(
                large, args.large_ops + 1, t0)}]}]})
        t = time.perf_counter()
        c.post("/v1/traces", content=body, headers={"Content-Type": "application/json"})
        ack = (time.perf_counter() - t) * 1e3
        lr = c.get(f"/api/v1/runs/otlp:perf-{large}").json()["data"]
        lg = c.get(f"/api/v1/runs/otlp:perf-{large}/graph").json()["data"]["graph"]
        rep["large_graph"] = {"run_id": f"otlp:perf-{large}", "operations": len(lg["nodes"]),
                              "edges": len(lg["edges"]), "ingest_ack_ms": round(ack, 1),
                              "identity_status": lr.get("identity_status"),
                              "identity_reason": lr.get("identity_reason"),
                              "exec_variant": lr.get("exec_variant")}
        step("repeated_label_canonicalization_bounded",
             lr.get("identity_status") in ("resolved", "unresolved") and ack < 30000,
             {k: rep["large_graph"][k] for k in ("operations", "ingest_ack_ms",
                                                 "identity_status")})
    rep["big_graph"].update(browser_graph(root, f"otlp:perf-{big}"))
    step("graph_200_interactive_under_2s", rep["big_graph"].get("met") is True,
         {k: rep["big_graph"].get(k) for k in ("nodes", "interactive_ms", "rendered_nodes")})
    rep["large_graph"].update(browser_graph(root, f"otlp:perf-{large}", collapsed=True))
    lgr = rep["large_graph"]
    step("large_graph_collapsed_bounded",
         lgr.get("total", 0) > 200 and 0 < lgr.get("visible", 0) <= 200
         and lgr.get("rendered_nodes", 999) <= 200 and lgr.get("met") is True,
         {k: lgr.get(k) for k in ("operations", "total", "visible", "rendered_nodes",
                                  "interactive_ms")})
    rep["overhead"] = exporter_overhead(root)
    ov = rep["overhead"]
    step("observation_overhead_measured",
         ov["runs_each"] > 0 and ov["with_exporter_ms"]["p50"] is not None
         and ov["without_exporter_ms"]["p50"] is not None,
         {k: ov[k] for k in ("runs_each", "overhead_p50_ms", "overhead_p95_ms")})
    rep["status"] = "pass" if steps and all(x["ok"] for x in steps) else "fail"
    rep["source_digest"] = current
    rep["output"] = {"report": os.path.abspath(args.report), "workspace": root,
                     "evidence": os.path.abspath(args.evidence) if args.evidence else None}
    os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
    with open(args.report, "w") as f:
        json.dump(rep, f, indent=2)
    if args.evidence:
        os.makedirs(args.evidence, exist_ok=True)
        with open(os.path.join(args.evidence, "perf.json"), "w") as f:
            json.dump(rep, f, indent=2)
    print(json.dumps(rep["ingest"], indent=2))
    print(f"perf: {rep['status']}; report -> {args.report}")
    return 0 if rep["status"] == "pass" else 1


def exporter_overhead(root, n: int = 40) -> dict:
    """Agent wall time with telemetry exported into intake versus discarded.

    Same deterministic agent, same messages, interleaved so drift affects both arms equally.
    The difference is the in-process cost of building, exporting and committing the run's
    telemetry; an external agent pays only its exporter's serialisation and POST."""
    from aelio.services import Services
    svc = Services(os.path.join(root, "overhead-ws"), demo=True, latency_scale=0,
                   job_workers=1)
    real = svc.tracer
    arms = {"with": [], "without": []}
    try:
        for i in range(n * 2 + 4):
            arm = "with" if i % 2 == 0 else "without"
            svc.tracer = real if arm == "with" else (
                lambda source="demo", profile=None, sink=None: real(source, profile,
                                                                    lambda body: None))
            t = time.perf_counter()
            svc.send_message(None, "Recommend noise cancelling headphones under $200")
            if i >= 4:
                arms[arm].append((time.perf_counter() - t) * 1e3)
    finally:
        svc.tracer = real
        svc.shutdown()
    w = {"p50": round(pct(arms["with"], .5), 2), "p95": round(pct(arms["with"], .95), 2)}
    wo = {"p50": round(pct(arms["without"], .5), 2),
          "p95": round(pct(arms["without"], .95), 2)}
    return {"runs_each": len(arms["with"]), "with_exporter_ms": w, "without_exporter_ms": wo,
            "overhead_p50_ms": round(w["p50"] - wo["p50"], 2),
            "overhead_p95_ms": round(w["p95"] - wo["p95"], 2),
            "method": "demo agent, latency_scale 0, interleaved arms after 4 warm-up runs; "
                      "'without' replaces the tracer sink with one that discards every batch"}


def browser_graph(root, run_id, collapsed=False) -> dict:
    """Time from navigation to an interactive graph (node click opens the inspector)."""
    import socket
    import threading
    import urllib.parse
    import urllib.request

    import uvicorn

    from aelio.app import create_app
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"interactive_ms": None, "reason": "playwright not installed", "met": False}
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(create_app(root, job_workers=1), host="127.0.0.1",
                                        port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(400):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except OSError:
            time.sleep(0.05)
    out = {}
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(viewport={"width": 1440, "height": 900})
            url = f"{base}/app/runs/{urllib.parse.quote(run_id, safe='')}"
            pg.goto(base + "/app/overview")
            pg.wait_for_selector("#main .card", timeout=30000)
            xs = []
            for _ in range(3):
                t = time.perf_counter()
                pg.goto(url)
                pg.locator("svg .g-node").first.wait_for(timeout=30000)
                pg.locator("svg .g-node.group" if collapsed else "svg .g-node.tool").first.click()
                pg.locator(".drawer").first.wait_for(timeout=30000)
                xs.append((time.perf_counter() - t) * 1e3)
            out = {"interactive_ms": round(max(xs), 1), "samples_ms": [round(x, 1) for x in xs],
                   "target_ms": 2000, "met": max(xs) < 2000,
                   "rendered_nodes": pg.locator("svg .g-node").count(),
                   "method": "Chromium headless; navigation start to the first "
                             f"{'group' if collapsed else 'tool'}-node click opening its "
                             "drawer; worst of 3 warm loads"}
            if collapsed:
                note = pg.locator(".graph-collapse").first
                out.update(total=int(note.get_attribute("data-total") or 0),
                           visible=int(note.get_attribute("data-visible") or 0),
                           disclosure=note.inner_text()[:160])
            b.close()
    finally:
        srv.should_exit = True
        th.join(15)
    return out


if __name__ == "__main__":
    sys.exit(main())
