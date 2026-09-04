"""Sessions rebuild: §12's acceptance criteria, one test each.

Sessions is the proof surface — the screen where a derived claim is confirmed
against raw evidence. These tests guard the things that make it trustworthy.
"""
import re

import pytest

from aelio import sessiondetail as sd
from aelio.constraints import load_spec
from aelio.dashboard import THIN, render_dashboard
from aelio.divergence import diverge
from aelio.events import abstract, flatten
from aelio.metrics import (TIMING_DEGENERATE, TIMING_FULL, summarise, timed_cases,
                           timing_note, timing_quality)
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

SPEC = """
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
"""


@pytest.fixture(scope="module")
def fx():
    cases, _ = generate(60, seed=71)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    rows = variant_table(cs)
    d = diverge(load_spec(SPEC), cs)
    return cs, rows, quality, d


@pytest.fixture(scope="module")
def page(fx):
    cs, rows, quality, d = fx
    return render_dashboard(cs, rows, quality=quality, divergence=d,
                            ledger_path="/nonexistent/a.jsonl")


@pytest.fixture(scope="module")
def screen(page):
    return page[page.index('id="s-sessions"'):page.index('id="s-actions"')]


def _fresh(n=60, seed=71):
    """A private case set. Timing tests mutate, so they never share a fixture."""
    cases, _ = generate(n, seed=seed)
    events, quality = flatten(to_otlp_docs(cases))
    return abstract(events), quality


def _collapse(case):
    """Give a case a replayed clock: ordered, but far too fast to be real."""
    base = min(e.ts for e in case.events if e.ts)
    for i, e in enumerate(case.events):
        e.ts = base + i * 1000              # 1µs apart
        e.ts_end = e.ts + 500
    return case


# ------------------------------------------------------------------ §12.1-2

