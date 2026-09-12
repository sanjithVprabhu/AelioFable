"""Behaviour screen rebuild v1.0: §11's acceptance criteria, one test each.

The spec pins a fixture by its exact dollar figures. This suite regenerates its
corpus from the synth seed instead, so what is asserted is the *identity* each
figure has to satisfy — the drop sink equals the non-terminating variants, the
two screens agree on one violation — rather than a number that would drift the
moment the generator changes.
"""
import re

import pytest

from aelio import insights as ins
from aelio import ledger as ldg
from aelio import severity as sev
from aelio.constraints import load_spec
from aelio.dashboard import THIN, render_dashboard, version_health
from aelio.divergence import diverge
from aelio.events import LOOP_MARK, abstract, flatten
from aelio.metrics import summarise
from aelio.processmap import (DEFAULT_COVERAGE, build, coverage_subset,
                              hidden_outflow, pinned_nodes)
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

SPEC = """
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
"""


def _shape(events):
    """Give the generated corpus the two shapes this screen exists to name.

    The synth agent always closes its ticket and almost never skips eligibility,
    so a fixture drawn straight from it would let every assertion here pass
    vacuously. These edits produce a variant that stops at `send_reply` and one
    that refunds without verifying — the two facts §0 says the screen already
    knows and fails to assert.
    """
    by_case = {}
    for e in events:
        by_case.setdefault(e.case_id, []).append(e)

    closers = [cid for cid, evs in by_case.items()
               if any(e.kind == "execute_tool" and e.activity == "close_ticket"
                      for e in evs)]
    refunders = [cid for cid, evs in by_case.items()
                 if any(e.kind == "execute_tool" and e.activity == "issue_refund"
                        for e in evs)]

    never_close = set(closers[:10])
    skip_check = set(refunders[-2:]) - never_close

    out = []
    for e in events:
        if e.case_id in never_close:
            if e.kind == "execute_tool" and e.activity == "close_ticket":
                continue                       # the session simply stops
            if e.kind == "agent_finish":
                e.outcome = "abandoned"
        if e.case_id in skip_check:
            if e.kind == "execute_tool" and e.activity == "verify_eligibility":
                continue                       # refund with no precondition
        out.append(e)
    return out


@pytest.fixture(scope="module")
def fx():
    cases, _ = generate(120, seed=17)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(_shape(events))
    o = summarise(cs, None, quality)
    rows = variant_table(cs, terminal=o.terminal)
    d = diverge(load_spec(SPEC), cs)
    o = summarise(cs, list(d.declared), quality)
    return cs, rows, o, d, quality


@pytest.fixture(scope="module")
def band(fx):
    cs, rows, o, d, _q = fx
    base = ins.collect(cs, rows, o, d)
    return ins.behaviour(rows, cs, o, d, base, versions=[]), base


@pytest.fixture(scope="module")
def page(fx):
    cs, rows, o, d, quality = fx
    return render_dashboard(cs, rows, quality=quality, divergence=d,
                            title="Aelio console", subtitle="shop-support-agent",
                            ledger_path="/nonexistent/actions.jsonl")


def _screen(page, name):
    i = page.index(f'id="s-{name}"')
    j = page.find('<section class="screen"', i + 10)
    return page[i:j if j > 0 else len(page)]


def _text(html):
    return re.sub(r"<[^>]+>", " ", html)


# ------------------------------------------------------------------ §11.1–3

def test_ac1_a_findings_band_renders_above_the_variant_table(page):
    beh = _screen(page, "behaviour")
    assert '<div class="band">' in beh
    assert beh.index('class="band"') < beh.index("Variant table"), \
        "the verdicts come before the description"


def test_ac1_the_band_is_ranked_by_rank_score(band):
    b, _base = band
    ranks = [i.scored.rank_score for i in b]
    assert ranks == sorted(ranks, reverse=True), "§2.5 ranks by rank_score"


def test_ac1_band_cards_use_the_shared_preview_drawer(page):
    beh = _screen(page, "behaviour")
    for key in re.findall(r'data-preview="([^"]+)"', beh):
        assert f'id="dr-{key}"' in page, f"no drawer built for {key}"


