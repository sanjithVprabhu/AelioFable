"""Dispatch receipts, retries, timeouts, uncertain writes, pending messages and lost
responses as the console shows them, each on a fresh disposable workspace."""
import json
import socket
import threading
import time
import urllib.request

import pytest

from browser.support import call
from browser.test_workflow_editor import wait_experiment
from aelio import workflows as wfmod
from repair_helpers import install_active

pytest.importorskip("playwright.sync_api")
MSG = "Recommend wireless headphones under $150"


class Server:
    def __init__(self, ws):
        self.ws, self.port = ws, self._free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.start()

    @staticmethod
    def _free_port():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def start(self):
        import uvicorn
        from aelio.app import create_app
        self.app = create_app(self.ws, demo=True, latency_scale=0.0, job_workers=1)
        self.svc = self.app.state.svc
        self.srv = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port,
                                                 log_level="warning"))
        self.th = threading.Thread(target=self.srv.run, daemon=True)
        self.th.start()
        for _ in range(200):
            try:
                urllib.request.urlopen(self.base + "/healthz")
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError("server did not start")

    def stop(self):
        self.srv.should_exit = True
        self.th.join(15)

    def restart(self):
        self.stop()
        self.start()


@pytest.fixture()
def fresh(tmp_path):
    s = Server(str(tmp_path / "ws"))
    yield s
    s.stop()


@pytest.fixture()
def ui():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_context(viewport={"width": 1440, "height": 1000}).new_page()
        problems = []
        pg.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e: problems.append(str(e)))
        pg.set_default_timeout(20000)
        pg.expected_errors = ()
        yield pg
        browser.close()
        bad = [x for x in problems if not any(e in x for e in pg.expected_errors)]
        assert not bad, bad


def playground(page, base):
    page.goto(f"{base}/app/playground")
    page.wait_for_selector("#pg-input")


def say(page, text, faults=(), new_task=True):
    if new_task:
        page.check("#pg-new")
    for f in faults:
        page.locator("label", has_text=f).locator("input").check()
    n = page.locator(".bubble.agent .links").count()
    page.fill("#pg-input", text)
    page.press("#pg-input", "Enter")
    page.locator(".bubble.agent .links").nth(n).wait_for(timeout=60000)
    href = page.locator(".bubble.agent .links a:has-text('task')").last.get_attribute("href")
    run = page.locator(".bubble.agent .links a:has-text('run')").last.get_attribute("href")
    return href.rsplit("/", 1)[-1], run.rsplit("/", 1)[-1]


def receipt_rows(page):
    page.wait_for_selector("[data-testid=receipts] table")
    return page.eval_on_selector_all(
        "[data-testid=receipts] tbody tr",
        "rows => rows.map(r => Array.from(r.cells).map(c => c.innerText.trim()))")


def test_retry_timeout_and_fallback_receipts_are_visible(fresh, ui):
    w = wfmod.template()
    w["id"] = "receipts_ui"
    w["nodes"]["preferences"].update({"timeout_ms": 300, "retry": {"max": 0}})
    install_active(fresh.svc, w)
    spec = fresh.svc.registry.get("get_preferences")
    real, hung = spec.fn, []

    def hang_once(world, args):
        if not hung:
            hung.append(1)
            time.sleep(2.0)
        return real(world, args)
    spec.fn = hang_once
    try:
        playground(ui, fresh.base)
        tid, rid = say(ui, MSG, faults=["search transient"])
    finally:
        spec.fn = real
    t = call(fresh.base, "GET", f"/tasks/{tid}")["data"]
    by_node = {r["node_id"]: r for r in t["receipts"] if r.get("node_id")}
    assert by_node["catalog"]["attempts"] == 2 and by_node["catalog"]["status"] == "succeeded"
    assert by_node["preferences"]["attempts"] == 1
    assert by_node["preferences"]["transport_outcome"] == "timeout"
    assert t["executions"][0]["reason"].startswith("fallback:"), t["executions"][0]

    ui.goto(f"{fresh.base}/app/tasks/{tid}")
    rows = receipt_rows(ui)
    cat = next(r for r in rows if "node catalog" in r[0])
    pref = next(r for r in rows if "node preferences" in r[0])
    assert cat[1] == "succeeded" and cat[3] == "2", cat
    assert pref[1] == "failed" and pref[3] == "1" and pref[4] == "timeout", pref
    ex = ui.inner_text("[data-testid=executions]")
    assert "failed" in ex and "fallback" in ex, ex

    ui.goto(f"{fresh.base}/app/runs/{rid}")
    ui.wait_for_selector("[data-testid=execution]")
    assert "fallback" in ui.inner_text("[data-testid=execution]")
    ui.get_by_role("tab", name="Receipts").click()
    assert "timeout" in ui.inner_text("[data-testid=run-receipts], main")
    retried = next(n for n in call(fresh.base, "GET", f"/runs/{rid}")["data"]["graph"]["nodes"]
                   if n.get("attempt") == 2)
    ui.locator(f"svg .g-node[data-id='{retried['id']}']").click()
    ui.locator(".drawer .badge", has_text="attempt 2").wait_for()


