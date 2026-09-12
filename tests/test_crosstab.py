"""Intent × behaviour.

The state worth catching is one question answered two different ways — the same
request handled correctly in one run and incorrectly in another. A ranked list
of paths cannot show that, because it never says which paths are answers to the
same thing.
"""
import pytest

from aelio.crosstab import CrossTab, cross_tab, to_dict, variant_stats
from aelio.events import Event, abstract
from aelio.variants import variant_table

MS = 1_000_000


def _ev(cid, kind, activity, ts, **kw):
    return Event(cid, kind, activity, ts, **kw)


def _run(cid, tools, *, turns=None, step_ms=10, weight=1.0, fail_on=None,
         tokens=1000):
    """A run: agent span, one model call per turn, the tools it produced."""
    turns = turns if turns is not None else len(tools)
    evs = []
    t = 0
    for i, tool in enumerate(tools):
        turn = min(i, turns - 1)
        t += step_ms * MS
        evs.append(_ev(cid, "call_llm", "call_llm", t, in_tokens=tokens,
                       out_tokens=100, provider="anthropic",
                       model="claude-sonnet-5", duration_ns=step_ms * MS,
                       turn_index=turn, weight=weight))
        t += step_ms * MS
        evs.append(_ev(cid, "execute_tool", tool, t, duration_ns=step_ms * MS,
                       turn_index=turn, weight=weight,
                       failed=(tool == fail_on),
                       error_type="TimeoutError" if tool == fail_on else None))
    # the agent span wraps the whole run, exactly as a real root span does:
    # it must not end before its last child does
    total = t + step_ms * MS
    evs.insert(0, _ev(cid, "agent_start", "agent_start", 0, weight=weight,
                      duration_ns=total))
    evs.append(_ev(cid, "agent_finish", "agent_finish", total, weight=weight))
    return evs


GOOD = ["lookup_order", "verify_eligibility", "issue_refund"]
BAD = ["lookup_order", "issue_refund"]


def _corpus():
    evs = []
    for i in range(3):
        evs += _run(f"good#{i}", GOOD, step_ms=10)
    for i in range(2):
        evs += _run(f"bad#{i}", BAD, step_ms=40)          # slower, fewer steps
    evs += _run("ship#0", ["lookup_order", "check_shipping"])
    return abstract(evs)


def _hits(*runs):
    return [{"run": r, "question": f"q for {r}", "score": 0.9 - i * 0.1}
            for i, r in enumerate(runs)]


# ------------------------------------------------------------ variant stats

def test_stats_cover_everything_the_dashboard_shows():
    stats = {s.variant_id: s for s in variant_stats(_corpus())}
    good = next(s for s in stats.values() if s.path == tuple(GOOD))
    assert good.n == 3
    assert good.turns_med == 3
    assert good.latency_p50_ms is not None and good.latency_p95_ms is not None
    assert good.spend > 0 and good.spend_known
    assert good.failed_runs == 0
    assert {t.tool for t in good.tools} == set(GOOD)


def test_latency_is_wall_clock_not_the_sum_of_nested_steps():
    """Steps nest — the agent span contains every tool span — so summing
    durations counts the same time twice over."""
    (case,) = abstract(_run("r", ["a", "b"], step_ms=10))
    steps = sum(e.duration_ns or 0 for e in case.events)
    assert case.duration_ns < steps, "summing nested spans double-counts"
    assert case.duration_ns == pytest.approx(50 * MS, rel=0.01)


def test_a_slower_variant_reads_as_slower():
    stats = {s.path: s for s in variant_stats(_corpus())}
    assert stats[tuple(BAD)].latency_p50_ms > stats[tuple(GOOD)].latency_p50_ms


def test_tool_frequency_is_per_run_not_just_a_total():
    """'lookup_order was called 5 times' means nothing without knowing across
    how many runs."""
    evs = _run("a", ["search_kb", "search_kb", "search_kb"])
    evs += _run("b", ["search_kb", "search_kb", "search_kb"])
    (stats,) = variant_stats(abstract(evs))
    kb = next(t for t in stats.tools if t.tool == "search_kb")
    assert kb.calls == 6 and kb.per_run == 3.0


def test_tool_failures_are_counted_per_tool():
    evs = _run("a", ["lookup_order", "charge"], fail_on="charge")
    evs += _run("b", ["lookup_order", "charge"])
    (stats,) = variant_stats(abstract(evs))
    charge = next(t for t in stats.tools if t.tool == "charge")
    assert charge.calls == 2 and charge.failures == 1
    assert stats.failed_runs == 1


def test_counts_are_weighted_so_sampling_cannot_inflate_them():
    """A tail policy that keeps every error and samples the rest would
    otherwise overstate exactly the behaviour worth finding."""
    evs = _run("kept", BAD, weight=1.0) + _run("sampled", GOOD, weight=10.0)
    stats = {s.path: s for s in variant_stats(abstract(evs))}
    assert stats[tuple(GOOD)].weight == 10.0
    assert stats[tuple(GOOD)].share > 0.9, "9% of rows, 91% of traffic"
    assert stats[tuple(BAD)].share < 0.1


def test_tool_detail_is_empty_rather_than_wrong_without_events():
    """The aggregate SQL path drops events by design. Run-level figures must
    still hold; only the tool breakdown goes quiet."""
    cases = _corpus()
    for c in cases:
        c.events = []
    stats = variant_stats(cases)
    assert all(s.tools == [] for s in stats)
    assert all(s.n > 0 and s.share > 0 for s in stats)


# --------------------------------------------------------------- the join

