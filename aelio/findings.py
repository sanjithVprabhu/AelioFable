"""The findings list: ranked, numbered, each with real sessions attached."""
from __future__ import annotations

from dataclasses import dataclass, field

from .events import Case, median
from .variants import VariantRow

SEVERITIES = ("critical", "high", "medium", "low")
EXPENSIVE_MODELS = {"claude-opus-5"}


@dataclass
class Finding:
    fid: str
    severity: str
    title: str
    detail: str
    impact_tokens: int = 0
    impact_cost: float | None = None
    sample_cases: list[str] = field(default_factory=list)


def _fmt_cost(c: float | None) -> str:
    return "unknown" if c is None else f"${c:,.2f}"


def find_all(cases: list[Case], rows: list[VariantRow]) -> list[Finding]:
    out: list[Finding] = []

    # 1. expensive tail variants: small share of traffic, outsized share of bill
    for r in rows:
        if r.n >= 3 and r.share < 0.05 and r.spend_share > 2 * r.share and r.spend_share > 0.02:
            out.append(Finding(
                f"tail-{r.variant_id}", "high",
                f"Expensive tail variant {r.variant_id}",
                f"{r.variant_id} is {r.share:.1%} of traffic and {r.spend_share:.1%} "
                f"of attributed spend ({_fmt_cost(r.spend)}).",
                impact_tokens=int(r.med_tokens * r.n),
                impact_cost=r.spend if r.spend_known else None,
                sample_cases=r.sample_cases))

    # 2. loop tax: repeated activity within a case, counted and priced
    loopers = [c for c in cases if c.repeats > 0]
    if loopers:
        tokens = sum(int(c.tokens * c.repeats / max(c.llm_steps, 1)) for c in loopers)
        costs = [c.cost * c.repeats / max(c.llm_steps, 1)
                 for c in loopers if c.cost is not None]
        out.append(Finding(
            "loop-tax", "high", "Loop tax",
            f"{len(loopers)} cases repeat an activity consecutively "
            f"(median {median([c.repeats for c in loopers]):.0f} extra repeats); "
            f"~{tokens:,} tokens attributable to repeats.",
            impact_tokens=tokens,
            impact_cost=sum(costs) if len(costs) == len(loopers) else None,
            sample_cases=[c.case_id for c in loopers[:5]]))

    # 3. context growth: tokens per llm step climbing within a case
    growers = [c for c in cases
               if len(c.llm_token_series) >= 4 and c.llm_token_series[0] > 0
               and c.llm_token_series[-1] / c.llm_token_series[0] >= 2]
    if len(growers) >= max(3, len(cases) // 20):
        ratios = [c.llm_token_series[-1] / c.llm_token_series[0] for c in growers]
        out.append(Finding(
            "context-growth", "medium", "Context growth inside cases",
            f"{len(growers)} cases end with an LLM step {median(ratios):.1f}x the size "
            "of their first — history is likely resent uncompacted.",
            impact_tokens=sum(c.tokens for c in growers) // 2,
            sample_cases=[c.case_id for c in growers[:5]]))

    # 4. cache destruction: low cached ratio where a stable prefix is expected
    multi = [c for c in cases if c.llm_steps >= 3]
    if multi:
        tin = sum(c.tokens_in for c in multi)
        cached = sum(c.cached for c in multi)
        if tin and cached / tin < 0.3:
            out.append(Finding(
                "cache-destruction", "medium", "Low cached-token ratio",
                f"Cached ratio is {cached / tin:.0%} across multi-step cases; a stable "
                "prompt prefix should cache far more. (If your telemetry does not "
                "report cached tokens this reads as unknown, not zero — check the "
                "data-quality panel.)",
                impact_tokens=int(tin * 0.5),
                sample_cases=[c.case_id for c in multi[:5]]))

    # 5. model mismatch: expensive model on trivial steps
    mismatch_cases = []
    for c in cases:
        for e in c.events:
            if (e.kind == "call_llm" and e.model in EXPENSIVE_MODELS
                    and (e.in_tokens or 0) + (e.out_tokens or 0) < 500):
                mismatch_cases.append(c.case_id)
                break
    if mismatch_cases:
        out.append(Finding(
            "model-mismatch", "low", "Expensive model on trivial steps",
            f"{len(mismatch_cases)} cases invoke an expensive model on steps under "
            "500 tokens — likely templating work.",
            sample_cases=mismatch_cases[:5]))

    # 6. wasted spend: cases that burned tokens and did not resolve
    failed = [c for c in cases if c.outcome and c.outcome != "resolved"]
    if failed:
        costs = [c.cost for c in failed if c.cost is not None]
        out.append(Finding(
            "wasted-spend", "medium", "Spend on failed or abandoned cases",
            f"{len(failed)} cases burned {sum(c.tokens for c in failed):,} tokens "
            f"and ended in failure, escalation or abandonment.",
            impact_tokens=sum(c.tokens for c in failed),
            impact_cost=sum(costs) if len(costs) == len(failed) else None,
            sample_cases=[c.case_id for c in failed[:5]]))

    # 7. tools that fail. A step that throws is a behavioural fact, not an
    #    infrastructure detail: the agent pays for the retry it provokes and
    #    the path it takes instead.
    #
    #    Weighted, unlike the findings above, and deliberately: tail sampling
    #    policies commonly keep every errored trace and sample the rest, so a
    #    raw ratio of retained rows overstates the failure rate by exactly the
    #    sampling factor — see aelio.sampling.
    tries: dict[str, float] = {}
    fails: dict[str, float] = {}
    fail_cases: dict[str, list[str]] = {}
    fail_types: dict[str, set[str]] = {}
    for c in cases:
        for e in c.events:
            if e.kind != "execute_tool":
                continue
            tries[e.activity] = tries.get(e.activity, 0.0) + e.weight
            if e.failed:
                fails[e.activity] = fails.get(e.activity, 0.0) + e.weight
                if c.case_id not in fail_cases.setdefault(e.activity, []):
                    fail_cases[e.activity].append(c.case_id)
                if e.error_type:
                    fail_types.setdefault(e.activity, set()).add(e.error_type)
    for act, n_fail in sorted(fails.items(), key=lambda kv: -kv[1]):
        n = tries[act]
        rate = n_fail / n if n else 0.0
        if n < 5 or rate < 0.05:
            continue
        kinds = ", ".join(sorted(fail_types.get(act, ()))[:3])
        out.append(Finding(
            f"tool-failure-{act}", "high" if rate >= 0.2 else "medium",
            f"{act} fails {rate:.0%} of the time",
            f"{n_fail:,.0f} of {n:,.0f} {act} calls did not complete normally"
            + (f" ({kinds})" if kinds else "") + ".",
            sample_cases=fail_cases.get(act, [])[:5]))

    out.sort(key=lambda f: (SEVERITIES.index(f.severity), -(f.impact_tokens or 0)))
    return out
