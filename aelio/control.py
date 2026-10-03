"""Shared policy gate and tool dispatcher for agent and workflow tool calls.

Lifecycle of one call:  requested -> allowed|blocked -> started ->
succeeded|failed|uncertain. A blocked call never reaches the tool function.

Business predicates (e.g. `refund_eligible`) become facts only after a
successful response that satisfies them, scoped to (task, resource). A
verification for order A never authorises order B, an unknown task identity
never satisfies a prerequisite, and facts expire after `max_age_s`.

Rule types:
  requires_predicate  {tool, predicate, max_age_s}         enforceable
  deny_tool           {tool}                               enforceable
  max_calls           {tool, limit}  (per task)            enforceable
  eventually          {tool}                               detection-only
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field

from . import policycore
from .catalog import dumps, loads, new_id, now_ns
from .tools import Registry, SchemaError, ToolError, set_deadline, validate

RULE_TYPES = ("requires_predicate", "deny_tool", "max_calls", "eventually")
ENFORCEABLE = ("requires_predicate", "deny_tool", "max_calls")


class Cancelled(Exception):
    pass


from .executions import BudgetExceeded, DeadlineExceeded  # noqa: E402,F401 - shared types

ORPHAN_LIMIT = 8
_POOL_LOCK = threading.Lock()
_POOL: list = []
_orphans = {"n": 0}


def _pool():
    from concurrent.futures import ThreadPoolExecutor
    with _POOL_LOCK:
        if not _POOL:
            _POOL.append(ThreadPoolExecutor(max_workers=32, thread_name_prefix="aelio-tool"))
        return _POOL[0]


def _proc_call(fn, args, q):  # pragma: no cover - runs in the worker process
    try:
        q.put(("ok", fn(None, args)))
    except ToolError as e:
        q.put(("tool_error", (str(e), e.category, e.transient, e.business)))
    except Exception as e:  # noqa: BLE001
        q.put(("error", f"{type(e).__name__}: {e}"))


def invoke(spec, world, args, timeout_s: float, on_late=None):
    """Run one tool attempt under an effective timeout, honestly labelled (IV02).

    cooperative: runs in the caller with the absolute deadline published to
                 the tool (`tools.check_deadline`/`remaining_s`); it checks it
                 before its effect and bounds its own waits.
    inline:      runs in the caller with no bound (read-only tools only).
    thread:      bounded worker. Work still queued at the deadline is cancelled
                 and never runs (`not_started`); a call already running is
                 abandoned (not killed) and counts against ORPHAN_LIMIT until it
                 finishes. `on_late(future)` is called with its eventual outcome.
    process:     killable worker; terminated on timeout."""
    if timeout_s <= 0:
        raise ToolError("no time left before the deadline", category="timeout")
    if spec.isolation == "cooperative":
        set_deadline(time.monotonic() + timeout_s)
        try:
            return spec.fn(world, args)
        finally:
            set_deadline(None)
    if spec.isolation == "inline":
        return spec.fn(world, args)
    if spec.isolation == "process":
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        p = ctx.Process(target=_proc_call, args=(spec.fn, args, q), daemon=True)
        p.start()
        try:
            kind, val = q.get(timeout=timeout_s)
        except Exception:  # noqa: BLE001 - queue.Empty: the worker overran
            p.terminate()
            p.join(2)
            raise ToolError(f"timed out after {timeout_s:.3g}s; worker process terminated",
                            category="timeout", transient=True) from None
        finally:
            p.join(2)
            if p.is_alive():
                p.kill()
                p.join(1)
        if kind == "ok":
            return val
        if kind == "tool_error":
            msg, cat, tr, bus = val
            raise ToolError(msg, category=cat, transient=tr, business=bus)
        raise RuntimeError(val)
    with _POOL_LOCK:
        if _orphans["n"] >= ORPHAN_LIMIT:
            raise ToolError("tool worker capacity exhausted by abandoned calls still running",
                            category="capacity")
    fut = _pool().submit(spec.fn, world, args)
    from concurrent.futures import TimeoutError as FutTimeout
    try:
        return fut.result(timeout=timeout_s)
    except FutTimeout:
        if fut.cancel():
            raise ToolError(f"timed out after {timeout_s:.3g}s while queued; the call never "
                            "started", category="not_started", transient=True) from None
        with _POOL_LOCK:
            _orphans["n"] += 1

        def _done(f):
            with _POOL_LOCK:
                _orphans["n"] -= 1
            if on_late is not None:
                try:
                    on_late(f)
                except Exception:  # noqa: BLE001 - late bookkeeping never raises into a worker
                    pass
        fut.add_done_callback(_done)
        raise ToolError(f"timed out after {timeout_s:.3g}s; the worker thread was abandoned "
                        "(not killed) and its late result is discarded", category="timeout",
                        transient=True) from None


def shutdown_pool() -> dict:
    """Bounded shutdown: cancel queued work, never wait on abandoned calls.

    Returns how many abandoned calls were still running; they are not killed
    (threads cannot be), and their late outcomes stay non-authorising."""
    with _POOL_LOCK:
        pool = _POOL.pop() if _POOL else None
        running = _orphans["n"]
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    return {"abandoned_running": running}


@dataclass
class RunContext:
    catalog: object
    tracer: object
    world: object
    registry: Registry
    gate: "PolicyGate"
    trace_id: str
    session_id: str | None
    task_id: str | None
    run_id: str
    agent_id: str = "demo-shop-agent"
    deployment_id: str = "demo-shop-agent@1"
    mode: str = "agent"
    workflow_id: str | None = None
    workflow_version: int | None = None
    activation_id: str | None = None
    fixture: bool = True
    experiment_id: str | None = None
    root: object = None
    cancel: threading.Event = field(default_factory=threading.Event)
    max_model_calls: int = 8
    max_tool_attempts: int = 16
    model_calls: int = 0
    tool_attempts: int = 0
    blocked: int = 0
    receipts: list = field(default_factory=list)
    results: dict = field(default_factory=dict)
    latency_scale: float = 1.0
    run_seq: int = 1
    omit_usage: bool = False
    family: str | None = None
    route_op: str | None = None
    operation_id: str | None = None
    execution_id: str | None = None
    budget: object = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self, kind: str) -> None:
        """Atomically reserve one model call / tool attempt / fallback before dispatch."""
        with self._lock:
            if self.budget is not None:
                self.budget.reserve(kind)
            elif kind == "tool" and self.tool_attempts >= self.max_tool_attempts:
                raise BudgetExceeded(f"tool attempt limit {self.max_tool_attempts} reached")
            elif kind == "model" and self.model_calls >= self.max_model_calls:
                raise BudgetExceeded(f"model call limit {self.max_model_calls} reached")
            if kind == "tool":
                self.tool_attempts += 1
            elif kind == "model":
                self.model_calls += 1

    def remaining_s(self, *bounds) -> float:
        if self.budget is not None:
            return self.budget.timeout(*bounds)
        vals = [b for b in bounds if b is not None and b > 0]
        return min(vals) if vals else 3600.0

    def base(self) -> dict:
        return {"aelio.session_id": self.session_id, "aelio.task_id": self.task_id,
                "aelio.run_id": self.run_id, "aelio.agent.id": self.agent_id,
                "aelio.deployment.id": self.deployment_id, "aelio.mode": self.mode,
                "aelio.workflow.id": self.workflow_id,
                "aelio.workflow.version": self.workflow_version,
                "aelio.activation.id": self.activation_id,
                "aelio.fixture": self.fixture or None, "aelio.experiment.id": self.experiment_id}

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled("run cancelled by request")

    def sleep(self, seconds: float) -> None:
        if self.latency_scale > 0:
            time.sleep(seconds * self.latency_scale)


@dataclass
class Decision:
    verdict: str            # allow | block | would_block
    executed: bool
    reason: str
    policy_id: str | None = None
    policy_version: int | None = None
    mode: str = "none"


class PolicyGate:
    def __init__(self, catalog, registry_version: str | None = None):
        self.catalog = catalog
        self.registry_version = registry_version
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def lock_for(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def active_rules(self) -> list[dict]:
        rows = self.catalog.q(
            "SELECT p.policy_id, p.version, p.rule, p.mode, p.scope FROM policies p "
            "JOIN policy_heads h ON h.policy_id=p.policy_id AND h.version=p.version "
            "WHERE p.mode != 'disabled'")
        return [{"policy_id": r["policy_id"], "version": r["version"], "rule": loads(r["rule"]),
                 "mode": r["mode"], "scope": loads(r["scope"], {})} for r in rows]

    @staticmethod
    def in_scope(scope: dict, ctx: RunContext, family: str | None) -> bool:
        agents = scope.get("agents") or ["*"]
        if "*" not in agents and ctx.agent_id not in agents:
            return False
        fams = scope.get("families") or ["*"]
        if "*" not in fams and family not in fams:
            return False
        if scope.get("fixture_only") and not ctx.fixture:
            return False
        return True

    def has_fact(self, task_id: str | None, resource: str | None, predicate: str,
                 max_age_s: float | None) -> bool:
        """A successful, unrevoked, schema-compatible receipt with the predicate true."""
        if not task_id or not resource:
            return False
        sql = ("SELECT predicate, created_ns FROM receipts WHERE task_id=? AND resource=? "
               "AND status='succeeded' AND predicate IS NOT NULL AND revoked_ns IS NULL")
        args: list = [task_id, resource]
        if self.registry_version:
            sql += " AND substr(schema_version, 1, ?) = ?"
            args += [len(self.registry_version) + 1, self.registry_version + "/"]
        cutoff = now_ns() - int(max_age_s * 1e9) if max_age_s else None
        for r in self.catalog.q(sql, args):
            preds = loads(r["predicate"], {})
            if preds.get(predicate) is True and (cutoff is None or r["created_ns"] >= cutoff):
                return True
        return False

    def revoke_facts(self, task_id: str, resource: str | None = None,
                     reason: str = "revoked") -> int:
        sql = ("UPDATE receipts SET revoked_ns=?, revoked_reason=? WHERE task_id=? AND "
               "predicate IS NOT NULL AND revoked_ns IS NULL")
        args: list = [now_ns(), reason, task_id]
        if resource:
            sql += " AND resource=?"
            args.append(resource)
        with self.catalog.tx() as c:
            return c.execute(sql, args).rowcount

    # -- attempt capacity (IV04) ---------------------------------------------
    #
    # `max_calls` caps actual tool attempts per (task, tool), across runs and
    # retries. Checking a count and dispatching are separate steps, so the
    # count is authoritative only when the slot is taken in the same write
    # transaction that counts: one durable row per attempt, inserted only if
    # every applicable enforcing cap still has room. A slot is released only
    # when dispatch provably never started; a dispatched attempt that failed
    # or is uncertain stays consumed. Counting is by policy id, not version,
    # so editing a policy cannot reset what a task has already used.

    def enforcing_caps(self, ctx: RunContext, tool: str, family: str | None) -> list[dict]:
        return [p for p in self.active_rules()
                if p["mode"] == "enforce" and p["rule"].get("type") == "max_calls"
                and p["rule"].get("tool") == tool and self.in_scope(p["scope"], ctx, family)]

    @staticmethod
    def attempts_used(c, task_id: str, tool: str) -> int:
        slots = c.execute("SELECT COUNT(*) FROM tool_attempt_slots WHERE task_id=? AND tool=? "
                          "AND state='consumed'", (task_id, tool)).fetchone()[0]
        legacy = c.execute(
            "SELECT COALESCE(SUM(CASE WHEN status='started' THEN MAX(attempts, 1) "
            "ELSE attempts END), 0) FROM receipts r WHERE task_id=? AND tool=? AND status IN "
            "('started','succeeded','failed','uncertain') AND NOT EXISTS (SELECT 1 FROM "
            "tool_attempt_slots s WHERE s.receipt_id = r.receipt_id)",
            (task_id, tool)).fetchone()[0]
        return int(slots) + int(legacy)

    def reserve_attempt(self, ctx: RunContext, tool: str, family: str | None,
                        receipt_id: str, attempt: int) -> tuple[str | None, Decision | None]:
        """Take one attempt slot under every applicable enforcing cap, or none.

        Returns (slot_id, None) when reserved, (None, None) when no enforcing
        cap applies, and (None, Decision(block)) when any cap is exhausted."""
        caps = self.enforcing_caps(ctx, tool, family)
        if not caps:
            return None, None
        if not ctx.task_id:
            p = caps[0]
            return None, Decision("block", False, "task identity unknown: a per-task call cap "
                                  "cannot be enforced, so the call is not dispatched",
                                  p["policy_id"], p["version"], "enforce")
        slot = new_id("slot")
        with self.catalog.tx() as c:
            used = self.attempts_used(c, ctx.task_id, tool)
            for p in caps:
                limit = int(p["rule"]["limit"])
                if used >= limit:
                    return None, Decision(
                        "block", False, f"{tool} already used {used} of {limit} attempts in "
                        "this task", p["policy_id"], p["version"], "enforce")
            c.execute("INSERT INTO tool_attempt_slots VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (slot, ctx.task_id, tool, receipt_id, attempt,
                       dumps([[p["policy_id"], p["version"]] for p in caps]), "consumed",
                       None, now_ns(), now_ns()))
        return slot, None

    def release_attempt(self, slot_id: str | None, reason: str) -> None:
        """Return a slot whose attempt was never dispatched."""
        if not slot_id:
            return
        with self.catalog.tx() as c:
            c.execute("UPDATE tool_attempt_slots SET state='released', reason=?, updated_ns=? "
                      "WHERE slot_id=? AND state='consumed'", (reason, now_ns(), slot_id))

    def evaluate(self, rule: dict, ctx: RunContext, tool: str, resource: str | None,
                 calls_so_far: int) -> tuple[bool, str]:
        v = policycore.evaluate_rule(rule, task_id=ctx.task_id, tool=tool, resource=resource,
                                     calls_so_far=calls_so_far, has_fact=self.has_fact)
        return v.ok, v.reason

    def decide(self, ctx: RunContext, tool: str, resource: str | None,
               family: str | None) -> Decision:
        # Dispatched attempts only (the same accounting reserve_attempt uses):
        # a receipt that failed before dispatch consumed nothing.
        calls = sum(max(1, r.get("attempts") or 0) for r in ctx.receipts
                    if r["tool"] == tool and r["status"] == "started")
        if ctx.task_id:
            calls = max(calls, self.attempts_used(self.catalog.conn(), ctx.task_id, tool))
        decision = Decision("allow", True, "no applicable policy")
        for p in self.active_rules():
            if p["rule"].get("type") not in ENFORCEABLE:
                continue
            if not self.in_scope(p["scope"], ctx, family):
                continue
            ok, why = self.evaluate(p["rule"], ctx, tool, resource, calls)
            if ok:
                if (decision.verdict == "allow" and decision.policy_id is None
                        and p["rule"].get("tool") == tool):
                    decision = Decision("allow", True, "policy satisfied", p["policy_id"],
                                        p["version"], p["mode"])
                continue
            if p["mode"] == "enforce":
                return Decision("block", False, why, p["policy_id"], p["version"], "enforce")
            decision = Decision("would_block", True, why, p["policy_id"], p["version"],
                                "observe")
        return decision


@dataclass
class ToolOutcome:
    ok: bool
    result: object = None
    error: str | None = None
    category: str | None = None
    blocked: bool = False
    uncertain: bool = False
    operation_id: str | None = None
    attempts: int = 0
    receipt_id: str | None = None


class Dispatcher:
    def __init__(self, family_of=None):
        self.family_of = family_of or (lambda ctx: None)

    def dispatch(self, ctx: RunContext, tool: str, args: dict, *, model_turn_id=None,
                 batch_id=None, consumes=None, workflow_node=None, parent=None,
                 idempotency_key: str | None = None, max_retries: int | None = None,
                 timeout_s: float | None = None, authority: str | None = None) -> ToolOutcome:
        """Dispatch one tool call through policy, capacity and budget.

        `authority` (a `node_authority` id) fences fact publication: a result
        whose authority was revoked (branch abandoned, fallback, cancel,
        restart) is recorded for audit but published revoked, so it can never
        satisfy a prerequisite (IV05)."""
        ctx.check_cancel()
        spec = ctx.registry.get(tool)
        cat = ctx.catalog
        if spec is None:
            return self._record_error(ctx, tool, args, "unknown_tool",
                                      f"{tool} is not a registered tool", model_turn_id,
                                      batch_id, consumes, workflow_node, parent)
        errs = validate(args, spec.input_schema)
        if errs:
            return self._record_error(ctx, tool, args, "invalid_arguments", "; ".join(errs),
                                      model_turn_id, batch_id, consumes, workflow_node, parent)
        resource = spec.resource(args)
        family = self.family_of(ctx)
        lock = ctx.gate.lock_for(f"{ctx.task_id}|{resource}") if resource else None
        if lock and not lock.acquire(timeout=max(0.0, ctx.remaining_s(spec.timeout_s,
                                                                       timeout_s))):
            # The bound covers waiting for the resource, not just the call.
            return self._record_error(ctx, tool, args, "lock_timeout",
                                      f"timed out waiting for {resource}; the call was not "
                                      "dispatched", model_turn_id, batch_id, consumes,
                                      workflow_node, parent)
        try:
            rid = new_id("rcpt")
            receipt = {"receipt_id": rid, "tool": tool, "status": "requested"}
            ctx.receipts.append(receipt)
            downstream = (args.get("idempotency_key") if isinstance(args, dict) else None) \
                or idempotency_key
            with cat.tx() as c:
                c.execute("INSERT INTO receipts(receipt_id, task_id, run_id, tool, idempotency_key,"
                          " status, resource, predicate, result, created_ns, updated_ns, "
                          "operation_id, execution_id, node_id, schema_version, argument_hash, "
                          "effect, downstream_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (rid, ctx.task_id or "unknown", ctx.run_id, tool, idempotency_key,
                           "requested", resource, None, None, now_ns(), now_ns(),
                           ctx.operation_id, ctx.execution_id, workflow_node,
                           f"{ctx.registry.version}/{tool}@{spec.schema_version}",
                           arg_hash(args), "write" if spec.side_effect else "read", downstream))
            if spec.side_effect and resource:
                prior = self._unresolved_prior(ctx, spec, tool, resource, args)
                if prior:
                    ctx.blocked += 1
                    self._set(cat, receipt, "blocked", business="blocked",
                              error=prior)
                    return ToolOutcome(False, error=prior, category="uncertain_prior",
                                       blocked=True, receipt_id=rid)
            d = ctx.gate.decide(ctx, tool, resource, family)
            if d.verdict != "allow" or d.policy_id:
                self._decision(ctx, tool, d, resource, model_turn_id, batch_id, parent)
            if d.verdict == "block":
                ctx.blocked += 1
                self._set(cat, receipt, "blocked", business="blocked", error=d.reason)
                return ToolOutcome(False, error=d.reason, category="blocked_by_policy",
                                   blocked=True, receipt_id=rid)
            self._set(cat, receipt, "allowed")
            attempts, prev_op, last_err = 0, None, None
            retries = spec.max_retries if max_retries is None else min(max_retries,
                                                                        spec.max_retries)
            if spec.side_effect and not (spec.idempotent and downstream and spec.reconcile):
                retries = 0
            max_attempts = 1 + max(0, retries)
            while attempts < max_attempts:
                ctx.check_cancel()
                slot, capped = ctx.gate.reserve_attempt(ctx, tool, family, rid, attempts + 1)
                if capped is not None:
                    self._decision(ctx, tool, capped, resource, model_turn_id, batch_id, parent)
                    if attempts == 0:
                        ctx.blocked += 1
                        self._set(cat, receipt, "blocked", business="blocked",
                                  error=capped.reason)
                        return ToolOutcome(False, error=capped.reason,
                                           category="blocked_by_policy", blocked=True,
                                           receipt_id=rid)
                    last_err = ToolError(f"retry not dispatched: {capped.reason}",
                                         category="capacity")
                    break
                try:
                    ctx.reserve("tool")
                except BudgetExceeded as e:
                    ctx.gate.release_attempt(slot, f"not dispatched: {e}")
                    if attempts == 0:
                        self._set(cat, receipt, "failed", transport="not_dispatched",
                                  error=str(e))
                        raise
                    last_err = e
                    break
                attempts += 1
                op_id = new_id("op")
                span = ctx.tracer.start(f"execute_tool {tool}", ctx.trace_id,
                                        parent or ctx.root, **ctx.base())
                span.attributes.update({
                    "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool,
                    "gen_ai.tool.call.id": f"call_{op_id[3:]}", "aelio.operation_id": op_id,
                    "aelio.model_turn_id": model_turn_id, "aelio.tool_batch_id": batch_id,
                    "aelio.attempt": attempts, "aelio.retry_of": prev_op,
                    "aelio.consumes": consumes or None, "aelio.workflow.node": workflow_node,
                    "aelio.resource": resource,
                    "gen_ai.tool.call.arguments": json.dumps(_safe_args(args), sort_keys=True,
                                                             default=str)})
                self._set(cat, receipt, "started")
                try:
                    ctx.sleep(0.008)
                    result = invoke(spec, ctx.world, args,
                                    ctx.remaining_s(spec.timeout_s, timeout_s),
                                    on_late=self._late_recorder(cat, receipt, spec)
                                    if spec.side_effect else None)
                except ToolError as e:
                    if e.category == "timeout" and spec.side_effect:
                        e = ToolError(f"{e}; a timed-out write may have taken effect",
                                      category="uncertain")
                    last_err = e
                    if e.business:
                        span.attr("aelio.tool.business_status", "error")
                        span.attr("aelio.error.category", e.category)
                    else:
                        span.error(e.category)
                    span.end()
                    if e.category == "uncertain":
                        self._set(cat, receipt, "uncertain", transport="lost",
                                  business="unknown", error=str(e), attempts=attempts)
                        return ToolOutcome(False, error=str(e), category="uncertain",
                                           uncertain=True, operation_id=op_id,
                                           attempts=attempts, receipt_id=rid)
                    prev_op = op_id
                    if e.transient and e.category in spec.retryable + ("timeout",) \
                            and attempts < max_attempts:
                        continue
                    self._set(cat, receipt, "failed",
                              transport="ok" if e.business else e.category,
                              business=e.category if e.business else None, error=str(e),
                              attempts=attempts)
                    return ToolOutcome(False, error=str(e), category=e.category,
                                       operation_id=op_id, attempts=attempts, receipt_id=rid)
                preds = {k: policycore.predicate_passes(fn, result)
                         for k, fn in spec.predicates.items()}
                span.attr("gen_ai.tool.call.result", json.dumps(result, default=str)[:4000])
                span.end()
                self._set(cat, receipt, "succeeded", predicate=preds or None, transport="ok",
                          business="ok", result_hash=arg_hash(result), attempts=attempts,
                          authority=authority)
                ctx.results[op_id] = result
                return ToolOutcome(True, result=result, operation_id=op_id, attempts=attempts,
                                   receipt_id=rid)
            self._set(cat, receipt, "failed", transport="exhausted", error=str(last_err),
                      attempts=attempts)
            return ToolOutcome(False, error=str(last_err), category="exhausted",
                               operation_id=prev_op, attempts=attempts, receipt_id=rid)
        finally:
            if lock:
                lock.release()

    @staticmethod
    def _late_recorder(cat, receipt, spec):
        """Record a timed-out write's eventual outcome on its `uncertain` receipt.

        A late success is a committed effect: the receipt says so, but it is
        published revoked (`late: …`) so it never authorises anything and the
        timed-out workflow stays timed out. Nothing is retried."""
        def record(fut):
            err = fut.exception()
            with cat.tx() as c:
                if err is None:
                    c.execute("UPDATE receipts SET status='succeeded', business_outcome='ok', "
                              "reconciled='late: committed after the timeout', "
                              "revoked_ns=?, revoked_reason='late: completed after timeout', "
                              "result_hash=?, updated_ns=? WHERE receipt_id=? AND "
                              "status='uncertain'",
                              (now_ns(), arg_hash(fut.result()), now_ns(),
                               receipt["receipt_id"]))
                else:
                    c.execute("UPDATE receipts SET status='failed', business_outcome=?, "
                              "reconciled='late: failed after the timeout', updated_ns=? "
                              "WHERE receipt_id=? AND status='uncertain'",
                              (getattr(err, "category", type(err).__name__), now_ns(),
                               receipt["receipt_id"]))
        return record

    @staticmethod
    def _set(cat, receipt, status, predicate=None, transport=None, business=None,
             result_hash=None, error=None, attempts=None, reconciled=None,
             authority=None) -> None:
        receipt["status"] = status
        with cat.tx() as c:
            if authority is not None:
                # Checked in the same write transaction as the publication, so
                # it is ordered atomically against a competing revocation.
                a = c.execute("SELECT state, reason FROM node_authority WHERE authority_id=?",
                              (authority,)).fetchone()
                c.execute("UPDATE receipts SET authority_id=? WHERE receipt_id=?",
                          (authority, receipt["receipt_id"]))
                if a is None or a["state"] != "valid":
                    why = "late: " + ((a["reason"] if a else None) or "authority not found")
                    c.execute("UPDATE receipts SET revoked_ns=?, revoked_reason=? WHERE "
                              "receipt_id=?", (now_ns(), why, receipt["receipt_id"]))
            c.execute("UPDATE receipts SET status=?, predicate=COALESCE(?, predicate), "
                      "transport_outcome=COALESCE(?, transport_outcome), "
                      "business_outcome=COALESCE(?, business_outcome), "
                      "result_hash=COALESCE(?, result_hash), error=COALESCE(?, error), "
                      "attempts=COALESCE(?, attempts), reconciled=COALESCE(?, reconciled), "
                      "updated_ns=? WHERE receipt_id=?",
                      (status, None if predicate is None else dumps(predicate), transport,
                       business, result_hash, None if error is None else str(error)[:500],
                       attempts, reconciled, now_ns(), receipt["receipt_id"]))

    def _unresolved_prior(self, ctx, spec, tool, resource, args) -> str | None:
        """An earlier write on this resource with an unknown outcome must be resolved first."""
        rows = ctx.catalog.q("SELECT receipt_id, downstream_key FROM receipts WHERE tool=? AND "
                             "resource=? AND status='uncertain' AND "
                             "receipt_id != ? AND effect='write'",
                             (tool, resource, ctx.receipts[-1]["receipt_id"]))
        for r in rows:
            if spec.reconcile is None or not r["downstream_key"]:
                return (f"an earlier {tool} on {resource} has an unknown outcome "
                        f"(receipt {r['receipt_id']}) and {tool} has no status lookup; resolve "
                        "it before retrying")
            res = reconcile_receipt(ctx.catalog, ctx.world, spec, r["receipt_id"],
                                    r["downstream_key"], args)
            if res == "unknown":
                return f"an earlier {tool} on {resource} is still unresolved"
        return None

    def _decision(self, ctx, tool, d: Decision, resource, model_turn_id, batch_id, parent):
        did = new_id("gd")
        with ctx.catalog.tx() as c:
            c.execute("INSERT INTO gate_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (did, ctx.task_id, ctx.run_id, ctx.session_id, tool, d.policy_id,
                       d.policy_version, d.mode, d.verdict, int(d.executed), d.reason,
                       resource, now_ns()))
        span = ctx.tracer.start(f"aelio.gate {tool}", ctx.trace_id, parent or ctx.root,
                                **ctx.base())
        span.attributes.update({"aelio.kind": "gate", "aelio.name": tool,
                                "aelio.operation_id": did, "aelio.gate.verdict": d.verdict,
                                "aelio.policy.id": d.policy_id, "aelio.gate.reason": d.reason,
                                "aelio.model_turn_id": model_turn_id,
                                "aelio.tool_batch_id": batch_id if d.verdict == "block" else None,
                                "aelio.resource": resource})
        span.end()

    def _record_error(self, ctx, tool, args, category, message, model_turn_id, batch_id,
                      consumes, workflow_node, parent) -> ToolOutcome:
        op_id = new_id("op")
        span = ctx.tracer.start(f"execute_tool {tool}", ctx.trace_id, parent or ctx.root,
                                **ctx.base())
        span.attributes.update({"gen_ai.operation.name": "execute_tool",
                                "gen_ai.tool.name": tool, "aelio.operation_id": op_id,
                                "aelio.model_turn_id": model_turn_id,
                                "aelio.tool_batch_id": batch_id,
                                "aelio.consumes": consumes or None,
                                "aelio.workflow.node": workflow_node})
        span.error(category)
        span.end()
        return ToolOutcome(False, error=message, category=category, operation_id=op_id)


def arg_hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


def reconcile_receipt(catalog, world, spec, receipt_id, downstream_key, args=None) -> str:
    """Resolve an uncertain write through the tool's status lookup.

    Returns applied | not_applied | unknown. Only an explicit lookup decides;
    a missing response never implies failure."""
    if spec.reconcile is None or not downstream_key:
        return "unknown"
    lookup = dict(args or {})
    lookup["idempotency_key"] = downstream_key
    try:
        found = spec.reconcile(world, lookup)
    except Exception:  # noqa: BLE001 - lookup failure keeps the receipt uncertain
        return "unknown"
    with catalog.tx() as c:
        if found is not None:
            c.execute("UPDATE receipts SET status='succeeded', business_outcome='ok', "
                      "transport_outcome=COALESCE(transport_outcome, 'lost'), reconciled=?, "
                      "result_hash=?, updated_ns=? WHERE receipt_id=? AND status IN "
                      "('uncertain','started')",
                      ("applied (status lookup by downstream key)", arg_hash(found), now_ns(),
                       receipt_id))
            return "applied"
        c.execute("UPDATE receipts SET status='failed', business_outcome='not_applied', "
                  "reconciled=?, updated_ns=? WHERE receipt_id=? AND status IN "
                  "('uncertain','started')",
                  ("not applied (status lookup found no effect)", now_ns(), receipt_id))
    return "not_applied"


def reconcile_all(catalog, world, registry, run_prefix: str = "demo:") -> dict:
    """Startup pass: settle writes left started/uncertain by a crash, where a lookup exists.

    Only receipts whose run executed against `world` (by run-id namespace) are
    looked up there; others stay uncertain."""
    out = {"applied": 0, "not_applied": 0, "unknown": 0}
    for r in catalog.q("SELECT receipt_id, tool, downstream_key, status, run_id FROM receipts "
                       "WHERE status IN ('started','uncertain') AND effect='write'"):
        spec = registry.get(r["tool"])
        same_world = (r["run_id"] or "").startswith(run_prefix)
        res = reconcile_receipt(catalog, world, spec, r["receipt_id"], r["downstream_key"]) \
            if spec and same_world else "unknown"
        if res == "unknown" and r["status"] == "started":
            with catalog.tx() as c:
                c.execute("UPDATE receipts SET status='uncertain', business_outcome='unknown', "
                          "error='process stopped after dispatch; outcome unknown', "
                          "updated_ns=? WHERE receipt_id=?", (now_ns(), r["receipt_id"]))
        out[res] += 1
    for r in catalog.q("SELECT receipt_id FROM receipts WHERE status IN ('started') AND "
                       "effect='read'"):
        with catalog.tx() as c:
            c.execute("UPDATE receipts SET status='failed', transport_outcome='interrupted', "
                      "updated_ns=? WHERE receipt_id=?", (now_ns(), r["receipt_id"]))
    return out


def _safe_args(args):
    return args if isinstance(args, dict) else {"value": args}


def validate_rule(rule: dict) -> list[str]:
    errs = []
    if not isinstance(rule, dict):
        return ["rule must be an object"]
    t = rule.get("type")
    if t not in RULE_TYPES:
        errs.append(f"type: must be one of {', '.join(RULE_TYPES)}")
    if not rule.get("tool") or not isinstance(rule.get("tool"), str):
        errs.append("tool: required")
    if t == "requires_predicate" and not rule.get("predicate"):
        errs.append("predicate: required for requires_predicate")
    if t == "max_calls":
        try:
            if int(rule.get("limit")) < 1:
                errs.append("limit: must be >= 1")
        except (TypeError, ValueError):
            errs.append("limit: integer required")
    return errs


def describe_rule(rule: dict) -> str:
    t = rule.get("type")
    if t == "requires_predicate":
        age = f" within {rule['max_age_s']}s" if rule.get("max_age_s") else ""
        return (f"{rule['tool']} requires a successful {rule['predicate']} for the same task "
                f"and resource{age}")
    if t == "deny_tool":
        return f"{rule['tool']} is never allowed"
    if t == "max_calls":
        return f"{rule['tool']} at most {rule['limit']} times per task"
    if t == "eventually":
        return f"every task should eventually call {rule['tool']} (detection only)"
    return json.dumps(rule)


__all__ = ["RunContext", "PolicyGate", "Dispatcher", "ToolOutcome", "Decision", "Cancelled",
           "BudgetExceeded", "validate_rule", "describe_rule", "SchemaError"]
