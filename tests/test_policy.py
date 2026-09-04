"""Policy rebuild: §16's acceptance criteria, one test each.

Policy is where enforcement earns the right to stay switched on. The tests that
matter most here are the ones guarding the gate's honesty about itself.
"""
import re
from pathlib import Path

import pytest

from aelio import policy as pol
from aelio import severity as sev
from aelio.constraints import load_spec
from aelio.dashboard import micros, rate, render_dashboard
from aelio.divergence import diverge
from aelio.events import Case, Event, abstract, flatten
from aelio.metrics import summarise
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

SPEC = """
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
  - id: C-01
    type: cost
    per_case_tokens: 40000
"""


def _with_gate(cs):
    """Give the log gate decisions, so the enforcement bands render at all."""
    for n, c in enumerate(cs[:6]):
        tools = [e for e in c.events if e.kind == "execute_tool"]
        if not tools:
            continue
        t = tools[0]
        i = c.events.index(t)
        blocked = n < 2
        c.events.insert(i + 1, Event(
            c.case_id, "gate_decision", t.activity, t.ts + 1, t.ts + 1,
            verdict="block" if blocked else "allow",
            rule="C-02" if blocked else None,
            message="search_kb already ran 2 times in a row." if blocked else None,
            latency_us=12.5))
    return cs


@pytest.fixture(scope="module")
def fx():
    cases, _ = generate(60, seed=91)
    events, quality = flatten(to_otlp_docs(cases))
    cs = _with_gate(abstract(events))
    d = diverge(load_spec(SPEC), cs)
    return cs, variant_table(cs), quality, d


@pytest.fixture(scope="module")
def page(fx):
    cs, rows, quality, d = fx
    return render_dashboard(cs, rows, quality=quality, divergence=d,
                            ledger_path="/nonexistent/a.jsonl")


@pytest.fixture(scope="module")
def screen(page):
    return page[page.index('id="s-policy"'):page.index('id="s-sessions"')]


# --------------------------------------------------------------- §16.1 copy

