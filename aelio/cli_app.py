"""Application commands: serve, demo, workspace, doctor, verify."""
from __future__ import annotations

import json
import os
import socket
import sys
import time

DEFAULT_WS = "./out/workspace"


def _port(value: str) -> int:
    import argparse
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not 1 <= n <= 65535:
        raise argparse.ArgumentTypeError(f"{n} is outside 1-65535")
    return n


def _bindable(host: str, port: int) -> str | None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        return f"cannot resolve host {host!r}: {e}"
    family, _, _, _, addr = infos[0]
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(addr)
        except OSError as e:
            return f"cannot listen on {host}:{port}: {e.strerror or e}"
    return None


def _cmd_serve(args) -> int:
    try:
        import uvicorn
    except ImportError:
        print("error: the console needs the web extra: pip install 'aelio[web]'", file=sys.stderr)
        return 2
    from .app import create_app
    from .catalog import CatalogError
    provider = None
    if args.provider != "fixture":
        from .providers import from_env
        try:
            provider = from_env(os.environ)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    problem = _bindable(args.host, args.port)
    if problem:
        print(f"error: {problem}. Is another Aelio already running? "
              f"Stop it or pick another port with --port.", file=sys.stderr)
        return 2
    try:
        app = create_app(args.workspace, demo=args.demo, latency_scale=args.latency_scale,
                         provider=provider)
    except (CatalogError, PermissionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    svc = app.state.svc
    base = f"http://{args.host}:{args.port}"
    print(f"Aelio {app.version}")
    print(f"  console    {base}/app")
    print(f"  OTLP/HTTP  {base}/v1/traces  (also /v1/logs, /v1/metrics)")
    print(f"  workspace  {svc.ws.root}  (schema v{svc.catalog.version()})")
    print(f"  retention  {svc.catalog.setting('retention.profile')}")
    if provider is None:
        print("  provider   fixture (deterministic, no API key, zero paid calls)")
    else:
        print(f"  provider   {provider.name} model {provider.model} at {provider.base_url} "
              f"(playground workflow model nodes only; budget {provider.max_calls} calls)")
    print(f"  mode       {'demo' if args.demo else 'observe'}"
          + (f"  demo data: {'seeded ' + ', '.join(svc.seeded) if svc.seeded else 'already present'}"
             if args.demo else ""), flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level,
                timeout_graceful_shutdown=5)
    return 0


def _cmd_demo_seed(args) -> int:
    from .services import Services
    svc = Services(args.workspace, demo=True, job_workers=1)
    try:
        print(f"seeded: {', '.join(svc.demo_seed()['seeded']) or 'nothing missing'} -> "
              f"{svc.ws.root}")
    finally:
        svc.shutdown()
    return 0


def _cmd_demo_benchmark(args) -> int:
    from .services import Services
    svc = Services(args.workspace, demo=True, job_workers=1)
    try:
        t0 = time.time()
        res = svc.run_benchmark(args.split, latency_scale=args.latency_scale,
                                progress=lambda d, n: print(f"\r  {d}/{n} tasks", end="",
                                                            flush=True))
        print(f"\n{res['tasks']} tasks on split {res['split']} in {time.time() - t0:.1f}s "
              f"({res['note']})")
        print("  " + ", ".join(f"{k}={v}" for k, v in sorted(res["by_kind"].items())))
    finally:
        svc.shutdown()
    return 0


def _cmd_migrate(args) -> int:
    from . import migrate
    try:
        rep = migrate.run(args.workspace, args.sources or [], dry_run=args.dry_run)
    except (ValueError, FileNotFoundError, PermissionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(rep, indent=2, default=str))
    return 0


def _cmd_rebuild_identities(args) -> int:
    from .services import Services
    svc = Services(args.workspace, create=False, job_workers=1)
    try:
        while svc.identity_job and svc.jobs.get(svc.identity_job)["status"] in (
                "pending", "running"):
            time.sleep(0.2)
        before = svc.assembler.identity_state()
        print(f"identity {before['exec_version']} / {before['tool_version']}: "
              f"{before['stale_runs']} run(s) to rebuild")
        res = {"status": "building"}
        while res["status"] == "building":
            res = svc.assembler.rebuild_identities(
                stop_after=args.batch,
                progress=lambda d, t: print(f"  staged {d}/{t}", flush=True))
        print(json.dumps(res, indent=2, default=str))
    finally:
        svc.shutdown()
    return 0


def _cmd_restore(args) -> int:
    from . import migrate
    try:
        print(json.dumps(migrate.restore(args.workspace, args.backup), indent=2))
    except (FileNotFoundError, PermissionError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


def doctor(workspace: str, port: int) -> dict:
    checks = []

    def add(name, ok, detail, level="required"):
        checks.append({"check": name, "ok": bool(ok), "detail": detail, "level": level})

    add("python", sys.version_info >= (3, 10), sys.version.split()[0])
    for mod, level in (("fastapi", "required"), ("uvicorn", "required"),
                       ("pyarrow", "required"), ("pydantic", "required"),
                       ("yaml", "required"), ("opentelemetry.proto", "optional")):
        try:
            m = __import__(mod, fromlist=["x"])
            add(f"dependency {mod}", True, getattr(m, "__version__", "installed"), level)
        except ImportError:
            add(f"dependency {mod}", False, "missing — pip install 'aelio[web]'", level)
    from .catalog import CATALOG_SCHEMA_VERSION, MARKER
    root = os.path.abspath(workspace)
    marker = os.path.join(root, MARKER)
    if os.path.exists(marker):
        import sqlite3
        con = sqlite3.connect(os.path.join(root, "catalog.sqlite"))
        try:
            v = int(con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
            failed = con.execute("SELECT COUNT(*) FROM batches WHERE status='failed'").fetchone()[0]
            jobs = dict(con.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        finally:
            con.close()
        add("workspace schema", v <= CATALOG_SCHEMA_VERSION,
            f"v{v} (this build supports v{CATALOG_SCHEMA_VERSION})"
            + ("; run `aelio workspace migrate`" if v < CATALOG_SCHEMA_VERSION else ""))
        add("failed ingest batches", failed == 0, str(failed), "warning")
        add("jobs", True, json.dumps(jobs) or "none", "info")
        add("workspace writable", os.access(root, os.W_OK), root)
    else:
        parent = root if os.path.isdir(root) else os.path.dirname(root) or "."
        add("workspace", True, f"{root} does not exist yet; it will be created", "info")
        add("workspace writable", os.access(parent if os.path.isdir(parent) else ".", os.W_OK),
            parent)
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        add(f"port {port}", True, "available")
    except OSError as e:
        add(f"port {port}", False, f"in use or not bindable ({e.strerror})", "warning")
    finally:
        s.close()
    keys = [k for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY") if os.environ.get(k)]
    live = [k for k in ("AELIO_PROVIDER_API_KEY", "AELIO_PROVIDER_MODEL") if os.environ.get(k)]
    add("provider", True, "fixture mode (default; no key needed)"
        + (f"; {', '.join(keys)} present but unused" if keys else "")
        + ("; --provider openai-compatible is configurable" if len(live) == 2 else
           f"; {', '.join(live)} set but incomplete for --provider openai-compatible"
           if live else ""), "info")
    ok = all(c["ok"] for c in checks if c["level"] == "required")
    return {"ok": ok, "checks": checks}


def _cmd_doctor(args) -> int:
    rep = doctor(args.workspace, args.port)
    for c in rep["checks"]:
        mark = "ok  " if c["ok"] else ("FAIL" if c["level"] == "required" else "warn")
        print(f"  [{mark}] {c['check']}: {c['detail']}")
    print("healthy" if rep["ok"] else "problems found")
    return 0 if rep["ok"] else 1


def _cmd_verify(args) -> int:
    from . import verify
    report_path = args.report or os.path.join(args.workspace, "report.json")
    try:
        rep = verify.run(args.workspace, report_path, include_restart=not args.no_restart)
    except PermissionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    for c in rep["checks"]:
        print(f"  [{'PASS' if c['status'] == 'pass' else 'FAIL'}] {c['id']} {c['title']}"
              + (f" — {c['error']}" if c.get("error") else ""))
    s = rep["summary"]
    print(f"{s['passed']}/{s['checks']} passed; mandatory failures {s['failed_mandatory']}; "
          f"report -> {report_path} and {rep.get('markdown')}")
    if rep["missing"]:
        print(f"INCOMPLETE: required checks not run: {', '.join(rep['missing'])}")
    print(f"status: {rep['status']}. {rep['scope']}")
    return 0 if rep["status"] == "pass" else 1


def register(sub) -> None:
    sv = sub.add_parser("serve", help="run the console, API and OTLP intake")
    sv.add_argument("--workspace", default=DEFAULT_WS)
    sv.add_argument("--demo", action="store_true", help="seed missing demo data (never resets)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=_port, default=8787)
    sv.add_argument("--latency-scale", type=float, default=1.0,
                    help="scale simulated tool latency in the demo agent (0 = instant)")
    sv.add_argument("--log-level", default="info")
    sv.add_argument("--provider", choices=("fixture", "openai-compatible"), default="fixture",
                    help="model for workflow model nodes in playground tasks; "
                         "openai-compatible reads AELIO_PROVIDER_* from the environment")
    sv.set_defaults(fn=_cmd_serve)

    dm = sub.add_parser("demo", help="deterministic demo data")
    dsub = dm.add_subparsers(dest="demo_cmd", required=True)
    ds = dsub.add_parser("seed", help="initialise missing demo data")
    ds.add_argument("--workspace", default=DEFAULT_WS)
    ds.set_defaults(fn=_cmd_demo_seed)
    db = dsub.add_parser("benchmark", help="run the scenario benchmark through the demo agent")
    db.add_argument("--workspace", default=DEFAULT_WS)
    db.add_argument("--split", choices=("development", "holdout"), default="holdout")
    db.add_argument("--latency-scale", type=float, default=0.25)
    db.set_defaults(fn=_cmd_demo_benchmark)

    wk = sub.add_parser("workspace", help="workspace migration, import and restore")
    wsub = wk.add_subparsers(dest="ws_cmd", required=True)
    wm = wsub.add_parser("migrate", help="apply schema migrations and import legacy data")
    wm.add_argument("--workspace", default=DEFAULT_WS)
    wm.add_argument("--from", dest="sources", action="append",
                    help="legacy input: Parquet store, OTLP JSON spool, *.spheres.json or "
                         "actions*.jsonl (repeatable)")
    wm.add_argument("--dry-run", action="store_true",
                    help="report what would be imported without writing")
    wm.set_defaults(fn=_cmd_migrate)
    wi = wsub.add_parser("rebuild-identities",
                         help="recompute variant identity into a new generation (resumable)")
    wi.add_argument("--workspace", default=DEFAULT_WS)
    wi.add_argument("--batch", type=int, default=500)
    wi.set_defaults(fn=_cmd_rebuild_identities)
    wr = wsub.add_parser("restore", help="restore the catalog from a migration backup")
    wr.add_argument("--workspace", default=DEFAULT_WS)
    wr.add_argument("--backup", required=True,
                    help="backup directory printed by workspace migrate")
    wr.set_defaults(fn=_cmd_restore)

    dr = sub.add_parser("doctor", help="check dependencies, workspace, port and provider config")
    dr.add_argument("--workspace", default=DEFAULT_WS)
    dr.add_argument("--port", type=_port, default=8787)
    dr.set_defaults(fn=_cmd_doctor)

    vf = sub.add_parser("verify", help="run the deterministic acceptance journey")
    vf.add_argument("--workspace", default="./out/acceptance",
                    help="disposable acceptance workspace; standard workspaces are refused")
    vf.add_argument("--report", metavar="PATH",
                    help="JSON report path (default WORKSPACE/report.json; a .md is written "
                         "alongside)")
    vf.add_argument("--no-restart", action="store_true",
                    help="skip the restart check (the result is then incomplete, exit 1)")
    vf.set_defaults(fn=_cmd_verify)
