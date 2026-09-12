"""The console: search asks as spheres, open turns as span timelines.

A server rather than a written-out file, because search needs a backend — and
stdlib `http.server` rather than a framework, for the same reason the intake
uses it: `aelio` core depends on pyyaml and nothing else, and a console that
drags in a web stack is a console people cannot run next to their agent.

Product vocabulary (API aliases; storage columns unchanged):

    conversation_id  = case_id / session.id
    turn             = one user ask = code run (case_id#run_index)
    span             = prompt / call_llm / execute_tool / …
    ask sphere       = persisted neighbourhood of similar prompts
"""
from __future__ import annotations

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .crosstab import cross_tab, to_dict, variant_stats
from .events import abstract
from .index import search
from .messages import decode_context, reconstruct
from . import spheres as spheres_mod
from .store import duckdb_connect, read_parquet
from .variants import variant_table


def _ms(ns):
    return None if ns is None else round(ns / 1_000_000.0, 2)


def _split_turn_key(turn_id: str) -> tuple[str, int | None]:
    if "#" in turn_id:
        cid, ri = turn_id.rsplit("#", 1)
        try:
            return cid, int(ri)
        except ValueError:
            return turn_id, None
    return turn_id, None


def _alias_turn_fields(turn_key: str) -> dict:
    conversation_id, run_index = _split_turn_key(turn_key)
    return {
        "turn": turn_key,
        "run": turn_key,  # compat
        "conversation_id": conversation_id,
        "run_index": run_index,
    }


