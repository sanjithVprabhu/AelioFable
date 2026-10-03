"""Durable background jobs with bounded concurrency, budgets and cancellation.

States: pending -> running -> succeeded | failed | cancelled | interrupted,
with `cancelling` while a cancel request waits for the current step. Every
transition is persisted. After a restart, jobs left pending/running/cancelling
become `interrupted` unless they declared themselves resumable; interrupted
and partial jobs can never qualify an activation.
"""
from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from .catalog import dumps, loads, new_id, now_ns

TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")


class JobCancelled(Exception):
    pass


class BudgetExhausted(Exception):
    pass


class JobContext:
    def __init__(self, mgr: "JobManager", job_id: str, params: dict, budget: dict):
        self.mgr = mgr
        self.job_id = job_id
        self.params = params
        self.budget = budget
        self.spent = {"model_calls": 0, "cost_usd": 0.0, "provider_calls": 0}

    def cancelled(self) -> bool:
        row = self.mgr.catalog.q1("SELECT status FROM jobs WHERE job_id=?", (self.job_id,))
        return row is not None and row["status"] == "cancelling"

    def check(self) -> None:
        if self.cancelled():
            raise JobCancelled()

    def progress(self, done: int, total: int) -> None:
        with self.mgr.catalog.tx() as c:
            c.execute("UPDATE jobs SET progress_done=?, progress_total=?, spent=? WHERE job_id=?",
                      (done, total, dumps(self.spent), self.job_id))
        self.mgr.notify({"type": "job.progress", "job_id": self.job_id, "done": done,
                         "total": total})

    def charge(self, model_calls: int = 0, cost_usd: float = 0.0, provider_calls: int = 0):
        self.spent["model_calls"] += model_calls
        self.spent["cost_usd"] += cost_usd
        self.spent["provider_calls"] += provider_calls
        lim = self.budget.get("max_model_calls")
        if lim is not None and self.spent["model_calls"] > lim:
            raise BudgetExhausted(f"model call budget {lim} exhausted")
        lim = self.budget.get("max_provider_calls")
        if lim is not None and self.spent["provider_calls"] > lim:
            raise BudgetExhausted(f"provider call budget {lim} exhausted")


