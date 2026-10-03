"""Assemble committed canonical events into runs, tasks, sessions and variants.

Derived and idempotent: re-running assembly over the same committed events
yields the same rows. Late or revised events produce a new run revision (the
older graph stays inspectable) and update task/variant/outcome views.
"""
from __future__ import annotations

import hashlib
import json
import time

from . import evgraph, families
from .catalog import dumps, loads, new_id, now_ns
from .search import content_hash, retained_text
from .outcomes import EVALUATOR_ID, EVALUATOR_VERSION, evaluate
from .pricing import step_cost

FIXTURE_RATES = (0.50, 1.50)       # $ per 1M tokens: fixture price table, labelled as such
FIXTURE_PRICE_TABLE = "fixture-prices/1"
RUNNING_GRACE_NS = 120 * 10**9


def _sum_known(vals):
    known = [v for v in vals if v is not None]
    return (sum(known) if known else None), len(known), len(vals)


def summarize(run_id: str, rows: list[dict], g: dict, now: int,
              grace_ns: int = RUNNING_GRACE_NS) -> dict:
    root = next((r for r in rows if r["kind"] == "run"), None)
    ops = [r for r in rows if r["kind"] in evgraph.OP_KINDS]
    model = [r for r in ops if r["kind"] == "model"]
    tools = [r for r in ops if r["kind"] == "tool"]
    gates = [r for r in ops if r["kind"] == "gate"]

    def first(col):
        for r in ([root] if root else []) + rows:
            if r and r.get(col) not in (None, ""):
                return r[col]
        return None

    starts = [r["ts_start_ns"] for r in rows if r.get("ts_start_ns")]
    ends = [r["ts_end_ns"] for r in rows if r.get("ts_end_ns")]
    if root and root.get("ts_start_ns") and root.get("ts_end_ns"):
        start, end = root["ts_start_ns"], root["ts_end_ns"]
        elapsed = (end - start) / 1e6
    else:
        start = min(starts) if starts else None
        end = max(ends) if ends else None
        elapsed = None
    status = (root or {}).get("run_status")
    if status not in ("running", "completed", "waiting_input", "failed", "cancelled",
                      "limit_reached", "interrupted"):
        last = max(ends + starts) if (ends or starts) else 0
        status = "running" if root is None and now - last < grace_ns else "unknown"
    it, it_n, it_total = _sum_known([r.get("input_tokens") for r in model])
    ot, _, _ = _sum_known([r.get("output_tokens") for r in model])
    ct, _, _ = _sum_known([r.get("cached_tokens") for r in model])
    sources = sorted({r.get("usage_source") or "unknown" for r in model})
    usage_source = sources[0] if len(sources) == 1 else ("mixed" if sources else None)
    if model and it_n < it_total:
        usage_source = "partial" if it_n else "unknown"
    cost, priced, fixture_cost = 0.0, 0, False
    for r in model:
        if r.get("input_tokens") is None or r.get("output_tokens") is None:
            continue
        if r.get("usage_source") == "fixture":
            cost += (r["input_tokens"] * FIXTURE_RATES[0] + r["output_tokens"] *
                     FIXTURE_RATES[1]) / 1e6
            priced += 1
            fixture_cost = True
            continue
        c = step_cost(r.get("provider"), r.get("model"), r["input_tokens"], r["output_tokens"])
        if c is not None:
            cost += c
            priced += 1
    if not model:
        cost_status, cost_v = "known", 0.0
    elif priced == 0:
        cost_status, cost_v = "unknown", None
    elif priced < len(model):
        cost_status, cost_v = "partial", cost
    else:
        cost_status, cost_v = ("fixture" if fixture_cost else "known"), cost
    facts_blob = loads(first("facts"), {}) or {}
    result = loads((root or {}).get("result"))
    avail = {r.get("content_availability") for r in rows}
    content = "retained" if "retained" in avail else ("redacted" if "redacted" in avail
                                                      else "never_captured")
    text_bits = [run_id, first("objective") or "", first("app_label") or "", status]
    text_bits += sorted({r["name"] for r in tools})
    for r in rows:
        if r.get("content"):
            c = loads(r["content"], {}) or {}
            if c.get("prompt"):
                text_bits.append(str(c["prompt"])[:500])
    reasons = list(g["reasons"])
    if model and it_n < it_total:
        reasons.append("usage_missing")
    return {
        "run_id": run_id, "task_id": first("task_id"), "session_id": first("session_id"),
        "agent_id": first("agent_id"), "deployment_id": first("deployment_id"),
        "source_id": first("source_id"), "status": status,
        "completion_reason": (root or {}).get("completion_reason") or
        ("no end marker received" if root is None else None),
        "start_ns": start, "end_ns": end, "elapsed_ms": elapsed,
        "model_calls": len(model), "tool_attempts": len(tools),
        "blocked_calls": sum(1 for r in gates if r.get("gate_verdict") == "block"),
        "input_tokens": it, "output_tokens": ot, "cached_tokens": ct,
        "usage_source": usage_source, "cost_usd": cost_v, "cost_status": cost_status,
        "mode": first("mode"), "workflow_id": first("workflow_id"),
        "workflow_version": first("workflow_version"), "activation_id": first("activation_id"),
        "fallback_reason": first("fallback_reason"), "completeness": g["completeness"],
        "completeness_reasons": dumps(sorted(set(reasons))),
        "exec_variant": g.get("exec_variant"), "tool_variant": g.get("tool_variant"),
        "identity_status": g.get("identity_status") or "unresolved",
        "identity_reason": g.get("identity_reason"),
        "legacy_fingerprint": g.get("legacy_fingerprint"), "run_seq": first("run_seq"),
        "identity_source": first("identity_source") or "unknown",
        "entry_facts": dumps(facts_blob), "result": None if result is None else dumps(result),
        "content_availability": content, "fixture": int(any(r.get("fixture") for r in rows)),
        "search_text": " ".join(text_bits).lower()[:4000],
        "experiment_id": first("experiment_id"),
        "adapters": dumps(sorted({r["adapter"] for r in rows if r.get("adapter")})),
        "content_hash": content_hash(retained_text(rows)),
        "_app_label": first("app_label"), "_objective": first("objective"),
        "_task_status": (root or {}).get("task_status"),
    }


