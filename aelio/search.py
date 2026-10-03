"""Retained-content search over the platform catalog.

Indexing is an explicit operator action (`POST /api/v1/search/indexes`), never
a side effect of a page view or of a key being present. Two backends:

  lexical   `HashingEmbedder`: offline, no egress, matches shared words only. It
            is labelled lexical everywhere and never called semantic.
  semantic  the existing `OpenAIEmbedder` interface (or an injected adapter):
            sends retained, scrubbed run text to the provider; available only
            when configured, and chosen explicitly.

Each index generation records provider/model/dimension and is published
atomically; search reads only the published generation of one backend, so
partial builds and incompatible vector spaces never mix. Documents bind the
run revision, content hash, retention profile and redaction version; content
changes, run deletion and stricter retention remove them.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import secrets

from .catalog import dumps, loads, now_ns
from .embed import EmbeddingError, HashingEmbedder, OpenAIEmbedder

MAX_DOC_CHARS = 4000
SNIPPET_CHARS = 280
BATCH = 64
PROFILE_ORDER = {"redacted": 0, "messages": 1, "full": 2}
BACKENDS = ("lexical", "semantic")
LABELS = {"lexical": "lexical (offline hashing: shared words, not meaning)",
          "semantic": "semantic (embedding model: retained, scrubbed text is sent to the "
                      "provider)"}


class SearchError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail or {}


def retained_text(rows: list[dict]) -> str:
    """The run's retained (already scrubbed) content, in event order."""
    bits = []
    for r in sorted(rows, key=lambda r: (r.get("ts_start_ns") or 0, r.get("event_id") or "")):
        if r.get("content_availability") != "retained" or not r.get("content"):
            continue
        c = loads(r["content"], {}) or {}
        for k in ("prompt", "input", "output", "tool_result"):
            v = c.get(k)
            if v is None:
                continue
            bits.append(v if isinstance(v, str) else json.dumps(v, sort_keys=True))
    return "\n".join(bits)


def content_hash(text: str) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest()[:24] if text else None


def _pack(vec) -> bytes:
    return array.array("f", vec).tobytes()


def _unpack(b: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(b)
    return list(a)


def _valid(vec, dim: int) -> bool:
    if not isinstance(vec, (list, tuple)) or len(vec) != dim:
        return False
    if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in vec):
        return False
    return any(x != 0 for x in vec)


