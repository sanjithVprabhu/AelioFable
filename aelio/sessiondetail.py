"""Session detail: folded steps, cohort baselines, and inline annotations.

Sessions is the proof surface. Every other number in the console is a derived
claim; this is where a product owner lands to confirm one with their own eyes.
Two rules follow from that and are enforced here rather than in the renderer:

* Gate decisions are a *property of the call they judged*, not events of their
  own. Folding them server-side is what stops half the log being ceremony.
* Annotations come from the same findings engine that feeds Overview. There is
  no second detection path in the client, ever.
"""
from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field

from . import severity as sev
from .events import Case
from .metrics import (TIMING_FULL, Overview, is_known, is_resolved,
                      terminal_activity, timing_quality)
from .pricing import step_cost


@dataclass
class Step:
    idx: int
    kind: str                       # llm | tool | agent_start | agent_end | error
    ts_rel_ns: int | None = None
    duration_ms: float | None = None
    model_requested: str | None = None
    model_resolved: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_cache_read: int | None = None
    tool_name: str | None = None
    tool_arguments: str | None = None
    tool_arguments_executed: str | None = None
    tool_args_diverged: bool = False
    gate: dict | None = None        # folded in: decision, rule_id, reason, recovered
    cost_usd: float | None = None
    cost_cumulative_usd: float | None = None
    tokens_cumulative: int = 0
    outcome: str | None = None

    @property
    def tokens(self) -> int | None:
        if self.tokens_in is None and self.tokens_out is None:
            return None
        return (self.tokens_in or 0) + (self.tokens_out or 0)


@dataclass
class Annotation:
    id: str
    finding_id: str
    title: str
    severity: str
    step_from: int
    step_to: int
    claim: str
    tokens: int = 0
    usd: float | None = None
    known: bool = True
    corpus_sessions: int = 0
    corpus_total: int = 0
    cta_label: str = ""
    cta_class: str = "A"
    fix_expression: str = ""


@dataclass
class Cohort:
    n: int = 0
    basis: str = "filtered"
    tok_p50: float = 0.0
    tok_sorted: list = field(default_factory=list)
    cost_median_resolved: float | None = None
    dur_sorted: list = field(default_factory=list)

    @property
    def cold(self) -> bool:
        return self.n < sev.MIN_N_FOR_RATES

    def token_pctile(self, v: int) -> int | None:
        if self.cold or not self.tok_sorted:
            return None
        below = sum(1 for x in self.tok_sorted if x < v)
        return round(below / len(self.tok_sorted) * 100)

    def cost_multiple(self, v: float | None) -> float | None:
        if self.cold or v is None or not self.cost_median_resolved:
            return None
        return v / self.cost_median_resolved

    def duration_pctile(self, v: float | None) -> int | None:
        if self.cold or v is None or not self.dur_sorted:
            return None
        below = sum(1 for x in self.dur_sorted if x < v)
        return round(below / len(self.dur_sorted) * 100)


def build_cohort(cases: list[Case]) -> Cohort:
    """Baselines over the cases actually on screen, not the whole corpus."""
    from .metrics import duration_ms
    toks = sorted(c.tokens for c in cases)
    resolved = [c.cost for c in cases
                if is_resolved(c, terminal_activity(c)) and c.cost is not None]
    durs = sorted(d for d in (duration_ms(c) for c in cases
                              if timing_quality(c) == TIMING_FULL) if is_known(d))
    return Cohort(n=len(cases), tok_sorted=toks,
                  tok_p50=statistics.median(toks) if toks else 0.0,
                  cost_median_resolved=statistics.median(resolved) if resolved else None,
                  dur_sorted=durs)


# ------------------------------------------------------------ step folding

def _norm_args(raw: str | None) -> str:
    """Arguments normalised for comparison — key order must not create a diff."""
    if not raw:
        return ""
    try:
        return json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"))
    except (ValueError, TypeError):
        return raw.strip()


