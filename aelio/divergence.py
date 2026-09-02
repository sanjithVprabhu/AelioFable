"""Divergence report: declared spec vs mined reality."""
from __future__ import annotations

from dataclasses import dataclass, field

from .constraints import Rule, RuleResult, evaluate
from .events import Case
from .mining import MinedRule, mine


@dataclass
class DivergenceReport:
    declared: list[RuleResult] = field(default_factory=list)
    mined_not_declared: list[MinedRule] = field(default_factory=list)

    @property
    def violated_rules(self) -> list[RuleResult]:
        return [r for r in self.declared if r.violations]


def _same_rule(a: Rule, b: Rule) -> bool:
    if a.type != b.type:
        # prohibition and not_succession are the same semantics
        pair = {a.type, b.type}
        if pair != {"prohibition", "not_succession"}:
            return False
    keys = set(a.params) & set(b.params)
    return bool(keys) and all(a.params[k] == b.params[k] for k in keys)


def diverge(declared: list[Rule], cases: list[Case],
            min_support: int = 10, min_confidence: float = 0.98) -> DivergenceReport:
    report = DivergenceReport(declared=evaluate(declared, cases))
    for m in mine(cases, min_support, min_confidence):
        if not any(_same_rule(m.rule, d) for d in declared):
            report.mined_not_declared.append(m)
    return report
