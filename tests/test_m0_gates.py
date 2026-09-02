"""Gate M0: the milestone IS these assertions.

10,000 cases, fixed seed. Fail here -> the abstraction is wrong; nothing else
gets built until this passes.
"""
import pytest

from aelio.events import LOOP_MARK, abstract, flatten
from aelio.pricing import PRICE_MAP
from aelio.synth import LOOP_IN, LOOP_OUT, PATHS, RATES, generate, to_otlp_docs
from aelio.variants import variant_table

N, SEED = 10_000, 42


@pytest.fixture(scope="module")
def pipeline():
    cases_spans, truth = generate(N, seed=SEED)
    events, quality = flatten(to_otlp_docs(cases_spans))
    cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    return truth, cases, rows


def _find(rows, path):
    for r in rows:
        if r.path == tuple(path):
            return r
    return None


def test_gate1_catastrophic_path_is_its_own_variant(pipeline):
    truth, _, rows = pipeline
    cata = _find(rows, PATHS["cata"])
    assert cata is not None, "0.1% refund-without-verify path must surface as its own variant"
    # binomial CI around n*p (p=0.001, n=10k): mean 10, sd ~3.2
    assert 1 <= cata.n <= 25
    assert cata.n == truth.counts.get("cata")
    legit_refund = _find(rows, PATHS["C"])
    assert legit_refund is not None and legit_refund.path != cata.path


def test_gate2_retry_loops_collapse_cleanly(pipeline):
    truth, _, rows = pipeline
    loop_rows = [r for r in rows if any(a.endswith(LOOP_MARK) for a in r.path)]
    assert 1 <= len(loop_rows) <= 2, f"loops exploded into {len(loop_rows)} variants"
    assert sum(r.n for r in loop_rows) == truth.counts.get("loop")
    expected = ("lookup_order", "verify_eligibility", "resolve_issue" + LOOP_MARK,
                "send_reply", "close_ticket")
    assert loop_rows[0].path == expected


def test_gate3_expensive_variant_tops_spend_ranking(pipeline):
    truth, _, rows = pipeline
    top = rows[0]
    assert top.path == tuple(PATHS["exp"]), (
        f"expected the planted expensive variant on top by spend, got {top.path}")
    modal = _find(rows, PATHS["A"])
    assert top.med_cost is not None and modal.med_cost is not None
    assert top.med_cost >= 4 * modal.med_cost, "expensive variant must be >=4x median cost/case"


def test_gate4_planted_rates_recovered(pipeline):
    truth, _, rows = pipeline
    for cat in ("cata", "skip", "reorder", "exp"):
        row = _find(rows, PATHS[cat])
        assert row is not None, f"planted category {cat} missing from variant table"
        assert row.n == truth.counts.get(cat), f"{cat}: table count != ground truth"
        p = RATES[cat]
        sd = (N * p * (1 - p)) ** 0.5
        assert abs(row.n - N * p) <= 5 * sd, f"{cat}: rate outside binomial CI"


def test_loop_tax_has_known_price(pipeline):
    truth, cases, rows = pipeline
    loop_cases = [c for c in cases
                  if any(a.endswith(LOOP_MARK) for a in c.path)]
    # every collapsed repeat carries exactly LOOP_IN+LOOP_OUT tokens by construction
    extra_tokens = sum(c.repeats for c in loop_cases) * (LOOP_IN + LOOP_OUT)
    assert extra_tokens == truth.loop_extra_in + truth.loop_extra_out
    rate_in, rate_out = PRICE_MAP[("anthropic", "claude-sonnet-5")]
    expected_dollars = (truth.loop_extra_in * rate_in + truth.loop_extra_out * rate_out) / 1e6
    assert expected_dollars > 0


def test_spend_accounting_is_complete(pipeline):
    _, cases, rows = pipeline
    assert all(r.spend_known for r in rows), "all synth spans are priced; no unknowns expected"
    assert abs(sum(r.spend for r in rows) - sum(c.cost for c in cases)) < 1e-9
