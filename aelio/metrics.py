"""Derived metrics for the console, with unknown as a first-class value.

Design law #3 of the console spec: never render a fabricated number. Every
figure here is either a real measurement or an `Unknown` carrying the reason
it could not be computed, so the renderer can say *why* rather than printing a
zero that reads as a measurement.
"""
from __future__ import annotations

import json
import os
import statistics
from dataclasses import dataclass, field

from .constraints import RuleResult
from .events import LOOP_MARK, Case, Quality

#: Below this many cases the spec suppresses percentages and trends entirely.
COLD_START_CASES = 30


@dataclass(frozen=True)
class Unknown:
    """A number we do not have, and the attribute whose absence explains it."""
    reason: str
    attribute: str | None = None

    def __bool__(self) -> bool:
        return False


Maybe = float | int | Unknown


def is_known(v: Maybe) -> bool:
    return not isinstance(v, Unknown)


# ------------------------------------------------------------------ per case

def terminal_activity(case: Case) -> str | None:
    """The last real tool activity, loop marker stripped."""
    if not case.path:
        return None
    return case.path[-1].removesuffix(LOOP_MARK)


def duration_ms(case: Case) -> Maybe:
    ts = [e.ts for e in case.events if e.ts]
    ends = [e.ts_end for e in case.events if e.ts_end]
    if not ts:
        return Unknown("no timestamps on this case", "ts_start")
    span = max(ends + ts) - min(ts)
    if span <= 0:
        return Unknown("case start and end are identical", "ts_end")
    return span / 1e6


def dead_air_max_ms(case: Case) -> Maybe:
    """Longest gap between the end of one step and the start of the next."""
    steps = sorted((e for e in case.events if e.kind in ("call_llm", "execute_tool")),
                   key=lambda e: e.ts)
    if len(steps) < 2:
        return Unknown("fewer than two steps", "ts_end")
    gaps = []
    for prev, nxt in zip(steps, steps[1:]):
        end = prev.ts_end or prev.ts
        if nxt.ts > end:
            gaps.append((nxt.ts - end) / 1e6)
    return max(gaps) if gaps else Unknown("no measurable gaps", "ts_end")


def wait_split_ms(cases: list[Case]) -> dict[str, Maybe]:
    """LLM wait vs tool wait vs orchestration overhead, across the log.

    Only cases with a usable clock contribute; a replayed trace would otherwise
    drag the split toward zero and read as an impossibly fast agent.
    """
    cases = timed_cases(cases)
    if not cases:
        gap = Unknown("no case in this window has a usable clock", "ts_end")
        return {"llm_ms": gap, "tool_ms": gap, "overhead_ms": gap}
    llm = sum((e.ts_end - e.ts) for c in cases for e in c.events
              if e.kind == "call_llm" and (e.ts_end or 0) > e.ts)
    tool = sum((e.ts_end - e.ts) for c in cases for e in c.events
               if e.kind == "execute_tool" and (e.ts_end or 0) > e.ts)
    total = 0
    for c in cases:
        d = duration_ms(c)
        if is_known(d):
            total += d * 1e6
    if not (llm or tool):
        return {"llm_ms": Unknown("spans carry no end time", "ts_end"),
                "tool_ms": Unknown("spans carry no end time", "ts_end"),
                "overhead_ms": Unknown("spans carry no end time", "ts_end")}
    return {"llm_ms": llm / 1e6, "tool_ms": tool / 1e6,
            "overhead_ms": max(0.0, (total - llm - tool)) / 1e6}


def is_resolved(case: Case, terminal: str | None) -> bool:
    if case.outcome:
        return case.outcome == "resolved"
    return terminal is not None and terminal == _dominant_terminal.value


class _Dominant:
    """The activity most cases end on — the de-facto terminal step.

    Inferred rather than configured: a log where 105 of 120 cases end on
    `close_ticket` is telling us what completion means for this agent.
    """
    value: str | None = None


_dominant_terminal = _Dominant()


