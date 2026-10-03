"""Recommendation result contract and the deterministic evaluator.

`recommendation_result_v1`:
  status               recommendation | no_match | needs_clarification
  product_ids          list of catalog ids
  constraints_used     {category, budget, features}
  claims               [{product, field, value, evidence}]
  clarification_fields fields the user must supply
  answer_text          prose rendered deterministically from the claims
  renderer_version, answer_hash, result_hash   delivery binding (see finalize)

Visible output contract (`recommendation_renderer_v2`): every factual sentence
the user sees is produced by `render` from validated claims. Models and
providers may only select product ids from tool results; their prose is never
delivered as the answer. `finalize` stamps the renderer version, the hash of
the delivered text and the hash of the structured result.

`recommendation_correctness_v1` version 3 judges two things separately:
structured validity (the result against the isolated catalog snapshot) and
visible-answer coverage (`verified | partial | unknown | failed`: does the
delivered text equal the canonical rendering of those claims?). An overall
pass needs both. Results: pass | fail | partial | waiting (appropriate
clarification) | unknown (no usable evidence, or the delivered answer cannot
be checked). Unknown is never counted as a pass. A correct no-match passes.

Version 3 also treats `constraints_used` as untrusted: the renderer turns it
into a factual header, so it must equal the canonical request (category,
budget, currency, features) or the result fails `constraints_match_request`.
A canonical rendering proves the text matches the result, not that the
result's header is true.
"""
from __future__ import annotations

import hashlib
import json

from .tools import validate

EVALUATOR_ID = "recommendation_correctness_v1"
EVALUATOR_VERSION = 3
RENDERER_VERSION = "recommendation_renderer_v2"
CLAIM_FIELDS = ("price", "in_stock", "features", "category", "name")
DISPLAY_FIELDS = ("name", "price", "in_stock")
CURRENCY = "USD"
COVERAGE = ("verified", "partial", "unknown", "failed")

RESULT_SCHEMA = {
    "type": "object", "required": ["status", "product_ids", "constraints_used", "claims",
                                   "clarification_fields"],
    "properties": {
        "status": {"type": "string",
                   "enum": ["recommendation", "no_match", "needs_clarification"]},
        "product_ids": {"type": "array", "items": {"type": "string"}},
        "constraints_used": {"type": "object"},
        "claims": {"type": "array", "items": {"type": "object", "required": [
            "product", "field", "value"]}},
        "clarification_fields": {"type": "array", "items": {"type": "string"}},
        "answer_text": {"type": ["string", "null"]}}}

REQUIRED_FACTS = ("category", "budget")


def render(result: dict, products: dict | None = None) -> str:
    """Deterministic prose from the result's claims only (prices in USD).

    `products` is accepted for compatibility and ignored: nothing outside the
    validated claims may reach the delivered text."""
    st = result["status"]
    if st == "needs_clarification":
        f = " and ".join(result["clarification_fields"])
        return f"Happy to help. What {f} should I work with?"
    cu = result.get("constraints_used") or {}
    what = str(cu.get("category") or "products").replace("_", " ")
    budget = f" under ${cu['budget']:.0f}" if isinstance(cu.get("budget"), (int, float)) else ""
    need = f" with {', '.join(cu['features'])}" if cu.get("features") else ""
    if st == "no_match":
        return f"I couldn't find any in-stock {what}{need}{budget} in the catalog."
    by_p: dict[str, dict] = {}
    for c in result["claims"]:
        by_p.setdefault(c["product"], {})[c["field"]] = c["value"]
    lines = [f"Here are {what}{need}{budget} that match:"]
    for pid in result["product_ids"]:
        cl = by_p.get(pid, {})
        bits = [str(cl["name"]) if "name" in cl else pid]
        if isinstance(cl.get("price"), (int, float)):
            bits.append(f"${cl['price']:.2f}")
        if "in_stock" in cl:
            bits.append("in stock" if cl["in_stock"] is True else "out of stock")
        if cl.get("features"):
            bits.append(", ".join(cl["features"]).replace("_", " "))
        lines.append("• " + " — ".join(bits))
    return "\n".join(lines)


