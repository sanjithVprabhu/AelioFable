"""`aelio verify`: the deterministic acceptance journey, run over the real HTTP API.

Creates (or reuses) a *marked acceptance* workspace, drives the same endpoints
the console uses, checks expected outputs and writes a JSON report plus a short
Markdown report. Any failed mandatory check makes the command exit nonzero.
Results come from executing the journey, never from checklist state.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import traceback
from contextlib import contextmanager

from . import __version__
from .catalog import MARKER

MANDATORY = "mandatory"
OPTIONAL = "optional"


REQUIRED = tuple(f"V{i:02d}" for i in range(1, 38) if i != 13)
OPTIONAL_IDS = ("V13",)
RESTART = "V28"
SCOPE = ("Embedded CLI journey over the real HTTP API in one disposable workspace. Full release "
         "acceptance additionally needs the collected browser tests, the clean-wheel smoke, "
         "the migration/restore drill, the performance run and per-ID checklist evidence "
         "(scripts/release_evidence.py); a green verify alone is not release acceptance.")


def evaluate(checks: list[dict]) -> dict:
    """Status from the fixed manifest: every required check present and passing.

    Missing or unknown checks make the result incomplete, never a pass; an omitted
    restart check therefore means acceptance is incomplete."""
    seen = {c["id"]: c for c in checks}
    missing = [i for i in REQUIRED if i not in seen]
    unknown = sorted(set(seen) - set(REQUIRED) - set(OPTIONAL_IDS))
    failed = [i for i in REQUIRED if i in seen and seen[i]["status"] != "pass"]
    status = "fail" if failed else ("incomplete" if missing or unknown else "pass")
    return {"status": status, "missing": missing, "unknown": unknown, "failed": failed}


class Journey:
    def __init__(self):
        self.checks: list[dict] = []

    @contextmanager
    def check(self, cid: str, title: str, refs: str, level: str = MANDATORY):
        rec = {"id": cid, "title": title, "refs": refs, "level": level, "status": "pass",
               "evidence": {}}
        t0 = time.perf_counter()
        try:
            yield rec["evidence"]
        except AssertionError as e:
            rec["status"] = "fail"
            rec["error"] = str(e) or "assertion failed"
        except Exception as e:  # noqa: BLE001 - a crashing check is a failing check
            rec["status"] = "fail"
            rec["error"] = f"{type(e).__name__}: {e}"
            rec["trace"] = traceback.format_exc(limit=4)
        rec["duration_ms"] = round((time.perf_counter() - t0) * 1e3, 1)
        self.checks.append(rec)


def prepare(root: str) -> str:
    root = os.path.abspath(root)
    marker = os.path.join(root, MARKER)
    if os.path.exists(marker):
        with open(marker) as f:
            kind = json.load(f).get("kind")
        if kind != "acceptance":
            raise PermissionError(f"{root} is a {kind!r} workspace, not an acceptance workspace; "
                                  f"refusing to reset it")
        for name in os.listdir(root):
            if _is_evidence(root, name):
                continue
            p = os.path.join(root, name)
            shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        return root
    if os.path.isdir(root) and not all(_is_evidence(root, n) for n in os.listdir(root)):
        raise PermissionError(f"{root} is not empty and not a marked workspace; refusing to use "
                              f"it")
    os.makedirs(root, exist_ok=True)
    if os.listdir(root):
        with open(marker, "w") as f:
            json.dump({"aelio_workspace": 1, "kind": "acceptance",
                       "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)
    return root


EVIDENCE_EXT = (".json", ".md", ".txt", ".png", ".log", ".html")
EVIDENCE_DIRS = ("screenshots", "evidence")


def _is_evidence(root: str, name: str) -> bool:
    p = os.path.join(root, name)
    if os.path.isdir(p):
        return name in EVIDENCE_DIRS
    return name.endswith(EVIDENCE_EXT)


def _wait_job(c, jid, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/v1/jobs/{jid}").json()["data"]
        if j["status"] not in ("pending", "running", "cancelling"):
            return j
        time.sleep(0.3)
    raise AssertionError(f"job {jid} did not finish in {timeout}s")


def _span(trace, span, name, start, end, attrs, parent=None, status=None):
    def av(v):
        if isinstance(v, bool):
            return {"boolValue": v}
        if isinstance(v, int):
            return {"intValue": str(v)}
        return {"stringValue": str(v)}
    s = {"traceId": trace, "spanId": span, "name": name, "startTimeUnixNano": str(start),
         "endTimeUnixNano": str(end), "attributes": [{"key": k, "value": av(v)}
                                                     for k, v in attrs.items()]}
    if parent:
        s["parentSpanId"] = parent
    if status:
        s["status"] = status
    return s


def _doc(spans):
    return {"resourceSpans": [{"resource": {"attributes": [
        {"key": "service.name", "value": {"stringValue": "verify-external-agent"}}]},
        "scopeSpans": [{"scope": {"name": "verify"}, "spans": spans}]}]}


def run(root: str, report_path: str | None = None, include_restart: bool = True) -> dict:
    from fastapi.testclient import TestClient

    from .app import create_app
    root = prepare(root)
    J = Journey()
    t_start = time.time()
    waiting = None
    app = create_app(root, demo=True, latency_scale=0.0, kind="acceptance")
    with TestClient(app) as c:
        svc = app.state.svc
        cfg = c.get("/api/v1/config").json()["data"]
        H = {"X-Aelio-CSRF": cfg["csrf_token"]}

        def post(path, body=None, key=None, **kw):
            h = dict(H)
            if key:
                h["Idempotency-Key"] = key
            return c.post(path, json=body if body is not None else {}, headers=h, **kw)

        def msg(text, session=None, **opts):
            r = post("/api/v1/playground/messages", {"text": text, "session_id": session, **opts})
            assert r.status_code == 200, f"message {text!r}: HTTP {r.status_code} {r.text[:200]}"
            return r.json()["data"]

        with J.check("V01", "Single app serves console, API and health in fixture mode", "U01 M4.01 M8.04") as ev:
            assert c.get("/healthz").json()["status"] == "ok"
            rd = c.get("/readyz").json()
            assert rd["status"] == "ready", rd
            page = c.get("/app/overview")
            assert page.status_code == 200 and "<main" in page.text
            assert "Content-Security-Policy" in page.headers
            assert cfg["provider"]["mode"] == "fixture" and not cfg["provider"]["live_configured"]
            assert c.get("/static/app.js").status_code == 200
            ev.update(provider=cfg["provider"], schema_version=cfg["schema_version"],
                      retention=cfg["retention_profile"])

        with J.check("V02", "Mutations require same-origin CSRF token; errors use the envelope", "M4.03 M4.04") as ev:
            r = c.post("/api/v1/playground/sessions")
            assert r.status_code == 403 and r.json()["error"]["code"] == "csrf"
            r = c.post("/api/v1/playground/sessions", headers={**H, "Origin": "http://evil.example"})
            assert r.status_code == 403 and r.json()["error"]["code"] == "cross_origin"
            r = c.get("/api/v1/runs/demo:nope")
            assert r.status_code == 404 and r.json()["error"]["request_id"]
            r = c.get("/api/v1/runs?bogus=1")
            assert r.status_code == 422 and "bogus" in r.json()["error"]["fields"]
            ev.update(csrf="403", cross_origin="403", not_found="404 envelope", bad_filter="422")

        with J.check("V03", "Playground recommendation persists a complete, evaluated run", "U02 U03 M4.11") as ev:
            d = msg("Recommend wireless headphones under $150")
            assert d["status"] == "completed" and d["result"]["product_ids"], d
            run = c.get(f"/api/v1/runs/{d['run_id']}").json()["data"]
            assert run["completeness"] == "complete", run["completeness_reasons"]
            assert run["evaluation"] == "pass", run["evaluations"]
            g = run["graph"]
            kinds = {n["kind"] for n in g["nodes"]}
            assert {"model", "tool"} <= kinds
            assert any(e["provenance"] == "declared" and e["type"] == "consumes" for e in g["edges"])
            ev.update(run_id=d["run_id"], preview=g["preview"], model_calls=run["model_calls"])
            session = d["session_id"]
            d0 = d

        with J.check("V04", "Clarification continues the same task; unrelated follow-up starts a new one", "U04 U05 M3.05") as ev:
            a = msg("I need a laptop", session)
            assert a["status"] == "waiting_input", a
            b = msg("under $900 please", session)
            assert b["task_id"] == a["task_id"] and b["continued_task"], (a["task_id"], b)
            assert b["status"] == "completed", b
            o = msg("Where is order ORD-1001?", session)
            assert o["task_id"] != b["task_id"] and o["family"] == "order_status", o
            assert "shipped" in (o["answer_text"] or ""), o
            t = c.get(f"/api/v1/tasks/{b['task_id']}").json()["data"]
            assert len(t["runs"]) == 2 and t["outcome"]["result"] == "pass", t["outcome"]
            ev.update(task=b["task_id"], runs=len(t["runs"]), order_task=o["task_id"])

        with J.check("V05", "Benchmark (development + holdout) completes as durable jobs", "U06 M6.01 M6.02") as ev:
            for split in ("development", "holdout"):
                r = post("/api/v1/demo/benchmark", {"split": split}, key=f"verify-bench-{split}")
                assert r.status_code == 202, r.text
                j = _wait_job(c, r.json()["data"]["job_id"])
                assert j["status"] == "succeeded", j
                ev[split] = j["result"]["tasks"]
            r2 = post("/api/v1/demo/benchmark", {"split": "holdout"}, key="verify-bench-holdout")
            assert r2.json()["meta"].get("idempotent_replay"), "idempotent replay expected"

        with J.check("V06", "Execution variants separate model-turn strategies; tool view merges them", "U07 M2.03 M2.04") as ev:
            ex = c.get("/api/v1/families/product_recommendation/variants").json()
            tv = c.get("/api/v1/families/product_recommendation/variants?view=tool").json()
            previews = [v["preview"] for v in ex["data"]]
            assert any("∥" in p for p in previews), previews
            assert any(";" in p for p in previews), previews
            seq = [v for v in ex["data"] if "[" not in v["preview"] and v["median_model_calls"] == 3]
            assert seq, "sequential 3-turn variant missing"
            assert len(tv["data"]) < len(ex["data"]), (len(tv["data"]), len(ex["data"]))
            ev.update(execution_variants=len(ex["data"]), tool_variants=len(tv["data"]),
                      examples=previews[:4])

        with J.check("V07", "Cheap wrong path fails evaluation and is never shown as better on cost alone", "U08 M3.09 M6.06") as ev:
            rows = c.get("/api/v1/families/product_recommendation/variants").json()["data"]
            cheap = [v for v in rows if v["median_model_calls"] == 1 and v["failed"] > 0]
            assert cheap, "cheap single-turn variant not found"
            v = cheap[0]
            assert v["passed"] == 0 and v["critical_failures"] > 0, v
            ev.update(variant=v["variant_id"], failed=v["failed"], critical=v["critical_failures"])

        with J.check("V08", "Rates are withheld below 30 observations; unknown is not zero", "U09 M3.14") as ev:
            rows = c.get("/api/v1/families/product_recommendation/variants").json()["data"]
            small = [v for v in rows if 0 < v["evaluated_tasks"] < 30]
            assert small and all(v["associated_pass"]["value"] is None for v in small)
            ov = c.get("/api/v1/overview").json()["data"]
            assert ov["data_quality"]["reasons"].get("usage_missing", 0) > 0
            assert ov["tokens"]["measured_n"] < ov["tokens"]["eligible_n"]
            ev.update(withheld=len(small), usage_missing=ov["data_quality"]["reasons"]["usage_missing"])

        with J.check("V09", "Overview and family denominators reconcile", "M3.16") as ev:
            ov = c.get("/api/v1/overview").json()["data"]
            q = ov["quality"]
            assert q["passed"] + q["failed"] + q["partial"] == q["evaluated_tasks"], q
            fams = c.get("/api/v1/families").json()["data"]
            assert sum(f["tasks"] for f in fams) == ov["scope"]["tasks"], (
                [(f["family_id"], f["tasks"]) for f in fams], ov["scope"])
            total = c.get("/api/v1/runs?limit=1").json()["meta"]["total"]
            assert total == ov["scope"]["runs"], (total, ov["scope"])
            ev.update(tasks=ov["scope"]["tasks"], runs=total, evaluated=q["evaluated_tasks"])

        with J.check("V10", "Runs keyset pagination is stable with no duplicates", "M4.08 M2.10") as ev:
            seen, cur, pages = [], None, 0
            while pages < 50:
                r = c.get("/api/v1/runs", params={"limit": 40, **({"cursor": cur} if cur else {})}).json()
                seen += [x["run_id"] for x in r["data"]]
                cur = r["meta"]["next_cursor"]
                pages += 1
                if not cur:
                    break
            assert len(seen) == len(set(seen)), "duplicate run across pages"
            assert len(seen) == r["meta"]["total"], (len(seen), r["meta"]["total"])
            ev.update(pages=pages, runs=len(seen))

        with J.check("V11", "Compare shows structural differences with association warnings", "U07 M5.04") as ev:
            rows = c.get("/api/v1/families/product_recommendation/variants").json()["data"]
            ids = [rows[0]["variant_id"], rows[1]["variant_id"]]
            r = post("/api/v1/comparisons", {"variants": ids, "family": "product_recommendation"})
            d = r.json()["data"]
            diff = d["differences"][ids[1]]
            assert diff["added_nodes"] or diff["removed_nodes"] or diff["added_edges"]
            assert any("association" in w or "causal" in w for w in d["warnings"]), d["warnings"]
            ev.update(compared=ids, warnings=len(d["warnings"]))

        with J.check("V12", "OTLP intake: JSON, split, duplicate, invalid and oversized bodies", "M1.04 M1.06 M4.04") as ev:
            tr, now = "ab" * 16, time.time_ns()
            root_span = _span(tr, "1" * 16, "invoke_agent ext", now, now + 9_000_000,
                         {"gen_ai.operation.name": "invoke_agent", "aelio.run_id": "ext-run-1",
                          "aelio.task_id": "ext-task-1", "aelio.session_id": "ext-ses-1",
                          "aelio.run.status": "completed"})
            model = _span(tr, "2" * 16, "chat m", now + 1_000_000, now + 3_000_000,
                          {"gen_ai.operation.name": "chat", "aelio.run_id": "ext-run-1",
                           "gen_ai.usage.input_tokens": 50, "gen_ai.usage.output_tokens": 9},
                          parent="1" * 16)
            tool = _span(tr, "3" * 16, "execute_tool search", now + 4_000_000, now + 6_000_000,
                         {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "search",
                          "aelio.run_id": "ext-run-1"}, parent="1" * 16)
            r1 = c.post("/v1/traces", content=json.dumps(_doc([tool])), headers={"Content-Type": "application/json"})
            r2 = c.post("/v1/traces", content=json.dumps(_doc([root_span, model])), headers={"Content-Type": "application/json"})
            assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
            r3 = c.post("/v1/traces", content=json.dumps(_doc([root_span, model])), headers={"Content-Type": "application/json"})
            assert r3.json()["aelio"]["duplicate"], r3.json()
            run = c.get("/api/v1/runs/otlp:ext-run-1").json()["data"]
            assert run["model_calls"] == 1 and run["tool_attempts"] == 1, run
            bad = c.post("/v1/traces", content=b"{not json", headers={"Content-Type": "application/json"})
            assert bad.status_code == 400, bad.status_code
            big = c.post("/v1/traces", content=b"x" * (svc.ingestor.max_body + 1), headers={"Content-Type": "application/json"})
            assert big.status_code == 413, big.status_code
            ev.update(run="otlp:ext-run-1", completeness=run["completeness"], invalid=400, oversized=413)

        with J.check("V13", "OTLP protobuf intake", "M1.09", level=OPTIONAL) as ev:
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
            from google.protobuf.json_format import ParseDict
            tr2 = "cd" * 16
            msgpb = ParseDict(_doc([_span(tr2, "4" * 16, "invoke_agent pb", now, now + 1000,
                                          {"gen_ai.operation.name": "invoke_agent",
                                           "aelio.run_id": "ext-pb-1", "aelio.run.status": "completed"})]),
                              ExportTraceServiceRequest())
            r = c.post("/v1/traces", content=msgpb.SerializeToString(), headers={"Content-Type": "application/x-protobuf"})
            assert r.status_code == 200, r.text
            assert c.get("/api/v1/runs/otlp:ext-pb-1").status_code == 200
            ev.update(run="otlp:ext-pb-1")

        with J.check("V14", "Workflow: template validates; invalid definition reports node errors", "U10 M7.01 M7.02") as ev:
            r = post("/api/v1/workflows", {"template": True, "id": "verify_wf"}, key="verify-wf")
            assert r.status_code == 201, r.text
            bad = r.json()["data"]["yaml"].replace("next: rank", "next: nowhere")
            p = c.patch("/api/v1/workflows/verify_wf", json={"yaml": bad, "expected_revision": r.json()["data"]["revision"]}, headers=H)
            assert p.status_code == 200, p.text
            v = post("/api/v1/workflows/verify_wf/validate").json()["data"]
            assert not v["valid"] and any(e["node"] == "gathered" for e in v["errors"]), v["errors"]
            w = c.get("/api/v1/workflows/verify_wf").json()["data"]
            good = w["yaml"].replace("next: nowhere", "next: rank")
            p = c.patch("/api/v1/workflows/verify_wf", json={"yaml": good, "expected_revision": w["revision"]}, headers=H)
            assert p.status_code == 200, p.text
            stale = c.patch("/api/v1/workflows/verify_wf", json={"yaml": good, "expected_revision": w["revision"]}, headers=H)
            assert stale.status_code == 409, stale.status_code
            v = post("/api/v1/workflows/verify_wf/validate").json()["data"]
            assert v["valid"], v["errors"]
            w = c.get("/api/v1/workflows/verify_wf").json()["data"]
            d = w["definition"]
            d["eligibility"] = {"all": [x for x in d["eligibility"]["all"]
                                        if x["fact"] != "budget_known"]}
            d["nodes"]["need_budget"] = {
                "type": "branch", "condition": {"fact": "budget_known", "op": "eq", "value": True},
                "on_true": d["start"], "on_false": "ask", "on_unknown": "ask"}
            d["nodes"]["ask"] = {"type": "wait_input", "fields": ["budget"],
                                 "prompt": "What is your budget?", "resume": d["start"]}
            d["start"] = "need_budget"
            p = c.patch("/api/v1/workflows/verify_wf",
                        json={"definition": d, "expected_revision": w["revision"]}, headers=H)
            assert p.status_code == 200, p.text
            v = post("/api/v1/workflows/verify_wf/validate").json()["data"]
            assert v["valid"], v["errors"]
            wf_ver = p.json()["data"]["version"]
            ev.update(invalid_errors=1, conflict=409, valid=True, clarification_node="ask",
                      version=wf_ver)

        with J.check("V15", "Holdout experiment passes the quality gate; cheap arm fails it", "U11 M6.04 M6.06") as ev:
            r = post("/api/v1/workflows/verify_wf/evaluate", {"split": "holdout"}, key="verify-eval")
            assert r.status_code == 202, r.text
            eid = r.json()["data"]["experiment"]["experiment_id"]
            _wait_job(c, r.json()["data"]["job"]["job_id"])
            e = c.get(f"/api/v1/experiments/{eid}").json()["data"]
            g = e["report"]["quality_gate"]
            assert e["status"] == "completed" and g["passed"], g
            t = e["report"]["totals"]
            assert t["candidate"]["model_calls"] < t["baseline"]["model_calls"], t
            fb = [x for x in e["report"]["cases"] if (x.get("candidate") or {}).get("fallback")]
            assert fb, "no fault scenario fell back"
            r = post("/api/v1/experiments", {"baseline": "agent:sequential", "candidate": "agent:cheap_wrong", "split": "development"}, key="verify-cheap")
            j = _wait_job(c, r.json()["data"]["job"]["job_id"])
            e2 = c.get(f"/api/v1/experiments/{r.json()['data']['experiment']['experiment_id']}").json()["data"]
            assert not e2["report"]["quality_gate"]["passed"], "cheap arm must not pass"
            md = c.get(f"/api/v1/experiments/{eid}/report?format=md")
            assert md.status_code == 200 and "FIXTURE" in md.text
            ev.update(experiment=eid, candidate_calls=t["candidate"]["model_calls"],
                      baseline_calls=t["baseline"]["model_calls"], fallbacks=len(fb),
                      cheap_reasons=e2["report"]["quality_gate"]["reasons"], job=j["status"])
            exp_id = eid

        with J.check("V16", "Activation routes eligible tasks to the workflow with fewer model calls", "U12 M7.05 M7.06") as ev:
            rv = c.get(f"/api/v1/workflows/verify_wf/activation-review?version={wf_ver}").json()["data"]
            assert rv["can_activate"], rv["problems"]
            r = post("/api/v1/workflows/verify_wf/activate", {"version": wf_ver, "percentage": 100, "experiment_id": exp_id}, key="verify-act")
            assert r.status_code == 200, r.text
            d = msg("Recommend wireless headphones under $150", new_task=True)
            assert d["mode"] == "controlled_workflow" and d["status"] == "completed", d
            assert d["model_calls"] < 3, d["model_calls"]
            run = c.get(f"/api/v1/runs/{d['run_id']}").json()["data"]
            assert run["evaluation"] == "pass", run["evaluations"]
            ev.update(run=d["run_id"], model_calls=d["model_calls"], workflow=f"{run['workflow_id']}@{run['workflow_version']}")

        with J.check("V29", "Workflow clarification waits, then resumes the same execution in a new run", "RU05 R4.01 R4.02 R4.03") as ev:
            a = msg("Recommend wireless headphones", new_task=True)
            assert a["status"] == "waiting_input" and a["mode"] == "controlled_workflow", a
            assert "budget" in (a.get("pending") or {}).get("fields", []), a.get("pending")
            b = msg("under $150", a["session_id"])
            assert b["task_id"] == a["task_id"] and b["status"] == "completed", b
            assert b["execution_id"] == a["execution_id"] and b["execution_state"] == "completed", b
            t = c.get(f"/api/v1/tasks/{a['task_id']}").json()["data"]
            x = t["executions"][0]
            assert x["state"] == "completed" and x["runs"] == 2, x
            assert x["node_states"]["ask"] == "succeeded", x["node_states"]
            assert len(t["runs"]) == 2 and t["outcome"]["result"] == "pass", t["outcome"]
            waiting = msg("Recommend wireless headphones", new_task=True)
            assert waiting["status"] == "waiting_input", waiting
            ev.update(task=a["task_id"], execution=a["execution_id"], runs=2,
                      waiting_for_restart=waiting["execution_id"])

        with J.check("V17", "Workflow fault falls back to the agent with a recorded reason", "U13 M7.10") as ev:
            d = msg("Recommend wireless headphones under $150", new_task=True, faults={"schema_change": True})
            t = c.get(f"/api/v1/tasks/{d['task_id']}").json()["data"]
            modes = [x["mode"] for x in t["runs"]]
            reasons = [x["fallback_reason"] for x in t["runs"] if x["fallback_reason"]]
            assert "fallback" in modes or reasons, (modes, d)
            assert t["outcome"]["result"] == "pass", t["outcome"]
            ev.update(modes=modes, reasons=reasons)

        with J.check("V18", "Rollback returns new tasks to the agent and is audited", "U17 M7.15") as ev:
            r = post("/api/v1/workflows/verify_wf/rollback", key="verify-rb")
            assert r.status_code == 200, r.text
            rb = r.json()["data"]
            d = msg("Recommend wireless headphones under $150", new_task=True)
            assert d["mode"] == "agent", d["mode"]
            aud = c.get("/api/v1/audit?entity_type=activation").json()["data"]
            assert any(a["action"] == "workflow.rollback" for a in aud)
            ev.update(rollback=rb["new_tasks_route"], next_mode=d["mode"])

        with J.check("V19", "Enforced prerequisite policy blocks an unchecked refund before execution", "U14 M7.07") as ev:
            p = c.get("/api/v1/policies/refund_requires_eligibility").json()["data"]
            r = post("/api/v1/policies/refund_requires_eligibility/mode", {"mode": "enforce", "expected_revision": p["revision"]})
            assert r.status_code == 200, r.text
            d = msg("refund ord_1003 now", new_task=True, skip_eligibility_check=True)
            assert d["blocked"], d
            assert not [x for x in svc.world.refunds() if x["order_id"] == "ord_1003"], \
                "a blocked refund was written"
            dec = c.get(f"/api/v1/gate-decisions?run_id={d['run_id']}").json()["data"]
            assert any(x["verdict"] == "block" and not x["executed"] for x in dec), dec
            prev = post("/api/v1/policies/refund_requires_eligibility/preview").json()["data"]
            assert "not a measured false-positive rate" in prev["note"]
            ev.update(run=d["run_id"], decisions=len(dec), preview_affected=prev["affected_calls"])

        with J.check("V20", "Uncertain refund write is never repeated", "U15 M7.12") as ev:
            d = msg("I want a refund for ord_1005", new_task=True, faults={"crash_after_refund_write": True})
            assert d["status"] in ("interrupted", "failed") and d["result"]["status"] == "uncertain", d
            d2 = msg("I want a refund for ord_1005", new_task=True)
            assert d2["result"]["status"] == "refused", d2
            n = len([x for x in svc.world.refunds() if x["order_id"] == "ord_1005"])
            assert n == 1, f"{n} refunds for ord_1005"
            ev.update(first=d["result"]["status"], retry=d2["result"]["status"], refunds=n)

        with J.check("V21", "Human evaluation supersedes the automatic one with history kept", "M3.10") as ev:
            r = post(f"/api/v1/tasks/{b['task_id']}/evaluations",
                     {"result": "fail", "reason": "reviewer disagrees", "criteria": [{"id": "objective_met", "passed": False, "critical": True, "reason": "wrong product line"}]}, key="verify-eval-h")
            assert r.status_code == 201, r.text
            t = c.get(f"/api/v1/tasks/{b['task_id']}").json()["data"]
            assert t["outcome"]["result"] == "fail" and t["outcome"]["source_type"] == "human"
            assert any(e["superseded_by"] for e in t["evaluations"])
            ev.update(task=b["task_id"], evaluations=len(t["evaluations"]))

        with J.check("V22", "Family create/edit is versioned and reassignment is audited", "M5.01 M3.02") as ev:
            r = post("/api/v1/families", {"family_id": "verify_cancel", "name": "Order cancellation", "objective": "Cancel an order on request", "rules": {"keywords": ["cancel"]}}, key="verify-fam")
            assert r.status_code == 201, r.text
            f = r.json()["data"]
            p = c.patch("/api/v1/families/verify_cancel", json={"expected_revision": f["revision"], "objective": "Cancel an unshipped order"}, headers=H)
            assert p.status_code == 200 and p.json()["data"]["version"] == 2
            stale = c.patch("/api/v1/families/verify_cancel", json={"expected_revision": f["revision"], "objective": "x"}, headers=H)
            assert stale.status_code == 409
            ext = c.get("/api/v1/runs/otlp:ext-run-1").json()["data"]["task_id"]
            r = post("/api/v1/families/verify_cancel/assignments", {"task_ids": [ext, o["task_id"]], "reason": "verify reassignment"}, key="verify-assign")
            assert r.status_code == 200, r.text
            res = r.json()["data"]
            assert res["assigned"] == [ext] and res["skipped"] == [o["task_id"]], res
            t = c.get(f"/api/v1/tasks/{ext}").json()["data"]
            assert t["family"]["family_id"] == "verify_cancel" and \
                t["family"]["method"] == "operator", t["family"]
            aud = c.get(f"/api/v1/audit?entity_type=task&entity_id={ext}").json()["data"]
            assert any(a["action"] == "family.assign" for a in aud), aud
            ev.update(family_version=2, moved=ext, kept_app_label=o["task_id"])

        with J.check("V23", "Exports are redacted and guard spreadsheet formulas", "M4.08 M4.04") as ev:
            csv = c.get("/api/v1/exports?format=csv")
            assert csv.status_code == 200 and csv.text.startswith("run_id,")
            js = c.get("/api/v1/exports?format=json").json()
            assert "redacted export" in " ".join(js["meta"]["warnings"])
            assert not any("answer_text" in json.dumps(x) for x in js["data"][:50])
            from .api import _csv_safe
            assert _csv_safe("=HYPERLINK(1)").startswith("'")
            ev.update(rows=len(js["data"]))

        with J.check("V24", "Settings are revisioned; secrets stay hidden until revealed", "M8.01") as ev:
            s = c.get("/api/v1/settings").json()["data"]
            assert s["intake.token"]["value"] is None
            k = "execution.max_model_calls"
            r = c.patch("/api/v1/settings", json={"changes": {k: 9}, "expected_revisions": {k: s[k]["revision"]}}, headers=H)
            assert r.status_code == 200, r.text
            r = c.patch("/api/v1/settings", json={"changes": {k: 10}, "expected_revisions": {k: s[k]["revision"]}}, headers=H)
            assert r.status_code == 409
            ev.update(conflict=409)

        with J.check("V25", "OTLP file import is idempotent", "M4.12 M1.04") as ev:
            body = json.dumps(_doc([_span("ef" * 16, "5" * 16, "invoke_agent imp", now, now + 1000,
                                          {"gen_ai.operation.name": "invoke_agent", "aelio.run_id": "imp-1",
                                           "aelio.run.status": "completed"})])).encode()
            r1 = c.post("/api/v1/imports", files={"file": ("t.json", body, "application/json")}, headers=H)
            assert r1.status_code == 202, r1.text
            _wait_job(c, r1.json()["data"]["job"]["job_id"])
            r2 = c.post("/api/v1/imports", files={"file": ("t.json", body, "application/json")}, headers=H)
            assert r2.json()["data"]["duplicate"], r2.json()
            ev.update(import_id=r1.json()["data"]["import_id"])

        with J.check("V26", "Connection test sends a trace through the real intake", "U18 M4.12") as ev:
            r = post("/api/v1/connections/test").json()["data"]
            assert r["committed"], r
            ev.update(run=r["run_id"])

        with J.check("V27", "Live events stream emits hello and run updates", "M4.05") as ev:
            r = c.get("/api/v1/events/poll?cursor=0").json()["data"]
            assert r["events"] and any(e["type"] == "runs.updated" for e in r["events"])
            ev.update(events=len(r["events"]))

        with J.check("V30", "Concurrent requests with one key execute once; another body is a 409", "R3.01 R3.02 R3.03 RU04") as ev:
            import threading
            body = {"text": "Where is order ORD-1002?", "new_task": True}
            barrier, out = threading.Barrier(2, timeout=10), []

            def send():
                barrier.wait()
                out.append(post("/api/v1/playground/messages", body, key="verify-dup"))
            th = [threading.Thread(target=send) for _ in range(2)]
            for x in th:
                x.start()
            for x in th:
                x.join(60)
            assert len(out) == 2 and all(r.status_code in (200, 202) for r in out), \
                [r.status_code for r in out]
            rids = {r.json()["data"].get("run_id") or r.json()["meta"].get("operation_id")
                    for r in out}
            done = [r.json()["data"] for r in out if r.status_code == 200]
            assert done and len({d["run_id"] for d in done}) == 1, rids
            sess = c.get(f"/api/v1/sessions/{done[0]['session_id']}").json()["data"]
            assert len(sess["messages"]) == 1, len(sess["messages"])
            r = post("/api/v1/playground/messages", {**body, "text": "Where is order ORD-1003?"},
                     key="verify-dup")
            assert r.status_code == 409 and r.json()["error"]["code"] == "idempotency_conflict", \
                r.text
            ev.update(run=done[0]["run_id"], responses=[r.status_code for r in out])

        with J.check("V31", "Displayed answer text that contradicts the catalog is not a pass", "R2.01 R2.02 R2.03 RU03") as ev:
            import copy

            from .demo.world import catalog_snapshot
            from .outcomes import evaluate as judge
            from .runtime import FixtureProvider
            cat = catalog_snapshot("demo_catalog_v1")
            req = {"category": "headphones", "budget": 150.0, "features": ["wireless"]}
            prods = [p for p in cat.values() if p["category"] == "headphones" and p["in_stock"]
                     and p["price"] <= 150 and "wireless" in p["features"]][:2]
            good = FixtureProvider().compose("grounded_recommendation_v2",
                                             {"request": req, "products": prods})
            ok_ev = judge(good, req, cat)
            assert ok_ev["result"] == "pass" and ok_ev["coverage"]["status"] == "verified", ok_ev
            bad = copy.deepcopy(good)
            bad["answer_text"] = "This item costs $1 and includes a free lifetime warranty."
            bad_ev = judge(bad, req, cat)
            assert bad_ev["result"] == "fail" and bad_ev["coverage"]["status"] == "failed", bad_ev
            run = c.get(f"/api/v1/runs/{d0['run_id']}").json()["data"]
            assert run["evaluation"] == "pass"
            ev.update(canonical=ok_ev["result"], tampered=bad_ev["result"],
                      renderer=ok_ev["renderer_version"])

        with J.check("V32", "Explicit zero retry is one attempt; a retry is a second recorded attempt", "R4.09 RU06") as ev:
            from .control import RunContext
            tr = svc.tracer()
            rc = RunContext(catalog=svc.catalog, tracer=tr, world=svc.world,
                            registry=svc.registry, gate=svc.gate, trace_id="9" * 32,
                            session_id="verify-retry", task_id="verify-retry",
                            run_id="demo:verify-retry", latency_scale=0)
            rc.root = tr.start("verify retry", rc.trace_id)
            svc.world.faults["search_transient"] = 1
            o0 = svc.dispatcher.dispatch(rc, "search_catalog", {"category": "headphones"},
                                         max_retries=0)
            assert not o0.ok and o0.attempts == 1, (o0.ok, o0.attempts, o0.error)
            svc.world.faults["search_transient"] = 1
            o1 = svc.dispatcher.dispatch(rc, "search_catalog", {"category": "headphones"},
                                         max_retries=1)
            assert o1.ok and o1.attempts == 2, (o1.ok, o1.attempts, o1.error)
            r0 = svc.catalog.q1("SELECT status, attempts FROM receipts WHERE receipt_id=?",
                                (o0.receipt_id,))
            assert r0["status"] == "failed" and r0["attempts"] == 1, dict(r0)
            ev.update(zero_retry_attempts=o0.attempts, one_retry_attempts=o1.attempts)

        with J.check("V33", "MCP prerequisites are task- and resource-scoped; observe forwards the inventory", "R5.02 R5.03 R5.05 RU07") as ev:
            from aelio_gate.gate import Gate
            from aelio_gate.server import StdioGateServer

            from .constraints import load_spec
            spec = ("version: 1\nconstraints:\n  - id: P-1\n    type: precedence\n"
                    "    require: verify_eligibility\n    before: issue_refund\n"
                    "    resource: order_id\n    success: {field: eligible, op: eq, value: true}\n")
            srv = StdioGateServer(Gate(load_spec(spec)), [])
            n = iter(range(100, 1000))

            def call(tool, args, task):
                return srv.on_client_message({"id": next(n), "method": "tools/call", "params": {
                    "name": tool, "arguments": args,
                    "_meta": {"aelio/session": "S", "aelio/task": task}}})

            def result(tool, args, task, res):
                mid = next(n)
                srv.on_upstream_message({"id": mid, "result": res},
                                        {mid: ("S", tool, args, task)})
            assert call("issue_refund", {"order_id": "o1"}, "T1") is not None
            result("verify_eligibility", {"order_id": "o1"}, "T1",
                   {"isError": True, "content": [{"type": "text", "text": "failed"}]})
            assert call("issue_refund", {"order_id": "o1"}, "T1") is not None
            result("verify_eligibility", {"order_id": "o1"}, "T1",
                   {"structuredContent": {"eligible": True}})
            assert call("issue_refund", {"order_id": "o1"}, "T1") is None
            assert call("issue_refund", {"order_id": "o2"}, "T1") is not None
            assert call("issue_refund", {"order_id": "o1"}, "T2") is not None
            obs = StdioGateServer(Gate(load_spec(spec)), [], observe=True)
            tools = [{"name": "verify_eligibility", "inputSchema": {"type": "object"}},
                     {"name": "issue_refund", "inputSchema": {"type": "object"}}]
            obs.on_client_message({"id": 1, "method": "tools/list",
                                   "params": {"_meta": {"aelio/session": "S"}}})
            listed = obs.on_upstream_message({"id": 1, "result": {"tools": tools,
                                                                  "nextCursor": "p2"}}, {})
            assert listed["result"] == {"tools": tools, "nextCursor": "p2"}, listed
            ev.update(same_task_resource="allow", wrong_resource="block", wrong_task="block",
                      failed_verification="block", observe_inventory="unchanged")

        with J.check("V34", "A snapshot keeps its rows when new data arrives; cursors are scope-bound", "R6.01 R6.02 R6.03 RU02") as ev:
            r = post("/api/v1/snapshots", {"view": "runs", "filters": {}}, key="verify-snap")
            assert r.status_code == 201, r.text
            sid = r.json()["data"]["snapshot_id"]
            first = c.get("/api/v1/runs", params={"snapshot": sid, "limit": 5}).json()
            before, live_before = first["meta"]["total"], c.get("/api/v1/runs?limit=1").json()["meta"]["total"]
            msg("Where is order ORD-1004?", new_task=True)
            again = c.get("/api/v1/runs", params={"snapshot": sid, "limit": 5}).json()
            assert again["meta"]["total"] == before, (again["meta"]["total"], before)
            assert [x["run_id"] for x in again["data"]] == [x["run_id"] for x in first["data"]]
            assert again["meta"].get("new_data_available"), again["meta"]
            assert c.get("/api/v1/runs?limit=1").json()["meta"]["total"] > live_before
            cur = first["meta"]["next_cursor"]
            bad = c.get("/api/v1/runs", params={"cursor": cur, "family": "order_status"})
            assert bad.status_code in (409, 422), bad.status_code
            gone = c.get("/api/v1/runs", params={"snapshot": "snp_" + "0" * 20})
            assert gone.status_code in (404, 410), gone.status_code
            ev.update(snapshot=sid, frozen_total=before, cursor_mismatch=bad.status_code)

        with J.check("V35", "OpenInference framework spans map through the platform intake", "R7.01 R7.02 RU10") as ev:
            tr3, t3 = "a1" * 16, time.time_ns()
            base = {"aelio.run_id": "oi-run-1", "aelio.task_id": "oi-task-1"}
            spans = [
                _span(tr3, "a" * 16, "AgentExecutor", t3, t3 + 9_000_000,
                      {**base, "openinference.span.kind": "AGENT"}),
                _span(tr3, "b" * 16, "ChatOpenAI", t3 + 1_000_000, t3 + 3_000_000,
                      {**base, "openinference.span.kind": "LLM", "llm.model_name": "gpt-x",
                       "llm.token_count.prompt": 40, "llm.token_count.completion": 7},
                      parent="a" * 16),
                _span(tr3, "c" * 16, "search", t3 + 4_000_000, t3 + 5_000_000,
                      {**base, "openinference.span.kind": "TOOL", "tool.name": "search"},
                      parent="a" * 16)]
            docj = {"resourceSpans": [{"resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "langchain-app"}}]},
                "scopeSpans": [{"scope": {"name": "openinference.instrumentation.langchain"},
                                "spans": spans}]}]}
            r = c.post("/v1/traces", content=json.dumps(docj),
                       headers={"Content-Type": "application/json"})
            assert r.status_code == 200, r.text
            run = c.get("/api/v1/runs/otlp:oi-run-1").json()["data"]
            assert run["model_calls"] == 1 and run["tool_attempts"] == 1, run
            assert any("openinference" in a for a in run.get("adapters") or []), run.get("adapters")
            ev.update(run="otlp:oi-run-1", adapters=run.get("adapters"))

        with J.check("V36", "Content search indexes only on request; semantic search is never a page load", "R7.05 R7.06 RU10") as ev:
            b = c.get("/api/v1/search/backends").json()["data"]
            assert b["lexical"]["available"], b
            assert b["semantic"]["available"] or b["semantic"].get("reason"), b
            pre = c.get("/api/v1/search", params={"q": "headphones"}).json()
            r = post("/api/v1/search/indexes", {"backend": "lexical"}, key="verify-idx")
            assert r.status_code == 202, r.text
            j = _wait_job(c, r.json()["data"]["job"]["job_id"])
            assert j["status"] == "succeeded", j
            hits = c.get("/api/v1/search", params={"q": "headphones"}).json()
            assert hits["data"], hits["meta"]
            assert all(h["provenance"]["run_revision"] is not None for h in hits["data"])
            sem = c.get("/api/v1/search", params={"q": "headphones", "backend": "semantic"})
            assert sem.status_code == 405, sem.status_code
            ev.update(before_index=pre["meta"].get("state"), hits=len(hits["data"]),
                      semantic_get=sem.status_code)

        with J.check("V37", "Variants use versioned execution identity with explicit resolution status", "R1.01 R1.02 R1.03 RU01") as ev:
            rows = c.get("/api/v1/families/product_recommendation/variants").json()["data"]
            assert rows and all(v["variant_id"].startswith("exv3") for v in rows), \
                [v["variant_id"] for v in rows][:3]
            runs = c.get("/api/v1/runs", params={"limit": 100}).json()["data"]
            st = {x["identity_status"] for x in runs}
            assert st <= {"resolved", "unresolved"} and "resolved" in st, st
            run = c.get(f"/api/v1/runs/{d0['run_id']}").json()["data"]
            assert run["identity_status"] == "resolved" and \
                run["exec_variant"].startswith("exv3_"), (run["identity_status"], run["exec_variant"])
            ev.update(variants=len(rows), statuses=sorted(st), run_variant=run["exec_variant"])

        totals = {"runs": c.get("/api/v1/runs?limit=1").json()["meta"]["total"],
                  "revision": c.get("/api/v1/config").json()["data"]["revision"]}

    if include_restart:
        with J.check("V28", "Restart preserves history; nothing is reseeded or duplicated", "U16 M4.13 M8.06") as ev:
            app2 = create_app(root, demo=True, latency_scale=0.0, kind="acceptance")
            with TestClient(app2) as c2:
                n = c2.get("/api/v1/runs?limit=1").json()["meta"]["total"]
                assert n == totals["runs"], (n, totals["runs"])
                rec = app2.state.svc.recovery
                d = c2.get("/api/v1/diagnostics").json()["data"]
                assert d["failed_batches"] == 0
                assert waiting, "no waiting clarification was created before restart (V29)"
                h2 = {"X-Aelio-CSRF": c2.get("/api/v1/config").json()["data"]["csrf_token"]}
                r = c2.post("/api/v1/playground/messages", headers=h2, json={
                    "text": "under $150", "session_id": waiting["session_id"]})
                assert r.status_code == 200, r.text
                a = r.json()["data"]
                assert a["task_id"] == waiting["task_id"] and a["status"] == "completed", a
                assert a["execution_id"] == waiting["execution_id"], a
                x = c2.get(f"/api/v1/tasks/{a['task_id']}").json()["data"]["executions"][0]
                assert x["state"] == "completed" and x["runs"] == 2, x
            ev.update(runs_before=totals["runs"], runs_after=n, recovery=rec["ingest"],
                      resumed_after_restart=a["execution_id"])

    passed = [x for x in J.checks if x["status"] == "pass"]
    mand_fail = [x for x in J.checks if x["status"] != "pass" and x["level"] == MANDATORY]
    verdict = evaluate(J.checks)
    report = {"tool": "aelio verify", "version": __version__,
              "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "workspace": root, "provider_mode": "fixture",
              "evidence_label": "fixture: deterministic model, simulated usage, cost and timing",
              "duration_s": round(time.time() - t_start, 1),
              "summary": {"checks": len(J.checks), "passed": len(passed),
                          "failed_mandatory": len(mand_fail),
                          "failed_optional": sum(1 for x in J.checks if x["status"] != "pass"
                                                 and x["level"] == OPTIONAL)},
              "required": list(REQUIRED), "missing": verdict["missing"],
              "unknown": verdict["unknown"], "restart_included": include_restart,
              "scope": SCOPE, "status": verdict["status"], "checks": J.checks}
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)) or ".", exist_ok=True)
        with open(report_path, "w") as f:
            json.dump(report, f, indent=2, default=str)
        md = os.path.splitext(report_path)[0] + ".md"
        with open(md, "w") as f:
            f.write(markdown(report))
        report["markdown"] = md
    return report


def markdown(rep: dict) -> str:
    s = rep["summary"]
    lines = [f"# Aelio acceptance report — {rep['status'].upper()}", "",
             f"- Scope: {rep.get('scope', '')}",
             f"- Missing required checks: {', '.join(rep.get('missing') or []) or 'none'}",
             f"- Generated {rep['generated_at']} by `aelio verify` {rep['version']}",
             f"- Workspace: `{rep['workspace']}`", f"- Evidence: {rep['evidence_label']}",
             f"- {s['passed']} of {s['checks']} checks passed; mandatory failures: "
             f"{s['failed_mandatory']}; optional failures: {s['failed_optional']}",
             f"- Duration: {rep['duration_s']} s", "",
             "| Check | Level | Result | Checklist | Title | Evidence / error |",
             "|---|---|---|---|---|---|"]
    for c in rep["checks"]:
        det = c.get("error") or json.dumps(c["evidence"], default=str)[:180]
        lines.append(f"| {c['id']} | {c['level']} | {c['status'].upper()} | {c['refs']} | "
                     f"{c['title']} | {det.replace('|', '/')} |")
    return "\n".join(lines) + "\n"
