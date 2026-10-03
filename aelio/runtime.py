"""Workflow runner and `execute_or_fallback` runtime boundary.

    result = runtime.execute_or_fallback(task_context=ctx, input_data=request,
                                         agent_fallback=agent_adapter)

Routing happens at run entry, before any planning model call:
  1. a task already pinned to a route keeps it (in-flight version pins survive
     configuration changes and rollback);
  2. otherwise the newest active activation in scope is considered; eligibility
     is evaluated three-valued over the entry facts (unknown never qualifies);
  3. allocation is deterministic: sha256(salt:task_id) mod 100 < percentage,
     recorded once per task.
Workflow tool calls use the same Dispatcher (and policy gate) as agent calls.
A fallback receives the original request, task identity, retained successful
results, current facts, remaining budget and completed receipts.
"""
from __future__ import annotations

import hashlib
import threading
import time

from .catalog import dumps, loads, new_id, now_ns
from .control import Cancelled, Dispatcher, RunContext
from .executions import (CLARIFICATION_EXPIRY_S, TERMINAL, BudgetExceeded, DeadlineExceeded,
                         ExecutionBudget, Executions, RevisionConflict)
from .outcomes import EVALUATOR_VERSION, RESULT_SCHEMA, finalize, from_selection
from .outcomes import evaluate as evaluate_recommendation
from .otlp import rand_hex
from .tools import ToolError, validate
from . import workflows as wfmod


def allocate(salt: str, task_id: str, percentage: int) -> bool:
    if percentage <= 0:
        return False
    if percentage >= 100:
        return True
    h = int(hashlib.sha256(f"{salt}:{task_id}".encode()).hexdigest(), 16)
    return h % 100 < percentage


class FixtureProvider:
    """Deterministic model provider: renders grounded output from validated claims."""

    name = "aelio-fixture"
    model = "aelio-fixture-1"
    usage_source = "fixture"

    def compose(self, prompt_version: str, inputs: dict, world=None, timeout_s=None) -> dict:
        products = inputs.get("products") or []
        return from_selection([p["id"] for p in products], products,
                              inputs.get("request") or {})

    def usage(self, inputs: dict) -> tuple[int, int]:
        n = len(inputs.get("products") or [])
        return 160 + 45 * n, 30 + 22 * max(1, n)


def world_catalog(world) -> dict:
    import json
    rows = world.conn().execute("SELECT * FROM products").fetchall()
    return {r["id"]: {"id": r["id"], "name": r["name"], "category": r["category"],
                      "price": r["price"], "in_stock": bool(r["in_stock"]),
                      "features": json.loads(r["features"]), "rating": r["rating"]}
            for r in rows}


class WorkflowFallback(Exception):
    def __init__(self, reason: str, carry: dict):
        super().__init__(reason)
        self.reason = reason
        self.carry = carry