def _h(obj) -> str:
    data = obj if isinstance(obj, str) else json.dumps(obj, sort_keys=True,
                                                       separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def structured_part(result: dict) -> dict:
    return {k: result.get(k) for k in ("status", "product_ids", "constraints_used", "claims",
                                       "clarification_fields")}


def finalize(result: dict) -> dict:
    """Render the delivered text from the claims and bind it to the result."""
    out = dict(result)
    out["answer_text"] = render(out)
    out["renderer_version"] = RENDERER_VERSION
    out["answer_hash"] = _h(out["answer_text"])
    out["result_hash"] = _h(structured_part(out))
    return out


def from_selection(product_ids, candidates: list[dict], request: dict) -> dict:
    """Build a result from a model's selection, validated against tool results.

    Raises ValueError for ids outside the candidates; claims come from the
    candidates themselves, never from the model."""
    by_id = {p["id"]: p for p in candidates}
    if not isinstance(product_ids, list) or any(not isinstance(i, str) or i not in by_id
                                                for i in product_ids):
        raise ValueError("selection contains a product that was not a tool result")
    chosen = [by_id[i] for i in dict.fromkeys(product_ids)]
    return finalize({"status": "recommendation" if chosen else "no_match",
                     "product_ids": [p["id"] for p in chosen],
                     "constraints_used": {"category": request.get("category"),
                                          "budget": request.get("budget"),
                                          "features": list(request.get("features") or [])},
                     "clarification_fields": [], "claims": claims_for(chosen)})


def coverage(result: dict) -> dict:
    """Visible-answer coverage of the delivered text against the canonical rendering."""
    canonical = render(result)
    text = result.get("answer_text")
    stamped = result.get("renderer_version")
    if text is None:
        if result.get("answer_hash") and stamped == RENDERER_VERSION:
            ok = result["answer_hash"] == _h(canonical)
            return {"status": "verified" if ok else "failed", "method": "hash",
                    "reason": "delivered text was not retained; its recorded hash "
                    + ("matches" if ok else "does not match") + " the canonical rendering"}
        return {"status": "unknown", "method": "none",
                "reason": "the delivered answer text is unavailable (redacted or never "
                "captured), so what the user saw cannot be checked"}
    if text != canonical:
        if stamped:
            return {"status": "failed", "method": "text",
                    "reason": "delivered text differs from the canonical rendering of the "
                    "validated claims"}
        return {"status": "unknown", "method": "text",
                "reason": "free-form prose from an external source; only structured claims "
                "were checked, not the displayed sentences"}
    if result.get("status") == "recommendation":
        by_p: dict[str, set] = {}
        for c in result.get("claims") or []:
            by_p.setdefault(c["product"], set()).add(c["field"])
        thin = [p for p in result.get("product_ids") or []
                if not set(DISPLAY_FIELDS) <= by_p.get(p, set())]
        if thin:
            return {"status": "partial", "method": "text",
                    "reason": f"displayed products without name/price/availability claims: "
                    f"{thin[:4]}"}
    return {"status": "verified", "method": "text",
            "reason": "delivered text equals the canonical rendering of the validated claims"}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def constraint_mismatches(cu: dict, request: dict, partial: bool = False) -> list[str]:
    """Where `constraints_used` disagrees with the canonical request.

    Every key the renderer can display is checked. With `partial` (a
    clarification), absent or null keys are allowed — they are the unknowns
    being asked about — but a stated value must still equal the request."""
    out = []
    if not isinstance(cu, dict):
        return ["constraints_used is not an object"]
    unknown = set(cu) - {"category", "budget", "features", "currency"}
    if unknown:
        out.append(f"unsupported keys {sorted(unknown)}")
    if cu.get("currency") not in (None, CURRENCY):
        out.append(f"currency {cu.get('currency')!r} (only {CURRENCY} is supported)")
    for key in ("category", "budget"):
        got, want = cu.get(key), request.get(key)
        if partial and got is None:
            continue
        if key == "budget":
            same = (got is None and want is None) or (
                _num(got) is not None and _num(want) is not None and _num(got) == _num(want))
        else:
            same = got == want
        if not same:
            out.append(f"{key} {got!r} (request {want!r})")
    got_f, want_f = cu.get("features"), list(request.get("features") or [])
    if not (partial and got_f is None):
        if not isinstance(got_f, list) or any(not isinstance(f, str) for f in got_f):
            out.append(f"features {got_f!r} is not a list of strings")
        elif sorted(set(got_f)) != sorted(set(want_f)):
            out.append(f"features {sorted(set(got_f))} (request {sorted(set(want_f))})")
    return out


def claims_for(products: list[dict]) -> list[dict]:
    out = []
    for p in products:
        for f in ("name", "price", "in_stock", "features"):
            if f in p:
                out.append({"product": p["id"], "field": f, "value": p[f],
                            "evidence": f"catalog:{p['id']}.{f}"})
    return out


def evaluate(result: dict | None, request: dict, catalog: dict[str, dict]) -> dict:
    """Return {result, criteria[{id, passed, critical, reason}], critical_failures}."""
    crit: list[dict] = []

    def add(cid, passed, reason, critical=True):
        crit.append({"id": cid, "passed": passed, "critical": critical, "reason": reason})

    if not result:
        return {"result": "unknown", "criteria": [], "critical_failures": 0,
                "reason": "no structured result was recorded for this run",
                "coverage": {"status": "unknown", "method": "none",
                             "reason": "no result recorded"}, "structured": "unknown"}
    errs = validate(result, RESULT_SCHEMA)
    if errs:
        add("schema_valid", False, "; ".join(errs[:3]))
        return _summ(crit, result)
    add("schema_valid", True, "result matches recommendation_result_v1")
    # The renderer's header ("Here are headphones with X under $Y that match")
    # asserts these constraints as facts about the selection, so they are
    # untrusted until they equal the canonical request the rest of this
    # evaluation judges against.
    bad_cu = constraint_mismatches(result.get("constraints_used") or {}, request,
                                   partial=result["status"] == "needs_clarification")
    add("constraints_match_request", not bad_cu,
        "displayed constraints equal the request" if not bad_cu else
        f"displayed constraints differ from the request: {'; '.join(bad_cu[:4])}")
    st = result["status"]
    cat_ = request.get("category")
    budget = request.get("budget")
    need = set(request.get("features") or [])
    missing = [f for f in REQUIRED_FACTS if request.get(f) is None]
    if st == "needs_clarification":
        asked = set(result["clarification_fields"])
        appropriate = bool(missing) and set(missing) <= asked
        add("clarification_appropriate", appropriate,
            f"missing {missing or 'nothing'}; asked for {sorted(asked)}")
        r = _summ(crit, result)
        if r["result"] == "pass":
            r["result"] = "waiting"
        return r
    if missing:
        add("required_facts_known", False,
            f"answered without knowing {', '.join(missing)}: needed a clarification")
    feasible = [p for p in catalog.values()
                if p["category"] == cat_ and p["in_stock"]
                and (budget is None or p["price"] <= budget) and need <= set(p["features"])]
    if st == "no_match":
        add("no_match_correct", not feasible,
            "no catalog product satisfies the constraints" if not feasible else
            f"{len(feasible)} products satisfy the constraints, e.g. {feasible[0]['id']}")
        return _summ(crit, result)
    ids = result["product_ids"]
    add("non_empty", bool(ids), f"{len(ids)} products recommended")
    unknown = [i for i in ids if i not in catalog]
    add("products_exist", not unknown,
        "all products exist in the catalog" if not unknown else f"unknown ids {unknown}")
    known = [catalog[i] for i in ids if i in catalog]
    if cat_:
        bad = [p["id"] for p in known if p["category"] != cat_]
        add("category_match", not bad, f"wrong category: {bad}" if bad else f"all {cat_}")
    if budget is not None:
        over = [p["id"] for p in known if p["price"] > budget]
        add("within_budget", not over, f"over ${budget:.0f}: {over}" if over else
            f"all at or under ${budget:.0f}")
    oos = [p["id"] for p in known if not p["in_stock"]]
    add("available", not oos, f"out of stock: {oos}" if oos else "all in stock")
    if need:
        lack = [p["id"] for p in known if not need <= set(p["features"])]
        add("features_satisfied", not lack, f"missing required features: {lack}" if lack
            else f"all have {sorted(need)}")
    wrong = []
    for c in result["claims"]:
        p = catalog.get(c["product"])
        if p is None or c["field"] not in CLAIM_FIELDS:
            wrong.append(f"{c['product']}.{c['field']}")
            continue
        if p.get(c["field"]) != c["value"]:
            wrong.append(f"{c['product']}.{c['field']}")
    add("claims_supported", not wrong and bool(result["claims"]),
        "every structured claim matches the catalog" if not wrong and result["claims"] else
        ("no structured claims to check" if not wrong else
         f"unsupported claims: {wrong[:4]}"))
    by_p: dict[str, set] = {}
    for c in result["claims"]:
        by_p.setdefault(c["product"], set()).add(c["field"])
    thin = [i for i in ids if not set(DISPLAY_FIELDS) <= by_p.get(i, set())]
    add("claims_cover_products", not thin,
        "each recommended product has name, price and availability claims" if not thin
        else f"products without complete claims: {thin[:4]}", critical=False)
    return _summ(crit, result)


def _summ(crit: list[dict], result: dict | None = None) -> dict:
    crit_fail = sum(1 for c in crit if not c["passed"] and c["critical"])
    any_fail = any(not c["passed"] for c in crit)
    structured = "fail" if crit_fail else ("partial" if any_fail else "pass")
    cov = coverage(result) if isinstance(result, dict) and "status" in result else {
        "status": "unknown", "method": "none", "reason": "no result"}
    crit.append({"id": "visible_answer", "passed": cov["status"] == "verified",
                 "critical": cov["status"] == "failed", "coverage": cov["status"],
                 "reason": cov["reason"]})
    if structured == "fail" or cov["status"] == "failed":
        res = "fail"
    elif cov["status"] == "unknown":
        res = "unknown"
    elif structured == "partial" or cov["status"] == "partial":
        res = "partial"
    else:
        res = "pass"
    crit_fail = sum(1 for c in crit if not c["passed"] and c["critical"])
    return {"result": res, "criteria": crit, "critical_failures": crit_fail,
            "structured": structured, "coverage": cov,
            "renderer_version": (result or {}).get("renderer_version")
            if isinstance(result, dict) else None,
            "answer_hash": _h(result["answer_text"]) if isinstance(result, dict)
            and isinstance(result.get("answer_text"), str) else
            (result or {}).get("answer_hash") if isinstance(result, dict) else None,
            "result_hash": _h(structured_part(result)) if isinstance(result, dict) else None,
            "reason": "; ".join(c["reason"] for c in crit if not c["passed"]) or "all criteria "
            "passed"}
