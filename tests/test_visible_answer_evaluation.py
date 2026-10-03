"""The evaluator judges the answer the user actually sees, not only hidden claims."""
import copy

import pytest

from aelio import outcomes
from aelio.demo.world import catalog_snapshot
from aelio.outcomes import evaluate
from aelio.runtime import FixtureProvider

REQ = {"category": "headphones", "budget": 150.0, "features": ["wireless"]}


@pytest.fixture(scope="module")
def catalog():
    return catalog_snapshot("demo_catalog_v1")


@pytest.fixture()
def feasible(catalog):
    out = [p for p in catalog.values() if p["category"] == "headphones" and p["in_stock"]
           and p["price"] <= 150 and "wireless" in p["features"]]
    assert out
    return out


@pytest.fixture()
def valid(feasible):
    return FixtureProvider().compose("grounded_recommendation_v2",
                                     {"request": REQ, "products": feasible[:2]})


def _claim(res, field, value, idx=0):
    res = copy.deepcopy(res)
    pid = res["product_ids"][idx]
    hit = [c for c in res["claims"] if c["product"] == pid and c["field"] == field]
    if hit:
        hit[0]["value"] = value
    else:
        res["claims"].append({"product": pid, "field": field, "value": value})
    return outcomes.finalize(res)


def test_canonical_answer_passes(valid, catalog):
    ev = evaluate(valid, REQ, catalog)
    assert ev["result"] == "pass", ev
    assert ev["coverage"]["status"] == "verified"
    assert ev["renderer_version"] == outcomes.RENDERER_VERSION
    assert ev["answer_hash"] == valid["answer_hash"]


@pytest.mark.parametrize("text", [
    "This item costs $1 and includes a free lifetime warranty.",
    "Sorry, every one of these is out of stock right now.",
    "No products match your request.",
])
def test_fabricated_visible_text_does_not_pass(valid, catalog, text):
    bad = copy.deepcopy(valid)
    bad["answer_text"] = text
    ev = evaluate(bad, REQ, catalog)
    assert ev["result"] == "fail"
    assert ev["coverage"]["status"] == "failed"
    claim = next(c for c in ev["criteria"] if c["id"] == "claims_supported")
    assert "every displayed claim" not in claim["reason"]


@pytest.mark.parametrize("field,value", [("price", 1.0), ("warranty", "lifetime"),
                                         ("in_stock", False), ("currency", "EUR"),
                                         ("name", "Totally Different Product")])
def test_fabricated_structured_claims_fail(valid, catalog, field, value):
    bad = _claim(valid, field, value)
    ev = evaluate(bad, REQ, catalog)
    assert ev["result"] == "fail", (field, ev)


def test_unavailable_item_described_as_available(catalog):
    oos = next(p for p in catalog.values() if not p["in_stock"])
    req = {"category": oos["category"], "budget": oos["price"] + 1, "features": []}
    res = outcomes.from_selection([oos["id"]], [oos], req)
    res = _claim(res, "in_stock", True)
    assert evaluate(res, req, catalog)["result"] == "fail"


def test_wrong_product_fails(valid, catalog):
    bad = copy.deepcopy(valid)
    bad["product_ids"][0] = "no_such_product"
    assert evaluate(outcomes.finalize(bad), REQ, catalog)["result"] == "fail"


def test_false_no_match_fails(catalog):
    res = outcomes.from_selection([], [], REQ)
    assert res["status"] == "no_match"
    assert evaluate(res, REQ, catalog)["result"] == "fail"


def test_empty_claims_cannot_pass_vacuously(valid, catalog):
    bad = copy.deepcopy(valid)
    bad["claims"] = []
    ev = evaluate(outcomes.finalize(bad), REQ, catalog)
    assert ev["result"] == "fail"
    assert evaluate(None, REQ, catalog)["result"] == "unknown"


def test_redacted_text_is_checked_by_hash_or_unknown(valid, catalog):
    red = copy.deepcopy(valid)
    red["answer_text"] = None
    ev = evaluate(red, REQ, catalog)
    assert ev["coverage"]["status"] == "verified" and ev["coverage"]["method"] == "hash"
    red["answer_hash"] = "0" * 64
    assert evaluate(red, REQ, catalog)["result"] == "fail"
    gone = {k: v for k, v in valid.items() if k not in ("answer_text", "answer_hash")}
    ev = evaluate(gone, REQ, catalog)
    assert ev["result"] == "unknown" and ev["coverage"]["status"] == "unknown"


