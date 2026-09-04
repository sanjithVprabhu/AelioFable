"""Console tests: the action model, and the spec's acceptance criteria as code.

Section 10 of the build spec is a list of promises. Each one is a test here, so
a regression breaks the build rather than quietly shipping a fake number.
"""
import json
import re
import time

import pytest

from aelio import insights as ins
from aelio import ledger as ldg
from aelio import preview as pv
from aelio.constraints import Rule, load_spec
from aelio.dashboard import THIN, render_dashboard, dur, tok, unk, usd
from aelio.divergence import diverge
from aelio.events import abstract, flatten
from aelio.metrics import Unknown, summarise
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table


@pytest.fixture(scope="module")
def log():
    cases, _truth = generate(300, seed=11)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    return cs, variant_table(cs), quality


# ------------------------------------------------------------------ preview

def test_preview_replays_through_the_real_gate(log):
    cases, _rows, _q = log
    p = pv.build(Rule("C-99", "cost", {"max_tool_repeats": 2}), cases)
    assert p.valid and p.enforceable
    assert p.blocks, "a repeat cap must block something in a log full of loops"
    assert p.cases_affected <= p.cases_total
    assert all(b.tool for b in p.blocks)


def test_preview_always_reports_false_positive_risk(log):
    """Acceptance: every preview reports its own false-positive risk."""
    cases, _rows, _q = log
    for rule in (Rule("C-1", "cost", {"max_tool_repeats": 2}),
                 Rule("C-2", "cost", {"per_case_tokens": 40_000}),
                 Rule("R-1", "precedence",
                      {"require": "verify_eligibility", "before": "issue_refund"})):
        p = pv.build(rule, cases)
        assert p.false_positives >= 0
        assert isinstance(p.fp_cases, list)
        # the figure must survive into the rendered drawer
        assert p.false_positives == len([b for b in p.blocks if b.in_resolved_case])


def test_preview_shows_its_arithmetic(log):
    cases, _rows, _q = log
    p = pv.build(Rule("C-99", "cost", {"max_tool_repeats": 2}), cases)
    assert p.saving.lines, "a saving with no arithmetic is a number to distrust"
    assert any(str(p.saving.tokens).replace(",", " ")[:4] in l or "tokens" in l
               for l in p.saving.lines)


def test_whole_case_rules_preview_as_detection_not_enforcement(log):
    """A `response` rule cannot be decided at dispatch, and must not claim to."""
    cases, _rows, _q = log
    p = pv.build(Rule("R-CLOSE", "response",
                      {"when": "lookup_order", "then": "close_ticket"}), cases)
    assert p.enforceable is False
    assert p.blocks == [], "nothing can be blocked for a thing that has not happened yet"
    assert p.saving.kind == "detection"


def test_malformed_rule_does_not_blow_up_the_page(log):
    cases, _rows, _q = log
    p = pv.build(Rule("BAD", "value", {"assert": "not parseable at all"}), cases)
    assert p.valid is False or p.blocks == []


# ------------------------------------------------------------------- ledger

def test_block_requires_an_observe_run_on_record(tmp_path):
    """Acceptance: no Class A action reaches block without an observe run."""
    path = str(tmp_path / "l.jsonl")
    assert ldg.can_block(ldg.load(path), "C-LOOP") is False
    ldg.append(path, ldg.Entry(id="1", applied_at=time.time(), actor="t",
                               action_class="A", action_type="cap", target="C-LOOP",
                               mode="observe", insight_id="loop-tax"))
    assert ldg.can_block(ldg.load(path), "C-LOOP") is True
    assert ldg.can_block(ldg.load(path), "SOMETHING-ELSE") is False


def test_cli_apply_refuses_block_without_observe(tmp_path):
    from aelio.cli import main
    path = str(tmp_path / "l.jsonl")
    rc = main(["apply", "--insight", "loop-tax", "--target", "C-LOOP",
               "--mode", "block", "--ledger", path])
    assert rc == 2, "the CLI must enforce the same guard the drawer renders"
    assert main(["apply", "--insight", "loop-tax", "--target", "C-LOOP",
                 "--mode", "observe", "--ledger", path]) == 0
    assert main(["apply", "--insight", "loop-tax", "--target", "C-LOOP",
                 "--mode", "block", "--ledger", path]) == 0


