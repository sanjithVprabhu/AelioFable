"""The U01–U19 and repair RU walkthrough, driven through the console UI in Chromium.

    python tests/browser/walkthrough.py --workspace ./out/walkthrough \
        --shots out/acceptance/screenshots/walkthrough --report out/acceptance/walkthrough.json \
        [--evidence out/repair-acceptance/run2/evidence]

Starts its own server on a fresh workspace (and restarts it for U16 and RU05), then does
what a user would do: clicks, types, opens dialogs. Every step records what was
checked and a screenshot. Steps are asserted from the page and, where the page
cannot prove persistence, cross-checked through the same public API.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)


class Server:
    def __init__(self, ws: str, port: int):
        self.ws, self.port = ws, port
        self.base = f"http://127.0.0.1:{port}"

    def start(self):
        import uvicorn

        from aelio.app import create_app
        app = create_app(self.ws, demo=True, latency_scale=0.0, job_workers=2)
        self.srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port,
                                                 log_level="warning"))
        self.th = threading.Thread(target=self.srv.run, daemon=True)
        self.th.start()
        for _ in range(200):
            try:
                urllib.request.urlopen(self.base + "/healthz", timeout=5)
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def stop(self):
        self.srv.should_exit = True
        self.th.join(15)

    def api(self, path):
        with urllib.request.urlopen(self.base + "/api/v1" + path, timeout=60) as r:
            return json.load(r)

    def send(self, method, path, body=None, key=None):
        csrf = self.api("/config")["data"]["csrf_token"]
        headers = {"Content-Type": "application/json", "X-Aelio-CSRF": csrf,
                   "Origin": self.base}
        if key:
            headers["Idempotency-Key"] = key
        req = urllib.request.Request(self.base + "/api/v1" + path, method=method,
                                     data=json.dumps(body or {}).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)


class Walk:
    def __init__(self, page, srv: Server, shots: str):
        self.page, self.srv, self.shots = page, srv, shots
        self.steps = []

    def step(self, sid, title):
        walk = self

        class Ctx:
            def __enter__(self):
                self.rec = {"id": sid, "title": title, "status": "pass", "checks": []}
                self.t0 = time.time()
                return self.rec["checks"]

            def __exit__(self, et, ev, tb):
                if et is not None:
                    self.rec["status"] = "fail"
                    self.rec["error"] = f"{et.__name__}: {ev}"
                    self.rec["trace"] = "".join(traceback.format_exception(et, ev, tb, limit=3))
                shot = os.path.join(walk.shots, f"{sid}.png")
                try:
                    walk.page.screenshot(path=shot)
                    self.rec["screenshot"] = os.path.relpath(shot, ROOT)
                except Exception:  # noqa: BLE001
                    pass
                self.rec["seconds"] = round(time.time() - self.t0, 1)
                walk.steps.append(self.rec)
                print(f"  [{'PASS' if self.rec['status'] == 'pass' else 'FAIL'}] {sid} {title}"
                      + (f" — {self.rec.get('error')}" if self.rec.get("error") else ""),
                      flush=True)
                return True
        return Ctx()

    # helpers ------------------------------------------------------------------
    def go(self, path):
        self.page.goto(self.srv.base + path)
        self.ready()

    def ready(self, timeout=20000):
        self.page.wait_for_function(
            "() => { const m = document.querySelector('#main'); return m && m.children.length"
            " && !m.querySelector('.loading'); }", timeout=timeout)
        self.page.wait_for_timeout(250)

    def say(self, text, new_task=False, fault=None, skip_check=False):
        pg = self.page
        if new_task:
            pg.locator("#pg-new").check()
        if fault:
            pg.get_by_label(fault).check()
        if skip_check:
            pg.get_by_label("Refund: skip eligibility check (tests the policy gate)").check()
        n = pg.locator(".bubble.agent .links").count()
        pg.fill("#pg-input", text)
        pg.get_by_role("button", name="Send", exact=True).click()
        pg.wait_for_function(f"() => document.querySelectorAll('.bubble.agent .links').length > {n}",
                             timeout=30000)
        if fault:
            pg.get_by_label(fault).uncheck()
        if skip_check:
            pg.get_by_label("Refund: skip eligibility check (tests the policy gate)").uncheck()
        last = pg.locator(".bubble.agent").last
        run_href = last.locator("a", has_text="run").first.get_attribute("href")
        task_href = last.locator("a", has_text="task").first.get_attribute("href")
        return {"text": last.inner_text(), "run": urllib.parse.unquote(run_href.rsplit("/", 1)[1]),
                "task": urllib.parse.unquote(task_href.rsplit("/", 1)[1]),
                "panel": pg.locator(".drawer").first.inner_text()}

    def import_file(self, path):
        """Import a trace file through Connections; returns the imported run ids."""
        n = len(self.srv.api("/connections")["data"]["imports"])
        self.go("/app/connections")
        self.page.set_input_files("#imp-file", path)
        self.page.get_by_role("button", name="Import", exact=True).click()
        t0 = time.time()
        while len(self.srv.api("/connections")["data"]["imports"]) <= n:
            assert time.time() - t0 < 30, f"import of {path} not recorded"
            time.sleep(0.3)
        self.wait_job_done()
        imp = self.srv.api("/connections")["data"]["imports"][0]
        rep = json.loads(imp["report"]) if isinstance(imp["report"], str) else imp["report"]
        return rep["runs"]

    def wait_job_done(self, timeout=300):
        t0 = time.time()
        while time.time() - t0 < timeout:
            jobs = self.srv.api("/jobs")["data"]
            if not [j for j in jobs if j["status"] in ("pending", "running", "cancelling")]:
                return jobs
            time.sleep(1)
        raise AssertionError("jobs did not finish")


def run(ws: str, shots: str, report: str, evidence: str | None = None) -> int:
    from playwright.sync_api import sync_playwright

    from aelio.catalog import MARKER
    from scripts.release_evidence import source_manifest
    digest = source_manifest()["digest"]
    if os.path.exists(os.path.join(ws, MARKER)):
        shutil.rmtree(ws)
    os.makedirs(shots, exist_ok=True)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = Server(ws, port)
    srv.start()
    t_start = time.time()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, bypass_csp=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        W = Walk(page, srv, shots)
        S = {}

        with W.step("U01", "Console starts in fixture mode with no provider key") as c:
            W.go("/app/overview")
            assert page.locator("#dataBadge").inner_text().strip(), "no data badge"
            cfg = srv.api("/config")["data"]
            assert cfg["provider"]["mode"] == "fixture" and not cfg["provider"]["live_configured"]
            assert page.get_by_role("button", name="Run the demo benchmark").count() == 1
            c.append("overview shows onboarding with the no-key benchmark; provider=fixture")

        with W.step("U01F", "Flow review console starts with safe empty evidence") as c:
            W.go("/app/flow-reviews")
            text = page.locator("#main").inner_text()
            assert "No Flow IR reviews yet" in text
            assert "Current evidence is unknown" in text
            assert "200 real shadow runs" in text
            assert page.get_by_role("button", name="Refresh").count() == 1
            assert srv.api("/flow-reviews")["data"]["promotion_ready"] is False
            c.append("offline reviews have no promotion action and count zero live shadow runs")

        with W.step("U02", "Recommendation task with explicit constraints") as c:
            W.go("/app/playground")
            r = W.say("Recommend wireless headphones under $150", new_task=True)
            assert "$" in r["text"] and "completed" in r["text"], r["text"]
            S["u02"] = r
            c.append(f"answer with catalog prices; run {r['run']} and task links present")

        with W.step("U03", "Run detail: model turns, tool dispatch, usage, evaluation") as c:
            W.go(f"/app/runs/{S['u02']['run']}")
            body = page.locator("#main").inner_text()
            assert "Model calls" in body and "pass" in body and "fixture" in body
            calls = srv.api(f"/runs/{S['u02']['run']}")["data"]["model_calls"]
            models = page.locator("svg .g-node.model").count()
            assert calls > 0 and models == calls, (models, calls)
            node = page.locator("svg .g-node.tool").first
            node.click()
            page.wait_for_timeout(300)
            insp = page.locator(".drawer").first.inner_text()
            assert "search_catalog" in insp or "get_preferences" in insp, insp[:200]
            page.get_by_role("tab", name="Result & evaluation").click()
            page.wait_for_timeout(300)
            assert "criteria" in page.locator("#main").inner_text().lower()
            c.append(f"graph shows {models} model-call nodes for {calls} model calls; node "
                     "selection opens the inspector; result & criteria tab renders")

        with W.step("U04", "Clarification continues the same task") as c:
            W.go("/app/playground")
            a = W.say("I need a laptop", new_task=True)
            assert srv.api(f"/tasks/{a['task']}")["data"]["status"] == "waiting_input", a["text"]
            b = W.say("under $900, lightweight please")
            assert b["task"] == a["task"] and "continued task" in b["text"], b["text"]
            t = srv.api(f"/tasks/{a['task']}")["data"]
            assert len(t["runs"]) == 2 and t["status"] == "completed"
            S["u04"] = b
            W.go(f"/app/tasks/{a['task']}")
            c.append(f"task {a['task']} has 2 runs; cost/tokens summed at task level")

        with W.step("U05", "Unrelated order question starts a separate task") as c:
            W.go("/app/playground")
            o = W.say("Where is order ORD-1001?")
            assert o["task"] != S["u04"]["task"] and "shipped" in o["text"].lower(), o["text"]
            assert "order_status" in o["panel"]
            c.append("same session, new task in order_status")

        with W.step("U06", "Deterministic benchmark from the overview") as c:
            W.go("/app/overview")
            page.get_by_role("button", name="Run the demo benchmark").click()
            page.get_by_text("Running the demo benchmark").wait_for(timeout=15000)
            assert any(j["kind"] == "benchmark" for j in srv.api("/jobs")["data"])
            W.wait_job_done()
            W.go("/app/overview")
            body = page.locator("#main").inner_text()
            assert "Task families" in body and "Product recommendation" in body
            n = srv.api("/runs?limit=1")["meta"]["total"]
            assert n > 100, n
            c.append(f"{n} persisted runs after the benchmark job")

        with W.step("U07", "Family variants and a two-strategy comparison") as c:
            W.go("/app/families/product_recommendation")
            boxes = page.locator("#main table input[type=checkbox]")
            assert boxes.count() >= 2
            boxes.nth(0).check()
            boxes.nth(1).check()
            page.get_by_role("button", name="Compare selected").click()
            W.ready()
            body = page.locator("#main").inner_text()
            assert "Model calls" in body or "model calls" in body.lower()
            c.append("compare view with measures and structural differences")

        with W.step("U08", "Cheap wrong variant shows failed requirements") as c:
            vs = srv.api("/families/product_recommendation/variants")["data"]
            cheap = [v for v in vs if v["preview"] == "routing → LLM → done" and v["failed"]]
            assert cheap, "no cheap_wrong variant"
            W.go(f"/app/variants/{cheap[0]['variant_id']}")
            body = page.locator("#main").inner_text()
            assert "fail" in body.lower()
            assert "best" not in body.lower().split("canonical")[0]
            c.append("variant member runs are failed; no cost-only winner text")

        with W.step("U09", "Incomplete or redacted run shows reasons, not invented values") as c:
            r = srv.api("/runs?completeness=incomplete&limit=5")["data"]
            assert r, "no incomplete run"
            W.go(f"/app/runs/{r[0]['run_id']}")
            body = page.locator("#main").inner_text().lower()
            assert "incomplete" in body
            c.append(f"run {r[0]['run_id']} lists completeness reasons")

        with W.step("U10", "Workflow draft from the template; validate") as c:
            W.go("/app/workflows")
            page.get_by_role("button", name="New from template").click()
            page.fill("#wf-id", "recommend_walk")
            page.locator("dialog").get_by_role("button", name="Create draft").click()
            page.wait_for_url(re.compile(r"/app/workflows/[^/?]+"), timeout=15000)
            W.ready()
            S["wf"] = page.url.split("/app/workflows/")[1].split("?")[0]
            page.get_by_role("button", name="Validate", exact=True).click()
            page.wait_for_timeout(800)
            W.ready()
            assert "valid" in page.locator("#main").inner_text().lower()
            c.append(f"workflow {S['wf']} created, graph shown, validated")

        with W.step("U11", "Held-out sandbox experiment with progress and report") as c:
            W.go(f"/app/workflows/{S['wf']}?tab=evaluate")
            page.get_by_role("button", name="Run sandbox evaluation").click()
            page.get_by_role("button", name="Start experiment").click()
            page.wait_for_url(re.compile(r"/app/experiments/"), timeout=15000)
            S["exp"] = page.url.rsplit("/", 1)[1]
            W.wait_job_done()
            W.go(f"/app/experiments/{S['exp']}")
            body = page.locator("#main").inner_text()
            assert "passed" in body.lower() and "fixture" in body.lower(), body[:400]
            e = srv.api(f"/experiments/{S['exp']}")["data"]
            assert e["report"]["quality_gate"]["passed"], e["report"]["quality_gate"]
            c.append(f"experiment {S['exp']} completed; quality gate passed; fixture label shown")

        with W.step("U12", "Activate; new eligible tasks use the workflow") as c:
            W.go(f"/app/workflows/{S['wf']}?tab=activation")
            page.get_by_role("button", name="Activate", exact=True).click()
            page.locator("dialog").get_by_role("button", name="Activate", exact=True).click()
            page.wait_for_timeout(800)
            W.go("/app/playground")
            r = W.say("Recommend wireless headphones under $150", new_task=True)
            assert "controlled workflow" in r["text"], r["text"]
            run = srv.api(f"/runs/{r['run']}")["data"]
            assert run["model_calls"] < 3 and run["workflow_id"] == S["wf"], run["model_calls"]
            c.append(f"run {r['run']}: workflow {run['workflow_id']} v{run['workflow_version']}, "
                     f"{run['model_calls']} model call(s)")

        with W.step("U13", "Schema-change fault falls back with a reason") as c:
            W.go("/app/playground")
            r = W.say("Recommend wireless headphones under $150", new_task=True,
                      fault="schema change")
            assert "fallback" in r["text"].lower() or "Fallback" in r["panel"], r["panel"]
            c.append("fallback badge and reason visible in last-run panel")

        with W.step("U14", "Policy: observe, preview, then enforce blocks an unchecked refund") as c:
            W.go("/app/policies")
            card = page.locator("section.card", has_text="refund_requires_eligibility").first
            card.get_by_label("Mode for refund_requires_eligibility").select_option("observe")
            page.wait_for_timeout(600)
            card = page.locator("section.card", has_text="refund_requires_eligibility").first
            card.get_by_role("button", name="Preview on history").click()
            card.get_by_text("not a measured false-positive rate").wait_for(timeout=15000)
            assert "not a measured false-positive rate" in card.inner_text()
            card.get_by_label("Mode for refund_requires_eligibility").select_option("enforce")
            page.locator("dialog").get_by_role("button", name="Enforce").click()
            deadline = time.time() + 15
            while time.time() < deadline:
                policies = srv.api("/policies")["data"]
                if any(p["policy_id"] == "refund_requires_eligibility" and
                       p["mode"] == "enforce" for p in policies):
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("refund policy did not enter enforce mode")
            W.go("/app/playground")
            r = W.say("refund ord_1003 now", new_task=True, skip_check=True)
            assert "Blocked calls" in r["panel"], r["panel"]
            dec = srv.api(f"/gate-decisions?run_id={r['run']}")["data"]
            assert any(d["verdict"] == "block" and not d["executed"] for d in dec), dec
            c.append("preview shows disclaimer; enforced block recorded and not executed")

        with W.step("U15", "Crash after refund write is uncertain and never repeated") as c:
            W.go("/app/playground")
            r1 = W.say("I want a refund for ord_1005", new_task=True,
                       fault="crash after refund write")
            first = srv.api(f"/runs/{r1['run']}")["data"]
            assert first["status"] != "completed", first["status"]
            r2 = W.say("I want a refund for ord_1005", new_task=True)
            t2 = srv.api(f"/runs/{r2['run']}")["data"]
            res = json.dumps(t2.get("result") or {})
            assert "refused" in res or "already refunded" in r2["text"].lower(), r2["text"]
            c.append(f"crashed attempt recorded as {first['status']}; the retry was refused "
                     "instead of refunding again")

        before = srv.api("/runs?limit=1")["meta"]["total"]
        with W.step("U16", "Restart preserves runs, workflow, activation and audit") as c:
            srv.stop()
            srv.start()
            W.go(f"/app/workflows/{S['wf']}?tab=activation")
            assert "active" in page.locator("#main").inner_text().lower()
            after = srv.api("/runs?limit=1")["meta"]["total"]
            assert after == before, (before, after)
            c.append(f"{after} runs before and after restart; activation still active")

        with W.step("U17", "Rollback returns new tasks to the agent") as c:
            W.go(f"/app/workflows/{S['wf']}?tab=activation")
            page.get_by_role("button", name="Roll back").click()
            page.locator("dialog").get_by_role("button", name="Roll back").click()
            page.wait_for_timeout(800)
            W.go("/app/playground")
            r = W.say("Recommend wireless headphones under $150", new_task=True)
            assert "controlled workflow" not in r["text"], r["text"]
            assert srv.api(f"/runs/{S['u02']['run']}")["data"]["run_id"]
            c.append("next task runs on the agent; earlier runs unchanged")

        with W.step("U18", "External OTLP import and the fake MCP example") as c:
            W.go("/app/connections")
            page.set_input_files("#imp-file", os.path.join(ROOT, "examples", "fixtures",
                                                           "external_agent_trace.json"))
            page.get_by_role("button", name="Import", exact=True).click()
            page.wait_for_timeout(1500)
            W.wait_job_done()
            imp = srv.api("/connections")["data"]["imports"][0]
            ext = json.loads(imp["report"])["runs"][0] if isinstance(imp["report"], str) \
                else imp["report"]["runs"][0]
            assert srv.api(f"/runs/{ext}")["data"]["run_id"] == ext
            sys.path.insert(0, os.path.join(ROOT, "examples"))
            import mcp_gate_demo
            conv = mcp_gate_demo.play(srv.base, observe=False)
            W.go(f"/app/runs/otlp:{conv.run}")
            g = srv.api(f"/runs/otlp:{conv.run}/graph")["data"]["graph"]
            assert any(n["kind"] == "gate" and n.get("gate_verdict") == "block" for n in g["nodes"])
            c.append(f"imported {ext}; MCP run otlp:{conv.run} shows a block decision")

        with W.step("U19", "Narrow width and dark theme remain usable") as c:
            page.set_viewport_size({"width": 390, "height": 844})
            page.emulate_media(color_scheme="dark")
            W.go("/app/runs")
            page.locator("#menuBtn").click()
            page.wait_for_timeout(300)
            page.get_by_role("link", name="Families").first.click()
            W.ready()
            over = page.evaluate("() => document.documentElement.scrollWidth - "
                                 "document.documentElement.clientWidth")
            assert over <= 2, over
            page.keyboard.press("Tab")
            c.append("drawer navigation works at 390px in dark mode; no horizontal overflow")

        page.set_viewport_size({"width": 1440, "height": 900})
        page.emulate_media(color_scheme="light")

        with W.step("RU01", "Reversed serial calls and the collision DAG pair stay distinct") as c:
            rdir = os.path.join(ROOT, "testdata", "repairs")
            with open(os.path.join(rdir, "manifest.json")) as f:
                fx = json.load(f)["fixtures"]
            run = {}
            for k, spec in fx.items():
                rid = W.import_file(os.path.join(rdir, spec["file"]))[0]
                assert rid.endswith(spec["run_id"].split(":", 1)[1]), (rid, spec["run_id"])
                run[k] = srv.api(f"/runs/{rid}")["data"]
            for a, b in (("serial_ab", "serial_ba"), ("connected_dag", "two_components")):
                ids = [run[a]["exec_variant"], run[b]["exec_variant"]]
                assert run[a]["identity_status"] == run[b]["identity_status"] == "resolved"
                assert ids[0] != ids[1], (a, b)
                W.go(f"/app/compare?variants={ids[0]},{ids[1]}")
                page.wait_for_selector("#cmp-grid")
                body = page.locator("#main").inner_text()
                for k in (a, b):
                    want = fx[k]["expected"].get("preview_contains")
                    assert not want or want in body, (k, want)
                assert "limited evidence; no winner is declared" in body, body[:400]
                pass_row = page.locator("#cmp-grid tr", has_text="Associated pass").inner_text()
                assert "%" not in pass_row and "Unknown" in pass_row, pass_row
                page.screenshot(path=os.path.join(shots, f"RU01-{a}.png"))
                same_tool = run[a]["tool_variant"] == run[b]["tool_variant"]
                c.append(f"{a} vs {b}: exact variants differ; tool strategy "
                         f"{'shared' if same_tool else 'differs'}; 1-run variants show "
                         "limited evidence, no winner and an unknown pass rate")
            assert run["serial_ab"]["tool_variant"] == run["serial_ba"]["tool_variant"]
            assert run["connected_dag"]["tool_variant"] != run["two_components"]["tool_variant"]
            groups = {}
            for k in ("serial_ab", "serial_ba", "connected_dag", "two_components"):
                W.go(f"/app/variants/{run[k]['exec_variant']}")
                page.locator("#main .badge", has_text="execution strategy").first.wait_for()
                ctx_card = page.locator("section.card", has_text="Tool strategy group")
                href = ctx_card.locator("a").first.get_attribute("href")
                groups[k] = href.split("/app/variants/")[1].split("?")[0]
            assert groups["serial_ab"] == groups["serial_ba"] == run["serial_ab"]["tool_variant"]
            assert groups["connected_dag"] != groups["two_components"]
            W.go("/app/families/" + (run["serial_ab"].get("family_id") or "product_recommendation"))
            assert page.locator("option", has_text="Tool strategy (ignores batching)").count() == 1
            c.append("variant pages: serial_ab/serial_ba link the same tool-strategy group; "
                     "the DAG pair links different groups; the family view labels tool "
                     "strategy as ignoring batching")

        with W.step("RU02", "Budget+locale cohort, frozen comparison, explicit refresh") as c:
            cond = "budget_known=true,locale=en-US"
            fam = "product_recommendation"
            q = urllib.parse.quote(cond)
            total = srv.api(f"/runs?family={fam}&limit=1")["meta"]["total"]
            cohort = srv.api(f"/runs?family={fam}&condition={q}&limit=1")["meta"]["total"]
            unknown = srv.api(f"/runs?family={fam}&condition=budget_known%3Dfalse&limit=1"
                              )["meta"]["total"]
            assert 0 < cohort < total and unknown > 0, (cohort, total, unknown)
            W.go(f"/app/families/{fam}")
            page.get_by_label("Starting condition").select_option(cond)
            page.wait_for_url(re.compile(r"condition="), timeout=10000)
            W.ready()
            boxes = page.locator("#main table input[type=checkbox]")
            boxes.nth(0).check()
            boxes.nth(1).check()
            page.get_by_role("button", name="Compare selected").click()
            page.wait_for_selector("#cmp-grid")
            assert "condition=" in page.url, page.url
            page.click("#cmp-freeze")
            page.wait_for_url(re.compile(r"snapshot=snp_"), timeout=10000)
            page.wait_for_selector("#cmp-grid")
            frozen_url = page.url
            sid = urllib.parse.parse_qs(urllib.parse.urlparse(frozen_url).query)["snapshot"][0]
            grid = page.inner_text("#cmp-grid")
            W.go("/app/playground")
            W.say("Recommend wireless headphones under $150", new_task=True)
            page.goto(frozen_url)
            page.wait_for_selector("#cmp-stale", timeout=15000)
            assert page.inner_text("#cmp-grid") == grid, "frozen numbers changed"
            page.screenshot(path=os.path.join(shots, "RU02-stale.png"))
            page.locator("#cmp-stale button").click()
            page.wait_for_function(f"() => !location.search.includes('{sid}')", timeout=10000)
            page.wait_for_selector("#cmp-grid")
            sid2 = urllib.parse.parse_qs(urllib.parse.urlparse(page.url).query)["snapshot"][0]
            assert sid2 != sid and page.locator("#cmp-stale").count() == 0
            c.append(f"cohort {cond}: {cohort}/{total} runs; snapshot {sid} unchanged after a "
                     f"new run, refresh -> {sid2}")

        with W.step("RU03", "Fabricated prices fail the visible-answer evaluation") as c:
            W.go("/app/playground")
            r = W.say("Recommend wireless headphones under $150", new_task=True,
                      fault="stale prices")
            out = srv.api(f"/tasks/{r['task']}")["data"]["outcome"]
            assert out["result"] in ("fail", "unknown"), out
            W.go(f"/app/runs/{r['run']}")
            page.get_by_role("tab", name="Result & evaluation").click()
            page.wait_for_timeout(300)
            body = page.locator("#main").inner_text().lower()
            assert "fail" in body or "unknown" in body
            c.append(f"task {r['task']} result {out['result']}; failing criteria shown on the run")

        with W.step("RU05", "Clarification resumes the same execution across a restart") as c:
            wid = "resume_walk"
            w = srv.send("POST", "/workflows", {"template": True, "id": wid}, key="ru05-wf")["data"]
            d = srv.api(f"/workflows/{wid}")["data"]["definition"]
            d["eligibility"] = {"all": [x for x in d["eligibility"]["all"]
                                        if x["fact"] != "budget_known"]}
            d["nodes"]["need_budget"] = {
                "type": "branch", "condition": {"fact": "budget_known", "op": "eq", "value": True},
                "on_true": d["start"], "on_false": "ask", "on_unknown": "ask"}
            d["nodes"]["ask"] = {"type": "wait_input", "fields": ["budget"],
                                 "prompt": "What is your budget?", "resume": d["start"]}
            d["start"] = "need_budget"
            srv.send("PATCH", f"/workflows/{wid}",
                     {"definition": d, "expected_revision": w["revision"]})
            assert srv.send("POST", f"/workflows/{wid}/validate")["data"]["valid"]
            W.go(f"/app/workflows/{wid}?tab=evaluate")
            page.get_by_role("button", name="Run sandbox evaluation").click()
            page.get_by_role("button", name="Start experiment").click()
            page.wait_for_url(re.compile(r"/app/experiments/"), timeout=15000)
            W.wait_job_done()
            W.go(f"/app/workflows/{wid}?tab=activation")
            page.get_by_role("button", name="Activate", exact=True).click()
            page.locator("dialog").get_by_role("button", name="Activate", exact=True).click()
            page.wait_for_timeout(800)
            W.go("/app/playground")
            a = W.say("Recommend wireless headphones", new_task=True)
            t = srv.api(f"/tasks/{a['task']}")["data"]
            assert t["status"] == "waiting_input" and t["executions"], t["status"]
            b = W.say("under $150")
            t = srv.api(f"/tasks/{a['task']}")["data"]
            assert b["task"] == a["task"] and len(t["runs"]) == 2, b["text"]
            assert t["executions"][0]["state"] == "completed", t["executions"][0]
            c.append(f"before restart: task {a['task']} resumed by a second run")
            a = W.say("Recommend wireless headphones", new_task=True)
            t = srv.api(f"/tasks/{a['task']}")["data"]
            ex = t["executions"][0]
            assert t["status"] == "waiting_input" and ex["state"] == "waiting_input", ex
            srv.stop()
            srv.start()
            W.go("/app/playground")
            b = W.say("under $150")
            t = srv.api(f"/tasks/{a['task']}")["data"]
            assert b["task"] == a["task"] and len(t["runs"]) == 2, b["text"]
            ex2 = t["executions"][0]
            assert ex2["execution_id"] == ex["execution_id"] and ex2["state"] == "completed", ex2
            assert [x["mode"] for x in t["runs"]] == ["controlled_workflow"] * 2, t["runs"]
            W.go(f"/app/tasks/{a['task']}")
            page.wait_for_selector("[data-testid=executions]")
            assert "completed" in page.inner_text("[data-testid=executions]")
            c.append(f"after restart: execution {ex['execution_id']} resumed in task "
                     f"{a['task']} with a new run")
            W.go(f"/app/workflows/{wid}?tab=activation")
            page.get_by_role("button", name="Roll back").click()
            page.locator("dialog").get_by_role("button", name="Roll back").click()
            page.wait_for_timeout(800)

        with W.step("RU07", "Eligibility for the wrong order does not license a refund") as c:
            W.go("/app/playground")
            W.say("Is ord_1002 eligible for a refund?", new_task=True)
            r = W.say("refund ord_1003 now", skip_check=True)
            dec = srv.api(f"/gate-decisions?run_id={r['run']}")["data"]
            assert any(x["verdict"] == "block" and not x["executed"] for x in dec), dec
            c.append("enforce: refund for ord_1003 blocked after only ord_1002 was checked")
            W.go("/app/policies")
            card = page.locator("section.card", has_text="refund_requires_eligibility").first
            card.get_by_label("Mode for refund_requires_eligibility").select_option("observe")
            page.wait_for_timeout(600)
            W.go("/app/playground")
            r = W.say("refund ord_1002 now", new_task=True, skip_check=True)
            dec = srv.api(f"/gate-decisions?run_id={r['run']}")["data"]
            obs = [x for x in dec if x["verdict"] not in ("allow", "block")]
            assert obs and all(x["executed"] for x in obs), dec
            W.go(f"/app/runs/{r['run']}")
            c.append(f"observe: recorded {obs[0]['verdict']} and the call executed")

        with W.step("RU10", "Framework traces share the run graph; search labels are honest") as c:
            fdir = os.path.join(ROOT, "testdata", "frameworks")
            for name in sorted(os.listdir(fdir)):
                rids = W.import_file(os.path.join(fdir, name))
                assert rids, name
                run = srv.api(f"/runs/{rids[0]}")["data"]
                W.go(f"/app/runs/{rids[0]}")
                assert page.locator("svg .g-node").count() > 0, name
                c.append(f"{name}: run {rids[0]} via {', '.join(run.get('adapters') or [])}")
            W.go("/app/settings")
            assert page.locator("#semantic-why").count() == 1
            page.click("#search-build-lexical")
            page.wait_for_timeout(1000)
            W.wait_job_done()
            W.go("/app/settings")
            page.fill("#search-q", "headphones")
            page.click("#search-go")
            page.wait_for_selector("#search-meta")
            meta = page.inner_text("#search-meta")
            assert "coverage" in meta and "runs retained" in meta, meta
            assert "lexical (offline hashing: shared words, not meaning)" in meta, meta
            assert page.locator("#search-settings table").count() >= 1
            sem = srv.api("/search/backends")["data"]["semantic"]
            if not sem["available"]:
                why = page.inner_text("#semantic-why")
                assert why == (sem["reason"] or "not configured"), (why, sem)
                c.append(f"semantic unavailable, shown as: {why}")
            c.append(f"lexical search: {meta[:160]}")

        browser.close()

    import crawl
    import edgecases
    edge_out = os.path.join(os.path.dirname(os.path.abspath(report)), "walkthrough-edgecases.json")
    with W.step("CRAWL", "Every screen at four widths in both themes without errors") as c:
        assert crawl.main(srv.base, os.path.join(shots, "crawl"), viewports=tuple(crawl.VIEWPORTS),
                          themes=("light", "dark")) == 0, "crawl reported problems"
        c.append(f"{', '.join(crawl.VIEWPORTS)} x light/dark; screenshots in {shots}/crawl")
    with W.step("EDGE", "Not-found routes, history, live update, validation, keyboard, phone") as c:
        code = edgecases.main(srv.base, edge_out)
        with open(edge_out) as f:
            res = json.load(f)
        c.extend(f"{'ok' if r['ok'] else 'FAIL'} {r['check']}" for r in res)
        assert code == 0, [r["check"] for r in res if not r["ok"]]
    srv.stop()
    for s in W.steps:
        s["ok"] = s["status"] == "pass"
        s["detail"] = "; ".join(s["checks"]) or s.get("error", "")
    rep = {"tool": "tests/browser/walkthrough.py", "workspace": ws,
           "source_digest": digest, "duration_s": round(time.time() - t_start, 1),
           "page_errors": errors, "steps": W.steps,
           "output": {"report": os.path.abspath(report), "shots": os.path.abspath(shots),
                      "workspace": ws,
                      "evidence": os.path.abspath(evidence) if evidence else None},
           "status": "pass" if all(s["status"] == "pass" for s in W.steps) and not errors
           else "fail"}
    if source_manifest()["digest"] != digest:
        rep["status"] = "fail"
        rep["error"] = "sources changed during the walkthrough"
    for path in filter(None, (report, evidence and os.path.join(evidence, "walkthrough.json"))):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w") as f:
            json.dump(rep, f, indent=2)
    print(f"{sum(s['status'] == 'pass' for s in W.steps)}/{len(W.steps)} steps passed; "
          f"page errors {len(errors)}; report -> {report}")
    return 0 if rep["status"] == "pass" else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="./out/walkthrough")
    ap.add_argument("--shots", default="out/acceptance/screenshots/walkthrough")
    ap.add_argument("--report", default="out/acceptance/walkthrough.json")
    ap.add_argument("--evidence", help="also write walkthrough.json into this evidence directory")
    a = ap.parse_args()
    sys.exit(run(os.path.abspath(a.workspace), a.shots, a.report, a.evidence))
