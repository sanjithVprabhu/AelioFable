"""Migration / restore drill on a disposable copy of an existing (older-schema) workspace.

    python scripts/migration_drill.py --source out/acceptance \
        --out out/repair-acceptance/run2/migration-drill [--evidence out/repair-acceptance/run2]

The source is opened read-only through SQLite's online backup API (safe while a
server is using it) and is never written. Every mutation happens on copies under
`--out`, through the installed CLI (`python -m aelio workspace ...`):

  copy -> legacy fixture rows -> dry run (no change) -> migrate (backup, schema
  upgrade, counts/references preserved, stale activation paused, names-only
  checkpoint interrupted) -> old variant / evaluation / activation views (API
  and Chromium) -> interrupted and
  repeated identity rebuild on a second copy (same result as the uninterrupted
  one) -> restore (byte- and content-identical to the backup, old schema kept)
  -> re-migration -> newer-schema copy refused with a diagnostic -> `aelio serve`
  on an untouched old copy backs it up before upgrading.

Writes `<out>/report.json` (and `<evidence>/migration.json`) with per-step results
and the source manifest digest; exits 1 if any step fails.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

from release_evidence import source_manifest  # noqa: E402
from aelio.catalog import CATALOG_SCHEMA_VERSION as CURRENT  # noqa: E402

PRESERVED = ("runs", "tasks", "sessions", "evaluations", "workflows", "experiments",
             "activations", "checkpoints", "receipts", "families", "event_index", "parts")
FIXTURE_LABEL = "migration drill legacy fixture (disposable copy only)"


class Drill:
    def __init__(self, out: str):
        self.out = out
        self.steps: list[dict] = []
        self.commands: list[dict] = []

    def step(self, sid: str, ok: bool, detail) -> bool:
        self.steps.append({"id": sid, "ok": bool(ok), "detail": detail})
        print(f"[{'ok' if ok else 'FAIL'}] {sid}: {json.dumps(detail, default=str)[:300]}",
              flush=True)
        return ok

    def cli(self, *args: str, timeout: int = 600) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-m", "aelio", *args]
        env = {**os.environ, "PYTHONPATH": ROOT}
        t0 = time.time()
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        self.commands.append({"cmd": " ".join(cmd[1:]), "exit_code": proc.returncode,
                              "duration_s": round(time.time() - t0, 2)})
        return proc


# -- read-only helpers --------------------------------------------------------
def ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def columns(path: str) -> dict[str, list[str]]:
    con = ro(path)
    try:
        return {t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")] for t in tables(con)}
    finally:
        con.close()


def tables(con) -> list[str]:
    return [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND "
                                      "name NOT LIKE 'sqlite_%' ORDER BY name")]


def counts(path: str) -> dict:
    con = ro(path)
    try:
        return {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables(con)}
    finally:
        con.close()


def schema(path: str) -> int:
    con = ro(path)
    try:
        return int(con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    finally:
        con.close()


def logical_digest(path: str) -> str:
    """Content digest over every table's rows (independent of page layout)."""
    con = ro(path)
    h = hashlib.sha256()
    try:
        for t in tables(con):
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
            h.update(f"{t}:{','.join(cols)}\n".encode())
            rows = sorted(repr(tuple(r)) for r in con.execute(f'SELECT * FROM "{t}"'))
            for r in rows:
                h.update(r.encode())
    finally:
        con.close()
    return h.hexdigest()


def file_sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def q(path: str, sql: str, params=()) -> list[dict]:
    con = ro(path)
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


# -- drill steps --------------------------------------------------------------
def consistent_copy(src_root: str, dst_root: str) -> dict:
    os.makedirs(dst_root)
    src = sqlite3.connect(f"file:{os.path.join(src_root, 'catalog.sqlite')}?mode=ro", uri=True)
    dst = sqlite3.connect(os.path.join(dst_root, "catalog.sqlite"))
    with dst:
        src.backup(dst)
    src.close()
    dst.execute("PRAGMA journal_mode=DELETE")
    ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    dst.close()
    copied = []
    for name in ("parts", "demo", "spool", "staging"):
        p = os.path.join(src_root, name)
        if os.path.isdir(p):
            shutil.copytree(p, os.path.join(dst_root, name))
            copied.append(name)
    shutil.copy2(os.path.join(src_root, "workspace.json"), dst_root)
    return {"integrity": ok, "dirs": copied}


