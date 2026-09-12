"""OpenAI + SQLite demo with one OTLP endpoint and a live Aelio dashboard.

Run::

    OPENAI_API_KEY=... python -m demo.shopapp.server

The process exposes three clear boundaries even though one command starts the
demo: the chat app on :8787, the Aelio OTLP/HTTP traces endpoint on :4319, and
the durable normalized Parquet store queried through DuckDB. Add ``--gate``
to enforce ``rules.yaml`` at tool dispatch.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from aelio.console import Console  # noqa: E402
from aelio.constraints import load_spec_file  # noqa: E402
from aelio.divergence import diverge  # noqa: E402
from aelio.events import LOOP_MARK, abstract, flatten  # noqa: E402
from aelio.findings import find_all  # noqa: E402
from aelio.graph import build_dfg  # noqa: E402
from aelio.index import build_index, index_path_for  # noqa: E402
from aelio.instrumentation import configure, force_flush, shutdown  # noqa: E402
from aelio.intake import IntakeServer  # noqa: E402
from aelio.store import (append_parquet, describe, duckdb_connect, parts,
                         read_parquet)  # noqa: E402
from aelio.variants import variant_table  # noqa: E402
from aelio_gate.gate import Gate  # noqa: E402

from .db import seed, summary  # noqa: E402
from .ui import CHAT_HTML, _load_dash  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SPOOL = Path(os.environ.get("AELIO_SPOOL", str(HERE / "spool")))
STORE = Path(os.environ.get("AELIO_STORE", str(HERE / "store")))
SPEC = Path(os.environ.get("AELIO_RULES", str(HERE / "rules.yaml")))
TARGETS = Path(os.environ.get("AELIO_TARGETS", str(ROOT / "demo" / "targets.json")))
LEDGER = Path(os.environ.get("AELIO_LEDGER", str(STORE / "actions.jsonl")))
MANIFEST = STORE / "manifest.json"
_analysis_cache: tuple[float, str] | None = None
USE_GATE = "--gate" in sys.argv
PORT = int(os.environ.get("SHOP_PORT", "8787"))
OTLP_PORT = int(os.environ.get("AELIO_OTLP_PORT", "4319"))
OTLP_TOKEN = os.environ.get("AELIO_OTLP_TOKEN")
RECORD_PROMPTS = os.environ.get("AELIO_RECORD_PROMPTS", "1").lower() not in {
    "0", "false", "no", "off"}
VECTORS = Path(os.environ.get("AELIO_VECTORS", index_path_for(str(STORE))))

app = FastAPI(title="Aelio observable shop", version="0.1.0")
_conversations: dict = {}
_gate = Gate(load_spec_file(str(SPEC))) if USE_GATE else None
_intake: IntakeServer | None = None
_conversation_lock = threading.Lock()
_store_lock = threading.Lock()
_stored_batches: set[str] = set()
_console: Console | None = None
_console_lock = threading.Lock()


def _load_manifest() -> None:
    global _stored_batches
    try:
        _stored_batches = set(json.loads(MANIFEST.read_text()).get("batches", []))
    except (OSError, ValueError, TypeError):
        _stored_batches = set()


def _save_manifest() -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "batches": sorted(_stored_batches)},
                              indent=2))
    os.replace(tmp, MANIFEST)


def _persist_doc(doc: dict, raw_path: str) -> None:
    """Normalize one accepted OTLP batch and append it exactly once."""
    batch = os.path.basename(raw_path)
    with _store_lock:
        if batch in _stored_batches:
            return
        events, _quality = flatten([doc])
        if events:
            append_parquet(events, str(STORE))
        _stored_batches.add(batch)
        _save_manifest()


def sync_store() -> int:
    """Backfill raw batches missed while the app was stopped."""
    SPOOL.mkdir(parents=True, exist_ok=True)
    STORE.mkdir(parents=True, exist_ok=True)
    with _store_lock:
        names = [p for p in sorted(SPOOL.glob("*.json"))
                 if p.name not in _stored_batches]
        docs, accepted = [], []
        for path in names:
            try:
                doc = json.loads(path.read_text())
                if isinstance(doc, dict):
                    docs.append(doc)
                    accepted.append(path.name)
            except (OSError, ValueError):
                continue
        if docs:
            events, _quality = flatten(docs)
            if events:
                append_parquet(events, str(STORE))
            _stored_batches.update(accepted)
            _save_manifest()
        return len(accepted)


def start_telemetry() -> int:
    """Start one OTLP endpoint and configure the app's Aelio helper to it."""
    global _intake
    SPOOL.mkdir(parents=True, exist_ok=True)
    STORE.mkdir(parents=True, exist_ok=True)
    _load_manifest()
    sync_store()
    _intake = IntakeServer(str(SPOOL), port=OTLP_PORT, token=OTLP_TOKEN,
                           keep_prompts=RECORD_PROMPTS,
                           on_batch=_persist_doc)
    _intake.serve_background()
    configure(f"http://127.0.0.1:{_intake.port}/v1/traces",
              service_name="shop-support", token=OTLP_TOKEN)
    return _intake.port


