"""Workflow executions: pinned identity, revisioned checkpoints and a shared budget.

An execution is one pinned workflow attempt at one task (`wfx_…`), distinct
from the task (which can have several runs) and from each run. It pins the
workflow id/version/content hash and activation chosen at entry; a
continuation (clarification answer, restart recovery) creates a new run under
the same execution and resumes at the saved node instead of routing again.

Checkpoint = the execution row. Every durable node outcome and every wait is
written with a compare-and-swap on `revision`, so only one continuation can
advance a waiting execution and a late/stale writer cannot overwrite a newer
or terminal state.

Time: `deadline_ms` is *active* execution time. It pauses while waiting for
the user; a separate clarification expiry (default 24 h) bounds the wait.
Before a segment runs, its wall-clock deadline is persisted. After a crash,
recovery charges the downtime to the interrupted segment (conservative) and
derives a fresh monotonic deadline from what is left. A monotonic clock value
is never persisted, and a clock that moves backwards never adds budget.

Retention: checkpoints keep node output values only under an approved
purpose. Fixture-world executions keep the allow-listed demo values; other
executions keep them only when `workflow.checkpoint_values` is enabled,
otherwise the checkpoint stores names only and is marked non-resumable.
"""
from __future__ import annotations

import threading
import time

from .catalog import dumps, loads, new_id, now_ns
from .families import RevisionConflict as _RevisionConflict

STATES = ("running", "waiting_input", "completed", "failed", "cancelled", "interrupted",
          "uncertain")
NODE_STATES = ("pending", "running", "succeeded", "failed", "skipped", "uncertain")
TERMINAL = ("completed", "failed", "cancelled", "uncertain")
CLARIFICATION_EXPIRY_S = 24 * 3600
CHECKPOINT_EXPIRY_S = 7 * 24 * 3600


class BudgetExceeded(Exception):
    pass


class DeadlineExceeded(BudgetExceeded):
    pass


class RevisionConflict(_RevisionConflict):
    def __init__(self, execution_id: str, expected, actual, state: str | None = None):
        super().__init__(actual)
        self.args = (f"execution {execution_id} is at revision {actual} ({state}); "
                     f"expected {expected}",)
        self.execution_id = execution_id
        self.expected = expected
        self.actual = actual
        self.state = state


