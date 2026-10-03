"""Fixture-backed demo tools with explicit schemas (registry `demo_catalog_v1`)."""
from __future__ import annotations

import json
import sqlite3

from ..tools import Registry, ToolError, ToolSpec, check_deadline, remaining_s

PRODUCT = {"type": "object", "required": ["id", "name", "category", "price", "in_stock",
                                          "features"],
           "properties": {"id": {"type": "string"}, "name": {"type": "string"},
                          "category": {"type": "string"}, "price": {"type": "number"},
                          "in_stock": {"type": "boolean"},
                          "features": {"type": "array", "items": {"type": "string"}},
                          "rating": {"type": "number"}}}
PRODUCTS = {"type": "array", "items": PRODUCT}
REQUEST = {"type": "object", "properties": {
    "category": {"type": ["string", "null"]}, "budget": {"type": ["number", "null"]},
    "features": {"type": "array", "items": {"type": "string"}},
    "customer_id": {"type": ["string", "null"]}}}


def _product(row, schema_change=False) -> dict:
    p = {"id": row["id"], "name": row["name"], "category": row["category"],
         "price": row["price"], "in_stock": bool(row["in_stock"]),
         "features": json.loads(row["features"]), "rating": row["rating"]}
    if schema_change:
        p["cost"] = p.pop("price")
    return p


def search_catalog(world, args: dict):
    if world.take_fault("search_transient"):
        raise ToolError("catalog service timed out", category="timeout", transient=True)
    sql = "SELECT * FROM products WHERE category = ?"
    params: list = [args["category"]]
    if args.get("max_price") is not None:
        sql += " AND price <= ?"
        params.append(float(args["max_price"]))
    rows = world.conn().execute(sql + " ORDER BY id", params).fetchall()
    schema_change = world.take_fault("schema_change")
    out = [_product(r, schema_change) for r in rows]
    if world.take_fault("stale_prices"):
        for p in out:
            if "price" in p:
                p["price"] = round(p["price"] * 0.8, 2)
    feats = args.get("features") or []
    if feats:
        out = [p for p in out if set(feats) <= set(p["features"])]
    return out


def get_preferences(world, args: dict):
    row = world.conn().execute("SELECT preferences FROM customers WHERE customer_id=?",
                               (args["customer_id"],)).fetchone()
    if row is None:
        raise ToolError("no such customer", category="not_found", business=True)
    prefs = json.loads(row["preferences"])
    if prefs is None:
        raise ToolError("customer has no saved preferences", category="no_preferences",
                        business=True)
    return {"customer_id": args["customer_id"], **prefs}


def get_product_details(world, args: dict):
    row = world.conn().execute("SELECT * FROM products WHERE id=?",
                               (args["product_id"],)).fetchone()
    if row is None:
        raise ToolError("no such product", category="not_found", business=True)
    return _product(row)


def rank(request: dict, products: list, preferences: dict | None) -> list:
    """Deterministic filter + rank (pure). Used by the tool and the composer."""
    for p in products:
        if "price" not in p:
            raise ToolError("product records are missing 'price' (catalog schema changed)",
                            category="schema_mismatch")
    budget = request.get("budget")
    need = set(request.get("features") or [])
    prefs = preferences or {}
    like, avoid = set(prefs.get("features") or []), set(prefs.get("avoid") or [])
    keep = [p for p in products
            if p["category"] == request.get("category") and p["in_stock"]
            and (budget is None or p["price"] <= budget) and need <= set(p["features"])]

    def score(p):
        f = set(p["features"])
        return (-(p.get("rating", 0) + 0.5 * len(like & f) - 1.0 * len(avoid & f)),
                p["price"], p["id"])
    return sorted(keep, key=score)[:3]


def rank_candidates(world, args: dict):
    return rank(args["request"], args["products"], args.get("preferences"))


def get_order_status(world, args: dict):
    row = world.conn().execute("SELECT * FROM orders WHERE order_id=?",
                               (args["order_id"],)).fetchone()
    if row is None:
        raise ToolError("no such order", category="not_found", business=True)
    return {"order_id": row["order_id"], "status": row["status"]}


def check_refund_eligibility(world, args: dict):
    row = world.conn().execute("SELECT * FROM orders WHERE order_id=?",
                               (args["order_id"],)).fetchone()
    if row is None:
        raise ToolError("no such order", category="not_found", business=True)
    refunded = world.conn().execute("SELECT 1 FROM refunds WHERE order_id=?",
                                    (args["order_id"],)).fetchone()
    if refunded:
        return {"order_id": row["order_id"], "eligible": False, "reason": "already refunded"}
    return {"order_id": row["order_id"], "eligible": bool(row["refund_eligible"]),
            "reason": "within 30 days of delivery" if row["refund_eligible"]
            else "not delivered or outside the 30 day window"}