class Msg(BaseModel):
    text: str
    session: str | None = None


@app.get("/", response_class=HTMLResponse)
def chat_page() -> str:
    return CHAT_HTML


@app.get("/dashboard", response_class=HTMLResponse)
def dash_page() -> str:
    return _load_dash()


@app.get("/dashboard/console", response_class=HTMLResponse)
def dash_console() -> str:
    """Seven-screen analysis console over the live shop store (same /dashboard host)."""
    return build_analysis_console()


def _store_mtime() -> float:
    files = parts(str(STORE))
    return max((os.path.getmtime(f) for f in files), default=0.0)


def build_analysis_console(*, force: bool = False) -> str:
    """Render Overview/Cost/Reliability/Behaviour/Policy/Sessions/Actions from the store."""
    global _analysis_cache
    sync_store()
    mtime = _store_mtime()
    if not force and _analysis_cache and _analysis_cache[0] == mtime:
        return _analysis_cache[1]

    if not parts(str(STORE)):
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<title>Aelio console</title></head><body style='font:14px system-ui;"
            "padding:48px;background:#0f1412;color:#e8efe9'>"
            "<h1>No telemetry yet</h1>"
            "<p>Chat with the agent, then reopen this Console tab.</p>"
            "</body></html>"
        )
        _analysis_cache = (mtime, html)
        return html

    from aelio.dashboard import render_dashboard

    events = read_parquet(str(STORE))
    cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    findings = find_all(cases, rows)
    divergence = None
    if SPEC.exists():
        try:
            divergence = diverge(load_spec_file(str(SPEC)), cases)
        except Exception:  # noqa: BLE001
            divergence = None
    fragment = render_dashboard(
        cases, rows, findings, None, divergence,
        title="Aelio Console — shop agent",
        subtitle="live store · observe",
        ledger_path=str(LEDGER),
        spec_path=str(SPEC) if SPEC.exists() else "constraints.yaml",
        targets_path=str(TARGETS) if TARGETS.exists() else None,
        actor="you", role="owner",
    )
    html = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'></head>"
        f"<body>{fragment}</body></html>"
    )
    _analysis_cache = (mtime, html)
    return html


@app.get("/api/config")
def config():
    return {"chat_port": PORT, "otlp_port": _intake.port if _intake else OTLP_PORT,
            "otlp_path": "/v1/traces", "gated": USE_GATE,
            "model": os.environ.get("SHOP_MODEL", "gpt-4o-mini"),
            "prompt_capture": RECORD_PROMPTS,
            "store": str(STORE), "store_engine": "Parquet + DuckDB",
            "vectors": str(VECTORS),
            "indexed": VECTORS.exists(),
            "console": True,
            "analysis": "/dashboard/console"}


def _get_embedder():
    from aelio.embed import EmbeddingError, get_embedder
    prefer = os.environ.get("AELIO_EMBEDDER")
    if prefer:
        return get_embedder(prefer)
    if os.environ.get("OPENAI_API_KEY"):
        try:
            return get_embedder("openai")
        except EmbeddingError:
            pass
    return get_embedder("hashing")


def get_console() -> Console:
    """Shared ask-sphere console over the live shop store (unit=run = product turn)."""
    global _console
    with _console_lock:
        if _console is None:
            embedder = None
            if VECTORS.exists():
                try:
                    embedder = _get_embedder()
                except Exception:  # noqa: BLE001
                    embedder = None
            _console = Console(str(STORE), str(VECTORS) if VECTORS.exists() else None,
                               embedder, unit="run")
        else:
            _console.reload()
        return _console


