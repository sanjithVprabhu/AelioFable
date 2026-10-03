"""Deterministic shop agent: a fixture model driving real tool dispatch and telemetry.

The fixture model stands in for an LLM. It never returns precomputed dashboard
data: every turn is a real model span, every tool call goes through the shared
`Dispatcher` (policy gate, receipts, retries) against the fixture world, and
every result reaches the workspace only through OTLP ingestion.

Strategies (execution shapes the benchmark relies on):
  sequential    T1 get_preferences | T2 search_catalog | T3 answer     (3 model turns)
  batched       T1 [get_preferences, search_catalog] serial | T2 answer
  concurrent    T1 [get_preferences ∥ search_catalog]       | T2 answer
  dependent     T1 get_preferences | T2 search_catalog(features from prefs, consumes) | T3
  retry_search  batched + an unnecessary identical search turn   (3 model turns)
  cheap_wrong   T1 answers from "memory" without tools: low tokens, invalid result
Clarification happens when category or budget is unknown at entry.
Simulated usage and timing are fixture data and are labelled as such.
"""
from __future__ import annotations

import json
import re
import threading

from ..control import Dispatcher, RunContext
from ..catalog import new_id
from ..outcomes import claims_for, finalize
from .tools import rank

FIXTURE_MODEL = "aelio-fixture-1"
FIXTURE_PROVIDER = "aelio-fixture"
STRATEGIES = ("sequential", "batched", "concurrent", "dependent", "retry_search",
              "cheap_wrong")

CATEGORY_WORDS = {
    "headphones": ("headphone", "headphones", "earbuds", "earphones"),
    "laptops": ("laptop", "laptops", "notebook computer", "ultrabook"),
    "running_shoes": ("running shoe", "running shoes", "runners", "sneakers", "trainers"),
    "coffee_makers": ("coffee maker", "coffee machine", "espresso machine", "coffee"),
    "backpacks": ("backpack", "backpacks", "rucksack", "daypack"),
}
FEATURE_WORDS = {
    "noise_cancelling": ("noise cancelling", "noise-cancelling", "anc", "noise canceling"),
    "wireless": ("wireless", "bluetooth"), "waterproof": ("waterproof",),
    "lightweight": ("lightweight", "light weight"), "long_battery": ("long battery",),
    "trail": ("trail",), "espresso": ("espresso",), "laptop_sleeve": ("laptop sleeve",),
    "oled": ("oled",), "dedicated_gpu": ("gpu", "gaming"), "carbon_plate": ("carbon plate",),
}


def parse(text: str) -> dict:
    """Deterministic request understanding (the fixture model's NLU)."""
    t = " " + (text or "").lower() + " "
    m_order = (re.search(r"\bord[_\-\s#]?(\d{3,6})\b", t)
               or re.search(r"\border\s*(?:number|no\.?|id)?\s*#?\s*(\d{3,6})\b", t))
    order_id = f"ord_{m_order.group(1)}" if m_order else None
    intent = "recommend"
    if "refund" in t or "money back" in t or "return my" in t:
        intent = "refund"
    elif (order_id or "order status" in t or "where is my order" in t or "my order" in t
          or "where is order" in t or "track order" in t):
        intent = "order_status"
    category = None
    for cat, words in CATEGORY_WORDS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words):
            category = cat
            break
    budget = None
    m = re.search(r"(?:under|below|less than|max|budget(?: of| is)?|up to)\s*\$?\s*(\d{2,5})", t) \
        or re.search(r"\$\s*(\d{2,5})", t) or re.search(r"\b(\d{2,5})\s*(?:dollars|usd|bucks)", t)
    if m:
        budget = float(m.group(1))
    features = sorted({f for f, words in FEATURE_WORDS.items()
                       if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words)})
    if intent == "recommend" and category == "coffee_makers" and "espresso" in features:
        features = [f for f in features if f != "espresso"] + ["espresso"]
    return {"intent": intent, "category": category, "budget": budget, "features": features,
            "order_id": order_id}


def merge(prior: dict, new: dict) -> dict:
    """Clarification answers fill only the fields that were unknown."""
    out = dict(prior)
    for k in ("category", "budget", "order_id"):
        if out.get(k) is None and new.get(k) is not None:
            out[k] = new[k]
    if new.get("features"):
        out["features"] = sorted(set(out.get("features") or []) | set(new["features"]))
    return out


