"""The variant table: distinct behavioural paths, counted, priced, ranked."""
from __future__ import annotations

from dataclasses import dataclass, field

from .events import Case, median, p95
from .metrics import infer_terminal_activity, terminal_activity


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
    #: A p95 from three samples is the maximum wearing a percentile's name.
    max_tokens: float = 0.0
    cost_per_case: float | None = None
    outcome_mix: dict = field(default_factory=dict)
    terminal_activity: str | None = None   # None = this variant never terminates
    case_ids: list[str] = field(default_factory=list)
    #: activity -> longest consecutive run seen in this variant.
    repeat_runs: dict = field(default_factory=dict)

    #: Below this many cases a p95 is not a statistic; render the max instead.
    P95_MIN_N = 20

    @property
    def p95_is_real(self) -> bool:
        return self.n >= self.P95_MIN_N


def _repeat_runs(cs: list[Case]) -> dict[str, int]:
    """The longest consecutive run of each activity anywhere in this variant.

    The abstracted path records *that* a step repeated; the raw path records
    how often, and `search_kb x3` is a different claim from `search_kb x12`.
    """
    out: dict[str, int] = {}
    for c in cs:
        run_act, run = None, 0
        for a in c.raw_path:
            run = run + 1 if a == run_act else 1
            run_act = a
            if run > 1:
                out[a] = max(out.get(a, 0), run)
    return out


def _outcome_mix(cs: list[Case], terminal: str | None) -> dict[str, int]:
    """How this path ends, counted. The labels match the Sessions screen so a
    reader moving between screens never has to translate."""
    mix: dict[str, int] = {}
    for c in cs:
        label = c.outcome or ("resolved" if terminal_activity(c) == terminal
                              else "abandoned")
        mix[label] = mix.get(label, 0) + 1
    return dict(sorted(mix.items(), key=lambda kv: -kv[1]))


def _terminal(cs: list[Case], terminal: str | None) -> str | None:
    """The activity this variant ends on, or None if it never terminates.

    Every case in a variant walks the same path, so terminality is a property
    of the path -- except where an explicit outcome overrides the inference.
    The corpus terminal is passed in rather than read off module state, so a
    row means the same thing however early it was built.
    """
    if terminal is not None and terminal_activity(cs[0]) == terminal:
        return terminal
    if any(c.outcome == "resolved" for c in cs):
        return terminal_activity(cs[0])
    return None


def variant_table(cases: list[Case], sort: str = "spend",
                  terminal: str | None = None) -> list[VariantRow]:
    groups: dict[tuple[str, ...], list[Case]] = {}
    for c in cases:
        groups.setdefault(c.path, []).append(c)

    # Shares and spend are population estimates, not row counts: under
    # sampling — especially error-biased tail sampling — counting retained
    # rows makes every frequency claim wrong. See aelio.sampling.
    total_weight = sum(c.weight for c in cases) or 1.0
    if terminal is None:
        terminal = infer_terminal_activity(cases)
    rows: list[VariantRow] = []
    for path, cs in groups.items():
        costs = [c.cost for c in cs if c.cost is not None]
        spend_known = len(costs) == len(cs)
        w = sum(c.weight for c in cs)
        # Weighted like `spend` beside it: an unweighted mean here would be a
        # per-retained-row figure sitting next to a population one, and the
        # two would disagree the moment sampling is on.
        spend = sum(c.cost * c.weight for c in cs if c.cost is not None)
        rows.append(VariantRow(
            variant_id="",
            path=path,
            n=len(cs),
            weight=w,
            share=w / total_weight,
            med_tokens=median([c.tokens for c in cs]),
            p95_tokens=p95([c.tokens for c in cs]),
            med_cost=median(costs) if costs else None,
            spend=spend,
            spend_share=0.0,
            spend_known=spend_known,
            sample_cases=[c.case_id for c in cs[:5]],
            max_tokens=max((c.tokens for c in cs), default=0),
            cost_per_case=(spend / w) if (spend_known and w) else None,
            outcome_mix=_outcome_mix(cs, terminal),
            terminal_activity=_terminal(cs, terminal),
            case_ids=[c.case_id for c in cs],
            repeat_runs=_repeat_runs(cs),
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
