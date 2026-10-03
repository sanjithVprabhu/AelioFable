"""MCP gate and platform policy share one prerequisite semantics.

Drives the shipped `aelio_gate.server` entry point over stdio against a real
upstream process, then runs the same decision vectors through the platform
`PolicyGate` (catalog receipts) and the MCP `Gate` (FactStore) so the two
adapters cannot drift.
"""
import json
import subprocess
import sys
import time

import pytest

from aelio.catalog import Catalog
from aelio.constraints import SpecError, load_spec
from aelio.control import PolicyGate
from aelio.policycore import FactStore, evaluate_rule
from aelio_gate.gate import Gate, translate

SPEC = """
version: 1
constraints:
  - id: P-1
    type: precedence
    require: verify_eligibility
    before: issue_refund
    resource: order_id
    success: {field: eligible, op: eq, value: true}
    max_age: 60s
"""
PRED = "verify_eligibility:success"


def _spawn(tmp_path, *extra, rich=False, tag="0"):
    spec = tmp_path / f"rules{tag}.yaml"
    spec.write_text(SPEC)
    calls = tmp_path / f"calls{tag}.log"
    env = {"AELIO_TEST_CALLS": str(calls), "PATH": "/usr/bin:/bin", "PYTHONPATH": "."}
    if rich:
        env["AELIO_TEST_RICH_LIST"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "aelio_gate.server", "--spec", str(spec), "--quiet", *extra,
         "--", sys.executable, "examples/fake_mcp_server.py"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1, env=env)
    state = {"id": 0}

    def rpc(method, params=None, task=None, session="conv-1", raw_meta=None):
        state["id"] += 1
        params = dict(params or {})
        meta = dict(raw_meta) if raw_meta is not None else {"aelio/session": session}
        if task is not None:
            meta["aelio/task"] = task
        params["_meta"] = meta
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": state["id"], "method": method,
                                     "params": params}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def close():
        proc.stdin.close()
        proc.wait(timeout=10)

    return rpc, calls, close


@pytest.fixture()
def gate(tmp_path):
    made = []

    def spawn(*extra, rich=False):
        rpc, calls, close = _spawn(tmp_path, *extra, rich=rich, tag=str(len(made)))
        made.append(close)
        return rpc, calls

    yield spawn
    for close in made:
        close()


def executed(calls):
    return calls.read_text().split() if calls.exists() else []


def blocked(reply):
    res = reply.get("result") or {}
    if res.get("isError") is not True:
        return False
    try:
        return json.loads(res["content"][0]["text"]).get("error") == "constraint_violation"
    except (ValueError, KeyError, IndexError):
        return False


def verify(rpc, mode, order="ord_1", task="T1"):
    return rpc("tools/call", {"name": "verify_eligibility",
                              "arguments": {"order_id": order, "mode": mode}}, task=task)


def refund(rpc, order="ord_1", task="T1", args=None):
    return rpc("tools/call", {"name": "issue_refund",
                              "arguments": args if args is not None else {"order_id": order}},
               task=task)


# ---------------------------------------------------------------- over the wire

def test_enforce_list_then_call_round_trip(gate):
    rpc, calls = gate()
    names = [t["name"] for t in rpc("tools/list", task="T1")["result"]["tools"]]
    assert "issue_refund" not in names
    verify(rpc, "eligible")
    names = [t["name"] for t in rpc("tools/list", task="T1")["result"]["tools"]]
    assert "issue_refund" in names
    assert not blocked(refund(rpc))
    assert executed(calls) == ["verify_eligibility", "issue_refund"]


def test_observe_forwards_exact_inventory(gate):
    """Observation never edits the offer: same tools, order, schemas, cursor."""
    upstream = json.loads(subprocess.run(
        [sys.executable, "examples/fake_mcp_server.py"],
        input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
        capture_output=True, text=True, env={"AELIO_TEST_RICH_LIST": "1",
                                             "PATH": "/usr/bin:/bin"}).stdout)
    rpc, calls = gate("--observe", rich=True)
    through = rpc("tools/list", task="T1")
    assert through["result"] == upstream["result"]
    assert through["result"]["nextCursor"] == "page-2"
    # an unverified refund is allowed through in observe mode and reaches upstream
    assert not blocked(refund(rpc))
    assert executed(calls) == ["issue_refund"]


