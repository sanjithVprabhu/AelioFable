"""Workflow authoring in a real browser: forms, graph and YAML share one draft.

Every edit here goes through form controls (no YAML typing) unless the test is
about YAML synchronisation itself. Results are checked against the persisted
definition through the API, after a reload, and by executing the saved workflow.
"""
import re
import time

import pytest

from browser.support import call, shot

pytest.importorskip("playwright.sync_api")


def settle(page):
    page.wait_for_selector("#wf-status[data-state=checked]")


def open_editor(page, base, wid, version=None):
    page.goto(f"{base}/app/workflows/{wid}?tab=edit" + (f"&version={version}" if version else ""))
    page.wait_for_selector("#wf-node-list")
    settle(page)


def pick(page, sel, value):
    page.select_option(sel, value)
    settle(page)


def bind_ref(page, prefix, ref):
    pick(page, f"#{prefix}-mode", "ref")
    pick(page, f"#{prefix}", ref)


def add_node(page, node_type, node_id):
    page.select_option("#wf-add-type", node_type)
    page.fill("#wf-add-id", node_id)
    page.click("#wf-add")
    settle(page)


def type_text(page, sel, value):
    page.fill(sel, value)
    page.press(sel, "Tab")
    settle(page)


def definition(base, wid, version=None):
    return call(base, "GET", f"/workflows/{wid}" + (f"?version={version}" if version else ""))["data"]


def status(page):
    return page.inner_text("#wf-status")


def save(page):
    page.click("#wf-save")
    page.locator("#wf-status", has_text="No unsaved").wait_for()
    settle(page)