class JobManager:
    def __init__(self, catalog, max_workers: int = 2, notify=None):
        self.catalog = catalog
        self.handlers: dict[str, callable] = {}
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="aelio-job")
        self.max_workers = max_workers
        self.notify = notify or (lambda e: None)
        self._accepting = True
        self._lock = threading.Lock()

    def register(self, kind: str, fn, resumable: bool = False) -> None:
        self.handlers[kind] = (fn, resumable)

    def create(self, kind: str, params: dict, budget: dict | None = None,
               idempotency_key: str | None = None) -> tuple[dict, bool]:
        if kind not in self.handlers:
            raise KeyError(f"unknown job kind {kind!r}")
        if not self._accepting:
            raise RuntimeError("shutting down; not accepting jobs")
        jid = new_id("job")
        _, resumable = self.handlers[kind]
        with self.catalog.tx() as c:
            cur = c.execute("INSERT INTO jobs(job_id, kind, status, params, budget, resumable, "
                            "created_ns, idempotency_key) VALUES (?,?,?,?,?,?,?,?) "
                            "ON CONFLICT(idempotency_key) DO NOTHING",
                            (jid, kind, "pending", dumps(params), dumps(budget or {}),
                             int(resumable), now_ns(), idempotency_key))
            if not cur.rowcount:
                row = c.execute("SELECT job_id FROM jobs WHERE idempotency_key=?",
                                (idempotency_key,)).fetchone()
                return job_dict(c.execute("SELECT * FROM jobs WHERE job_id=?",
                                          (row["job_id"],)).fetchone()), False
            self.catalog.audit(c, "job.create", "job", jid, after={"kind": kind})
            self.catalog.after_commit(lambda: self.pool.submit(self._run, jid))
            return job_dict(c.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()), \
                True

    def _run(self, jid: str) -> None:
        row = self.catalog.q1("SELECT * FROM jobs WHERE job_id=?", (jid,))
        if row is None or row["status"] != "pending":
            if row is not None and row["status"] == "cancelling":
                self._finish(jid, "cancelled", None, "cancelled before start")
            return
        fn, _ = self.handlers[row["kind"]]
        with self.catalog.tx() as c:
            claimed = c.execute("UPDATE jobs SET status='running', started_ns=? WHERE job_id=? "
                                "AND status='pending'", (now_ns(), jid)).rowcount
        if not claimed:
            return
        self.notify({"type": "job.status", "job_id": jid, "status": "running"})
        ctx = JobContext(self, jid, loads(row["params"], {}), loads(row["budget"], {}))
        try:
            result = fn(ctx)
            status = "cancelled" if ctx.cancelled() else "succeeded"
            self._finish(jid, status, result, None, ctx.spent)
        except JobCancelled:
            self._finish(jid, "cancelled", None, "cancelled by request", ctx.spent)
        except BudgetExhausted as e:
            self._finish(jid, "failed", None, str(e), ctx.spent)
        except Exception as e:  # noqa: BLE001 - recorded with a sanitized message
            tb = traceback.format_exc(limit=3)
            self._finish(jid, "failed", None, f"{type(e).__name__}: {e}"[:500], ctx.spent,
                         tb=tb)

    def _finish(self, jid, status, result, error, spent=None, tb=None) -> None:
        with self.catalog.tx() as c:
            # Fenced: a worker that outlived a bounded shutdown (its job already
            # recorded `interrupted`) cannot overwrite that terminal state.
            cur = c.execute("UPDATE jobs SET status=?, result=?, error=?, finished_ns=?, "
                            "spent=COALESCE(?, spent) WHERE job_id=? AND status IN "
                            "('pending','running','cancelling')",
                            (status, None if result is None else dumps(result), error,
                             now_ns(), None if spent is None else dumps(spent), jid))
        if cur.rowcount:
            self.notify({"type": "job.status", "job_id": jid, "status": status})

    def cancel(self, jid: str) -> dict:
        with self.catalog.tx() as c:
            row = c.execute("SELECT status FROM jobs WHERE job_id=?", (jid,)).fetchone()
            if row is None:
                raise KeyError(jid)
            if row["status"] in ("pending", "running"):
                c.execute("UPDATE jobs SET status='cancelling' WHERE job_id=?", (jid,))
                self.catalog.audit(c, "job.cancel", "job", jid)
        return self.get(jid)

    def get(self, jid: str) -> dict | None:
        r = self.catalog.q1("SELECT * FROM jobs WHERE job_id=?", (jid,))
        return job_dict(r) if r else None

    def list(self, limit: int = 50, kind: str | None = None) -> list[dict]:
        if kind:
            rows = self.catalog.q("SELECT * FROM jobs WHERE kind=? ORDER BY created_ns DESC "
                                  "LIMIT ?", (kind, limit))
        else:
            rows = self.catalog.q("SELECT * FROM jobs ORDER BY created_ns DESC LIMIT ?",
                                  (limit,))
        return [job_dict(r) for r in rows]

    def recover(self) -> list[str]:
        out = []
        for r in self.catalog.q("SELECT job_id, status, resumable FROM jobs WHERE status IN "
                                "('pending','running','cancelling')"):
            if r["resumable"] and r["status"] == "pending":
                self.pool.submit(self._run, r["job_id"])
                continue
            with self.catalog.tx() as c:
                c.execute("UPDATE jobs SET status='interrupted', finished_ns=?, error=? "
                          "WHERE job_id=?", (now_ns(), "process stopped before the job "
                                             "finished; partial evidence cannot qualify "
                                             "activation", r["job_id"]))
            out.append(r["job_id"])
        return out

    def shutdown(self, wait: bool = True, timeout_s: float = 10.0) -> dict:
        """Cancel queued jobs and wait at most `timeout_s` for running ones.

        Jobs still running at the bound are recorded `interrupted`; their
        workers cannot later overwrite that (see `_finish`)."""
        self._accepting = False
        for r in self.catalog.q("SELECT job_id FROM jobs WHERE status IN ('pending','running')"):
            with self.catalog.tx() as c:
                c.execute("UPDATE jobs SET status='cancelling' WHERE job_id=?", (r["job_id"],))
        self.pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + (timeout_s if wait else 0.0)
        alive = []
        for t in list(getattr(self.pool, "_threads", ())):
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                alive.append(t.name)
        for r in self.catalog.q("SELECT job_id FROM jobs WHERE status IN "
                                "('pending','running','cancelling')"):
            with self.catalog.tx() as c:
                c.execute("UPDATE jobs SET status='interrupted', finished_ns=?, error=? "
                          "WHERE job_id=?", (now_ns(), "server shut down", r["job_id"]))
        return {"workers_still_running": alive}


def job_dict(r) -> dict:
    return {"job_id": r["job_id"], "kind": r["kind"], "status": r["status"],
            "params": loads(r["params"], {}), "progress": {"done": r["progress_done"],
                                                         "total": r["progress_total"]},
            "budget": loads(r["budget"], {}), "spent": loads(r["spent"], {}),
            "result": loads(r["result"]), "error": r["error"], "created_ns": r["created_ns"],
            "started_ns": r["started_ns"], "finished_ns": r["finished_ns"]}
