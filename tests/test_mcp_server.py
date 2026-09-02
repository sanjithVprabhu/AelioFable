"""The gate as a real MCP server: JSON-RPC over stdio, against a live upstream.

These drive the shipped entry point as a subprocess and talk to it over pipes —
no in-process shortcuts — so what is tested is what a harness would run.
"""
import json
import subprocess
import sys

import pytest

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
  - id: C-02
    type: cost
    max_tool_repeats: 2
"""


@pytest.fixture()
def gated(tmp_path):
    spec = tmp_path / "rules.yaml"
    spec.write_text(SPEC)
    calls = tmp_path / "calls.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "aelio_gate.server", "--spec", str(spec), "--quiet",
         "--", sys.executable, "tests/fake_mcp_server.py"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1, env={"AELIO_TEST_CALLS": str(calls), "PATH": "/usr/bin:/bin",
                                   "PYTHONPATH": "."})

    def rpc(method, params=None, mid=[0]):
        mid[0] += 1
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid[0], "method": method,
                                     "params": params or {}}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    yield rpc, calls, proc
    proc.stdin.close()
    proc.wait(timeout=10)


def executed(calls_path):
    return calls_path.read_text().split() if calls_path.exists() else []


def test_initialize_passes_through(gated):
    rpc, _, _ = gated
    r = rpc("initialize")
    assert r["result"]["serverInfo"]["name"] == "fake-shop"


def test_tools_list_is_filtered_then_unfiltered(gated):
    rpc, _, _ = gated
    names = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
    assert "issue_refund" not in names, "unearned tool must not be offered"
    assert "lookup_order" in names and "verify_eligibility" in names

    rpc("tools/call", {"name": "verify_eligibility", "arguments": {}})
    names2 = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
    assert "issue_refund" in names2, "tool appears once its precondition is met"


def test_blocked_call_never_reaches_the_tool_server(gated):
    rpc, calls, _ = gated
    r = rpc("tools/call", {"name": "issue_refund",
                           "arguments": {"amount": 5, "order_total": 9}})
    assert r["result"]["isError"] is True
    payload = json.loads(r["result"]["content"][0]["text"])
    assert payload["rule"] == "R-01" and payload["recoverable"] is True
    assert "verify_eligibility" in payload["suggestion"]
    assert executed(calls) == [], "the upstream server must never have seen it"


def test_model_recovers_and_the_call_then_succeeds(gated):
    rpc, calls, _ = gated
    blocked = rpc("tools/call", {"name": "issue_refund", "arguments": {}})
    assert blocked["result"]["isError"] is True
    rpc("tools/call", {"name": "verify_eligibility", "arguments": {}})
    ok = rpc("tools/call", {"name": "issue_refund", "arguments": {}})
    assert "isError" not in ok["result"]
    assert executed(calls) == ["verify_eligibility", "issue_refund"]


def test_prohibition_after_state_changes(gated):
    rpc, calls, _ = gated
    assert "isError" not in rpc("tools/call", {"name": "escalate_to_human"})["result"]
    rpc("tools/call", {"name": "close_ticket"})
    after = rpc("tools/call", {"name": "escalate_to_human"})
    assert after["result"]["isError"] is True
    assert json.loads(after["result"]["content"][0]["text"])["rule"] == "R-02"
    assert executed(calls) == ["escalate_to_human", "close_ticket"]


def test_repeat_cap_over_the_wire(gated):
    rpc, calls, _ = gated
    for _ in range(2):
        rpc("tools/call", {"name": "lookup_order", "arguments": {"order_id": 1}})
    third = rpc("tools/call", {"name": "lookup_order", "arguments": {"order_id": 1}})
    assert third["result"]["isError"] is True
    assert json.loads(third["result"]["content"][0]["text"])["rule"] == "C-02"
    assert executed(calls) == ["lookup_order", "lookup_order"]


def test_unknown_method_relays_upstream_error(gated):
    rpc, _, _ = gated
    r = rpc("resources/list")
    assert r["error"]["code"] == -32601