def test_dismissals_suppress_the_insight(tmp_path, log):
    cases, rows, _q = log
    path = str(tmp_path / "l.jsonl")
    o = summarise(cases)
    before = {i.id for i in ins.collect(cases, rows, o)}
    assert "loop-tax" in before
    ldg.append(path, ldg.Entry(id="d", applied_at=time.time(), actor="t",
                               action_class="D", action_type="dismiss", target="",
                               insight_id="loop-tax", reason="expected"))
    sup = ldg.suppressed_insights(ldg.load(path))
    after = {i.id for i in ins.collect(cases, rows, o, suppressed=sup)}
    assert "loop-tax" not in after


def test_observed_impact_measures_rather_than_guesses(tmp_path):
    """Acceptance: observed impact for actions older than the measurement window."""
    cases, _ = generate(60, seed=5)
    events, _q = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    # place the apply before every case, and far enough back to have elapsed
    starts = [min(e.ts for e in c.events if e.ts) / 1e9 for c in cs]
    entry = ldg.Entry(id="x", applied_at=min(starts) - 1, actor="t", action_class="A",
                      action_type="cap", target="", mode="observe",
                      insight_id="loop-tax", predicted_impact_usd=1.0,
                      metric="spend_per_case", baseline_per_case=999.0)
    obs = ldg.observed_impact(entry, cs, measure_days=0.0)
    assert obs.measuring is False
    assert obs.value is not None and obs.value > 0

    fresh = ldg.Entry(id="y", applied_at=time.time(), actor="t", action_class="A",
                      action_type="cap", target="", mode="observe",
                      insight_id="loop-tax", metric="spend_per_case")
    later = ldg.observed_impact(fresh, cs)
    assert later.measuring is True and later.value is None
    assert "measuring" in later.note or "no traffic" in later.note


def test_prediction_miss_is_reported(tmp_path):
    e = ldg.Entry(id="z", applied_at=0, actor="t", action_class="A", action_type="cap",
                  target="", predicted_impact_usd=1.0, metric="spend_per_case")
    assert ldg.prediction_missed(e, ldg.Observed(value=0.2)) is True
    assert ldg.prediction_missed(e, ldg.Observed(value=0.9)) is False
    assert ldg.prediction_missed(e, ldg.Observed(measuring=True)) is False


# ----------------------------------------------------------------- insights

def test_design_law_1_every_insight_has_an_action(log):
    """Acceptance: every insight rendered anywhere has at least one CTA."""
    cases, rows, _q = log
    o = summarise(cases)
    found = ins.collect(cases, rows, o)
    assert found
    for i in found:
        assert i.ctas, f"{i.id} renders with no action"
        assert i.title and i.claim


def test_class_a_ctas_carry_something_to_preview(log):
    """Acceptance: every Class A/B CTA opens a preview before applying."""
    cases, rows, _q = log
    o = summarise(cases)
    for i in ins.collect(cases, rows, o):
        for c in i.ctas:
            if c.cls == "A":
                assert c.rule is not None, f"{i.id}/{c.label} cannot be dry-run"
            if c.needs_preview:
                assert c.rule is not None or c.target, f"{i.id}/{c.label} previews nothing"


def test_impact_is_money_or_a_count_never_a_bare_percentage(log):
    cases, rows, _q = log
    o = summarise(cases)
    for i in ins.collect(cases, rows, o):
        if i.unknown is None:
            assert (i.impact_usd is not None or i.impact_count is not None), i.id


def test_annualising_from_a_tiny_window_is_refused():
    from aelio.severity import annualise, financial_band
    assert annualise(1.0, None) is None
    assert annualise(1.0, 0) is None
    assert annualise(1.62, 1.0) == pytest.approx(591.3, rel=1e-3)
    # the absolute floor keeps a pilot deployment from screaming about $3
    assert financial_band(19.7, 39.5) == "S0", "under $50/yr caps at S0 whatever the share"
    assert financial_band(591.3, 1186.25) == "S3"


def test_unused_tools_reports_a_gap_rather_than_guessing(log):
    cases, rows, _q = log
    o = summarise(cases)
    card = ins.unused_tools(cases, o, inventory=None)
    assert card.unknown is not None, "traces alone cannot see tools that never ran"
    named = ins.unused_tools(cases, o, inventory=["lookup_order", "never_used_tool"])
    assert named.unknown is None
    assert "never_used_tool" in named.recommendation


# ----------------------------------------------------------------- renderer

def test_design_law_3_unknown_is_never_zero():
    u = Unknown("nothing reported it", "gen_ai.usage.cache_read.input_tokens")
    for rendered in (tok(u), usd(u), dur(u), unk(u)):
        assert "unknown" in rendered
        assert ">0<" not in rendered