def _cos(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if not na or not nb else dot / (na * nb)


class ContentSearch:
    def __init__(self, catalog, ingestor, analytics):
        self.catalog = catalog
        self.ingestor = ingestor
        self.an = analytics
        self.factories = {"lexical": lambda: HashingEmbedder(),
                          "semantic": lambda: OpenAIEmbedder()}
        self.injected: set[str] = set()

    def register(self, backend: str, factory) -> None:
        """Use another adapter for a backend (an injected client, or a test double)."""
        if backend not in BACKENDS:
            raise ValueError(f"backend must be one of {BACKENDS}")
        self.factories[backend] = factory
        self.injected.add(backend)

    # -- backends ---------------------------------------------------------------------
    def backends(self) -> dict:
        out = {}
        for b in BACKENDS:
            ok, why = self._available(b)
            out[b] = {"available": ok, "reason": why, "label": LABELS[b],
                      "egress": b == "semantic",
                      "published": self._published_meta(b)}
        return out

    def _available(self, backend: str) -> tuple[bool, str | None]:
        if backend == "lexical":
            return True, None
        if backend in self.injected:
            return True, None
        if not os.environ.get("OPENAI_API_KEY"):
            return False, ("semantic search needs OPENAI_API_KEY in the server environment "
                           "and an explicit index build; lexical search works offline")
        try:
            import openai  # noqa: F401
        except ImportError:
            return False, "the openai package is not installed (pip install openai)"
        return True, None

    def embedder(self, backend: str):
        if backend not in BACKENDS:
            raise SearchError(422, "invalid_backend", f"backend must be one of {BACKENDS}")
        ok, why = self._available(backend)
        if not ok:
            raise SearchError(409, "provider_unavailable", why)
        try:
            return self.factories[backend]()
        except EmbeddingError as e:
            raise SearchError(409, "provider_unavailable", str(e)) from None

    # -- index lifecycle --------------------------------------------------------------
    def start(self, backend: str, budget: dict | None = None) -> dict:
        emb = self.embedder(backend)            # validates availability before any work
        iid = "idx_" + secrets.token_hex(8)
        profile = self.catalog.setting("retention.profile", "redacted")
        with self.catalog.tx() as c:
            c.execute("INSERT INTO search_indexes(index_id, backend, provider, model, dim, "
                      "status, created_ns, retention_profile, budget) VALUES "
                      "(?,?,?,?,?,?,?,?,?)",
                      (iid, backend, emb.name, emb.model, emb.dim, "building", now_ns(),
                       profile, dumps(budget or {})))
        return self.get(iid)

    def build(self, iid: str, ctx) -> dict:
        """Job body: embed eligible runs in bounded batches, then publish atomically."""
        idx = self.get(iid)
        emb = self.embedder(idx["backend"])
        if (emb.name, emb.model, emb.dim) != (idx["provider"], idx["model"], idx["dim"]):
            self._finish(iid, "failed", "embedder changed between request and build")
            raise SearchError(409, "index_mismatch", "embedder changed; start a new index")
        max_texts = int((idx["budget"] or {}).get("max_texts") or 0) or None
        runs = [r["run_id"] for r in self.catalog.q(
            "SELECT run_id FROM runs WHERE content_availability='retained' ORDER BY run_id")]
        redacted_only = self.catalog.q1("SELECT COUNT(*) n FROM runs WHERE "
                                        "content_availability='redacted'")["n"]
        stats = {"eligible": len(runs), "indexed": 0, "skipped_redacted": redacted_only,
                 "invalid_vectors": 0, "truncated": 0, "empty": 0}
        sent = 0
        for i in range(0, len(runs), BATCH):
            if ctx.cancelled():
                self._finish(iid, "cancelled", "cancelled by request", stats)
                return stats
            chunk = runs[i:i + BATCH]
            events = self.ingestor.events_for_runs(chunk)
            meta = {r["run_id"]: r for r in self.catalog.q(
                f"SELECT run_id, task_id, source_id, revision, content_hash, "
                f"content_availability FROM runs WHERE run_id IN ({','.join('?' * len(chunk))})",
                chunk)}
            docs = []
            for rid in chunk:
                text = retained_text(events.get(rid) or [])
                if not text:
                    stats["empty"] += 1
                    continue
                truncated = len(text) > MAX_DOC_CHARS
                stats["truncated"] += int(truncated)
                docs.append((rid, text[:MAX_DOC_CHARS], truncated))
            if max_texts is not None and sent + len(docs) > max_texts:
                self._finish(iid, "failed", f"budget of {max_texts} texts reached before "
                             f"completion; nothing was published", stats)
                return stats
            if not docs:
                ctx.progress(min(i + BATCH, len(runs)), len(runs))
                continue
            vecs = emb.embed([d[1] for d in docs])
            sent += len(docs)
            if len(vecs) != len(docs):
                self._finish(iid, "failed", "embedder returned a different number of vectors",
                             stats)
                return stats
            rows = []
            for (rid, text, trunc), vec in zip(docs, vecs):
                if not _valid(vec, idx["dim"]):
                    stats["invalid_vectors"] += 1
                    continue
                m = meta.get(rid) or {}
                rows.append((iid, rid, m["task_id"] if m else None,
                             m["source_id"] if m else None, m["revision"] if m else None,
                             content_hash(retained_text(events.get(rid) or [])),
                             idx["retention_profile"], _redaction_version(events.get(rid)),
                             int(trunc), text[:SNIPPET_CHARS], _pack(vec), now_ns()))
            with self.catalog.tx() as c:
                c.executemany("INSERT INTO search_documents(index_id, run_id, task_id, "
                              "source_id, run_revision, content_hash, retention_profile, "
                              "redaction_version, truncated, snippet, vector, created_ns) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            stats["indexed"] += len(rows)
            ctx.progress(min(i + BATCH, len(runs)), len(runs))
        with self.catalog.tx() as c:
            # publication: this generation becomes current for its backend in one step
            for old in c.execute("SELECT index_id FROM search_indexes WHERE backend=? AND "
                                 "status='published'", (idx["backend"],)).fetchall():
                c.execute("DELETE FROM search_documents WHERE index_id=?", (old["index_id"],))
                c.execute("UPDATE search_indexes SET status='superseded' WHERE index_id=?",
                          (old["index_id"],))
            c.execute("UPDATE search_indexes SET status='published', published_ns=?, docs=?, "
                      "stats=? WHERE index_id=?", (now_ns(), stats["indexed"], dumps(stats),
                                                   iid))
        return stats

    def _finish(self, iid, status, error, stats=None) -> None:
        with self.catalog.tx() as c:
            c.execute("DELETE FROM search_documents WHERE index_id=?", (iid,))
            c.execute("UPDATE search_indexes SET status=?, error=?, stats=? WHERE index_id=?",
                      (status, error, dumps(stats or {}), iid))

    def recover(self) -> int:
        """Builds whose job ended without publishing (crash, restart) never become visible."""
        n = 0
        for r in self.catalog.q("SELECT i.index_id FROM search_indexes i LEFT JOIN jobs j ON "
                                "j.job_id=i.job_id WHERE i.status='building' AND (j.job_id IS "
                                "NULL OR j.status NOT IN ('pending','running','cancelling'))"):
            self._finish(r["index_id"], "interrupted", "the build did not finish; nothing was "
                                                       "published. Start a new index.")
            n += 1
        return n + self.sweep()

    def sweep(self) -> int:
        """Remove documents whose run is gone, changed content, or is now retained under a
        stricter profile than when it was indexed."""
        cur = PROFILE_ORDER.get(self.catalog.setting("retention.profile", "redacted"), 0)
        with self.catalog.tx() as c:
            n = c.execute("DELETE FROM search_documents WHERE rowid IN (SELECT d.rowid FROM "
                          "search_documents d LEFT JOIN runs r ON r.run_id=d.run_id WHERE "
                          "r.run_id IS NULL OR r.content_hash IS NOT d.content_hash)").rowcount
            for prof, rank in PROFILE_ORDER.items():
                if rank > cur:
                    n += c.execute("DELETE FROM search_documents WHERE retention_profile=?",
                                   (prof,)).rowcount
        return n

    def attach_job(self, iid: str, job_id: str) -> None:
        with self.catalog.tx() as c:
            c.execute("UPDATE search_indexes SET job_id=? WHERE index_id=?", (job_id, iid))

    def get(self, iid: str) -> dict:
        r = self.catalog.q1("SELECT * FROM search_indexes WHERE index_id=?", (iid,))
        if not r:
            raise KeyError(iid)
        return self._row(r)

    @staticmethod
    def _row(r) -> dict:
        return {"index_id": r["index_id"], "backend": r["backend"], "label": LABELS[r["backend"]],
                "provider": r["provider"], "model": r["model"], "dim": r["dim"],
                "status": r["status"], "job_id": r["job_id"], "created_ns": r["created_ns"],
                "published_ns": r["published_ns"], "docs": r["docs"],
                "retention_profile": r["retention_profile"], "error": r["error"],
                "budget": loads(r["budget"], {}), "stats": loads(r["stats"], {})}

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.catalog.q(
            "SELECT * FROM search_indexes ORDER BY created_ns DESC LIMIT 50")]

    def _published(self, backend: str):
        return self.catalog.q1("SELECT * FROM search_indexes WHERE backend=? AND "
                               "status='published' ORDER BY published_ns DESC LIMIT 1",
                               (backend,))

    def _published_meta(self, backend: str) -> dict | None:
        r = self._published(backend)
        return self._row(r) if r else None

    # -- query ------------------------------------------------------------------------
    def search(self, q: str, backend: str = "lexical", filters: dict | None = None,
               limit: int = 20) -> tuple[list[dict], dict]:
        if not isinstance(q, str) or not q.strip():
            raise SearchError(422, "invalid_query", "q: a non-empty query is required")
        if not 1 <= int(limit) <= 100:
            raise SearchError(422, "invalid_query", "limit: 1-100")
        if backend not in BACKENDS:
            raise SearchError(422, "invalid_backend", f"backend must be one of {BACKENDS}")
        ff = {k: v for k, v in (filters or {}).items() if v not in (None, "")}
        where, params = self.an.run_where(ff)        # invalid filters fail before any work
        self.sweep()
        total_runs = self.catalog.q1("SELECT COUNT(*) n FROM runs")["n"]
        with_content = self.catalog.q1("SELECT COUNT(*) n FROM runs WHERE "
                                       "content_availability='retained'")["n"]
        redacted = self.catalog.q1("SELECT COUNT(*) n FROM runs WHERE "
                                   "content_availability='redacted'")["n"]
        base = {"backend": backend, "label": LABELS[backend], "query_sent_to_provider": False,
                "coverage": {"runs": total_runs, "runs_with_retained_content": with_content,
                             "runs_redacted_only": redacted}}
        ok, why = self._available(backend)
        if not ok:
            return [], {**base, "state": "provider_unavailable", "message": why}
        if not with_content:
            return [], {**base, "state": "no_content",
                        "message": "no run has retained content under the current retention "
                                   "profile; nothing can be searched"}
        idx = self._published(backend)
        if not idx:
            return [], {**base, "state": "unindexed",
                        "message": f"no published {backend} index; start one from Settings → "
                                   "Search (an explicit action)"}
        emb = self.embedder(backend)
        if (emb.name, emb.model, emb.dim) != (idx["provider"], idx["model"], idx["dim"]):
            raise SearchError(409, "index_mismatch",
                              f"the published index was built with {idx['provider']}/"
                              f"{idx['model']} ({idx['dim']} dims); the configured embedder is "
                              f"{emb.name}/{emb.model} ({emb.dim}). Rebuild the index.")
        qv = emb.embed([q])[0]
        base["query_sent_to_provider"] = backend == "semantic"
        if not _valid(qv, idx["dim"]):
            raise SearchError(409, "index_mismatch", "query vector has the wrong dimension or "
                                                     "no signal")
        allowed = None
        if ff:
            allowed = {r["run_id"] for r in self.catalog.q(
                f"SELECT r.run_id FROM runs r LEFT JOIN family_assignments fa ON fa.task_id = "
                f"r.task_id AND fa.superseded_by IS NULL AND fa.primary_member=1 WHERE {where}",
                params)}
        scored = []
        docs = self.catalog.q("SELECT d.*, r.family_id FROM search_documents d LEFT JOIN "
                              "(SELECT r.run_id, fa.family_id FROM runs r LEFT JOIN "
                              "family_assignments fa ON fa.task_id=r.task_id AND "
                              "fa.superseded_by IS NULL AND fa.primary_member=1) r ON "
                              "r.run_id=d.run_id WHERE d.index_id=?", (idx["index_id"],))
        for d in docs:
            if allowed is not None and d["run_id"] not in allowed:
                continue
            scored.append((_cos(qv, _unpack(d["vector"])), d))
        scored.sort(key=lambda x: (-x[0], x[1]["run_id"]))
        out = []
        for score, d in scored[:int(limit)]:
            out.append({"run_id": d["run_id"], "task_id": d["task_id"],
                        "family_id": d["family_id"], "score": round(score, 6),
                        "snippet": d["snippet"], "snippet_availability": "retained"
                        if d["snippet"] else "unavailable",
                        "truncated": bool(d["truncated"]),
                        "provenance": {"index_id": d["index_id"], "source_id": d["source_id"],
                                       "run_revision": d["run_revision"],
                                       "content_hash": d["content_hash"],
                                       "retention_profile": d["retention_profile"],
                                       "redaction_version": d["redaction_version"],
                                       "provider": idx["provider"], "model": idx["model"],
                                       "dim": idx["dim"], "indexed_ns": d["created_ns"]},
                        "links": {"run": f"/app/runs/{d['run_id']}",
                                  "api": f"/api/v1/runs/{d['run_id']}"}})
        meta = {**base, "state": "ok" if out else "empty",
                "message": None if out else "no indexed run matched",
                "index": self._row(idx),
                "index_age_s": round((now_ns() - (idx["published_ns"] or now_ns())) / 1e9, 1),
                "candidates": len(scored), "filters": ff}
        meta["coverage"]["indexed"] = idx["docs"]
        meta["coverage"]["indexed_now"] = len(docs)
        return out, meta


def _redaction_version(rows) -> str | None:
    for r in rows or []:
        if r.get("redaction_version"):
            return r["redaction_version"]
    return None
