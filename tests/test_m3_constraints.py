"""M3 tests: constraint engine and miner against M0 ground truth."""
import json
import random

import pytest

from aelio.constraints import (Rule, SpecError, dump_spec, evaluate, load_spec)
from aelio.divergence import diverge
from aelio.events import Case, Event, abstract, flatten
from aelio.mining import mine, mine_value_invariants
from aelio.synth import generate, to_otlp_docs

N, SEED = 10_000, 42

SPEC = open("constraints_schema/support-agent.yaml").read()


@pytest.fixture(scope="module")
def ground():
    spans, truth = generate(N, seed=SEED)
    events, _ = flatten(to_otlp_docs(spans))
    return truth, abstract(events)


# ------------------------------------------------------------- spec parsing

def test_spec_roundtrip():
    rules = load_spec(SPEC)
    assert [r.id for r in rules] == ["R-01", "R-02", "R-03", "C-01", "C-02"]
    again = load_spec(dump_spec(rules))
    assert [(r.type, r.params) for r in again] == [(r.type, r.params) for r in rules]


def test_spec_errors_are_readable():
    with pytest.raises(SpecError, match=r"R-9.*needs `before`"):
        load_spec("constraints:\n - id: R-9\n   type: precedence\n   require: a\n")
    with pytest.raises(SpecError, match="value assertion"):
        load_spec("constraints:\n - id: V\n   type: value\n   assert: 'not an expr!'\n")
    with pytest.raises(SpecError, match="max_age"):
        load_spec("constraints:\n - id: F\n   type: freshness\n   fact: a.b\n"
                  "   max_age: soonish\n   before: t\n")


# ------------------------------------------- ground-truth rule evaluation

def test_precedence_violations_equal_planted_catastrophic(ground):
    truth, cases = ground
    (r01,) = [r for r in evaluate(load_spec(SPEC), cases) if r.rule.id == "R-01"]
    assert len(r01.violations) == truth.counts["cata"]
    assert all(truth.case_category[c] == "cata" for c in r01.violations)


def test_prohibition_violations_equal_planted_reorder(ground):
    truth, cases = ground
    (r02,) = [r for r in evaluate(load_spec(SPEC), cases) if r.rule.id == "R-02"]
    assert len(r02.violations) == truth.counts["reorder"]


def test_repeat_cap_violations_equal_planted_loops(ground):
    truth, cases = ground
    (c02,) = [r for r in evaluate(load_spec(SPEC), cases) if r.rule.id == "C-02"]
    assert len(c02.violations) == truth.counts["loop"]


def test_token_ceiling_catches_exactly_the_expensive_variant(ground):
    truth, cases = ground
    (c01,) = [r for r in evaluate(load_spec(SPEC), cases) if r.rule.id == "C-01"]
    assert len(c01.violations) == truth.counts["exp"]
    assert all(truth.case_category[c] == "exp" for c in c01.violations)


def test_value_rule_finds_exactly_planted_violations():
    # own dataset: this test tampers with events and must not pollute the
    # module-scoped ground-truth fixture the miner tests rely on
    spans, _ = generate(2000, seed=43)
    events, _ = flatten(to_otlp_docs(spans))
    cases = abstract(events)
    tampered = 0
    for c in cases:
        if tampered == 3:
            break
        for e in c.events:
            if e.kind == "execute_tool" and e.activity == "issue_refund" and tampered < 3:
                args = json.loads(e.args)
                args["amount"] = args["order_total"] + 50
                e.args = json.dumps(args)
                tampered += 1
                break
    assert tampered == 3
    (r03,) = [r for r in evaluate(load_spec(SPEC), cases) if r.rule.id == "R-03"]
    assert len(r03.violations) == 3


def test_freshness_rule_on_crafted_timestamps():
    def mk(cid, gap_s):
        evs = [Event(cid, "execute_tool", "check_inventory", 0, args="{}"),
               Event(cid, "execute_tool", "issue_refund", gap_s * 10**9, args="{}")]
        return Case(cid, ("check_inventory", "issue_refund"),
                    ("check_inventory", "issue_refund"), events=evs)
    rule = Rule("F-1", "freshness",
                {"fact": "check_inventory.count", "max_age": 60, "before": "issue_refund"})
    (res,) = evaluate([rule], [mk("fresh", 30), mk("stale", 100)])
    assert res.violations == ["stale"]


# ----------------------------------------------------------------- mining

def test_miner_recovers_planted_rules(ground):
    _, cases = ground
    mined = mine(cases)
    by_desc = {m.rule.describe(): m for m in mined}
    prec = by_desc.get("verify_eligibility before issue_refund")
    assert prec is not None and prec.confidence >= 0.99
    assert "lookup_order is the first activity in every case" in by_desc
    vals = [m for m in mine_value_invariants(cases)
            if m.rule.params["assert"] == "issue_refund.amount <= issue_refund.order_total"]
    assert vals and vals[0].confidence == 1.0


def test_miner_emits_nothing_on_shuffled_noise(ground):
    _, cases = ground
    rng = random.Random(0)
    noisy = []
    for c in cases[:3000]:
        p = list(c.raw_path)
        rng.shuffle(p)
        noisy.append(Case(c.case_id, tuple(p), tuple(p)))
    structural = [m for m in mine(noisy) if m.rule.type != "value"]
    assert structural == [], [m.rule.describe() for m in structural]


# -------------------------------------------------------------- divergence

def test_divergence_report(ground):
    truth, cases = ground
    report = diverge(load_spec(SPEC), cases)
    violated = {r.rule.id for r in report.violated_rules}
    assert {"R-01", "R-02", "C-01", "C-02"} <= violated
    descs = [m.rule.describe() for m in report.mined_not_declared]
    assert "lookup_order is the first activity in every case" in descs
    assert "verify_eligibility before issue_refund" not in descs, \
        "a declared rule must not be re-suggested as mined"