def ensure_index(force: bool = False) -> dict:
    """Build / refresh the vector index beside the shop store."""
    if not parts(str(STORE)):
        return {"embedded": 0, "path": str(VECTORS), "error": "store empty"}
    embedder = _get_embedder()
    result = build_index(str(STORE), str(VECTORS), embedder)
    with _console_lock:
        global _console
        _console = None  # pick up new vectors on next request
    return result


@app.post("/api/index")
def api_index():
    try:
        return ensure_index()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.get("/api/search")
def api_search(q: str = "", conversation: str | None = None, turn: str | None = None,
               blend: float = 0.5):
    sync_store()
    return get_console().search(q, blend=blend, conversation=conversation, turn=turn)


@app.get("/api/turn")
def api_turn(id: str = ""):
    sync_store()
    return get_console().turn(id)


@app.get("/api/conversation")
def api_conversation(id: str = ""):
    """One chat session as ordered product-turns with state deltas."""
    sync_store()
    return get_console().conversation(id)


@app.get("/api/session")
def api_session(id: str = ""):
    """Dashboard drill-down: conversation + per-turn span timelines."""
    sync_store()
    con = get_console()
    doc = con.conversation(id)
    if doc.get("error"):
        return JSONResponse(doc, status_code=404)
    turns = []
    for t in doc.get("turns") or []:
        detail = con.turn(t["turn"])
        turns.append({**t, "spans": detail.get("spans") or [],
                      "tokens_in": detail.get("tokens_in"),
                      "tokens_out": detail.get("tokens_out"),
                      "state": detail.get("state") or [],
                      "span_count": detail.get("span_count")})
    return {**doc, "turns": turns}


@app.get("/api/spheres")
def api_spheres_list():
    return get_console().list_spheres()


@app.post("/api/spheres")
async def api_spheres_create(request: Request):
    sync_store()
    if not VECTORS.exists():
        try:
            ensure_index()
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"index required: {exc}"}, status_code=400)
    body = await request.json()
    result = get_console().create_sphere(body if isinstance(body, dict) else {})
    code = 400 if result.get("error") else 200
    return JSONResponse(result, status_code=code)


@app.get("/api/spheres/suggest")
def api_spheres_suggest():
    return get_console().suggest_spheres()


@app.get("/api/spheres/{sphere_id}")
def api_sphere_detail(sphere_id: str):
    sync_store()
    return get_console().sphere_detail(sphere_id)


@app.get("/api/shop")
def shop_state():
    return summary()


@app.post("/api/chat")
def chat(m: Msg):
    from .agent import Conversation
    if not os.environ.get("OPENAI_API_KEY"):
        return JSONResponse({"error": "OPENAI_API_KEY is not set. Export it in the "
                                      "terminal that starts this app."}, status_code=400)
    text = m.text.strip()
    if not text:
        return JSONResponse({"error": "message is empty"}, status_code=400)
    with _conversation_lock:
        convo = _conversations.get(m.session or "")
        if convo is None:
            convo = Conversation(gate=_gate)
            _conversations[convo.id] = convo
    try:
        result = convo.send(text)
        force_flush()
        return result
    except Exception as exc:  # noqa: BLE001 - surface SDK/API errors to demo UI
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.post("/api/new")
def new_chat():
    from .agent import Conversation
    convo = Conversation(gate=_gate)
    with _conversation_lock:
        _conversations[convo.id] = convo
    return {"session": convo.id}


