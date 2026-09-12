"""M5 tests: rule engines, proxy integration, isolation, latency."""
import json
import threading
import time


from aelio.constraints import load_spec
from aelio_gate.gate import Gate
from aelio_gate.proxy import GateProxy

SPEC = """
version: 1
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
  - id: R-02
    type: prohibition
    never: escalate_to_human
    after: close_ticket
  - id: R-03
    type: value
    assert: issue_refund.amount <= issue_refund.order_total
  - id: R-04
    type: freshness
    fact: check_inventory.count
    max_age: 60s
    before: reserve_stock
  - id: C-01
    type: cost
    per_case_tokens: 50000
  - id: C-02
    type: cost
    max_tool_repeats: 2
"""


def mk_gate():
    return Gate(load_spec(SPEC))


# ------------------------------------------------------- table-driven rules

def test_precedence_blocks_then_allows():
    g = mk_gate()
    d = g.check_call("s1", "issue_refund", {"amount": 10, "order_total": 20})
    assert d.blocked and d.rule_id == "R-01"
    assert "verify_eligibility" in d.error_payload()["suggestion"]
    g.record_tool("s1", "verify_eligibility")
    assert not g.check_call("s1", "issue_refund",
                            {"amount": 10, "order_total": 20}).blocked


def test_prohibition_after_close():
    g = mk_gate()
    assert not g.check_call("s1", "escalate_to_human").blocked
    g.record_tool("s1", "close_ticket")
    d = g.check_call("s1", "escalate_to_human")
    assert d.blocked and d.rule_id == "R-02"


def test_value_rule_checks_args_and_ledger():
    g = mk_gate()
    g.record_tool("s1", "verify_eligibility")
    ok = g.check_call("s1", "issue_refund", {"amount": 50, "order_total": 60})
    bad = g.check_call("s1", "issue_refund", {"amount": 90, "order_total": 60})
    assert not ok.blocked
    assert bad.blocked and bad.rule_id == "R-03"


def test_freshness_blocks_stale_and_unread():
    g = mk_gate()
    t0 = 1_000_000_000_000_000_000
    unread = g.check_call("s1", "reserve_stock", ts_ns=t0)
    assert unread.blocked and unread.rule_id == "R-04"
    g.record_tool("s1", "check_inventory", {"count": 4}, ts_ns=t0)
    fresh = g.check_call("s1", "reserve_stock", ts_ns=t0 + 30 * 10**9)
    stale = g.check_call("s1", "reserve_stock", ts_ns=t0 + 200 * 10**9)
    assert not fresh.blocked
    assert stale.blocked and stale.rule_id == "R-04"


def test_token_ceiling():
    g = mk_gate()
    g.record_llm("s1", 30_000, 500)
    assert not g.check_call("s1", "lookup_order").blocked
    g.record_llm("s1", 25_000, 500)
    d = g.check_call("s1", "lookup_order")
    assert d.blocked and d.rule_id == "C-01"


def test_repeat_cap():
    g = mk_gate()
    for _ in range(2):
        assert not g.check_call("s1", "web_search").blocked
        g.record_tool("s1", "web_search")
    d = g.check_call("s1", "web_search")
    assert d.blocked and d.rule_id == "C-02"
    g.record_tool("s1", "lookup_order")   # run broken -> allowed again
    assert not g.check_call("s1", "web_search").blocked


# --------------------------------------------------------------- pre-call

def test_filter_tools_withholds_until_precedence_met():
    g = mk_gate()
    tools = ["lookup_order", "verify_eligibility", "issue_refund", "close_ticket"]
    assert "issue_refund" not in g.filter_tools("s1", tools)
    g.record_tool("s1", "verify_eligibility")
    assert "issue_refund" in g.filter_tools("s1", tools)
    g.record_tool("s1", "close_ticket")
    assert "escalate_to_human" not in g.filter_tools("s1", tools + ["escalate_to_human"])


# ------------------------------------------------------------- integration

def test_proxy_end_to_end_block_and_recover():
    g = mk_gate()
    served = []
    proxy = GateProxy(
        g,
        list_tools=lambda: ["lookup_order", "verify_eligibility", "issue_refund"],
        call_tool=lambda t, a: served.append(t) or {"content": [{"type": "text", "text": "ok"}]})

    listed = proxy.handle("ses1", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = [t["name"] for t in listed["result"]["tools"]]
    assert "issue_refund" not in names, "unearned tool must not be offered"

    blocked = proxy.handle("ses1", {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                    "params": {"name": "issue_refund",
                                               "arguments": {"amount": 5, "order_total": 9}}})
    assert blocked["result"]["isError"] is True
    payload = json.loads(blocked["result"]["content"][0]["text"])
    assert payload["error"] == "constraint_violation"
    assert payload["recoverable"] is True and payload["rule"] == "R-01"
    assert served == [], "a blocked call must never reach the tool server"

    # the model recovers: verifies, then retries
    proxy.handle("ses1", {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "verify_eligibility"}})
    ok = proxy.handle("ses1", {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "issue_refund",
                                          "arguments": {"amount": 5, "order_total": 9}}})
    assert "isError" not in ok["result"]
    assert served == ["verify_eligibility", "issue_refund"]

    spans = g.decision_spans("ses1")
    decisions = [s for s in spans if s["name"] == "aelio.gate.decision"]
    assert [s["name"] for s in decisions] == ["aelio.gate.decision"] * 3
    verdicts = [a["value"]["stringValue"] for s in decisions for a in s["attributes"]
                if a["key"] == "aelio.gate.verdict"]
    assert verdicts == ["block", "allow", "allow"]

    # the audit record also carries the surface the session was offered, which
    # is the only place the tools that never fired are observable
    inv = [s for s in spans if s["name"] == "aelio.gate.inventory"]
    assert len(inv) == 1
    offered = json.loads(next(a["value"]["stringValue"] for a in inv[0]["attributes"]
                              if a["key"] == "aelio.gate.tools_offered"))
    assert "issue_refund" in offered and "verify_eligibility" in offered


def test_unknown_method_is_clean_error_not_crash():
    proxy = GateProxy(mk_gate(), lambda: [], lambda t, a: {})
    resp = proxy.handle("s", {"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
    assert resp["error"]["code"] == -32601


# ------------------------------------------------- isolation and latency

def test_100_parallel_sessions_are_isolated():
    g = mk_gate()
    errors = []

    def worker(i):
        sid = f"s{i}"
        try:
            for _ in range(20):
                assert g.check_call(sid, "issue_refund").blocked  # no verify yet
            g.record_tool(sid, "verify_eligibility")
            assert not g.check_call(sid, "issue_refund").blocked
            if i % 2:
                g.record_tool(sid, "close_ticket")
                assert g.check_call(sid, "escalate_to_human").blocked
        except AssertionError as e:  # pragma: no cover
            errors.append((i, e))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(100)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # cross-session leakage check: an untouched session still blocks
    assert g.check_call("fresh", "issue_refund").blocked


def test_decision_latency_p99_under_5ms():
    g = mk_gate()
    g.record_tool("s1", "verify_eligibility")
    times = []
    for i in range(5000):
        t0 = time.perf_counter()
        g.check_call("s1", "issue_refund", {"amount": 5, "order_total": 9})
        times.append(time.perf_counter() - t0)
    times.sort()
    p99 = times[int(len(times) * 0.99)]
    assert p99 < 0.005, f"gate p99 {p99 * 1000:.2f}ms exceeds the 5ms budget"
