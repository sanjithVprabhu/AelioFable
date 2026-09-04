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
        spend = "unknown" if not r.spend_known else f"${r.spend:,.2f}"
        print(f"  {r.variant_id:>4}  n={r.n:<6,} {r.share:>6.1%}  spend={spend:<12} {path}")
    print(f"findings: {len(findings)}")
    for f in findings:
        print(f"  [{f.severity:>8}] {f.title}")
    if divergence:
        for rr in divergence.violated_rules:
            print(f"  VIOLATED {rr.rule.id}: {rr.rule.describe()} "
                  f"({len(rr.violations):,} of {rr.applicable:,} cases)")

    if args.report:
        html = render(cases, rows, findings, quality, divergence,
                      title=args.title or f"Aelio report — {args.folder}", top=args.top)
        with open(args.report, "w") as f:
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
                       keep_content=args.keep_content)
    mode = "keeping message content" if args.keep_content else "redacting message content"
    print(f"aelio intake listening on http://{args.host}:{srv.port}/v1/traces -> {args.out}\n"
          f"{mode}; point your OTel collector's otlphttp exporter (or SDK) here; Ctrl-C to stop")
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
    a.set_defaults(fn=_cmd_analyze)

    st = sub.add_parser("store", help="normalize traces into the unified Parquet store")
    st.add_argument("source", help="spool folder, or an ABM CSV with --abm-csv")
    st.add_argument("--out", required=True, help="write the .parquet store here")
    st.add_argument("--abm-csv", action="store_true")
    st.add_argument("--append", action="store_true",
                    help="append a part to a store DIRECTORY instead of writing one file")
    st.set_defaults(fn=_cmd_store)

    i = sub.add_parser("ingest", help="run a live OTLP/HTTP intake endpoint")
    i.add_argument("--out", required=True, help="spool folder (analyze this later)")
    i.add_argument("--host", default="127.0.0.1")
    i.add_argument("--port", type=int, default=4318)
    i.add_argument("--token", help="require this bearer token on POSTs")
    i.add_argument("--keep-content", action="store_true",
                   help="store prompt/completion text verbatim (off by default)")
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

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