def build_stats() -> dict:
    """Build the dashboard exclusively from the durable normalized store."""
    sync_store()
    files = parts(str(STORE))
    intake = {"batches": _intake.received if _intake else len(_stored_batches),
              "redacted": _intake.attrs_redacted if _intake else 0,
              "errors": _intake.callback_errors if _intake else 0,
              "port": _intake.port if _intake else OTLP_PORT}
    if not files:
        return {"cases": 0, "events": 0, "variants": [], "sessions": [],
                "findings": [], "rules": [], "edges": [], "tools": [],
                "prompts": 0, "prompt_capture": RECORD_PROMPTS,
                "tokens": {"in": 0, "out": 0, "total": 0}, "spend": None,
                "waiting": True, "intake": intake, "gated": USE_GATE,
                "store": {"engine": "Parquet + DuckDB", "parts": 0,
                          "events": 0, "bytes": 0},
                "gate": {"decisions": 0, "blocked": 0, "recent": []}}

    events = read_parquet(str(STORE))
    cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    dfg = build_dfg(cases)
    findings = find_all(cases, rows)
    div = diverge(load_spec_file(str(SPEC)), cases)
    gate_events = [e for e in events if e.kind == "gate_decision"]
    prompt_events = [e for e in events if e.kind == "prompt" and e.message]
    tok_in = sum(e.in_tokens or 0 for e in events)
    tok_out = sum(e.out_tokens or 0 for e in events)
    known_costs = [c.cost for c in cases if c.cost is not None]
    all_costs_known = len(known_costs) == len(cases)
    tool_counts: dict[str, int] = {}
    for event in events:
        if event.kind == "execute_tool":
            tool_counts[event.activity] = tool_counts.get(event.activity, 0) + 1
    meta = describe(str(STORE))
    meta["engine"] = "Parquet + DuckDB"

    return {
        "cases": len(cases), "events": len(events), "waiting": False,
        "prompts": len(prompt_events), "prompt_capture": RECORD_PROMPTS,
        "tokens": {"in": tok_in, "out": tok_out, "total": tok_in + tok_out},
        "spend": round(sum(known_costs), 6) if all_costs_known else None,
        "intake": intake, "store": meta,
        "variants": [{"id": r.variant_id, "path": list(r.path), "n": r.n,
                      "share": r.share, "med_tokens": r.med_tokens,
                      "p95_tokens": r.p95_tokens,
                      "spend": round(r.spend, 6) if r.spend_known else None}
                     for r in rows],
        "edges": [{"from": a, "to": b, "n": round(n)}
                  for (a, b), n in sorted(dfg.edges.items(),
                                          key=lambda kv: -kv[1])[:16]],
        "tools": [{"name": name, "calls": count}
                  for name, count in sorted(tool_counts.items(),
                                            key=lambda item: (-item[1], item[0]))],
        "findings": [{"sev": f.severity, "title": f.title, "detail": f.detail}
                     for f in findings],
        "rules": [{"id": r.rule.id, "stmt": r.rule.describe(),
                   "applicable": r.applicable, "violations": len(r.violations),
                   "held": r.held_ratio} for r in div.declared],
        "gate": {"decisions": len(gate_events),
                 "blocked": len([e for e in gate_events if e.verdict == "block"]),
                 "recent": [{"tool": e.activity, "rule": e.rule,
                              "msg": e.message, "verdict": e.verdict}
                            for e in gate_events[-8:]]},
        "sessions": [{"id": c.case_id, "path": list(c.path),
                      "tokens": c.tokens, "cost": c.cost,
                      "llm_steps": c.llm_steps,
                      "tool_calls": len(c.raw_path),
                      "prompts": [{"role": e.activity.removeprefix("prompt:"),
                                   "text": e.message, "ts": e.ts}
                                  for e in c.events
                                  if e.kind == "prompt" and e.message],
                      "outcome": c.outcome,
                      "last_ts": max((e.ts for e in c.events), default=0)}
                     for c in sorted(cases,
                                     key=lambda c: max((e.ts for e in c.events),
                                                       default=0), reverse=True)[:30]],
        "gated": USE_GATE,
    }


def build_variant_detail(variant_id: str) -> dict | None:
    """Return a selected variant as a directed graph plus all member runs."""
    if not parts(str(STORE)):
        return None
    cases = abstract(read_parquet(str(STORE)))
    row = next((r for r in variant_table(cases, sort="frequency")
                if r.variant_id == variant_id), None)
    if row is None:
        return None
    members = [c for c in cases if c.path == row.path]
    nodes = [{"id": "start", "label": "Start", "kind": "start"}]
    for index, activity in enumerate(row.path, 1):
        nodes.append({"id": f"step-{index}",
                      "label": activity.removesuffix(LOOP_MARK),
                      "kind": "tool",
                      "loop": activity.endswith(LOOP_MARK)})
    nodes.append({"id": "end", "label": "End", "kind": "end"})
    edges = []
    for source, target in zip(nodes, nodes[1:]):
        edges.append({"from": source["id"], "to": target["id"],
                      "from_label": source["label"],
                      "to_label": target["label"],
                      "direction": "forward", "count": len(members)})
    retries = sum(c.repeats for c in members)
    for node in nodes:
        if node.get("loop"):
            edges.append({"from": node["id"], "to": node["id"],
                          "from_label": node["label"],
                          "to_label": node["label"],
                          "direction": "retry", "count": retries})
    return {
        "id": row.variant_id, "path": list(row.path), "runs": row.n,
        "share": row.share, "median_tokens": row.med_tokens,
        "p95_tokens": row.p95_tokens, "nodes": nodes, "edges": edges,
        "sessions": [{"id": c.case_id, "tokens": c.tokens,
                      "tool_calls": len(c.raw_path), "outcome": c.outcome,
                      "raw_path": list(c.raw_path),
                      "prompts": [{"role": e.activity.removeprefix("prompt:"),
                                   "text": e.message, "ts": e.ts}
                                  for e in c.events
                                  if e.kind == "prompt" and e.message]}
                     for c in sorted(members, key=lambda c: c.case_id)],
        "prompt_capture": RECORD_PROMPTS,
    }


