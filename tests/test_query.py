"""Aggregates computed in the store instead of in Python objects.

The only thing that makes this path safe is that it agrees with the object
path exactly. A variant table that is *almost* the same is worse than no
second path at all: the drift monitor would read the difference as a
behaviour that had never been seen before, and page someone about the query
engine.

So these tests are mostly equivalence tests, run over real generated traces
rather than hand-built rows.
"""
import pytest

from aelio.events import abstract, flatten
from aelio.graph import build_dfg
from aelio.query import case_summaries, store_totals
from aelio.store import write_parquet
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")


@pytest.fixture(scope="module")
def both(tmp_path_factory):
    """The same population, read both ways."""
    cases, _ = generate(400, seed=77)
    events, _ = flatten(to_otlp_docs(cases))
    path = str(tmp_path_factory.mktemp("store") / "e.parquet")
    write_parquet(events, path)
    return abstract(events), case_summaries(path), path


def test_the_two_paths_find_the_same_cases(both):
    objects, sql, _ = both
    assert len(sql) == len(objects)
    assert {c.case_id for c in sql} == {c.case_id for c in objects}


def test_every_case_scalar_matches(both):
    objects, sql, _ = both
    by_id = {c.case_id: c for c in sql}
    for o in objects:
        s = by_id[o.case_id]
        assert s.path == o.path, o.case_id
        assert s.raw_path == o.raw_path, o.case_id
        assert (s.tokens_in, s.tokens_out, s.cached) == \
               (o.tokens_in, o.tokens_out, o.cached), o.case_id
        assert s.llm_steps == o.llm_steps and s.repeats == o.repeats, o.case_id
        assert s.llm_token_series == o.llm_token_series, o.case_id
        assert s.outcome == o.outcome, o.case_id
        assert s.weight == o.weight, o.case_id
        if o.cost is None:
            assert s.cost is None
        else:
            assert s.cost == pytest.approx(o.cost, rel=1e-9), o.case_id


def test_the_variant_table_is_identical(both):
    objects, sql, _ = both
    a = variant_table(objects, sort="spend")
    b = variant_table(sql, sort="spend")
    assert [(r.variant_id, r.path, r.n, round(r.share, 9)) for r in a] == \
           [(r.variant_id, r.path, r.n, round(r.share, 9)) for r in b]
    assert [round(r.spend, 9) for r in a] == [round(r.spend, 9) for r in b]


def test_the_process_map_is_identical(both):
    objects, sql, _ = both
    ga, gb = build_dfg(objects), build_dfg(sql)
    assert ga.nodes == gb.nodes
    assert ga.edges == gb.edges
    assert ga.self_loops == gb.self_loops


def test_loop_collapsing_cannot_diverge_between_the_paths():
    """Both call the same `collapse`. If one grew its own copy, a retry loop
    would land in two different variants and drift would call it news."""
    from aelio.events import collapse
    import aelio.query as q
    import inspect
    assert "collapse" in inspect.getsource(q.case_summaries)
    assert collapse(["a", "a", "a", "b"]) == (("a ⟲", "b"), 2)


def test_cases_carry_no_events_and_say_so(both):
    """The memory win is precisely that these are absent. Anything needing
    them must use the event path rather than silently see nothing."""
    _, sql, _ = both
    assert all(c.events == [] for c in sql)


def test_store_totals_match_the_events(both):
    objects, _, path = both
    t = store_totals(path)
    assert t["cases"] == len(objects)
    assert t["events"] == sum(len(c.events) for c in objects)


# ------------------------------------------------------- the awkward cases

def _store(tmp_path, events, name="e.parquet"):
    p = str(tmp_path / name)
    write_parquet(events, p)
    return p


def test_an_unpriced_model_makes_the_case_cost_unknown_not_smaller(tmp_path):
    from aelio.events import Event
    evs = [
        Event("c1", "agent_start", "agent_start", 0),
        Event("c1", "call_llm", "call_llm", 1, in_tokens=1000, out_tokens=100,
              provider="anthropic", model="claude-opus-5"),
        Event("c1", "call_llm", "call_llm", 2, in_tokens=1000, out_tokens=100,
              provider="acme", model="mystery-model"),
        Event("c1", "agent_finish", "agent_finish", 3),
    ]
    (sql,) = case_summaries(_store(tmp_path, evs))
    (obj,) = abstract(evs)
    assert sql.cost is None and obj.cost is None


def test_sampling_weight_survives_into_the_aggregate(tmp_path):
    from aelio.events import Event
    evs = []
    for i, w in ((0, 1.0), (1, 10.0)):
        evs += [Event(f"c{i}", "agent_start", "agent_start", 0, weight=w),
                Event(f"c{i}", "execute_tool", "lookup", 1, weight=w),
                Event(f"c{i}", "agent_finish", "agent_finish", 2, weight=w)]
    cases = case_summaries(_store(tmp_path, evs))
    assert sorted(c.weight for c in cases) == [1.0, 10.0]
    assert variant_table(cases)[0].weight == 11.0


def test_a_failed_step_becomes_an_error_outcome_here_too(tmp_path):
    from aelio.events import Event
    evs = [Event("c1", "agent_start", "agent_start", 0),
           Event("c1", "execute_tool", "charge", 1, failed=True,
                 error_type="TimeoutError"),
           Event("c1", "agent_finish", "agent_finish", 2)]
    (sql,) = case_summaries(_store(tmp_path, evs))
    assert sql.failed_steps == 1 and sql.outcome == "error"


def test_a_case_with_no_tools_still_appears(tmp_path):
    from aelio.events import Event
    evs = [Event("c1", "agent_start", "agent_start", 0),
           Event("c1", "call_llm", "call_llm", 1, in_tokens=10, out_tokens=2,
                 provider="anthropic", model="claude-opus-5"),
           Event("c1", "agent_finish", "agent_finish", 2)]
    (sql,) = case_summaries(_store(tmp_path, evs))
    assert sql.path == () and sql.llm_steps == 1


def test_turn_token_rollups_sum_llm_tokens_per_run(tmp_path):
    from aelio.events import Event
    from aelio.query import turn_token_rollups
    evs = [
        Event("c1", "agent_start", "agent_start", 0, run_index=0),
        Event("c1", "prompt", "prompt:user", 1, run_index=0, message="hi"),
        Event("c1", "call_llm", "call_llm", 2, run_index=0,
              in_tokens=100, out_tokens=20),
        Event("c1", "execute_tool", "lookup_order", 3, run_index=0),
        Event("c1", "call_llm", "call_llm", 4, run_index=0,
              in_tokens=50, out_tokens=10),
    ]
    path = _store(tmp_path, evs)
    rows = turn_token_rollups(path, turn_key="c1#0")
    assert len(rows) == 1
    assert rows[0]["tokens_in"] == 150 and rows[0]["tokens_out"] == 30
    assert rows[0]["llm_spans"] == 2 and rows[0]["tool_spans"] == 1
