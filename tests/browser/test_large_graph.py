"""Large run graphs collapse to at most 200 visible nodes and stay fully reachable."""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

from browser.support import call, shot

REPEATS, TURNS = 250, 150
RETRIED_TURN, UNENDED_TURN = 40, 60


def _a(k, v):
    if isinstance(v, int) and not isinstance(v, bool):
        return {"key": k, "value": {"intValue": str(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


def _big_trace(rid: str, repeats: int = REPEATS, turns: int = TURNS) -> list[dict]:
    trace, root = "ab" * 16, "cd" * 8
    ident = [_a("aelio.run_id", rid), _a("aelio.task_id", f"task-{rid}"),
             _a("aelio.session_id", f"ses-{rid}")]
    t = time.time_ns() - 10_000_000_000
    spans = [{"traceId": trace, "spanId": root, "name": "invoke_agent big",
              "startTimeUnixNano": str(t), "endTimeUnixNano": str(t + 9_000_000_000),
              "attributes": ident + [_a("gen_ai.operation.name", "invoke_agent"),
                                     _a("aelio.family", "product_recommendation"),
                                     _a("aelio.run.status", "completed")]}]
    n = 1

    def span(name, attrs, status=None, ended=True):
        nonlocal n, t
        t += 1_000_000
        spans.append({"traceId": trace, "spanId": f"{n:016x}", "parentSpanId": root,
                      "name": name, "startTimeUnixNano": str(t),
                      **({"endTimeUnixNano": str(t + 500_000)} if ended else {}),
                      "attributes": ident + attrs, **({"status": status} if status else {})})
        n += 1

    for _ in range(repeats):
        span("execute_tool get_shipping", [_a("gen_ai.operation.name", "execute_tool"),
                                           _a("gen_ai.tool.name", "get_shipping")])
    for k in range(turns):
        span("chat m", [_a("gen_ai.operation.name", "chat"),
                        _a("gen_ai.request.model", "fixture-model"),
                        _a("gen_ai.usage.input_tokens", 100), _a("gen_ai.usage.output_tokens", 10)])
        tool = "needle_audit" if k == 97 else "search_catalog"
        span(f"execute_tool {tool}", [_a("gen_ai.operation.name", "execute_tool"),
                                      _a("gen_ai.tool.name", tool)]
             + ([_a("aelio.attempt", 2)] if k == RETRIED_TURN else []),
             {"code": 2, "message": "audit rejected"} if tool == "needle_audit" else None,
             ended=k != UNENDED_TURN)
    return spans


def _ingest(base, rid, **shape):
    body = json.dumps({"resourceSpans": [{"resource": {"attributes": [
        _a("service.name", "big-agent")]}, "scopeSpans": [{"spans": _big_trace(rid, **shape)}]}]}
                      ).encode()
    req = urllib.request.Request(base + "/v1/traces", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    assert json.load(urllib.request.urlopen(req))["aelio"]["status"]
    for _ in range(200):
        try:
            return call(base, "GET", f"/runs/{urllib.parse.quote('otlp:' + rid, safe='')}")["data"]
        except AssertionError:
            time.sleep(0.1)
    raise AssertionError("large run never became visible")


def focused(page, node_id, timeout=10.0):
    """Keyboard focus is on the revealed node (polled: the console's CSP forbids eval)."""
    deadline, seen = time.time() + timeout, None
    while time.time() < deadline:
        seen = page.evaluate("() => document.activeElement && document.activeElement.dataset"
                             " ? document.activeElement.dataset.id || null : null")
        if seen == node_id:
            return
        time.sleep(0.1)
    raise AssertionError(f"focus is on {seen!r}, not the revealed node {node_id!r}")


def test_large_graph_collapse_expand_search_reveal_table_and_export(page, journey_server, tmp_path):
    base = journey_server
    run = _ingest(base, "big-graph-1")
    total = len(run["graph"]["nodes"])
    assert total > 500, total
    needle = next(n["id"] for n in run["graph"]["nodes"] if n.get("name") == "needle_audit")
    page.goto(f"{base}/app/runs/{urllib.parse.quote('otlp:big-graph-1', safe='')}")
    note = page.locator(".graph-collapse")
    note.wait_for()
    assert int(note.get_attribute("data-total")) == total
    visible = int(note.get_attribute("data-visible"))
    assert visible <= 200
    assert page.locator("svg .g-node").count() == visible
    shot(page, "large-graph-collapsed")

    # Hidden retries and unknown outcomes stay disclosed on their collapsed groups.
    retried = page.locator("svg .g-node.group.retried")
    assert retried.count() == 1 and "1 retry" in retried.get_attribute("aria-label")
    unknown = page.locator("svg .g-node.group.unknown")
    assert unknown.count() == 1 and "1 unknown" in unknown.get_attribute("aria-label")
    assert unknown.locator(".g-badge-t").text_content() == "?"
    hidden = {n["id"] for n in run["graph"]["nodes"] if n.get("attempt") == 2 or
              (n.get("status") == "unset" and n.get("end_ns") is None)}
    assert len(hidden) == 2 and not any(
        page.locator(f"svg .g-node[data-id='{h}']").count() for h in hidden)

    # Grouping is deterministic: the same groups come back after a reload.
    def ids():
        return page.eval_on_selector_all("svg .g-node", "els => els.map(e => e.dataset.id)")

    before = ids()
    page.reload()
    page.locator(".graph-collapse").wait_for()
    assert ids() == before

    # A group too large to draw opens a paginated member list instead.
    big = page.locator("svg .g-node.group", has_text=f"Turn 1 · {REPEATS} ops").first
    big.click()
    drawer = page.locator("section[aria-label^='Members of']")
    drawer.wait_for()
    assert drawer.locator("ol li").count() == 50
    drawer.locator("button:has-text('Next')").click()
    page.locator("section[aria-label^='Members of'] ol[start='51']").wait_for()
    drawer.locator("button:has-text('Close')").click()
    assert int(page.locator(".graph-collapse").get_attribute("data-visible")) <= 200

    # Expanding a drawable group keeps the visible count bounded.
    page.locator("svg .g-node.group").nth(3).click()
    page.locator(".graph-collapse button:has-text('Collapse all')").wait_for()
    assert int(page.locator(".graph-collapse").get_attribute("data-visible")) <= 200
    assert page.locator("svg .g-node").count() <= 200
    page.locator(".graph-collapse button:has-text('Collapse all')").click()

    # The hidden failure is disclosed on its collapsed group; search reveals and selects it.
    assert page.locator(f"svg .g-node[data-id='{needle}']").count() == 0
    failed_group = page.locator("svg .g-node.group.error")
    assert failed_group.count() == 1
    assert "1 error" in failed_group.get_attribute("aria-label")
    search = page.locator("input[aria-label='Find node in graph']")
    search.fill("needle_audit")
    page.locator("svg .g-node.group.hit").first.wait_for()
    search.press("Enter")
    page.locator(f"svg .g-node[data-id='{needle}'].selected.error").wait_for()
    page.locator(".drawer h3", has_text="needle_audit").wait_for()
    focused(page, needle)
    assert "op=" in page.url
    assert int(page.locator(".graph-collapse").get_attribute("data-visible")) <= 200
    shot(page, "large-graph-revealed")

    # Deep link to a hidden operation reveals it on load.
    page.goto(page.url)
    page.locator(f"svg .g-node[data-id='{needle}'].selected").wait_for()
    focused(page, needle)

    # Accessible table lists every operation across pages, with its group.
    page.locator("button[aria-label='Show accessible table']").click()
    pager = page.locator(".graph .meta", has_text="Operations 1–100 of")
    pager.wait_for()
    assert f"of {total}" in pager.inner_text()
    assert page.locator(".graph table tbody tr").count() == 100
    page.locator(".graph button:has-text('Next')").first.click()
    page.locator(".graph .meta", has_text="Operations 101–200").first.wait_for()
    groups = page.eval_on_selector_all(".graph table tbody tr td:nth-child(4)",
                                       "els => els.map(e => e.textContent)")
    assert any(g != "—" for g in groups)
    page.locator("button[aria-label='Show graph']").click()

    # Exports: visible view as SVG, complete data as JSON.
    with page.expect_download() as dl:
        page.locator("button[aria-label='Export the visible view as SVG']").click()
    svg_text = open(dl.value.path()).read()
    assert svg_text.count('class="g-node') <= 200
    with page.expect_download() as dl:
        page.locator("button[aria-label='Export the complete graph data as JSON']").click()
    exported = json.load(open(dl.value.path()))
    assert len(exported["nodes"]) == total
    assert {n["id"] for n in exported["nodes"]} == {n["id"] for n in run["graph"]["nodes"]}

    # Collapsing, expanding, search and export are views; stored identity and metrics stay put.
    after = call(base, "GET", f"/runs/{urllib.parse.quote('otlp:big-graph-1', safe='')}")["data"]
    for key in ("exec_variant", "tool_variant", "identity_status", "revision", "model_calls",
                "tool_attempts", "tokens", "latency", "cost"):
        assert after[key] == run[key], (key, run[key], after[key])
    assert len(after["graph"]["nodes"]) == total
    assert len(after["graph"]["edges"]) == len(run["graph"]["edges"])


def test_expanding_at_the_limit_opens_members_instead_of_exceeding_it(page, journey_server):
    base = journey_server
    run = _ingest(base, "big-graph-limit", repeats=0, turns=200)
    assert len(run["graph"]["nodes"]) == 400
    page.goto(f"{base}/app/runs/{urllib.parse.quote('otlp:big-graph-limit', safe='')}")
    note = page.locator(".graph-collapse")
    note.wait_for()
    assert int(note.get_attribute("data-visible")) == 200
    for i in (0, 57, 199):
        node = page.locator("svg .g-node.group").nth(i)
        node.focus()
        node.press("Enter")
        drawer = page.locator("section[aria-label^='Members of']")
        drawer.wait_for()
        assert drawer.locator("ol li").count() == 2
        assert page.locator("svg .g-node").count() <= 200
        assert int(page.locator(".graph-collapse").get_attribute("data-visible")) <= 200
        drawer.locator("button:has-text('Close')").click()
