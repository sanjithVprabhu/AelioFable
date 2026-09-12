"""Drift: "a behaviour nobody has seen before."

The alert only means anything because the discovery curve saturates — ten
behaviours in the first five seconds, then forty-five cases that add none. So
these tests pin the two ways the signal goes wrong: alerting against a baseline
that has not saturated (everything looks new, and whoever receives it learns to
ignore it), and counting retained rows under sampling (which inflates exactly
the rare behaviour drift exists to catch).
"""
import json

import pytest

from aelio.drift import (DEFAULT_MIN_BASELINE, Baseline, check_drift,
                         load_baseline, path_key, save_baseline,
                         update_baseline)
from aelio.events import Event, abstract
from aelio.variants import variant_table


def case_events(cid, tools, weight=1.0):
    evs = [Event(cid, "agent_start", "agent_start", 0, weight=weight)]
    for i, t in enumerate(tools):
        evs.append(Event(cid, "execute_tool", t, i + 1, weight=weight))
    evs.append(Event(cid, "agent_finish", "agent_finish", 99, weight=weight))
    return evs


def observation(spec, weight=1.0):
    """spec: {(tool, tool): n_cases} -> (cases, rows)."""
    events = []
    n = 0
    for tools, count in spec.items():
        for _ in range(count):
            n += 1
            events += case_events(f"c{n}", list(tools), weight)
    cases = abstract(events)
    return cases, variant_table(cases, sort="spend")


HAPPY = ("lookup_order", "send_reply")
REFUND = ("lookup_order", "verify_eligibility", "issue_refund")
ROGUE = ("lookup_order", "issue_refund", "wire_transfer")


def matured(spec=None):
    """A baseline past the saturation threshold."""
    spec = spec or {HAPPY: 60, REFUND: 40}
    cases, rows = observation(spec)
    return update_baseline(Baseline(), cases, rows)


# --------------------------------------------------------- the novelty test

def test_a_never_seen_behaviour_is_the_alert():
    base = matured()
    cases, rows = observation({HAPPY: 50, REFUND: 30, ROGUE: 3})
    rep = check_drift(base, cases, rows)
    assert rep.alerting
    assert [v.key for v in rep.new_variants] == [path_key(ROGUE)]
    assert rep.new_variants[0].cases == pytest.approx(3.0)
    assert "never-seen" in rep.summary()


def test_a_run_of_known_behaviour_is_silent():
    base = matured()
    cases, rows = observation({HAPPY: 50, REFUND: 33})
    rep = check_drift(base, cases, rows)
    assert not rep.alerting
    assert rep.new_variants == [] and rep.shifted_variants == []
    assert "no drift" in rep.summary()


def test_a_singleton_below_the_threshold_is_not_news():
    """A noisy domain would page someone on every one-off."""
    base = matured()
    cases, rows = observation({HAPPY: 60, REFUND: 39, ROGUE: 1})
    assert check_drift(base, cases, rows, min_cases=1).alerting
    assert not check_drift(base, cases, rows, min_cases=5).alerting


# ----------------------------------------------------- the immaturity guard

def test_an_immature_baseline_records_but_never_alerts():
    """Against a baseline of three cases every behaviour is new. Alerting
    there trains the recipient to ignore the channel, which kills a monitor
    faster than missing an incident does."""
    thin = update_baseline(Baseline(), *observation({HAPPY: 3}))
    assert thin.cases == 3
    cases, rows = observation({HAPPY: 20, REFUND: 20, ROGUE: 20})
    rep = check_drift(thin, cases, rows)
    assert rep.new_variants, "novelty is still computed"
    assert rep.alerting is False, "but it must not alert"
    assert not rep.mature and "immature" in rep.summary()


def test_the_maturity_threshold_is_the_documented_one():
    base = matured({HAPPY: DEFAULT_MIN_BASELINE - 1})
    assert check_drift(base, *observation({ROGUE: 5})).alerting is False
    base2 = matured({HAPPY: DEFAULT_MIN_BASELINE})
    assert check_drift(base2, *observation({ROGUE: 5})).alerting is True


# ------------------------------------------------------------- shift & loss

def test_a_known_behaviour_whose_share_moves_is_a_shift_not_a_novelty():
    base = matured({HAPPY: 90, REFUND: 10})       # refunds are 10%
    cases, rows = observation({HAPPY: 50, REFUND: 50})   # now 50%
    rep = check_drift(base, cases, rows)
    assert rep.new_variants == []
    shifted = {v.key for v in rep.shifted_variants}
    assert path_key(REFUND) in shifted and path_key(HAPPY) in shifted
    assert rep.alerting


