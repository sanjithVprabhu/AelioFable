"""Durable logical operations: reserve before dispatch, fenced completion, replay.

One row per (scope, idempotency key). The first caller to insert the row wins
the reservation and must `claim` it (compare-and-swap pending -> running with
a fresh fencing token) before doing any work; every other caller with the
same key and request gets the same operation back (finished response, or
202 + polling), and a different request under the same key is a 409.

States: pending -> running -> succeeded | failed | interrupted | uncertain.

Recovery (IV03): a finished row may be reopened for the same key only when its
`recovery` proves no work escaped — `not_dispatched` (failed before dispatch)
or `rolled_back` (a metadata-only mutation whose transaction rolled back). A
row that dispatched work ends `uncertain` with `recovery = dispatched` unless
its result was recorded; a retry then publishes the recorded or durably
reconstructed outcome under a fresh claim (`reclaim_for_publication`) and
never runs the work again. HTTP status is not a replay-safety signal.
Terminal writes compare the claim token, so a worker that lost ownership
(recovery or a re-claim) cannot publish a result. Nothing here holds a
database transaction while work runs; callers that mutate only metadata can
pass their own transaction connection to `complete` so the mutation, its audit
row and the completion commit together.

Retention: rows are kept for `RETENTION_DAYS` after they finish and are never
purged while pending/running/uncertain, so an in-flight key cannot expire into
a duplicate execution.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

from .catalog import dumps, loads, new_id, now_ns

STATES = ("pending", "running", "succeeded", "failed", "interrupted", "uncertain")
TERMINAL = ("succeeded", "failed", "interrupted", "uncertain")
RETENTION_DAYS = 30
TRANSITIONS = {"pending": ("running", "interrupted"),
               "running": ("succeeded", "failed", "interrupted", "uncertain"),
               "interrupted": ("pending",), "failed": ("pending",),
               "uncertain": ("running",)}
#: Recovery labels that prove no work escaped, so the same key may run again.
NOT_DISPATCHED = "not_dispatched"
ROLLED_BACK = "rolled_back"
REOPENABLE = (NOT_DISPATCHED, ROLLED_BACK)
#: The operation dispatched work; its outcome must come from durable evidence.
DISPATCHED = "dispatched"


class IdempotencyConflict(Exception):
    def __init__(self, op: dict):
        super().__init__("this Idempotency-Key was already used with a different request")
        self.op = op


class Fenced(Exception):
    """The caller no longer owns the operation (stale claim token)."""


def request_hash(scope: str, payload) -> str:
    body = json.dumps({"scope": scope, "payload": payload}, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def op_dict(r) -> dict | None:
    if r is None:
        return None
    return {"operation_id": r["operation_id"], "scope": r["scope"], "state": r["state"],
            "reserved": loads(r["reserved"], {}), "ref": r["ref"],
            "http_status": r["http_status"], "response": loads(r["response"]),
            "error": loads(r["error"]), "recovery": r["recovery"],
            "attempts": r["claim_count"], "created_ns": r["created_ns"],
            "updated_ns": r["updated_ns"], "finished_ns": r["finished_ns"],
            "poll": f"/api/v1/operations/{r['operation_id']}"}


class Operations:
    def __init__(self, catalog):
        self.catalog = catalog

    def reserve(self, scope: str, key: str, payload, reserved: dict | None = None,
                ref: str | None = None, replay_safe: bool = False) -> tuple[dict, bool]:
        """Atomically reserve (scope, key). Returns (operation, won)."""
        h = request_hash(scope, payload)
        oid = new_id("opn")
        now = now_ns()
        with self.catalog.tx() as c:
            cur = c.execute(
                "INSERT INTO operations(operation_id, scope, idempotency_key, request_hash, "
                "state, reserved, ref, replay_safe, created_ns, updated_ns) VALUES "
                "(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope, idempotency_key) DO NOTHING",
                (oid, scope, key, h, "pending", dumps(reserved or {}), ref, int(replay_safe),
                 now, now))
            if cur.rowcount:
                return op_dict(c.execute("SELECT * FROM operations WHERE operation_id=?",
                                         (oid,)).fetchone()), True
            row = c.execute("SELECT * FROM operations WHERE scope=? AND idempotency_key=?",
                            (scope, key)).fetchone()
            if row["request_hash"] != h:
                raise IdempotencyConflict(op_dict(row))
            # Reopen only on proof that no work escaped: never dispatched, or a
            # metadata-only mutation whose transaction rolled back. An error
            # status alone says nothing about whether the work already ran.
            retry = row["state"] in ("interrupted", "failed") and \
                row["recovery"] in REOPENABLE
            if retry:
                c.execute("UPDATE operations SET state='pending', claim_token=NULL, "
                          "recovery=NULL, response=NULL, error=NULL, http_status=NULL, "
                          "updated_ns=? WHERE operation_id=? AND state=?",
                          (now, row["operation_id"], row["state"]))
                return op_dict(c.execute("SELECT * FROM operations WHERE operation_id=?",
                                         (row["operation_id"],)).fetchone()), True
            return op_dict(row), False

    def claim(self, operation_id: str) -> str | None:
        token = secrets.token_hex(12)
        with self.catalog.tx() as c:
            cur = c.execute("UPDATE operations SET state='running', claim_token=?, "
                            "claim_count=claim_count+1, updated_ns=? WHERE operation_id=? AND "
                            "state='pending'", (token, now_ns(), operation_id))
        return token if cur.rowcount else None

    def reclaim_for_publication(self, operation_id: str) -> str | None:
        """Take ownership of an `uncertain` operation to publish its recorded outcome.

        Only the publication step runs under the new token; callers must not
        dispatch the original work again. The previous token is fenced."""
        token = secrets.token_hex(12)
        with self.catalog.tx() as c:
            cur = c.execute("UPDATE operations SET state='running', claim_token=?, "
                            "claim_count=claim_count+1, updated_ns=? WHERE operation_id=? AND "
                            "state='uncertain'", (token, now_ns(), operation_id))
        return token if cur.rowcount else None

    def update_reserved(self, operation_id: str, token: str, reserved: dict,
                        ref: str | None = None) -> None:
        with self.catalog.tx() as c:
            row = c.execute("SELECT reserved FROM operations WHERE operation_id=? AND "
                            "claim_token=? AND state='running'", (operation_id, token)).fetchone()
            if row is None:
                raise Fenced(operation_id)
            merged = {**loads(row["reserved"], {}), **reserved}
            c.execute("UPDATE operations SET reserved=?, ref=COALESCE(?, ref), updated_ns=? "
                      "WHERE operation_id=?", (dumps(merged), ref, now_ns(), operation_id))

    def _finish(self, c, operation_id, token, state, response, http_status, error, recovery):
        cur = c.execute("UPDATE operations SET state=?, response=?, http_status=?, error=?, "
                        "recovery=?, finished_ns=?, updated_ns=? WHERE operation_id=? AND "
                        "claim_token=? AND state='running'",
                        (state, None if response is None else dumps(response), http_status,
                         None if error is None else dumps(error), recovery, now_ns(), now_ns(),
                         operation_id, token))
        if not cur.rowcount:
            raise Fenced(operation_id)

    def complete(self, operation_id: str, token: str, response, http_status: int = 200,
                 conn=None) -> None:
        if conn is not None:
            self._finish(conn, operation_id, token, "succeeded", response, http_status, None,
                         None)
            return
        with self.catalog.tx() as c:
            self._finish(c, operation_id, token, "succeeded", response, http_status, None, None)

    def fail(self, operation_id: str, token: str, error, http_status: int = 500,
             state: str = "failed", recovery: str | None = None) -> None:
        with self.catalog.tx() as c:
            self._finish(c, operation_id, token, state, None, http_status, error, recovery)

    def get(self, operation_id: str) -> dict | None:
        return op_dict(self.catalog.q1("SELECT * FROM operations WHERE operation_id=?",
                                       (operation_id,)))

    def by_ref(self, ref: str) -> dict | None:
        return op_dict(self.catalog.q1("SELECT * FROM operations WHERE ref=? ORDER BY "
                                       "created_ns DESC LIMIT 1", (ref,)))

    def wait(self, operation_id: str, timeout_s: float, step_s: float = 0.02) -> dict:
        deadline = time.monotonic() + max(0.0, timeout_s)
        while True:
            op = self.get(operation_id)
            if op["state"] in TERMINAL or time.monotonic() >= deadline:
                return op
            time.sleep(step_s)

    def recover(self) -> dict:
        """Startup recovery: nothing claimed by a dead process may stay pending/running.

        Never-claimed reservations were not dispatched and may be retried with
        the same key. Running ones are marked interrupted with their reserved
        entities; whether their effect happened is decided by the entity's own
        recovery (run interruption, receipt reconciliation), not by this table.
        """
        now = now_ns()
        with self.catalog.tx() as c:
            a = c.execute("UPDATE operations SET state='interrupted', recovery='not_dispatched',"
                          " claim_token=NULL, finished_ns=?, updated_ns=? WHERE state='pending'",
                          (now, now)).rowcount
            # Running rows that recorded a dispatch milestone may have done
            # their work: `uncertain`, so a retry publishes durable evidence
            # instead of re-running. Without the milestone the work never
            # started.
            d = c.execute("UPDATE operations SET state='uncertain', claim_token=NULL, "
                          "recovery=?, finished_ns=?, updated_ns=? WHERE state='running' AND "
                          "json_extract(reserved, '$.dispatched_ns') IS NOT NULL",
                          (f"{DISPATCHED}: process stopped after dispatch", now, now)).rowcount
            u = c.execute("UPDATE operations SET state='interrupted', recovery=?, "
                          "claim_token=NULL, finished_ns=?, updated_ns=? WHERE state='running' "
                          "AND scope='playground.message'", (NOT_DISPATCHED, now, now)).rowcount
            b = c.execute("UPDATE operations SET state='interrupted', claim_token=NULL, "
                          "recovery='process stopped while running; see reserved entities for "
                          "the recovered outcome', finished_ns=?, updated_ns=? "
                          "WHERE state='running'", (now, now)).rowcount
        return {"not_dispatched": a + u, "dispatched_uncertain": d, "interrupted_running": b}

    def purge(self, now: int | None = None) -> int:
        cutoff = (now or now_ns()) - RETENTION_DAYS * 86400 * 10**9
        with self.catalog.tx() as c:
            return c.execute("DELETE FROM operations WHERE state IN ('succeeded','failed',"
                             "'interrupted') AND finished_ns IS NOT NULL AND finished_ns < ?",
                             (cutoff,)).rowcount
