"""aelio: point it at a folder of traces, get a map, a table, findings, divergence."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import __version__
from . import ledger
from .constraints import SpecError, load_spec_file
from .convert import read_folder
from .divergence import diverge
from .events import abstract
from .findings import find_all
from .intake import RETENTION_PROFILES
from .loaders import load_abm_csv
from .report import render
from .variants import variant_table
from .xes import write_xes


def _cmd_generate(args) -> int:
    from .synth import generate, write_otlp
    cases, truth = generate(args.n, seed=args.seed)
    paths = write_otlp(cases, args.out)
    print(f"wrote {len(paths)} OTLP files, {args.n} cases, seed {args.seed} -> {args.out}")
    return 0


def _cmd_store(args) -> int:
    """Normalize a spool (any convention) into the unified Parquet store."""
    from .store import append_parquet, describe, write_parquet
    if args.abm_csv:
        events = load_abm_csv(args.source)
        skipped, raw_bytes = [], os.path.getsize(args.source)
    else:
        res = read_folder(args.source)
        if not res.ok:
            print(f"error: no usable OTLP trace files in {args.source!r}", file=sys.stderr)
            return 2
        events, skipped = res.events, res.files_skipped
        raw_bytes = sum(os.path.getsize(os.path.join(args.source, f))
                        for f in os.listdir(args.source) if f.endswith(".json"))
    if args.append:
        append_parquet(events, args.out)
    else:
        write_parquet(events, args.out)
    d = describe(args.out)
    part = f" ({d['parts']} parts)" if d.get("parts", 1) > 1 else ""
    print(f"{d['events']:,} events from {d['cases']:,} cases -> {args.out}{part}")
    print("  sources: " + ", ".join(f"{k}={v:,}" for k, v in sorted(d["sources"].items())))
    print("  kinds:   " + ", ".join(f"{k}={v:,}" for k, v in sorted(d["kinds"].items())))
    if raw_bytes:
        print(f"  size:    {raw_bytes / 1e6:.2f} MB raw -> {d['bytes'] / 1e6:.2f} MB stored "
              f"({d['bytes'] / raw_bytes:.1%} of the raw spool)")
    if skipped:
        print(f"  skipped {len(skipped)} unreadable files", file=sys.stderr)
    return 0


def _is_store(source: str) -> bool:
    return source.endswith(".parquet") or (
        os.path.isdir(source)
        and any(f.endswith(".parquet") for f in os.listdir(source)))


def load_dotenv(path: str = ".env") -> int:
    """Read `KEY=value` lines from a .env file into the environment.

    Small and dependency-free on purpose: the alternative is a package, and
    this is forty lines. Two rules that matter —

      * an already-exported variable always wins, so a file on disk can never
        silently override a key someone set for this shell on purpose;
      * values are never logged. The whole point of the file is that its
        contents do not belong in a terminal, a log, or a bug report.
    """
    if not os.path.exists(path):
        return 0
    loaded = 0
    with open(path) as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip().removeprefix("export ").strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if not key or key in os.environ:
                continue                       # an exported value wins
            os.environ[key] = value
            loaded += 1
    return loaded


def _load_events(source: str, abm_csv: bool = False):
    """The three shapes `analyze` accepts, shared with `drift`."""
    if _is_store(source):
        from .store import read_parquet
        return read_parquet(source), None
    if abm_csv:
        return load_abm_csv(source), None
    res = read_folder(source)
    return (res.events, res.quality) if res.ok else (None, None)


def _cmd_drift(args) -> int:
    """Compare one observation against a persisted baseline of known behaviour."""
    from .drift import (check_drift, load_baseline, path_key, post_webhook,
                        save_baseline, update_baseline)

    # Over a store with no spec, every input drift needs is an aggregate, so
    # it is computed in DuckDB and the events never enter Python. That is the
    # difference between a monitor you can run on a timer over a growing store
    # and one that grows a gigabyte of resident memory alongside it.
    if _is_store(args.source) and not args.spec and not args.abm_csv:
        from .query import case_summaries
        cases = case_summaries(args.source)
        print(f"read {len(cases):,} case aggregates from the store "
              f"(events not materialized)")
    else:
        events, _ = _load_events(args.source, args.abm_csv)
        if not events:
            print(f"error: no usable traces in {args.source!r}", file=sys.stderr)
            return 2
        cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    div = None
    if args.spec:
        try:
            div = diverge(load_spec_file(args.spec), cases)
        except SpecError as e:
            print(f"error: constraint spec: {e}", file=sys.stderr)
            return 2

    baseline = load_baseline(args.baseline)
    report = check_drift(baseline, cases, rows, divergence=div,
                         min_cases=args.min_cases, shift=args.shift,
                         min_baseline=args.min_baseline)

    print(f"baseline {args.baseline}: {baseline.cases:,.0f} cases, "
          f"{len(baseline.variants)} known behaviours, {baseline.runs} runs")
    print(report.summary())
    for v in report.new_variants:
        spend = "" if v.spend is None else f"  spend={v.spend:,.2f}"
        unit = "case " if abs(v.cases - 1) < 1e-9 else "cases"
        print(f"  NEW    {v.cases:6,.0f} {unit} {v.share:6.1%}{spend}  {path_key(v.path)}")
    for v in report.shifted_variants:
        print(f"  SHIFT  {v.baseline_share:6.1%} -> {v.share:6.1%}"
              f"                  {path_key(v.path)}")
    for v in report.absent_variants:
        print(f"  GONE   was {v.baseline_share:6.1%}"
              f"                     {path_key(v.path)}")
    for rid in report.new_rule_violations:
        print(f"  RULE   {rid} violated for the first time")

    if args.json:
        with open(args.json, "w") as f:
            json.dump(report.to_dict(), f, indent=2)
        print(f"report -> {args.json}")
    if args.webhook and report.alerting:
        try:
            print(f"webhook -> {post_webhook(args.webhook, report)}")
        except OSError as e:                       # never fail a run on delivery
            print(f"warning: webhook delivery failed: {e}", file=sys.stderr)

    if args.update:
        save_baseline(args.baseline, update_baseline(baseline, cases, rows, div))
        print(f"baseline updated -> {args.baseline} ({baseline.cases:,.0f} cases)")

    # exit 1 on drift, so cron/CI can act on it without parsing stdout
    return 1 if (report.alerting and not args.no_fail) else 0


def _cmd_index(args) -> int:
    """Embed what has not been embedded yet, into an index beside the store."""
    from .embed import EmbeddingError, get_embedder
    from .index import build_index, describe_index, index_path_for

    vectors = args.vectors or index_path_for(args.store)
    try:
        embedder = get_embedder(args.embedder)
    except EmbeddingError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"embedding with {embedder.name}/{embedder.model} (dim {embedder.dim})")
    res = build_index(args.store, vectors, embedder, window=args.window)
    print(f"embedded {res['embedded']:,} new texts -> {vectors}")
    d = describe_index(vectors)
    print(f"index now holds {d['vectors']:,} vectors "
          f"({', '.join(f'{k}={v}' for k, v in sorted(d['kinds'].items()))})")
    if len(d["models"]) > 1:
        print(f"warning: index mixes models {d['models']} — distances between "
              f"them are meaningless; rebuild it", file=sys.stderr)
    return 0


def _cmd_console(args) -> int:  # pragma: no cover - interactive loop
    from .console import Console, ConsoleServer
    from .embed import EmbeddingError, get_embedder
    from .index import index_path_for

    vectors = args.vectors or index_path_for(args.store)
    embedder = None
    if os.path.exists(vectors):
        try:
            embedder = get_embedder(args.embedder)
        except EmbeddingError as e:
            print(f"warning: search disabled — {e}", file=sys.stderr)
    else:
        print(f"note: no index at {vectors}; run `aelio index` to enable search")

    console = Console(args.store, vectors, embedder, unit=args.unit)
    srv = ConsoleServer(console, host=args.host, port=args.port)
    print(f"aelio console on http://{args.host}:{srv.port}/  ->  {args.store}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


def _cmd_analyze(args) -> int:
    if args.folder.endswith(".parquet") or (
            os.path.isdir(args.folder)
            and any(f.endswith(".parquet") for f in os.listdir(args.folder))):
        from .store import read_parquet
        events = read_parquet(args.folder)
        quality = None
    elif args.abm_csv:
        events = load_abm_csv(args.folder)
        quality = None
    else:
        res = read_folder(args.folder)
        if not res.ok:
            skipped = f" ({len(res.files_skipped)} unreadable files skipped)" if res.files_skipped else ""
            print(f"error: no usable OTLP trace files found in {args.folder!r}{skipped}.\n"
                  "hint: point aelio at a folder of OTLP JSON exports, or try "
                  "`aelio generate --out demo && aelio analyze demo`", file=sys.stderr)
            return 2
        events, quality = res.events, res.quality
        if res.files_skipped:
            print(f"warning: skipped {len(res.files_skipped)} unreadable files: "
                  f"{', '.join(res.files_skipped[:5])}", file=sys.stderr)

    cases = abstract(events)
    rows = variant_table(cases, sort="spend")
    findings = find_all(cases, rows)

    divergence = None
    if args.spec:
        try:
            declared = load_spec_file(args.spec)
        except SpecError as e:
            print(f"error: constraint spec: {e}", file=sys.stderr)
            return 2
        divergence = diverge(declared, cases)

    print(f"{len(cases):,} cases -> {len(rows)} variants")
    for r in rows[: args.top]:
        path = " > ".join(r.path) if r.path else "(no tool calls)"
        # The loop marker is useful in reports, but Windows cp1252 terminals
        # cannot encode it. Keep CLI export usable on those consoles.
        encoding = sys.stdout.encoding or "utf-8"
        path = path.encode(encoding, errors="backslashreplace").decode(encoding)
        spend = "unknown" if not r.spend_known else f"${r.spend:,.2f}"
        print(f"  {r.variant_id:>4}  n={r.n:<6,} {r.share:>6.1%}  spend={spend:<12} {path}")
    print(f"findings: {len(findings)}")
    for f in findings:
        print(f"  [{f.severity:>8}] {f.title}")
    if divergence:
        for rr in divergence.violated_rules:
            print(f"  VIOLATED {rr.rule.id}: {rr.rule.describe()} "
                  f"({len(rr.violations):,} of {rr.applicable:,} cases)")

    compilation = None
    if args.opportunities or args.report:
        from .compilable import report as compilation_report
        from .constraints import evaluate
        from .divergence import DivergenceReport
        # One user request is the unit of a compilation candidate. Keep the
        # legacy session analysis above unchanged for its existing consumers.
        run_cases = abstract(events, unit="run")
        run_rows = variant_table(run_cases, sort="spend")
        run_divergence = (DivergenceReport(declared=evaluate(declared, run_cases))
                          if args.spec else None)
        sphere_store = args.spheres_store or (args.folder if _is_store(args.folder) else None)
        sphere_members, sphere_labels = [], {}
        if sphere_store:
            from .spheres import load_members, load_spheres
            try:
                sphere_labels = {s.sphere_id: s.label for s in load_spheres(sphere_store)}
                sphere_members = load_members(sphere_store)
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"error: ask spheres: {e}", file=sys.stderr)
                return 2
        compilation = compilation_report(run_cases, run_rows, run_divergence,
                                         sphere_members=sphere_members,
                                         sphere_labels=sphere_labels)
        if args.opportunities:
            with open(args.opportunities, "w", encoding="utf-8") as f:
                json.dump(compilation, f, indent=2)
                f.write("\n")
            print(f"compilation opportunities -> {args.opportunities}")

    if args.report:
        html = render(cases, rows, findings, quality, divergence,
                      title=args.title or f"Aelio report — {args.folder}", top=args.top,
                      opportunities=compilation)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"report -> {args.report}")
    if args.dashboard:
        from .dashboard import render_dashboard
        inventory = None
        if getattr(args, "tools", None):
            with open(args.tools) as tf:
                doc = json.load(tf)
            inventory = ([t.get("name") for t in doc.get("tools", doc)]
                         if isinstance(doc, (list, dict)) else None)
            inventory = [t for t in (inventory or []) if t]
        html = render_dashboard(cases, rows, findings, quality, divergence,
                                title=args.title or "Aelio console",
                                subtitle=args.subtitle or "",
                                ledger_path=args.ledger, spec_path=args.spec or
                                "constraints.yaml", tool_inventory=inventory,
                                role=args.role, actor=args.actor,
                                targets_path=args.targets)
        with open(args.dashboard, "w") as f:
            f.write(html)
        print(f"dashboard -> {args.dashboard}")
    if args.xes:
        write_xes(events, args.xes)
        print(f"xes -> {args.xes}")
    return 0


def _cmd_apply(args) -> int:
    """Write the action to the ledger — and refuse block without an observe run.

    This is the same guard the preview drawer renders, enforced where it
    actually matters: a console is a file someone can edit, the CLI is not.
    """
    entries = ledger.load(args.ledger)
    if args.mode == "block" and not ledger.can_block(entries, args.target):
        print(f"refusing: {args.target} has no observe run on record.\n"
              f"  Its false-positive rate has never been measured on live traffic.\n"
              f"  Run it in observe mode first:\n"
              f"    aelio apply --insight {args.insight} --target {args.target} "
              f"--mode observe --ledger {args.ledger}", file=sys.stderr)
        return 2
    entry = ledger.Entry(
        id=f"{args.target}-{int(time.time())}", applied_at=time.time(),
        actor=args.actor, action_class="A" if args.rule or args.metric else "B",
        action_type=args.action_type, target=args.target, mode=args.mode,
        insight_id=args.insight, predicted_impact_usd=args.predicted or None,
        metric=args.metric, rule_yaml=args.rule or "")
    ledger.append(args.ledger, entry)
    print(f"applied {args.target} in {args.mode} mode -> {args.ledger}")
    if args.rule:
        print(f"  merge this into {args.spec}:\n{args.rule}")
    return 0


def _cmd_dismiss(args) -> int:
    ledger.append(args.ledger, ledger.Entry(
        id=f"dismiss-{args.insight}-{int(time.time())}", applied_at=time.time(),
        actor=args.actor, action_class="D", action_type="dismiss", target="",
        insight_id=args.insight, reason=args.reason))
    print(f"dismissed {args.insight} ({args.reason}) -> {args.ledger}")
    return 0


def _cmd_triage(args) -> int:
    """Record a human verdict on one behavioural variant (Behaviour spec §3)."""
    if args.state not in ledger.TRIAGE_STATES:
        print(f"state must be one of {', '.join(ledger.TRIAGE_STATES)}",
              file=sys.stderr)
        return 2
    ledger.append(args.ledger, ledger.Entry(
        id=f"triage-{args.variant}-{int(time.time())}", applied_at=time.time(),
        actor=args.actor, action_class="D", action_type="triage",
        target=args.variant, mode=args.state, reason=args.reason))
    print(f"{args.variant} marked {args.state} -> {args.ledger}")
    return 0


def _cmd_revert(args) -> int:
    entries = ledger.load(args.ledger)
    match = [e for e in entries if e.id == args.id]
    if not match:
        print(f"no ledger entry with id {args.id}", file=sys.stderr)
        return 2
    e = match[-1]
    e.status = "reverted"
    e.applied_at = time.time()
    e.id = f"{e.id}-revert"
    ledger.append(args.ledger, e)
    print(f"reverted {args.id} -> {args.ledger}")
    return 0


def _cmd_ingest(args) -> int:  # pragma: no cover - interactive loop; core is tested
    from .intake import IntakeServer
    srv = IntakeServer(args.out, host=args.host, port=args.port, token=args.token,
                       keep_content=args.keep_content, retention=args.retention)
    modes = {"redacted": "redacting all message content",
             "messages": "keeping recorded user and assistant text; "
                         "redacting everything else",
             "full": "keeping message content verbatim"}
    print(f"aelio intake listening on http://{args.host}:{srv.port}/v1/traces -> {args.out}\n"
          f"retention: {srv.retention} — {modes[srv.retention]}\n"
          f"point your OTel collector's otlphttp exporter (or SDK) here; Ctrl-C to stop")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
        print(f"\nstopped. received {srv.received} batches, rejected {srv.rejected}, "
              f"redacted {srv.attrs_redacted:,} content attributes")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="aelio", description=__doc__)
    p.add_argument("--version", action="version", version=f"aelio {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="write synthetic OTLP traces (demo/test data)")
    g.add_argument("--out", required=True)
    g.add_argument("-n", type=int, default=1000)
    g.add_argument("--seed", type=int, default=42)
    g.set_defaults(fn=_cmd_generate)

    a = sub.add_parser("analyze", help="analyze a folder of OTLP trace files")
    a.add_argument("folder")
    a.add_argument("--spec", help="constraints YAML for a divergence report")
    a.add_argument("--report", help="write a static HTML report here")
    a.add_argument("--dashboard", help="write the multi-view HTML console here")
    a.add_argument("--opportunities", help="write evidence-only compilation paths as JSON")
    a.add_argument("--spheres-store", help="store with operator-named ask sphere sidecars; "
                   "only unique manual memberships are used")
    a.add_argument("--title", help="title for the HTML report or console")
    a.add_argument("--subtitle", help="subtitle chip shown in the console header")
    a.add_argument("--xes", help="export the event log as XES here")
    a.add_argument("--top", type=int, default=20)
    a.add_argument("--ledger", default="actions.jsonl",
                   help="action ledger to read applied actions and dismissals from")
    a.add_argument("--tools", help="JSON tool inventory, so unused tools are visible")
    a.add_argument("--targets", help="JSON of per-metric targets the KPI tiles compare against")
    a.add_argument("--role", default="owner", choices=("owner", "viewer"),
                   help="viewer renders Class A/B actions disabled")
    a.add_argument("--actor", default=os.environ.get("USER", "you"),
                   help="who is applying actions, recorded in the ledger")
    a.add_argument("--abm-csv", action="store_true",
                   help="treat FOLDER as an ABM-format CSV file")
    a.add_argument("--prices", help="YAML/JSON token rates, merged over the "
                                    "built-in map (also $AELIO_PRICES)")
    a.set_defaults(fn=_cmd_analyze)

    st = sub.add_parser("store", help="normalize traces into the unified Parquet store")
    st.add_argument("source", help="spool folder, or an ABM CSV with --abm-csv")
    st.add_argument("--out", required=True, help="write the .parquet store here")
    st.add_argument("--abm-csv", action="store_true")
    st.add_argument("--append", action="store_true",
                    help="append a part to a store DIRECTORY instead of writing one file")
    st.set_defaults(fn=_cmd_store)

    d = sub.add_parser("drift", help="compare traces against a baseline of known behaviour")
    d.add_argument("source", help="spool folder, store, or ABM CSV")
    d.add_argument("--baseline", required=True, help="baseline JSON (created if absent)")
    d.add_argument("--spec", help="constraints YAML, to alert on newly-violated rules")
    d.add_argument("--update", action="store_true",
                   help="fold this observation into the baseline after reporting")
    d.add_argument("--webhook", help="POST the report here when it alerts (Slack-shaped)")
    d.add_argument("--json", help="write the structured report here")
    d.add_argument("--min-cases", type=float, default=1.0,
                   help="weighted cases a never-seen behaviour needs to be news")
    d.add_argument("--shift", type=float, default=0.10,
                   help="absolute share change at which a known behaviour counts as shifted")
    d.add_argument("--min-baseline", type=float, default=50,
                   help="cases the baseline needs before it may alert at all")
    d.add_argument("--no-fail", action="store_true",
                   help="always exit 0, even when drift is detected")
    d.add_argument("--abm-csv", action="store_true")
    d.set_defaults(fn=_cmd_drift)

    ix = sub.add_parser("index", help="embed questions and context for search")
    ix.add_argument("store", help="parquet store to index")
    ix.add_argument("--vectors", help="index path (default: beside the store)")
    ix.add_argument("--embedder", choices=("openai", "hashing"),
                    help="openai (default) sends message text to OpenAI; "
                         "hashing stays offline and matches words, not meaning")
    ix.add_argument("--window", type=int, default=4,
                    help="messages of context to embed with each question")
    ix.set_defaults(fn=_cmd_index)

    co = sub.add_parser("console", help="serve the search + behaviour console")
    co.add_argument("store", help="parquet store to read")
    co.add_argument("--vectors", help="index path (default: beside the store)")
    co.add_argument("--embedder", choices=("openai", "hashing"))
    co.add_argument("--unit", choices=("run", "session"), default="run")
    co.add_argument("--host", default="127.0.0.1")
    co.add_argument("--port", type=int, default=8899)
    co.set_defaults(fn=_cmd_console)

    i = sub.add_parser("ingest", help="run a live OTLP/HTTP intake endpoint")
    i.add_argument("--out", required=True, help="spool folder (analyze this later)")
    i.add_argument("--host", default="127.0.0.1")
    i.add_argument("--port", type=int, default=4318)
    i.add_argument("--token", help="require this bearer token on POSTs")
    i.add_argument("--keep-content", action="store_true",
                   help="store prompt/completion text verbatim (off by default)")
    i.add_argument("--retention", choices=RETENTION_PROFILES,
                   help="named retention profile: redacted (default) keeps no "
                        "message text; messages keeps recorded user and "
                        "assistant text; full keeps everything")
    i.set_defaults(fn=_cmd_ingest)

    ap = sub.add_parser("apply", help="apply a rule or config change, and record it")
    ap.add_argument("--insight", required=True, help="insight id this resolves")
    ap.add_argument("--target", required=True, help="rule id or config key")
    ap.add_argument("--mode", default="observe", choices=ledger.MODES)
    ap.add_argument("--spec", default="constraints.yaml")
    ap.add_argument("--ledger", default="actions.jsonl")
    ap.add_argument("--rule", help="rule YAML to merge into the spec")
    ap.add_argument("--metric", default="", help="metric that proves it worked")
    ap.add_argument("--predicted", type=float, default=0.0)
    ap.add_argument("--actor", default=os.environ.get("USER", "you"))
    ap.add_argument("--action-type", default="enforce")
    ap.set_defaults(fn=_cmd_apply)

    dm = sub.add_parser("dismiss", help="dismiss an insight, with a reason")
    dm.add_argument("--insight", required=True)
    dm.add_argument("--reason", required=True,
                    choices=("not-a-problem", "expected", "snooze-30d"))
    dm.add_argument("--ledger", default="actions.jsonl")
    dm.add_argument("--actor", default=os.environ.get("USER", "you"))
    dm.set_defaults(fn=_cmd_dismiss)

    tr = sub.add_parser("triage", help="record a verdict on a behavioural variant")
    tr.add_argument("variant", help="variant id, e.g. V6")
    tr.add_argument("state", choices=ledger.TRIAGE_STATES)
    tr.add_argument("--reason", default="",
                    help="why. This is what a new team member reads in six months.")
    tr.add_argument("--ledger", default="actions.jsonl")
    tr.add_argument("--actor", default=os.environ.get("USER", "you"))
    tr.set_defaults(fn=_cmd_triage)

    rv = sub.add_parser("revert", help="mark a ledger action reverted")
    rv.add_argument("--id", required=True)
    rv.add_argument("--ledger", default="actions.jsonl")
    rv.add_argument("--actor", default=os.environ.get("USER", "you"))
    rv.set_defaults(fn=_cmd_revert)

    from .cli_app import register
    register(sub)

    args = p.parse_args(argv)
    # Before anything reads the environment: a .env beside the project is how
    # most people keep a key off their shell history.
    load_dotenv()
    # Rates before analysis: a spend column computed from the wrong table is
    # worse than no spend column, because it looks right.
    from .pricing import describe_prices, load_prices, load_prices_from_env
    try:
        n = load_prices(args.prices) if getattr(args, "prices", None) else \
            load_prices_from_env()
    except (OSError, ValueError, KeyError) as e:
        print(f"error: price file: {e}", file=sys.stderr)
        return 2
    if n:
        d = describe_prices()
        print(f"prices: {n} override(s) loaded over {d['built_in']} built-in "
              f"rates (v{d['version']}, {d['as_of']})")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
