"""One aggregation service for every screen, export and API response.

Units are explicit. Task quality is computed from distinct tasks; variant rows
report run resources plus separately labelled *associated task outcomes*
(non-additive across rows). Every metric is a `metric()` object: zero is a
known value, unknown is null with a reason, fixture data is labelled.

Support thresholds:
  percentiles  n < 20  -> p95 withheld, the maximum is shown and labelled
  rates        n < 30  -> rate withheld; counts shown with "limited evidence"
"""
from __future__ import annotations

import base64
import json
import statistics

from . import conditions
from .catalog import loads
from .snapshots import SnapshotError, Snapshots, normalize, scope_hash

P95_MIN = 20
RATE_MIN = 30
MEMBER_SAMPLE = 10
SORTS = {"start": "r.start_ns", "cost": "r.cost_usd", "tokens": "(COALESCE(r.input_tokens,0)"
         "+COALESCE(r.output_tokens,0))", "latency": "r.elapsed_ms",
         "model_calls": "r.model_calls", "tool_attempts": "r.tool_attempts"}
RUN_STATUSES = ("running", "completed", "waiting_input", "failed", "cancelled",
                "limit_reached", "interrupted", "unknown")
EVAL_RESULTS = ("pass", "fail", "partial", "unknown", "waiting")
PRICING = "fixture-prices/1 + price-map/2"
EVALUATOR = "recommendation_correctness_v1"
COMPARE_FILTERS = ("agent", "deployment", "since", "until", "condition", "single_run_tasks",
                   "include_sandbox")


def _latest_runs(rows) -> list[str]:
    return [r["run_id"] for r in sorted(rows, key=lambda r: (r["start_ns"] or 0, r["run_id"]),
                                        reverse=True)[:MEMBER_SAMPLE]]


class FilterError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def metric(value, unit, status="known", reason=None, measured_n=None, eligible_n=None,
           method=None, **extra) -> dict:
    m = {"value": value, "unit": unit, "status": status if value is not None or
         status != "known" else "unknown", "reason": reason, "measured_n": measured_n,
         "eligible_n": eligible_n}
    if value is None and m["status"] == "unknown" and not reason:
        m["reason"] = "no measurements"
    if method:
        m["method"] = method
    m.update(extra)
    return m