def wait_experiment(base, eid, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        x = call(base, "GET", f"/experiments/{eid}")["data"]
        if x["status"] not in ("pending", "running"):
            return x
        time.sleep(0.5)
    raise AssertionError("experiment did not finish")


def test_author_bind_condition_zero_retry_save_reload_execute(journey_server, page):
    base, wid = journey_server, "form_authored"
    call(base, "POST", "/workflows", {"template": True, "id": wid}, key="t-form-authored")
    open_editor(page, base, wid)

    page.click("#wf-item-catalog")
    pick(page, "#f-retry", "0")

    add_node(page, "tool", "lookup")
    pick(page, "#f-tool", "search_catalog")
    bind_ref(page, "arg-category", "input.category")
    bind_ref(page, "arg-max_price", "input.budget")
    pick(page, "#f-next", "rank")
    assert page.input_value("#f-on_error") == "fallback"

    add_node(page, "branch", "has_prefs")
    pick(page, "#f-condition-0-fact", "preferences_available")
    page.click("#f-condition-add")
    settle(page)
    pick(page, "#f-condition-1-fact", "category_known")
    pick(page, "#f-on_true", "lookup")
    pick(page, "#f-on_false", "lookup")
    pick(page, "#f-on_unknown", "fallback")

    page.click("#wf-item-gathered")
    pick(page, "#f-next", "has_prefs")
    page.click("#wf-item-rank")
    offered = page.eval_on_selector_all("#arg-products option", "els => els.map(e => e.value)")
    assert "nodes.lookup.output" in offered
    pick(page, "#arg-products", "nodes.lookup.output")
    assert "draft passes validation" in status(page), status(page)
    assert "lookup:" in page.input_value("#wf-yaml")
    shot(page, "editor-authored-desktop")

    save(page)
    page.click("#wf-validate")
    page.locator(".toast", has_text="is valid").wait_for()
    page.reload()
    page.wait_for_selector("#wf-node-list")
    settle(page)
    page.click("#wf-item-lookup")
    assert page.input_value("#f-tool") == "search_catalog"
    assert page.input_value("#arg-category") == "input.category"

    w = definition(base, wid)
    d = w["definition"]
    assert w["status"] == "validated" and w["validation"]["valid"]
    assert w["validation"]["content_hash"] == w["content_hash"]
    assert d["nodes"]["catalog"]["retry"] == {"max": 0}
    assert d["nodes"]["lookup"]["arguments"] == {"category": {"ref": "input.category"},
                                                 "max_price": {"ref": "input.budget"}}
    assert d["nodes"]["rank"]["arguments"]["products"] == {"ref": "nodes.lookup.output"}
    assert d["nodes"]["gathered"]["next"] == "has_prefs"
    assert d["nodes"]["has_prefs"]["condition"] == {"all": [
        {"fact": "preferences_available", "op": "eq", "value": True},
        {"fact": "category_known", "op": "eq", "value": True}]}

    page.goto(f"{base}/app/workflows/{wid}?version=1&tab=evaluate")
    page.click("text=Run sandbox evaluation")
    page.select_option("#ex-split", "development")
    page.click("dialog .dlg-foot button:has-text('Start experiment')")
    page.wait_for_url(re.compile(r"/app/experiments/exp_"))
    eid = page.url.rstrip("/").split("/")[-1]
    x = wait_experiment(base, eid)
    assert x["status"] == "completed"
    routed = [c["candidate"] for c in x["report"]["cases"]
              if c.get("candidate") and "sandbox_evaluation" in c["candidate"].get("routed", [])]
    assert routed, "no case routed through the authored workflow"
    run = call(base, "GET", f"/runs/{routed[0]['run_ids'][0]}")["data"]
    assert any(n.get("workflow_node") == "lookup" for n in run["graph"]["nodes"])


def test_every_node_form_round_trips(journey_server, page):
    base, wid = journey_server, "forms_all"
    call(base, "POST", "/workflows", {"template": True, "id": wid}, key="t-forms-all")
    open_editor(page, base, wid)

    add_node(page, "tool", "t_tool")
    pick(page, "#f-tool", "get_preferences")
    bind_ref(page, "arg-customer_id", "input.customer_id")
    pick(page, "#f-retry", "1")
    type_text(page, "#f-timeout_ms", "2000")

    add_node(page, "model", "t_model")
    pick(page, "#f-prompt_version", "grounded_recommendation_v1")
    page.fill("#bind-new", "request")
    page.click("#bind-add")
    settle(page)
    type_text(page, "#f-timeout_ms", "3000")

    add_node(page, "join", "t_join")
    add_node(page, "parallel", "t_par")
    pick(page, "#f-branches-add", "t_tool")
    pick(page, "#f-branches-add", "t_model")
    pick(page, "#f-join", "t_join")
    page.click("#wf-item-t_join")
    pick(page, "#f-requires-add", "t_tool")
    pick(page, "#f-requires-add", "t_model")

    add_node(page, "validate", "t_val")
    bind_ref(page, "f-input", "input")

    add_node(page, "wait_input", "t_wait")
    errs = page.inner_text("[data-field=fields]")
    assert "wait_input needs fields" in errs
    page.check("#f-fields >> text=budget >> xpath=.. >> input")
    settle(page)
    type_text(page, "#f-prompt", "What is your budget?")

    add_node(page, "finish", "t_fin")
    pick(page, "#f-result-mode", "literal")
    type_text(page, "#f-result", '{"ok": true}')

    add_node(page, "fallback", "t_fb")
    page.check("#f-transfer_completed_results")
    settle(page)
    type_text(page, "#f-reason", "manual handoff")

    add_node(page, "branch", "t_branch")
    pick(page, "#f-condition-kind", "any")
    pick(page, "#f-condition-0-op", "known")
    pick(page, "#f-on_true", "t_par")
    pick(page, "#f-on_false", "t_wait")
    pick(page, "#f-on_unknown", "t_fb")
    page.click("#wf-item-t_wait")
    pick(page, "#f-resume", "t_branch")
    page.click("#wf-item-t_val")
    pick(page, "#f-on_pass", "t_fin")
    pick(page, "#f-on_fail", "t_fb")
    page.click("#wf-item-t_join")
    pick(page, "#f-next", "t_val")
    page.click("#wf-item-t_tool")
    pick(page, "#f-on_error", "t_fb")
    page.click("#wf-item-t_model")
    pick(page, "#f-on_error", "t_fb")
    page.click("#wf-item-workflow")
    type_text(page, "#lim-clarification_expiry_s", "600")
    shot(page, "editor-all-forms")
    save(page)

    page.reload()
    page.wait_for_selector("#wf-node-list")
    settle(page)
    n = definition(base, wid)["definition"]["nodes"]
    assert n["t_tool"] == {"type": "tool", "tool": "get_preferences",
                           "arguments": {"customer_id": {"ref": "input.customer_id"}},
                           "retry": {"max": 1}, "timeout_ms": 2000, "on_error": "t_fb"}
    assert n["t_model"]["prompt_version"] == "grounded_recommendation_v1"
    assert n["t_model"]["inputs"] == {"request": {"ref": "input"}}
    assert n["t_model"]["timeout_ms"] == 3000 and n["t_model"]["on_error"] == "t_fb"
    assert n["t_par"] == {"type": "parallel", "branches": ["t_tool", "t_model"], "join": "t_join"}
    assert n["t_join"] == {"type": "join", "requires": ["t_tool", "t_model"], "next": "t_val"}
    assert n["t_val"]["input"] == {"ref": "input"} and n["t_val"]["on_pass"] == "t_fin"
    assert n["t_wait"] == {"type": "wait_input", "fields": ["budget"],
                           "prompt": "What is your budget?", "resume": "t_branch"}
    assert n["t_fin"] == {"type": "finish", "result": {"value": {"ok": True}}}
    assert n["t_fb"]["transfer_completed_results"] is True and n["t_fb"]["reason"] == "manual handoff"
    assert n["t_branch"]["condition"] == {"any": [{"fact": "budget_known", "op": "known",
                                                   "value": True}]}
    assert definition(base, wid)["definition"]["limits"]["clarification_expiry_s"] == 600
    page.click("#wf-item-t_wait")
    assert page.is_checked("#f-fields >> text=budget >> xpath=.. >> input")
    assert page.input_value("#f-prompt") == "What is your budget?"


def test_yaml_sync_invalid_yaml_unknown_fields_and_conflict(journey_server, page):
    base, wid = journey_server, "yaml_sync"
    page.expected_errors = ("status of 422", "status of 409")
    call(base, "POST", "/workflows", {"template": True, "id": wid}, key="t-yaml-sync")
    open_editor(page, base, wid)

    page.fill("#wf-yaml", "nodes: [unclosed")
    page.locator("#wf-yaml-state", has_text="not applied").wait_for()
    assert page.is_disabled("#wf-save")
    assert "Fix or revert the YAML" in page.inner_text("#wf-save-why")
    page.click("#wf-item-workflow")
    assert page.input_value("#wf-name") == "Grounded catalog recommendation"

    page.click("#wf-yaml-revert")
    text = page.input_value("#wf-yaml")
    text = text.replace("name: Grounded catalog recommendation", "name: Renamed in YAML")
    text += "operator_note: keep me\n"
    page.fill("#wf-yaml", text)
    page.locator("#wf-yaml-state", has_text="matches").wait_for()
    settle(page)
    page.click("#wf-item-workflow")
    assert page.input_value("#wf-name") == "Renamed in YAML"
    assert "operator_note" in page.inner_text("[data-unknown]")
    save(page)
    assert definition(base, wid)["definition"]["operator_note"] == "keep me"

    type_text(page, "#wf-name", "Mine")
    assert page.is_disabled("#wf-validate")
    theirs = definition(base, wid)
    td = theirs["definition"]
    td["name"] = "Theirs"
    call(base, "PATCH", f"/workflows/{wid}", {"definition": td,
                                              "expected_revision": theirs["revision"]})
    page.click("#wf-save")
    page.wait_for_selector("#wf-conflict")
    assert definition(base, wid)["definition"]["name"] == "Theirs"
    page.click("#wf-conflict-overwrite")
    page.locator("#wf-status", has_text="No unsaved").wait_for()
    assert definition(base, wid)["definition"]["name"] == "Mine"
    assert definition(base, wid)["definition"]["operator_note"] == "keep me"

    call(base, "POST", f"/workflows/{wid}/validate?version=1", {})
    open_editor(page, base, wid, 1)
    assert "is validated and immutable" in page.inner_text("main")
    type_text(page, "#wf-name", "Second version")
    page.click("#wf-save")
    page.wait_for_url(re.compile(r"version=2"))
    v1, v2 = definition(base, wid, 1), definition(base, wid, 2)
    assert v1["status"] == "validated" and v1["definition"]["name"] == "Mine"
    assert v2["status"] == "draft" and v2["definition"]["name"] == "Second version"
    assert v2["validation"] is None


def test_rename_delete_references_and_keyboard(journey_server, page):
    base, wid = journey_server, "refs_edit"
    call(base, "POST", "/workflows", {"template": True, "id": wid}, key="t-refs-edit")
    open_editor(page, base, wid)

    page.click("#wf-item-preferences")
    pick(page, "#arg-customer_id-mode", "ref")
    offered = page.eval_on_selector_all("#arg-customer_id option", "els => els.map(e => e.value)")
    assert "nodes.catalog.output" not in offered, "a sibling branch output must not be offered"
    pick(page, "#arg-customer_id", "input.customer_id")

    page.click("#wf-item-catalog")
    page.fill("#wf-rename", "catalog_x")
    page.click("#wf-rename-btn")
    dlg = page.wait_for_selector("dialog")
    impact = dlg.inner_text()
    assert "gather" in impact and "gathered" in impact and "rank" in impact
    page.click("dialog .dlg-foot button:has-text('Rename')")
    settle(page)
    y = page.input_value("#wf-yaml")
    assert "catalog_x:" in y and "nodes.catalog_x.output" in y and "nodes.catalog.output" not in y
    assert "draft passes validation" in status(page)

    page.click("#wf-item-preferences")
    page.click("#wf-delete")
    page.wait_for_selector("dialog")
    assert "rank" in page.inner_text("dialog")
    page.click("dialog .dlg-foot button:has-text('Delete')")
    settle(page)
    errs = page.inner_text("#wf-errors")
    assert "preferences" in errs, "dangling references must surface as validation errors"
    assert "nodes.preferences.output" in page.input_value("#wf-yaml"), "references were erased"

    page.focus("#wf-item-workflow")
    page.keyboard.press("ArrowDown")
    first = page.evaluate("document.activeElement.id")
    assert first.startswith("wf-item-") and first != "wf-item-workflow"
    assert page.inner_text("#wf-panel h3") == first[len("wf-item-"):]


def panel_fields(page):
    return set(page.eval_on_selector_all("#wf-panel .field[data-field]",
                                         "els => els.map(e => e.dataset.field)"))


def test_capabilities_drive_forms_settings_graph_and_start(journey_server, page):
    base, wid = journey_server, "caps_edit"
    caps = call(base, "GET", "/workflow-capabilities")["data"]
    call(base, "POST", "/workflows", {"template": True, "id": wid}, key="t-caps-edit")
    open_editor(page, base, wid)

    # R8.01: node types and per-type fields come from the backend descriptor
    offered = page.eval_on_selector_all("#wf-add-type option", "els => els.map(e => e.value)")
    assert [o for o in offered if o] == [t["type"] for t in caps["node_types"]]
    add_node(page, "branch", "nb")
    add_node(page, "wait_input", "nw")
    d0 = call(base, "GET", f"/workflows/{wid}")["data"]["definition"]
    by_type = {}
    for nid, n in {**d0["nodes"], "nb": {"type": "branch"}, "nw": {"type": "wait_input"}}.items():
        by_type.setdefault(n["type"], nid)
    for t in caps["node_types"]:
        page.click(f"#wf-item-{by_type[t['type']]}")
        want = {f["name"] for f in t["fields"]}
        assert panel_fields(page) == want, (t["type"], panel_fields(page), want)

    # R8.03: tool side effects/idempotency and model output schemas are shown
    add_node(page, "tool", "tw")
    labels = page.eval_on_selector_all("#f-tool option", "els => els.map(e => e.textContent)")
    assert "issue_refund (writes)" in labels and "search_catalog" in labels
    pick(page, "#f-tool", "issue_refund")
    panel = page.inner_text("#wf-panel")
    assert "automatic retries are never allowed" in panel
    assert "writes" in panel and "(idempotent)" in panel
    page.click("#wf-delete")
    page.click("dialog .dlg-foot button:has-text('Delete')")
    settle(page)
    page.click("#wf-item-compose")
    prompts = page.eval_on_selector_all("#f-prompt_version option",
                                        "els => els.map(e => e.textContent)")
    assert all("→ recommendation_result_v1" in p for p in prompts), prompts
    assert page.input_value("#f-output_schema") == caps["output_schemas"][0]

    # R8.04: nested Not group, and a typed field error for a join missing a branch
    page.click("#wf-item-nb")
    page.click("#f-condition button:has-text('Add group')")
    settle(page)
    pick(page, "#f-condition-1-kind", "not")
    for f, target in (("on_true", "rank"), ("on_false", "fallback"), ("on_unknown", "fallback")):
        pick(page, f"#f-{f}", target)
    page.click("#wf-item-gathered")
    pick(page, "#f-next", "nb")
    page.click("#f-requires button[aria-label='Remove preferences']")
    settle(page)
    page.click("#wf-item-gathered")
    assert page.locator("[data-field=requires] .err, [data-field=requires] [role=alert]").count() \
        or "gathered" in page.inner_text("#wf-errors"), "join without its branch must error"
    pick(page, "#f-requires-add", "preferences")

    # R8.05: fallback adapter and its remaining-budget behaviour
    page.click("#wf-item-fallback")
    assert page.input_value("#f-adapter") == caps["adapters"][0]["name"]
    assert caps["adapters"][0]["budget"] in page.inner_text("#wf-panel")

    # R8.06: graph selection and start node
    page.click("#wf-item-nw")
    page.click("#wf-delete")
    page.click("dialog .dlg-foot button:has-text('Delete')")
    settle(page)
    page.locator(".wf-graph svg .g-node[data-id='rank']").click()
    assert page.inner_text("#wf-panel h3") == "rank"
    page.click("#wf-set-start")
    settle(page)
    assert "start: rank" in page.input_value("#wf-yaml")
    assert "start" in page.inner_text("#wf-item-rank")

    # R8.02: metadata, schemas, limits (with a typed error) and the eligibility builder
    page.click("#wf-item-workflow")
    pick(page, "#wf-start", "gather")
    assert "start: gather" in page.input_value("#wf-yaml")
    assert set(page.eval_on_selector_all("#wf-input_schema option",
                                         "els => els.map(e => e.value)")) == set(caps["input_schemas"])
    type_text(page, "#wf-family-version", "2")
    type_text(page, "#lim-deadline_ms", "0")
    page.click("#wf-item-workflow")
    assert "deadline_ms" in page.inner_text("[data-field=limits]"), "limit error shown in place"
    type_text(page, "#lim-deadline_ms", "12000")
    page.click("#wf-elig-add")
    settle(page)
    pick(page, "#wf-elig-3-op", "known")
    assert "draft passes validation" in status(page), page.inner_text("#wf-errors")
    save(page)

    d = definition(base, wid)["definition"]
    assert d["start"] == "gather" and d["family"]["version"] == 2
    assert d["limits"]["deadline_ms"] == 12000
    assert d["eligibility"]["all"][3]["op"] == "known"
    assert d["nodes"]["nb"]["condition"]["all"][1] == {"not": {
        "fact": d["nodes"]["nb"]["condition"]["all"][0]["fact"], "op": "eq", "value": True}}
    assert d["nodes"]["gathered"] == {"type": "join", "requires": ["catalog", "preferences"],
                                      "next": "nb"}
    assert d["nodes"]["nb"]["on_true"] == "rank"
    assert d["nodes"]["fallback"]["adapter"] == caps["adapters"][0]["name"]
    assert "nw" not in d["nodes"]
    ids = set(page.eval_on_selector_all(".wf-graph svg .g-node", "els => els.map(e => e.dataset.id)"))
    assert ids == set(d["nodes"]), (ids, set(d["nodes"]))
    shot(page, "editor-capabilities")


def test_editor_phone_layout(journey_server, page):
    base = journey_server
    call(base, "POST", "/workflows", {"template": True, "id": "phone_edit"}, key="t-phone")
    page.set_viewport_size({"width": 390, "height": 844})
    open_editor(page, base, "phone_edit")
    page.click("#wf-item-catalog")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    shot(page, "editor-phone")