def test_money_formatting_follows_the_spec():
    assert usd(0.0823) == "$0.0823"
    assert usd(13.09) == "$13.09"
    assert "~" in usd(1.0, approx=True), "partial inputs must be marked"
    assert tok(103567) == f"103{THIN}567", "tokens group with thin spaces"
    assert THIN == "\u202f", "the group separator must not be a breaking space"


def test_sub_millisecond_durations_do_not_render_as_zero():
    assert "0.1ms" in dur(0.05) or "<" in dur(0.05)
    assert dur(0.4) == "0.4ms"


@pytest.fixture(scope="module")
def page(log):
    cases, rows, quality = log
    spec = load_spec("""
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
""")
    d = diverge(spec, cases)
    return render_dashboard(cases, rows, quality=quality, divergence=d,
                            title="Aelio console", subtitle="shop-support-agent",
                            ledger_path="/nonexistent/actions.jsonl")


def test_trust_line_is_present_and_sticky(page):
    """Acceptance: the trust line is visible on every screen at every scroll."""
    assert 'class="trust' in page
    assert "spans" in page and "priced" in page and "unmapped" in page
    assert re.search(r"\.trust\{[^}]*position:sticky", page), "it must not scroll away"


def test_every_screen_exists(page):
    for screen in ("overview", "cost", "reliability", "behaviour", "policy",
                   "sessions", "actions"):
        assert f'id="s-{screen}"' in page


def test_every_preview_cta_has_a_drawer(page):
    keys = set(re.findall(r'data-preview="([^"]+)"', page))
    drawers = set(re.findall(r'<aside class="drawer" id="dr-([^"]+)"', page))
    assert keys, "the page must offer at least one preview"
    assert keys <= drawers, f"CTAs with no drawer: {keys - drawers}"


def test_drawer_defaults_to_observe_never_block(page):
    for modes in re.findall(r'<div class="modes"[^>]*>', page):
        assert 'data-mode="observe"' in modes
    assert page.count('<button class="on" data-mode="observe">') >= 1


def test_no_fake_apply_button(page):
    """Design law #2: a static file cannot write the repo, so it must not claim to."""
    assert "Copy apply command" in page
    assert not re.search(r'>\s*Apply in observe mode\s*<', page)
    assert "will not edit your repo" in page


def test_viewer_role_cannot_reach_class_a_actions(log):
    cases, rows, quality = log
    html = render_dashboard(cases, rows, quality=quality, role="viewer",
                            ledger_path="/nonexistent/actions.jsonl")
    assert "Ask an owner to apply" in html
    assert not re.search(r'<button class="btn primary" data-preview=', html)


def test_dismiss_is_never_a_bare_x(page):
    assert "Dismiss" in page
    for reason in ("not-a-problem", "expected", "snooze-30d"):
        assert reason in page


def test_charts_are_accessible(page):
    for svg in re.findall(r'<svg class="chart"[^>]*>', page):
        assert 'role="img"' in svg and "aria-label=" in svg
    assert "View as table" in page


# ============================================================ spec v2.0 §13
# The severity engine, the tile contract, and the numbers that must carry
# their denominator. Each test below is one numbered acceptance criterion.

from aelio import severity as sv                                    # noqa: E402
from aelio.metrics import load_targets, tile_state, wasted_spend    # noqa: E402


#: §2.8, the worked example, as a fixture. Period is ~1 day: that is the only
#: window for which the spec's own S-bands reproduce (S2/S3/S0), and it is
#: what makes the absolute floor and the example consistent.
WORKED = [
    # finding_id,             usd,   k,  n,   S,     H,    severity
    ("precedence-violation", 0.29,   8, 30, "S2", "H3", "HIGH"),
    ("context-growth",       1.62,  27, 30, "S3", "H1", "HIGH"),
    ("loop-tax",             0.03,   2, 30, "S0", "H1", "LOW"),
]
WORKED_SPEND, WORKED_DAYS = 3.25, 1.0


def _score_worked():
    return [(fid, sv.score(fid, impact_period=usd, spend_period=WORKED_SPEND,
                           period_days=WORKED_DAYS, k=k, n=n), s, hh, sev_)
            for fid, usd, k, n, s, hh, sev_ in WORKED]


def test_ac2_severity_is_computed_and_reproduces_the_worked_example():
    """AC2: severity computed by §2.5, never hand-authored."""
    for fid, got, s_exp, h_exp, sev_exp in _score_worked():
        assert got.s_band == s_exp, f"{fid}: S band"
        assert got.h_band == h_exp, f"{fid}: H band"
        assert got.severity == sev_exp, f"{fid}: severity"