class Console:
    """Reads a store; sphere sidecars are the only writes (operator saves)."""

    def __init__(self, store: str, vectors_path: str | None = None,
                 embedder=None, unit: str = "run"):
        self.store = store
        self.vectors_path = vectors_path
        self.embedder = embedder
        self.unit = unit
        self._lock = threading.Lock()
        self._cache: dict = {}

    # ------------------------------------------------------------- reading

    def cases(self):
        """Cached because a console reload should not re-read the whole store.

        Deliberately not invalidated on a timer: a store being appended to
        while someone reads a variant would otherwise renumber it mid-click.
        `reload()` is explicit.
        """
        with self._lock:
            if "cases" not in self._cache:
                events = read_parquet(self.store)
                cases = abstract(events, unit=self.unit)
                rows = variant_table(cases, sort="spend")
                self._cache.update({
                    "events": events, "cases": cases, "rows": rows,
                    "stats": variant_stats(cases, rows),
                })
            return self._cache

    def reload(self) -> None:
        with self._lock:
            self._cache.clear()

    # ------------------------------------------------------------ endpoints

    def overview(self) -> dict:
        c = self.cases()
        total = sum(x.weight for x in c["cases"]) or 1.0
        priced = [s for s in c["stats"] if s.spend_known]
        named = spheres_mod.load_spheres(self.store)
        return {
            "store": self.store,
            "runs": len(c["cases"]),
            "turns": len(c["cases"]),  # product alias: unit=run → one turn each
            "conversations": len({_split_turn_key(x.case_id)[0] for x in c["cases"]}),
            "population": round(total, 2),
            "variants": len(c["rows"]),
            "spheres": len(named),
            "indexed": bool(self.vectors_path and os.path.exists(self.vectors_path)),
            "index": self._index_info(),
            "glossary": {
                "conversation_id": "case_id / session.id",
                "turn": "one user ask = case_id#run_index",
                "span": "prompt | call_llm | execute_tool | …",
                "sphere": "named neighbourhood of similar prompts",
            },
            "spend": round(sum(s.spend for s in priced), 4) if priced else None,
            "spend_known": len(priced) == len(c["stats"]),
            "behaviours": [{
                "variant": s.variant_id, "path": list(s.path), "n": s.n,
                "share": round(s.share, 4),
                "spend": round(s.spend, 4) if s.spend_known else None,
                "tokens_med": s.tokens_med, "turns_med": s.turns_med,
                "latency_p50_ms": None if s.latency_p50_ms is None
                else round(s.latency_p50_ms, 2),
                "latency_p95_ms": None if s.latency_p95_ms is None
                else round(s.latency_p95_ms, 2),
                "failed_runs": s.failed_runs,
                "tools": [{"tool": t.tool, "per_run": t.per_run,
                           "p50_ms": None if t.p50_ms is None else round(t.p50_ms, 2),
                           "failures": round(t.failures, 2),
                           "schema": t.schema} for t in s.tools],
                "sample_runs": s.sample_runs,
                "sample_turns": s.sample_runs,
            } for s in c["stats"]],
        }

    def search(self, query: str, limit: int = 20, blend: float = 0.5,
               conversation: str | None = None,
               turn: str | None = None) -> dict:
        if not (self.vectors_path and self.embedder):
            return {"query": query, "error": "no index configured",
                    "cells": [], "spheres": [], "soft_clusters": [],
                    "ungrouped_turns": []}
        if not os.path.exists(self.vectors_path):
            return {"query": query,
                    "error": f"no index at {self.vectors_path} — run `aelio index` first",
                    "cells": [], "spheres": [], "soft_clusters": [],
                    "ungrouped_turns": []}

        # Nested turn window: score that turn's question (+ optional context text)
        if turn:
            return self._search_in_turn(query, turn, blend=blend)

        from .index import IndexMismatch
        try:
            hits = search(self.store, self.vectors_path, query, self.embedder,
                          limit=limit * 3 if conversation else limit, blend=blend)
        except IndexMismatch as exc:
            return {"query": query, "error": str(exc), "cells": [],
                    "spheres": [], "soft_clusters": [], "ungrouped_turns": []}
        if conversation:
            prefix = f"{conversation}#"
            hits = [h for h in hits
                    if h["run"] == conversation or h["run"].startswith(prefix)]
            hits = hits[:limit]

        c = self.cases()
        doc = to_dict(cross_tab(c["cases"], hits, query, rows=c["rows"]))
        doc["hits"] = [{"run": h["run"], "turn": h["run"],
                        "question": h["question"],
                        "score": round(h["score"], 4),
                        "message_score": round(h.get("message_score", 0.0), 4),
                        **_alias_turn_fields(h["run"])} for h in hits]

        # Named spheres ranked in message-embedding space (not context blend).
        try:
            (qv,) = self.embedder.embed([query or ""])
        except Exception as exc:  # noqa: BLE001
            return {**doc, "error": f"embed failed: {exc}",
                    "spheres": [], "soft_clusters": [], "ungrouped_turns": []}
        named = spheres_mod.load_spheres(self.store)
        if self.vectors_path:
            spheres_mod.assign_membership(self.store, self.vectors_path)
        ranked = spheres_mod.score_spheres(qv, named)
        hit_keys = {h["run"] for h in hits}
        sphere_cards = []
        covered: set[str] = set()
        for r in ranked:
            members = spheres_mod.members_of(self.store, r["sphere_id"])
            member_keys = {m["turn_key"] for m in members}
            matched_members = [h for h in hits if h["run"] in member_keys]
            # Keep spheres that match the query neighbourhood or contain a hit.
            if not r.get("within_radius") and not matched_members and r["score"] < 0.25:
                continue
            covered |= member_keys & hit_keys
            sphere_cards.append({
                **r,
                "n_members": len(members),
                "matched_turns": [{
                    "turn": h["run"], "question": h.get("question", ""),
                    "score": round(h.get("score", 0.0), 4),
                } for h in matched_members[:8]],
                "matched": len(matched_members),
            })

        leftover = [h for h in hits if h["run"] not in covered]
        soft = spheres_mod.soft_cluster_hits(leftover, self.vectors_path)
        soft_covered = {t["turn"] for cl in soft for t in cl["turns"]}
        ungrouped = [{
            "turn": h["run"], "question": h.get("question", ""),
            "score": round(h.get("score", 0.0), 4),
            **_alias_turn_fields(h["run"]),
        } for h in leftover if h["run"] not in soft_covered]

        doc["spheres"] = sphere_cards
        doc["soft_clusters"] = soft
        doc["ungrouped_turns"] = ungrouped
        doc["conversation_filter"] = conversation
        doc["turn_filter"] = turn
        doc["landing"] = "spheres" if sphere_cards or soft else "variants"
        doc["summary"] = (
            f"{doc['matched']} turns matched {query!r}; "
            f"{len(sphere_cards)} ask sphere(s), "
            f"{len(soft)} soft cluster(s), "
            f"{len(ungrouped)} ungrouped")
        return doc

    def _search_in_turn(self, query: str, turn_id: str, blend: float = 0.5) -> dict:
        """Nested search inside one turn's prompt + reconstructed context."""
        detail = self.turn(turn_id)
        if detail.get("error"):
            return {"query": query, "turn_filter": turn_id, "error": detail["error"],
                    "cells": [], "spheres": [], "soft_clusters": [],
                    "ungrouped_turns": [], "matches": []}
        blobs = []
        if detail.get("question"):
            blobs.append(("question", detail["question"]))
        for role, text in detail.get("state") or []:
            if text:
                blobs.append((f"state:{role}", text))
        for sp in detail.get("spans") or []:
            if sp.get("kind") == "prompt" and sp.get("message"):
                blobs.append((sp.get("activity") or "prompt", sp["message"]))
        if not query.strip():
            return {"query": query, "turn_filter": turn_id, "matches": [
                {"field": f, "text": t[:240]} for f, t in blobs],
                "cells": [], "spheres": [], "soft_clusters": [],
                "ungrouped_turns": []}
        (qv,) = self.embedder.embed([query])
        texts = [t for _, t in blobs]
        vecs = self.embedder.embed(texts) if texts else []
        from .embed import cosine
        matches = []
        for (field, text), vec in zip(blobs, vecs):
            matches.append({
                "field": field, "text": text[:400],
                "score": round(cosine(qv, vec), 4),
            })
        matches.sort(key=lambda m: -m["score"])
        return {
            "query": query, "turn_filter": turn_id,
            "matches": matches, "matched": len(matches),
            "summary": f"nested search in turn {turn_id}",
            "cells": [], "spheres": [], "soft_clusters": [],
            "ungrouped_turns": [], "divergent": False,
        }

    def run(self, run_id: str) -> dict:
        """Compat: one product-turn. Prefer `/api/turn`."""
        return self.turn(run_id)

    def turn(self, turn_id: str) -> dict:
        """One product turn: ordered span timeline including prompts."""
        c = self.cases()
        case = next((x for x in c["cases"] if x.case_id == turn_id), None)
        if case is None:
            return {"error": f"no turn {turn_id!r}"}

        bodies = self._bodies()
        spans: list[dict] = []
        question = answer = None
        state: list = []
        tokens_in = tokens_out = 0
        legacy_turns: dict = {}

        for e in case.events:
            if e.kind == "prompt":
                if e.activity == "prompt:user" and question is None:
                    question = e.message
                elif e.activity == "prompt:assistant":
                    answer = e.message
                spans.append({
                    "kind": "prompt", "activity": e.activity,
                    "message": e.message,
                    "latency_ms": _ms(e.duration_ns),
                })
                continue
            if e.kind == "call_llm":
                tokens_in += int(e.in_tokens or 0)
                tokens_out += int(e.out_tokens or 0)
                ctx = reconstruct(decode_context(e.context_hashes), bodies) \
                    if e.context_hashes else []
                if not state and ctx:
                    state = [{"role": r, "text": t} for r, t in ctx]
                step = {
                    "kind": "call_llm", "activity": e.activity,
                    "model": e.model, "provider": e.provider,
                    "in_tokens": e.in_tokens, "out_tokens": e.out_tokens,
                    "context": ctx, "latency_ms": _ms(e.duration_ns),
                }
                spans.append(step)
                legacy_turns.setdefault(
                    e.turn_index, {"turn": e.turn_index, "steps": []})["steps"].append(step)
                continue
            if e.kind == "execute_tool":
                step = {
                    "kind": "execute_tool", "activity": e.activity,
                    "args": e.args, "failed": e.failed,
                    "error_type": e.error_type,
                    "result_hashes": e.result_hashes,
                    "latency_ms": _ms(e.duration_ns),
                }
                spans.append(step)
                legacy_turns.setdefault(
                    e.turn_index, {"turn": e.turn_index, "steps": []})["steps"].append(step)
                continue
            if e.kind == "gate_decision":
                step = {
                    "kind": "gate_decision", "activity": e.activity,
                    "verdict": e.verdict, "rule": e.rule,
                    "message": e.message, "latency_ms": _ms(e.duration_ns),
                }
                spans.append(step)
                legacy_turns.setdefault(
                    e.turn_index, {"turn": e.turn_index, "steps": []})["steps"].append(step)

        vid = next((s.variant_id for s in c["stats"] if s.path == case.path), None)
        aliases = _alias_turn_fields(turn_id)
        return {
            **aliases,
            "variant": vid,
            "question": question,
            "answer": answer,
            "path": list(case.path),
            "spans": spans,
            "state": state,
            "turns": [legacy_turns[k] for k in sorted(legacy_turns)],
            "tokens": case.tokens,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost": case.cost,
            "latency_ms": _ms(case.duration_ns),
            "turn_count": case.turns,
            "span_count": len(spans),
            "outcome": case.outcome,
            "failed_steps": case.failed_steps,
        }

    def conversation(self, conversation_id: str) -> dict:
        """P1: all product-turns in a conversation, ordered, with state strip."""
        c = self.cases()
        prefix = f"{conversation_id}#"
        turns = [x for x in c["cases"]
                 if x.case_id == conversation_id or x.case_id.startswith(prefix)]
        if not turns:
            # unit=run always uses case#run; also accept bare case match via prefix
            turns = [x for x in c["cases"]
                     if _split_turn_key(x.case_id)[0] == conversation_id]
        if not turns:
            return {"error": f"no conversation {conversation_id!r}"}

        def sort_key(case):
            _, ri = _split_turn_key(case.case_id)
            return ri if ri is not None else 0

        turns = sorted(turns, key=sort_key)
        out_turns = []
        prev_state = None
        for case in turns:
            detail = self.turn(case.case_id)
            state = detail.get("state") or []
            delta = None
            if prev_state is not None:
                prev_texts = {(s["role"], s["text"]) for s in prev_state}
                added = [s for s in state
                         if (s["role"], s["text"]) not in prev_texts]
                delta = {"added": added, "prev_len": len(prev_state),
                         "len": len(state)}
            prev_state = state
            out_turns.append({
                "turn": case.case_id,
                "run_index": _split_turn_key(case.case_id)[1],
                "question": detail.get("question"),
                "answer": detail.get("answer"),
                "path": detail.get("path"),
                "variant": detail.get("variant"),
                "tokens_in": detail.get("tokens_in"),
                "tokens_out": detail.get("tokens_out"),
                "state": state,
                "state_delta": delta,
                "span_count": detail.get("span_count"),
            })
        return {
            "conversation_id": conversation_id,
            "n_turns": len(out_turns),
            "turns": out_turns,
        }

    def list_spheres(self) -> dict:
        items = []
        for s in spheres_mod.load_spheres(self.store):
            members = spheres_mod.members_of(self.store, s.sphere_id)
            items.append({
                "sphere_id": s.sphere_id, "label": s.label,
                "radius": round(s.radius, 4),
                "embed_model": s.embed_model,
                "exemplar_keys": list(s.exemplar_keys),
                "n_members": len(members),
                "notes": s.notes,
            })
        return {"spheres": items}

    def create_sphere(self, body: dict) -> dict:
        if not self.vectors_path or not os.path.exists(self.vectors_path):
            return {"error": "no vector index — run `aelio index` first"}
        try:
            sphere = spheres_mod.create_sphere(
                self.store, self.vectors_path,
                label=body.get("label") or "",
                exemplar_keys=body.get("exemplar_keys") or [],
                notes=body.get("notes") or "",
            )
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        return {"sphere": {
            "sphere_id": sphere.sphere_id, "label": sphere.label,
            "radius": round(sphere.radius, 4),
            "exemplar_keys": list(sphere.exemplar_keys),
            "n_members": len(spheres_mod.members_of(self.store, sphere.sphere_id)),
        }}

    def sphere_detail(self, sphere_id: str) -> dict:
        sphere = spheres_mod.get_sphere(self.store, sphere_id)
        if sphere is None:
            return {"error": f"no sphere {sphere_id!r}"}
        if self.vectors_path and os.path.exists(self.vectors_path):
            spheres_mod.assign_membership(
                self.store, self.vectors_path, sphere_ids=[sphere_id])
        member_rows = spheres_mod.members_of(self.store, sphere_id)
        keys = {m["turn_key"] for m in member_rows}
        c = self.cases()
        member_cases = [x for x in c["cases"] if x.case_id in keys]
        by_id = {x.case_id: x for x in member_cases}

        def _question(case) -> str:
            if case is None:
                return ""
            for e in case.events:
                if e.kind == "prompt" and e.activity == "prompt:user":
                    return e.message or ""
            return ""

        hits = []
        for m in member_rows:
            case = by_id.get(m["turn_key"])
            hits.append({
                "run": m["turn_key"],
                "question": _question(case),
                "score": float(m.get("score") or 0.0),
            })
        member_rows_table = (variant_table(member_cases, sort="spend")
                             if member_cases else [])
        ct = to_dict(cross_tab(member_cases, hits, query=sphere.label,
                              rows=member_rows_table))
        trends = spheres_mod.sphere_trends(self.store, sphere_id, c["cases"])
        q_by_turn = {h["run"]: h["question"] for h in hits}
        return {
            "sphere_id": sphere.sphere_id,
            "label": sphere.label,
            "radius": round(sphere.radius, 4),
            "embed_model": sphere.embed_model,
            "exemplar_keys": list(sphere.exemplar_keys),
            "notes": sphere.notes,
            "members": [{
                "turn": m["turn_key"], "score": m.get("score"),
                "source": m.get("source"),
                **_alias_turn_fields(m["turn_key"]),
                "question": q_by_turn.get(m["turn_key"], ""),
            } for m in member_rows],
            "variants": ct.get("cells", []),
            "divergent": ct.get("divergent", False),
            "summary": ct.get("summary"),
            "trends": trends,
        }

    def suggest_spheres(self) -> dict:
        if not self.vectors_path or not os.path.exists(self.vectors_path):
            return {"suggestions": [], "error": "no vector index"}
        return {"suggestions": spheres_mod.suggest_spheres(
            self.store, self.vectors_path)}

    def _index_info(self) -> dict:
        if not (self.vectors_path and os.path.exists(self.vectors_path)):
            return {"ready": False, "models": [], "semantic": False}
        from .index import describe_index
        d = describe_index(self.vectors_path)
        models = d.get("models", [])
        semantic = bool(models) and not all(m.startswith("hashing")
                                            for m in models)
        return {"ready": True, "models": models, "vectors": d.get("vectors", 0),
                "semantic": semantic,
                "note": None if semantic else
                "This index was built by the offline lexical embedder: it "
                "ranks by shared words and cannot match a paraphrase. Rebuild "
                "with `aelio index <store> --embedder openai` for semantic "
                "search."}

    def _bodies(self) -> dict:
        with self._lock:
            if "bodies" not in self._cache:
                con = duckdb_connect(self.store)
                try:
                    self._cache["bodies"] = {
                        h: ((act or "message:unknown").split(":", 1)[-1], txt or "")
                        for h, act, txt in con.execute(
                            "SELECT content_hash, activity, message FROM events "
                            "WHERE kind = 'message' AND content_hash IS NOT NULL"
                        ).fetchall()}
                finally:
                    con.close()
            return self._cache["bodies"]