@app.get("/api/variants/{variant_id}")
def variant_detail(variant_id: str):
    detail = build_variant_detail(variant_id)
    if detail is None:
        return JSONResponse({"error": "variant not found"}, status_code=404)
    return detail


@app.get("/api/stats")
def stats():
    return build_stats()


@app.get("/api/live")
async def live():
    """Server-sent dashboard snapshots; reconnect is automatic in browsers."""
    async def stream():
        while True:
            yield f"data: {json.dumps(build_stats(), separators=(',', ':'))}\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.post("/api/store")
def persist():
    added = sync_store()
    return {"new_batches": added, **(describe(str(STORE)) if parts(str(STORE))
                                      else {"events": 0, "parts": 0})}


@app.get("/api/query")
def query(sql: str = "SELECT activity, count(*) AS calls FROM events "
                     "WHERE kind='execute_tool' GROUP BY 1 ORDER BY calls DESC"):
    """Read-only SQL over the durable store; capped for safe browser display."""
    statement = sql.strip()
    lowered = statement.lower()
    if not lowered.startswith(("select ", "with ")) or ";" in statement.rstrip(";"):
        return JSONResponse({"error": "only one SELECT/WITH statement is allowed"},
                            status_code=400)
    if not parts(str(STORE)):
        return JSONResponse({"error": "store is empty"}, status_code=404)
    con = duckdb_connect(str(STORE))
    try:
        cur = con.execute(statement)
        cols = [d[0] for d in cur.description]
        return {"columns": cols, "rows": [list(r) for r in cur.fetchmany(200)]}
    except Exception as exc:  # noqa: BLE001 - SQL error is the API response
        return JSONResponse({"error": str(exc)}, status_code=400)
    finally:
        con.close()


def stop_services():
    shutdown()
    if _intake:
        _intake.shutdown()


def main() -> int:
    import uvicorn
    db_path = seed()
    otlp_port = start_telemetry()
    print(f"\n  shop db     {db_path}  ({summary()['orders']} orders)")
    print(f"  event store {STORE}  (Parquet + DuckDB)")
    print(f"  aelio OTLP  http://127.0.0.1:{otlp_port}/v1/traces")
    print(f"  gate        {'ON — ' + str(SPEC) if USE_GATE else 'off (observe only)'}")
    print(f"  prompts     {'stored locally' if RECORD_PROMPTS else 'not captured'}")
    print(f"  chat        http://127.0.0.1:{PORT}/")
    print(f"  dashboard   http://127.0.0.1:{PORT}/dashboard  "
          f"(live · explore · console)")
    # Refresh the vector index in the background so search works without a
    # separate `aelio console` process.
    def _index_bg():
        try:
            result = ensure_index()
            print(f"  index       {result.get('path')}  (+{result.get('embedded', 0)} vectors)")
        except Exception as exc:  # noqa: BLE001
            print(f"  index       skipped — {exc}")
    threading.Thread(target=_index_bg, daemon=True).start()
    if not os.environ.get("OPENAI_API_KEY"):
        print("\n  ! OPENAI_API_KEY is not set — UI starts, live model calls stay disabled\n")
    else:
        print(f"  model       {os.environ.get('SHOP_MODEL', 'gpt-4o-mini')}\n")
    try:
        uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
    finally:
        stop_services()
    return 0


if __name__ == "__main__":
    sys.exit(main())
