"""Policy state: rule health, gate economics, and the miner's ranking.

Policy is where enforcement earns the right to stay switched on. Two questions
live here and they are different audiences: *is the agent behaving as declared*
belongs to the product owner, *is the gate healthy* decides whether the thing
survives its first engineering review and stays in the request path.

The second is the one this module is careful about. A system that only ever
tells you to tighten is a system nobody trusts to tighten.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from . import severity as sev
from .events import Case
from .metrics import is_resolved, terminal_activity

#: A rule needs this much evidence, and this long observing, before Aelio will
#: offer to promote it. Both are deliberately conservative: a human turns on
#: blocking, always.
PROMOTE_MIN_APPLICABLE = 30
PROMOTE_MIN_DAYS = 14

#: Below this recovery rate the gate is doing more harm than good.
RECOVERY_FLOOR = 0.5


@dataclass
class RuleState:
    rule_id: str
    type: str
    statement: str
    applicable: int = 0
    held: int = 0
    violations: int = 0
    held_history: list = field(default_factory=list)
    held_ratio_prior: float | None = None
    mode: str = "observe"
    observe_days: float = 0.0
    would_block: int = 0
    blocks: int = 0
    recovered: int = 0
    impact_usd: float | None = None
    impact_known: bool = True
    last_changed_by: str = ""
    last_changed_at: float = 0.0
    violation_cases: list = field(default_factory=list)

    @property
    def held_ratio(self) -> float | None:
        return None if not self.applicable else self.held / self.applicable

    @property
    def recovery_rate(self) -> float | None:
        return None if not self.blocks else self.recovered / self.blocks

    @property
    def cold(self) -> bool:
        return self.applicable < sev.MIN_N_FOR_RATES

    @property
    def promotion_blockers(self) -> list[str]:
        """Why this rule cannot be promoted yet, in the user's words."""
        out = []
        if self.mode == "block":
            return ["already blocking"]
        if self.applicable < PROMOTE_MIN_APPLICABLE:
            out.append(f"{self.applicable} of {PROMOTE_MIN_APPLICABLE} applicable cases")
        if self.observe_days < PROMOTE_MIN_DAYS:
            out.append(f"observing {self.observe_days:.0f} of {PROMOTE_MIN_DAYS} days")
        if self.violations:
            out.append(f"{self.violations} violations outstanding")
        if self.would_block:
            out.append(f"would have blocked {self.would_block} calls")
        return out

    @property
    def promotion_eligible(self) -> bool:
        return not self.promotion_blockers


@dataclass
class Economics:
    total: int = 0
    allow: int = 0
    warn: int = 0
    block: int = 0
    recovered: int = 0
    loss_prevented_gross: float | None = None
    loss_from_unrecovered: float | None = None
    excluded_types: list = field(default_factory=list)
    latencies_us: list = field(default_factory=list)

    @property
    def reconciles(self) -> bool:
        return self.allow + self.warn + self.block == self.total

    @property
    def loss_prevented_net(self) -> float | None:
        if self.loss_prevented_gross is None or self.loss_from_unrecovered is None:
            return None
        return self.loss_prevented_gross - self.loss_from_unrecovered

    @property
    def recovery_rate(self) -> float | None:
        return None if not self.block else self.recovered / self.block

    def overhead(self, q: float) -> float | None:
        if not self.latencies_us:
            return None
        s = sorted(self.latencies_us)
        return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def _window_days(cases: list[Case]) -> float:
    ts = [e.ts for c in cases for e in c.events if e.ts]
    return (max(ts) - min(ts)) / 86_400e9 if ts else 0.0


def build_rules(divergence, cases: list[Case], entries, previews_replay=None
                ) -> list[RuleState]:
    """Every declared rule with its health, mode and promotion standing."""
    from . import ledger as ldg
    if divergence is None:
        return []
    by_case = {c.case_id: c for c in cases}
    span_days = _window_days(cases)
    out: list[RuleState] = []

    for rr in divergence.declared:
        rid = rr.rule.id
        applied = ldg.applied_for(entries, rid)
        mode = applied.mode if applied else "observe"
        st = RuleState(rule_id=rid, type=rr.rule.type, statement=rr.rule.describe(),
                       applicable=rr.applicable,
                       held=rr.applicable - len(rr.violations),
                       violations=len(rr.violations),
                       violation_cases=list(rr.violations), mode=mode)
        st.last_changed_by = applied.actor if applied else ""
        st.last_changed_at = applied.applied_at if applied else 0.0
        # Days observing: since the ledger entry, else the whole window.
        if applied:
            import time as _t
            st.observe_days = max(0.0, (_t.time() - applied.applied_at) / 86400)
        else:
            st.observe_days = span_days

        # What this rule would have stopped, replayed through the real gate.
        if previews_replay is not None:
            st.would_block = previews_replay(rr.rule)

        # What it actually stopped, and whether the agent carried on.
        for c in cases:
            for i, e in enumerate(c.events):
                if e.kind != "gate_decision" or e.rule != rid:
                    continue
                if e.verdict == "block":
                    st.blocks += 1
                    if any(x.kind == "execute_tool" and x.activity == e.activity
                           for x in c.events[i + 1:]):
                        st.recovered += 1

        # Trend: held ratio across eight slices of the window.
        st.held_history = _held_history(rr, cases)
        if len(st.held_history) >= 2:
            st.held_ratio_prior = st.held_history[-2]

        # Money: spend on the sessions this rule let through broken.
        spend = [by_case[cid].cost for cid in rr.violations if cid in by_case]
        if spend and all(v is not None for v in spend):
            st.impact_usd = sum(spend)
        elif spend:
            st.impact_known = False
        out.append(st)
    return out