def infer_terminal_activity(cases: list[Case]) -> str | None:
    counts: dict[str, int] = {}
    for c in cases:
        t = terminal_activity(c)
        if t:
            counts[t] = counts.get(t, 0) + 1
    if not counts:
        return None
    best, n = max(counts.items(), key=lambda kv: kv[1])
    # Only call it terminal if it genuinely dominates the endings.
    return best if n >= max(2, 0.3 * len(cases)) else None


# ------------------------------------------------------------------ rollups

@dataclass
class Overview:
    case_count: int = 0
    variant_count: int = 0
    n_timed: int = 0
    cold_start: bool = False
    terminal: str | None = None

    spend_total: Maybe = 0.0
    spend_known: bool = True
    spend_resolved: float = 0.0
    spend_abandoned: float = 0.0
    n_resolved: int = 0
    n_abandoned: int = 0

    cost_per_resolved: Maybe = Unknown("no resolved cases")
    cost_per_abandoned: Maybe = Unknown("no abandoned cases")
    completion_rate: Maybe = Unknown("no cases")
    silent_failure_rate: Maybe = Unknown("no cases")
    t_resolution_p50: Maybe = Unknown("no timing")
    t_resolution_p95: Maybe = Unknown("no timing")
    adherence: Maybe = Unknown("no constraint spec supplied", "constraints.yaml")
    adherence_detail: str = ""

    tokens_in: int = 0
    tokens_out: int = 0
    cached: Maybe = Unknown("instrumentation reports no cache tokens",
                            "gen_ai.usage.cache_read.input_tokens")
    projected_monthly: Maybe = Unknown("window too short to extrapolate")
    window_days: Maybe = Unknown("no timestamps")

    deltas: dict[str, Maybe] = field(default_factory=dict)
    sparks: dict[str, list[float]] = field(default_factory=dict)


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = min(len(s) - 1, int(round(q * (len(s) - 1))))
    return s[k]


def _window_ns(cases: list[Case]) -> tuple[int, int] | None:
    ts = [e.ts for c in cases for e in c.events if e.ts]
    return (min(ts), max(ts)) if ts else None


def _series(cases: list[Case], buckets: int, value) -> list[float]:
    """Bucket cases by start time into `buckets` slots and reduce with value()."""
    w = _window_ns(cases)
    if not w or w[1] == w[0]:
        return []
    lo, hi = w
    slots: list[list[Case]] = [[] for _ in range(buckets)]
    for c in cases:
        ts = min((e.ts for e in c.events if e.ts), default=lo)
        i = min(buckets - 1, int((ts - lo) / (hi - lo + 1) * buckets))
        slots[i].append(c)
    return [value(s) for s in slots]