def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def pctl(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = max(0, min(len(xs) - 1, int(round(q * (len(xs) - 1)))))
    return xs[k]


def latency_metrics(vals: list, fixture: bool) -> dict:
    vals = [v for v in vals if v is not None]
    st = "fixture" if fixture else "known"
    out = {"median": metric(median(vals), "ms", st, measured_n=len(vals))}
    if len(vals) >= P95_MIN:
        out["p95"] = metric(pctl(vals, 0.95), "ms", st, measured_n=len(vals))
    else:
        out["p95"] = metric(None, "ms", "unknown",
                            reason=f"p95 needs ≥{P95_MIN} measurements; have {len(vals)}",
                            measured_n=len(vals),
                            max=max(vals) if vals else None)
    return out


def rate(num: int, den: int, unit="ratio", fixture=False, label="rate") -> dict:
    if den == 0:
        return metric(None, unit, "unknown", reason="no evaluated observations",
                      measured_n=0, eligible_n=0, count=num)
    if den < RATE_MIN:
        return metric(None, unit, "unknown", reason=f"limited evidence: {num} of {den} "
                      f"(rates need ≥{RATE_MIN})", measured_n=den, count=num,
                      evidence="limited")
    return metric(num / den, unit, "fixture" if fixture else "known", measured_n=den,
                  count=num)


def _enc(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def _dec(s: str):
    try:
        pad = "=" * (-len(s) % 4)
        return json.loads(base64.urlsafe_b64decode(s + pad))
    except (ValueError, TypeError):
        raise FilterError("cursor", "invalid or expired cursor; refetch the first page") from None


RUN_SELECT = """
SELECT r.*, fa.family_id AS family_id, fa.method AS family_method,
  (SELECT e.result FROM evaluations e WHERE e.run_id = r.run_id AND e.superseded_by IS NULL
     ORDER BY e.created_ns DESC LIMIT 1) AS eval_result
FROM runs r
LEFT JOIN family_assignments fa ON fa.task_id = r.task_id AND fa.superseded_by IS NULL
  AND fa.primary_member = 1
"""


class Analytics:
    def __init__(self, catalog):
        self.catalog = catalog
        self.snapshots = Snapshots(catalog, self)

    def meta(self, unit: str, filters: dict, total=None, next_cursor=None, warnings=None,
             snapshot: dict | None = None):
        """Response metadata. `snapshot_id` is set only when the data came from a
        materialized snapshot; live reads carry the catalog `revision` instead,
        which is a label, not a token that can reproduce the view."""
        from .catalog import now_iso
        m = {"snapshot_id": None, "live": True, "revision": f"rev-{self.catalog.revision()}",
             "generated_at": now_iso(), "unit": unit, "total": total,
             "next_cursor": next_cursor,
             "filters": {k: v for k, v in filters.items() if v not in (None, "", [])},
             "warnings": warnings or [], "pricing": PRICING, "evaluator": EVALUATOR}
        if snapshot:
            m.update({"snapshot_id": snapshot["snapshot_id"], "live": False,
                      "captured_ns": snapshot["created_ns"],
                      "captured_revision": f"rev-{snapshot['catalog_revision']}",
                      "new_data_available": snapshot["new_data_available"],
                      "pricing": snapshot["contracts"].get("pricing", PRICING),
                      "evaluator": snapshot["contracts"].get("evaluator", EVALUATOR)})
        return m

    def sort_expr(self, f: dict) -> tuple[str, str]:
        sort = f.get("sort") or "start"
        if sort not in SORTS:
            raise FilterError("sort", f"one of {sorted(SORTS)}")
        order = (f.get("order") or "desc").lower()
        if order not in ("asc", "desc"):
            raise FilterError("order", "asc|desc")
        return SORTS[sort], order

    @staticmethod
    def compare_filters(f: dict, family: str | None) -> dict:
        ff = {k: v for k, v in f.items() if k in COMPARE_FILTERS}
        if family:
            ff["family"] = family
        return ff

    @staticmethod
    def _limit(f: dict) -> int:
        try:
            limit = int(f.get("limit") or 50)
        except ValueError:
            raise FilterError("limit", "integer") from None
        if not 1 <= limit <= 200:
            raise FilterError("limit", "between 1 and 200")
        return limit

    # -- filters ---------------------------------------------------------------
    def run_where(self, f: dict) -> tuple[str, list]:
        allowed = {"agent", "deployment", "family", "status", "completeness", "mode",
                   "evaluation", "variant", "tool_variant", "q", "since", "until", "fixture",
                   "source", "experiment", "task", "session", "include_sandbox", "sort",
                   "order", "cursor", "limit", "single_run_tasks", "condition", "snapshot"}
        for k in f:
            if k not in allowed:
                raise FilterError(k, f"unknown filter {k!r}")
        w, p = ["1=1"], []
        if f.get("agent"):
            w.append("r.agent_id = ?")
            p.append(f["agent"])
        if f.get("deployment"):
            w.append("r.deployment_id = ?")
            p.append(f["deployment"])
        if f.get("family"):
            if f["family"] == "unclassified":
                w.append("(fa.family_id IS NULL)")
            else:
                w.append("fa.family_id = ?")
                p.append(f["family"])
        if f.get("status"):
            sts = f["status"].split(",")
            for s in sts:
                if s not in RUN_STATUSES:
                    raise FilterError("status", f"unknown status {s!r}")
            w.append(f"r.status IN ({','.join('?' * len(sts))})")
            p.extend(sts)
        if f.get("completeness"):
            if f["completeness"] not in ("complete", "inferred", "incomplete", "comparable"):
                raise FilterError("completeness", "complete|inferred|incomplete|comparable")
            if f["completeness"] == "comparable":
                w.append("r.completeness != 'incomplete'")
            else:
                w.append("r.completeness = ?")
                p.append(f["completeness"])
        if f.get("mode"):
            w.append("r.mode = ?")
            p.append(f["mode"])
        elif not f.get("include_sandbox") and not f.get("experiment"):
            w.append("COALESCE(r.mode, '') != 'sandbox_evaluation'")
        if f.get("experiment"):
            w.append("r.experiment_id = ?")
            p.append(f["experiment"])
        if f.get("evaluation"):
            if f["evaluation"] not in EVAL_RESULTS + ("none",):
                raise FilterError("evaluation", f"one of {EVAL_RESULTS + ('none',)}")
            if f["evaluation"] == "none":
                w.append("NOT EXISTS (SELECT 1 FROM evaluations e WHERE e.run_id=r.run_id)")
            else:
                w.append("(SELECT e.result FROM evaluations e WHERE e.run_id = r.run_id AND "
                         "e.superseded_by IS NULL ORDER BY e.created_ns DESC LIMIT 1) = ?")
                p.append(f["evaluation"])
        if f.get("variant"):
            w.append("r.exec_variant = ?")
            p.append(f["variant"])
        if f.get("tool_variant"):
            w.append("r.tool_variant = ?")
            p.append(f["tool_variant"])
        if f.get("task"):
            w.append("r.task_id = ?")
            p.append(f["task"])
        if f.get("session"):
            w.append("r.session_id = ?")
            p.append(f["session"])
        if f.get("source"):
            w.append("r.source_id = ?")
            p.append(f["source"])
        if f.get("fixture") in ("true", "false", True, False):
            w.append("r.fixture = ?")
            p.append(1 if f["fixture"] in ("true", True) else 0)
        for key, op in (("since", ">="), ("until", "<=")):
            if f.get(key):
                try:
                    v = int(f[key])
                except ValueError:
                    raise FilterError(key, "nanosecond timestamp required") from None
                w.append(f"r.start_ns {op} ?")
                p.append(v)
        if f.get("q"):
            for tok in str(f["q"]).lower().split()[:6]:
                w.append("r.search_text LIKE ? ESCAPE '\\'")
                p.append("%" + tok.replace("\\", "\\\\").replace("%", "\\%")
                         .replace("_", "\\_") + "%")
        if f.get("single_run_tasks") in ("true", True):
            w.append("(SELECT COUNT(*) FROM runs r2 WHERE r2.task_id = r.task_id) = 1")
        if f.get("condition"):
            try:
                ast = conditions.parse(f["condition"])
            except conditions.ConditionError as e:
                raise FilterError(e.field, e.message) from None
            if ast:
                sql, cp = conditions.to_sql(ast, "r.entry_facts")
                w.append(sql)
                p.extend(cp)
        return " AND ".join(w), p

    # -- runs ------------------------------------------------------------------
    def _snapshot_runs(self, f: dict) -> tuple[list[dict], dict]:
        sid = f["snapshot"]
        snap = self.snapshots.require(sid, "runs", f)
        limit = self._limit(f)
        after = -1
        if f.get("cursor"):
            cur = _dec(f["cursor"])
            if cur.get("s") != sid or cur.get("h") != snap["filter_hash"]:
                raise SnapshotError(409, "cursor_scope_mismatch",
                                    "this cursor belongs to a different snapshot, filter or "
                                    "sort; refetch the first page")
            after = int(cur.get("seq", -1))
        page = self.snapshots.page(sid, after, limit + 1)
        more = len(page) > limit
        page = page[:limit]
        nxt = _enc({"s": sid, "h": snap["filter_hash"], "seq": page[-1][0]}) \
            if more and page else None
        data = [self.run_row(r) for _, r in page]
        return data, self.meta("run", f, snap["member_count"], nxt, snapshot=snap)

    def runs(self, f: dict) -> tuple[list[dict], dict]:
        if f.get("snapshot"):
            return self._snapshot_runs(f)
        where, params = self.run_where(f)
        expr, order = self.sort_expr(f)
        sort = f.get("sort") or "start"
        limit = self._limit(f)
        scope = scope_hash("runs", normalize("runs", f))
        total = self.catalog.q1(f"SELECT COUNT(*) n FROM runs r LEFT JOIN family_assignments fa "
                                f"ON fa.task_id = r.task_id AND fa.superseded_by IS NULL AND "
                                f"fa.primary_member=1 WHERE {where}", params)["n"]
        cw, cp = "", []
        if f.get("cursor"):
            cur = _dec(f["cursor"])
            if cur.get("h") != scope or "s" in cur:
                raise SnapshotError(409, "cursor_scope_mismatch",
                                    "this cursor belongs to a different filter, sort or "
                                    "snapshot; refetch the first page")
            v, rid = cur.get("v"), cur.get("id")
            cmp = "<" if order == "desc" else ">"
            if v is None:
                cw = f" AND ({expr} IS NULL AND r.run_id {cmp} ?)"
                cp = [rid]
            else:
                cw = (f" AND (COALESCE({expr}, {'-1e18' if order == 'desc' else '1e18'}) {cmp} ? "
                      f"OR (COALESCE({expr}, {'-1e18' if order == 'desc' else '1e18'}) = ? AND "
                      f"r.run_id {cmp} ?))")
                cp = [v, v, rid]
        null_fill = "-1e18" if order == "desc" else "1e18"
        rows = self.catalog.q(f"{RUN_SELECT} WHERE {where}{cw} ORDER BY COALESCE({expr}, "
                              f"{null_fill}) {order}, r.run_id {order} LIMIT ?",
                              params + cp + [limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        data = [self.run_row(r) for r in rows]
        nxt = None
        if more and rows:
            last = rows[-1]
            sv = {"start": last["start_ns"], "cost": last["cost_usd"],
                  "tokens": (last["input_tokens"] or 0) + (last["output_tokens"] or 0),
                  "latency": last["elapsed_ms"], "model_calls": last["model_calls"],
                  "tool_attempts": last["tool_attempts"]}[sort]
            nxt = _enc({"v": sv, "id": last["run_id"], "h": scope})
        return data, self.meta("run", f, total, nxt)

    def run_row(self, r) -> dict:
        tokens = None
        if r["input_tokens"] is not None or r["output_tokens"] is not None:
            tokens = (r["input_tokens"] or 0) + (r["output_tokens"] or 0)
        fixture = bool(r["fixture"])
        return {
            "run_id": r["run_id"], "task_id": r["task_id"], "session_id": r["session_id"],
            "agent_id": r["agent_id"], "deployment_id": r["deployment_id"],
            "family_id": r["family_id"] if "family_id" in r.keys() else None,
            "status": r["status"], "completion_reason": r["completion_reason"],
            "start_ns": r["start_ns"], "end_ns": r["end_ns"],
            "evaluation": r["eval_result"] if "eval_result" in r.keys() else None,
            "model_calls": r["model_calls"], "tool_attempts": r["tool_attempts"],
            "blocked_calls": r["blocked_calls"],
            "tokens": metric(tokens, "tokens", _usage_status(r["usage_source"]),
                             reason=None if tokens is not None else "usage not reported",
                             source=r["usage_source"]),
            "cost": metric(r["cost_usd"], "usd", r["cost_status"] or "unknown",
                           reason=None if r["cost_usd"] is not None else "unpriced or missing "
                           "usage"),
            "latency": metric(r["elapsed_ms"], "ms", "fixture" if fixture else "known",
                              reason=None if r["elapsed_ms"] is not None else
                              "no root span: elapsed time unknown"),
            "mode": r["mode"], "workflow_id": r["workflow_id"],
            "workflow_version": r["workflow_version"], "activation_id": r["activation_id"],
            "fallback_reason": r["fallback_reason"], "completeness": r["completeness"],
            "completeness_reasons": loads(r["completeness_reasons"], []),
            "exec_variant": r["exec_variant"], "tool_variant": r["tool_variant"],
            "identity_status": r["identity_status"], "identity_reason": r["identity_reason"],
            "legacy_fingerprint": r["legacy_fingerprint"], "revision": r["revision"],
            "run_seq": r["run_seq"], "identity_source": r["identity_source"],
            "content_availability": r["content_availability"], "fixture": fixture,
            "experiment_id": r["experiment_id"], "usage_source": r["usage_source"],
            "adapters": loads(r["adapters"], []) if "adapters" in r.keys() else []}

    # -- tasks -----------------------------------------------------------------
    def task_outcome(self, task_id: str, task_status: str, last_run: str | None):
        if task_status not in ("completed", "failed", "cancelled"):
            return {"result": "waiting" if task_status == "waiting_input" else "unknown",
                    "terminal": False, "evaluation_id": None}
        row = self.catalog.q1(
            "SELECT * FROM evaluations WHERE task_id=? AND superseded_by IS NULL AND "
            "(run_id=? OR source_type='human') ORDER BY created_ns DESC LIMIT 1",
            (task_id, last_run))
        if not row:
            return {"result": "unknown", "terminal": True, "evaluation_id": None,
                    "reason": "no evaluator evidence"}
        cov = loads(row["coverage"], {}) or {}
        return {"result": row["result"], "terminal": True, "evaluation_id": row["evaluation_id"],
                "source_type": row["source_type"], "critical": row["critical"],
                "structured": row["structured_result"], "coverage": cov.get("status"),
                "coverage_reason": cov.get("reason"),
                "evaluator": f"{row['evaluator_id']}@{row['evaluator_version']}"}

    def task_outcomes(self, task_ids: list[str] | None = None, family: str | None = None,
                      include_sandbox=False) -> dict[str, dict]:
        sql = ("SELECT t.task_id, t.status, fa.family_id, (SELECT r.run_id FROM runs r WHERE "
               "r.task_id=t.task_id ORDER BY COALESCE(r.run_seq,0) DESC, r.start_ns DESC LIMIT 1) "
               "last_run, (SELECT r.mode FROM runs r WHERE r.task_id=t.task_id LIMIT 1) mode, "
               "t.summary FROM tasks t LEFT JOIN family_assignments fa ON fa.task_id=t.task_id AND "
               "fa.superseded_by IS NULL AND fa.primary_member=1")
        w, p = [], []
        if family == "unclassified":
            w.append("fa.family_id IS NULL")
        elif family:
            w.append("fa.family_id = ?")
            p.append(family)
        rows = self.catalog.q(sql + (" WHERE " + " AND ".join(w) if w else ""), p)
        evs = {}
        for e in self.catalog.q("SELECT task_id, run_id, result, source_type, created_ns, "
                                "critical, evaluation_id FROM evaluations WHERE "
                                "superseded_by IS NULL ORDER BY created_ns"):
            evs.setdefault(e["task_id"], []).append(e)
        out = {}
        for r in rows:
            if not include_sandbox and r["mode"] == "sandbox_evaluation":
                continue
            if task_ids is not None and r["task_id"] not in task_ids:
                continue
            terminal = r["status"] in ("completed", "failed", "cancelled")
            res = "waiting" if r["status"] == "waiting_input" else "unknown"
            crit = 0
            if terminal:
                cands = [e for e in evs.get(r["task_id"], [])
                         if e["run_id"] == r["last_run"] or e["source_type"] == "human"]
                if cands:
                    res = cands[-1]["result"]
                    crit = cands[-1]["critical"]
            out[r["task_id"]] = {"status": r["status"], "family_id": r["family_id"],
                                 "terminal": terminal, "result": res, "critical": crit,
                                 "summary": loads(r["summary"], {})}
        return out

    # -- overview ----------------------------------------------------------------
    def overview(self, f: dict) -> tuple[dict, dict]:
        rf = {k: v for k, v in f.items() if k in ("agent", "deployment", "since", "until",
                                                  "fixture", "family")}
        where, params = self.run_where(rf)
        rows = self.catalog.q(f"{RUN_SELECT} WHERE {where}", params)
        runs = [self.run_row(r) for r in rows]
        task_ids = {r["task_id"] for r in runs}
        outs = self.task_outcomes(task_ids, rf.get("family"))
        fixture = any(r["fixture"] for r in runs)
        terminal = [t for t in outs.values() if t["terminal"]]
        evaluated = [t for t in terminal if t["result"] in ("pass", "fail", "partial")]
        passed = sum(1 for t in evaluated if t["result"] == "pass")
        model_runs = [r for r in runs if r["model_calls"]]
        tok_known = [r["tokens"]["value"] for r in model_runs if r["tokens"]["value"] is not None]
        cost_known = [r["cost"]["value"] for r in runs if r["cost"]["value"] is not None]
        status_counts = {s: 0 for s in RUN_STATUSES}
        for r in runs:
            status_counts[r["status"]] += 1
        incomplete = [r for r in runs if r["completeness"] == "incomplete"]
        reasons: dict[str, int] = {}
        for r in runs:
            for x in r["completeness_reasons"]:
                k = x.split(":")[0]
                reasons[k] = reasons.get(k, 0) + 1
        task_cost = [t["summary"].get("cost_usd") for t in terminal
                     if t["summary"].get("cost_usd") is not None]
        data = {
            "scope": {"runs": len(runs), "tasks": len(outs), "terminal_tasks": len(terminal),
                      "fixture_data": fixture, "live_data": any(not r["fixture"] for r in runs)},
            "quality": {"task_pass_rate": rate(passed, len(evaluated), fixture=fixture),
                        "evaluated_tasks": len(evaluated), "passed": passed,
                        "failed": sum(1 for t in evaluated if t["result"] == "fail"),
                        "partial": sum(1 for t in evaluated if t["result"] == "partial"),
                        "unknown": len(terminal) - len(evaluated),
                        "evaluation_coverage": metric(
                            len(evaluated) / len(terminal) if terminal else None, "ratio",
                            measured_n=len(evaluated), eligible_n=len(terminal))},
            "runs": {"by_status": status_counts,
                     "completion": metric(status_counts["completed"], "runs",
                                          reason="lifecycle completion, not business success",
                                          eligible_n=len(runs))},
            "tokens": metric(sum(tok_known) if tok_known else None, "tokens",
                             "fixture" if fixture else ("partial" if len(tok_known) <
                                                        len(model_runs) else "known"),
                             measured_n=len(tok_known), eligible_n=len(model_runs),
                             reason=None if len(tok_known) == len(model_runs) else
                             f"{len(model_runs) - len(tok_known)} runs without usage"),
            "cost": metric(sum(cost_known) if cost_known else None, "usd",
                           "fixture" if fixture else ("partial" if len(cost_known) < len(runs)
                                                      else "known"),
                           measured_n=len(cost_known), eligible_n=len(runs),
                           reason="known subtotal; fixture price table" if fixture else None),
            "cost_per_task": metric(median(task_cost), "usd", "fixture" if fixture else "known",
                                    measured_n=len(task_cost), method="median over terminal "
                                    "tasks, all runs included"),
            "latency": latency_metrics([r["latency"]["value"] for r in runs], fixture),
            "model_calls_per_run": metric(median([r["model_calls"] for r in runs]), "calls",
                                          measured_n=len(runs), method="median"),
            "families": self.family_rows(rf),
            "recent_runs": sorted(runs, key=lambda r: -(r["start_ns"] or 0))[:8],
            "data_quality": {"incomplete_runs": len(incomplete), "reasons": reasons,
                             "failed_batches": self.catalog.q1(
                                 "SELECT COUNT(*) n FROM batches WHERE status='failed'")["n"],
                             "event_conflicts": self.catalog.q1(
                                 "SELECT COUNT(*) n FROM event_conflicts")["n"],
                             "unclassified_tasks": sum(1 for t in outs.values()
                                                       if t["family_id"] is None)},
            "control": self.control_status(),
        }
        return data, self.meta("task", rf)

    def control_status(self) -> dict:
        acts = [dict(r) for r in self.catalog.q(
            "SELECT activation_id, workflow_id, workflow_version, percentage, status, scope "
            "FROM activations WHERE status IN ('active','paused') ORDER BY created_ns DESC")]
        for a in acts:
            a["scope"] = loads(a["scope"], {})
        pol = {r["mode"]: r["n"] for r in self.catalog.q(
            "SELECT p.mode, COUNT(*) n FROM policies p JOIN policy_heads h ON "
            "h.policy_id=p.policy_id AND h.version=p.version GROUP BY p.mode")}
        dec = {r["verdict"]: r["n"] for r in self.catalog.q(
            "SELECT verdict, COUNT(*) n FROM gate_decisions GROUP BY verdict")}
        return {"activations": acts, "policies": pol, "gate_decisions": dec}

    # -- families ------------------------------------------------------------------
    def family_rows(self, f: dict | None = None) -> list[dict]:
        heads = self.catalog.q("SELECT f.* FROM families f JOIN family_heads h ON "
                               "h.family_id=f.family_id AND h.version=f.version "
                               "WHERE h.archived=0 ORDER BY f.name")
        outs = self.task_outcomes()
        runs = self.catalog.q("SELECT r.task_id, r.exec_variant, r.start_ns, r.mode, "
                              "fa.family_id FROM runs r LEFT JOIN family_assignments fa ON "
                              "fa.task_id=r.task_id AND fa.superseded_by IS NULL AND "
                              "fa.primary_member=1 WHERE COALESCE(r.mode,'') != "
                              "'sandbox_evaluation'")
        rows = []
        for fam in list(heads) + [None]:
            fid = fam["family_id"] if fam else None
            ts = [t for t in outs.values() if t["family_id"] == fid]
            fr = [r for r in runs if r["family_id"] == fid]
            terminal = [t for t in ts if t["terminal"]]
            ev = [t for t in terminal if t["result"] in ("pass", "fail", "partial")]
            passed = sum(1 for t in ev if t["result"] == "pass")
            fixture = any(t["summary"].get("fixture") for t in ts)
            rows.append({
                "family_id": fid or "unclassified",
                "name": fam["name"] if fam else "Unclassified",
                "objective": fam["objective"] if fam else
                "Tasks without an application label, operator assignment or matching rule.",
                "version": fam["version"] if fam else None,
                "tasks": len(ts), "runs": len(fr),
                "variants": len({r["exec_variant"] for r in fr if r["exec_variant"]}),
                "terminal_tasks": len(terminal), "evaluated_tasks": len(ev),
                "evaluation_coverage": metric(len(ev) / len(terminal) if terminal else None,
                                              "ratio", measured_n=len(ev),
                                              eligible_n=len(terminal)),
                "pass_rate": rate(passed, len(ev), fixture=fixture), "passed": passed,
                "last_activity_ns": max((r["start_ns"] or 0 for r in fr), default=None),
                "unclassified": fam is None})
        total = sum(r["tasks"] for r in rows)
        for r in rows:
            r["share_of_tasks"] = metric(r["tasks"] / total if total else None, "ratio",
                                         measured_n=r["tasks"], eligible_n=total)
        return rows

    def cohort_runs(self, family: str, f: dict) -> list:
        ff = {k: v for k, v in f.items() if k in ("agent", "deployment", "since", "until",
                                                  "condition", "mode", "fixture",
                                                  "single_run_tasks", "completeness",
                                                  "include_sandbox", "experiment")}
        ff["family"] = family
        if "completeness" not in ff:
            ff["completeness"] = "comparable"
        where, params = self.run_where(ff)
        return self.catalog.q(f"{RUN_SELECT} WHERE {where}", params)

    def variant_table(self, family: str, f: dict, view: str = "execution") -> tuple[list, dict]:
        key = "exec_variant" if view == "execution" else "tool_variant"
        snap, infos = None, None
        if f.get("snapshot"):
            snap = self.snapshots.require(f["snapshot"], "variants", {**f, "family": family})
            rows = self.snapshots.rows(snap["snapshot_id"])
            outs = self.snapshots.outcomes(snap["snapshot_id"])
            infos = self.snapshots.variants(snap["snapshot_id"])
        else:
            rows = self.cohort_runs(family, f)
            outs = self.task_outcomes({r["task_id"] for r in rows}, None, include_sandbox=True)
        groups: dict[str, list] = {}
        unresolved = 0
        for r in rows:
            if r["identity_status"] != "resolved":
                unresolved += 1
                continue
            if r[key]:
                groups.setdefault(r[key], []).append(r)
        total = sum(len(v) for v in groups.values())
        vrows = []
        for vid, rs in groups.items():
            vrows.append(self._variant_metrics(vid, rs, outs, total,
                                               infos.get(vid) if infos is not None else None,
                                               infos is not None))
        vrows.sort(key=lambda v: (-v["runs"], v["variant_id"]))
        for i, v in enumerate(vrows, 1):
            v["label"] = f"{'V' if view == 'execution' else 'T'}{i}"
        warnings = []
        if any(v["runs"] < RATE_MIN for v in vrows):
            warnings.append(f"variants with fewer than {RATE_MIN} runs show counts only "
                            "(limited evidence)")
        warnings.append("associated task outcomes are non-additive across variants: a task "
                        "with several runs can be associated with more than one variant")
        if unresolved:
            warnings.append(f"{unresolved} run(s) have unresolved or legacy identity and are "
                            "excluded from variant rankings; open the runs list to inspect them")
        meta = self.meta("run", {**f, "family": family, "view": view}, total, None, warnings,
                         snapshot=snap)
        meta["cohort"] = {"runs": total, "excluded_incomplete": f.get("completeness") is None,
                          "excluded_unresolved_identity": unresolved}
        return vrows, meta

    def _variant_metrics(self, vid, rs, outs, cohort_total, info=None, frozen=False) -> dict:
        if not frozen:
            info = self.catalog.q1("SELECT * FROM variants WHERE variant_id=?", (vid,))
        fixture = any(r["fixture"] for r in rs)
        tasks = {r["task_id"] for r in rs}
        assoc = [outs[t] for t in tasks if t in outs and outs[t]["terminal"]]
        ev = [t for t in assoc if t["result"] in ("pass", "fail", "partial")]
        passed = sum(1 for t in ev if t["result"] == "pass")
        crit = sum(1 for t in ev if t["critical"])
        tok = [(r["input_tokens"] or 0) + (r["output_tokens"] or 0) for r in rs
               if r["input_tokens"] is not None]
        costs = [r["cost_usd"] for r in rs if r["cost_usd"] is not None]
        controlled = [r for r in rs if r["mode"] in ("controlled_workflow", "fallback")]
        comp: dict[str, int] = {}
        for r in rs:
            comp[r["completeness"]] = comp.get(r["completeness"], 0) + 1
        return {
            "variant_id": vid, "kind": info["kind"] if info else None,
            "tool_variant": info["tool_variant"] if info else None,
            "preview": info["preview"] if info else "",
            "evidence_class": info["evidence_class"] if info else None,
            "runs": len(rs), "share": metric(len(rs) / cohort_total if cohort_total else None,
                                             "ratio", measured_n=len(rs),
                                             eligible_n=cohort_total),
            "associated_tasks": len(assoc), "evaluated_tasks": len(ev),
            "evaluation_coverage": metric(len(ev) / len(assoc) if assoc else None, "ratio",
                                          measured_n=len(ev), eligible_n=len(assoc)),
            "associated_pass": rate(passed, len(ev), fixture=fixture), "passed": passed,
            "failed": sum(1 for t in ev if t["result"] == "fail"),
            "critical_failures": crit,
            "median_model_calls": median([r["model_calls"] for r in rs]),
            "median_tool_attempts": median([r["tool_attempts"] for r in rs]),
            "tokens": metric(median(tok), "tokens", "fixture" if fixture else "known",
                             measured_n=len(tok), eligible_n=len(rs), method="median"),
            "latency": latency_metrics([r["elapsed_ms"] for r in rs], fixture),
            "cost": metric(sum(costs) if costs else None, "usd",
                           "fixture" if fixture else ("partial" if len(costs) < len(rs)
                                                      else "known"),
                           measured_n=len(costs), eligible_n=len(rs), method="sum"),
            "fallback_rate": rate(sum(1 for r in controlled if r["mode"] == "fallback"),
                                  len(controlled)) if controlled else
            metric(None, "ratio", "unknown", reason="no controlled traffic"),
            "completeness": comp,
            "single_model_turn_runs": sum(1 for r in rs if r["model_calls"] == 1),
            "outcome_counts": {"tasks": len(tasks), "pass": passed,
                               "fail": sum(1 for t in ev if t["result"] == "fail"),
                               "partial": sum(1 for t in ev if t["result"] == "partial"),
                               "unknown": len(tasks) - len(ev)},
            "usage_coverage": {"runs": len(rs), "tokens_known": len(tok),
                               "cost_known": len(costs)}}

    def aggregate_map(self, family: str, f: dict, view: str = "execution",
                      max_runs: int = 2000) -> dict:
        rows = self.cohort_runs(family, f)
        ids = [r["run_id"] for r in rows][:max_runs]
        nodes: dict[str, dict] = {}
        edges: dict[tuple, dict] = {}
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            q = ",".join("?" * len(chunk))
            for g in self.catalog.q(
                    f"SELECT rr.run_id, rr.graph FROM run_revisions rr WHERE rr.run_id IN ({q}) "
                    f"AND rr.revision = (SELECT MAX(revision) FROM run_revisions x WHERE "
                    f"x.run_id = rr.run_id)", chunk):
                graph = loads(g["graph"], {})
                lab = {}
                for n in graph.get("nodes", []):
                    if view == "tool" and n["kind"] not in ("tool", "gate"):
                        continue
                    lab[n["id"]] = n["label"]
                    d = nodes.setdefault(n["label"], {"label": n["label"], "kind": n["kind"],
                                                      "occurrences": 0, "runs": set()})
                    d["occurrences"] += 1
                    d["runs"].add(g["run_id"])
                for e in graph.get("edges", []):
                    if e["src"] not in lab or e["dst"] not in lab:
                        continue
                    if e["type"] == "contains":
                        continue
                    k = (lab[e["src"]], lab[e["dst"]], e["type"])
                    d = edges.setdefault(k, {"src": k[0], "dst": k[1], "type": k[2],
                                             "provenance": e["provenance"], "occurrences": 0,
                                             "runs": set()})
                    d["occurrences"] += 1
                    d["runs"].add(g["run_id"])
        out_nodes = [{**{k: v for k, v in n.items() if k != "runs"}, "supporting_runs":
                      len(n["runs"]), "sample_runs": sorted(n["runs"])[:5]}
                     for n in nodes.values()]
        out_edges = [{**{k: v for k, v in e.items() if k != "runs"}, "supporting_runs":
                      len(e["runs"]), "sample_runs": sorted(e["runs"])[:5]}
                     for e in edges.values()]
        return {"title": "Aggregate transitions", "nodes": out_nodes,
                "edges": sorted(out_edges, key=lambda e: -e["occurrences"]),
                "runs_considered": len(ids), "runs_in_cohort": len(rows),
                "note": "Edges aggregate observed relations across runs. A walk through this "
                        "map is not an observed executable path; open a variant or run for "
                        "actual topology."}

    def variant_split(self, vid: str) -> dict | None:
        """Explain how a superseded variant id maps onto current identities."""
        rows = self.catalog.q("SELECT a.new_variant, a.kind, a.generation, COUNT(*) n, "
                              "MIN(a.run_id) sample_run, v.preview, v.identity_status "
                              "FROM variant_aliases a LEFT JOIN variants v ON "
                              "v.variant_id = a.new_variant WHERE a.old_variant=? "
                              "GROUP BY a.new_variant ORDER BY n DESC, a.new_variant", (vid,))
        if not rows:
            return None
        old = self.catalog.q1("SELECT * FROM variants WHERE variant_id=?", (vid,))
        return {"variant_id": vid, "superseded": True, "kind": rows[0]["kind"],
                "fingerprint_version": old["fingerprint_version"] if old else None,
                "preview": old["preview"] if old else None,
                "generation": rows[0]["generation"],
                "split": len(rows) > 1,
                "explanation": (
                    f"{vid} was computed by an older identity version that could merge "
                    f"structurally different runs. Under the current version its "
                    f"{sum(r['n'] for r in rows)} member run(s) map to {len(rows)} "
                    "variant(s). Choose one below; Aelio does not pick one for you."
                    if len(rows) > 1 else
                    f"{vid} was computed by an older identity version; all its member runs "
                    "now share one current variant."),
                "candidates": [{"variant_id": r["new_variant"], "runs": r["n"],
                                "preview": r["preview"], "identity_status": r["identity_status"],
                                "sample_run": r["sample_run"]} for r in rows]}

    def variant_detail(self, vid: str, f: dict) -> dict | None:
        info = self.catalog.q1("SELECT * FROM variants WHERE variant_id=?", (vid,))
        split = self.variant_split(vid)
        if split:
            return {**split, "member_total": sum(c["runs"] for c in split["candidates"])}
        if not info:
            return None
        col = "exec_variant" if info["kind"] == "execution" else "tool_variant"
        ff = dict(f)
        ff.pop("completeness", None)
        where, params = self.run_where({k: v for k, v in ff.items() if k in (
            "family", "agent", "deployment", "since", "until", "include_sandbox", "condition")})
        rows = self.catalog.q(f"{RUN_SELECT} WHERE {where} AND r.{col} = ?", params + [vid])
        outs = self.task_outcomes({r["task_id"] for r in rows}, None, include_sandbox=True)
        m = self._variant_metrics(vid, rows, outs, len(rows)) if rows else None
        lat = sorted([r for r in rows if r["elapsed_ms"] is not None],
                     key=lambda r: r["elapsed_ms"])
        rep = lat[len(lat) // 2]["run_id"] if lat else (rows[0]["run_id"] if rows else None)
        outlier = lat[-1]["run_id"] if len(lat) > 2 else None
        deps: dict[str, int] = {}
        fams: dict[str, int] = {}
        for r in rows:
            deps[r["deployment_id"] or "unknown"] = deps.get(r["deployment_id"] or "unknown",
                                                             0) + 1
            fams[r["family_id"] or "unclassified"] = fams.get(r["family_id"] or
                                                              "unclassified", 0) + 1
        group = None
        if info["kind"] == "execution" and info["tool_variant"]:
            group = {"tool_variant": info["tool_variant"], "execution_variants": [
                x["variant_id"] for x in self.catalog.q(
                    "SELECT variant_id FROM variants WHERE tool_variant=? AND kind='execution'",
                    (info["tool_variant"],))]}
        graph = None
        if rep:
            g = self.catalog.q1("SELECT graph FROM run_revisions WHERE run_id=? ORDER BY revision "
                                "DESC LIMIT 1", (rep,))
            graph = loads(g["graph"]) if g else None
        return {"variant_id": vid, "kind": info["kind"],
                "fingerprint_version": info["fingerprint_version"],
                "structure": loads(info["structure"]), "preview": info["preview"],
                "evidence_class": info["evidence_class"], "first_seen_ns": info["first_seen_ns"],
                "strategy_group": group, "metrics": m, "deployments": deps, "families": fams,
                "representative_run": rep, "outlier_run": outlier,
                "members": [self.run_row(r) for r in sorted(
                    rows, key=lambda r: -(r["start_ns"] or 0))[:100]],
                "member_total": len(rows), "topology": graph,
                "topology_note": "Topology shown is the representative member run's actual "
                                 "graph (median latency); metrics aggregate all members."}

    def compare(self, ids: list[str], baseline: str | None, family: str | None,
                f: dict) -> dict:
        if not 2 <= len(ids) <= 4:
            raise FilterError("variants", "choose 2 to 4 variants")
        baseline = baseline or ids[0]
        if baseline not in ids:
            raise FilterError("baseline", "baseline must be one of the compared variants")
        cols, structs, warnings = [], {}, []
        snap = None
        if f.get("snapshot"):
            snap = self.snapshots.require(f["snapshot"], "compare",
                                          self.compare_filters(f, family))
            frozen = self.snapshots.rows(snap["snapshot_id"])
            infos = self.snapshots.variants(snap["snapshot_id"])
            souts = self.snapshots.outcomes(snap["snapshot_id"])
        for vid in ids:
            if snap:
                info = infos.get(vid)
                if not info:
                    raise SnapshotError(409, "variant_not_in_snapshot",
                                        f"{vid} has no member runs in snapshot "
                                        f"{snap['snapshot_id']}")
                col = "exec_variant" if info["kind"] == "execution" else "tool_variant"
                rows = [r for r in frozen if r.get(col) == vid]
                outs = {t: souts[t] for t in {r["task_id"] for r in rows} if t in souts}
                m = self._variant_metrics(vid, rows, outs, len(rows), info, True) if rows \
                    else {"variant_id": vid, "runs": 0}
                self._entry_conditions(m, rows, info)
                m["member_runs"] = _latest_runs(rows)
                cols.append(m)
                structs[vid] = loads(info["structure"], {})
                continue
            info = self.catalog.q1("SELECT * FROM variants WHERE variant_id=?", (vid,))
            split = self.variant_split(vid)
            if split:
                raise FilterError("variants", f"{vid} is a superseded identity mapping to "
                                  f"{len(split['candidates'])} current variant(s); open it to "
                                  "choose a current variant")
            if not info:
                raise KeyError(vid)
            col = "exec_variant" if info["kind"] == "execution" else "tool_variant"
            where, params = self.run_where(self.compare_filters(f, family))
            rows = self.catalog.q(f"{RUN_SELECT} WHERE {where} AND r.{col}=?", params + [vid])
            outs = self.task_outcomes({r["task_id"] for r in rows}, None, include_sandbox=True)
            m = self._variant_metrics(vid, rows, outs, len(rows)) if rows else {
                "variant_id": vid, "runs": 0}
            self._entry_conditions(m, rows, info)
            m["member_runs"] = _latest_runs(rows)
            cols.append(m)
            structs[vid] = loads(info["structure"], {})
        base = structs[baseline]
        diffs = {}
        for vid, s in structs.items():
            if vid == baseline:
                continue
            bn, sn = _ms(base.get("nodes", [])), _ms(s.get("nodes", []))
            be, se = _ms(base.get("edges", [])), _ms(s.get("edges", []))
            diffs[vid] = {"added_nodes": _sub(sn, bn), "removed_nodes": _sub(bn, sn),
                          "added_edges": _sub(se, be), "removed_edges": _sub(be, se),
                          "model_turns_delta": sum(v for k, v in sn.items()
                                                   if k.startswith("model")) -
                          sum(v for k, v in bn.items() if k.startswith("model"))}
        if len({c.get("evidence_class") for c in cols}) > 1:
            warnings.append("evidence classes differ (complete vs inferred/incomplete): "
                            "structural comparison is limited")
        for c in cols:
            if c.get("runs", 0) < RATE_MIN:
                warnings.append(f"{c['variant_id']}: {c.get('runs', 0)} runs — limited evidence; "
                                f"no winner is declared")
        conds = [json.dumps(c.get("entry_conditions"), sort_keys=True) for c in cols]
        if len(set(conds)) > 1:
            warnings.append("entry conditions differ between variants; differences are "
                            "associations, not causal effects. Use a matched-condition filter "
                            "or run an experiment.")
        return {"baseline": baseline, "variants": cols, "structures": structs,
                "differences": diffs, "warnings": warnings,
                "snapshot": {"snapshot_id": snap["snapshot_id"],
                             "captured_ns": snap["created_ns"],
                             "new_data_available": snap["new_data_available"]} if snap else None,
                "unit_note": "Run metrics are per run. Associated task outcomes count distinct "
                             "evaluated terminal tasks containing a member run (non-additive)."}

    @staticmethod
    def _entry_conditions(m: dict, rows, info) -> None:
        facts = {}
        for r in rows:
            fb = (loads(r["entry_facts"], {}) or {}).get("facts") or {}
            for k in ("budget_known", "category_known", "preferences_available"):
                facts.setdefault(k, {"true": 0, "false": 0, "unknown": 0})
                v = fb.get(k)
                facts[k]["unknown" if v is None else str(bool(v)).lower()] += 1
        m["entry_conditions"] = facts
        m["evidence_class"] = info["evidence_class"]

    def snapshot_run_detail(self, sid: str, run_id: str) -> dict | None:
        """A drilldown from a frozen view: the frozen row and its captured graph
        revision; content availability is read from current retention."""
        snap = self.snapshots.get(sid)
        frozen = self.snapshots.row(sid, run_id)
        if frozen is None:
            raise SnapshotError(409, "run_not_in_snapshot",
                                f"{run_id} is not a member of snapshot {sid}")
        d = self.run_detail(run_id, frozen.get("revision"))
        if d is None:
            raise SnapshotError(410, "run_removed",
                                f"{run_id} was removed after snapshot {sid} was captured; its "
                                "frozen summary row remains in the snapshot, but its content "
                                "and graph are no longer retained",
                                {"availability": "deleted", "run_id": run_id})
        current = {k: d[k] for k in ("revision", "evaluation", "family_id", "cost", "status")}
        d.update(self.run_row(frozen))
        d["snapshot"] = {"snapshot_id": sid, "captured_ns": snap["created_ns"],
                         "historical_revision": frozen.get("revision"),
                         "current": current,
                         "note": "Values are as captured in the snapshot. Content shown is the "
                                 "currently retained body, subject to retention and deletion."}
        return d

    # -- detail views --------------------------------------------------------------
    RECEIPT_COLS = ("receipt_id, task_id, run_id, tool, status, resource, predicate, "
                    "operation_id, execution_id, node_id, attempts, effect, transport_outcome, "
                    "business_outcome, error, reconciled, created_ns, updated_ns")

    def receipts(self, where: str, params: tuple) -> list[dict]:
        """Dispatch receipts without result bodies (outcomes and provenance only)."""
        return [dict(x) for x in self.catalog.q(
            f"SELECT {self.RECEIPT_COLS} FROM receipts WHERE {where} ORDER BY created_ns",
            params)]

    def run_detail(self, run_id: str, revision: int | None = None) -> dict | None:
        r = self.catalog.q1(f"{RUN_SELECT} WHERE r.run_id = ?", (run_id,))
        if not r:
            return None
        row = self.run_row(r)
        if revision:
            g = self.catalog.q1("SELECT * FROM run_revisions WHERE run_id=? AND revision=?",
                                (run_id, revision))
        else:
            g = self.catalog.q1("SELECT * FROM run_revisions WHERE run_id=? ORDER BY revision "
                                "DESC LIMIT 1", (run_id,))
        revs = [dict(x) for x in self.catalog.q(
            "SELECT revision, exec_variant, completeness, event_count, created_ns FROM "
            "run_revisions WHERE run_id=? ORDER BY revision", (run_id,))]
        evals = [_eval_row(e) for e in self.catalog.q(
            "SELECT * FROM evaluations WHERE run_id=? ORDER BY created_ns", (run_id,))]
        gates = [dict(x) for x in self.catalog.q(
            "SELECT * FROM gate_decisions WHERE run_id=? ORDER BY created_ns", (run_id,))]
        row.update({"graph": loads(g["graph"]) if g else None,
                    "shown_revision": g["revision"] if g else None, "revisions": revs,
                    "entry_facts": loads(r["entry_facts"], {}), "result": loads(r["result"]),
                    "evaluations": evals, "gate_decisions": gates,
                    "receipts": self.receipts("run_id=?", (run_id,))})
        ex = self.catalog.q1("SELECT execution_id, workflow_id, workflow_version, state, "
                             "resume_node, reason, node_states, run_count, last_run_id FROM "
                             "workflow_executions WHERE task_id=? ORDER BY created_ns DESC "
                             "LIMIT 1", (r["task_id"],))
        row["execution"] = dict(ex, node_states=loads(ex["node_states"], {})) if ex else None
        res = row["result"]
        if isinstance(res, dict) and res.get("answer_text_availability") == "redacted":
            row["answer_text_reason"] = "answer text was redacted by the retention profile " \
                                        "before storage; structured fields remain"
        return row

    def task_detail(self, task_id: str) -> dict | None:
        t = self.catalog.q1("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        if not t:
            return None
        runs = [self.run_row(r) for r in self.catalog.q(
            f"{RUN_SELECT} WHERE r.task_id=? ORDER BY COALESCE(r.run_seq,0), r.start_ns",
            (task_id,))]
        evals = [_eval_row(e) for e in self.catalog.q(
            "SELECT * FROM evaluations WHERE task_id=? ORDER BY created_ns", (task_id,))]
        assigns = [dict(a) for a in self.catalog.q(
            "SELECT * FROM family_assignments WHERE task_id=? ORDER BY created_ns", (task_id,))]
        for a in assigns:
            a["evidence"] = loads(a["evidence"], {})
        route = self.catalog.q1("SELECT * FROM task_routes WHERE task_id=?", (task_id,))
        gates = [dict(x) for x in self.catalog.q(
            "SELECT * FROM gate_decisions WHERE task_id=? ORDER BY created_ns", (task_id,))]
        last = runs[-1]["run_id"] if runs else None
        fam = next((a for a in reversed(assigns) if a["superseded_by"] is None), None)
        execs = [{"execution_id": e["execution_id"], "workflow_id": e["workflow_id"],
                  "workflow_version": e["workflow_version"], "content_hash": e["content_hash"],
                  "activation_id": e["activation_id"], "state": e["state"],
                  "revision": e["revision"], "resume_node": e["resume_node"],
                  "node_states": loads(e["node_states"], {}), "retention": e["retention"],
                  "pending": loads(e["pending"]) if e["pending"] else None,
                  "budget": loads(e["budget"], {}), "reason": e["reason"],
                  "runs": e["run_count"], "last_run_id": e["last_run_id"],
                  "updated_ns": e["updated_ns"]}
                 for e in self.catalog.q("SELECT * FROM workflow_executions WHERE task_id=? "
                                         "ORDER BY created_ns", (task_id,))]
        legacy = [{"checkpoint_id": c["wf_run_id"], "run_id": c["run_id"],
                   "workflow_id": c["workflow_id"], "workflow_version": c["workflow_version"],
                   "status": c["status"], "node": c["current_node"], "reason": c["reason"],
                   "updated_ns": c["updated_ns"]}
                  for c in self.catalog.q("SELECT * FROM checkpoints WHERE task_id=? "
                                          "ORDER BY updated_ns", (task_id,))]
        return {"task_id": task_id, "session_id": t["session_id"], "status": t["status"],
                "executions": execs, "legacy_checkpoints": legacy,
                "objective": t["objective"], "identity_source": t["identity_source"],
                "app_label": t["app_label"], "entry_facts": loads(t["entry_facts"], {}),
                "summary": loads(t["summary"], {}), "runs": runs, "evaluations": evals,
                "outcome": self.task_outcome(task_id, t["status"], last),
                "family": fam, "assignments": assigns,
                "receipts": self.receipts("task_id=?", (task_id,)),
                "route": dict(route) if route else None, "gate_decisions": gates,
                "cross_run_note": None if t["identity_source"] == "explicit" else
                "task identity was derived from a single run; no cross-run links were inferred"}

    def session_detail(self, session_id: str) -> dict | None:
        s = self.catalog.q1("SELECT * FROM sessions WHERE session_id=?", (session_id,))
        if not s:
            return None
        tasks = []
        for t in self.catalog.q("SELECT * FROM tasks WHERE session_id=? ORDER BY first_ns",
                                (session_id,)):
            d = self.task_detail(t["task_id"])
            tasks.append(d)
        messages = []
        for t in tasks:
            for r in t["runs"]:
                prompt, why = None, None
                rows = self.catalog.q1("SELECT result, content_availability FROM runs WHERE "
                                       "run_id=?", (r["run_id"],))
                res = loads(rows["result"]) if rows else None
                avail = rows["content_availability"] if rows else "never_captured"
                if avail != "retained":
                    why = {"redacted": "user message redacted by the retention profile",
                           "never_captured": "message text was never captured"}[avail]
                messages.append({"task_id": t["task_id"], "run_id": r["run_id"],
                                 "user_text_availability": avail, "user_text_reason": why,
                                 "prompt": prompt,
                                 "answer_text": (res or {}).get("answer_text") if isinstance(
                                     res, dict) else None,
                                 "status": r["status"]})
        return {"session_id": session_id, "agent_id": s["agent_id"], "first_ns": s["first_ns"],
                "last_ns": s["last_ns"], "tasks": tasks, "messages": messages,
                "totals": {"runs": sum(len(t["runs"]) for t in tasks),
                           "tasks": len(tasks)}}


def _ms(xs) -> dict:
    out: dict[str, int] = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def _sub(a: dict, b: dict) -> list:
    out = []
    for k, v in a.items():
        d = v - b.get(k, 0)
        if d > 0:
            out.append({"item": k, "count": d})
    return sorted(out, key=lambda x: x["item"])


def _usage_status(src):
    return {"fixture": "fixture", "provider": "known", "partial": "partial",
            "mixed": "partial"}.get(src or "", "unknown")


def _eval_row(e) -> dict:
    return {"evaluation_id": e["evaluation_id"], "task_id": e["task_id"], "run_id": e["run_id"],
            "evaluator_id": e["evaluator_id"], "evaluator_version": e["evaluator_version"],
            "source_type": e["source_type"], "result": e["result"],
            "criteria": loads(e["criteria"], []), "evidence": loads(e["evidence"], []),
            "reason": e["reason"], "critical": e["critical"], "created_ns": e["created_ns"],
            "superseded_by": e["superseded_by"], "actor": e["actor"],
            "structured": e["structured_result"], "coverage": loads(e["coverage"]),
            "renderer_version": e["renderer_version"], "answer_hash": e["answer_hash"],
            "result_hash": e["result_hash"], "source_version": e["source_version"],
            "contract": f"{e['evaluator_id']}@{e['evaluator_version']}"
            + (f" · {e['renderer_version']}" if e["renderer_version"] else "")}
