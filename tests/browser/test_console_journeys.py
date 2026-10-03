"""Collected browser journeys over a seeded disposable workspace.

Populated comparison assertions run before any screenshot, the empty and
error states are separate tests (the old `?ids=` route must not look
populated), and the full journey goes Compare -> draft -> held-out evaluation
-> activation -> clarification/resume -> fallback -> rollback with persisted
effects checked through the API.
"""
import re

import pytest

from browser.support import call, shot
from browser.test_workflow_editor import add_node, bind_ref, pick, save, settle, wait_experiment

pytest.importorskip("playwright.sync_api")
FAM = "product_recommendation"


def variants(base):
    return [v for v in call(base, "GET", f"/families/{FAM}/variants")["data"]
            if v.get("identity_status") in (None, "current", "canonical")]


def compare_url(base, ids, **extra):
    q = "&".join([f"family={FAM}", "variants=" + ",".join(ids)] + [f"{k}={v}" for k, v in extra.items()])
    return f"{base}/app/compare?{q}"


def assert_populated(page, ids):
    page.wait_for_selector("#cmp-grid")
    shown = page.inner_text("#cmp-ids")
    for vid in ids:
        assert vid in shown
    heads = page.eval_on_selector_all("#cmp-grid thead th", "els => els.map(e => e.innerText)")
    assert len(heads) == len(ids) + 1 and heads[0] == "Measure"
    grid = page.inner_text("#cmp-grid")
    for row in ("Runs", "Outcomes (denominators)", "Usage coverage", "Cost (sum)"):
        assert row in grid
    assert "unknown" in grid
    diffs = page.query_selector_all("#cmp-diffs [data-diff] li")
    assert diffs, "structural differences are empty"
    assert page.inner_text("#cmp-cohort")


def set_theme(page, theme):
    page.evaluate(f"localStorage.setItem('aelio.theme', '{theme}')")
    page.reload()


def variant_runs(page, vid):
    col = page.eval_on_selector_all("#cmp-grid thead th", "els => els.map(e => e.innerText)")
    idx = next(i for i, _ in enumerate(col) if i and page.query_selector(
        f"#cmp-grid tbody tr:nth-child(1) td:nth-child({i + 1}) [data-variant='{vid}']"))
    return int(page.inner_text(f"#cmp-grid tbody tr:nth-child(4) td:nth-child({idx + 1})"))