def test_direct_call_without_listing_is_still_checked(gate):
    rpc, calls = gate()
    assert blocked(refund(rpc))
    assert executed(calls) == []


@pytest.mark.parametrize("mode", ["is_error", "rpc_error", "ineligible", "malformed", "prose"])
def test_failed_or_unverifiable_prerequisite_grants_nothing(gate, mode):
    rpc, calls = gate()
    verify(rpc, mode)
    assert blocked(refund(rpc)), f"{mode} must not satisfy the prerequisite"
    assert executed(calls) == ["verify_eligibility"]


def test_wrong_order_wrong_task_wrong_resource(gate):
    rpc, calls = gate()
    assert blocked(refund(rpc))                       # before verification
    verify(rpc, "eligible", order="ord_1", task="T1")
    assert blocked(refund(rpc, order="ord_2", task="T1")), "other resource"
    assert blocked(refund(rpc, order="ord_1", task="T2")), "other task"
    assert not blocked(refund(rpc, order="ord_1", task="T1")), "same task and resource"
    assert executed(calls).count("issue_refund") == 1


def test_missing_resource_identity_blocks(gate):
    rpc, calls = gate()
    verify(rpc, "eligible")
    for args in ({}, {"order_id": ""}, {"order_id": None}, {"order_id": {"x": 1}}):
        assert blocked(refund(rpc, args=args)), args
    assert "issue_refund" not in executed(calls)


def test_new_handshake_revokes_unscoped_session_facts(gate):
    rpc, calls = gate()
    rpc("tools/call", {"name": "verify_eligibility",
                       "arguments": {"order_id": "ord_1", "mode": "eligible"}}, raw_meta={})
    assert not blocked(rpc("tools/call", {"name": "issue_refund",
                                          "arguments": {"order_id": "ord_1"}}, raw_meta={}))
    rpc("initialize", raw_meta={})
    assert blocked(rpc("tools/call", {"name": "issue_refund",
                                      "arguments": {"order_id": "ord_1"}}, raw_meta={}))


def test_restart_with_file_backed_facts(tmp_path):
    facts = tmp_path / "facts.db"
    rpc, calls, close = _spawn(tmp_path, "--facts", str(facts), tag="a")
    verify(rpc, "eligible")
    close()
    rpc, calls, close = _spawn(tmp_path, "--facts", str(facts), tag="b")
    try:
        assert not blocked(refund(rpc)), "fact survives the restart"
        assert blocked(refund(rpc, order="ord_9")), "but only for its resource"
    finally:
        close()
    rpc, calls, close = _spawn(tmp_path, tag="c")      # in-memory: no continuity
    try:
        assert blocked(refund(rpc))
    finally:
        close()


# ------------------------------------------------------------ library details

def test_record_result_outcome_classes_and_receipts():
    g = Gate(load_spec(SPEC))
    ok = {"result": {"structuredContent": {"eligible": True}}}
    cases = [({"error": {"code": 1}}, "rpc_error"),
             ({"result": {"isError": True, "content": []}}, "is_error"),
             ({"result": {"structuredContent": {"eligible": False}}}, "business_false"),
             ({"result": {"content": [{"type": "text", "text": "fine"}]}}, "malformed_or_prose"),
             (ok, "completed")]
    for msg, want in cases:
        assert g.record_result("s", "verify_eligibility", {"order_id": "o"}, msg,
                               task_id="T") == want
    assert [r["outcome"] for r in g.facts.receipts()] == [w for _, w in cases]


def test_capabilities_label_guarantees():
    rules = load_spec(SPEC + """
  - id: P-2
    type: precedence
    require: lookup_order
    before: close_ticket
""")
    caps = {c["rule"]: c for c in Gate(rules).capabilities()}
    assert caps["P-1"]["guarantee"] == "verified_scoped"
    assert caps["P-2"]["guarantee"] == "completed_in_task"
    assert caps["P-1"]["restart_continuity"] is False


def test_spec_rejects_bad_success_predicate():
    bad = SPEC.replace("op: eq", "op: matches")
    with pytest.raises(SpecError):
        load_spec(bad)
    with pytest.raises(SpecError):
        load_spec(SPEC.replace("resource: order_id", "resource: ''"))


