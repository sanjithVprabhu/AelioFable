"""A path shortlist must not silently promote unsafe or unpriced work."""
import json
import math
import io
import sys

from aelio.cli import main
from aelio.compilable import opportunities, report
from aelio.constraints import Rule, RuleResult
from aelio.divergence import DivergenceReport
from aelio.events import Case, Event
from aelio.report import render
from aelio.spheres import AskSphere, save_members, save_spheres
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


def test_exact_asks_group_without_exporting_prompt_or_hash():
    cs = cases(21)
    secret = "Refund order 1234 for alice@example.com"
    for c in cs[:20]:
        c.events = [Event(c.case_id, "prompt", "prompt:user", 1, message=secret,
                          content_hash="guessable-hash")]
    cs[20].events = [Event(cs[20].case_id, "prompt", "prompt:user", 1,
                           message="Different request")]
    doc = report(cs, variant_table(cs), clean_divergence())
    encoded = json.dumps(doc)
    assert secret not in encoded
    assert "alice@example.com" not in encoded
    assert "guessable-hash" not in encoded
    assert [(a["ask_id"], a["observed_runs"], a["basis"]) for a in doc["asks"]] == [
        ("A1", 20, "exact_prompt"), ("A2", 1, "exact_prompt")]
    assert doc["asks"][0]["paths"][0]["status"] == "review"


def test_unknown_or_ambiguous_ask_stays_blocked():
    cs = cases(2)
    cs[0].events = [Event(cs[0].case_id, "prompt", "prompt:user", 1,
                          message="First private request"),
                    Event(cs[0].case_id, "prompt", "prompt:user", 2,
                          message="Second private request")]
    doc = report(cs, variant_table(cs), clean_divergence())
    assert len(doc["asks"]) == 1
    assert doc["asks"][0]["ask_id"] == "A0"
    assert doc["asks"][0]["paths"][0]["status"] == "needs_evidence"
    assert "ask identity unavailable or ambiguous" in doc["asks"][0]["paths"][0]["blockers"]


def test_unique_manual_sphere_uses_saved_label_and_escapes_html():
    cs = cases(2)
    cs[0].events = [Event(cs[0].case_id, "prompt", "prompt:user", 1,
                          message="Customer private message")]
    members = [{"turn_key": "trace-0", "sphere_id": "s1", "source": "manual"},
               {"turn_key": "trace-1", "sphere_id": "s1", "source": "manual"}]
    doc = report(cs, variant_table(cs), clean_divergence(),
                 sphere_members=members, sphere_labels={"s1": "<b>Order help</b>"})
    assert doc["asks"][0]["basis"] == "manual_sphere"
    assert doc["asks"][0]["operator_label"] == "<b>Order help</b>"
    html = render(cs, variant_table(cs), [], opportunities=doc)
    assert "&lt;b&gt;Order help&lt;/b&gt;" in html
    assert "Customer private message" not in html
    assert "<b>Order help</b>" not in html


def test_cli_reads_only_explicit_manual_sphere_membership(tmp_path):
    traces = tmp_path / "traces"
    generated, _ = generate(3, seed=1)
    write_otlp(generated, str(traces))
    store = str(tmp_path / "events.parquet")
    save_spheres(store, [AskSphere("s1", "Saved support ask", "manual", [1.0], 0.2)])
    from aelio.convert import read_folder
    from aelio.events import abstract
    first_case = abstract(read_folder(str(traces)).events, unit="run")[0].case_id
    save_members(store, [
        {"sphere_id": "s1", "turn_key": first_case, "source": "manual"},
        {"sphere_id": "s1", "turn_key": "not-a-case", "source": "centroid"},
    ])
    out = tmp_path / "asks.json"
    assert main(["analyze", str(traces), "--spheres-store", store,
                 "--opportunities", str(out)]) == 0
    asks = json.loads(out.read_text(encoding="utf-8"))["asks"]
    assert [(a["ask_id"], a["basis"], a["observed_runs"]) for a in asks] == [
        ("A0", "unknown", 2), ("A1", "manual_sphere", 1)]
    assert asks[1]["operator_label"] == "Saved support ask"