class Assembler:
    def __init__(self, ws, ingestor, notify=None):
        self.ws = ws
        self.ingestor = ingestor
        self.notify = notify
        self.catalog = ws.catalog
        self.grace_ns = RUNNING_GRACE_NS

    def reconcile(self) -> int:
        """Assemble runs whose committed events are newer than their assembled revision.

        Covers a crash between the catalog commit and assembly: the batch is
        committed (so recovery will not reprocess it) but the run was never built.
        """
        ids = [r["run_id"] for r in self.catalog.q(
            "SELECT e.run_id FROM event_index e LEFT JOIN runs r ON r.run_id = e.run_id "
            "WHERE e.run_id != '' GROUP BY e.run_id "
            "HAVING MAX(r.run_id) IS NULL OR MAX(e.revision) > COALESCE(MAX(r.source_revision), "
            "0)")]
        for i in range(0, len(ids), 200):
            self.assemble(ids[i:i + 200])
        return len(ids)

    def sweep_stale(self) -> int:
        """Re-assemble runs still `running` past the grace window (missing end marker)."""
        cutoff = now_ns() - self.grace_ns
        ids = [r["run_id"] for r in self.catalog.q(
            "SELECT run_id FROM runs WHERE status='running' AND COALESCE(end_ns, start_ns, 0) < ?",
            (cutoff,))]
        if ids:
            self.assemble(ids)
        return len(ids)

    def __call__(self, run_ids, revision):
        self.assemble(run_ids, revision)

    def assemble(self, run_ids, revision: int | None = None) -> dict:
        t0 = time.perf_counter()
        events = self.ingestor.events_for_runs(run_ids)
        revision = revision or self.catalog.revision()
        src_rev = {}
        ids = list(events)
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            for r in self.catalog.q(f"SELECT run_id, MAX(revision) m FROM event_index WHERE "
                                    f"run_id IN ({','.join('?' * len(chunk))}) GROUP BY run_id",
                                    chunk):
                src_rev[r["run_id"]] = r["m"]
        now = now_ns()
        tasks, variants_new = set(), 0
        for run_id, rows in events.items():
            if not rows:
                continue
            g = evgraph.build(rows, now, run_key=run_id)
            s = summarize(run_id, rows, g, now, self.grace_ns)
            if not s["task_id"]:
                s["task_id"] = f"{run_id}.task"
                if s["identity_source"] in ("explicit", "explicit_run_only"):
                    s["identity_source"] = "explicit_run_only"
            digest = hashlib.sha256("|".join(sorted(r["payload_hash"] for r in rows)
                                             ).encode()).hexdigest()[:16]
            with self.catalog.tx() as c:
                prev = c.execute("SELECT revision, graph FROM run_revisions WHERE run_id=? "
                                 "ORDER BY revision DESC LIMIT 1", (run_id,)).fetchone()
                prev_digest = loads(prev["graph"], {}).get("digest") if prev else None
                rrev = (prev["revision"] if prev else 0)
                if prev_digest != digest:
                    rrev += 1
                    gstore = dict(g)
                    gstore["digest"] = digest
                    c.execute("INSERT INTO run_revisions VALUES (?,?,?,?,?,?,?,?)",
                              (run_id, rrev, g.get("exec_variant"), g.get("tool_variant"),
                               g["completeness"], len(rows), now, json.dumps(gstore,
                                                                              default=str)))
                cols = [k for k in s if not k.startswith("_")]
                vals = [s[k] for k in cols]
                cols += ["revision", "source_revision"]
                vals += [rrev, src_rev.get(run_id)]
                old = c.execute("SELECT exec_variant, tool_variant FROM runs WHERE run_id=?",
                                (run_id,)).fetchone()
                if old:
                    self._alias_replaced(c, run_id, old, g, now)
                c.execute(f"INSERT INTO runs({','.join(cols)}) VALUES "
                          f"({','.join('?' * len(cols))}) ON CONFLICT(run_id) DO UPDATE SET "
                          + ",".join(f"{k}=excluded.{k}" for k in cols if k != "run_id"), vals)
                # derived search documents for changed or removed content go with it
                c.execute("DELETE FROM search_documents WHERE run_id=? AND content_hash IS NOT ?",
                          (run_id, s["content_hash"]))
                variants_new += self._insert_variants(c, g, now)
                if s["session_id"]:
                    c.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?) ON CONFLICT(session_id) "
                              "DO UPDATE SET first_ns=MIN(COALESCE(first_ns, excluded.first_ns), "
                              "COALESCE(excluded.first_ns, first_ns)), last_ns=MAX(COALESCE("
                              "last_ns, 0), COALESCE(excluded.last_ns, 0))",
                              (s["session_id"], s["agent_id"], s["source_id"], s["start_ns"],
                               s["end_ns"], "explicit"))
                c.execute("INSERT INTO tasks(task_id, session_id, agent_id, source_id, status, "
                          "objective, first_ns, last_ns, identity_source, app_label) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET "
                          "app_label=COALESCE(excluded.app_label, app_label), "
                          "objective=COALESCE(objective, excluded.objective)",
                          (s["task_id"], s["session_id"], s["agent_id"], s["source_id"],
                           "unknown", s["_objective"], s["start_ns"], s["end_ns"],
                           "explicit" if not s["task_id"].endswith(".task") else
                           "derived_single", s["_app_label"]))
                self._assign(c, s)
                self._evaluate(c, s, run_id)
            tasks.add(s["task_id"])
        for t in tasks:
            self.refresh_task(t)
        if self.notify:
            self.notify({"type": "runs.updated", "runs": list(events), "tasks": sorted(tasks),
                         "revision": revision})
        return {"runs": len(events), "tasks": len(tasks), "variants_new": variants_new,
                "ms": (time.perf_counter() - t0) * 1e3}

    @staticmethod
    def _alias_replaced(c, run_id, old, g, now) -> None:
        """Record a mapping when re-assembly replaces an identity of an older version."""
        for kind, prev, new, prefix in (
                ("execution", old["exec_variant"], g.get("exec_variant"), evgraph.EXEC_PREFIX),
                ("tool", old["tool_variant"], g.get("tool_variant"), evgraph.TOOL_PREFIX)):
            if prev and new and prev != new and not prev.startswith((f"{prefix}_",
                                                                      f"{prefix}u_")):
                gen = c.execute("SELECT COALESCE(MAX(generation), 0) g FROM "
                                "identity_generations WHERE status IN ('active','building')"
                                ).fetchone()["g"]
                c.execute("INSERT OR IGNORE INTO variant_aliases VALUES (?,?,?,?,?,?)",
                          (prev, kind, new, run_id, gen, now))

    @staticmethod
    def _insert_variants(c, g: dict, now: int) -> int:
        added = 0
        for kind, vid, struct, canon in (
                ("execution", g.get("exec_variant"), g.get("exec_structure"),
                 g.get("exec_canonical")),
                ("tool", g.get("tool_variant"), g.get("tool_structure"),
                 g.get("tool_canonical"))):
            if not vid:
                continue
            preview = g.get("preview") if kind == "execution" else (
                " · ".join(sorted({n.split(":", 1)[-1] for n in struct["nodes"]}))
                or "(no tools)")
            cur = c.execute(
                "INSERT OR IGNORE INTO variants(variant_id, kind, fingerprint_version, "
                "tool_variant, structure, preview, evidence_class, first_seen_ns, "
                "identity_status, canonical) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (vid, kind, evgraph.EXEC_VERSION if kind == "execution" else
                 evgraph.TOOL_VERSION, g.get("tool_variant") if kind == "execution" else None,
                 dumps(struct), preview, g["completeness"], now,
                 g.get("identity_status") or "unresolved", canon))
            added += cur.rowcount
        return added

    # -- derived identity generations -------------------------------------------
    def identity_state(self) -> dict:
        gens = [dict(r) for r in self.catalog.q(
            "SELECT * FROM identity_generations ORDER BY generation")]
        return {"exec_version": evgraph.EXEC_VERSION, "tool_version": evgraph.TOOL_VERSION,
                "stale_runs": len(self._stale_runs()), "generations": gens,
                "active": next((g["generation"] for g in gens if g["status"] == "active"), None),
                "building": next((g["generation"] for g in gens if g["status"] == "building"),
                                 None)}

    def _stale_runs(self) -> list[str]:
        p, u = f"{evgraph.EXEC_PREFIX}_", f"{evgraph.EXEC_PREFIX}u_"
        return [r["run_id"] for r in self.catalog.q(
            "SELECT run_id FROM runs WHERE identity_status='legacy' OR exec_variant IS NULL OR "
            "NOT (substr(exec_variant, 1, ?) = ? OR substr(exec_variant, 1, ?) = ?) "
            "ORDER BY run_id", (len(p), p, len(u), u))]

    def rebuild_identities(self, batch: int = 200, stop_after: int | None = None,
                           progress=None) -> dict:
        """Recompute variant identity from retained events into a staged generation.

        Staging never touches `runs`; publication is one transaction that moves
        every staged run whose revision is unchanged, records one-to-many
        aliases (old id -> new id per member run) and activates the generation.
        Interrupting (or `stop_after`) leaves a resumable `building` generation;
        rerunning after publication is a no-op.
        """
        cat = self.catalog
        building = cat.q1("SELECT * FROM identity_generations WHERE status='building' "
                          "ORDER BY generation DESC LIMIT 1")
        if building and (building["exec_version"], building["tool_version"]) != (
                evgraph.EXEC_VERSION, evgraph.TOOL_VERSION):
            with cat.tx() as c:
                c.execute("UPDATE identity_generations SET status='abandoned', finished_ns=? "
                          "WHERE generation=?", (now_ns(), building["generation"]))
                c.execute("DELETE FROM identity_stage WHERE generation=?",
                          (building["generation"],))
            building = None
        todo = self._stale_runs()
        if not todo and not building:
            return {"status": "current", "generation": self.identity_state()["active"],
                    "staged": 0, "published": 0}
        if building is None:
            with cat.tx() as c:
                gen = c.execute(
                    "INSERT INTO identity_generations(exec_version, tool_version, status, "
                    "source_revision, started_ns, runs_total) VALUES (?,?,?,?,?,?)",
                    (evgraph.EXEC_VERSION, evgraph.TOOL_VERSION, "building", cat.revision(),
                     now_ns(), len(todo))).lastrowid
        else:
            gen = building["generation"]
        staged = {r["run_id"] for r in cat.q("SELECT run_id FROM identity_stage WHERE "
                                             "generation=?", (gen,))}
        pending = [r for r in todo if r not in staged]
        done_now = 0
        for i in range(0, len(pending), batch):
            chunk = pending[i:i + batch]
            if stop_after is not None and done_now >= stop_after:
                break
            if stop_after is not None:
                chunk = chunk[:stop_after - done_now]
            events = self.ingestor.events_for_runs(chunk)
            now = now_ns()
            revs = {r["run_id"]: r["revision"] for r in cat.q(
                f"SELECT run_id, revision FROM runs WHERE run_id IN "
                f"({','.join('?' * len(chunk))})", chunk)}
            with cat.tx() as c:
                for run_id in chunk:
                    rows = events.get(run_id) or []
                    if rows:
                        g = evgraph.build(rows, now, run_key=run_id)
                    else:
                        g = {"nodes": [], "edges": [], "groups": [], "completeness":
                             "insufficient", "reasons": ["source_evidence_missing"]}
                        g.update(evgraph._unresolved(run_id, g, "unknown",
                                                     "retained source evidence is missing"))
                    c.execute("INSERT OR REPLACE INTO identity_stage VALUES (?,?,?,?,?,?,?,?)",
                              (gen, run_id, revs.get(run_id, 0), g.get("exec_variant"),
                               g.get("tool_variant"), g.get("identity_status"),
                               g.get("identity_reason"), json.dumps(g, default=str)))
                c.execute("UPDATE identity_generations SET runs_done=runs_done+? "
                          "WHERE generation=?", (len(chunk), gen))
            done_now += len(chunk)
            if progress:
                progress(len(staged) + done_now, len(todo) + len(staged))
        remaining = cat.q1("SELECT COUNT(*) n FROM runs r WHERE r.run_id IN (%s) AND NOT "
                           "EXISTS (SELECT 1 FROM identity_stage s WHERE s.generation=? AND "
                           "s.run_id=r.run_id)" % ",".join("?" * len(todo)),
                           todo + [gen])["n"] if todo else 0
        if remaining:
            return {"status": "building", "generation": gen, "staged": done_now,
                    "remaining": remaining, "published": 0}
        return self._publish_identities(gen)

    def _publish_identities(self, gen: int) -> dict:
        cat = self.catalog
        now = now_ns()
        moved, skipped, tasks = 0, 0, set()
        with cat.tx() as c:
            for st in c.execute("SELECT * FROM identity_stage WHERE generation=?",
                                (gen,)).fetchall():
                run = c.execute("SELECT run_id, task_id, revision, exec_variant, tool_variant "
                                "FROM runs WHERE run_id=?", (st["run_id"],)).fetchone()
                if run is None or run["revision"] != st["run_revision"]:
                    skipped += 1
                    continue
                g = loads(st["graph"], {})
                self._insert_variants(c, g, now)
                for kind, old, new in (("execution", run["exec_variant"], st["exec_variant"]),
                                       ("tool", run["tool_variant"], st["tool_variant"])):
                    if old and new and old != new:
                        c.execute("INSERT OR IGNORE INTO variant_aliases VALUES (?,?,?,?,?,?)",
                                  (old, kind, new, run["run_id"], gen, now))
                prev = c.execute("SELECT graph FROM run_revisions WHERE run_id=? AND revision=?",
                                 (run["run_id"], run["revision"])).fetchone()
                gstore = dict(g)
                gstore["digest"] = (loads(prev["graph"], {}) if prev else {}).get("digest")
                gstore["identity_generation"] = gen
                rrev = run["revision"] + 1
                c.execute("INSERT INTO run_revisions VALUES (?,?,?,?,?,?,?,?)",
                          (run["run_id"], rrev, st["exec_variant"], st["tool_variant"],
                           g.get("completeness", "insufficient"), len(g.get("nodes", [])), now,
                           json.dumps(gstore, default=str)))
                c.execute("UPDATE runs SET exec_variant=?, tool_variant=?, identity_status=?, "
                          "identity_reason=?, revision=? WHERE run_id=?",
                          (st["exec_variant"], st["tool_variant"], st["identity_status"],
                           st["identity_reason"], rrev, run["run_id"]))
                moved += 1
                tasks.add(run["task_id"])
            c.execute("UPDATE identity_generations SET status='superseded' WHERE status='active'")
            c.execute("UPDATE identity_generations SET status='active', finished_ns=?, detail=? "
                      "WHERE generation=?",
                      (now, dumps({"published": moved, "skipped_revised": skipped}), gen))
            c.execute("DELETE FROM identity_stage WHERE generation=?", (gen,))
            if moved:
                cat.bump(c, "identity.rebuild", [f"identity_generation:{gen}"])
                cat.audit(c, "identity.publish", "identity_generation", str(gen),
                          after={"exec_version": evgraph.EXEC_VERSION,
                                 "tool_version": evgraph.TOOL_VERSION, "runs": moved},
                          actor="system")
        if moved and self.notify:
            self.notify({"type": "runs.updated", "runs": [], "tasks": sorted(t for t in tasks
                                                                             if t),
                         "revision": cat.revision()})
        return {"status": "published", "generation": gen, "published": moved,
                "skipped_revised": skipped, "staged": moved + skipped}

    def _assign(self, c, s) -> None:
        task_id = s["task_id"]
        label = s["_app_label"]
        if label:
            families.assign(c, self.catalog, task_id, label, "app_label",
                            {"attribute": "aelio.family", "value": label})
            return
        if families.current_assignment(c, task_id) is not None:
            return
        fam, ev = families.rule_match(self.catalog, s["_objective"] or "")
        if fam:
            families.assign(c, self.catalog, task_id, fam, "rule", ev)
        else:
            families.assign(c, self.catalog, task_id, None, "unclassified",
                            ev or {"reason": "no application label and no rule matched at "
                                   "task entry"})

    def _evaluate(self, c, s, run_id) -> None:
        if s["_app_label"] != "product_recommendation" and not (
                s["result"] and "product_ids" in (loads(s["result"], {}) or {})):
            return
        blob = loads(s["entry_facts"], {}) or {}
        version = (blob.get("facts") or {}).get("catalog_version")
        req = blob.get("request")
        if not version or req is None or s["status"] in ("running",):
            return
        from .demo.world import catalog_snapshot
        try:
            snap = catalog_snapshot(version)
        except KeyError:
            return
        result = loads(s["result"]) if s["result"] else None
        ev = evaluate(result, req, snap)
        if result is None and s["status"] in ("failed", "limit_reached", "cancelled",
                                              "interrupted"):
            ev = {"result": "fail" if s["status"] == "failed" else "unknown",
                  "criteria": [{"id": "produced_result", "passed": False, "critical": False,
                                "reason": f"run ended {s['status']} without a result"}],
                  "critical_failures": 0,
                  "reason": s["completion_reason"] or s["status"]}
        if result is None and s["status"] == "unknown":
            return
        crit = dumps(ev["criteria"])
        cov = dumps(ev.get("coverage") or {"status": "unknown"})
        cur = c.execute("SELECT evaluation_id, criteria, result, evaluator_version, answer_hash, "
                        "coverage FROM evaluations WHERE run_id=? AND source_type='deterministic' "
                        "AND superseded_by IS NULL", (run_id,)).fetchone()
        if cur and cur["criteria"] == crit and cur["result"] == ev["result"] and \
                cur["evaluator_version"] == EVALUATOR_VERSION and \
                cur["answer_hash"] == ev.get("answer_hash") and cur["coverage"] == cov:
            return
        eid = new_id("ev")
        c.execute("INSERT INTO evaluations(evaluation_id, task_id, run_id, evaluator_id, "
                  "evaluator_version, source_type, result, criteria, evidence, reason, critical, "
                  "created_ns, superseded_by, actor, structured_result, coverage, "
                  "renderer_version, answer_hash, result_hash, source_version) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (eid, s["task_id"], run_id, EVALUATOR_ID, EVALUATOR_VERSION, "deterministic",
                   ev["result"], crit, dumps([f"catalog_snapshot:{version}",
                                              f"run:{run_id}:result"]),
                   ev["reason"], ev["critical_failures"], now_ns(), None, "system",
                   ev.get("structured"), cov, ev.get("renderer_version"),
                   ev.get("answer_hash"), ev.get("result_hash"), f"catalog_snapshot:{version}"))
        if cur:
            c.execute("UPDATE evaluations SET superseded_by=? WHERE evaluation_id=?",
                      (eid, cur["evaluation_id"]))

    def refresh_task(self, task_id: str) -> None:
        cat = self.catalog
        runs = cat.q("SELECT * FROM runs WHERE task_id=? ORDER BY COALESCE(run_seq, 0), start_ns",
                     (task_id,))
        if not runs:
            return
        last = runs[-1]
        lr = last["status"]
        status = {"waiting_input": "waiting_input", "failed": "failed",
                  "cancelled": "cancelled", "running": "open"}.get(lr)
        if lr == "completed":
            status = "completed"
        if status is None:
            status = "unknown"
        intervals = sorted((r["start_ns"], r["end_ns"]) for r in runs
                           if r["start_ns"] and r["end_ns"])
        active = 0
        cur_s = cur_e = None
        for s_, e_ in intervals:
            if cur_e is None or s_ > cur_e:
                if cur_e is not None:
                    active += cur_e - cur_s
                cur_s, cur_e = s_, e_
            else:
                cur_e = max(cur_e, e_)
        if cur_e is not None:
            active += cur_e - cur_s

        def tot(col):
            vals = [r[col] for r in runs]
            known = [v for v in vals if v is not None]
            return (sum(known) if known else None), len(known) == len(vals)
        cost, cost_all = tot("cost_usd")
        it, it_all = tot("input_tokens")
        ot, _ = tot("output_tokens")
        summary = {
            "runs": len(runs), "model_calls": sum(r["model_calls"] for r in runs),
            "tool_attempts": sum(r["tool_attempts"] for r in runs),
            "blocked_calls": sum(r["blocked_calls"] for r in runs),
            "input_tokens": it, "output_tokens": ot, "tokens_complete": it_all,
            "cost_usd": cost, "cost_complete": cost_all,
            "cost_status": "fixture" if any(r["cost_status"] == "fixture" for r in runs)
            else ("known" if cost_all else ("partial" if cost is not None else "unknown")),
            "active_ms": active / 1e6 if intervals else None,
            "elapsed_ms": (intervals[-1][1] - intervals[0][0]) / 1e6 if intervals else None,
            "fixture": any(r["fixture"] for r in runs),
            "modes": sorted({r["mode"] or "unknown" for r in runs}),
            "app_reported_status": None,
        }
        first = runs[0]
        with cat.tx() as c:
            c.execute("UPDATE tasks SET status=?, run_count=?, summary=?, entry_facts=?, "
                      "first_ns=?, last_ns=? WHERE task_id=?",
                      (status, len(runs), dumps(summary), first["entry_facts"],
                       first["start_ns"], last["end_ns"], task_id))
