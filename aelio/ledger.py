"""The Action Ledger: what we changed, and whether it worked.

Every Class A/B action lands here as one JSONL line. The ledger is the only
place `observed_impact_usd` can come from — it needs the apply timestamp to
split the log into before and after — and it is what makes the block-mode
guard enforceable: a rule cannot reach `block` unless an `observe` run for the
same target is already on record.

Where the measurement window has not elapsed the column reads
`measuring… (N more days)`. It never shows a premature number.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field

from .events import LOOP_MARK, Case
from .metrics import Maybe, Unknown, is_known

MODES = ("observe", "warn", "block")
#: Days of post-apply traffic before an observed impact is worth reporting.
MEASURE_DAYS = 7


@dataclass
class Entry:
    id: str
    applied_at: float                 # unix seconds
    actor: str
    action_class: str                 # A | B
    action_type: str                  # cap_repeats | token_ceiling | prune_tools | ...
    target: str                       # rule id, or config key
    mode: str = "observe"             # observe | warn | block
    insight_id: str = ""
    predicted_impact_usd: float | None = None
    metric: str = ""                  # which metric proves it worked
    baseline_per_case: float | None = None
    status: str = "active"            # active | reverted | superseded
    reason: str = ""                  # dismissals carry their reason here
    rule_yaml: str = ""

    @property
    def is_dismissal(self) -> bool:
        return self.action_type == "dismiss"

    @property
    def is_triage(self) -> bool:
        return self.action_type == "triage"


#: Behaviour spec §3. Deliberately four words and no workflow: a state, a
#: reason, who said so and when. A review queue is a different product.
TRIAGE_STATES = ("unreviewed", "expected", "forbidden", "watching")


@dataclass
class VariantTriage:
    variant_id: str
    state: str = "unreviewed"
    reason: str | None = None
    actor: str | None = None
    at: float | None = None


def triage_states(entries: list[Entry]) -> dict:
    """The latest verdict recorded against each variant.

    Last write wins, because a variant blessed in March and forbidden in June
    is forbidden -- the ledger keeps both lines, the screen shows the current
    one.
    """
    out: dict[str, VariantTriage] = {}
    for e in sorted((e for e in entries if e.is_triage), key=lambda e: e.applied_at):
        if e.mode not in TRIAGE_STATES:
            continue
        out[e.target] = VariantTriage(e.target, e.mode, e.reason or None,
                                      e.actor or None, e.applied_at)
    return {k: v for k, v in out.items() if v.state != "unreviewed"}


def load(path: str | None) -> list[Entry]:
    if not path or not os.path.exists(path):
        return []
    out: list[Entry] = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue                      # a corrupt line must not blank the screen
            known = {f for f in Entry.__dataclass_fields__}
            out.append(Entry(**{k: v for k, v in d.items() if k in known}))
    return out


def append(path: str, entry: Entry) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(asdict(entry), sort_keys=True) + "\n")


# ------------------------------------------------------------------- guards

def observe_runs(entries: list[Entry], target: str) -> list[Entry]:
    return [e for e in entries
            if e.target == target and e.mode == "observe" and e.status == "active"]


def can_block(entries: list[Entry], target: str) -> bool:
    """Acceptance criterion: no Class A action reaches block without an
    observe run recorded for the same target."""
    return bool(observe_runs(entries, target))


def suppressed_insights(entries: list[Entry]) -> set[str]:
    """Insight ids the user dismissed, and snoozes that have not expired."""
    out: set[str] = set()
    now = time.time()
    for e in entries:
        if not e.is_dismissal or e.status != "active":
            continue
        if e.reason.startswith("snooze") and now - e.applied_at > 30 * 86400:
            continue
        out.add(e.insight_id)
    return out


def applied_for(entries: list[Entry], insight_id: str) -> Entry | None:
    live = [e for e in entries
            if e.insight_id == insight_id and not e.is_dismissal and e.status == "active"]
    return max(live, key=lambda e: e.applied_at) if live else None


# ---------------------------------------------------------------- measuring

def _case_start(c: Case) -> float:
    ts = [e.ts for e in c.events if e.ts]
    return (min(ts) / 1e9) if ts else 0.0


def _metric_per_case(metric: str, cases: list[Case], target: str) -> float | None:
    """The per-case value of the metric an action claimed it would move."""
    if not cases:
        return None
    if metric == "spend_per_case":
        if any(c.cost is None for c in cases):
            return None
        return sum(c.cost or 0 for c in cases) / len(cases)
    if metric == "repeats_per_case":
        return sum(c.repeats for c in cases) / len(cases)
    if metric == "tool_repeats_per_case":
        n = 0
        for c in cases:
            run_tool, run_len = None, 0
            for e in c.events:
                if e.kind != "execute_tool":
                    continue
                run_len = run_len + 1 if e.activity == run_tool else 1
                run_tool = e.activity
                if run_len > 1 and (not target or e.activity == target):
                    n += 1
        return n / len(cases)
    if metric == "abandoned_share":
        from .metrics import is_resolved, terminal_activity
        return sum(1 for c in cases
                   if not is_resolved(c, terminal_activity(c))) / len(cases)
    return None


@dataclass
class Observed:
    value: float | None = None          # observed impact in USD, signed (saving > 0)
    measuring: bool = False
    days_left: float = 0.0
    note: str = ""
    n_before: int = 0
    n_after: int = 0


def observed_impact(entry: Entry, cases: list[Case],
                    measure_days: float = MEASURE_DAYS) -> Observed:
    """Compare the entry's metric across the windows either side of the apply.

    Normalised per case, so a change in traffic volume cannot masquerade as a
    saving. Returns `measuring` until the post-apply window is long enough.
    """
    if entry.is_dismissal or not entry.metric:
        return Observed(note="no metric attached to this action")
    before = [c for c in cases if _case_start(c) and _case_start(c) < entry.applied_at]
    after = [c for c in cases if _case_start(c) >= entry.applied_at]
    o = Observed(n_before=len(before), n_after=len(after))
    if not after:
        o.measuring, o.days_left = True, measure_days
        o.note = "no traffic since this was applied"
        return o
    span_days = (max(_case_start(c) for c in after) - entry.applied_at) / 86400
    if span_days < measure_days:
        o.measuring = True
        o.days_left = max(0.0, measure_days - span_days)
        o.note = f"measuring… ({o.days_left:.0f} more days)"
        return o
    base = (entry.baseline_per_case if entry.baseline_per_case is not None
            else _metric_per_case(entry.metric, before, entry.target))
    now = _metric_per_case(entry.metric, after, entry.target)
    if base is None or now is None:
        o.note = "metric not computable on one side of the apply"
        return o
    if entry.metric == "spend_per_case":
        o.value = (base - now) * len(after)
    else:
        # A non-money metric converts through the action's own prediction:
        # the share of the predicted movement actually realised.
        if not base:
            o.note = "no baseline to compare against"
            return o
        realised = (base - now) / base
        o.value = (entry.predicted_impact_usd or 0.0) * realised
    return o


def prediction_missed(entry: Entry, obs: Observed, tol: float = 0.5) -> bool:
    """Did observed diverge from predicted by more than `tol`?"""
    p = entry.predicted_impact_usd
    if obs.measuring or obs.value is None or not p:
        return False
    return abs(obs.value - p) / abs(p) > tol