def test_schema_binding_invalidates_old_facts():
    store = FactStore()
    old = Gate(load_spec(SPEC), store, schema_version="v1")
    old.record_result("s", "verify_eligibility", {"order_id": "o"},
                      {"result": {"structuredContent": {"eligible": True}}}, task_id="T")
    assert not old.check_call("s", "issue_refund", {"order_id": "o"}, task_id="T").blocked
    new = Gate(load_spec(SPEC), store, schema_version="v2")
    assert new.check_call("s", "issue_refund", {"order_id": "o"}, task_id="T").blocked


# ------------------------------------------------- shared platform/MCP vectors

RULE = translate(load_spec(SPEC)[0])
# (facts as (task, resource, age_s, revoked), query task, query resource, allowed)
VECTORS = [
    ("same task and resource", [("T1", "order_id:o1", 1, False)], "T1", "order_id:o1", True),
    ("other task", [("T1", "order_id:o1", 1, False)], "T2", "order_id:o1", False),
    ("other resource", [("T1", "order_id:o1", 1, False)], "T1", "order_id:o2", False),
    ("missing resource", [("T1", "order_id:o1", 1, False)], "T1", None, False),
    ("missing task", [("T1", "order_id:o1", 1, False)], None, "order_id:o1", False),
    ("expired", [("T1", "order_id:o1", 600, False)], "T1", "order_id:o1", False),
    ("revoked", [("T1", "order_id:o1", 1, True)], "T1", "order_id:o1", False),
    ("no fact", [], "T1", "order_id:o1", False),
]


def _mcp_backend(facts, NOW):
    clock = {"t": NOW}
    store = FactStore(clock=lambda: clock["t"])
    for task, res, age, revoked in facts:
        clock["t"] = NOW - age * 1_000_000_000
        store.record(task, res, "verify_eligibility", PRED)
        clock["t"] = NOW
        if revoked:
            store.revoke(task_id=task, resource=res)
    return lambda t, r, p, a: store.has(t, r, p, a)


def _platform_backend(tmp_path, facts, NOW):
    cat = Catalog(str(tmp_path / "cat.db"))
    with cat.tx() as c:
        for i, (task, res, age, revoked) in enumerate(facts):
            ts = NOW - age * 1_000_000_000
            c.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, idempotency_key,"
                      " status, resource, predicate, created_ns, updated_ns, schema_version,"
                      " revoked_ns) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"rcp_{i}", task, "run", "verify_eligibility", f"k{i}", "succeeded",
                       res, json.dumps({PRED: True}), ts, ts, "reg1/verify_eligibility",
                       NOW if revoked else None))
    return PolicyGate(cat, "reg1").has_fact


def test_rule_edit_invalidates_old_facts():
    store = FactStore()
    v1 = Gate(load_spec(SPEC), store)
    v1.record_result("s", "verify_eligibility", {"order_id": "o"},
                     {"result": {"structuredContent": {"eligible": True}}}, task_id="T")
    assert not v1.check_call("s", "issue_refund", {"order_id": "o"}, task_id="T").blocked
    same = Gate(load_spec(SPEC), store)
    assert not same.check_call("s", "issue_refund", {"order_id": "o"}, task_id="T").blocked, \
        "reloading the unchanged rule keeps its facts"
    edited = SPEC.replace("success: {field: eligible, op: eq, value: true}",
                          "success: {field: tier, op: eq, value: gold}")
    v2 = Gate(load_spec(edited), store)
    assert translate(load_spec(edited)[0])["rule_version"] != RULE["rule_version"]
    assert v2.check_call("s", "issue_refund", {"order_id": "o"}, task_id="T").blocked, \
        "a fact checked under rule version 1 cannot satisfy version 2"
    assert v2.would_withhold("s2", ["issue_refund"], task_id="T") == ["issue_refund"]


def _observe_server(observe=True):
    from aelio_gate.server import StdioGateServer
    return StdioGateServer(Gate(load_spec(SPEC)), [], observe=observe)


def _call(srv, tool, order="o1", mid=1):
    return srv.on_client_message({"jsonrpc": "2.0", "id": mid, "method": "tools/call", "params": {
        "name": tool, "arguments": {"order_id": order},
        "_meta": {"aelio/session": "conv", "aelio/task": "T1"}}})


