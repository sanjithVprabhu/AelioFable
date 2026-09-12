"""A real little business on SQLite, so the agent's tools do real work.

Orders, customers, inventory and tickets — enough state that tool calls read
and write something, arguments carry meaningful ids and amounts, and the
resulting traces look like a production agent rather than a mock.
"""
from __future__ import annotations

import os
import random
import sqlite3

DB_PATH = os.environ.get("SHOP_DB", "demo/shopapp/shop.db")

SCHEMA = """
CREATE TABLE customers (
  id INTEGER PRIMARY KEY, name TEXT, email TEXT, tier TEXT, joined TEXT);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY, customer_id INTEGER, sku TEXT, qty INTEGER,
  total REAL, status TEXT, placed_days_ago INTEGER, refunded REAL DEFAULT 0);
CREATE TABLE inventory (
  sku TEXT PRIMARY KEY, name TEXT, price REAL, in_stock INTEGER);
CREATE TABLE tickets (
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER, state TEXT,
  note TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT, detail TEXT,
  at TEXT DEFAULT CURRENT_TIMESTAMP);
"""

CATALOG = [
    ("TV-55", "55-inch OLED television", 1299.00, 8),
    ("LAP-14", "14-inch ultrabook", 1548.79, 5),
    ("CAM-X2", "Mirrorless camera body", 899.50, 0),
    ("HDP-9", "Over-ear headphones", 249.00, 14),
    ("SPK-M", "Portable speaker", 129.99, 0),
    ("WCH-3", "Smart watch", 379.00, 2),
    ("KBD-7", "Mechanical keyboard", 159.00, 21),
]
NAMES = ["Asha Menon", "Rahul Iyer", "Priya Nair", "Vikram Shah", "Neha Reddy",
         "Arjun Rao", "Divya Pillai", "Karan Mehta", "Sneha Joshi", "Rohan Das"]
TIERS = ["basic", "basic", "basic", "plus", "premium"]
STATUSES = ["delivered", "delivered", "shipped", "in_transit", "delayed"]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def seed(force: bool = False) -> str:
    """Create and populate the database. Deterministic, so demos repeat."""
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    if os.path.exists(DB_PATH):
        if not force:
            return DB_PATH
        os.remove(DB_PATH)
    rng = random.Random(20260905)
    conn = connect()
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO inventory VALUES (?,?,?,?)", CATALOG)
    for i, name in enumerate(NAMES, start=1):
        conn.execute("INSERT INTO customers VALUES (?,?,?,?,?)",
                     (1000 + i, name, name.split()[0].lower() + "@example.com",
                      rng.choice(TIERS), "2025-0%d-1%d" % (rng.randint(1, 9), i)))
    oid = 88400
    for _ in range(40):
        oid += rng.randint(1, 9)
        sku, _n, price, _s = rng.choice(CATALOG)
        qty = rng.randint(1, 3)
        conn.execute(
            "INSERT INTO orders (id, customer_id, sku, qty, total, status, "
            "placed_days_ago) VALUES (?,?,?,?,?,?,?)",
            (oid, 1000 + rng.randint(1, len(NAMES)), sku, qty,
             round(price * qty, 2), rng.choice(STATUSES),
             rng.choice([1, 2, 4, 7, 12, 19, 26, 33, 45])))
    conn.commit()
    conn.close()
    return DB_PATH


def summary() -> dict:
    conn = connect()
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    out = {"orders": q("SELECT count(*) FROM orders"),
           "customers": q("SELECT count(*) FROM customers"),
           "skus": q("SELECT count(*) FROM inventory"),
           "out_of_stock": q("SELECT count(*) FROM inventory WHERE in_stock = 0"),
           "refunded": q("SELECT coalesce(sum(refunded),0) FROM orders"),
           "tickets": q("SELECT count(*) FROM tickets"),
           "sample_orders": [dict(r) for r in conn.execute(
               "SELECT id, customer_id, sku, total, status, placed_days_ago "
               "FROM orders ORDER BY id LIMIT 6")]}
    conn.close()
    return out


if __name__ == "__main__":
    import json
    print("seeded", seed(force=True))
    print(json.dumps(summary(), indent=1))
