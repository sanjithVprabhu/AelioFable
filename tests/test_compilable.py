"""A path shortlist must not silently promote unsafe or unpriced work."""
import json
import math
import io
import sys

from aelio.cli import main
from aelio.compilable import opportunities, report
from aelio.constraints import Rule, RuleResult
from aelio.divergence import DivergenceReport
from aelio.events import Case
from aelio.report import render
from aelio.synth import generate, write_otlp
from aelio.variants import variant_table


def cases(n=20, *, cost=0.1, outcome="resolved", weight=2.0):
    return [Case(f"trace-{i}", ("verify", "close"), ("verify", "close"),
                 cost=cost, llm_steps=2, outcome=outcome, weight=weight)
            for i in range(n)]


def clean_divergence():
    return DivergenceReport(declared=[RuleResult(Rule("R1", "precedence",
                                                    {"require": "verify", "before": "close"}),
                                                  applicable=20)])


def test_weighted_upper_bound_is_evidence_not_net_savings():
    cs = cases()
    paths = opportunities(cs, variant_table(cs), clean_divergence())
    assert len(paths) == 1
    p = paths[0]
    assert p.status == "review"
    assert p.estimated_population == 40
    assert math.isclose(p.gross_model_spend_upper_bound_usd, 4.0)
    assert p.example_case_ids == [f"trace-{i}" for i in range(5)]
    doc = report(cs, variant_table(cs), clean_divergence())
    assert "not a savings forecast" in doc["savings_note"]
    assert "No listed path is verified" in doc["safety_note"]


def test_unknown_price_and_missing_outcomes_block_review():
    cs = cases()
    cs[0].cost = None
    cs[1].outcome = None
    p = opportunities(cs, variant_table(cs), clean_divergence())[0]
    assert p.status == "needs_evidence"
    assert p.gross_model_spend_upper_bound_usd is None
    assert "model pricing incomplete" in p.blockers
    assert "missing explicit outcomes" in p.blockers


def test_declared_rule_violation_or_missing_spec_blocks_review():
    cs = cases()
    rr = RuleResult(Rule("R1", "precedence", {"require": "verify", "before": "close"}),
                    applicable=20, violations=["trace-0"])
    p = opportunities(cs, variant_table(cs), DivergenceReport(declared=[rr]))[0]
    assert p.rule_violations == ["R1"]
    assert "declared rule violations" in p.blockers
    assert "no rule file supplied" in opportunities(cs, variant_table(cs))[0].blockers


def test_repeated_path_or_unresolved_cases_block_review():
    cs = cases()
    cs[0].raw_path = ("verify", "verify", "close")
    cs[0].repeats = 1
    cs[1].outcome = "abandoned"
    cs[2].outcome = "abandoned"
    p = opportunities(cs, variant_table(cs), clean_divergence())[0]
    assert "step order or repeat count varies" in p.blockers
    assert "sampling-weighted resolved rate below 95%" in p.blockers


def test_sampling_weight_prevents_a_dominant_failed_run_from_looking_safe():
    cs = cases()
    cs[0].weight = 100
    cs[0].outcome = "abandoned"
    p = opportunities(cs, variant_table(cs), clean_divergence())[0]
    assert p.resolved_runs == 19
    assert p.estimated_resolved_population == 38
    assert "sampling-weighted resolved rate below 95%" in p.blockers


def test_cli_writes_compilation_opportunities_on_cp1252_console(tmp_path, monkeypatch):
    traces = tmp_path / "traces"
    generated, _ = generate(40, seed=42)
    write_otlp(generated, str(traces))
    out = tmp_path / "opportunities.json"
    page = tmp_path / "report.html"
    console_bytes = io.BytesIO()
    console = io.TextIOWrapper(console_bytes, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)
    assert main(["analyze", str(traces), "--opportunities", str(out),
                 "--report", str(page)]) == 0
    console.flush()
    assert b"compilation opportunities" in console_bytes.getvalue()
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["kind"] == "compilation_opportunities"
    assert doc["paths"]
    assert all("no rule file supplied" in p["blockers"] for p in doc["paths"])
    assert "Compilation opportunities" in page.read_text(encoding="utf-8")


def test_static_report_shows_evidence_shortlist_without_approving_it():
    cs = cases()
    cs[0].path = ("<script>",)
    cs[0].raw_path = ("<script>",)
    rows = variant_table(cs)
    html = render(cs, rows, [], opportunities=report(cs, rows, clean_divergence()))
    assert "Compilation opportunities" in html
    assert "Review is not approval" in html
    assert "&lt;script&gt;" in html
    assert '<span class="pathchip"><script></span>' not in html
