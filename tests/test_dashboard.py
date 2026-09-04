"""The console and the process map — 609 lines that had no coverage at all.

The dashboard renders customer-supplied strings (tool names, rule messages)
straight into HTML, so escaping is a correctness *and* safety property, not a
nicety.
"""
import re

import pytest

from aelio.constraints import load_spec
from aelio.dashboard import render_dashboard
from aelio.divergence import diverge
from aelio.events import Event, abstract, flatten
from aelio.findings import find_all
from aelio.graph import END, START, build_dfg, render_svg
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

SPEC = """
version: 1
constraints:
  - id: R-01
    type: precedence
    require: verify_eligibility
    before: issue_refund
"""


@pytest.fixture(scope="module")
def pipeline():
    spans, _ = generate(300, seed=71)
    events, quality = flatten(to_otlp_docs(spans))
    cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    return cases, rows, find_all(cases, rows), quality, diverge(load_spec(SPEC), cases)


# --------------------------------------------------------------- process map

def test_dfg_conserves_flow(pipeline):
    cases, *_ = pipeline
    g = build_dfg(cases)
    started = g.edges[(START, "lookup_order")]
    assert started == len([c for c in cases if c.path]), "every case must start"
    for node, count in g.nodes.items():
        incoming = sum(n for (a, b), n in g.edges.items() if b == node)
        assert incoming == count, f"{node}: {incoming} in vs {count} cases"


def test_dfg_records_self_loops_separately(pipeline):
    cases, *_ = pipeline
    g = build_dfg(cases)
    assert g.self_loops, "the planted retry loop must appear as a self-loop"
    assert all(a != b for (a, b) in g.edges), "self-loops are not ordinary edges"


def test_dfg_terminals_and_positions(pipeline):
    cases, *_ = pipeline
    g = build_dfg(cases)
    assert any(a == START for (a, _) in g.edges)
    assert any(b == END for (_, b) in g.edges)
    assert all(0.0 <= p <= 1.0 for p in g.positions.values())


def test_svg_is_well_formed_and_finite(pipeline):
    cases, *_ = pipeline
    svg = render_svg(build_dfg(cases))
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count("<svg") == svg.count("</svg>")
    assert "nan" not in svg.lower() and "inf" not in svg.lower()
    for x in re.findall(r'(?:x|y|cx|cy)=[\'"](-?[\d.]+)[\'"]', svg):
        assert abs(float(x)) < 100_000, "coordinate escaped the canvas"


def test_svg_degenerate_inputs():
    assert "No tool activity" in render_svg(build_dfg([]))
    one = abstract(flatten(to_otlp_docs(generate(1, seed=3)[0]))[0])
    assert render_svg(build_dfg(one)).startswith("<svg")


# ------------------------------------------------------------------- console

def test_all_six_views_render(pipeline):
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div, title="T")
    for view in ("v-overview", "v-map", "v-variants", "v-sessions",
                 "v-divergence", "v-gate"):
        assert f"id='{view}'" in html, f"missing view {view}"
    assert "<svg" in html, "the process map must be embedded"
    assert html.count("navbtn") >= 6


def test_console_numbers_match_the_pipeline(pipeline):
    """The console and the engine must not drift."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div)
    assert f"{len(cases):,}" in html
    assert f">{len(rows)}<" in html
    top = rows[0]
    assert f"<b>{top.variant_id}</b>" in html
    assert f"{top.n:,}" in html
    for rr in div.violated_rules:
        assert rr.rule.id in html


def test_console_survives_missing_inputs(pipeline):
    """No spec, no findings, no gate decisions, no quality — all optional."""
    cases, rows, _, _, _ = pipeline
    html = render_dashboard(cases, rows, [], None, None)
    assert "No constraint spec supplied" in html
    assert "No findings fired" in html
    assert "No gate decisions" in html
    assert render_dashboard([], [], [], None, None).startswith("<title>")


def test_hostile_tool_names_are_escaped():
    """Tool names come from customer traces and land in HTML. Unescaped, that
    is an injection vector as well as a rendering bug."""
    evil = '<script>alert("x")</script>'
    evs = [Event("c1", "agent_start", "agent_start", 1),
           Event("c1", "execute_tool", evil, 2, args='{"a": 1}'),
           Event("c1", "call_llm", "call_llm", 3, in_tokens=5, out_tokens=1,
                 provider="anthropic", model="claude-sonnet-5"),
           Event("c1", "agent_finish", "agent_finish", 4)]
    cases = abstract(evs)
    rows = variant_table(cases)
    html = render_dashboard(cases, rows, find_all(cases, rows), None, None)
    assert "<script>alert" not in html, "raw script tag reached the page"
    assert "&lt;script&gt;" in html, "the name should still be visible, escaped"


def test_gate_decisions_render_when_present():
    evs = [Event("g1", "agent_start", "agent_start", 1),
           Event("g1", "execute_tool", "issue_refund", 2, args='{"amount": 5}'),
           Event("g1", "gate_decision", "issue_refund", 3, verdict="block",
                 rule="R-01", message="needs verify_eligibility first"),
           Event("g1", "agent_finish", "agent_finish", 4)]
    cases = abstract(evs)
    html = render_dashboard(cases, variant_table(cases), [], None, None)
    assert "BLOCK" in html and "R-01" in html
    assert "needs verify_eligibility first" in html
    assert "constraint_violation" in html, "the block payload should be shown"


def test_session_list_prioritises_the_interesting_cases(pipeline):
    """Violations and blocks first — an operator should not have to hunt."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div)
    violating = {cid for rr in div.violated_rules for cid in rr.violations}
    assert violating, "fixture should contain violations"
    first_panel = html.split("class='slist'", 1)[1][:4000]
    assert any(cid[:18] in first_panel for cid in violating), \
        "a violating session must be near the top of the list"


def test_console_marks_sampled_data_as_estimates():
    """An operator must be able to tell a count from an estimate."""
    spans, _ = generate(40, seed=88)
    events, quality = flatten(to_otlp_docs(spans))
    for e in events:
        e.weight = 10.0
        quality.sampling.observe(10.0)
    cases = abstract(events)
    for c in cases:
        c.weight = 10.0
    rows = variant_table(cases)
    html = render_dashboard(cases, rows, find_all(cases, rows), quality, None)
    assert "sampled" in html, "sampling must be visible, not silent"
    assert "of traffic retained" in html
    assert " of ~" in html, "observed rows and population estimate both shown"


def test_console_flags_truncated_spans():
    spans, _ = generate(20, seed=89)
    events, quality = flatten(to_otlp_docs(spans))
    quality.truncated_spans, quality.dropped_fields = 3, 17
    cases = abstract(events)
    html = render_dashboard(cases, variant_table(cases), [], quality, None)
    assert "truncated" in html and "17" in html