def summarise(cases: list[Case], rule_results: list[RuleResult] | None = None,
              quality: Quality | None = None, buckets: int = 24) -> Overview:
    o = Overview(case_count=len(cases))
    if not cases:
        return o
    o.cold_start = len(cases) < COLD_START_CASES
    o.variant_count = len({c.path for c in cases})
    o.terminal = infer_terminal_activity(cases)
    _dominant_terminal.value = o.terminal

    o.spend_known = all(c.cost is not None for c in cases)
    total = sum(c.cost or 0.0 for c in cases)
    o.spend_total = total if o.spend_known else Unknown(
        "some steps had no price", "gen_ai.usage.*")
    o.tokens_in = sum(c.tokens_in for c in cases)
    o.tokens_out = sum(c.tokens_out for c in cases)

    any_cache_reported = any(e.cached_tokens is not None
                             for c in cases for e in c.events if e.kind == "call_llm")
    if any_cache_reported:
        o.cached = sum(c.cached for c in cases)

    resolved, abandoned = [], []
    for c in cases:
        (resolved if is_resolved(c, terminal_activity(c)) else abandoned).append(c)
    o.n_resolved, o.n_abandoned = len(resolved), len(abandoned)
    o.spend_resolved = sum(c.cost or 0.0 for c in resolved)
    o.spend_abandoned = sum(c.cost or 0.0 for c in abandoned)

    if resolved:
        o.cost_per_resolved = o.spend_resolved / len(resolved)
    if abandoned:
        o.cost_per_abandoned = o.spend_abandoned / len(abandoned)

    if not o.cold_start:
        o.completion_rate = len(resolved) / len(cases)
        # Silent failure: no error recorded and never reached the terminal step.
        silent = [c for c in abandoned
                  if (c.outcome or "") not in ("error", "escalated", "blocked")]
        o.silent_failure_rate = len(silent) / len(cases)

    timed = timed_cases(cases)
    o.n_timed = len(timed)
    durations = [d for d in (duration_ms(c) for c in timed) if is_known(d)]
    if durations:
        o.t_resolution_p50 = _pct(durations, 0.50)
        o.t_resolution_p95 = _pct(durations, 0.95)
    elif cases:
        gap = Unknown("no case in this window has a usable clock", "ts_end")
        o.t_resolution_p50 = o.t_resolution_p95 = gap

    if rule_results:
        applicable = sum(r.applicable for r in rule_results)
        held = sum(r.applicable - len(r.violations) for r in rule_results)
        if applicable:
            o.adherence = held / applicable
            broken = [r for r in rule_results if r.violations]
            o.adherence_detail = (
                f"{sum(len(r.violations) for r in broken)} violations "
                f"across {len(broken)} rules" if broken else "every rule held")
        else:
            o.adherence = Unknown("no rule applied to any case", "constraints.yaml")

    w = _window_ns(cases)
    if w and w[1] > w[0]:
        days = (w[1] - w[0]) / 86_400e9
        o.window_days = days
        if o.spend_known and days > 0:
            # A month extrapolated from minutes is a fabricated number.
            o.projected_monthly = (total / days * 30 if days >= 1.0 else
                                   Unknown("window shorter than a day — too short "
                                           "to extrapolate a month"))

    # Sparklines and deltas both split the window in half; with too few cases
    # the spec says show counts only, so both are suppressed.
    if not o.cold_start:
        o.sparks = {
            "spend": _series(cases, buckets, lambda cs: sum(c.cost or 0 for c in cs)),
            "completion": _series(cases, buckets, lambda cs: (
                sum(1 for c in cs if is_resolved(c, terminal_activity(c))) / len(cs)
                if cs else 0.0)),
            "silent": _series(cases, buckets, lambda cs: (
                sum(1 for c in cs if not is_resolved(c, terminal_activity(c))) / len(cs)
                if cs else 0.0)),
            "duration": _series(cases, buckets, lambda cs: (
                statistics.median([d for d in (duration_ms(c) for c in cs) if is_known(d)])
                if any(is_known(duration_ms(c)) for c in cs) else 0.0)),
        }
        o.deltas = _deltas(cases, rule_results)
    return o


def _half(cases: list[Case]) -> tuple[list[Case], list[Case]]:
    w = _window_ns(cases)
    if not w or w[1] == w[0]:
        return [], []
    mid = (w[0] + w[1]) / 2
    early, late = [], []
    for c in cases:
        ts = min((e.ts for e in c.events if e.ts), default=w[0])
        (early if ts < mid else late).append(c)
    return early, late


def _deltas(cases: list[Case], rule_results) -> dict[str, Maybe]:
    """Current half of the window against the previous, equal-length half."""
    early, late = _half(cases)
    out: dict[str, Maybe] = {}
    too_thin = Unknown("previous period has too few cases to compare")
    if len(early) < 5 or len(late) < 5:
        return {k: too_thin for k in
                ("cost_per_resolved", "silent_failure_rate", "completion_rate",
                 "t_resolution_p95", "adherence")}
    a, b = summarise(early, rule_results), summarise(late, rule_results)
    for key in ("cost_per_resolved", "silent_failure_rate", "completion_rate",
                "t_resolution_p95", "adherence"):
        va, vb = getattr(a, key), getattr(b, key)
        if not (is_known(va) and is_known(vb)) or not va:
            out[key] = Unknown("not measurable in one of the two periods")
        else:
            out[key] = (vb - va) / abs(va)
    return out


#: Which direction is good, per metric. The spec is explicit that this is
#: encoded rather than inferred from the sign.
DIRECTION = {
    "cost_per_resolved": "down",
    "silent_failure_rate": "down",
    "completion_rate": "up",
    "t_resolution_p95": "down",
    "adherence": "up",
}