def test_ac1_no_implementer_prose_ships_as_ui():
    """A build-time assertion, per §3. Spec notes are not user copy."""
    banned = ("publish this", "build this", "before anyone asks", "the drill-down",
              "do this before", "ship this", "todo:", "fixme")
    offenders = []
    for f in sorted(Path("aelio").glob("*.py")):
        for n, line in enumerate(f.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""'):
                continue          # comments are for us, not for the screen
            low = line.lower()
            for b in banned:
                if b in low and ("'" in line or '"' in line):
                    offenders.append(f"{f.name}:{n}: {b}")
    assert not offenders, f"implementer prose in UI strings: {offenders}"


# ---------------------------------------------------------- §16.2 cold start

def test_ac2_rates_are_per_row_not_per_screen():
    assert rate(7, 8) == "7 of 8", "below the floor, counts"
    assert rate(34, 40) == "85.0%", "above it, a rate"
    assert rate(30, 30) == "100.0%"
    assert "unknown" in rate(0, 0)


def test_ac2_a_cold_rule_and_a_warm_rule_render_differently(screen):
    """The denominator is the rule's own, not the screen's."""
    assert re.search(r"\d+ of \d+", screen), "no cold-start counts rendered"
    assert re.search(r"\d+\.\d%", screen), "no rate rendered for a warm rule"
    assert "fewer than 30 applicable cases" in screen, "no cold-start banner"


def test_no_percentage_leaks_for_a_small_denominator():
    """A rule with 8 applicable cases may never render a percentage."""
    cases, _ = generate(8, seed=93)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    d = diverge(load_spec(SPEC), cs)
    html = render_dashboard(cs, variant_table(cs), quality=quality, divergence=d,
                            ledger_path="/nonexistent/a.jsonl")
    pol_screen = html[html.index('id="s-policy"'):html.index('id="s-sessions"')]
    table = pol_screen[pol_screen.index("Rule table"):]
    table = table[:table.index("</table>")]
    visible = re.sub(r"<[^>]+>", " ", table)      # attributes are not copy
    assert not re.findall(r"[\d.]+%", visible), \
        f"percentage leaked at n<30: {re.findall(r'[0-9.]+%', visible)}"


# ------------------------------------------------------- §16.3-5 the payload

def _promotable_rule():
    st = pol.RuleState("R-09", "precedence", "a before b",
                       applicable=40, held=40, violations=0)
    st.observe_days = 21.0
    st.would_block = 0
    return st


def test_ac3_ready_to_promote_fires_and_offers_the_promotion(fx):
    from aelio import insights as ins
    cs, _rows, _q, _d = fx
    o = summarise(cs)
    found = ins.rule_ready_to_promote([_promotable_rule()], cs, o)
    assert len(found) == 1
    card = found[0]
    assert card.finding_id == "rule-ready-to-promote"
    assert "Promote R-09 to block" in [c.label for c in card.ctas]
    assert card.ctas[0].cls == "A" and card.ctas[0].kind == "preview"
    assert any("trivial" in c.label for c in card.ctas), \
        "a rule that never fires may be worthless; offer deletion too"


def test_promotion_requires_evidence_and_names_the_blocker():
    st = pol.RuleState("R-05", "precedence", "a before b", applicable=8, held=8)
    st.observe_days = 2.0
    assert st.promotion_eligible is False
    blockers = " ".join(st.promotion_blockers)
    assert "8 of 30 applicable" in blockers
    assert "2 of 14 days" in blockers, "the tooltip must name the specific blocker"


def test_ac4_blocking_healthy_work_fires_and_loosens():
    """The finding that tells the user to turn Aelio's own grip down."""
    from aelio import insights as ins
    c = Case("x", ("search_kb",), ("search_kb",))
    c.events = [Event("x", "execute_tool", "search_kb", 10, 20),
                Event("x", "gate_decision", "search_kb", 11, 11, verdict="block",
                      rule="C-02", message="already ran twice")]
    ec = pol.Economics(total=3, allow=0, warn=0, block=3, recovered=1)
    card = ins.rule_blocking_healthy_work([c], summarise([c]), [], ec)
    assert card is not None
    primary = card.ctas[0]
    assert "warn" in primary.label.lower(), \
        "the primary action must loosen enforcement, not tighten it"
    assert primary.cls == "A"


def test_ac5_no_cta_proposes_the_mode_the_rule_is_already_in():
    from aelio.insights import _violation_cta
    observing = pol.RuleState("R-01", "precedence", "s", applicable=8, held=7,
                              violations=1, mode="observe")
    assert "observe" not in _violation_cta(observing, "R-01", 1).label.lower()

    ready = pol.RuleState("R-02", "precedence", "s", applicable=40, held=40,
                          mode="observe")
    ready.observe_days = 30
    assert "block" in _violation_cta(ready, "R-02", 0).label.lower()

    blocking = pol.RuleState("R-03", "precedence", "s", applicable=40, held=39,
                             violations=1, mode="block")
    label = _violation_cta(blocking, "R-03", 1).label.lower()
    assert "block" not in label and "applied" in label


def test_no_rendered_cta_repeats_a_verb(screen):
    for acts in re.findall(r'<div class="actions">(.*?)</div>', screen, re.S):
        labels = re.findall(r">([^<>]{3,40})</button>", acts)
        labels = [l.strip() for l in labels if l.strip()]
        assert len(labels) == len(set(labels)), f"duplicate CTA: {labels}"


# --------------------------------------------------------- §16.6-7 severity

def test_ac6_impact_chips_carry_money_and_its_share(screen):
    for chip in re.findall(r'<div class="impact">(.*?)</div>', screen, re.S):
        txt = re.sub(r"<[^>]+>", "", chip)
        if "$" in txt:
            assert "of spend" in txt or "·" in txt, \
                f"a bare currency figure fails the build: {txt}"


def test_ac7_the_r01_fixture_stays_high_with_low_confidence():
    """H3 makes it HIGH whatever it cost. Pinned so nobody 'corrects' it."""
    s = sev.score("precedence-violation", impact_period=0.1118, spend_period=3.25,
                  period_days=1.0, k=1, n=8)
    assert s.h_band == "H3"
    assert s.severity == "HIGH", "harm outranks money; that is the design"
    assert s.confidence_label == "low", "n=8 is not evidence, and must say so"
    assert s.suppressed is False, "the materiality floor never suppresses H3"


# ---------------------------------------------------- §16.8-10 the rule table

def test_ac8_changing_a_mode_opens_preview_never_applies(screen):
    for seg in re.findall(r"<button class=\"mseg[^\"]*\"[^>]*>", screen):
        assert ("data-preview=" in seg) or ("disabled" in seg), \
            f"a mode segment must preview or be disabled, never apply: {seg}"


def test_ac9_block_is_unreachable_without_an_observe_run(screen):
    segs = re.findall(r'(<button class="mseg[^"]*"[^>]*>)block</button>', screen)
    assert segs, "no block segment rendered"
    for seg in segs:
        if "disabled" in seg:
            assert "title=" in seg, "a disabled block segment must say why"
            assert ("observe" in seg.lower() or "applicable" in seg.lower()
                    or "violation" in seg.lower()), \
                f"the tooltip must name the specific blocker: {seg}"


def test_ac10_zero_violations_is_not_green(screen):
    table = screen[screen.index("Rule table"):]
    table = table[:table.index("</table>")]
    assert '<span class="dimr">0</span>' in table, "zero must render plain"
    assert 'class="tag ok"' not in table, "zero violations must not be certified green"


def test_ac11_the_table_carries_trend_owner_and_impact(screen):
    for col in ("Trend", "Impact", "Changed"):
        assert f">{col}</th>" in screen, f"the rule table has no {col} column"
    assert 'role="img"' in screen, "the trend sparkline needs a label"
    assert re.search(r'aria-label="adherence (rising|falling|steady)', screen)


# ------------------------------------------------------ §16.12-14 economics

def test_ac12_loss_prevented_is_net_and_can_be_negative():
    ec = pol.Economics(total=3, block=3, recovered=1)
    ec.loss_prevented_gross, ec.loss_from_unrecovered = 0.05, 0.24
    assert ec.loss_prevented_net == pytest.approx(-0.19)
    ec2 = pol.Economics(total=1, block=1)
    ec2.loss_prevented_gross, ec2.loss_from_unrecovered = None, None
    assert ec2.loss_prevented_net is None, "an unknown addend is never zero"


def test_ac13_gate_overhead_is_a_real_measurement():
    """Aelio owns the gate; `unknown` here would be a build gap, not a state."""
    from aelio_gate.gate import Gate
    from aelio.constraints import Rule
    g = Gate([Rule("C-1", "cost", {"max_tool_repeats": 1})])
    for _ in range(5):
        g.check_call("s", "search_kb")
    spans = g.decision_spans("s")
    lat = [a["value"]["doubleValue"] for sp in spans for a in sp["attributes"]
           if a["key"] == "aelio.gate.latency_us"]
    assert len(lat) == 5
    assert all(v > 0 for v in lat), "the gate must time its own decision"


def test_sub_millisecond_latency_does_not_render_as_zero():
    assert micros(10.4) == "10&micro;s"
    assert micros(0.4) == "400ns"
    assert micros(2300) == "2.3ms"
    assert "unknown" in micros(None)


def test_ac14_decisions_reconcile_and_say_so(screen, fx):
    cs, _rows, _q, _d = fx
    ec = pol.build_economics(cs)
    assert ec.allow + ec.warn + ec.block == ec.total
    assert ec.reconciles is True
    unbalanced = pol.Economics(total=10, allow=1, warn=0, block=2)
    assert unbalanced.reconciles is False


# ------------------------------------------------- §16.15-17 log and miner

def test_ac15_gate_log_defaults_to_signal_with_the_hidden_count():
    from aelio.console_css import CSS
    assert ".glrow.allowrow{display:none}" in CSS
    assert ".gatelog-all .glrow.allowrow{display:table-row}" in CSS


def test_ac15_gate_log_has_ts_latency_and_recovered(fx):
    cs, rows, quality, d = fx
    c = Case("g", ("t",), ("t",))
    c.events = [Event("g", "execute_tool", "t", 10, 20),
                Event("g", "gate_decision", "t", 11, 11, verdict="block",
                      rule="R-01", message="no", latency_us=12.0)]
    html = render_dashboard([c], variant_table([c]), divergence=d,
                            ledger_path="/nonexistent/a.jsonl")
    s = html[html.index('id="s-policy"'):html.index('id="s-sessions"')]
    for col in ("Latency", "Recovered"):
        assert f">{col}</th>" in s, f"the gate log has no {col} column"
    assert "12&micro;s" in s


def test_ac16_block_panel_shows_the_outcome_not_just_the_payload(fx):
    cs, rows, quality, d = fx
    c = Case("g", ("t",), ("t",))
    c.events = [Event("g", "execute_tool", "t", 10, 20),
                Event("g", "gate_decision", "t", 11, 11, verdict="block",
                      rule="R-01", message="no", latency_us=12.0)]
    html = render_dashboard([c], variant_table([c]), divergence=d,
                            ledger_path="/nonexistent/a.jsonl")
    s = html[html.index('id="s-policy"'):html.index('id="s-sessions"')]
    assert "What the agent did next" in s
    assert "did not recover" in s or "recovered" in s


def test_ac17_the_miner_ranks_near_misses_first():
    """A candidate that always holds would never fire; it must not lead."""
    class _M:
        def __init__(self, rule, support, confidence):
            self.rule, self.support, self.confidence = rule, support, confidence

    from aelio.constraints import Rule

    class _D:
        declared = []
        mined_not_declared = [
            _M(Rule("m1", "precedence", {"require": "a", "before": "b"}), 40, 1.0),
            _M(Rule("m2", "precedence", {"require": "c", "before": "d"}), 40, 0.95),
        ]

    out = pol.rank_suggestions(_D(), [])
    assert out[0].statements[0].startswith("c before d"), \
        "the near-miss must outrank the perfect candidate"
    assert out[0].value > 0 and out[-1].value == 0
    assert out[-1].is_trivial is True


def test_ac17_logical_duals_group_into_one_row():
    class _M:
        def __init__(self, rule, support, confidence):
            self.rule, self.support, self.confidence = rule, support, confidence

    from aelio.constraints import Rule

    class _D:
        declared = []
        mined_not_declared = [
            _M(Rule("m1", "precedence", {"require": "lookup", "before": "reply"}), 40, 1.0),
            _M(Rule("m2", "not_succession", {"after": "reply", "never": "lookup"}), 40, 1.0),
        ]

    out = pol.rank_suggestions(_D(), [])
    assert len(out) == 1, "a precedence and its dual are one observation"
    assert len(out[0].statements) == 2
    assert set(out[0].types) == {"precedence", "not_succession"}


def test_ac20_findings_render_before_the_rule_table(screen):
    assert screen.index("Findings") < screen.index("Rule table")
    assert screen.index("Rule table") < screen.index("Mined suggestions")
    assert 'class="astable" id="mined"' in screen, "the miner must open collapsed"


def test_ac19_the_table_exposes_authoring_paths(screen):
    for label in ("+ Add rule", "constraints.yaml", "History"):
        assert label in screen, f"the rule table has no {label} affordance"
