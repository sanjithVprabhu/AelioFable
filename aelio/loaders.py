"""Loaders for external event-log formats.

These are format adapters ONLY: they produce the same Event stream the OTLP
flattener produces, and the abstraction downstream must not change per source.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone

from .events import Event


def _ts_ns(iso: str) -> int:
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1e9)


def _int(v: str | None) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def load_abm_csv(path: str) -> list[Event]:
    """ABM-repo CSV event logs (XES-flavoured columns) -> Event stream."""
    events: list[Event] = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            kind = r.get("concept:name", "")
            case = r["case_id"]
            ts = _ts_ns(r["time:timestamp"])
            if kind == "execute_tool":
                events.append(Event(case, "execute_tool",
                                    r.get("ai:tool_name") or "unknown_tool", ts,
                                    args=r.get("ai:tool_arguments") or None))
            elif kind == "call_llm":
                events.append(Event(case, "call_llm", "call_llm", ts,
                                    in_tokens=_int(r.get("ai:input_tokens")),
                                    out_tokens=_int(r.get("ai:response_tokens")),
                                    provider=(r.get("ai:system") or None),
                                    model=(r.get("ai:model") or None)))
            elif kind in ("agent_start", "agent_finish", "prompt"):
                events.append(Event(case, kind, kind, ts))
            elif kind == "transfer_to_agent":
                events.append(Event(case, "transfer_to_agent", "transfer_to_agent", ts))
    events.sort(key=lambda e: (e.case_id, e.ts))
    return events