class Runtime:
    def __init__(self, catalog, registry, gate, dispatcher: Dispatcher | None = None,
                 provider=None):
        self.catalog = catalog
        self.registry = registry
        self.gate = gate
        self.dispatcher = dispatcher or Dispatcher(family_of=lambda c: getattr(c, "family",
                                                                               None))
        self.provider = provider or FixtureProvider()
        self.execs = Executions(catalog)

    # -- routing ---------------------------------------------------------------
    def active_activation(self, family: str | None, agent_id: str, fixture: bool):
        rows = self.catalog.q("SELECT * FROM activations WHERE status='active' "
                              "ORDER BY created_ns DESC")
        for r in rows:
            scope = loads(r["scope"], {})
            fams = scope.get("families") or ["*"]
            agents = scope.get("agents") or ["*"]
            if "*" not in fams and family not in fams:
                continue
            if "*" not in agents and agent_id not in agents:
                continue
            if scope.get("fixture_only", True) and not fixture:
                continue
            return r
        return None

    def workflow_def(self, wid: str, version: int) -> dict | None:
        row = self.catalog.q1("SELECT definition FROM workflows WHERE workflow_id=? AND "
                              "version=?", (wid, version))
        return loads(row["definition"]) if row else None

    def route(self, ctx: RunContext, family: str | None, facts: dict,
              force: str | None = None) -> dict:
        t0 = time.perf_counter()
        decision = {"route": "agent", "reason": "no active workflow activation for this family",
                    "activation_id": None, "workflow_id": None, "workflow_version": None,
                    "eligible": None, "pinned": False, "mode": "agent"}
        if force:
            if force.startswith("workflow:"):
                wid, ver = force[len("workflow:"):].rsplit("@", 1)
                defn = self.workflow_def(wid, int(ver))
                elig = wfmod.evaluate_condition(defn["eligibility"], facts) if defn else None
                decision.update(workflow_id=wid, workflow_version=int(ver), eligible=elig,
                                mode="sandbox_evaluation")
                if elig is True:
                    decision.update(route="workflow", reason="experiment arm: eligible")
                else:
                    decision.update(reason="experiment arm: ineligible at entry "
                                    f"({_why(defn, facts) if defn else 'unknown workflow'})")
            else:
                decision.update(reason="experiment arm: baseline agent", mode="sandbox_evaluation")
            decision["overhead_ms"] = (time.perf_counter() - t0) * 1e3
            return decision
        pin = self.catalog.q1("SELECT * FROM task_routes WHERE task_id=?", (ctx.task_id,)) \
            if ctx.task_id else None
        if pin:
            decision.update(route=pin["route"], activation_id=pin["activation_id"],
                            workflow_id=pin["workflow_id"],
                            workflow_version=pin["workflow_version"], pinned=True,
                            reason=f"task pinned at entry: {pin['reason']}")
            if pin["route"] == "workflow":
                decision["mode"] = "controlled_workflow"
                defn = self.workflow_def(pin["workflow_id"], pin["workflow_version"])
                elig = wfmod.evaluate_condition(defn["eligibility"], facts) if defn else None
                decision["eligible"] = elig
                if elig is not True:
                    decision.update(route="agent", mode="agent",
                                    reason=f"pinned workflow ineligible for this run: "
                                    f"{_why(defn, facts) if defn else 'definition missing'}")
            decision["overhead_ms"] = (time.perf_counter() - t0) * 1e3
            return decision
        act = self.active_activation(family, ctx.agent_id, ctx.fixture)
        if act is not None:
            scope = loads(act["scope"], {})
            defn = self.workflow_def(act["workflow_id"], act["workflow_version"])
            elig = wfmod.evaluate_condition(defn["eligibility"], facts) if defn else None
            decision.update(activation_id=act["activation_id"], workflow_id=act["workflow_id"],
                            workflow_version=act["workflow_version"], eligible=elig)
            shadow = scope.get("mode") == "shadow"
            if elig is not True:
                decision["reason"] = f"ineligible at entry: {_why(defn, facts)}"
            elif not allocate(act["salt"], ctx.task_id or ctx.run_id, act["percentage"]):
                decision["reason"] = f"eligible; not allocated ({act['percentage']}% traffic)"
            elif shadow:
                decision.update(reason="shadow eligibility: would route; agent executes",
                                mode="shadow_eligibility")
            else:
                decision.update(route="workflow", mode="controlled_workflow",
                                reason=f"eligible and allocated ({act['percentage']}% traffic)")
            if ctx.task_id and not shadow:
                with self.catalog.tx() as c:
                    c.execute("INSERT OR IGNORE INTO task_routes VALUES (?,?,?,?,?,?,?,?)",
                              (ctx.task_id, act["activation_id"], act["workflow_id"],
                               act["workflow_version"], decision["route"], decision["reason"],
                               dumps(facts), now_ns()))
        decision["overhead_ms"] = (time.perf_counter() - t0) * 1e3
        return decision

    # -- the runtime boundary ---------------------------------------------------
    def execute_or_fallback(self, task_context: dict, input_data: dict, agent_fallback):
        tc = task_context
        tracer = tc["tracer"]
        ctx = RunContext(catalog=self.catalog, tracer=tracer, world=tc["world"],
                         registry=self.registry, gate=self.gate, trace_id=rand_hex(16),
                         session_id=tc.get("session_id"), task_id=tc.get("task_id"),
                         run_id=tc.get("run_id") or new_id("run"),
                         agent_id=tc.get("agent_id", "demo-shop-agent"),
                         deployment_id=tc.get("deployment_id", "demo-shop-agent@1"),
                         fixture=tc.get("fixture", True), experiment_id=tc.get("experiment_id"),
                         latency_scale=tc.get("latency_scale", 1.0),
                         run_seq=tc.get("run_seq", 1), omit_usage=tc.get("omit_usage", False))
        if tc.get("cancel") is not None:
            ctx.cancel = tc["cancel"]
        ctx.execution = None
        ctx.family = tc.get("family")
        ctx.provider = tc.get("provider") or self.provider
        facts = tc.get("facts") or {}
        root = tracer.start("invoke_agent shop-assistant", ctx.trace_id, None, **ctx.base())
        ctx.root = root
        root.attributes.update({"gen_ai.operation.name": "invoke_agent",
                                "gen_ai.agent.name": ctx.agent_id,
                                "aelio.family": tc.get("family"),
                                "aelio.objective": tc.get("objective"),
                                "aelio.run.seq": ctx.run_seq,
                                "aelio.facts": {"facts": facts, "source": "application",
                                                "as_of_ns": now_ns(),
                                                "request": tc.get("request")},
                                "aelio.prompt.text": tc.get("prompt_text")})
        self._live(ctx, "running")
        out = {"run_id": ctx.run_id, "task_id": ctx.task_id, "session_id": ctx.session_id,
               "trace_id": ctx.trace_id}
        resume = tc.get("resume")
        try:
            if resume:
                decision = {"route": "workflow", "mode": "controlled_workflow",
                            "activation_id": resume["activation_id"],
                            "workflow_id": resume["workflow_id"],
                            "workflow_version": resume["workflow_version"],
                            "eligible": None, "pinned": True, "overhead_ms": 0.0,
                            "execution_id": resume["execution_id"],
                            "reason": f"resumed execution {resume['execution_id']} at "
                                      f"{resume['resume_node']} (routing not re-evaluated)"}
            else:
                decision = self.route(ctx, tc.get("family"), facts, tc.get("force_route"))
            ctx.mode = decision["mode"]
            ctx.activation_id = decision["activation_id"]
            if decision["route"] == "workflow":
                ctx.workflow_id = decision["workflow_id"]
                ctx.workflow_version = decision["workflow_version"]
            root.attributes.update(ctx.base())
            rs = tracer.start("aelio.route", ctx.trace_id, root, **ctx.base())
            rs.attributes.update({"aelio.kind": "routing", "aelio.name": "route",
                                  "aelio.operation_id": new_id("op"),
                                  "aelio.route": decision["route"],
                                  "aelio.route.reason": decision["reason"],
                                  "aelio.route.eligible": str(decision["eligible"]),
                                  "aelio.route.overhead_ms": round(decision["overhead_ms"], 3),
                                  "aelio.route.pinned": decision["pinned"]})
            rs.end()
            ctx.route_op = rs.attributes["aelio.operation_id"]
            out["route"] = decision
            tracer.flush()
            if decision["route"] == "workflow":
                defn = self.workflow_def(ctx.workflow_id, ctx.workflow_version)
                ex = resume
                if ex is None:
                    ex = self.new_execution(ctx, defn, input_data, facts,
                                            tc.get("execution_context"))
                ctx.execution_id = ex["execution_id"]
                root.attr("aelio.workflow.execution_id", ex["execution_id"])
                try:
                    res = self.run_workflow(ctx, defn, input_data, facts, ex)
                except WorkflowFallback as fb:
                    root.attr("aelio.fallback.reason", fb.reason)
                    out["fallback_reason"] = fb.reason
                    ctx.mode = "fallback"
                    try:
                        ctx.reserve("fallback")
                        refused = None
                    except BudgetExceeded as e:
                        refused = str(e)
                    if refused:
                        res = {"result": None, "status": "failed",
                               "reason": f"fallback not permitted ({refused}): {fb.reason}"}
                    else:
                        fspan = tracer.start("aelio.fallback", ctx.trace_id, root, **ctx.base())
                        fspan.attributes.update({"aelio.kind": "fallback",
                                                 "aelio.name": "default_agent",
                                                 "aelio.operation_id": new_id("op"),
                                                 "aelio.fallback.reason": fb.reason,
                                                 "aelio.fallback.carried": sorted(fb.carry)})
                        fspan.end()
                        res = agent_fallback(ctx, input_data, fb.carry)
            else:
                res = agent_fallback(ctx, input_data, {})
        except Cancelled as e:
            res = {"result": None, "status": "cancelled", "reason": str(e)}
        except BudgetExceeded as e:
            res = {"result": None, "status": "limit_reached", "reason": str(e)}
        except Exception as e:  # noqa: BLE001 - a crashed run is recorded, not hidden
            res = {"result": None, "status": "failed", "reason": f"{type(e).__name__}: {e}"}
            root.error(type(e).__name__)
        ex_done = self.finish_execution(ctx, res["status"], res.get("reason"))
        status = res["status"]
        result = res.get("result")
        task_status = {"completed": "completed", "waiting_input": "waiting_input",
                       "failed": "failed", "cancelled": "cancelled"}.get(status, "unknown")
        root.attributes.update({"aelio.run.status": status,
                                "aelio.run.completion_reason": res.get("reason"),
                                "aelio.task.status": task_status, "aelio.mode": ctx.mode,
                                "aelio.result": result})
        if status in ("failed",) and root.status != 2:
            root.error(res.get("reason", "failed")[:60])
        root.end()
        tracer.flush()
        self._live(ctx, status)
        out.update(status=status, result=result, reason=res.get("reason"), mode=ctx.mode,
                   model_calls=ctx.model_calls, tool_attempts=ctx.tool_attempts,
                   blocked=ctx.blocked, workflow_id=ctx.workflow_id,
                   workflow_version=ctx.workflow_version, activation_id=ctx.activation_id,
                   export_failures=tracer.export_failures)
        if ex_done:
            out.update(execution_id=ex_done["execution_id"],
                       execution_revision=ex_done["revision"],
                       execution_state=ex_done["state"], pending=ex_done["pending"],
                       budget=ex_done["budget"])
        return out

    def _live(self, ctx, status):
        with self.catalog.tx() as c:
            c.execute("INSERT INTO live_runs VALUES (?,?,?,?,?,?,?) ON CONFLICT(run_id) DO "
                      "UPDATE SET status=excluded.status, updated_ns=excluded.updated_ns",
                      (ctx.run_id, ctx.task_id or "", ctx.session_id or "", status, now_ns(),
                       now_ns(), dumps({"mode": ctx.mode})))

    # -- workflow interpreter ----------------------------------------------------
    def new_execution(self, ctx: RunContext, defn: dict, inp: dict, facts: dict,
                      context: dict | None = None) -> dict:
        retention = "values" if (ctx.fixture or self.checkpoint_values()) else "names_only"
        budget = ExecutionBudget(defn["limits"]).snapshot()
        versions = {"tool_schema_version": self.registry.version,
                    "content_hash": wfmod.content_hash(defn),
                    "catalog_version": _catalog_version(ctx.world),
                    "evaluator_version": EVALUATOR_VERSION, **(context or {})}
        return self.execs.create(ctx.task_id, defn, versions["content_hash"],
                                 ctx.activation_id, _input_only(defn, inp), facts, budget,
                                 retention, ctx.run_id, versions)

    def checkpoint_values(self) -> bool:
        row = self.catalog.q1("SELECT value FROM settings WHERE key='workflow.checkpoint_values'")
        return bool(row and loads(row["value"]))

    def resume_problems(self, ex: dict, world) -> list[str]:
        """Why a saved execution cannot be resumed as-is (empty: resumable)."""
        out = []
        if ex["retention"] != "values":
            out.append("checkpoint kept output names only under the retention policy; "
                       "saved values are required to resume")
        if ex.get("expires_ns") and ex["expires_ns"] < now_ns():
            out.append("checkpoint expired")
        v = ex.get("versions") or {}
        if v.get("tool_schema_version") != self.registry.version:
            out.append(f"tool schema changed ({v.get('tool_schema_version')} -> "
                       f"{self.registry.version})")
        defn = self.workflow_def(ex["workflow_id"], ex["workflow_version"])
        if defn is None:
            out.append("pinned workflow definition missing")
        elif wfmod.content_hash(defn) != ex["content_hash"]:
            out.append("pinned workflow content changed")
        if world is not None and v.get("catalog_version") not in (None,
                                                                  _catalog_version(world)):
            out.append("catalog version changed since the checkpoint")
        return out

    def run_workflow(self, ctx: RunContext, defn: dict, inp: dict, facts: dict,
                     ex: dict | None = None) -> dict:
        nodes = defn["nodes"]
        if ex is None:
            ex = self.new_execution(ctx, defn, inp, facts)
        ctx.execution_id = ex["execution_id"]
        resumed = ex["run_count"] > 1
        outputs: dict[str, object] = dict(ex["outputs"]) if resumed else {}
        ops: dict[str, str] = dict(ex["ops"]) if resumed else {}
        states: dict[str, str] = dict(ex["node_states"]) if resumed else {}
        for nid, st in list(states.items()):
            if st == "running" and nodes.get(nid, {}).get("type") == "wait_input":
                states[nid] = "succeeded"
        budget = ExecutionBudget(defn["limits"], ex["budget"])
        ctx.budget = budget
        ctx.max_model_calls = budget.limits["model"]
        ctx.max_tool_attempts = budget.limits["tool"]
        box = {"ex": ex, "sealed": False, "closed": set()}
        lock = threading.RLock()
        budget.start_segment()

        def cp(state="running", resume=None, pending=None, reason=None):
            with lock:
                if box["sealed"]:
                    return
                kept = outputs if ex["retention"] == "values" else {}
                fields = {"node_states": states, "outputs": kept, "ops": ops,
                          "budget": budget.snapshot(), "state": state, "last_run_id": ctx.run_id}
                if resume is not None:
                    fields["resume_node"] = resume
                if pending is not None or state != "waiting_input":
                    fields["pending"] = pending
                if reason is not None:
                    fields["reason"] = reason
                if state in ("waiting_input",) + TERMINAL:
                    self.execs.revoke(box["ex"]["execution_id"], f"execution {state}")
                box["ex"] = self.execs.save(box["ex"], **fields)
                if state in ("waiting_input",) + TERMINAL:
                    box["sealed"] = True

        def resolve(v):
            if isinstance(v, dict) and set(v) == {"ref"}:
                p = v["ref"].split(".")
                if p[0] == "input":
                    return inp if len(p) == 1 else inp.get(p[1])
                if p[0] == "facts":
                    return facts.get(p[1])
                return outputs.get(p[1])
            if isinstance(v, dict) and set(v) == {"value"}:
                return v["value"]
            if isinstance(v, dict):
                return {k: resolve(x) for k, x in v.items()}
            return v

        def carry():
            c = {"ops": [o for o in ops.values() if o]}
            for nid, val in outputs.items():
                tool = nodes.get(nid, {}).get("tool")
                if tool == "get_preferences":
                    c["preferences"] = val
                if tool == "search_catalog" and isinstance(val, list) and all(
                        isinstance(p, dict) and "price" in p for p in val):
                    c["products"] = val
            return c

        def fallback(reason, c=None):
            budget.end_segment()
            # Fence first: no in-flight attempt of this segment may authorise
            # anything once the fallback is chosen (IV05).
            self.execs.revoke(box["ex"]["execution_id"], f"workflow fell back: {reason}")
            states_fb = dict(states)
            with lock:
                if not box["sealed"]:
                    box["ex"] = self.execs.save(box["ex"], node_states=states_fb,
                                                outputs=outputs if ex["retention"] == "values"
                                                else {}, ops=ops, budget=budget.snapshot(),
                                                reason=f"fallback: {reason}")
            return WorkflowFallback(reason, carry() if c is None else c)

        def run_tool(nid, batch=None):
            n = nodes[nid]
            args = {k: resolve(v) for k, v in (n.get("arguments") or {}).items()}
            args = {k: v for k, v in args.items() if v is not None}
            deps = [ops[d] for d in wfmod.node_ref_deps(n) if ops.get(d)]
            retry = n.get("retry")
            with lock:
                states[nid] = "running"
            auth = self.execs.grant(box["ex"]["execution_id"], nid)
            o = self.dispatcher.dispatch(
                ctx, n["tool"], args, batch_id=batch,
                consumes=deps or ([ctx.route_op] if not batch else None), workflow_node=nid,
                max_retries=retry.get("max") if isinstance(retry, dict) and "max" in retry
                else None,
                timeout_s=(n["timeout_ms"] / 1000) if n.get("timeout_ms") else None,
                authority=auth)
            with lock:
                ops[nid] = o.operation_id
                if box["sealed"] or nid in box["closed"]:
                    return o
                if o.ok:
                    outputs[nid] = o.result
                states[nid] = "succeeded" if o.ok else "uncertain" if o.uncertain else "failed"
            return o

        def run_model(nid):
            n = nodes[nid]
            inputs = {k: resolve(v) for k, v in (n.get("inputs") or {}).items()}
            deps = [ops[d] for d in wfmod.node_ref_deps(n) if ops.get(d)]
            try:
                ctx.reserve("model")
            except DeadlineExceeded:
                raise
            except BudgetExceeded:
                return False, "model call limit reached"
            op = new_id("op")
            with lock:
                states[nid] = "running"
            ms = ctx.tracer.start(f"chat {ctx.provider.model}", ctx.trace_id, ctx.root,
                                  **ctx.base())
            try:
                ctx.sleep(0.02)
                out = _compose(ctx.provider, n["prompt_version"], inputs, ctx.world,
                               budget.timeout(n["timeout_ms"] / 1000 if n.get("timeout_ms")
                                              else None))
                it, ot = ctx.provider.usage(inputs)
            except Exception as e:  # noqa: BLE001 - provider error, distinct from schema
                ms.error("provider_error")
                ms.attributes.update({"gen_ai.operation.name": "chat",
                                      "aelio.operation_id": op, "aelio.consumes": deps,
                                      "aelio.workflow.node": nid})
                ms.end()
                with lock:
                    states[nid] = "failed"
                    ops[nid] = op
                return False, f"model provider error: {type(e).__name__}"
            ms.attributes.update({"gen_ai.operation.name": "chat",
                                  "gen_ai.request.model": ctx.provider.model,
                                  "gen_ai.provider.name": ctx.provider.name,
                                  "aelio.operation_id": op, "aelio.model_turn_id": op,
                                  "aelio.consumes": deps, "aelio.workflow.node": nid,
                                  "aelio.usage.source": ctx.provider.usage_source,
                                  "gen_ai.usage.input_tokens": it,
                                  "gen_ai.usage.output_tokens": ot})
            try:
                out = from_selection((out or {}).get("product_ids") if isinstance(
                    out, dict) else None, inputs.get("products") or [],
                    inputs.get("request") or {})
                errs = validate(out, RESULT_SCHEMA)
            except ValueError as e:
                errs = [str(e)]
            if errs:
                ms.attr("aelio.tool.business_status", "error")
                ms.attr("aelio.error.category", "output_schema_invalid")
                ms.end()
                with lock:
                    states[nid] = "failed"
                    ops[nid] = op
                return False, f"model output failed schema: {errs[0]}"
            ms.end()
            with lock:
                ops[nid] = op
                if box["sealed"] or nid in box["closed"]:
                    return False, "late result discarded"
                outputs[nid] = out
                states[nid] = "succeeded"
            return True, None

        def on_error(nid, reason):
            tgt = nodes[nid].get("on_error")
            if not tgt or nodes[tgt]["type"] == "fallback":
                raise fallback(reason)
            return tgt

        cur = ex["resume_node"] if resumed and ex["resume_node"] else defn["start"]
        cp(resume=cur)
        steps = 0
        try:
            while True:
                steps += 1
                if steps > 4 * len(nodes):
                    raise fallback("step limit exceeded")
                ctx.check_cancel()
                if budget.expired():
                    raise fallback("deadline exceeded")
                n = nodes[cur]
                t = n["type"]
                if t == "parallel":
                    pid = new_id("op")
                    ps = ctx.tracer.start("aelio.workflow parallel", ctx.trace_id, ctx.root,
                                          **ctx.base())
                    ps.attributes.update({"aelio.kind": "workflow",
                                          "aelio.name": f"parallel:{cur}",
                                          "aelio.operation_id": pid, "aelio.workflow.node": cur,
                                          "aelio.consumes": [ctx.route_op]})
                    ps.end()
                    todo = [b for b in n["branches"]
                            if not (states.get(b) == "succeeded" and b in outputs)]
                    done: dict[str, tuple] = {}
                    cond = threading.Condition()

                    def branch(b, pnode=cur):
                        try:
                            if nodes[b]["type"] == "model":
                                ok, why = run_model(b)
                                res = (ok, why)
                            else:
                                o = run_tool(b, batch=pid)
                                res = (o.ok, f"{o.category}: {o.error}")
                            if res[0] and b not in box["closed"]:
                                cp(resume=pnode)
                        except BudgetExceeded as e:
                            res = (False, f"limit: {e}")
                        except Exception as e:  # noqa: BLE001 - becomes a branch failure
                            res = (False, f"{type(e).__name__}: {e}")
                        with cond:
                            done[b] = res
                            cond.notify_all()
                    for b in todo:
                        threading.Thread(target=branch, args=(b,), daemon=True,
                                         name=f"branch-{b}").start()
                    failed = timed_out = None
                    with cond:
                        while True:
                            failed = next((b for b in todo if b in done and not done[b][0]),
                                          None)
                            if failed or len(done) == len(todo):
                                break
                            rem = budget.remaining_s()
                            if rem <= 0:
                                timed_out = [b for b in todo if b not in done]
                                break
                            cond.wait(min(rem, 0.25))
                        accepted = {b for b in todo if b in done and done[b][0]}
                    abandoned = [b for b in todo if b not in accepted]
                    self.execs.revoke(box["ex"]["execution_id"],
                                      f"branch abandoned at parallel node {cur}",
                                      nodes=abandoned)
                    with lock:
                        for b in todo:
                            if b not in accepted:
                                box["closed"].add(b)
                                outputs.pop(b, None)
                                if b not in done:
                                    states[b] = "failed"
                    if timed_out:
                        raise fallback(f"deadline exceeded waiting for {', '.join(timed_out)}")
                    if failed:
                        cur = on_error(failed, f"{failed} failed: {done[failed][1]}")
                        cp(resume=cur)
                        continue
                    cp(resume=n["join"])
                    cur = n["join"]
                elif t == "join":
                    missing = [r for r in n["requires"]
                               if r not in outputs or states.get(r) != "succeeded"]
                    if missing:
                        raise fallback(f"join missing {missing}")
                    cur = n["next"]
                elif t == "tool":
                    o = run_tool(cur)
                    if not o.ok:
                        cur = on_error(cur, f"{cur} failed: {o.category}: {o.error}")
                        cp(resume=cur)
                        continue
                    cp(resume=n.get("next"))
                    cur = n["next"]
                elif t == "model":
                    ok, why = run_model(cur)
                    if not ok:
                        cur = on_error(cur, why)
                        cp(resume=cur)
                        continue
                    cp(resume=n["next"])
                    cur = n["next"]
                elif t == "validate":
                    value = resolve(n["input"])
                    deps = [ops[d] for d in wfmod.node_ref_deps(n) if ops.get(d)]
                    ev = evaluate_recommendation(value, inp, world_catalog(ctx.world))
                    vs = ctx.tracer.start("aelio.validate", ctx.trace_id, ctx.root,
                                          **ctx.base())
                    vid = new_id("op")
                    vs.attributes.update({"aelio.kind": "validate", "aelio.name": n["evaluator"],
                                          "aelio.operation_id": vid, "aelio.consumes": deps,
                                          "aelio.workflow.node": cur,
                                          "aelio.validation.result": ev["result"]})
                    if ev["result"] != "pass":
                        vs.attr("aelio.tool.business_status", "error")
                        vs.attr("aelio.error.category", "validation_failed")
                    vs.end()
                    ops[cur] = vid
                    states[cur] = "succeeded" if ev["result"] == "pass" else "failed"
                    if ev["result"] == "pass":
                        cur = n["on_pass"]
                    else:
                        if nodes[n["on_fail"]]["type"] == "fallback":
                            c = carry()
                            c.pop("products", None)
                            raise fallback(f"validation failed: {ev['reason']}", c)
                        cur = n["on_fail"]
                elif t == "branch":
                    v = wfmod.evaluate_condition(n["condition"], facts)
                    states[cur] = "succeeded"
                    cur = n["on_true"] if v is True else n["on_false"] if v is False \
                        else n["on_unknown"]
                elif t == "wait_input":
                    states[cur] = "running"
                    budget.end_segment()
                    expiry = (defn.get("limits") or {}).get("clarification_expiry_s") \
                        or self.clarification_expiry_s()
                    pending = {"node": cur, "fields": list(n["fields"]),
                               "schema": {f: _field_schema(defn, f) for f in n["fields"]},
                               "prompt": n.get("prompt"),
                               "expires_ns": now_ns() + expiry * 10**9}
                    cp(state="waiting_input", resume=n["resume"], pending=pending,
                       reason="needs_clarification")
                    return {"result": finalize({"status": "needs_clarification",
                                                "clarification_fields": n["fields"],
                                                "product_ids": [], "claims": [],
                                                "constraints_used": {}}),
                            "status": "waiting_input", "reason": "needs_clarification"}
                elif t == "finish":
                    res = resolve(n["result"])
                    if isinstance(res, dict) and not validate(res, RESULT_SCHEMA):
                        res = finalize(res)
                    states[cur] = "succeeded"
                    budget.end_segment()
                    final = "uncertain" if "uncertain" in states.values() else "completed"
                    cp(state=final, resume=None, reason="workflow_finished")
                    return {"result": res, "status": "completed", "reason": "workflow_finished"}
                elif t == "fallback":
                    raise fallback("workflow routed to fallback")
                else:  # pragma: no cover - validator rejects unknown types
                    raise ToolError(f"unknown node type {t}")
        except DeadlineExceeded:
            raise fallback("deadline exceeded") from None
        finally:
            ctx.execution = box["ex"]

    def clarification_expiry_s(self) -> int:
        row = self.catalog.q1("SELECT value FROM settings WHERE "
                              "key='workflow.clarification_expiry_s'")
        return int(loads(row["value"])) if row else CLARIFICATION_EXPIRY_S

    def finish_execution(self, ctx, status: str, reason: str | None) -> dict | None:
        """Record the execution outcome after the run (fallback, cancel, limits)."""
        ex = getattr(ctx, "execution", None)
        if not ex:
            return None
        ex = self.execs.get(ex["execution_id"])
        self.execs.revoke(ex["execution_id"], f"run {status}")
        if ex["state"] != "running":
            return ex
        uncertain = "uncertain" in (ex["node_states"] or {}).values()
        state = {"completed": "completed", "cancelled": "cancelled",
                 "waiting_input": "waiting_input"}.get(status, "failed")
        if state in ("completed", "waiting_input") and \
                (ex.get("reason") or "").startswith("fallback:"):
            state = "failed"
        if uncertain and state in ("completed", "failed"):
            state = "uncertain"
        snap = ctx.budget.snapshot() if ctx.budget else ex["budget"]
        try:
            return self.execs.save(ex, state=state, budget=snap,
                                   reason=(ex.get("reason") or "") + (
                                       f"; run {status}: {reason}" if reason else ""))
        except RevisionConflict:
            return self.execs.get(ex["execution_id"])

    def recover_executions(self) -> list[dict]:
        """After a restart: running executions become `interrupted` with downtime charged.

        Each gets a recovery decision: `resume` (read-only work, values retained,
        compatible, time left), or a terminal/interrupted reason. Nothing is
        guessed: an in-flight write with an unresolved receipt is `uncertain`."""
        out = []
        now_wall = time.time_ns()
        # Workers of the previous process are gone; nothing they held may
        # authorise after a restart. Resumed work is granted fresh authority.
        self.execs.revoke_stale("process restarted")
        for r in self.catalog.q("SELECT execution_id FROM workflow_executions WHERE "
                                "state='running'"):
            ex = self.execs.get(r["execution_id"])
            budget = ExecutionBudget.charge_downtime(ex["budget"], now_wall)
            problems = self.resume_problems(ex, None)
            unresolved = self.catalog.q1(
                "SELECT COUNT(*) n FROM receipts WHERE execution_id=? AND effect='write' AND "
                "status IN ('started','uncertain')", (ex["execution_id"],))["n"]
            running = [nid for nid, st in ex["node_states"].items() if st == "running"]
            defn = self.workflow_def(ex["workflow_id"], ex["workflow_version"]) or {"nodes": {}}
            writes = [nid for nid in running if (self.registry.get(
                defn["nodes"].get(nid, {}).get("tool") or "") or _NoSpec).side_effect]
            left = budget["limits"]["active_ms"] - budget.get("active_ms", 0) \
                if budget.get("limits") else 0
            applied = self.catalog.q1(
                "SELECT COUNT(*) n FROM receipts WHERE execution_id=? AND effect='write' AND "
                "node_id=? AND status='succeeded'", (ex["execution_id"], ex["resume_node"]))["n"] \
                if ex["resume_node"] and ex["node_states"].get(ex["resume_node"]) != "succeeded" \
                else 0
            if unresolved or writes:
                state, decision = "uncertain", ("an in-flight write has an unknown outcome; it "
                                                "is not repeated")
            elif applied:
                state, decision = "interrupted", (
                    f"the write at {ex['resume_node']} was applied after the last checkpoint and "
                    "its output was not saved; it is not repeated or guessed")
            elif problems:
                state, decision = "interrupted", "; ".join(problems)
            elif left <= 0:
                state, decision = "failed", ("active deadline exhausted (downtime is charged "
                                             "to the interrupted segment)")
            elif not (ex["versions"] or {}).get("auto_resume"):
                state, decision = "interrupted", "this execution is not configured to resume"
            else:
                state, decision = "interrupted", "resume"
            reason = ("process stopped during execution; resuming automatically"
                      if decision == "resume" else f"process stopped during execution: "
                      f"{decision}")
            try:
                ex = self.execs.save(ex, state=state, budget=budget, reason=reason)
            except RevisionConflict:
                continue
            out.append({"execution_id": ex["execution_id"], "revision": ex["revision"],
                        "state": state, "decision": decision})
        return out

    def recover_interrupted(self, tracer_factory) -> list[str]:
        """After a restart: running checkpoints/live runs become `interrupted`, honestly."""
        stuck = [r["run_id"] for r in self.catalog.q(
            "SELECT run_id FROM live_runs WHERE status='running'")]
        with self.catalog.tx() as c:
            c.execute("UPDATE checkpoints SET status='interrupted', updated_ns=? "
                      "WHERE status='running'", (now_ns(),))
            for rid in stuck:
                c.execute("UPDATE live_runs SET status='interrupted', updated_ns=? "
                          "WHERE run_id=?", (now_ns(), rid))
        for rid in stuck:
            lr = self.catalog.q1("SELECT * FROM live_runs WHERE run_id=?", (rid,))
            tracer = tracer_factory()
            raw = rid.split(":", 1)[-1]
            s = tracer.start("invoke_agent shop-assistant", rand_hex(16), None,
                             **{"aelio.run_id": raw, "aelio.task_id": (lr["task_id"] or "")
                                .split(":", 1)[-1] or None,
                                "aelio.session_id": (lr["session_id"] or "").split(":", 1)[-1]
                                or None})
            s.attributes.update({"gen_ai.operation.name": "invoke_agent",
                                 "aelio.run.status": "interrupted",
                                 "aelio.run.completion_reason": "process restarted while the "
                                 "run was in flight; a supported workflow execution continues "
                                 "in a new run",
                                 "aelio.fixture": True})
            s.end()
            tracer.flush()
        return stuck


