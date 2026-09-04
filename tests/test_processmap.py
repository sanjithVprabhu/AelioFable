"""Process map rebuild: §12's acceptance criteria, one test each.

The old renderer's defects were diagnosed from a shipped screenshot, so these
tests assert against the same things a reader would check by eye.
"""
import re

import pytest

from aelio.constraints import load_spec
from aelio.divergence import diverge
from aelio.events import abstract, flatten
from aelio.processmap import (COVERAGE_STEPS, DEFAULT_COVERAGE, DROP, END, PORT_GAP,
                              START, build, coverage_subset, edge_class, layout,
                              render_panel, render_svg, tooltip_data)
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

SPEC = """
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
  - id: R-02
    type: prohibition
    never: verify_eligibility
    after: resolve_issue
"""


@pytest.fixture(scope="module")
def fx():
    cases, _ = generate(120, seed=17)
    events, quality = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    rows = variant_table(cs)
    d = diverge(load_spec(SPEC), cs)
    m = build(cs, rows, d)
    vis = coverage_subset(m, DEFAULT_COVERAGE)
    layout(m, vis)
    return cs, rows, d, m, vis


@pytest.fixture(scope="module")
def panel(fx):
    cs, rows, d, _m, _vis = fx
    return render_panel(cs, rows, d)


def _segments(points):
    return list(zip(points, points[1:]))


# ------------------------------------------------------------------ §12.1–4

def test_ac1_no_edge_is_a_free_bezier(fx):
    """Every routed edge is an orthogonal polyline from the layout engine."""
    _cs, _rows, _d, m, vis = fx
    routed = [e for e in m.edges if e.points and not e.is_self_loop]
    assert routed
    for e in routed:
        for a, b in _segments(e.points):
            assert abs(a[0] - b[0]) < 0.01 or abs(a[1] - b[1]) < 0.01, \
                f"{e.id} has a diagonal segment {a}->{b}"


def test_ac1_rendered_paths_use_only_orthogonal_commands(fx):
    """Corners are quarter-arcs (Q); nothing else curves."""
    _cs, _rows, _d, m, vis = fx
    svg = render_svg(m, vis, "g", False)
    for d in re.findall(r'<path class="line" d="([^"]+)"', svg):
        assert not re.search(r"[CST]", d), f"bezier command in {d[:60]}"


def test_ac2_no_edge_exceeds_four_pixels(fx):
    _cs, _rows, _d, m, vis = fx
    svg = render_svg(m, vis, "g", False)
    widths = [float(w) for w in re.findall(r"--sw:([\d.]+)px", svg)]
    assert widths
    assert max(widths) <= 4.0, f"widest stroke {max(widths)}px"
    assert min(widths) >= 1.0


def test_ac3_no_two_edges_share_an_entry_point(fx):
    """One port per edge, at least PORT_GAP apart."""
    _cs, _rows, _d, m, _vis = fx
    ins, outs = {}, {}
    for e in m.edges:
        if not e.points or e.is_self_loop or e.is_back_edge:
            continue
        outs.setdefault(e.source, []).append(round(e.points[0][1], 2))
        ins.setdefault(e.target, []).append(round(e.points[-1][1], 2))
    for side in (ins, outs):
        for node, ys in side.items():
            assert len(set(ys)) == len(ys), f"{node} has two edges at the same point"
            ys = sorted(ys)
            for a, b in zip(ys, ys[1:]):
                assert b - a >= PORT_GAP - 0.01, f"{node} ports {a},{b} too close"


def test_ac4_at_most_three_labels_visible_at_rest(fx):
    _cs, _rows, _d, m, vis = fx
    svg = render_svg(m, vis, "g", False)
    assert svg.count("lbl-top") <= 3
    # every edge still carries a label, hidden until hover
    assert svg.count('class="elabel"') >= svg.count("lbl-top")


def test_start_and_end_edges_do_not_spend_the_label_budget(fx):
    """§8: the total-cases count belongs in the header, not on the marker."""
    _cs, _rows, _d, m, vis = fx
    svg = render_svg(m, vis, "g", False)
    for g in re.findall(r'<g class="pm-edge [^>]*data-src="([^"]*)"[^>]*>', svg):
        pass
    for m_ in re.finditer(r'<g class="pm-edge ([^"]*)"[^>]*data-src="([^"]*)"'
                          r'[^>]*data-tgt="([^"]*)"', svg):
        cls, src, tgt = m_.groups()
        if src == START or tgt in (END, DROP):
            assert "lbl-top" not in cls


# ------------------------------------------------------------------ §12.5–8

def test_ac5_hover_dims_non_adjacent_elements(panel):
    from aelio.console_css import CSS
    assert re.search(r"\.pm\.hov \.pm-node\.dim[^}]*opacity:\.10", CSS)
    assert re.search(r"\.pm\.hov \.pm-edge\.adj \.elabel[^}]*opacity:1", CSS)
    from aelio.processmap_js import PM_JS
    assert "classList.add('dim')" in PM_JS and "classList.add('adj')" in PM_JS