def test_uncertain_refund_and_visible_answer_coverage(fresh, ui):
    playground(ui, fresh.base)
    tid, rid = say(ui, "I want a refund for ord_1005", faults=["crash after refund write"])
    ui.goto(f"{fresh.base}/app/tasks/{tid}")
    rows = receipt_rows(ui)
    refund = next(r for r in rows if r[0].startswith("issue_refund"))
    assert refund[1] == "uncertain" and refund[2] == "write", refund
    assert len(fresh.svc.world.refunds()) == 1

    playground(ui, fresh.base)
    tid2, _ = say(ui, "I want a refund for ord_1005")
    assert len(fresh.svc.world.refunds()) == 1, "an uncertain write must not be repeated"

    playground(ui, fresh.base)
    tid3, rid3 = say(ui, MSG)
    ui.goto(f"{fresh.base}/app/runs/{rid3}")
    ui.get_by_role("tab", name="Result & evaluation").click()
    cov = ui.locator("[data-testid=coverage]")
    cov.wait_for()
    assert "Visible answer" in cov.inner_text()
    ui.goto(f"{fresh.base}/app/tasks/{tid3}")
    ui.locator("[data-testid=coverage]").wait_for()


def test_pending_message_lost_response_and_double_submit_execute_once(fresh, ui):
    def slow_and_pending(route):
        body = json.loads(route.request.post_data)
        body["latency_scale"] = 1.0
        route.continue_(url=route.request.url + "?wait=0", post_data=json.dumps(body))
    playground(ui, fresh.base)
    ui.route("**/api/v1/playground/messages", slow_and_pending)
    ui.check("#pg-new")
    ui.fill("#pg-input", "Where is order ord_1001?")
    ui.press("#pg-input", "Enter")
    pending = ui.locator(".bubble.agent", has_text="Still running")
    pending.wait_for()
    assert pending.locator("a", has_text="open run").count() == 1
    ui.locator(".bubble.agent .links").last.wait_for(timeout=60000)
    ui.unroute("**/api/v1/playground/messages")

    keys = []

    def lose_responses(route):
        keys.append(route.request.headers.get("idempotency-key"))
        if len(keys) == 1:
            route.fetch()            # the server executes the refund; its response is lost
        if len(keys) <= 4:
            return route.abort()
        return route.continue_()
    ui.route("**/api/v1/playground/messages", lose_responses)
    ui.expected_errors = ("Failed to load resource", "net::ERR_FAILED")
    ui.check("#pg-new")
    ui.fill("#pg-input", "I want a refund for ord_1002")
    ui.press("#pg-input", "Enter")
    ui.wait_for_selector("[data-testid=pg-retry]", timeout=30000)
    assert len(fresh.svc.world.refunds()) == 1, "the server already executed the refund"
    ui.click("[data-testid=pg-retry]")
    ui.locator("text=Replayed from an earlier identical request").wait_for()
    ui.unroute("**/api/v1/playground/messages")
    refunds = [r for r in fresh.svc.world.refunds() if r["order_id"] == "ord_1002"]
    assert len(refunds) == 1 and len(keys) == 5 and len(set(keys)) == 1, keys

    key = "double-submit-ord-1005"
    statuses = ui.evaluate("""async ([key]) => {
      const cfg = await (await fetch('/api/v1/config')).json();
      const send = () => fetch('/api/v1/playground/messages', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'Idempotency-Key': key,
                  'X-Aelio-CSRF': cfg.data.csrf_token},
        body: JSON.stringify({text: 'I want a refund for ord_1005', new_task: true})});
      const rs = await Promise.all([send(), send()]);
      return Promise.all(rs.map(async r => [r.status, (await r.json()).data.run_id]));
    }""", [key])
    assert all(s in (200, 202) for s, _ in statuses) and statuses[0][1] == statuses[1][1], statuses
    run_id = statuses[0][1]
    for _ in range(100):
        if call(fresh.base, "GET", f"/runs/{run_id}")["data"]["status"] != "running":
            break
        time.sleep(0.2)
    assert len([r for r in fresh.svc.world.refunds() if r["order_id"] == "ord_1005"]) == 1
    run = call(fresh.base, "GET", f"/runs/{run_id}")["data"]
    t = call(fresh.base, "GET", f"/tasks/{run['task_id']}")["data"]
    assert len(t["runs"]) == 1
    assert [r["status"] for r in t["receipts"] if r["tool"] == "issue_refund"] == ["succeeded"]
    ui.goto(f"{fresh.base}/app/tasks/{run['task_id']}")
    rows = receipt_rows(ui)
    assert [r[1] for r in rows if r[0].startswith("issue_refund")] == ["succeeded"]