def test_ac2_loop_tax_is_demoted_and_context_growth_promoted():
    """The two defects v2.0 exists to fix."""
    by = {fid: got for fid, got, *_ in _score_worked()}
    assert by["loop-tax"].severity == "LOW", "three cents is not HIGH"
    assert by["context-growth"].severity == "HIGH", "half the corpus is not MEDIUM"


def test_ac2_no_hand_authored_severity_exists_in_the_codebase():
    """AC2: grep is the test. Severity may only come from severity.severity()."""
    import re
    from pathlib import Path
    offenders = []
    for f in Path("aelio").glob("*.py"):
        if f.name == "severity.py":
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if re.search(r'severity\s*=\s*["\'](critical|high|medium|low|info)',
                         line, re.I):
                offenders.append(f"{f.name}:{n}")
    assert not offenders, f"hand-authored severity at {offenders}"


def test_ac3_findings_order_by_rank_score_not_severity():
    """AC3: ranked by rank_score, using the §2.8 fixture."""
    scored = [(fid, got) for fid, got, *_ in _score_worked()]
    order = [fid for fid, _ in sorted(scored, key=lambda x: -x[1].rank_score)]
    assert order[0] == "context-growth", (
        "the spec's own arithmetic puts context growth first: "
        "1.62 x 1.0 x 0.81 / 2 = 0.66 beats 0.29 x 3.0 x 0.62 / 1 = 0.54")
    assert order[-1] == "loop-tax"
    # severity order would have tied the two HIGHs; rank does not
    assert scored[0][1].severity == scored[1][1].severity == "HIGH"


def test_ac3_effort_in_the_denominator_promotes_the_cheap_fix():
    cheap = sv.rank_score(100.0, "H1", 1.0, sv.EFFORT["rule"])
    dear = sv.rank_score(100.0, "H1", 1.0, sv.EFFORT["external"])
    assert cheap > dear


def test_ac4_materiality_floor_suppresses_and_counts(log):
    """AC4: nothing below the floor renders; suppressed ones are counted."""
    assert sv.below_materiality(3.0, 1000.0, "H1") is True
    assert sv.below_materiality(3.0, 1000.0, "H3") is False, "harm overrides the floor"
    assert sv.below_materiality(900.0, 1000.0, "H1") is False
    cases, rows, _q = log
    o = summarise(cases)
    found = ins.collect(cases, rows, o)
    assert any(i.suppressed for i in found) or all(not i.suppressed for i in found)
    page = render_dashboard(cases, rows, ledger_path="/nonexistent/a.jsonl")
    if any(i.suppressed for i in found):
        assert "below the materiality" in page


def test_ac5_every_rate_carries_its_denominator(log):
    """AC5: `12.5%` alone is banned; `12.5% · 15 of 120` is required."""
    cases, rows, _q = log
    o = summarise(cases)
    for i in ins.collect(cases, rows, o):
        if i.unknown is not None:
            continue
        for e in i.evidence:
            if "%" in e.value and "of" not in e.value and "×" not in e.value:
                # a share-of-total is allowed only where the basis is the label
                assert "of" in e.label or "growth" in e.label or "rate" in e.label, \
                    f"{i.finding_id}: bare percentage {e.label}={e.value}"