def test_a_small_share_move_is_not_a_shift():
    base = matured({HAPPY: 60, REFUND: 40})
    cases, rows = observation({HAPPY: 58, REFUND: 42})
    assert check_drift(base, cases, rows, shift=0.10).shifted_variants == []


def test_a_common_behaviour_that_stopped_appearing_is_reported():
    base = matured({HAPPY: 60, REFUND: 40})
    cases, rows = observation({HAPPY: 100})
    rep = check_drift(base, cases, rows)
    assert [v.key for v in rep.absent_variants] == [path_key(REFUND)]


# ---------------------------------------------------------------- sampling

def test_shares_are_weighted_so_a_tail_policy_cannot_fake_drift():
    """Errors kept in full, routine traffic sampled 1-in-10. Counting rows
    would make the rare behaviour look like half of all traffic."""
    base = matured({HAPPY: 900, REFUND: 100})
    events = []
    for i in range(5):                                   # kept in full
        events += case_events(f"r{i}", list(REFUND), weight=1.0)
    for i in range(5):                                   # 1-in-10 sample
        events += case_events(f"h{i}", list(HAPPY), weight=10.0)
    cases = abstract(events)
    rep = check_drift(base, cases, variant_table(cases, sort="spend"))
    refund = next(r for r in variant_table(cases) if r.path == REFUND)
    assert refund.share == pytest.approx(5 / 55, abs=1e-3), "9%, not 50%"
    assert rep.shifted_variants == [], "weighted, this is not a shift at all"


# ------------------------------------------------------------- persistence

def test_a_baseline_round_trips(tmp_path):
    base = matured()
    p = str(tmp_path / "baseline.json")
    save_baseline(p, base)
    back = load_baseline(p)
    assert back.cases == base.cases and back.runs == base.runs
    assert back.variants == base.variants


def test_an_absent_baseline_is_an_empty_one_not_an_error(tmp_path):
    b = load_baseline(str(tmp_path / "nope.json"))
    assert b.cases == 0 and not b.mature and b.variants == {}


def test_updating_accumulates_across_runs_without_swinging_on_one(tmp_path):
    """A ten-case run must not move a baseline built from a thousand."""
    base = Baseline()
    for _ in range(10):
        base = update_baseline(base, *observation({HAPPY: 60, REFUND: 40}))
    assert base.cases == 1000 and base.runs == 10
    before = base.variants[path_key(HAPPY)]["share"]
    base = update_baseline(base, *observation({ROGUE: 10}))
    assert abs(base.variants[path_key(HAPPY)]["share"] - before) < 0.01
    # and the new behaviour is known now, so it stops being news
    assert not check_drift(base, *observation({HAPPY: 60, ROGUE: 5})).new_variants


def test_first_seen_is_kept_across_updates():
    base = matured()
    first = base.variants[path_key(HAPPY)]["first_seen"]
    base = update_baseline(base, *observation({HAPPY: 50}))
    assert base.variants[path_key(HAPPY)]["first_seen"] == first


# ------------------------------------------------------------------ rules

class _Rule:
    def __init__(self, rid):
        self.id = rid


class _RuleResult:
    def __init__(self, rid, violations):
        self.rule = _Rule(rid)
        self.violations = violations


class _Div:
    def __init__(self, violated):
        self.violated_rules = violated


def test_a_rule_violated_for_the_first_time_is_drift():
    base = matured()
    cases, rows = observation({HAPPY: 100})
    div = _Div([_RuleResult("R-01", ["c1", "c2"])])
    rep = check_drift(base, cases, rows, divergence=div)
    assert rep.new_rule_violations == ["R-01"] and rep.alerting

    base = update_baseline(base, cases, rows, div)
    again = check_drift(base, cases, rows, divergence=div)
    assert again.new_rule_violations == [], "already known: not news twice"


# ------------------------------------------------------------------ output

def test_the_report_serializes_for_a_webhook():
    base = matured()
    rep = check_drift(base, *observation({HAPPY: 50, ROGUE: 4}))
    doc = json.loads(json.dumps(rep.to_dict()))
    assert doc["alerting"] is True and doc["mature"] is True
    assert doc["new_variants"][0]["behaviour"] == path_key(ROGUE)
    assert doc["new_variants"][0]["cases"] == 4