def delta_tone(metric: str, delta: Maybe) -> str:
    """'good' | 'bad' | 'flat' for a delta, by the metric's own direction."""
    if not is_known(delta) or abs(delta) < 0.005:
        return "flat"
    improving = (delta < 0) if DIRECTION.get(metric) == "down" else (delta > 0)
    return "good" if improving else "bad"


# ------------------------------------------------------------------- waste

@dataclass
class WasteComponent:
    """One addend of wasted spend, and whether we may add it."""
    key: str
    label: str
    usd: float | None
    known: bool
    finding_id: str = ""
    reason: str = ""          # why it is unknown, named in the footnote


@dataclass
class Waste:
    components: list[WasteComponent] = field(default_factory=list)
    total: float = 0.0
    excluded: list[WasteComponent] = field(default_factory=list)

    @property
    def share(self) -> float | None:
        return None

    @property
    def footnote(self) -> str:
        if not self.excluded:
            return ""
        names = ", ".join(c.label.lower() for c in self.excluded)
        return f"{names} unavailable, not included"


def _dupe_retry_cost(cases: list[Case]) -> tuple[float | None, bool]:
    """Identical tool call repeated with identical arguments inside one case."""
    from .pricing import step_cost
    total, known = 0.0, True
    for c in cases:
        seen: set[tuple[str, str]] = set()
        prev_llm = None
        for e in c.events:
            if e.kind == "call_llm":
                prev_llm = e
                continue
            if e.kind != "execute_tool":
                continue
            key = (e.activity, e.args or "")
            if key in seen:
                if prev_llm is not None:
                    p = step_cost(prev_llm.provider, prev_llm.model,
                                  prev_llm.in_tokens or 0, prev_llm.out_tokens or 0)
                    if p is None:
                        known = False
                    else:
                        total += p
            else:
                seen.add(key)
    return (total if known else None), known


def wasted_spend(cases: list[Case], o: "Overview") -> Waste:
    """Spend that is, by construction, entirely recoverable.

    Any addend whose inputs are unknown is excluded from the sum and named,
    never silently treated as zero.
    """
    from .pricing import step_cost
    comps: list[WasteComponent] = []

    # 1. sessions that resolved nothing
    silent = [c for c in cases if not is_resolved(c, terminal_activity(c))]
    ok = o.spend_known and all(c.cost is not None for c in silent)
    comps.append(WasteComponent(
        "abandoned", "Spend on sessions that resolved nothing",
        sum(c.cost or 0 for c in silent) if ok else None, ok,
        "no-terminal-activity", "" if ok else "some steps had no price"))

    # 2. loop tax
    loop_usd, loop_known = 0.0, o.spend_known
    for c in cases:
        prev_llm, run_tool, run_len = None, None, 0
        for e in c.events:
            if e.kind == "call_llm":
                prev_llm = e
            elif e.kind == "execute_tool":
                run_len = run_len + 1 if e.activity == run_tool else 1
                run_tool = e.activity
                if run_len > 1 and prev_llm is not None:
                    p = step_cost(prev_llm.provider, prev_llm.model,
                                  prev_llm.in_tokens or 0, prev_llm.out_tokens or 0)
                    if p is None:
                        loop_known = False
                    else:
                        loop_usd += p
    comps.append(WasteComponent("loop", "Loop tax", loop_usd if loop_known else None,
                                loop_known, "loop-tax",
                                "" if loop_known else "some steps had no price"))

    # 3. cache misses — unknown unless the instrumentation reports cache tokens
    if is_known(o.cached) and o.spend_known and o.tokens_in:
        missed = max(0, o.tokens_in - o.cached)
        comps.append(WasteComponent(
            "cache", "Cache misses",
            o.spend_total * (missed / max(o.tokens_in + o.tokens_out, 1)) * 0.9,
            True, "cache-destruction"))
    else:
        comps.append(WasteComponent(
            "cache", "Cache misses", None, False, "cache-destruction",
            "instrumentation reports no cache tokens"))

    # 4. unused tool schemas — needs tool.schema_tokens, which nobody emits yet
    comps.append(WasteComponent(
        "schemas", "Unused tool schemas", None, False, "unused-tools",
        "tool.schema_tokens is not instrumented"))

    # 5. redundant retries
    retry_usd, retry_known = _dupe_retry_cost(cases)
    comps.append(WasteComponent("retry", "Redundant retries", retry_usd, retry_known,
                                "loop-tax",
                                "" if retry_known else "some steps had no price"))

    w = Waste(components=comps)
    w.total = sum(c.usd or 0.0 for c in comps if c.known)
    w.excluded = [c for c in comps if not c.known]
    return w