def fold_steps(case: Case) -> list[Step]:
    """Events to steps, with every gate decision folded onto the call it judged.

    A `gate allow` is not something that happened; it is a fact about the tool
    call. Emitting it as a sibling row is what doubles the length of the log.
    """
    timed = timing_quality(case) == TIMING_FULL
    base = min((e.ts for e in case.events if e.ts), default=0)
    steps: list[Step] = []
    pending_gate: dict | None = None
    tok_run, cost_run, cost_known = 0, 0.0, True

    for e in case.events:
        if e.kind == "gate_decision":
            g = {"decision": e.verdict or "allow", "rule_id": e.rule,
                 "reason": e.message, "recovered": None, "activity": e.activity}
            # a decision that precedes its call attaches forward; one that
            # follows attaches back to the call it judged
            attached = False
            for st in reversed(steps):
                if st.kind == "tool" and st.tool_name == e.activity and st.gate is None:
                    st.gate = g
                    attached = True
                    break
            if not attached:
                pending_gate = g
            continue

        if e.kind == "call_llm":
            st = Step(idx=len(steps), kind="llm",
                      model_requested=e.model, model_resolved=e.model,
                      tokens_in=e.in_tokens, tokens_out=e.out_tokens,
                      tokens_cache_read=e.cached_tokens)
            st.cost_usd = step_cost(e.provider, e.model, e.in_tokens or 0,
                                    e.out_tokens or 0)
        elif e.kind == "execute_tool":
            st = Step(idx=len(steps), kind="tool", tool_name=e.activity,
                      tool_arguments=e.args)
            executed = getattr(e, "args_executed", None)
            if executed and _norm_args(executed) != _norm_args(e.args):
                st.tool_arguments_executed = executed
                st.tool_args_diverged = True
            st.cost_usd = 0.0
            if pending_gate is not None and pending_gate["activity"] == e.activity:
                st.gate, pending_gate = pending_gate, None
        elif e.kind in ("agent_start", "agent_finish"):
            st = Step(idx=len(steps),
                      kind="agent_start" if e.kind == "agent_start" else "agent_end",
                      outcome=e.outcome)
            st.cost_usd = 0.0
        else:
            st = Step(idx=len(steps), kind="error", outcome=e.outcome or e.kind)
            st.cost_usd = 0.0

        st.ts_rel_ns = (e.ts - base) if (timed and e.ts) else None
        st.duration_ms = e.duration_ms if timed else None
        tok_run += st.tokens or 0
        st.tokens_cumulative = tok_run
        if st.cost_usd is None:
            cost_known = False
        elif cost_known:
            cost_run += st.cost_usd
        st.cost_cumulative_usd = cost_run if cost_known else None
        steps.append(st)

    # a block means the call never ran; recovery is the same tool succeeding later
    for i, st in enumerate(steps):
        if st.gate and st.gate["decision"] == "block":
            st.gate["recovered"] = any(
                s.kind == "tool" and s.tool_name == st.tool_name
                and (s.gate or {}).get("decision") != "block"
                for s in steps[i + 1:])
    return steps


# ------------------------------------------------------------ annotations

def _llm_steps(steps: list[Step]) -> list[Step]:
    return [s for s in steps if s.kind == "llm"]


def _detect(case: Case, steps: list[Step], viol: dict) -> list[tuple]:
    """(finding_id, step_from, step_to, facts) for what this session evidences.

    Only pathologies a *single* session can prove. Corpus-level findings stay
    on their own screens; annotating a session with something it cannot
    evidence is how a proof surface stops being one.
    """
    out = []

    # loop tax — the same tool, byte-identical arguments
    seen: dict[tuple, list[int]] = {}
    for s in steps:
        if s.kind != "tool":
            continue
        seen.setdefault((s.tool_name, _norm_args(s.tool_arguments)), []).append(s.idx)
    for (tool, _args), idxs in seen.items():
        if len(idxs) >= 2:
            wasted = sum(st.tokens or 0 for st in steps
                         if idxs[0] < st.idx <= idxs[-1] and st.kind == "llm")
            out.append(("loop-tax", idxs[0], idxs[-1],
                        {"tool": tool, "n": len(idxs), "tokens": wasted}))

    # context growth — input tokens climbing across the session
    llms = [s for s in _llm_steps(steps) if s.tokens_in is not None]
    if len(llms) >= 3:
        first, last = llms[0].tokens_in or 0, llms[-1].tokens_in or 0
        rising = all(b.tokens_in >= a.tokens_in for a, b in zip(llms, llms[1:]))
        if first and rising and last / first > 2:
            excess = sum(max(0, (s.tokens_in or 0) - first) for s in llms[1:])
            out.append(("context-growth", llms[0].idx, llms[-1].idx,
                        {"ratio": last / first, "tokens": excess, "n": len(llms)}))

    # cache destruction — a later call that should have hit a warm prefix
    reported = any(s.tokens_cache_read is not None for s in llms)
    if reported:
        cold = [s for s in llms[1:] if not (s.tokens_cache_read or 0)]
        if cold:
            out.append(("cache-destruction", cold[0].idx, cold[-1].idx,
                        {"n": len(cold), "tokens": sum(s.tokens_in or 0 for s in cold)}))

    # silent model downgrade
    for s in llms:
        if s.model_resolved and s.model_requested and \
                s.model_resolved != s.model_requested:
            out.append(("silent-model-downgrade", s.idx, s.idx,
                        {"want": s.model_requested, "got": s.model_resolved}))

    # a blocked call, named by the rule that blocked it
    for s in steps:
        g = s.gate or {}
        if g.get("decision") == "block":
            out.append(("precedence-violation", s.idx, s.idx,
                        {"rule": g.get("rule_id") or "?", "tool": s.tool_name,
                         "recovered": g.get("recovered"),
                         "reason": g.get("reason") or ""}))

    # a rule this case broke, recorded by the divergence pass
    if case.case_id in viol:
        last = steps[-1].idx if steps else 0
        out.append(("precedence-violation", last, last,
                    {"rule": viol[case.case_id], "tool": None,
                     "recovered": None, "reason": "recorded by the divergence pass"}))

    # never reached a terminal activity
    if not is_resolved(case, terminal_activity(case)) and steps:
        out.append(("no-terminal-activity", steps[-1].idx, steps[-1].idx,
                    {"last": terminal_activity(case) or "(no tool calls)"}))
    return out