def seed_legacy(root: str) -> dict:
    """Add Run-1-format rows the source lacks: a validated version whose active
    activation cites an experiment report without evidence contracts, and a
    names-only waiting checkpoint. Only the disposable copy is touched."""
    db = os.path.join(root, "catalog.sqlite")
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    with con:
        wf = con.execute("SELECT workflow_id, version, content_hash FROM workflows "
                         "ORDER BY created_ns LIMIT 1").fetchone()
        if wf is None:
            raise SystemExit("source has no workflow to attach the legacy activation to")
        con.execute("UPDATE workflows SET status='validated', validation=? WHERE workflow_id=? "
                    "AND version=?", (json.dumps({"valid": True, "errors": [],
                                                  "content_hash": wf["content_hash"]}),
                                      wf["workflow_id"], wf["version"]))
        now = time.time_ns()
        report = {"quality_gate": {"passed": True, "reasons": []},
                  "candidate_content_hash": wf["content_hash"], "evidence_label": FIXTURE_LABEL}
        con.execute("INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("exp_drill_legacy", FIXTURE_LABEL, "recommendations-holdout", "holdout",
                     "agent:sequential", f"workflow:{wf['workflow_id']}@{wf['version']}",
                     "recommendation_correctness_v1", "fixture", "{}", "{}", None, "completed",
                     json.dumps(report), now, 0))
        con.execute("INSERT INTO activations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("act_drill_legacy", wf["workflow_id"], wf["version"],
                     json.dumps({"families": ["recommendation"], "agents": ["demo-shop-agent"],
                                 "fixture_only": True, "mode": "controlled"}),
                     100, "salt", "exp_drill_legacy", "active", None, now, None, "drill"))
        task = con.execute("SELECT task_id, run_id FROM runs WHERE task_id IS NOT NULL "
                           "LIMIT 1").fetchone()
        con.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?,?,?,?,?)",
                    ("wfr_drill_legacy", task["task_id"], task["run_id"], wf["workflow_id"],
                     wf["version"], "waiting", json.dumps(["search_catalog"]), "ask", now))
    con.close()
    return {"workflow": f"{wf['workflow_id']}@{wf['version']}", "activation": "act_drill_legacy",
            "experiment": "exp_drill_legacy", "checkpoint": "wfr_drill_legacy",
            "checkpoint_task": task["task_id"], "label": FIXTURE_LABEL}


INTERRUPT_CHILD = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[2])
from aelio.catalog import Workspace
from aelio.ingest import Ingestor
from aelio.assembly import Assembler
ws = Workspace.open(sys.argv[1], create=False)
asm = Assembler(ws, Ingestor(ws))
res = asm.rebuild_identities(batch=10, stop_after=int(sys.argv[3]),
                             progress=lambda d, t: print(f"staged {d}/{t}", flush=True))
