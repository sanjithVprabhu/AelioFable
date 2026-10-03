"""Workspace migration and one-time legacy import.

    aelio workspace migrate --workspace W [--from LEGACY ...] [--dry-run]
    aelio workspace restore --workspace W --backup W/backups/<stamp>

Legacy inputs are never modified. Imports are idempotent (content hash) and
default to the `redacted` retention profile. Legacy Parquet events become OTLP
spans and go through the normal crash-safe ingest, so nothing is fabricated:
no model-turn dependencies, batches or outcomes are invented — those runs show
as `inferred`/`incomplete` evidence with observed ordering only.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import time

from .catalog import CATALOG_SCHEMA_VERSION, Workspace, dumps, loads, new_id, now_ns

CHUNK_RUNS = 200


def _hash_path(path: str) -> str:
    h = hashlib.sha256()
    if os.path.isdir(path):
        for root, _, files in sorted(os.walk(path)):
            for f in sorted(files):
                p = os.path.join(root, f)
                h.update(os.path.relpath(p, path).encode())
                with open(p, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
    else:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()[:24]


def classify(path: str) -> str:
    if not os.path.exists(path):
        raise ValueError(f"{path}: does not exist")
    if path.endswith(".spheres.json"):
        return "spheres"
    if path.endswith(".jsonl") and "action" in os.path.basename(path):
        return "ledger"
    if path.endswith(".parquet") or (os.path.isdir(path) and any(
            f.endswith(".parquet") for f in os.listdir(path))):
        return "parquet"
    if os.path.isdir(path) and any(f.endswith(".json") for f in os.listdir(path)):
        return "otlp_spool"
    raise ValueError(f"{path}: not a recognised legacy input (Parquet store, OTLP JSON spool "
                     f"folder, *.spheres.json, or actions*.jsonl ledger)"
                     + ("; to import a single OTLP JSON file use Connections > Import in the "
                        "console or POST /api/v1/imports" if path.endswith(".json") else ""))


def backup(root: str) -> str:
    """Online SQLite backup of the catalog, taken before any migration or import."""
    stamp = time.strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}-{secrets.token_hex(3)}"
    dst = os.path.join(root, "backups", stamp)
    os.makedirs(dst)
    src = sqlite3.connect(os.path.join(root, "catalog.sqlite"))
    out = sqlite3.connect(os.path.join(dst, "catalog.sqlite"))
    with out:
        src.backup(out)
    row = src.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    src.close()
    out.close()
    parts = os.path.join(root, "parts")
    with open(os.path.join(dst, "manifest.json"), "w") as f:
        json.dump({"created": stamp, "schema_version": int(row[0]) if row else None,
                   "parts": sorted(os.listdir(parts)) if os.path.isdir(parts) else [],
                   "note": "restore with `aelio workspace restore`; parts are immutable and "
                           "parts not referenced by the restored catalog are removed on the "
                           "next start"}, f, indent=2)
    return dst


def _catalog_schema(path: str) -> int:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise ValueError(f"{path}: backup catalog fails integrity check: {ok}")
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.DatabaseError as e:
        raise ValueError(f"{path}: not a readable catalog backup ({e})") from e
    finally:
        con.close()


def restore(root: str, backup_dir: str) -> dict:
    """Put a backup catalog back exactly as it was taken, including its schema version.

    An older-schema backup is not reopened here, because opening it with this
    version would migrate it again; the next open does that after taking a new
    backup (`Workspace.open`), or an older aelio can open it unchanged.
    """
    src = os.path.join(backup_dir, "catalog.sqlite")
    if not os.path.exists(src):
        raise FileNotFoundError(f"{backup_dir}: no catalog.sqlite in backup")
    marker = os.path.join(root, "workspace.json")
    if not os.path.exists(marker):
        raise PermissionError(f"{root} is not an Aelio workspace")
    version = _catalog_schema(src)
    if version > CATALOG_SCHEMA_VERSION:
        raise ValueError(f"{backup_dir}: backup has schema version {version}, newer than this "
                         f"aelio supports ({CATALOG_SCHEMA_VERSION}); restore it with the "
                         f"aelio version that made it")
    target = os.path.join(root, "catalog.sqlite")
    tmp = target + ".restore"
    shutil.copy2(src, tmp)
    for ext in ("-wal", "-shm"):
        if os.path.exists(target + ext):
            os.remove(target + ext)
    os.replace(tmp, target)
    out = {"restored_from": backup_dir, "schema_version": version,
           "catalog_sha256": _sha256_file(target)}
    if version < CATALOG_SCHEMA_VERSION:
        out["note"] = (f"schema v{version} kept as backed up; starting this aelio migrates it "
                       f"to v{CATALOG_SCHEMA_VERSION} again after a new backup, and intake "
                       f"recovery then removes parts the catalog does not reference")
        out["orphan_parts_removed"] = None
        return out
    ws = Workspace.open(root, create=False)
    try:
        from .ingest import Ingestor
        rec = Ingestor(ws).recover()
    finally:
        ws.close()
    out["orphan_parts_removed"] = len(rec["orphan_parts_removed"])
    return out


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def plan(root: str, sources: list[str]) -> dict:
    exists = os.path.exists(os.path.join(root, "workspace.json"))
    cur = None
    if exists:
        con = sqlite3.connect(os.path.join(root, "catalog.sqlite"))
        try:
            row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            cur = int(row[0]) if row else 0
        finally:
            con.close()
    items = []
    for s in sources:
        kind = classify(s)
        items.append({"path": os.path.abspath(s), "kind": kind, "hash": _hash_path(s),
                      **_describe(s, kind)})
    return {"workspace": os.path.abspath(root), "exists": exists, "schema_version": cur,
            "target_schema_version": CATALOG_SCHEMA_VERSION,
            "pending_migrations": [] if cur is None else
            list(range((cur or 0) + 1, CATALOG_SCHEMA_VERSION + 1)),
            "imports": items}


def _describe(path: str, kind: str) -> dict:
    if kind == "parquet":
        from .store import read_parquet
        ev = read_parquet(path)
        cases = {e.case_id for e in ev}
        runs = {(e.case_id, e.run_index) for e in ev}
        no_msg = sum(1 for c in cases if all(e.run_index == 0 for e in ev if e.case_id == c))
        return {"events": len(ev), "cases": len(cases), "runs": len(runs),
                "ambiguous_boundaries": no_msg,
                "missing": ["aelio.task_id", "aelio.tool_batch_id", "aelio.consumes",
                            "outcomes"]}
    if kind == "otlp_spool":
        return {"files": sum(1 for f in os.listdir(path) if f.endswith(".json"))}
    if kind == "spheres":
        with open(path) as f:
            doc = json.load(f)
        return {"spheres": len(doc.get("spheres", []))}
    with open(path) as f:
        return {"entries": sum(1 for line in f if line.strip())}


def _attr(k, v):
    if isinstance(v, bool):
        return {"key": k, "value": {"boolValue": v}}
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, float):
        return {"key": k, "value": {"doubleValue": v}}
    return {"key": k, "value": {"stringValue": str(v)}}


def _hex(seed: str, n: int) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()[:n]


def legacy_docs(events) -> tuple[list[dict], dict]:
    """Group legacy events into runs and render OTLP JSON documents (chunks)."""
    runs: dict[tuple, list] = {}
    for e in events:
        runs.setdefault((e.case_id, e.run_index), []).append(e)
    aliases = {}
    spans_by_doc, cur, docs = [], [], []
    for (case, idx), evs in sorted(runs.items(), key=lambda kv: min(x.ts for x in kv[1])):
        evs.sort(key=lambda x: (x.ts, x.ts_end))
        raw_run = f"{case}#{idx}"
        trace = (evs[0].trace_id or _hex(raw_run, 32)).ljust(32, "0")[:32]
        root_id = _hex(raw_run + ":root", 16)
        t0 = min(x.ts for x in evs)
        t1 = max(x.ts_end or x.ts for x in evs)
        finished = any(x.kind == "agent_finish" for x in evs)
        base = [_attr("aelio.run_id", raw_run), _attr("aelio.session_id", case),
                _attr("aelio.legacy.case_id", case), _attr("aelio.legacy.run_index", idx)]
        root_attrs = base + [_attr("gen_ai.operation.name", "invoke_agent"),
                             _attr("aelio.adapter", "legacy_parquet")]
        if finished:
            root_attrs.append(_attr("aelio.run.status", "completed"))
        spans = [{"traceId": trace, "spanId": root_id, "name": "invoke_agent legacy",
                  "startTimeUnixNano": str(t0), "endTimeUnixNano": str(t1),
                  "attributes": root_attrs}]
        for i, e in enumerate(evs):
            if e.kind in ("agent_start", "agent_finish", "prompt"):
                continue
            sid = (e.span_id or _hex(f"{raw_run}:{i}", 16))[:16].ljust(16, "0")
            if sid == root_id:
                continue
            attrs = list(base)
            if e.kind == "call_llm":
                name = f"chat {e.model or ''}".strip()
                attrs.append(_attr("gen_ai.operation.name", "chat"))
                if e.model:
                    attrs.append(_attr("gen_ai.request.model", e.model))
                if e.provider:
                    attrs.append(_attr("gen_ai.system", e.provider))
                for k, v in (("gen_ai.usage.input_tokens", e.in_tokens),
                             ("gen_ai.usage.output_tokens", e.out_tokens)):
                    if v is not None:
                        attrs.append(_attr(k, int(v)))
            elif e.kind == "execute_tool":
                name = f"execute_tool {e.activity}"
                attrs += [_attr("gen_ai.operation.name", "execute_tool"),
                          _attr("gen_ai.tool.name", e.activity)]
            elif e.kind == "gate_decision":
                name = f"aelio.gate {e.activity}"
                attrs += [_attr("aelio.gate.verdict", e.verdict or "allow")]
                if e.rule:
                    attrs.append(_attr("aelio.policy.id", e.rule))
            else:
                name = e.kind
            sp = {"traceId": trace, "spanId": sid, "parentSpanId": root_id, "name": name,
                  "startTimeUnixNano": str(e.ts), "endTimeUnixNano": str(e.ts_end or e.ts),
                  "attributes": attrs}
            if e.outcome and str(e.outcome).lower() in ("error", "failed", "failure"):
                sp["status"] = {"code": 2, "message": "legacy outcome: error"}
            spans.append(sp)
        cur.extend(spans)
        aliases[raw_run] = case
        if len({(s["attributes"][0]["value"]["stringValue"]) for s in cur}) >= CHUNK_RUNS:
            spans_by_doc.append(cur)
            cur = []
    if cur:
        spans_by_doc.append(cur)
    for spans in spans_by_doc:
        docs.append({"resourceSpans": [{"resource": {"attributes": [
            _attr("service.name", "aelio-legacy-import")]},
            "scopeSpans": [{"scope": {"name": "aelio.migrate"}, "spans": spans}]}]})
    return docs, aliases


def run(root: str, sources: list[str], dry_run: bool = False, create: bool = True) -> dict:
    report = plan(root, sources)
    if (report["schema_version"] or 0) > CATALOG_SCHEMA_VERSION:
        raise ValueError(f"{root}: catalog schema version {report['schema_version']} is newer "
                         f"than this aelio supports ({CATALOG_SCHEMA_VERSION}); nothing was "
                         f"changed. Upgrade aelio, or restore a backup made by this version.")
    if dry_run:
        report["dry_run"] = True
        report["backup"] = None
        report["note"] = "no changes made"
        return report
    if not report["exists"] and not create:
        raise FileNotFoundError(f"{root}: no workspace (pass --create)")
    from .services import Services
    current = report["exists"] and (report["schema_version"] or 0) >= CATALOG_SCHEMA_VERSION
    pre_backup = backup(root) if current else None
    svc = Services(root, demo=False, create=True, job_workers=1)
    try:
        report["backup"] = pre_backup or svc.ws.upgrade_backup or backup(root)
        report["schema_version_after"] = svc.catalog.version()
        report["results"] = [_import(svc, item) for item in report["imports"]]
        report["identities"] = _finish_identities(svc)
    finally:
        svc.shutdown()
    report["dry_run"] = False
    return report


def _finish_identities(svc) -> dict:
    """Publish current identities before returning: this process exits next, so a
    background rebuild would be cancelled and the migrated runs left on old ids."""
    jid = svc.identity_job
    while jid and svc.jobs.get(jid)["status"] in ("pending", "running", "cancelling"):
        time.sleep(0.1)
    res = {"status": "building"}
    while res["status"] == "building":
        res = svc.assembler.rebuild_identities(stop_after=500)
    st = svc.assembler.identity_state()
    return {"status": res["status"], "generation": st["active"],
            "stale_runs": st["stale_runs"]}


def _already(svc, kind: str, h: str):
    return svc.catalog.q1("SELECT * FROM imports WHERE kind=? AND source_hash=?", (kind, h))


def _record(svc, iid, kind, name, h, status, rep):
    with svc.catalog.tx() as c:
        c.execute("INSERT INTO imports VALUES (?,?,?,?,?,?,?)",
                  (iid, kind, name[:200], h, status, dumps(rep), now_ns()))
        svc.catalog.audit(c, f"import.{kind}", "import", iid, after={"source": name, **{
            k: v for k, v in rep.items() if k in ("runs", "entries", "spheres", "documents")}})


def _import(svc, item: dict) -> dict:
    kind, path, h = item["kind"], item["path"], item["hash"]
    prev = _already(svc, kind, h)
    if prev:
        return {"path": path, "kind": kind, "import_id": prev["import_id"], "duplicate": True,
                "report": loads(prev["report"], {})}
    iid = new_id("imp")
    if kind in ("parquet", "otlp_spool"):
        ns = f"legacy{h[:8]}"
        sid = svc.ingestor.ensure_source("import", f"Legacy import {os.path.basename(path)}", ns,
                                         {"enriched_ids": False, "usage": "as recorded"})
        results = []
        if kind == "parquet":
            from .store import read_parquet
            docs, aliases = legacy_docs(read_parquet(path))
            for d in docs:
                results.append(svc.ingestor.accept(json.dumps(d).encode(), signal="traces",
                                                   source_id=sid, profile="redacted"))
            with svc.catalog.tx() as c:
                for raw in aliases:
                    c.execute("INSERT OR IGNORE INTO run_legacy_alias VALUES (?,?,?)",
                              (raw, iid, f"{ns}:{raw}"))
        else:
            for f in sorted(os.listdir(path)):
                if not f.endswith(".json"):
                    continue
                with open(os.path.join(path, f), "rb") as fh:
                    body = fh.read()
                sig = "logs" if b'"resourceLogs"' in body[:4096] else "traces"
                try:
                    results.append(svc.ingestor.accept(body, signal=sig, source_id=sid,
                                                       profile="redacted"))
                except Exception as e:  # noqa: BLE001 - recorded per file
                    results.append({"error": f"{f}: {type(e).__name__}: {str(e)[:120]}"})
        runs = sorted({r for x in results for r in x.get("runs", [])})
        rep = {"documents": len(results), "runs": len(runs),
               "errors": [x["error"] for x in results if "error" in x][:20],
               "namespace": ns, "retention": "redacted",
               "ambiguous_boundaries": item.get("ambiguous_boundaries"),
               "note": "legacy runs carry observed ordering only; no batches, dependencies, "
                       "tasks or outcomes were inferred"}
    elif kind == "spheres":
        with open(path) as f:
            doc = json.load(f)
        sug = [{"sphere_id": s.get("sphere_id"), "label": s.get("label"),
                "members": len(s.get("members", []) or []),
                "embed_model": s.get("embed_model")} for s in doc.get("spheres", [])]
        rep = {"spheres": len(sug), "suggestions": sug,
               "note": "imported as family suggestions only; no family was created"}
    else:
        entries = []
        with open(path) as f:
            for line in f:
                if line.strip():
                    try:
                        entries.append(json.loads(line))
                    except ValueError:
                        continue
        with svc.catalog.tx() as c:
            for e in entries:
                svc.catalog.audit(c, f"legacy.{e.get('action_type', 'action')}", "legacy_ledger",
                                  str(e.get("id", ""))[:120],
                                  after={k: e.get(k) for k in ("target", "mode", "status",
                                                               "insight_id", "reason")},
                                  detail={"provenance": path, "applied_at": e.get("applied_at"),
                                          "legacy_actor": e.get("actor")})
        rep = {"entries": len(entries), "note": "recorded as audit history with provenance"}
    _record(svc, iid, kind, path, h, "committed", rep)
    return {"path": path, "kind": kind, "import_id": iid, "duplicate": False, "report": rep}
