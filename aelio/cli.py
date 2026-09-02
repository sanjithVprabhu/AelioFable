"""aelio: point it at a folder of traces, get a map, a table, findings, divergence."""
from __future__ import annotations

import argparse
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


def _cmd_analyze(args) -> int:
    if args.abm_csv:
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
    if args.xes:
        write_xes(events, args.xes)
        print(f"xes -> {args.xes}")
    return 0


def _cmd_ingest(args) -> int:  # pragma: no cover - interactive loop; core is tested
    from .intake import IntakeServer
    srv = IntakeServer(args.out, host=args.host, port=args.port, token=args.token)
    print(f"aelio intake listening on http://{args.host}:{srv.port}/v1/traces -> {args.out}\n"
          "point your OTel collector's otlphttp exporter (or SDK) here; Ctrl-C to stop")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
        print(f"\nstopped. received {srv.received} batches, rejected {srv.rejected}")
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
    a.add_argument("--title", help="title for the HTML report")
    a.add_argument("--xes", help="export the event log as XES here")
    a.add_argument("--top", type=int, default=20)
    a.add_argument("--abm-csv", action="store_true",
                   help="treat FOLDER as an ABM-format CSV file")
    a.set_defaults(fn=_cmd_analyze)

    i = sub.add_parser("ingest", help="run a live OTLP/HTTP intake endpoint")
    i.add_argument("--out", required=True, help="spool folder (analyze this later)")
    i.add_argument("--host", default="127.0.0.1")
    i.add_argument("--port", type=int, default=4318)
    i.add_argument("--token", help="require this bearer token on POSTs")
    i.set_defaults(fn=_cmd_ingest)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
