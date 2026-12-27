"""Crash-safe OTLP ingestion into a workspace.

Sequence for one batch (single writer):

  1. decode + validate (4xx on bad input, 413 on oversize, 503 when saturated)
  2. redact with the workspace retention profile — nothing unredacted is written
  3. batch_key = sha256(source, signal, canonical redacted body)
  4. spool/<batch_key>.json written to a temp file, fsynced, atomically renamed
  5. batch row `accepted` committed  -> the request may now be acknowledged
  6. normalise -> staging/<batch_key>.parquet.tmp, fsync, rename into parts/
  7. one transaction: part row, event_index upserts (dedup/revision), batch
     `committed`, data revision bumped with the affected run ids
  8. assembly callback rebuilds affected runs (derived; safe to repeat)

`recover()` reconciles every intermediate state after a crash: a batch left
`accepted`/`processing` is reprocessed from its spool file; an uncatalogued
part is discarded and regenerated deterministically; a committed batch is
never published twice because event ids and batch keys are unique.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from functools import lru_cache

import pyarrow as pa
import pyarrow.parquet as pq

from .canonical import COLUMNS, COLUMN_NAMES, PayloadError, decode, normalize, redact_doc
from .catalog import Workspace, dumps, new_id, now_ns

MAX_BODY = 8 * 1024 * 1024
MAX_INFLIGHT = 8

_PA_TYPES = {"string": pa.string(), "int32": pa.int32(), "int64": pa.int64(),
             "bool": pa.bool_()}
ARROW_SCHEMA = pa.schema([(n, _PA_TYPES[t]) for n, t in COLUMNS])


class PayloadTooLarge(Exception):
    pass


class Overloaded(Exception):
    pass


class SimulatedCrash(Exception):
    """Raised by crash-injection points in tests; models a process death."""


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def durable_write(path: str, data: bytes, crash=None) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if crash:
        crash("spool_before_rename")
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


@lru_cache(maxsize=256)
def _read_part(path: str, mtime_ns: int) -> pa.Table:
    return pq.read_table(path)


def read_part(path: str) -> pa.Table:
    return _read_part(path, os.stat(path).st_mtime_ns)


class Ingestor:
    def __init__(self, ws: Workspace, on_commit=None, max_body: int = MAX_BODY,
                 max_inflight: int = MAX_INFLIGHT):
        self.ws = ws
        self.on_commit = on_commit
        self.max_body = max_body
        self.crash_at: str | None = None
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(max_inflight)
        self.max_inflight = max_inflight
        self.inflight = 0
        self.rejected_overload = 0
        self.failed_batches = 0

    # -- crash injection ---------------------------------------------------
    def _crash(self, point: str) -> None:
        if self.crash_at == point:
            self.crash_at = None
            raise SimulatedCrash(point)

    # -- sources -----------------------------------------------------------
    def ensure_source(self, kind: str, name: str, namespace: str,
                      capabilities: dict | None = None) -> str:
        cat = self.ws.catalog
        row = cat.q1("SELECT source_id FROM sources WHERE namespace=?", (namespace,))
        if row:
            return row["source_id"]
        sid = new_id("src")
        with cat.tx() as c:
            c.execute("INSERT OR IGNORE INTO sources(source_id, kind, name, namespace, "
                      "created_ns, capabilities) VALUES (?,?,?,?,?,?)",
                      (sid, kind, name, namespace, now_ns(), dumps(capabilities or {})))
        row = cat.q1("SELECT source_id FROM sources WHERE namespace=?", (namespace,))
        return row["source_id"]

    def profile(self) -> str:
        return self.ws.catalog.setting("retention.profile", "redacted")

    def allowlist(self):
        from .canonical import DEFAULT_ARGUMENT_ALLOWLIST
        return tuple(self.ws.catalog.setting("retention.argument_allowlist",
                                             list(DEFAULT_ARGUMENT_ALLOWLIST)))

    # -- accept --------------------------------------------------------------
    def accept(self, body: bytes, content_type: str = "application/json",
               signal: str = "traces", source_id: str | None = None,
               profile: str | None = None) -> dict:
        if len(body) > self.max_body:
            raise PayloadTooLarge(f"body is {len(body)} bytes; limit is {self.max_body}")
        if not self._slots.acquire(blocking=False):
            self.rejected_overload += 1
            raise Overloaded("ingest queue is full; retry with backoff")
        try:
            self.inflight += 1
            return self._accept(body, content_type, signal, source_id, profile)
        finally:
            self.inflight -= 1
            self._slots.release()

    def _accept(self, body, content_type, signal, source_id, profile) -> dict:
        if signal not in ("traces", "logs", "metrics"):
            raise PayloadError(f"unknown signal {signal!r}")
        source_id = source_id or self.ensure_source("otlp", "Default OTLP intake", "otlp")
        doc = decode(body, content_type, signal)
        profile = profile or self.profile()
        redacted = redact_doc(doc, profile, self.allowlist())
        canonical = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        batch_key = hashlib.sha256(source_id.encode() + b"\x1f" + signal.encode() + b"\x1f"
                                   + canonical).hexdigest()[:32]
        cat = self.ws.catalog
        existing = cat.q1("SELECT status FROM batches WHERE batch_key=?", (batch_key,))
        if existing and existing["status"] in ("committed", "empty"):
            return {"batch_key": batch_key, "status": existing["status"], "duplicate": True}
        if signal == "metrics":
            with cat.tx() as c:
                c.execute("INSERT OR IGNORE INTO batches(batch_key, source_id, signal, status, "
                          "received_ns, committed_ns, bytes, diagnostics) "
                          "VALUES (?,?,?,?,?,?,?,?)",
                          (batch_key, source_id, signal, "empty", now_ns(), now_ns(), len(body),
                           dumps({"note": "metrics are accepted and counted; they do not "
                                          "establish run identity and are not stored as events"})))
            return {"batch_key": batch_key, "status": "empty", "duplicate": False}
        self._crash("before_spool")
        spool = os.path.join(self.ws.spool_dir, f"{batch_key}.{profile}.json")
        if not os.path.exists(spool):
            durable_write(spool, json.dumps({"signal": signal, "source_id": source_id,
                                             "profile": profile, "doc": doc}).encode(),
                          crash=self._crash)
        self._crash("after_spool")
        with cat.tx() as c:
            c.execute("INSERT OR IGNORE INTO batches(batch_key, source_id, signal, status, "
                      "spool_path, received_ns, bytes, redacted_fields) VALUES (?,?,?,?,?,?,?,?)",
                      (batch_key, source_id, signal, "accepted", spool, now_ns(), len(body),
                       redacted))
            c.execute("UPDATE sources SET last_accepted_ns=? WHERE source_id=?",
                      (now_ns(), source_id))
        result = self.process(batch_key)
        self._crash("before_ack")
        return result

    # -- process -------------------------------------------------------------
    def process(self, batch_key: str) -> dict:
        with self._lock:
            cat = self.ws.catalog
            b = cat.q1("SELECT * FROM batches WHERE batch_key=?", (batch_key,))
            if b is None:
                raise KeyError(batch_key)
            if b["status"] in ("committed", "empty"):
                return {"batch_key": batch_key, "status": b["status"], "duplicate": True}
            with cat.tx() as c:
                c.execute("UPDATE batches SET status='processing' WHERE batch_key=?",
                          (batch_key,))
            try:
                with open(b["spool_path"]) as f:
                    sp = json.load(f)
            except (OSError, ValueError) as e:
                with cat.tx() as c:
                    c.execute("UPDATE batches SET status='failed', error=? WHERE batch_key=?",
                              (f"spool unreadable: {type(e).__name__}", batch_key))
                self.failed_batches += 1
                return {"batch_key": batch_key, "status": "failed", "duplicate": False}
            ns = cat.q1("SELECT namespace FROM sources WHERE source_id=?",
                        (b["source_id"],))["namespace"]
            rows, diag = normalize(sp["doc"], ns, b["source_id"], batch_key, sp["profile"],
                                   sp["signal"])
            return self._publish(batch_key, b["source_id"], rows, diag)

    def _publish(self, batch_key: str, source_id: str, rows: list[dict], diag: dict) -> dict:
        cat = self.ws.catalog
        ids = [r["event_id"] for r in rows]
        known = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = ",".join("?" * len(chunk))
            for row in cat.q(f"SELECT event_id, payload_hash FROM event_index "
                             f"WHERE event_id IN ({q})", chunk):
                known[row["event_id"]] = row["payload_hash"]
        fresh, dup, revised, seen = [], 0, 0, {}
        for r in rows:
            prev = known.get(r["event_id"]) or seen.get(r["event_id"])
            if prev == r["payload_hash"]:
                dup += 1
                continue
            if prev is not None:
                revised += 1
            seen[r["event_id"]] = r["payload_hash"]
            fresh.append(r)
        # within one batch, a repeated identity keeps its last payload only
        last = {}
        for r in fresh:
            last[r["event_id"]] = r
        fresh = list(last.values())
        affected = sorted({r["run_id"] for r in fresh if r["run_id"]})
        part_id = None
        final = None
        if fresh:
            part_id = "part_" + batch_key[:24]
            tmp = os.path.join(self.ws.staging_dir, f"{batch_key}.parquet.tmp")
            final = os.path.join(self.ws.parts_dir, f"{batch_key}.parquet")
            table = pa.Table.from_pylist([{c: r.get(c) for c in COLUMN_NAMES} for r in fresh],
                                         schema=ARROW_SCHEMA)
            pq.write_table(table, tmp)
            # Windows requires a writable file handle for the CRT fsync call.
            with open(tmp, "rb+") as f:
                os.fsync(f.fileno())
            self._crash("staged")
            os.replace(tmp, final)
            _fsync_dir(self.ws.parts_dir)
            self._crash("after_rename")
        with cat.tx() as c:
            rev = cat.bump(c, f"batch {batch_key[:12]}", affected)
            if fresh:
                c.execute("INSERT INTO parts VALUES (?,?,?,?,?,?)",
                          (part_id, batch_key, os.path.basename(final), len(fresh), rev,
                           now_ns()))
                for r in fresh:
                    if r["event_id"] in known:
                        c.execute("INSERT OR IGNORE INTO event_conflicts VALUES (?,?,?,?)",
                                  (r["event_id"], part_id, r["payload_hash"], now_ns()))
                    c.execute("INSERT INTO event_index VALUES (?,?,?,?,?) "
                              "ON CONFLICT(event_id) DO UPDATE SET part_id=excluded.part_id, "
                              "run_id=excluded.run_id, payload_hash=excluded.payload_hash, "
                              "revision=excluded.revision",
                              (r["event_id"], part_id, r["run_id"] or "", r["payload_hash"], rev))
            status = "committed" if fresh or dup else "empty"
            c.execute("UPDATE batches SET status=?, committed_ns=?, spans=?, events_new=?, "
                      "events_duplicate=?, events_revised=?, diagnostics=? WHERE batch_key=?",
                      (status, now_ns(), diag.get("spans", 0), len(fresh) - revised, dup,
                       revised, dumps(diag), batch_key))
            c.execute("UPDATE sources SET last_committed_ns=? WHERE source_id=?",
                      (now_ns(), source_id))
        self._crash("after_commit")
        if self.on_commit and affected:
            self.on_commit(affected, rev)
        return {"batch_key": batch_key, "status": status, "duplicate": False,
                "events_new": len(fresh) - revised, "events_duplicate": dup,
                "events_revised": revised, "runs": affected, "revision": rev,
                "diagnostics": diag}

    # -- recovery ------------------------------------------------------------
    def recover(self) -> dict:
        cat = self.ws.catalog
        report = {"reprocessed": [], "orphan_parts_removed": [], "staging_removed": [],
                  "failed": []}
        for name in os.listdir(self.ws.staging_dir):
            os.remove(os.path.join(self.ws.staging_dir, name))
            report["staging_removed"].append(name)
        published = {os.path.basename(r["path"]) for r in cat.q("SELECT path FROM parts")}
        for name in os.listdir(self.ws.parts_dir):
            p = os.path.join(self.ws.parts_dir, name)
            if name not in published:
                os.remove(p)
                report["orphan_parts_removed"].append(name)
        for name in os.listdir(self.ws.spool_dir):
            if name.endswith(".tmp"):
                os.remove(os.path.join(self.ws.spool_dir, name))
        for b in cat.q("SELECT batch_key FROM batches WHERE status IN ('accepted','processing')"):
            try:
                res = self.process(b["batch_key"])
                report["reprocessed"].append(b["batch_key"])
                if res["status"] == "failed":
                    report["failed"].append(b["batch_key"])
            except Exception as e:  # noqa: BLE001 - recovery must continue past one bad batch
                report["failed"].append(f"{b['batch_key']}: {type(e).__name__}")
        return report

    # -- reads -----------------------------------------------------------------
    def events_for_runs(self, run_ids) -> dict[str, list[dict]]:
        """Current (latest-revision) canonical rows for the given runs."""
        cat = self.ws.catalog
        run_ids = list(run_ids)
        by_part: dict[str, set] = {}
        for i in range(0, len(run_ids), 400):
            chunk = run_ids[i:i + 400]
            q = ",".join("?" * len(chunk))
            for row in cat.q(f"SELECT e.event_id, p.path FROM event_index e JOIN parts p "
                             f"ON p.part_id=e.part_id WHERE e.run_id IN ({q})", chunk):
                by_part.setdefault(row["path"], set()).add(row["event_id"])
        out: dict[str, list[dict]] = {r: [] for r in run_ids}
        for path, wanted in by_part.items():
            for rec in read_part(self.ws.part_path(path)).to_pylist():
                if rec["event_id"] in wanted:
                    out.setdefault(rec["run_id"], []).append(rec)
        return out

    def stats(self) -> dict:
        cat = self.ws.catalog
        rows = {r["status"]: r["n"] for r in cat.q(
            "SELECT status, COUNT(*) n FROM batches GROUP BY status")}
        return {"batches": rows, "inflight": self.inflight, "max_inflight": self.max_inflight,
                "rejected_overload": self.rejected_overload,
                "events": cat.q1("SELECT COUNT(*) n FROM event_index")["n"],
                "parts": cat.q1("SELECT COUNT(*) n FROM parts")["n"],
                "revision": cat.revision()}
