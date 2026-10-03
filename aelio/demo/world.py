"""The isolated fixture world: catalog, preferences, orders, refunds (SQLite).

Each world is its own SQLite file. The playground uses `<workspace>/demo/world.sqlite`;
every experiment case gets a fresh copy in a temporary directory, so baseline
and candidate see equivalent, independent worlds and no evaluation can touch
the playground's (or anybody's real) business state.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
from importlib import resources

FIXTURE = "world_v1.json"


def fixture() -> dict:
    with resources.files("aelio.demo").joinpath("fixtures", FIXTURE).open() as f:
        return json.load(f)


def catalog_snapshot(version: str = "demo_catalog_v1") -> dict:
    """Products by id for a catalog version (evaluator ground truth)."""
    fx = fixture()
    if fx["catalog_version"] != version:
        raise KeyError(f"unknown catalog version {version!r}")
    return {p["id"]: p for p in fx["products"]}


class World:
    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self.faults: dict[str, int | bool] = {}
        self._fault_lock = threading.Lock()
        new = not os.path.exists(path)
        if new:
            self._create()

    @classmethod
    def copy_of(cls, src: "World", dest_dir: str) -> "World":
        dest = os.path.join(dest_dir, "world.sqlite")
        src_conn = sqlite3.connect(src.path)
        dst_conn = sqlite3.connect(dest)
        src_conn.backup(dst_conn)
        src_conn.close()
        dst_conn.close()
        return cls(dest)

    @classmethod
    def fresh(cls, dest_dir: str) -> "World":
        os.makedirs(dest_dir, exist_ok=True)
        return cls(os.path.join(dest_dir, "world.sqlite"))

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            self._local.c = c
        return c

    def _create(self) -> None:
        fx = fixture()
        c = sqlite3.connect(self.path)
        c.executescript("""
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE products (id TEXT PRIMARY KEY, name TEXT, category TEXT, price REAL,
  in_stock INTEGER, features TEXT, rating REAL);
CREATE TABLE customers (customer_id TEXT PRIMARY KEY, preferences TEXT);
CREATE TABLE orders (order_id TEXT PRIMARY KEY, customer_id TEXT, status TEXT, total REAL,
  delivered_days_ago INTEGER, refund_eligible INTEGER);
CREATE TABLE refunds (refund_id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
  amount REAL NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, created TEXT DEFAULT CURRENT_TIMESTAMP);
""")
        c.execute("INSERT INTO meta VALUES ('catalog_version', ?)", (fx["catalog_version"],))
        for p in fx["products"]:
            c.execute("INSERT INTO products VALUES (?,?,?,?,?,?,?)",
                      (p["id"], p["name"], p["category"], p["price"], int(p["in_stock"]),
                       json.dumps(p["features"]), p["rating"]))
        for cu in fx["customers"]:
            c.execute("INSERT INTO customers VALUES (?,?)",
                      (cu["customer_id"], json.dumps(cu["preferences"])))
        for o in fx["orders"]:
            c.execute("INSERT INTO orders VALUES (?,?,?,?,?,?)",
                      (o["order_id"], o["customer_id"], o["status"], o["total"],
                       o["delivered_days_ago"], int(o["refund_eligible"])))
        c.commit()
        c.close()

    def catalog_version(self) -> str:
        return self.conn().execute("SELECT value FROM meta WHERE key='catalog_version'"
                                   ).fetchone()[0]

    def categories(self) -> list[str]:
        return [r[0] for r in self.conn().execute(
            "SELECT DISTINCT category FROM products ORDER BY category")]

    def take_fault(self, name: str) -> bool:
        """Consume one occurrence of a configured fault (thread-safe)."""
        with self._fault_lock:
            v = self.faults.get(name)
            if not v:
                return False
            if v is True:
                return True
            self.faults[name] = v - 1
            return True

    def has_fault(self, name: str) -> bool:
        return bool(self.faults.get(name))

    def refunds(self) -> list[dict]:
        return [dict(r) for r in self.conn().execute("SELECT * FROM refunds ORDER BY refund_id")]

    def remove(self) -> None:
        c = getattr(self._local, "c", None)
        if c:
            c.close()
        shutil.rmtree(os.path.dirname(self.path), ignore_errors=True)