def test_fabricated_visible_answer_fails_evaluation_and_blocks_activation(fresh, ui):
    wid = "fabricates"
    w = call(fresh.base, "POST", "/workflows", {"template": True, "id": wid}, key="t-fab")["data"]
    d = call(fresh.base, "GET", f"/workflows/{wid}")["data"]["definition"]
    d["nodes"].pop("check")
    d["nodes"]["compose"]["next"] = "finish"     # no validate node: the answer reaches the user
    call(fresh.base, "PATCH", f"/workflows/{wid}", {"definition": d,
                                                    "expected_revision": w["revision"]})
    assert call(fresh.base, "POST", f"/workflows/{wid}/validate")["data"]["valid"]
    provider = fresh.svc.runtime.provider
    real = provider.compose

    def fabricate(*a, **k):
        # the runtime re-renders delivered text from claims, so fabrication enters as a claim
        res = dict(real(*a, **k))
        res["claims"] = [{**c, "value": round(c["value"] * 0.5, 2)} if c["field"] == "price"
                         else c for c in res.get("claims") or []]
        return res
    provider.compose = fabricate
    try:
        ui.goto(f"{fresh.base}/app/workflows/{wid}?version=1&tab=evaluate")
        ui.click("text=Run sandbox evaluation")
        ui.select_option("#ex-split", "holdout")
        ui.click("dialog .dlg-foot button:has-text('Start experiment')")
        ui.wait_for_url(lambda u: "/app/experiments/exp_" in u)
        x = wait_experiment(fresh.base, ui.url.rstrip("/").split("/")[-1])
    finally:
        provider.compose = real
    gate = x["report"]["quality_gate"]
    assert not gate["passed"] and gate["critical_failures"] > 0, gate
    bad = next(c["candidate"] for c in x["report"]["cases"] if c.get("candidate") and any(
        not k["passed"] and k["id"] == "claims_supported" for k in c["candidate"]["criteria"]))
    ui.reload()
    why = ui.locator(".err-summary", has_text="Why it did not pass")
    why.wait_for()
    assert "critical correctness failures" in why.inner_text()
    assert ui.locator("main .badge", has_text="critical").count() > 0

    ui.goto(f"{fresh.base}/app/runs/{bad['run_ids'][-1]}")
    ui.get_by_role("tab", name="Result & evaluation").click()
    row = ui.locator("table tr", has_text="claims_supported")
    row.wait_for()
    assert "fail" in row.inner_text() and "unsupported claims" in row.inner_text()

    ui.goto(f"{fresh.base}/app/workflows/{wid}?version=1&tab=activation")
    ui.locator("text=Cannot activate yet").wait_for()
    assert ui.locator("button:has-text('Activate')").first.is_disabled()
    assert "passed the quality gate" in ui.inner_text(".err-summary")


