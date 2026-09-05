"""Adversarial and property tests for the IR.

The labelled scenarios in test_ir.py prove the abstraction is *right*. These
prove it is *robust*: stable under permutation, safe on malformed input, and
sane on real production traces.
"""
import json
import os
import random
import time

import ir_scenarios as S
import pytest

from aelio.convert import read_folder
from aelio.events import Event, abstract
from aelio.ir import (build_graph, build_graphs, canonical_value, coverage,
                      find_parallelizable, find_redundant, flatten_scalars,
                      is_linkable, value_hash)

SHOP = "demo/shop_spool"


def g(events):
    return build_graph(events[0].case_id, events)


# ----------------------------------------------------------------- properties

def test_arrival_order_does_not_change_the_fingerprint():
    """Spans arrive out of order in real pipelines. The IR must not care."""
    events = S.redundant_identical_call()
    base = g(events)
    rng = random.Random(7)
    for _ in range(25):
        shuffled = events[:]
        rng.shuffle(shuffled)
        assert g(shuffled).shape == base.shape
        assert g(shuffled).flow == base.flow
        assert g(shuffled).path == base.path


def test_building_twice_is_identical():
    events = S.value_transformed_between_steps()
    a, b = g(events), g(events)
    assert (a.shape, a.flow, a.domain, a.schema) == (b.shape, b.flow, b.domain,
                                                     b.schema)
    assert a.data_edges == b.data_edges
    assert a.bindings == b.bindings


def test_distinct_behaviours_do_not_collide():
    graphs = {}
    for name, fn in S.ALL_SCENARIOS.items():
        produced = fn()
        for events in (produced if isinstance(produced, tuple) else (produced,)):
            graphs.setdefault(g(events).schema, []).append(name)
    for schema, names in graphs.items():
        assert len(set(names)) <= 2, f"unrelated scenarios collided: {names}"


def test_value_canonicalization_is_consistent():
    for equivalent in (["60", "60.0", 60, 60.0, "  60  "],
                       ["4565", 4565, " 4565"]):
        canon = {canonical_value(v) for v in equivalent}
        assert len(canon) == 1, f"{equivalent} must canonicalize to one form"
    assert canonical_value(True) is None and canonical_value(None) is None
    assert canonical_value("") is None
    assert value_hash("60") == value_hash(canonical_value(60.0))


# --------------------------------------------------------------- adversarial

def test_empty_and_degenerate_cases():
    assert build_graph("empty", []).ops == []
    assert build_graph("empty", []).path == ()
    one = [Event("solo", "agent_start", "agent_start", 1)]
    x = build_graph("solo", one)
    assert x.ops and x.path == (), "an agent_start alone has no path"


def test_all_path_neutral_case():
    evs = [Event("neutral", "agent_start", "agent_start", 1),
           Event("neutral", "call_llm", "call_llm", 2, in_tokens=10, out_tokens=2),
           Event("neutral", "agent_finish", "agent_finish", 3)]
    x = build_graph("neutral", evs)
    assert x.path == () and x.shape
    assert find_redundant(x) == [] and find_parallelizable(x) == []


@pytest.mark.parametrize("blob", [
    None, "", "not json", "{", "[]", "null", "true", "123",
    '{"a": {"b": {"c": {"d": {"e": 1}}}}}',
    '{"list": [1, 2, {"deep": "value-string"}]}',
    '{"unicode": "日本語のテキスト", "emoji": "🙂"}',
    '{"huge": "' + "x" * 5000 + '"}',
    '{"nulls": null, "bool": false, "zero": 0, "neg": -99999}',
])
def test_malformed_and_extreme_payloads_never_raise(blob):
    evs = [Event("adv", "agent_start", "agent_start", 1),
           Event("adv", "execute_tool", "t", 2, args=blob),
           Event("adv", "agent_finish", "agent_finish", 3)]
    x = build_graph("adv", evs)
    assert x.shape and x.path == ("TOOL_CALL:T",)


