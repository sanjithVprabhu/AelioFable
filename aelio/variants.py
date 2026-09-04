"""The variant table: distinct behavioural paths, counted, priced, ranked."""
from __future__ import annotations

from dataclasses import dataclass, field

from .events import Case, median, p95


@dataclass
class VariantRow:
    variant_id: str
    path: tuple[str, ...]
    n: int                       # cases actually observed
    weight: float                # estimated population, sampling-corrected
    share: float                 # share of the estimated population
    med_tokens: float
    p95_tokens: float
    med_cost: float | None
    spend: float
    spend_share: float
    spend_known: bool
    sample_cases: list[str] = field(default_factory=list)


def variant_table(cases: list[Case], sort: str = "spend") -> list[VariantRow]:
    groups: dict[tuple[str, ...], list[Case]] = {}
    for c in cases:
        groups.setdefault(c.path, []).append(c)

    # Shares and spend are population estimates, not row counts: under
    # sampling — especially error-biased tail sampling — counting retained
    # rows makes every frequency claim wrong. See aelio.sampling.
    total_weight = sum(c.weight for c in cases) or 1.0
    rows: list[VariantRow] = []
    for path, cs in groups.items():
        costs = [c.cost for c in cs if c.cost is not None]
        spend_known = len(costs) == len(cs)
        w = sum(c.weight for c in cs)
        rows.append(VariantRow(
            variant_id="",
            path=path,
            n=len(cs),
            weight=w,
            share=w / total_weight,
            med_tokens=median([c.tokens for c in cs]),
            p95_tokens=p95([c.tokens for c in cs]),
            med_cost=median(costs) if costs else None,
            spend=sum(c.cost * c.weight for c in cs if c.cost is not None),
            spend_share=0.0,
            spend_known=spend_known,
            sample_cases=[c.case_id for c in cs[:5]],
        ))
    total_spend = sum(r.spend for r in rows) or 1.0
    for r in rows:
        r.spend_share = r.spend / total_spend

    # Stable ids assigned by frequency rank, so V1 is always the modal path.
    for i, r in enumerate(sorted(rows, key=lambda r: (-r.weight, -r.n)), start=1):
        r.variant_id = f"V{i}"

    key = (lambda r: -r.spend) if sort == "spend" else (lambda r: -r.weight)
    rows.sort(key=key)
    return rows
