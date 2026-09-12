"""Case aggregates computed in the store, not in Python objects.

`abstract()` materialises one `Event` per span and holds every one of them for
the life of the analysis. Measured on 20,000 cases / 249k events: **555 MB**
resident from a 4.27 MB Parquet store — the Python objects are ~130x the
columnar size, and the ceiling arrives around 100k cases on a laptop.

Most of what the product shows does not need those objects. Variants, the
process map, the overview numbers and the drift monitor are all aggregates
over columns, and DuckDB computes them without leaving the store. What is left
in Python is one small row per case: a path, a token total, a weight.

What this path deliberately does **not** do is findings and divergence. Value
and freshness rules read tool arguments and timestamps per step, and two of the
findings read per-event model and failure detail — those need the events, and
pretending otherwise would silently produce a weaker report that looks like a
complete one. `aelio analyze --spec` therefore still uses the event path; this
is for the operations that run on a timer over a store that keeps growing.
"""
from __future__ import annotations

from .events import Case, collapse
from .pricing import step_cost
from .store import duckdb_connect

#: One row per case. `list(... ORDER BY seq)` is what makes the path
#: recoverable without reading the events into Python.
_CASES_SQL = """
SELECT
    {case_key} AS unit_id,
    max(weight)                                              AS weight,
    coalesce(list(activity ORDER BY seq)
             FILTER (WHERE kind = 'execute_tool'), [])       AS tools,
    coalesce(list(coalesce(in_tokens, 0) + coalesce(out_tokens, 0) ORDER BY seq)
             FILTER (WHERE kind = 'call_llm'), [])           AS series,
    count(*) FILTER (WHERE kind = 'call_llm')                AS llm_steps,
    coalesce(sum(in_tokens)  FILTER (WHERE kind = 'call_llm'), 0) AS tokens_in,
    coalesce(sum(out_tokens) FILTER (WHERE kind = 'call_llm'), 0) AS tokens_out,
    coalesce(sum(cached_tokens) FILTER (WHERE kind = 'call_llm'), 0) AS cached,
    max(outcome) FILTER (WHERE outcome IS NOT NULL)          AS outcome,
    count(*) FILTER (WHERE failed)                           AS failed_steps,
    max(turn_index) + 1                                      AS turns,
    -- wall clock, not the sum of steps: steps nest, so summing them counts
    -- the agent span and everything inside it twice
    max(ts + coalesce(duration_ns, 0)) - min(ts)             AS duration_ns
FROM events
GROUP BY 1
"""

#: Cost is linear in tokens, so summing per (provider, model) and pricing once
#: is exactly equal to pricing every step — at a fraction of the work.
_COST_SQL = """
SELECT {case_key} AS unit_id, provider, model,
       coalesce(sum(in_tokens), 0)  AS tin,
       coalesce(sum(out_tokens), 0) AS tout
FROM events
WHERE kind = 'call_llm'
GROUP BY 1, 2, 3
"""


#: session keeps the historical meaning; run splits at each user message.
_KEYS = {"session": "case_id",
         "run": "case_id || '#' || CAST(run_index AS VARCHAR)"}


def case_summaries(store: str, unit: str = "session") -> list[Case]:
    """Cases read straight out of the store, with `events` left empty.

    The returned objects are real `Case`s and carry every scalar the variant
    table, the process map and the drift monitor read. `Case.events` is empty
    by design — see the module docstring for what that rules out.
    """
    if unit not in _KEYS:
        raise ValueError(f"unknown unit {unit!r}; expected session or run")
    key = _KEYS[unit]
    con = duckdb_connect(store)
    try:
        cost_by_case: dict[str, float | None] = {}
        for case_id, provider, model, tin, tout in con.execute(
                _COST_SQL.format(case_key=key)).fetchall():
            if cost_by_case.get(case_id, 0.0) is None:
                continue                       # already unpriced: stays unknown
            c = step_cost(provider, model, int(tin or 0), int(tout or 0))
            # One unpriced step makes the case's cost unknown, never a
            # silently-smaller number.
            cost_by_case[case_id] = None if c is None else \
                cost_by_case.get(case_id, 0.0) + c

        cases: list[Case] = []
        for row in con.execute(_CASES_SQL.format(case_key=key)).fetchall():
            (cid, weight, tools, series, llm_steps,
             tin, tout, cached, outcome, failed_steps, turns, duration) = row
            path, repeats = collapse(list(tools or []))
            case = Case(
                case_id=cid, path=path, raw_path=tuple(tools or []),
                tokens_in=int(tin or 0), tokens_out=int(tout or 0),
                cached=int(cached or 0),
                cost=cost_by_case.get(cid, 0.0),
                llm_steps=int(llm_steps or 0),
                llm_token_series=[int(x) for x in (series or [])],
                repeats=repeats, outcome=outcome,
                failed_steps=int(failed_steps or 0),
                turns=int(turns or 0),
                duration_ns=int(duration) if duration is not None else None,
                weight=float(weight if weight is not None else 1.0),
            )
            # Same rule as abstract(): an explicit outcome wins, but a case
            # with a failed step is not an unknown outcome.
            if case.outcome is None and case.failed_steps:
                case.outcome = "error"
            cases.append(case)
        return cases
    finally:
        con.close()


def store_totals(store: str) -> dict:
    """Overview numbers, without reading a single event into Python."""
    con = duckdb_connect(store)
    try:
        events, cases = con.execute(
            "SELECT count(*), count(DISTINCT case_id) FROM events").fetchone()
        kinds = dict(con.execute(
            "SELECT kind, count(*) FROM events GROUP BY 1").fetchall())
        return {"events": events, "cases": cases, "kinds": kinds}
    finally:
        con.close()


def turn_token_rollups(store: str, turn_key: str | None = None) -> list[dict]:
    """Per-product-turn (case_id#run_index) LLM token totals from the store."""
    con = duckdb_connect(store)
    try:
        sql = """
        SELECT case_id || '#' || CAST(run_index AS VARCHAR) AS turn_key,
               case_id AS conversation_id,
               run_index,
               coalesce(sum(in_tokens)  FILTER (WHERE kind = 'call_llm'), 0) AS tokens_in,
               coalesce(sum(out_tokens) FILTER (WHERE kind = 'call_llm'), 0) AS tokens_out,
               count(*) FILTER (WHERE kind = 'call_llm') AS llm_spans,
               count(*) FILTER (WHERE kind = 'execute_tool') AS tool_spans
        FROM events
        GROUP BY 1, 2, 3
        ORDER BY case_id, run_index
        """
        rows = []
        for turn, conv, run_idx, tin, tout, llm_n, tool_n in con.execute(sql).fetchall():
            if turn_key is not None and turn != turn_key:
                continue
            rows.append({
                "turn": turn,
                "conversation_id": conv,
                "run_index": int(run_idx),
                "tokens_in": int(tin or 0),
                "tokens_out": int(tout or 0),
                "tokens": int(tin or 0) + int(tout or 0),
                "llm_spans": int(llm_n or 0),
                "tool_spans": int(tool_n or 0),
            })
        return rows
    finally:
        con.close()
