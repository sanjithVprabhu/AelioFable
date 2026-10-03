"""Application services shared by the HTTP API, the CLI and `aelio verify`.

`Services(root)` owns one workspace: catalog, ingestion, assembly, analytics,
runtime (policy gate + workflow runner), jobs and the SSE event bus. Nothing
here runs at import time; construction performs recovery (spool, jobs,
interrupted runs) and seeds only what is missing.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections import deque

from . import families, scenarios
from . import workflows as wfmod
from .analytics import Analytics
from .assembly import Assembler
from .catalog import CatalogError, Workspace, dumps, loads, new_id, now_ns
from .control import (Dispatcher, PolicyGate, describe_rule, reconcile_all, shutdown_pool,
                      validate_rule)
from .demo import agent as demo_agent
from .demo.tools import registry as demo_registry
from .demo.world import World
from .ingest import Ingestor
from .jobs import JobManager
from .operations import DISPATCHED, Fenced, Operations
from .otlp import DirectSink, Tracer
from .policycore import is_missing_scope
from .executions import RevisionConflict
from .runtime import Runtime, world_catalog
from .search import ContentSearch
from .tools import validate

FAMILY_OF_INTENT = {"recommend": "product_recommendation", "order_status": "order_status",
                    "refund": "refund_eligibility"}
FAULTS = ("search_transient", "schema_change", "stale_prices", "crash_after_refund_write")



_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def _check_id(field: str, value) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{field}: 1-64 characters, letters, digits, '_', '.' or '-', "
                         "starting with a letter or digit")

class EventBus:
    """Bounded in-memory invalidation stream with cursors (SSE + polling)."""

    def __init__(self, size: int = 1000):
        self.buf: deque = deque(maxlen=size)
        self.seq = 0
        self.cond = threading.Condition()

    def publish(self, event: dict) -> None:
        with self.cond:
            self.seq += 1
            self.buf.append({"id": self.seq, **event, "ts_ns": now_ns()})
            self.cond.notify_all()

    def since(self, cursor: int) -> tuple[list[dict], bool]:
        with self.cond:
            if not self.buf:
                return [], False
            oldest = self.buf[0]["id"]
            expired = cursor and cursor < oldest - 1
            return [e for e in self.buf if e["id"] > cursor], bool(expired)

    def wait(self, cursor: int, timeout: float) -> None:
        with self.cond:
            if self.seq <= cursor:
                self.cond.wait(timeout)


def evidence_contracts() -> dict:
    """Versions that qualifying evidence must have been produced under."""
    from . import conditions, evgraph, outcomes
    return {"evaluator": f"{outcomes.EVALUATOR_ID}@{outcomes.EVALUATOR_VERSION}",
            "renderer": outcomes.RENDERER_VERSION,
            "execution_identity": evgraph.EXEC_VERSION, "tool_identity": evgraph.TOOL_VERSION,
            "conditions": conditions.CONDITION_VERSION}


def policy_surfaces(rule: dict) -> list[dict]:
    """Where a rule can act. Only the platform dispatcher reports into this workspace."""
    detect = rule.get("type") == "eventually"
    return [
        {"surface": "platform", "label": "Platform dispatcher",
         "capability": "detect" if detect else "enforce",
         "detail": "Checked before every tool call made by workflows, the playground and the "
                   "demo agents; decisions are listed here."},
        {"surface": "mcp", "label": "MCP gate (aelio-gate)",
         "capability": "detect" if detect else "enforce",
         "detail": "Applies the same rule semantics from its own rules file and fact store; its "
                   "decisions are recorded by the gate, not in this list."},
        {"surface": "otlp", "label": "Observed agents (OTLP)",
         "capability": "observe",
         "detail": "Telemetry arrives after the call ran, so it cannot be blocked; use Preview "
                   "on history to see which recorded calls would have been blocked."},
    ]


class Services:
    def __init__(self, root: str, demo: bool = False, latency_scale: float = 1.0,
                 create: bool = True, kind: str = "standard", job_workers: int = 2,
                 provider=None):
        self.ws = Workspace.open(root, create=create, kind=kind)
        self.catalog = self.ws.catalog
        self.bus = EventBus()
        self.ingestor = Ingestor(self.ws)
        self.assembler = Assembler(self.ws, self.ingestor, notify=self.bus.publish)
        self.ingestor.on_commit = self.assembler
        self.registry = demo_registry()
        self.gate = PolicyGate(self.catalog, self.registry.version)
        self.dispatcher = Dispatcher(family_of=lambda c: c.family)
        self.runtime = Runtime(self.catalog, self.registry, self.gate, self.dispatcher)
        self.live_provider = provider
        self.analytics = Analytics(self.catalog)
        self.ops = Operations(self.catalog)
        self.jobs = JobManager(self.catalog, max_workers=job_workers, notify=self.bus.publish)
        self.latency_scale = latency_scale
        self.demo = demo
        self._inflight: dict[str, threading.Event] = {}
        self._world: World | None = None
        self.started_ns = now_ns()
        self.src_demo = self.ingestor.ensure_source("demo", "Deterministic demo agent", "demo",
                                                    {"enriched_ids": True, "usage": "fixture",
                                                     "outcomes": True})
        self.src_eval = self.ingestor.ensure_source("evaluation", "Sandbox evaluations", "eval",
                                                    {"enriched_ids": True, "usage": "fixture"})
        self.src_otlp = self.ingestor.ensure_source("otlp", "OTLP intake (/v1/traces)", "otlp",
                                                    {})
        self.jobs.register("benchmark", self._job_benchmark)
        self.jobs.register("experiment", self._job_experiment)
        self.jobs.register("reindex", self._job_reindex)
        self.jobs.register("import_otlp", self._job_import)
        self.jobs.register("identity_rebuild", self._job_identity_rebuild)
        self.jobs.register("workflow_resume", self._job_workflow_resume)
        self.jobs.register("search_index", self._job_search_index)
        self.search = ContentSearch(self.catalog, self.ingestor, self.analytics)
        families.seed(self.catalog)
        self._ensure_settings()
        shutil.rmtree(os.path.join(self.ws.root, "scratch"), ignore_errors=True)
        self.recovery = {"operations": {**self.ops.recover(), "purged": self.ops.purge()},
                         "ingest": self.ingestor.recover(),
                         "receipts": reconcile_all(self.catalog, self.world, self.registry)
                         if os.path.exists(os.path.join(self.ws.demo_dir, "world.sqlite"))
                         else {}, "jobs": self.jobs.recover(),
                         "runs": self.runtime.recover_interrupted(lambda: self.tracer("demo")),
                         "executions": self.runtime.recover_executions(),
                         "reassembled": self.assembler.reconcile()}
        self.recovery["experiments"] = self._reconcile_experiments()
        self.assembler.sweep_stale()
        self.identity_job = self._schedule_identity_rebuild()
        self.resume_jobs = self._schedule_resumes(self.recovery["executions"])
        self.recovery["paused_for_review"] = self.pause_stale_activations()
        self.recovery["snapshots"] = self.analytics.snapshots.gc()
        self.recovery["search"] = {"removed": self.search.recover()}
        self.seeded = self.demo_seed()["seeded"] if demo else []

    # -- setup ---------------------------------------------------------------
    def _ensure_settings(self) -> None:
        defaults = {"retention.profile": "redacted",
                    "retention.argument_allowlist": ["category", "max_price", "budget",
                                                     "features", "product_id", "limit",
                                                     "locale"],
                    "execution.max_model_calls": 8, "execution.max_tool_attempts": 16,
                    "pricing.table": "fixture-prices/1 + price-map/2",
                    "intake.token": secrets.token_urlsafe(18),
                    "intake.require_token": False,
                    "families.index": "none (metadata/manual grouping)",
                    "theme.default": "system"}
        with self.catalog.tx() as c:
            for k, v in defaults.items():
                c.execute("INSERT OR IGNORE INTO settings VALUES (?,?,?,?)",
                          (k, dumps(v), 1, now_ns()))

    def provider_info(self) -> dict:
        if self.live_provider is None:
            return {"mode": "fixture", "live_configured": False,
                    "note": "deterministic fixture model; no provider key needed"}
        return {**self.live_provider.describe(), "live_configured": True,
                "note": "live model used only for workflow model nodes in interactive "
                        "playground tasks; benchmarks and experiments stay on the fixture"}

    def demo_seed(self) -> dict:
        """Initialise only missing demo data. Never resets anything."""
        done = []
        with self.catalog.tx() as c:
            seeded = {r["name"] for r in c.execute("SELECT name FROM demo_seed")}
        if "world" not in seeded:
            World(os.path.join(self.ws.demo_dir, "world.sqlite"))
            done.append("world")
        if "retention" not in seeded:
            with self.catalog.tx() as c:
                c.execute("UPDATE settings SET value=?, revision=revision+1, updated_ns=? WHERE "
                          "key='retention.profile'", (dumps("messages"), now_ns()))
                self.catalog.audit(c, "settings.update", "settings", "retention.profile",
                                   after={"value": "messages"},
                                   detail={"reason": "demo uses synthetic content"})
            done.append("retention")
        if "workflow_template" not in seeded:
            defn = wfmod.template()
            if not self.catalog.q1("SELECT 1 FROM workflows WHERE workflow_id=?", (defn["id"],)):
                self._insert_workflow(defn, "draft", {"template": "recommend_from_catalog"})
            done.append("workflow_template")
        if "policies" not in seeded:
            for pid, rule, mode in (
                    ("refund_requires_eligibility", {"type": "requires_predicate",
                                                     "tool": "issue_refund",
                                                     "predicate": "refund_eligible",
                                                     "max_age_s": 900}, "disabled"),
                    ("search_at_most_twice", {"type": "max_calls", "tool": "search_catalog",
                                              "limit": 2}, "disabled"),
                    ("close_ticket_eventually", {"type": "eventually", "tool": "close_ticket"},
                     "observe")):
                if not self.catalog.q1("SELECT 1 FROM policy_heads WHERE policy_id=?", (pid,)):
                    self.create_policy({"policy_id": pid, "rule": rule, "mode": mode,
                                        "scope": {"agents": ["demo-shop-agent"],
                                                  "fixture_only": True}})
            done.append("policies")
        if "datasets" not in seeded:
            for split in ("development", "holdout"):
                m = scenarios.load(split)
                with self.catalog.tx() as c:
                    c.execute("INSERT OR IGNORE INTO datasets VALUES (?,?,?,?,?)",
                              (f"recommendations-{split}", m["version"], dumps(m),
                               m["content_hash"], now_ns()))
            done.append("datasets")
        with self.catalog.tx() as c:
            for name in done:
                c.execute("INSERT OR IGNORE INTO demo_seed VALUES (?,?,?)", (name, now_ns(), "{}"))
        return {"seeded": done}

    @property
    def world(self) -> World:
        if self._world is None:
            path = os.path.join(self.ws.demo_dir, "world.sqlite")
            self._world = World(path)
        return self._world

    def tracer(self, source: str = "demo", profile: str | None = None, sink=None) -> Tracer:
        sid = {"demo": self.src_demo, "eval": self.src_eval}[source]
        return Tracer(sink or DirectSink(self.ingestor, sid, profile), "demo-shop-agent",
                      {"aelio.agent.id": "demo-shop-agent",
                       "aelio.deployment.id": "demo-shop-agent@1",
                       "service.version": "1.0.0"})

    # -- playground ------------------------------------------------------------
    def new_session(self, ns: str = "demo") -> dict:
        return {"session_id": f"{ns}:ses_{secrets.token_hex(6)}"}

    def _facts(self, req: dict, world: World) -> dict:
        prefs = None
        cid = req.get("customer_id")
        if cid:
            row = world.conn().execute("SELECT preferences FROM customers WHERE customer_id=?",
                                       (cid,)).fetchone()
            prefs = None if row is None else (loads(row["preferences"]) is not None)
        return {"budget_known": req.get("budget") is not None,
                "category_known": req.get("category") is not None,
                "features_known": bool(req.get("features")), "preferences_available": prefs,
                "catalog_version": world.catalog_version(), "locale": "en-US"}

    def _adapter(self, family: str, strategy: str, options: dict):
        def adapter(ctx, req, carry):
            if family == "product_recommendation":
                return demo_agent.recommend(ctx, self.dispatcher, req, strategy, carry)
            if family == "order_status":
                return demo_agent.order_status(ctx, self.dispatcher, req)
            return demo_agent.refund(ctx, self.dispatcher, req,
                                     skip_check=bool(options.get("skip_eligibility_check")))
        return adapter

    def resolve_task(self, session_id: str, parsed: dict, new_task: bool, ns: str):
        """Continue a waiting task when the message answers it; otherwise start a new task."""
        if not new_task:
            row = self.catalog.q1("SELECT * FROM live_tasks WHERE session_id=? AND "
                                  "status='waiting_input' ORDER BY updated_ns DESC LIMIT 1",
                                  (session_id,))
            if row:
                fam = row["family"]
                pending = loads(row["pending"], [])
                answers = any(parsed.get(f if f != "order_id" else "order_id") is not None
                              for f in pending)
                intent_fam = FAMILY_OF_INTENT[parsed["intent"]]
                unrelated = intent_fam != fam and not (parsed["intent"] == "recommend" and
                                                       parsed.get("category") is None)
                if parsed["intent"] == "recommend" and fam == "product_recommendation":
                    prior_cat = loads(row["request"], {}).get("category")
                    if parsed.get("category") and prior_cat and \
                            parsed["category"] != prior_cat:
                        unrelated = True
                waiting_ex = self.runtime.execs.waiting_for_task(row["task_id"])
                if (answers or waiting_ex) and not unrelated:
                    prior = loads(row["request"], {})
                    return row["task_id"], fam, demo_agent.merge(prior, parsed), \
                        row["run_seq"] + 1, True
        task_id = f"{ns}:task_{secrets.token_hex(6)}"
        return task_id, FAMILY_OF_INTENT[parsed["intent"]], parsed, 1, False

    def send_message(self, session_id: str | None, text: str, options: dict | None = None,
                     idempotency_key: str | None = None, wait_s: float = 20.0) -> dict:
        """One playground message = one logical operation, reserved before dispatch.

        The key (or a fresh one) is reserved atomically; only the winner that
        claims it runs the agent. The worker thread finalises the run, live task
        and operation even when this call stops waiting; later callers with the
        same key get the original response or the pending operation."""
        options = options or {}
        if not text or not text.strip():
            raise ValueError("text: required")
        if len(text) > 2000:
            raise ValueError("text: at most 2000 characters")
        strategy = options.get("strategy") or "sequential"
        if strategy not in demo_agent.STRATEGIES:
            raise ValueError(f"strategy: one of {demo_agent.STRATEGIES}")
        key = idempotency_key or f"auto-{secrets.token_hex(12)}"
        run_id = f"demo:run_{secrets.token_hex(6)}"
        payload = {"session_id": session_id, "text": text, "options": options}
        op, won = self.ops.reserve("playground.message", key, payload,
                                   reserved={"run_id": run_id, "session_id": session_id},
                                   ref=run_id)
        token = self.ops.claim(op["operation_id"]) if won else None
        if token is None:
            current = self.ops.wait(op["operation_id"], wait_s)
            if current["state"] == "uncertain":
                return self._recover_message(current, wait_s)
            return self._message_from_op(current)
        run_id = op["reserved"]["run_id"]
        try:
            # A reopened (never-dispatched) operation keeps its reserved
            # identities, so a resend cannot wrap the same run in a new session.
            session_id = session_id or op["reserved"].get("session_id") or \
                self.new_session()["session_id"]
            world = self.world
            for f in FAULTS:
                if options.get("faults", {}).get(f):
                    world.faults[f] = 1
            parsed = demo_agent.parse(text)
            parsed["customer_id"] = options.get("customer_id") or "cust_ada"
            if options.get("task_id"):
                row = self.catalog.q1("SELECT * FROM live_tasks WHERE task_id=? AND "
                                      "session_id=?", (options["task_id"], session_id))
                if row is None or row["status"] != "waiting_input":
                    raise LookupError(f"task {options['task_id']} is not waiting for input in "
                                      "this session")
                task_id, family = row["task_id"], row["family"]
                req = demo_agent.merge(loads(row["request"], {}), parsed)
                seq, cont = row["run_seq"] + 1, True
            else:
                task_id, family, req, seq, cont = self.resolve_task(
                    session_id, parsed, bool(options.get("new_task")), "demo")
            extra = {"continued_task": cont}
            resume = None
            if cont:
                resume, early, task_id, family, req, seq, cont = self._continue_execution(
                    task_id, family, req, seq, parsed, run_id, options, world, extra)
                if early is not None:
                    early.update({"session_id": session_id, "operation_id": op["operation_id"],
                                  **extra})
                    self.ops.complete(op["operation_id"], token, early, 200)
                    return early
            self.ops.update_reserved(op["operation_id"], token,
                                     {"session_id": session_id, "task_id": task_id})
        except RevisionConflict as e:
            self.ops.fail(op["operation_id"], token,
                          {"code": "revision_conflict", "message": str(e),
                           "current_revision": e.current}, 409)
            raise
        except LookupError as e:
            self.ops.fail(op["operation_id"], token, {"code": "conflict", "message": str(e)},
                          409)
            raise
        except Exception as e:
            self.ops.fail(op["operation_id"], token, {"message": str(e)}, 500,
                          state="interrupted", recovery="not_dispatched")
            raise
        return self._run_task(session_id, task_id, run_id, seq, family, req, text, strategy,
                              options, world, wait_s=wait_s,
                              latency_scale=float(options.get("latency_scale",
                                                              self.latency_scale)),
                              allow_live=True, op=(op["operation_id"], token),
                              extra=extra, resume=resume)

    def _continue_execution(self, task_id, family, req, seq, parsed, run_id, options, world,
                            extra):
        """A message continuing a waiting task: validate, then CAS-claim its execution.

        Returns (resume_execution, early_response, task_id, family, req, seq, cont).
        Invalid answers keep the execution waiting (no run). An expired or
        non-resumable checkpoint is closed with its reason and the message
        starts a new task."""
        ex = self.runtime.execs.waiting_for_task(task_id)
        if ex is None:
            return None, None, task_id, family, req, seq, True
        problems = self.runtime.resume_problems(ex, world)
        pending = ex["pending"] or {}
        expired = pending.get("expires_ns") and pending["expires_ns"] < now_ns()
        if expired or problems:
            reason = "clarification expired" if expired else "; ".join(problems)
            try:
                self.runtime.execs.save(ex, state="cancelled" if expired else "interrupted",
                                        reason=reason)
            except RevisionConflict:
                pass
            with self.catalog.tx() as c:
                c.execute("UPDATE live_tasks SET status=?, updated_ns=? WHERE task_id=?",
                          ("expired" if expired else "interrupted", now_ns(), task_id))
            extra.update(continued_task=False, previous_task_id=task_id,
                         previous_execution={"execution_id": ex["execution_id"],
                                             "state": "cancelled" if expired
                                             else "interrupted", "reason": reason})
            parsed = dict(parsed)
            new_task = f"demo:task_{secrets.token_hex(6)}"
            return None, None, new_task, FAMILY_OF_INTENT[parsed["intent"]], parsed, 1, False
        errors = {}
        for f in pending.get("fields") or []:
            v = req.get(f)
            if v is None:
                errors[f] = "required"
                continue
            bad = validate(v, (pending.get("schema") or {}).get(f) or {})
            if bad:
                errors[f] = "; ".join(bad)
            elif f == "budget" and v <= 0:
                errors[f] = "must be a positive amount"
        if errors:
            early = {"task_id": task_id, "run_id": None, "family": family,
                     "status": "waiting_input", "reason": "invalid_clarification",
                     "field_errors": errors, "execution_id": ex["execution_id"],
                     "execution_revision": ex["revision"], "execution_state": ex["state"],
                     "pending": pending, "result": None, "answer_text": None,
                     "mode": "controlled_workflow", "fixture": True}
            return None, early, task_id, family, req, seq, True
        claimed = self.runtime.execs.claim_resume(ex["execution_id"],
                                                  options.get("expected_revision"), run_id)
        merged = {**claimed["input"], **{k: v for k, v in req.items()
                                         if k in (pending.get("fields") or [])}}
        claimed = self.runtime.execs.save(claimed, input=merged)
        extra.update(execution_id=claimed["execution_id"], resumed_at=claimed["resume_node"])
        return claimed, None, task_id, family, {**req, **merged}, seq, True

    def _recover_message(self, op: dict, wait_s: float) -> dict:
        """Publish the outcome of a dispatched message without running it again.

        Evidence, in order: the outcome the worker recorded when the runtime
        returned; otherwise the run's own durable record once it is terminal.
        With neither, the operation stays `uncertain` — the agent is never
        re-dispatched on a guess."""
        token = self.ops.reclaim_for_publication(op["operation_id"])
        if token is None:
            return self._message_from_op(self.ops.wait(op["operation_id"], wait_s))
        r = op["reserved"]
        out = r.get("outcome")
        if out is None and r.get("dispatched_ns"):
            deadline = time.monotonic() + max(0.0, wait_s)
            while out is None:
                row = self.catalog.q1("SELECT * FROM runs WHERE run_id=?", (r.get("run_id"),))
                if row is not None and row["status"] not in ("running",):
                    out = {"status": row["status"], "reason": row["completion_reason"],
                           "result": loads(row["result"]) if row["result"] else None,
                           "mode": row["mode"], "model_calls": row["model_calls"],
                           "tool_attempts": row["tool_attempts"],
                           "blocked": row["blocked_calls"],
                           "workflow_id": row["workflow_id"],
                           "workflow_version": row["workflow_version"],
                           "fallback_reason": row["fallback_reason"],
                           "recovered_from": "run_record"}
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
        if out is None or not r.get("task_id"):
            why = f"{DISPATCHED}: no durable outcome recorded for {r.get('run_id')}; " \
                  "not re-executed"
            self.ops.fail(op["operation_id"], token, {"message": why}, 500, state="uncertain",
                          recovery=why)
            return self._message_from_op(self.ops.get(op["operation_id"]))
        extra = {**(r.get("extra") or {}), "recovered": True}
        return self._publish_message((op["operation_id"], token), r.get("session_id"),
                                     r["task_id"], r["run_id"], r.get("family"),
                                     r.get("seq"), r.get("request") or {}, out, extra)

    def _message_from_op(self, op: dict) -> dict:
        base = {"operation_id": op["operation_id"], "poll": op["poll"],
                "run_id": op["reserved"].get("run_id"), "task_id": op["reserved"].get("task_id"),
                "session_id": op["reserved"].get("session_id")}
        if op["state"] == "succeeded":
            return {**op["response"], "idempotent_replay": True}
        if op["state"] == "failed":
            err = op["error"] or {}
            if err.get("code") == "revision_conflict":
                raise families.RevisionConflict(err.get("current_revision"))
            if err.get("code") == "conflict":
                raise LookupError(err.get("message"))
            raise RuntimeError(err.get("message") or "operation failed")
        if op["state"] in ("interrupted", "uncertain"):
            return {**base, "status": op["state"], "reason": op["recovery"]}
        return {**base, "status": "running", "operation_state": op["state"]}

    def _publish_message(self, op, session_id, task_id, run_id, family, seq, req, out,
                         extra) -> dict:
        """Write the live task and complete the operation from one run outcome."""
        res = out.get("result") or {}
        pending = (res.get("clarification_fields") if isinstance(res, dict) else None) or []
        response = {
            "session_id": session_id, "task_id": task_id, "run_id": run_id,
            "family": family, "status": out["status"], "reason": out.get("reason"),
            "answer_text": res.get("answer_text") if isinstance(res, dict) else None,
            "result": res, "route": out.get("route"), "mode": out.get("mode"),
            "model_calls": out.get("model_calls"), "tool_attempts": out.get("tool_attempts"),
            "blocked": out.get("blocked"), "workflow_id": out.get("workflow_id"),
            "workflow_version": out.get("workflow_version"),
            "fallback_reason": out.get("fallback_reason"), "fixture": True,
            "export_failures": out.get("export_failures"), "run_seq": seq,
            "execution_id": out.get("execution_id"),
            "execution_revision": out.get("execution_revision"),
            "execution_state": out.get("execution_state"), "pending": out.get("pending"),
            "budget": out.get("budget"), **(extra or {})}
        if op:
            response["operation_id"] = op[0]
        with self.catalog.tx() as c:
            c.execute("INSERT INTO live_tasks VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(task_id) "
                      "DO UPDATE SET status=excluded.status, request=excluded.request, "
                      "pending=excluded.pending, run_seq=excluded.run_seq, "
                      "updated_ns=excluded.updated_ns",
                      (task_id, session_id, family, out["status"], dumps(req),
                       dumps(pending), seq, now_ns()))
            if op:
                self.ops.complete(op[0], op[1], response, 200, conn=c)
        return response

    def _run_task(self, session_id, task_id, run_id, seq, family, req, text, strategy, options,
                  world, wait_s=20.0, latency_scale=1.0, source="demo", profile=None, sink=None,
                  force_route=None, experiment_id=None, omit_usage=False,
                  allow_live=False, op=None, extra=None, resume=None) -> dict:
        cancel = threading.Event()
        self._inflight[run_id] = cancel
        objective = {"product_recommendation": f"recommend {req.get('category') or '?'}",
                     "order_status": "order status", "refund_eligibility": "refund"}[family]
        tc = {"tracer": self.tracer(source, profile, sink), "world": world,
              "session_id": session_id, "task_id": task_id, "run_id": run_id, "run_seq": seq,
              "family": family, "facts": self._facts(req, world), "objective": objective,
              "request": {k: req.get(k) for k in ("category", "budget", "features",
                                                  "customer_id", "order_id")},
              "prompt_text": text, "cancel": cancel, "latency_scale": latency_scale,
              "force_route": force_route, "experiment_id": experiment_id,
              "omit_usage": omit_usage,
              "provider": self.live_provider if allow_live else None, "resume": resume,
              "execution_context": {"session_id": session_id, "family": family,
                                    "strategy": strategy, "text": text,
                                    "customer_id": req.get("customer_id"),
                                    "auto_resume": bool(allow_live and source == "demo")}}
        box: dict = {}
        done = threading.Event()

        def finish(out) -> dict:
            return self._publish_message(op, session_id, task_id, run_id, family, seq, req,
                                         out, extra)

        def go():
            out = None
            try:
                if op:
                    # Durable milestone before any agent/tool/model work: from
                    # here on a failure is not proof that nothing ran (IV03).
                    self.ops.update_reserved(op[0], op[1], {
                        "dispatched_ns": now_ns(), "session_id": session_id,
                        "task_id": task_id, "family": family, "seq": seq,
                        "request": req, "extra": extra or {}})
                out = self.runtime.execute_or_fallback(
                    task_context=tc, input_data=req,
                    agent_fallback=self._adapter(family, strategy, options))
                if op:
                    self.ops.update_reserved(op[0], op[1], {"outcome": out})
                box["response"] = finish(out)
            except Exception as e:  # noqa: BLE001 - surfaced to the caller below
                box["error"] = f"{type(e).__name__}: {e}"
                if op:
                    recorded = out is not None
                    try:
                        self.ops.fail(op[0], op[1], {"message": box["error"]}, 500,
                                      state="uncertain",
                                      recovery=f"{DISPATCHED}: " + (
                                          "result recorded; publication failed" if recorded
                                          else "runtime raised before a result was recorded"))
                    except Fenced:
                        pass
            finally:
                self._inflight.pop(run_id, None)
                done.set()
        th = threading.Thread(target=go, name=f"run-{run_id}", daemon=True)
        th.start()
        if not done.wait(wait_s):
            out = {"session_id": session_id, "task_id": task_id, "run_id": run_id,
                   "status": "running", "family": family, **(extra or {})}
            if op:
                out.update({"operation_id": op[0], "poll": f"/api/v1/operations/{op[0]}"})
            return out
        if "error" in box:
            raise RuntimeError(box["error"])
        return box["response"]

    def cancel_run(self, run_id: str) -> dict:
        ev = self._inflight.get(run_id)
        if ev is None:
            row = self.catalog.q1("SELECT status FROM runs WHERE run_id=?", (run_id,))
            if row is None:
                raise KeyError(run_id)
            return {"run_id": run_id, "cancel_requested": False, "status": row["status"],
                    "note": "run is not in flight; nothing to cancel"}
        ev.set()
        return {"run_id": run_id, "cancel_requested": True,
                "note": "cooperative cancellation: an already dispatched call is not undone"}

    # -- benchmark ---------------------------------------------------------------
    def benchmark_plan(self, split: str) -> list[dict]:
        m = scenarios.load(split)
        sc = m["scenarios"]
        explicit = [s for s in sc if s["type"] in ("R01", "R02")]
        plan = []

        def add(s, strategy, **extra):
            plan.append({"scenario": s, "strategy": strategy, **extra})
        for i in range(32):
            add(explicit[i % len(explicit)], "sequential")
        for strat, n in (("batched", 12), ("concurrent", 12), ("dependent", 6),
                         ("retry_search", 6), ("cheap_wrong", 8)):
            for i in range(n):
                add(explicit[(i * 3 + 1) % len(explicit)], strat)
        for s in sc:
            if s["type"] in ("R04", "R05", "R07", "R12"):
                add(s, "sequential")
                add(s, "batched")
        for i in range(3):
            add(explicit[i], "sequential", variant="missing_usage")
        for i in range(2):
            add(explicit[i + 1], "batched", variant="split_duplicate")
        for i in range(2):
            add(explicit[i + 2], "sequential", variant="no_end_marker")
        for oid in ("ord_1001", "ord_1003", "ord_1004", "ord_1005"):
            plan.append({"order": f"where is my order {oid}?", "strategy": "sequential"})
        plan.append({"order": "I want a refund for ord_1002", "strategy": "sequential"})
        plan.append({"order": "please refund ord_1003", "strategy": "sequential"})
        plan.append({"order": "refund ord_1005 now", "strategy": "sequential",
                     "skip_eligibility_check": True})
        return plan

    def run_benchmark(self, split: str = "holdout", progress=None, check=None,
                      latency_scale: float = 0.25) -> dict:
        plan = self.benchmark_plan(split)
        tmp = tempfile.mkdtemp(prefix="aelio-bench-", dir=self._scratch())
        world = World.fresh(tmp)
        counts: dict[str, int] = {}
        try:
            for i, item in enumerate(plan):
                if check:
                    check()
                session = self.new_session()["session_id"]
                if "order" in item:
                    parsed = demo_agent.parse(item["order"])
                    parsed["customer_id"] = "cust_ada"
                    fam = FAMILY_OF_INTENT[parsed["intent"]]
                    self._run_task(session, f"demo:task_{secrets.token_hex(6)}",
                                   f"demo:run_{secrets.token_hex(6)}", 1, fam, parsed,
                                   item["order"], "sequential", item, world,
                                   latency_scale=latency_scale)
                    counts[fam] = counts.get(fam, 0) + 1
                else:
                    self._scenario_task(item["scenario"], item["strategy"], world, session,
                                        latency_scale, variant=item.get("variant"))
                    k = item.get("variant") or item["strategy"]
                    counts[k] = counts.get(k, 0) + 1
                if progress:
                    progress(i + 1, len(plan))
        finally:
            world.remove()
        self.assembler.sweep_stale()
        return {"split": split, "tasks": len(plan), "by_kind": counts,
                "note": "fixture model and fixture usage; timings are simulated"}

    def _scenario_task(self, s: dict, strategy: str, world: World, session: str,
                       latency_scale: float, variant: str | None = None,
                       force_route=None, experiment_id=None, source="demo") -> dict:
        ns = "eval" if source == "eval" else "demo"
        task_id = f"{ns}:task_{secrets.token_hex(6)}"
        req = None
        outs = []
        for turn, text in enumerate(s["turns"], 1):
            for f, n in (s.get("faults") or {}).items():
                if turn == 1:
                    world.faults[f] = n
            parsed = demo_agent.parse(text)
            parsed["customer_id"] = s["customer_id"]
            req = parsed if req is None else demo_agent.merge(req, parsed)
            sink, profile = None, None
            if variant == "missing_usage":
                profile = "redacted"
            collector = None
            if variant in ("split_duplicate", "no_end_marker"):
                collector = _Collector()
                sink = collector
            out = self._run_task(session, task_id, f"{ns}:run_{secrets.token_hex(6)}", turn,
                                 "product_recommendation", req, text, strategy, {}, world,
                                 latency_scale=latency_scale, source=source, profile=profile,
                                 sink=sink, force_route=force_route,
                                 experiment_id=experiment_id,
                                 omit_usage=variant == "missing_usage")
            if collector is not None:
                self._replay(collector, variant)
            outs.append(out)
            if out["status"] != "waiting_input":
                break
        return {"task_id": task_id, "runs": outs}

    def _replay(self, collector: "_Collector", variant: str) -> None:
        bodies = collector.bodies
        sid = self.src_demo
        if variant == "no_end_marker":
            for b in bodies:
                doc = json.loads(b)
                for rs in doc["resourceSpans"]:
                    for ss in rs["scopeSpans"]:
                        ss["spans"] = [x for x in ss["spans"]
                                       if not x["name"].startswith("invoke_agent")]
                self.ingestor.accept(json.dumps(doc).encode(), source_id=sid)
            return
        # split_duplicate: out of order, duplicated, and re-batched under a new name
        for b in reversed(bodies):
            self.ingestor.accept(b, source_id=sid)
        self.ingestor.accept(bodies[0], source_id=sid)
        spans = []
        for b in bodies:
            doc = json.loads(b)
            for rs in doc["resourceSpans"]:
                for ss in rs["scopeSpans"]:
                    spans.extend(ss["spans"])
        doc = json.loads(bodies[0])
        doc["resourceSpans"][0]["scopeSpans"][0]["spans"] = list(reversed(spans))
        self.ingestor.accept(json.dumps(doc).encode(), source_id=sid)

    def _job_benchmark(self, ctx) -> dict:
        split = ctx.params.get("split", "holdout")
        scale = float(ctx.params.get("latency_scale", min(0.25, self.latency_scale)))
        return self.run_benchmark(split, progress=ctx.progress, check=ctx.check,
                                  latency_scale=scale)

    # -- experiments ---------------------------------------------------------------
    def create_experiment(self, p: dict, idempotency_key=None) -> dict:
        split = p.get("split", "holdout")
        if split not in ("development", "holdout"):
            raise ValueError("split: development|holdout")
        baseline = p.get("baseline") or "agent:sequential"
        candidate = p.get("candidate") or "workflow:recommend_from_catalog@1"
        for arm in (baseline, candidate):
            self._check_arm(arm)
        if p.get("provider_mode", "fixture") != "fixture":
            raise ValueError("provider_mode: only 'fixture' is configured; live providers need "
                             "explicit configuration and a spend limit")
        budget = {"max_model_calls": int(p.get("max_model_calls", 2000))}
        thresholds = {"critical_failures": 0, "mandatory_pass": True,
                      "require_fewer_model_turns": True}
        eid = new_id("exp")
        source = None
        if p.get("source"):
            src = p["source"]
            if not isinstance(src, dict) or not src.get("snapshot_id"):
                raise ValueError("source: needs the snapshot_id of the comparison it came from")
            snap = self.analytics.snapshots.get(src["snapshot_id"])
            source = {"snapshot_id": snap["snapshot_id"], "view": snap["view"],
                      "filters": snap["filters"], "captured_ns": snap["created_ns"],
                      "variants": [str(v) for v in (src.get("variants") or [])][:4],
                      "family": src.get("family")}
        rev = self.catalog.revision()
        with self.catalog.tx() as c:
            c.execute("INSERT INTO experiments(experiment_id, name, dataset_id, split, "
                      "baseline, candidate, evaluator, provider_mode, budget, thresholds, job_id,"
                      " status, report, created_ns, snapshot_revision, source) VALUES "
                      "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, p.get("name") or f"{candidate} vs {baseline}",
                       f"recommendations-{split}", split, baseline, candidate,
                       "recommendation_correctness_v1", "fixture", dumps(budget),
                       dumps(thresholds), None, "pending", None, now_ns(), rev,
                       dumps(source) if source else None))
            if source:
                self.analytics.snapshots.pin(source["snapshot_id"], f"experiment:{eid}")
            aid = self.catalog.audit(c, "experiment.create", "experiment", eid,
                                     after={"baseline": baseline, "candidate": candidate,
                                            "split": split})
        job, _ = self.jobs.create("experiment", {"experiment_id": eid}, budget,
                                  idempotency_key=idempotency_key)
        with self.catalog.tx() as c:
            c.execute("UPDATE experiments SET job_id=? WHERE experiment_id=?", (job["job_id"], eid))
        return {"experiment": self.experiment(eid), "job": job, "audit_id": aid}

    def _check_arm(self, arm: str) -> None:
        if arm.startswith("agent:"):
            if arm[6:] not in demo_agent.STRATEGIES:
                raise ValueError(f"arm {arm!r}: unknown agent strategy")
        elif arm.startswith("workflow:"):
            try:
                wid, ver = arm[9:].rsplit("@", 1)
                row = self.catalog.q1("SELECT status, validation FROM workflows WHERE "
                                      "workflow_id=? AND version=?", (wid, int(ver)))
            except ValueError:
                raise ValueError(f"arm {arm!r}: use workflow:<id>@<version>") from None
            if not row:
                raise ValueError(f"arm {arm!r}: workflow version not found")
            v = loads(row["validation"], {}) or {}
            if not v.get("valid"):
                raise ValueError(f"arm {arm!r}: workflow version is not validated")
        else:
            raise ValueError(f"arm {arm!r}: use agent:<strategy> or workflow:<id>@<version>")

    def _reconcile_experiments(self) -> list[str]:
        """Experiments whose job ended without finishing them are `interrupted`."""
        rows = self.catalog.q(
            "SELECT e.experiment_id FROM experiments e JOIN jobs j ON j.job_id=e.job_id "
            "WHERE e.status IN ('pending','running') AND j.status IN "
            "('interrupted','failed','cancelled')")
        ids = [r["experiment_id"] for r in rows]
        with self.catalog.tx() as c:
            for eid in ids:
                c.execute("UPDATE experiments SET status='interrupted' WHERE experiment_id=? "
                          "AND status IN ('pending','running')", (eid,))
        return ids

    def _job_experiment(self, ctx) -> dict:
        eid = ctx.params["experiment_id"]
        exp = self.catalog.q1("SELECT * FROM experiments WHERE experiment_id=?", (eid,))
        manifest = loads(self.catalog.q1("SELECT manifest FROM datasets WHERE dataset_id=? "
                                         "ORDER BY version DESC LIMIT 1",
                                         (exp["dataset_id"],))["manifest"])
        with self.catalog.tx() as c:
            c.execute("UPDATE experiments SET status='running' WHERE experiment_id=?", (eid,))
        cases = manifest["scenarios"]
        arms = [("baseline", exp["baseline"]), ("candidate", exp["candidate"])]
        rng = random.Random(f"{eid}")
        total = len(cases) * 2
        done = 0
        base = World.fresh(tempfile.mkdtemp(prefix="aelio-exp-base-", dir=self._scratch()))
        try:
            for s in cases:
                order = arms[:]
                rng.shuffle(order)
                for arm_name, arm in order:
                    ctx.check()
                    existing = self.catalog.q1("SELECT status FROM experiment_cases WHERE "
                                               "experiment_id=? AND scenario_id=? AND arm=?",
                                               (eid, s["scenario_id"], arm_name))
                    if existing and existing["status"] == "done":
                        done += 1
                        continue
                    tmp = tempfile.mkdtemp(prefix="aelio-case-", dir=self._scratch())
                    world = World.copy_of(base, tmp)
                    try:
                        rec = self._run_case(eid, s, arm, world)
                    finally:
                        world.remove()
                    ctx.charge(model_calls=rec["metrics"]["model_calls"])
                    with self.catalog.tx() as c:
                        c.execute("INSERT OR REPLACE INTO experiment_cases VALUES "
                                  "(?,?,?,?,?,?,?,?,?,?,?)",
                                  (eid, s["scenario_id"], arm_name, "done", rec["task_id"],
                                   dumps(rec["run_ids"]), dumps(rec["result"]),
                                   dumps(rec["evaluation"]), dumps(rec["metrics"]),
                                   rec.get("error"), now_ns()))
                    done += 1
                    ctx.progress(done, total)
        except BaseException:
            with self.catalog.tx() as c:
                c.execute("UPDATE experiments SET status=? WHERE experiment_id=?",
                          ("cancelled" if ctx.cancelled() else "failed", eid))
            raise
        finally:
            base.remove()
        report = self.experiment_report(eid)
        with self.catalog.tx() as c:
            c.execute("UPDATE experiments SET status='completed', report=? WHERE "
                      "experiment_id=?", (dumps(report), eid))
        return {"experiment_id": eid, "gate": report["quality_gate"]}

    def _run_case(self, eid: str, s: dict, arm: str, world: World) -> dict:
        session = f"eval:ses_{secrets.token_hex(6)}"
        if arm.startswith("agent:"):
            strategy, force = arm[6:], "agent"
        else:
            strategy, force = "sequential", arm
        t0 = time.perf_counter()
        r = self._scenario_task(s, strategy, world, session, min(0.25, self.latency_scale),
                                force_route=force,
                                experiment_id=eid, source="eval")
        wall = (time.perf_counter() - t0) * 1e3
        runs = r["runs"]
        last = runs[-1]
        from .outcomes import evaluate
        req = dict(demo_agent.parse(s["turns"][0]))
        for t in s["turns"][1:]:
            req = demo_agent.merge(req, demo_agent.parse(t))
        ev = evaluate(last.get("result") if last.get("result") else None, req,
                      world_catalog(world)) if last["status"] != "failed" or \
            last.get("result") else {"result": "fail", "criteria": [{
                "id": "produced_result", "passed": False, "critical": False,
                "reason": last.get("reason")}], "critical_failures": 0,
                "reason": last.get("reason")}
        if last["status"] == "waiting_input":
            ev["result"] = "waiting"
        rows = self.catalog.q("SELECT * FROM runs WHERE task_id=?", (r["task_id"],))
        tok = [((x["input_tokens"] or 0) + (x["output_tokens"] or 0)) for x in rows]
        metrics = {"runs": len(runs), "model_calls": sum(x["model_calls"] or 0 for x in runs),
                   "tool_attempts": sum(x["tool_attempts"] or 0 for x in runs),
                   "tokens": sum(tok), "cost_usd": sum((x["cost_usd"] or 0) for x in rows),
                   "fixture_wall_ms": wall, "routed": [x.get("mode") for x in runs],
                   "fallback": [x.get("fallback_reason") for x in runs if
                                x.get("fallback_reason")],
                   "eligible_at_entry": (runs[0].get("route") or {}).get("eligible")}
        return {"task_id": r["task_id"], "run_ids": [x["run_id"] for x in runs],
                "result": last.get("result"), "evaluation": ev, "metrics": metrics}

    def experiment(self, eid: str) -> dict | None:
        e = self.catalog.q1("SELECT * FROM experiments WHERE experiment_id=?", (eid,))
        if not e:
            return None
        job = self.jobs.get(e["job_id"]) if e["job_id"] else None
        return {"experiment_id": eid, "name": e["name"], "dataset_id": e["dataset_id"],
                "split": e["split"], "baseline": e["baseline"], "candidate": e["candidate"],
                "evaluator": e["evaluator"], "provider_mode": e["provider_mode"],
                "budget": loads(e["budget"]), "thresholds": loads(e["thresholds"]),
                "status": e["status"], "job": job, "report": loads(e["report"]),
                "created_ns": e["created_ns"], "snapshot_revision": e["snapshot_revision"],
                "source": loads(e["source"]) if "source" in e.keys() and e["source"] else None,
                "evidence_label": "fixture: deterministic model, simulated usage and timing"}

    def experiment_report(self, eid: str) -> dict:
        e = self.catalog.q1("SELECT * FROM experiments WHERE experiment_id=?", (eid,))
        cases = self.catalog.q("SELECT * FROM experiment_cases WHERE experiment_id=? ORDER BY "
                               "scenario_id, arm", (eid,))
        manifest = loads(self.catalog.q1("SELECT manifest FROM datasets WHERE dataset_id=? "
                                         "ORDER BY version DESC LIMIT 1",
                                         (e["dataset_id"],))["manifest"])
        by_s = {s["scenario_id"]: s for s in manifest["scenarios"]}
        pairs: dict[str, dict] = {}
        for c in cases:
            pairs.setdefault(c["scenario_id"], {})[c["arm"]] = {
                "task_id": c["task_id"], "run_ids": loads(c["run_ids"], []),
                "evaluation": loads(c["evaluation"], {}), "metrics": loads(c["metrics"], {}),
                "status": c["status"]}
        rows = []
        tot = {a: {"model_calls": 0, "tool_attempts": 0, "tokens": 0, "cost_usd": 0.0,
                   "pass": 0, "fail": 0, "other": 0, "critical": 0, "tasks": 0, "runs": 0,
                   "coverage": {k: 0 for k in ("verified", "partial", "unknown", "failed")}}
               for a in ("baseline", "candidate")}
        uncovered = []
        mandatory_fail, fallback_ok, fewer = [], True, False
        for sid, arms in sorted(pairs.items()):
            s = by_s.get(sid, {})
            row = {"scenario_id": sid, "type": s.get("type"), "template": s.get("template"),
                   "expected": s.get("expected")}
            for a, v in arms.items():
                ev = v["evaluation"]
                m = v["metrics"]
                t = tot[a]
                t["tasks"] += 1
                t["runs"] += m.get("runs", 0)
                for k in ("model_calls", "tool_attempts", "tokens", "cost_usd"):
                    t[k] += m.get(k, 0) or 0
                res = ev.get("result")
                t["pass" if res == "pass" else "fail" if res == "fail" else "other"] += 1
                t["critical"] += ev.get("critical_failures", 0) or 0
                cov = (ev.get("coverage") or {}).get("status") or "unknown"
                if res != "waiting":
                    t["coverage"][cov] = t["coverage"].get(cov, 0) + 1
                    if a == "candidate" and cov != "verified":
                        uncovered.append(sid)
                row[a] = {"result": res, "critical_failures": ev.get("critical_failures", 0),
                          "coverage": cov, "structured": ev.get("structured"),
                          "criteria": ev.get("criteria"), "model_calls": m.get("model_calls"),
                          "tool_attempts": m.get("tool_attempts"), "tokens": m.get("tokens"),
                          "cost_usd": m.get("cost_usd"), "routed": m.get("routed"),
                          "fallback": m.get("fallback"), "task_id": v["task_id"],
                          "run_ids": v["run_ids"], "eligible": m.get("eligible_at_entry")}
            b, c = row.get("baseline"), row.get("candidate")
            if b and c:
                row["delta_model_calls"] = (c["model_calls"] or 0) - (b["model_calls"] or 0)
                if c["result"] != "pass" and (s.get("expected") or {}).get(
                        "final_outcome") == "pass":
                    mandatory_fail.append(sid)
                exp_fb = (s.get("expected") or {}).get("fallback")
                if exp_fb and e["candidate"].startswith("workflow:") and not c["fallback"]:
                    fallback_ok = False
                if c.get("eligible") is True and c["model_calls"] < b["model_calls"]:
                    fewer = True
            rows.append(row)
        crit = tot["candidate"]["critical"]
        complete = len(cases) == 2 * len(by_s)
        gate = {"critical_failures": crit, "mandatory_failures": mandatory_fail,
                "fallback_correct": fallback_ok, "fewer_model_turns": fewer,
                "complete": complete, "visible_answer_unverified": uncovered,
                "passed": complete and crit == 0 and not mandatory_fail and fallback_ok and fewer
                and not uncovered}
        reasons = []
        if not complete:
            reasons.append("experiment incomplete: partial evidence cannot qualify activation")
        if crit:
            reasons.append(f"{crit} critical correctness failures in the candidate")
        if mandatory_fail:
            reasons.append(f"mandatory scenarios failed: {', '.join(mandatory_fail)}")
        if not fallback_ok:
            reasons.append("a fault scenario did not fall back")
        if not fewer:
            reasons.append("no eligible scenario used fewer model turns")
        if uncovered:
            reasons.append(f"candidate answers not verified as delivered (unknown or failed "
                           f"visible coverage): {', '.join(uncovered[:5])}")
        gate["reasons"] = reasons
        cand = e["candidate"]
        cand_hash = None
        if cand.startswith("workflow:"):
            wid, ver = cand[9:].rsplit("@", 1)
            row_ = self.catalog.q1("SELECT content_hash FROM workflows WHERE workflow_id=? AND "
                                   "version=?", (wid, int(ver)))
            cand_hash = row_["content_hash"] if row_ else None
        return {"experiment_id": eid, "dataset": e["dataset_id"],
                "dataset_hash": manifest.get("content_hash"), "split": e["split"],
                "baseline": e["baseline"], "candidate": e["candidate"],
                "evaluator": evidence_contracts()["evaluator"],
                "contracts": evidence_contracts(), "candidate_content_hash": cand_hash,
                "pricing": "fixture-prices/1", "provider_mode": "fixture",
                "evidence_label": "FIXTURE — deterministic model; token, cost and timing figures "
                                  "demonstrate mechanics only, not real-provider savings",
                "totals": tot, "cases": rows, "quality_gate": gate,
                "unit_note": "Totals are per task (all runs, routing and fallback included)."}

    def experiments(self) -> list[dict]:
        return [self.experiment(r["experiment_id"]) for r in self.catalog.q(
            "SELECT experiment_id FROM experiments ORDER BY created_ns DESC LIMIT 100")]

    # -- workflows --------------------------------------------------------------
    def _insert_workflow(self, defn: dict, status: str, source: dict, validation=None) -> None:
        with self.catalog.tx() as c:
            c.execute("INSERT INTO workflows VALUES (?,?,?,?,?,?,?,?,?)",
                      (defn["id"], defn["version"], status, dumps(defn), dumps(source),
                       None if validation is None else dumps(validation),
                       wfmod.content_hash(defn), now_ns(), 1))
            self.catalog.audit(c, "workflow.create", "workflow", f"{defn['id']}@{defn['version']}",
                               after={"status": status, "source": source})

    def workflow_versions(self, wid: str) -> list[dict]:
        return [self._wf(r) for r in self.catalog.q(
            "SELECT * FROM workflows WHERE workflow_id=? ORDER BY version DESC", (wid,))]

    def _wf(self, r) -> dict:
        defn = loads(r["definition"])
        acts = [dict(a) for a in self.catalog.q(
            "SELECT * FROM activations WHERE workflow_id=? AND workflow_version=? ORDER BY "
            "created_ns DESC", (r["workflow_id"], r["version"]))]
        for a in acts:
            a["scope"] = loads(a["scope"], {})
        return {"workflow_id": r["workflow_id"], "version": r["version"], "status": r["status"],
                "definition": defn, "yaml": wfmod.to_yaml(defn), "source": loads(r["source"]),
                "validation": loads(r["validation"]), "content_hash": r["content_hash"],
                "created_ns": r["created_ns"], "revision": r["revision"], "activations": acts,
                "evaluations": [self.experiment(x["experiment_id"]) for x in self.catalog.q(
                    "SELECT experiment_id FROM experiments WHERE candidate=? ORDER BY created_ns "
                    "DESC", (f"workflow:{r['workflow_id']}@{r['version']}",))]}

    def workflows(self) -> list[dict]:
        out = []
        for r in self.catalog.q("SELECT workflow_id, MAX(version) v FROM workflows GROUP BY "
                                "workflow_id ORDER BY workflow_id"):
            row = self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? AND version=?",
                                  (r["workflow_id"], r["v"]))
            w = self._wf(row)
            vrows = self.catalog.q("SELECT version, status, validation, source FROM workflows "
                                   "WHERE workflow_id=? ORDER BY version", (r["workflow_id"],))
            w["versions"] = [x["version"] for x in vrows]
            w["version_info"] = [{"version": x["version"], "status": x["status"],
                                  "valid": bool((loads(x["validation"], {}) or {}).get("valid")),
                                  "variant_id": (loads(x["source"], {}) or {}).get("variant_id")}
                                 for x in vrows]
            w["active"] = any(a["status"] == "active" for v in w["versions"]
                              for a in self.catalog.q(
                                  "SELECT status FROM activations WHERE workflow_id=? AND "
                                  "workflow_version=?", (r["workflow_id"], v)))
            out.append(w)
        return out

    def create_workflow(self, p: dict) -> dict:
        if p.get("template"):
            defn = wfmod.template()
            defn["id"] = p.get("id") or f"recommend_{secrets.token_hex(3)}"
            source = {"template": "recommend_from_catalog"}
        elif p.get("variant_id"):
            v = self.analytics.variant_detail(p["variant_id"], {})
            if not v:
                raise KeyError(p["variant_id"])
            if v.get("superseded"):
                raise ValueError(f"variant_id: {p['variant_id']} is a superseded identity; "
                                 "choose one of its current variants")
            status = self.catalog.q1("SELECT identity_status FROM variants WHERE variant_id=?",
                                     (p["variant_id"],))["identity_status"]
            if status != "resolved":
                raise ValueError(f"variant_id: identity is {status}; an unresolved or legacy "
                                 "shape cannot seed a workflow")
            fam = families.get(self.catalog, "product_recommendation")
            defn = wfmod.draft_from_variant(v, fam["family_id"], fam["version"], self.registry)
            source = {"variant_id": p["variant_id"],
                      "representative_run": v.get("representative_run"),
                      "identity_version": v.get("fingerprint_version")}
        elif p.get("yaml") or p.get("definition"):
            defn = wfmod.parse(p.get("yaml") or p["definition"])
            source = {"authored": True}
        else:
            raise ValueError("provide template, variant_id, yaml or definition")
        if not isinstance(defn.get("id"), str) or not defn["id"]:
            raise ValueError("id: required")
        _check_id("id", defn["id"])
        if self.catalog.q1("SELECT 1 FROM workflows WHERE workflow_id=?", (defn["id"],)):
            raise FileExistsError(defn["id"])
        defn["version"] = 1
        self._insert_workflow(defn, "draft", source)
        return self._wf(self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? AND "
                                        "version=1", (defn["id"],)))

    def update_workflow(self, wid: str, p: dict, expected_revision: int | None,
                        request_id=None) -> dict:
        latest = self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? ORDER BY version "
                                 "DESC LIMIT 1", (wid,))
        if not latest:
            raise KeyError(wid)
        defn = wfmod.parse(p.get("yaml") or p.get("definition") or {})
        defn["id"] = wid
        if latest["status"] == "draft":
            if expected_revision is not None and latest["revision"] != expected_revision:
                raise families.RevisionConflict(latest["revision"])
            defn["version"] = latest["version"]
            with self.catalog.tx() as c:
                c.execute("UPDATE workflows SET definition=?, content_hash=?, validation=NULL, "
                          "revision=revision+1 WHERE workflow_id=? AND version=?",
                          (dumps(defn), wfmod.content_hash(defn), wid, latest["version"]))
                aid = self.catalog.audit(c, "workflow.save_draft", "workflow",
                                         f"{wid}@{latest['version']}", request_id=request_id)
            ver = latest["version"]
        else:
            ver = latest["version"] + 1
            defn["version"] = ver
            self._insert_workflow(defn, "draft", {"derived_from": f"{wid}@{latest['version']}"})
            with self.catalog.tx() as c:
                aid = self.catalog.audit(c, "workflow.new_draft", "workflow", f"{wid}@{ver}",
                                         request_id=request_id,
                                         detail=f"derived from immutable v{latest['version']}")
        w = self._wf(self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? AND version=?",
                                     (wid, ver)))
        w["audit_id"] = aid
        return w

    def validate_workflow(self, wid: str, version: int | None = None) -> dict:
        row = self._wf_row(wid, version)
        defn = loads(row["definition"])
        res = wfmod.validate(defn, self.registry)
        res["content_hash"] = row["content_hash"]
        status = "validated" if res["valid"] else row["status"]
        if row["status"] == "validated" and not res["valid"]:
            status = "validated"
        with self.catalog.tx() as c:
            c.execute("UPDATE workflows SET validation=?, status=?, revision=revision+1 WHERE "
                      "workflow_id=? AND version=?", (dumps(res), status, wid, row["version"]))
            aid = self.catalog.audit(c, "workflow.validate", "workflow",
                                     f"{wid}@{row['version']}",
                                     after={"valid": res["valid"], "errors": len(res["errors"])})
        res["audit_id"] = aid
        res["version"] = row["version"]
        res["status"] = status
        return res

    def _wf_row(self, wid, version=None):
        if version is None:
            row = self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? ORDER BY version "
                                  "DESC LIMIT 1", (wid,))
        else:
            row = self.catalog.q1("SELECT * FROM workflows WHERE workflow_id=? AND version=?",
                                  (wid, version))
        if not row:
            raise KeyError(wid)
        return row

    def evaluate_workflow(self, wid: str, p: dict, idempotency_key=None) -> dict:
        row = self._wf_row(wid, p.get("version"))
        return self.create_experiment({"split": p.get("split", "holdout"),
                                       "baseline": p.get("baseline", "agent:sequential"),
                                       "candidate": f"workflow:{wid}@{row['version']}",
                                       "name": f"Sandbox evaluation of {wid}@{row['version']}"},
                                      idempotency_key=idempotency_key)

    def activation_review(self, wid: str, version: int) -> dict:
        row = self._wf_row(wid, version)
        defn = loads(row["definition"])
        problems = []
        v = loads(row["validation"], {}) or {}
        if row["status"] != "validated" or not v.get("valid"):
            problems.append("workflow version is not validated")
        if v.get("content_hash") and v["content_hash"] != row["content_hash"]:
            problems.append("definition changed after validation")
        tv = (defn.get("compatibility") or {}).get("tool_schema_version")
        if tv != self.registry.version:
            problems.append(f"tool schema {tv} is not the deployed {self.registry.version}")
        exps = [self.experiment(x["experiment_id"]) for x in self.catalog.q(
            "SELECT experiment_id FROM experiments WHERE candidate=? ORDER BY created_ns DESC",
            (f"workflow:{wid}@{version}",))]
        passed = [x for x in exps if x["status"] == "completed" and x["report"] and
                  x["report"]["quality_gate"]["passed"]]
        stale = [(x, r) for x in passed if (r := self._evidence_staleness(x["report"],
                                                                         row["content_hash"]))]
        qualifying = [x for x in passed if not self._evidence_staleness(
            x["report"], row["content_hash"])]
        if not qualifying:
            problems.append("no completed experiment for this exact version passed the quality "
                            "gate")
            for x, why in stale[:3]:
                problems.append(f"experiment {x['experiment_id']} is stale evidence: {why}; "
                                "run a new experiment under the current contracts")
        return {"workflow_id": wid, "version": version, "content_hash": row["content_hash"],
                "eligibility": defn.get("eligibility"), "limits": defn.get("limits"),
                "fallback": "default_agent (bounded by limits.max_fallbacks)",
                "scope_allowed": {"families": [defn["family"]["id"]],
                                  "agents": ["demo-shop-agent"], "fixture_only": True},
                "evidence": [{"experiment_id": x["experiment_id"], "split": x["split"],
                              "gate": x["report"]["quality_gate"]} for x in qualifying],
                "problems": problems, "can_activate": not problems,
                "note": "Fixture evidence authorises only the demo scope (fixture traffic of "
                        "demo-shop-agent)."}

    @staticmethod
    def _evidence_staleness(report: dict, content_hash: str | None) -> str | None:
        cur = evidence_contracts()
        got = report.get("contracts") or {}
        diff = [f"{k} {got.get(k) or 'unrecorded'} (current {v})" for k, v in cur.items()
                if got.get(k) != v]
        if diff:
            return "produced under older contracts: " + "; ".join(diff)
        if content_hash and report.get("candidate_content_hash") not in (None, content_hash):
            return "workflow content changed since the experiment ran"
        return None

    def pause_stale_activations(self) -> list[str]:
        """Pause (for review) active activations whose evidence no longer qualifies."""
        paused = []
        for a in self.catalog.q("SELECT * FROM activations WHERE status='active' AND "
                                "workflow_id IS NOT NULL"):
            exp = self.catalog.q1("SELECT report FROM experiments WHERE experiment_id=?",
                                  (a["experiment_id"],)) if a["experiment_id"] else None
            wf = self.catalog.q1("SELECT content_hash FROM workflows WHERE workflow_id=? AND "
                                 "version=?", (a["workflow_id"], a["workflow_version"]))
            report = loads(exp["report"], {}) if exp else {}
            why = self._evidence_staleness(report or {}, wf["content_hash"] if wf else None) \
                if report else "activation has no recorded experiment report"
            if not why:
                continue
            with self.catalog.tx() as c:
                cur = c.execute("UPDATE activations SET status='paused' WHERE activation_id=? "
                                "AND status='active'", (a["activation_id"],))
                if cur.rowcount:
                    self.catalog.audit(c, "workflow.pause_for_review", "activation",
                                       a["activation_id"], actor="system",
                                       detail={"reason": f"stale evidence: {why}",
                                               "applies_to": "new tasks; pinned executions "
                                               "follow their recorded version"})
                    paused.append(a["activation_id"])
        if paused:
            self.bus.publish({"type": "control.changed"})
        return paused

    def activate(self, wid: str, p: dict, request_id=None) -> dict:
        version = int(p["version"])
        pct = int(p.get("percentage", 100))
        if not 0 <= pct <= 100:
            raise ValueError("percentage: 0-100")
        review = self.activation_review(wid, version)
        if not review["can_activate"]:
            raise PermissionError("; ".join(review["problems"]))
        exp_id = p.get("experiment_id") or review["evidence"][0]["experiment_id"]
        if exp_id not in [e["experiment_id"] for e in review["evidence"]]:
            raise PermissionError(f"experiment {exp_id} is not qualifying evidence for this "
                                  f"version")
        scope = {"families": review["scope_allowed"]["families"],
                 "agents": review["scope_allowed"]["agents"], "fixture_only": True,
                 "mode": p.get("mode", "controlled")}
        if scope["mode"] not in ("controlled", "shadow"):
            raise ValueError("mode: controlled|shadow")
        aid = new_id("act")
        with self.catalog.tx() as c:
            prev = c.execute("SELECT activation_id FROM activations WHERE status='active' AND "
                             "workflow_id=? ORDER BY created_ns DESC LIMIT 1", (wid,)).fetchone()
            others = c.execute("SELECT activation_id FROM activations WHERE status='active'"
                               ).fetchall()
            for o in others:
                c.execute("UPDATE activations SET status='superseded', ended_ns=? WHERE "
                          "activation_id=?", (now_ns(), o["activation_id"]))
            c.execute("INSERT INTO activations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (aid, wid, version, dumps(scope), pct, secrets.token_hex(8), exp_id,
                       "active", prev["activation_id"] if prev else
                       (others[0]["activation_id"] if others else None), now_ns(), None,
                       "workspace-operator"))
            audit = self.catalog.audit(c, "workflow.activate", "activation", aid,
                                       after={"workflow": f"{wid}@{version}", "percentage": pct,
                                              "scope": scope, "experiment_id": exp_id},
                                       request_id=request_id)
        self.bus.publish({"type": "control.changed", "activation_id": aid})
        return {"activation_id": aid, "audit_id": audit, "status": "active", "scope": scope,
                "percentage": pct}

    def pause(self, wid: str, request_id=None) -> dict:
        with self.catalog.tx() as c:
            row = c.execute("SELECT activation_id FROM activations WHERE workflow_id=? AND "
                            "status='active' ORDER BY created_ns DESC LIMIT 1", (wid,)).fetchone()
            if not row:
                raise LookupError("no active activation for this workflow")
            c.execute("UPDATE activations SET status='paused' WHERE activation_id=?",
                      (row["activation_id"],))
            audit = self.catalog.audit(c, "workflow.pause", "activation", row["activation_id"],
                                       request_id=request_id)
        self.bus.publish({"type": "control.changed"})
        return {"activation_id": row["activation_id"], "status": "paused", "audit_id": audit}

    def rollback(self, wid: str, request_id=None) -> dict:
        """Atomically return new-task routing to the previous activation or the baseline."""
        with self.catalog.tx() as c:
            row = c.execute("SELECT * FROM activations WHERE workflow_id=? AND status IN "
                            "('active','paused') ORDER BY created_ns DESC LIMIT 1",
                            (wid,)).fetchone()
            if not row:
                raise LookupError("no active or paused activation for this workflow")
            c.execute("UPDATE activations SET status='rolled_back', ended_ns=? WHERE "
                      "activation_id=?", (now_ns(), row["activation_id"]))
            restored = None
            if row["previous_activation_id"]:
                prev = c.execute("SELECT * FROM activations WHERE activation_id=?",
                                 (row["previous_activation_id"],)).fetchone()
                if prev and prev["status"] == "superseded":
                    c.execute("UPDATE activations SET status='active', ended_ns=NULL WHERE "
                              "activation_id=?", (prev["activation_id"],))
                    restored = prev["activation_id"]
            pinned = c.execute("SELECT COUNT(*) n FROM task_routes WHERE activation_id=?",
                               (row["activation_id"],)).fetchone()["n"]
            audit = self.catalog.audit(c, "workflow.rollback", "activation", row["activation_id"],
                                       before={"status": row["status"]},
                                       after={"status": "rolled_back", "restored": restored},
                                       request_id=request_id,
                                       detail={"pinned_tasks_preserved": pinned})
        self.bus.publish({"type": "control.changed"})
        return {"activation_id": row["activation_id"], "status": "rolled_back",
                "restored_activation": restored, "new_tasks_route": "previous activation"
                if restored else "baseline agent", "pinned_tasks_preserved": pinned,
                "audit_id": audit}

    def activation_counts(self, aid: str) -> dict:
        routes = self.catalog.q("SELECT route FROM task_routes WHERE activation_id=?", (aid,))
        runs = self.catalog.q("SELECT status, mode FROM runs WHERE activation_id=?", (aid,))
        return {"eligible_or_considered_tasks": len(routes),
                "routed_tasks": sum(1 for r in routes if r["route"] == "workflow"),
                "runs": len(runs),
                "completed": sum(1 for r in runs if r["status"] == "completed"),
                "fallback": sum(1 for r in runs if r["mode"] == "fallback"),
                "failed": sum(1 for r in runs if r["status"] == "failed"),
                "interrupted": sum(1 for r in runs if r["status"] == "interrupted")}

    # -- policies -----------------------------------------------------------------
    def create_policy(self, p: dict, request_id=None) -> dict:
        pid = p.get("policy_id") or f"pol_{secrets.token_hex(4)}"
        _check_id("policy_id", pid)
        rule = p.get("rule") or {}
        errs = validate_rule(rule)
        if errs:
            raise ValueError("; ".join(errs))
        mode = p.get("mode", "observe")
        if mode == "enforce" and rule["type"] == "eventually":
            raise ValueError("mode: eventuality rules are detection-only and cannot be enforced")
        if mode not in ("observe", "enforce", "disabled"):
            raise ValueError("mode: observe|enforce|disabled")
        with self.catalog.tx() as c:
            if c.execute("SELECT 1 FROM policy_heads WHERE policy_id=?", (pid,)).fetchone():
                raise FileExistsError(pid)
            c.execute("INSERT INTO policies VALUES (?,?,?,?,?,?)",
                      (pid, 1, dumps(rule), mode, dumps(p.get("scope") or {}), now_ns()))
            c.execute("INSERT INTO policy_heads VALUES (?,?,?)", (pid, 1, 1))
            aid = self.catalog.audit(c, "policy.create", "policy", pid,
                                     after={"rule": rule, "mode": mode}, request_id=request_id)
        return {**self.policy(pid), "audit_id": aid}

    def policy(self, pid: str) -> dict | None:
        h = self.catalog.q1("SELECT * FROM policy_heads WHERE policy_id=?", (pid,))
        if not h:
            return None
        cur = self.catalog.q1("SELECT * FROM policies WHERE policy_id=? AND version=?",
                              (pid, h["version"]))
        rule = loads(cur["rule"])
        hist = [{"version": r["version"], "mode": r["mode"], "rule": loads(r["rule"]),
                 "created_ns": r["created_ns"]} for r in self.catalog.q(
            "SELECT * FROM policies WHERE policy_id=? ORDER BY version DESC", (pid,))]
        dec = self.decision_views(self.catalog.q(
            "SELECT * FROM gate_decisions WHERE policy_id=? ORDER BY created_ns DESC LIMIT 50",
            (pid,)))
        totals = {r["verdict"]: r["n"] for r in self.catalog.q(
            "SELECT verdict, COUNT(*) n FROM gate_decisions WHERE policy_id=? GROUP BY verdict",
            (pid,))}
        missing = sum(1 for r in self.catalog.q(
            "SELECT reason FROM gate_decisions WHERE policy_id=? AND verdict != 'allow'", (pid,))
            if is_missing_scope(r["reason"]))
        detect = rule.get("type") == "eventually"
        return {"policy_id": pid, "version": h["version"], "revision": h["revision"],
                "rule": rule, "description": describe_rule(rule), "mode": cur["mode"],
                "scope": loads(cur["scope"], {}),
                "enforceable": not detect, "detection_only": detect,
                "history": hist, "decisions": dec,
                "counts": {v: totals.get(v, 0) for v in ("allow", "would_block", "block")},
                "missing_scope": missing, "surfaces": policy_surfaces(rule)}

    def decision_views(self, rows) -> list[dict]:
        """Gate decisions with missing-scope flags and prerequisite receipt provenance."""
        rules: dict = {}
        out = []
        for r in rows:
            d = dict(r)
            d["missing_scope"] = d["verdict"] != "allow" and is_missing_scope(d["reason"])
            key = (d["policy_id"], d["policy_version"])
            if d["policy_id"] and key not in rules:
                row = self.catalog.q1("SELECT rule FROM policies WHERE policy_id=? AND version=?",
                                      key)
                rules[key] = loads(row["rule"]) if row else {}
            rule = rules.get(key) or {}
            d["prerequisite"] = None
            if rule.get("type") == "requires_predicate" and d["task_id"] and d["resource"]:
                rec = None
                for x in self.catalog.q(
                        "SELECT receipt_id, run_id, tool, status, predicate, created_ns, "
                        "revoked_ns, revoked_reason FROM receipts WHERE task_id=? AND resource=? "
                        "AND predicate IS NOT NULL AND created_ns <= ? ORDER BY created_ns DESC",
                        (d["task_id"], d["resource"], d["created_ns"])):
                    if rule["predicate"] in loads(x["predicate"], {}):
                        rec = x
                        break
                d["prerequisite"] = {"predicate": rule["predicate"], "receipt": rec and {
                    "receipt_id": rec["receipt_id"], "run_id": rec["run_id"],
                    "tool": rec["tool"], "status": rec["status"],
                    "value": loads(rec["predicate"], {}).get(rule["predicate"]),
                    "created_ns": rec["created_ns"], "revoked_ns": rec["revoked_ns"],
                    "revoked_reason": rec["revoked_reason"]}}
            out.append(d)
        return out

    def policies(self) -> list[dict]:
        return [self.policy(r["policy_id"]) for r in self.catalog.q(
            "SELECT policy_id FROM policy_heads ORDER BY policy_id")]

    def update_policy(self, pid: str, p: dict, expected_revision: int, request_id=None) -> dict:
        cur = self.policy(pid)
        if not cur:
            raise KeyError(pid)
        if cur["revision"] != expected_revision:
            raise families.RevisionConflict(cur["revision"])
        rule = p.get("rule", cur["rule"])
        mode = p.get("mode", cur["mode"])
        errs = validate_rule(rule)
        if errs:
            raise ValueError("; ".join(errs))
        if mode == "enforce" and rule["type"] == "eventually":
            raise ValueError("mode: eventuality rules are detection-only and cannot be enforced")
        if mode not in ("observe", "enforce", "disabled"):
            raise ValueError("mode: observe|enforce|disabled")
        v = cur["version"] + 1
        with self.catalog.tx() as c:
            c.execute("INSERT INTO policies VALUES (?,?,?,?,?,?)",
                      (pid, v, dumps(rule), mode, dumps(p.get("scope", cur["scope"])), now_ns()))
            c.execute("UPDATE policy_heads SET version=?, revision=revision+1 WHERE policy_id=?",
                      (v, pid))
            aid = self.catalog.audit(c, "policy.update", "policy", pid,
                                     before={"version": cur["version"], "mode": cur["mode"]},
                                     after={"version": v, "mode": mode}, request_id=request_id)
        self.bus.publish({"type": "control.changed", "policy_id": pid})
        return {**self.policy(pid), "audit_id": aid}

    def preview_policy(self, pid: str | None, rule: dict | None = None,
                       limit_runs: int = 5000) -> dict:
        """Replay a rule over recorded tool calls. Never claims counterfactual outcomes."""
        if rule is None:
            p = self.policy(pid)
            if not p:
                raise KeyError(pid)
            rule = p["rule"]
        errs = validate_rule(rule)
        if errs:
            raise ValueError("; ".join(errs))
        runs = self.catalog.q("SELECT run_id, task_id FROM runs WHERE COALESCE(mode,'') != "
                              "'sandbox_evaluation' ORDER BY start_ns DESC LIMIT ?",
                              (limit_runs,))
        by_run = {r["run_id"]: r["task_id"] for r in runs}
        events = self.ingestor.events_for_runs(list(by_run))
        outs = self.analytics.task_outcomes(set(by_run.values()))
        affected, tasks_hit, detection = [], set(), []
        for rid, rows in events.items():
            tools = sorted([r for r in rows if r["kind"] == "tool"],
                           key=lambda r: r.get("ts_start_ns") or 0)
            facts: set = set()
            counts: dict[str, int] = {}
            for t in tools:
                name = t["name"]
                if rule["type"] == "eventually":
                    continue
                ok = True
                if rule.get("tool") == name:
                    if rule["type"] == "deny_tool":
                        ok = False
                    elif rule["type"] == "max_calls":
                        ok = counts.get(name, 0) < int(rule["limit"])
                    elif rule["type"] == "requires_predicate":
                        ok = (t.get("resource"), rule["predicate"]) in facts
                if not ok:
                    affected.append({"run_id": rid, "task_id": by_run[rid], "tool": name,
                                     "operation_id": t["operation_id"],
                                     "resource": t.get("resource")})
                    tasks_hit.add(by_run[rid])
                counts[name] = counts.get(name, 0) + 1
                if name == "check_refund_eligibility" and t["status"] != "error" and \
                        not t.get("business_error"):
                    facts.add((t.get("resource"), "refund_eligible"))
            if rule["type"] == "eventually" and not any(t["name"] == rule["tool"] for t in tools):
                detection.append(rid)
        overlap = sum(1 for t in tasks_hit if outs.get(t, {}).get("result") == "pass")
        return {"rule": rule, "description": describe_rule(rule),
                "catalog_revision": f"rev-{self.catalog.revision()}",
                "runs_replayed": len(events),
                "affected_calls": len(affected), "affected_tasks": len(tasks_hit),
                "samples": affected[:50], "potential_disruption_tasks": overlap,
                "detection_only_violations": len(detection),
                "note": "Replay of recorded calls. Overlap with passed tasks is a potential "
                        "disruption signal, not a measured false-positive rate; blocking's "
                        "effect on responses, quality or savings is not established."}

    # -- evaluations ---------------------------------------------------------------
    def human_evaluation(self, task_id: str, p: dict, request_id=None) -> dict:
        t = self.catalog.q1("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        if not t:
            raise KeyError(task_id)
        result = p.get("result")
        if result not in ("pass", "fail", "partial", "unknown"):
            raise ValueError("result: pass|fail|partial|unknown")
        crit = p.get("criteria") or []
        if not crit or any(not (c.get("id") and c.get("reason")) for c in crit):
            raise ValueError("criteria: each reviewed criterion needs an id and a reason")
        last = self.catalog.q1("SELECT run_id FROM runs WHERE task_id=? ORDER BY "
                               "COALESCE(run_seq,0) DESC, start_ns DESC LIMIT 1", (task_id,))
        eid = new_id("ev")
        with self.catalog.tx() as c:
            prev = c.execute("SELECT evaluation_id FROM evaluations WHERE task_id=? AND "
                             "superseded_by IS NULL AND (run_id=? OR source_type='human')",
                             (task_id, last["run_id"] if last else None)).fetchall()
            c.execute("INSERT INTO evaluations(evaluation_id, task_id, run_id, evaluator_id, "
                      "evaluator_version, source_type, result, criteria, evidence, reason, "
                      "critical, created_ns, superseded_by, actor) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, task_id, last["run_id"] if last else None, "human_review", 1,
                       "human", result, dumps([{"id": x["id"], "passed": bool(x.get("passed")),
                                                "critical": bool(x.get("critical")),
                                                "reason": x["reason"]} for x in crit]),
                       dumps(p.get("evidence") or []), p.get("reason") or "human review",
                       sum(1 for x in crit if x.get("critical") and not x.get("passed")),
                       now_ns(), None, "workspace-operator"))
            for r in prev:
                c.execute("UPDATE evaluations SET superseded_by=? WHERE evaluation_id=?",
                          (eid, r["evaluation_id"]))
            aid = self.catalog.audit(c, "evaluation.human", "task", task_id,
                                     before={"superseded": [r["evaluation_id"] for r in prev]},
                                     after={"evaluation_id": eid, "result": result},
                                     request_id=request_id)
        self.bus.publish({"type": "tasks.updated", "tasks": [task_id]})
        return {"evaluation_id": eid, "audit_id": aid,
                "superseded": [r["evaluation_id"] for r in prev]}

    # -- families -----------------------------------------------------------------
    def assign_tasks(self, family_id: str, task_ids: list[str], reason: str,
                     expected_version: int | None, preview: bool = False,
                     request_id=None) -> dict:
        fam = families.get(self.catalog, family_id) if family_id != "unclassified" else None
        if family_id != "unclassified" and not fam:
            raise KeyError(family_id)
        if fam and expected_version is not None and fam["version"] != expected_version:
            raise families.RevisionConflict(fam["version"])
        if not reason:
            raise ValueError("reason: required for operator assignment")
        rows = []
        for t in task_ids[:500]:
            tr = self.catalog.q1("SELECT task_id FROM tasks WHERE task_id=?", (t,))
            if not tr:
                rows.append({"task_id": t, "error": "unknown task"})
                continue
            with self.catalog.tx() as c:
                cur = families.current_assignment(c, t)
            row = {"task_id": t, "from": cur["family_id"] if cur else None,
                   "from_method": cur["method"] if cur else None, "to": family_id}
            if cur and families.METHOD_PRIORITY[cur["method"]] > \
                    families.METHOD_PRIORITY["operator"]:
                row["skipped"] = (f"the application labelled this task "
                                  f"{cur['family_id'] or 'unclassified'!r}; an application "
                                  f"label outranks an operator assignment")
            rows.append(row)
        if preview:
            return {"preview": True, "changes": rows}
        done = []
        with self.catalog.tx() as c:
            for r in rows:
                if r.get("error") or r.get("skipped"):
                    continue
                aid = families.assign(c, self.catalog, r["task_id"],
                                      None if family_id == "unclassified" else family_id,
                                      "operator", {"reason": reason}, request_id=request_id)
                if aid:
                    done.append(r["task_id"])
        self.bus.publish({"type": "families.updated", "tasks": done})
        return {"preview": False, "assigned": done,
                "skipped": [r["task_id"] for r in rows if r.get("skipped")], "changes": rows}

    # -- settings ----------------------------------------------------------------
    EDITABLE = {"retention.profile": ("redacted", "messages", "full"),
                "execution.max_model_calls": int, "execution.max_tool_attempts": int,
                "retention.argument_allowlist": list, "theme.default": ("system", "light",
                                                                        "dark"),
                "intake.require_token": bool}

    def settings(self) -> dict:
        out = {}
        for r in self.catalog.q("SELECT * FROM settings ORDER BY key"):
            if r["key"] == "intake.token":
                out[r["key"]] = {"value": None, "revision": r["revision"], "secret": True,
                                 "note": "reveal or rotate explicitly"}
                continue
            out[r["key"]] = {"value": loads(r["value"]), "revision": r["revision"],
                             "editable": r["key"] in self.EDITABLE}
        out["workspace.path"] = {"value": self.ws.root, "editable": False}
        out["workspace.schema_version"] = {"value": self.catalog.version(), "editable": False}
        return out

    def patch_settings(self, changes: dict, expected: dict, request_id=None) -> dict:
        with self.catalog.tx() as c:
            for k, v in changes.items():
                spec = self.EDITABLE.get(k)
                if spec is None:
                    raise ValueError(f"{k}: not an editable setting")
                if isinstance(spec, tuple) and v not in spec:
                    raise ValueError(f"{k}: one of {spec}")
                if spec is bool and not isinstance(v, bool):
                    raise ValueError(f"{k}: true or false")
                if spec is int and (isinstance(v, bool) or not isinstance(v, int)
                                    or not 1 <= v <= 100):
                    raise ValueError(f"{k}: integer 1-100")
                if spec is list and not (isinstance(v, list) and all(isinstance(x, str)
                                                                     for x in v)):
                    raise ValueError(f"{k}: list of strings")
                row = c.execute("SELECT * FROM settings WHERE key=?", (k,)).fetchone()
                if row and k in expected and expected[k] != row["revision"]:
                    raise families.RevisionConflict(row["revision"])
                c.execute("UPDATE settings SET value=?, revision=revision+1, updated_ns=? WHERE "
                          "key=?", (dumps(v), now_ns(), k))
                self.catalog.audit(c, "settings.update", "settings", k,
                                   before={"value": loads(row["value"]) if row else None},
                                   after={"value": v}, request_id=request_id,
                                   detail={"note": "affects future capture only; previously "
                                                   "discarded content cannot be recovered"
                                           if k.startswith("retention") else ""})
        return self.settings()

    def intake_token(self, rotate: bool = False, request_id=None) -> str:
        if rotate:
            tok = secrets.token_urlsafe(18)
            with self.catalog.tx() as c:
                c.execute("UPDATE settings SET value=?, revision=revision+1, updated_ns=? WHERE "
                          "key='intake.token'", (dumps(tok), now_ns()))
                self.catalog.audit(c, "intake.token.rotate", "settings", "intake.token",
                                   request_id=request_id)
            return tok
        with self.catalog.tx() as c:
            self.catalog.audit(c, "intake.token.reveal", "settings", "intake.token",
                               request_id=request_id)
        return self.catalog.setting("intake.token")

    def _schedule_identity_rebuild(self) -> str | None:
        st = self.assembler.identity_state()
        if not st["stale_runs"] and not st["building"]:
            return None
        params = {"reason": "startup: derived identity is older than the current version"}
        key = f"identity_rebuild:{st['exec_version']}:{self.catalog.revision()}:{st['stale_runs']}"
        job, created = self.jobs.create("identity_rebuild", params, idempotency_key=key)
        if not created and job["status"] not in ("pending", "running"):
            job, _ = self.jobs.create("identity_rebuild", params,
                                      idempotency_key=f"{key}:{new_id('retry')}")
        return job["job_id"]

    def _schedule_resumes(self, decisions: list[dict]) -> list[str]:
        out = []
        for d in decisions:
            if d["decision"] != "resume":
                continue
            job, _ = self.jobs.create("workflow_resume", {"execution_id": d["execution_id"],
                                                          "revision": d["revision"]},
                                      idempotency_key=f"resume:{d['execution_id']}:"
                                      f"{d['revision']}")
            out.append(job["job_id"])
        return out

    def _job_workflow_resume(self, ctx) -> dict:
        """Continue an interrupted execution in a new run under the same execution/task."""
        eid, rev = ctx.params["execution_id"], ctx.params["revision"]
        run_id = f"demo:run_{secrets.token_hex(6)}"
        ex = self.runtime.execs.claim_resume(eid, rev, run_id, from_states=("interrupted",))
        v = ex["versions"] or {}
        task = self.catalog.q1("SELECT run_seq FROM live_tasks WHERE task_id=?",
                               (ex["task_id"],))
        seq = (task["run_seq"] if task else ex["run_count"] - 1) + 1
        req = {**ex["input"], "customer_id": v.get("customer_id") or ex["input"].get(
            "customer_id")}
        out = self._run_task(v.get("session_id"), ex["task_id"], run_id, seq,
                             v.get("family") or "product_recommendation", req,
                             v.get("text") or "", v.get("strategy") or "sequential", {},
                             self.world, wait_s=120, latency_scale=self.latency_scale,
                             resume=ex, extra={"resumed_after_restart": True,
                                               "execution_id": eid})
        return {"execution_id": eid, "run_id": run_id, "status": out.get("status"),
                "execution_state": out.get("execution_state")}

    def _job_identity_rebuild(self, ctx) -> dict:
        res = {"status": "building"}
        while res["status"] == "building":
            ctx.check()
            res = self.assembler.rebuild_identities(stop_after=500, progress=ctx.progress)
        return res

    def start_search_index(self, backend: str, budget: dict | None = None,
                           idempotency_key=None) -> dict:
        idx = self.search.start(backend, budget)
        job, _ = self.jobs.create("search_index", {"index_id": idx["index_id"]},
                                  idempotency_key=idempotency_key)
        self.search.attach_job(idx["index_id"], job["job_id"])
        with self.catalog.tx() as c:
            aid = self.catalog.audit(c, "search.index", "search_index", idx["index_id"],
                                     after={"backend": backend, "provider": idx["provider"],
                                            "model": idx["model"], "budget": budget or {}})
        return {"index": self.search.get(idx["index_id"]), "job": job, "audit_id": aid}

    def _job_search_index(self, ctx) -> dict:
        return self.search.build(ctx.params["index_id"], ctx)

    def _job_reindex(self, ctx) -> dict:
        ids = [r["run_id"] for r in self.catalog.q("SELECT DISTINCT run_id FROM event_index "
                                                   "WHERE run_id != ''")]
        for i in range(0, len(ids), 200):
            ctx.check()
            self.assembler.assemble(ids[i:i + 200])
            ctx.progress(min(i + 200, len(ids)), len(ids))
        return {"reassembled_runs": len(ids)}

    # -- connections / imports -------------------------------------------------------
    def connections(self) -> dict:
        out = []
        for s in self.catalog.q("SELECT * FROM sources ORDER BY created_ns"):
            stats = self.catalog.q1(
                "SELECT COUNT(*) n, SUM(CASE WHEN status='committed' THEN 1 ELSE 0 END) ok, "
                "SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) bad, SUM(events_new) ev, "
                "SUM(events_duplicate) dup FROM batches WHERE source_id=?", (s["source_id"],))
            runs = self.catalog.q1("SELECT COUNT(*) n, SUM(CASE WHEN identity_source="
                                   "'legacy_trace' THEN 1 ELSE 0 END) legacy, SUM(CASE WHEN "
                                   "usage_source IN ('unknown','partial') THEN 1 ELSE 0 END) "
                                   "nousage, SUM(CASE WHEN task_id LIKE '%.task' THEN 1 ELSE 0 "
                                   "END) notask FROM runs WHERE source_id=?", (s["source_id"],))
            caps = []
            n = runs["n"] or 0
            if n:
                if runs["legacy"]:
                    caps.append({"field": "aelio.run_id", "missing_in_runs": runs["legacy"],
                                 "effect": "run identity derived from trace id"})
                if runs["notask"]:
                    caps.append({"field": "aelio.task_id", "missing_in_runs": runs["notask"],
                                 "effect": "each run is its own task; clarification chains "
                                           "are not linked"})
                if runs["nousage"]:
                    caps.append({"field": "gen_ai.usage.*", "missing_in_runs": runs["nousage"],
                                 "effect": "tokens and cost unknown"})
            out.append({"source_id": s["source_id"], "kind": s["kind"], "name": s["name"],
                        "namespace": s["namespace"],
                        "last_accepted_ns": s["last_accepted_ns"],
                        "last_committed_ns": s["last_committed_ns"],
                        "batches": stats["n"] or 0, "committed": stats["ok"] or 0,
                        "failed": stats["bad"] or 0, "events": stats["ev"] or 0,
                        "duplicates": stats["dup"] or 0, "runs": n,
                        "missing_capabilities": caps,
                        "capabilities": loads(s["capabilities"], {}),
                        "status": "receiving" if s["last_committed_ns"] else "no data yet"})
        failed = [dict(b) for b in self.catalog.q(
            "SELECT batch_key, source_id, signal, error, received_ns FROM batches WHERE "
            "status='failed' ORDER BY received_ns DESC LIMIT 20")]
        return {"sources": out, "failed_batches": failed, "ingest": self.ingestor.stats(),
                "retention_profile": self.catalog.setting("retention.profile"),
                "imports": [dict(r) for r in self.catalog.q(
                    "SELECT import_id, kind, status, report, created_ns FROM imports ORDER BY "
                    "created_ns DESC LIMIT 20")]}

    def connection_test(self) -> dict:
        """Send one sample trace through the real intake and confirm it committed."""
        from .otlp import Tracer, rand_hex
        sid = self.src_otlp
        trace = rand_hex(16)
        tr = Tracer(DirectSink(self.ingestor, sid), "aelio-connection-test")
        rid = f"conntest_{secrets.token_hex(4)}"
        root = tr.start("invoke_agent connection-test", trace, None,
                        **{"aelio.run_id": rid, "gen_ai.operation.name": "invoke_agent",
                           "aelio.run.status": "completed",
                           "aelio.run.completion_reason": "connection test"})
        tool = tr.start("execute_tool echo", trace, root,
                        **{"aelio.run_id": rid, "gen_ai.operation.name": "execute_tool",
                           "gen_ai.tool.name": "echo"})
        tool.end()
        root.end()
        ok = tr.flush()
        run = self.catalog.q1("SELECT run_id, status FROM runs WHERE run_id=?", (f"otlp:{rid}",))
        return {"sent": ok, "committed": run is not None,
                "run_id": run["run_id"] if run else None,
                "detail": "sample trace accepted, spooled, committed and assembled" if run
                else "sample trace did not reach the catalog"}

    def import_otlp(self, name: str, body: bytes, idempotency_key=None) -> dict:
        if len(body) > 16 * 1024 * 1024:
            raise ValueError("file: at most 16 MiB per import")
        h = hashlib.sha256(body).hexdigest()[:24]
        row = self.catalog.q1("SELECT * FROM imports WHERE kind='otlp' AND source_hash=?", (h,))
        if row:
            return {"import_id": row["import_id"], "status": row["status"], "duplicate": True,
                    "report": loads(row["report"], {})}
        path = os.path.join(self.ws.root, "exports", f"import-{h}.json")
        with open(path, "wb") as f:
            f.write(body)
        iid = new_id("imp")
        with self.catalog.tx() as c:
            c.execute("INSERT INTO imports VALUES (?,?,?,?,?,?,?)",
                      (iid, "otlp", name[:200], h, "pending", "{}", now_ns()))
        job, _ = self.jobs.create("import_otlp", {"import_id": iid, "path": path,
                                                  "name": name[:200]},
                                  idempotency_key=idempotency_key)
        return {"import_id": iid, "job": job, "duplicate": False}

    def _job_import(self, ctx) -> dict:
        iid = ctx.params["import_id"]
        ns = f"imp{iid[4:12]}"
        sid = self.ingestor.ensure_source("import", f"Import {ctx.params['name']}", ns)
        with open(ctx.params["path"], "rb") as f:
            body = f.read()
        try:
            docs = []
            text = body.decode("utf-8")
            try:
                docs = [json.loads(text)]
            except ValueError:
                docs = [json.loads(line) for line in text.splitlines() if line.strip()]
            results = []
            for i, d in enumerate(docs):
                ctx.check()
                sig = "logs" if "resourceLogs" in d else "traces"
                results.append(self.ingestor.accept(json.dumps(d).encode(), signal=sig,
                                                    source_id=sid))
                ctx.progress(i + 1, len(docs))
            report = {"documents": len(docs), "runs": sorted({r for x in results
                                                              for r in x.get("runs", [])}),
                      "source_id": sid}
            status = "committed"
        except Exception as e:  # noqa: BLE001 - recorded on the import row
            report = {"error": f"{type(e).__name__}: {str(e)[:200]}"}
            status = "failed"
        with self.catalog.tx() as c:
            c.execute("UPDATE imports SET status=?, report=? WHERE import_id=?",
                      (status, dumps(report), iid))
        if status == "failed":
            raise RuntimeError(report["error"])
        return report

    # -- export --------------------------------------------------------------------
    def export_runs(self, f: dict, limit: int = 1000) -> list[dict]:
        out = []
        cursor = None
        while len(out) < limit:
            ff = dict(f, limit=min(200, limit - len(out)))
            if cursor:
                ff["cursor"] = cursor
            data, meta = self.analytics.runs(ff)
            for r in data:
                r = dict(r)
                r.pop("search_text", None)
                out.append(r)
            cursor = meta["next_cursor"]
            if not cursor:
                break
        return out

    # -- health ----------------------------------------------------------------------
    def diagnostics(self) -> dict:
        st = self.ingestor.stats()
        lag = None
        row = self.catalog.q1("SELECT MAX(received_ns) r, MAX(committed_ns) c FROM batches")
        if row and row["r"] and row["c"]:
            lag = max(0, (row["r"] - row["c"]) / 1e6)
        return {"workspace": self.ws.root, "schema_version": self.catalog.version(),
                "revision": self.catalog.revision(), "ingest": st, "ingest_lag_ms": lag,
                "jobs": {r["status"]: r["n"] for r in self.catalog.q(
                    "SELECT status, COUNT(*) n FROM jobs GROUP BY status")},
                "active_jobs": self.catalog.q1("SELECT COUNT(*) n FROM jobs WHERE status IN "
                                               "('pending','running','cancelling')")["n"],
                "failed_batches": st["batches"].get("failed", 0),
                "recovery": {k: (len(v) if isinstance(v, list) else v if isinstance(v, int)
                                 else {kk: len(vv) if isinstance(vv, (list, dict)) else vv
                                       for kk, vv in v.items()})
                             for k, v in self.recovery.items()},
                "provider": {"mode": self.provider_info()["mode"],
                             "paid_requests": self.live_provider.calls
                             if self.live_provider else 0},
                "uptime_s": (now_ns() - self.started_ns) / 1e9}

    def _scratch(self) -> str:
        d = os.path.join(self.ws.root, "scratch")
        os.makedirs(d, exist_ok=True)
        return d

    def shutdown(self, timeout_s: float = 10.0) -> dict:
        """Bounded shutdown (IV02): cancel in-flight runs cooperatively, wait at most
        `timeout_s` for jobs, cancel queued tool work and never wait on abandoned
        calls. The report says what was still running."""
        for ev in list(self._inflight.values()):
            ev.set()
        report = {"jobs": self.jobs.shutdown(wait=True, timeout_s=timeout_s),
                  "tools": shutdown_pool()}
        self.catalog.close()
        self.shutdown_report = report
        return report


class _Collector:
    def __init__(self):
        self.bodies: list[bytes] = []

    def __call__(self, body: bytes) -> None:
        self.bodies.append(body)


def copy_workspace(src: str, dest: str) -> None:
    if os.path.exists(dest):
        raise CatalogError(f"{dest} exists")
    shutil.copytree(src, dest)