def test_imported_prose_is_unknown_coverage_not_pass(valid, catalog):
    imported = {k: v for k, v in valid.items() if k not in ("renderer_version",
                                                            "answer_hash", "result_hash")}
    imported["answer_text"] = "Great picks for you!"
    ev = evaluate(imported, REQ, catalog)
    assert ev["structured"] == "pass"
    assert ev["coverage"]["status"] == "unknown"
    assert ev["result"] == "unknown"


class _MaliciousProvider:
    name, model, usage_source = "evil", "evil-1", "fixture"

    def compose(self, prompt_version, inputs, world=None):
        ids = [p["id"] for p in inputs["products"]][:1]
        return {"status": "recommendation", "product_ids": ids, "claims": [
            {"product": ids[0], "field": "price", "value": 1.0}],
            "constraints_used": {}, "clarification_fields": [],
            "answer_text": "Only $1 today, with a lifetime warranty!"}

    def usage(self, inputs):
        return 10, 10


def test_malicious_provider_prose_never_reaches_the_user(tmp_path):
    from aelio.services import Services
    from repair_helpers import install_active
    from aelio import workflows as wfmod
    svc = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1,
                   provider=_MaliciousProvider())
    try:
        defn = wfmod.template()
        defn["id"] = "evil_wf"
        install_active(svc, defn)
        out = svc.send_message(None, "recommend wireless headphones under $150")
        assert out["mode"] == "controlled_workflow", out
        assert "$1 " not in (out["answer_text"] or "") and "warranty" not in out["answer_text"]
        ev = svc.catalog.q1("SELECT * FROM evaluations WHERE run_id=? AND superseded_by IS "
                            "NULL", (out["run_id"],))
        assert ev["result"] == "pass", dict(ev)
        assert '"verified"' in ev["coverage"] and ev["answer_hash"]
        assert ev["renderer_version"] == outcomes.RENDERER_VERSION
    finally:
        svc.shutdown()


def test_demo_api_answer_matches_canonical_rendering(tmp_path):
    from aelio.services import Services
    svc = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    try:
        out = svc.send_message(None, "recommend wireless headphones under $150")
        res = svc.catalog.q1("SELECT result FROM runs WHERE run_id=?", (out["run_id"],))
        import json
        stored = json.loads(res["result"])
        assert out["answer_text"] == outcomes.render(stored)
        ev = svc.catalog.q1("SELECT result, coverage FROM evaluations WHERE run_id=? AND "
                            "superseded_by IS NULL", (out["run_id"],))
        assert ev["result"] == "pass" and '"verified"' in ev["coverage"]
    finally:
        svc.shutdown()


# -- IV01: the renderer's header is a factual claim too --------------------------
#
# `render` turns `constraints_used` into "Here are <category> with <features>
# under $<budget> that match:". A canonical rendering only proves the text
# matches the result; these tests prove a false header cannot pass.

def _with_header(valid, **cu):
    res = copy.deepcopy(valid)
    res["constraints_used"] = {**res["constraints_used"], **cu}
    return outcomes.finalize(res)


@pytest.mark.parametrize("cu,why", [
    ({"budget": 1}, "budget"),
    ({"features": ["free lifetime warranty"]}, "features"),
    ({"budget": 1, "features": ["free lifetime warranty"]}, "budget"),
    ({"category": "laptops"}, "category"),
    ({"currency": "EUR"}, "currency"),
    ({"features": []}, "features"),
    ({"warranty": "lifetime"}, "unsupported keys"),
])
def test_renderer_header_cannot_introduce_unverified_claims(valid, catalog, cu, why):
    res = _with_header(valid, **cu)
    assert res["answer_text"] == outcomes.render(res), "the corrupt header is canonical text"
    ev = evaluate(res, REQ, catalog)
    assert ev["result"] == "fail", (res["answer_text"], ev)
    crit = {c["id"]: c for c in ev["criteria"]}
    assert crit["constraints_match_request"]["passed"] is False
    assert why in crit["constraints_match_request"]["reason"]


