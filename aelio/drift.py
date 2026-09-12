"""Drift: the alert that needs structural clustering to exist at all.

The discovery curve saturates. Ten behaviours appear in the first five seconds
of a run and the next forty-five cases add none — which is the whole reason a
new one is worth waking someone for. Everyone else in the category clusters
semantically, so "a behaviour nobody has seen before" is not a question their
analysis layer can answer; it is a question about the *shape* of a run.

Three parts, and the third is the one that was missing:

  * a persisted baseline of known variants, with when each was first seen;
  * a novelty test with a frequency threshold, so a singleton in a noisy
    domain does not page anyone; and
  * an honesty guard — a baseline built from thirty cases has not saturated,
    and every variant looks new against it. That state reports as *immature*
    rather than as forty alerts.

Shares are weighted, like everything else that counts cases: under a tail
sampling policy a raw share overstates whatever the policy retained, and drift
is precisely a question about proportions.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from .events import Case
from .variants import VariantRow

#: A baseline below this many cases has not saturated its discovery curve.
DEFAULT_MIN_BASELINE = 50
#: Weighted cases a never-seen variant needs before it is news.
DEFAULT_MIN_CASES = 1.0
#: Absolute share change at which a *known* variant counts as shifted.
DEFAULT_SHIFT = 0.10

SCHEMA = 1


def path_key(path) -> str:
    """The stable identity of a behaviour. Matches what the console displays."""
    return " > ".join(path) if path else "(no tools)"


@dataclass
class Baseline:
    """What normal looked like, persisted between runs."""
    cases: float = 0.0
    runs: int = 0
    created_at: str = ""
    updated_at: str = ""
    #: path_key -> {"first_seen", "cases", "share"}
    variants: dict = field(default_factory=dict)
    #: rule id -> violating cases ever seen
    rules_violated: dict = field(default_factory=dict)

    @property
    def mature(self) -> bool:
        return self.cases >= DEFAULT_MIN_BASELINE

    def to_dict(self) -> dict:
        return {"schema": SCHEMA, "cases": self.cases, "runs": self.runs,
                "created_at": self.created_at, "updated_at": self.updated_at,
                "variants": self.variants, "rules_violated": self.rules_violated}


def load_baseline(path: str) -> Baseline:
    """An absent baseline is an empty one — the first run establishes it."""
    if not path or not os.path.exists(path):
        return Baseline()
    with open(path) as f:
        doc = json.load(f)
    return Baseline(cases=float(doc.get("cases", 0.0)), runs=int(doc.get("runs", 0)),
                    created_at=doc.get("created_at", ""),
                    updated_at=doc.get("updated_at", ""),
                    variants=doc.get("variants") or {},
                    rules_violated=doc.get("rules_violated") or {})


def save_baseline(path: str, b: Baseline) -> str:
    """Written tmp-then-rename: a half-written baseline would alert on
    everything the next time it is read."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(b.to_dict(), f, indent=2)
    os.replace(tmp, path)
    return path


@dataclass
class VariantDelta:
    path: tuple
    cases: float                  # weighted, this observation
    share: float
    baseline_share: float | None = None
    first_seen: str | None = None
    spend: float | None = None

    @property
    def key(self) -> str:
        return path_key(self.path)


@dataclass
class DriftReport:
    baseline_cases: float
    observed_cases: float
    mature: bool
    min_cases: float
    new_variants: list = field(default_factory=list)
    shifted_variants: list = field(default_factory=list)
    new_rule_violations: list = field(default_factory=list)
    #: variants that were in the baseline and did not appear at all
    absent_variants: list = field(default_factory=list)

    @property
    def alerting(self) -> bool:
        """Only a matured baseline may raise an alert.

        Against an immature one every variant is 'new', which would train
        whoever receives these to ignore them — the failure mode that kills a
        monitor faster than missing an incident.
        """
        return bool(self.mature and
                    (self.new_variants or self.shifted_variants
                     or self.new_rule_violations))

    def summary(self) -> str:
        if not self.mature:
            return (f"baseline immature: {self.baseline_cases:,.0f} cases "
                    f"(need {DEFAULT_MIN_BASELINE}) — recording, not alerting")
        if not self.alerting:
            return (f"no drift: {len(self.new_variants)} new behaviours over "
                    f"{self.observed_cases:,.0f} cases")
        bits = []
        if self.new_variants:
            bits.append(f"{len(self.new_variants)} never-seen behaviour"
                        f"{'s' if len(self.new_variants) != 1 else ''}")
        if self.shifted_variants:
            bits.append(f"{len(self.shifted_variants)} shifted")
        if self.new_rule_violations:
            bits.append(f"{len(self.new_rule_violations)} newly-violated rule"
                        f"{'s' if len(self.new_rule_violations) != 1 else ''}")
        return " · ".join(bits) + f" over {self.observed_cases:,.0f} cases"

    def to_dict(self) -> dict:
        def d(v: VariantDelta) -> dict:
            return {"behaviour": v.key, "cases": round(v.cases, 2),
                    "share": round(v.share, 4),
                    "baseline_share": (None if v.baseline_share is None
                                       else round(v.baseline_share, 4)),
                    "first_seen": v.first_seen,
                    "spend": None if v.spend is None else round(v.spend, 4)}
        return {"summary": self.summary(), "alerting": self.alerting,
                "mature": self.mature,
                "baseline_cases": self.baseline_cases,
                "observed_cases": self.observed_cases,
                "new_variants": [d(v) for v in self.new_variants],
                "shifted_variants": [d(v) for v in self.shifted_variants],
                "absent_variants": [d(v) for v in self.absent_variants],
                "new_rule_violations": list(self.new_rule_violations)}


