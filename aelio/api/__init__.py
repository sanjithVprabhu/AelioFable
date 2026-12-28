"""Versioned JSON API (`/api/v1`). Handlers delegate to `Services`; no business
calculations live here. Plain `def` handlers run in the threadpool, off the
event loop."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..analytics import FilterError
from ..search import SearchError
from ..snapshots import SnapshotError
from ..catalog import loads
from ..families import RevisionConflict
from ..operations import ROLLED_BACK, IdempotencyConflict
from ..opportunity_console import snapshot as opportunity_snapshot
from ..flow_review_console import get_review as get_flow_review
from ..flow_review_console import list_reviews as list_flow_reviews
from .. import workflows as wfmod
from .. import families as fammod


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, fields: dict | None = None,
                 retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fields = fields or {}
        self.retryable = retryable


def ok(data, meta=None, status=200, revision=None, audit_id=None):
    body = {"data": data, "meta": meta or {}}
    if revision is not None:
        body["meta"]["revision"] = revision
    if audit_id is not None:
        body["meta"]["audit_id"] = audit_id
    return JSONResponse(body, status_code=status)


def translate(e: Exception) -> ApiError:
    if isinstance(e, ApiError):
        return e
    if isinstance(e, SearchError):
        return ApiError(e.status, e.code, e.message, e.detail)
    if isinstance(e, SnapshotError):
        return ApiError(e.status, e.code, e.message, e.detail)
    if isinstance(e, FilterError):
        return ApiError(422, "invalid_filter", str(e), {e.field: str(e)})
    if isinstance(e, RevisionConflict):
        return ApiError(409, "revision_conflict", str(e), {"current_revision": e.current})
    if isinstance(e, FileExistsError):
        return ApiError(409, "already_exists", f"{e} already exists")
    if isinstance(e, PermissionError):
        return ApiError(409, "not_permitted", str(e))
    if isinstance(e, KeyError):
        return ApiError(404, "not_found", f"{e.args[0] if e.args else 'object'} not found")
    if isinstance(e, LookupError):
        return ApiError(409, "conflict", str(e))
    if isinstance(e, ValueError):
        msg = str(e)
        field = msg.split(":", 1)[0] if ":" in msg else "body"
        return ApiError(422, "invalid_input", msg, {field: msg})
    raise e


class MessageIn(BaseModel):
    session_id: Optional[str] = None
    text: str = Field(min_length=1, max_length=2000)
    new_task: bool = False
    strategy: Optional[str] = None
    customer_id: Optional[str] = None
    faults: dict[str, bool] = {}
    skip_eligibility_check: bool = False
    latency_scale: Optional[float] = Field(default=None, ge=0, le=50)
    task_id: Optional[str] = Field(default=None, max_length=80)
    expected_revision: Optional[int] = Field(default=None, ge=1)


class ExperimentIn(BaseModel):
    name: Optional[str] = None
    split: str = "holdout"
    baseline: str = "agent:sequential"
    candidate: str = "workflow:recommend_from_catalog@1"
    provider_mode: str = "fixture"
    max_model_calls: int = Field(default=2000, ge=1, le=100000)
    source: Optional[dict[str, Any]] = None


class FamilyIn(BaseModel):
    family_id: str
    name: str = Field(min_length=1, max_length=120)
    objective: str = Field(min_length=1, max_length=2000)
    inclusion: str = ""
    exclusion: str = ""
    completion_criteria: list[str] = []
    starting_conditions: dict[str, str] = {}
    examples: list[str] = []
    rules: dict[str, Any] = {}


class FamilyPatch(BaseModel):
    expected_revision: int
    name: Optional[str] = None
    objective: Optional[str] = None
    inclusion: Optional[str] = None
    exclusion: Optional[str] = None
    completion_criteria: Optional[list[str]] = None
    starting_conditions: Optional[dict[str, str]] = None
    examples: Optional[list[str]] = None
    rules: Optional[dict[str, Any]] = None


class AssignIn(BaseModel):
    task_ids: list[str] = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=500)
    expected_family_version: Optional[int] = None
    preview: bool = False


class EvaluationIn(BaseModel):
    result: str
    reason: Optional[str] = None
    criteria: list[dict[str, Any]]
    evidence: list[str] = []


class SnapshotIn(BaseModel):
    view: str = "runs"
    filters: dict[str, Any] = {}
    pin: bool = False
    ttl_s: Optional[int] = None


class SearchIndexIn(BaseModel):
    backend: str = "lexical"
    max_texts: Optional[int] = Field(default=None, ge=1, le=1_000_000)


class SearchIn(BaseModel):
    q: str
    backend: str = "lexical"
    filters: dict[str, Any] = {}
    limit: int = Field(default=20, ge=1, le=100)


class CompareIn(BaseModel):
    variants: list[str] = Field(min_length=2, max_length=4)
    baseline: Optional[str] = None
    family: Optional[str] = None
    filters: dict[str, Any] = {}


class WorkflowIn(BaseModel):
    template: bool = False
    id: Optional[str] = None
    variant_id: Optional[str] = None
    yaml: Optional[str] = None
    definition: Optional[dict[str, Any]] = None


class WorkflowPatch(BaseModel):
    expected_revision: Optional[int] = None
    yaml: Optional[str] = None
    definition: Optional[dict[str, Any]] = None


class ActivateIn(BaseModel):
    version: int
    percentage: int = Field(default=100, ge=0, le=100)
    experiment_id: Optional[str] = None
    mode: str = "controlled"
    expected_revision: Optional[int] = None


class EvaluateIn(BaseModel):
    version: Optional[int] = None
    split: str = "holdout"
    baseline: str = "agent:sequential"


class PolicyIn(BaseModel):
    policy_id: Optional[str] = None
    rule: dict[str, Any]
    mode: str = "observe"
    scope: dict[str, Any] = {"agents": ["demo-shop-agent"], "fixture_only": True}


class PolicyPatch(BaseModel):
    expected_revision: int
    rule: Optional[dict[str, Any]] = None
    mode: Optional[str] = None
    scope: Optional[dict[str, Any]] = None


class PolicyMode(BaseModel):
    expected_revision: int
    mode: str


class PreviewIn(BaseModel):
    rule: Optional[dict[str, Any]] = None


class SettingsPatch(BaseModel):
    changes: dict[str, Any]
    expected_revisions: dict[str, int] = {}


class JobIn(BaseModel):
    split: str = "holdout"


RUN_FILTERS = ("agent", "deployment", "family", "status", "completeness", "mode", "evaluation",
               "variant", "tool_variant", "q", "since", "until", "fixture", "source",
               "experiment", "task", "session", "include_sandbox", "sort", "order", "cursor",
               "limit", "single_run_tasks", "condition", "snapshot")


def _filters(request: Request) -> dict:
    out = {}
    for k, v in request.query_params.items():
        if k not in RUN_FILTERS and k not in ("view",):
            raise ApiError(422, "invalid_filter", f"unknown filter {k!r}", {k: "unknown filter"})
        if k != "view":
            out[k] = v
    return out


def build_router(svc) -> APIRouter:
    r = APIRouter(prefix="/api/v1")
    an = svc.analytics

    def idem(request: Request, scope: str, fn, payload=None):
        """Run a mutation as one durable logical operation when a key is supplied.

        The (scope, key) reservation commits first; the winner then runs `fn`
        and completes the operation inside the same transaction as the
        mutation and its audit row. Same key + same request replays the
        recorded response (or 202 while it is still running); a different
        request under the key is 409 `idempotency_conflict`."""
        key = request.headers.get("idempotency-key")
        if not key:
            return fn(None)
        try:
            op, won = svc.ops.reserve(scope, key, payload, ref=None)
        except IdempotencyConflict as e:
            raise ApiError(409, "idempotency_conflict", str(e),
                           {"operation_id": e.op["operation_id"]}) from None
        token = svc.ops.claim(op["operation_id"]) if won else None
        if token is None:
            return _op_response(svc.ops.wait(op["operation_id"], 5.0))
        try:
            with svc.catalog.tx() as c:
                resp = fn(key)
                body = json.loads(resp.body.decode())
                body.setdefault("meta", {})["operation_id"] = op["operation_id"]
                svc.ops.complete(op["operation_id"], token, body, resp.status_code, conn=c)
        except Exception as e:  # noqa: BLE001 - recorded, then re-raised for the envelope
            err = translate(e)
            # The mutation, its audit row and the completion share one
            # transaction, which has rolled back: nothing escaped. A server
            # error may therefore run again under the same key
            # (operations.ROLLED_BACK); a 4xx is a deterministic answer and is
            # replayed. Work these handlers start (jobs) is dispatched only
            # after commit.
            svc.ops.fail(op["operation_id"], token,
                         {"code": err.code, "message": err.message, "fields": err.fields},
                         err.status, recovery=ROLLED_BACK if err.status >= 500 else None)
            raise
        return JSONResponse(body, status_code=resp.status_code)

    def _op_response(op: dict):
        if op["state"] == "succeeded":
            body = dict(op["response"] or {})
            body.setdefault("meta", {})["idempotent_replay"] = True
            return JSONResponse(body, status_code=op["http_status"] or 200)
        if op["state"] == "failed" and op["error"]:
            raise ApiError(op["http_status"] or 500, op["error"].get("code") or "failed",
                           op["error"].get("message") or "operation failed",
                           op["error"].get("fields") or {})
        return JSONResponse({"data": op, "meta": {"operation_id": op["operation_id"],
                                                  "poll": op["poll"]}}, status_code=202)

    def rid(request: Request) -> str:
        return request.state.request_id

    @r.get("/operations/{oid}")
    def operation(oid: str):
        op = svc.ops.get(oid)
        if not op:
            raise KeyError(oid)
        return ok(op)

    # -- config & overview -----------------------------------------------------
    @r.get("/config")
    def config(request: Request):
        return ok({"version": svc_version(), "workspace": svc.ws.root,
                   "workspace_kind": svc.ws.marker().get("kind"),
                   "schema_version": svc.catalog.version(), "revision": svc.catalog.revision(),
                   "provider": svc.provider_info(),
                   "demo": svc.demo, "csrf_token": request.app.state.csrf,
                   "retention_profile": svc.catalog.setting("retention.profile"),
                   "otlp_endpoint": str(request.base_url).rstrip("/") + "/v1/traces",
                   "features": {"workflows": True, "policies": True, "experiments": True,
                                "semantic_search": svc.search.backends()["semantic"]["available"],
                                "live_provider": svc.live_provider is not None}})

    @r.get("/overview")
    def overview(request: Request):
        f = _filters(request)
        data, meta = an.overview(f)
        return ok(data, meta)

    @r.get("/opportunities")
    def opportunities(request: Request):
        """Bounded advisory view; no captured prompt or hash leaves the server."""
        extra = set(request.query_params) - {"agent", "since"}
        if extra:
            key = sorted(extra)[0]
            raise ApiError(422, "invalid_filter", f"unknown filter {key!r}",
                           {key: "unknown filter"})
        raw_since = request.query_params.get("since")
        try:
            since = int(raw_since) if raw_since is not None else None
        except ValueError:
            raise ApiError(422, "invalid_filter", "since: integer nanoseconds required") from None
        if since is not None and since < 0:
            raise ApiError(422, "invalid_filter", "since: non-negative nanoseconds required")
        agent = request.query_params.get("agent")
        if agent is not None and len(agent) > 200:
            raise ApiError(422, "invalid_filter", "agent: identifier too long")
        data = opportunity_snapshot(svc, agent=agent,
                                    since_ns=since)
        return ok(data)

    @r.get("/flow-reviews")
    def flow_reviews():
        """Historical offline artifacts; never a lifecycle or promotion surface."""
        return ok(list_flow_reviews(svc.catalog))

    @r.get("/flow-reviews/{review_id}")
    def flow_review(review_id: str):
        return ok(get_flow_review(svc.catalog, review_id))

    @r.get("/agents")
    def agents():
        rows = svc.catalog.q("SELECT agent_id, COUNT(*) n, MAX(start_ns) last FROM runs GROUP BY "
                             "agent_id ORDER BY n DESC")
        return ok([dict(x) for x in rows], an.meta("agent", {}))

    @r.get("/deployments")
    def deployments():
        rows = svc.catalog.q("SELECT agent_id, deployment_id, COUNT(*) n, MAX(start_ns) last FROM "
                             "runs GROUP BY agent_id, deployment_id ORDER BY n DESC")
        return ok([dict(x) for x in rows], an.meta("deployment", {}))

    # -- families -------------------------------------------------------------------
    @r.get("/families")
    def family_list(request: Request):
        rows = an.family_rows(_filters(request))
        q = (request.query_params.get("q") or "").lower()
        if q:
            rows = [x for x in rows if q in (x["name"] + x["objective"]).lower()]
        return ok(rows, an.meta("family", {}, len(rows)))

    @r.post("/families", status_code=201)
    def family_create(body: FamilyIn, request: Request):
        def go(_):
            res = fammod.create(svc.catalog, body.model_dump(), request_id=rid(request))
            return ok(res["family"], status=201, revision=res["family"]["revision"],
                      audit_id=res["audit_id"])
        return idem(request, "families.create", go, body.model_dump())

    @r.get("/families/{fid}")
    def family_get(fid: str, request: Request):
        if fid == "unclassified":
            return ok({"family_id": "unclassified", "name": "Unclassified", "version": None,
                       "objective": "Tasks with no application label, operator assignment or "
                                    "matching deterministic rule.", "completion_criteria": [],
                       "starting_conditions": {}, "examples": [], "versions": []},
                      an.meta("family", {}))
        v = request.query_params.get("version")
        fam = fammod.get(svc.catalog, fid, int(v) if v else None)
        if not fam:
            raise KeyError(fid)
        fam["versions"] = fammod.versions(svc.catalog, fid)
        return ok(fam, an.meta("family", {}), revision=fam["revision"])

    @r.patch("/families/{fid}")
    def family_patch(fid: str, body: FamilyPatch, request: Request):
        ch = {k: v for k, v in body.model_dump().items() if v is not None and
              k != "expected_revision"}
        res = fammod.update(svc.catalog, fid, ch, body.expected_revision, request_id=rid(request))
        return ok(res["family"], revision=res["family"]["revision"], audit_id=res["audit_id"])

    @r.get("/families/{fid}/variants")
    def family_variants(fid: str, request: Request):
        f = _filters(request)
        view = request.query_params.get("view", "execution")
        if view not in ("execution", "tool"):
            raise ApiError(422, "invalid_filter", "view: execution|tool", {"view": "invalid"})
        rows, meta = an.variant_table(fid, f, view)
        return ok(rows, meta)

    @r.get("/families/{fid}/map")
    def family_map(fid: str, request: Request):
        f = _filters(request)
        view = request.query_params.get("view", "execution")
        return ok(an.aggregate_map(fid, f, view), an.meta("transition", f))

    @r.get("/families/{fid}/tasks")
    def family_tasks(fid: str, request: Request):
        outs = an.task_outcomes(None, fid)
        rows = []
        for tid, t in list(outs.items())[:500]:
            tr = svc.catalog.q1("SELECT objective, first_ns, session_id FROM tasks WHERE "
                                "task_id=?", (tid,))
            a = svc.catalog.q1("SELECT method, evidence FROM family_assignments WHERE task_id=? "
                               "AND superseded_by IS NULL", (tid,))
            rows.append({"task_id": tid, "status": t["status"], "outcome": t["result"],
                         "objective": tr["objective"] if tr else None,
                         "first_ns": tr["first_ns"] if tr else None,
                         "session_id": tr["session_id"] if tr else None,
                         "method": a["method"] if a else None,
                         "evidence": loads(a["evidence"], {}) if a else {}})
        rows.sort(key=lambda x: -(x["first_ns"] or 0))
        return ok(rows, an.meta("task", {"family": fid}, len(outs)))

    @r.post("/families/{fid}/assignments")
    def family_assign(fid: str, body: AssignIn, request: Request):
        def go(_):
            res = svc.assign_tasks(fid, body.task_ids, body.reason, body.expected_family_version,
                                   body.preview, request_id=rid(request))
            return ok(res)
        return idem(request, f"assign.{fid}", go, body.model_dump())

    # -- variants & compare ----------------------------------------------------------
    @r.get("/variants/{vid}")
    def variant(vid: str, request: Request):
        d = an.variant_detail(vid, _filters(request))
        if not d:
            raise KeyError(vid)
        return ok(d, an.meta("run", _filters(request), d["member_total"]))

    @r.post("/comparisons")
    def comparisons(body: CompareIn):
        d = an.compare(body.variants, body.baseline, body.family, body.filters)
        sid = body.filters.get("snapshot")
        return ok(d, an.meta("run", {"family": body.family, **body.filters},
                             snapshot=an.snapshots.get(sid) if sid else None))

    # -- content search -------------------------------------------------------------
    @r.get("/search/backends")
    def search_backends():
        return ok(svc.search.backends())

    @r.get("/search/indexes")
    def search_indexes():
        return ok(svc.search.list())

    @r.get("/search/indexes/{iid}")
    def search_index(iid: str):
        return ok(svc.search.get(iid))

    @r.post("/search/indexes", status_code=202)
    def start_search_index(body: SearchIndexIn, request: Request):
        def go(key):
            res = svc.start_search_index(body.backend, {"max_texts": body.max_texts}
                                         if body.max_texts else None, idempotency_key=key)
            return ok(res, status=202, audit_id=res["audit_id"])
        return idem(request, "search.index", go, body.model_dump())

    @r.get("/search")
    def search_get(request: Request):
        qp = dict(request.query_params)
        backend = qp.pop("backend", "lexical")
        if backend != "lexical":
            raise ApiError(405, "explicit_search_required",
                           "semantic search sends the query to the embedding provider; use "
                           "POST /api/v1/search (an explicit action), never a page load")
        q = qp.pop("q", "")
        limit = int(qp.pop("limit", "20") or 20)
        data, meta = svc.search.search(q, "lexical", qp, limit)
        return ok(data, meta)

    @r.post("/search")
    def search_post(body: SearchIn):
        data, meta = svc.search.search(body.q, body.backend, body.filters, body.limit)
        return ok(data, meta)

    # -- snapshots ------------------------------------------------------------------
    @r.post("/snapshots", status_code=201)
    def create_snapshot(body: SnapshotIn, request: Request):
        def go(_key):
            snap = an.snapshots.create(body.view, body.filters, pinned=body.pin,
                                       ttl_s=body.ttl_s, pinned_by="user" if body.pin else None)
            return ok(snap, status=201)
        return idem(request, "snapshot.create", go, body.model_dump())

    @r.get("/snapshots")
    def list_snapshots():
        return ok(an.snapshots.list())

    @r.get("/snapshots/{sid}")
    def get_snapshot(sid: str):
        return ok(an.snapshots.get(sid))

    @r.delete("/snapshots/{sid}")
    def delete_snapshot(sid: str):
        return ok(an.snapshots.delete(sid))

    @r.post("/snapshots/{sid}/pin")
    def pin_snapshot(sid: str):
        return ok(an.snapshots.pin(sid, "user"))

    @r.post("/snapshots/{sid}/unpin")
    def unpin_snapshot(sid: str):
        return ok(an.snapshots.unpin(sid))

    # -- runs / tasks / sessions --------------------------------------------------------
    @r.get("/runs")
    def runs(request: Request):
        data, meta = an.runs(_filters(request))
        return ok(data, meta)

    @r.get("/runs/{run_id}")
    def run(run_id: str, request: Request):
        rev = request.query_params.get("revision")
        sid = request.query_params.get("snapshot")
        if sid:
            d = an.snapshot_run_detail(sid, run_id)
            if not d:
                raise KeyError(run_id)
            return ok(d, an.meta("run", {}, snapshot=an.snapshots.get(sid)))
        d = an.run_detail(run_id, int(rev) if rev and rev.isdigit() else None)
        if not d:
            raise KeyError(run_id)
        return ok(d, an.meta("run", {}))

    @r.get("/runs/{run_id}/graph")
    def run_graph(run_id: str, request: Request):
        rev = request.query_params.get("revision")
        d = an.run_detail(run_id, int(rev) if rev and rev.isdigit() else None)
        if not d:
            raise KeyError(run_id)
        return ok({"run_id": run_id, "revision": d["shown_revision"], "graph": d["graph"]},
                  an.meta("operation", {}))

    @r.get("/runs/{run_id}/spans")
    def run_spans(run_id: str):
        ev = svc.ingestor.events_for_runs([run_id]).get(run_id) or []
        if not ev and not svc.catalog.q1("SELECT 1 FROM runs WHERE run_id=?", (run_id,)):
            raise KeyError(run_id)
        keep = ("event_id", "kind", "name", "trace_id", "span_id", "parent_span_id", "slot",
                "operation_id", "ts_start_ns", "ts_end_ns", "status", "error_category",
                "business_error", "input_tokens", "output_tokens", "usage_source", "batch_key",
                "content_availability", "retention_profile", "schema_version", "adapter",
                "identity_source", "tool_call_id", "model_turn_id", "tool_batch_id")
        return ok([{k: e.get(k) for k in keep} for e in sorted(
            ev, key=lambda e: (e.get("ts_start_ns") or 0))], an.meta("event", {}, len(ev)))

    @r.get("/tasks/{task_id}")
    def task(task_id: str):
        d = an.task_detail(task_id)
        if not d:
            raise KeyError(task_id)
        return ok(d, an.meta("task", {}))

    @r.post("/tasks/{task_id}/evaluations", status_code=201)
    def task_eval(task_id: str, body: EvaluationIn, request: Request):
        def go(_):
            res = svc.human_evaluation(task_id, body.model_dump(), request_id=rid(request))
            return ok(res, status=201, audit_id=res["audit_id"])
        return idem(request, f"eval.{task_id}", go, body.model_dump())

    @r.get("/sessions/{session_id}")
    def session(session_id: str):
        d = an.session_detail(session_id)
        if not d:
            raise KeyError(session_id)
        events = svc.ingestor.events_for_runs([m["run_id"] for m in d["messages"]])
        for m in d["messages"]:
            for e in events.get(m["run_id"], []):
                if e["kind"] == "run" and e.get("content"):
                    c = loads(e["content"], {}) or {}
                    m["prompt"] = c.get("prompt")
        return ok(d, an.meta("session", {}))

    # -- datasets & experiments ------------------------------------------------------------
    @r.get("/datasets")
    def datasets():
        rows = [{"dataset_id": x["dataset_id"], "version": x["version"],
                 "content_hash": x["content_hash"],
                 "scenarios": len(loads(x["manifest"], {}).get("scenarios", [])),
                 "templates": loads(x["manifest"], {}).get("templates", [])}
                for x in svc.catalog.q("SELECT * FROM datasets ORDER BY dataset_id")]
        return ok(rows, an.meta("dataset", {}, len(rows)))

    @r.get("/datasets/{did}")
    def dataset(did: str):
        x = svc.catalog.q1("SELECT * FROM datasets WHERE dataset_id=? ORDER BY version DESC "
                           "LIMIT 1", (did,))
        if not x:
            raise KeyError(did)
        return ok(loads(x["manifest"]), an.meta("scenario", {}))

    @r.get("/experiments")
    def experiments():
        rows = svc.experiments()
        return ok(rows, an.meta("experiment", {}, len(rows)))

    @r.post("/experiments", status_code=202)
    def experiment_create(body: ExperimentIn, request: Request):
        def go(key):
            res = svc.create_experiment(body.model_dump(), idempotency_key=key)
            return ok(res, status=202, audit_id=res["audit_id"])
        return idem(request, "experiments.create", go, body.model_dump())

    @r.get("/experiments/{eid}")
    def experiment(eid: str):
        d = svc.experiment(eid)
        if not d:
            raise KeyError(eid)
        if not d["report"] and d["status"] in ("running", "pending", "failed", "cancelled"):
            d["partial_report"] = svc.experiment_report(eid)
        return ok(d, an.meta("experiment", {}))

    @r.get("/experiments/{eid}/report")
    def experiment_report(eid: str, format: str = Query("json")):
        d = svc.experiment(eid)
        if not d:
            raise KeyError(eid)
        rep = d["report"] or svc.experiment_report(eid)
        if format == "md":
            return Response(report_markdown(rep), media_type="text/markdown",
                            headers={"Content-Disposition":
                                     f'attachment; filename="{eid}-report.md"'})
        return Response(json.dumps(rep, indent=2, default=str), media_type="application/json",
                        headers={"Content-Disposition":
                                 f'attachment; filename="{eid}-report.json"'})

    @r.post("/experiments/{eid}/cancel", status_code=202)
    def experiment_cancel(eid: str):
        d = svc.experiment(eid)
        if not d:
            raise KeyError(eid)
        job = svc.jobs.cancel(d["job"]["job_id"]) if d.get("job") else None
        return ok({"experiment_id": eid, "job": job,
                   "note": "cancellation is cooperative; a dispatched case completes and is "
                           "recorded"}, status=202)

    # -- workflows ---------------------------------------------------------------------
    @r.get("/workflows")
    def workflows():
        rows = svc.workflows()
        return ok(rows, an.meta("workflow", {}, len(rows)))

    @r.post("/workflows", status_code=201)
    def workflow_create(body: WorkflowIn, request: Request):
        def go(_):
            w = svc.create_workflow(body.model_dump())
            return ok(w, status=201, revision=w["revision"])
        return idem(request, "workflows.create", go, body.model_dump())

    @r.get("/workflows/{wid}")
    def workflow(wid: str, request: Request):
        vs = svc.workflow_versions(wid)
        if not vs:
            raise KeyError(wid)
        v = request.query_params.get("version")
        cur = next((x for x in vs if str(x["version"]) == v), vs[0]) if v else vs[0]
        cur["versions"] = [{"version": x["version"], "status": x["status"],
                            "content_hash": x["content_hash"], "created_ns": x["created_ns"],
                            "valid": (x["validation"] or {}).get("valid")} for x in vs]
        for a in cur["activations"]:
            a["counts"] = svc.activation_counts(a["activation_id"])
        cur["tools"] = svc.registry.public()
        cur["audit"] = [dict(a) for a in svc.catalog.q(
            "SELECT * FROM audit WHERE (entity_type='workflow' AND entity_id LIKE ?) OR "
            "(entity_type='activation' AND entity_id IN (SELECT activation_id FROM activations "
            "WHERE workflow_id=?)) ORDER BY created_ns DESC LIMIT 100", (f"{wid}@%", wid))]
        return ok(cur, an.meta("workflow", {}), revision=cur["revision"])

    @r.get("/workflow-capabilities")
    def workflow_capabilities():
        return ok(wfmod.descriptor(svc.registry))

    @r.post("/workflows/check")
    def workflow_check(body: WorkflowPatch):
        """Unsaved draft check: parse YAML or a definition, validate statically and
        list available references per node. Persists nothing."""
        try:
            defn = wfmod.parse(body.yaml if body.yaml is not None else (body.definition or {}))
        except ValueError as e:
            raise ApiError(422, "invalid_yaml", str(e), {"yaml": str(e)}) from None
        res = wfmod.validate(defn, svc.registry)
        return ok({"definition": defn, "yaml": wfmod.to_yaml(defn),
                   "content_hash": wfmod.content_hash(defn), "validation": res,
                   "references": wfmod.available_refs(defn),
                   "saved": False})

    @r.post("/workflows/check/impact")
    def workflow_impact(body: dict):
        return ok(wfmod.impact(body.get("definition") or {}, str(body.get("node") or "")))

    @r.patch("/workflows/{wid}")
    def workflow_patch(wid: str, body: WorkflowPatch, request: Request):
        def go(_):
            w = svc.update_workflow(wid, body.model_dump(), body.expected_revision,
                                    request_id=rid(request))
            return ok(w, revision=w["revision"], audit_id=w.get("audit_id"))
        return idem(request, f"wf.save.{wid}", go, body.model_dump())

    @r.post("/workflows/{wid}/validate")
    def workflow_validate(wid: str, request: Request, version: Optional[int] = None):
        res = svc.validate_workflow(wid, version)
        return ok(res, audit_id=res["audit_id"])

    @r.post("/workflows/{wid}/evaluate", status_code=202)
    def workflow_evaluate(wid: str, body: EvaluateIn, request: Request):
        def go(key):
            res = svc.evaluate_workflow(wid, body.model_dump(), idempotency_key=key)
            return ok(res, status=202, audit_id=res["audit_id"])
        return idem(request, f"wf.eval.{wid}", go, body.model_dump())

    @r.get("/workflows/{wid}/activation-review")
    def workflow_review(wid: str, version: int):
        return ok(svc.activation_review(wid, version))

    @r.post("/workflows/{wid}/activate")
    def workflow_activate(wid: str, body: ActivateIn, request: Request):
        def go(_):
            res = svc.activate(wid, body.model_dump(), request_id=rid(request))
            return ok(res, audit_id=res["audit_id"])
        return idem(request, f"wf.activate.{wid}", go, body.model_dump())

    @r.post("/workflows/{wid}/pause")
    def workflow_pause(wid: str, request: Request):
        res = svc.pause(wid, request_id=rid(request))
        return ok(res, audit_id=res["audit_id"])

    @r.post("/workflows/{wid}/rollback")
    def workflow_rollback(wid: str, request: Request):
        def go(_):
            res = svc.rollback(wid, request_id=rid(request))
            return ok(res, audit_id=res["audit_id"])
        return idem(request, f"wf.rollback.{wid}", go, {})

    # -- policies ----------------------------------------------------------------------
    @r.get("/policies")
    def policies():
        rows = svc.policies()
        return ok(rows, an.meta("policy", {}, len(rows)))

    @r.post("/policies", status_code=201)
    def policy_create(body: PolicyIn, request: Request):
        def go(_):
            p = svc.create_policy(body.model_dump(), request_id=rid(request))
            return ok(p, status=201, revision=p["revision"], audit_id=p["audit_id"])
        return idem(request, "policies.create", go, body.model_dump())

    @r.get("/policies/{pid}")
    def policy(pid: str):
        p = svc.policy(pid)
        if not p:
            raise KeyError(pid)
        return ok(p, revision=p["revision"])

    @r.patch("/policies/{pid}")
    def policy_patch(pid: str, body: PolicyPatch, request: Request):
        p = svc.update_policy(pid, {k: v for k, v in body.model_dump().items()
                                    if v is not None and k != "expected_revision"},
                              body.expected_revision, request_id=rid(request))
        return ok(p, revision=p["revision"], audit_id=p["audit_id"])

    @r.post("/policies/{pid}/mode")
    def policy_mode(pid: str, body: PolicyMode, request: Request):
        p = svc.update_policy(pid, {"mode": body.mode}, body.expected_revision,
                              request_id=rid(request))
        return ok(p, revision=p["revision"], audit_id=p["audit_id"])

    @r.post("/policies/{pid}/preview")
    def policy_preview(pid: str, body: PreviewIn):
        return ok(svc.preview_policy(None if body.rule else pid, body.rule),
                  an.meta("tool_call", {}))

    @r.get("/gate-decisions")
    def gate_decisions(limit: int = Query(100, ge=1, le=200), run_id: Optional[str] = None):
        if run_id:
            rows = svc.catalog.q("SELECT * FROM gate_decisions WHERE run_id=? ORDER BY "
                                 "created_ns DESC LIMIT ?", (run_id, limit))
        else:
            rows = svc.catalog.q("SELECT * FROM gate_decisions ORDER BY created_ns DESC LIMIT ?",
                                 (limit,))
        return ok(svc.decision_views(rows), an.meta("decision", {}, len(rows)))

    @r.get("/audit")
    def audit(limit: int = Query(100, ge=1, le=200), entity_type: Optional[str] = None,
              entity_id: Optional[str] = None):
        w, p = [], []
        if entity_type:
            w.append("entity_type=?")
            p.append(entity_type)
        if entity_id:
            w.append("entity_id=?")
            p.append(entity_id)
        rows = svc.catalog.q("SELECT * FROM audit" + (" WHERE " + " AND ".join(w) if w else "") +
                             " ORDER BY created_ns DESC LIMIT ?", p + [limit])
        return ok([dict(x) for x in rows], an.meta("audit", {}, len(rows)))

    # -- jobs ------------------------------------------------------------------------
    @r.get("/jobs")
    def jobs(kind: Optional[str] = None):
        rows = svc.jobs.list(kind=kind)
        return ok(rows, an.meta("job", {}, len(rows)))

    @r.get("/jobs/{jid}")
    def job(jid: str):
        j = svc.jobs.get(jid)
        if not j:
            raise KeyError(jid)
        return ok(j)

    @r.post("/jobs/{jid}/cancel", status_code=202)
    def job_cancel(jid: str):
        return ok(svc.jobs.cancel(jid), status=202)

    @r.post("/demo/benchmark", status_code=202)
    def demo_benchmark(body: JobIn, request: Request):
        if body.split not in ("development", "holdout"):
            raise ValueError("split: development|holdout")

        def go(key):
            job, created = svc.jobs.create("benchmark", {"split": body.split},
                                           idempotency_key=key)
            return ok(job, status=202)
        return idem(request, "demo.benchmark", go, body.model_dump())

    @r.get("/tools")
    def tools():
        rows = svc.registry.public()
        return ok(rows, {**an.meta("tool", {}, len(rows)), "registry_version": svc.registry.version})

    # -- playground ----------------------------------------------------------------------
    @r.post("/playground/sessions", status_code=201)
    def pg_session():
        return ok(svc.new_session(), status=201)

    @r.post("/playground/messages")
    def pg_message(body: MessageIn, request: Request):
        opts = {"new_task": body.new_task, "strategy": body.strategy,
                "customer_id": body.customer_id, "faults": body.faults,
                "skip_eligibility_check": body.skip_eligibility_check}
        if body.task_id:
            opts["task_id"] = body.task_id
        if body.expected_revision is not None:
            opts["expected_revision"] = body.expected_revision
        if body.latency_scale is not None:
            opts["latency_scale"] = body.latency_scale
        try:
            wait_s = min(60.0, max(0.0, float(request.query_params.get("wait", 20))))
        except ValueError:
            raise ApiError(422, "invalid_parameter", "wait must be a number of seconds",
                           {"wait": "not a number"}) from None
        try:
            res = svc.send_message(body.session_id, body.text, opts,
                                   idempotency_key=request.headers.get("idempotency-key"),
                                   wait_s=wait_s)
        except IdempotencyConflict as e:
            raise ApiError(409, "idempotency_conflict", str(e),
                           {"operation_id": e.op["operation_id"]}) from None
        return ok(res, status=200 if res["status"] != "running" else 202)

    @r.get("/playground/runs/{run_id}")
    def pg_run(run_id: str):
        live = svc.catalog.q1("SELECT * FROM live_runs WHERE run_id=?", (run_id,))
        run = svc.catalog.q1("SELECT run_id, status FROM runs WHERE run_id=?", (run_id,))
        if not live and not run:
            raise KeyError(run_id)
        op = svc.ops.by_ref(run_id)
        return ok({"run_id": run_id, "live_status": live["status"] if live else None,
                   "persisted_status": run["status"] if run else None,
                   "operation": op and {k: op[k] for k in ("operation_id", "state", "recovery",
                                                           "poll")},
                   "response": op["response"] if op and op["state"] == "succeeded" else None})

    @r.post("/playground/runs/{run_id}/cancel", status_code=202)
    def pg_cancel(run_id: str):
        return ok(svc.cancel_run(run_id), status=202)

    @r.get("/playground/catalog")
    def pg_catalog():
        w = svc.world
        prods = [dict(x) for x in w.conn().execute("SELECT id, name, category, price, in_stock "
                                                   "FROM products ORDER BY category, price")]
        return ok({"catalog_version": w.catalog_version(), "categories": w.categories(),
                   "products": prods, "customers": [x[0] for x in w.conn().execute(
                       "SELECT customer_id FROM customers")],
                   "strategies": list(__import__("aelio.demo.agent", fromlist=["x"]).STRATEGIES),
                   "faults": ["search_transient", "schema_change", "stale_prices",
                              "crash_after_refund_write"],
                   "note": "synthetic fixture world"})

    # -- connections / imports / settings ------------------------------------------------------
    @r.get("/connections")
    def connections():
        return ok(svc.connections())

    @r.post("/connections/test")
    def connection_test():
        return ok(svc.connection_test())

    @r.post("/connections/token")
    def connection_token(request: Request, rotate: bool = False):
        return ok({"token": svc.intake_token(rotate, request_id=rid(request)),
                   "rotated": rotate})

    @r.post("/imports", status_code=202)
    async def imports(request: Request, file: UploadFile = File(...)):
        body = await file.read(16 * 1024 * 1024 + 1)
        key = request.headers.get("idempotency-key")
        res = await asyncio.to_thread(svc.import_otlp, file.filename or "upload.json", body, key)
        return ok(res, status=202)

    @r.get("/settings")
    def settings():
        return ok(svc.settings())

    @r.patch("/settings")
    def settings_patch(body: SettingsPatch, request: Request):
        return ok(svc.patch_settings(body.changes, body.expected_revisions,
                                     request_id=rid(request)))

    @r.post("/maintenance/reindex", status_code=202)
    def reindex(request: Request):
        def go(key):
            job, _ = svc.jobs.create("reindex", {}, idempotency_key=key)
            return ok(job, status=202)
        return idem(request, "maintenance.reindex", go, {})

    @r.get("/diagnostics")
    def diagnostics():
        return ok(svc.diagnostics())

    @r.get("/exports")
    def exports(request: Request, format: str = Query("json")):
        f = {k: v for k, v in request.query_params.items() if k in RUN_FILTERS and
             k not in ("cursor", "limit")}
        rows = svc.export_runs(f, limit=1000)
        if format == "csv":
            import csv
            import io
            buf = io.StringIO()
            cols = ["run_id", "task_id", "family_id", "status", "evaluation", "model_calls",
                    "tool_attempts", "completeness", "exec_variant", "mode", "start_ns"]
            w = csv.writer(buf)
            w.writerow(cols + ["tokens", "tokens_status", "cost_usd", "cost_status",
                               "latency_ms"])
            for x in rows:
                w.writerow([_csv_safe(x.get(c)) for c in cols] +
                           [x["tokens"]["value"], x["tokens"]["status"], x["cost"]["value"],
                            x["cost"]["status"], x["latency"]["value"]])
            name = f"aelio-runs-{f['snapshot']}.csv" if f.get("snapshot") else "aelio-runs.csv"
            return Response(buf.getvalue(), media_type="text/csv", headers={
                "Content-Disposition": f'attachment; filename="{name}"'})
        sid = f.get("snapshot")
        return Response(json.dumps({"data": rows, "meta": an.meta("run", f, len(rows), None, [
            "redacted export: no message text or tool payloads"],
            snapshot=an.snapshots.get(sid) if sid else None)}, default=str),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="aelio-runs.json"'})

    # -- events (SSE + polling) ------------------------------------------------------------
    @r.get("/events")
    async def events(request: Request, cursor: Optional[int] = None):
        last = request.headers.get("last-event-id")
        if last and last.isdigit():
            cursor = int(last)
        if cursor is None:
            cursor = svc.bus.seq

        async def gen():
            nonlocal cursor
            yield f"retry: 3000\nevent: hello\ndata: {json.dumps({'revision': svc.catalog.revision(), 'cursor': svc.bus.seq})}\n\n"
            idle = 0
            while True:
                if await request.is_disconnected():
                    break
                evs, expired = svc.bus.since(cursor)
                if expired:
                    yield f"event: reset\ndata: {json.dumps({'reason': 'cursor expired; refetch'})}\n\n"
                    cursor = svc.bus.seq
                    continue
                for e in evs[-50:]:
                    cursor = e["id"]
                    payload = {k: v for k, v in e.items() if k in (
                        "type", "runs", "tasks", "revision", "job_id", "status", "done",
                        "total", "activation_id", "policy_id")}
                    if "runs" in payload:
                        payload["runs"] = payload["runs"][:20]
                    yield f"id: {e['id']}\nevent: {e['type']}\ndata: {json.dumps(payload)}\n\n"
                if not evs:
                    idle += 1
                    if idle % 15 == 0:
                        yield ": keepalive\n\n"
                    await asyncio.to_thread(svc.bus.wait, cursor, 1.0)
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no"})

    @r.get("/events/poll")
    def events_poll(cursor: Optional[int] = None):
        evs, expired = svc.bus.since(svc.bus.seq if cursor is None else cursor)
        return ok({"events": [{k: v for k, v in e.items() if k in (
            "id", "type", "runs", "tasks", "revision", "job_id", "status", "done", "total")}
            for e in evs[-100:]], "cursor": svc.bus.seq, "expired": expired,
            "revision": svc.catalog.revision()})

    return r


def _csv_safe(v):
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v
    return v


def report_markdown(rep: dict) -> str:
    g = rep["quality_gate"]
    lines = [f"# Experiment {rep['experiment_id']}", "",
             f"> {rep['evidence_label']}", "",
             f"- Dataset: {rep['dataset']} (hash {rep['dataset_hash']}), split **{rep['split']}**",
             f"- Baseline: `{rep['baseline']}`  Candidate: `{rep['candidate']}`",
             f"- Evaluator: {rep['evaluator']}; pricing: {rep['pricing']}", "",
             f"## Quality gate: {'PASSED' if g['passed'] else 'NOT PASSED'}", ""]
    for r in g["reasons"]:
        lines.append(f"- {r}")
    lines += ["", "## Totals (per task, all runs incl. routing and fallback)", "",
              "| arm | tasks | pass | fail | other | critical | model calls | tool attempts | "
              "tokens (fixture) |", "|---|---|---|---|---|---|---|---|---|"]
    for a, t in rep["totals"].items():
        lines.append(f"| {a} | {t['tasks']} | {t['pass']} | {t['fail']} | {t['other']} | "
                     f"{t['critical']} | {t['model_calls']} | {t['tool_attempts']} | "
                     f"{t['tokens']} |")
    lines += ["", "## Paired scenarios", "",
              "| scenario | type | baseline | candidate | Δ model calls | candidate route |",
              "|---|---|---|---|---|---|"]
    for c in rep["cases"]:
        b, k = c.get("baseline") or {}, c.get("candidate") or {}
        lines.append(f"| {c['scenario_id']} | {c['type']} | {b.get('result')} | "
                     f"{k.get('result')} | {c.get('delta_model_calls')} | "
                     f"{','.join(x or '' for x in (k.get('routed') or []))} |")
    return "\n".join(lines) + "\n"


def svc_version() -> str:
    from .. import __version__
    return __version__