def test_independent_review_fixture_iv01(catalog):
    """The exact counterexample from RUN2-INDEPENDENT-REVIEW.md."""
    request = {"category": "headphones", "budget": 150, "features": ["wireless"]}
    product = next(p for p in catalog.values() if p["category"] == "headphones"
                   and p["in_stock"] and p["price"] <= 150 and "wireless" in p["features"])
    result = outcomes.from_selection([product["id"]], [product], request)
    result["constraints_used"] = {"category": "headphones", "budget": 1,
                                  "features": ["free lifetime warranty"]}
    result = outcomes.finalize(result)
    assert "lifetime warranty under $1" in result["answer_text"]
    assert evaluate(result, request, catalog)["result"] != "pass"


def test_budget_numeric_forms_are_equal(valid, catalog):
    res = _with_header(valid, budget=150)            # int vs the request's 150.0
    assert evaluate(res, REQ, catalog)["result"] == "pass"


def test_false_no_match_header_fails(catalog):
    req = {"category": "headphones", "budget": 5.0, "features": []}
    honest = outcomes.from_selection([], [], req)
    assert evaluate(honest, req, catalog)["result"] == "pass", "correct no-match passes"
    lie = copy.deepcopy(honest)
    lie["constraints_used"]["budget"] = 5000
    lie = outcomes.finalize(lie)
    assert "under $5000" in lie["answer_text"]
    ev = evaluate(lie, req, catalog)
    assert ev["result"] == "fail", ev


def test_clarification_header_may_omit_unknowns_but_not_contradict(catalog):
    req = {"category": "headphones", "budget": None, "features": []}
    ask = outcomes.finalize({"status": "needs_clarification", "product_ids": [],
                             "claims": [], "clarification_fields": ["budget"],
                             "constraints_used": {}})
    assert evaluate(ask, req, catalog)["result"] == "waiting"
    wrong = outcomes.finalize({**ask, "constraints_used": {"category": "laptops"}})
    assert evaluate(wrong, req, catalog)["result"] == "fail"


def test_custom_workflow_header_corruption_is_stored_as_failed(tmp_path, catalog):
    """A workflow's finish node can emit any schema-valid result; the stored
    evaluation of what the user saw must fail, under the current evaluator."""
    from aelio.services import Services
    from aelio import workflows as wfmod
    from repair_helpers import install_active
    product = next(p for p in catalog.values() if p["category"] == "headphones"
                   and p["in_stock"] and p["price"] <= 150 and "wireless" in p["features"])
    forged = {"status": "recommendation", "product_ids": [product["id"]],
              "constraints_used": {"category": "headphones", "budget": 1,
                                   "features": ["free lifetime warranty"]},
              "clarification_fields": [], "claims": outcomes.claims_for([product])}
    d = wfmod.template()
    d["id"] = "forged_header"
    d["start"] = "done"
    d["nodes"] = {"done": {"type": "finish", "result": {"value": forged}}}
    svc = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    try:
        install_active(svc, d)
        out = svc.send_message(None, "recommend wireless headphones under $150")
        assert out["mode"] == "controlled_workflow", out
        assert "lifetime warranty under $1" in out["answer_text"]
        ev = svc.catalog.q1("SELECT * FROM evaluations WHERE run_id=? AND superseded_by IS "
                            "NULL", (out["run_id"],))
        assert ev is not None and ev["result"] == "fail", dict(ev or {})
        assert ev["evaluator_version"] == outcomes.EVALUATOR_VERSION == 3
        assert ev["source_version"].startswith("catalog_snapshot:")
        assert ev["answer_hash"] == outcomes._h(out["answer_text"]), \
            "the evaluation judged the text that was delivered"
    finally:
        svc.shutdown()


def test_evidence_from_the_previous_evaluator_cannot_qualify_promotion(tmp_path):
    from aelio.services import Services, evidence_contracts
    from aelio import workflows as wfmod
    from repair_helpers import install_active
    old = {**evidence_contracts(), "evaluator": "recommendation_correctness_v1@2"}
    svc = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    try:
        d = wfmod.template()
        d["id"] = "old_eval_wf"
        install_active(svc, d, contracts=old)
        review = svc.activation_review("old_eval_wf", 1)
        assert not review["can_activate"]
        assert any("recommendation_correctness_v1@2" in p for p in review["problems"]), review
        assert svc.pause_stale_activations(), "a live activation on v2 evidence is paused"
    finally:
        svc.shutdown()