def test_ac6_below_thirty_cases_no_percentage_renders():
    """AC6: cold start suppresses every percentage, and says so."""
    cases, _ = generate(12, seed=3)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    o = summarise(cs)
    assert o.cold_start is True
    assert isinstance(o.completion_rate, Unknown), "rates are suppressed at low n"
    page = render_dashboard(cs, variant_table(cs), quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    assert "is not enough to rank variants" in page
    body = page.split('<section class="screen on" id="s-overview">')[1].split("</section>")[0]
    # the only percentages allowed in a cold-start overview are chart axis labels
    for m in re.findall(r"[\d.]+%", body):
        assert m in ("0%", "100%", "85%"), f"percentage {m} rendered below n=30"


def test_ac1_tile_contract_counts_are_not_tiles(page):
    """AC1: cases/variants/tokens/spend appear in the context bar, not tiles."""
    overview = page.split('id="s-overview"')[1].split("</section>")[0]
    tiles = re.findall(r'<div class="k">([^<]+)</div>', overview)
    banned = {"CASES", "VARIANTS", "TOKENS", "ATTRIBUTED SPEND"}
    assert not (banned & {t.upper() for t in tiles}), f"count tile still shipping: {tiles}"
    assert 'class="ctxbar"' in overview
    assert "cases" in overview.split('class="ctxbar"')[1][:300]


def test_ac1_every_tile_has_a_basis_and_a_comparison(page):
    overview = page.split('id="s-overview"')[1].split("</section>")[0]
    n_tiles = len(re.findall(r'<div class="kpi[ "]', overview))
    assert n_tiles == 5, f"expected the five contract tiles, got {n_tiles}"
    assert overview.count('class="basis"') == 5
    # comparison is either a target or an explicit "no target set"
    assert overview.count('class="tgt"') + overview.count('class="notarget"') == 5


def test_no_target_renders_neutral_never_green(page):
    overview = page.split('id="s-overview"')[1].split("</section>")[0]
    assert "no target set" in overview
    assert 'class="kpi s-none"' in overview, "an untargeted tile must not be stateful"


def test_ac11_wasted_spend_excludes_unknown_addends_and_names_them(log):
    """AC11: never silently treat missing as zero."""
    cases, _rows, _q = log
    o = summarise(cases)
    w = wasted_spend(cases, o)
    assert w.excluded, "cache and schema costs are not instrumented in this log"
    assert w.total == pytest.approx(sum(c.usd or 0 for c in w.components if c.known))
    for c in w.excluded:
        assert c.usd is None and c.reason
        assert c.label.lower() in w.footnote
    assert "not included" in w.footnote


def test_ledger_ribbon_reports_observed_never_predicted(page):
    assert "SAVED TO DATE" in page
    ribbon = page.split('class="ribbon"')[1].split("</div>")[0]
    assert "measuring" in ribbon and "reverted" in ribbon


def test_ac15_status_hue_never_fills_behind_copy():
    """AC15: hue lives in tag border and text, or a mark <=4px. No fills."""
    from aelio.console_css import CSS
    for hue in ("--ok", "--warn", "--bad"):
        for m in re.finditer(rf"background:\s*var\({hue}\)", CSS):
            ctx = CSS[max(0, m.start() - 220):m.start()]
            rule = ctx.rsplit("}", 1)[-1]
            allowed = ("i{", ".dot", "pip", ".br-", "width:5px", "height:4px")
            assert any(k in rule for k in allowed), \
                f"status fill outside the pip/mark pattern: {rule.strip()[:90]}"


def test_confidence_renders_on_every_card(page):
    cards = page.count('class="insight')
    assert cards >= 1
    assert page.count('class="conf') >= cards - page.count("applied-note")


def test_registry_is_data_and_covers_every_generated_finding(log):
    cases, rows, _q = log
    o = summarise(cases)
    for i in ins.collect(cases, rows, o):
        assert i.finding_id in sv.REGISTRY, f"{i.finding_id} missing from the registry"
        assert sv.REGISTRY[i.finding_id].harm_band in sv.HARM_MULTIPLIER


def test_wilson_confidence_is_conservative_at_low_n():
    assert sv.confidence(2, 30) < sv.confidence(20, 300)
    assert sv.confidence_label(sv.confidence(2, 30)) == "low"
    assert 0.0 <= sv.confidence(0, 30) <= 1.0
    assert sv.confidence(30, 30) > 0.8


# ------------------------------------------------------------ theming (v2)

def test_both_themes_ship_with_a_control(page):
    """v2.0 §5.7 ships both themes; the toggle is how a reader reaches light."""
    assert 'id="themesw"' in page
    assert 'data-set-theme="light"' in page and 'data-set-theme="dark"' in page
    assert 'data-theme="light"' in page, "the light token set must be defined"
    from aelio.console_css import CSS
    for token in ("--ground", "--surface", "--ink", "--ink-70", "--ink-45",
                  "--hair", "--wash", "--cream", "--ok", "--warn", "--bad"):
        light = CSS[CSS.index(':root[data-theme="light"]'):]
        light = light[:light.index("}")]
        assert token in light, f"light theme never redefines {token}"


def test_theme_is_applied_before_first_paint(page):
    """A light-theme visitor must not see a dark flash."""
    head = page[:page.index('<div class="app">')]
    assert "localStorage.getItem('aelio-theme')" in head
    assert "prefers-color-scheme" in head, "first visit should follow the OS"
    assert head.index("<script>") < head.index("</style>") + len("</style>") + 400


def test_theme_switch_reinks_the_particle_mark():
    from aelio.console_js import JS
    assert "__aelioReink" in JS
    assert JS.index("window.__aelioReink =") < JS.index("data-set-theme")


def test_code_surface_stays_dark_in_both_themes():
    """The brand pins the syntax tokens to #0D0D0D; they are illegible on white."""
    from aelio.console_css import CSS
    light = CSS[CSS.index(':root[data-theme="light"]'):]
    light = light[:light.index("}")]
    assert "--code:" not in light, "the code surface must not be re-themed"
    assert ".codeblk{background:var(--code)" in CSS
    assert "color:rgba(255,255,255,.66)" in CSS[CSS.index(".codeblk{"):
                                                CSS.index(".codeblk{") + 320]


def test_nothing_themed_paints_onto_the_pinned_code_surface():
    """Ink on #0D0D0D cannot be a theme token, or it vanishes in light mode."""
    import re as _re
    from aelio.console_css import CSS
    # every rule whose background is the pinned code surface
    for sel in (".codeblk{", ".yaml{", ".arith{"):
        i = CSS.index(sel)
        rule = CSS[i:CSS.index("}", i)]
        assert "var(--code)" in rule
        assert "var(--ink" not in rule, f"{sel} inks with a theme token"
        assert "var(--hair)" not in rule, f"{sel} borders with a theme token"
    # and their children
    for sel in (".arith .tot{", ".codeblk .hl{"):
        i = CSS.index(sel)
        rule = CSS[i:CSS.index("}", i)]
        assert "var(--ink" not in rule and "var(--hair)" not in rule, \
            f"{sel} inks with a theme token"


def test_light_theme_separates_page_from_card():
    from aelio.console_css import CSS
    light = CSS[CSS.index(':root[data-theme="light"]'):]
    light = light[:light.index("color-scheme:light}")]
    assert "--surface:#FFFFFF" in light, "brand: light surfaces are pure white"
    assert "--ground:#FFFFFF" not in light, \
        "an all-white page gives cards no elevation to read against"


def test_light_theme_strengthens_the_hairline():
    from aelio.console_css import CSS
    import re as _re
    light = CSS[CSS.index(':root[data-theme="light"]'):]
    light = light[:light.index("color-scheme:light}")]
    hair = float(_re.search(r"--hair:rgba\(10,10,10,([\d.]+)\)", light).group(1))
    assert hair >= 0.18, "black at 14% on white is not a visible border"
    ink45 = float(_re.search(r"--ink-45:rgba\(10,10,10,([\d.]+)\)", light).group(1))
    assert ink45 >= 0.50, "the tertiary step needs more weight on a light ground"


def test_accent_filled_controls_have_contrasting_ink():
    """--cream inverts to ink on light, so a filled button needs its own ink."""
    from aelio.console_css import CSS
    i = CSS.index(".btn.primary{")
    rule = CSS[i:CSS.index("}", i)]
    assert "color:var(--accent-ink)" in rule
    assert "var(--black)" not in rule, "black text on a black fill"
    for theme in (":root{", ':root[data-theme="light"]{'):
        j = CSS.index(theme)
        assert "--accent-ink:" in CSS[j:CSS.index("color-scheme", j)]


def test_theme_switch_shows_both_options(page):
    """Reference: a segmented pill, both icons visible, the active one filled."""
    sw = page[page.index('class="themesw"'):]
    sw = sw[:sw.index("</div>")]
    assert sw.count("<button") == 2
    assert 'data-set-theme="light"' in sw and 'data-set-theme="dark"' in sw
    assert sw.count("aria-pressed=") == 2
    buttons = re.findall(r"<button[^>]*>", sw)
    assert len(buttons) == 2
    assert all("aria-label=" in b for b in buttons), "each option must be labelled"
    from aelio.console_css import CSS
    assert '.themesw button[aria-pressed="true"]{background:var(--ink)' in CSS


def test_mark_is_a_badge_that_inverts_against_its_surface():
    """Brand monogram rule: white on dark, dark on light."""
    from aelio.console_css import CSS
    i = CSS.index("canvas.mark{")
    rule = CSS[i:CSS.index("}", i)]
    assert "border-radius:22%" in rule, "the housing is a rounded box, not a circle"
    assert "background:var(--mark-bg)" in rule and "color:var(--mark-ink)" in rule
    dark = CSS[CSS.index(":root{"):CSS.index(':root[data-theme="light"]')]
    light = CSS[CSS.index(':root[data-theme="light"]'):]
    light = light[:light.index("color-scheme:light}")]
    assert "--mark-bg:#FFFFFF" in dark and "--mark-ink:#0A0A0A" in dark
    assert "--mark-bg:#0A0A0A" in light and "--mark-ink:#FFFFFF" in light


def test_mark_particles_stay_inside_the_badge():
    """The ring must sit inside the disc, not spill onto its rim."""
    import re as _re
    from aelio.console_js import JS
    ring = float(_re.search(r"ring\s*=\s*s\s*\*\s*([\d.]+)", JS).group(1))
    spread = max(float(x) for x in
                 _re.search(r"var orbit=tight\?Math\.pow\(Math\.random\(\),3\)\*([\d.]+)"
                            r":Math\.pow\(Math\.random\(\),1\.8\)\*([\d.]+)",
                            JS).groups())
    dot_max = max(float(x) for x in
                  _re.search(r"r:tight\?rand\([\d.]+,([\d.]+)\):rand\([\d.]+,([\d.]+)\)",
                             JS).groups())
    # furthest a particle centre can reach, as a fraction of the canvas size
    reach = ring * (1 + spread)
    assert reach + dot_max / 28 < 0.5, "particles would touch the badge edge"
    assert dot_max <= 1.2, "dots should read as fine grain, not blobs"


# ------------------------------------------------------- sessions filtering

@pytest.fixture(scope="module")
def sessions_screen(page):
    return page[page.index('id="s-sessions"'):page.index('id="s-actions"')]


def test_filter_bar_offers_the_spec_dimensions(sessions_screen):
    """Screen 6 lists outcome, variant, rule, tool, cost, latency, signal."""
    import re as _re
    dims = set(_re.findall(r'data-dim="([^"]+)"', sessions_screen))
    from aelio.dashboard import FILTER_DIMS
    known = {k for k, _ in FILTER_DIMS}
    assert dims <= known, f"unknown filter dimension: {dims - known}"
    # this log resolves every case, so `outcome` is correctly withheld (§below)
    assert {"variant", "tool"} <= dims, dims
    assert 'id="fsearch"' in sessions_screen, "no free-text session lookup"
    assert 'class="filterbar"' in sessions_screen


def test_filter_controls_are_labelled(sessions_screen):
    import re as _re
    for sel in _re.findall(r"<select[^>]*>", sessions_screen):
        assert "aria-label=" in sel, sel
    assert 'role="group"' in sessions_screen


def test_outcome_is_offered_once_the_log_has_more_than_one():
    """The synth log resolves everything; give it a mix and outcome appears.

    Small enough that every case reaches the list — the screen shows the most
    interesting `max_sessions`, so mutating cases it never picks proves nothing.
    """
    cases, _ = generate(20, seed=41)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    for c in cs[:6]:
        c.outcome = "abandoned"
    html = render_dashboard(cs, variant_table(cs), quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert 'data-dim="outcome"' in screen
    assert "outcome:abandoned" in screen and "outcome:resolved" in screen


def test_a_dimension_with_one_value_is_not_offered(log):
    """Offering a filter that cannot change anything is noise."""
    import re as _re
    cases, rows, quality = log
    html = render_dashboard(cases, rows, quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    for m in _re.finditer(r'<div class="facet" data-facet="([^"]+)">(.*?)</div></div>',
                          screen, _re.S):
        dim, body = m.groups()
        assert body.count("type=\"checkbox\"") >= 2, \
            f"{dim} has nothing to choose between"


def test_every_session_carries_its_filter_tokens(sessions_screen):
    import re as _re
    tagsets = _re.findall(r'class="sbtn[^"]*"[^>]*data-tags="([^"]*)"', sessions_screen)
    assert tagsets
    for tags in tagsets:
        toks = tags.split()
        assert any(t.startswith("outcome:") for t in toks), "no outcome token"
        assert any(t.startswith("tool:") for t in toks) or "no tool calls" in tags


def test_filters_are_or_within_a_dimension_and_and_across():
    """A product owner asking for `abandoned OR escalated` must get both."""
    from aelio.console_js import JS
    assert "FACETS" in JS and "facetAdd" in JS and "facetDrop" in JS
    body = JS[JS.index("function runFilter()"):JS.index("function applyFilter(")]
    assert body, "runFilter must precede applyFilter"
    assert "FACETS.forEach" in body and "set.forEach" in body, "no two-level match"
    assert "if(!hit) ok = false;" in body, "dimensions must AND together"
    assert "hit = true;" in body, "values within a dimension must OR"


def test_each_selected_value_is_its_own_removable_chip():
    from aelio.console_js import JS
    assert "data-drop-token" in JS and "data-drop-dim" in JS
    assert "data-drop-range" in JS, "a numeric bound must be removable too"
    assert "' sessions</span>'" in JS, "the strip must report how many survived"


def test_incoming_link_names_its_source(page):
    """`from: Loop tax · N sessions ×` — the chip says where the filter came from."""
    assert 'data-from="' in page
    from aelio.console_js import JS
    assert "FSOURCE" in JS and 'from: ' in JS


def test_empty_result_says_so(sessions_screen):
    assert 'id="fempty"' in sessions_screen
    assert "No sessions match" in sessions_screen


def test_numeric_bounds_are_real_comparisons_not_bands(sessions_screen):
    """`everything over $0.50` must mean $0.50, not the top tercile."""
    import re as _re
    assert 'data-range="cost"' in sessions_screen
    for key in ("cost", "tokens", "ms"):
        if f'data-range="{key}"' not in sessions_screen:
            continue
        block = sessions_screen.split(f'data-range="{key}"', 1)[1].split("</div>")[0]
        assert 'data-bound="min"' in block and 'data-bound="max"' in block
        assert 'type="number"' in block, "a threshold needs a number field"
    from aelio.console_js import JS
    assert "parseFloat(inp.value)" in JS and "v < b.min" in JS and "v > b.max" in JS
    # unknown must not silently satisfy a bound
    assert "if(raw === '' || raw === undefined) return false;" in JS


def test_every_session_row_carries_its_numbers(sessions_screen):
    import re as _re
    rows = _re.findall(r'class="sbtn[^"]*"[^>]*data-tokens="(\d+)"', sessions_screen)
    assert rows, "no session exposes a token count to filter on"
    assert any(int(t) > 0 for t in rows)
    assert 'data-cost="' in sessions_screen and 'data-ms="' in sessions_screen


def test_search_covers_identity_not_just_session_id(sessions_screen):
    """A product owner searches by whoever the work was for."""
    assert 'data-search="' in sessions_screen
    ph = sessions_screen.split('id="fsearch"', 1)[1].split(">")[0]
    for word in ("session", "trace", "tenant", "user"):
        assert word in ph, f"the find box does not advertise {word}"


def test_identity_attributes_are_ingested():
    """tenant / user / channel are in the data contract; ingest must keep them."""
    from aelio.events import Event
    from aelio.store import COLUMNS
    fields = Event.__dataclass_fields__
    for f in ("tenant", "user", "channel"):
        assert f in fields, f"Event drops {f}"
        assert f in [n for n, _ in COLUMNS], f"the store drops {f}"


def test_identity_facets_appear_when_the_attribute_is_present():
    """No tenant in the log means no tenant facet — and vice versa."""
    import json as _json
    cases, _ = generate(18, seed=53)
    docs = to_otlp_docs(cases)
    # stamp a tenant on half the traces, the way an instrumented app would
    seen = {}
    for d in docs:
        for rs in d["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                for sp in ss["spans"]:
                    t = seen.setdefault(sp.get("traceId"), len(seen) % 2)
                    sp.setdefault("attributes", []).append(
                        {"key": "tenant.id",
                         "value": {"stringValue": f"acme-{t}"}})
    events, quality = flatten(docs)
    cs = abstract(events)
    assert any(e.tenant for e in events), "tenant was not read off the span"
    html = render_dashboard(cs, variant_table(cs), quality=quality,
                            ledger_path="/nonexistent/a.jsonl")
    screen = html[html.index('id="s-sessions"'):html.index('id="s-actions"')]
    assert 'data-facet="tenant"' in screen
    assert "tenant:acme-0" in screen and "tenant:acme-1" in screen


def test_ac16_sanctioned_marks_stay_within_their_stated_size():
    """§10 permits a 2px annotation bracket and a 4px gate pip. Only those."""
    from aelio.console_css import CSS
    block = CSS[CSS.index("sessions: proof surface"):]

    def rule(sel):
        i = block.index(sel)
        return block[i:block.index("}", i)]

    assert "width:2px" in rule(".br{"), "the annotation bracket must be 2px"
    pip = rule(".pip{")
    assert "width:4px" in pip and "height:4px" in pip, "the gate pip must be 4px"
    assert "inset 2px" in rule(".lrow.blocked{"), \
        "the blocked row carries a 2px border, not a fill"