def check_drift(baseline: Baseline, cases: list[Case], rows: list[VariantRow],
                divergence=None, min_cases: float = DEFAULT_MIN_CASES,
                shift: float = DEFAULT_SHIFT,
                min_baseline: float = DEFAULT_MIN_BASELINE) -> DriftReport:
    """Compare one observation against the baseline. Does not mutate it."""
    observed = sum(c.weight for c in cases)
    rep = DriftReport(baseline_cases=baseline.cases, observed_cases=observed,
                      mature=baseline.cases >= min_baseline, min_cases=min_cases)

    seen_now: set[str] = set()
    for r in rows:
        key = path_key(r.path)
        seen_now.add(key)
        known = baseline.variants.get(key)
        weighted = r.share * observed
        if known is None:
            if weighted + 1e-9 >= min_cases:
                rep.new_variants.append(VariantDelta(
                    path=r.path, cases=weighted, share=r.share, spend=r.spend))
        else:
            base_share = float(known.get("share", 0.0))
            if abs(r.share - base_share) >= shift:
                rep.shifted_variants.append(VariantDelta(
                    path=r.path, cases=weighted, share=r.share,
                    baseline_share=base_share,
                    first_seen=known.get("first_seen"), spend=r.spend))

    for key, known in baseline.variants.items():
        if key not in seen_now and float(known.get("share", 0.0)) >= shift:
            rep.absent_variants.append(VariantDelta(
                path=tuple(key.split(" > ")), cases=0.0, share=0.0,
                baseline_share=float(known.get("share", 0.0)),
                first_seen=known.get("first_seen")))

    if divergence is not None:
        for rr in divergence.violated_rules:
            if rr.rule.id not in baseline.rules_violated:
                rep.new_rule_violations.append(rr.rule.id)

    rep.new_variants.sort(key=lambda v: -(v.spend or 0.0))
    rep.shifted_variants.sort(key=lambda v: -abs(v.share - (v.baseline_share or 0)))
    return rep


def update_baseline(baseline: Baseline, cases: list[Case], rows: list[VariantRow],
                    divergence=None) -> Baseline:
    """Fold one observation in. Shares are a running weighted average, so a
    small run cannot swing a baseline built from thousands of cases."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    observed = sum(c.weight for c in cases)
    total = baseline.cases + observed
    if total <= 0:
        return baseline

    for r in rows:
        key = path_key(r.path)
        prev = baseline.variants.get(key)
        prev_cases = float(prev.get("cases", 0.0)) if prev else 0.0
        now_cases = prev_cases + r.share * observed
        baseline.variants[key] = {
            "first_seen": (prev or {}).get("first_seen", now),
            "cases": round(now_cases, 4),
            "share": round(now_cases / total, 6),
        }
    # A behaviour that did not recur keeps its count but its share dilutes,
    # which is what "it used to be common and now is not" should look like.
    for key, known in baseline.variants.items():
        known["share"] = round(float(known.get("cases", 0.0)) / total, 6)

    if divergence is not None:
        for rr in divergence.violated_rules:
            baseline.rules_violated[rr.rule.id] = (
                baseline.rules_violated.get(rr.rule.id, 0) + len(rr.violations))

    baseline.cases = total
    baseline.runs += 1
    baseline.created_at = baseline.created_at or now
    baseline.updated_at = now
    return baseline


def post_webhook(url: str, report: DriftReport, title: str = "Aelio drift") -> int:
    """Deliver a report. `text` is what Slack renders; `drift` is the payload
    a generic receiver parses. Returns the HTTP status."""
    import urllib.request

    lines = [f"*{title}* — {report.summary()}"]
    for v in report.new_variants[:10]:
        spend = "" if v.spend is None else f" · ${v.spend:,.2f}"
        unit = "case" if abs(v.cases - 1) < 1e-9 else "cases"
        lines.append(f"• NEW `{v.key}` ({v.cases:,.0f} {unit}{spend})")
    for v in report.shifted_variants[:10]:
        lines.append(f"• SHIFT `{v.key}` {v.baseline_share:.1%} → {v.share:.1%}")
    for rid in report.new_rule_violations:
        lines.append(f"• RULE `{rid}` violated for the first time")

    body = json.dumps({"text": "\n".join(lines),
                       "drift": report.to_dict()}).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status
