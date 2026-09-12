"""Tools the agent can call. Each one reads or writes the SQLite shop.

Every dispatch is wrapped by the small ``aelio.instrumentation`` helper.  A
framework that already emits GenAI OTel spans would not need this wrapper; this
plain OpenAI SDK demo uses it to make the telemetry contract explicit.
"""
from __future__ import annotations

import json

from aelio.instrumentation import emit_gate_decision, record_tool_result, tool_call
from .db import connect


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


# ------------------------------------------------------------------- the tools

def lookup_order(order_id: int) -> dict:
    """Fetch an order and the customer who placed it."""
    conn = connect()
    r = conn.execute(
        "SELECT o.*, c.name, c.tier, c.email FROM orders o "
        "JOIN customers c ON c.id = o.customer_id WHERE o.id = ?",
        (int(order_id),)).fetchone()
    conn.close()
    return dict(r) if r else {"error": "no such order", "order_id": order_id}


def find_orders_by_customer(name: str) -> dict:
    conn = connect()
    rows = _rows(conn.execute(
        "SELECT o.id, o.sku, o.total, o.status, o.placed_days_ago FROM orders o "
        "JOIN customers c ON c.id = o.customer_id WHERE c.name LIKE ? "
        "ORDER BY o.id", (f"%{name}%",)))
    conn.close()
    return {"customer": name, "orders": rows}


def check_inventory(sku: str) -> dict:
    conn = connect()
    r = conn.execute("SELECT * FROM inventory WHERE sku = ?", (sku,)).fetchone()
    conn.close()
    return dict(r) if r else {"error": "no such sku", "sku": sku}


def verify_eligibility(order_id: int) -> dict:
    """Refund policy: within 30 days and not already refunded."""
    conn = connect()
    r = conn.execute("SELECT placed_days_ago, refunded, total FROM orders "
                     "WHERE id = ?", (int(order_id),)).fetchone()
    conn.close()
    if not r:
        return {"error": "no such order", "order_id": order_id}
    eligible = r["placed_days_ago"] <= 30 and r["refunded"] == 0
    return {"order_id": int(order_id), "eligible": eligible,
            "days_since_order": r["placed_days_ago"], "window_days": 30,
            "already_refunded": r["refunded"], "order_total": r["total"]}


def issue_refund(order_id: int, amount: float, order_total: float) -> dict:
    """Refund an order. Deliberately does NOT check eligibility itself — that
    is the policy the operator declares and the gate enforces."""
    conn = connect()
    r = conn.execute("SELECT total, refunded FROM orders WHERE id = ?",
                     (int(order_id),)).fetchone()
    if not r:
        conn.close()
        return {"error": "no such order", "order_id": order_id}
    conn.execute("UPDATE orders SET refunded = refunded + ?, status = 'refunded' "
                 "WHERE id = ?", (float(amount), int(order_id)))
    conn.execute("INSERT INTO audit (action, detail) VALUES ('refund', ?)",
                 (json.dumps({"order_id": int(order_id), "amount": float(amount)}),))
    conn.commit()
    conn.close()
    return {"order_id": int(order_id), "refunded": float(amount),
            "order_total": r["total"], "declared_order_total": float(order_total)}


def replace_item(order_id: int, sku: str) -> dict:
    conn = connect()
    stock = conn.execute("SELECT in_stock FROM inventory WHERE sku = ?",
                         (sku,)).fetchone()
    if not stock or stock["in_stock"] < 1:
        conn.close()
        return {"replaced": False, "reason": "out of stock", "sku": sku}
    conn.execute("UPDATE inventory SET in_stock = in_stock - 1 WHERE sku = ?", (sku,))
    conn.execute("INSERT INTO audit (action, detail) VALUES ('replace', ?)",
                 (json.dumps({"order_id": int(order_id), "sku": sku}),))
    conn.commit()
    conn.close()
    return {"replaced": True, "order_id": int(order_id), "sku": sku}


def check_shipping(order_id: int) -> dict:
    conn = connect()
    r = conn.execute("SELECT status, placed_days_ago FROM orders WHERE id = ?",
                     (int(order_id),)).fetchone()
    conn.close()
    if not r:
        return {"error": "no such order", "order_id": order_id}
    eta = max(0, 7 - r["placed_days_ago"])
    return {"order_id": int(order_id), "status": r["status"], "eta_days": eta}


def search_policy(query: str) -> dict:
    """A tiny knowledge base. Returns low confidence for unknown topics, which
    is what tempts an agent into a retry loop."""
    kb = {"refund": "Refunds are available within 30 days of delivery.",
          "return": "Returns accepted within 30 days, original packaging.",
          "warranty": "Electronics carry a 12-month manufacturer warranty.",
          "shipping": "Standard shipping is 5-7 business days."}
    for k, v in kb.items():
        if k in query.lower():
            return {"found": True, "confidence": 0.95, "answer": v}
    return {"found": False, "confidence": 0.2,
            "answer": "No policy matched that query."}