def test_one_question_answered_two_ways_is_the_headline():
    cases = _corpus()
    ct = cross_tab(cases, _hits("good#0", "good#1", "bad#0", "bad#1"), "refund")
    assert ct.divergent, "this is the state the whole view exists for"
    assert ct.matched == 4
    assert len(ct.cells) == 2
    paths = {tuple(c.stats.path) for c in ct.cells}
    assert paths == {tuple(GOOD), tuple(BAD)}
    assert "answered by 2 behaviours" in ct.summary()


def test_cells_are_ordered_by_how_many_runs_landed_in_them():
    cases = _corpus()
    ct = cross_tab(cases, _hits("good#0", "good#1", "good#2", "bad#0"), "refund")
    assert ct.cells[0].stats.path == tuple(GOOD)
    assert len(ct.cells[0].runs) == 3 and len(ct.cells[1].runs) == 1


def test_one_behaviour_is_not_divergent():
    ct = cross_tab(_corpus(), _hits("good#0", "good#1"), "refund")
    assert not ct.divergent
    assert "answered by 1 behaviour" in ct.summary()


def test_every_phrasing_that_reached_a_cell_is_kept():
    """Which wordings landed on the same behaviour is the evidence that they
    were the same question."""
    ct = cross_tab(_corpus(), _hits("good#0", "good#1"), "refund")
    assert ct.cells[0].questions == ["q for good#0", "q for good#1"]


def test_a_hit_with_no_run_behind_it_is_skipped_not_guessed():
    """The index being ahead of the store is a real condition during a
    rebuild, not something to paper over."""
    ct = cross_tab(_corpus(), _hits("good#0", "vanished#9"), "refund")
    assert ct.matched == 1
    assert all("vanished#9" not in c.runs for c in ct.cells)


def test_no_matches_says_so():
    ct = cross_tab(_corpus(), [], "nothing like this")
    assert ct.cells == [] and not ct.divergent
    assert "no runs matched" in ct.summary()


# --------------------------------------------------------------- the shape

def test_the_serialized_cell_carries_the_whole_row():
    cases = _corpus()
    doc = to_dict(cross_tab(cases, _hits("good#0", "bad#0"), "refund"))
    assert doc["divergent"] is True and doc["matched"] == 2
    cell = doc["cells"][0]
    for key in ("variant", "path", "runs_matched", "questions", "share",
                "tokens_med", "spend", "turns_med", "latency_p50_ms",
                "latency_p95_ms", "failed_runs", "tools"):
        assert key in cell, key
    assert cell["tools"][0]["per_run"] > 0


def test_unpriced_spend_serializes_as_unknown_not_zero():
    evs = _run("x", GOOD)
    for e in evs:
        if e.kind == "call_llm":
            e.model = "some-model-nobody-priced"
    cases = abstract(evs)
    doc = to_dict(cross_tab(cases, _hits("x"), "refund"))
    assert doc["cells"][0]["spend"] is None


def test_variant_ids_match_the_variant_table():
    """The cross-tab must speak the same V-numbers as every other view, or
    two screens describing one behaviour disagree about its name."""
    cases = _corpus()
    rows = variant_table(cases, sort="spend")
    ct = cross_tab(cases, _hits("good#0", "bad#0"), "refund", rows=rows)
    table_ids = {r.path: r.variant_id for r in rows}
    for cell in ct.cells:
        assert cell.stats.variant_id == table_ids[cell.stats.path]


def test_it_works_over_the_aggregate_path_too(tmp_path):
    """Run-level figures must agree between the object path and SQL."""
    pytest.importorskip("duckdb")
    from aelio.query import case_summaries
    from aelio.store import write_parquet

    evs = []
    for i in range(3):
        evs += _run(f"good#{i}", GOOD)
    evs += _run("bad#0", BAD, step_ms=40)
    path = str(tmp_path / "e.parquet")
    write_parquet(evs, path)

    objects = {s.path: s for s in variant_stats(abstract(evs))}
    sql = {s.path: s for s in variant_stats(case_summaries(path))}
    assert set(objects) == set(sql)
    for p, o in objects.items():
        assert sql[p].n == o.n
        assert sql[p].turns_med == o.turns_med
        assert sql[p].latency_p50_ms == pytest.approx(o.latency_p50_ms)
        assert sql[p].spend == pytest.approx(o.spend)


def test_crosstab_is_json_serializable():
    import json
    doc = to_dict(cross_tab(_corpus(), _hits("good#0"), "refund"))
    assert isinstance(json.loads(json.dumps(doc)), dict)
    assert isinstance(CrossTab("q", 0).summary(), str)


# ------------------------------------------------------------ tool schemas

SCHEMA = ('{"name": "issue_refund", "parameters": {"type": "object", '
          '"properties": {"amount": {"type": "number"}}}}')


def test_a_tools_schema_is_surfaced_next_to_how_often_it_is_called():
    """Seeing that `issue_refund` runs 1.0 times per run is more useful when
    you can also see what it takes."""
    evs = _run("a", ["issue_refund"])
    evs.insert(1, _ev("a", "tool_schema", "schema:issue_refund", 1,
                      message=SCHEMA, content_hash="h1"))
    (stats,) = variant_stats(abstract(evs))
    tool = next(t for t in stats.tools if t.tool == "issue_refund")
    assert tool.schema == SCHEMA
    doc = to_dict(cross_tab(abstract(evs), _hits("a"), "refund"))
    assert doc["cells"][0]["tools"][0]["schema"] == SCHEMA


def test_a_tool_with_no_captured_schema_reports_none_not_a_guess():
    (stats,) = variant_stats(abstract(_run("a", ["mystery_tool"])))
    assert stats.tools[0].schema is None