def issue_refund(world, args: dict):
    """Side-effecting and idempotent: the key is enforced by a UNIQUE constraint.

    Cooperative (IV02): the SQLite busy wait is bounded by the attempt's
    remaining time, and the deadline is checked immediately before the write,
    so a refund that runs out of time provably did not happen. Once the INSERT
    commits, the refund happened, whatever the clock says."""
    c = world.conn()
    rem = remaining_s()
    if rem is not None:
        c.execute(f"PRAGMA busy_timeout = {max(1, int(rem * 1000))}")
    row = c.execute("SELECT * FROM orders WHERE order_id=?", (args["order_id"],)).fetchone()
    if row is None:
        raise ToolError("no such order", category="not_found", business=True)
    existing = c.execute("SELECT refund_id FROM refunds WHERE idempotency_key=?",
                         (args["idempotency_key"],)).fetchone()
    if existing:
        return {"refund_id": existing[0], "order_id": args["order_id"], "replayed": True}
    if c.execute("SELECT 1 FROM refunds WHERE order_id=?", (args["order_id"],)).fetchone():
        raise ToolError("order already refunded", category="conflict", business=True)
    check_deadline("the refund write")
    try:
        cur = c.execute("INSERT INTO refunds(order_id, amount, idempotency_key) "
                        "VALUES (?,?,?)",
                        (args["order_id"], row["total"], args["idempotency_key"]))
    except sqlite3.OperationalError as e:
        if "locked" not in str(e) and "busy" not in str(e):
            raise
        # The bounded busy wait expired: the INSERT never committed.
        raise ToolError("the refund store stayed locked until the deadline; nothing was "
                        "written", category="deadline") from None
    if world.take_fault("crash_after_refund_write"):
        raise ToolError("connection lost after the write was sent", category="uncertain",
                        transient=False)
    return {"refund_id": cur.lastrowid, "order_id": args["order_id"], "replayed": False}


def reconcile_refund(world, args: dict):
    """Status lookup by the refund's idempotency key (UNIQUE in the refunds store)."""
    row = world.conn().execute("SELECT refund_id, order_id FROM refunds WHERE idempotency_key=?",
                               (args["idempotency_key"],)).fetchone()
    if row is None:
        return None
    return {"refund_id": row[0], "order_id": row[1], "replayed": True}


def registry() -> Registry:
    r = Registry("demo_catalog_v1")
    s = {"type": "object"}
    r.add(ToolSpec("search_catalog", search_catalog,
                   {"type": "object", "required": ["category"], "properties": {
                       "category": {"type": "string"}, "max_price": {"type": ["number", "null"]},
                       "features": {"type": "array", "items": {"type": "string"}}}},
                   PRODUCTS, reads=("catalog",), description="Search products by category, "
                   "price ceiling and required features"))
    r.add(ToolSpec("get_preferences", get_preferences,
                   {"type": "object", "required": ["customer_id"],
                    "properties": {"customer_id": {"type": "string"}}},
                   s, resource_arg="customer_id", reads=("preferences",),
                   description="Saved shopping preferences for a customer"))
    r.add(ToolSpec("get_product_details", get_product_details,
                   {"type": "object", "required": ["product_id"],
                    "properties": {"product_id": {"type": "string"}}},
                   PRODUCT, reads=("catalog",), description="One product by id"))
    r.add(ToolSpec("rank_candidates", rank_candidates,
                   {"type": "object", "required": ["request", "products"],
                    "properties": {"request": REQUEST, "products": {"type": "array"},
                                   "preferences": {"type": ["object", "null"]}}},
                   PRODUCTS, timeout_s=1.0, max_retries=0,
                   description="Pure deterministic filter and rank of candidates"))
    r.add(ToolSpec("get_order_status", get_order_status,
                   {"type": "object", "required": ["order_id"],
                    "properties": {"order_id": {"type": "string"}}},
                   s, resource_arg="order_id", reads=("orders",),
                   description="Shipping status for an order"))
    r.add(ToolSpec("check_refund_eligibility", check_refund_eligibility,
                   {"type": "object", "required": ["order_id"],
                    "properties": {"order_id": {"type": "string"}}},
                   s, resource_arg="order_id", reads=("orders",),
                   predicates={"refund_eligible": {"field": "eligible", "op": "eq",
                                                   "value": True}},
                   description="Whether an order may be refunded"))
    r.add(ToolSpec("issue_refund", issue_refund,
                   {"type": "object", "required": ["order_id", "idempotency_key"],
                    "properties": {"order_id": {"type": "string"},
                                   "idempotency_key": {"type": "string"}}},
                   s, side_effect=True, idempotent=True, resource_arg="order_id",
                   writes=("refunds",), max_retries=0, reconcile=reconcile_refund,
                   isolation="cooperative",
                   description="Refund an order (idempotent by key)"))
    return r