def _held_history(rr, cases: list[Case], buckets: int = 8) -> list[float]:
    """held_ratio across equal slices of the window, for the trend sparkline."""
    from .constraints import check_case
    ts = [(c, min((e.ts for e in c.events if e.ts), default=0)) for c in cases]
    ts = [(c, t) for c, t in ts if t]
    if len(ts) < buckets:
        return []
    lo, hi = min(t for _, t in ts), max(t for _, t in ts)
    if hi == lo:
        return []
    slots: list[list[Case]] = [[] for _ in range(buckets)]
    for c, t in ts:
        slots[min(buckets - 1, int((t - lo) / (hi - lo + 1) * buckets))].append(c)
    out = []
    for slot in slots:
        seen = [check_case(rr.rule, c) for c in slot]
        seen = [v for v in seen if v is not None]
        out.append(sum(1 for v in seen if v) / len(seen) if seen else 0.0)
    return out


def build_economics(cases: list[Case]) -> Economics:
    """Decision census, honest loss figure, and the gate's own overhead."""
    ec = Economics()
    by_case = {c.case_id: c for c in cases}
    gross, unrecovered, excluded = 0.0, 0.0, set()
    gross_known = True

    for c in cases:
        for i, e in enumerate(c.events):
            if e.kind != "gate_decision":
                continue
            ec.total += 1
            v = e.verdict or "allow"
            if v == "block":
                ec.block += 1
            elif v == "warn":
                ec.warn += 1
            else:
                ec.allow += 1
            if e.latency_us is not None:
                ec.latencies_us.append(float(e.latency_us))
            if v != "block":
                continue
            rec = any(x.kind == "execute_tool" and x.activity == e.activity
                      for x in c.events[i + 1:])
            if rec:
                ec.recovered += 1
            else:
                # A block the agent never got past cost the whole session.
                if c.cost is None:
                    gross_known = False
                else:
                    unrecovered += c.cost
            # What the prevented call would have cost: the LLM turn that
            # produced it. Where a rule type has no such cost, say so.
            prev = None
            for x in c.events[:i]:
                if x.kind == "call_llm":
                    prev = x
            if prev is None:
                excluded.add(e.rule or "unknown rule")
                continue
            from .pricing import step_cost
            sc = step_cost(prev.provider, prev.model, prev.in_tokens or 0,
                           prev.out_tokens or 0)
            if sc is None:
                gross_known = False
            else:
                gross += sc

    ec.loss_prevented_gross = gross if gross_known else None
    ec.loss_from_unrecovered = unrecovered if gross_known else None
    ec.excluded_types = sorted(excluded)
    return ec


# ----------------------------------------------------------------- the miner

@dataclass
class Suggestion:
    statements: list
    types: list
    support: int
    applicable: int
    held: int
    confidence: float
    is_trivial: bool = False
    trivial_reason: str = ""
    value: float = 0.0
    rules: list = field(default_factory=list)

    @property
    def exceptions(self) -> int:
        return max(0, self.applicable - self.held)


def _pair(rule) -> tuple | None:
    p = rule.params
    for a, b in (("require", "before"), ("after", "never"), ("when", "then")):
        if a in p and b in p:
            return tuple(sorted((str(p[a]), str(p[b]))))
    return None


def rank_suggestions(divergence, declared: list[RuleState]) -> list[Suggestion]:
    """Near-misses first. A rule that always holds would never fire.

    Support x confidence is the wrong objective: it ranks the candidates that
    prevent nothing at the top. The valuable candidate is the one with
    exceptions, because the exceptions are the cases worth catching.
    """
    if divergence is None or not divergence.mined_not_declared:
        return []
    declared_pairs = set()
    for st in declared:
        declared_pairs.add(st.rule_id)

    # §11.2 — a precedence and its not-succession dual on the same pair are
    # one observation stated twice.
    grouped: dict[tuple, Suggestion] = {}
    for m in divergence.mined_not_declared:
        key = _pair(m.rule) or (m.rule.describe(),)
        applicable = getattr(m, "support", 0)
        held = int(round(applicable * getattr(m, "confidence", 1.0)))
        s = grouped.get(key)
        if s is None:
            s = Suggestion(statements=[], types=[], support=applicable,
                           applicable=applicable, held=held,
                           confidence=getattr(m, "confidence", 1.0))
            grouped[key] = s
        s.statements.append(m.rule.describe())
        s.types.append(m.rule.type)
        s.rules.append(m.rule)
        s.support = max(s.support, applicable)
        s.applicable = max(s.applicable, applicable)
        s.held = min(s.held, held) if s.held else held
        s.confidence = min(s.confidence, getattr(m, "confidence", 1.0))

    out = []
    for s in grouped.values():
        s.types = sorted(set(s.types))
        if s.exceptions == 0:
            s.is_trivial = True
            s.trivial_reason = "held in every applicable case; it would never fire"
        cluster = 1.0
        s.value = 0.0 if s.is_trivial else s.exceptions * cluster
        out.append(s)
    out.sort(key=lambda s: (-s.value, -s.support))
    return out