def test_ac2_variant_never_terminates_names_its_variants_and_reconciles(fx, band):
    cs, rows, o, _d, _q = fx
    b, _base = band
    card = next((i for i in b if i.finding_id == "variant-never-terminates"), None)
    assert card is not None, "the headline finding must fire on this corpus"

    dead = [r for r in rows if r.terminal_activity is None]
    assert dead, "the fixture must contain a variant that never closes"
    for r in dead:
        assert r.variant_id in card.claim or any(
            e.label == r.variant_id for e in card.evidence), \
            f"{r.variant_id} never closes and is not named"

    # §8.1's identity: the sink population is exactly these variants.
    m = build(cs, rows)
    assert m.meta["n_drop"] == sum(r.n for r in dead)
    assert card.impact_count == sum(r.n for r in dead)
    assert card.impact_usd == pytest.approx(sum(r.spend for r in dead), rel=1e-6)


def test_ac3_the_same_violation_reads_identically_on_both_screens(band):
    b, base = band
    beh = next(i for i in b if i.finding_id == "variant-violates-policy")
    pol = next(i for i in base if i.drill == beh.drill)
    assert beh.scored is pol.scored, \
        "both cards must be generated from one finding record"
    assert beh.scored.severity == pol.scored.severity
    assert beh.scored.confidence_label == pol.scored.confidence_label
    assert beh.impact_usd == pol.impact_usd
    assert beh.impact_count == pol.impact_count
    rule_b = next(c.rule for c in beh.ctas if c.rule is not None)
    rule_p = next(c.rule for c in pol.ctas if c.rule is not None)
    assert rule_b is rule_p, "and they must open the same preview"


def test_ac3_the_violation_names_the_variant_that_carries_it(fx, band):
    cs, rows, _o, d, _q = fx
    b, _base = band
    beh = next(i for i in b if i.finding_id == "variant-violates-policy")
    rr = next(r for r in d.declared if r.rule.id in beh.drill)
    carriers = {r.variant_id for r in rows if set(rr.violations) & set(r.case_ids)}
    assert carriers, "someone must carry the violation"
    assert any(v in beh.title or v in _text(str(beh.evidence)) for v in carriers)


# -------------------------------------------------------------------- §11.4

