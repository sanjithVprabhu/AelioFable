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

def test_every_screen_renders(pipeline):
    """The console rebuild replaced six views with seven screens. Same
    property: every section a nav row promises must actually exist."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div, title="T",
                            ledger_path="/nonexistent/a.jsonl")
    for screen in ("overview", "cost", "reliability", "behaviour",
                   "policy", "sessions", "actions"):
        assert f'id="s-{screen}"' in html, f"missing screen {screen}"
        assert f'data-screen="{screen}"' in html, f"{screen} has no nav row"
    assert "<svg" in html, "the process map must be embedded"


def test_console_numbers_match_the_pipeline(pipeline):
    """The console and the engine must not drift."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div,
                            ledger_path="/nonexistent/a.jsonl")
    assert f"{len(cases):,}" in html
    top = rows[0]
    assert f"<b>{top.variant_id}</b>" in html
    for rr in div.violated_rules:
        assert rr.rule.id in html


def test_console_survives_missing_inputs(pipeline):
    """No spec, no findings, no gate decisions, no quality — all optional."""
    cases, rows, _, _, _ = pipeline
    html = render_dashboard(cases, rows, [], None, None,
                            ledger_path="/nonexistent/a.jsonl")
    assert "no quality record" in html, "a missing quality record must be said"
    assert "no spec supplied" in html or "No spec" in html
    assert render_dashboard([], [], [], None, None,
                            ledger_path="/nonexistent/a.jsonl").startswith("<title>")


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
    html = render_dashboard(cases, rows, find_all(cases, rows), None, None,
                            ledger_path="/nonexistent/a.jsonl")
    assert "<script>alert" not in html, "raw script tag reached the page"
    assert "&lt;script&gt;" in html, "the name should still be visible, escaped"


def test_gate_decisions_render_when_present():
    evs = [Event("g1", "agent_start", "agent_start", 1),
           Event("g1", "execute_tool", "issue_refund", 2, args='{"amount": 5}'),
           Event("g1", "gate_decision", "issue_refund", 3, verdict="block",
                 rule="R-01", message="needs verify_eligibility first"),
           Event("g1", "agent_finish", "agent_finish", 4)]
    cases = abstract(evs)
    html = render_dashboard(cases, variant_table(cases), [], None, None,
                            ledger_path="/nonexistent/a.jsonl")
    assert "R-01" in html
    assert "needs verify_eligibility first" in html, \
        "the block message the model received must be visible"


def test_session_list_prioritises_the_interesting_cases(pipeline):
    """Violations and blocks first — an operator should not have to hunt."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div,
                            ledger_path="/nonexistent/a.jsonl")
    violating = {cid for rr in div.violated_rules for cid in rr.violations}
    assert violating, "fixture should contain violations"
    sessions = html[html.index('id="s-sessions"'):]
    first = sessions[:6000]
    assert any(cid[:18] in first for cid in violating), \
        "a violating session must be near the top of the list"


def test_console_marks_sampled_data_as_estimates():
    """An operator must be able to tell a count from an estimate.

    The trust line used to print a literal `100% sample`, which is precisely
    the fabricated number it exists to prevent.
    """
    spans, _ = generate(40, seed=88)
    events, quality = flatten(to_otlp_docs(spans))
    for e in events:
        e.weight = 10.0
        quality.sampling.observe(10.0)
    cases = abstract(events)
    for c in cases:
        c.weight = 10.0
    rows = variant_table(cases)
    html = render_dashboard(cases, rows, find_all(cases, rows), quality, None,
                            ledger_path="/nonexistent/a.jsonl")
    assert "sampled" in html, "sampling must be visible, not silent"
    assert "of traffic retained" in html
    assert " of ~" in html, "observed rows and population estimate both shown"
    assert "100%</b> sample" not in html, "a sampled log is not a full one"


def test_unsampled_data_is_not_labelled_an_estimate(pipeline):
    """The converse: nothing in this log reports a weight, so the console
    must not imply the counts are estimates."""
    cases, rows, findings, quality, div = pipeline
    html = render_dashboard(cases, rows, findings, quality, div,
                            ledger_path="/nonexistent/a.jsonl")
    trust = html[html.index('class="trust'):]
    trust = trust[:trust.index("</div>")]
    assert "of traffic retained" not in trust
    assert " of ~" not in html, "no row should claim a population estimate"


def test_console_flags_truncated_spans():
    spans, _ = generate(20, seed=89)
    events, quality = flatten(to_otlp_docs(spans))
    quality.truncated_spans, quality.dropped_fields = 3, 17
    cases = abstract(events)
    html = render_dashboard(cases, variant_table(cases), [], quality, None,
                            ledger_path="/nonexistent/a.jsonl")
    trust = html[html.index('class="trust'):]
    trust = trust[:trust.index("</div>")]
    assert "truncated" in trust and "17" in trust, \
        "silently dropped fields belong on the trust line, not in a panel"
