"""Findings: a measured problem, its computed severity, and the action for it.

Severity is never written here. Each generator reports what it measured —
impact, the numerator and denominator behind it — and `severity.score()`
assigns the band, confidence and rank. That separation is the point: a finding
cannot talk itself up.
"""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field

from . import severity as sev
from .constraints import Rule
from .divergence import DivergenceReport
from .events import LOOP_MARK, Case
from .metrics import Overview, Unknown, is_known, is_resolved, terminal_activity
from .policy import RECOVERY_FLOOR
from .pricing import step_cost
from .variants import VariantRow


@dataclass
class CTA:
    label: str
    cls: str                       # A enforce | B configure | C investigate | D route
    kind: str                      # preview | nav | copy | ticket | export | subscribe
    rule: Rule | None = None
    target: str = ""
    payload: str = ""
    primary: bool = False
    note: str = ""                 # why this verb is shaped the way it is

    @property
    def needs_preview(self) -> bool:
        return self.cls in ("A", "B")


@dataclass
class Evidence:
    label: str
    value: str


@dataclass
class Insight:
    finding_id: str
    title: str
    claim: str                     # numbers first, denominator included
    scored: sev.Scored
    evidence: list[Evidence] = field(default_factory=list)
    recommendation: str = ""
    impact_usd: float | None = None
    impact_tokens: int | None = None
    impact_count: int | None = None
    impact_unit: str = ""
    ctas: list[CTA] = field(default_factory=list)
    sample_cases: list[str] = field(default_factory=list)
    drill: str = ""
    unknown: Unknown | None = None

    # convenience passthroughs so the renderer never recomputes severity
    @property
    def id(self) -> str:
        return self.finding_id

    @property
    def severity(self) -> str:
        return self.scored.severity

    @property
    def rank(self) -> float:
        return self.scored.rank_score

    @property
    def suppressed(self) -> bool:
        return self.scored.suppressed


def _tok(n) -> str:
    return f"{int(n):,}".replace(",", " ")


def _usd(v) -> str:
    if v is None:
        return "unknown"
    return f"${v:,.4f}" if abs(v) < 1 else f"${v:,.2f}"


def _share(v: float | None, cold: bool, digits: int = 1) -> str:
    """A share, or nothing at all below the cold-start floor (§8)."""
    return "" if (v is None or cold) else f"{v:.{digits}%}"


def _rate(k: int, n: int, cold: bool) -> str:
    """Design law 4: a rate always carries its numerator and denominator, and
    below the cold-start floor it renders as counts only."""
    return f"{k} of {n}" if cold else f"{k / n:.1%} · {k} of {n}"


# --------------------------------------------------------------- generators

#: Aelio observes and constrains; it does not route traffic. A model change
#: is a real recommendation and a fake capability, so it leaves as a ticket
#: rather than a preview that implies Aelio will apply it.
ROUTE_NOTE = ("Aelio does not route traffic. This copies the change for "
              "whoever owns the model configuration.")


def _route_cta(vid: str, cases, path) -> CTA:
    models = sorted({e.model for c in cases if c.path == path
                     for e in c.events if e.kind == "call_llm" and e.model})
    on = f" (currently {', '.join(models[:2])})" if models else ""
    return CTA(f"Route {vid} to a cheaper model", "D", "ticket", note=ROUTE_NOTE,
               payload=f"Route {vid} to a cheaper model{on}")


def _binding_ceiling(cases, target) -> int | None:
    """A per-case token ceiling that would actually bite on `target`.

    A ceiling set at the outlier's own maximum blocks nothing and saves
    nothing; the preview then reports $0.00 and the card proposes a no-op.
    The corpus p95 is the tail everywhere, and it binds here by construction.
    """
    totals = sorted(c.tokens for c in cases if c.tokens)
    if not totals:
        return None
    p95 = totals[min(len(totals) - 1, int(round(0.95 * len(totals))))]
    cap = int(p95)
    if target is not None and cap >= (target.max_tokens or target.p95_tokens or 0):
        cap = int(target.med_tokens or 0)          # still above the median path
    return cap or None