# ----------------------------------------------------------------- targets

#: A tile with no target renders neutral and says so. It never renders green.
DEFAULT_TARGETS: dict[str, float] = {}


def load_targets(path: str | None) -> dict[str, float]:
    if not path or not os.path.exists(path):
        return dict(DEFAULT_TARGETS)
    try:
        with open(path) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return dict(DEFAULT_TARGETS)
    out = {str(k): float(v) for k, v in (doc.get("targets") or doc).items()
           if isinstance(v, (int, float))}
    # Durations are written in seconds because that is how people think, and
    # compared in milliseconds because that is how they are measured.
    for k in list(out):
        if k.startswith("t_") and k.endswith("_ms") is False:
            out[k] = out[k] * 1000.0
    return out


def tile_state(metric: str, value: Maybe, target: float | None) -> str:
    """'ok' | 'warn' | 'bad' | 'none' — the thresholds of §4.1."""
    if target is None or not is_known(value):
        return "none"
    worse_when_high = DIRECTION.get(metric) == "down"
    if metric == "silent_failure_rate":
        return "bad" if value >= 0.15 else "warn" if value >= 0.05 else "ok"
    if metric == "adherence":
        return "bad" if value < target else "warn" if value < target + 0.05 else "ok"
    if worse_when_high:
        mult = 1.5 if metric == "t_resolution_p95" else 1.25
        return "bad" if value >= target * mult else "warn" if value >= target else "ok"
    return "bad" if value < target else "ok"


# ----------------------------------------------------------- timing quality

#: A trace source that replays or simulates can collapse its wall clock. Any
#: number derived from it is then a fabrication, so it is classified once at
#: analysis time and every downstream aggregate honours the verdict.
TIMING_FULL = "full"
TIMING_DEGENERATE = "degenerate"
TIMING_ABSENT = "absent"


def timing_quality(case: Case) -> str:
    """`full` | `degenerate` | `absent`, per the sessions spec §3.1."""
    steps = [e for e in case.events if e.kind in ("call_llm", "execute_tool")]
    ts = [e.ts for e in case.events if e.ts]
    if not ts or not steps:
        return TIMING_ABSENT
    ends = [e.ts_end for e in case.events if e.ts_end]
    span_ns = max(ends + ts) - min(ts)
    if span_ns <= 0:
        return TIMING_DEGENERATE
    n_llm = sum(1 for e in steps if e.kind == "call_llm")
    if span_ns < 1_000_000 and n_llm > 3:          # under 1ms for a multi-call session
        return TIMING_DEGENERATE
    rels = [e.ts - min(ts) for e in steps]
    if len(set(rels)) / len(rels) < 0.8:           # the clock is not resolving steps
        return TIMING_DEGENERATE
    # A throughput no model can achieve is the surest sign of a replayed or
    # simulated trace. Real generation runs in the hundreds of tokens/second;
    # past 10 000 the clock did not advance. This is an addition to the spec's
    # §3.1, which as written would pass a 32k-token session in 21ms.
    out_tokens = sum(e.out_tokens or 0 for e in steps if e.kind == "call_llm")
    seconds = span_ns / 1e9
    if seconds > 0 and out_tokens and out_tokens / seconds > 10_000:
        return TIMING_DEGENERATE
    return TIMING_FULL


def timed_cases(cases: list[Case]) -> list[Case]:
    """Only the cases whose clock can support a duration."""
    return [c for c in cases if timing_quality(c) == TIMING_FULL]


def timing_note(cases: list[Case]) -> str:
    """`26 of 30 cases timed`, or empty when every case is timed."""
    n = len(timed_cases(cases))
    return "" if n == len(cases) else f"{n} of {len(cases)} cases timed"