def _why(defn, facts) -> str:
    if not defn:
        return "workflow definition missing"
    bad = []

    def walk(c):
        if "all" in c or "any" in c:
            for x in c.get("all") or c.get("any"):
                walk(x)
            return
        if "not" in c:
            walk(c["not"])
            return
        v = wfmod.evaluate_condition(c, facts)
        if v is None:
            bad.append(f"{c['fact']} unknown")
        elif v is False:
            bad.append(f"{c['fact']}={facts.get(c['fact'])!r}")
    walk(defn["eligibility"])
    return ", ".join(bad) or "eligible"


def _catalog_version(world):
    try:
        return world.catalog_version() if world is not None else None
    except Exception:  # noqa: BLE001 - a world without meta has no version
        return None


def _input_only(defn: dict, inp: dict) -> dict:
    props = (wfmod.INPUT_SCHEMAS.get(defn.get("input_schema")) or {}).get("properties") or {}
    return {k: v for k, v in (inp or {}).items() if k in props}


def _field_schema(defn: dict, field: str) -> dict:
    props = (wfmod.INPUT_SCHEMAS.get(defn.get("input_schema")) or {}).get("properties") or {}
    return props.get(field) or {}


def _compose(provider, prompt_version, inputs, world, timeout_s):
    import inspect
    try:
        params = inspect.signature(provider.compose).parameters
    except (TypeError, ValueError):
        params = {}
    if "timeout_s" in params:
        return provider.compose(prompt_version, inputs, world, timeout_s=timeout_s)
    return provider.compose(prompt_version, inputs, world)


class _NoSpec:
    side_effect = False
