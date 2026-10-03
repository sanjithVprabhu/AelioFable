"""Shared policy decision core for the platform dispatcher and the MCP gate.

One rule evaluator, one fact model, one predicate language:

* A *fact* is a successful, typed business predicate observed on a tool result,
  scoped to (task, resource) and bound to the tool schema version and time.
  Only a completed call whose result passes a declared predicate creates one.
  An RPC error, `isError: true`, a transport failure, an empty or malformed
  result, or prose saying "verified" never does. No model reads prose to decide.
* Predicates are allow-listed JSON selectors (`a.b[0].c`) with typed operators
  (`eq ne in gt gte lt lte exists`). Types are strict: `"true"` is not `true`.
* Scope: a missing task or resource is *unknown*, never a wildcard. An
  enforcing protected action with unknown scope is blocked with the reason.
* Facts expire (`max_age_s`), can be revoked, and are invalid across an
  incompatible tool schema version.

Rule types (platform form): `requires_predicate {tool, predicate, max_age_s}`,
`deny_tool {tool}`, `max_calls {tool, limit}` (enforceable) and
`eventually {tool}` (detection only).
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass

PREDICATE_OPS = ("eq", "ne", "in", "gt", "gte", "lt", "lte", "exists")
_SELECTOR = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[\d+\])*$")
_TOKEN = re.compile(r"\.?([A-Za-z_]\w*)|\[(\d+)\]")


def select(obj, path: str):
    """(found, value) for an allow-listed selector; no wildcards, no expressions."""
    if not isinstance(path, str) or not _SELECTOR.match(path):
        raise ValueError(f"invalid selector {path!r}")
    cur = obj
    for name, idx in _TOKEN.findall(path):
        if name:
            if not isinstance(cur, dict) or name not in cur:
                return False, None
            cur = cur[name]
        else:
            i = int(idx)
            if not isinstance(cur, list) or i >= len(cur):
                return False, None
            cur = cur[i]
    return True, cur


def _same_type(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return True
    return type(a) is type(b)


def validate_predicate(pred) -> list[str]:
    if callable(pred):
        return []
    if not isinstance(pred, dict):
        return ["predicate must be an object"]
    if "all" in pred:
        if not isinstance(pred["all"], list) or not pred["all"]:
            return ["all: non-empty list required"]
        return [e for p in pred["all"] for e in validate_predicate(p)]
    errs = []
    try:
        select({}, pred.get("field"))
    except ValueError as e:
        errs.append(f"field: {e}")
    op = pred.get("op", "eq")
    if op not in PREDICATE_OPS:
        errs.append(f"op: one of {', '.join(PREDICATE_OPS)}")
    if op != "exists" and "value" not in pred:
        errs.append("value: required")
    if op in ("gt", "gte", "lt", "lte") and (isinstance(pred.get("value"), bool) or
                                             not isinstance(pred.get("value"), (int, float))):
        errs.append("value: ordered comparisons need a number")
    if op == "in" and not isinstance(pred.get("value"), list):
        errs.append("value: `in` needs a list")
    return errs


def predicate_passes(pred, result) -> bool:
    """True only for a structured result that satisfies the typed predicate."""
    if callable(pred):
        try:
            return pred(result) is True
        except Exception:  # noqa: BLE001 - a crashing predicate establishes nothing
            return False
    if not isinstance(result, (dict, list)):
        return False
    if "all" in pred:
        return all(predicate_passes(p, result) for p in pred["all"])
    found, v = select(result, pred["field"])
    op = pred.get("op", "eq")
    if op == "exists":
        return found and v is not None
    if not found or v is None:
        return False
    want = pred.get("value")
    if op == "in":
        return any(_same_type(v, w) and v == w for w in want)
    if not _same_type(v, want):
        return False
    return {"eq": v == want, "ne": v != want,
            "gt": op == "gt" and v > want, "gte": op == "gte" and v >= want,
            "lt": op == "lt" and v < want, "lte": op == "lte" and v <= want}[op]


def mcp_structured(msg: dict):
    """The structured result of an MCP tools/call response, or None.

    None for a JSON-RPC error, `isError: true`, or a result with neither
    `structuredContent` nor a single JSON-object text block. Prose is None."""
    if not isinstance(msg, dict) or "error" in msg or not isinstance(msg.get("result"), dict):
        return None
    res = msg["result"]
    if res.get("isError") is True:
        return None
    if isinstance(res.get("structuredContent"), dict):
        return res["structuredContent"]
    content = res.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict) \
            and content[0].get("type") == "text":
        try:
            obj = json.loads(content[0].get("text") or "")
        except (TypeError, ValueError):
            return None
        return obj if isinstance(obj, dict) else None
    return None


def mcp_completed(msg: dict) -> bool:
    """RPC succeeded and the tool did not report an error (no business meaning)."""
    return isinstance(msg, dict) and "error" not in msg and isinstance(msg.get("result"), dict) \
        and msg["result"].get("isError") is not True


def normalize_resource(kind: str | None, value) -> str | None:
    """A declared resource id, normalised; missing/empty is None (never a wildcard)."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    s = str(value).strip()
    if not s:
        return None
    return f"{kind}:{s}" if kind else s


@dataclass
class Verdict:
    ok: bool
    reason: str
    unknown: bool = False


MISSING_TASK = "task identity unknown: a prerequisite cannot be satisfied"
MISSING_RESOURCE = "has no resource scope: prerequisite cannot be checked"