class ConsoleServer:
    def __init__(self, console: Console, host: str = "127.0.0.1", port: int = 8899):
        self.console = console
        con = console

        class Handler(BaseHTTPRequestHandler):
            server_version = "aelio-console"

            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                payload = body if isinstance(body, bytes) else body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _read_json(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                return json.loads(raw.decode() or "{}")

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(url.query)
                try:
                    if url.path == "/":
                        return self._send(200, PAGE, "text/html; charset=utf-8")
                    if url.path == "/healthz":
                        return self._send(200, json.dumps({"status": "ok"}))
                    if url.path == "/api/overview":
                        return self._send(200, json.dumps(con.overview()))
                    if url.path == "/api/search":
                        query = (q.get("q") or [""])[0]
                        blend = float((q.get("blend") or ["0.5"])[0])
                        conversation = (q.get("conversation") or [None])[0]
                        turn = (q.get("turn") or [None])[0]
                        return self._send(200, json.dumps(
                            con.search(query, blend=blend,
                                       conversation=conversation, turn=turn)))
                    if url.path == "/api/run":
                        return self._send(200, json.dumps(
                            con.run((q.get("id") or [""])[0])))
                    if url.path == "/api/turn":
                        return self._send(200, json.dumps(
                            con.turn((q.get("id") or [""])[0])))
                    if url.path == "/api/conversation":
                        return self._send(200, json.dumps(
                            con.conversation((q.get("id") or [""])[0])))
                    if url.path == "/api/spheres":
                        return self._send(200, json.dumps(con.list_spheres()))
                    if url.path.startswith("/api/spheres/"):
                        sid = urllib.parse.unquote(url.path[len("/api/spheres/"):])
                        if sid == "suggest":
                            return self._send(200, json.dumps(con.suggest_spheres()))
                        return self._send(200, json.dumps(con.sphere_detail(sid)))
                    if url.path == "/api/reload":
                        con.reload()
                        return self._send(200, json.dumps({"reloaded": True}))
                    return self._send(404, json.dumps({"error": "not found"}))
                except Exception as exc:                       # noqa: BLE001
                    return self._send(500, json.dumps(
                        {"error": f"{type(exc).__name__}: {exc}"}))

            def do_POST(self):
                url = urllib.parse.urlparse(self.path)
                try:
                    if url.path == "/api/spheres":
                        body = self._read_json()
                        result = con.create_sphere(body)
                        code = 400 if result.get("error") else 200
                        return self._send(code, json.dumps(result))
                    return self._send(404, json.dumps({"error": "not found"}))
                except Exception as exc:                       # noqa: BLE001
                    return self._send(500, json.dumps(
                        {"error": f"{type(exc).__name__}: {exc}"}))

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self._httpd.server_address[1]

    def serve_background(self):
        t = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        t.start()
        return t

    def serve_forever(self):                                  # pragma: no cover
        self._httpd.serve_forever()

    def shutdown(self):
        self._httpd.shutdown()
        self._httpd.server_close()


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Aelio Console</title>
<style>
:root{--paper:#f3f0e8;--card:#fffdf8;--ink:#17231f;--muted:#68736d;--line:#dcd7ca;
--green:#174a3d;--mint:#dcece4;--orange:#e36f3b;--red:#a74626;--sunk:#faf8f2}
@media(prefers-color-scheme:dark){:root{--paper:#101815;--card:#18211d;--ink:#e7ede9;
--muted:#96a49d;--line:#2b3731;--green:#5fae90;--mint:#1d372e;--orange:#ef8253;
--red:#e07a55;--sunk:#141d19}}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);
font:14px/1.55 Inter,ui-sans-serif,system-ui,-apple-system,sans-serif}
.top{display:flex;align-items:center;gap:11px;padding:13px 22px;
border-bottom:1px solid var(--line);background:var(--card);position:sticky;top:0;z-index:5}
.mark{width:26px;height:26px;border-radius:7px;background:var(--green);color:#fff;
display:grid;place-items:center;font-weight:800;font-size:11px}
.top b{font-size:14px}.top .meta{margin-left:auto;color:var(--muted);
font:11px ui-monospace,monospace}
.nav{display:flex;gap:6px;margin-left:18px}
.nav button{border:1px solid transparent;background:transparent;color:var(--muted);
border-radius:8px;padding:5px 10px;font:12px Inter,sans-serif;cursor:pointer}
.nav button.on,.nav button:hover{background:var(--mint);color:var(--green);border-color:var(--line)}
.wrap{width:min(1180px,calc(100% - 32px));margin:20px auto 60px}
.searchbar{display:flex;flex-direction:column;gap:8px;margin-bottom:14px}
.searchbar input{width:100%;border:1px solid var(--line);border-radius:11px;
background:var(--card);color:var(--ink);padding:13px 15px;font:16px Inter,sans-serif}
.searchbar input:focus{outline:2px solid var(--green);outline-offset:1px}
.crumb{color:var(--muted);font-size:12px;margin-bottom:10px}
.crumb button{border:0;background:none;color:var(--green);cursor:pointer;font:12px Inter,sans-serif;padding:0}
.hint{color:var(--muted);font-size:12px}
h2{font:500 20px/1.2 Georgia,serif;margin:18px 0 10px}
h3{font:500 15px/1.2 Georgia,serif;margin:16px 0 8px;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:10px;margin-bottom:14px}
.stat{border:1px solid var(--line);border-radius:12px;background:var(--card);padding:12px 14px}
.stat label{display:block;font-size:9px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:800}
.stat strong{display:block;font:500 22px Georgia,serif;margin-top:4px;font-variant-numeric:tabular-nums}
.cell{border:1px solid var(--line);border-radius:13px;background:var(--card);
margin-bottom:11px;overflow:hidden}
.cell>.hd{display:flex;align-items:center;gap:10px;padding:13px 16px;
border-bottom:1px solid var(--line);background:var(--sunk);flex-wrap:wrap}
.vb{font:650 11px ui-monospace,monospace;background:var(--mint);color:var(--green);
border-radius:5px;padding:3px 7px}
.vb.warn{background:#f8e6d8;color:var(--orange)}
.path{display:flex;flex-wrap:wrap;gap:4px;align-items:center}
.node{border:1px solid var(--line);background:var(--card);border-radius:6px;
padding:3px 7px;font:10.5px ui-monospace,monospace;white-space:nowrap}
.node.flag{border-color:var(--red);color:var(--red)}
.arw{color:var(--muted);font-size:10px}
.n{margin-left:auto;color:var(--muted);font:11px ui-monospace,monospace}
.body{padding:13px 16px;display:grid;grid-template-columns:1fr 1fr;gap:16px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(86px,1fr));gap:9px}
.fact{border:1px solid var(--line);border-radius:9px;padding:8px 10px;background:var(--sunk)}
.fact label{display:block;font-size:8.5px;text-transform:uppercase;
letter-spacing:.08em;color:var(--muted);font-weight:800}
.fact strong{display:block;font:500 16px Georgia,serif;margin-top:3px;
font-variant-numeric:tabular-nums}
.qs{display:flex;flex-direction:column;gap:4px}
.qs button,.linkish{text-align:left;border:1px solid var(--line);background:var(--sunk);
border-radius:8px;padding:7px 10px;color:var(--ink);font:12px Inter,sans-serif;cursor:pointer}
.qs button:hover,.linkish:hover{border-color:var(--green)}
.sphere{cursor:pointer}.sphere:hover{border-color:var(--green)}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;font-size:8.5px;text-transform:uppercase;letter-spacing:.08em;
color:var(--muted);padding:6px 8px;border-bottom:1px solid var(--line);font-weight:800}
td{padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}
.num{text-align:right;font-variant-numeric:tabular-nums}
.warn{border-left:3px solid var(--orange);background:var(--sunk);padding:10px 13px;
border-radius:0 9px 9px 0;font-size:12.5px;margin:10px 0}
.empty{color:var(--muted);padding:18px 0}
.btnrow{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.btnrow button{border:1px solid var(--line);background:var(--mint);color:var(--green);
border-radius:8px;padding:6px 10px;font:12px Inter,sans-serif;cursor:pointer}
.btnrow button.ghost{background:var(--sunk);color:var(--ink)}
dialog{border:1px solid var(--line);border-radius:15px;background:var(--card);
color:var(--ink);width:min(920px,calc(100% - 30px));padding:0;box-shadow:0 24px 70px rgba(0,0,0,.3)}
dialog::backdrop{background:rgba(10,25,20,.5)}
.dhd{display:flex;align-items:start;gap:14px;padding:16px 19px;border-bottom:1px solid var(--line)}
.dhd h3{margin:0;font:500 19px Georgia,serif;color:var(--ink)}
.dhd button{margin-left:auto;border:1px solid var(--line);background:var(--sunk);
border-radius:8px;width:30px;height:30px;cursor:pointer;color:var(--ink);font-size:16px}
.dbody{padding:16px 19px;max-height:72vh;overflow:auto}
.turn{border:1px solid var(--line);border-radius:10px;margin-bottom:9px;overflow:hidden}
.turn>.th{padding:7px 11px;background:var(--sunk);border-bottom:1px solid var(--line);
font:650 11px ui-monospace,monospace;color:var(--green)}
.step{display:grid;grid-template-columns:78px 1fr auto;gap:9px;padding:6px 11px;
border-bottom:1px solid var(--line);font-size:12px;align-items:baseline}
.step:last-child{border-bottom:0}
.step .k{font:10px ui-monospace,monospace;color:var(--muted)}
.step .v{overflow-wrap:anywhere}
.step.bad .v{color:var(--red)}
.step.prompt{background:rgba(23,74,61,.03)}
.bubble{padding:9px 12px;border-radius:10px;background:var(--sunk);
border:1px solid var(--line);margin-bottom:9px;white-space:pre-wrap}
.bubble b{display:block;font-size:8.5px;text-transform:uppercase;letter-spacing:.08em;
color:var(--muted);margin-bottom:4px}
.nested{display:flex;gap:8px;margin:8px 0 14px}
.nested input{flex:1;border:1px solid var(--line);border-radius:8px;background:var(--card);
color:var(--ink);padding:8px 10px;font:13px Inter,sans-serif}
@media(max-width:820px){.body{grid-template-columns:1fr}.nav{display:none}}
</style></head><body>
<div class="top"><div class="mark">Ae</div><b>Aelio Console</b>
<div class="nav">
  <button id="navHome" class="on" type="button">Home</button>
  <button id="navSpheres" type="button">Spheres</button>
  <button id="navSuggest" type="button">Suggestions</button>
</div>
<div class="meta" id="meta">loading…</div></div>
<div class="wrap">
  <div class="searchbar">
    <input id="q" type="search" placeholder="Search what customers asked — e.g. refund my money"
           autocomplete="off" spellcheck="false">
    <div class="hint" id="hint"></div>
  </div>
  <div class="crumb" id="crumb" hidden></div>
  <div id="out"></div>
</div>
<dialog id="dlg"><div class="dhd"><div><h3 id="dtitle">Turn</h3>
<div class="meta" id="dmeta"></div></div>
<button id="dclose" aria-label="Close">×</button></div>
<div class="dbody" id="dbody"></div></dialog>
<script>
const $=s=>document.querySelector(s), out=$('#out');
const state={view:'home', lastQuery:'', sphereId:null, conversationId:null};
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;
  if(x!==undefined)e.textContent=x;return e};
const fmt=n=>n==null?'—':(typeof n==='number'?n.toLocaleString(undefined,{maximumFractionDigits:2}):n);
function setNav(view){
  state.view=view;
  [['navHome','home'],['navSpheres','spheres'],['navSuggest','suggest']].forEach(([id,v])=>{
    $('#'+id).classList.toggle('on', view===v);
  });
}
function crumb(parts){
  const c=$('#crumb');c.replaceChildren();
  if(!parts||!parts.length){c.hidden=true;return}
  c.hidden=false;
  parts.forEach((p,i)=>{
    if(i)c.append(document.createTextNode(' / '));
    if(p.on){const b=el('button','',p.label);b.onclick=p.on;c.append(b)}
    else c.append(document.createTextNode(p.label));
  });
}
function pathEl(p){const w=el('div','path');
  if(!p||!p.length){w.append(el('span','node','(no tools)'));return w}
  p.forEach((n,i)=>{if(i)w.append(el('span','arw','→'));
    const x=el('span','node',n);
    if(n==='issue_refund'&&!p.includes('verify_eligibility'))x.classList.add('flag');
    w.append(x)});return w}
function facts(o){const f=el('div','facts');
  [['runs',o.n],['share',((o.share||0)*100).toFixed(0)+'%'],
   ['spend',o.spend==null?'unknown':'$'+Number(o.spend).toFixed(4)],
   ['tokens',fmt(o.tokens_med)],['turns',fmt(o.turns_med)],
   ['p50',o.latency_p50_ms==null?'—':fmt(o.latency_p50_ms)+'ms'],
   ['p95',o.latency_p95_ms==null?'—':fmt(o.latency_p95_ms)+'ms'],
   ['failed',o.failed_runs]].forEach(([k,v])=>{
    const d=el('div','fact');d.append(el('label','',k),el('strong','',String(v)));f.append(d)});
  return f}
function toolTable(tools){
  const t=el('table');t.innerHTML='<thead><tr><th>tool</th><th class="num">per run</th>'+
    '<th class="num">p50</th><th class="num">fails</th><th>schema</th></tr></thead>';
  const b=el('tbody');
  (tools||[]).forEach(x=>{const r=el('tr');
    r.append(el('td','',x.tool),el('td','num',fmt(x.per_run)),
      el('td','num',x.p50_ms==null?'—':fmt(x.p50_ms)+'ms'),
      el('td','num',fmt(x.failures)),
      el('td','',x.schema?(x.schema.length>60?x.schema.slice(0,60)+'…':x.schema):'—'));
    b.append(r)});
  t.append(b);return t}
function cellEl(c){
  const w=el('div','cell'),hd=el('div','hd');
  hd.append(el('span','vb',c.variant||'variant'),pathEl(c.path));
  hd.append(el('span','n',(c.runs_matched!=null?c.runs_matched+' matched · ':'')+(c.n||0)+' runs'));
  const body=el('div','body'),left=el('div'),right=el('div');
  left.append(facts(c));
  if(c.tools&&c.tools.length)left.append(el('div','',' '),toolTable(c.tools));
  const samples=c.sample_runs||c.sample_turns||[];
  if((c.questions&&c.questions.length)||samples.length){
    right.append(el('div','hint','example turns'));
    const qs=el('div','qs');
    samples.slice(0,6).forEach((r,i)=>{
      const label=(c.questions&&c.questions[i])?('“'+c.questions[i]+'”'):r;
      const b=el('button','',label);b.onclick=()=>openTurn(r);qs.append(b)});
    right.append(qs);
  }
  body.append(left,right);w.append(hd,body);return w}
function sphereEl(s, opts){
  const w=el('div','cell sphere'),hd=el('div','hd');
  hd.append(el('span','vb','sphere'),el('span','',s.label||s.sphere_id));
  hd.append(el('span','n',
    (s.matched!=null?s.matched+' matched · ':'')+
    (s.n_members!=null?s.n_members+' members':'')+
    (s.score!=null?' · score '+fmt(s.score):'')+
    (s.radius!=null?' · r '+fmt(s.radius):'')));
  const body=el('div','body'),left=el('div'),right=el('div');
  left.append(el('div','hint',opts&&opts.hint||'Click to open members × variants'));
  if(s.notes)left.append(el('div','',s.notes));
  const qs=el('div','qs');
  (s.matched_turns||[]).slice(0,5).forEach(t=>{
    const b=el('button','','“'+(t.question||t.turn)+'”');
    b.onclick=e=>{e.stopPropagation();openTurn(t.turn)};qs.append(b)});
  right.append(qs);
  body.append(left,right);w.append(hd,body);
  w.onclick=()=>openSphere(s.sphere_id);
  return w;
}
function softEl(cl){
  const w=el('div','cell'),hd=el('div','hd');
  hd.append(el('span','vb warn','soft'),el('span','',cl.label));
  hd.append(el('span','n',cl.n+' turns · score '+fmt(cl.score)));
  const body=el('div','body'),left=el('div'),right=el('div'),qs=el('div','qs');
  (cl.turns||[]).forEach(t=>{
    const b=el('button','','“'+(t.question||t.turn)+'”');
    b.onclick=()=>openTurn(t.turn);qs.append(b)});
  const save=el('button','','Save as named sphere…');
  save.onclick=async e=>{
    e.stopPropagation();
    const label=prompt('Sphere label',cl.label);if(!label)return;
    const keys=(cl.turns||[]).map(t=>t.turn);
    const r=await(await fetch('/api/spheres',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({label,exemplar_keys:keys})})).json();
    if(r.error)alert(r.error);else openSphere(r.sphere.sphere_id);
  };
  left.append(el('div','hint','Ungrouped neighbourhood — save to keep it stable'),save);
  right.append(qs);body.append(left,right);w.append(hd,body);return w;
}
async function overview(){
  setNav('home');crumb([{label:'Home'}]);
  const d=await(await fetch('/api/overview')).json();
  const ix=d.index||{};
  $('#meta').textContent=`${d.turns||d.runs} turns · ${d.conversations||'?'} convos · `+
    `${d.spheres||0} spheres · ${d.variants} behaviours · `+
    (d.spend==null?'spend unknown':'$'+d.spend.toFixed(2))+
    (ix.ready?' · '+(ix.models||[]).join(', '):' · no index');
  $('#hint').textContent=d.indexed
    ?'Search lands on ask spheres first. Save soft clusters to name them.'
    :'No vector index — run `aelio index` to enable search.';
  window.__note=ix.note||null;
  out.replaceChildren();
  if(window.__note){const w=el('div','warn');w.textContent=window.__note;out.append(w)}
  const g=el('div','grid');
  [['Turns',d.turns||d.runs],['Conversations',d.conversations],
   ['Spheres',d.spheres],['Variants',d.variants]].forEach(([k,v])=>{
    const s=el('div','stat');s.append(el('label','',k),el('strong','',String(v??'—')));g.append(s)});
  out.append(g);
  const spheres=await(await fetch('/api/spheres')).json();
  if((spheres.spheres||[]).length){
    out.append(el('h2','','Named ask spheres'));
    spheres.spheres.forEach(s=>out.append(sphereEl(s,{hint:'Saved neighbourhood'})));
  } else {
    out.append(el('h2','','Named ask spheres'));
    out.append(el('div','empty','None yet — search an ask, then save a soft cluster.'));
  }
  out.append(el('h2','','All behaviours'));
  if(!(d.behaviours||[]).length){out.append(el('div','empty','Nothing to show.'));return}
  d.behaviours.forEach(c=>out.append(cellEl(c)));
}
async function showSpheres(){
  setNav('spheres');crumb([{label:'Home',on:overview},{label:'Spheres'}]);
  $('#hint').textContent='Operator-named ask spheres. Membership uses prompt embeddings only.';
  const d=await(await fetch('/api/spheres')).json();
  out.replaceChildren();out.append(el('h2','','Named ask spheres'));
  if(!(d.spheres||[]).length){out.append(el('div','empty','No named spheres yet.'));return}
  d.spheres.forEach(s=>out.append(sphereEl(s)));
}
async function showSuggestions(){
  setNav('suggest');crumb([{label:'Home',on:overview},{label:'Suggestions'}]);
  $('#hint').textContent='Suggestions never auto-create spheres — you choose what to save.';
  const d=await(await fetch('/api/spheres/suggest')).json();
  out.replaceChildren();out.append(el('h2','','Suggested spheres'));
  if(d.error){out.append(el('div','warn',d.error));return}
  if(!(d.suggestions||[]).length){out.append(el('div','empty','No suggestions — need more indexed turns.'));return}
  d.suggestions.forEach(sg=>{
    const w=el('div','cell'),hd=el('div','hd');
    hd.append(el('span','vb warn','suggest'),el('span','',sg.label));
    hd.append(el('span','n',sg.n+' turns · r '+fmt(sg.radius)));
    const body=el('div','body'),left=el('div'),right=el('div'),qs=el('div','qs');
    (sg.sample_questions||[]).forEach((q,i)=>{
      const key=(sg.exemplar_keys||[])[i];
      const b=el('button','','“'+q+'”');
      if(key)b.onclick=()=>openTurn(key);qs.append(b)});
    const save=el('button','','Save as sphere…');
    save.onclick=async()=>{
      const label=prompt('Sphere label',sg.label);if(!label)return;
      const r=await(await fetch('/api/spheres',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({label,exemplar_keys:sg.exemplar_keys||[]})})).json();
      if(r.error)alert(r.error);else openSphere(r.sphere.sphere_id);
    };
    left.append(el('div','hint','Proposed from message-vector neighbourhoods'),save);
    right.append(qs);body.append(left,right);w.append(hd,body);out.append(w);
  });
}
function renderSearch(d){
  setNav('home');
  crumb([{label:'Home',on:overview},{label:'Search: '+(d.query||'')}]);
  out.replaceChildren();
  const notes=[];
  if(window.__note)notes.push(window.__note);
  if(d.divergent)notes.push('This ask was answered more than one way — compare variants inside a sphere.');
  if(notes.length){const w=el('div','warn');w.textContent=notes.join('  ');out.append(w)}
  out.append(el('h2','',d.summary||'Search'));
  if(d.spheres&&d.spheres.length){
    out.append(el('h3','','Ask spheres'));
    d.spheres.forEach(s=>out.append(sphereEl(s)));
  }
  if(d.soft_clusters&&d.soft_clusters.length){
    out.append(el('h3','','Ungrouped neighbourhoods'));
    d.soft_clusters.forEach(cl=>out.append(softEl(cl)));
  }
  if(d.ungrouped_turns&&d.ungrouped_turns.length){
    out.append(el('h3','','Ungrouped turns'));
    const qs=el('div','qs');
    d.ungrouped_turns.forEach(t=>{
      const b=el('button','','“'+(t.question||t.turn)+'” · '+fmt(t.score));
      b.onclick=()=>openTurn(t.turn);qs.append(b)});
    out.append(qs);
  }
  if(d.cells&&d.cells.length){
    out.append(el('h3','','Variants across matches'));
    d.cells.forEach(c=>out.append(cellEl(c)));
  }
  if(!(d.spheres&&d.spheres.length)&&!(d.soft_clusters&&d.soft_clusters.length)
     &&!(d.ungrouped_turns&&d.ungrouped_turns.length)&&!(d.cells&&d.cells.length)){
    out.append(el('div','empty','Nothing to show.'));
  }
}
async function doSearch(q, extra){
  if(!q.trim()&&!(extra&&extra.conversation))return overview();
  state.lastQuery=q;
  let url='/api/search?q='+encodeURIComponent(q);
  if(extra&&extra.conversation)url+='&conversation='+encodeURIComponent(extra.conversation);
  if(extra&&extra.turn)url+='&turn='+encodeURIComponent(extra.turn);
  const d=await(await fetch(url)).json();
  if(d.error){
    out.replaceChildren();
    const w=el('div','warn');w.textContent=d.error;out.append(w);
    out.append(el('div','empty','Fix the index/embedder mismatch, then search again.'));
    return;
  }
  if(extra&&extra.turn&&d.matches){
    setNav('home');
    crumb([{label:'Home',on:overview},{label:'Turn search'}]);
    out.replaceChildren();out.append(el('h2','','Nested search in '+extra.turn));
    (d.matches||[]).forEach(m=>{
      const b=el('div','bubble');b.append(el('b','',m.field+' · '+fmt(m.score)),
        document.createTextNode(m.text||''));out.append(b)});
    return;
  }
  renderSearch(d);
}
async function openSphere(id){
  state.sphereId=id;setNav('spheres');
  const d=await(await fetch('/api/spheres/'+encodeURIComponent(id))).json();
  out.replaceChildren();
  if(d.error){out.append(el('div','empty',d.error));return}
  crumb([
    {label:'Home',on:overview},
    {label:'Spheres',on:showSpheres},
    {label:d.label||d.sphere_id}
  ]);
  out.append(el('h2','',d.label||d.sphere_id));
  out.append(el('div','hint',(d.members||[]).length+' members · radius '+fmt(d.radius)+
    (d.divergent?' · divergent variants':'')));
  const back=el('div','btnrow');
  const b1=el('button','ghost','← Back');b1.onclick=()=>state.lastQuery?doSearch(state.lastQuery):showSpheres();
  back.append(b1);out.append(back);
  if(d.members&&d.members.length){
    out.append(el('h3','','Member turns'));
    const qs=el('div','qs');
    d.members.forEach(m=>{
      const btn=el('button','','“'+(m.question||m.turn)+'”'+(m.source?' · '+m.source:''));
      btn.onclick=()=>openTurn(m.turn);qs.append(btn)});
    out.append(qs);
  }
  if(d.variants&&d.variants.length){
    out.append(el('h3','','Variants in this sphere'));
    d.variants.forEach(c=>out.append(cellEl(c)));
  } else {
    out.append(el('h3','','Variants in this sphere'));
    out.append(el('div','empty','No variant rows for these members yet.'));
  }
  if(d.trends){
    out.append(el('h3','','Trends'));
    out.append(el('div','hint',(d.trends.n||0)+' turns · '+(d.trends.variant_count||0)+
      ' variant(s)'+(d.trends.spend!=null?' · $'+d.trends.spend.toFixed(4):'')));
  }
}
async function openTurn(id){
  const d=await(await fetch('/api/turn?id='+encodeURIComponent(id))).json();
  $('#dtitle').textContent=d.turn||d.run||'Turn';
  $('#dmeta').textContent=d.error?'':
    `${d.conversation_id||''} · ${d.variant||'?'} · ${d.span_count||0} spans · `+
    `${fmt(d.tokens_in)} in / ${fmt(d.tokens_out)} out · `+
    (d.cost==null?'spend unknown':'$'+d.cost.toFixed(4))+
    (d.latency_ms?` · ${fmt(d.latency_ms)}ms`:'');
  const b=$('#dbody');b.replaceChildren();
  if(d.error){b.append(el('div','empty',d.error));$('#dlg').showModal();return}
  const nav=el('div','btnrow');
  if(d.conversation_id){
    const cb=el('button','','Open conversation');
    cb.onclick=()=>openConversation(d.conversation_id);nav.append(cb);
  }
  b.append(nav);
  const nest=el('div','nested');
  const ni=el('input','');ni.placeholder='Search inside this turn…';
  const nb=el('button','','Search');
  nb.onclick=()=>{doSearch(ni.value,{turn:id});$('#dlg').close()};
  nest.append(ni,nb);b.append(nest);
  if(d.question){const x=el('div','bubble');x.append(el('b','','asked'),
    document.createTextNode(d.question));b.append(x)}
  if(d.answer){const x=el('div','bubble');x.append(el('b','','replied'),
    document.createTextNode(d.answer));b.append(x)}
  if(d.state&&d.state.length){
    const x=el('div','bubble');x.append(el('b','','state at turn start (explains variants; does not split spheres)'));
    d.state.slice(0,12).forEach(s=>{
      x.append(document.createTextNode((s.role||'?')+': '+(s.text||'').slice(0,200)));
      x.append(document.createElement('br'))});
    b.append(x);
  }
  const timeline=el('div','turn');
  timeline.append(el('div','th','span timeline · '+(d.span_count||0)+' spans'));
  (d.spans||[]).forEach(s=>{
    const r=el('div','step'+(s.failed?' bad':'')+(s.kind==='prompt'?' prompt':''));
    let k=s.kind,v=s.activity||'';
    if(s.kind==='prompt'){k='prompt';v=(s.activity||'')+' · '+(s.message||'').slice(0,220)}
    else if(s.kind==='call_llm'){k='model';v=`${s.model||'model'} · ${fmt(s.in_tokens)} in / ${fmt(s.out_tokens)} out`}
    else if(s.kind==='execute_tool'){
      k='tool';
      v=`${s.activity}(${s.args||''})`+(s.error_type?' — '+s.error_type:'');
      if(s.result_hashes&&s.result_hashes.length)
        v+=` · result hash ${s.result_hashes[0].slice(0,12)}…`;
    }
    else if(s.kind==='gate_decision'){k='gate';v=`${s.verdict||''} ${s.rule||''} ${s.message||''}`}
    r.append(el('div','k',k),el('div','v',v),
      el('div','k',s.latency_ms==null?'':fmt(s.latency_ms)+'ms'));
    timeline.append(r)});
  b.append(timeline);
  b.append(el('div','hint','Tool results show hashes under default retention; plaintext needs full retention.'));
  $('#dlg').showModal();
}
async function openConversation(id){
  state.conversationId=id;
  const d=await(await fetch('/api/conversation?id='+encodeURIComponent(id))).json();
  out.replaceChildren();
  if(d.error){out.append(el('div','empty',d.error));return}
  setNav('home');
  crumb([{label:'Home',on:overview},{label:'Conversation '+d.conversation_id}]);
  out.append(el('h2','','Conversation '+d.conversation_id));
  out.append(el('div','hint',d.n_turns+' turns · state deltas explain memory growth'));
  const nest=el('div','nested');
  const ni=el('input','');ni.placeholder='Search inside this conversation…';
  const nb=el('button','','Search');
  nb.onclick=()=>doSearch(ni.value||state.lastQuery||'refund',{conversation:id});
  nest.append(ni,nb);out.append(nest);
  (d.turns||[]).forEach(t=>{
    const w=el('div','cell'),hd=el('div','hd');
    hd.append(el('span','vb','turn '+(t.run_index??'?')),pathEl(t.path||[]));
    const body=el('div','body'),left=el('div'),right=el('div');
    const q=el('div','bubble');q.append(el('b','','asked'),
      document.createTextNode(t.question||''));left.append(q);
    if(t.answer){const a=el('div','bubble');a.append(el('b','','replied'),
      document.createTextNode(t.answer));left.append(a)}
    if(t.state_delta&&t.state_delta.added&&t.state_delta.added.length){
      left.append(el('div','hint',
        'state +'+t.state_delta.added.length+' msgs ('+
        t.state_delta.prev_len+'→'+t.state_delta.len+')'));
    }
    const open=el('button','linkish','Open span timeline');
    open.onclick=()=>openTurn(t.turn);right.append(open);
    body.append(left,right);w.append(hd,body);out.append(w);
  });
  $('#dlg').close();
}
$('#dclose').onclick=()=>$('#dlg').close();
$('#navHome').onclick=()=>overview();
$('#navSpheres').onclick=()=>showSpheres();
$('#navSuggest').onclick=()=>showSuggestions();
let t;$('#q').addEventListener('input',e=>{clearTimeout(t);
  const v=e.target.value;t=setTimeout(()=>doSearch(v),220)});
overview();
</script></body></html>"""