def _thin(n) -> str:
    return f"{int(n):,}".replace(",", " ")


def annotate(case: Case, steps: list[Step], o: Overview, viol: dict,
             corpus: dict, n_total: int) -> list[Annotation]:
    """Everything this session evidences, scored by the shared severity engine."""
    out: list[Annotation] = []
    blended = 0.0
    if o.spend_known and (o.tokens_in + o.tokens_out):
        blended = o.spend_total / (o.tokens_in + o.tokens_out)

    for n, (fid, a, b, f) in enumerate(_detect(case, steps, viol)):
        ft = sev.REGISTRY[fid]
        tokens = int(f.get("tokens", 0))
        usd = tokens * blended if blended else None
        n_sessions = corpus.get(fid, 0)
        spend = o.spend_total if o.spend_known and isinstance(o.spend_total, (int, float)) else None
        s = sev.score(fid, impact_period=usd, spend_period=spend,
                      period_days=o.window_days if is_known(o.window_days) else None,
                      k=max(n_sessions, 1), n=max(n_total, 1),
                      impact_tokens=tokens, token_total=o.tokens_in + o.tokens_out)

        if fid == "loop-tax":
            claim = (f'{f["tool"]} ran {f["n"]} times with identical arguments. '
                     f'~{_thin(tokens)} tokens sit between the first call and the last.')
            label, fix = "Cap this loop", f'max_tool_repeats({f["tool"]}, 2)'
            title = "Loop tax"
        elif fid == "context-growth":
            claim = (f'Input grew {f["ratio"]:.1f}x across {f["n"]} LLM calls; '
                     f'~{_thin(tokens)} tokens of history nobody compacted.')
            label, fix = "Compact the history", "compact_history(keep_last=4)"
            title = "Context growth"
        elif fid == "cache-destruction":
            claim = (f'{f["n"]} later calls read nothing from cache; the prefix '
                     f'changed between turns.')
            label, fix = "Pin tool schema order", "pin_tool_schema_order()"
            title = "Cache destruction"
        elif fid == "silent-model-downgrade":
            claim = f'Requested {f["want"]}, served {f["got"]}.'
            label, fix = "Alert on fallback", ""
            title = "Silent model downgrade"
        elif fid == "no-terminal-activity":
            claim = (f'This session ended after `{f["last"]}` with no error and no '
                     f'terminal activity.')
            label, fix = "Require a terminal activity", ""
            title = "Never closed"
        else:
            rec = f.get("recovered")
            tail = ("" if rec is None else
                    " The agent recovered." if rec else " The agent did not recover.")
            claim = (f'{f["rule"]} blocked '
                     f'{("`" + f["tool"] + "`") if f["tool"] else "this call"}.'
                     f'{tail} {f.get("reason", "")}').strip()
            label, fix = f'Enforce {f["rule"]} in observe', ""
            title = f'{f["rule"]} violation'

        out.append(Annotation(
            id=f"an-{case.case_id[:8]}-{n}", finding_id=fid, title=title,
            severity=s.severity, step_from=a, step_to=b, claim=claim,
            tokens=tokens, usd=usd, known=usd is not None,
            corpus_sessions=n_sessions, corpus_total=n_total,
            cta_label=label, cta_class=ft.cta_class, fix_expression=fix))
    # A blocked call and a recorded violation for the same rule are one
    # pathology seen twice, not two findings.
    seen: set[tuple] = set()
    deduped = []
    for a in out:
        key = (a.finding_id, a.title)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(a)
    deduped.sort(key=lambda x: (sev.SEVERITIES.index(x.severity), x.step_from))
    return deduped


def corpus_counts(cases: list[Case], all_steps: dict, viol: dict) -> dict:
    """How many sessions in the window evidence each finding."""
    counts: dict[str, int] = {}
    for c in cases:
        fids = {fid for fid, *_ in _detect(c, all_steps[c.case_id], viol)}
        for fid in fids:
            counts[fid] = counts.get(fid, 0) + 1
    return counts
