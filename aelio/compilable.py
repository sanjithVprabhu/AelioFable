"""Evidence-only shortlist of paths worth investigating for compilation.

This does not emit a flow or certify one. In particular, historical model spend
is only a gross upper bound: a compiled flow may still need model steps.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .events import Case
from .variants import VariantRow


@dataclass
class Opportunity:
    variant_id: str
    path: list[str]
    observed_runs: int
    estimated_population: float
    share: float
    resolved_runs: int
    estimated_resolved_population: float
    explicit_outcome_runs: int
    raw_path_shapes: int
    example_case_ids: list[str]
    rule_violations: list[str]
    gross_model_spend_upper_bound_usd: float | None
    blockers: list[str]
    status: str

    def to_dict(self) -> dict:
        return asdict(self)


def opportunities(cases: list[Case], rows: list[VariantRow], divergence=None,
                  min_runs: int = 20, min_success: float = 0.95) -> list[Opportunity]:
    by_id = {c.case_id: c for c in cases}
    violations: dict[str, list[str]] = {}
    if divergence is not None:
        for rr in divergence.violated_rules:
            for cid in rr.violations:
                violations.setdefault(cid, []).append(rr.rule.id)

    found = []
    for row in rows:
        cs = [by_id[cid] for cid in row.case_ids]
        explicit = [c for c in cs if c.outcome is not None]
        resolved = [c for c in cs if c.outcome == "resolved"]
        resolved_weight = sum(c.weight for c in resolved)
        raw_shapes = len({c.raw_path for c in cs})
        broken = sorted({rid for c in cs for rid in violations.get(c.case_id, [])})
        blockers = []
        if row.n < min_runs:
            blockers.append(f"fewer than {min_runs} observed runs")
        if len(explicit) != row.n:
            blockers.append("missing explicit outcomes")
        elif resolved_weight / row.weight < min_success:
            blockers.append(f"sampling-weighted resolved rate below {min_success:.0%}")
        if any(c.failed for c in cs):
            blockers.append("failed spans observed")
        if raw_shapes != 1 or any(c.repeats for c in cs):
            blockers.append("step order or repeat count varies")
        if divergence is None:
            blockers.append("no rule file supplied")
        elif not divergence.declared:
            blockers.append("rule file has no declared rules")
        elif broken:
            blockers.append("declared rule violations")
        if not row.spend_known:
            blockers.append("model pricing incomplete")
        if not any(c.llm_steps for c in cs):
            blockers.append("no model calls to avoid")
        if not row.path:
            blockers.append("no tool path")

        found.append(Opportunity(
            variant_id=row.variant_id, path=list(row.path), observed_runs=row.n,
            estimated_population=row.weight, share=row.share,
            resolved_runs=len(resolved), estimated_resolved_population=resolved_weight,
            explicit_outcome_runs=len(explicit),
            raw_path_shapes=raw_shapes, example_case_ids=row.sample_cases,
            rule_violations=broken,
            gross_model_spend_upper_bound_usd=row.spend if row.spend_known else None,
            blockers=blockers, status="review" if not blockers else "needs_evidence",
        ))
    return sorted(found, key=lambda o: (
        o.status != "review", -(o.gross_model_spend_upper_bound_usd or 0),
        -o.estimated_population, o.variant_id))


def report(cases: list[Case], rows: list[VariantRow], divergence=None) -> dict:
    return {
        "schema_version": 1,
        "kind": "compilation_opportunities",
        "basis": "one request/run per case; population and success estimates use trace "
                 "sampling weights",
        "savings_note": "Gross historical model spend is an upper bound before retained model steps, "
                        "tool costs, execution costs and routing misses. It is not a savings forecast.",
        "safety_note": "No listed path is verified or approved for live execution. Flow IR, static "
                       "verification, held-out replay, shadow agreement and runtime gate are still required.",
        "paths": [o.to_dict() for o in opportunities(cases, rows, divergence)],
    }