class ExecutionBudget:
    """Atomic reservations for model calls, tool attempts and fallbacks + active deadline.

    Every attempt reserves before it dispatches, so parallel branches cannot all
    see the same last slot. The deadline is monotonic within a process; across
    restarts only consumed active milliseconds and a wall deadline persist."""

    KINDS = ("model", "tool", "fallback")

    def __init__(self, limits: dict, consumed: dict | None = None,
                 clock=time.monotonic, wall_ns=time.time_ns):
        consumed = consumed or {}
        self.limits = {"model": int(limits.get("max_model_calls", 8)),
                       "tool": int(limits.get("max_tool_attempts", 16)),
                       "fallback": int(limits.get("max_fallbacks", 1)),
                       "active_ms": int(limits.get("deadline_ms", 15000))}
        self.used = {k: int(consumed.get(k, 0)) for k in self.KINDS}
        self.active_ms = max(0, int(consumed.get("active_ms", 0)))
        self._clock = clock
        self._wall_ns = wall_ns
        self._lock = threading.Lock()
        self._seg_start: float | None = None
        self._deadline: float | None = None
        self.segment_wall_deadline_ns: int | None = None

    def remaining_active_ms(self) -> int:
        return max(0, self.limits["active_ms"] - self.active_ms)

    def start_segment(self) -> int:
        """Begin an active segment. Returns the wall deadline to persist (ns)."""
        rem = self.remaining_active_ms()
        self._seg_start = self._clock()
        self._deadline = self._seg_start + rem / 1000
        self.segment_wall_deadline_ns = self._wall_ns() + rem * 1_000_000
        return self.segment_wall_deadline_ns

    def end_segment(self) -> None:
        if self._seg_start is None:
            return
        spent = max(0.0, self._clock() - self._seg_start) * 1000
        self.active_ms = min(self.limits["active_ms"], self.active_ms + int(round(spent)))
        self._seg_start = self._deadline = None
        self.segment_wall_deadline_ns = None

    def remaining_s(self) -> float:
        if self._deadline is None:
            return self.remaining_active_ms() / 1000
        return max(0.0, self._deadline - self._clock())

    def expired(self) -> bool:
        return self.remaining_s() <= 0

    def check_deadline(self) -> None:
        if self.expired():
            raise DeadlineExceeded(f"workflow deadline {self.limits['active_ms']} ms exhausted")

    def reserve(self, kind: str) -> None:
        with self._lock:
            self.check_deadline()
            if self.used[kind] >= self.limits[kind]:
                raise BudgetExceeded(f"{kind} limit {self.limits[kind]} reached")
            self.used[kind] += 1

    def timeout(self, *bounds) -> float:
        """Effective timeout: min of the given positive bounds and the remaining deadline."""
        vals = [b for b in bounds if b is not None and b > 0]
        return min(vals + [self.remaining_s()])

    def snapshot(self) -> dict:
        active = self.active_ms
        if self._seg_start is not None:
            active = min(self.limits["active_ms"],
                         active + int(max(0.0, self._clock() - self._seg_start) * 1000))
        return {**self.used, "active_ms": active, "limits": dict(self.limits),
                "segment_wall_deadline_ns": self.segment_wall_deadline_ns}

    @staticmethod
    def charge_downtime(saved: dict, now_wall_ns: int) -> dict:
        """Recovery: consume the interrupted segment up to now; never add time back."""
        out = dict(saved)
        limit = int((saved.get("limits") or {}).get("active_ms", 0))
        dl = saved.get("segment_wall_deadline_ns")
        if dl is None:
            return out
        left_ms = max(0, (int(dl) - now_wall_ns) // 1_000_000)
        before = max(0, limit - int(saved.get("active_ms", 0)))
        out["active_ms"] = limit - min(before, left_ms)
        out["segment_wall_deadline_ns"] = None
        return out


class Executions:
    def __init__(self, catalog):
        self.catalog = catalog

    def get(self, execution_id: str) -> dict | None:
        return _row(self.catalog.q1("SELECT * FROM workflow_executions WHERE execution_id=?",
                                    (execution_id,)))

    def for_task(self, task_id: str) -> dict | None:
        return _row(self.catalog.q1("SELECT * FROM workflow_executions WHERE task_id=? "
                                    "ORDER BY created_ns DESC LIMIT 1", (task_id,)))

    def create(self, task_id: str, defn: dict, content_hash: str, activation_id: str | None,
               inp: dict, facts: dict, budget: dict, retention: str, run_id: str,
               versions: dict) -> dict:
        eid = new_id("wfx")
        now = now_ns()
        with self.catalog.tx() as c:
            c.execute("INSERT INTO workflow_executions(execution_id, task_id, workflow_id, "
                      "workflow_version, content_hash, activation_id, state, revision, "
                      "resume_node, input, facts, budget, retention, versions, last_run_id, "
                      "run_count, expires_ns, created_ns, updated_ns) VALUES "
                      "(?,?,?,?,?,?,'running',1,?,?,?,?,?,?,?,1,?,?,?)",
                      (eid, task_id or "", defn["id"], defn["version"], content_hash,
                       activation_id, defn["start"], dumps(inp), dumps(facts), dumps(budget),
                       retention, dumps(versions), run_id,
                       now + CHECKPOINT_EXPIRY_S * 10**9, now, now))
        return self.get(eid)

    def save(self, ex: dict, **fields) -> dict:
        """CAS write at ex['revision']; returns the updated row (revision+1)."""
        cols = {k: (dumps(v) if k in ("node_states", "outputs", "ops", "input", "facts",
                                       "pending", "budget", "versions") and v is not None
                    else v) for k, v in fields.items()}
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.catalog.tx() as c:
            cur = c.execute(f"UPDATE workflow_executions SET {sets}, revision=revision+1, "
                            "updated_ns=? WHERE execution_id=? AND revision=?",
                            (*cols.values(), now_ns(), ex["execution_id"], ex["revision"]))
            if not cur.rowcount:
                row = c.execute("SELECT revision, state FROM workflow_executions WHERE "
                                "execution_id=?", (ex["execution_id"],)).fetchone()
                raise RevisionConflict(ex["execution_id"], ex["revision"],
                                       row["revision"] if row else None,
                                       row["state"] if row else None)
        return self.get(ex["execution_id"])

    def claim_resume(self, execution_id: str, expected_revision: int | None, run_id: str,
                     from_states=("waiting_input",)) -> dict:
        """Only one continuation advances a waiting/interrupted execution."""
        ex = self.get(execution_id)
        if ex is None:
            raise KeyError(execution_id)
        rev = ex["revision"] if expected_revision is None else expected_revision
        if ex["state"] not in from_states or ex["revision"] != rev:
            raise RevisionConflict(execution_id, rev, ex["revision"], ex["state"])
        with self.catalog.tx() as c:
            cur = c.execute("UPDATE workflow_executions SET state='running', "
                            "revision=revision+1, last_run_id=?, run_count=run_count+1, "
                            "updated_ns=? WHERE execution_id=? AND revision=? AND state IN "
                            f"({','.join('?' * len(from_states))})",
                            (run_id, now_ns(), execution_id, rev, *from_states))
            if not cur.rowcount:
                row = c.execute("SELECT revision, state FROM workflow_executions WHERE "
                                "execution_id=?", (execution_id,)).fetchone()
                raise RevisionConflict(execution_id, rev, row["revision"], row["state"])
        return self.get(execution_id)

    def waiting_for_task(self, task_id: str) -> dict | None:
        return _row(self.catalog.q1("SELECT * FROM workflow_executions WHERE task_id=? AND "
                                    "state='waiting_input' ORDER BY updated_ns DESC LIMIT 1",
                                    (task_id,)))


    # -- node attempt authority (IV05) ----------------------------------------
    #
    # A node attempt may publish authorising facts only while its authority is
    # valid. Authority is separate from the checkpoint revision, so a sibling's
    # checkpoint write never invalidates legitimate parallel work. Abandoning a
    # branch, falling back, cancelling, finishing or restarting revokes it
    # durably *before* the competing state is published; the dispatcher checks
    # it in the same transaction that would publish the fact.

    def grant(self, execution_id: str, node_id: str) -> str:
        aid = new_id("auth")
        with self.catalog.tx() as c:
            c.execute("INSERT INTO node_authority VALUES (?,?,?,?,?,?,?)",
                      (aid, execution_id, node_id, "valid", None, now_ns(), None))
        return aid

    def revoke(self, execution_id: str, reason: str, nodes=None) -> int:
        sql = ("UPDATE node_authority SET state='revoked', reason=?, revoked_ns=? WHERE "
               "execution_id=? AND state='valid'")
        args: list = [reason, now_ns(), execution_id]
        if nodes is not None:
            nodes = list(nodes)
            if not nodes:
                return 0
            sql += f" AND node_id IN ({','.join('?' * len(nodes))})"
            args += nodes
        with self.catalog.tx() as c:
            return c.execute(sql, args).rowcount

    def revoke_stale(self, reason: str) -> int:
        """Startup: authority held by any execution that is not running is void."""
        with self.catalog.tx() as c:
            return c.execute(
                "UPDATE node_authority SET state='revoked', reason=?, revoked_ns=? WHERE "
                "state='valid'", (reason, now_ns())).rowcount


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("node_states", "outputs", "ops", "input", "facts", "budget", "versions"):
        d[k] = loads(d[k], {})
    d["pending"] = loads(d["pending"]) if d["pending"] else None
    return d