def test_ac4_no_variant_row_is_action_free(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    for r in rows:
        row = beh[beh.index(f'data-variant="{r.variant_id}"'):]
        row = row[:row.index("</tr>")]
        assert "Inspect" in row, f"{r.variant_id} cannot be inspected"
        assert "Mark expected" in row or "Mark watching" in row
        assert "Forbid this path" in row


def test_ac4_signals_column_carries_every_finding_touching_a_row(page, band, fx):
    _cs, rows, _o, _d, _q = fx
    b, _base = band
    beh = _screen(page, "behaviour")
    assert "<th>Signals</th>" in beh
    for i in b:
        if i.finding_id == "variant-violates-policy":
            continue
        for vid in ins._subjects(i):
            row = beh[beh.index(f'data-variant="{vid}"'):]
            row = row[:row.index("</tr>")]
            cell = row[row.index('class="sigs"'):row.index("</td>", row.index("sigs"))]
            assert "tag" in cell, f"{vid} is in {i.finding_id} and carries no signal"


# ------------------------------------------------------------------ §11.5–8

def test_ac5_cost_per_case_renders_with_a_delta_against_the_median(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    assert "<th class=\"r\">Cost/case</th>" in beh
    top = max((r for r in rows if r.cost_per_case is not None),
              key=lambda r: r.cost_per_case)
    row = beh[beh.index(f'data-variant="{top.variant_id}"'):]
    row = row[:row.index("</tr>")]
    assert 'class="delta' in row, "the most expensive variant renders no delta"


def test_ac6_p95_renders_as_max_below_twenty_cases(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    assert "P95 / max" in beh
    for r in rows:
        row = beh[beh.index(f'data-variant="{r.variant_id}"'):]
        row = row[:row.index("</tr>")]
        if r.n < 20:
            assert ">max<" in row, \
                f"{r.variant_id} has {r.n} cases and claims a percentile"
        assert r.p95_is_real == (r.n >= 20)


def test_ac7_compositions_are_percentages_and_rates_are_counts(page, fx):
    from aelio.dashboard import METRIC_KIND, metric_is_rate
    assert METRIC_KIND["share"][0] == "composition"
    assert METRIC_KIND["spend_share"][0] == "composition"
    assert metric_is_rate("outcome_mix"), "§4.3 outcome mix is variant-denominated"

    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    one = min(rows, key=lambda r: r.n)
    row = beh[beh.index(f'data-variant="{one.variant_id}"'):]
    row = row[:row.index("</tr>")]
    mix = row[row.index('class="omix"'):]
    mix = _text(mix[:mix.index("</span>")])
    assert "%" not in mix, "a variant-denominated rate must render as counts"
    assert "%" in row, "and the corpus compositions must still be percentages"


def test_ac8_no_numeric_cell_can_wrap(page):
    from aelio.console_css import CSS
    assert THIN == " ", "grouping must use a non-breaking thin space"
    rule = CSS[CSS.index(".vtable .num"):]
    rule = rule[:rule.index("}")]
    assert "white-space:nowrap" in rule and "tabular-nums" in rule


# ----------------------------------------------------------------- §11.9–15

def test_ac9_every_path_chip_navigates_to_sessions(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    r = rows[0]
    cell = beh[beh.index(f'data-variant="{r.variant_id}"'):]
    cell = cell[:cell.index("</tr>")]
    chips = re.findall(r'<button class="chip step[^"]*"([^>]+)>', cell)
    assert len(chips) == len(r.path), "every activity is a control"
    for c in chips:
        assert 'data-goto="sessions"' in c and "data-filter=" in c
        assert "data-step=" in c and "aria-label=" in c


def test_ac10_conservation_runs_on_the_unfiltered_edge_set(fx):
    cs, rows, _o, d, _q = fx
    m = build(cs, rows, d)
    vis = coverage_subset(m, DEFAULT_COVERAGE)
    gaps = hidden_outflow(m, vis)
    assert gaps, "at 80% coverage some node must be losing outflow"
    for nid, shown, total in gaps:
        node = next(n for n in m.nodes if n.id == nid)
        # The integrity warning is about the full graph, never the filter.
        assert node.balanced or any(nid in w for w in m.warnings)
        assert shown < total


def test_ac10_a_node_with_hidden_outflow_says_so(page):
    beh = _screen(page, "behaviour")
    assert re.search(r"\d+ cases · \d+ shown", _text(beh)) or "shown</" in beh, \
        "a node hiding outflow must state its own coverage"
    assert "through hidden edges" in _text(beh), "and the header must total it"


def test_ac11_a_finding_can_never_be_hidden_by_the_coverage_slider(fx, band):
    cs, rows, _o, d, _q = fx
    b, base = band
    m = build(cs, rows, d, base + b)
    pin = pinned_nodes(m)
    assert pin, "the fixture has findings, so something must be pinned"
    for pct in (50, 60, 80):
        vis = coverage_subset(m, pct, pin)
        for nid in pin:
            assert any(e.id in vis and nid in (e.source, e.target)
                       for e in m.edges if not e.is_self_loop), \
                f"{nid} carries a finding and vanished at {pct}% coverage"


def test_ac11_the_header_counts_pinned_edges_separately(page):
    beh = _screen(page, "behaviour")
    bar = beh[beh.index('class="pm-bar"'):]
    bar = _text(bar[:bar.index("</div>")])
    assert "edges shown" in bar
    assert "below threshold" in bar and "pinned by findings" in bar


def test_ac12_synthetic_nodes_render_no_token_figure(fx, band):
    from aelio.processmap import layout, render_svg
    cs, rows, _o, d, _q = fx
    b, base = band
    m = build(cs, rows, d, base + b)
    vis = coverage_subset(m, 100)
    layout(m, vis)
    svg = render_svg(m, vis, "g", m.meta.get("cold"))
    synthetic = [n for n in m.nodes if n.kind in ("start", "end", "drop_sink")]
    assert any(n.kind == "drop_sink" for n in synthetic), "the fixture must drop cases"
    for n in synthetic:
        if f'data-id="{n.id}"' not in svg:
            continue
        group = svg[svg.index(f'data-id="{n.id}"'):]
        group = group[:group.index("</g>")]
        assert "med tok" not in group, \
            f"{n.activity} is synthetic and consumes no tokens"
    assert not re.search(r"(?<![\d\u202f])0 med tok", _text(svg)), \
        "§5.3: 0 is not a measurement anywhere on this map"


def test_ac13_the_drop_sink_carries_the_finding_cta(page):
    beh = _screen(page, "behaviour")
    assert 'class="pm-cta"' in beh, "the sink must be able to act"
    cta = beh[beh.index('class="pm-cta"'):]
    key = re.search(r'data-preview="([^"]+)"', cta).group(1)
    assert f'id="dr-{key}"' in page, "and it opens the real preview drawer"


def test_ac14_the_map_carries_a_legend(page):
    beh = _screen(page, "behaviour")
    key = _text(beh[beh.index('class="pm-key"'):])
    key = key[:400]
    assert "modal path" in key and "finding" in key and "outcome mix" in key
    assert "most frequent, not the most expensive" in key, \
        "§5.4: say which ranking the map is showing"


def test_ac15_no_coordinate_readout_or_debug_overlay_ships(page):
    from aelio.processmap_js import PM_JS
    assert 'class="pm-pos"' not in page
    assert "pm-pos" not in PM_JS
    assert not re.search(r"x -?\d+ +y -?\d+", _text(page))


# ---------------------------------------------------------------- §11.16–20

def test_ac16_version_diff_distinguishes_absent_from_singular(fx):
    cs, rows, _o, d, quality = fx
    absent = render_dashboard(cs, rows, quality=quality, divergence=d,
                              ledger_path="/nonexistent/a.jsonl")
    beh = _text(_screen(absent, "behaviour"))
    assert "not receiving" in beh and "cannot be backfilled" in beh
    assert "Set up version tracking" in beh

    for c in cs:
        for e in c.events:
            e.version, e.prompt_version = "2.3.1", "v14"
    try:
        one = render_dashboard(cs, rows, quality=quality, divergence=d,
                               ledger_path="/nonexistent/a.jsonl")
        beh1 = _text(_screen(one, "behaviour"))
        assert "One version in this window" in beh1 and "svc 2.3.1" in beh1
        assert "Widen to 30d" in beh1
        assert "not receiving" not in beh1
    finally:
        for c in cs:
            for e in c.events:
                e.version, e.prompt_version = None, None


def test_ac17_absent_version_attributes_warn_on_the_trust_line(page, fx):
    cs, _rows, _o, _d, _q = fx
    assert version_health(cs)["attributes_present"] is False
    trust = page[page.index('class="trust'):]
    trust = _text(trust[:trust.index("</div>")])
    assert "no prompt_version" in trust, \
        "§6.2: the one attribute that cannot be backfilled warns everywhere"


def test_ac18_nav_badges_count_open_findings_only(page, band):
    b, base = band
    nav = page[page.index('<nav class="rail"'):page.index('class="railfoot"')]
    got = {}
    for m in re.finditer(r'data-screen="(\w+)".*?</span>(?:<span class="n [^"]*"'
                         r'[^>]*>(\d+)</span>)?</button>', nav, re.S):
        got[m.group(1)] = int(m.group(2)) if m.group(2) else 0
    assert got["behaviour"] == len([i for i in b if not i.suppressed]), \
        "the badge is open findings, not variants"
    assert got["sessions"] == 0, "a session count is not a finding count"
    assert 'class="n ' not in nav.split('data-screen="sessions"')[1].split("</button>")[0], \
        "§7: zero renders nothing at all"


def test_ac18_badge_hue_follows_the_highest_open_severity(page, band):
    b, base = band
    nav = page[page.index('<nav class="rail"'):page.index('class="railfoot"')]
    seg = nav.split('data-screen="behaviour"')[1].split("</button>")[0]
    worst = max((i.scored.severity for i in b if not i.suppressed),
                key=lambda s: sev.SEVERITIES[::-1].index(s))
    want = {"HIGH": "h-bad", "MEDIUM": "h-warn"}.get(worst, "h-dim")
    assert want in seg


def test_ac19_triage_persists_and_expected_suppresses_the_finding(tmp_path, fx):
    cs, rows, o, d, _q = fx
    base = ins.collect(cs, rows, o, d)
    b0 = ins.behaviour(rows, cs, o, d, base, versions=[])
    card = next(i for i in b0 if i.finding_id == "variant-never-terminates")
    vid = next(iter(ins._subjects(card)))

    path = tmp_path / "actions.jsonl"
    ldg.append(str(path), ldg.Entry(
        id="t1", applied_at=1.0, actor="dana", action_class="D",
        action_type="triage", target=vid, mode="expected",
        reason="customers self-serve after the reply"))
    state = ldg.triage_states(ldg.load(str(path)))
    assert state[vid].state == "expected"
    assert state[vid].actor == "dana" and state[vid].reason

    b1 = ins.behaviour(rows, cs, o, d, base, versions=[], triage=state)
    still = [i for i in b1 if i.finding_id == "variant-never-terminates"]
    assert not still or ins._subjects(still[0]) - {vid}, \
        "a blessed variant must stop carrying its own behavioural finding"


def test_ac19_triage_can_never_silence_a_policy_violation(fx):
    cs, rows, o, d, _q = fx
    base = ins.collect(cs, rows, o, d)
    b0 = ins.behaviour(rows, cs, o, d, base, versions=[])
    viol = next(i for i in b0 if i.finding_id == "variant-violates-policy")
    blessed = {v: ldg.VariantTriage(v, "expected", "fine", "dana", 1.0)
               for v in ins._subjects(viol)}
    b1 = ins.behaviour(rows, cs, o, d, base, versions=[], triage=blessed)
    assert any(i.finding_id == "variant-violates-policy" for i in b1), \
        "a declared rule is unbroken on Policy, not by blessing the path"


def test_ac20_the_fixture_reconciliation_identities_hold(fx):
    cs, rows, _o, d, _q = fx
    m = build(cs, rows, d)

    assert sum(r.n for r in rows) == len(cs), "every case sits in exactly one variant"
    terminal = {r.terminal_activity for r in rows} - {None}
    for t in terminal:
        node = next(n for n in m.nodes if n.id == t)
        reach = sum(r.n for r in rows if r.terminal_activity == t)
        assert node.terminal_here == reach, f"{t} node count must equal its variants"

    dead = [r for r in rows if r.terminal_activity is None]
    assert m.meta["n_drop"] == sum(r.n for r in dead)
    assert m.meta["n_end"] + m.meta["n_drop"] == len(cs)

    rr = next(r for r in d.declared if r.rule.id == "R-01")
    applicable = sum(r.n for r in rows
                     if "issue_refund" in [a.removesuffix(LOOP_MARK) for a in r.path])
    assert rr.applicable == applicable, "R-01 applies exactly where issue_refund runs"

    priced = [r.spend for r in rows if r.spend_known]
    if len(priced) == len(rows):
        assert sum(priced) == pytest.approx(sum(c.cost or 0 for c in cs), rel=1e-9)
        assert sum(r.spend_share for r in rows) == pytest.approx(1.0, rel=1e-9)


# ------------------------------------------------------------- §4.5, §9, §10

def test_sort_control_offers_the_five_orders_and_keeps_the_disclosure_honest(page):
    from aelio.dashboard import VARIANT_SORTS
    beh = _screen(page, "behaviour")
    head = beh[beh.index('id="vcard"'):beh.index("<tbody>")]
    assert {k for k, _l, _d in VARIANT_SORTS} == {
        "spend", "cpc", "cases", "fail", "signals"}
    for k, label, disclosure in VARIANT_SORTS:
        assert f'value="{k}"' in head, f"{k} is not offered"
        assert disclosure in head, f"{k} ships no disclosure for the header"
    assert 'class="sub vdisc">ranked by attributed spend' in head, \
        "spend is the default and the header must say so"


def test_every_row_carries_the_keys_the_sort_needs(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    for r in rows:
        row = beh[beh.index(f'data-variant="{r.variant_id}"'):]
        row = row[:row.index(">")]
        for k in ("k-spend", "k-cpc", "k-cases", "k-fail", "k-signals", "pin"):
            assert f"data-{k}=" in row, f"{r.variant_id} cannot be sorted by {k}"


def test_one_variant_is_a_data_quality_prompt_not_an_empty_state(fx):
    cs, _rows, _o, d, quality = fx
    one = [c for c in cs if c.path == cs[0].path]
    html = render_dashboard(one, variant_table(one), quality=quality, divergence=d,
                            ledger_path="/nonexistent/a.jsonl")
    beh = _text(_screen(html, "behaviour"))
    assert "Every case followed the same path" in beh
    assert "distinct case ids" in beh, "§9: name the likely cause"


def test_all_reviewed_reads_neutrally_and_names_the_states(tmp_path, fx):
    cs, rows, _o, d, quality = fx
    path = tmp_path / "a.jsonl"
    for n, r in enumerate(rows):
        ldg.append(str(path), ldg.Entry(
            id=f"t{n}", applied_at=float(n), actor="dana", action_class="D",
            action_type="triage", target=r.variant_id,
            mode="forbidden" if n == 0 else "expected", reason="reviewed"))
    html = render_dashboard(cs, rows, quality=quality, divergence=d,
                            ledger_path=str(path))
    prog = _text(re.search(r'class="sub prog">(.*?)</span>',
                           html, re.S).group(1))
    assert prog.startswith(f"{len(rows)} of {len(rows)} variants reviewed")
    assert "expected" in prog and "forbidden" in prog
    assert "view the log" in prog
    assert "!" not in prog and "Great" not in prog, "§9: neutral, not celebratory"


def test_outcome_bar_speaks_its_counts_and_never_colour_alone(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    r = next(r for r in rows if r.outcome_mix)
    row = beh[beh.index(f'data-variant="{r.variant_id}"'):]
    row = row[:row.index("</tr>")]
    bar = row[row.index('class="obar"'):]
    assert 'role="img"' in bar and "aria-label=" in bar
    label = re.search(r'aria-label="([^"]+)"', bar).group(1)
    for k, n in r.outcome_mix.items():
        assert f"{n} {k}" in label
        assert f"{n} {k}" in _text(row), "the counts render as text too"


def test_signals_are_text_not_a_bare_dot(page, fx):
    _cs, rows, _o, _d, _q = fx
    beh = _screen(page, "behaviour")
    for r in rows:
        row = beh[beh.index(f'data-variant="{r.variant_id}"'):]
        row = row[:row.index("</tr>")]
        cell = row[row.index('class="sigs"'):row.index("</td>", row.index("sigs"))]
        for tag in re.findall(r'<span class="tag [^"]+"[^>]*>(.*?)</span>', cell):
            assert re.sub(r"<[^>]+>", "", tag).strip(), "a bare dot says nothing"
        for t in re.findall(r'<span class="tag [^"]+" title="([^"]*)"', cell):
            assert t, "every signal explains itself on hover"


def test_the_coverage_slider_states_what_it_is_showing(page):
    beh = _screen(page, "behaviour")
    slider = beh[beh.index('class="pm-cov"'):]
    slider = slider[:slider.index("</label>")]
    assert 'type="range"' in slider, "a real input, not a bespoke control"
    assert "aria-valuetext=" in slider and "edges shown" in slider


def test_the_screen_is_read_only_below_seven_hundred_pixels():
    from aelio.console_css import CSS
    block = CSS[CSS.index("@media (max-width:700px)"):]
    block = block[:block.index("\n}")]
    assert "Change enforcement on desktop" in block
    assert "pm-canvas" in block and "#pm-table" in block, \
        "§10: the map becomes View as table at this width"


def test_new_variant_fires_only_once_two_versions_exist(fx):
    """§2.4 — the payoff for `aelio.prompt_version`, homeless until now."""
    cs, rows, o, d, _q = fx
    base = ins.collect(cs, rows, o, d)
    assert ins.new_variant(rows, cs, o, []) is None, "one version cannot diff"
    assert ins.new_variant(rows, cs, o, ["2.0"]) is None

    rare = min(rows, key=lambda r: r.n)
    fresh = set(rare.case_ids)
    for c in cs:
        v = "2.0" if c.case_id in fresh else "1.0"
        for e in c.events:
            e.version = v
    try:
        card = ins.new_variant(rows, cs, o, ["2.0", "1.0"])
        assert card is not None, "a path only the new version walks is a finding"
        assert rare.variant_id in card.title
        assert card.impact_count == rare.n
        assert "2.0" in card.claim and "1.0" in card.claim, \
            "name both sides of the comparison"
        band = ins.behaviour(rows, cs, o, d, base, versions=["2.0", "1.0"])
        assert any(i.finding_id == "new-variant" for i in band)
    finally:
        for c in cs:
            for e in c.events:
                e.version = None


def test_a_collapsed_path_hides_its_own_connectors(fx):
    """§4.4 — a collapsed middle must not leave a run of bare arrows."""
    from aelio.dashboard import PATH_CAP, path_chips
    long_path = tuple(f"step_{i}" for i in range(PATH_CAP + 3))
    html = path_chips(long_path, "V1", {})
    assert 'class="chip more"' in html
    visible = re.sub(r'<(span|button) class="[^"]*folded"[^>]*>.*?</\1>', "", html)
    assert "&rarr;</span><span class=\"arrow\"" not in visible, \
        "two arrows in a row means a chip vanished without its connector"
    assert visible.count("chip step") == PATH_CAP - 1, \
        "the head and the tail of the path stay visible"