def loop_tax(cases, o: Overview) -> Insight | None:
    looped = [c for c in cases if c.repeats]
    if not looped:
        return None
    tokens, usd, known = 0, 0.0, True
    per_tool: dict[str, int] = {}
    for c in looped:
        prev_llm, run_tool, run_len = None, None, 0
        for e in c.events:
            if e.kind == "call_llm":
                prev_llm = e
            elif e.kind == "execute_tool":
                run_len = run_len + 1 if e.activity == run_tool else 1
                run_tool = e.activity
                if run_len > 1:
                    per_tool[e.activity] = per_tool.get(e.activity, 0) + 1
                    if prev_llm is not None:
                        tokens += (prev_llm.in_tokens or 0) + (prev_llm.out_tokens or 0)
                        p = step_cost(prev_llm.provider, prev_llm.model,
                                      prev_llm.in_tokens or 0, prev_llm.out_tokens or 0)
                        if p is None:
                            known = False
                        else:
                            usd += p
    if not per_tool:
        return None
    worst, worst_n = max(per_tool.items(), key=lambda kv: kv[1])
    med = statistics.median([c.repeats for c in looped])
    s = sev.score("loop-tax", impact_period=usd if known else None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=len(looped), n=len(cases), impact_tokens=tokens,
                  token_total=o.tokens_in + o.tokens_out)
    rule = Rule("C-LOOP", "cost", {"max_tool_repeats": 2, "tool": worst})
    return Insight(
        finding_id="loop-tax", title="Loop tax", scored=s,
        claim=(f"{_rate(len(looped), len(cases), s.cold)} cases repeat an activity "
               f"consecutively (median {med:.0f} extra); ~{_tok(tokens)} tokens "
               f"attributable to repeats."),
        evidence=[Evidence("cases", _rate(len(looped), len(cases), s.cold)),
                  Evidence("median extra repeats", f"{med:.0f}"),
                  Evidence("tokens", _tok(tokens)),
                  Evidence("worst offender", f"{worst} ×{worst_n}")],
        recommendation=f"max_tool_repeats({worst}, 2)",
        impact_usd=usd if known else None, impact_tokens=tokens,
        impact_count=len(looped), impact_unit="cases",
        sample_cases=[c.case_id for c in looped[:3]], drill="has-loop",
        ctas=[CTA("Cap this loop", "A", "preview", rule=rule, primary=True),
              CTA(f"View the {len(looped)} sessions", "C", "nav", target="has-loop"),
              CTA("Export CSV", "D", "export", target="loops")])


def context_growth(cases, o: Overview) -> Insight | None:
    """Cases whose last LLM step is much larger than their first — history
    nobody compacted, paid for on every subsequent turn."""
    multi = [c for c in cases if len(c.llm_token_series) >= 3]
    if not multi:
        return None
    grown, excess_tokens = [], 0
    for c in multi:
        first, last = c.llm_token_series[0], c.llm_token_series[-1]
        if first and last / first >= 1.8:
            grown.append(c)
            # tokens above a flat-context counterfactual
            excess_tokens += sum(max(0, t - first) for t in c.llm_token_series[1:])
    if not grown:
        return None
    blended = None
    if o.spend_known and (o.tokens_in + o.tokens_out):
        blended = o.spend_total / (o.tokens_in + o.tokens_out) * excess_tokens
    ratio = statistics.median(
        [c.llm_token_series[-1] / c.llm_token_series[0] for c in grown])
    s = sev.score("context-growth", impact_period=blended,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=len(grown), n=len(multi), impact_tokens=excess_tokens,
                  token_total=o.tokens_in + o.tokens_out)
    return Insight(
        finding_id="context-growth", title="Context growth inside cases", scored=s,
        claim=(f"{_rate(len(grown), len(multi), s.cold)} multi-step cases end with an "
               f"LLM step {ratio:.1f}× the size of their first — "
               f"~{_tok(excess_tokens)} tokens of uncompacted history."),
        evidence=[Evidence("cases", _rate(len(grown), len(multi), s.cold)),
                  Evidence("median growth", f"{ratio:.1f}×"),
                  Evidence("excess tokens", _tok(excess_tokens)),
                  *([Evidence("of all tokens",
                              _share(excess_tokens / max(o.tokens_in + o.tokens_out, 1),
                                     s.cold))] if not s.cold else [])],
        recommendation="compact_history(keep_last=4)",
        impact_usd=blended, impact_tokens=excess_tokens,
        impact_count=len(grown), impact_unit="cases",
        sample_cases=[c.case_id for c in grown[:3]],
        ctas=[CTA("Compact the history", "B", "preview", primary=True,
                  target="compact:keep_last=4"),
              CTA("Copy fix", "D", "copy",
                  payload="Trim tool results and older turns before re-sending; "
                          "keep the last 4 exchanges and a running summary."),
              CTA("View sessions", "C", "nav", target="")])