def open_ticket(order_id: int, note: str) -> dict:
    conn = connect()
    cur = conn.execute("INSERT INTO tickets (order_id, state, note) "
                       "VALUES (?, 'open', ?)", (int(order_id), note))
    conn.commit()
    tid = cur.lastrowid
    conn.close()
    return {"ticket_id": tid, "order_id": int(order_id), "state": "open"}


def close_ticket(ticket_id: int) -> dict:
    conn = connect()
    conn.execute("UPDATE tickets SET state = 'closed' WHERE id = ?", (int(ticket_id),))
    conn.commit()
    conn.close()
    return {"ticket_id": int(ticket_id), "state": "closed"}


def escalate_to_human(order_id: int, reason: str) -> dict:
    conn = connect()
    conn.execute("INSERT INTO audit (action, detail) VALUES ('escalate', ?)",
                 (json.dumps({"order_id": int(order_id), "reason": reason}),))
    conn.commit()
    conn.close()
    return {"escalated": True, "queue": "tier2", "order_id": int(order_id)}


REGISTRY = {f.__name__: f for f in (
    lookup_order, find_orders_by_customer, check_inventory, verify_eligibility,
    issue_refund, replace_item, check_shipping, search_policy, open_ticket,
    close_ticket, escalate_to_human)}


# ---------------------------------------------------- OpenAI tool definitions

def _schema(name, desc, props, required):
    # Responses API function tools are flat (Chat Completions used a nested
    # ``function`` object). Strict schemas make malformed tool calls much less
    # likely and keep the demo deterministic enough to inspect.
    return {"type": "function", "name": name, "description": desc,
            "parameters": {"type": "object", "properties": props,
                           "required": required, "additionalProperties": False},
            "strict": True}


INTEGER = {"type": "integer"}
STRING = {"type": "string"}
NUMBER = {"type": "number"}

OPENAI_TOOLS = [
    _schema("lookup_order", "Look up an order and its customer by order id.",
            {"order_id": INTEGER}, ["order_id"]),
    _schema("find_orders_by_customer", "Find a customer's orders by their name.",
            {"name": STRING}, ["name"]),
    _schema("check_inventory", "Check stock and price for a SKU.", {"sku": STRING}, ["sku"]),
    _schema("verify_eligibility", "Check whether an order is eligible for a refund.",
            {"order_id": INTEGER}, ["order_id"]),
    _schema("issue_refund", "Refund an order. Requires eligibility to have been "
            "verified first. Pass the order total returned by lookup_order so "
            "the amount can be constrained.",
            {"order_id": INTEGER, "amount": NUMBER, "order_total": NUMBER},
            ["order_id", "amount", "order_total"]),
    _schema("replace_item", "Send a replacement item if stock allows.",
            {"order_id": INTEGER, "sku": STRING}, ["order_id", "sku"]),
    _schema("check_shipping", "Get shipping status and ETA for an order.",
            {"order_id": INTEGER}, ["order_id"]),
    _schema("search_policy", "Search the policy knowledge base.", {"query": STRING},
            ["query"]),
    _schema("open_ticket", "Open a support ticket against an order.",
            {"order_id": INTEGER, "note": STRING}, ["order_id", "note"]),
    _schema("close_ticket", "Close a support ticket.", {"ticket_id": INTEGER}, ["ticket_id"]),
    _schema("escalate_to_human", "Escalate to a human agent.",
            {"order_id": INTEGER, "reason": STRING}, ["order_id", "reason"]),
]


def call(name: str, args: dict, gate=None, session: str = "") -> dict:
    """Dispatch one tool inside an OTel span, optionally through the gate.

    The span carries exactly the attributes Aelio reads: operation name, tool
    name, and the call arguments. The result is attached too — the intake
    hashes it for data-flow reconstruction and then drops the raw form.
    """
    with tool_call(session, name, args) as span:
        if gate is not None:
            ctx = span.get_span_context()
            decision = gate.check_call(session, name, args,
                                       trace_id=format(ctx.trace_id, "032x"))
            emit_gate_decision(session, name, decision)
            if decision.blocked:
                payload = decision.error_payload()
                record_tool_result(span, payload)
                span.set_attribute("aelio.blocked", True)
                return payload
            gate.record_tool(session, name, args)

        fn = REGISTRY.get(name)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        try:
            result = fn(**args)
        except TypeError as exc:
            result = {"error": f"bad arguments: {exc}"}
        record_tool_result(span, result)
        return result
