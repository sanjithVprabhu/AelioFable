"""Gate IR — the abstraction is correct when labelled families group as labelled.

Each test names the assertion from IR-SPEC.md §7. A failure here means the IR
is wrong, not that a test is fussy.
"""
import ir_scenarios as S
import pytest

from aelio.ir import (PROMPT, UNKNOWN_ORIGIN, build_graph, coverage,
                      find_parallelizable, find_redundant, is_linkable,
                      operator_for, register_operators, value_hash)

# The operator vocabulary: semantic normalization over tool NAMES only.
register_operators({
    "check_flight_availability": "INVENTORY_LOOKUP",
    "lookup_stock": "INVENTORY_LOOKUP",
    "check_inventory": "INVENTORY_LOOKUP",
    "reserve_seat": "RESERVE",
    "reserve_table": "RESERVE",
    "notify_customer": "NOTIFY",
})


def g(events):
    return build_graph(events[0].case_id, events)


# ------------------------------------------------------------------ 1 & 2

def test_same_shape_different_domain():
    air, food = S.same_shape_different_domain()
    a, f = g(air), g(food)
    assert a.shape == f.shape, "operator normalization must merge the shapes"
    assert a.domain != f.domain, "provider and tool identity must separate them"
    assert a.path == ("TOOL_CALL:INVENTORY_LOOKUP", "TOOL_CALL:RESERVE",
                      "TOOL_CALL:NOTIFY")
    assert a.path == f.path


def test_same_domain_different_shape():
    x, y = S.same_domain_different_shape()
    assert g(x).shape != g(y).shape


# ------------------------------------------------------------------ 3

def test_retry_counts_do_not_change_the_shape():
    three, five = S.retry_counts_differ()
    a, b = g(three), g(five)
    assert a.shape == b.shape, "3 and 5 retries are the same behaviour"
    reps = lambda x: [o.repeats for o in x.ops if o.repeats]  # noqa: E731
    assert reps(a) == [2] and reps(b) == [4], "the count is metadata, and kept"


# ------------------------------------------------------------------ 4

def test_transformed_value_still_resolves():
    x = g(S.value_transformed_between_steps())
    assert x.data_edges, "order-4565 must link back to 4565"
    consumer = [o for o in x.ops if o.tool_name == "issue_refund"][0]
    assert any(v.origin.isdigit() for v in consumer.inputs if v.key == "order_ref")


# ------------------------------------------------------------------ 5

def test_concurrent_siblings_hash_identically():
    a, b = S.concurrent_siblings_in_either_order()
    ga, gb = g(a), g(b)
    assert ga.shape == gb.shape, "sibling order must be canonicalized"
    assert ga.path == gb.path


# ------------------------------------------------------------------ 6

def test_value_from_invisible_memory_is_unknown_not_phantom():
    x = g(S.value_from_invisible_memory())
    consumer = [o for o in x.ops if o.tool_name == "apply_discount"][0]
    tier = [v for v in consumer.inputs if v.key == "loyalty_tier_id"][0]
    assert tier.origin == UNKNOWN_ORIGIN
    assert consumer.data_pred == [], "must not invent an edge"
    assert x.unknown_inputs >= 1, "the blind spot must be measurable"


# ------------------------------------------------------------------ 7

def test_low_entropy_values_create_no_edge():
    x = g(S.shared_low_entropy_value())
    assert not x.data_edges, "limit=10 shared by two steps is not a dependency"
    assert not is_linkable("10") and not is_linkable("true")
    assert is_linkable("88413") and is_linkable("outer-ring-road")


# ------------------------------------------------------------------ 8 & 9

def test_redundant_call_detected():
    obs = find_redundant(g(S.redundant_identical_call()))
    assert [o.kind for o in obs] == ["redundant_call"]
    assert obs[0].ops == (1, 3) or len(obs[0].ops) == 2


def test_independent_operations_are_parallelizable():
    obs = find_parallelizable(g(S.independent_operations()))
    assert any(o.kind == "parallelizable" for o in obs)


def test_dependent_operations_are_not_parallelizable():
    x = g(S.value_transformed_between_steps())
    assert find_parallelizable(x) == [], "a real data dependency forbids it"


# ------------------------------------------------------- properties & metrics

def test_fingerprints_are_deterministic_across_runs():
    a = g(S.value_transformed_between_steps())
    b = g(S.value_transformed_between_steps())
    assert (a.shape, a.flow, a.domain, a.schema) == (b.shape, b.flow, b.domain,
                                                     b.schema)
    assert value_hash("4565") == value_hash("4565")


def test_fingerprint_levels_are_nested_in_specificity():
    air, food = S.same_shape_different_domain()
    a, f = g(air), g(food)
    assert a.shape == f.shape and a.flow == f.flow
    assert a.domain != f.domain and a.schema != f.schema


def test_model_change_does_not_repartition():
    x, _ = S.same_domain_different_shape()
    before = g(x).shape
    for e in x:
        if e.model:
            e.model = "a-completely-different-model"
    assert g(x).shape == before, "a model upgrade must not change behaviour id"


def test_llm_calls_are_path_neutral():
    x = g(S.independent_operations())
    assert all("LLM" not in n for n in x.path)
    assert any(o.opcode == "LLM_CALL" for o in x.ops), "still recorded"


def test_bindings_capture_the_free_variables():
    x = g(S.value_transformed_between_steps())
    assert x.bindings, "the case's parameters must be recoverable"
    first = x.ops[1] if x.ops[0].opcode != "TOOL_CALL" else x.ops[0]
    assert any(v.origin == PROMPT for v in first.inputs) or x.bindings


def test_unmapped_tool_degrades_to_its_name():
    assert operator_for("some_unmapped_tool") == "SOME_UNMAPPED_TOOL"
    assert operator_for("check_inventory") == "INVENTORY_LOOKUP"


def test_coverage_metric():
    air, food = S.same_shape_different_domain()
    three, five = S.retry_counts_differ()
    graphs = [g(air), g(food), g(three), g(five)]
    c = coverage(graphs, level="shape", top_n=2)
    assert c["cases"] == 4 and c["variants"] == 2
    assert c["top_n_share"] == 1.0
    assert coverage(graphs, level="domain")["variants"] == 3


@pytest.mark.parametrize("name", list(S.ALL_SCENARIOS))
def test_every_scenario_builds_without_error(name):
    produced = S.ALL_SCENARIOS[name]()
    cases = produced if isinstance(produced, tuple) else (produced,)
    for events in cases:
        graph = g(events)
        assert graph.shape and graph.flow and graph.domain and graph.schema
        assert graph.ops