def expensive_tail(rows, cases, o: Overview) -> Insight | None:
    if not rows or not o.spend_known or not rows[0].spend:
        return None
    top = rows[0]
    if top.spend_share < 0.15 or top.share > 0.25:
        return None
    by_cost = sorted((c for c in cases if c.cost is not None), key=lambda c: -(c.cost or 0))
    n5 = max(1, len(by_cost) // 20)
    conc = sum(c.cost or 0 for c in by_cost[:n5]) / max(sum(c.cost or 0 for c in by_cost), 1e-9)
    ceiling = _binding_ceiling(cases, top)
    s = sev.score("expensive-tail", impact_period=top.spend,
                  spend_period=o.spend_total, 
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=top.n, n=len(cases))
    ctas = []
    if ceiling:
        ctas.append(CTA("Set token ceiling", "A", "preview", primary=True,
                        rule=Rule("C-CEIL", "cost", {"per_case_tokens": ceiling})))
    ctas += [_route_cta(top.variant_id, cases, top.path),
             CTA(f"Open {top.n} sessions", "C", "nav", target=f"variant:{top.variant_id}")]
    return Insight(
        finding_id="expensive-tail", title=f"Expensive tail variant {top.variant_id}",
        scored=s,
        claim=(f"{top.variant_id} is {_rate(top.n, len(cases), s.cold)} of traffic and "
               + (f"{top.spend_share:.1%} of spend " if not s.cold else "")
               + f"({_usd(top.spend)} of {_usd(o.spend_total)})."),
        evidence=[Evidence("cases", _rate(top.n, len(cases), s.cold)),
                  Evidence("median tokens", _tok(top.med_tokens)),
                  Evidence("p95 tokens", _tok(top.p95_tokens)),
                  *([Evidence("top 5% of sessions hold", f"{conc:.1%} of spend")]
                    if not s.cold else [])],
        recommendation=(f"max_case_tokens({_tok(ceiling)})" if ceiling
                        else "route this variant to a cheaper model"),
        impact_usd=top.spend, impact_count=top.n, impact_unit="cases",
        drill=f"variant:{top.variant_id}", ctas=ctas,
        sample_cases=[c.case_id for c in cases if c.path == top.path][:3])


def no_terminal_activity(cases, o: Overview) -> Insight | None:
    if not o.terminal:
        return None
    silent = [c for c in cases
              if not is_resolved(c, terminal_activity(c))
              and (c.outcome or "") not in ("error", "escalated", "blocked")]
    if not silent:
        return None
    stops: dict[str, int] = {}
    for c in silent:
        stops[terminal_activity(c) or "(no tool calls)"] = \
            stops.get(terminal_activity(c) or "(no tool calls)", 0) + 1
    worst, worst_n = max(stops.items(), key=lambda kv: kv[1])
    lost = sum(c.cost or 0 for c in silent)
    known = all(c.cost is not None for c in silent)
    first = sorted({c.path[0].removesuffix(LOOP_MARK) for c in cases if c.path})
    s = sev.score("no-terminal-activity", impact_period=lost if known else None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=len(silent), n=len(cases))
    rule = Rule("R-CLOSE", "response",
                {"when": first[0] if first else worst, "then": o.terminal})
    return Insight(
        finding_id="no-terminal-activity", title="Sessions that never close", scored=s,
        claim=(f"{_rate(len(silent), len(cases), s.cold)} sessions ended with no error "
               f"and no `{o.terminal}`. {worst_n} of them stopped after `{worst}`."),
        evidence=[Evidence("sessions", _rate(len(silent), len(cases), s.cold)),
                  Evidence("most common last step", f"{worst} ({worst_n})"),
                  Evidence("spend on them", _usd(lost) if known else "unknown")],
        recommendation=f"response({rule.params['when']} -> {o.terminal})",
        impact_usd=lost if known else None,
        impact_count=len(silent), impact_unit="sessions",
        sample_cases=[c.case_id for c in silent[:3]], drill="outcome:abandoned",
        ctas=[CTA("Require a terminal activity", "A", "preview", rule=rule, primary=True),
              CTA("Alert above 10%", "B", "subscribe", target="silent_failure_rate>0.10"),
              CTA(f"Open {len(silent)} sessions", "C", "nav", target="outcome:abandoned")])


def _violation_cta(state, rid: str, n: int) -> CTA:
    """§6.4 — a CTA must never propose the state the rule is already in."""
    if state is None:
        return CTA(f"Add {rid} in observe", "A", "preview", primary=True)
    if state.mode == "observe" and not state.promotion_eligible:
        return CTA(f"View the {n} cases", "C", "nav", target=f"rule:{rid}", primary=True)
    if state.mode in ("observe", "warn"):
        return CTA(f"Promote {rid} to block", "A", "preview", primary=True)
    return CTA("Applied &middot; view impact", "C", "nav", target="actions", primary=True)


def rule_violations(divergence: DivergenceReport | None, cases, o: Overview,
                    rule_states=None):
    """One finding per broken rule type. Harm is H3 — a declared policy broke."""
    out = []
    if divergence is None:
        return out
    states = {st.rule_id: st for st in (rule_states or [])}

    def _attach(cta, rule):
        if cta.kind == "preview" and cta.rule is None:
            cta.rule = rule
        return cta

    def _dedupe(ctas):
        """The mode-branched primary can land on the same verb as a secondary."""
        out, seen = [], set()
        for c in ctas:
            if c.label in seen:
                continue
            seen.add(c.label)
            out.append(c)
        return out

    kind = {"precedence": "precedence-violation", "prohibition": "precedence-violation",
            "not_succession": "precedence-violation", "value": "value-violation",
            "freshness": "freshness-violation"}
    for rr in divergence.declared:
        if not rr.violations or rr.rule.type not in kind:
            continue
        fid = kind[rr.rule.type]
        p = rr.rule.params
        subject = p.get("before") or p.get("never") or p.get("fact") or "an action"
        lost = sum(c.cost or 0 for c in cases if c.case_id in set(rr.violations))
        s = sev.score(fid, impact_period=lost if o.spend_known else None,
                      spend_period=o.spend_total if o.spend_known else None,
                      period_days=o.window_days if is_known(o.window_days) else None,
                      k=len(rr.violations), n=max(rr.applicable, 1))
        out.append(Insight(
            finding_id=fid, scored=s,
            title=f"{subject} runs without its precondition"
                  if fid == "precedence-violation" else
                  sev.REGISTRY[fid].title,
            claim=(f"{_rate(len(rr.violations), rr.applicable, s.cold)} applicable cases "
                   f"broke {rr.rule.id} — {rr.rule.describe()}."),
            evidence=[Evidence("rule", rr.rule.id),
                      Evidence("violations",
                               _rate(len(rr.violations), rr.applicable, s.cold)),
                      *([Evidence("holds", f"{(rr.held_ratio or 0):.1%}")]
                        if not s.cold else [])],
            recommendation=f"{rr.rule.type}({rr.rule.describe()})",
            impact_usd=lost if o.spend_known else None,
            impact_count=len(rr.violations), impact_unit="unsafe calls",
            sample_cases=list(rr.violations)[:3], drill=f"rule:{rr.rule.id}",
            ctas=_dedupe([
                _attach(_violation_cta(states.get(rr.rule.id), rr.rule.id,
                                       len(rr.violations)), rr.rule),
                CTA(f"View the {len(rr.violations)} cases", "C", "nav",
                    target=f"rule:{rr.rule.id}"),
                CTA("Create ticket", "D", "ticket",
                    payload=f"{rr.rule.id}: {rr.rule.describe()}")])))
    return out


def unused_tools(cases, o: Overview, inventory=None) -> Insight:
    offered = set(inventory or [])
    for c in cases:
        for e in c.events:
            if e.kind == "tool_inventory" and e.args:
                try:
                    offered.update(json.loads(e.args))
                except (ValueError, TypeError):
                    pass
    called = {a.removesuffix(LOOP_MARK) for c in cases for a in c.raw_path}
    zero = sev.score("unused-tools", impact_period=None, spend_period=None,
                     period_days=None, k=0, n=max(len(cases), 1))
    if not offered:
        return Insight(
            finding_id="unused-tools", title="Tools you never call", scored=zero,
            claim="Aelio sees the tools your agent ran, not the ones it was offered.",
            unknown=Unknown("no tool inventory in this log",
                            "aelio.gate.inventory / --tools"),
            recommendation="run behind aelio-gate, or pass --tools tools.json",
            ctas=[CTA("How to supply the inventory", "D", "copy",
                      payload="aelio analyze ./spool --tools tools.json")])
    never = sorted(offered - called)
    if not never:
        return Insight(
            finding_id="unused-tools", title="Tools you never call", scored=zero,
            claim=f"All {len(offered)} offered tools fired at least once. No dead surface.",
            evidence=[Evidence("offered", f"{len(offered)}")],
            ctas=[CTA("View tool surface", "C", "nav", target="cost")])
    s = sev.score("unused-tools", impact_period=None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=len(never), n=len(offered))
    return Insight(
        finding_id="unused-tools", title="Tools you never call", scored=s,
        claim=(f"{_rate(len(never), len(offered), False)} tools never fired in "
               f"{len(cases)} sessions. Their schemas ride on every request."),
        evidence=[Evidence("never fired", ", ".join(never[:6])),
                  Evidence("offered", f"{len(offered)}"),
                  Evidence("schema cost", "unknown")],
        recommendation=f"prune_tools({', '.join(never[:4])})",
        impact_count=len(never), impact_unit="dead tools",
        ctas=[CTA(f"Prune {len(never)} tools", "B", "preview", primary=True,
                  target="prune:" + ",".join(never)),
              CTA("Keep, mark expected", "D", "copy", payload="dismiss unused-tools"),
              CTA("View tool surface", "C", "nav", target="cost")])


def cache_destruction(cases, o: Overview) -> Insight | None:
    zero = sev.score("cache-destruction", impact_period=None, spend_period=None,
                     period_days=None, k=0, n=max(len(cases), 1))
    if not is_known(o.cached):
        return Insight(
            finding_id="cache-destruction", title="Cache efficiency", scored=zero,
            claim="Your instrumentation is not reporting cache tokens.",
            unknown=o.cached if isinstance(o.cached, Unknown) else None,
            recommendation="four attribute spellings are supported; see setup",
            ctas=[CTA("Supported attributes", "D", "copy",
                      payload="gen_ai.usage.cache_read.input_tokens · "
                              "gen_ai.usage.cached_input_tokens · "
                              "gen_ai.usage.cache_read_input_tokens · "
                              "llm.token_count.prompt_details.cache_read")])
    multi = [c for c in cases if c.llm_steps > 1]
    if not multi:
        return None
    ratio = o.cached / max(o.tokens_in, 1)
    if ratio >= 0.3:
        return None
    miss = None
    if o.spend_known and o.tokens_in:
        miss = o.spend_total * ((o.tokens_in - o.cached) / max(o.tokens_in + o.tokens_out, 1)) * 0.9
    s = sev.score("cache-destruction", impact_period=miss,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=len(multi), n=len(cases))
    return Insight(
        finding_id="cache-destruction", title="Cache destruction", scored=s,
        claim=(f"Cached input is {_tok(o.cached)} of {_tok(o.tokens_in)} input tokens"
               + (f" ({ratio:.1%})" if not s.cold else "")
               + f" across {_rate(len(multi), len(cases), s.cold)} multi-step sessions."),
        evidence=[Evidence("cached", _tok(o.cached)),
                  Evidence("input tokens", _tok(o.tokens_in)),
                  Evidence("multi-step sessions", _rate(len(multi), len(cases), s.cold))],
        recommendation="pin_tool_schema_order()", impact_usd=miss,
        impact_count=len(multi), impact_unit="sessions",
        ctas=[CTA("Pin tool schema order", "B", "preview", primary=True,
                  target="pin:schema-order"),
              CTA("Copy fix", "D", "copy",
                  payload="Keep the system prompt and tool schema byte-identical "
                          "between calls; move timestamps out of the prefix."),
              CTA("View sessions", "C", "nav", target="")])


def rule_ready_to_promote(rule_states, cases, o: Overview) -> list[Insight]:
    """§6.1 — the verb this screen was missing.

    A rule that has held everywhere is either correct and worth promoting, or
    trivial and worth deleting. Saying neither is how a policy surface fills
    with decoration nobody dares touch.
    """
    out = []
    for st in rule_states or []:
        if not st.promotion_eligible:
            continue
        s = sev.score("rule-ready-to-promote", impact_period=None,
                      spend_period=o.spend_total if o.spend_known else None,
                      period_days=o.window_days if is_known(o.window_days) else None,
                      k=st.held, n=max(st.applicable, 1))
        out.append(Insight(
            finding_id="rule-ready-to-promote", scored=s,
            title=f"{st.rule_id} has held in every applicable case",
            claim=(f"{st.type.replace('_', ' ')} rule: {st.statement}. "
                   f"Held {_rate(st.held, st.applicable, st.cold)} applicable cases "
                   f"over {st.observe_days:.0f} days observing. Promoting to block "
                   f"would have stopped {st.would_block} calls."),
            evidence=[Evidence("held", _rate(st.held, st.applicable, st.cold)),
                      Evidence("observing", f"{st.observe_days:.0f} days"),
                      Evidence("would have blocked", f"{st.would_block}")],
            recommendation=f"mode({st.rule_id}) = block",
            impact_count=st.applicable, impact_unit="cases held",
            drill=f"rule:{st.rule_id}",
            ctas=[CTA(f"Promote {st.rule_id} to block", "A", "preview", primary=True,
                      target=f"mode:{st.rule_id}:block"),
                  CTA("Keep observing", "D", "copy",
                      payload=f"aelio dismiss --insight rule-ready-to-promote "
                              f"--reason needs-more-time"),
                  CTA("Rule is trivial, delete it", "D", "copy",
                      payload=f"# remove {st.rule_id} from constraints.yaml")]))
    return out


def rule_blocking_healthy_work(cases, o: Overview, rule_states=None,
                               economics=None) -> Insight | None:
    """§6.2 — the finding that tells the user to loosen Aelio's own grip.

    A product that only ever asks you to tighten is one you switch off the
    first time it breaks something.
    """
    per_rule = [st for st in (rule_states or [])
                if st.blocks >= 3 and (st.recovery_rate or 0) < RECOVERY_FLOOR]
    worst = per_rule[0] if per_rule else None
    blocks = worst.blocks if worst else (economics.block if economics else 0)
    recovered = worst.recovered if worst else (economics.recovered if economics else 0)
    if not blocks or recovered / blocks >= RECOVERY_FLOOR:
        return None

    culprit = worst.rule_id if worst else None
    if culprit is None:
        counts: dict[str, int] = {}
        for c in cases:
            for i, e in enumerate(c.events):
                if e.kind == "gate_decision" and e.verdict == "block" and e.rule:
                    if not any(x.kind == "execute_tool" and x.activity == e.activity
                               for x in c.events[i + 1:]):
                        counts[e.rule] = counts.get(e.rule, 0) + 1
        culprit = max(counts, key=counts.get) if counts else "the gate"

    dead = blocks - recovered
    lost = [c for c in cases
            if any(e.kind == "gate_decision" and e.verdict == "block"
                   for e in c.events)
            and not is_resolved(c, terminal_activity(c))]
    s = sev.score("rule-blocking-healthy", impact_period=None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=dead, n=blocks)
    return Insight(
        finding_id="rule-blocking-healthy", scored=s,
        title="The gate is stopping work the agent cannot recover from",
        claim=(f"{blocks} blocks this period. The agent recovered from {recovered}. "
               f"{len(lost)} sessions ended without a terminal activity after a block. "
               f"{culprit} accounts for most of it."),
        evidence=[Evidence("blocks", f"{blocks}"),
                  Evidence("recovered", _rate(recovered, blocks, blocks < 30)),
                  Evidence("sessions lost", f"{len(lost)}"),
                  Evidence("rule", culprit)],
        recommendation=f"mode({culprit}) = warn",
        impact_count=dead, impact_unit="dead ends", drill=f"rule:{culprit}",
        ctas=[CTA(f"Downgrade {culprit} to warn", "A", "preview", primary=True,
                  target=f"mode:{culprit}:warn"),
              CTA("Raise the cap", "A", "preview", target=f"cap:{culprit}"),
              CTA(f"View the {len(lost)} sessions", "C", "nav", target="has-block")])


def rule_degrading(rule_states, cases, o: Overview) -> list[Insight]:
    """§6.3 — adherence falling, named against the deploy it followed."""
    out = []
    versions = sorted({e.version for c in cases for e in c.events if e.version})
    for st in rule_states or []:
        prior, now = st.held_ratio_prior, st.held_ratio
        if prior is None or now is None or st.applicable < sev.MIN_N_FOR_RATES:
            continue
        if prior - now < 0.10:
            continue
        s = sev.score("rule-degrading", impact_period=None,
                      spend_period=o.spend_total if o.spend_known else None,
                      period_days=o.window_days if is_known(o.window_days) else None,
                      k=st.violations, n=max(st.applicable, 1))
        ver = f" First divergence follows {versions[-1]}." if versions else ""
        out.append(Insight(
            finding_id="rule-degrading", scored=s,
            title=f"{st.rule_id} adherence is falling",
            claim=(f"{prior:.1%} to {now:.1%} across the window.{ver}"),
            evidence=[Evidence("was", f"{prior:.1%}"), Evidence("now", f"{now:.1%}"),
                      Evidence("violations", f"{st.violations}")],
            recommendation=f"compare versions for {st.rule_id}",
            impact_count=st.violations, impact_unit="violations",
            drill=f"rule:{st.rule_id}",
            ctas=[CTA("Compare versions", "C", "nav", target="behaviour", primary=True),
                  CTA(f"View the {st.violations} violations", "C", "nav",
                      target=f"rule:{st.rule_id}"),
                  CTA("Create ticket", "D", "ticket",
                      payload=f"{st.rule_id} adherence fell to {now:.1%}")]))
    return out


# ------------------------------------------- Behaviour screen (§2 of the
# Behaviour rebuild spec). These say at variant granularity what the
# corpus-level findings say in aggregate, so the screen that draws the process
# map also carries a verdict about it.

#: Variant ids are assigned by the variant table, never authored.
_VARIANT_ID = re.compile(r"V\d+")


def _join(names: list[str]) -> str:
    """`V3 and V6`, `V3, V6 and V8` — a list a person would read aloud."""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _arrow(path: tuple[str, ...], cap: int = 8) -> str:
    acts = [a.removesuffix(LOOP_MARK) + (" x2+" if a.endswith(LOOP_MARK) else "")
            for a in path]
    if len(acts) > cap:
        acts = acts[:cap - 1] + [f"... +{len(path) - cap + 1} more"]
    return " -> ".join(acts)


def variant_never_terminates(rows, cases, o: Overview) -> Insight | None:
    """§2.1 — Reliability's `no-terminal-activity`, told per variant.

    Same population, same fix, same preview; what is new is the attribution.
    A product owner cannot act on "25% of sessions never close" but can act on
    "V3 and V6 never close", because a variant is a thing you can forbid.
    """
    if not o.terminal or not rows:
        return None
    dead = [r for r in rows if r.terminal_activity is None]
    if not dead or len(dead) == len(rows):
        # Every variant failing to close is not a variant finding; it is a
        # broken terminal-activity guess, and Reliability already says so.
        return None
    k = sum(r.n for r in dead)
    n = len(cases)
    known = all(r.spend_known for r in dead) and o.spend_known
    lost = sum(r.spend for r in dead)
    s = sev.score("variant-never-terminates",
                  impact_period=lost if known else None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=k, n=max(n, 1))
    vids = _join([r.variant_id for r in dead])
    ends = _join(sorted({r.path[-1].removesuffix(LOOP_MARK)
                         for r in dead if r.path})) or "no tool call at all"
    live = [r for r in rows if r.terminal_activity is not None]
    tail = (f" Every other variant ends in {o.terminal}."
            if live and all(r.terminal_activity == o.terminal for r in live) else "")
    first = sorted({c.path[0].removesuffix(LOOP_MARK) for c in cases if c.path})
    rule = Rule("R-CLOSE", "response",
                {"when": first[0] if first else o.terminal, "then": o.terminal})
    ev = [Evidence(r.variant_id, f"{r.n} cases, {_usd(r.spend) if r.spend_known else 'unknown'}")
          for r in dead[:4]]
    ev.append(Evidence("of all cases", _rate(k, n, s.cold)))
    if known and o.spend_known and o.spend_total:
        ev.append(Evidence("of spend", f"{lost / o.spend_total:.1%}"))
    return Insight(
        finding_id="variant-never-terminates", scored=s,
        title=(f"{len(dead)} variants never reach {o.terminal}" if len(dead) > 1
               else f"{dead[0].variant_id} never reaches {o.terminal}"),
        claim=(f"{vids} {'ends' if len(dead) == 1 else 'end'} at {ends}. "
               + ("It does not reach a terminal activity." if len(dead) == 1
                  else "Neither reaches a terminal activity." if len(dead) == 2
                  else "None of them reaches a terminal activity.")
               + tail),
        evidence=ev,
        recommendation=f"require_terminal_activity({o.terminal})",
        impact_usd=lost if known else None,
        impact_count=k, impact_unit="sessions",
        sample_cases=[cid for r in dead for cid in r.sample_cases][:3],
        drill="outcome:abandoned",
        ctas=[CTA("Require a terminal activity", "A", "preview", rule=rule,
                  primary=True),
              CTA(f"Mark {dead[0].variant_id} as expected", "D", "triage",
                  target=f"{dead[0].variant_id}:expected"),
              CTA(f"View {k} sessions", "C", "nav", target="outcome:abandoned"),
              CTA("Create ticket", "D", "ticket",
                  payload=f"{vids} never reach {o.terminal} ({k} of {n} cases)")])


def _breach_phrase(rule: Rule) -> str:
    """How this rule reads when a variant is the subject of the sentence."""
    p = rule.params
    if rule.type == "precedence":
        return f"runs {p['before']} before {p['require']}"
    if rule.type in ("prohibition", "not_succession"):
        return f"runs {p['never']} after {p['after']}"
    if rule.type == "freshness":
        return f"runs {p['before']} on stale {p['fact']}"
    if rule.type == "value":
        return f"breaks {p['assert']}"
    return f"breaks {rule.id}"


def variant_violates_policy(rows, divergence, base: list[Insight]) -> list[Insight]:
    """§2.2 — the Behaviour reading of a violation the Policy screen already has.

    Derived from Policy's own finding object, never recomputed: the two cards
    share one `Scored` instance and one `Rule`, so they cannot drift apart on
    severity, confidence, impact or preview. Only the sentence differs, because
    only the subject differs — there it is a rule, here it is a path.
    """
    out: list[Insight] = []
    if divergence is None or not rows:
        return out
    by_rule = {b.drill.split(":", 1)[1]: b for b in base
               if b.drill.startswith("rule:")}
    for rr in divergence.declared:
        b = by_rule.get(rr.rule.id)
        if b is None or not rr.violations:
            continue
        bad = set(rr.violations)
        hit = sorted((r for r in rows if bad & set(r.case_ids)),
                     key=lambda r: -len(bad & set(r.case_ids)))
        if not hit:
            continue
        vids = _join([r.variant_id for r in hit])
        # `Forbid this path` previews the declared rule itself. A fresh
        # prohibition against the offending transition would also fire on the
        # variants that take that transition legitimately; the precedence rule
        # is the one that forbids this path and only this path.
        forbid = CTA("Forbid this path", "A", "preview", rule=rr.rule, primary=True)
        out.append(Insight(
            finding_id="variant-violates-policy", scored=b.scored,
            title=(f"{hit[0].variant_id} {_breach_phrase(rr.rule)}" if len(hit) == 1
                   else f"{vids} break {rr.rule.id}"),
            claim=(f"{_arrow(hit[0].path)}. Breaks {rr.rule.id} "
                   f"({rr.rule.type}: {rr.rule.describe()})."),
            evidence=[Evidence("applicable cases",
                               _rate(len(rr.violations), rr.applicable, b.scored.cold)),
                      Evidence("spend", _usd(b.impact_usd) if b.impact_usd is not None
                               else "unknown"),
                      Evidence("variants", vids)],
            recommendation=f"{rr.rule.type}({rr.rule.describe()})",
            impact_usd=b.impact_usd, impact_count=len(rr.violations),
            impact_unit="unsafe calls",
            sample_cases=list(rr.violations)[:3], drill=f"rule:{rr.rule.id}",
            ctas=[forbid,
                  CTA(f"View the {len(rr.violations)} "
                      f"{'case' if len(rr.violations) == 1 else 'cases'}", "C",
                      "nav", target=f"rule:{rr.rule.id}"),
                  CTA(f"Open {rr.rule.id} in Policy", "C", "nav", target="policy")]))
    return out


def expensive_variant(rows, cases, o: Overview) -> Insight | None:
    """§2.3 — a cost-per-case outlier, which the spend ranking hides.

    Fires on the rate, not the total: the most expensive way to work is often
    a rare one, and ranking by total spend buries it below the common paths.
    """
    priced = [r for r in rows if r.cost_per_case is not None and r.n]
    if len(priced) < 3:
        return None
    rates = sorted(r.cost_per_case for r in priced)
    med = statistics.median(rates)
    top = max(priced, key=lambda r: r.cost_per_case)
    floor = min(priced, key=lambda r: r.cost_per_case)
    if not med or not floor.cost_per_case or top is floor:
        return None
    ratio = top.cost_per_case / floor.cost_per_case
    if ratio < 2.0:
        return None                     # a spread this tight is not a finding
    excess = max(0.0, (top.cost_per_case - med) * top.n)
    s = sev.score("expensive-variant",
                  impact_period=excess if o.spend_known else None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=top.n, n=sum(r.n for r in priced))
    others = {a.removesuffix(LOOP_MARK) for r in priced if r is not top for a in r.path}
    only = sorted({a.removesuffix(LOOP_MARK) for a in top.path} - others)
    tail = (f" It is the only variant running {_join(only)}." if only else "")
    ceiling = _binding_ceiling(cases, top)
    return Insight(
        finding_id="expensive-variant", scored=s,
        title=f"{top.variant_id} costs {ratio:.1f}x the cheapest variant per case",
        claim=(f"{_usd(top.cost_per_case)} per case against a {_usd(med)} median "
               f"across {len(priced)} variants.{tail}"),
        evidence=[Evidence("per case", _usd(top.cost_per_case)),
                  Evidence("median per case", _usd(med)),
                  Evidence("cases", f"{top.n}"),
                  Evidence("total spend", _usd(top.spend) if top.spend_known
                           else "unknown")],
        recommendation=f"max_case_tokens({ceiling})" if ceiling else "",
        impact_usd=excess if o.spend_known else None,
        impact_count=top.n, impact_unit="cases",
        sample_cases=list(top.sample_cases[:3]), drill=f"variant:{top.variant_id}",
        ctas=[*([CTA("Set a token ceiling", "A", "preview", primary=True,
                     rule=Rule("R-TOK", "cost", {"per_case_tokens": ceiling}))]
                if ceiling else []),
              _route_cta(top.variant_id, cases, top.path),
              CTA(f"Inspect {top.variant_id}", "C", "nav",
                  target=f"variant:{top.variant_id}")])


def _case_version(c) -> str | None:
    return next((e.version for e in c.events if e.version), None)


def new_variant(rows, cases, o: Overview, versions: list[str]) -> Insight | None:
    """§2.4 — a path that only exists since the newest version in the window.

    Needs two versions to compare, so it stays silent until `service.version`
    or `aelio.prompt_version` has actually changed inside the window.
    """
    if len(versions) < 2 or not rows:
        return None
    latest = versions[0]
    ver_of = {c.case_id: _case_version(c) for c in cases}
    fresh = [r for r in rows
             if r.case_ids and {ver_of.get(cid) for cid in r.case_ids} == {latest}]
    if not fresh or len(fresh) == len(rows):
        return None
    k = sum(r.n for r in fresh)
    known = all(r.spend_known for r in fresh) and o.spend_known
    spend = sum(r.spend for r in fresh)
    s = sev.score("new-variant", impact_period=spend if known else None,
                  spend_period=o.spend_total if o.spend_known else None,
                  period_days=o.window_days if is_known(o.window_days) else None,
                  k=k, n=len(cases) or 1)
    vids = _join([r.variant_id for r in fresh])
    return Insight(
        finding_id="new-variant", scored=s,
        title=f"New since {latest}: {vids}",
        claim=(f"{vids} appear only under {latest}. "
               f"{_rate(k, len(cases), s.cold)} cases follow a path that did not "
               f"exist in {versions[1]}."),
        evidence=[Evidence("first seen", latest),
                  Evidence("cases", f"{k}"),
                  Evidence("spend", _usd(spend) if known else "unknown")],
        recommendation=f"review {vids} against {versions[1]}",
        impact_usd=spend if known else None,
        impact_count=k, impact_unit="cases",
        sample_cases=[cid for r in fresh for cid in r.sample_cases][:3],
        drill=f"variant:{fresh[0].variant_id}",
        ctas=[CTA(f"Inspect {fresh[0].variant_id}", "C", "nav", primary=True,
                  target=f"variant:{fresh[0].variant_id}"),
              CTA(f"Mark {fresh[0].variant_id} as expected", "D", "triage",
                  target=f"{fresh[0].variant_id}:expected"),
              CTA("Create ticket", "D", "ticket",
                  payload=f"{vids} new since {latest}")])


#: Findings a human may mark `expected` away. A policy violation is not one
#: of them; only the rule's own mode can silence it.
BLESSABLE = {"variant-never-terminates", "expensive-variant", "new-variant"}


def behaviour(rows, cases, o: Overview, divergence=None, base=None,
              versions=None, triage=None, suppressed: set[str] | None = None
              ) -> list[Insight]:
    """The Behaviour findings band, ranked by rank_score exactly as Overview is.

    Kept out of the corpus-wide list on purpose: two of these restate findings
    that already appear elsewhere, and adding them to the roll-up would count
    the same dollars twice in "if all open findings applied".
    """
    found: list[Insight] = [variant_never_terminates(rows, cases, o),
                            expensive_variant(rows, cases, o),
                            new_variant(rows, cases, o, versions or [])]
    found += variant_violates_policy(rows, divergence, base or [])
    out = [i for i in found if i is not None]
    if suppressed:
        out = [i for i in out if i.finding_id not in suppressed]
    if triage:
        # §3: `expected` is how the product stops nagging about behaviour a
        # human has already blessed. It suppresses the finding, not the row --
        # and never a declared-rule violation: a rule is unbroken on the Policy
        # screen, not by blessing the path that breaks it.
        blessed = {v for v, t in triage.items() if t.state == "expected"}
        out = [i for i in out
               if i.finding_id not in BLESSABLE
               or not (blessed and _subjects(i) and _subjects(i) <= blessed)]
    out.sort(key=lambda i: (-i.scored.rank_score,
                            sev.SEVERITIES.index(i.scored.severity),
                            -(i.impact_usd or 0)))
    return out


def _subjects(i: Insight) -> set[str]:
    """Which variants a Behaviour finding is actually about."""
    for e in i.evidence:
        if e.label == "variants":
            return {v.strip() for v in e.value.replace(" and ", ", ").split(",")}
    out = {e.label for e in i.evidence if _VARIANT_ID.fullmatch(e.label)}
    if i.drill.startswith("variant:"):
        out.add(i.drill.split(":", 1)[1])
    return out


def collect(cases, rows, o: Overview, divergence=None, inventory=None,
            suppressed: set[str] | None = None, rule_states=None,
            economics=None) -> list[Insight]:
    """Every finding this log supports, ranked by rank_score (§2.6)."""
    found = [loop_tax(cases, o), context_growth(cases, o),
             expensive_tail(rows, cases, o), no_terminal_activity(cases, o),
             rule_blocking_healthy_work(cases, o, rule_states, economics),
             unused_tools(cases, o, inventory), cache_destruction(cases, o)]
    found += rule_violations(divergence, cases, o, rule_states)
    found += rule_ready_to_promote(rule_states, cases, o)
    found += rule_degrading(rule_states, cases, o)
    out = [i for i in found if i is not None]
    if suppressed:
        out = [i for i in out if i.finding_id not in suppressed]
    # Rank, not severity. Ties break on severity, then on impact.
    out.sort(key=lambda i: (-i.scored.rank_score,
                            sev.SEVERITIES.index(i.scored.severity),
                            -(i.impact_usd or 0)))
    return out