def test_mcp_observe_keeps_every_tool_and_shows_would_block(fresh, ui):
    import os
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "examples"))
    import mcp_gate_demo as demo
    gate = demo.Gate(fresh.base, observe=True)
    try:
        offered = {t["name"] for t in gate.rpc("tools/list", {})["result"]["tools"]}
        assert {"lookup_order", "verify_eligibility", "issue_refund", "close_ticket"} <= offered
        conv = demo.Conversation(gate, "mcp-observe-ui", "mcp-observe-ui")
        conv.call("lookup_order", {"order_id": "ord_9"})
        conv.call("issue_refund", {"order_id": "ord_9"})
        assert conv.outcomes[-1] == ("issue_refund", "executed")
        demo.post(fresh.base, conv.document())
    finally:
        gate.close()
    rid = "otlp:mcp-observe-ui"
    for _ in range(100):
        try:
            g = call(fresh.base, "GET", f"/runs/{rid}/graph")["data"]["graph"]
            gates = [n for n in g["nodes"] if n["kind"] == "gate"]
            if any(n.get("gate_verdict") == "would_block" for n in gates):
                break
        except AssertionError:
            pass
        time.sleep(0.2)
    node = next(n for n in gates if n.get("gate_verdict") == "would_block")
    ui.goto(f"{fresh.base}/app/runs/{rid}")
    ui.locator(f"svg .g-node[data-id='{node['id']}']").click()
    ui.locator(".drawer .badge", has_text="would block").wait_for()
    assert any(n["kind"] == "tool" and n["name"] == "issue_refund" for n in g["nodes"])


def test_tool_before_clarification_runs_once_across_restart(fresh, ui):
    w = wfmod.template()
    w["id"] = "pre_then_ask"
    w["eligibility"] = {"all": [x for x in w["eligibility"]["all"] if x["fact"] != "budget_known"]}
    w["nodes"]["pre"] = {"type": "tool", "tool": "get_preferences",
                         "arguments": {"customer_id": {"ref": "input.customer_id"}},
                         "retry": {"max": 0}, "next": "need_budget", "on_error": "fallback"}
    w["nodes"]["need_budget"] = {"type": "branch",
                                 "condition": {"fact": "budget_known", "op": "eq", "value": True},
                                 "on_true": "gather", "on_false": "ask", "on_unknown": "ask"}
    w["nodes"]["ask"] = {"type": "wait_input", "fields": ["budget"],
                         "prompt": "What is your budget?", "resume": "gather"}
    w["start"] = "pre"
    install_active(fresh.svc, w)
    playground(ui, fresh.base)
    ui.check("#pg-new")
    ui.fill("#pg-input", "Recommend wireless headphones")
    ui.press("#pg-input", "Enter")
    ui.wait_for_selector("[data-testid=pending-fields]")
    tid = ui.locator(".bubble.agent .links a:has-text('task')").last.get_attribute(
        "href").rsplit("/", 1)[-1]
    before = call(fresh.base, "GET", f"/tasks/{tid}")["data"]
    assert [r["node_id"] for r in before["receipts"]] == ["pre"], before["receipts"]

    ui.expected_errors = ("ERR_CONNECTION_REFUSED",)
    fresh.restart()
    playground(ui, fresh.base)
    ui.fill("#pg-input", "under $150")
    ui.press("#pg-input", "Enter")
    ui.wait_for_selector("text=continued task")
    t = call(fresh.base, "GET", f"/tasks/{tid}")["data"]
    ex = t["executions"][0]
    assert ex["execution_id"] == before["executions"][0]["execution_id"]
    assert ex["state"] == "completed" and len(t["runs"]) == 2, ex
    nodes = [r["node_id"] for r in t["receipts"]]
    assert nodes.count("pre") == 1 and "preferences" in nodes, nodes
    ui.goto(f"{fresh.base}/app/tasks/{tid}")
    rows = receipt_rows(ui)
    assert sum("node pre" in r[0] and "node preferences" not in r[0] for r in rows) == 1, rows