print("STATE", res["status"], res.get("generation"), flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""


def run(source: str, out: str, evidence: str | None) -> int:
    source, out = os.path.abspath(source), os.path.abspath(out)
    if out.startswith(source + os.sep) or out == source:
        raise SystemExit("--out must be outside the source workspace")
    if not os.path.exists(os.path.join(source, "workspace.json")):
        raise SystemExit(f"{source} is not an Aelio workspace")
    if os.path.exists(out):
        shutil.rmtree(out)
    os.makedirs(out)
    man = source_manifest()
    d = Drill(out)
    t0 = time.time()
    src_cat = os.path.join(source, "catalog.sqlite")
    src_before = {"schema": schema(src_cat), "counts": counts(src_cat)}

    A, B, C = (os.path.join(out, n) for n in ("copy-a", "copy-b", "copy-c"))
    cp = consistent_copy(source, A)
    d.step("consistent_copy", cp["integrity"] == "ok" and counts(os.path.join(A, "catalog.sqlite"))
           ["runs"] == src_before["counts"]["runs"],
           {**cp, "source_schema": src_before["schema"], "source_runs":
            src_before["counts"]["runs"], "method": "sqlite online backup from a read-only "
            "connection"})
    d.step("source_is_older_schema", src_before["schema"] < 9,
           {"schema": src_before["schema"]})
    fixture = seed_legacy(A)
    d.step("legacy_fixture_rows", True, fixture)

    cat = os.path.join(A, "catalog.sqlite")
    pre = {"schema": schema(cat), "counts": counts(cat), "logical": logical_digest(cat),
           "file": file_sha(cat)}
    pre_runs = {r["run_id"]: r for r in q(cat, "SELECT run_id, task_id, exec_variant, "
                                          "tool_variant FROM runs")}
    pre_evals = {r["evaluation_id"]: r for r in q(cat, "SELECT evaluation_id, task_id, run_id, "
                                                  "result, evaluator_version FROM evaluations")}
    pre_parts = sorted(os.listdir(os.path.join(A, "parts")))
    old_exec = sorted({r["exec_variant"] for r in pre_runs.values() if r["exec_variant"]})
    shutil.copytree(A, B)
    shutil.copytree(A, C)
    D = os.path.join(out, "copy-d")
    shutil.copytree(A, D)

    # dry run
    proc = d.cli("workspace", "migrate", "--workspace", A, "--dry-run")
    dry = json.loads(proc.stdout) if proc.returncode == 0 else {}
    d.step("dry_run_changes_nothing",
           proc.returncode == 0 and dry.get("dry_run") is True
           and dry.get("pending_migrations") == list(range(pre["schema"] + 1, 10))
           and logical_digest(cat) == pre["logical"] and file_sha(cat) == pre["file"]
           and no_backups(A),
           {"exit": proc.returncode, "pending": dry.get("pending_migrations"),
            "file_unchanged": file_sha(cat) == pre["file"]})

    # real migration
    proc = d.cli("workspace", "migrate", "--workspace", A)
    mig = json.loads(proc.stdout) if proc.returncode == 0 else {}
    bdir = mig.get("backup") or ""
    bcat = os.path.join(bdir, "catalog.sqlite")
    bman = json.load(open(os.path.join(bdir, "manifest.json"))) if bdir else {}
    d.step("migrate_takes_backup_first",
           proc.returncode == 0 and os.path.exists(bcat) and bman.get("schema_version") ==
           pre["schema"] and logical_digest(bcat) == pre["logical"],
           {"exit": proc.returncode, "backup": os.path.relpath(bdir, out) if bdir else None,
            "backup_schema": bman.get("schema_version"),
            "backup_content_equals_pre": bool(bdir) and logical_digest(bcat) == pre["logical"],
            "stderr": proc.stderr[-300:]})
    post = counts(cat)
    d.step("schema_upgraded", schema(cat) == CURRENT and mig.get("schema_version_after") == CURRENT,
           {"before": pre["schema"], "after": schema(cat)})
    fresh_cat = os.path.join(out, "fresh-schema", "catalog.sqlite")
    os.makedirs(os.path.dirname(fresh_cat), exist_ok=True)
    from aelio.catalog import Catalog
    Catalog(fresh_cat)
    want, got = columns(fresh_cat), columns(cat)
    gaps = {t: sorted(set(cols) - set(got.get(t, []))) for t, cols in want.items()
            if set(cols) - set(got.get(t, []))}
    repair = ("operations", "receipts", "workflow_executions", "identity_generations",
              "variant_aliases", "snapshots", "snapshot_rows", "search_indexes",
              "search_documents")
    d.step("migrated_schema_matches_fresh", not gaps and all(t in got for t in repair)
           and "coverage" in got.get("evaluations", []),
           {"tables": len(want), "missing_tables_or_columns": gaps,
            "repair_tables": {t: len(got.get(t, [])) for t in repair},
            "evaluations_coverage_column": "coverage" in got.get("evaluations", [])})
    diffs = {t: [pre["counts"].get(t), post.get(t)] for t in PRESERVED
             if pre["counts"].get(t) != post.get(t)}
    d.step("counts_preserved", not diffs,
           {"preserved_tables": {t: post.get(t) for t in PRESERVED}, "differences": diffs,
            "grown": {t: [pre["counts"].get(t), post[t]] for t in post
                      if t not in PRESERVED and pre["counts"].get(t) != post[t]}})
    runs_after = {r["run_id"]: r for r in q(cat, "SELECT run_id, task_id, exec_variant, "
                                            "identity_status FROM runs")}
    evals_after = {r["evaluation_id"]: r for r in q(
        cat, "SELECT evaluation_id, task_id, run_id, result, evaluator_version, coverage, "
        "answer_hash FROM evaluations")}
    ref_ok = (set(runs_after) == set(pre_runs)
              and all(runs_after[k]["task_id"] == v["task_id"] for k, v in pre_runs.items())
              and all({x: evals_after[k][x] for x in v} == v for k, v in pre_evals.items())
              and sorted(os.listdir(os.path.join(A, "parts"))) == pre_parts)
    d.step("references_preserved", ref_ok,
           {"runs": len(runs_after), "evaluations": len(evals_after), "parts": len(pre_parts)})
    from aelio import evgraph
    stale_ids = [k for k, r in runs_after.items()
                 if not r["exec_variant"].startswith((f"{evgraph.EXEC_PREFIX}_",
                                                      f"{evgraph.EXEC_PREFIX}u_"))]
    aliases = q(cat, "SELECT old_variant, COUNT(*) n FROM variant_aliases GROUP BY old_variant")
    alias_ids = {a["old_variant"] for a in aliases}
    d.step("identities_rebuilt_with_aliases",
           not stale_ids and set(old_exec) <= alias_ids,
           {"old_exec_variants": len(old_exec), "aliased_old_ids": len(alias_ids),
            "stale_runs": len(stale_ids),
            "identity_status": _tally(r["identity_status"] for r in runs_after.values())})
    ck = q(cat, "SELECT status, reason FROM checkpoints WHERE wf_run_id='wfr_drill_legacy'")
    d.step("names_only_checkpoint_interrupted",
           bool(ck) and ck[0]["status"] == "interrupted" and "legacy" in (ck[0]["reason"] or ""),
           ck[0] if ck else None)
    act = q(cat, "SELECT status FROM activations WHERE activation_id='act_drill_legacy'")
    aud = q(cat, "SELECT detail FROM audit WHERE action='workflow.pause_for_review' AND "
            "entity_id='act_drill_legacy'")
    d.step("stale_activation_paused_for_review",
           bool(act) and act[0]["status"] == "paused" and bool(aud)
           and "stale evidence" in aud[0]["detail"],
           {"status": act[0]["status"] if act else None,
            "reason": json.loads(aud[0]["detail"])["reason"][:240] if aud else None})

    _services_views(d, A, fixture, pre_runs, old_exec, pre_evals)

    # interrupted + repeated rebuild on the second copy
    bdb = os.path.join(B, "catalog.sqlite")
    child = subprocess.Popen([sys.executable, "-c", INTERRUPT_CHILD, B, ROOT,
                              str(max(1, len(pre_runs) // 4))],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    cout, cerr = child.communicate(timeout=600)
    gen = q(bdb, "SELECT generation, status FROM identity_generations WHERE status='building'")
    staged = q(bdb, "SELECT COUNT(*) n FROM identity_stage")[0]["n"]
    untouched = q(bdb, "SELECT COUNT(*) n FROM runs WHERE exec_variant LIKE 'exv2%'")[0]["n"]
    d.step("rebuild_killed_mid_staging",
           child.returncode == -signal.SIGKILL and bool(gen) and staged > 0
           and untouched == len([r for r in pre_runs.values()
                                 if (r["exec_variant"] or "").startswith("exv2")]),
           {"exit": child.returncode, "building_generation": gen[0]["generation"] if gen
            else None, "staged_runs": staged, "runs_still_on_old_identity": untouched,
            "stdout": cout.strip().splitlines()[-2:], "stderr": cerr[-200:]})
    proc = d.cli("workspace", "rebuild-identities", "--workspace", B, "--batch", "25")
    published = q(bdb, "SELECT generation, status FROM identity_generations WHERE "
                  "status='active'")
    b_runs = {r["run_id"]: r["exec_variant"] for r in q(bdb, "SELECT run_id, exec_variant "
                                                        "FROM runs")}
    same = b_runs == {k: v["exec_variant"] for k, v in runs_after.items()}
    d.step("resumed_rebuild_publishes_same_generation",
           proc.returncode == 0 and bool(gen) and bool(published)
           and published[0]["generation"] == gen[0]["generation"] and same,
           {"exit": proc.returncode, "published_generation": published[0]["generation"]
            if published else None, "matches_uninterrupted_copy": same,
            "tail": proc.stdout.strip().splitlines()[-1:]})
    proc = d.cli("workspace", "rebuild-identities", "--workspace", B)
    d.step("repeated_rebuild_is_noop", proc.returncode == 0 and '"current"' in proc.stdout,
           {"exit": proc.returncode, "tail": proc.stdout.strip().splitlines()[:1]})

    # restore
    proc = d.cli("workspace", "restore", "--workspace", A, "--backup", bdir)
    res = json.loads(proc.stdout) if proc.returncode == 0 else {}
    d.step("restore_returns_pre_migration_state",
           proc.returncode == 0 and res.get("schema_version") == pre["schema"]
           and schema(cat) == pre["schema"] and logical_digest(cat) == pre["logical"]
           and file_sha(cat) == file_sha(bcat),
           {"exit": proc.returncode, "schema": schema(cat),
            "content_equals_pre": logical_digest(cat) == pre["logical"],
            "file_equals_backup": file_sha(cat) == file_sha(bcat), "note": res.get("note"),
            "stderr": proc.stderr[-200:]})
    proc = d.cli("workspace", "migrate", "--workspace", A)
    again = json.loads(proc.stdout) if proc.returncode == 0 else {}
    d.step("re_migration_after_restore",
           proc.returncode == 0 and schema(cat) == CURRENT and again.get("backup") != bdir
           and counts(cat)["runs"] == pre["counts"]["runs"],
           {"exit": proc.returncode, "schema": schema(cat), "runs": counts(cat)["runs"]})

    # newer schema refused
    cdb = os.path.join(C, "catalog.sqlite")
    con = sqlite3.connect(cdb)
    with con:
        con.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    con.close()
    before_c = logical_digest(cdb)
    proc = d.cli("workspace", "migrate", "--workspace", C)
    d.step("newer_schema_rejected_with_diagnostic",
           proc.returncode == 2 and "newer than this aelio" in proc.stderr
           and logical_digest(cdb) == before_c and no_backups(C),
           {"exit": proc.returncode, "stderr": proc.stderr.strip()[-240:]})

    _serve_backs_up_first(d, D, pre)

    src_after = {"schema": schema(src_cat), "runs": counts(src_cat)["runs"]}
    d.step("source_not_modified", src_after["schema"] == src_before["schema"],
           {"note": "opened read-only (mode=ro) only; a live server may append new telemetry",
            "before": {"schema": src_before["schema"], "runs": src_before["counts"]["runs"]},
            "after": src_after})

    status = "pass" if all(s["ok"] for s in d.steps) else "fail"
    rep = {"tool": "migration_drill", "status": status, "source_digest": man["digest"],
           "source_workspace": source, "out": out, "duration_s": round(time.time() - t0, 1),
           "pre": {k: pre[k] for k in ("schema", "logical", "file")},
           "commands": d.commands, "steps": d.steps,
           "output": {"out": os.path.abspath(out),
                      "evidence": os.path.abspath(evidence) if evidence else None}}
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(rep, f, indent=2, default=str)
    if evidence:
        os.makedirs(evidence, exist_ok=True)
        with open(os.path.join(evidence, "migration.json"), "w") as f:
            json.dump(rep, f, indent=2, default=str)
    print(f"migration drill: {status} ({sum(s['ok'] for s in d.steps)}/{len(d.steps)} steps)")
    return 0 if status == "pass" else 1


def _serve_backs_up_first(d: Drill, root: str, pre: dict) -> None:
    """`aelio serve` on an untouched older-schema copy backs it up before upgrading."""
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    cmd = [sys.executable, "-m", "aelio", "serve", "--workspace", root, "--port", str(port)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, "PYTHONPATH": ROOT})
    lines: list[str] = []
    deadline = time.time() + 120
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        lines.append(line.rstrip())
        if "Application startup complete" in line:
            break
    proc.send_signal(signal.SIGINT)
    try:
        rest, _ = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        rest, _ = proc.communicate()
    lines += (rest or "").splitlines()
    d.commands.append({"cmd": " ".join(cmd[1:]), "exit_code": proc.returncode})
    bdirs = sorted(os.listdir(os.path.join(root, "backups")))
    bcat = os.path.join(root, "backups", bdirs[0], "catalog.sqlite") if bdirs else ""
    d.step("serve_backs_up_before_upgrading",
           any("Application startup complete" in x for x in lines) and len(bdirs) == 1
           and schema(bcat) == pre["schema"] and logical_digest(bcat) == pre["logical"]
           and schema(os.path.join(root, "catalog.sqlite")) == CURRENT,
           {"backups": bdirs, "backup_schema": schema(bcat) if bcat else None,
            "backup_content_equals_pre": bool(bcat) and logical_digest(bcat) == pre["logical"],
            "schema_after_start": schema(os.path.join(root, "catalog.sqlite")),
            "log": [x for x in lines if "schema" in x or "error" in x.lower()][:3]})


def no_backups(root: str) -> bool:
    p = os.path.join(root, "backups")
    return not os.path.isdir(p) or not os.listdir(p)


def _tally(it) -> dict:
    out: dict = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return out


def _services_views(d: Drill, root: str, fixture: dict, pre_runs: dict, old_exec: list,
                    pre_evals: dict) -> None:
    """Open the migrated copy through the application and read the old evidence."""
    from fastapi.testclient import TestClient

    from aelio.app import create_app
    from aelio.services import Services
    svc = Services(root, create=False, job_workers=1)
    try:
        client = TestClient(create_app(root, services=svc))
        wid, ver = fixture["workflow"].split("@")
        review = svc.activation_review(wid, int(ver))
        d.step("old_activation_cannot_requalify",
               not review["can_activate"] and any("stale evidence" in p
                                                  for p in review["problems"]),
               {"problems": review["problems"]})
        multi = sorted(old_exec, key=lambda v: -sum(
            1 for r in pre_runs.values() if r["exec_variant"] == v))
        old = multi[0]
        split = svc.analytics.variant_split(old)
        members = sum(1 for r in pre_runs.values() if r["exec_variant"] == old)
        detail = svc.analytics.variant_detail(old, {})
        api = client.get(f"/api/v1/variants/{old}")
        body = (api.json().get("data") or {}) if api.status_code == 200 else {}
        api_cands = sorted((c["variant_id"], c["runs"]) for c in body.get("candidates") or [])
        want = sorted((c["variant_id"], c["runs"]) for c in split["candidates"]) if split else []
        split = split or {"split": None, "candidates": []}
        d.step("old_variant_link_explains_split",
               split["split"] is True and len(split["candidates"]) > 1
               and sum(c["runs"] for c in split["candidates"]) == members
               and detail and detail.get("superseded") is True and api.status_code == 200
               and body.get("variant_id") == old and body.get("superseded") is True
               and body.get("split") is True and api_cands == want
               and "does not pick" in (body.get("explanation") or ""),
               {"old_id": old, "member_runs": members, "split": split.get("split"),
                "candidates": [(c["variant_id"], c["runs"]) for c in split["candidates"]],
                "api_status": api.status_code, "api_split": body.get("split"),
                "api_candidates": api_cands})
        sample = next(iter(pre_evals.values()))
        t = client.get(f"/api/v1/tasks/{sample['task_id']}")
        body = t.json()["data"] if t.status_code == 200 else {}
        evs = [e for e in (body.get("evaluations") or []) if e.get("evaluation_id") ==
               sample["evaluation_id"]]
        cov = evs[0].get("coverage") if evs else "absent"
        d.step("old_evaluation_inspectable_without_visible_coverage",
               t.status_code == 200 and bool(evs) and evs[0]["result"] == sample["result"]
               and not (isinstance(cov, dict) and cov.get("visible") == "covered"),
               {"evaluation_id": sample["evaluation_id"], "result": sample["result"],
                "coverage": cov, "task_status": t.status_code})
        def total(**extra):
            res = client.get("/api/v1/runs", params={"limit": 1, **extra})
            return res.json()["meta"].get("total") if res.status_code == 200 else None
        sandbox = len(q(os.path.join(root, "catalog.sqlite"), "SELECT run_id FROM runs WHERE "
                        "mode='sandbox_evaluation'"))
        everything, default = total(include_sandbox="1"), total()
        d.step("run_totals_unchanged_through_api",
               everything == len(pre_runs) and default == len(pre_runs) - sandbox,
               {"api_total_including_sandbox": everything, "before": len(pre_runs),
                "default_view_total": default, "sandbox_evaluation_runs": sandbox})
        _browser_views(d, create_app(root, services=svc), old, wid, ver,
                       sample["task_id"], fixture["checkpoint_task"])
    finally:
        svc.shutdown()


def _browser_views(d: Drill, app, old: str, wid: str, ver: str, eval_task: str,
                   checkpoint_task: str) -> None:
    """The same old evidence, opened in Chromium against the migrated copy."""
    import socket
    import threading
    import urllib.request

    import uvicorn
    from playwright.sync_api import sync_playwright
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    shots = os.path.join(d.out, "screenshots")
    os.makedirs(shots, exist_ok=True)
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base + "/healthz", timeout=5)
                break
            except OSError:
                time.sleep(0.05)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/app/variants/{old}")
            page.wait_for_selector("[data-testid=variant-split]", timeout=20000)
            split_text = page.inner_text("[data-testid=variant-split]")
            page.screenshot(path=os.path.join(shots, "old-variant.png"))
            page.goto(f"{base}/app/workflows/{wid}?version={ver}&tab=activation")
            page.wait_for_selector(".err-summary", timeout=20000)
            review = page.inner_text(".err-summary")
            page.screenshot(path=os.path.join(shots, "old-activation.png"))
            page.goto(f"{base}/app/tasks/{eval_task}")
            page.wait_for_selector("[data-testid=coverage-unchecked]", timeout=20000)
            unchecked = page.locator("[data-testid=coverage-unchecked]").all_inner_texts()
            page.screenshot(path=os.path.join(shots, "old-task-evaluation.png"))
            page.goto(f"{base}/app/tasks/{checkpoint_task}")
            page.wait_for_selector("[data-testid=legacy-checkpoints]", timeout=20000)
            legacy = page.inner_text("[data-testid=legacy-checkpoints]")
            page.screenshot(path=os.path.join(shots, "old-task-checkpoint.png"))
            browser.close()
        d.step("old_evidence_explained_in_browser",
               bool(split_text.strip()) and "stale evidence" in review and not errors,
               {"variant_notice": split_text[:240], "activation_review": review[:240],
                "page_errors": errors, "screenshots": ["old-variant.png", "old-activation.png"]})
        d.step("old_task_pages_explain_legacy_state",
               any("not checked" in u for u in unchecked) and "wfr_drill_legacy" in legacy
               and "interrupted" in legacy and "cannot be resumed" in legacy and not errors,
               {"evaluation_task": eval_task, "visible_answer": unchecked[:3],
                "checkpoint_task": checkpoint_task, "legacy_checkpoints": legacy[:300],
                "screenshots": ["old-task-evaluation.png", "old-task-checkpoint.png"]})
    finally:
        srv.should_exit = True
        th.join(15)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", required=True, help="existing workspace (read-only)")
    ap.add_argument("--out", required=True, help="disposable drill directory (recreated)")
    ap.add_argument("--evidence", help="release evidence directory for migration.json")
    a = ap.parse_args(argv)
    return run(a.source, a.out, a.evidence)


if __name__ == "__main__":
    sys.exit(main())