def test_observe_records_would_block_and_would_withhold():
    srv = _observe_server()
    srv.on_client_message({"jsonrpc": "2.0", "id": 7, "method": "tools/list",
                           "params": {"_meta": {"aelio/session": "conv", "aelio/task": "T1"}}})
    listing = {"jsonrpc": "2.0", "id": 7, "result": {"tools": [
        {"name": "verify_eligibility"}, {"name": "issue_refund"}]}}
    out = srv.on_upstream_message(json.loads(json.dumps(listing)), {})
    assert out == listing, "observe never edits the offer"
    assert srv.would_withhold == [{"session": "conv", "tools": ["issue_refund"]}]
    assert _call(srv, "issue_refund") is None, "observe forwards the call"
    assert srv.gate.session("conv").decisions[-1]["verdict"] == "would_block"
    spans = srv.decisions_document()["resourceSpans"][0]["scopeSpans"][0]["spans"]
    attrs = lambda s: {a["key"]: a["value"] for a in s["attributes"]}  # noqa: E731
    verdicts = [attrs(s)["aelio.gate.verdict"]["stringValue"] for s in spans
                if s["name"] == "aelio.gate.decision"]
    assert verdicts == ["would_block"]
    inv = next(attrs(s) for s in spans if s["name"] == "aelio.gate.inventory")
    assert json.loads(inv["aelio.gate.tools_would_withhold"]["stringValue"]) == ["issue_refund"]
    assert json.loads(inv["aelio.gate.tools_offered"]["stringValue"]) == [
        "issue_refund", "verify_eligibility"]
    assert all(attrs(s)["aelio.gate.mode"]["stringValue"] == "observe" for s in spans)


# (outcome, MCP upstream reply, platform receipt status, platform predicate value, allowed)
OUTCOMES = [
    ("success", {"result": {"structuredContent": {"eligible": True}}}, "succeeded", True, True),
    ("is_error", {"result": {"isError": True, "content": []}}, "failed", None, False),
    ("rpc_error", {"error": {"code": -32000, "message": "down"}}, "failed", None, False),
    ("business_false", {"result": {"structuredContent": {"eligible": False}}}, "succeeded",
     False, False),
    ("prose", {"result": {"content": [{"type": "text", "text": "looks eligible"}]}},
     "succeeded", None, False),
]


@pytest.mark.parametrize("mode", ["enforce", "observe"])
@pytest.mark.parametrize("name,msg,status,pred,allowed", OUTCOMES, ids=[o[0] for o in OUTCOMES])
def test_failure_and_observe_vectors_agree(tmp_path, mode, name, msg, status, pred, allowed):
    from types import SimpleNamespace
    srv = _observe_server(observe=mode == "observe")
    srv.gate.record_result("conv", "verify_eligibility", {"order_id": "o1"}, msg, task_id="T1")
    reply = _call(srv, "issue_refund")
    mcp = (srv.gate.session("conv").decisions[-1]["verdict"], reply is None)

    cat = Catalog(str(tmp_path / "cat.db"))
    now = time.time_ns()
    with cat.tx() as c:
        c.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, idempotency_key,"
                  " status, resource, predicate, created_ns, updated_ns, schema_version)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  ("rcp_1", "T1", "run", "verify_eligibility", "k1", status, "order_id:o1",
                   None if pred is None else json.dumps({PRED: pred}), now, now,
                   "reg1/verify_eligibility"))
    pg = PolicyGate(cat, "reg1")
    pg.active_rules = lambda: [{"rule": RULE, "scope": {}, "policy_id": "P-1", "version": 1,
                                "mode": mode}]
    pg.in_scope = lambda *a: True
    d = pg.decide(SimpleNamespace(task_id="T1", receipts=[]), "issue_refund", "order_id:o1",
                  None)
    platform = (d.verdict, d.verdict != "block")
    want = ("allow", True) if allowed else \
        ("block", False) if mode == "enforce" else ("would_block", True)
    assert mcp == platform == want, f"{name}/{mode}: mcp={mcp} platform={platform}"


@pytest.mark.parametrize("name,facts,task,resource,want", VECTORS, ids=[v[0] for v in VECTORS])
def test_shared_vectors_agree(tmp_path, name, facts, task, resource, want):
    now = time.time_ns()
    verdicts = []
    for has in (_mcp_backend(facts, now), _platform_backend(tmp_path, facts, now)):
        verdicts.append(evaluate_rule(RULE, task_id=task, tool="issue_refund",
                                      resource=resource, calls_so_far=0, has_fact=has).ok)
    assert verdicts == [want, want], f"{name}: mcp={verdicts[0]} platform={verdicts[1]}"