def test_ac6_edge_tooltips_carry_both_shares(fx):
    """The three percentages are the point of hovering an edge."""
    _cs, _rows, _d, m, _vis = fx
    td = tooltip_data(m)
    for eid, d in td["edges"].items():
        if d["self"]:
            continue
        assert d["sout"] is not None, f"{eid} has no share of source outbound"
        assert d["tin"] is not None, f"{eid} has no share of target inbound"
        assert 0 < d["sout"] <= 1 and 0 < d["tin"] <= 1
    from aelio.processmap_js import PM_JS
    assert "of everything leaving" in PM_JS and "of everything entering" in PM_JS


def test_ac7_every_node_shows_name_cases_and_spend(fx):
    _cs, _rows, _d, m, vis = fx
    svg = render_svg(m, vis, "g", False)
    for g in re.findall(r'<g class="pm-node n-act"[^>]*>.*?</g>', svg, re.S):
        assert 'class="nname"' in g
        assert re.search(r'class="nsub"[^>]*>\d+ cases', g), g[:160]
        assert re.search(r'class="ncost"[^>]*>(\$|unknown)', g), g[:160]


def test_ac8_self_loops_stay_on_their_own_node(fx):
    """§1.6: the old render read as an edge to a different node."""
    _cs, _rows, _d, m, _vis = fx
    loops = [e for e in m.edges if e.is_self_loop]
    assert loops, "this log has retry loops"
    for e in loops:
        assert e.source == e.target
    full = {e.id for e in m.edges}
    layout(m, full)
    svg = render_svg(m, full, "g", False)
    by_id = {n.id: n for n in m.nodes}
    for g in re.findall(r'<g class="pm-edge e-self"[^>]*data-id="([^"]+)"[^>]*>'
                        r'(.*?)</g>', svg, re.S):
        eid, body = g
        node = by_id[eid.split("~self")[0]]
        xs = [float(x) for x in re.findall(r"[ML] ([\d.]+) ", body)]
        xs += [float(x) for x in re.findall(r"C ([\d.]+) ", body)]
        assert xs, "self-loop drew nothing"
        assert min(xs) >= node.x - 4 and max(xs) <= node.x + node.w + 4, \
            "a self-loop must not extend toward a neighbour"


# ----------------------------------------------------------------- §12.9–12

def test_ac9_drop_sink_exists_and_terminals_reconcile():
    """§1.7's arithmetic gap becomes a node you can click."""
    cases, _ = generate(60, seed=23)
    events, _q = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    # force some cases to end without a terminal activity
    for c in cs[:9]:
        c.outcome = "abandoned"
    m = build(cs, variant_table(cs))
    total = m.meta["total_cases"]
    assert m.meta["n_end"] + m.meta["n_drop"] == total, "terminal paths must reconcile"
    if m.meta["n_drop"]:
        sink = [n for n in m.nodes if n.kind == "drop_sink"]
        assert len(sink) == 1
        assert sink[0].n_cases == m.meta["n_drop"]
        assert any(e.is_drop for e in m.edges)


def test_ac10_flow_conservation_failures_are_surfaced(fx):
    _cs, _rows, _d, m, _vis = fx
    for n in m.nodes:
        if n.kind != "activity":
            continue
        assert n.balanced == (n.inflow == n.outflow)
    # and the renderer shows it rather than swallowing it
    svg = render_svg(m, {e.id for e in m.edges}, "g", False)
    unbalanced = [n for n in m.nodes if n.kind == "activity" and not n.balanced]
    if unbalanced:
        assert 'class="unbal"' in svg
        assert m.warnings


def test_ac11_coverage_defaults_to_eighty_and_names_the_hidden(panel):
    assert DEFAULT_COVERAGE == 80
    assert "covering <b>80%</b> of cases" in panel
    assert re.search(r"\d+ of \d+ edges shown", panel)
    assert "below threshold" in panel or "of 0 edges" in panel


def test_coverage_subset_is_monotonic(fx):
    _cs, _rows, _d, m, _vis = fx
    sizes = [len(coverage_subset(m, p)) for p in COVERAGE_STEPS]
    assert sizes == sorted(sizes), "more coverage must never mean fewer edges"
    assert len(coverage_subset(m, 100)) == len(m.edges)


def test_ac12_nodes_and_edges_navigate_to_filtered_sessions(panel):
    from aelio.processmap_js import PM_JS
    assert 'data-goto="sessions"' in PM_JS
    assert 'data-filter="activity:' in PM_JS
    assert 'data-filter="edge:' in PM_JS


# ---------------------------------------------------------------- §12.13–15

def test_ac13_status_hue_never_fills_a_node(fx):
    from aelio.console_css import CSS
    block = CSS[CSS.index("process map (rebuilt)"):]
    for m_ in re.finditer(r"fill:var\(--(bad|warn|ok)\)", block):
        rule = block[:m_.start()].rsplit("{", 1)[0].rsplit("}", 1)[-1]
        assert any(k in rule for k in (".pip", ".o-", ".unbal", ".nname", ".loopn",
                                       ".accent")), \
            f"status fill on a surface: {rule.strip()[:70]}"
    # the node box is always the neutral card surface, and follows the theme
    assert ".pm-node .box{fill:var(--surface)" in block
    assert "var(--near-black)" not in block, \
        "process map surfaces must use theme tokens, not raw palette constants"


