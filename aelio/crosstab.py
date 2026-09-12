"""Intent × behaviour: one question, every way the agent answered it.

The variant table on its own says twenty paths exist. That only becomes
actionable once you know which of them are answers to the *same question* —
because two paths under one intent is either a harmless difference in how the
agent got there, or the same request being handled correctly in one case and
incorrectly in the other, and you cannot tell which from a ranked list of
paths.

So this is the join: search finds the runs whose question matches, and those
runs are grouped by the path they took. Each cell carries what it cost, how
long it took, how many loop iterations it needed, which tools it called and how
often, and whether anything failed.

Everything here is weighted. Under a tail-sampling policy that keeps every
error and samples the rest, counting retained rows overstates exactly the
behaviour worth finding — see `aelio.sampling`.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .events import Case, median, p95
from .variants import variant_table


def _ms(ns) -> float | None:
    return None if ns is None else ns / 1_000_000.0


@dataclass
class ToolUse:
    tool: str
    calls: float               # weighted calls across the variant
    per_run: float             # average calls in a run that took this path
    failures: float = 0.0
    p50_ms: float | None = None
    #: The tool's declared JSON schema, when one was captured. Structure
    #: rather than content, so it survives every retention profile.
    schema: str | None = None


@dataclass
class VariantStats:
    variant_id: str
    path: tuple
    n: int                     # runs actually observed
    weight: float              # estimated population
    share: float
    tokens_med: float
    spend: float
    spend_known: bool
    turns_med: float
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    failed_runs: int
    tools: list = field(default_factory=list)
    sample_runs: list = field(default_factory=list)

    @property
    def latency_known(self) -> bool:
        return self.latency_p50_ms is not None


def tool_schemas(cases: list[Case]) -> dict:
    """tool name -> its declared schema, from whatever the runs carried."""
    out: dict = {}
    for c in cases:
        for e in c.events:
            if e.kind == "tool_schema" and e.message:
                out.setdefault(e.activity.split(":", 1)[-1], e.message)
    return out


def variant_stats(cases: list[Case], rows=None) -> list[VariantStats]:
    """Everything the dashboard shows per behaviour, in one pass.

    `cases` must carry their events for tool-level detail; without them the
    tool breakdown is empty rather than wrong, and the run-level figures still
    hold. That keeps the aggregate SQL path usable for the headline numbers.
    """
    rows = rows if rows is not None else variant_table(cases, sort="spend")
    schemas = tool_schemas(cases)
    by_path: dict[tuple, list[Case]] = {}
    for c in cases:
        by_path.setdefault(c.path, []).append(c)

    out: list[VariantStats] = []
    for r in rows:
        members = by_path.get(r.path, [])
        lat = [c.duration_ns for c in members if c.duration_ns]
        tools: dict[str, ToolUse] = {}
        for c in members:
            for e in c.events:
                if e.kind != "execute_tool":
                    continue
                t = tools.setdefault(e.activity, ToolUse(e.activity, 0.0, 0.0))
                t.calls += e.weight
                if e.failed:
                    t.failures += e.weight
        for t in tools.values():
            t.per_run = round(t.calls / r.weight, 2) if r.weight else 0.0
            durs = [e.duration_ns for c in members for e in c.events
                    if e.kind == "execute_tool" and e.activity == t.tool
                    and e.duration_ns]
            t.p50_ms = _ms(median(durs)) if durs else None
            t.schema = schemas.get(t.tool)

        out.append(VariantStats(
            variant_id=r.variant_id, path=r.path, n=r.n, weight=r.weight,
            share=r.share, tokens_med=r.med_tokens, spend=r.spend,
            spend_known=r.spend_known,
            turns_med=median([c.turns for c in members]) if members else 0,
            latency_p50_ms=_ms(median(lat)) if lat else None,
            latency_p95_ms=_ms(p95(lat)) if lat else None,
            failed_runs=sum(1 for c in members if c.failed_steps),
            tools=sorted(tools.values(), key=lambda t: -t.calls),
            sample_runs=[c.case_id for c in members[:5]],
        ))
    return out


@dataclass
class Cell:
    """One behaviour, among the runs that matched a question."""
    stats: VariantStats
    runs: list = field(default_factory=list)      # matching run ids
    questions: list = field(default_factory=list)  # how each one was phrased
    top_score: float = 0.0


@dataclass
class CrossTab:
    query: str
    matched: int
    cells: list = field(default_factory=list)

    @property
    def divergent(self) -> bool:
        """More than one behaviour answered this question — the interesting
        state, and the reason the view exists."""
        return len(self.cells) > 1

    def summary(self) -> str:
        if not self.cells:
            return f"no runs matched {self.query!r}"
        verb = "behaviours" if self.divergent else "behaviour"
        return (f"{self.matched} runs matched {self.query!r}, "
                f"answered by {len(self.cells)} {verb}")


def cross_tab(cases: list[Case], hits: list[dict], query: str = "",
              rows=None) -> CrossTab:
    """Group search hits by the path their run took.

    `hits` are what `aelio.index.search` returns. Runs the search matched but
    which are absent from `cases` are skipped rather than guessed at — a hit
    with no run behind it means the index is ahead of the store, which is a
    real condition during a rebuild and not something to paper over.
    """
    stats = {s.variant_id: s for s in variant_stats(cases, rows)}
    by_id = {c.case_id: c for c in cases}
    path_to_variant = {s.path: s.variant_id for s in stats.values()}

    cells: dict[str, Cell] = {}
    matched = 0
    for h in hits:
        case = by_id.get(h["run"])
        if case is None:
            continue
        vid = path_to_variant.get(case.path)
        if vid is None:
            continue
        matched += 1
        cell = cells.get(vid)
        if cell is None:
            cell = cells[vid] = Cell(stats=stats[vid])
        cell.runs.append(h["run"])
        cell.questions.append(h.get("question", ""))
        cell.top_score = max(cell.top_score, h.get("score", 0.0))

    ordered = sorted(cells.values(), key=lambda c: (-len(c.runs), -c.top_score))
    return CrossTab(query=query, matched=matched, cells=ordered)


def to_dict(ct: CrossTab) -> dict:
    """The shape a dashboard or an API hands back."""
    def tool(t: ToolUse) -> dict:
        return {"tool": t.tool, "calls": round(t.calls, 2),
                "per_run": t.per_run, "failures": round(t.failures, 2),
                "p50_ms": None if t.p50_ms is None else round(t.p50_ms, 2),
                "schema": t.schema}

    def cell(c: Cell) -> dict:
        s = c.stats
        return {
            "variant": s.variant_id, "path": list(s.path),
            "runs_matched": len(c.runs), "sample_runs": c.runs[:5],
            "questions": c.questions[:5], "top_score": round(c.top_score, 4),
            "share": round(s.share, 4), "n": s.n,
            "tokens_med": s.tokens_med,
            "spend": round(s.spend, 4) if s.spend_known else None,
            "turns_med": s.turns_med,
            "latency_p50_ms": None if s.latency_p50_ms is None
            else round(s.latency_p50_ms, 2),
            "latency_p95_ms": None if s.latency_p95_ms is None
            else round(s.latency_p95_ms, 2),
            "failed_runs": s.failed_runs,
            "tools": [tool(t) for t in s.tools],
        }
    return {"query": ct.query, "summary": ct.summary(), "matched": ct.matched,
            "divergent": ct.divergent, "cells": [cell(c) for c in ct.cells]}