def test_ac1_no_time_renders_when_the_clock_cannot_support_one():
    cs, quality = _fresh()
    victim = _collapse(cs[0])
    assert timing_quality(victim) == TIMING_DEGENERATE
    html = render_dashboard([victim], variant_table([victim]), quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert "Timestamps unavailable for this trace source" in screen
    assert "+0.0s" not in screen, "the collapsed offset must never render"
    body = screen[screen.index('class="logwrap"'):]
    assert "unknown" in body


def test_throughput_beyond_any_model_is_degenerate():
    """A 32k-token session in 21ms is a replay, whatever §3.1's rules allow."""
    cases, _ = generate(4, seed=73)
    events, _q = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    c = cs[0]
    base = min(e.ts for e in c.events if e.ts)
    for i, e in enumerate(c.events):        # whole session inside 21ms
        e.ts = base + i * 1_000_000
        e.ts_end = e.ts + 500_000
    assert c.tokens > 5000
    assert timing_quality(c) == TIMING_DEGENERATE


def test_ac2_untimed_cases_leave_the_duration_aggregates():
    cs, _quality = _fresh()
    assert summarise(cs).n_timed == len(cs), "this log starts fully timed"

    _collapse(cs[0])
    assert summarise(cs).n_timed == len(cs) - 1, "a replayed case must not be timed"
    assert len(timed_cases(cs)) == len(cs) - 1
    assert timing_note(cs) == f"{len(cs) - 1} of {len(cs)} cases timed"

    html = render_dashboard(cs, variant_table(cs), ledger_path="/nonexistent/a.jsonl")
    over = html[html.index('id="s-overview"'):html.index('id="s-cost"')]
    assert f"{len(cs) - 1:,} of {len(cs):,} cases timed" in over, \
        "the P95 tile must state how many cases its axis could use"


# ------------------------------------------------------------------ §12.3-5

def test_ac3_gate_allows_are_folded_not_listed(fx):
    """A `gate allow` is a property of the call, not an event of its own."""
    cs, _rows, _q, _d = fx
    c = cs[0]
    n_gate = sum(1 for e in c.events if e.kind == "gate_decision")
    steps = sd.fold_steps(c)
    assert len(steps) == len(c.events) - n_gate
    for st in steps:
        assert st.kind != "gate", "a gate never becomes a step"


def test_gate_decision_attaches_to_the_call_it_judged():
    from aelio.events import Event
    from aelio.events import Case
    ev = [Event("c", "execute_tool", "issue_refund", 10, 20, args="{}"),
          Event("c", "gate_decision", "issue_refund", 11, 11, verdict="block",
                rule="R-01", message="needs verify_eligibility")]
    case = Case("c", ("issue_refund",), ("issue_refund",))
    case.events = ev
    steps = sd.fold_steps(case)
    assert len(steps) == 1
    assert steps[0].gate["decision"] == "block"
    assert steps[0].gate["rule_id"] == "R-01"


def _blocked_case(recovers: bool):
    """A refund blocked by R-01, with and without the agent recovering."""
    from aelio.events import Case, Event
    ev = [Event("cb", "agent_start", "agent_start", 0, 0),
          Event("cb", "call_llm", "call_llm", 10, 20, in_tokens=100, out_tokens=20,
                provider="anthropic", model="claude-sonnet-5"),
          Event("cb", "execute_tool", "issue_refund", 30, 40, args='{"amount":40}'),
          Event("cb", "gate_decision", "issue_refund", 31, 31, verdict="block",
                rule="R-01", message="issue_refund requires verify_eligibility")]
    path = ["issue_refund"]
    if recovers:
        ev += [Event("cb", "execute_tool", "verify_eligibility", 50, 60, args="{}"),
               Event("cb", "execute_tool", "issue_refund", 70, 80,
                     args='{"amount":40}')]
        path += ["verify_eligibility", "issue_refund"]
    ev.append(Event("cb", "agent_finish", "agent_finish", 90, 90, outcome="resolved"))
    c = Case("cb", tuple(path), tuple(path))
    c.events = ev
    c.tokens_in, c.tokens_out, c.cost, c.llm_steps = 100, 20, 0.001, 1
    return c


def test_ac4_a_block_names_its_rule_and_its_recovery():
    """Not skipped: the case is constructed so the criterion is really tested."""
    for recovers in (True, False):
        c = _blocked_case(recovers)
        steps = sd.fold_steps(c)
        blocked = [s for s in steps if (s.gate or {}).get("decision") == "block"]
        assert blocked, "the block did not fold onto its call"
        assert blocked[0].gate["rule_id"] == "R-01"
        assert blocked[0].gate["recovered"] is recovers

        html = render_dashboard([c], variant_table([c]),
                                ledger_path="/nonexistent/a.jsonl")
        screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
        assert "blocked by R-01" in screen, "a block must name its rule"
        assert ("agent recovered" in screen) is recovers
        assert ("did not recover" in screen) is (not recovers)
        assert 'class="pip pip-block"' in screen, "the gate pip is missing"


def test_gate_allow_renders_only_as_a_pip():
    from aelio.events import Case, Event
    ev = [Event("ca", "execute_tool", "lookup_order", 10, 20, args="{}"),
          Event("ca", "gate_decision", "lookup_order", 11, 11, verdict="allow")]
    c = Case("ca", ("lookup_order",), ("lookup_order",))
    c.events = ev
    html = render_dashboard([c], variant_table([c]),
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert 'class="pip pip-allow"' in screen
    assert "gate allow" not in screen, "an allow must never be its own row"


def test_ac5_tokens_and_cost_are_separate_labelled_columns(screen):
    head = screen[screen.index('class="loghead"'):]
    head = head[:head.index("</div>")]
    for col in ("kind", "content", "tokens", "cost"):
        assert f">{col}<" in head, f"the log has no {col} column"
    assert 'class="logfoot"' in screen, "no footer to reconcile the arithmetic"


def _num(cell):
    """`25 100` -> 25100; `·` and `unknown` -> None."""
    txt = re.sub(r"<[^>]+>", "", cell).replace(THIN, "").replace(",", "").strip()
    return int(txt) if txt.isdigit() else None


def test_log_footer_reconciles_to_the_session_total(screen):
    """The arithmetic must close on screen, in whichever pane is rendered first."""
    pane = screen[screen.index('class="spane'):]
    pane = pane[:pane.index('class="spane', 10)] if 'class="spane' in pane[10:] else pane
    rows = re.findall(r'<div class="lrow[^"]*"[^>]*>.*?<span class="ln">(.*?)</span>',
                      pane, re.S)
    foot = re.search(r'<div class="logfoot">.*?<span class="ln">(.*?)</span>',
                     pane, re.S)
    assert rows and foot, "the log has no rows or no footer"
    summed = sum(v for v in (_num(r) for r in rows) if v is not None)
    assert _num(foot.group(1)) == summed, \
        "the footer must equal the sum of the rows above it"


# -------------------------------------------------------------------- §12.6-7

def test_ac6_annotations_carry_a_claim_and_a_working_cta(page, screen):
    assert 'class="anno' in screen, "no annotation rendered"
    keys = set(re.findall(r'class="anacts"><button[^>]*data-preview="([^"]+)"', screen))
    drawers = set(re.findall(r'<aside class="drawer" id="dr-([^"]+)"', page))
    assert keys, "no annotation offers a preview"
    assert keys <= drawers, f"annotation CTA with no drawer: {keys - drawers}"
    for body in re.findall(r'<div class="anbody"[^>]*>(.*?)</div></div>', screen, re.S):
        assert re.search(r"\d", body), "a claim with no number is not evidence"


def test_annotation_claims_carry_their_denominator(fx):
    cs, _rows, _q, _d = fx
    o = summarise(cs)
    steps = {c.case_id: sd.fold_steps(c) for c in cs}
    corpus = sd.corpus_counts(cs, steps, {})
    for c in cs[:12]:
        for a in sd.annotate(c, steps[c.case_id], o, {}, corpus, len(cs)):
            assert a.corpus_total == len(cs)
            assert 0 < a.corpus_sessions <= a.corpus_total


def test_ac7_no_annotation_is_detected_in_the_client():
    from aelio.console_js import JS
    for leak in ("identical arguments", "tokens_in", "loop-tax", "context-growth"):
        assert leak not in JS, f"client-side detection leaked: {leak}"


def test_annotations_are_deduplicated_per_pathology(fx):
    cs, _rows, _q, d = fx
    viol = {cid: rr.rule.id for rr in d.declared for cid in rr.violations}
    o = summarise(cs)
    steps = {c.case_id: sd.fold_steps(c) for c in cs}
    corpus = sd.corpus_counts(cs, steps, viol)
    for c in cs[:20]:
        annos = sd.annotate(c, steps[c.case_id], o, viol, corpus, len(cs))
        keys = [(a.finding_id, a.title) for a in annos]
        assert len(keys) == len(set(keys)), f"duplicate annotation on {c.case_id}"


# ------------------------------------------------------------------- §12.8-9

def test_ac8_outcome_leads_every_list_row(screen):
    rows = re.findall(r'<span class="srow1">(.*?)</span></span>', screen, re.S)
    assert rows
    for r in rows:
        first = re.search(r'<span class="tag ([a-z]+)">([^<]*)', r)
        assert first, r[:120]
        assert first.group(2).strip().lower() in (
            "resolved", "abandoned", "escalated", "blocked", "error", "unknown")


def test_ac9_numbers_carry_a_cohort_position(screen):
    assert re.search(r"\(p\d+\)", screen), "no token percentile on any row"
    assert "median)" in screen, "no cost comparison against the cohort"


def test_ac9_cohort_positions_vanish_below_thirty():
    cases, _ = generate(12, seed=77)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    cohort = sd.build_cohort(cs)
    assert cohort.cold is True
    assert cohort.token_pctile(cs[0].tokens) is None
    assert cohort.cost_multiple(cs[0].cost) is None
    html = render_dashboard(cs, variant_table(cs), quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert not re.search(r"\(p\d+\)", screen), "percentile leaked below n=30"
    assert "median)" not in screen


def test_list_signals_name_their_rule_and_count():
    """`R-01 VIOLATION` beats `VIOLATION`; `LOOP x3` beats `LOOP`."""
    c = _blocked_case(recovers=False)
    c.repeats = 3
    from aelio.divergence import diverge
    from aelio.constraints import Rule, RuleResult
    rr = RuleResult(Rule("R-01", "precedence",
                         {"require": "verify_eligibility", "before": "issue_refund"}))
    rr.applicable, rr.violations = 1, ["cb"]

    class _D:
        declared = [rr]
        mined_not_declared = []

    html = render_dashboard([c], variant_table([c]), divergence=_D(),
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert re.search(r"R-01 violation", screen, re.I), \
        "a bare VIOLATION forces a click; name the rule"
    assert re.search(r"loop\s*\u00d7\s*3", screen, re.I), "a loop must carry its count"
    assert "&times;" not in screen, "an HTML entity leaked into a label"


# ----------------------------------------------------------------- §12.10-13

def test_ac10_facet_options_count_against_the_other_filters():
    from aelio.console_js import JS
    assert "function recount()" in JS
    body = JS[JS.index("function recount()"):JS.index("function showFromChip")]
    assert "if(d === dim) return;" in body, "a facet must not count against itself"
    assert "cb.disabled = (n === 0" in body, "zero-count options must disable"


def test_ac11_the_arriving_chip_reconciles_its_promise():
    from aelio.console_js import JS
    assert "showFromChip" in JS and "PROMISED" in JS
    assert "promised " in JS and "showing " in JS, "a mismatch must be stated"
    assert "back to finding" in JS


def test_drill_links_carry_what_they_promised(page):
    links = re.findall(r'<button class="drill"[^>]*>', page)
    assert links
    assert any("data-count=" in l for l in links), \
        "a link that promises N sessions must say N"
    assert all("data-from=" in l for l in links)


def test_ac13_divergent_tool_arguments_render_both():
    from aelio.events import Case, Event
    e = Event("c", "execute_tool", "issue_refund", 10, 20, args='{"amount": 40}')
    e.args_executed = '{"amount": 40, "approved_by": null}'
    case = Case("c", ("issue_refund",), ("issue_refund",))
    case.events = [e]
    st = sd.fold_steps(case)[0]
    assert st.tool_args_diverged is True
    assert st.tool_arguments_executed == e.args_executed


def test_identical_arguments_do_not_diverge_on_key_order():
    from aelio.events import Case, Event
    e = Event("c", "execute_tool", "t", 10, 20, args='{"b":2,"a":1}')
    e.args_executed = '{"a":1,"b":2}'
    case = Case("c", ("t",), ("t",))
    case.events = [e]
    assert sd.fold_steps(case)[0].tool_args_diverged is False