def test_compare_populated_frozen_snapshot_and_refresh(journey_server, page):
    base = journey_server
    msg = {"text": "Recommend wireless headphones under $150", "strategy": "sequential"}
    probe = call(base, "POST", "/playground/messages", {**msg, "new_task": True}, key="stale-probe")
    mine = call(base, "GET", f"/runs/{probe['data']['run_id']}")["data"]["exec_variant"]
    ids = [mine] + [v["variant_id"] for v in variants(base) if v["variant_id"] != mine][:2]
    page.goto(compare_url(base, ids))
    assert_populated(page, ids)
    assert "live" in page.inner_text("#cmp-snapshot")
    page.click("#cmp-freeze")
    page.wait_for_url(re.compile(r"snapshot=snp_"))
    page.wait_for_selector("#cmp-grid")
    assert_populated(page, ids)
    sid = re.search(r"snapshot=(snp_[0-9a-f]+)", page.url).group(1)
    assert "frozen snapshot" in page.inner_text("#cmp-snapshot") and sid in page.inner_text("#cmp-snapshot")
    runs_before = page.inner_text("#cmp-grid tbody tr:nth-child(4)")
    shot(page, "compare-frozen-light-desktop")
    set_theme(page, "dark")
    page.wait_for_selector("#cmp-grid")
    shot(page, "compare-frozen-dark-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    page.wait_for_selector("#cmp-grid")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    shot(page, "compare-frozen-dark-phone")
    page.set_viewport_size({"width": 1440, "height": 1000})
    set_theme(page, "light")
    page.wait_for_selector("#cmp-grid")

    # Drilldowns from the frozen view keep the snapshot.
    links = page.eval_on_selector_all(f"[data-members='{mine}'] a", "els => els.map(e => e.getAttribute('href'))")
    assert links and all(f"snapshot={sid}" in href for href in links), links
    page.click(f"[data-members='{mine}'] a >> nth=0")
    page.wait_for_selector("#run-snapshot")
    assert f"snapshot={sid}" in page.url and sid in page.inner_text("#run-snapshot")
    page.go_back()
    page.wait_for_selector("#cmp-grid")
    assert sid in page.url
    frozen_runs = variant_runs(page, mine)

    # A live event reaches the open frozen page without changing it.
    grid_before = page.inner_text("#cmp-grid")
    page.evaluate("window.__stillOpen = true")
    call(base, "POST", "/playground/messages", {**msg, "new_task": True}, key="stale-run-1")
    page.wait_for_selector("#cmp-stale", timeout=30000)
    assert page.evaluate("window.__stillOpen === true"), "the page reloaded"
    assert page.inner_text("#cmp-grid tbody tr:nth-child(4)") == runs_before, "frozen view changed"
    assert page.inner_text("#cmp-grid") == grid_before
    page.click("#cmp-stale button")
    page.wait_for_url(lambda u: "snapshot=snp_" in u and sid not in u)
    page.wait_for_selector("#cmp-grid")
    assert page.query_selector("#cmp-stale") is None
    assert variant_runs(page, mine) == frozen_runs + 1, "refresh must show the new run"


def test_compare_empty_old_route_and_error_are_not_populated(journey_server, page):
    base = journey_server
    ids = [v["variant_id"] for v in variants(base)[:2]]
    page.goto(f"{base}/app/compare?ids=" + ",".join(ids))
    page.wait_for_selector("text=Choose at least two variants")
    assert page.query_selector("#cmp-grid") is None
    with pytest.raises(Exception):
        page.set_default_timeout(1500)
        assert_populated(page, ids)
    page.set_default_timeout(20000)
    shot(page, "compare-empty")
    page.expected_errors = ("status of 404",)
    page.goto(compare_url(base, ["exv3_doesnotexist000", "exv3_doesnotexist111"]))
    page.wait_for_selector(".state.error")
    assert page.query_selector("#cmp-grid") is None


def test_network_failure_then_retry_reuses_the_same_key(journey_server, page):
    base = journey_server
    seen = []

    def flaky(route):
        seen.append(route.request.headers.get("idempotency-key"))
        if len(seen) <= 4:
            return route.abort()
        return route.continue_()

    fresh_playground(page, base)
    page.route("**/api/v1/playground/messages", flaky)
    page.fill("#pg-input", "Where is order ord_1001?")
    page.press("#pg-input", "Enter")
    page.wait_for_selector("[data-testid=pg-retry]", timeout=30000)
    page.expected_errors = ("Failed to load resource", "net::ERR_FAILED")
    page.click("[data-testid=pg-retry]")
    page.wait_for_selector(".bubble.agent .links")
    assert len(seen) == 5 and len(set(seen)) == 1, seen
    session = page.evaluate("sessionStorage.getItem('aelio.playground.session')")
    totals = call(base, "GET", f"/sessions/{session}")["data"]["totals"]
    assert totals == {"runs": 1, "tasks": 1}, totals


def fresh_playground(page, base):
    page.goto(f"{base}/app/playground")
    page.wait_for_selector("#pg-input")
    page.evaluate("sessionStorage.clear()")
    page.reload()
    page.wait_for_selector("#pg-input")


def resolve_draft(page, base, wid):
    d = call(base, "GET", f"/workflows/{wid}")["data"]["definition"]
    tools = {nid: n for nid, n in d["nodes"].items() if n["type"] == "tool"}
    by_tool = {n["tool"]: nid for nid, n in tools.items()}
    refs = {"customer_id": "input.customer_id", "category": "input.category",
            "max_price": "input.budget", "features": "input.features", "request": "input"}
    if "search_catalog" in by_tool:
        refs["products"] = f"nodes.{by_tool['search_catalog']}.output"
    if "get_preferences" in by_tool:
        refs["preferences"] = f"nodes.{by_tool['get_preferences']}.output"
    for nid, n in tools.items():
        page.click(f"#wf-item-{nid}")
        for arg in page.eval_on_selector_all("[data-arg]", "els => els.map(e => e.dataset.arg)"):
            if arg in refs:
                bind_ref(page, f"arg-{arg}", refs[arg])
    page.click("#wf-item-compose")
    for k in ("request", "products", "preferences"):
        if k in refs:
            page.fill("#bind-new", k)
            page.click("#bind-add")
            settle(page)
            pick(page, f"#in-{k}", refs[k])
    page.click("#wf-item-workflow")
    while page.query_selector("button:has-text('Mark resolved')"):
        page.click("button:has-text('Mark resolved')")
        settle(page)
    return by_tool


def test_compare_draft_evaluate_activate_clarify_resume_fallback_rollback(journey_server, page):
    base = journey_server
    vs = variants(base)
    pick_v = next(v for v in vs if "search_catalog" in v.get("preview", "") and "get_preferences"
                  in v.get("preview", "") and "∥" not in v.get("preview", "")
                  and ";" not in v.get("preview", ""))
    other = next(v for v in vs if v["variant_id"] != pick_v["variant_id"])
    ids = [pick_v["variant_id"], other["variant_id"]]

    page.goto(compare_url(base, ids))
    assert_populated(page, ids)
    page.click("#cmp-experiment")
    page.wait_for_selector("#cmp-exp-variants")
    assert "observed only" in page.inner_text(f"#cmp-exp-variants [data-variant='{ids[0]}']")
    page.click(f"[data-draft='{ids[0]}']")
    page.wait_for_url(re.compile(r"/app/workflows/draft_.*tab=edit"))
    page.wait_for_selector("#wf-node-list")
    settle(page)
    wid = re.search(r"/app/workflows/([^?]+)", page.url).group(1)
    assert "unresolved requirement" in page.inner_text("#wf-errors")
    assert "Unresolved requirements" in page.inner_text("#wf-panel")
    shot(page, "journey-draft-unresolved")

    by_tool = resolve_draft(page, base, wid)
    assert "draft passes validation" in page.inner_text("#wf-status"), page.inner_text("#wf-errors")
    save(page)
    page.click("#wf-validate")
    page.locator(".toast", has_text="is valid").wait_for()

    page.goto(compare_url(base, ids))
    page.wait_for_selector("#cmp-grid")
    page.click("#cmp-experiment")
    page.wait_for_selector("#cmp-exp-cand")
    assert "executable as" in page.inner_text(f"#cmp-exp-variants [data-variant='{ids[0]}']")
    page.select_option("#cmp-exp-cand", f"workflow:{wid}@1")
    page.select_option("#cmp-exp-split", "holdout")
    page.click("dialog .dlg-foot button:has-text('Start experiment')")
    page.wait_for_url(re.compile(r"/app/experiments/exp_"))
    eid = page.url.rstrip("/").split("/")[-1]
    x = wait_experiment(base, eid)
    assert x["status"] == "completed"
    assert x["source"]["snapshot_id"].startswith("snp_") and x["source"]["variants"] == ids
    assert x["candidate"] == f"workflow:{wid}@1" and x["split"] == "holdout"
    assert x["source"]["family"] == FAM and x["source"]["view"] == "compare"
    assert x["source"]["filters"].get("family") == FAM
    page.reload()
    page.wait_for_selector("#exp-source")
    assert f"workflow:{wid}@1" in page.inner_text("main")
    failed = [c for c in x["report"]["cases"] for arm in ("baseline", "candidate")
              if c.get(arm) and any(not k["passed"] for k in c[arm].get("criteria", []))]
    assert failed, "expected at least one failed criterion to inspect"
    shot(page, "journey-experiment")
    page.click("#exp-source")
    page.wait_for_selector("#cmp-grid")
    assert "frozen snapshot" in page.inner_text("#cmp-snapshot")

    page.goto(f"{base}/app/workflows/{wid}?version=1&tab=edit")
    page.wait_for_selector("#wf-node-list")
    settle(page)
    first = by_tool["get_preferences"] if "get_preferences" in by_tool else next(iter(by_tool.values()))
    start = call(base, "GET", f"/workflows/{wid}")["data"]["definition"]["start"]
    add_node(page, "branch", "need_budget")
    pick(page, "#f-on_true", start)
    add_node(page, "wait_input", "ask")
    page.check("#f-fields >> text=budget >> xpath=.. >> input")
    settle(page)
    pick(page, "#f-resume", start)
    page.click("#wf-item-need_budget")
    pick(page, "#f-on_false", "ask")
    pick(page, "#f-on_unknown", "ask")
    page.click(f"#wf-item-{by_tool['search_catalog']}")
    pick(page, "#f-retry", "0")
    page.click("#wf-item-workflow")
    pick(page, "#wf-start", "need_budget")
    assert "draft passes validation" in page.inner_text("#wf-status"), page.inner_text("#wf-errors")
    page.click("#wf-save")
    page.wait_for_url(re.compile(r"version=2"))
    settle(page)
    v2 = call(base, "GET", f"/workflows/{wid}?version=2")["data"]["definition"]
    assert (v2["nodes"][by_tool["search_catalog"]].get("retry") or {}).get("max", 0) == 0
    page.click("#wf-validate")
    page.locator(".toast", has_text="is valid").wait_for()
    assert first

    page.goto(f"{base}/app/workflows/{wid}?version=2&tab=evaluate")
    page.click("text=Run sandbox evaluation")
    page.select_option("#ex-split", "holdout")
    page.click("dialog .dlg-foot button:has-text('Start experiment')")
    page.wait_for_url(re.compile(r"/app/experiments/exp_"))
    x2 = wait_experiment(base, page.url.rstrip("/").split("/")[-1])
    assert x2["report"]["quality_gate"]["passed"], x2["report"]["quality_gate"]["reasons"]

    page.goto(f"{base}/app/workflows/{wid}?version=2&tab=activation")
    page.wait_for_selector("#act-pct")
    page.click("button:has-text('Activate')")
    page.click("dialog .dlg-foot button:has-text('Activate')")
    page.locator(".toast", has_text="activated").wait_for()
    acts = call(base, "GET", f"/workflows/{wid}?version=2")["data"]["activations"]
    assert acts and acts[0]["status"] == "active"
    shot(page, "journey-activated")

    fresh_playground(page, base)
    page.fill("#pg-input", "Recommend wireless headphones")
    page.press("#pg-input", "Enter")
    page.wait_for_selector("[data-testid=pending-fields]")
    assert "budget" in page.inner_text("[data-testid=pending-fields]")
    page.fill("#pg-input", "under $150")
    page.press("#pg-input", "Enter")
    page.wait_for_selector("text=continued task")
    task_link = page.query_selector_all(".bubble.agent .links a:has-text('task')")[-1].get_attribute("href")
    tid = task_link.rsplit("/", 1)[-1]
    t = call(base, "GET", f"/tasks/{tid}")["data"]
    assert len(t["runs"]) == 2 and t["executions"][0]["state"] == "completed", t["executions"][0]
    assert [r["mode"] for r in t["runs"]] == ["controlled_workflow", "controlled_workflow"]
    assert t["executions"][0]["workflow_id"] == wid and t["executions"][0]["runs"] == 2
    assert t["receipts"], "workflow dispatches must leave receipts"
    shot(page, "journey-resumed-playground")
    page.goto(base + task_link)
    page.wait_for_selector("[data-testid=executions]")
    assert "completed" in page.inner_text("[data-testid=executions]")
    page.wait_for_selector("[data-testid=receipts]")
    shot(page, "journey-task-receipts")

    fresh_playground(page, base)
    page.check("text=search transient >> xpath=.. >> input")
    page.fill("#pg-input", "Recommend wireless headphones under $150")
    page.press("#pg-input", "Enter")
    page.wait_for_selector(".bubble.agent .links")
    links = page.inner_text(".bubble.agent >> nth=-1")
    assert "fallback" in links, links
    fb_task = page.query_selector_all(".bubble.agent .links a:has-text('task')")[-1].get_attribute("href").rsplit("/", 1)[-1]
    ft = call(base, "GET", f"/tasks/{fb_task}")["data"]
    assert any(r["mode"] == "fallback" for r in ft["runs"])
    fx = ft["executions"][0]
    assert fx["state"] == "failed" and fx["reason"].startswith("fallback:"), fx
    page.goto(f"{base}/app/tasks/{fb_task}")
    page.wait_for_selector("[data-testid=executions]")
    assert "failed" in page.inner_text("[data-testid=executions]")
    shot(page, "journey-fallback-task")

    page.goto(f"{base}/app/workflows/{wid}?version=2&tab=activation")
    page.click("button:has-text('Roll back')")
    page.click("dialog .dlg-foot button:has-text('Roll back')")
    page.locator(".toast", has_text="Rolled back").wait_for()
    acts = call(base, "GET", f"/workflows/{wid}?version=2")["data"]["activations"]
    assert acts[0]["status"] == "rolled_back"
    after = call(base, "POST", "/playground/messages", {"text": "Recommend wireless headphones",
                                                        "strategy": "sequential"},
                 key="after-rollback")["data"]
    assert after["mode"] != "controlled_workflow" and after.get("workflow_id") != wid


def test_policies_and_connections_show_integration_capabilities(page, journey_server):
    base = journey_server
    pid = "refund_requires_eligibility"
    rev = call(base, "GET", f"/policies/{pid}")["data"]["revision"]
    call(base, "POST", f"/policies/{pid}/mode", {"mode": "observe", "expected_revision": rev})
    try:
        ok = call(base, "POST", "/playground/messages", {"text": "I want a refund for ord_1002",
                                                         "new_task": True}, key="pol-refund-ok")
        skip = call(base, "POST", "/playground/messages", {"text": "refund ord_1003 now",
                                                           "new_task": True,
                                                           "skip_eligibility_check": True},
                    key="pol-refund-skip")
    finally:
        rev = call(base, "GET", f"/policies/{pid}")["data"]["revision"]
        call(base, "POST", f"/policies/{pid}/mode", {"mode": "disabled", "expected_revision": rev})
    decisions = call(base, "GET", "/gate-decisions?limit=50")["data"]
    mine = {d["run_id"]: d for d in decisions if d["policy_id"] == pid}
    good = mine[ok["data"]["run_id"]]
    assert good["verdict"] == "allow" and good["prerequisite"]["receipt"]["value"] is True
    bad = mine[skip["data"]["run_id"]]
    assert bad["verdict"] == "would_block" and bad["prerequisite"]["receipt"] is None
    page.goto(f"{base}/app/policies")
    card = page.locator("section.card", has=page.locator("h2", has_text="refund_requires_eligibility"))
    card.locator("[data-testid=policy-surfaces] li[data-surface=platform]").wait_for()
    caps = card.locator("[data-testid=policy-surfaces] li").all_inner_texts()
    assert any("Platform dispatcher" in c and "can enforce" in c for c in caps), caps
    assert any("MCP gate" in c for c in caps) and any("observe only" in c for c in caps), caps
    assert "would block" in card.locator("[data-testid=policy-counts]").inner_text()
    ev = page.locator("section.card", has=page.locator("h2", has_text="close_ticket_eventually"))
    assert "detection only" in ev.locator("[data-testid=policy-surfaces]").inner_text()
    page.locator("th", has_text="Prerequisite evidence").wait_for()
    rc = good["prerequisite"]["receipt"]["receipt_id"]
    assert "refund_eligible = true" in page.locator(f"[data-prereq='{rc}']").inner_text()
    assert "no refund_eligible receipt" in page.locator("[data-prereq=none]").first.inner_text()
    shot(page, "policies-capabilities")

    page.goto(f"{base}/app/connections")
    t = page.locator("[data-testid=integration-caps]")
    t.locator("td", has_text="OTLP intake").wait_for()
    text = t.inner_text()
    for want in ("observe only", "observe or enforce", "execute and enforce", "Content search"):
        assert want in text, text
    shot(page, "connections-capabilities")
