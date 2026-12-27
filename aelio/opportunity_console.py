"""Bounded, read-only opportunity snapshot for the local web console.

Uses the latest committed canonical run events. The response contains only the
evidence shortlist, never prompt text or hashes. It is a window over recent
runs, not a population-wide savings estimate or a flow approval.
"""
from __future__ import annotations

import json
from dataclasses import fields

from .compilable import report
from .events import Event, _assign_turns, abstract
from .variants import variant_table

MAX_RUNS = 500
MAX_EVENTS = 50_000
_EVENT_FIELDS = {f.name for f in fields(Event)}


def _event(row: dict) -> Event:
    required = ("case_id", "kind", "activity", "ts")
    if any(row.get(k) is None for k in required):
        raise ValueError("canonical event rows are incomplete")
    args = {k: row[k] for k in _EVENT_FIELDS if k in row}
    for key in ("run_index", "turn_index", "ts_end"):
        args[key] = args.get(key) or 0
    args["weight"] = 1.0 if args.get("weight") is None else args["weight"]
    args["failed"] = bool(args.get("failed"))
    for key in ("result_hashes",):
        if isinstance(args.get(key), str):
            try:
                args[key] = json.loads(args[key])
            except (json.JSONDecodeError, TypeError):
                args[key] = None
    return Event(**args)


def snapshot(svc, *, agent: str | None = None, since_ns: int | None = None) -> dict:
    """Latest bounded run window; unavailable states are explicit and safe."""
    if agent is not None and (not isinstance(agent, str) or len(agent) > 200):
        raise ValueError("agent: invalid identifier")
    if since_ns is not None and (type(since_ns) is not int or since_ns < 0):
        raise ValueError("since: non-negative nanoseconds required")
    where, params = ["status IN ('completed','failed','cancelled','limit_reached',"
                     "'interrupted','unknown')"], []
    if agent:
        where.append("agent_id=?")
        params.append(agent)
    if since_ns is not None:
        where.append("start_ns>=?")
        params.append(since_ns)
    clause = " AND ".join(where)
    total = svc.catalog.q1(f"SELECT COUNT(*) n FROM runs WHERE {clause}", params)["n"]
    rows = svc.catalog.q(f"SELECT run_id FROM runs WHERE {clause} "
                         "ORDER BY COALESCE(start_ns,0) DESC, run_id DESC LIMIT ?",
                         params + [MAX_RUNS])
    run_ids = [r["run_id"] for r in rows]
    selection = {"eligible_runs_in_scope": total, "selected_recent_runs": len(run_ids),
                 "max_runs": MAX_RUNS, "truncated": total > len(run_ids),
                 "declared_rule_file": False,
                 "note": "Recent finalized-run window only. No rule file is attached to this "
                         "console view; use the CLI with --spec for a declared-rule audit."}
    empty = {"schema_version": 1, "kind": "compilation_opportunities", "paths": [],
             "asks": [], "safety_note": "No flow is verified or approved for execution."}
    if not run_ids:
        return {"available": True, "selection": selection, "report": empty}
    marks = ",".join("?" * len(run_ids))
    event_count = svc.catalog.q1(
        f"SELECT COUNT(*) n FROM event_index WHERE run_id IN ({marks})", run_ids)["n"]
    selection["event_rows"] = event_count
    if event_count > MAX_EVENTS:
        return {"available": False, "selection": selection,
                "reason": f"Recent window exceeds {MAX_EVENTS:,} canonical events; "
                          "use the CLI export for a full analysis.", "report": empty}
    rows_by_run = svc.ingestor.events_for_runs(run_ids)
    events = [_event(row) for rid in run_ids for row in rows_by_run.get(rid, [])]
    events.sort(key=lambda e: (e.case_id, e.ts, 0 if e.kind == "agent_start" else 1))
    _assign_turns(events)
    cases = abstract(events, unit="run")
    out = report(cases, variant_table(cases, sort="spend"))
    selection["analyzed_request_runs"] = len(cases)
    return {"available": True, "selection": selection, "report": out}
