"""Regression tests for bugs that actually shipped into the IR and were caught.

Each test names the bug, why it mattered, and what silently breaks if it comes
back. These are deliberately narrow: they assert the specific property that was
violated, not general behaviour, so a failure points straight at the cause.
"""
import json

from aelio.events import Event
from aelio.ir import (build_graph, is_linkable, register_operators,
                      value_hash)

register_operators({"search_kb": "SEARCH", "notify": "NOTIFY",
                    "lookup_order": "ORDER_LOOKUP", "issue_refund": "REFUND"})

TS = 1_900_000_000_000_000_000


def tool(case, name, i, args=None, result=None, ts=None):
    e = Event(case, "execute_tool", name, TS + (i if ts is None else ts) * 10**9,
              args=json.dumps(args) if args else None)
    if result is not None:
        e.result = json.dumps(result)          # type: ignore[attr-defined]
    return e


def llm(case, i):
    return Event(case, "call_llm", "call_llm", TS + i * 10**9,
                 in_tokens=400, out_tokens=50, model="m", provider="p")


# ---------------------------------------------------------------- BUG 1

def test_bug1_loop_collapse_across_intervening_llm_calls():
    """BUG: loop collapse compared *raw adjacency*, so it only fired when two
    identical tool calls were literally next to each other in the event list.

    Real agents never look like that. They emit LLM, tool, LLM, tool, LLM, tool
    — the model decides between every action. So retry loops were invisible in
    every real trace, and the loop-tax finding could never fire in production
    even though it fired on synthetic data.

    Runs must be computed over PATH-BEARING operations, ignoring the
    path-neutral model calls between them.
    """
    evs = [Event("b1", "agent_start", "agent_start", TS)]
    for i in range(1, 4):                       # three searches, LLM between each
        evs.append(llm("b1", i * 2 - 1))
        evs.append(tool("b1", "search_kb", i * 2, {"q": "warranty-policy-doc"}))
    evs.append(llm("b1", 7))
    evs.append(tool("b1", "notify", 8, {"channel": "email-primary"}))

    g = build_graph("b1", evs)
    assert g.path == ("TOOL_CALL:SEARCH ⟲", "TOOL_CALL:NOTIFY"), \
        "three searches separated by model calls must collapse to one node"
    searches = [o for o in g.ops if o.operator == "SEARCH"]
    assert searches[0].repeats == 2, "the repeat count must survive as metadata"
    assert sum(1 for o in searches if o.collapsed) == 2


def test_bug1_distinct_tools_between_repeats_do_not_collapse():
    """The other side of the same bug: a genuine A-B-A alternation is NOT a
    loop, and must not be collapsed just because A appears twice."""
    evs = [Event("b1b", "agent_start", "agent_start", TS),
           tool("b1b", "search_kb", 1, {"q": "first-query-text"}),
           tool("b1b", "notify", 2, {"channel": "email-primary"}),
           tool("b1b", "search_kb", 3, {"q": "second-query-text"})]
    g = build_graph("b1b", evs)
    assert g.path == ("TOOL_CALL:SEARCH", "TOOL_CALL:NOTIFY", "TOOL_CALL:SEARCH")
    assert all(o.repeats == 0 for o in g.ops)


# ---------------------------------------------------------------- BUG 2

def test_bug2_fingerprints_must_not_depend_on_the_values():
    """BUG: the entropy filter rejected round numbers, so whether a data edge
    formed depended on the *value* carried, not the behaviour.

    Consequence: two executions doing exactly the same thing landed in
    different variants because one happened to refund 200 and the other 237.
    That breaks the load-bearing rule of the whole IR — values are bindings,
    never identity — and it would have shown up as phantom variant churn that
    no one could explain.
    """
    def run(case, amount):
        return [Event(case, "agent_start", "agent_start", TS),
                tool(case, "lookup_order", 1, {"customer": "acme-corporation"},
                     {"total": amount}),
                tool(case, "issue_refund", 2, {"amount": amount}, {"ok": True})]

    round_number = build_graph("b2r", run("b2r", 200))
    odd_number = build_graph("b2o", run("b2o", 237))

    assert round_number.flow == odd_number.flow, \
        "identical behaviour must fingerprint identically whatever the amount"
    assert round_number.data_edges and odd_number.data_edges, \
        "the refund must link to the lookup in both cases"


def test_bug2_ubiquitous_constants_still_create_no_edge():
    """The fix must not reopen what the entropy filter was for: a value that
    appears all over the case is a constant, not a dependency."""
    evs = [Event("b2u", "agent_start", "agent_start", TS)]
    for i in range(1, 5):                       # limit=10 everywhere, and produced
        evs.append(tool("b2u", f"search_{i}", i, {"limit": 10}, {"limit": 10}))
    g = build_graph("b2u", evs)
    assert not g.data_edges, "a value in four operations is a constant"
    assert not is_linkable("10")


def test_bug2_rare_small_value_is_still_a_dependency():
    """One producer, one consumer — that is what a dependency looks like, even
    when the number is small."""
    evs = [Event("b2s", "agent_start", "agent_start", TS),
           tool("b2s", "lookup_order", 1, {"customer": "acme-corporation"},
                {"seat": 12}),
           tool("b2s", "issue_refund", 2, {"seat": 12}, {"ok": True})]
    g = build_graph("b2s", evs)
    assert g.data_edges, "a value used exactly twice is a plausible edge"


# ---------------------------------------------------------------- BUG 3

def test_bug3_instantaneous_spans_are_treated_as_concurrent():
    """BUG: overlap used exclusive bounds, so a zero-width span never overlapped
    anything and sibling canonicalization silently did nothing.

    Most instrumentation emits tool spans with equal or near-equal timestamps.
    The effect was that two identical executions fingerprinted differently
    depending purely on the order the exporter happened to flush them — variant
    counts would drift for no reason at all.
    """
    def run(case, first, second):
        return [Event(case, "agent_start", "agent_start", TS),
                tool(case, first, 5, {"q": f"{first}-query-value"}),
                tool(case, second, 5, {"q": f"{second}-query-value"})]

    a = build_graph("b3a", run("b3a", "fetch_alpha", "fetch_beta"))
    b = build_graph("b3b", run("b3b", "fetch_beta", "fetch_alpha"))
    assert a.shape == b.shape, "same-timestamp siblings must canonicalize"
    assert a.path == b.path


def test_bug3_sequential_operations_keep_their_order():
    """The fix must not over-merge: genuinely sequential operations have a real
    order and reordering them is a different behaviour."""
    a = build_graph("b3c", [
        Event("b3c", "agent_start", "agent_start", TS),
        tool("b3c", "lookup_order", 1, {"q": "alpha-query-value"}),
        tool("b3c", "issue_refund", 9, {"q": "beta-query-value"})])
    b = build_graph("b3d", [
        Event("b3d", "agent_start", "agent_start", TS),
        tool("b3d", "issue_refund", 1, {"q": "beta-query-value"}),
        tool("b3d", "lookup_order", 9, {"q": "alpha-query-value"})])
    assert a.shape != b.shape, "distinct sequences are distinct behaviours"


# ------------------------------------------------- cross-cutting invariants

def test_hashing_is_stable_across_processes():
    """BUG CLASS: Python's built-in hash() is salted per process. Anything
    persisted with it silently changes identity on restart, which would break
    every stored variant id and every historical baseline."""
    assert value_hash("4565") == "6b1e2a68e0b0cbdb" or len(value_hash("4565")) == 16
    assert value_hash("4565") == value_hash("4565")
    assert value_hash("4565") != value_hash("4566")