def test_ac14_table_view_is_complete(fx, panel):
    _cs, _rows, _d, m, _vis = fx
    assert 'id="pm-table"' in panel
    table = panel[panel.index('id="pm-table"'):]
    for n in m.nodes:
        if n.kind == "activity":
            assert n.activity in table, f"{n.activity} missing from the table view"
    assert "Of source out" in table and "Of target in" in table


def test_ac15_cold_start_shows_no_percentage():
    cases, _ = generate(11, seed=29)
    events, _q = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    m = build(cs, variant_table(cs))
    assert m.meta["cold"] is True
    vis = coverage_subset(m, DEFAULT_COVERAGE)
    layout(m, vis)
    svg = render_svg(m, vis, "g", True)
    assert "%" not in svg, "no percentage may render below 30 cases"
    td = tooltip_data(m)
    for d in list(td["nodes"].values()) + list(td["edges"].values()):
        for k in ("share", "sout", "tin", "all", "fail", "spend_share"):
            assert d.get(k) is None, f"{k} leaked a rate at cold start"


# --------------------------------------------------------------- regressions

def test_modal_path_is_marked_and_rendered_in_cream(fx):
    _cs, _rows, _d, m, vis = fx
    modal = [e for e in m.edges if e.is_modal_path]
    assert modal, "the modal path is the reader's anchor"
    assert all(edge_class(e) in ("e-modal", "e-viol", "e-drop") for e in modal)
    svg = render_svg(m, vis, "g", False)
    assert "e-modal" in svg


def test_violation_edges_are_attributed_by_case_not_by_name(fx):
    """An edge is only red if the violating cases actually traverse it."""
    _cs, _rows, _d, m, _vis = fx
    viol = [e for e in m.edges if e.violation_n]
    total_edges = len([e for e in m.edges if not e.is_self_loop])
    assert len(viol) < total_edges / 2, "violation paint is too broad"


def test_panel_renders_without_a_spec_or_variants():
    cases, _ = generate(40, seed=31)
    events, _q = flatten(to_otlp_docs(cases))
    cs = abstract(events)
    html = render_panel(cs)
    assert 'class="card pm"' in html and "pm-data" in html


def test_empty_log_degrades_honestly():
    html = render_panel([])
    assert "No tool activity to draw" in html


# ------------------------------------------------- navigation and theming

def test_navigation_controls_are_present(panel):
    """Zoom in/out, a level readout that resets, fit, expand, and a minimap."""
    for hook in ('data-pmzoom="in"', 'data-pmzoom="out"', 'data-pmzoom="reset"',
                 "data-pmfit", "data-pmexpand"):
        assert hook in panel, f"missing navigation control {hook}"
    assert 'class="pm-minimap"' in panel and 'class="pm-mini-view"' in panel, \
        "the minimap is the position monitor"
    assert 'class="pm-pos"' not in panel, \
        "Behaviour spec 5.5: the x/y coordinate readout is debug output"


def test_navigation_controls_are_labelled(panel):
    import re as _re
    cluster = panel[panel.index('class="pm-nav"'):panel.index('class="pm-minimap"')]
    for btn in _re.findall(r"<button[^>]*>", cluster):
        assert "aria-label=" in btn, f"unlabelled control: {btn[:70]}"
    assert 'role="group"' in cluster


def test_zoom_is_bounded_and_reports_its_level():
    from aelio.processmap_js import PM_JS
    assert "ZMIN = 0.4" in PM_JS and "ZMAX = 2.5" in PM_JS
    assert "zi.disabled" in PM_JS and "zo.disabled" in PM_JS, \
        "the zoom buttons must disable at the limits"
    assert "pm-level" in PM_JS and "Math.round(z*100)" in PM_JS
    assert "paintMini" in PM_JS, "the minimap must track the viewport"
    assert "pm-pos" not in PM_JS, "no coordinate readout ships"


def test_keyboard_navigation_is_wired():
    from aelio.processmap_js import PM_JS
    for key in ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"):
        assert key in PM_JS
    assert "'0'" in PM_JS and "'+'" in PM_JS and "'-'" in PM_JS


def test_canvas_is_generously_sized_and_expandable():
    from aelio.console_css import CSS
    assert "clamp(380px,54vh,620px)" in CSS, "the resting canvas must be large"
    assert ".pm.expanded .pm-svg" in CSS
    from aelio.processmap_js import PM_JS
    assert "classList.contains('expanded')" in PM_JS


def test_process_map_surfaces_follow_the_theme():
    """Light mode is unusable if the map paints raw dark constants."""
    from aelio.console_css import CSS
    block = CSS[CSS.index("process map (rebuilt)"):]
    for bad in ("var(--near-black)", "var(--black)"):
        assert bad not in block, f"{bad} in the map defeats light mode"