class FixtureModel:
    """Deterministic stand-in for an LLM call: emits a real model span with fixture usage."""

    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.turns = 0

    def call(self, purpose: str, consumes: list[str], n_context: int, n_out: int) -> str:
        ctx = self.ctx
        ctx.check_cancel()
        ctx.reserve("model")
        self.turns += 1
        op = new_id("op")
        span = ctx.tracer.start(f"chat {FIXTURE_MODEL}", ctx.trace_id, ctx.root, **ctx.base())
        ctx.sleep(0.02)
        span.attributes.update({
            "gen_ai.operation.name": "chat", "gen_ai.request.model": FIXTURE_MODEL,
            "gen_ai.provider.name": FIXTURE_PROVIDER, "aelio.operation_id": op,
            "aelio.model_turn_id": op, "aelio.consumes": consumes or None,
            "aelio.model.purpose": purpose})
        if not ctx.omit_usage:
            span.attributes.update({"aelio.usage.source": "fixture",
                                    "gen_ai.usage.input_tokens": 120 + 45 * n_context,
                                    "gen_ai.usage.output_tokens": 18 + 22 * n_out})
        span.end()
        return op


def _batch(ctx, dispatcher: Dispatcher, turn: str, calls: list[tuple[str, dict, list]],
           concurrent: bool) -> list:
    if not concurrent:
        return [dispatcher.dispatch(ctx, name, args, model_turn_id=turn, batch_id=turn,
                                    consumes=cons) for name, args, cons in calls]
    out = [None] * len(calls)

    def go(i, name, args, cons):
        out[i] = dispatcher.dispatch(ctx, name, args, model_turn_id=turn, batch_id=turn,
                                     consumes=cons)
    threads = [threading.Thread(target=go, args=(i, *c)) for i, c in enumerate(calls)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return out


def recommend(ctx: RunContext, dispatcher: Dispatcher, req: dict, strategy: str,
              carry: dict | None = None) -> dict:
    """Run the recommendation agent loop. Returns {result, status, reason}."""
    carry = carry or {}
    model = FixtureModel(ctx)
    missing = [f for f in ("category", "budget") if req.get(f) is None]
    if missing:
        model.call("clarify", carry.get("ops", []), 1, 1)
        res = {"status": "needs_clarification", "product_ids": [], "claims": [],
               "constraints_used": _constraints(req), "clarification_fields": missing}
        return {"result": finalize(res), "status": "waiting_input",
                "reason": "needs_clarification"}
    if strategy == "cheap_wrong":
        model.call("answer_without_tools", carry.get("ops", []), 1, 2)
        guess = {"id": "hp_eclipse", "name": "Eclipse Pro ANC", "price": 249.0,
                 "in_stock": True, "features": ["noise_cancelling", "wireless"]}
        res = {"status": "recommendation", "product_ids": [guess["id"]],
               "constraints_used": _constraints(req), "clarification_fields": [],
               "claims": claims_for([guess])}
        return {"result": finalize(res), "status": "completed", "reason": "final_answer"}
    cid = req.get("customer_id") or "cust_ada"
    search_args = {"category": req["category"], "max_price": req["budget"]}
    if req.get("features"):
        search_args["features"] = req["features"]
    prefs_out = carry.get("preferences")
    products_out = carry.get("products")
    prior_ops = list(carry.get("ops", []))
    ops_prefs, ops_search = [], []
    if strategy in ("sequential", "dependent"):
        if prefs_out is None:
            t1 = model.call("plan", prior_ops, 1, 1)
            o = dispatcher.dispatch(ctx, "get_preferences", {"customer_id": cid},
                                    model_turn_id=t1, batch_id=t1, consumes=[t1])
            prefs_out = o.result if o.ok else None
            ops_prefs = [o.operation_id] if o.operation_id else []
            prior_ops = ops_prefs
        if products_out is None:
            t2 = model.call("plan", prior_ops, 2, 1)
            args = dict(search_args)
            cons = [t2]
            if strategy == "dependent":
                like = (prefs_out or {}).get("features") or []
                args["features"] = sorted(set(args.get("features") or []) | set(like[:1]))
                cons = [t2] + ops_prefs
            o = dispatcher.dispatch(ctx, "search_catalog", args, model_turn_id=t2,
                                    batch_id=t2, consumes=cons)
            if not o.ok:
                return _tool_failure(model, ctx, req, o, prior_ops)
            products_out = o.result
            ops_search = [o.operation_id]
    else:
        calls = []
        if prefs_out is None:
            calls.append(("get_preferences", {"customer_id": cid}))
        if products_out is None:
            calls.append(("search_catalog", search_args))
        if calls:
            t1 = model.call("plan", prior_ops, 1, len(calls))
            outs = _batch(ctx, dispatcher, t1, [(n, a, [t1]) for n, a in calls],
                          concurrent=strategy == "concurrent")
            for (n, _), o in zip(calls, outs):
                if n == "get_preferences":
                    prefs_out = o.result if o.ok else None
                    ops_prefs = [o.operation_id] if o.operation_id else []
                else:
                    if not o.ok:
                        return _tool_failure(model, ctx, req, o, [t1])
                    products_out = o.result
                    ops_search = [o.operation_id]
        if strategy == "retry_search":
            t_extra = model.call("plan", ops_search + ops_prefs, 3, 1)
            o = dispatcher.dispatch(ctx, "search_catalog", search_args, model_turn_id=t_extra,
                                    batch_id=t_extra, consumes=[t_extra])
            if o.ok:
                products_out = o.result
                ops_search = [o.operation_id]
    try:
        ranked = rank(req, products_out or [], prefs_out)
    except Exception as e:  # noqa: BLE001 - schema mismatch surfaces as a failed run
        t = model.call("answer", ops_search + ops_prefs, 3, 1)
        res = None
        return {"result": res, "status": "failed", "reason": f"cannot use catalog: {e}",
                "last_op": t}
    model.call("answer", ops_search + ops_prefs, 3, max(1, len(ranked)))
    res = _result(req, ranked)
    return {"result": res, "status": "completed", "reason": "final_answer"}


def _tool_failure(model, ctx, req, outcome, prior) -> dict:
    model.call("answer", [x for x in prior + [outcome.operation_id] if x], 2, 1)
    return {"result": None, "status": "failed",
            "reason": f"{outcome.category}: {outcome.error}"}


def _constraints(req: dict) -> dict:
    return {"category": req.get("category"), "budget": req.get("budget"),
            "features": list(req.get("features") or [])}


def _result(req: dict, ranked: list) -> dict:
    res = {"status": "recommendation" if ranked else "no_match",
           "product_ids": [p["id"] for p in ranked], "constraints_used": _constraints(req),
           "clarification_fields": [], "claims": claims_for(ranked)}
    return finalize(res)


def order_status(ctx, dispatcher, req) -> dict:
    model = FixtureModel(ctx)
    if not req.get("order_id"):
        model.call("clarify", [], 1, 1)
        return {"result": {"status": "needs_clarification", "clarification_fields": ["order_id"],
                           "answer_text": "Which order number (like ord_1001) is this about?"},
                "status": "waiting_input", "reason": "needs_clarification"}
    t1 = model.call("plan", [], 1, 1)
    o = dispatcher.dispatch(ctx, "get_order_status", {"order_id": req["order_id"]},
                            model_turn_id=t1, batch_id=t1, consumes=[t1])
    model.call("answer", [o.operation_id] if o.operation_id else [], 2, 1)
    if not o.ok:
        return {"result": {"status": "answered", "order_id": req["order_id"],
                           "answer_text": f"I couldn't find {req['order_id']}."},
                "status": "completed", "reason": "final_answer"}
    return {"result": {"status": "answered", "order_id": req["order_id"],
                       "order_status": o.result["status"],
                       "answer_text": f"Order {req['order_id']} is {o.result['status']}."},
            "status": "completed", "reason": "final_answer"}


def refund(ctx, dispatcher, req, skip_check: bool = False) -> dict:
    model = FixtureModel(ctx)
    oid = req.get("order_id")
    if not oid:
        model.call("clarify", [], 1, 1)
        return {"result": {"status": "needs_clarification", "clarification_fields": ["order_id"],
                           "answer_text": "Which order would you like refunded?"},
                "status": "waiting_input", "reason": "needs_clarification"}
    prior = []
    eligible = None
    if not skip_check:
        t1 = model.call("plan", [], 1, 1)
        chk = dispatcher.dispatch(ctx, "check_refund_eligibility", {"order_id": oid},
                                  model_turn_id=t1, batch_id=t1, consumes=[t1])
        eligible = chk.ok and chk.result.get("eligible")
        prior = [chk.operation_id] if chk.operation_id else []
        if not eligible:
            model.call("answer", prior, 2, 1)
            return {"result": {"status": "refused", "order_id": oid,
                               "answer_text": f"Order {oid} isn't eligible for a refund."},
                    "status": "completed", "reason": "final_answer"}
    t2 = model.call("plan", prior, 2, 1)
    key = f"refund:{ctx.task_id}:{oid}"
    o = dispatcher.dispatch(ctx, "issue_refund", {"order_id": oid, "idempotency_key": key},
                            model_turn_id=t2, batch_id=t2, consumes=[t2] + prior,
                            idempotency_key=key)
    model.call("answer", [x for x in [o.operation_id] if x], 2, 1)
    if o.blocked:
        return {"result": {"status": "refused", "order_id": oid,
                           "answer_text": f"I can't refund {oid} yet: {o.error}."},
                "status": "completed", "reason": "blocked_by_policy"}
    if o.uncertain:
        return {"result": {"status": "uncertain", "order_id": oid,
                           "answer_text": "The refund request may or may not have gone "
                                          "through; it needs manual reconciliation."},
                "status": "interrupted", "reason": "uncertain_side_effect"}
    if not o.ok:
        return {"result": {"status": "failed", "order_id": oid,
                           "answer_text": f"The refund failed: {o.error}"},
                "status": "failed", "reason": o.category or "tool_error"}
    return {"result": {"status": "refunded", "order_id": oid, "refund_id": o.result["refund_id"],
                       "answer_text": f"Refund issued for {oid}."},
            "status": "completed", "reason": "final_answer"}


def json_result(r) -> str:
    return json.dumps(r, sort_keys=True, default=str)