def is_missing_scope(reason: str | None) -> bool:
    return bool(reason) and (reason == MISSING_TASK or reason.endswith(MISSING_RESOURCE))


def evaluate_rule(rule: dict, *, task_id: str | None, tool: str, resource: str | None,
                  calls_so_far: int, has_fact) -> Verdict:
    """Pure decision for one rule. `has_fact(task, resource, predicate, max_age_s)`."""
    t = rule.get("type")
    if rule.get("tool") != tool or t == "eventually":
        return Verdict(True, "")
    if t == "deny_tool":
        return Verdict(False, f"{tool} is denied by policy")
    if t == "max_calls":
        if calls_so_far >= int(rule["limit"]):
            return Verdict(False, f"{tool} already called {calls_so_far} times in this task "
                                  f"(limit {rule['limit']})")
        return Verdict(True, "")
    if t == "requires_predicate":
        if not task_id:
            return Verdict(False, MISSING_TASK, unknown=True)
        if not resource:
            return Verdict(False, f"{tool} {MISSING_RESOURCE}", unknown=True)
        if has_fact(task_id, resource, rule["predicate"], rule.get("max_age_s")):
            return Verdict(True, "")
        return Verdict(False, f"{tool} on {resource} requires a successful "
                              f"{rule['predicate']} check for this task and resource")
    return Verdict(True, "")


class FactStore:
    """Durable scoped facts for adapters without the platform catalog (e.g. MCP).

    `path=":memory:"` keeps the same semantics without restart continuity and
    says so (`durable` is False)."""

    SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
  fact_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, resource TEXT NOT NULL,
  tool TEXT NOT NULL, predicate TEXT NOT NULL, schema_version TEXT, rule_id TEXT,
  run_id TEXT, trace_id TEXT, created_ns INTEGER NOT NULL, revoked_ns INTEGER,
  revoked_reason TEXT);
CREATE INDEX IF NOT EXISTS facts_scope ON facts(task_id, resource, predicate);
CREATE TABLE IF NOT EXISTS receipts (
  receipt_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, resource TEXT, tool TEXT NOT NULL,
  outcome TEXT NOT NULL, detail TEXT, run_id TEXT, trace_id TEXT, created_ns INTEGER NOT NULL);
"""

    def __init__(self, path: str = ":memory:", clock=time.time_ns):
        self.path = path
        self.durable = path != ":memory:"
        self._clock = clock
        self._lock = threading.Lock()
        self._c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._c.row_factory = sqlite3.Row
        self._c.executescript(self.SCHEMA)

    def record(self, task_id, resource, tool, predicate, schema_version=None, rule_id=None,
               run_id=None, trace_id=None) -> None:
        if not task_id or not resource:
            return
        with self._lock:
            self._c.execute("INSERT INTO facts(task_id, resource, tool, predicate, "
                            "schema_version, rule_id, run_id, trace_id, created_ns) VALUES "
                            "(?,?,?,?,?,?,?,?,?)", (task_id, resource, tool, predicate,
                                                    schema_version, rule_id, run_id, trace_id,
                                                    self._clock()))

    def receipt(self, task_id, resource, tool, outcome, detail=None, run_id=None,
                trace_id=None) -> None:
        with self._lock:
            self._c.execute("INSERT INTO receipts(task_id, resource, tool, outcome, detail, "
                            "run_id, trace_id, created_ns) VALUES (?,?,?,?,?,?,?,?)",
                            (task_id, resource, tool, outcome, detail, run_id, trace_id,
                             self._clock()))

    def has(self, task_id, resource, predicate, max_age_s=None, schema_version=None,
            rule_id=None) -> bool:
        if not task_id or not resource:
            return False
        cutoff = self._clock() - int(max_age_s * 1e9) if max_age_s else None
        sql = ("SELECT 1 FROM facts WHERE task_id=? AND resource=? AND predicate=? AND "
               "revoked_ns IS NULL")
        args: list = [task_id, resource, predicate]
        if cutoff is not None:
            sql += " AND created_ns >= ?"
            args.append(cutoff)
        if schema_version is not None:
            sql += " AND schema_version IS ?"
            args.append(schema_version)
        if rule_id is not None:
            sql += " AND rule_id IS ?"
            args.append(rule_id)
        with self._lock:
            return self._c.execute(sql + " LIMIT 1", args).fetchone() is not None

    def any_for_task(self, task_id, predicate, rule_id=None) -> bool:
        sql, args = ("SELECT 1 FROM facts WHERE task_id=? AND predicate=? AND revoked_ns IS NULL",
                     [task_id, predicate])
        if rule_id is not None:
            sql += " AND rule_id IS ?"
            args.append(rule_id)
        with self._lock:
            return self._c.execute(sql + " LIMIT 1", args).fetchone() is not None

    def revoke(self, task_id=None, resource=None, predicate=None, reason="revoked") -> int:
        sql, args = "UPDATE facts SET revoked_ns=?, revoked_reason=? WHERE revoked_ns IS NULL", \
            [self._clock(), reason]
        for col, v in (("task_id", task_id), ("resource", resource), ("predicate", predicate)):
            if v is not None:
                sql += f" AND {col}=?"
                args.append(v)
        with self._lock:
            return self._c.execute(sql, args).rowcount

    def receipts(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._c.execute("SELECT * FROM receipts ORDER BY "
                                                     "receipt_id")]

    def close(self) -> None:
        self._c.close()
