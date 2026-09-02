"""aelio: point it at a folder of traces, get a map, a table, findings, divergence."""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__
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
        html = render_dashboard(cases, rows, findings, quality, divergence,
                                title=args.title or "Aelio console",
                                subtitle=args.subtitle or "")
        with open(args.dashboard, "w") as f:
            f.write(html)
        print(f"dashboard -> {args.dashboard}")
    if args.xes:
        write_xes(events, args.xes)
        print(f"xes -> {args.xes}")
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

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
