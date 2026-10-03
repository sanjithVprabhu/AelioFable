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
         "--", sys.executable, "examples/fake_mcp_server.py"],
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


# ------------------------------------------------- conversation scoping
# `tools/call` carries no conversation id of its own, so rule state used to
# accumulate for the life of the proxy process: once `verify_eligibility` had
# run for one customer, R-01 was satisfied for every customer after them. The
# demos never caught it because they call the Gate library directly with a real
# per-case id; only the shipped MCP path was affected.

@pytest.fixture()
def gate_proc(tmp_path):
    """Spawn the real entry point with extra flags."""
    procs = []

    def spawn(*extra):
        spec = tmp_path / f"rules{len(procs)}.yaml"
        spec.write_text(SPEC)
        calls = tmp_path / f"calls{len(procs)}.log"
        proc = subprocess.Popen(
            [sys.executable, "-m", "aelio_gate.server", "--spec", str(spec),
             "--quiet", *extra, "--", sys.executable, "examples/fake_mcp_server.py"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1,
            env={"AELIO_TEST_CALLS": str(calls), "PATH": "/usr/bin:/bin",
                 "PYTHONPATH": "."})
        procs.append(proc)
        state = {"id": 0}

        def rpc(method, params=None, conversation=None):
            state["id"] += 1
            params = dict(params or {})
            if conversation is not None:
                params["_meta"] = {"aelio/session": conversation}
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": state["id"],
                                         "method": method, "params": params}) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())

        return rpc, calls

    yield spawn
    for p in procs:
        p.stdin.close()
        p.wait(timeout=10)


def _is_blocked(reply, rule=None):
    if "isError" not in reply["result"]:
        return False
    if rule is None:
        return True
    return json.loads(reply["result"]["content"][0]["text"])["rule"] == rule


def test_precedence_does_not_carry_between_conversations(gate_proc):
    """The bug: customer B's unverified refund rode on customer A's check."""
    rpc, calls = gate_proc()
    rpc("tools/call", {"name": "verify_eligibility"}, conversation="conv-A")
    assert not _is_blocked(rpc("tools/call", {"name": "issue_refund"},
                               conversation="conv-A"))
    # a different customer, no verification of their own
    assert _is_blocked(rpc("tools/call", {"name": "issue_refund"},
                           conversation="conv-B"), "R-01")
    assert executed(calls) == ["verify_eligibility", "issue_refund"]


def test_conversations_may_interleave(gate_proc):
    """Two conversations in flight at once must not satisfy each other."""
    rpc, _ = gate_proc()
    rpc("tools/call", {"name": "verify_eligibility"}, conversation="A")
    assert _is_blocked(rpc("tools/call", {"name": "issue_refund"},
                           conversation="B"), "R-01")
    rpc("tools/call", {"name": "verify_eligibility"}, conversation="B")
    assert not _is_blocked(rpc("tools/call", {"name": "issue_refund"},
                               conversation="A"))
    assert not _is_blocked(rpc("tools/call", {"name": "issue_refund"},
                               conversation="B"))


def test_repeat_cap_counts_per_conversation_not_per_process(gate_proc):
    rpc, _ = gate_proc()
    for _ in range(2):
        rpc("tools/call", {"name": "lookup_order"}, conversation="A")
    # a third in A is capped; the first in B is not
    assert _is_blocked(rpc("tools/call", {"name": "lookup_order"},
                           conversation="A"), "C-02")
    assert not _is_blocked(rpc("tools/call", {"name": "lookup_order"},
                               conversation="B"))


def test_tools_list_is_filtered_for_the_asking_conversation(gate_proc):
    rpc, _ = gate_proc()
    rpc("tools/call", {"name": "verify_eligibility"}, conversation="A")
    in_a = [t["name"] for t in rpc("tools/list", conversation="A")["result"]["tools"]]
    in_b = [t["name"] for t in rpc("tools/list", conversation="B")["result"]["tools"]]
    assert "issue_refund" in in_a, "A earned it"
    assert "issue_refund" not in in_b, "B did not"


def test_initialize_resets_state_for_the_unscoped_fallback(gate_proc):
    """Without a conversation id the best available boundary is the MCP
    handshake, and it must actually clear state."""
    rpc, _ = gate_proc()
    rpc("tools/call", {"name": "verify_eligibility"})
    assert not _is_blocked(rpc("tools/call", {"name": "issue_refund"}))
    rpc("initialize")
    assert _is_blocked(rpc("tools/call", {"name": "issue_refund"}), "R-01")


def test_require_session_refuses_calls_it_cannot_scope(gate_proc):
    """The compliance setting: an allow that cannot be tied to a conversation
    is an allow nobody can stand behind."""
    rpc, calls = gate_proc("--require-session")
    r = rpc("tools/call", {"name": "lookup_order"})
    assert r["result"]["isError"] is True
    payload = json.loads(r["result"]["content"][0]["text"])
    assert payload["rule"] == "AELIO-SESSION"
    assert payload["recoverable"] is False
    assert executed(calls) == [], "nothing reaches the tool server unscoped"
    # the same call scoped to a conversation goes through
    assert not _is_blocked(rpc("tools/call", {"name": "lookup_order"},
                               conversation="conv-1"))
    assert executed(calls) == ["lookup_order"]


def test_a_custom_meta_key_is_honoured(gate_proc):
    rpc, _ = gate_proc("--session-meta-key", "x/convo")
    state = {"n": 100}

    def call(tool, convo):
        state["n"] += 1
        return rpc("tools/call", {"name": tool, "_meta": {"x/convo": convo}})

    call("verify_eligibility", "A")
    assert not _is_blocked(call("issue_refund", "A"))
    assert _is_blocked(call("issue_refund", "B"), "R-01")
