"""Computed severity, confidence and rank. No severity is ever hand-authored.

Two independent axes, because money alone and harm alone are each wrong:
a refund issued without eligibility verification may cost $40 and still be the
most serious thing on the screen, while a purely internal token loop that is
half the bill is not a compliance event but is absolutely the top priority.

Severity says how bad the class of problem is. Rank says what to do first.
They are deliberately different numbers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Z95 = 1.959963984540054

#: How much a harm band multiplies a finding's rank.
HARM_MULTIPLIER = {"H3": 3.0, "H2": 1.75, "H1": 1.0, "H0": 0.5}

#: Effort in the denominator: a cheap fix outranks an equally valuable
#: expensive one, because it is the one the user will actually do today.
EFFORT = {"rule": 1, "config": 2, "external": 4}

SEVERITIES = ("HIGH", "MEDIUM", "LOW", "INFO")

#: A rate needs this many cases before a percentage may be rendered at all.
MIN_N_FOR_RATES = 30

#: Absolute floor: a tiny pilot must not scream about $3.
ABS_FLOOR_USD = 50.0


def wilson_lower(k: int, n: int, z: float = Z95) -> float:
    """Lower bound of the Wilson score interval for k successes in n trials."""
    if n <= 0:
        return 0.0
    p = k / n
    z2 = z * z
    denom = 1 + z2 / n
    centre = p + z2 / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


def confidence(k: int, n: int) -> float:
    """How much of the observed rate survives its own error bar, in [0, 1]."""
    if n <= 0 or k <= 0:
        return 0.0
    observed = k / n
    return max(0.0, min(1.0, wilson_lower(k, n) / observed))


def confidence_label(c: float) -> str:
    return "high" if c >= 0.7 else "medium" if c >= 0.4 else "low"


def financial_band(impact_annualised: float | None, spend_annualised: float | None,
                   impact_share: float | None = None) -> str:
    """S0–S3 from the share of annualised spend this finding represents."""
    if impact_annualised is None:
        return "S0"
    if impact_share is None:
        if not spend_annualised:
            return "S0"
        impact_share = impact_annualised / spend_annualised
    # A tiny deployment must not band high on share alone.
    if impact_annualised < ABS_FLOOR_USD:
        return "S0"
    if impact_share >= 0.10:
        return "S3"
    if impact_share >= 0.03:
        return "S2"
    if impact_share >= 0.01:
        return "S1"
    return "S0"


def severity(s_band: str, h_band: str) -> str:
    """max(S, H), mapped. The two axes are compared by their numeric level."""
    level = max(int(s_band[1]), int(h_band[1]))
    return {3: "HIGH", 2: "MEDIUM", 1: "LOW", 0: "INFO"}[level]


def rank_score(impact_annualised: float | None, h_band: str, c: float,
               effort_weight: int) -> float:
    """impact x harm x confidence / effort. Ordering, not severity."""
    return ((impact_annualised or 0.0) * HARM_MULTIPLIER.get(h_band, 1.0) * c
            / max(1, effort_weight))


def below_materiality(impact_annualised: float | None, spend_annualised: float | None,
                      h_band: str) -> bool:
    """A findings list that cries about three cents trains users to ignore it."""
    if int(h_band[1]) > 1:
        return False
    floor = max(ABS_FLOOR_USD, 0.005 * (spend_annualised or 0.0))
    return (impact_annualised or 0.0) < floor


def annualise(value: float | None, period_days: float | None) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    if not isinstance(period_days, (int, float)) or isinstance(period_days, bool):
        return None
    if period_days <= 0:
        return None
    return float(value) * (365.0 / float(period_days))


# --------------------------------------------------------------- registry

@dataclass(frozen=True)
class FindingType:
    """Shipped as data so a new finding is additive, not a code change."""
    finding_id: str
    title: str
    harm_band: str
    impact_unit: str        # usd | tokens | count
    effort_weight: int
    cta_label: str
    cta_class: str          # A | B | C | D
    drill_filter: str = ""
    fix_template: str = ""


#: §2.9. Harm is a property of the finding *type*, never of one occurrence.
REGISTRY: dict[str, FindingType] = {f.finding_id: f for f in (
    FindingType("loop-tax", "Loop tax", "H1", "usd", EFFORT["rule"],
                "Cap this loop", "A", "has-loop", "max_tool_repeats({tool}, {cap})"),
    FindingType("context-growth", "Context growth inside cases", "H1", "tokens",
                EFFORT["config"], "Compact the history", "B", "",
                "compact_history(after={step} steps)"),
    FindingType("cache-destruction", "Cache destruction", "H1", "usd",
                EFFORT["config"], "Pin tool schema order", "B", "",
                "pin_tool_schema_order()"),
    FindingType("unused-tools", "Tools you never call", "H1", "usd", EFFORT["rule"],
                "Prune {n} tools", "B", "", "prune_tools({tools})"),
    FindingType("expensive-tail", "Expensive tail", "H1", "usd", EFFORT["rule"],
                "Set token ceiling", "A", "", "max_case_tokens({ceiling})"),
    FindingType("model-mismatch", "Model mismatch", "H1", "usd", EFFORT["config"],
                "Route to cheaper model", "B", "", "route({variant}, {model})"),
    FindingType("no-terminal-activity", "Sessions that never close", "H2", "usd",
                EFFORT["rule"], "Require a terminal activity", "A",
                "outcome:abandoned", "response({when} -> {then})"),
    FindingType("escalation-spike", "Escalation spike", "H2", "count",
                EFFORT["external"], "Create ticket", "D", "outcome:escalated"),
    FindingType("repeat-contact", "Resolved but came back", "H2", "count",
                EFFORT["external"], "Open transcripts", "C", ""),
    FindingType("latency-tail", "One tool owns your p95", "H2", "count",
                EFFORT["config"], "Set a tool timeout", "A", "",
                "timeout({tool}, {ms}ms)"),
    FindingType("precedence-violation", "{subject} runs without its precondition",
                "H3", "count", EFFORT["rule"], "Enforce {rule} in observe", "A",
                "rule:{rule}", "{statement}"),
    FindingType("value-violation", "A value rule is being broken", "H3", "count",
                EFFORT["rule"], "Enforce {rule} in observe", "A", "rule:{rule}"),
    FindingType("freshness-violation", "Stale data used for a decision", "H3",
                "count", EFFORT["rule"], "Enforce {rule} in observe", "A",
                "rule:{rule}"),
    FindingType("silent-model-downgrade", "Silent model downgrade", "H2", "count",
                EFFORT["config"], "Alert on fallback", "B", ""),
    FindingType("new-variant", "New variant since {version}", "H0", "usd",
                EFFORT["external"], "Inspect", "C", ""),
    # Behaviour §2. Three of these restate a corpus-level finding at variant
    # granularity; they are ranked and rendered on Behaviour alone so the same
    # dollars are never counted twice in Overview's roll-up.
    FindingType("variant-never-terminates", "Variants that never close", "H2",
                "usd", EFFORT["rule"], "Require a terminal activity", "A",
                "outcome:abandoned", "require_terminal_activity({terminal})"),
    FindingType("variant-violates-policy", "{variant} breaks {rule}", "H3",
                "count", EFFORT["rule"], "Forbid this path", "A", "rule:{rule}",
                "{statement}"),
    FindingType("expensive-variant", "{variant} is the most expensive way to work",
                "H1", "usd", EFFORT["rule"], "Set a token ceiling", "A", "",
                "max_case_tokens({ceiling})"),
    FindingType("rule-blocking-healthy", "The gate is stopping work the agent "
                "cannot recover from", "H2", "count", EFFORT["rule"],
                "Downgrade {rule} to warn", "A", "rule:{rule}"),
    FindingType("rule-ready-to-promote", "{rule} has held in every applicable case",
                "H0", "count", EFFORT["rule"], "Promote {rule} to block", "A",
                "rule:{rule}", "mode({rule}) = block"),
    FindingType("rule-degrading", "{rule} adherence is falling", "H2", "count",
                EFFORT["config"], "Compare versions", "C", "rule:{rule}"),
    FindingType("prediction-missed", "Prediction missed", "H0", "usd",
                EFFORT["external"], "Open the rule", "C", ""),
)}


@dataclass
class Scored:
    """Everything §2 computes for one finding occurrence."""
    s_band: str
    h_band: str
    severity: str
    confidence: float
    confidence_label: str
    n: int
    k: int
    impact_annualised: float | None
    impact_share: float | None
    effort_weight: int
    rank_score: float
    suppressed: bool

    @property
    def cold(self) -> bool:
        return self.n < MIN_N_FOR_RATES


def score(finding_id: str, *, impact_period: float | None, spend_period: float | None,
          period_days: float | None, k: int, n: int,
          impact_tokens: int | None = None, token_total: int | None = None) -> Scored:
    """Band, confidence and rank one finding. The only place severity is set."""
    ft = REGISTRY[finding_id]
    impact_ann = annualise(impact_period, period_days)
    spend_ann = annualise(spend_period, period_days)

    # Where spend is unknown for the affected spans, band on token share
    # instead and let the caller label the chip `tokens` rather than `$`.
    share = None
    spend_num = spend_period if isinstance(spend_period, (int, float)) and not isinstance(spend_period, bool) else None
    impact_num = impact_period if isinstance(impact_period, (int, float)) and not isinstance(impact_period, bool) else None
    if impact_num is not None and spend_num:
        share = impact_num / spend_num
    elif impact_tokens is not None and token_total:
        share = impact_tokens / token_total

    if impact_num is None and share is not None:
        s = ("S3" if share >= 0.10 else "S2" if share >= 0.03
             else "S1" if share >= 0.01 else "S0")
    else:
        s = financial_band(impact_ann, spend_ann, share)

    c = confidence(k, n)
    return Scored(
        s_band=s, h_band=ft.harm_band, severity=severity(s, ft.harm_band),
        confidence=c, confidence_label=confidence_label(c), n=n, k=k,
        impact_annualised=impact_ann, impact_share=share,
        effort_weight=ft.effort_weight,
        rank_score=rank_score(impact_ann if impact_ann is not None else impact_period,
                              ft.harm_band, c, ft.effort_weight),
        suppressed=below_materiality(impact_ann, spend_ann, ft.harm_band))