def test_flatten_handles_nesting_and_arrays():
    pairs = dict(flatten_scalars(json.loads(
        '{"a": 1, "b": {"c": "hello-world"}, "d": [7, {"e": 2}]}')))
    assert pairs["a"] == "1" and pairs["b.c"] == "hello-world"
    assert pairs["d[0]"] == "7" and pairs["d[1].e"] == "2"


def test_entropy_filter_boundaries():
    for low in ("0", "1", "10", "99", "100", "500", "true", "abc"):
        assert not is_linkable(low), f"{low} must not originate an edge"
    for high in ("101", "4565", "88413", "order-4565", "outer-ring-road"):
        assert is_linkable(high), f"{high} should be linkable"


def test_self_reference_creates_no_edge():
    """A tool whose output equals its own input must not link to itself."""
    e = Event("self", "execute_tool", "echo", 2, args='{"id": 778899}')
    e.result = '{"id": 778899}'                     # type: ignore[attr-defined]
    x = build_graph("self", [Event("self", "agent_start", "agent_start", 1), e])
    assert all(p != o.index for o in x.ops for (p, _) in o.data_pred)


# ------------------------------------------------------------- real trace data

@pytest.mark.skipif(not os.path.isdir(SHOP), reason="shop demo not generated")
def test_real_shop_traces_build_and_are_sane():
    """Real Pydantic AI sessions from the demo run — the degraded-data path a
    customer actually hits, since results are redacted at intake.

    The case count is whatever the last demo run produced; asserting a fixed
    number just couples the suite to a demo argument.
    """
    events = read_folder(SHOP).events
    graphs = build_graphs(events)
    assert len(graphs) >= 50, "the demo should produce a meaningful population"
    assert len(graphs) == len({e.case_id for e in events})
    assert all(x.shape and x.ops for x in graphs)

    cov = coverage(graphs, level="flow", top_n=20)
    assert cov["variants"] < 40, f"too fine to act on: {cov}"
    assert cov["top_n_share"] > 0.9, f"top variants must cover traffic: {cov}"

    # shape must be no finer than flow, which is no finer than domain
    assert (coverage(graphs, "shape")["variants"]
            <= coverage(graphs, "flow")["variants"]
            <= coverage(graphs, "domain")["variants"])


@pytest.mark.skipif(not os.path.isdir(SHOP), reason="shop demo not generated")
def test_ir_agrees_with_the_existing_path_abstraction():
    """The IR is a refinement of today's variant logic, not a contradiction:
    two cases with the same IR shape must share the legacy path."""
    events = read_folder(SHOP).events
    legacy = {c.case_id: c.path for c in abstract(events)}
    by_shape: dict[str, set] = {}
    for x in build_graphs(events):
        by_shape.setdefault(x.shape, set()).add(len(legacy[x.case_id]))
    for shape, lengths in by_shape.items():
        assert len(lengths) == 1, f"shape {shape[:8]} spans path lengths {lengths}"


@pytest.mark.skipif(not os.path.isdir(SHOP), reason="shop demo not generated")
def test_structural_findings_on_real_data():
    events = read_folder(SHOP).events
    graphs = build_graphs(events)
    redundant = [o for x in graphs for o in find_redundant(x)]
    parallel = [o for x in graphs for o in find_parallelizable(x)]
    # the shop agent's kb-retry bug loops with identical queries
    assert redundant, "the planted retry loop must surface as redundant calls"
    assert all(len(o.ops) == 2 for o in redundant + parallel)


def test_scale_is_not_pathological():
    events = []
    for i in range(2000):
        events.extend(S.case(f"c{i}", [
            ("execute_tool", "lookup_order", {"order_id": 10000 + i},
             {"total": 100 + i}),
            ("execute_tool", "issue_refund", {"amount": 100 + i}, {"ok": True}),
        ]))
    t0 = time.time()
    graphs = build_graphs(events)
    elapsed = time.time() - t0
    assert len(graphs) == 2000
    assert elapsed < 20, f"2000 cases took {elapsed:.1f}s"
    # identical behaviour, different bindings -> exactly one variant
    assert coverage(graphs, "flow")["variants"] == 1
    assert coverage(graphs, "flow")["top_n_share"] == 1.0
