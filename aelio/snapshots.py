"""Materialized analytics snapshots.

A snapshot copies, inside one write transaction, everything a supported view
needs: the ordered member run rows (with their revision and frozen family,
evaluation, usage and cost fields), the associated task outcomes and the
variant records. Reads with a snapshot never touch mutable current rows, so
new ingest, reassignment, re-evaluation or pricing changes cannot alter an old
view. Content bodies are not copied: drilldowns read the current retained
content and its availability, so deletion and retention still apply.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets

from .catalog import dumps, loads, now_ns

VIEWS = ("runs", "variants", "compare")
PAGING = ("cursor", "limit", "snapshot", "view")
DEFAULT_TTL_S = 7 * 86400
MAX_TTL_S = 90 * 86400
MAX_UNPINNED = 200
MAX_ROWS = 100_000
_ID = re.compile(r"^snp_[0-9a-f]{20}$")
# content-bearing columns never copied into a snapshot
_EXCLUDED = ("search_text", "result")


class SnapshotError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail or {}


# the keys each view actually filters on; anything else cannot change the result
VIEW_KEYS = {
    "variants": ("family", "agent", "deployment", "since", "until", "condition", "mode",
                 "fixture", "single_run_tasks", "completeness", "include_sandbox",
                 "experiment"),
    "compare": ("family", "agent", "deployment", "since", "until", "condition",
                "single_run_tasks", "include_sandbox"),
}


def normalize(view: str, filters: dict) -> dict:
    keys = VIEW_KEYS.get(view)
    nf = {k: v for k, v in sorted((filters or {}).items())
          if k not in PAGING and v not in (None, "", []) and (keys is None or k in keys)}
    if view == "runs":
        nf.setdefault("sort", "start")
        nf.setdefault("order", "desc")
    return {k: (str(v) if not isinstance(v, (bool, int, float)) else v) for k, v in nf.items()}


def scope_hash(view: str, nf: dict) -> str:
    return hashlib.sha256(json.dumps([view, nf], sort_keys=True).encode()).hexdigest()[:16]


class Snapshots:
    def __init__(self, catalog, analytics):
        self.catalog = catalog
        self.an = analytics

    # -- settings ---------------------------------------------------------------------
    def _ttl_default(self) -> int:
        return int(self.catalog.setting("snapshots.ttl_s", DEFAULT_TTL_S) or DEFAULT_TTL_S)

    def _max_rows(self) -> int:
        return int(self.catalog.setting("snapshots.max_rows", MAX_ROWS) or MAX_ROWS)

    # -- capture ----------------------------------------------------------------------
    def _select(self, view: str, nf: dict) -> list:
        an = self.an
        if view == "runs":
            where, params = an.run_where(nf)
            expr, order = an.sort_expr(nf)
            fill = "-1e18" if order == "desc" else "1e18"
            from .analytics import RUN_SELECT
            return self.catalog.q(f"{RUN_SELECT} WHERE {where} ORDER BY COALESCE({expr}, "
                                  f"{fill}) {order}, r.run_id {order}", params)
        if view == "variants":
            if not nf.get("family"):
                raise SnapshotError(422, "invalid_snapshot", "variants view needs a family")
            rest = {k: v for k, v in nf.items() if k != "family"}
            return sorted(an.cohort_runs(nf["family"], rest), key=lambda r: r["run_id"])
        where, params = an.run_where(an.compare_filters(nf, nf.get("family")))
        from .analytics import RUN_SELECT
        return self.catalog.q(f"{RUN_SELECT} WHERE {where} ORDER BY r.run_id", params)

    def create(self, view: str, filters: dict, pinned: bool = False,
               ttl_s: int | None = None, pinned_by: str | None = None) -> dict:
        if view not in VIEWS:
            raise SnapshotError(422, "invalid_snapshot", f"view must be one of {VIEWS}")
        if ttl_s is not None and not (isinstance(ttl_s, int) and 60 <= ttl_s <= MAX_TTL_S):
            raise SnapshotError(422, "invalid_snapshot", f"ttl_s must be 60..{MAX_TTL_S}")
        nf = normalize(view, filters)
        self.an.run_where({k: v for k, v in nf.items()})   # validates every filter
        sid = "snp_" + secrets.token_hex(10)
        now = now_ns()
        expires = None if pinned else now + (ttl_s or self._ttl_default()) * 10**9
        from .analytics import EVALUATOR, PRICING
        contracts = {"pricing": PRICING, "evaluator": EVALUATOR, "row_projection": 1}
        self.gc()
        with self.catalog.tx() as c:
            # BEGIN IMMEDIATE: no writer can commit between the reads below, and the
            # manifest and its rows publish together or not at all
            rows = self._select(view, nf)
            if len(rows) > self._max_rows():
                raise SnapshotError(413, "snapshot_too_large",
                                    f"{len(rows)} runs exceed the snapshot limit "
                                    f"{self._max_rows()}; narrow the filters")
            raw = [{k: r[k] for k in r.keys() if k not in _EXCLUDED} for r in rows]
            rev = c.execute("SELECT MAX(revision) FROM revisions").fetchone()[0] or 0
            c.execute("INSERT INTO snapshots(snapshot_id, view, filters, filter_hash, contracts,"
                      " catalog_revision, member_count, status, pinned, pinned_by, created_ns, "
                      "expires_ns) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (sid, view, dumps(nf), scope_hash(view, nf), dumps(contracts), rev,
                       0, "published", 1 if pinned else 0, pinned_by, now, expires))
            c.executemany("INSERT INTO snapshot_rows(snapshot_id, seq, run_id, run_revision, "
                          "row) VALUES (?,?,?,?,?)",
                          [(sid, i, d["run_id"], d.get("revision"), dumps(d))
                           for i, d in enumerate(raw)])
            tasks = {d["task_id"] for d in raw if d.get("task_id")}
            outs = self.an.task_outcomes(tasks, None, include_sandbox=True) if tasks else {}
            c.executemany("INSERT INTO snapshot_tasks(snapshot_id, task_id, outcome) "
                          "VALUES (?,?,?)", [(sid, t, dumps(o)) for t, o in outs.items()])
            vids = {d[k] for d in raw for k in ("exec_variant", "tool_variant") if d.get(k)}
            vrows = []
            for vid in sorted(vids):
                v = c.execute("SELECT * FROM variants WHERE variant_id=?", (vid,)).fetchone()
                if v:
                    vrows.append((sid, vid, dumps(dict(v))))
            c.executemany("INSERT INTO snapshot_variants(snapshot_id, variant_id, info) "
                          "VALUES (?,?,?)", vrows)
            c.execute("UPDATE snapshots SET member_count=? WHERE snapshot_id=?", (len(raw), sid))
        return self.get(sid)

    # -- lookup -----------------------------------------------------------------------
    @staticmethod
    def _manifest(r) -> dict:
        return {"snapshot_id": r["snapshot_id"], "view": r["view"],
                "filters": loads(r["filters"], {}), "filter_hash": r["filter_hash"],
                "contracts": loads(r["contracts"], {}),
                "catalog_revision": r["catalog_revision"], "member_count": r["member_count"],
                "status": r["status"], "pinned": bool(r["pinned"]), "pinned_by": r["pinned_by"],
                "created_ns": r["created_ns"], "expires_ns": r["expires_ns"],
                "removed_reason": r["removed_reason"]}

    def get(self, sid: str) -> dict:
        if not isinstance(sid, str) or not _ID.match(sid):
            raise SnapshotError(400, "invalid_snapshot",
                                f"{sid!r} is not a snapshot id; create one with "
                                "POST /api/v1/snapshots (a catalog revision is not a snapshot)")
        r = self.catalog.q1("SELECT * FROM snapshots WHERE snapshot_id=?", (sid,))
        if not r:
            raise SnapshotError(404, "snapshot_not_found", f"snapshot {sid} does not exist")
        m = self._manifest(r)
        if m["status"] == "published" and m["expires_ns"] and m["expires_ns"] <= now_ns():
            self.gc()
            m["status"], m["removed_reason"] = "expired", "ttl"
        if m["status"] != "published":
            raise SnapshotError(410, "snapshot_gone",
                                f"snapshot {sid} is {m['status']} ({m['removed_reason']}); "
                                "create a new snapshot to see current data",
                                {"status": m["status"], "reason": m["removed_reason"]})
        m["current_revision"] = self.catalog.revision()
        m["new_data_available"] = m["current_revision"] > m["catalog_revision"]
        return m

    def require(self, sid: str, view: str, filters: dict) -> dict:
        m = self.get(sid)
        nf = normalize(view, filters)
        if m["view"] != view or m["filter_hash"] != scope_hash(view, nf):
            raise SnapshotError(409, "snapshot_scope_mismatch",
                                f"snapshot {sid} was captured for view {m['view']!r} with "
                                f"filters {m['filters']}; this request asks for {view!r} with "
                                f"{nf}. Create a new snapshot for a different scope.",
                                {"snapshot_filters": m["filters"], "requested": nf})
        return m

    def page(self, sid: str, after_seq: int, limit: int) -> list[tuple[int, dict]]:
        return [(r["seq"], loads(r["row"])) for r in self.catalog.q(
            "SELECT seq, row FROM snapshot_rows WHERE snapshot_id=? AND seq>? ORDER BY seq "
            "LIMIT ?", (sid, after_seq, limit))]

    def rows(self, sid: str) -> list[dict]:
        return [loads(r["row"]) for r in self.catalog.q(
            "SELECT row FROM snapshot_rows WHERE snapshot_id=? ORDER BY seq", (sid,))]

    def row(self, sid: str, run_id: str) -> dict | None:
        r = self.catalog.q1("SELECT row FROM snapshot_rows WHERE snapshot_id=? AND run_id=?",
                            (sid, run_id))
        return loads(r["row"]) if r else None

    def outcomes(self, sid: str) -> dict:
        return {r["task_id"]: loads(r["outcome"]) for r in self.catalog.q(
            "SELECT task_id, outcome FROM snapshot_tasks WHERE snapshot_id=?", (sid,))}

    def variants(self, sid: str) -> dict:
        return {r["variant_id"]: loads(r["info"]) for r in self.catalog.q(
            "SELECT variant_id, info FROM snapshot_variants WHERE snapshot_id=?", (sid,))}

    def list(self) -> list[dict]:
        return [self._manifest(r) for r in self.catalog.q(
            "SELECT * FROM snapshots ORDER BY created_ns DESC LIMIT 200")]

    # -- lifecycle --------------------------------------------------------------------
    def _remove(self, c, sid: str, status: str, reason: str) -> None:
        for t in ("snapshot_rows", "snapshot_tasks", "snapshot_variants"):
            c.execute(f"DELETE FROM {t} WHERE snapshot_id=?", (sid,))
        c.execute("UPDATE snapshots SET status=?, removed_ns=?, removed_reason=? WHERE "
                  "snapshot_id=?", (status, now_ns(), reason, sid))

    def delete(self, sid: str, reason: str = "deleted by user") -> dict:
        m = self.get(sid)
        if m["pinned"]:
            raise SnapshotError(409, "snapshot_pinned",
                                f"snapshot {sid} is pinned by {m['pinned_by']}; unpin first")
        with self.catalog.tx() as c:
            self._remove(c, sid, "deleted", reason)
        return {**m, "status": "deleted", "removed_reason": reason}

    def pin(self, sid: str, by: str) -> dict:
        self.get(sid)
        with self.catalog.tx() as c:
            c.execute("UPDATE snapshots SET pinned=1, pinned_by=?, expires_ns=NULL WHERE "
                      "snapshot_id=?", (by, sid))
        return self.get(sid)

    def unpin(self, sid: str) -> dict:
        self.get(sid)
        with self.catalog.tx() as c:
            c.execute("UPDATE snapshots SET pinned=0, pinned_by=NULL, expires_ns=? WHERE "
                      "snapshot_id=?", (now_ns() + self._ttl_default() * 10**9, sid))
        return self.get(sid)

    def gc(self, now: int | None = None) -> dict:
        """Expire unpinned snapshots past their TTL, then trim to the unpinned cap."""
        now = now or now_ns()
        out = {"expired": 0, "capacity": 0}
        with self.catalog.tx() as c:
            for r in c.execute("SELECT snapshot_id FROM snapshots WHERE status='published' AND "
                               "pinned=0 AND expires_ns IS NOT NULL AND expires_ns<=?",
                               (now,)).fetchall():
                self._remove(c, r["snapshot_id"], "expired", "ttl")
                out["expired"] += 1
            cap = int(self.catalog.setting("snapshots.max_unpinned", MAX_UNPINNED)
                      or MAX_UNPINNED)
            extra = c.execute("SELECT snapshot_id FROM snapshots WHERE status='published' AND "
                              "pinned=0 ORDER BY created_ns DESC LIMIT -1 OFFSET ?",
                              (cap,)).fetchall()
            for r in extra:
                self._remove(c, r["snapshot_id"], "expired", "capacity")
                out["capacity"] += 1
        return out
